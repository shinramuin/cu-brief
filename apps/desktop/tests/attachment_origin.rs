use cu_brief_desktop::origin::Origin;
use rusqlite::{params, Connection};

fn archive(source: &str, parent_kind: &str, file_kind: &str) -> Connection {
    let c = Connection::open_in_memory().unwrap();
    c.execute_batch(
        "CREATE TABLE records(
        id INTEGER PRIMARY KEY, source TEXT, scope TEXT, key TEXT, parent TEXT,
        kind TEXT, title TEXT, channel TEXT DEFAULT '', author TEXT DEFAULT '',
        published TEXT DEFAULT '', due TEXT DEFAULT '', url TEXT DEFAULT '',
        state TEXT DEFAULT '', body TEXT DEFAULT '', UNIQUE(source,scope,key)
    ); CREATE TABLE channels(id TEXT PRIMARY KEY,joined INTEGER);",
    )
    .unwrap();
    c.execute("INSERT INTO records (id,source,scope,key,parent,kind,title) VALUES
        (1,?1,'other','m','','email','Wrong scope'), (2,'another','folder','m','','email','Wrong source'),
        (3,?1,'folder','m','thread',?2,'Original title'),(4,?1,'folder','f','m',?3,'Document')",
        params![source,parent_kind,file_kind]).unwrap();
    c
}

#[test]
fn the_origin_is_the_direct_same_source_and_scope_parent_even_after_an_edit() {
    for (source, kind, file) in [
        ("mail", "email", "attachment"),
        ("lms", "assignment", "attachment"),
        ("lms", "material", "attachment"),
        ("lms", "comment", "attachment"),
        ("handlog", "handbook article", "linked attachment"),
        ("handlog", "handbook article", "archived attachment"),
        ("yandex", "calendar entry", "attachment"),
    ] {
        let c = archive(source, kind, file);
        let link = Origin::load(&c, 4).unwrap();
        assert_eq!(link.kind(), kind);
        assert_eq!(link.title(), "Original title");
        assert!(Origin::load(&c, 3).is_none());
        c.execute("UPDATE records SET title='Revised' WHERE id=3", [])
            .unwrap();
        let hit = link.resolve(&c).unwrap();
        assert_eq!(hit.id, 3);
        assert_eq!(hit.title, "Revised");
    }
}

#[test]
fn orphaned_or_recycled_records_and_stale_parent_keys_are_not_followed() {
    for change in [
        "DELETE FROM records WHERE id=3",
        "DELETE FROM records WHERE id=4",
        "UPDATE records SET key='new' WHERE id=4",
        "UPDATE records SET id=9 WHERE id=3",
        "UPDATE records SET parent='gone' WHERE id=4",
        "UPDATE records SET scope='renamed' WHERE id IN (3,4)",
        "UPDATE records SET kind='course' WHERE id=3",
        "UPDATE records SET key='renamed' WHERE id=3; UPDATE records SET parent='renamed' WHERE id=4",
    ] {
        let c = archive("mail","email","attachment");
        let link = Origin::load(&c, 4).unwrap();
        c.execute_batch(change).unwrap();
        assert!(link.resolve(&c).is_none(), "{change}");
    }
}

#[test]
fn the_existing_time_discussion_is_the_only_conversation_route() {
    let c = archive("time", "reply", "attachment");
    assert!(Origin::load(&c, 4).is_none());
    c.execute("INSERT INTO channels VALUES ('folder',0)", [])
        .unwrap();
    assert!(Origin::load(&c, 4).is_none());
    let c = archive("mail", "attachment", "attachment");
    assert!(Origin::load(&c, 4).is_none());
    c.execute("UPDATE records SET parent='f' WHERE id=4", [])
        .unwrap();
    assert!(Origin::load(&c, 4).is_none());
}
