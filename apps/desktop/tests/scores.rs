use cu_brief_desktop::{
    preferences::Language::{En, Ru},
    scores::{num, weight, Book, Flags},
    sync_progress::{Scope, SyncOptions, SyncRun},
};
use serde_json::json;

fn book() -> Book {
    let payload = json!({"courses":[
        {"id":5,"title":"Same name","total":0.0,"course_blocked":false,"activities_blocked":false,
         "checked_at":"2026-03-19T13:00:00+00:00","pass_threshold":3.5,"enrollment":"listener"},
        {"id":2,"title":"Same name","total":8.0,"course_blocked":false,"activities_blocked":true,
         "checked_at":"2026-03-19T12:00:00+00:00","sources":{"performance":21,"syllabus":22},
         "activities":[{"id":12,"name":"Homework","weight":0.2,"assessments":[
             {"task_id":17,"record_id":77,"title":"Real zero","score":0,"max_score":20,"state":"evaluated","normalized_score":0},
             {"task_id":18,"title":"Backlog","score":0,"max_score":20,"state":"backlog"},
             {"task_id":19,"record_id":78,"title":"Failed","score":3,"max_score":20,"state":"failed","normalized_score":1.5}
         ]}]},
        {"id":4,"title":"Unconfirmed","activities_blocked":false},
        {"id":8,"title":"Different","course_blocked":true,"activities_blocked":null,"total":null}
    ]});
    Book::parse(&serde_json::to_vec(&payload).unwrap()).unwrap()
}

#[test]
fn dated_course_work_uses_stable_ids_and_preserves_independent_lms_flags() {
    use cu_brief_desktop::{
        schedule::{moscow, Item, Schedule},
        scores::{CourseFilter as Filter, Workload},
    };
    let task = |id, source: &str, course_id, hour| Item {
        id,
        source: source.into(),
        course_id,
        title: format!("Task {id}"),
        original_title: format!("Task {id}"),
        context: "Same name".to_owned(),
        when: moscow(&format!("2026-03-19T{hour:02}:00:00+03:00")).unwrap(),
        all_day: false,
        end: None,
    };
    let b = book();
    let day = Schedule {
        deadlines: vec![
            task(11, "yandex", Some(5), 10),
            task(12, "lms", Some(5), 11),
            task(13, "lms", Some(5), 12),
            task(14, "lms", Some(2), 14),
            task(15, "lms", None, 15),
            task(16, "lms", Some(91), 16),
        ],
        overdue: vec![task(21, "lms", Some(4), 9), task(22, "lms", Some(2), 8)],
        ..Schedule::default()
    };
    let work = Workload::new(&b, &day);
    let ids = |filter| {
        work.visible(filter)
            .into_iter()
            .map(|x| x.course.id)
            .collect::<Vec<_>>()
    };
    assert_eq!(ids(Filter::All), vec![2, 8, 5, 4]);
    assert_eq!(ids(Filter::Blocked), vec![2, 8]);
    assert_eq!(ids(Filter::Upcoming), vec![5, 2]);
    assert_eq!(ids(Filter::Overdue), vec![4, 2]);
    assert_eq!(work.unlinked, 2);
    let row = work.get(5).unwrap();
    assert_eq!(row.upcoming.len(), 2);
    assert_eq!(row.upcoming[0].id, 12);
    assert!(row.overdue.is_empty());
    assert_eq!(row.course.flags(), Flags::Clear);
    let other = work.get(2).unwrap();
    assert_eq!(other.upcoming[0].id, 14);
    assert_eq!(other.overdue[0].id, 22);
    assert_eq!(other.course.flags(), Flags::Activity);
    let no_dates = Schedule::default();
    let empty = Workload::new(&b, &no_dates);
    assert_eq!(empty.count(Filter::Overdue), 0);
    assert_eq!(empty.count(Filter::Upcoming), 0);
    assert_eq!(empty.count(Filter::Blocked), 2);
}

#[test]
fn unknown_scores_are_not_zero_and_only_explicit_lms_flags_count() {
    let b = book();
    assert_eq!(b.get(4).unwrap().total, None);
    assert_eq!(b.get(4).unwrap().flags(), Flags::Unknown);
    assert_eq!(b.get(5).unwrap().total, Some(0.));
    assert_eq!(b.get(5).unwrap().flags(), Flags::Clear);
    assert_eq!(b.get(2).unwrap().flags(), Flags::Activity);
    assert_eq!(b.get(8).unwrap().flags(), Flags::Course);
    let list = b.visible(true).map(|c| c.id).collect::<Vec<_>>();
    assert_eq!(list, vec![2, 8]);
    assert_eq!(b.visible(false).count(), 4);
    assert!(b.oldest_check().is_none());
    let mut b = b;
    b.courses.retain(|c| [2, 5].contains(&c.id));
    assert_eq!(b.oldest_check().unwrap().timestamp(), 1773921600);
}

#[test]
fn score_rows_keep_the_original_scale_and_the_normalized_score_separate() {
    let b = book();
    let c = b.get(2).unwrap();
    let tasks = &c.activities[0].assessments;
    assert_eq!(tasks[0].display_score(Ru).as_deref(), Some("0 / 20"));
    assert!(tasks[1].display_score(En).is_none());
    assert_eq!(tasks[2].display_score(En).as_deref(), Some("3 / 20"));
    assert_eq!(tasks[2].normalized_score, Some(1.5));
    assert_eq!(weight(c.activities[0].weight.unwrap(), En), "20%");
    assert_eq!(weight(0.125, Ru), "12,5%");
    assert_eq!(num(0.0, Ru), "0");
    assert_eq!(num(3.5, Ru), "3,5");
    assert_eq!(num(3.5, En), "3.5");
    assert_eq!(num(3.49999, En), "3.49999");
}

#[test]
fn counted_labels_match_russian_case_in_both_teens_and_compound_numbers() {
    use cu_brief_desktop::preferences::ru_form;
    for (count, term) in [
        (0, "работ"),
        (1, "работа"),
        (4, "работы"),
        (11, "работ"),
        (12, "работ"),
        (21, "работа"),
        (24, "работы"),
        (111, "работ"),
        (114, "работ"),
    ] {
        assert_eq!(ru_form(count, ["работа", "работы", "работ"]), term);
    }
}

#[test]
fn invalid_local_responses_are_distinct_from_an_empty_archive() {
    for s in [
        "{}",
        "null",
        r#"{"courses":[{"id":3,"title":"x"},{"id":3,"title":"y"}]}"#,
        r#"{"courses":[{"id":0,"title":"x"}]}"#,
    ] {
        assert!(Book::parse(s.as_bytes()).is_err());
    }
    let empty = Book::parse(br#"{"courses":[]}"#).unwrap();
    assert!(empty.courses.is_empty());
    assert!(empty.oldest_check().is_none());
}

#[test]
fn an_unconfirmed_score_stays_visible_and_is_easy_to_find() {
    let b = Book::parse(
        br#"{"courses":[
        {"id":22,"title":"First","course_blocked":true},
        {"id":33,"title":"Last","total":0,"check_issue":"unavailable"}
    ]}"#,
    )
    .unwrap();
    assert_eq!(b.courses[0].id, 33);
    assert_eq!(b.courses[0].total, Some(0.0));
    assert!(b.courses[0].check_issue.is_some());
    assert_eq!(b.visible(true).count(), 1);
}

#[test]
fn scores_command_stays_scoped_and_reports_the_true_result() {
    let mut run = SyncRun::scores();
    assert!(run.limited());
    assert_eq!(run.scope, Scope::Scores);
    assert_eq!(
        run.arguments(SyncOptions::default()),
        ["check-scores", "--progress-json"]
    );
    assert_eq!(run.target, Some("lms"));
    assert_eq!(run.entry_to_reload(), None);
    for line in [
        r#"{"sources":["lms"]}"#,
        r#"{"source":"lms","stage":"reading","records":0,"work":{"unit":"courses","processed":3,"total":5}}"#,
        r#"{"source":"lms","stage":"partial","records":4}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    run.finish(Err("partial".to_string()));
    assert!(run.summary(En).contains("4"));
    assert!(run.summary(En).contains("scores"));
    assert!(run.summary(Ru).contains("частично"));
    assert!(!run.summary(Ru).contains("дедлайны"));
}

#[test]
fn drilldown_rejects_recycled_record_ids_and_other_courses() {
    use cu_brief_desktop::scores::Link;
    let b = book();
    let course = b.get(2).unwrap();
    let db = rusqlite::Connection::open_in_memory().unwrap();
    db.execute_batch("CREATE TABLE records(
        id INTEGER PRIMARY KEY, source TEXT, scope TEXT, key TEXT, kind TEXT, title TEXT,
        body TEXT, channel TEXT, author TEXT, published TEXT, due TEXT, url TEXT, state TEXT);
        CREATE TABLE channels(id TEXT PRIMARY KEY,joined INTEGER NOT NULL);
        INSERT INTO records VALUES (77,'lms','task/17','task','assignment','Case','Note','Course','','','','','');
        INSERT INTO records VALUES (21,'lms','course/2','details/student-performance','course information','Scores','','Course','','','','','');").unwrap();
    assert_eq!(course.record(&db, Link::Task(17)).unwrap().id, 77);
    assert_eq!(course.record(&db, Link::Performance).unwrap().id, 21);
    assert!(course.record(&db, Link::Task(18)).is_none());
    db.execute_batch(
        "UPDATE records SET scope='course/5' WHERE id=21;
        UPDATE records SET scope='task/7' WHERE id=77;",
    )
    .unwrap();
    assert!(course.record(&db, Link::Task(17)).is_none());
    assert!(course.record(&db, Link::Performance).is_none());
}
