"""Time's Mattermost v4 reader. Reads history without joining or marking chats read."""

import re
import time
from datetime import datetime
from urllib.parse import quote

from ..sync_modes import known
from ..archive import Scan
from ..common import Api, Problem, TIME, render, stamp
from ..extract import attachment

ROOT = "/api/v4"
PAGE = 200


def discover(api, user, teams, scan):
    channels = {}

    def merge(rows, joined=True):
        if not isinstance(rows, list):
            raise Problem("Unexpected channel list")
        for ch in rows:
            channels.setdefault(ch["id"], dict(ch, joined=joined))

    try:
        merge(api.json(f"{ROOT}/users/{user}/channels", include_deleted="true"))
    except Problem:
        for team in teams:
            with scan.guard("memberships/" + team["id"]):
                merge(
                    api.json(
                        f"{ROOT}/users/{user}/teams/{team['id']}/channels",
                        include_deleted="true",
                    )
                )
        if not teams:
            raise
    for team in teams:
        with scan.guard("directory/" + team["id"]):
            page, seen = 0, set()
            while True:
                rows = api.json(
                    f"{ROOT}/teams/{team['id']}/channels", page=page, per_page=PAGE
                )
                if not rows:
                    break
                ids = {c["id"] for c in rows}
                if not ids - seen:
                    raise Problem("Public channel directory repeated a page")
                seen.update(ids)
                merge(rows, joined=False)
                if len(rows) < PAGE:
                    break
                page += 1
    return channels.values()


def history(api, cid, cursor, *, new_only=False):
    path = f"{ROOT}/channels/{cid}/posts"
    if cursor:
        batch = api.json(
            path, since=max(1, int(cursor) - 1000), collapsedThreads="false"
        )
        if not isinstance(batch.get("posts"), dict):
            raise Problem("Unexpected Time post list")
        # A saturated 'since' response has no continuation token. Reconcile from the head.
        if (
            len(batch["posts"]) < 1000
            and not batch.get("has_next")
            and not batch.get("next_post_id")
        ):
            yield batch["posts"], False
            return
        if new_only:
            # Include updated threads from the capped response, then page across
            # the creation-time boundary to catch all new posts.
            yield batch["posts"], False
    before, visited = "", set()
    while True:
        params = {"per_page": PAGE, "collapsedThreads": "false"}
        if before:
            params["before"] = before
        batch = api.json(path, **params)
        order, posts = batch["order"], batch["posts"]
        yield posts, not (new_only and cursor)
        if not order:
            break
        if (
            new_only
            and cursor
            and 0 < int(posts[order[-1]].get("create_at") or 0) < int(cursor) - 1000
        ):
            break
        before = order[-1]
        if before in visited:
            raise Problem("Time history cursor repeated")
        visited.add(before)


def _authors(api, me):
    authors = {me["id"]: me["username"]}

    def author(uid):
        if uid and uid not in authors:
            try:
                authors[uid] = api.json(ROOT + "/users/" + quote(uid, safe=""))[
                    "username"
                ]
            except Problem:
                authors[uid] = uid
        return authors.get(uid, "")

    return author


def _store_post(scan, api, me, author, cid, name, page, pid, p):
    url = f"{page}/pl/{pid}"
    if not known(scan, cid, pid):
        text = p.get("message", "")
        extras = {
            k: p[k] for k in ("type", "props", "metadata", "hashtags") if p.get(k)
        }
        sender = author(p.get("user_id"))
        scan.put(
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
    infos = {x["id"]: x for x in (p.get("metadata") or {}).get("files", [])}
    for fid in set(p.get("file_ids") or []) | set(infos):
        if known(scan, cid, pid + "/file/" + fid):
            continue
        info = infos.get(fid)
        if not info:
            try:
                info = api.json(f"{ROOT}/files/{fid}/info")
            except Problem as exc:
                scan.put(
                    cid,
                    pid + "/file/" + fid,
                    "attachment",
                    "Time attachment",
                    str(exc),
                    url,
                    parent=pid,
                    channel=name,
                    coverage="unparsed",
                )
                continue
        attachment(
            scan,
            cid,
            pid + "/file/" + fid,
            info.get("update_at", fid),
            info.get("name", fid),
            url,
            lambda f=fid: api.request("GET", f"{ROOT}/files/{f}", stream=True),
            channel=name,
            parent=pid,
            mime=info.get("mime_type", ""),
        )


def sync(scan, creds, full=False, only_channels=None):
    api = Api(TIME, creds)
    try:
        me = api.json(ROOT + "/users/me")
        teams = api.json(ROOT + "/users/me/teams")
        team_names = {t["id"]: t["name"] for t in teams}
        author = _authors(api, me)

        channels = discover(api, me["id"], teams, scan)
        if getattr(scan, "new_only", False):
            # Deliver active conversations first. Older threads can receive new
            # replies, so the activity hint never excludes a channel.
            channels = sorted(
                channels, key=lambda ch: ch.get("last_post_at") or 0, reverse=True
            )
        with scan.db:
            scan.db.execute("BEGIN IMMEDIATE")
            scan.db.executemany(
                "INSERT OR REPLACE INTO channels VALUES(?,?)",
                [(c["id"], int(c["joined"])) for c in channels],
            )
        for ch in channels:
            if only_channels is not None and ch["id"] not in only_channels:
                continue
            cid = ch["id"]
            before_issues = scan.problem_count
            with scan.guard(cid):
                name = ch.get("display_name") or ch.get("name") or cid
                if ch.get("type") == "D":
                    name = "DM · " + ", ".join(
                        author(x) for x in ch["name"].split("__") if x != me["id"]
                    )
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
                old = scan.checkpoint(cid, full)
                boundary = int(time.time() * 1000)
                all_posts = old is None
                roots = set()
                for batch, is_full in history(
                    api, cid, old, new_only=getattr(scan, "new_only", False)
                ):
                    all_posts = is_full
                    posts = dict(batch)
                    for pid, p in batch.items():
                        if (
                            p.get("reply_count")
                            and not p.get("root_id")
                            and pid not in roots
                        ):
                            with scan.guard(cid + "/thread/" + pid):
                                thread = api.json(
                                    f"{ROOT}/posts/{pid}/thread",
                                    collapsedThreads="false",
                                )
                                posts.update(thread["posts"])
                                roots.add(pid)
                    for pid, p in posts.items():
                        if p.get("delete_at"):
                            if not getattr(scan, "new_only", False):
                                scan.db.execute(
                                    "DELETE FROM records WHERE source='time' AND scope=? AND (key=? OR parent=?)",
                                    (cid, pid, pid),
                                )
                            continue
                        _store_post(scan, api, me, author, cid, name, page, pid, p)
                    scan.db.commit()
                if scan.problem_count == before_issues:
                    scan.complete(cid, boundary, full=all_posts)
                    if not getattr(scan, "new_only", False):
                        scan.db.execute(
                            "DELETE FROM issues WHERE source='time' AND (scope=? OR scope LIKE ?)",
                            (cid, cid + "/%"),
                        )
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
        root = anchor.get("root_id") or post_id
        cid = anchor.get("channel_id", "")
        if (
            anchor.get("id") != post_id
            or not re.fullmatch(r"[a-z0-9]{26}", root)
            or not re.fullmatch(r"[a-z0-9]{26}", cid)
        ):
            raise Problem("Unexpected Time post identity")
        thread = api.json(f"{ROOT}/posts/{root}/thread", collapsedThreads="false")
        posts = thread.get("posts")
        if (
            not isinstance(posts, dict)
            or root not in posts
            or post_id not in posts
            or len(posts) > 500
            or thread.get("has_next")
        ):
            raise Problem(
                "Time thread is incomplete or exceeds the targeted import limit"
            )
        count = 0
        for pid, p in posts.items():
            if (
                not re.fullmatch(r"[a-z0-9]{26}", pid)
                or p.get("id") != pid
                or p.get("channel_id") != cid
                or (p.get("root_id") or pid) != root
            ):
                raise Problem("Unexpected post in Time thread")
            ids = set(p.get("file_ids") or []) | {
                f["id"] for f in (p.get("metadata") or {}).get("files", [])
            }
            if any(not re.fullmatch(r"[a-z0-9]{26}", fid) for fid in ids):
                raise Problem("Unexpected Time attachment ID")
            count += len(ids)
        if count > 256:
            raise Problem("Time thread exceeds the targeted attachment limit")

        ch = api.json(f"{ROOT}/channels/{cid}")
        team = (
            api.json(f"{ROOT}/teams/{ch['team_id']}")["name"]
            if ch.get("team_id")
            else "_redirect"
        )
        me = api.json(ROOT + "/users/me")
        author = _authors(api, me)
        name = ch.get("display_name") or ch.get("name") or cid
        if ch.get("type") == "D":
            name = "DM · " + ", ".join(
                author(uid) for uid in ch["name"].split("__") if uid != me["id"]
            )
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
