use super::*;
use cu_brief_desktop::{catalog::Choice, search::FileType};

fn files() -> Connection {
    let db = archive();
    for (id, scope, kind, name, text) in [
        (1, "joined", "attachment", "Лекция_13.PDF", "Introduction"),
        (2, "joined", "attachment", "Лекция 130.pdf", "Лекция 13"),
        (3, "joined", "linked attachment", "Задачи.Pdf", "Лекция 13"),
        (4, "joined", "attachment", "Лекция 13.pdf.zip", "Лекция"),
        (5, "joined", "reply", "Лекция 13.pdf", "Лекция 13"),
        (6, "left", "attachment", "Лекция 13.pdf", "Недоступно"),
        (
            7,
            "joined",
            "archived attachment",
            "Ideas.ipynb",
            "Лекция 13",
        ),
        (8, "joined", "attachment", "notes.ODT", "Страница 3"),
        (9, "joined", "attachment", "class.ics", "calendar"),
        (10, "joined", "attachment", "Slides.pptx", "Talk"),
        (11, "joined", "attachment", "data.csv", "Marks"),
        (12, "joined", "attachment", "voice.ogg", "Audio"),
        (13, "joined", "attachment", "image.JPEG", "Photo"),
        (14, "joined", "attachment", "name.pdf1", "PDF"),
    ] {
        db.execute("INSERT INTO records(id,source,scope,kind,title,body,channel,author,published,due,url,state)
            VALUES(?1,'time',?2,?3,?4,?5,'Группа','Лекция','','','https://example.org','')",
            params![id,scope,kind,name,text]).unwrap();
    }
    db
}

fn ids(db: &Connection, q: &Query) -> Vec<i64> {
    find(db, q).unwrap().hits.iter().map(|h| h.id).collect()
}

#[test]
fn format_uses_the_last_extension_and_membership_and_ranked_filters_still_apply() {
    let db = files();
    let mut q = Query::default();
    for (kind, expected) in [
        (FileType::Pdf, vec![3, 2, 1]),
        (FileType::Code, vec![7]),
        (FileType::Documents, vec![8]),
        (FileType::Slides, vec![10]),
        (FileType::Tables, vec![11]),
        (FileType::Images, vec![13]),
        (FileType::Media, vec![12]),
        (FileType::Calendars, vec![9]),
        (FileType::Archives, vec![4]),
    ] {
        q.set_file_type(kind);
        assert!(q.files_only);
        assert_eq!(ids(&db, &q), expected);
    }
    q.set_file_type(FileType::Pdf);
    q.edit_text("Лекция 13".into());
    q.toggle_phrase();
    assert_eq!(ids(&db, &q).len(), 3);
    q.toggle_name_only();
    let page = find(&db, &q).unwrap();
    assert_eq!(page.hits.len(), 1);
    let hit = &page.hits[0];
    assert_eq!(hit.id, 1);
    assert!(!hit.title_marks.is_empty() && hit.excerpt_marks.is_empty());
    assert!(hit.anchor.is_none());
    q.toggle_phrase();
    q.edit_text("лек 13".into());
    assert_eq!(ids(&db, &q), vec![1]);
    for title in ["#4", "#5", "#6"] {
        q.edit_text(title.into());
        assert!(ids(&db, &q).is_empty());
    }
    q.edit_text("#3".into());
    assert_eq!(ids(&db, &q), vec![3]);
    q.select_source(Some("lms"));
    assert!(ids(&db, &q).is_empty());
}

#[test]
fn upgraded_archives_search_file_names_without_opening_the_full_text_index() {
    let db = files();
    db.execute_batch(
        "CREATE VIRTUAL TABLE file_names USING fts5(title);
         INSERT INTO file_names(rowid,title)
            SELECT id,title FROM records WHERE kind LIKE '%attachment';
         DROP TABLE idx;",
    )
    .unwrap();
    let mut q = Query::default();
    q.set_file_type(FileType::Pdf);
    assert_eq!(ids(&db, &q), [3, 2, 1]);
    q.toggle_name_only();
    q.edit_text("лек 13".into());
    let page = find(&db, &q).unwrap();
    assert_eq!(page.hits.len(), 1);
    let hit = &page.hits[0];
    assert_eq!(hit.id, 1);
    assert_eq!(hit.title_marks.len(), 2);
    assert_eq!(hit.excerpt, "Introduction");
    assert!(hit.excerpt_marks.is_empty() && hit.anchor.is_none());
    q.toggle_phrase();
    q.edit_text("лекция 13".into());
    assert_eq!(ids(&db, &q), [1]);
    q.edit_text("задачи".into());
    assert_eq!(ids(&db, &q), [3]);
}

#[test]
fn leaving_file_mode_resets_subfilters_without_discarding_the_search() {
    let mut q = Query::text("notes");
    q.offset = 30;
    q.set_file_type(FileType::Code);
    q.toggle_name_only();
    assert_eq!(q.offset, 0);
    q.toggle_files();
    assert!(!q.files_only && !q.name_only);
    assert_eq!(q.file_type, FileType::All);
    q.choose(Choice::Assignments);
    q.toggle_name_only();
    assert!(!q.assignments_only && q.files_only && q.name_only);
    q.choose(Choice::Assignments);
    assert!(q.assignments_only && !q.files_only && !q.name_only);
    q.set_file_type(FileType::Pdf);
    assert!(!q.assignments_only && q.files_only);
    q.clear_filters();
    assert_eq!(q, Query::text("notes"));
}

#[test]
fn rare_format_uses_the_title_index_and_stops_at_the_visible_page() {
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    let db = files();
    db.execute_batch("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<4000)
        INSERT INTO records SELECT i+1000,'time','joined','attachment','photo.PNG','', '', '', '', '', '', '' FROM n").unwrap();
    let work = Arc::new(AtomicUsize::new(0));
    let calls = work.clone();
    db.progress_handler(
        1000,
        Some(move || {
            calls.fetch_add(1, Ordering::Relaxed);
            false
        }),
    );
    let mut q = Query::default();
    q.set_file_type(FileType::Code);
    assert_eq!(ids(&db, &q), [7]);
    assert!(work.load(Ordering::Relaxed) < 12);
    q.set_file_type(FileType::Images);
    let page = find(&db, &q).unwrap();
    assert_eq!(page.hits.len(), PAGE_SIZE);
    assert!(page.more);
    assert!(work.load(Ordering::Relaxed) < 20);
    assert_eq!(page.hits[0].id, 5000);
    q.offset = PAGE_SIZE;
    assert_eq!(ids(&db, &q)[0], 5000 - PAGE_SIZE as i64);
}

#[test]
fn opening_a_format_menu_does_not_cancel_search_or_reset_the_page() {
    use cu_brief_desktop::search::SearchState;
    let mut state = SearchState::default();
    state.toggle_formats();
    assert!(!state.formats_open);
    state.query.set_file_type(FileType::Code);
    state.query.offset = 15;
    state.invalidate(false);
    let search = state.begin().unwrap();
    state.toggle_formats();
    assert!(state.formats_open && !search.cancelled());
    assert_eq!(state.query.offset, 15);
    state.toggle_filters();
    assert!(!state.formats_open);
    state.toggle_formats();
    state.leave();
    assert!(!state.formats_open);
}
