use super::{archive, find, insert, Connection, Query, SearchError, PAGE_SIZE};
use cu_brief_desktop::search::{ChangeKind, Period};
use rusqlite::params;

fn with_changes() -> Connection {
    let db = archive();
    db.execute_batch(
        "CREATE TABLE record_changes(record_id INTEGER PRIMARY KEY, source TEXT,
                changed_at INTEGER, reason TEXT);
         CREATE TABLE change_tracking(singleton INTEGER PRIMARY KEY, started_at INTEGER);
         INSERT INTO change_tracking VALUES(1,unixepoch()-7200);
         CREATE INDEX by_change ON record_changes(changed_at);
         CREATE INDEX by_source_change ON record_changes(source,changed_at);",
    )
    .unwrap();
    db
}

fn day() -> Query {
    Query {
        period: Some(Period::Day),
        ..Query::default()
    }
}

#[test]
fn legacy_archives_still_search_and_report_unknown_change_coverage() {
    let db = archive();
    insert(&db, 1, "lms", "course", "assignment", "New");
    assert_eq!(find(&db, &Query::default()).unwrap().hits.len(), 1);
    assert_eq!(find(&db, &day()).unwrap_err(), SearchError::NoTracking);
}

#[test]
fn uses_latest_local_observation_not_record_number_or_publication_date() {
    let db = with_changes();
    for (id, source, scope, kind) in [
        (7, "time", "joined", "message"),
        (11, "time", "left", "reply"),
        (33, "lms", "course/2", "attachment"),
        (42, "lms", "task/9", "assignment"),
    ] {
        insert(&db, id, source, scope, kind, "отчёт о защите");
    }
    db.execute_batch(
        "UPDATE records SET published='2001-01-01' WHERE id=7;
          INSERT INTO record_changes VALUES(7,'time',unixepoch()-50,'updated'),
          (11,'time',unixepoch()-40,'added'),(33,'lms',unixepoch()-90000,'added'),
          (42,'lms',unixepoch()-500,'date');",
    )
    .unwrap();
    let mut q = day();
    let page = find(&db, &q).unwrap();
    assert!(page.tracking_since.is_some());
    assert_eq!(page.hits.iter().map(|h| h.id).collect::<Vec<_>>(), [7, 42]);
    assert_eq!(page.hits[0].change.unwrap().kind, ChangeKind::Updated);
    assert_eq!(page.hits[0].published, "2001-01-01");
    assert_eq!(page.hits[1].change.unwrap().kind, ChangeKind::Date);
    let at = page.hits[1].change.unwrap().at;
    assert!(!page.expired(Period::Day, at + chrono::Duration::hours(24)));
    assert!(page.expired(Period::Day, at + chrono::Duration::hours(25)));
    q.text = "защ".into();
    q.added_first = true;
    assert!(!q.can_sort());
    let page = find(&db, &q).unwrap();
    assert_eq!(page.hits[0].id, 7);
    assert!(!page.hits[0].excerpt_marks.is_empty());
    assert!(page.hits[0].anchor.is_some());
    q.select_source(Some("lms"));
    assert_eq!(find(&db, &q).unwrap().hits[0].id, 42);
    q.toggle_files();
    assert!(find(&db, &q).unwrap().hits.is_empty());
    q.period = Some(Period::Week);
    let file = find(&db, &q).unwrap();
    assert_eq!(file.hits[0].id, 33);
    assert_eq!(file.hits[0].change.unwrap().kind, ChangeKind::Added);
    q.text = "#7".into();
    assert!(find(&db, &q).unwrap().hits.is_empty());
    q.text = "#33".into();
    assert_eq!(find(&db, &q).unwrap().hits[0].id, 33);
    q.select_source(None);
    q.toggle_files();
    q.text = "#11".into();
    assert!(find(&db, &q).unwrap().hits.is_empty());
}

#[test]
fn change_paging_uses_the_source_and_time_index_with_stable_ties() {
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };

    let db = with_changes();
    let now = chrono::Utc::now().timestamp();
    for id in 1..=2000 {
        let source = if id <= 500 { "lms" } else { "time" };
        insert(&db, id, source, "joined", "message", "example");
        db.execute(
            "INSERT INTO record_changes VALUES(?,?,?,'status')",
            params![id, source, now],
        )
        .unwrap();
    }
    for source in [None, Some("lms")] {
        let mut q = day();
        q.select_source(source);
        let chunks = Arc::new(AtomicUsize::new(0));
        let counter = chunks.clone();
        db.progress_handler(
            500,
            Some(move || {
                counter.fetch_add(1, Ordering::Relaxed);
                false
            }),
        );
        let top = if source.is_none() { 2000 } else { 500 };
        let page = find(&db, &q).unwrap();
        assert_eq!(page.hits[0].id, top);
        assert!(page.more);
        assert_eq!(page.hits[0].change.unwrap().kind, ChangeKind::Status);
        q.offset = PAGE_SIZE;
        assert_eq!(find(&db, &q).unwrap().hits[0].id, top - PAGE_SIZE as i64);
        assert!(chunks.load(Ordering::Relaxed) < 15);
    }
}
