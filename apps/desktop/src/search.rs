//! Bounded, read-only search over the same archive the command line indexes.
//! Free-text queries stay in this process. No shell, query log or remote request.
use crate::{
    catalog::{self, Choice, Panel, Place},
    preferences::Zone,
    schedule::{display_interval, InactiveDate, Moment},
};
use rusqlite::{params_from_iter, types::Value, Connection};

use std::ops::Range;
use std::sync::Arc;

mod changes;
pub mod chats;
mod excerpts;
mod formats;
pub mod review;
mod terms;
mod worker;
pub use changes::{Change, ChangeKind, Period};
pub use excerpts::Anchor;
use excerpts::{passage, unmark, BEGIN};
pub use formats::FileType;
use worker::Cancellation;
pub use worker::Job;

pub const PAGE_SIZE: usize = 15;

/// All local navigation uses the same visibility as Archive.search. An explicitly
/// imported thread can be local-only with no membership row. A confirmed exit
/// hides it from new reads without deleting the user's historical copy.
pub const VISIBLE_RECORD: &str = "(r.source != 'time' OR NOT EXISTS (
    SELECT 1 FROM channels c WHERE c.id=r.scope AND c.joined=0
))";

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Query {
    pub text: String,
    pub phrase: bool,
    pub whole_numbers: bool,
    pub added_first: bool,
    pub source: Option<&'static str>,
    pub period: Option<Period>,
    pub files_only: bool,
    pub file_type: FileType,
    pub name_only: bool,
    pub assignments_only: bool,
    pub within: Place,
    pub picker: Option<Place>,
    pub chat_picker: bool,
    pub chat_record: Option<i64>,
    pub review: Option<review::Review>,
    pub offset: usize,
}

impl Query {
    pub fn select_source(&mut self, source: Option<&'static str>) {
        self.source = source;
        self.chat_picker = false;
        self.chat_record = None;
        self.picker = None;
        self.within = Place::All;
        self.assignments_only = false;
        self.offset = 0;
    }

    pub fn choose_chat(&mut self, record: i64) {
        self.select_source(Some("time"));
        self.chat_record = Some(record);
    }

    pub fn toggle_files(&mut self) {
        if self.files() {
            self.clear_file_filters();
        } else {
            self.files_only = true;
        }
        self.assignments_only = false;
        self.offset = 0;
    }

    pub fn toggle_phrase(&mut self) {
        self.phrase = !self.phrase;
        self.offset = 0;
    }

    pub fn clear_filters(&mut self) {
        *self = Self {
            text: std::mem::take(&mut self.text),
            ..Self::default()
        };
    }

    pub fn choose(&mut self, action: Choice) {
        match action {
            Choice::Browse(path) => self.picker = Some(path),
            Choice::Close => self.picker = None,
            Choice::Select(path) => {
                self.chat_record = None;
                self.chat_picker = false;
                self.within = path;
                if path == Place::All {
                    self.assignments_only = false;
                }
                self.source = Some("lms");
                self.picker = None;
                self.offset = 0;
            }
            Choice::Assignments => {
                self.assignments_only = !self.assignments_only;
                self.clear_file_filters();
                self.offset = 0;
            }
        }
    }

    pub fn text(text: &str) -> Self {
        Self {
            text: text.into(),
            ..Self::default()
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SearchError {
    ChatUnavailable,
    NoTracking,
    TooLong,
    Unavailable,
}

#[derive(Clone, Debug)]
pub struct Hit {
    pub id: i64,
    pub change: Option<Change>,
    pub source: String,
    pub kind: String,
    pub title: String,
    pub channel: String,
    pub author: String,
    pub published: String,
    pub has_link: bool,
    pub inactive: Option<InactiveDate>,
    pub mail_cancellation: bool,
    pub excerpt: String,
    pub title_marks: Vec<Range<usize>>,
    pub excerpt_marks: Vec<Range<usize>>,
    pub anchor: Option<Anchor>,
    due: String,
    event: String,
}

impl Hit {
    pub fn interval(&self, zone: Zone) -> Option<(Moment, Option<Moment>, bool)> {
        display_interval(&self.due, &self.event, zone)
    }
}

fn calendar_preview(body: &str, attachment: bool) -> String {
    let unfolded;
    let body = if attachment {
        unfolded = body
            .replace("\r\n", "\n")
            .replace("\n ", "")
            .replace("\n\t", "");
        unfolded.split("\nEND:VEVENT").next().unwrap_or_default()
    } else {
        body
    };
    let mut summary = String::new();
    let mut room = String::new();
    let mut description = String::new();
    for line in body.lines() {
        let Some((key, raw)) = line.split_once(':') else {
            continue;
        };
        let dest = match key.split(';').next().unwrap_or_default() {
            "SUMMARY" if attachment => &mut summary,
            "LOCATION" | "location" => &mut room,
            "DESCRIPTION" | "description" => &mut description,
            _ => continue,
        };
        if dest.is_empty() {
            *dest = if key.starts_with(|c: char| c.is_ascii_uppercase()) {
                raw.trim()
                    .replace("\\,", ",")
                    .replace("\\;", ";")
                    .replace("\\n", " ")
                    .replace("\\N", " ")
            } else {
                raw.trim().to_owned()
            }
        }
    }
    [summary, room, description]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" · ")
}

#[derive(Clone, Debug, Default)]
pub struct Results {
    pub hits: Vec<Hit>,
    pub review: Option<Arc<review::Summary>>,
    pub chats: Option<Arc<[chats::Chat]>>,
    pub conversation: Option<Arc<chats::Chat>>,
    pub tracking_since: Option<Moment>,
    pub more: bool,
    pub panel: Option<Arc<Panel>>,
}

impl From<rusqlite::Error> for SearchError {
    fn from(_: rusqlite::Error) -> Self {
        // Do not surface SQLite's SQL context or the user's search terms in diagnostics.
        SearchError::Unavailable
    }
}

pub fn find(db: &Connection, query: &Query) -> Result<Results, SearchError> {
    // Review uses the existing local message detector via the reader pipe.
    // Falling back to regular search here would show unrelated records.
    if query.review.is_some() {
        return Err(SearchError::Unavailable);
    }
    let unrestricted = query.within == Place::All && query.picker.is_none();
    if query.chat_picker {
        return Ok(Results {
            chats: Some(chats::Chat::list(db)?.into()),
            ..Results::default()
        });
    }
    if unrestricted && query.period.is_none() && query.chat_record.is_none() {
        return matches(db, query, Results::default(), None);
    }
    // Keep the outline and results on one SQLite snapshot, even during sync.
    let tx = db
        .is_autocommit()
        .then(|| db.unchecked_transaction())
        .transpose()?;
    let db = tx.as_deref().unwrap_or(db);
    if unrestricted {
        return matches(db, query, Results::default(), None);
    }
    let (panel, ids) = catalog::select(
        db,
        query.picker.unwrap_or(query.within),
        query.picker.is_some(),
    )?;
    let page = Results {
        panel: Some(Arc::new(panel)),
        ..Results::default()
    };
    if query.picker.is_some() || (ids.is_empty() && query.period.is_none()) {
        return Ok(page);
    }
    matches(db, query, page, Some(ids))
}

fn matches(
    db: &Connection,
    query: &Query,
    mut page: Results,
    ids: Option<Vec<i64>>,
) -> Result<Results, SearchError> {
    let text = query.text.trim();
    if text.chars().count() > 320 {
        return Err(SearchError::TooLong);
    }
    let mut clauses = vec![VISIBLE_RECORD];
    let mut args: Vec<Value> = Vec::new();
    let recent = query.period.is_some();
    if let Some(period) = query.period {
        page.tracking_since = Some(changes::tracking_since(db)?);
        let now = chrono::Utc::now().timestamp();
        clauses.push("c.changed_at BETWEEN ? AND ?");
        args.extend([Value::from(now - period.seconds()), Value::from(now)]);
    }
    // For broad format browsing, use title tokens to get a fast candidate
    // list. A course, conversation or change window has a narrower index.
    let by_format = query.file_type != FileType::All
        && text.is_empty()
        && !recent
        && query.chat_record.is_none()
        && ids.is_none();
    let names = (by_format
        || (query.name_only && !text.is_empty() && query.record_number().is_none()))
        && formats::has_name_index(db)?;
    let match_sql = if names {
        "file_names MATCH ?"
    } else {
        "idx MATCH ?"
    };
    let mut ranked = false;
    let mut order = "r.id DESC";
    if let Some(record) = query.chat_record {
        let chat = chats::Chat::resolve(db, record)?;
        clauses.push("r.source='time' AND r.scope=?");
        args.push(chat.scope.clone().into());
        if text.is_empty() && !query.files() && !recent {
            clauses.push("r.kind IN ('message','reply')");
            order = "r.published DESC,r.id DESC";
        } else {
            clauses.push("r.kind!='channel'");
        }
        page.conversation = Some(Arc::new(chat));
    }
    let mut marked_title = "NULL";
    let mut excerpt = "substr(r.body,1,181)";
    if let Some(number) = query.record_number() {
        let Ok(id) = number.parse::<i64>() else {
            return Ok(page);
        };
        clauses.push(if recent { "c.record_id=?" } else { "r.id=?" });
        args.push(id.into());
    } else if !text.is_empty() {
        let Some(expression) = query.expression()? else {
            return Ok(page);
        };
        ranked = true;
        clauses.push(match_sql);
        args.push(if query.name_only {
            format!("title:({expression})").into()
        } else {
            expression.into()
        });
        if let Some(chat) = &page.conversation {
            // Restrict the prefix scan as well as filtering the final results.
            // Include attachments and keep the exact scope test for gaps.
            let (lo, hi): (i64, i64) = db.query_row(
                "SELECT min(id),max(id) FROM records WHERE source='time' AND scope=?",
                [&chat.scope],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )?;
            clauses.push("idx.rowid BETWEEN ? AND ?");
            args.extend([lo.into(), hi.into()]);
        }
        // FTS can walk rowids backwards and stop at a full page, avoiding a
        // relevance score for every matching row. Edits keep their original ID.
        order = if query.added_first {
            "idx.rowid DESC"
        } else {
            "idx.rank"
        };
        // Preserve the tokenizer's exact match ranges, including Cyrillic
        // prefixes. Formatting markers are interpreted as plain text spans.
        marked_title = if names {
            "highlight(file_names,0,char(57344),char(57345))"
        } else {
            "highlight(idx,0,char(57344),char(57345))"
        };
        if !query.name_only {
            excerpt = if query.single_term() && !recent {
                excerpts::FIRST
            } else {
                excerpts::BEST
            };
        }
    }
    if let Some(source) = query.source {
        // Check a small source's IDs before reading any unrelated bodies.
        // Unary + keeps one FTS scan and asks SQLite to rank only survivors.
        // Large sources benefit from FTS rank order and fewer extra excerpts.
        let small = ranked
            && !recent
            && !query.added_first
            && !query.name_only
            && ids.is_none()
            && query.chat_record.is_none()
            && db.query_row(
                "SELECT NOT EXISTS(SELECT 1 FROM records WHERE source=? LIMIT 1 OFFSET 1024)",
                [source],
                |row| row.get::<_, bool>(0),
            )?;
        if small {
            clauses.push("+idx.rowid IN (SELECT id FROM records WHERE source=?)");
            order = "+idx.rank,idx.rowid";
        } else {
            clauses.push(if recent { "c.source=?" } else { "r.source=?" });
        }
        args.push(source.to_string().into());
    }
    if let Some(ids) = ids.as_ref() {
        // One FTS scan over the smallest enclosing range. A direct IN on the
        // FTS rowid can force a separate prefix scan for every record. The
        // unary + keeps the exact membership check as a post-filter.
        if ranked {
            let (Some(lo), Some(hi)) = (ids.iter().min(), ids.iter().max()) else {
                return Ok(page);
            };
            clauses.push(
                "idx.rowid BETWEEN ? AND ? AND +idx.rowid IN (SELECT value FROM json_each(?))",
            );
            args.extend([(*lo).into(), (*hi).into()]);
        } else {
            clauses.push(if recent {
                "c.record_id IN (SELECT value FROM json_each(?))"
            } else {
                "r.id IN (SELECT value FROM json_each(?))"
            });
        }
        args.push(
            serde_json::to_string(ids)
                .map_err(|_| SearchError::Unavailable)?
                .into(),
        );
    }
    if query.assignments_only {
        clauses.push("r.source='lms' AND r.kind='assignment'");
    }
    if query.files() && query.chat_record.is_some() {
        // An empty chat should not walk every other room's file history.
        clauses.push("r.kind IN ('attachment','linked attachment','archived attachment')");
        if !ranked {
            order = "+r.id DESC";
        }
    } else if query.files() {
        // Avoid sorting every attachment by id via the kind/publication index.
        // Unary + keeps the text comparison and lets SQLite walk the latest ids.
        clauses.push("+r.kind IN ('attachment','linked attachment','archived attachment')");
    }

    if by_format {
        clauses.push(match_sql);
        args.push(query.file_type.title_terms());
        order = "idx.rowid DESC";
    }
    let suffix = query.file_type.suffix_predicate(&mut args);
    if let Some(condition) = suffix.as_deref() {
        clauses.push(condition);
    }

    // Keep the index that satisfies the selected order in the outer loop.
    // With a text query, search FTS once, then check the small change rows
    // before loading record bodies. Never start a prefix scan for each change.
    let index = if names { "file_names AS idx" } else { "idx" };
    let table = match (ranked || by_format, recent) {
        (true, true) => format!(
            "{index} CROSS JOIN record_changes c ON c.record_id=idx.rowid
                      CROSS JOIN records r ON r.id=c.record_id"
        ),
        (false, true) => "record_changes c CROSS JOIN records r ON r.id=c.record_id".to_owned(),
        (true, false) => format!("{index} CROSS JOIN records r ON r.id=idx.rowid"),
        (false, false) => "records r".to_owned(),
    };
    let change_columns = if recent {
        order = "c.changed_at DESC,c.record_id DESC";
        ", c.reason, c.changed_at"
    } else {
        ""
    };
    let sql = format!(
        "SELECT r.id,r.source,r.kind,r.title,r.channel,r.author,r.published,r.due,
                r.kind!='archived attachment' AND r.url LIKE 'https://%', {excerpt},
                CASE WHEN r.source='yandex' AND r.kind IN ('event','calendar entry','calendar task')
                     THEN substr(r.body,1,8000)
                     WHEN r.source='mail' AND r.kind='attachment' AND lower(r.title) LIKE '%.ics'
                     THEN substr(r.body,1,8000) ELSE '' END, {marked_title},
                CASE WHEN r.source='yandex' THEN r.state ELSE '' END,
                CASE WHEN r.source='lms' AND r.kind IN ('assignment','course','lesson','theme',
                    'material','course information','student information','comment')
                    THEN substr(r.body,1,4096)
                    WHEN r.source='mail' AND r.kind='email' THEN substr(r.body,1,4096) END {change_columns}
         FROM {table} WHERE {} ORDER BY {order} LIMIT ? OFFSET ?",
        clauses.join(" AND ")
    );
    args.push(((PAGE_SIZE + 1) as i64).into());
    args.push((query.offset.min(i64::MAX as usize) as i64).into());
    let mut stmt = db.prepare(&sql)?;
    let mut hits = stmt
        .query_map(params_from_iter(args), |row| {
            let title: String = row.get(3)?;
            let marked: Option<String> = row.get(11)?;
            let event: String = row.get(10)?;
            let mail_calendar = !event.is_empty() && row.get_ref(1)?.as_str()? == "mail";
            let mail_cancellation = mail_calendar
                && event
                    .lines()
                    .take_while(|line| *line != "BEGIN:VEVENT")
                    .any(|line| line.trim().eq_ignore_ascii_case("METHOD:CANCEL"));
            let raw = row.get_ref(9)?.as_str()?;
            // Only untouched FTS quotes have reliable text-reader anchors.
            let body_hit = marked.is_some() && !query.name_only;
            let (excerpt, excerpt_marks, anchor) = if body_hit && raw.contains(BEGIN) {
                passage(raw, true)
            } else if row.get_ref(1)?.as_str()? == "time" {
                match row.get_ref(2)?.as_str()? {
                    "message" | "reply" => passage(crate::document::message(raw), false),
                    "channel" => (String::new(), Vec::new(), None),
                    _ => passage(raw, body_hit),
                }
            } else if !event.is_empty() {
                passage(&calendar_preview(&event, mail_calendar), false)
            } else if let Some(fields) = row.get::<_, Option<String>>(13)? {
                if row.get_ref(1)?.as_str()? == "mail" {
                    passage(crate::document::mail_body(&fields), false)
                } else {
                    passage(&crate::document::prose(&fields), false)
                }
            } else {
                passage(raw, body_hit)
            };
            let title_marks = marked
                .map(|s| unmark(&s))
                .filter(|(plain, _)| *plain == title)
                .map(|(_, marks)| marks)
                .unwrap_or_default();
            Ok(Hit {
                id: row.get(0)?,
                change: recent.then(|| Change::from_row(row, 14)).transpose()?,
                source: row.get(1)?,
                kind: row.get(2)?,
                title,
                title_marks,
                channel: row.get(4)?,
                author: row.get(5)?,
                published: row.get(6)?,
                due: row.get(7)?,
                has_link: row.get(8)?,
                inactive: InactiveDate::from_state(&row.get::<_, String>(12)?),
                mail_cancellation,
                excerpt,
                excerpt_marks,
                anchor,
                event,
            })
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let more = hits.len() > PAGE_SIZE;
    hits.truncate(PAGE_SIZE);
    page.hits = hits;
    page.more = more;
    Ok(page)
}

#[derive(Clone, Copy, Default)]
enum Intent {
    #[default]
    None,
    Open(i64),
    FocusFirst,
}

/// Coalesce typing, filter changes and refreshes. Only the newest request
/// owns the results. A cancelled SQLite reader must exit before another starts.
#[derive(Default)]
pub struct SearchState {
    pub query: Query,
    pub filters_open: bool,
    pub formats_open: bool,
    pub directory: chats::Directory,
    pub results: Option<Result<Results, SearchError>>,
    // Keep controls mounted while typing, paging, or closing a picker. The
    // panel is presentation only. New searches always resolve fresh IDs.
    course: Option<(Place, Arc<Panel>)>,
    revision: u64,
    waiting: bool,
    pending: bool,
    intent: Intent,
    running: Option<(u64, Arc<Cancellation>)>,
}

impl SearchState {
    pub fn expired(&self, now: Moment) -> bool {
        let Some(Ok(page)) = &self.results else {
            return false;
        };
        if let Some(summary) = &page.review {
            return summary.expired(now);
        }
        self.query.period.is_some_and(|p| page.expired(p, now))
    }

    pub fn toggle_filters(&mut self) {
        // A disclosure is local to the view. Keep the current query, active
        // worker, result page and pending keyboard action intact.
        self.filters_open = !self.filters_open;
        self.formats_open = false;
    }

    pub fn toggle_formats(&mut self) {
        self.formats_open = self.query.files() && !self.formats_open;
    }

    pub fn course_panel(&self) -> Option<&Panel> {
        self.course
            .as_ref()
            .filter(|(at, _)| *at == self.query.within)
            .map(|(_, p)| p.as_ref())
    }

    /// A commit in the archive invalidates the search, not the current query
    /// or the typing delay. Keep the visible page while its replacement loads.
    pub fn refresh(&mut self) {
        if self.pending {
            return;
        }
        let visible = self.results.take();
        let intent = self.intent;
        self.invalidate(false);
        self.intent = intent;
        self.results = visible;
    }

    pub fn invalidate(&mut self, wait: bool) {
        if let Some((_, cancel)) = &self.running {
            cancel.cancel();
        }
        self.revision = self.revision.wrapping_add(1);
        self.intent = Intent::None;
        self.results = None;
        self.waiting = wait;
        self.pending = true;
    }

    pub fn leave(&mut self) {
        self.formats_open = false;
        self.invalidate(false);
        self.pending = false;
    }

    /// Enter bypasses the typing delay. Reuse an in-flight lookup and never
    /// navigate from a number alone: first check filters and access in SQLite.
    pub fn submit(&mut self) {
        if self.query.review.is_some() {
            return;
        }
        if matches!(self.results, Some(Err(_))) {
            self.invalidate(false);
        }
        self.waiting = false;
        self.intent = self
            .query
            .record_number()
            .and_then(|n| n.parse().ok())
            .map_or(Intent::None, Intent::Open);
    }

    pub fn take_open(&mut self) -> Option<i64> {
        if self.pending || self.running.is_some() {
            return None;
        }
        let Intent::Open(requested) = self.intent else {
            return None;
        };
        self.intent = Intent::None;
        let page = self.results.as_ref()?.as_ref().ok()?;
        page.hits
            .first()
            .filter(|hit| hit.id == requested)
            .map(|hit| hit.id)
    }

    /// Down can arrive during the typing delay or while a worker is running.
    /// Recheck the focused control once the current page is actually visible.
    pub fn queue_first(&mut self, down: bool) {
        if down && self.results.is_none() && (self.pending || self.running.is_some()) {
            self.waiting = false;
            self.intent = Intent::FocusFirst;
        } else if matches!(self.intent, Intent::FocusFirst) {
            self.intent = Intent::None;
        }
    }

    pub fn take_first(&mut self) -> bool {
        if self.pending || self.running.is_some() || !matches!(self.intent, Intent::FocusFirst) {
            return false;
        }
        self.intent = Intent::None;
        matches!(self.results, Some(Ok(_)))
    }

    pub fn waiting(&self) -> Option<u64> {
        self.waiting.then_some(self.revision)
    }

    pub fn ready(&mut self, revision: u64) {
        if revision == self.revision {
            self.waiting = false;
        }
    }

    pub fn begin(&mut self) -> Option<Job> {
        if self.waiting || !self.pending || self.running.is_some() {
            return None;
        }
        let cancel = Arc::new(Cancellation::default());
        self.running = Some((self.revision, cancel.clone()));
        self.pending = false;
        Some(Job {
            query: self.query.clone(),
            revision: self.revision,
            cancel,
        })
    }

    pub fn finish(&mut self, revision: u64, result: Result<Results, SearchError>) {
        if self.running.as_ref().map(|(r, _)| *r) == Some(revision) {
            self.running = None;
            if revision == self.revision {
                if self.query.picker.is_none()
                    && !self.query.chat_picker
                    && self.query.review.is_none()
                {
                    if let Ok(page) = &result {
                        self.course = page.panel.clone().map(|p| (self.query.within, p));
                    }
                }
                self.results = Some(result);
            }
        }
    }
}
