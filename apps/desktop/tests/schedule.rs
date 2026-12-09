use cu_brief_desktop::schedule::{load, moscow, today_label};
use rusqlite::{params, Connection};

#[test]
fn calendar_days_and_deadlines_use_moscow_time_and_keep_overlaps() {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch("CREATE TABLE records(id INTEGER PRIMARY KEY, source TEXT,kind TEXT,title TEXT,channel TEXT,body TEXT,due TEXT,state TEXT);
        CREATE TABLE runs(source TEXT,result TEXT,started TEXT,success TEXT);").unwrap();
    let rows = [
        (
            "lms",
            "assignment",
            "Appeal",
            "2026-12-09T09:00:00+00:00",
            "backlog",
        ),
        (
            "lms",
            "assignment",
            "Submitted",
            "2026-12-09T08:00:00+00:00",
            "submitted",
        ),
        (
            "yandex",
            "event",
            "Late lecture",
            "2026-12-08T21:15:00Z",
            "",
        ),
        (
            "yandex",
            "event",
            "Other lecture",
            "2026-12-09T00:15:00+03:00",
            "",
        ),
        (
            "yandex",
            "event",
            "Cancelled",
            "2026-12-09T00:15:00+03:00",
            "cancelled",
        ),
        ("lms", "assignment", "All day", "2026-12-08", "backlog"),
    ];
    for (src, kind, title, due, state) in rows {
        db.execute(
            "INSERT INTO records(source,kind,title,channel,body,due,state) VALUES(?,?,?,'','',?,?)",
            params![src, kind, title, due, state],
        )
        .unwrap();
    }
    let day = moscow("2026-12-08T18:00:00+03:00").unwrap();
    let schedule = load(&db, day).unwrap();
    assert_eq!(
        schedule
            .deadlines
            .iter()
            .map(|r| r.title.as_str())
            .collect::<Vec<_>>(),
        ["All day", "Appeal"]
    );
    assert!(schedule.today.is_empty());
    assert_eq!(schedule.tomorrow.len(), 2);
    assert_eq!(today_label(day.date_naive()), "Вторник, 8 декабря");
}
