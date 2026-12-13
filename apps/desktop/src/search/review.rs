//! The desktop and MCP use the same local, bilingual message detector.
//! This page never transmits the user's regular search or course filters.
use super::{Hit, Moment, Results, SearchError, PAGE_SIZE};
use crate::schedule::{moscow, Freshness};
use serde::Deserialize;
use std::collections::{BTreeMap, HashSet};

pub const HOURS: [u16; 4] = [24, 72, 168, 336];
pub const SOURCES: [&str; 4] = ["time", "mail", "lms", "telegram"];

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Review {
    pub hours: u16,
    pub source: &'static str,
    pub offset: usize,
}

impl Default for Review {
    fn default() -> Self {
        Self {
            hours: 72,
            source: "all",
            offset: 0,
        }
    }
}

impl Review {
    pub fn filter(self, source: &'static str) -> Self {
        if source == "all" || SOURCES.contains(&source) {
            Self {
                source,
                offset: 0,
                ..self
            }
        } else {
            self
        }
    }

    pub fn window(self, hours: u16) -> Self {
        if HOURS.contains(&hours) {
            Self {
                hours,
                offset: 0,
                ..self
            }
        } else {
            self
        }
    }

    pub fn page(self, offset: usize) -> Self {
        Self { offset, ..self }
    }

    pub fn arguments(self) -> [String; 9] {
        [
            "review-messages".into(),
            "--hours".into(),
            self.hours.to_string(),
            "--source".into(),
            self.source.into(),
            "--offset".into(),
            self.offset.to_string(),
            "--limit".into(),
            PAGE_SIZE.to_string(),
        ]
    }

    pub fn decode(self, raw: &[u8]) -> Result<Results, SearchError> {
        let reply: Response = serde_json::from_slice(raw).map_err(|_| SearchError::Unavailable)?;
        let summary = reply.summary;
        let remaining = summary.total.saturating_sub(self.offset);
        let more = remaining > PAGE_SIZE;
        if reply.source != self.source
            || reply.hours != self.hours
            || reply.offset != self.offset
            || reply.next_offset != more.then(|| self.offset + PAGE_SIZE)
            || reply.items.len() != remaining.min(PAGE_SIZE)
            || !summary.valid(self.source)
        {
            return Err(SearchError::Unavailable);
        }
        let mut ids = HashSet::new();
        let mut hits = Vec::with_capacity(reply.items.len());
        for item in reply.items {
            if item.id <= 0
                || !ids.insert(item.id)
                || !SOURCES.contains(&item.source.as_str())
                || (self.source != "all" && self.source != item.source)
                || summary.count(&item.source) == 0
                || !matches!(
                    item.kind.as_str(),
                    "message" | "reply" | "comment" | "email"
                )
                || moscow(&item.instant_utc).is_none()
            {
                return Err(SearchError::Unavailable);
            }
            hits.push(item.hit().ok_or(SearchError::Unavailable)?);
        }
        Ok(Results {
            hits,
            review: Some(summary.into()),
            more,
            ..Results::default()
        })
    }
}

#[derive(Deserialize)]
struct Response {
    source: String,
    hours: u16,
    offset: usize,
    next_offset: Option<usize>,
    items: Vec<Candidate>,
    #[serde(flatten)]
    summary: Summary,
}

#[derive(Debug, Deserialize)]
struct Status {
    result: String,
    freshness: Freshness,
}

#[derive(Debug, Deserialize)]
pub struct Summary {
    pub total: usize,
    source_counts: BTreeMap<String, usize>,
    sources: BTreeMap<String, Status>,
    next_change_at: Option<String>,
}

impl Summary {
    fn valid(&self, source: &str) -> bool {
        SOURCES
            .iter()
            .all(|&s| self.source_counts.contains_key(s) && self.sources.contains_key(s))
            && self.source_counts.len() == SOURCES.len()
            && self.count(source) == self.total
            && self
                .next_change_at
                .as_deref()
                .is_none_or(|t| moscow(t).is_some())
    }

    pub fn count(&self, source: &str) -> usize {
        if source == "all" {
            self.source_counts
                .values()
                .copied()
                .fold(0, usize::saturating_add)
        } else {
            self.source_counts.get(source).copied().unwrap_or_default()
        }
    }

    pub fn visible(&self, key: &str) -> bool {
        key != "telegram"
            || self.count(key) > 0
            || self
                .sources
                .get(key)
                .is_some_and(|s| s.result != "never synced")
    }

    /// Show stale and missing coverage separately, including sources with zero matches.
    pub fn issues(&self, source: &str) -> (Vec<&'static str>, Vec<&'static str>) {
        let (mut stale, mut unavailable) = (Vec::new(), Vec::new());
        for key in SOURCES {
            if (source != "all" && source != key) || !self.visible(key) {
                continue;
            }
            match self.sources[key].freshness {
                Freshness::Fresh => (),
                Freshness::Stale => stale.push(key),
                Freshness::Unavailable => unavailable.push(key),
            }
        }
        (stale, unavailable)
    }

    pub fn expired(&self, now: Moment) -> bool {
        self.next_change_at
            .as_deref()
            .and_then(moscow)
            .is_some_and(|t| t < now)
    }
}

#[derive(Deserialize)]
struct Candidate {
    id: i64,
    source: String,
    kind: String,
    title: String,
    excerpt: String,
    channel: String,
    author: String,
    instant_utc: String,
    url: String,
    cue: String,
    match_field: String,
}

impl Candidate {
    fn hit(mut self) -> Option<Hit> {
        if self.cue.is_empty() {
            return None;
        }
        // Keep byte ranges local to these exact strings. A cleaned preview with
        // collapsed whitespace isn't a valid anchor into the original letter.
        let mut title_marks = Vec::new();
        let mut excerpt_marks = Vec::new();
        let (text, marks) = match self.match_field.as_str() {
            "title" => (&self.title, &mut title_marks),
            "excerpt" => (&self.excerpt, &mut excerpt_marks),
            _ => return None,
        };
        let start = text.find(&self.cue)?;
        marks.push(start..start + self.cue.len());
        // Time and Telegram use the post's first line as its archive title.
        // Only trim a complete repeat when no mark relies on the excerpt.
        if !title_marks.is_empty() && matches!(self.source.as_str(), "time" | "telegram") {
            if let Some(tail) = self
                .excerpt
                .strip_prefix(&self.title)
                .filter(|tail| tail.starts_with(char::is_whitespace))
            {
                self.excerpt = tail.trim_start().to_owned();
            }
        }
        Some(Hit {
            id: self.id,
            source: self.source,
            kind: self.kind,
            title: self.title,
            channel: self.channel,
            author: self.author,
            published: self.instant_utc,
            has_link: self.url.starts_with("https://"),
            excerpt: self.excerpt,
            title_marks,
            excerpt_marks,
            change: None,
            inactive: None,
            mail_cancellation: false,
            anchor: None,
            due: String::new(),
            event: String::new(),
        })
    }
}
