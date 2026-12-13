"""Local changes to current records. Never infer arrival from a provider date."""

from datetime import UTC, datetime

from .common import SOURCES, Problem

# Keep one marker per visible type of content, including older rows first
# edited after upgrade. Membership remains a read-time check. Do not copy
# text or retain any previous versions in the marker table.
_CONTENT = """('assignment','message','reply','comment','email','attachment',
 'archived attachment','linked attachment','event','calendar task',
 'handbook article','material','lesson','theme','course')"""
_NOW = "CAST(strftime('%s','now') AS INTEGER)"
CHANGE_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS change_tracking(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), started_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS record_changes(
 record_id INTEGER PRIMARY KEY, source TEXT NOT NULL, changed_at INTEGER NOT NULL,
 reason TEXT NOT NULL
);
-- record_id is the implicit rowid tie-breaker in both indexes.
CREATE INDEX IF NOT EXISTS by_change ON record_changes(changed_at);
CREATE INDEX IF NOT EXISTS by_source_change ON record_changes(source,changed_at);
CREATE TRIGGER IF NOT EXISTS record_change_added AFTER INSERT ON records
WHEN new.kind IN {_CONTENT} BEGIN
 INSERT INTO record_changes VALUES(new.id,new.source,{_NOW},'added');
END;
CREATE TRIGGER IF NOT EXISTS record_change_edited
AFTER UPDATE OF kind,title,body,due,state ON records
WHEN (old.kind,old.title,old.body,old.due,old.state)
  IS NOT (new.kind,new.title,new.body,new.due,new.state)
 AND new.kind IN {_CONTENT} BEGIN
 INSERT INTO record_changes VALUES(new.id,new.source,{_NOW},
 CASE WHEN old.due IS NOT new.due THEN 'date'
      WHEN old.state IS NOT new.state AND new.kind IN ('assignment','event','calendar task')
        THEN 'status'
      ELSE 'updated' END)
 ON CONFLICT(record_id) DO UPDATE SET changed_at=excluded.changed_at, reason=excluded.reason;
END;
CREATE TRIGGER IF NOT EXISTS record_change_retired AFTER UPDATE OF kind ON records
WHEN old.kind IS NOT new.kind AND new.kind NOT IN {_CONTENT} BEGIN
 DELETE FROM record_changes WHERE record_id=new.id;
END;
CREATE TRIGGER IF NOT EXISTS record_change_deleted AFTER DELETE ON records BEGIN
 DELETE FROM record_changes WHERE record_id=old.id;
END;
"""


def ensure_tracking(db):
    # Even INSERT OR IGNORE requests the writer lock. Check the singleton
    # first so an existing archive can open during another source's commit.
    # OR IGNORE still handles two processes initializing at the same time.
    if db.execute("SELECT 1 FROM change_tracking WHERE singleton=1").fetchone() is None:
        db.execute(f"INSERT OR IGNORE INTO change_tracking VALUES(1,{_NOW})")


def _iso(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def recent_changes(archive, *, hours=24, source="", offset=0, limit=20):
    """Return one latest local change per record, including edits to old content."""
    from .archive import COLUMNS, VISIBLE_RECORD

    if (
        source not in ("", *SOURCES)
        or type(hours) is not int
        or not 1 <= hours <= 720
        or type(limit) is not int
        or not 1 <= limit <= 50
        or type(offset) is not int
        or not 0 <= offset < 2**63
    ):
        raise Problem("Invalid change window, source or page")
    result = {
        "hours": hours,
        "tracking_started_at": None,
        "items": [],
        "next_offset": None,
    }
    db = archive.db
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='change_tracking'"
    ).fetchone():
        return result
    start, now = db.execute(
        f"SELECT started_at,{_NOW} FROM change_tracking WHERE singleton=1"
    ).fetchone()
    result["tracking_started_at"] = _iso(start)
    conditions = ["c.changed_at BETWEEN ? AND ?", VISIBLE_RECORD]
    args = [now - hours * 3600, now]
    if source:
        conditions.append("c.source=?")
        args.append(source)
    rows = db.execute(
        f"""SELECT {COLUMNS},substr(r.body,1,400) AS excerpt,
            c.changed_at, c.reason AS change
            FROM record_changes c CROSS JOIN records r ON r.id=c.record_id
            WHERE {" AND ".join(conditions)}
            ORDER BY c.changed_at DESC,c.record_id DESC LIMIT ? OFFSET ?""",
        (*args, limit + 1, offset),
    )
    for row in rows:
        if len(result["items"]) == limit:
            result["next_offset"] = offset + limit
            break
        result["items"].append(dict(row) | {"changed_at": _iso(row["changed_at"])})
    return result
