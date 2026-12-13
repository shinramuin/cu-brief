use cu_brief_desktop::document::{read, Mode, Position, PAGE_SIZE};
use rusqlite::{params, Connection};

fn archive(kind: &str, body: &str) -> Connection {
    let c = Connection::open_in_memory().unwrap();
    c.execute_batch("CREATE TABLE records (id INTEGER PRIMARY KEY, title TEXT, body TEXT, source TEXT, scope TEXT, kind TEXT); CREATE TABLE channels(id TEXT PRIMARY KEY, joined INTEGER);").unwrap();
    c.execute(
        "INSERT INTO records VALUES (1,'Lecture',?1,'lms','course/1',?2)",
        params![body, kind],
    )
    .unwrap();
    c
}

#[test]
fn notes_are_readable_but_exact_source_text_remains_available() {
    let raw="id: 4\ndiscriminator: markdown\nviewContent: value: Paragraph one\nNote: Bring your copy\n\nПродолжение\nmetadata: id: abcd\ndescription: Final line.\nstate: published";
    let db = archive("material", raw);
    let note = read(&db, 1, Mode::Readable, Position::Page(0)).unwrap();
    assert!(note.can_switch);
    assert_eq!(note.mode, Mode::Readable);
    assert_eq!(
        note.text,
        "Paragraph one\nNote: Bring your copy\n\nПродолжение\n\nFinal line."
    );
    let original = read(&db, 1, Mode::Original, Position::Page(0)).unwrap();
    assert_eq!(original.text, raw);
    assert_eq!(original.total, raw.chars().count());
    assert!(original.can_switch);
}

#[test]
fn plain_text_files_and_unrecognized_records_do_not_lose_content() {
    for (kind, raw) in [
        ("attachment", "id: 1\ntext: Example document"),
        ("material", "id: 5\nfilename: lecture.zip"),
        ("lesson", "id: 5\ntext: A lesson"),
        ("material", "Simple paragraph.\nВторая строка."),
    ] {
        let db = archive(kind, raw);
        let page = read(&db, 1, Mode::Readable, Position::Page(0)).unwrap();
        assert_eq!(page.text, raw);
        assert_eq!(page.mode, Mode::Original);
        assert!(!page.can_switch);
    }
}

#[test]
fn structured_text_is_paged_after_extraction_and_keeps_cyrillic_offsets() {
    let first = "я".repeat(PAGE_SIZE - 1) + "📚";
    let raw = format!("sender: id: abc\ncontent: {first}привет\ncreatedAt: 2026");
    let db = archive("comment", &raw);
    let initial = read(&db, 1, Mode::Readable, Position::Page(0)).unwrap();
    assert_eq!(initial.text, first);
    assert_eq!(initial.total, PAGE_SIZE + 6);
    let last = read(&db, 1, Mode::Readable, Position::Page(PAGE_SIZE)).unwrap();
    assert_eq!(last.text, "привет");
    db.execute("UPDATE records SET body='content: Edited'", [])
        .unwrap();
    let changed = read(&db, 1, Mode::Readable, Position::Page(PAGE_SIZE)).unwrap();
    assert_eq!(changed.offset, 0);
    assert_eq!(changed.text, "Edited");
}

#[test]
fn mail_reading_separates_headers_and_calendar_source_from_the_letter() {
    let envelope = "From: Sender\r\nDate: Fri, 1 Jan 2027 00:00:00 +0000\r\nMessage-ID: <a>\r\n";
    let letter = "From: Another person\nПодготовь презентацию.";
    let remainder = "\r\nBEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Ревью\r\nDTSTART:20270108T120000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n";
    let raw = format!("{envelope}{letter}{remainder}");
    let db = archive("email", &raw);
    db.execute("UPDATE records SET source='mail'", []).unwrap();
    let clean = read(&db, 1, Mode::Readable, Position::Page(0)).unwrap();
    assert_eq!(clean.text, letter);
    assert!(clean.can_switch);
    assert_eq!(
        read(&db, 1, Mode::Original, Position::Page(0))
            .unwrap()
            .text,
        raw
    );
    for text in [
        "From: someone\nBody",
        "Date: Friday\nNotes",
        "BEGIN:VCALENDAR\nEND:VCALENDAR",
    ] {
        db.execute("UPDATE records SET body=?1", [text]).unwrap();
        let page = read(&db, 1, Mode::Readable, Position::Page(0)).unwrap();
        assert_eq!(page.text, text);
        assert!(!page.can_switch);
    }
}

#[test]
fn every_mode_checks_current_time_membership_including_followup_reads() {
    let db = archive("message", "Text from a post.\nmetadata: files: image");
    db.execute_batch("UPDATE records SET source='time';INSERT INTO channels VALUES ('course/1',1)")
        .unwrap();
    let page = read(&db, 1, Mode::Readable, Position::Page(0)).unwrap();
    assert_eq!(page.text, "Text from a post.");
    db.execute("UPDATE channels SET joined=0", []).unwrap();
    for mode in [Mode::Readable, Mode::Original] {
        assert!(read(&db, 1, mode, Position::Page(0)).is_err());
    }
}

use cu_brief_desktop::document::Seek;

fn find(
    db: &Connection,
    needle: &str,
    seek: Seek,
    offset: usize,
) -> cu_brief_desktop::document::TextPage {
    read(
        db,
        1,
        Mode::Readable,
        Position::Find {
            term: needle.to_string(),
            seek,
            fallback: offset,
        },
    )
    .unwrap()
}

#[test]
fn find_context_skips_pdf_dividers_and_tracks_the_original_character_offset() {
    let prefix = format!("{}\n{}\n", "📊 Введение ".repeat(600), "·".repeat(900));
    let text =
        format!("{prefix}Submission requirements · Порядок сдачи.\nПриложите исходные данные.");
    let db = archive("attachment", &text);
    let hit = find(&db, "порядок", Seek::First, 0).found.unwrap();
    assert!(hit.context.starts_with("Submission requirements"));
    assert_eq!(hit.context_start, prefix.chars().count());
    assert_eq!(
        hit.context
            .chars()
            .skip(hit.range.start - hit.context_start)
            .take(hit.range.len())
            .collect::<String>(),
        "Порядок"
    );
}

#[test]
fn literal_find_is_case_insensitive_across_pages_and_wraps_both_directions() {
    let text = "а".repeat(PAGE_SIZE - 2) + "ТЕст: 🎵, Тест! Встречается ещё один тест.";
    let db = archive("attachment", &text);
    let first = find(&db, "тест", Seek::First, 0);
    assert_eq!(first.offset, 0);
    let hit = first.found.unwrap();
    assert_eq!((hit.number, hit.count), (1, 3));
    assert_eq!(hit.range, PAGE_SIZE - 2..PAGE_SIZE + 2);
    assert!(hit.context.contains("ТЕст"));
    let second = find(&db, "тест", Seek::Next(hit.range.start), 0);
    assert_eq!(second.offset, PAGE_SIZE);
    let another = second.found.unwrap();
    assert_eq!((another.number, another.count), (2, 3));
    let last = find(&db, "ТЕСТ", Seek::Previous(hit.range.start), 0)
        .found
        .unwrap();
    assert_eq!(last.number, 3);
    assert_eq!(
        find(&db, "тест", Seek::Next(last.range.start), 0)
            .found
            .unwrap()
            .range,
        hit.range
    );
    assert_eq!(
        find(&db, "тест", Seek::Previous(another.range.start), 0)
            .found
            .unwrap()
            .range,
        hit.range
    );
    assert!(find(&db, "missing", Seek::First, PAGE_SIZE).found.is_none());
    assert_eq!(
        find(&db, "missing", Seek::First, PAGE_SIZE).offset,
        PAGE_SIZE
    );
}

#[test]
fn find_uses_the_displayed_version_and_literal_characters_not_patterns() {
    let raw = "id: 42\ncontent: Ж📌 (a+b)* and (A+B)*. aaaab.\nstate: published";
    let db = archive("comment", raw);
    let page = find(&db, "(a+b)*", Seek::First, 0);
    let hit = page.found.unwrap();
    assert_eq!(hit.count, 2);
    assert_eq!(hit.range, 3..9);
    assert_eq!(find(&db, "aaab", Seek::First, 0).found.unwrap().count, 1);
    assert!(find(&db, "published", Seek::First, 0).found.is_none());
    let original = read(
        &db,
        1,
        Mode::Original,
        Position::Find {
            term: "published".into(),
            seek: Seek::First,
            fallback: 0,
        },
    )
    .unwrap();
    assert_eq!(original.found.unwrap().count, 1);
    assert!(find(&db, "", Seek::First, 0).found.is_none());
}

#[test]
fn repeated_matches_do_not_require_saving_every_result_or_searching_past_access() {
    let db = archive("message", &"Я".repeat(100_000));
    db.execute_batch("UPDATE records SET source='time';INSERT INTO channels VALUES ('course/1',1)")
        .unwrap();
    let hit = find(&db, "яя", Seek::Next(99996), 0).found.unwrap();
    assert_eq!(hit.number, 50_000);
    assert_eq!(hit.count, 50_000);
    assert_eq!(hit.range, 99998..100000);
    db.execute("UPDATE channels SET joined=0", []).unwrap();
    assert!(read(
        &db,
        1,
        Mode::Readable,
        Position::Find {
            term: "я".into(),
            seek: Seek::First,
            fallback: 0
        }
    )
    .is_err());
}
