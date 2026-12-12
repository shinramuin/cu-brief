"""Queryable SQLite archive. Full scans reconcile removals after a clean traversal."""

import os
import re
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .common import SOURCES, Problem, clean, now, reason, safe_url, stamp
from .sync_modes import RETRYABLE_RECORD, known


def home():
    base = os.getenv("XDG_DATA_HOME")
    if not base:
        if os.name == "nt":
            base = os.environ["LOCALAPPDATA"]
        elif sys.platform == "darwin":
            base = Path.home() / "Library/Application Support"
        else:
            base = Path.home() / ".local/share"
    return Path(os.getenv("CU_BRIEF_HOME", Path(base) / "cu-brief")).expanduser()


EMPTY_ATTACHMENT_TEXT = (
    "coverage='text' AND body='' AND kind IN ('attachment','linked attachment')"
)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS records(
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, scope TEXT NOT NULL, key TEXT NOT NULL,
 kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, url TEXT NOT NULL,
 channel TEXT NOT NULL, author TEXT NOT NULL, parent TEXT NOT NULL,
 published TEXT NOT NULL, due TEXT NOT NULL, state TEXT NOT NULL, coverage TEXT NOT NULL,
 version TEXT NOT NULL, seen TEXT NOT NULL, UNIQUE(source,scope,key)
);
-- Preserve stable external citations without rewriting legacy records or the FTS index.
-- Only deletions need to persist a high water mark.
CREATE TABLE IF NOT EXISTS retired_record_id(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), highest INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS remember_retired_id AFTER DELETE ON records BEGIN
 INSERT INTO retired_record_id VALUES(1,old.id)
 ON CONFLICT(singleton) DO UPDATE SET highest=excluded.highest WHERE excluded.highest>highest;
END;
CREATE INDEX IF NOT EXISTS by_parent ON records(source,parent,scope);
CREATE INDEX IF NOT EXISTS by_mail_key ON records(key) WHERE source='mail';
CREATE INDEX IF NOT EXISTS by_scope ON records(source,scope,seen);
CREATE INDEX IF NOT EXISTS by_due ON records(due);
CREATE INDEX IF NOT EXISTS by_kind_published ON records(kind,published,state);
CREATE INDEX IF NOT EXISTS by_incomplete_source ON records(source) WHERE coverage NOT IN ('text','directory');
CREATE INDEX IF NOT EXISTS by_empty_attachment_text ON records(source) WHERE {EMPTY_ATTACHMENT_TEXT};
CREATE VIRTUAL TABLE IF NOT EXISTS idx USING fts5(title, body, channel, author, content='records',content_rowid='id');
CREATE TRIGGER IF NOT EXISTS ins AFTER INSERT ON records BEGIN
 INSERT INTO idx(rowid,title,body,channel,author) VALUES(new.id,new.title,new.body,new.channel,new.author); END;
CREATE TRIGGER IF NOT EXISTS del AFTER DELETE ON records BEGIN
 INSERT INTO idx(idx,rowid,title,body,channel,author) VALUES('delete',old.id,old.title,old.body,old.channel,old.author); END;
CREATE TRIGGER IF NOT EXISTS edits AFTER UPDATE OF title,body,channel,author ON records
WHEN (old.title,old.body,old.channel,old.author) IS NOT (new.title,new.body,new.channel,new.author) BEGIN
 INSERT INTO idx(idx,rowid,title,body,channel,author) VALUES('delete',old.id,old.title,old.body,old.channel,old.author);
 INSERT INTO idx(rowid,title,body,channel,author) VALUES(new.id,new.title,new.body,new.channel,new.author); END;
CREATE TABLE IF NOT EXISTS runs(source TEXT PRIMARY KEY,started TEXT,result TEXT,success TEXT,detail TEXT);
CREATE TABLE IF NOT EXISTS issues(source TEXT,scope TEXT,detail TEXT,PRIMARY KEY(source,scope,detail));
CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY, joined INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS scans(source TEXT,scope TEXT,cursor TEXT,last_full TEXT,PRIMARY KEY(source,scope));
CREATE TABLE IF NOT EXISTS new_entry_cursors(source TEXT,scope TEXT,cursor TEXT,PRIMARY KEY(source,scope));
"""
COLUMNS = """r.id,r.source,r.scope,r.kind,r.channel,r.author,r.parent,r.key,r.title,r.url,r.published,r.due,r.state,r.coverage"""
# Remote bulk file jobs require a known membership. Unknown scopes can still be
# read locally, for example after an explicit single-thread import.
TIME_MEMBER_RECORD = "(r.source!='time' OR EXISTS(SELECT 1 FROM channels c WHERE c.id=r.scope AND c.joined=1))"
VISIBLE_RECORD = "(r.source!='time' OR NOT EXISTS(SELECT 1 FROM channels c WHERE c.id=r.scope AND c.joined=0))"
VISIBLE_ISSUE = """(i.source!='time' OR NOT EXISTS(SELECT 1 FROM channels c
    WHERE c.id=substr(i.scope,1,instr(i.scope || '/','/')-1) AND c.joined=0))"""


class Archive:
    def __init__(self, path=None, readonly=False):
        folder = Path(path) if path else home()
        self.folder = folder
        if readonly:
            db_path = folder / "archive.sqlite3"
            if not db_path.is_file():
                raise Problem("Archive not initialized. Run cu-brief sync first")
            self.db = sqlite3.connect(
                db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15
            )
            self.db.row_factory = sqlite3.Row
            # A single CLI/MCP response must see one snapshot across all its queries.
            self.db.execute("BEGIN")
            return
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.db = sqlite3.connect(
            folder / "archive.sqlite3", timeout=120, isolation_level=None
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    @classmethod
    def for_query(cls):
        """Keep first-run initialization, then avoid schema writes on ordinary reads."""
        path = home() / "archive.sqlite3"
        return cls(readonly=path.is_file() and path.stat().st_size > 0)

    def start(self, source, *, new_only=False, content=None):
        self.db.execute(
            """INSERT INTO runs VALUES(?,?,'running','','')
          ON CONFLICT(source) DO UPDATE SET started=excluded.started,result='running',detail=''""",
            (source, now()),
        )
        self.db.commit()
        scan = Scan(self, source)
        if not new_only:
            # Keep previous gaps visible during a long scan and on an aborted traversal.
            scan.previous_issues = {
                (r[0], r[1])
                for r in self.db.execute(
                    "SELECT scope,detail FROM issues WHERE source=?", (source,)
                )
            }
        scan.new_only = new_only
        scan.content = content
        return scan

    def status(self):
        output = {}
        for src in SOURCES:
            row = self.db.execute(
                "SELECT started,result,success,detail FROM runs WHERE source=?", (src,)
            ).fetchone()
            status = dict(row) if row else {"result": "never synced", "success": ""}
            status["completed_scopes"] = self.db.execute(
                f"""SELECT COUNT(*) FROM scans r WHERE r.source=?
                AND {TIME_MEMBER_RECORD}""",
                (src,),
            ).fetchone()[0]
            if src == "time":
                status["discovered_channels"] = self.db.execute(
                    "SELECT COUNT(*) FROM channels WHERE joined=1"
                ).fetchone()[0]
            status["records"] = self.db.execute(
                f"SELECT count(*) FROM records r WHERE r.source=? AND {VISIBLE_RECORD}",
                (src,),
            ).fetchone()[0]
            status["files_needing_extraction"] = self.db.execute(
                f"""SELECT count(*) FROM records r WHERE r.source=? AND {VISIBLE_RECORD}
                    AND r.coverage NOT IN ('text','directory')""",
                (src,),
            ).fetchone()[0]
            status["issues"] = [
                dict(r)
                for r in self.db.execute(
                    f"SELECT i.scope,i.detail FROM issues i WHERE i.source=? AND {VISIBLE_ISSUE}",
                    (src,),
                )
            ]
            output[src] = status
        return output

    def search(self, query="", source="", channel="", offset=0, limit=30):
        conditions, args = [VISIBLE_RECORD], []
        table = "records r"
        sort = "r.published DESC,r.id"
        if query.strip():
            tokens = re.findall(r"[^\W_]+", query, re.UNICODE)
            if not tokens:
                return []
            terms = " AND ".join('"' + t + '"*' for t in tokens)
            table += " JOIN idx ON idx.rowid=r.id"
            conditions.append("idx MATCH ?")
            args.append(terms)
            sort = "bm25(idx),r.id"
        for key, value in (("source", source), ("channel", channel)):
            if value:
                conditions.append("r." + key + "=?")
                args.append(value)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        query_sql = f"SELECT {COLUMNS},substr(r.body,1,600) AS excerpt FROM {table}{where} ORDER BY {sort} LIMIT ? OFFSET ?"
        return [
            dict(r)
            for r in self.db.execute(
                query_sql, (*args, min(max(1, limit), 200), max(0, offset))
            )
        ]

    def read(self, record_id, offset=0, length=20000):
        row = self.db.execute(
            f"""SELECT {COLUMNS},substr(r.body,?,?) AS text,length(r.body) AS total_chars
                                   FROM records r WHERE r.id=?""",
            (1 + max(0, offset), min(max(1, length), 50000), record_id),
        ).fetchone()
        return dict(row) if row else None

    def related(self, record_id, offset=0, limit=40):
        src = self.db.execute(
            "SELECT source,scope,key,parent FROM records WHERE id=?", (record_id,)
        ).fetchone()
        if not src:
            return []
        source, scope, key, parent = src
        # A mail thread can cross folders. Other sources stay in the same scope.
        scope_filter = "" if source == "mail" else "AND scope=:scope"
        # Separate parent and key probes. An OR here scans the entire channel.
        return [
            dict(r)
            for r in self.db.execute(
                f"""SELECT {COLUMNS},substr(r.body,1,400) excerpt FROM records r
                    WHERE r.id!=:id AND r.id IN (
                        SELECT id FROM records WHERE source=:source {scope_filter}
                            AND parent IN (:key, :parent)
                        UNION ALL
                        SELECT id FROM records WHERE source=:source {scope_filter}
                            AND key=:parent
                    )
                    ORDER BY r.published,r.id LIMIT :limit OFFSET :offset""",
                {
                    "source": source,
                    "scope": scope,
                    "id": record_id,
                    "key": key,
                    "parent": parent or None,
                    "limit": max(1, min(200, limit)),
                    "offset": max(0, offset),
                },
            )
        ]


class Scan:
    def __init__(self, archive, source):
        self.archive = archive
        self.db = archive.db
        self.source = source
        self.tag = uuid.uuid4().hex
        self.problem_count = 0
        self.previous_issues = set()
        self.on_record = None
        self.content = (
            None  # Explicit desktop/CLI profile, or the reader's existing default.
        )
        self.new_only = False

    def issue(self, scope, detail):
        self.problem_count += 1
        self.previous_issues.discard((str(scope), detail))
        self.db.execute(
            "INSERT OR IGNORE INTO issues VALUES(?,?,?)", (self.source, scope, detail)
        )

    @contextmanager
    def guard(self, scope):
        try:
            yield
        except sqlite3.Error:
            # A broken archive must abort the run, including further network reads.
            raise
        except Exception as exc:  # noqa: BLE001 - isolate individual source scopes
            self.issue(scope, reason(exc))

    def put(
        self,
        scope,
        key,
        kind,
        title,
        body="",
        url="",
        *,
        channel="",
        author="",
        parent="",
        published="",
        due="",
        state="",
        coverage="text",
        version="",
    ):
        if known(self, scope, key):
            return
        if (
            self.content
            and kind in ("attachment", "linked attachment")
            and coverage in ("unavailable", "unparsed")
        ):
            kept = self.db.execute(
                """UPDATE records SET seen=? WHERE source=? AND scope=? AND key=? AND version=?
                   AND coverage IN ('text','partial','deferred','original')""",
                (self.tag, self.source, str(scope), str(key), str(version)),
            )
            if kept.rowcount:
                self.issue(
                    scope,
                    "Could not upgrade attachment extraction; kept the previously indexed version.",
                )
                return
        write = self.db.execute(
            f"""INSERT INTO records AS r(id,source,scope,key,kind,title,body,url,channel,author,parent,
             published,due,state,coverage,version,seen) VALUES(
             max(coalesce((SELECT max(id) FROM records),0),
                 coalesce((SELECT highest FROM retired_record_id),0))+1,
             ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
             ON CONFLICT(source,scope,key) DO UPDATE SET
             kind=excluded.kind,title=excluded.title,body=excluded.body,url=excluded.url,
             channel=excluded.channel,author=excluded.author,parent=excluded.parent,published=excluded.published,
             due=excluded.due,state=excluded.state,coverage=excluded.coverage,version=excluded.version,seen=excluded.seen
             WHERE NOT ? OR {RETRYABLE_RECORD}""",
            (
                self.source,
                str(scope),
                str(key),
                kind,
                clean(title),
                clean(body),
                safe_url(url),
                clean(channel),
                clean(author),
                str(parent),
                stamp(published),
                stamp(due),
                str(state),
                coverage,
                str(version),
                self.tag,
                self.new_only,
            ),
        )

        if write.rowcount and self.on_record:
            self.on_record()

    def cached(self, scope, key, version):
        cur = self.db.execute(
            """UPDATE records SET seen=? WHERE source=? AND scope=? AND key=?
              AND version=? AND coverage='text'""",
            (self.tag, self.source, scope, key, str(version)),
        )
        if cur.rowcount and self.on_record:
            self.on_record()
        return cur.rowcount > 0

    def checkpoint(self, scope, force=False):
        row = self.db.execute(
            "SELECT cursor,last_full FROM scans WHERE source=? AND scope=?",
            (self.source, scope),
        ).fetchone()
        if self.new_only:
            append = self.db.execute(
                "SELECT cursor FROM new_entry_cursors WHERE source=? AND scope=?",
                (self.source, scope),
            ).fetchone()
            # Time and Telegram both use increasing decimal cursors. A later
            # ordinary sync may have advanced past our last append-only run.
            values = [int(r[0]) for r in (row, append) if r and r[0]]
            return str(max(values)) if values else None
        expired = (datetime.now(UTC) - timedelta(days=7)).isoformat()
        return None if force or not row or row[1] < expired else row[0]

    def complete(self, scope, cursor="", full=True):
        if self.new_only:
            if cursor != "":
                self.db.execute(
                    "INSERT OR REPLACE INTO new_entry_cursors VALUES(?,?,?)",
                    (self.source, scope, str(cursor)),
                )
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if full:
                if self.source == "yandex":
                    prefix = f"ics/{scope}/"
                    self.db.execute(
                        "DELETE FROM new_entry_cursors WHERE source='yandex' AND substr(scope,1,length(?))=?",
                        (prefix, prefix),
                    )
                self.db.execute(
                    "DELETE FROM records WHERE source=? AND scope=? AND seen!=? AND kind!='linked attachment'",
                    (self.source, scope, self.tag),
                )
            self.db.execute(
                """INSERT INTO scans VALUES(?,?,?,?) ON CONFLICT(source,scope) DO UPDATE SET
                 cursor=excluded.cursor,last_full=CASE WHEN excluded.last_full='' THEN scans.last_full ELSE excluded.last_full END""",
                (self.source, scope, str(cursor), now() if full else ""),
            )

    def finish(self, error=""):
        # Publish the terminal status and its coverage changes as one snapshot.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return self._record_result(error)

    def _record_result(self, error):
        if error:
            self.issue("account", error)
        elif self.previous_issues:
            self.db.executemany(
                "DELETE FROM issues WHERE source=? AND scope=? AND detail=?",
                (
                    (self.source, scope, detail)
                    for scope, detail in self.previous_issues
                    # A partial traversal cannot vouch for unvisited scopes.
                    if not self.problem_count or scope == "account"
                ),
            )
        # An append-only run leaves historical gaps intact. Its result describes
        # the entries checked in this run, including any recurring issue it observed.
        n = (
            self.problem_count
            if self.new_only
            else self.db.execute(
                f"SELECT count(*) FROM issues i WHERE i.source=? AND {VISIBLE_ISSUE}",
                (self.source,),
            ).fetchone()[0]
        )
        if self.new_only and not n:
            self.db.execute(
                "DELETE FROM issues WHERE source=? AND scope='account'", (self.source,)
            )
        self.db.execute(
            """UPDATE runs SET result=?,detail=?,success=CASE WHEN ?=0 THEN ? ELSE success END WHERE source=?""",
            (
                "failed" if error else "partial" if n else "ok",
                error or (f"{n} coverage issue(s)" if n else ""),
                n,
                now(),
                self.source,
            ),
        )
        return not n
