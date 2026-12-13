use chrono::NaiveDate;
use cu_brief_desktop::{
    calendar::{last_date, Action, Browse},
    preferences::Zone,
    schedule::{load_in_zone, moscow, Schedule},
};
use rusqlite::{params, Connection};

fn date(s: &str) -> NaiveDate {
    s.parse().unwrap()
}

fn schedule(zone: Zone) -> Schedule {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch("CREATE TABLE records(id INTEGER PRIMARY KEY, source TEXT,kind TEXT,title TEXT,channel TEXT,body TEXT,due TEXT,state TEXT);
        CREATE TABLE runs(source TEXT,result TEXT,started TEXT,success TEXT);").unwrap();
    for (id, kind, title, due, body, state) in [
        (
            1,
            "event",
            "Seminar A, Lab",
            "2027-01-03T11:00:00+03:00",
            "LOCATION: Room 202",
            "",
        ),
        (2, "event", "Seminar B", "2027-01-03T11:00:00+03:00", "", ""),
        (
            3,
            "event",
            "Night",
            "2027-01-02T23:00:00+03:00",
            "end: 2027-01-03T01:00:00+03:00",
            "",
        ),
        (
            4,
            "event",
            "Until midnight",
            "2027-01-02T18:00:00+03:00",
            "end: 2027-01-03T00:00:00+03:00",
            "",
        ),
        (
            5,
            "event",
            "Holiday",
            "2027-01-02",
            "DTSTART: 20270102\nDTEND: 20270104",
            "",
        ),
        (6, "event", "Floating", "2027-01-03T01:00:00", "", ""),
        (
            7,
            "event",
            "Former",
            "2027-01-03T09:00:00+03:00",
            "",
            "cancelled",
        ),
        (
            8,
            "calendar entry",
            "Earlier date",
            "2027-01-03T09:00:00+03:00",
            "",
            "",
        ),
        (9, "event", "Now", "2026-12-30T12:00:00+03:00", "", ""),
        (10, "event", "Tomorrow", "2026-12-31T12:00:00+03:00", "", ""),
        (
            11,
            "event",
            "Overnight",
            "2026-12-29T20:00:00+03:00",
            "end: 2027-01-01T01:00:00+03:00",
            "",
        ),
        (
            12,
            "event",
            "Distant exam",
            "2028-01-01T09:00:00+03:00",
            "",
            "",
        ),
        (
            13,
            "event",
            "Very long",
            "2027-03-26",
            "DTEND: 20500101",
            "",
        ),
        (14, "calendar task", "Submit homework", "2027-01-03", "", ""),
    ] {
        db.execute(
            "INSERT INTO records VALUES(?,'yandex',?,?,'Course',?,?,?)",
            params![id, kind, title, body, due, state],
        )
        .unwrap();
    }
    load_in_zone(&db, moscow("2026-12-30T10:00:00+03:00").unwrap(), zone).unwrap()
}

#[test]
fn calendar_preserves_all_events_and_opens_exact_future_entries() {
    let s = schedule(Zone::Moscow);
    let ids = |day: &str| {
        s.calendar
            .on(date(day))
            .map(|item| item.id)
            .collect::<Vec<_>>()
    };
    assert_eq!(ids("2026-12-30"), [11, 9]);
    assert_eq!(ids("2026-12-31"), [11, 10]);
    assert_eq!(ids("2027-01-01"), [11]);
    assert_eq!(ids("2027-01-02"), [5, 4, 3]);
    assert_eq!(ids("2027-01-03"), [5, 3, 6, 1, 2]);
    assert!(ids("2027-01-04").is_empty());
    assert_eq!(s.item(1).unwrap().original_title, "Seminar A, Lab");
    assert!(s.item(1).unwrap().context.contains("Room 202"));
    assert_eq!(s.today.len(), 2);
    assert_eq!(s.tomorrow.len(), 2);
    assert_eq!(s.deadlines[0].id, 14);
    assert_eq!(
        s.assessments.iter().map(|item| item.id).collect::<Vec<_>>(),
        [12]
    );
    let end = last_date(s.day.unwrap());
    assert_eq!(end, date("2027-03-30"));
    assert_eq!(s.calendar.count(end), 1);
    assert_eq!(s.calendar.count(end.succ_opt().unwrap()), 0);
}

#[test]
fn only_offset_aware_events_move_with_the_display_zone() {
    let s = schedule(Zone::London);
    let date = date("2027-01-03");
    assert_eq!(
        s.calendar.on(date).map(|i| i.id).collect::<Vec<_>>(),
        [5, 6, 1, 2]
    );
    assert_eq!(s.calendar.count(date), 4);
}

#[test]
fn navigation_preserves_selection_through_refresh_and_clamps_at_midnight() {
    let s = schedule(Zone::Moscow);
    let today = s.day.unwrap();
    let mut b = Browse::default();
    b.apply(Action::Toggle, today);
    assert!(b.open);
    let grid = b.grid(today, &s.calendar);
    assert_eq!(grid.month, date("2026-12-01"));
    assert_eq!(grid.previous, None);
    assert_eq!(grid.days.len(), 2);
    b.apply(Action::Month(grid.next.unwrap()), today);
    let next = b.grid(today, &s.calendar);
    assert_eq!(next.month, date("2027-01-01"));
    assert_eq!(next.days[&date("2027-01-04")], 0);
    assert_eq!(next.days[&date("2027-01-03")], 5);
    assert!(b.open);
    b.apply(Action::Day(date("2027-01-03")), today);
    assert!(!b.open);
    b.advance(today);
    assert_eq!(b.selected, Some(date("2027-01-03")));
    b.apply(Action::Next, today);
    assert_eq!(b.selected, Some(date("2027-01-04")));
    b.apply(Action::Previous, today);
    b.advance(date("2027-01-03"));
    assert_eq!(b.selected, Some(date("2027-01-03")));
    b.advance(date("2027-01-04"));
    assert_eq!(b.selected, None);
    b.apply(Action::Day(last_date(today)), today);
    b.apply(Action::Next, today);
    b.apply(Action::Day(date("2028-01-01")), today);
    assert_eq!(b.selected, Some(last_date(today)));
    let grid = b.grid(today, &s.calendar);
    assert_eq!(grid.next, None);
    assert_eq!(grid.days.len(), 30);
    b.apply(Action::Reset, today);
    assert_eq!(b.selected, None);
    b.apply(Action::Toggle, today);
    b.apply(Action::Month(date("2028-01-01")), today);
    assert_eq!(b.grid(today, &s.calendar).month, date("2026-12-01"));
}
