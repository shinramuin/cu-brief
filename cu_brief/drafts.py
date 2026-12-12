"""Private, immutable agent drafts. Delivery always goes through native human review."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import uuid
from contextlib import closing, contextmanager
from email.errors import HeaderParseError
from email.headerregistry import Address
from pathlib import Path

from requests.adapters import HTTPAdapter

from .archive import Archive, home
from .auth import credentials
from .common import TIME, Api, Problem

CHANNEL_ID = re.compile(r"[a-z0-9]{26}")
# Keep recipient lines and the exact message legible in the confirmation window.
UNSAFE = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)


def text(value, limit, multiline=False):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or UNSAFE.search(value)
    ):
        raise Problem("Empty, too long or unsupported text in draft")
    if not multiline and ("\n" in value or "\t" in value):
        raise Problem("Expected a single line")
    return value


@contextmanager
def database():
    folder = home()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "message-drafts.sqlite3"
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS drafts (
            id TEXT PRIMARY KEY, source TEXT NOT NULL, target TEXT NOT NULL,
            destination TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending', receipt TEXT NOT NULL DEFAULT '')""")
        yield db


def save(source, target, destination, subject, body):
    body = text(body, 4000 if source == "time" else 16000, multiline=True)
    key = uuid.uuid4().hex
    with database() as db:
        db.execute(
            "INSERT INTO drafts(id,source,target,destination,subject,body) VALUES(?,?,?,?,?,?)",
            (key, source, target, destination, subject, body),
        )
    return {
        "id": key,
        "status": "pending",
        "destination": destination,
        "review": "CU Brief → Sources → Agent drafts",
    }


def record(record_id, source, kind):
    archive = Archive(readonly=True)
    with closing(archive.db):
        r = archive.db.execute(
            "SELECT scope,key,title,channel FROM records WHERE id=? AND source=? AND kind=?",
            (record_id, source, kind),
        ).fetchone()
        if not r:
            raise Problem("Choose the archive record for the exact destination")
        if (
            source == "time"
            and not archive.db.execute(
                "SELECT 1 FROM channels WHERE id=? AND joined=1", (r["scope"],)
            ).fetchone()
        ):
            raise Problem("Choose a joined Time conversation")
        return r


def prepare_time_message(channel_record_id: int, body: str):
    """Prepare a local draft for a joined Time channel or DM. Use its channel record ID. The student reviews it in the desktop app."""
    r = record(channel_record_id, "time", "channel")
    if r["key"] != "channel" or not CHANNEL_ID.fullmatch(r["scope"]):
        raise Problem("Invalid Time channel identity")
    return save("time", r["scope"], text(r["title"], 500), "", body)


def prepare_lms_comment(assignment_record_id: int, body: str):
    """Prepare a local comment draft for an archived LMS assignment. Sending is unavailable."""
    r = record(assignment_record_id, "lms", "assignment")
    if r["key"] != "task" or not re.fullmatch(r"task/[0-9]+", r["scope"]):
        raise Problem("Invalid LMS task identity")
    return save(
        "lms", r["scope"], text(f"{r['channel']} · {r['title']}", 1500), "", body
    )


def prepare_yandex_email(recipients: list[str], subject: str, body: str):
    """Prepare a local Yandex email draft with explicit To addresses and subject. Sending is unavailable."""
    if not isinstance(recipients, list) or not 1 <= len(recipients) <= 25:
        raise Problem("Supply 1–25 explicit email addresses")
    for value in recipients:
        text(value, 254)
        try:
            address = Address(addr_spec=value)
        except (ValueError, HeaderParseError):
            raise Problem("Invalid email address") from None
        if not address.domain or address.addr_spec != value:
            raise Problem("Supply plain email addresses")
    target = ", ".join(recipients)
    return save("mail", target, target, text(subject, 250), body)


def pending():
    with database() as db:
        return [
            dict(r)
            for r in db.execute(
                """SELECT id,source,destination,subject,state FROM drafts
               WHERE state IN ('pending','sending','unconfirmed','rejected') ORDER BY rowid DESC"""
            )
        ]


def get(key):
    with database() as db:
        r = db.execute("SELECT * FROM drafts WHERE id=?", (key,)).fetchone()
        if not r:
            raise Problem("Unknown draft")
        return dict(r)


def transition(draft, state, receipt=""):
    with database() as db:
        # Bind the click to every reviewed field, even if another window acted
        # on this draft or another local process changed the stored payload.
        fields = ("id", "state", "source", "target", "destination", "subject", "body")
        match_review = " WHERE " + " AND ".join(f"{field}=?" for field in fields)
        reviewed = tuple(draft[field] for field in fields)
        if state == "discarded":
            result = db.execute("DELETE FROM drafts" + match_review, reviewed)
        else:
            result = db.execute(
                "UPDATE drafts SET state=?,receipt=?" + match_review,
                (state, receipt, *reviewed),
            )
        if not result.rowcount:
            raise Problem("This draft has changed or was already handled")


@contextmanager
def time_account():
    creds = credentials("time")
    if creds["base"] != TIME:
        raise Problem("Unexpected Time account origin")
    api = Api(TIME, creds)
    # A transport-level retry after a broken connection could duplicate a post.
    api.http.mount("https://", HTTPAdapter(max_retries=0))
    with closing(api.http):
        yield api


def live_destination(api, cid):
    if not CHANNEL_ID.fullmatch(cid):
        raise Problem("Invalid Time channel ID")
    me = api.json("/api/v4/users/me")
    uid = me.get("id", "")
    if not CHANNEL_ID.fullmatch(uid):
        raise Problem("Time sign-in required")
    ch = api.json(f"/api/v4/channels/{cid}")
    member = api.json(f"/api/v4/channels/{cid}/members/{uid}")
    if (
        ch.get("id") != cid
        or ch.get("delete_at")
        or member.get("user_id") != uid
        or member.get("channel_id") != cid
    ):
        raise Problem("Time conversation is unavailable")
    kind = ch.get("type")
    identities = [uid, cid, kind]
    if kind in ("D", "G"):
        members = api.json(f"/api/v4/channels/{cid}/members", page=0, per_page=200)
        if not isinstance(members, list) or not 1 <= len(members) < 200:
            raise Problem("Could not verify Time participants")
        ids = sorted({m["user_id"] for m in members})
        if uid not in ids or any(not CHANNEL_ID.fullmatch(i) for i in ids):
            raise Problem("Could not verify Time participants")
        identities.extend(ids)
        names = []
        for i in ids:
            user = me if i == uid else api.json("/api/v4/users/" + i)
            if user.get("id") != i:
                raise Problem("Could not verify Time participant")
            names.append("@" + text(user["username"], 100))
        destination = ("DM" if kind == "D" else "Group DM") + " · " + ", ".join(names)
    elif kind in ("O", "P"):
        tid = ch.get("team_id", "")
        if not CHANNEL_ID.fullmatch(tid):
            raise Problem("Could not verify Time team")
        team = api.json("/api/v4/teams/" + tid)
        if team.get("id") != tid:
            raise Problem("Could not verify Time team")
        identities.append(tid)
        destination = f"{text(team['display_name'], 250)} · {text(ch['display_name'], 250)} (#{text(ch['name'], 100)})"
    else:
        raise Problem("Unknown conversation type")
    return {
        "sender": "@" + text(me["username"], 100),
        "destination": destination,
        "identity": "/".join(identities),
    }


def time_preview(draft):
    with time_account() as api:
        return live_destination(api, draft["target"])


class BeforeSend(Problem):
    """The provider was never asked to send the message."""


class Rejected(Problem):
    """The provider explicitly rejected the request."""


def post_time(draft, preview):
    posting = False
    try:
        with time_account() as api:
            if live_destination(api, draft["target"]) != preview:
                raise BeforeSend("The sender or conversation changed. Review again.")
            headers = {"X-Requested-With": "XMLHttpRequest", "Origin": TIME}
            for pair in api.http.headers.get("Cookie", "").split(";"):
                name, _, value = pair.strip().partition("=")
                if name == "MMCSRF" and value:
                    headers["X-CSRF-Token"] = value
            payload = {"channel_id": draft["target"], "message": draft["body"]}
            posting = True
            with api.http.post(
                TIME + "/api/v4/posts",
                json=payload,
                headers=headers,
                allow_redirects=False,
                timeout=(10, 30),
            ) as response:
                if response.status_code in (400, 401, 403, 404, 413, 429):
                    raise Rejected("Time rejected the request")
                if response.status_code != 201:
                    raise Problem("No delivery receipt from Time")
                receipt = response.json()
                if (
                    not CHANNEL_ID.fullmatch(receipt.get("id", ""))
                    or receipt.get("channel_id") != draft["target"]
                    or receipt.get("message") != draft["body"]
                    or receipt.get("user_id") != preview["identity"].split("/")[0]
                ):
                    raise Problem("Unverified delivery receipt")
                return receipt["id"]
    except Exception as exc:
        if not posting:
            raise BeforeSend(
                "Time account or destination could not be verified"
            ) from exc
        raise


def dialog(preview):
    launcher = Path(__file__).resolve().parents[1] / "apps/desktop/launch"
    executable = os.getenv("CU_BRIEF_DESKTOP") or shutil.which("cu-brief-desktop")
    if not executable and os.name != "nt" and launcher.is_file():
        executable = str(launcher)
    if not executable:
        raise Problem("Install the CU Brief native desktop app to review drafts")
    result = subprocess.run(
        [executable, "--confirm-draft"],
        input=json.dumps(preview, ensure_ascii=False),
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise Problem("Could not open the native review window")
    return result.stdout.strip()


def review(key):
    draft = get(key)
    if draft["state"] in ("sent", "discarded"):
        raise Problem("This draft was already handled")
    preview = None
    status = draft["state"]
    if status == "pending" and draft["source"] == "time":
        try:
            preview = time_preview(draft)
        except Exception:  # noqa: BLE001 - disable sending on any failed identity check
            status = "offline"
    elif status == "pending":
        status = "unavailable"
    choice = dialog(
        {
            **draft,
            "status": status,
            "sender": (preview or {}).get("sender", ""),
            "live_destination": (preview or {}).get("destination", ""),
        }
    )
    if choice == "discard" and draft["state"] != "sending":
        transition(draft, "discarded")
        return {"status": "discarded"}
    if choice != "send":
        return {"status": "closed"}
    if not preview or draft["source"] != "time" or draft["state"] != "pending":
        raise Problem("Sending is unavailable")
    transition(draft, "sending")
    claimed = {**draft, "state": "sending"}
    try:
        receipt = post_time(draft, preview)
    except BeforeSend:
        transition(claimed, "pending")
        return {"status": "changed"}
    except Rejected:
        transition(claimed, "rejected")
        return {"status": "rejected"}
    except Exception:  # noqa: BLE001 - delivery is uncertain, never auto-retry
        transition(claimed, "unconfirmed")
        return {"status": "unconfirmed"}
    transition(claimed, "sent", receipt)
    return {"status": "sent", "receipt": receipt}
