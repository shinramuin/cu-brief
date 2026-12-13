use crate::{bridge, schedule};
use serde::Deserialize;
use std::collections::BTreeMap;

use cu_brief_desktop::{
    catalog::Place,
    preferences::{Language, Zone},
    search::{Anchor, Hit},
};
use schedule::{Item, Moment};
use std::ops::Range;

/// A detail view can originate in the agenda or in an undated archive record.
pub struct Selection {
    pub id: i64,
    pub source: String,
    pub original_title: String,
    pub context: String,
    pub interval: Option<(Moment, Option<Moment>, bool)>,
    pub published: Option<Moment>,
    pub has_link: bool,
    pub historical: bool,
    pub anchor: Option<Anchor>,
    pub assignment: bool,
    pub post: bool,
    pub meeting: bool,
    pub meeting_changed: bool,
    pub return_focus: String,
}

impl From<Item> for Selection {
    fn from(item: Item) -> Self {
        Self {
            id: item.id,
            assignment: item.source == "lms",
            post: false,
            meeting: item.source == "yandex",
            meeting_changed: false,
            source: item.source,
            original_title: item.original_title,
            context: item.context,
            interval: Some((item.when, item.end, item.all_day)),
            published: None,
            has_link: true,
            historical: false,
            anchor: None,
            return_focus: format!("record-{}", item.id),
        }
    }
}

impl Selection {
    pub fn from_hit(hit: &Hit, zone: Zone) -> Self {
        let context = [hit.channel.as_str(), hit.author.as_str()]
            .into_iter()
            .filter(|s| !s.is_empty() && *s != hit.title)
            .collect::<Vec<_>>()
            .join(" · ");
        let post = hit.source == "time" && matches!(hit.kind.as_str(), "message" | "reply");
        Self {
            id: hit.id,
            post,
            source: hit.source.clone(),
            original_title: if post {
                if hit.channel.is_empty() {
                    "Time".to_owned()
                } else {
                    hit.channel.clone()
                }
            } else if hit.title.is_empty() {
                format!("#{}", hit.id)
            } else {
                hit.title.clone()
            },
            context: if post { hit.author.clone() } else { context },
            interval: hit.interval(zone),
            published: schedule::moscow(&hit.published),
            has_link: hit.has_link,
            historical: hit.kind == "archived attachment",
            anchor: hit.anchor.clone(),
            assignment: hit.source == "lms" && hit.kind == "assignment",
            meeting: hit.source == "yandex" && hit.kind == "event" && hit.inactive.is_none(),
            meeting_changed: false,
            return_focus: crate::archive_ui::Action::Open(hit.id).key(),
        }
    }
}

pub use cu_brief_desktop::document::PAGE_SIZE;

#[derive(Clone, Debug, Deserialize)]
pub struct Mail {
    pub preview_only: bool,
    pub notice: Option<Notice>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Notice {
    pub method: String,
    pub total: usize,
    pub events: Vec<Invitation>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Invitation {
    pub summary: String,
    pub location: String,
    pub start: String,
    pub end: String,
    pub recurring: bool,
    pub instance: bool,
    pub cancelled: bool,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Detail {
    pub description: String,
    #[serde(default)]
    pub mail: Option<Mail>,
    #[serde(default)]
    pub assignment_preview: bool,
    #[serde(default)]
    pub assignment_header: Option<AssignmentHeader>,
    #[serde(default)]
    pub submission: Option<Submission>,
    #[serde(default)]
    pub discussion: Option<std::sync::Arc<crate::discussion::Page>>,
    #[serde(default)]
    pub nearby_anchor: Option<i64>,
    #[serde(default)]
    pub truncated: bool,
    #[serde(default)]
    pub file: Option<File>,
    #[serde(skip)]
    pub origin: Option<cu_brief_desktop::origin::Origin>,
    #[serde(skip)]
    pub matched: Option<Range<usize>>,
    pub facts: BTreeMap<String, String>,
    pub comments: Vec<Comment>,
    pub files: Vec<File>,
    #[serde(default)]
    pub earlier_files: Vec<File>,
    pub material_id: Option<i64>,
    #[serde(default)]
    pub lessons: Vec<Lesson>,
    #[serde(default)]
    pub notes: Vec<LessonNote>,
    #[serde(default)]
    lms_path: Option<LmsPath>,
}

#[derive(Clone, Debug, Deserialize)]
struct LmsPath {
    course_id: u64,
    topic_id: Option<u64>,
    lesson_id: Option<u64>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct AssignmentHeader {
    pub title: String,
    pub channel: String,
    pub due: String,
}

impl AssignmentHeader {
    pub fn interval(&self, zone: Zone) -> Option<(Moment, Option<Moment>, bool)> {
        schedule::display_interval(&self.due, "", zone)
    }
}

impl Detail {
    pub fn file_groups(&self) -> Vec<(FileRole, Vec<&File>)> {
        [
            FileRole::Reference,
            FileRole::Submission,
            FileRole::Comment,
            FileRole::Other,
        ]
        .into_iter()
        .filter_map(|role| {
            let files: Vec<_> = self
                .files
                .iter()
                .filter(|f| f.assignment_role() == role)
                .collect();
            (!files.is_empty()).then_some((role, files))
        })
        .collect()
    }

    pub fn section(&self) -> Option<Place> {
        let path = self.lms_path.as_ref()?;
        match (path.course_id, path.topic_id, path.lesson_id) {
            (0, _, _) | (_, Some(0), _) | (_, _, Some(0)) | (_, None, Some(_)) => None,
            (c, None, None) => Some(Place::Course(c)),
            (c, Some(t), None) => Some(Place::Topic(c, t)),
            (c, Some(t), Some(l)) => Some(Place::Lesson(c, t, l)),
        }
    }

    pub fn grade(&self, l: Language) -> Option<String> {
        if !matches!(
            self.facts.get("state")?.to_ascii_lowercase().as_str(),
            "evaluated" | "graded"
        ) {
            return None;
        }
        let score = self.facts.get("score")?;
        let label = l.t("Балл", "Score");
        Some(match self.facts.get("maxScore") {
            Some(max) => format!("{label} {score} / {max}"),
            None => format!("{label} {score}"),
        })
    }
}

#[derive(Clone, Debug, Deserialize)]
pub struct Lesson {
    pub id: i64,
    pub title: String,
    pub current: bool,
    pub files: Vec<File>,
    pub notes: Vec<LessonNote>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct LessonNote {
    pub id: i64,
    pub preview: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Comment {
    pub id: i64,
    pub author: String,
    pub published: String,
    pub text: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Submission {
    pub recorded: bool,
    pub submitted_at: Option<String>,
    pub material_due: Option<String>,
    pub missing_uploads: usize,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum FileRole {
    Reference,
    Submission,
    Comment,
    #[default]
    #[serde(other)]
    Other,
}

#[derive(Clone, Debug, Deserialize)]
pub struct File {
    pub id: i64,
    pub title: String,
    pub coverage: String,
    pub saved: bool,
    pub viewable: bool,
    pub original_id: Option<i64>,
    pub comment: bool,
    #[serde(default)]
    pub role: FileRole,
}

impl File {
    fn assignment_role(&self) -> FileRole {
        if self.comment {
            FileRole::Comment
        } else {
            self.role
        }
    }
}

pub fn load(id: i64, anchor: Option<Anchor>) -> Result<Detail, String> {
    let output = bridge::local_read(&["entry", &id.to_string()])
        .map_err(|_| "Не удалось загрузить содержимое из локального архива.".to_string())?;
    let mut detail: Detail = serde_json::from_slice(&output)
        .map_err(|_| "Не удалось прочитать ответ CU Brief CLI.".to_string())?;
    // Resolve only the opened record. An edited quote or removed file is
    // still readable without offering a stale match destination.
    if anchor.is_some() || detail.file.is_some() {
        if let Ok(db) = schedule::open() {
            detail.matched = anchor.and_then(|a| a.locate(&db, id));
            if detail.file.is_some() && detail.discussion.is_none() {
                detail.origin = cu_brief_desktop::origin::Origin::load(&db, id);
            }
        }
    }
    Ok(detail)
}

pub fn page_mark(text: &str, offset: usize, target: &Range<usize>) -> Option<Range<usize>> {
    if target.end <= offset {
        return None;
    }
    let start = target.start.saturating_sub(offset);
    let mut chars = text.char_indices();
    let first = chars.nth(start)?.0;
    let last = chars
        .nth(target.end - offset - start - 1)
        .map_or(text.len(), |(i, _)| i);
    Some(first..last)
}

/// A pending click must still refer to the open record. A nested reader
/// displays its own document, which may differ from the parent assignment.
pub fn reference(requested: i64, selected: Option<i64>, reader: Option<i64>) -> Option<String> {
    (requested > 0 && reader.or(selected) == Some(requested)).then(|| format!("#{requested}"))
}

pub fn open_original(id: i64, folder: bool) -> Result<(), String> {
    let record = id.to_string();
    let mut args = vec!["open-original", &record];
    if folder {
        args.push("--folder");
    }
    bridge::invoke(&args)
        .map(|_| ())
        .map_err(|_| "Не удалось открыть сохранённый файл или его папку.".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use cu_brief_desktop::document::{self, Mode, Position, TextPage};
    use rusqlite::Connection;

    #[test]
    fn copy_reference_targets_the_visible_document_and_round_trips() {
        use cu_brief_desktop::search::Query;
        let parent = Some(21);
        assert_eq!(reference(21, parent, None).as_deref(), Some("#21"));
        let child = Some(23);
        assert_eq!(reference(21, parent, child), None);
        assert_eq!(reference(23, parent, None), None);
        assert_eq!(reference(0, Some(0), None), None);
        assert_eq!(reference(-1, None, Some(-1)), None);
        assert_eq!(reference(21, None, None), None);
        let query = Query {
            text: reference(23, parent, child).unwrap(),
            ..Query::default()
        };
        assert_eq!(query.record_number(), Some("23"));
    }

    fn page(db: &Connection, id: i64, offset: usize) -> Result<TextPage, String> {
        document::read(db, id, Mode::Original, Position::Page(offset))
    }

    #[test]
    fn subsequent_reader_pages_are_scoped_to_the_current_membership() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch("CREATE TABLE records (id INTEGER PRIMARY KEY, title TEXT, body TEXT, source TEXT, scope TEXT, kind TEXT DEFAULT 'message');
                          CREATE TABLE channels(id TEXT PRIMARY KEY, joined INTEGER);
                          INSERT INTO channels VALUES('chat',1);
                          INSERT INTO records VALUES (1,'Notes','Read', 'time','chat','message');").unwrap();
        assert!(page(&db, 1, 0).is_ok());
        db.execute("UPDATE channels SET joined=0", []).unwrap();
        assert!(page(&db, 1, 0).is_err());
    }

    #[test]
    fn reads_complete_unicode_text_by_character_without_other_records() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch("CREATE TABLE records (id INTEGER PRIMARY KEY, title TEXT, body TEXT, source TEXT DEFAULT 'lms', scope TEXT DEFAULT '', kind TEXT DEFAULT 'attachment');
                          CREATE TABLE channels(id TEXT PRIMARY KEY, joined INTEGER);")
            .unwrap();
        let first = "Я".repeat(PAGE_SIZE - 1) + "📚";
        let full = first.clone() + "задача";
        db.execute(
            "INSERT INTO records(id,title,body) VALUES (1,'Условие', ?1)",
            [&full],
        )
        .unwrap();
        let p = page(&db, 1, 0).unwrap();
        assert_eq!(p.text, first);
        assert_eq!(p.total, PAGE_SIZE + 6);
        assert_eq!(page(&db, 1, PAGE_SIZE).unwrap().text, "задача");
        assert!(page(&db, 9, 0).is_err());
    }
}

#[cfg(test)]
mod highlight_tests {
    use super::*;
    #[test]
    fn word_crossing_a_reader_page_is_always_sliced_on_utf8_boundaries() {
        let target = PAGE_SIZE - 2..PAGE_SIZE + 3;
        let first = "я".repeat(PAGE_SIZE - 2) + "те";
        let last = "кст 📚";
        assert_eq!(&first[page_mark(&first, 0, &target).unwrap()], "те");
        assert_eq!(&last[page_mark(last, PAGE_SIZE, &target).unwrap()], "кст");
        assert!(page_mark(last, PAGE_SIZE * 2, &target).is_none());
        assert!(page_mark(last, 0, &target).is_none());
    }
}

#[cfg(test)]
mod assignment_tests {
    use super::*;
    use cu_brief_desktop::preferences::Language::En;

    #[test]
    fn groups_exercise_files_separately_from_solutions_and_feedback() {
        let detail: Detail = serde_json::from_str(
            r#"{
            "description":"","comments":[],"material_id":null,"facts":{},
            "submission":{"recorded":true, "submitted_at":"2026-03-10T11:30:00Z",
                "material_due":"2026-03-09T14:00:00Z", "missing_uploads":1},
            "files":[
             {"id":5,"title":"Same.pdf","coverage":"text","saved":true,"viewable":true,"role":"submission","comment":false},
             {"id":6,"title":"Same.pdf","coverage":"text","saved":true,"viewable":true,"role":"reference","comment":false},
             {"id":7,"title":"Old.pdf","coverage":"text","saved":false,"viewable":false,"comment":false},
             {"id":8,"title":"Notes.pdf","coverage":"text","saved":false,"viewable":false,"comment":true},
             {"id":9,"title":"Other.pdf","coverage":"text","saved":false,"viewable":false,"role":"unknown","comment":false}
            ]}"#
        ).unwrap();
        let groups: Vec<_> = detail
            .file_groups()
            .into_iter()
            .map(|(role, files)| (role, files.into_iter().map(|f| f.id).collect::<Vec<_>>()))
            .collect();
        assert_eq!(
            groups,
            vec![
                (FileRole::Reference, vec![6]),
                (FileRole::Submission, vec![5]),
                (FileRole::Comment, vec![8]),
                (FileRole::Other, vec![7, 9]),
            ]
        );
        let evidence = detail.submission.unwrap();
        assert!(evidence.recorded);
        assert_eq!(evidence.missing_uploads, 1);
        assert_eq!(
            evidence.material_due.as_deref(),
            Some("2026-03-09T14:00:00Z")
        );
    }

    #[test]
    fn archive_paths_never_promote_missing_or_empty_ids() {
        use cu_brief_desktop::catalog::Place;
        let detail = |raw: &str| {
            serde_json::from_str::<Detail>(&format!(
                r#"{{
                "description":"","comments":[],"files":[],"material_id":null,
                "facts":{{}},"lms_path":{raw},"notes":[{{"id":5,"preview":"Example"}}]
            }}"#
            ))
            .unwrap()
        };
        assert_eq!(detail("null").section(), None);
        assert_eq!(detail(r#"{"course_id":0}"#).section(), None);
        assert_eq!(detail(r#"{"course_id":7,"lesson_id":2}"#).section(), None);
        assert_eq!(
            detail(r#"{"course_id":8}"#).section(),
            Some(Place::Course(8))
        );
        assert_eq!(
            detail(r#"{"course_id":7,"topic_id":3}"#).section(),
            Some(Place::Topic(7, 3))
        );
        let page = detail(r#"{"course_id":7,"topic_id":3,"lesson_id":2}"#);
        assert_eq!(page.section(), Some(Place::Lesson(7, 3, 2)));
        assert_eq!(page.notes[0].id, 5);
    }

    #[test]
    fn only_a_confirmed_grade_is_featured_even_if_lms_supplies_zero() {
        let mut detail: Detail = serde_json::from_str(
            r#"{
            "description":"","comments":[],"files":[],"material_id":null,
            "assignment_header":{"title":"New title","channel":"Course","due":"2031-02-04"},
            "facts":{"state":"backlog","score":"0","maxScore":"10"}
        }"#,
        )
        .unwrap();
        assert_eq!(detail.grade(En), None);
        detail.facts.insert("state".into(), "inProgress".into());
        assert_eq!(detail.grade(En), None);
        detail.facts.insert("state".into(), "evaluated".into());
        assert_eq!(detail.grade(En).as_deref(), Some("Score 0 / 10"));
        let header = detail.assignment_header.as_ref().unwrap();
        assert_eq!(header.title, "New title");
        assert!(header.interval(Zone::Moscow).unwrap().2);
    }
}
