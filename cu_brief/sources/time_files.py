"""Recover removed Time attachments independently of channel history."""

import re
import time
from collections import defaultdict

MISSING = (404, 410)
DAY = 86400
ID = re.compile(r"[a-z0-9]{26}")


class FileGaps:
    """Owned by the regular Time importer. Never used by a concurrent pass."""

    def __init__(self, scan, *, full):
        self.scan = scan
        self.pending = defaultdict(lambda: defaultdict(dict))
        self.attempted = set()
        self.remaining = 16
        if full:
            return
        # The earlier reader saved HTTP errors as attachment bodies. Include
        # those rows on the first pass, without scanning large message bodies.
        for r in scan.db.execute(
            """SELECT r.scope,r.key,r.parent,coalesce(f.retry_after,0) deadline
               FROM records r INDEXED BY by_missing_attachment
               JOIN channels c ON c.id=r.scope AND c.joined=1
               LEFT JOIN time_file_retries f ON f.record_id=r.id
               WHERE r.source='time' AND r.kind='attachment' AND r.coverage='unavailable'
                 AND (f.record_id IS NOT NULL OR (
                   (r.body LIKE '%Source returned HTTP 404' OR r.body LIKE '%Source returned HTTP 410')
                   AND EXISTS (SELECT 1 FROM issues i WHERE i.source='time'
                               AND i.scope=r.scope||'/file/'||r.key AND i.detail=r.body)))
                 AND EXISTS (SELECT 1 FROM records p WHERE p.source='time' AND p.scope=r.scope
                             AND p.key=r.parent AND p.kind IN ('message','reply'))
               ORDER BY deadline,r.id"""
        ):
            pid, _, fid = r["key"].partition("/file/")
            if r["parent"] == pid and all(
                ID.fullmatch(v) for v in (r["scope"], pid, fid)
            ):
                self.pending[r["scope"]][pid][fid] = r["deadline"]

    def skip(self, cid, pid, fid):
        deadline = self.pending.get(cid, {}).get(pid, {}).pop(fid, 0)
        if self.scan.new_only and deadline > time.time():
            self.attempted.add((cid, pid, fid))
        return (cid, pid, fid) in self.attempted

    def observed(self, cid, pid):
        # A returned post no longer references these files. Cancel downloads
        # without rewriting historical records on an append-only refresh.
        for fid in self.pending.get(cid, {}).pop(pid, {}):
            key = pid + "/file/" + fid
            self.scan.db.execute(
                """DELETE FROM time_file_retries WHERE record_id IN
                   (SELECT id FROM records WHERE source='time' AND scope=? AND key=?)""",
                (cid, key),
            )
            self.scan.db.execute(
                "DELETE FROM issues WHERE source='time' AND scope=?",
                (f"{cid}/file/{key}",),
            )

    def due(self, cid):
        # Bound additional lookups across the entire pass. Files referenced
        # by a returned post are handled normally, outside this budget.
        now = time.time()
        due = []
        for pid, files in self.pending.pop(cid, {}).items():
            for fid, at in files.items():
                if self.remaining and at <= now:
                    due.append((pid, fid))
                    self.remaining -= 1
        return due

    def defer(self, cid, pid, fid, code, info, name, url):
        if not all(ID.fullmatch(v) for v in (cid, pid, fid)):
            return False
        key = pid + "/file/" + fid
        db = self.scan.db
        prior = db.execute(
            """SELECT id,coverage FROM records WHERE source='time' AND scope=? AND key=?""",
            (cid, key),
        ).fetchone()
        if prior and prior["coverage"] not in ("unavailable", "pending"):
            # Never overwrite previously saved evidence with a download error.
            return False
        self.attempted.add((cid, pid, fid))
        if not prior or prior["coverage"] == "pending":
            self.scan.put(
                cid,
                key,
                "attachment",
                info.get("name") or "Time attachment",
                f"Time file unavailable (HTTP {code}).",
                url,
                channel=name,
                parent=pid,
                coverage="unavailable",
                version=info.get("update_at") or "",
            )
        elif not self.scan.new_only:
            db.execute(
                "UPDATE records SET seen=? WHERE id=?", (self.scan.tag, prior["id"])
            )
        db.execute(
            """INSERT OR REPLACE INTO time_file_retries
               SELECT id,?,? FROM records WHERE source='time' AND scope=? AND key=?
                 AND kind='attachment' AND coverage='unavailable'""",
            (code, int(time.time()) + DAY, cid, key),
        )
        db.execute(
            "DELETE FROM issues WHERE source='time' AND scope=?", (f"{cid}/file/{key}",)
        )
        return True

    def prune(self):
        self.scan.db.execute(
            """DELETE FROM time_file_retries AS f WHERE NOT EXISTS (
                 SELECT 1 FROM records WHERE id=f.record_id AND source='time'
                 AND kind='attachment' AND coverage='unavailable')"""
        )
