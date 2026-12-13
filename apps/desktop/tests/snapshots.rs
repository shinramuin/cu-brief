use cu_brief_desktop::snapshots::LoadError;
use cu_brief_desktop::{preferences::Zone, schedule::moscow, snapshots::Reader};
use rusqlite::Connection;
use std::{path::Path, sync::Arc};

const NOW: &str = "2026-12-09T12:00:00Z";

#[test]
fn malformed_file_is_reported_as_a_database_problem_and_left_intact() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("archive.sqlite3");
    let input = b"this is an unrelated text file, not a local database";
    std::fs::write(&file, input).unwrap();
    let error = Reader::default()
        .read(&file, moscow(NOW).unwrap(), Zone::Moscow)
        .unwrap_err();
    assert!(matches!(error, LoadError::InvalidArchive));
    assert_eq!(std::fs::read(&file).unwrap(), input);
    let busy = LoadError::from(rusqlite::Error::SqliteFailure(
        rusqlite::ffi::Error::new(rusqlite::ffi::SQLITE_BUSY),
        None,
    ));
    assert!(matches!(busy, LoadError::Busy));
}

fn writer(path: &Path) -> Connection {
    let db = Connection::open(path).unwrap();
    db.execute_batch(
        "PRAGMA journal_mode=WAL;
         PRAGMA wal_autocheckpoint=0;
         CREATE TABLE records(id INTEGER PRIMARY KEY, source TEXT, kind TEXT, title TEXT,
             channel TEXT, body TEXT, due TEXT, state TEXT);
         CREATE TABLE runs(source,result,started,success);
         INSERT INTO runs VALUES ('lms','ok','2026-12-09T11:00:00Z','2026-12-09T11:30:00Z');
         INSERT INTO records VALUES (1,'lms','assignment','First','Math','','2026-12-09T14:00:00Z','backlog');",
    ).unwrap();
    db
}

#[test]
fn idle_check_reuses_the_snapshot_and_notices_other_writers_even_in_wal() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("archive.sqlite3");
    let writer = writer(&path);
    let mut reader = Reader::default();
    let at = moscow(NOW).unwrap();
    let first = reader.read(&path, at, Zone::Moscow).unwrap();
    let idle = reader.read(&path, at, Zone::Moscow).unwrap();
    assert!(Arc::ptr_eq(&first.data, &idle.data));
    assert!(!idle.archive_changed);
    writer
        .execute_batch("BEGIN IMMEDIATE; UPDATE records SET title='Updated';")
        .unwrap();
    let pending = reader.read(&path, at, Zone::Moscow).unwrap();
    assert!(Arc::ptr_eq(&first.data, &pending.data));
    writer.execute_batch("COMMIT;").unwrap();
    let after = reader.read(&path, at, Zone::Moscow).unwrap();
    assert!(after.archive_changed);
    assert_eq!(after.data.deadlines[0].title, "Updated");
    assert_eq!(first.data.deadlines[0].title, "First");
    // Nothing remains pinned between ticks, even while the screen holds the old data.
    let busy: i32 = writer
        .query_row("PRAGMA wal_checkpoint(TRUNCATE)", [], |r| r.get(0))
        .unwrap();
    assert_eq!(busy, 0);
    writer
        .execute_batch("UPDATE runs SET result='failed'")
        .unwrap();
    let next = reader.read(&path, at, Zone::Moscow).unwrap();
    assert_eq!(next.data.pulls[0].result, "failed");
    assert!(next.archive_changed);
}

#[test]
fn a_deadline_zone_change_or_midnight_invalidates_even_without_a_write() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("archive.sqlite3");
    let _writer = writer(&path);
    let mut reader = Reader::default();
    let read = |r: &mut Reader, ts, zone| r.read(&path, moscow(ts).unwrap(), zone).unwrap();
    let start = read(&mut reader, NOW, Zone::Moscow);
    let at = "2026-12-09T14:00:01Z";
    let after = read(&mut reader, at, Zone::Moscow);
    assert!(!after.archive_changed);
    assert_eq!(after.data.overdue.len(), 1);
    let back = read(&mut reader, NOW, Zone::Moscow);
    assert_eq!(back.data.deadlines.len(), 1);
    let midnight = read(&mut reader, "2026-12-09T21:00:00Z", Zone::Moscow);
    assert_ne!(midnight.data.day, start.data.day);
    let utc = read(&mut reader, "2026-12-09T21:00:00Z", Zone::Utc);
    assert_eq!(utc.data.day, start.data.day);
    assert_eq!(utc.data.display_zone, Zone::Utc);
    assert!(!utc.archive_changed);
}

#[test]
fn a_missing_or_broken_archive_is_reported_and_recovers_without_restarting() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("archive.sqlite3");
    let mut reader = Reader::default();
    let at = moscow(NOW).unwrap();
    assert!(matches!(
        reader.read(&path, at, Zone::Moscow),
        Err(LoadError::Missing)
    ));
    assert!(matches!(
        reader.read(dir.path(), at, Zone::Moscow),
        Err(LoadError::Unreadable(_))
    ));
    assert!(!path.exists());
    let writer = writer(&path);
    let first = reader.read(&path, at, Zone::Moscow).unwrap();
    writer
        .execute_batch("ALTER TABLE records RENAME TO held")
        .unwrap();
    assert!(matches!(
        reader.read(&path, at, Zone::Moscow),
        Err(LoadError::Unreadable(_))
    ));
    writer
        .execute_batch("ALTER TABLE held RENAME TO records")
        .unwrap();
    let fixed = reader.read(&path, at, Zone::Moscow).unwrap();
    assert!(!Arc::ptr_eq(&fixed.data, &first.data));
    assert!(fixed.archive_changed);
}

#[test]
fn setup_is_only_for_an_unused_archive_or_an_empty_failed_first_import() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("archive.sqlite3");
    let mut reader = Reader::default();
    let at = moscow(NOW).unwrap();
    let db = writer(&path);
    let awaiting = |reader: &mut Reader| {
        reader
            .read(&path, at, Zone::Moscow)
            .unwrap()
            .data
            .needs_setup
    };
    db.execute_batch("DELETE FROM runs").unwrap();
    assert!(
        !awaiting(&mut reader),
        "Do not replace an imported schedule with setup"
    );
    db.execute_batch("DELETE FROM records").unwrap();
    assert!(awaiting(&mut reader));
    db.execute_batch("INSERT INTO runs VALUES ('lms','failed','now','')")
        .unwrap();
    assert!(awaiting(&mut reader));
    db.execute_batch("UPDATE runs SET success='2026-12-01T10:00:00Z'")
        .unwrap();
    assert!(!awaiting(&mut reader), "Previous successful import");
    db.execute_batch(
        "DELETE FROM runs;
       INSERT INTO records VALUES (2,'time','message','Class','','','','')",
    )
    .unwrap();
    assert!(
        !awaiting(&mut reader),
        "Other local data must remain accessible"
    );
}

#[test]
fn the_schedule_reader_does_not_walk_all_lms_content() {
    use std::sync::atomic::{AtomicUsize, Ordering};
    let dir = tempfile::tempdir().unwrap();
    let db = writer(&dir.path().join("archive.sqlite3"));
    db.execute_batch(
        "ALTER TABLE records ADD COLUMN scope TEXT;
        CREATE INDEX by_source_id ON records(source);
        CREATE INDEX by_kind_published ON records(kind, state);
        WITH RECURSIVE n(i) AS (SELECT 2 UNION ALL SELECT i+1 FROM n WHERE i<5000)
        INSERT INTO records SELECT i, 'lms','lesson','Week','','','','','course/1' FROM n;
        INSERT INTO records VALUES (5001,'lms','course','Math','','','','','course/1');",
    )
    .unwrap();
    let chunks = Arc::new(AtomicUsize::new(0));
    let counter = chunks.clone();
    db.progress_handler(
        1_000,
        Some(move || {
            counter.fetch_add(1, Ordering::Relaxed);
            false
        }),
    );
    let data = cu_brief_desktop::schedule::load(&db, moscow(NOW).unwrap()).unwrap();
    assert_eq!(data.deadlines.len(), 1);
    assert_eq!(data.courses[&1], "Math");
    assert!(
        chunks.load(Ordering::Relaxed) < 10,
        "Unrelated LMS content was scanned"
    );
}

#[cfg(unix)]
#[test]
fn atomically_replaced_archives_do_not_leave_an_open_handle_to_old_records() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("archive.sqlite3");
    let next = dir.path().join("replacement.sqlite3");
    for (p, label) in [(&path, "First"), (&next, "Other")] {
        let w = writer(p);
        w.execute("UPDATE records SET title=?1", [label]).unwrap();
        w.execute_batch("PRAGMA journal_mode=DELETE").unwrap();
    }
    let mut reader = Reader::default();
    let at = moscow(NOW).unwrap();
    let first = reader.read(&path, at, Zone::Moscow).unwrap();
    assert_eq!(first.data.deadlines[0].title, "First");
    std::fs::rename(next, &path).unwrap();
    let other = reader.read(&path, at, Zone::Moscow).unwrap();
    assert!(other.archive_changed);
    assert_eq!(other.data.deadlines[0].title, "Other");
}
