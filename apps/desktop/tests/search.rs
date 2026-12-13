use cu_brief_desktop::search::{find, Query, SearchError, PAGE_SIZE};
use rusqlite::{params, Connection};

#[test]
fn arrow_request_uses_latest_results_once_and_never_implicitly_opens_an_id() {
    use cu_brief_desktop::search::{Results, SearchState};
    let mut state = SearchState::default();
    state.query.edit_text("#17".into());
    state.invalidate(true);
    state.queue_first(true);
    assert!(state.waiting().is_none());
    let first = state.begin().unwrap();
    assert!(!state.take_first());
    state.refresh();
    state.finish(first.revision, Ok(Results::default()));
    assert!(!state.take_first());
    let refreshed = state.begin().unwrap();
    state.finish(refreshed.revision, Ok(Results::default()));
    assert!(state.take_open().is_none());
    assert!(state.take_first());
    assert!(!state.take_first());
    for action in ["edit", "leave", "up", "submit"] {
        state.invalidate(true);
        state.queue_first(true);
        match action {
            "edit" => state.invalidate(false),
            "leave" => state.leave(),
            "up" => state.queue_first(false),
            _ => state.submit(),
        }
        if let Some(job) = state.begin() {
            state.finish(job.revision, Ok(Results::default()));
        }
        assert!(!state.take_first(), "{action}");
    }
}

fn archive() -> Connection {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE records(
            id INTEGER PRIMARY KEY, source TEXT, scope TEXT, kind TEXT, title TEXT,
            body TEXT, channel TEXT, author TEXT, published TEXT, due TEXT, url TEXT, state TEXT);
         CREATE TABLE channels(id TEXT PRIMARY KEY,joined INTEGER NOT NULL);
         INSERT INTO channels VALUES ('left',0),('joined',1);
         CREATE VIRTUAL TABLE idx USING fts5(title, body, channel, author,
             content='records',content_rowid='id');
         CREATE TRIGGER ins AFTER INSERT ON records BEGIN
           INSERT INTO idx(rowid,title,body,channel,author)
           VALUES(new.id,new.title,new.body,new.channel,new.author);
         END;",
    )
    .unwrap();
    db
}

fn insert(db: &Connection, id: i64, source: &str, scope: &str, kind: &str, text: &str) {
    db.execute(
        "INSERT INTO records (id,source,scope,kind,title,body,channel,author,published,due,url,state)
         VALUES (?1,?2,?3,?4,'Week 13',?5,'Course','Sam','','','','')",
        params![id, source, scope, kind, text],
    )
    .unwrap();
}

#[test]
fn small_source_ranks_only_visible_matches_and_keeps_stable_pages() {
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    let db = archive();
    db.execute_batch("CREATE INDEX by_source ON records(source)")
        .unwrap();
    for id in 1..=2000 {
        insert(&db, id, "lms", "course", "lesson", "algebra");
    }
    insert(&db, 2001, "time", "left", "message", "algebra");
    for i in 0..20 {
        let body = if i % 2 == 0 {
            "algebra"
        } else {
            "algebra probability"
        };
        insert(&db, 2002 + i, "time", "joined", "message", body);
    }
    let mut query = Query::text("alge");
    query.select_source(Some("time"));
    let chunks = Arc::new(AtomicUsize::new(0));
    let counter = chunks.clone();
    db.progress_handler(
        500,
        Some(move || {
            counter.fetch_add(1, Ordering::Relaxed);
            false
        }),
    );
    let first = find(&db, &query).unwrap();
    db.progress_handler(0, None::<fn() -> bool>);
    assert!(first.more);
    query.offset = PAGE_SIZE;
    let second = find(&db, &query).unwrap();
    assert!(!second.more);
    let hits = first.hits.iter().chain(&second.hits);
    assert!(hits.clone().all(|hit| !hit.excerpt_marks.is_empty()));
    assert_eq!(
        hits.map(|hit| hit.id - 2002).collect::<Vec<_>>(),
        (0..20)
            .step_by(2)
            .chain((1..20).step_by(2))
            .collect::<Vec<_>>()
    );
    let count = chunks.load(Ordering::Relaxed);
    assert!(count < 70, "ranked unrelated hits, chunks={count}");
}

#[test]
fn recently_added_first_skips_hidden_records_and_preserves_every_page_and_match() {
    let db = archive();
    insert(
        &db,
        1,
        "lms",
        "course",
        "attachment",
        "algebra algebra algebra",
    );
    for id in 2..=22 {
        insert(
            &db,
            id,
            "time",
            "joined",
            "message",
            "practice notes on algebra today",
        );
    }
    insert(&db, 23, "time", "left", "message", "algebra");
    let mut query = Query::text("alge");
    assert!(query.can_sort());
    assert_eq!(find(&db, &query).unwrap().hits[0].id, 1);
    query.offset = PAGE_SIZE;
    query.toggle_added_first();
    assert_eq!(query.offset, 0);
    let first = find(&db, &query).unwrap();
    assert_eq!(first.hits[0].id, 22);
    assert!(first.more);
    assert!(first.hits.iter().all(|h| h.anchor.is_some()));
    query.offset = PAGE_SIZE;
    let last = find(&db, &query).unwrap();
    assert!(!last.more);
    assert_eq!(
        first
            .hits
            .iter()
            .chain(&last.hits)
            .map(|h| h.id)
            .collect::<Vec<_>>(),
        (1..=22).rev().collect::<Vec<_>>()
    );
    query.select_source(Some("lms"));
    query.toggle_files();
    assert_eq!(find(&db, &query).unwrap().hits[0].id, 1);
    query.toggle_added_first();
    assert!(!query.added_first);
}

#[test]
fn archive_sort_applies_only_to_word_search_and_resets_with_a_fresh_query() {
    for text in ["", "   ", "#7", "..."] {
        let mut query = Query::text(text);
        assert!(!query.can_sort());
        query.toggle_added_first();
        assert!(!query.added_first);
    }
    let mut query = Query::text("неделя");
    query.toggle_added_first();
    query.edit_text("неделя 13".into());
    assert!(query.added_first);
    query.edit_text(String::new());
    query.edit_text("math".into());
    assert!(!query.added_first);
}

#[test]
fn mail_browsing_prefers_the_letter_but_body_hits_still_point_to_the_original() {
    let db = archive();
    let text =
        "From: university\nTo: student\nDate: Monday\nMessage-ID: <envelope>\nСдача проекта завтра";
    insert(&db, 1, "mail", "folder", "email", text);
    for query in ["", "Week"] {
        let page = find(&db, &Query::text(query)).unwrap();
        assert_eq!(page.hits[0].excerpt, "Сдача проекта завтра");
    }
    for query in ["проект", "envelope"] {
        let page = find(&db, &Query::text(query)).unwrap();
        let range = page.hits[0]
            .anchor
            .as_ref()
            .unwrap()
            .locate(&db, 1)
            .unwrap();
        assert_eq!(
            text.chars()
                .skip(range.start)
                .take(range.len())
                .collect::<String>()
                .trim_end_matches('а'),
            query
        );
    }
}

#[test]
fn match_jumps_do_not_follow_old_hits_after_leaving_a_conversation() {
    let db = archive();
    insert(&db, 1, "time", "joined", "reply", "local deadline for math");
    let results = find(&db, &Query::text("deadline")).unwrap();
    let anchor = results.hits[0].anchor.as_ref().unwrap();
    assert!(anchor.locate(&db, 1).is_some());
    db.execute("UPDATE channels SET joined=0 WHERE id='joined'", [])
        .unwrap();
    assert!(anchor.locate(&db, 1).is_none());
}

#[test]
fn disclosing_filters_preserves_live_search_and_clear_filters_keeps_the_text() {
    use cu_brief_desktop::search::{Period, SearchState};
    let mut state = SearchState::default();
    state.query = Query::text("Кейс 3");
    state.query.choose_chat(5);
    state.query.toggle_files();
    state.query.toggle_phrase();
    state.query.period = Some(Period::Week);
    state.query.offset = PAGE_SIZE;
    state.invalidate(false);
    let job = state.begin().unwrap();
    assert!(!state.filters_open);
    state.toggle_filters();
    assert!(state.filters_open);
    assert_eq!(job.query, state.query);
    assert!(!job.cancelled());
    state.toggle_filters();
    assert!(!state.filters_open);
    assert!(!job.cancelled());
    state.query.clear_filters();
    assert_eq!(state.query, Query::text("Кейс 3"));
}

#[test]
fn phrase_mode_matches_whole_tokens_inside_one_field_with_a_reader_destination() {
    let db = archive();
    for (id, text) in [
        (1, "🔍 Кейс №3"),
        (2, "кейс 30"),
        (3, "Кейс по экономике 3"),
        (4, "3 кейс"),
    ] {
        insert(&db, id, "lms", "course", "attachment", text);
    }
    insert(&db, 5, "time", "left", "message", "Кейс 3");
    let mut q = Query::text("кейс 3");
    assert_eq!(find(&db, &q).unwrap().hits.len(), 4);
    q.files_only = true;
    q.offset = 15;
    q.toggle_phrase();
    assert_eq!(q.offset, 0);
    assert_eq!(q.text, "кейс 3");
    assert!(q.files_only && q.phrase);
    let result = find(&db, &q).unwrap();
    assert_eq!(result.hits.len(), 1);
    let hit = &result.hits[0];
    assert_eq!(hit.id, 1);
    assert_eq!(&hit.excerpt[hit.excerpt_marks[0].clone()], "Кейс №3");
    assert_eq!(hit.anchor.as_ref().unwrap().locate(&db, 1), Some(2..9));
    assert_eq!(q.typing_delay(), Query::text("слово").typing_delay());
    q.text = "Week 13 кейс".into();
    assert!(find(&db, &q).unwrap().hits.is_empty());
    q.text = "week 1".into();
    assert!(find(&db, &q).unwrap().hits.is_empty());
    q.text = "Week 13".into();
    let result = find(&db, &q).unwrap();
    assert_eq!(result.hits.len(), 4);
    assert_eq!(result.hits[0].title_marks.first(), Some(&(0..7)));
    q.text = "#4".into();
    assert_eq!(find(&db, &q).unwrap().hits[0].id, 4);
}

#[test]
fn finds_literal_multilingual_prefixes_and_snippets_inside_documents() {
    let db = archive();
    insert(
        &db,
        1,
        "lms",
        "course",
        "attachment",
        &format!(
            "{}Сходимости и ЦПТ. {}",
            "introduction ".repeat(1000),
            "page ".repeat(200)
        ),
    );
    insert(&db, 2, "lms", "course", "attachment", "ЦПТ");
    let page = find(&db, &Query::text("week_13 «сходим» ЦП*")).unwrap();
    assert_eq!(page.hits.len(), 1);
    let hit = &page.hits[0];
    assert_eq!(hit.id, 1);
    assert!(hit.excerpt.contains("Сходимости и ЦПТ"));
    assert!(hit.excerpt.chars().count() <= 320);
    assert!(!hit.has_link);
    assert!(hit
        .interval(cu_brief_desktop::preferences::Zone::Moscow)
        .is_none());
    assert!(find(&db, &Query::text("]['?*")).unwrap().hits.is_empty());
    assert!(find(&db, &Query::text("Week OR *"))
        .unwrap()
        .hits
        .is_empty());
    assert_eq!(
        find(&db, &Query::text(&"abc ".repeat(100))).unwrap_err(),
        SearchError::TooLong
    );
}

#[test]
fn large_document_keeps_the_match_and_reader_offset_after_long_separator_runs() {
    let db = archive();
    let before = format!("{}{}\n", "Введение 📊 ".repeat(2600), "·".repeat(900));
    let body = format!("{before}Порядок сдачи №3. {}", "Справка ".repeat(300));
    insert(&db, 1, "lms", "course", "attachment", &body);
    for (text, phrase, expected) in [
        ("поря", false, "Порядок"),
        ("поря сдач", false, "Порядок"),
        ("порядок сдачи 3", true, "Порядок сдачи №3"),
    ] {
        let query = Query {
            phrase,
            ..Query::text(text)
        };
        let result = find(&db, &query).unwrap();
        let hit = &result.hits[0];
        assert!(hit.excerpt.chars().count() <= 320);
        assert!(hit.excerpt.contains(expected), "{}", hit.excerpt);
        assert!(!hit.excerpt.contains("········"));
        assert_eq!(&hit.excerpt[hit.excerpt_marks[0].clone()], expected);
        let start = before.chars().count();
        let position = hit.anchor.as_ref().unwrap().locate(&db, 1);
        assert_eq!(position, Some(start..start + expected.chars().count()));
    }

    // A match in a title alone must not emit a long unmarked document or
    // invent a jump destination in its body.
    let result = find(&db, &Query::text("week")).unwrap();
    let hit = &result.hits[0];
    assert!(hit.excerpt.chars().count() <= 320);
    assert!(!hit.title_marks.is_empty());
    assert!(hit.excerpt_marks.is_empty());
    assert!(hit.anchor.is_none());
}

#[test]
fn excludes_left_channels_for_all_modes_and_filters_before_pagination() {
    let db = archive();
    for i in 1..=PAGE_SIZE as i64 + 1 {
        insert(&db, i, "time", "joined", "message", "new homework");
    }
    insert(&db, 100, "time", "left", "message", "new homework");
    insert(&db, 101, "time", "other", "attachment", "new homework");
    insert(
        &db,
        102,
        "lms",
        "course",
        "linked attachment",
        "new homework",
    );
    insert(&db, 103, "time", "left", "attachment", "new homework");
    let first = find(&db, &Query::default()).unwrap();
    assert!(first.more);
    assert_eq!(first.hits.len(), PAGE_SIZE);
    assert_eq!(first.hits[0].id, 102);
    assert_eq!(first.hits[1].id, 101);
    assert!(!first.hits.iter().any(|h| h.id == 100));
    let mut q = Query::text("new");
    q.source = Some("time");
    let page = find(&db, &q).unwrap();
    assert!(page.more);
    assert_eq!(page.hits.len(), PAGE_SIZE);
    q.offset = PAGE_SIZE;
    let last = find(&db, &q).unwrap();
    assert!(!last.more);
    assert_eq!(last.hits.len(), 2);
    assert!(last.hits.iter().all(|h| h.id != 100
        && h.id != 103
        && h.source == "time"
        && !page.hits.iter().any(|p| p.id == h.id)));
    q.offset = 0;
    q.files_only = true;
    let filtered = find(&db, &q).unwrap();
    assert_eq!(filtered.hits.len(), 1);
    assert_eq!(filtered.hits[0].id, 101);
    q.source = None;
    assert_eq!(find(&db, &q).unwrap().hits.len(), 2);
    assert!(find(&db, &Query::text("#100")).unwrap().hits.is_empty());
    assert_eq!(
        find(&db, &Query::text(" #102 ")).unwrap().hits[0].kind,
        "linked attachment"
    );
    q.text = "#1".into();
    assert!(find(&db, &q).unwrap().hits.is_empty());
}

#[test]
fn event_intervals_preserve_original_wall_times_and_dates() {
    use cu_brief_desktop::preferences::Zone;
    let db = archive();
    insert(
        &db,
        1,
        "yandex",
        "cal",
        "event",
        "DTSTART: 20261209\nDTEND: 20261210",
    );
    db.execute(
        "UPDATE records SET due='20261209',url='https://calendar.yandex.ru/'",
        [],
    )
    .unwrap();
    let page = find(&db, &Query::text("#1")).unwrap();
    let (at, end, day) = page.hits[0].interval(Zone::London).unwrap();
    assert!(day && page.hits[0].has_link);
    assert_eq!(at.date_naive().to_string(), "2026-12-09");
    assert_eq!(end.unwrap().date_naive().to_string(), "2026-12-10");
}

#[test]
fn latest_files_do_not_sort_the_attachment_history() {
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    let db = archive();
    db.execute_batch(
        "CREATE INDEX by_kind_published ON records(kind,published);
        CREATE INDEX by_source_id ON records(source);",
    )
    .unwrap();
    for i in 1..=1000 {
        insert(&db, i, "time", "joined", "attachment", "notes");
    }
    for source in [None, Some("time")] {
        let chunks = Arc::new(AtomicUsize::new(0));
        let counter = chunks.clone();
        db.progress_handler(
            500,
            Some(move || {
                counter.fetch_add(1, Ordering::Relaxed);
                false
            }),
        );
        let q = Query {
            source,
            files_only: true,
            ..Query::default()
        };
        let page = find(&db, &q).unwrap();
        assert_eq!(page.hits[0].id, 1000);
        assert!(chunks.load(Ordering::Relaxed) < 10);
    }
}

#[test]
fn background_refresh_preserves_results_and_does_not_override_ongoing_typing() {
    use cu_brief_desktop::search::{Results, SearchState};
    let mut state = SearchState::default();
    state.query.text = "стат".into();
    state.query.offset = 15;
    state.invalidate(false);
    let job = state.begin().unwrap();
    state.finish(job.revision, Ok(Results::default()));
    state.refresh();
    assert!(state.results.is_some());
    let recheck = state.begin().unwrap();
    assert_eq!(recheck.query.offset, 15);
    state.query.text = "стати".into();
    state.invalidate(true);
    let waiting = state.waiting().unwrap();
    state.refresh();
    assert_eq!(state.waiting(), Some(waiting));
    assert!(recheck.cancelled());
    state.finish(recheck.revision, Ok(Results::default()));
    assert!(state.results.is_none());
    state.ready(waiting);
    let current = state.begin().unwrap();
    assert_eq!(current.query.text, "стати");
    state.refresh();
    assert!(current.cancelled());
    assert!(state.begin().is_none());
    state.finish(current.revision, Ok(Results::default()));
    assert!(state.begin().is_some());
}

#[test]
fn enter_opens_only_the_exact_archive_number_once_even_when_typing_is_debounced() {
    use cu_brief_desktop::search::SearchState;
    let db = archive();
    insert(&db, 12, "mail", "folder", "email", "Letter");
    let mut state = SearchState::default();
    state.query = Query::text(" #012 ");
    state.invalidate(true);
    state.submit();
    assert!(state.take_open().is_none());
    let job = state.begin().unwrap();
    state.submit();
    assert!(!job.cancelled());
    state.finish(job.revision, find(&db, &job.query));
    assert_eq!(state.take_open(), Some(12));
    assert_eq!(state.take_open(), None);
    state.submit();
    assert_eq!(state.take_open(), Some(12));
    assert!(state.begin().is_none());
    for text in ["Letter", "#12x", "#13", "#999999999999999999999999"] {
        state.query = Query::text(text);
        state.invalidate(true);
        state.submit();
        let job = state.begin().unwrap();
        state.finish(job.revision, find(&db, &job.query));
        assert_eq!(state.take_open(), None);
    }
}

#[test]
fn submitted_ids_cannot_escape_filters_or_open_after_query_change_or_leaving() {
    use cu_brief_desktop::search::SearchState;
    let db = archive();
    insert(&db, 1, "lms", "course", "lesson", "A");
    insert(&db, 2, "lms", "course", "lesson", "B");
    let mut state = SearchState::default();
    state.query = Query::text("#1");
    state.invalidate(true);
    state.submit();
    let old = state.begin().unwrap();
    state.query.text = "#2".to_owned();
    state.invalidate(false);
    state.finish(old.revision, find(&db, &old.query));
    let next = state.begin().unwrap();
    state.finish(next.revision, find(&db, &next.query));
    assert_eq!(state.take_open(), None);
    state.query.files_only = true;
    state.invalidate(false);
    state.submit();
    let filtered = state.begin().unwrap();
    state.finish(filtered.revision, find(&db, &filtered.query));
    assert_eq!(state.take_open(), None);
    state.query.files_only = false;
    state.invalidate(false);
    state.submit();
    let final_job = state.begin().unwrap();
    state.leave();
    state.finish(final_job.revision, find(&db, &final_job.query));
    assert_eq!(state.take_open(), None);
}

#[test]
fn desktop_numeric_search_keeps_word_prefixes_and_can_expand_numbers_again() {
    let db = archive();
    for (id, body) in [
        (1, "Кейс №3"),
        (2, "3 новый кейс"),
        (3, "Кейс 30"),
        (4, "3B кейс"),
        (5, "105S1"),
    ] {
        insert(&db, id, "lms", "course", "attachment", body);
    }
    insert(&db, 6, "time", "left", "message", "Кейс 3");
    let mut q = Query::default();
    q.files_only = true;
    q.edit_text("кей".into());
    assert!(!q.has_number_filter());
    q.edit_text("кей 3".into());
    assert!(q.has_number_filter() && q.whole_numbers);
    assert_eq!(q.typing_delay(), Query::text("кей").typing_delay());
    let mut ids = find(&db, &q)
        .unwrap()
        .hits
        .iter()
        .map(|h| h.id)
        .collect::<Vec<_>>();
    ids.sort_unstable();
    assert_eq!(ids, [1, 2]);
    q.offset = 15;
    q.toggle_numbers();
    assert_eq!(q.offset, 0);
    assert!(q.files_only && !q.whole_numbers);
    assert!(q.typing_delay() > Query::text("кей").typing_delay());
    q.edit_text("кейс 3".into());
    assert_eq!(find(&db, &q).unwrap().hits.len(), 4);
    q.toggle_phrase();
    assert!(!q.has_number_filter());
    assert_eq!(find(&db, &q).unwrap().hits.len(), 1);
    q.toggle_phrase();
    q.edit_text(String::new());
    q.edit_text("105S".into());
    assert!(!q.has_number_filter());
    assert_eq!(find(&db, &q).unwrap().hits[0].id, 5);
    q.edit_text("#3".into());
    assert!(!q.has_number_filter());
    assert_eq!(find(&db, &q).unwrap().hits[0].id, 3);
    q.edit_text("3".into());
    assert!(q.has_number_filter() && q.whole_numbers);
    assert_eq!(find(&db, &q).unwrap().hits.len(), 2);
    q.clear_filters();
    assert_eq!(q.text, "3");
    assert!(!q.whole_numbers);
}

#[test]
fn short_prefix_search_waits_for_typing_but_enter_and_ids_stay_quick() {
    use cu_brief_desktop::search::SearchState;
    let quick = Query::text("статистик").typing_delay();
    assert!(Query::text("В").typing_delay() > quick);
    assert!(Query::text(" a ").typing_delay() > quick);
    assert!(Query::text("математика и").typing_delay() > quick);
    assert_eq!(Query::text("#7").typing_delay(), quick);
    assert_eq!(Query::text("ДЗ").typing_delay(), quick);
    let mut state = SearchState::default();
    state.query.text = "Я".into();
    state.invalidate(true);
    assert!(state.begin().is_none());
    state.submit();
    assert!(state.begin().is_some());
}

#[test]
fn latest_request_wins_and_only_one_worker_runs() {
    use cu_brief_desktop::search::{Results, SearchState};
    let mut state = SearchState::default();
    state.invalidate(false);
    let old = state.begin().unwrap();
    assert!(state.begin().is_none());
    state.query.text = "a".into();
    state.invalidate(true);
    let earlier = state.waiting().unwrap();
    assert!(old.cancelled());
    state.query.text = "ab".into();
    state.invalidate(true);
    state.ready(earlier);
    assert!(state.waiting().is_some());
    state.ready(state.waiting().unwrap());
    assert!(state.begin().is_none());
    state.finish(old.revision, Err(SearchError::Unavailable));
    assert!(state.results.is_none());
    let latest = state.begin().unwrap();
    assert_eq!(latest.query.text, "ab");
    assert!(!latest.cancelled());
    state.finish(latest.revision, Ok(Results::default()));
    assert!(state.results.as_ref().unwrap().is_ok());
    assert!(state.begin().is_none());
    state.invalidate(false);
    let leaving = state.begin().unwrap();
    state.leave();
    assert!(leaving.cancelled());
    state.finish(leaving.revision, Ok(Results::default()));
    assert!(state.results.is_none());
    assert!(state.begin().is_none());
}

#[test]
fn marks_only_actual_terms_and_locates_the_passage_in_unicode_characters() {
    let db = archive();
    let prefix = "Лекция с примером 📚\n".repeat(900);
    let body = format!("{prefix}Обсудим\n  Сходимость случайных величин.\nИ ещё один пример.");
    insert(&db, 200, "lms", "course", "attachment", &body);
    let page = find(&db, &Query::text("week сход")).unwrap();
    let hit = &page.hits[0];
    assert_eq!(&hit.title[hit.title_marks[0].clone()], "Week");
    assert_eq!(&hit.excerpt[hit.excerpt_marks[0].clone()], "Сходимость");
    let anchor = hit.anchor.as_ref().unwrap();
    let location = anchor.locate(&db, hit.id).unwrap();
    assert_eq!(
        location.start,
        prefix.chars().count() + "Обсудим\n  ".chars().count()
    );
    assert_eq!(location.end - location.start, "Сходимость".chars().count());
    db.execute(
        "UPDATE records SET body='new edition' WHERE id=?1",
        [hit.id],
    )
    .unwrap();
    assert!(anchor.locate(&db, hit.id).is_none());
}

#[test]
fn title_only_matches_have_no_fake_text_destination() {
    let db = archive();
    insert(
        &db,
        1,
        "lms",
        "course",
        "lesson",
        "Some prose that isn't the title.",
    );
    let page = find(&db, &Query::text("Week")).unwrap();
    assert!(page.hits[0].anchor.is_none());
    assert!(page.hits[0].excerpt_marks.is_empty());
    assert_eq!(page.hits[0].title, "Week 13");
}

#[test]
fn historical_files_remain_searchable_but_are_not_current_remote_links() {
    let db = archive();
    insert(
        &db,
        1,
        "handlog",
        "handbook",
        "archived attachment",
        "old rules",
    );
    db.execute("UPDATE records SET url='https://example.test/old.pdf'", [])
        .unwrap();
    let mut q = Query::text("rules");
    q.files_only = true;
    q.source = Some("handlog");
    let page = find(&db, &q).unwrap();
    assert_eq!(page.hits.len(), 1);
    assert_eq!(page.hits[0].kind, "archived attachment");
    assert!(!page.hits[0].has_link);
}

#[test]
fn archived_calendar_hits_show_the_previous_date_without_an_active_meeting() {
    use cu_brief_desktop::{
        preferences::{Language, Zone},
        schedule::meeting_links,
    };
    let db = archive();
    for id in 1..=4 {
        insert(
            &db,
            id,
            "yandex",
            "layer/7",
            "event",
            "LOCATION: https://meet.example.org/42",
        );
    }
    db.execute_batch(
        "UPDATE records SET due='2026-12-10T07:00:00Z', state=CASE id
          WHEN 1 THEN 'archived' WHEN 2 THEN 'CANCELLED' WHEN 3 THEN 'canceled' ELSE '' END;",
    )
    .unwrap();
    let results = find(&db, &Query::text("Week")).unwrap();
    assert_eq!(results.hits.len(), 4);
    let active = results.hits.iter().find(|h| h.id == 4).unwrap();
    assert!(active.inactive.is_none());
    assert_eq!(
        meeting_links(&db, active.id).unwrap(),
        ["https://meet.example.org/42"]
    );
    for hit in results.hits.iter().filter(|h| h.id != 4) {
        let state = hit.inactive.unwrap();
        assert_eq!(
            state.label(Language::En),
            if hit.id == 1 {
                "Earlier date"
            } else {
                "Cancelled"
            }
        );
        assert_eq!(
            state.label(Language::Ru),
            if hit.id == 1 {
                "Прежняя дата"
            } else {
                "Отменено"
            }
        );
        assert_eq!(
            hit.interval(Zone::Moscow).unwrap().0.to_rfc3339(),
            "2026-12-10T10:00:00+03:00"
        );
        assert!(meeting_links(&db, hit.id).unwrap().is_empty());
    }
    db.execute(
        "UPDATE records SET state='archived' WHERE id=?",
        [active.id],
    )
    .unwrap();
    assert!(meeting_links(&db, active.id).unwrap().is_empty());
}

#[test]
fn calendar_attachments_list_the_meeting_and_keep_cancellation_separate_from_agenda_state() {
    let c = archive();
    c.execute("INSERT INTO records VALUES (1,'mail','folder','attachment','Meeting.ICS',
        ?1,'Inbox','','','','','')",
        ["BEGIN:VCALENDAR\r\nMETHOD:CANCEL\r\nBEGIN:VEVENT\r\nSUMMARY;LANGUAGE=ru:Разбор домашнего\r\n  задания\r\nLOCATION:Room\\, A\r\nATTENDEE:example\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"]).unwrap();
    for query in ["", "Meeting"] {
        let results = find(&c, &Query::text(query)).unwrap();
        let hit = &results.hits[0];
        assert_eq!(hit.excerpt, "Разбор домашнего задания · Room, A");
        assert!(hit.mail_cancellation);
        assert_eq!(hit.inactive, None);
        assert!(hit
            .interval(cu_brief_desktop::preferences::Zone::Moscow)
            .is_none());
    }
    let results = find(&c, &Query::text("задан")).unwrap();
    let hit = &results.hits[0];
    assert!(hit.mail_cancellation);
    assert!(hit.anchor.as_ref().unwrap().locate(&c, 1).is_some());
}

#[test]
fn calendar_previews_show_the_room_and_rich_text_instead_of_i_cal_fields() {
    let db = archive();
    insert(&db, 1, "yandex", "layer", "event",
        "SUMMARY: Week 13\nDTSTART: 20261210T070000Z\nUID: 5981\nLOCATION: Дукат\\, В203\nDESCRIPTION: Встреча.\\nПодготовьте вступительную речь.\nATTENDEE: guest");
    insert(
        &db,
        2,
        "yandex",
        "layer",
        "calendar entry",
        "SUMMARY: Week 13\nDTSTART: 20261210T070000Z\nUID: 5981\n",
    );
    insert(
        &db,
        3,
        "yandex",
        "other",
        "event",
        "name: Discussion\nlocation: A401\ndescription: Check the notes\nstart: 2026-12-10",
    );
    let results = find(&db, &Query::default()).unwrap();
    assert_eq!(results.hits[0].excerpt, "A401 · Check the notes");
    assert_eq!(results.hits[1].excerpt, "");
    assert_eq!(
        results.hits[2].excerpt,
        "Дукат, В203 · Встреча. Подготовьте вступительную речь."
    );
    let matched = find(&db, &Query::text("вступительн")).unwrap();
    let hit = &matched.hits[0];
    assert!(hit.excerpt.contains("вступительную"));
    assert!(hit.anchor.as_ref().unwrap().locate(&db, hit.id).is_some());
    assert_eq!(&hit.excerpt[hit.excerpt_marks[0].clone()], "вступительную");
}

#[test]
fn point_events_do_not_display_an_empty_or_negative_time_range() {
    use cu_brief_desktop::{preferences::Zone, schedule::display_interval};
    for raw in [
        "DTEND: 20261210T070000Z",
        "DTEND: 20261210T060000Z",
        "DTEND: 20261210T100000",
    ] {
        let (_, end, _) = display_interval("2026-12-10T07:00:00Z", raw, Zone::Moscow).unwrap();
        assert_eq!(end, None);
    }
}

#[test]
fn lms_previews_prioritize_instructions_over_payload_fields_and_keep_exact_match_links() {
    let db = archive();
    insert(&db,1,"lms","task/8","assignment","task: id: 8\nstate: backlog\nstudent: id: local\nuniversityEmail: test@example.org\nviewContent: description: Check your hypothesis.\nsolution: text: Do not preview an answer.");
    insert(
        &db,
        2,
        "lms",
        "course/2",
        "material",
        "id: 98\nviewContent: value: Seminar handout.\npublishedAt: 2026",
    );
    insert(&db,3,"lms","task/8","comment","sender: id: teacher\nemail: teacher@example.org\ncontent: Recheck the second question.\ncreatedAt: 2026");
    insert(
        &db,
        4,
        "lms",
        "task/9",
        "assignment",
        "task: id: 9\nid: 9\nsolution: id: 30\ndescription: This belongs to a submission.",
    );
    insert(
        &db,
        5,
        "lms",
        "course/8",
        "lesson",
        "id: 1\nstate: published\norder: 2",
    );
    insert(
        &db,
        6,
        "lms",
        "course/8",
        "material",
        "Прочитайте параграф 2.",
    );
    let results = find(&db, &Query::default()).unwrap();
    let preview = |id| {
        results
            .hits
            .iter()
            .find(|h| h.id == id)
            .unwrap()
            .excerpt
            .as_str()
    };
    assert_eq!(preview(1), "Check your hypothesis.");
    assert_eq!(preview(2), "Seminar handout.");
    assert_eq!(preview(3), "Recheck the second question.");
    assert_eq!(preview(4), "");
    assert_eq!(preview(5), "");
    assert_eq!(preview(6), "Прочитайте параграф 2.");
    let text = find(&db, &Query::text("hypothesis")).unwrap();
    assert!(text.hits[0]
        .anchor
        .as_ref()
        .unwrap()
        .locate(&db, 1)
        .is_some());
    let by_title = find(&db, &Query::text("week")).unwrap();
    assert_eq!(
        by_title.hits.iter().find(|h| h.id == 1).unwrap().excerpt,
        preview(1)
    );
}

#[path = "search/catalog.rs"]
mod catalog;
#[path = "search/changes.rs"]
mod changes;
#[path = "search/chats.rs"]
mod chats;
#[path = "search/formats.rs"]
mod formats;
#[path = "search/review.rs"]
mod review;
