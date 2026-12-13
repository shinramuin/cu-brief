use cu_brief_desktop::preferences::Language;
use cu_brief_desktop::schedule::{load, moscow, Freshness};
use rusqlite::Connection;

#[test]
fn unavailable_handbook_files_are_independent_of_freshness() {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE records(id INTEGER PRIMARY KEY, source TEXT DEFAULT 'handlog', scope TEXT DEFAULT 'handbook',
        key TEXT, parent TEXT, kind TEXT, title TEXT, channel TEXT, body TEXT, due TEXT, state TEXT, coverage TEXT, version TEXT);
        CREATE TABLE runs(source,result,started,success);
        INSERT INTO runs VALUES ('handlog','ok','2026-12-09T12:00:00Z','2026-12-09T12:00:10Z');
        CREATE TABLE handlog_file_retries(version TEXT PRIMARY KEY,code INTEGER,retry_after INTEGER);
        INSERT INTO handlog_file_retries VALUES('v1',403,1800000000);
        INSERT INTO records(id,key,parent,kind,title,coverage,version) VALUES
        (10,'rules','','handbook article','Teaching rules','text',''),
        (11,'one','rules','attachment','Policy.pdf','unavailable','v1'),
        (12,'two','rules','attachment','Scanned image','unparsed','v2'),
        (13,'three','rules','attachment','Unrelated.pdf','unavailable','v3');
        UPDATE records SET source='lms' WHERE id=13;",
    ).unwrap();
    let at = moscow("2026-12-09T12:20:00Z").unwrap();
    let s = load(&db, at).unwrap();
    assert_eq!(s.freshness("handlog", at), Freshness::Fresh);
    let gaps = &s.file_gaps["handlog"];
    assert_eq!(gaps.count, 1);
    assert_eq!(gaps.label(Language::En), "1 file unavailable");
    assert_eq!(gaps.label(Language::Ru), "Недоступен 1 файл");
    let file = &gaps.examples[0];
    assert_eq!(file.title, "Policy.pdf");
    assert_eq!(file.parent_id, Some(10));
    assert_eq!(file.http, Some(403));
    assert_eq!(file.retry_after.unwrap().timestamp(), 1800000000);
    db.execute("UPDATE records SET coverage='text' WHERE id=11", [])
        .unwrap();
    let s = load(&db, at).unwrap();
    assert!(!s.file_gaps.contains_key("handlog"));
}

#[test]
fn time_retry_warnings_name_only_unavailable_files_in_joined_chats() {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE records(id INTEGER PRIMARY KEY, source TEXT DEFAULT 'time', scope TEXT DEFAULT 'mine',
        key TEXT, parent TEXT, kind TEXT, title TEXT, channel TEXT, body TEXT, due TEXT, state TEXT, coverage TEXT, version TEXT);
        CREATE TABLE runs(source,result,started,success);
        CREATE TABLE channels(id TEXT PRIMARY KEY,joined INTEGER);
        INSERT INTO channels VALUES('mine',1),('left',0);
        INSERT INTO runs VALUES ('time','ok','2026-12-09T12:00:00Z','2026-12-09T12:00:10Z');
        INSERT INTO records(id,key,parent,kind,title,channel,coverage) VALUES
        (10,'post','','reply','Assignment','Course','text'),
        (11,'one','post','attachment','Worksheet.pdf','Course','unavailable'),
        (12,'two','post','attachment','Saved.pdf','Course','text'),
        (13,'three','post','attachment','Outside.pdf','Excluded','unavailable');
        UPDATE records SET scope='left' WHERE id=13;",
    ).unwrap();
    let at = moscow("2026-12-09T12:20:00Z").unwrap();
    assert!(!load(&db, at).unwrap().file_gaps.contains_key("time"));
    db.execute_batch(
        "CREATE TABLE time_file_retries(record_id INTEGER PRIMARY KEY,code INTEGER,retry_after INTEGER);
        INSERT INTO time_file_retries VALUES(11,404,1800000000),(12,410,1710000000),(13,404,1790000000),(14,404,1790000000);",
    ).unwrap();
    let s = load(&db, at).unwrap();
    assert_eq!(s.freshness("time", at), Freshness::Fresh);
    assert_eq!(s.file_gaps["time"].count, 1);
    let file = &s.file_gaps["time"].examples[0];
    assert_eq!(file.id, 11);
    assert_eq!(file.title, "Worksheet.pdf");
    assert_eq!(file.parent_id, Some(10));
    assert_eq!(file.channel, "Course");
    assert_eq!(file.http, Some(404));
    assert_eq!(file.retry_after.unwrap().timestamp(), 1800000000);
    db.execute("UPDATE channels SET joined=0", []).unwrap();
    assert!(!load(&db, at).unwrap().file_gaps.contains_key("time"));
}

#[test]
fn public_links_show_exact_parent_retry_and_membership_per_service() {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE records(id INTEGER PRIMARY KEY, source TEXT, scope TEXT NOT NULL DEFAULT 'a',
        key TEXT, parent TEXT, kind TEXT, title TEXT, channel TEXT, body TEXT, due TEXT, state TEXT, coverage TEXT, version TEXT, url TEXT DEFAULT 'https://example.org/study');
        CREATE TABLE runs(source,result,started,success);
        CREATE TABLE channels(id TEXT PRIMARY KEY,joined INTEGER);
        INSERT INTO channels VALUES('a',1),('left',0);
        CREATE TABLE linked_file_retries(source TEXT,version TEXT,code INTEGER,retry_after INTEGER,PRIMARY KEY(source,version));
        CREATE TABLE time_file_retries(record_id INTEGER PRIMARY KEY,code INTEGER,retry_after INTEGER);
        INSERT INTO linked_file_retries VALUES('time','v',403,1800000000),('lms','v',404,1800000001),('mail','v',410,1800000002);
        INSERT INTO time_file_retries VALUES(9,410,1800000012);
        INSERT INTO records(id,source,key,parent,kind,title,channel,coverage,version) VALUES
        (1,'time','p','','message','Discussion','Group','text',''),
        (2,'lms','p','','material','Details','Course','text',''),
        (3,'mail','p','','email','Instructions','Inbox','text',''),
        (4,'time','one','p','linked attachment','Document.pdf','Group','unavailable','v'),
        (5,'lms','two','p','linked attachment','Report.pdf','Course','unavailable','v'),
        (6,'mail','three','p','linked attachment','Task.txt','Inbox','unavailable','v'),
        (7,'mail','four','p','linked attachment','Saved.pdf','Inbox','text','v'),
        (8,'time','five','p','linked attachment','Hidden.pdf','Left','unavailable','v'),
        (9,'time','six','p','attachment','Worksheet.pdf','Group','unavailable',''),
        (10,'time','seven','p','linked attachment','Old.pdf','Group','unavailable','old');
        UPDATE records SET scope='left' WHERE id=8;",
    ).unwrap();
    let at = moscow("2026-12-09T12:20:00Z").unwrap();
    let s = load(&db, at).unwrap();
    for (source, count, id, code) in [("time", 2, 1, 403), ("lms", 1, 2, 404), ("mail", 1, 3, 410)]
    {
        let group = &s.file_gaps[source];
        assert_eq!(group.count, count);
        let file = &group.examples[0];
        assert_eq!(file.parent_id, Some(id));
        assert_eq!(file.http, Some(code));
        assert_eq!(file.retry_after.unwrap().timestamp(), 1799999999 + id);
    }
    assert_eq!(s.file_gaps["time"].examples[1].title, "Worksheet.pdf");
    db.execute("UPDATE channels SET joined=0", []).unwrap();
    assert!(!load(&db, at).unwrap().file_gaps.contains_key("time"));
    db.execute("UPDATE records SET coverage='text'", [])
        .unwrap();
    assert!(load(&db, at).unwrap().file_gaps.is_empty());
}
