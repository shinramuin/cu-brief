"""Index the university Yandex mailbox through its authenticated EML download."""

import hashlib
import re
import sqlite3
from email import policy
from email.parser import BytesParser
from urllib.parse import quote

from bs4 import BeautifulSoup

from ..common import Api, Problem, SessionExpired, render
from ..extract import CACHED_EXTRACTION, attachment, reuse_on_sync
from ..file_io import read_response
from ..library import original_path
from ..progress import track
from ..read_ahead import pairs, read_ahead
from ..sync_modes import RETRYABLE_RECORD
from ..yandex_web import BASE, bootstrap, model

AUTH_NOTICE = re.compile(
    r"код (?:для )?(?:входа|подтверждения|авторизации)|одноразов\w* (?:код|парол)"
    r"|(?:сброс|восстановление) пароля|verification code|one.time (?:pass|code)"
    r"|(?:sign.in|login|security) code|reset your password|password reset",
    re.IGNORECASE,
)
REDACTED = "Sign-in notification. Authentication details redacted."


def _auth_notice(subject, item):
    # A failed EML download still exposes a subject and first line in the list.
    return any(
        AUTH_NOTICE.search(str(field))
        for field in (subject, item.get("subject", ""), item.get("firstline", ""))
    )


def _identifier(value):
    if type(value) not in (int, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", str(value)):
        raise Problem("Unexpected Mail folder or message identifier")
    return str(value)


def folder_list(rows):
    # The folder table is normally flat. Some versions also nest rows or child IDs.
    if not isinstance(rows, list) or not rows:
        raise Problem("Mail did not return its folder list")
    folders = {}
    pending = list(rows)
    while pending:
        f = pending.pop()
        if isinstance(f, dict):
            folders[_identifier(f.get("fid"))] = f
            children = f.get("subfolder") or []
            if not isinstance(children, list):
                raise Problem("Unexpected Mail subfolder list")
            pending.extend(children)
        else:
            fid = _identifier(f)
            folders.setdefault(fid, {"fid": fid})
    return folders.values()


def messages(api, config, fid, *, expected=None):
    first, seen = 0, set()
    while True:
        page = model(
            api,
            config,
            "messages",
            {"current_folder": fid, "first": first, "count": 100, "threaded": False},
        )
        if not isinstance(page, dict):
            raise Problem("Mail did not return a message list")
        details = page.get("details", {})
        if not isinstance(details, dict):
            raise Problem("Unexpected Mail page details")
        more = details.get("has-more")
        if more not in (None, True, 1, "1", "true", False, 0, "0", "false"):
            raise Problem("Unexpected Mail pagination flag")
        if (
            "message" not in page
            and more in (False, 0, "0", "false")
            and str(expected) == str(first)
        ):
            # Some empty folders omit the array. Only accept this if both
            # the inventory and the final-page flag confirm the count.
            break
        rows = page.get("message")
        if not isinstance(rows, list):
            raise Problem("Mail did not return a message list")
        if not rows:
            if more in (True, 1, "1", "true"):
                raise Problem("Mail folder ended before its reported last page")
            break
        ids = {_identifier(i.get("mid")) for i in rows if isinstance(i, dict)}
        if ids & seen or len(ids) != len(rows):
            raise Problem("Mail repeated entries before the folder was complete")
        yield from rows
        seen.update(ids)
        first += len(rows)
        if more in (False, 0, "0", "false") or more is None and len(rows) < 100:
            break


def mail_text(part):
    try:
        text = part.get_content()
    except (LookupError, UnicodeError):
        text = (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace")
    if part.get_content_type() == "text/html":
        doc = BeautifulSoup(text, "html.parser")
        for tag in doc(["style", "script"]):
            tag.decompose()
        links = [
            a.get("href")
            for a in doc.select("a[href]")
            if str(a.get("href")).startswith("https://")
        ]
        return doc.get_text("\n", strip=True) + "\n" + "\n".join(dict.fromkeys(links))
    return str(text)


def import_message(scan, scope, folder, item, raw, state=""):
    mid = str(item["mid"])
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    if not any(
        msg.get(h)
        for h in ("From", "To", "Subject", "Message-ID", "Date", "MIME-Version")
    ):
        raise Problem("Yandex returned an unexpected EML response")
    subject = str(msg.get("Subject") or item.get("subject") or "(no subject)")
    url = "https://mail.yandex.ru/#message/" + mid
    sender = str(msg.get("From") or "")
    text = []
    headers = {
        k: str(msg[k])
        for k in (
            "From",
            "To",
            "Cc",
            "Reply-To",
            "Date",
            "Message-ID",
            "In-Reply-To",
            "References",
        )
        if msg[k]
    }
    # One-time sign-in codes and password-reset links have no archival use.
    auth_notice = _auth_notice(subject, item)
    for n, part in enumerate(msg.walk()):
        if part.is_multipart():
            continue
        name = part.get_filename()
        content = part.get_content_type()
        if (
            name
            or part.get_content_disposition() == "attachment"
            or part.get_content_maintype() not in ("text", "multipart")
        ):
            if not auth_notice:
                data = part.get_payload(decode=True) or b""
                attachment(
                    scan,
                    scope,
                    f"{mid}/part/{n}",
                    hashlib.sha256(data).hexdigest(),
                    name or f"inline-{n}",
                    url,
                    lambda blob=data: blob,
                    channel=folder,
                    parent=mid,
                    mime=content,
                )
        elif not auth_notice:
            text.append(mail_text(part))
    if auth_notice:
        subject = "Sign-in notification"
        text = [REDACTED]
    scan.put(
        scope,
        mid,
        "email",
        subject,
        render(headers) + "\n" + "\n".join(dict.fromkeys(text)),
        url,
        channel=folder,
        author=sender,
        parent=str(item.get("tid", "")),
        published=(item.get("date") or {}).get("iso"),
        state=state,
        version=str(item.get("size", "")),
    )


def _batches(rows):
    # Bound SQL variables and buffered provider metadata even for huge folders.
    batch = []
    try:
        for item in rows:
            batch.append(item)
            if len(batch) == 100:
                yield batch
                batch = []
    except SessionExpired:
        raise
    except Problem:
        # Keep the already validated rows of a short page if the next one is
        # malformed. Re-raise so the folder is never purged on partial data.
        if batch:
            yield batch
        raise
    if batch:
        yield batch


def _complete_ids(scan, scope, rows):
    keys = [str(r["mid"]) for r in rows]
    marks = ",".join("?" for _ in keys)
    return {
        r[0]
        for r in scan.db.execute(
            f"""SELECT r.key FROM records r
                WHERE r.source='mail' AND r.scope=? AND r.key IN ({marks})
                AND r.kind='email' AND NOT {RETRYABLE_RECORD}
                AND NOT EXISTS (
                    SELECT 1 FROM records f INDEXED BY by_parent
                    WHERE f.source='mail' AND f.parent=r.key AND f.scope=r.scope
                    AND f.kind='attachment' AND f.coverage IN ('unavailable','pending')
                )""",
            (scope, *keys),
        )
    }


def _cached_letter(scan, scope, mid, size):
    if not size or not scan.cached(scope, mid, size):
        return False
    parts = scan.db.execute(
        f"""SELECT id,key,title,version,{CACHED_EXTRACTION} FROM records INDEXED BY by_parent
            WHERE source='mail' AND scope=? AND parent=? AND kind='attachment'""",
        (scope, mid),
    ).fetchall()
    for part in parts:
        if not reuse_on_sync(part, part["title"], scan.content, legacy_native=True):
            return False
        if not original_path(scan.archive, "mail", scope, part["key"], part["version"]):
            return False
    scan.retain(scope, *(part["id"] for part in parts))
    return True


def _read_eml(api, path):
    return read_response(api.request("GET", path, stream=True))


def _deliveries(scan, scope, rows, base, full, ahead):
    def prepare(job):
        item, path = job
        # Only prefetch ordinary, small messages. The file reader's hard
        # streaming byte limit still applies regardless of advertised size.
        size = str(item.get("size", ""))
        if (
            path
            and size.isascii()
            and size.isdigit()
            and len(size) <= 8
            and 0 < int(size) <= 4 * 1024 * 1024
        ):
            return ahead(path)
        return None

    for batch in _batches(rows):
        cached = _complete_ids(scan, scope, batch) if scan.new_only else set()
        jobs = []
        for item in batch:
            mid = str(item["mid"])
            skip = mid in cached or (
                not scan.new_only
                and not full
                and _cached_letter(scan, scope, mid, item.get("size"))
            )
            path = None if skip else base + quote(mid, safe="") + "/yandex_email.eml"
            jobs.append((item, path))
        yield from pairs(jobs, prepare)


def _save_preview(scan, scope, folder, item, state):
    mid = str(item["mid"])
    if scan.db.execute(
        "SELECT 1 FROM records WHERE source='mail' AND scope=? AND key=? AND coverage='text'",
        (scope, mid),
    ).fetchone():
        return
    subject = item.get("subject") or "(no subject)"
    redact = _auth_notice(subject, item)
    scan.put(
        scope,
        mid,
        "email",
        "Sign-in notification" if redact else subject,
        REDACTED if redact else item.get("firstline", ""),
        "https://mail.yandex.ru/#message/" + mid,
        channel=folder,
        coverage="partial",
        parent=str(item.get("tid", "")),
        state=state,
        published=(item.get("date") or {}).get("iso"),
    )


def _read_folder(scan, api, scope, info, jobs):
    previous = scan.problem_count
    folder = str(info.get("name") or info["fid"])
    state = (
        "own"
        if info.get("symbol") in {"sent", "draft", "drafts", "spam", "trash"}
        else ""
    )
    expected = int(info.get("count") or 0)
    if expected < 0:
        raise Problem("Unexpected Mail folder count")
    count = 0
    for (item, path), pending in track("emails", jobs, total=expected):
        count += 1
        if not path:
            continue
        with scan.guard(scope + "/" + str(item["mid"])):
            try:
                raw = pending.result() if pending is not None else _read_eml(api, path)
                import_message(scan, scope, folder, item, raw, state)
            except (SessionExpired, sqlite3.Error):
                raise
            except Exception:
                _save_preview(scan, scope, folder, item, state)
                raise
    if count < expected:
        scan.issue(
            scope,
            "Fewer individual messages were returned than the folder count. Refresh to reconcile",
        )
    if previous == scan.problem_count:
        scan.complete(scope)


def sync(scan, creds, full=False):
    api = Api(BASE["mail"], creds)
    try:
        config, docs = bootstrap(api)
        prefix = next(
            (
                d["api"]["message-source"]
                for d in docs
                if isinstance(d.get("api"), dict) and d["api"].get("message-source")
            ),
            None,
        )
        if not prefix:
            raise Problem("Mail did not advertise its EML download route")
        directories = {
            str(f["fid"]): f
            for f in folder_list(model(api, config, "folders", {})["folder"])
        }
        base = prefix.rstrip("/") + "/" + quote(str(config["uid"]), safe="") + "/"
        with read_ahead(lambda: Api(BASE["mail"], creds), fetch=_read_eml) as ahead:
            for fid, info in track("folders", directories.items()):
                scope = "folder/" + fid
                with scan.guard(scope):
                    rows = messages(api, config, fid, expected=info.get("count"))
                    jobs = _deliveries(scan, scope, rows, base, full, ahead)
                    _read_folder(scan, api, scope, info, jobs)
        if not scan.problem_count and not getattr(scan, "new_only", False):
            active = {"folder/" + fid for fid in directories}
            for (scope,) in list(
                scan.db.execute(
                    "SELECT DISTINCT scope FROM records WHERE source='mail'"
                )
            ):
                if scope not in active:
                    scan.complete(scope)
    finally:
        api.http.close()
