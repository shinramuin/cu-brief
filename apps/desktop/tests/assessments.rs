use chrono::NaiveDate;
use cu_brief_desktop::{
    assessments::{month_cells, Action, Planner, Scope},
    preferences::{Language, Zone},
    schedule::{load_in_zone, moscow, Schedule},
};
use rusqlite::{params, Connection};

fn fixture(zone: Zone) -> Schedule {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch("CREATE TABLE records(id INTEGER PRIMARY KEY, source TEXT,kind TEXT,title TEXT,channel TEXT,body TEXT,due TEXT,state TEXT);
        CREATE TABLE runs(source TEXT,result TEXT,started TEXT,success TEXT);").unwrap();
    for (src, title, due, state, body) in [
        (
            "yandex",
            "Analysis, Зачёт",
            "2026-12-10T09:00:00+03:00",
            "",
            "location: B201\nend: 2026-12-10T10:00:00+03:00",
        ),
        (
            "lms",
            "Коллоквиум 2",
            "2026-12-10T09:00:00+03:00",
            "backlog",
            "course: id: 21\nname: Линейная алгебра",
        ),
        (
            "lms",
            "HW 3.3. Implementation Plan and Final Defense (Thursday)",
            "2026-12-10T17:00:00+03:00",
            "inprogress",
            "",
        ),
        ("lms", "Финальный проект", "2026-12-12", "backlog", ""),
        ("lms", "Кейс 3", "2026-12-12T22:00:00Z", "backlog", ""),
        ("lms", "Midterm test", "2026-12-13T21:15:00Z", "backlog", ""),
        (
            "yandex",
            "Economics, Exam",
            "2027-01-11T13:00:00+03:00",
            "",
            "",
        ),
        (
            "yandex",
            "Exam yesterday",
            "2026-12-08T11:00:00+03:00",
            "",
            "",
        ),
        ("lms", "КР 1", "2026-12-08T14:30:00+03:00", "reworking", ""),
        ("lms", "Assessment", "2026-12-12", "submitted", ""),
        ("lms", "Exam", "2026-12-12", "evaluated", ""),
        (
            "lms",
            "HW 1",
            "2026-12-12",
            "backlog",
            "course: id: 22\nname: Software testing",
        ),
        ("lms", "Latest exercises", "2026-12-12", "backlog", ""),
        ("yandex", "Writing examples", "2026-12-14", "", ""),
        (
            "yandex",
            "Введение в проектирование, Лекция",
            "2026-12-16",
            "",
            "",
        ),
        ("yandex", "IT, Экзамен", "2026-12-14", "cancelled", ""),
        (
            "yandex",
            "Design, Assessment",
            "2026-12-09T12:00:00+03:00",
            "",
            "end: 2026-12-09T13:00:00+03:00",
        ),
        (
            "yandex",
            "Exam, overnight",
            "2026-12-08T23:00:00+03:00",
            "",
            "end: 2026-12-09T22:00:00+03:00",
        ),
    ] {
        let kind = if src == "lms" { "assignment" } else { "event" };
        db.execute("INSERT INTO records(source,kind,title,channel,body,due,state) VALUES(?,?,?,'Course',?,?,?)",
             params![src,kind,title,body,due,state]).unwrap();
    }
    load_in_zone(&db, moscow("2026-12-09T14:00:00+03:00").unwrap(), zone).unwrap()
}

fn date(d: &str) -> NaiveDate {
    d.parse().unwrap()
}

#[test]
fn navigation_resolves_stable_ids_in_the_current_schedule() {
    let s = fixture(Zone::Moscow);
    for (id, name) in [
        (1, "Analysis, Зачёт"),
        (2, "Коллоквиум 2"),
        (7, "Economics, Exam"),
        (9, "КР 1"),
        (18, "Exam, overnight"),
    ] {
        assert_eq!(s.item(id).unwrap().original_title, name);
    }
    assert!(s.item(16).is_none());
    assert!(s.item(999).is_none());
}

#[test]
fn picker_labels_include_the_actual_period_and_the_uncapped_count() {
    let d = date("2027-01-11");
    assert_eq!(Language::En.month(d), "January 2027");
    assert_eq!(Language::Ru.month(d), "Январь 2027");
    assert_eq!(
        Language::En.agenda_date(d, 9),
        "Monday, 11 January 2027 · 9"
    );
    assert_eq!(
        Language::Ru.agenda_date(d, 9),
        "Понедельник, 11 января 2027 · 9"
    );
}

#[test]
fn separate_deadlines_and_sessions_use_the_same_real_items_and_keep_overlaps() {
    let s = fixture(Zone::Moscow);
    let list = Planner::default().list(&s);
    assert_eq!(
        list.items.iter().map(|r| r.id).collect::<Vec<_>>(),
        [18, 1, 2, 3, 4, 5, 6, 7]
    );
    assert_eq!((list.calendar, list.deadlines), (3, 5));
    assert_eq!(list.items[1].context, "Зачёт · B201");
    assert_eq!(list.items[2].course_id, Some(21));
    assert_eq!(
        list.items[3].original_title,
        "HW 3.3. Implementation Plan and Final Defense (Thursday)"
    );
    assert!(s.deadlines.iter().any(|r| r.id == 3));
    assert_eq!(list.overdue.iter().map(|r| r.id).collect::<Vec<_>>(), [9]);
    assert_eq!(list.days[&date("2026-12-10")], 3);
    assert_eq!(list.days[&date("2026-12-09")], 1);
}

#[test]
fn selecting_dates_and_sources_keeps_the_month_navigable_and_counts_truthful() {
    let s = fixture(Zone::Moscow);
    let mut p = Planner::default();
    p.apply(Action::Day(date("2026-12-10")));
    let v = p.list(&s);
    assert_eq!(v.items.len(), 3);
    assert_eq!(v.days.len(), 6);
    assert_eq!(v.next_month, Some(date("2027-01-01")));
    assert_eq!(v.previous_month, None);
    p.apply(Action::Scope(Scope::Calendar));
    let v = p.list(&s);
    assert_eq!(v.items.len(), 1);
    assert_eq!(v.days[&date("2026-12-10")], 1);
    assert_eq!((v.calendar, v.deadlines), (1, 2));
    assert_eq!(v.overdue.len(), 0);
    p.apply(Action::Month(date("2027-01-01")));
    let v = p.list(&s);
    assert_eq!(v.month, date("2027-01-01"));
    assert_eq!(v.items.len(), 1);
    assert_eq!(v.items[0].id, 7);
    assert_eq!((v.calendar, v.deadlines), (1, 0));
    assert_eq!(v.previous_month, Some(date("2026-12-01")));
    p.apply(Action::Day(date("2027-01-11")));
    assert_eq!(p.list(&s).items[0].id, 7);
    p.apply(Action::Scope(Scope::Lms));
    assert!(p.list(&s).items.is_empty());
    p.apply(Action::ClearDate);
    let v = p.list(&s);
    assert_eq!(v.items.len(), 5);
    assert_eq!(v.overdue.len(), 1);
    assert_eq!(v.month, date("2026-12-01"));
}

#[test]
fn date_picker_obeys_the_display_zone_and_civil_dates() {
    let mut p = Planner::default();
    p.apply(Action::Day(date("2026-12-12")));
    let moscow = fixture(Zone::Moscow);
    let utc = fixture(Zone::Utc);
    assert_eq!(p.list(&moscow).items.len(), 1);
    assert_eq!(p.list(&utc).items.len(), 2);
    assert!(p.list(&utc).items[0].all_day);
    p.apply(Action::Day(date("2026-12-12")));
    assert_eq!(p.list(&utc).items.len(), 8);
}

#[test]
fn calendar_cells_cover_months_with_four_to_six_rows_and_leap_days() {
    let cells = month_cells(date("2024-02-20"), false);
    assert_eq!(cells.iter().flatten().count(), 29);
    assert_eq!(cells[3], Some(date("2024-02-01")));
    assert_eq!(month_cells(date("2021-02-10"), false).len(), 28);
    assert_eq!(month_cells(date("2026-11-02"), false).len(), 42);
    assert_eq!(
        month_cells(date("2026-11-02"), true)[0],
        Some(date("2026-11-01"))
    );
}

#[test]
fn the_selected_period_expires_only_at_a_day_or_month_boundary() {
    let mut p = Planner::default();
    p.apply(Action::Scope(Scope::Calendar));
    p.apply(Action::Day(date("2027-01-03")));
    p.advance(date("2027-01-03"));
    assert!(p.filtered_by_date());
    p.advance(date("2027-01-04"));
    assert!(!p.filtered_by_date());
    p.apply(Action::Month(date("2027-01-01")));
    p.advance(date("2027-01-31"));
    assert!(p.filtered_by_date());
    p.advance(date("2027-02-01"));
    assert!(!p.filtered_by_date());
    assert_eq!(p.scope, Scope::Calendar);
}
