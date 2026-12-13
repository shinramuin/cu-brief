use super::archive;
use cu_brief_desktop::{
    schedule::moscow,
    search::{find, review::Review, Query, SearchError, SearchState, PAGE_SIZE},
};
use serde_json::{json, Value};

fn response() -> Value {
    json!({
        "hours":72, "source":"all", "offset":0, "total":2, "next_offset":null,
        "next_change_at":"2026-12-13T23:15:00Z",
        "source_counts":{"time":1,"mail":1,"lms":0,"telegram":0},
        "sources":{
            "time":{"result":"partial","last_success":"2026-12-11T21:00:00Z","freshness":"stale"},
            "mail":{"result":"ok","last_success":"2026-12-12T20:00:00Z","freshness":"fresh"},
            "lms":{"result":"failed","last_success":null,"freshness":"unavailable"},
            "telegram":{"result":"never synced","last_success":null,"freshness":"unavailable"}
        },
        "items":[
            {"id":35,"source":"time","kind":"reply","title":"Объявление","excerpt":"🌿 Зарегистрируйтесь до пятницы.","match_field":"excerpt","cue":"Зарегистрируйтесь","author":"Анна","channel":"Лекторий","instant_utc":"2026-12-12T19:00:00Z","url":"https://time.cu.ru/cu/pl/abc"},
            {"id":30,"source":"mail","kind":"email","title":"Re: Please send the form","excerpt":"Thanks","match_field":"title","cue":"Please send","author":"Alex","channel":"Inbox","instant_utc":"2026-12-12T18:00:00Z","url":""}
        ]
    })
}

#[test]
fn candidate_word_marks_respect_unicode_and_keep_source_information() {
    let q = Review::default();
    assert_eq!(
        q.arguments(),
        [
            "review-messages",
            "--hours",
            "72",
            "--source",
            "all",
            "--offset",
            "0",
            "--limit",
            "15"
        ]
    );
    let page = q.decode(response().to_string().as_bytes()).unwrap();
    let t = &page.hits[0];
    assert_eq!(&t.excerpt[t.excerpt_marks[0].clone()], "Зарегистрируйтесь");
    assert!(t.has_link && t.title_marks.is_empty());
    assert_eq!(t.author, "Анна");
    let mail = &page.hits[1];
    assert_eq!(&mail.title[mail.title_marks[0].clone()], "Please send");
    assert!(!mail.has_link && mail.excerpt_marks.is_empty());
    let info = page.review.as_ref().unwrap();
    assert_eq!(info.total, 2);
    assert_eq!(info.count("all"), 2);
    assert_eq!(info.count("time"), 1);
    assert_eq!(info.issues("all"), (vec!["time"], vec!["lms"]));
    assert_eq!(info.issues("mail"), (vec![], vec![]));
    assert!(!info.expired(moscow("2026-12-13T23:14:59Z").unwrap()));
    assert!(info.expired(moscow("2026-12-13T23:15:01Z").unwrap()));
}

#[test]
fn wrong_filter_malformed_or_unverifiable_results_never_become_clickable() {
    let q = Review::default();
    for (field, value) in [
        ("source", json!("mail")),
        ("hours", json!(24)),
        ("offset", json!(15)),
        ("total", json!(123)),
        ("next_offset", json!(0)),
    ] {
        let mut r = response();
        r[field] = value;
        assert!(q.decode(r.to_string().as_bytes()).is_err());
    }
    for (field, value) in [
        ("id", json!(0)),
        ("source", json!("handlog")),
        ("cue", json!("")),
        ("match_field", json!("title")),
        ("kind", json!("event")),
        ("instant_utc", json!("bad")),
    ] {
        let mut r = response();
        r["items"][0][field] = value;
        assert!(q.decode(r.to_string().as_bytes()).is_err());
    }
    let mut r = response();
    r["sources"]["time"]["freshness"] = json!("unsupported");
    assert!(q.decode(r.to_string().as_bytes()).is_err());
}

#[test]
fn review_is_a_separate_scope_and_cannot_submit_or_broaden_an_old_search() {
    let mut state = SearchState::default();
    state.query = Query {
        offset: PAGE_SIZE,
        ..Query::text("#35")
    };
    let prior = state.query.clone();
    let q = Review::default();
    state.query.review = Some(q);
    assert_eq!(
        find(&archive(), &state.query).unwrap_err(),
        SearchError::Unavailable
    );
    state.invalidate(false);
    let request = state.begin().unwrap();
    state.submit();
    state.finish(
        request.revision,
        q.decode(response().to_string().as_bytes()),
    );
    assert!(state.take_open().is_none());
    state.query.review = None;
    assert_eq!(state.query, prior);
}

#[test]
fn paging_and_source_changes_use_the_current_window() {
    let later = Review::default().window(168).page(PAGE_SIZE);
    assert_eq!(later.offset, PAGE_SIZE);
    let focused = later.filter("mail");
    assert_eq!(focused.offset, 0);
    assert_eq!(focused.source, "mail");
    assert_eq!(focused.hours, 168);
    assert_eq!(focused.page(15).window(24).offset, 0);
    assert_eq!(focused.page(15).window(24).source, "mail");
    assert_eq!(focused.filter("bogus"), focused);
    assert_eq!(focused.window(0), focused);
}

#[test]
fn time_preview_omits_a_repeated_first_line_and_keeps_different_text() {
    let q = Review::default();
    let mut r = response();
    r["items"][0]["title"] = json!("Зарегистрируйтесь до пятницы.");
    r["items"][0]["match_field"] = json!("title");
    r["items"][0]["excerpt"] = json!("Зарегистрируйтесь до пятницы. Форма уже доступна.");
    let page = q.decode(r.to_string().as_bytes()).unwrap();
    let hit = &page.hits[0];
    assert_eq!(hit.excerpt, "Форма уже доступна.");
    assert_eq!(&hit.title[hit.title_marks[0].clone()], "Зарегистрируйтесь");
    r["items"][0]["excerpt"] = json!("Зарегистрируйтесь до пятницы.ком");
    let page = q.decode(r.to_string().as_bytes()).unwrap();
    assert_eq!(page.hits[0].excerpt, "Зарегистрируйтесь до пятницы.ком");
}
