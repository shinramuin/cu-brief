use super::{archive, find, insert, Connection, Query, SearchError};
use cu_brief_desktop::catalog::{Choice, Place};
use cu_brief_desktop::search::chats::{Category, ChatKind, Directory};

fn chats() -> Connection {
    let db = archive();
    db.execute_batch(
        "ALTER TABLE records ADD COLUMN key TEXT DEFAULT '';
        CREATE INDEX by_scope ON records(source,scope);
        CREATE UNIQUE INDEX channel_key ON records(source,scope,key) WHERE key='channel';
        CREATE INDEX by_chat_post ON records(scope,published DESC,id DESC)
          WHERE source='time' AND kind IN ('message','reply');",
    )
    .unwrap();
    for (id, scope, title, kind) in [
        (1, "joined", "Семён", "D"),
        (2, "other", "Семён", "G"),
        (3, "hidden", "Unreachable", "O"),
        (4, "empty", "Empty", "P"),
    ] {
        insert(
            &db,
            id,
            "time",
            scope,
            "channel",
            &format!("name: demo\ntype: {kind}\nsecret: ignored"),
        );
        db.execute(
            "UPDATE records SET key='channel',title=? WHERE id=?",
            rusqlite::params![title, id],
        )
        .unwrap();
    }
    db.execute("INSERT INTO channels VALUES('hidden',0)", [])
        .unwrap();
    for (id, scope, kind, date) in [
        (5, "joined", "reply", "2026-03-10"),
        (6, "joined", "message", "2026-03-09"),
        (7, "joined", "attachment", ""),
        (8, "other", "message", "2026-03-08"),
        (9, "hidden", "message", "2026-03-11"),
        (10, "single", "message", "2026-03-07"),
    ] {
        insert(&db, id, "time", scope, kind, "Срок изменён");
        db.execute(
            "UPDATE records SET published=?,key=? WHERE id=?",
            rusqlite::params![date, id.to_string(), id],
        )
        .unwrap();
    }
    db
}

#[test]
fn directory_orders_by_latest_saved_post_and_filters_names_in_russian() {
    let db = chats();
    let mut q = Query::text("история");
    q.chat_picker = true;
    q.offset = 30;
    let rooms = find(&db, &q).unwrap().chats.unwrap();
    assert_eq!(
        rooms.iter().map(|r| r.id).collect::<Vec<_>>(),
        [1, 2, 10, 4]
    );
    assert_eq!(rooms[0].messages, 2);
    assert_eq!(rooms[0].kind, ChatKind::Direct);
    assert_eq!(rooms[0].last_message_at, "2026-03-10");
    assert_eq!(rooms[2].name, "Course");
    assert_eq!(rooms[3].messages, 0);
    let mut picker = Directory::default();
    picker.filter = "СЕМЕН".to_owned();
    assert_eq!(picker.matches(&rooms).len(), 2);
    picker.category = Category::Groups;
    assert_eq!(picker.matches(&rooms)[0].id, 2);
    picker.category = Category::Channels;
    assert!(picker.matches(&rooms).is_empty());
    assert_eq!(q.text, "история");
    assert_eq!(q.offset, 30);
}

#[test]
fn exact_room_selection_keeps_filters_but_never_leaks_into_another_chat() {
    let db = chats();
    let mut q = Query::default();
    q.chat_picker = true;
    q.offset = 30;
    q.choose_chat(7);
    assert_eq!(q.source, Some("time"));
    assert_eq!(q.offset, 0);
    assert!(!q.chat_picker);
    let ids = |q: &Query| {
        find(&db, q)
            .unwrap()
            .hits
            .into_iter()
            .map(|h| h.id)
            .collect::<Vec<_>>()
    };
    assert_eq!(find(&db, &q).unwrap().conversation.unwrap().name, "Семён");
    assert_eq!(ids(&q), [5, 6]);
    q.text = "срок".into();
    let mut sorted = ids(&q);
    sorted.sort();
    assert_eq!(sorted, [5, 6, 7]);
    q.toggle_added_first();
    assert_eq!(ids(&q), [7, 6, 5]);
    q.toggle_files();
    assert_eq!(ids(&q), [7]);
    q.text.clear();
    assert_eq!(ids(&q), [7]);
    q.toggle_files();
    q.text = "#8".into();
    assert!(ids(&q).is_empty());
    q.choose_chat(2);
    assert_eq!(ids(&q), [8]);
    q.choose(Choice::Select(Place::Course(7)));
    assert!(q.chat_record.is_none());
    q.choose_chat(10);
    assert_eq!(q.within, Place::All);
    q.select_source(Some("mail"));
    assert!(q.chat_record.is_none());
}

#[test]
fn directory_paging_is_bounded_even_when_refresh_removes_the_last_page() {
    let db = chats();
    for id in 11..51 {
        insert(
            &db,
            id,
            "time",
            &format!("room-{id}"),
            "message",
            "unrelated",
        );
    }
    let q = Query {
        chat_picker: true,
        ..Query::default()
    };
    let rooms = find(&db, &q).unwrap().chats.unwrap();
    let mut picker = Directory::default();
    let first = picker.page(&rooms);
    assert_eq!(first.rows.len(), 15);
    assert_eq!(first.total, 44);
    assert_eq!(first.next, Some(15));
    assert_eq!(first.previous, None);
    picker.offset = usize::MAX;
    let last = picker.page(&rooms);
    assert_eq!(last.previous, Some(15));
    assert_eq!(last.next, None);
    assert_eq!(last.rows.len(), 14);
    picker.filter = "Семён".into();
    assert_eq!(picker.page(&rooms).start, 0);
    assert_eq!(picker.page(&rooms).rows.len(), 2);
    picker.filter = "other".into();
    assert_eq!(picker.page(&rooms).total, 0);
}

#[test]
fn browsing_conversations_uses_message_text_but_explicit_matches_still_jump_to_originals() {
    let db = chats();
    insert(
        &db,
        99,
        "time",
        "joined",
        "reply",
        "Пояснения к лекции\nmetadata: files: id: xyz\nname: workbook.pdf",
    );
    let mut q = Query::default();
    q.choose_chat(1);
    let page = find(&db, &q).unwrap();
    let post = page.hits.iter().find(|h| h.id == 99).unwrap();
    assert_eq!(post.excerpt, "Пояснения к лекции");
    q.text = "workbook".into();
    let page = find(&db, &q).unwrap();
    assert!(page.hits[0].excerpt.contains("workbook.pdf"));
    assert!(page.hits[0].anchor.is_some());
    let page = find(&db, &Query::text("#1")).unwrap();
    assert!(page.hits[0].excerpt.is_empty());
}

#[test]
fn narrow_chat_queries_are_independent_of_large_unrelated_rooms() {
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    let db = chats();
    db.execute_batch(
        "CREATE INDEX by_source_id ON records(source);
         CREATE INDEX by_kind_published ON records(kind,published);
         WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<3000)
         INSERT INTO records SELECT 100+i,'time','other','attachment','File','Срок',
              '','','2030-01-01','','','','file'||i FROM n;",
    )
    .unwrap();
    for files in [false, true] {
        let mut q = Query::default();
        q.choose_chat(1);
        if files {
            q.toggle_files();
        } else {
            q.text = "срок".into();
        }
        let chunks = Arc::new(AtomicUsize::new(0));
        let counter = chunks.clone();
        db.progress_handler(
            500,
            Some(move || {
                counter.fetch_add(1, Ordering::Relaxed);
                false
            }),
        );
        let page = find(&db, &q).unwrap();
        db.progress_handler(0, None::<fn() -> bool>);
        assert!(page.hits.iter().any(|h| h.id == 7));
        let count = chunks.load(Ordering::Relaxed);
        assert!(count < 16, "files={files} chunks={count}");
    }
}

#[test]
fn unavailable_chat_never_falls_back_to_unrestricted_results() {
    let db = chats();
    let mut q = Query::default();
    q.choose_chat(4);
    assert!(find(&db, &q).unwrap().hits.is_empty());
    db.execute("UPDATE channels SET joined=0 WHERE id='joined'", [])
        .unwrap();
    for id in [1, 3, 5, 7, 9, 0, 999] {
        q.choose_chat(id);
        assert_eq!(find(&db, &q).unwrap_err(), SearchError::ChatUnavailable);
    }
}
