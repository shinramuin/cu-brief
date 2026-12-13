use super::{Moment, Results, SearchError};
use rusqlite::{Connection, Row};

/// Elapsed hours, independent of midnight or daylight-saving changes.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Period {
    Day,
    Week,
    Month,
}

impl Period {
    pub fn seconds(self) -> i64 {
        match self {
            Self::Day => 86_400,
            Self::Week => 7 * 86_400,
            Self::Month => 30 * 86_400,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ChangeKind {
    Added,
    Date,
    Status,
    Updated,
}

#[derive(Clone, Copy, Debug)]
pub struct Change {
    pub kind: ChangeKind,
    pub at: Moment,
}

fn instant(seconds: i64) -> rusqlite::Result<Moment> {
    chrono::DateTime::from_timestamp(seconds, 0)
        .map(|at| at.fixed_offset())
        .ok_or(rusqlite::Error::IntegralValueOutOfRange(0, seconds))
}

pub(super) fn tracking_since(db: &Connection) -> Result<Moment, SearchError> {
    let installed: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='change_tracking')",
        [],
        |r| r.get(0),
    )?;
    if !installed {
        return Err(SearchError::NoTracking);
    }
    Ok(db.query_row(
        "SELECT started_at FROM change_tracking WHERE singleton=1",
        [],
        |r| instant(r.get(0)?),
    )?)
}

impl Change {
    pub(super) fn from_row(row: &Row, column: usize) -> rusqlite::Result<Self> {
        let kind = match row.get_ref(column)?.as_str()? {
            "added" => ChangeKind::Added,
            "date" => ChangeKind::Date,
            "status" => ChangeKind::Status,
            _ => ChangeKind::Updated,
        };
        Ok(Self {
            kind,
            at: instant(row.get(column + 1)?)?,
        })
    }
}

impl Results {
    /// Ordered newest first. Only the last visible row can expire first.
    pub fn expired(&self, period: Period, now: Moment) -> bool {
        self.hits
            .last()
            .and_then(|hit| hit.change)
            .is_some_and(|last| last.at.timestamp() < now.timestamp() - period.seconds())
    }
}
