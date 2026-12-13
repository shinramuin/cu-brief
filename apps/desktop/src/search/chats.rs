//! Resolve saved Time conversations on the same SQLite snapshot as their posts.
use super::SearchError;
use rusqlite::{Connection, Row};

const ROOMS: &str = include_str!("../../../../cu_brief/time_chats.sql");

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ChatKind {
    Direct,
    Group,
    Private,
    Public,
    Unknown,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Category {
    #[default]
    All,
    Direct,
    Groups,
    Channels,
}

#[derive(Debug)]
pub struct Chat {
    pub id: i64,
    pub name: String,
    pub kind: ChatKind,
    pub last_message_at: String,
    pub messages: usize,
    pub(super) scope: String,
}

impl Chat {
    fn from_row(row: &Row) -> rusqlite::Result<Self> {
        let kind = row
            .get_ref("metadata")?
            .as_str()?
            .lines()
            .find_map(|line| match line {
                "type: D" => Some(ChatKind::Direct),
                "type: G" => Some(ChatKind::Group),
                "type: P" => Some(ChatKind::Private),
                "type: O" => Some(ChatKind::Public),
                _ => None,
            })
            .unwrap_or(ChatKind::Unknown);
        Ok(Self {
            id: row.get("id")?,
            name: row.get("name")?,
            scope: row.get("scope")?,
            last_message_at: row.get("last_message_at")?,
            messages: row.get("messages")?,
            kind,
        })
    }

    pub(super) fn resolve(db: &Connection, record_id: i64) -> Result<Self, SearchError> {
        if record_id <= 0 {
            return Err(SearchError::ChatUnavailable);
        }
        db.query_row(ROOMS, [record_id], Self::from_row)
            .map_err(|error| {
                if matches!(error, rusqlite::Error::QueryReturnedNoRows) {
                    SearchError::ChatUnavailable
                } else {
                    error.into()
                }
            })
    }

    pub(super) fn list(db: &Connection) -> Result<Vec<Self>, SearchError> {
        let mut stmt = db.prepare(ROOMS)?;
        let rows = stmt.query_map([0], Self::from_row)?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }
}

#[derive(Default)]
pub struct Directory {
    pub category: Category,
    pub filter: String,
    pub offset: usize,
}

const PAGE_SIZE: usize = 15;

pub struct Page<'a> {
    pub rows: Vec<&'a Chat>,
    pub start: usize,
    pub total: usize,
    pub previous: Option<usize>,
    pub next: Option<usize>,
}

fn fold(value: &str) -> String {
    value.to_lowercase().replace('ё', "е")
}

impl Directory {
    pub fn page<'a>(&self, chats: &'a [Chat]) -> Page<'a> {
        let matches = self.matches(chats);
        let total = matches.len();
        let start = self.offset.min(total.saturating_sub(1)) / PAGE_SIZE * PAGE_SIZE;
        let end = (start + PAGE_SIZE).min(total);
        Page {
            rows: matches[start..end].to_vec(),
            start,
            total,
            previous: start.checked_sub(PAGE_SIZE),
            next: (end < total).then_some(end),
        }
    }

    pub fn matches<'a>(&self, chats: &'a [Chat]) -> Vec<&'a Chat> {
        let search = fold(&self.filter);
        let terms: Vec<_> = search.split_whitespace().collect();
        chats
            .iter()
            .filter(|chat| match self.category {
                Category::All => true,
                Category::Direct => chat.kind == ChatKind::Direct,
                Category::Groups => chat.kind == ChatKind::Group,
                Category::Channels => matches!(chat.kind, ChatKind::Private | ChatKind::Public),
            })
            .filter(|chat| {
                if terms.is_empty() {
                    return true;
                }
                let name = fold(&chat.name);
                terms.iter().all(|word| name.contains(word))
            })
            .collect()
    }
}
