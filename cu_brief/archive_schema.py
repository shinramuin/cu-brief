"""Install the archive schema and resume missing indexes on the next writable open."""

import sqlite3
import time

from .changes import CHANGE_SCHEMA, ensure_tracking
from .file_filters import FILE_KINDS, ensure_name_index, has_name_index
from .progress import checkpoint, interruptible

EMPTY_ATTACHMENT_TEXT = (
    "coverage='text' AND body='' AND kind IN ('attachment','linked attachment')"
)

# These rows cannot be excluded from a briefing by a published-date range.
# Keep the query and its partial index on exactly the same predicate.
MESSAGE_KINDS = "('message','reply','comment','email')"
ATTENTION_EXCEPTION = f"""kind IN {MESSAGE_KINDS} AND state!='own' AND (
    state!='' OR (published!='' AND
      published NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'))"""

_BASE = f"""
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
CREATE TABLE IF NOT EXISTS lms_deadlines(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), checked TEXT NOT NULL, total INTEGER NOT NULL,
 changed INTEGER NOT NULL, missing INTEGER NOT NULL, pending INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS lms_score_gaps(
 scope TEXT PRIMARY KEY, reason TEXT NOT NULL CHECK(reason IN ('unavailable','not_listed'))
);
CREATE TABLE IF NOT EXISTS handlog_file_retries(
 version TEXT PRIMARY KEY, code INTEGER NOT NULL, retry_after INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS time_file_retries(
 record_id INTEGER PRIMARY KEY, code INTEGER NOT NULL, retry_after INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS linked_file_retries(
 source TEXT NOT NULL, version TEXT NOT NULL, code INTEGER NOT NULL, retry_after INTEGER NOT NULL,
 PRIMARY KEY(source,version)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY, joined INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS time_authors(
 digest BLOB PRIMARY KEY, username TEXT NOT NULL, checked INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scans(source TEXT,scope TEXT,cursor TEXT,last_full TEXT,PRIMARY KEY(source,scope));
CREATE TABLE IF NOT EXISTS new_entry_cursors(source TEXT,scope TEXT,cursor TEXT,PRIMARY KEY(source,scope));
{CHANGE_SCHEMA}
"""

# Each index can require a scan of the existing archive. Keep independent
# autocommit statements so a stopped upgrade reuses every completed index.
_INDEXES = {
    "by_parent": "(source,parent,scope)",
    "by_mail_key": "(key) WHERE source='mail'",
    "by_scope": "(source,scope,seen)",
    "by_due": "(due)",
    # SQLite appends rowid (= id) as the chronological search tie-breaker.
    "by_recent": "(published DESC)",
    "by_source_recent": "(source,published DESC)",
    "by_chat_post": "(scope,published DESC,id DESC) WHERE source='time' AND kind IN ('message','reply')",
    # Desktop browsing includes undated records in descending id order.
    "by_source_id": "(source)",
    "by_file_version": f"(source,scope,key,version,kind) WHERE kind IN {FILE_KINDS}",
    # A single LMS file can appear on both an exercise and its personal task.
    "by_lms_file": "(substr(key,-38),version) WHERE source='lms' AND kind='attachment'",
    "by_kind_published": "(kind,published,state)",
    "by_attention_exception": f"(kind,state,published) WHERE {ATTENTION_EXCEPTION}",
    "by_incomplete_source": "(source) WHERE coverage NOT IN ('text','directory')",
    "by_empty_attachment_text": f"(source) WHERE {EMPTY_ATTACHMENT_TEXT}",
    "by_missing_attachment": "(source,scope,key) WHERE kind='attachment' AND coverage='unavailable'",
}


def _install(db, step):
    if step == "base":
        db.executescript(_BASE)
        ensure_tracking(db)
    elif step == "file_names":
        ensure_name_index(db)
    else:
        db.execute(f"CREATE INDEX IF NOT EXISTS {step} ON records{_INDEXES[step]}")


def _prepare(db, prepare, wait_ms):
    installed = {
        name
        for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE tbl_name='records' AND type IN ('table','index')"
        )
    }
    pending = [name for name in _INDEXES if name not in installed]
    if not has_name_index(db):
        pending.append("file_names")
    # Keep fresh and up-to-date archives quiet. Never send DB identifiers.
    report = (
        prepare
        and pending
        and "records" in installed
        and db.execute("SELECT 1 FROM records LIMIT 1").fetchone()
    )

    def publish(completed, *, waiting=False):
        if report:
            info = {"completed": completed, "total": len(pending)}
            if waiting:
                info["waiting"] = True
            prepare({"preparing": info})

    publish(0)
    for completed, step in enumerate(["base", *pending]):
        deadline = time.monotonic() + wait_ms / 1000
        waiting = False
        while True:
            checkpoint()
            try:
                _install(db, step)
                break
            except sqlite3.OperationalError as exc:
                # SQLite's VM progress callback doesn't run inside busy waits.
                # Only retry this idempotent step, within the original timeout.
                if (
                    getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY
                    or db.in_transaction
                    or time.monotonic() >= deadline
                ):
                    raise
                if not waiting:
                    publish(max(completed - 1, 0), waiting=True)
                    waiting = True
        if completed or waiting:
            publish(completed)


def initialize(db, prepare=None):
    """Only writers prepare the archive. Existing readers keep their snapshot."""
    with interruptible(db):
        wait_ms = db.execute("PRAGMA busy_timeout").fetchone()[0] if prepare else 0
        if wait_ms <= 250:
            _prepare(db, prepare, 0)
            return
        # A local Stop should not have to wait out another source's writer.
        db.execute("PRAGMA busy_timeout=250")
        try:
            _prepare(db, prepare, wait_ms)
        finally:
            db.execute(f"PRAGMA busy_timeout={wait_ms}")
