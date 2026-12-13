use super::*;

fn courses() -> Connection {
    let db = archive();
    db.execute_batch(
        "ALTER TABLE records ADD COLUMN key TEXT DEFAULT '';
         ALTER TABLE records ADD COLUMN parent TEXT DEFAULT '';",
    )
    .unwrap();
    // Two identically named courses reuse lesson numbers. A task may have
    // been archived before its lesson, and a file before its assignment.
    for (id, scope, key, parent, kind, body) in [
        (
            1,
            "task/1",
            "task/file/a",
            "task",
            "attachment",
            "proof in assignment",
        ),
        (
            2,
            "task/1",
            "task",
            "",
            "assignment",
            "course: id: 7\nlongread: id: 4",
        ),
        (3, "task/1", "comment/x", "task", "comment", "proof here"),
        (
            4,
            "task/1",
            "comment/x/file/b",
            "comment/x",
            "attachment",
            "proof correction",
        ),
        (5, "course/7", "course/7", "", "course", ""),
        (6, "course/7", "theme/9", "", "theme", ""),
        (7, "course/7", "lesson/4", "theme/9", "lesson", ""),
        (8, "course/7", "lesson/4/2", "lesson/4", "material", ""),
        (
            9,
            "course/7",
            "lesson/4/2/file/a",
            "lesson/4/2",
            "attachment",
            "proof in handout",
        ),
        (10, "course/7", "lesson/42", "theme/9", "lesson", ""),
        (11, "course/7", "theme/1", "", "theme", ""),
        (
            12,
            "course/7",
            "lesson/42/2",
            "lesson/42",
            "material",
            "proof on sibling",
        ),
        (13, "course/71", "course/71", "", "course", ""),
        (14, "course/71", "theme/9", "", "theme", ""),
        (15, "course/71", "lesson/4", "theme/9", "lesson", ""),
        (
            16,
            "task/2",
            "task",
            "",
            "assignment",
            "course: id: 71\nlongread: id: 4",
        ),
        (
            17,
            "task/3",
            "task",
            "",
            "assignment",
            "summary: course: id: 7\nlongread: id: 4",
        ),
        (
            18,
            "task/4",
            "task",
            "",
            "assignment",
            "course: id: 7\nlongread: id: 4x",
        ),
        (
            19,
            "task/5",
            "task/file/b",
            "task",
            "attachment",
            "proof in unknown course",
        ),
    ] {
        db.execute(
            "INSERT INTO records VALUES (?1,'lms',?2,?3,'Week 13',?4,'Course','Sam','','','','',?5,?6)",
            params![id,scope,kind,body,key,parent],
        ).unwrap();
    }
    db.execute("INSERT INTO records VALUES(20,'mail','course/7','attachment','Week 13','proof in mail','','','','','','','lesson/4/file/a','lesson/4')", []).unwrap();
    db
}

#[test]
fn course_directory_counts_exact_lms_relationships_and_no_other_scopes() {
    use cu_brief_desktop::catalog::Place::*;
    let db = courses();
    let mut q = Query::default();
    q.picker = Some(All);
    let result = find(&db, &q).unwrap();
    assert!(result.hits.is_empty());
    let panel = result.panel.unwrap();
    assert_eq!(panel.children.len(), 2);
    let first = panel
        .children
        .iter()
        .find(|n| n.place == Course(7))
        .unwrap();
    assert_eq!((first.records, first.assignments, first.files), (13, 2, 3));
    q.picker = Some(Course(7));
    let topics = find(&db, &q).unwrap().panel.unwrap();
    assert_eq!(topics.children.len(), 2);
    assert_eq!(topics.children[0].place, Topic(7, 9));
    assert_eq!(topics.children[0].records, 10);
    q.picker = Some(Topic(7, 9));
    let lessons = find(&db, &q).unwrap().panel.unwrap();
    assert_eq!(lessons.children.len(), 2);
    assert_eq!(lessons.children[0].place, Lesson(7, 9, 4));
    assert_eq!(lessons.children[0].files, 3);
    assert_eq!(lessons.children[0].assignments, 1);
    assert_eq!(lessons.children[0].records, 7);
}

#[test]
fn course_paths_apply_to_full_text_files_exact_ids_and_pagination() {
    use cu_brief_desktop::catalog::Place::*;
    let db = courses();
    let mut q = Query {
        within: Lesson(7, 9, 4),
        ..Query::default()
    };
    let ids = |q: &Query| {
        find(&db, q)
            .unwrap()
            .hits
            .iter()
            .map(|h| h.id)
            .collect::<Vec<_>>()
    };
    assert_eq!(ids(&q), [9, 8, 7, 4, 3, 2, 1]);
    let panel = find(&db, &q).unwrap().panel.unwrap();
    assert_eq!(
        panel.trail.iter().map(|n| n.place).collect::<Vec<_>>(),
        [Course(7), Topic(7, 9), Lesson(7, 9, 4)]
    );
    q.assignments_only = true;
    assert_eq!(ids(&q), [2]);
    q.assignments_only = false;
    q.files_only = true;
    assert_eq!(ids(&q), [9, 4, 1]);
    q.offset = 2;
    assert_eq!(ids(&q), [1]);
    q.offset = 0;
    q.text = "proo".to_string();
    let page = find(&db, &q).unwrap();
    assert_eq!(page.hits.len(), 3);
    assert!(page
        .hits
        .iter()
        .all(|h| h.anchor.as_ref().unwrap().locate(&db, h.id).is_some()));
    q.text = "#4".to_string();
    assert_eq!(ids(&q), [4]);
    q.text = "#20".to_string();
    assert!(ids(&q).is_empty());
    q.files_only = false;
    q.text.clear();
    q.within = Lesson(7, 1, 4);
    assert!(ids(&q).is_empty());
    q.within = Course(404);
    assert!(ids(&q).is_empty());
    assert!(find(&db, &q).unwrap().panel.unwrap().missing);
}

#[test]
fn recent_changes_follow_lesson_membership_for_files_ids_and_text() {
    use cu_brief_desktop::catalog::Place::*;
    use cu_brief_desktop::search::{FileType, Period};
    let db = courses();
    db.execute_batch(
        "CREATE TABLE record_changes(record_id INTEGER PRIMARY KEY, source TEXT,
                changed_at INTEGER, reason TEXT);
         CREATE TABLE change_tracking(singleton INTEGER PRIMARY KEY, started_at INTEGER);
         INSERT INTO change_tracking VALUES(1,unixepoch()-7200);
         INSERT INTO record_changes SELECT id,source,unixepoch()-id,'updated' FROM records;
         UPDATE record_changes SET changed_at=unixepoch()-90000 WHERE record_id=4;
         UPDATE records SET title='Week 13.pdf' WHERE id IN (4,9,20);
         INSERT INTO idx(idx) VALUES('rebuild');",
    )
    .unwrap();
    let mut q = Query {
        within: Lesson(7, 9, 4),
        period: Some(Period::Day),
        source: Some("lms"),
        files_only: true,
        ..Query::default()
    };
    let ids = |q: &Query| {
        find(&db, q)
            .unwrap()
            .hits
            .iter()
            .map(|h| h.id)
            .collect::<Vec<_>>()
    };
    assert_eq!(ids(&q), [1, 9]);
    q.text = "proo".to_owned();
    assert_eq!(ids(&q), [1, 9]);
    q.text = "#4".to_owned();
    assert!(ids(&q).is_empty());
    q.period = Some(Period::Week);
    assert_eq!(ids(&q), [4]);
    q.text.clear();
    q.set_file_type(FileType::Pdf);
    assert_eq!(ids(&q), [9, 4]);
    q.period = Some(Period::Day);
    assert_eq!(ids(&q), [9]);
    q.edit_text("proof".to_owned());
    assert_eq!(ids(&q), [9]);
    q.toggle_name_only();
    assert!(ids(&q).is_empty());
    q.edit_text("week".to_owned());
    assert_eq!(ids(&q), [9]);
    q.period = None;
    let mut ranked = ids(&q);
    ranked.sort();
    assert_eq!(ranked, [4, 9]);
    q.within = Course(404);
    assert!(ids(&q).is_empty());
}

#[test]
fn browsing_and_cancelling_preserves_filters_but_changing_source_releases_lms() {
    use cu_brief_desktop::catalog::{Choice::*, Place::*};
    let mut q = Query {
        text: "course".into(),
        source: Some("time"),
        files_only: true,
        offset: 30,
        ..Query::default()
    };
    q.choose(Browse(All));
    q.choose(Close);
    assert_eq!(q.source, Some("time"));
    assert_eq!(q.offset, 30);
    q.choose(Browse(All));
    q.choose(Select(Course(7)));
    assert_eq!(q.source, Some("lms"));
    assert_eq!(q.offset, 0);
    assert!(q.files_only);
    assert_eq!(q.text, "course");
    q.choose(Assignments);
    assert!(q.assignments_only && !q.files_only);
    q.toggle_files();
    assert!(q.files_only && !q.assignments_only);
    q.select_source(Some("mail"));
    assert_eq!(q.within, All);
    assert!(q.files_only && !q.assignments_only);
    assert_eq!(q.source, Some("mail"));
}

#[test]
fn older_courses_with_only_assignments_stay_browsable_without_inventing_lessons() {
    use cu_brief_desktop::catalog::Place::*;
    let db = courses();
    db.execute("INSERT INTO records VALUES (30,'lms','task/5','assignment','title','course: id: 82'||char(10)||'longread: id: 4','Older course','','','','','archived','task','')", []).unwrap();
    let mut q = Query {
        picker: Some(All),
        ..Query::default()
    };
    let panel = find(&db, &q).unwrap().panel.unwrap();
    let old = panel.children.last().unwrap();
    assert_eq!(old.place, Course(82));
    assert_eq!(old.title, "Older course");
    assert_eq!((old.files, old.assignments, old.records), (1, 1, 2));
    q.picker = None;
    q.within = Course(82);
    let result = find(&db, &q).unwrap();
    assert_eq!(result.hits.len(), 2);
    assert!(result.panel.unwrap().children.is_empty());
    db.execute("DELETE FROM records WHERE id=30", []).unwrap();
    let gone = find(&db, &q).unwrap();
    assert!(gone.hits.is_empty() && gone.panel.unwrap().missing);
}

#[test]
fn course_controls_survive_debounce_and_chooser_round_trips() {
    use cu_brief_desktop::{
        catalog::{Choice::*, Place::*},
        search::SearchState,
    };
    let db = courses();
    let mut state = SearchState::default();
    state.query.choose(Select(Course(7)));
    state.invalidate(false);
    let load = |s: &mut SearchState| {
        let job = s.begin().unwrap();
        s.finish(job.revision, find(&db, &job.query));
    };
    load(&mut state);
    assert_eq!(state.course_panel().unwrap().children.len(), 2);
    state.query.choose(Browse(Course(7)));
    state.invalidate(false);
    load(&mut state);
    state.query.choose(Close);
    state.invalidate(false);
    assert_eq!(state.course_panel().unwrap().children.len(), 2);
    load(&mut state);
    state.invalidate(true);
    assert_eq!(state.course_panel().unwrap().children.len(), 2);
    state.query.choose(Assignments);
    state.query.choose(Select(All));
    assert!(!state.query.assignments_only);
    assert!(state.course_panel().is_none());
}

#[test]
fn course_prefix_does_not_rank_unrelated_history() {
    use cu_brief_desktop::catalog::Place;
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    let db = courses();
    db.execute_batch(
        "CREATE INDEX by_source_id ON records(source);
         WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<5000)
         INSERT INTO records(id,source,scope,key,kind,title,body,author,channel,due,published,url,state)
         SELECT 100+i,'time','joined',i,'message','proof','proof from a different source','','','','','','' FROM n;"
    ).unwrap();
    let chunks = Arc::new(AtomicUsize::new(0));
    let calls = chunks.clone();
    db.progress_handler(
        1000,
        Some(move || {
            calls.fetch_add(1, Ordering::Relaxed);
            false
        }),
    );
    let mut q = Query::text("proof");
    q.source = Some("lms");
    q.within = Place::Lesson(7, 9, 4);
    let scoped = find(&db, &q).unwrap();
    let operations = chunks.load(Ordering::Relaxed);
    q.within = Place::All;
    let unbounded = find(&db, &q).unwrap();
    let same: Vec<_> = unbounded
        .hits
        .iter()
        .filter(|h| [1, 3, 4, 9].contains(&h.id))
        .map(|h| (h.id, &h.excerpt))
        .collect();
    assert_eq!(
        scoped
            .hits
            .iter()
            .map(|h| (h.id, &h.excerpt))
            .collect::<Vec<_>>(),
        same
    );
    let baseline = chunks.load(Ordering::Relaxed) - operations;
    assert!(
        operations * 2 < baseline,
        "scope {operations}, unbounded {baseline}"
    );
}
