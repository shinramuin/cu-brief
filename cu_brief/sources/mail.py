"""Index the university Yandex mailbox through its authenticated EML download."""

import hashlib
import re
from email import policy
from email.parser import BytesParser
from urllib.parse import quote

from bs4 import BeautifulSoup

from ..common import Api, Problem, render
from ..extract import attachment
from ..file_io import read_response
from ..library import original_path
from ..sync_modes import known, pending_downloads
from ..yandex_web import BASE, bootstrap, model


def folder_list(rows):
    # The folder table is normally flat. Some versions also nest rows or child IDs.
    folders = {}
    pending = list(rows)
    while pending:
        f = pending.pop()
        if isinstance(f, dict):
            folders[str(f["fid"])] = f
            pending.extend(f.get("subfolder") or [])
        else:
            folders.setdefault(str(f), {"fid": str(f)})
    return folders.values()


def messages(api, config, fid):
    first, seen = 0, set()
    while True:
        page = model(
            api,
            config,
            "messages",
            {"current_folder": fid, "first": first, "count": 100, "threaded": False},
        )
        rows = page.get("message", [])
        if not rows:
            if page.get("details", {}).get("has-more") in (True, 1, "1", "true"):
                raise Problem("Mail folder ended before its reported last page")
            break
        ids = {str(i["mid"]) for i in rows}
        if ids & seen or len(ids) != len(rows):
            raise Problem("Mail repeated entries before the folder was complete")
        yield from rows
        seen.update(ids)
        first += len(rows)
        more = page.get("details", {}).get("has-more")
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
    auth_notice = bool(
        re.search(
            r"(?i)(код (для )?(входа|подтверждения)|одноразов\w* (код|парол)|verification code|one.time (pass|code)|reset your password)",
            subject,
        )
    )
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
        subject = re.sub(r"\b\d{4,10}\b", "[redacted]", subject)
        text = ["Sign-in notification. Authentication details redacted."]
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
        for fid, info in directories.items():
            scope = "folder/" + fid
            with scan.guard(scope):
                previous = scan.problem_count
                folder = str(info.get("name") or fid)
                ids = set()
                for item in messages(api, config, fid):
                    mid = str(item["mid"])
                    ids.add(mid)
                    if known(scan, scope, mid) and not pending_downloads(
                        scan, scope, mid
                    ):
                        continue
                    # A folder move or a size change invalidates this copy.
                    if not full and scan.cached(scope, mid, item.get("size", "")):
                        parts = scan.db.execute(
                            "SELECT key,version,coverage FROM records WHERE source='mail' AND scope=? AND parent=? AND kind='attachment'",
                            (scope, mid),
                        )
                        if all(
                            part["coverage"] == "text"
                            and original_path(
                                scan.archive,
                                "mail",
                                scope,
                                part["key"],
                                part["version"],
                            )
                            for part in parts
                        ):
                            scan.db.execute(
                                "UPDATE records SET seen=? WHERE source='mail' AND scope=? AND parent=?",
                                (scan.tag, scope, mid),
                            )
                            continue
                    with scan.guard(scope + "/" + mid):
                        path = (
                            prefix.rstrip("/")
                            + "/"
                            + quote(str(config["uid"]), safe="")
                            + "/"
                            + quote(mid, safe="")
                            + "/yandex_email.eml"
                        )
                        url = "https://mail.yandex.ru/#message/" + mid
                        try:
                            raw = read_response(api.request("GET", path, stream=True))
                            state = (
                                "own"
                                if info.get("symbol")
                                in {"sent", "draft", "drafts", "spam", "trash"}
                                else ""
                            )
                            import_message(scan, scope, folder, item, raw, state)
                        except Exception:
                            if not scan.db.execute(
                                "SELECT 1 FROM records WHERE source='mail' AND scope=? AND key=? AND coverage='text'",
                                (scope, mid),
                            ).fetchone():
                                scan.put(
                                    scope,
                                    mid,
                                    "email",
                                    item.get("subject") or "(no subject)",
                                    item.get("firstline", ""),
                                    url,
                                    channel=folder,
                                    coverage="partial",
                                    published=(item.get("date") or {}).get("iso"),
                                )
                            raise
                if len(ids) < int(info.get("count") or 0):
                    scan.issue(
                        scope,
                        "Fewer individual messages were returned than the folder count. Refresh to reconcile",
                    )
                if previous == scan.problem_count:
                    scan.complete(scope)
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
