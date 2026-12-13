"""Time's Mattermost v4 reader. Reads history without joining or marking chats read."""

import re
import time
from contextlib import closing
from datetime import datetime
from urllib.parse import quote

from requests import RequestException

from ..archive import Scan
from ..common import (
    TIME,
    Api,
    HttpProblem,
    Problem,
    SessionExpired,
    reason,
    render,
    stamp,
)
from ..extract import attachment
from ..progress import track
from ..read_ahead import pairs, read_ahead
from ..sync_modes import known, known_keys
from .time_authors import Authors
from .time_files import MISSING, FileGaps
from .time_history import (
    ROOT,
    channel_page,
    history,
    valid_order,
    valid_post,
    with_replies,
)


def discover(api, user):
    """Use the account's memberships, including chats hidden from the sidebar."""
    rows = api.json(f"{ROOT}/users/{user}/channels", include_deleted="true")
    if not isinstance(rows, list):
        raise Problem("Unexpected Time membership list")
    unique = {}
    for ch in rows:
        if (
            not isinstance(ch, dict)
            or not isinstance(ch.get("id"), str)
            or not ch["id"].strip()
            or not isinstance(ch.get("name"), str)
            or not ch["name"].strip()
            or ch.get("type") not in ("O", "P", "D", "G")
            or type(ch.get("delete_at", 0)) is not int
            or ch.get("delete_at", 0) < 0
        ):
            raise Problem("Unexpected Time membership list")
        previous = unique.get(ch["id"])
        if previous and (
            previous["type"] != ch["type"]
            or bool(previous.get("delete_at")) != bool(ch.get("delete_at"))
        ):
            raise Problem("Conflicting Time membership list")
        unique[ch["id"]] = ch
    return [
        ch
        for ch in unique.values()
        if ch["type"] in ("D", "G") or not ch.get("delete_at")
    ]


def _update_memberships(db, channels):
    """Reconcile the validated snapshot atomically, touching only real changes."""
    incoming = {c["id"] for c in channels}
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = {
            row[0] for row in db.execute("SELECT id FROM channels WHERE joined=1")
        }
        if left := current - incoming:
            db.executemany(
                "UPDATE channels SET joined=0 WHERE id=?", ((cid,) for cid in left)
            )
        if joined := incoming - current:
            db.executemany(
                "INSERT INTO channels VALUES(?,1) ON CONFLICT(id) DO UPDATE SET joined=1",
                ((cid,) for cid in joined),
            )


def _channel_reads(scan, channels, creds):
    """At most one extra channel read in flight. All database work stays on the caller."""
    if not scan.new_only or isinstance(scan, RecentTimeScan):
        # A concurrent history import already has another session open.
        for channel in channels:
            yield channel, None
        return
    with read_ahead(lambda: Api(TIME, creds)) as start:

        def prepare(channel):
            cid = channel["id"]
            cursor = scan.checkpoint(cid)
            # An arrival during either read must be visible next time.
            boundary = int(time.time() * 1000)
            return cursor, boundary, channel_page(start, cid, cursor)

        yield from pairs(channels, prepare)


def _authors(api, me, *, ahead=None, **options):
    def path(uid):
        return ROOT + "/users/" + quote(uid, safe="")

    return Authors(
        me,
        lambda uid: api.json(path(uid)),
        prepare=(lambda uid: ahead(path(uid))) if ahead else None,
        **options,
    )


def _channel_name(ch, me, author, *, scan=None):
    if ch.get("type") != "D":
        return ch.get("display_name") or ch.get("name") or ch["id"]
    if scan is not None and scan.new_only:
        # The stored channel identity is immutable on an append-only pass.
        # Sender names for new messages are still resolved by _authors.
        row = scan.db.execute(
            """SELECT title FROM records WHERE source='time' AND scope=?
               AND key='channel' AND kind='channel'""",
            (ch["id"],),
        ).fetchone()
        if row and row[0].startswith("DM · "):
            return row[0]
    return "DM · " + ", ".join(
        author(uid) for uid in ch["name"].split("__") if uid != me["id"]
    )


class _Messages:
    """Buffer prepared message rows only. Never hold a lock across HTTP or file work."""

    def __init__(self, scan, cid, posts):
        self.scan = scan
        self.indexed = known_keys(scan, cid, posts)
        self.pending = []

    def put(self, *args, **fields):
        if isinstance(self.scan, _ThreadScan):
            # A concurrent reader has its own transaction and marker rules.
            self.scan.put(*args, **fields)
            return
        self.scan.put(*args, **fields, message_batch=self.pending)
        if len(self.pending) >= 64:
            self.flush()

    def flush(self):
        if not self.pending:
            return
        batch, self.pending = self.pending, []
        self.scan.write_messages(batch)


def _store_post(
    scan, api, me, author, cid, name, page, pid, p, gaps=None, *, messages=None
):
    url = f"{page}/pl/{pid}"
    indexed = pid in messages.indexed if messages is not None else known(scan, cid, pid)
    if not indexed:
        text = p.get("message", "")
        extras = {
            k: p[k] for k in ("type", "props", "metadata", "hashtags") if p.get(k)
        }
        sender = author(p.get("user_id"))
        (messages or scan).put(
            cid,
            pid,
            "reply" if p.get("root_id") else "message",
            text.split("\n")[0][:160] or name,
            text + "\n" + render(extras),
            url,
            channel=name,
            author=sender,
            parent=p.get("root_id", ""),
            published=stamp(p.get("create_at")),
            state="own" if p.get("user_id") == me["id"] else "",
        )
    details = (p.get("metadata") or {}).get("files")
    if not p.get("file_ids") and not details:
        return
    infos = {x["id"]: x for x in (details or ())}
    files = set(p.get("file_ids") or ()) | infos.keys()
    if files and messages:
        messages.flush()
    for fid in files:
        if gaps is not None and gaps.skip(cid, pid, fid):
            continue
        _store_file(scan, api, cid, name, url, pid, fid, infos.get(fid), gaps)


def _store_file(scan, api, cid, name, url, pid, fid, info, gaps, *, repair=False):
    key = pid + "/file/" + fid
    if known(scan, cid, key):
        return
    try:
        if not info:
            info = api.json(f"{ROOT}/files/{fid}/info")
        if (
            not isinstance(info, dict)
            or info.get("id", fid) != fid
            or info.get("post_id") not in (None, "", pid)
            or (repair and (info.get("id") != fid or info.get("post_id") != pid))
        ):
            raise Problem("Unexpected Time file identity")
        attachment(
            scan,
            cid,
            key,
            info.get("update_at", fid),
            info.get("name", fid),
            url,
            lambda: api.request("GET", f"{ROOT}/files/{fid}", stream=True),
            channel=name,
            parent=pid,
            mime=info.get("mime_type", ""),
            raise_http=MISSING if gaps is not None else (),
        )
    except SessionExpired:
        raise
    except (Problem, RequestException) as exc:
        if (
            gaps is not None
            and isinstance(exc, HttpProblem)
            and exc.status in MISSING
            and gaps.defer(cid, pid, fid, exc.status, info or {}, name, url)
        ):
            return
        detail = reason(exc)
        scan.issue(f"{cid}/file/{key}", detail)
        if not scan.db.execute(
            "SELECT 1 FROM records WHERE source='time' AND scope=? AND key=?",
            (cid, key),
        ).fetchone():
            scan.put(
                cid,
                key,
                "attachment",
                "Time attachment",
                detail,
                url,
                parent=pid,
                channel=name,
                coverage="unavailable",
            )


def _read_channel(
    scan, api, me, author, team_names, ch, ahead, full, gaps, *, prepare=None
):
    cid = ch["id"]
    before_issues = scan.problem_count
    name = _channel_name(ch, me, author, scan=scan)
    team = team_names.get(
        ch.get("team_id"), next(iter(team_names.values()), "_redirect")
    )
    page = TIME + "/" + quote(team, safe="")
    if not known(scan, cid, "channel"):
        scan.put(
            cid,
            "channel",
            "channel",
            name,
            render(ch),
            page + "/channels/" + quote(ch["name"], safe=""),
            channel=name,
        )
    if ahead is None:
        old = scan.checkpoint(cid, full)
        boundary = int(time.time() * 1000)
        pending = None
    else:
        old, boundary, pending = ahead
    all_posts = old is None
    roots = set()
    for batch, is_full in history(
        api, cid, old, new_only=scan.new_only, pending=pending
    ):
        all_posts = is_full
        posts = with_replies(scan, api, cid, batch, roots, prepare)
        messages = _Messages(scan, cid, posts)
        try:
            for pid, p in author.posts(posts):
                if p.get("delete_at"):
                    messages.flush()
                    if not scan.new_only:
                        scan.db.execute(
                            "DELETE FROM records WHERE source='time' AND scope=? AND (key=? OR parent=?)",
                            (cid, pid, pid),
                        )
                else:
                    _store_post(
                        scan,
                        api,
                        me,
                        author,
                        cid,
                        name,
                        page,
                        pid,
                        p,
                        gaps,
                        messages=messages,
                    )
                if gaps is not None:
                    gaps.observed(cid, pid)
        finally:
            # A later profile lookup may fail. Keep the posts already parsed,
            # without advancing the channel cursor for an incomplete page.
            messages.flush()
    if gaps is not None and not all_posts and scan.problem_count == before_issues:
        for pid, fid in gaps.due(cid):
            _store_file(
                scan,
                api,
                cid,
                name,
                f"{page}/pl/{pid}",
                pid,
                fid,
                None,
                gaps,
                repair=True,
            )
    if scan.problem_count == before_issues:
        scan.complete(cid, boundary, full=all_posts)
        if not scan.new_only:
            scan.db.execute(
                "DELETE FROM issues WHERE source='time' AND (scope=? OR scope LIKE ?)",
                (cid, cid + "/%"),
            )


def sync(scan, creds, full=False, only_channels=None):
    api = Api(TIME, creds)
    try:
        me = api.json(ROOT + "/users/me")
        teams = api.json(ROOT + "/users/me/teams")
        team_names = {t["id"]: t["name"] for t in teams}
        channels = discover(api, me["id"])
        if getattr(scan, "new_only", False):
            # Deliver active conversations first. Older threads can receive new
            # replies, so the activity hint never excludes a channel.
            channels = sorted(
                channels, key=lambda ch: ch.get("last_post_at") or 0, reverse=True
            )
        _update_memberships(scan.db, channels)
        if only_channels is not None:
            channels = [ch for ch in channels if ch["id"] in only_channels]
        gaps = None if isinstance(scan, _ThreadScan) else FileGaps(scan, full=full)
        with (
            closing(_channel_reads(scan, channels, creds)) as updates,
            read_ahead(lambda: Api(TIME, creds)) as prepare,
        ):
            # Incremental imports reserve the second client for channel reads.
            # History shares it between thread and author reads, in that order.
            history_read = None if scan.new_only else prepare
            author = _authors(
                api,
                me,
                db=scan.db,
                reuse=scan.new_only and not full,
                ahead=history_read,
            )
            for ch, ahead in track("chats", updates, total=len(channels)):
                cid = ch["id"]
                with scan.guard(cid):
                    _read_channel(
                        scan,
                        api,
                        me,
                        author,
                        team_names,
                        ch,
                        ahead,
                        full,
                        gaps,
                        prepare=history_read,
                    )
        if gaps is not None:
            gaps.prune()
        author.flush()
    finally:
        api.http.close()


class _ThreadScan(Scan):
    """Update one record without moving another reader's full-scan marker."""

    def put(self, scope, key, kind, title, *args, **kwargs):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT seen,coverage FROM records WHERE source='time' AND scope=? AND key=?",
                (scope, key),
            ).fetchone()
            if (
                row
                and kind == "attachment"
                and kwargs.get("coverage") == "unparsed"
                and row["coverage"] == "text"
            ):
                return
            if row is None:
                row = self.db.execute(
                    "SELECT seen FROM records WHERE source='time' AND scope=? AND key='channel'",
                    (scope,),
                ).fetchone()
            self.tag = row["seen"] if row else ""
            super().put(scope, key, kind, title, *args, **kwargs)

    def cached(self, scope, key, version):
        return (
            self.db.execute(
                "SELECT 1 FROM records WHERE source='time' AND scope=? AND key=? AND version=? AND coverage='text'",
                (scope, key, str(version)),
            ).fetchone()
            is not None
        )

    def issue(self, scope, detail):
        self.problem_count += 1


class RecentTimeScan(_ThreadScan):
    """Append recent posts during a history import using the channel's existing seen marker."""

    during_history = True

    @classmethod
    def during_import(cls, archive, content):
        run = archive.db.execute(
            "SELECT started FROM runs WHERE source='time' AND result='running'"
        ).fetchone()
        if not run:
            return None
        scan = cls(archive, "time")
        scan.new_only = True
        scan.content = content
        scan.started_ms = int(datetime.fromisoformat(run["started"]).timestamp() * 1000)
        return scan

    def checkpoint(self, scope, force=False):
        normal = super().checkpoint(scope)
        recent = super().checkpoint("recent/" + scope)
        boundaries = [int(cursor) for cursor in (normal, recent) if cursor]
        # A channel without a history cursor may still have years left to import.
        # Limit this pass to arrivals during that import and leave its cursor alone.
        return str(max(boundaries) if boundaries else self.started_ms)

    def complete(self, scope, cursor="", full=True):
        super().complete("recent/" + scope, cursor, full=False)

    def finish(self, error=""):
        # The regular reader owns the source's running status and coverage issues.
        return not error and self.problem_count == 0


def refresh_thread(archive, creds, post_id):
    """Import a single accessible thread, with no global sync or history cursor changes."""
    if not re.fullmatch(r"[a-z0-9]{26}", post_id):
        raise Problem("Invalid Time post ID")
    api = Api(TIME, creds)
    try:
        anchor = api.json(f"{ROOT}/posts/{post_id}")
        if not isinstance(anchor, dict):
            raise Problem("Unexpected Time post identity")
        root = anchor.get("root_id") or post_id
        cid = anchor.get("channel_id", "")
        if (
            anchor.get("id") != post_id
            or not isinstance(root, str)
            or not isinstance(cid, str)
            or not re.fullmatch(r"[a-z0-9]{26}", root)
            or not re.fullmatch(r"[a-z0-9]{26}", cid)
        ):
            raise Problem("Unexpected Time post identity")
        thread = api.json(f"{ROOT}/posts/{root}/thread", collapsedThreads="false")
        posts = thread.get("posts") if isinstance(thread, dict) else None
        if (
            not isinstance(posts, dict)
            or root not in posts
            or post_id not in posts
            or len(posts) > 500
            or not valid_order(thread, posts)
            or thread.get("has_next")
            or thread.get("next_post_id")
        ):
            raise Problem(
                "Time thread is incomplete or exceeds the targeted import limit"
            )
        count = 0
        for pid, p in posts.items():
            if (
                not valid_post(pid, p, cid)
                or not re.fullmatch(r"[a-z0-9]{26}", pid)
                or p.get("id") != pid
                or p.get("channel_id") != cid
                or (p.get("root_id") or pid) != root
            ):
                raise Problem("Unexpected post in Time thread")
            ids = set(p.get("file_ids") or []) | {
                f["id"] for f in ((p.get("metadata") or {}).get("files") or ())
            }
            if any(not re.fullmatch(r"[a-z0-9]{26}", fid) for fid in ids):
                raise Problem("Unexpected Time attachment ID")
            count += len(ids)
        if count > 256:
            raise Problem("Time thread exceeds the targeted attachment limit")
        if posts[root].get("reply_count", 0) > sum(
            pid != root and not p.get("delete_at") for pid, p in posts.items()
        ):
            raise Problem("Time returned an incomplete thread")

        ch = api.json(f"{ROOT}/channels/{cid}")
        if not isinstance(ch, dict) or ch.get("id", cid) != cid:
            raise Problem("Unexpected Time channel identity")
        team = (
            api.json(f"{ROOT}/teams/{ch['team_id']}")["name"]
            if ch.get("team_id")
            else "_redirect"
        )
        me = api.json(ROOT + "/users/me")
        author = _authors(api, me)
        name = _channel_name(ch, me, author)
        page = TIME + "/" + quote(team, safe="")
        scan = _ThreadScan(archive, "time")
        live = {pid: p for pid, p in posts.items() if not p.get("delete_at")}
        for pid, p in live.items():
            _store_post(scan, api, me, author, cid, name, page, pid, p)
        return {
            "root": root,
            "scope": cid,
            "posts": len(live),
            "issues": scan.problem_count,
        }
    finally:
        api.http.close()
