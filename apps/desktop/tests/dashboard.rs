use cu_brief_desktop::preferences::Dates;
use cu_brief_desktop::{
    dashboard::{DeadlineList, EmptyState},
    preferences::{
        CourseStyle, Dashboard, Horizon,
        Language::{En, Ru},
        Zone,
    },
    schedule::{load_in_zone, moscow, Moment, Schedule},
};
use rusqlite::Connection;

fn time(s: &str) -> Moment {
    moscow(s).unwrap()
}

#[test]
fn entry_intervals_show_local_times_and_inclusive_all_day_ranges() {
    let msk = Dates::default();
    let utc = Dates {
        zone: Zone::Utc,
        twelve: true,
        ..msk
    };
    let start = time("2026-12-31T20:30:00Z");
    let end = Some(time("2026-12-31T22:30:00Z"));
    assert_eq!(
        msk.entry_interval(start, end, false, En),
        "Thursday, 31 December 2026 · 23:30 – 1 January 2027, 01:30 MSK"
    );
    assert_eq!(
        utc.entry_interval(start, end, false, En),
        "Thursday, 31 December 2026 · 8:30 PM – 10:30 PM UTC"
    );
    let day = time("2027-01-05");
    assert_eq!(
        msk.entry_interval(day, Some(time("2027-01-07")), true, Ru),
        "Вторник, 5 января 2027 – 6 января 2027 · Весь день"
    );
    assert_eq!(
        msk.entry_interval(day, Some(time("2027-01-06")), true, En),
        "Tuesday, 5 January 2027 · All day"
    );
}

fn list_at(at: &str, zone: Zone) -> Schedule {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE records(id INTEGER PRIMARY KEY, source TEXT, kind TEXT, title TEXT,
             channel TEXT, body TEXT, due TEXT, state TEXT);
         CREATE TABLE runs(source,result,started,success);
         INSERT INTO runs VALUES ('lms','ok','2026-12-09T12:00:00Z','2026-12-09T12:05:00Z');
         INSERT INTO records VALUES
             (1,'lms','assignment','First','Math','course: id: 8','2026-12-09T14:00:00Z','backlog'),
             (2,'lms','assignment','Second','IT','course: id: 9','2026-12-10T12:00:00Z','inprogress'),
             (3,'lms','assignment','Old','Math','course: id: 8','2026-11-30T12:00:00Z','backlog'),
             (4,'lms','assignment','Also old','IT','course: id: 9','2026-12-04T12:00:00Z','backlog'),
             (5,'lms','assignment','Long term','Art','course: id: 1','2027-01-08','backlog'),
             (6,'yandex','event','Exam','Tests','end: 2026-12-09T13:59:55Z','2026-12-09T13:59:35Z','');"
    ).unwrap();
    load_in_zone(&db, time(at), zone).unwrap()
}

#[test]
fn horizon_never_excludes_overdue_work_and_hidden_counts_do_not_double_count() {
    let s = list_at("2026-12-09T13:00:00Z", Zone::Moscow);
    let mut settings = Dashboard {
        horizon: Horizon::Today,
        ..Default::default()
    };
    let tasks = DeadlineList::new(&s, &settings, false);
    assert_eq!(tasks.upcoming.len(), 1);
    assert_eq!(tasks.overdue.len(), 2);
    assert_eq!((tasks.hidden, tasks.hidden_overdue), (2, 0));
    settings.courses.insert(
        8,
        CourseStyle {
            hidden: true,
            color: None,
        },
    );
    let filtered = DeadlineList::new(&s, &settings, false);
    assert_eq!(filtered.empty_state(true), Some(EmptyState::Filtered));
    assert_eq!((filtered.hidden, filtered.hidden_overdue), (3, 1));
    assert_eq!(filtered.overdue[0].id, 4);
    settings.deadlines = false;
    let disabled = DeadlineList::new(&s, &settings, false);
    assert_eq!((disabled.hidden, disabled.hidden_overdue), (3, 2));
    let all = DeadlineList::new(&s, &settings, true);
    assert_eq!(all.upcoming.len(), 3);
    assert_eq!(all.overdue.len(), 2);
    assert_eq!((all.hidden, all.hidden_overdue), (0, 0));
    assert_eq!(all.empty_state(false), None);
}

#[test]
fn uncertainty_does_not_read_like_an_empty_or_filtered_assignment_list() {
    let data = Schedule::default();
    let tasks = DeadlineList::new(&data, &Dashboard::default(), false);
    assert_eq!(tasks.empty_state(true), Some(EmptyState::NoDeadlines));
    assert_eq!(tasks.empty_state(false), Some(EmptyState::Unconfirmed));
}

#[test]
fn remaining_time_uses_real_instants_and_never_promises_a_date_only_midnight() {
    let s = list_at("2026-12-09T13:00:00Z", Zone::Moscow);
    let task = s.item(1).unwrap();
    let label = |at| task.remaining(time(at), En);
    assert_eq!(
        label("2026-12-09T15:40:00+03:00").as_deref(),
        Some("1 h 20 min left")
    );
    assert_eq!(
        task.remaining(time("2026-12-09T13:33:00Z"), Ru).as_deref(),
        Some("Осталось 27 мин")
    );
    assert_eq!(
        label("2026-12-09T13:59:21Z").as_deref(),
        Some("Under 1 min left")
    );
    assert!(label("2026-12-09T14:00:01Z").is_none());
    assert!(label("2026-12-08T13:59:59Z").is_none());
    assert!(s
        .item(5)
        .unwrap()
        .remaining(time("2027-01-08T01:00:00Z"), En)
        .is_none());
}

#[test]
fn display_clock_tracks_events_and_rolls_over_at_midnight_in_the_selected_zone() {
    let s = list_at("2026-12-09T13:59:30Z", Zone::Moscow);
    let at = time("2026-12-09T13:59:30Z");
    assert_eq!(s.next_display_delay(at).as_secs(), 5);
    assert_eq!(
        s.next_display_delay(time("2026-12-09T13:59:35Z")).as_secs(),
        20
    );
    assert!(!s.date_groups_changed(at));
    assert!(s.date_groups_changed(time("2026-12-09T13:59:55Z")));
    let s = list_at("2026-12-09T13:59:56Z", Zone::Moscow);
    assert!(!s.date_groups_changed(time("2026-12-09T13:59:58Z")));
    assert!(s.date_groups_changed(time("2026-12-09T14:00:01Z")));
    let s = list_at("2026-12-09T20:59:59Z", Zone::Moscow);
    assert_eq!(
        s.next_display_delay(time("2026-12-09T20:59:59Z")).as_secs(),
        1
    );
    assert!(s.date_groups_changed(time("2026-12-09T21:00:01Z")));
    let utc = list_at("2026-12-09T20:59:59Z", Zone::Utc);
    assert!(!utc.date_groups_changed(time("2026-12-09T21:00:01Z")));
}

#[test]
fn minute_ticks_follow_only_the_visible_countdown_and_still_expire_hidden_work() {
    let at = time("2026-12-09T12:00:00Z");
    let mut s = list_at("2026-12-09T12:00:00Z", Zone::Moscow);
    s.today.clear();
    s.assessments.clear();
    s.deadlines[0].when = at + chrono::Duration::minutes(2) + chrono::Duration::seconds(46);
    s.deadlines[1].when = at + chrono::Duration::minutes(3) + chrono::Duration::seconds(4);
    let mut settings = Dashboard::default();
    assert_eq!(s.delay_for(at, Some((&settings, false))).as_secs(), 46);
    settings.courses.insert(
        8,
        CourseStyle {
            hidden: true,
            color: None,
        },
    );
    assert_eq!(s.delay_for(at, Some((&settings, false))).as_secs(), 4);
    assert_eq!(s.delay_for(at, Some((&settings, true))).as_secs(), 46);
    settings.deadlines = false;
    assert_eq!(s.delay_for(at, Some((&settings, false))).as_secs(), 166);
    assert_eq!(s.delay_for(at, None).as_secs(), 166);
}

#[test]
fn a_countdown_appears_exactly_when_the_visible_deadline_enters_24_hours() {
    let at = time("2026-12-09T12:00:00Z");
    let mut s = list_at("2026-12-09T12:00:00Z", Zone::Moscow);
    s.today.clear();
    s.assessments.clear();
    s.deadlines.truncate(1);
    s.deadlines[0].when = at + chrono::Duration::days(1) + chrono::Duration::seconds(25);
    assert_eq!(s.next_display_delay(at).as_secs(), 25);
}

#[test]
fn date_only_remains_upcoming_all_day_and_a_clock_tick_cannot_spin() {
    let s = list_at("2027-01-08T08:00:00Z", Zone::London);
    let at = time("2027-01-08T20:29:59Z");
    assert!(!s.date_groups_changed(at));
    assert_eq!(s.deadlines[0].id, 5);
    assert!(s.next_display_delay(at).as_millis() >= 100);
    assert!(s.date_groups_changed(time("2027-01-09T00:00:00Z")));
}

#[test]
fn each_event_has_its_own_end_time_even_when_start_times_match() {
    let s = list_at("2026-12-09T12:50:00Z", Zone::Moscow);
    let dates = Dates::default();
    let mut event = s.item(6).unwrap().clone();
    let day = s.day.unwrap();
    event.when = time("2026-12-09T12:00:00Z");
    event.end = Some(time("2026-12-09T13:20:00Z"));
    let first = dates.agenda_time(&event, day, Ru);
    assert_eq!(first.start, "15:00");
    assert_eq!(first.end.as_deref(), Some("16:20"));
    assert!(first.note.is_none());
    event.end = Some(time("2026-12-09T14:00:00Z"));
    let second = dates.agenda_time(&event, day, Ru);
    assert_eq!(second.start, first.start);
    assert_eq!(second.end.as_deref(), Some("17:00"));
    event.end = Some(event.when);
    assert!(dates.agenda_time(&event, day, Ru).end.is_none());
    event.end = None;
    assert!(dates.agenda_time(&event, day, Ru).end.is_none());
}

#[test]
fn overnight_continuations_show_real_dates_and_cannot_be_current_tomorrow() {
    let at = time("2026-12-09T20:45:00Z");
    let s = list_at("2026-12-09T12:50:00Z", Zone::Moscow);
    let mut event = s.item(6).unwrap().clone();
    event.when = time("2026-12-09T20:00:00Z");
    event.end = Some(time("2026-12-09T23:00:00Z"));
    let today = at.date_naive();
    let tomorrow = today.succ_opt().unwrap();
    let dates = Dates {
        twelve: true,
        ..Default::default()
    };
    let evening = dates.agenda_time(&event, today, En);
    assert_eq!(evening.start, "11:00 PM");
    assert_eq!(evening.note.as_deref(), Some("Until 10 December, 2:00 AM"));
    let next = dates.agenda_time(&event, tomorrow, En);
    assert_eq!(next.start, "Earlier");
    assert_eq!(next.note.as_deref(), Some("9 December, 11:00 PM – 2:00 AM"));
    assert!(event.current_on(today, at));
    assert!(!event.current_on(tomorrow, at));
    event.all_day = true;
    let all_day = dates.agenda_time(&event, today, En);
    assert_eq!(all_day.start, "All day");
    assert!(all_day.end.is_none() && all_day.note.is_none());
}

#[test]
fn comparing_deadlines_is_distinct_from_full_source_freshness() {
    use cu_brief_desktop::schedule::Freshness::{Fresh, Stale};
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE records(id INTEGER PRIMARY KEY, source TEXT, kind TEXT, title TEXT,
             channel TEXT, body TEXT, due TEXT, state TEXT);
         CREATE TABLE runs(source,result,started,success);
         INSERT INTO runs VALUES ('lms','partial','','2026-12-01T10:00:00Z');
         CREATE TABLE lms_deadlines(singleton,checked,total,changed,missing,pending);
         INSERT INTO lms_deadlines VALUES(1,'2026-12-09T12:00:00Z',365,0,0,4);",
    )
    .unwrap();
    let at = time("2026-12-09T13:00:00Z");
    let load = || load_in_zone(&db, at, Zone::Moscow).unwrap();
    let s = load();
    assert_eq!(s.freshness("lms", at), Stale);
    assert_eq!(s.deadline_freshness(at), Fresh);
    assert_eq!(s.deadline_freshness(time("2026-12-10T12:00:00Z")), Stale);
    assert_eq!(s.deadline_freshness(time("2026-12-09T11:40:00Z")), Stale);
    let status = s.deadline_check.unwrap();
    assert_eq!((status.total, status.pending), (365, 4));
    db.execute_batch(
        "UPDATE runs SET result='ok',success='2026-12-09T12:02:00Z';
        UPDATE lms_deadlines SET changed=3",
    )
    .unwrap();
    assert_eq!(load().freshness("lms", at), Fresh);
    assert_eq!(load().deadline_freshness(at), Stale);
    db.execute_batch("UPDATE lms_deadlines SET changed=0,missing=2")
        .unwrap();
    assert_eq!(load().deadline_freshness(at), Stale);
    db.execute_batch("DROP TABLE lms_deadlines").unwrap();
    assert_eq!(load().deadline_freshness(at), Fresh);
    assert!(load().deadline_check.is_none());
}
