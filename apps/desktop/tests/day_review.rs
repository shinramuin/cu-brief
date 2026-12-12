use cu_brief_desktop::preferences::{Language, Preferences};
use cu_brief_desktop::schedule::{load, moscow, EventState, Freshness};
use cu_brief_desktop::sync_progress::{Content, History, SyncRun};
use rusqlite::Connection;

#[test]
fn agenda_uses_moscow_boundaries_and_retains_labels_and_overdue_items() {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch("CREATE TABLE records(id INTEGER PRIMARY KEY,source TEXT,kind TEXT,title TEXT,channel TEXT,body TEXT,due TEXT,state TEXT);
    CREATE TABLE runs(source TEXT,result TEXT,started TEXT,success TEXT);
    INSERT INTO records VALUES (1,'lms','assignment','Original (Thursday)','Course','','2026-12-09T14:00:00Z','backlog'),
    (2,'lms','assignment','Earlier','Course','','2026-12-08','inProgress'),
    (3,'lms','assignment','Submitted','Course','','2026-12-08','submitted'),
    (4,'yandex','event','Math, Seminar','Calendar','DTEND: 20261209T164500
LOCATION: B218','2026-12-09T13:00:00Z',''),
    (5,'yandex','event','Midnight','Calendar','','2026-12-09T21:00:00Z','');
    INSERT INTO runs VALUES ('handlog','ok','','2026-12-09T12:00:00Z'),('yandex','ok','','2026-12-08T10:00:00Z');").unwrap();
    let at = moscow("2026-12-09T16:30:00+03:00").unwrap();
    let s = load(&db, at).unwrap();
    assert_eq!(s.deadlines[0].title, "Original (Thursday)");
    assert_eq!(s.overdue.iter().map(|r| r.id).collect::<Vec<_>>(), [2]);
    assert_eq!(s.today[0].original_title, "Math, Seminar");
    assert!(s.today[0].context.contains("B218"));
    assert_eq!(s.today[0].event_state(at), EventState::Current);
    assert_eq!(
        s.today[0].event_state(moscow("2026-12-09T16:45:00+03:00").unwrap()),
        EventState::Past
    );
    assert_eq!(s.tomorrow[0].id, 5);
    assert_eq!(s.freshness("yandex", at), Freshness::Stale);
    assert_eq!(s.freshness("lms", at), Freshness::Unavailable);
    assert_eq!(s.freshness("handlog", at), Freshness::Fresh);
    let midnight = load(&db, moscow("2026-12-09T21:00:00Z").unwrap()).unwrap();
    assert_eq!(midnight.today[0].id, 5);
    assert_eq!(midnight.overdue[0].id, 1);
}

#[test]
fn compact_summary_keeps_skips_and_partial_results_distinct() {
    let mut run = SyncRun::default();
    run.apply(
        serde_json::from_str(r#"{"sources":["lms","time","mail","yandex","handlog"]}"#).unwrap(),
    );
    assert_eq!(run.counts().checked, 0);
    for (source, stage) in [
        ("time", "busy"),
        ("lms", "done"),
        ("yandex", "done"),
        ("mail", "done"),
        ("handlog", "done"),
    ] {
        run.apply(
            serde_json::from_value(serde_json::json!({"source":source,"stage":stage,"records":0}))
                .unwrap(),
        );
    }
    run.finish(Err("warning".into()));
    let c = run.counts();
    assert_eq!(
        (c.checked, c.updated, c.skipped, c.failed, c.partial),
        (5, 4, 1, 0, 0)
    );
    assert_eq!(
        run.summary(Language::Ru),
        "Обновлено 4 из 5 · Time пропущен"
    );
    assert_eq!(run.summary(Language::En), "Updated 4 of 5 · Time skipped");
    // Completed runs are immutable. Exercise a separate partial refresh.
    let mut run = SyncRun::default();
    run.apply(
        serde_json::from_str(r#"{"sources":["lms","time","mail","yandex","handlog"]}"#).unwrap(),
    );
    for (source, stage) in [
        ("time", "busy"),
        ("lms", "done"),
        ("handlog", "done"),
        ("mail", "failed"),
        ("yandex", "partial"),
    ] {
        run.apply(
            serde_json::from_value(serde_json::json!({"source":source,"stage":stage,"records":0}))
                .unwrap(),
        );
    }
    assert_eq!(
        (
            run.counts().updated,
            run.counts().failed,
            run.counts().partial
        ),
        (2, 1, 1)
    );
}

#[test]
fn language_and_import_choices_round_trip() {
    let dir = std::env::temp_dir().join(format!("cu-day-preferences-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("preferences.json");
    let mut p = Preferences::default();
    p.language = Language::En;
    p.sync.history = History::Saved;
    p.sync.content = Content::Ocr;
    p.save(&path).unwrap();
    let saved = Preferences::read(&path).unwrap();
    assert_eq!(saved.language, Language::En);
    assert_eq!(
        saved.sync.arguments(),
        [
            "sync",
            "--progress-json",
            "--saved-files",
            "--content",
            "ocr"
        ]
    );
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn long_event_descriptions_keep_end_time_and_room() {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE records(id,source,kind,title,channel,due,body,state);
        CREATE TABLE runs(source,result,started,success);",
    )
    .unwrap();
    let body = format!(
        "DESCRIPTION: {}\nDTSTART: 20261209T150000\nDTEND: 20261209T161500\nLOCATION: B218",
        "x".repeat(9000)
    );
    db.execute("INSERT INTO records VALUES (1,'yandex','event','Seminar','Calendar','2026-12-09T15:00:00+03:00',?1,'')",[body]).unwrap();
    let at = moscow("2026-12-09T16:00:00+03:00").unwrap();
    let day = load(&db, at).unwrap();
    assert_eq!(day.today[0].event_state(at), EventState::Current);
    assert_eq!(day.today[0].context, "B218");
}
