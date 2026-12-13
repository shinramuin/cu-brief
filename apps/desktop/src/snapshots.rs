//! Read-only dashboard snapshots. SQLite's data_version is only comparable
//! on the same connection. Never hold a transaction between local checks.

use crate::{
    preferences::Zone,
    schedule::{self, Moment, Schedule},
};
use rusqlite::Connection;
use std::{path::Path, path::PathBuf, sync::Arc};

#[derive(Debug, Clone)]
pub enum LoadError {
    Missing,
    InvalidArchive,
    Busy,
    Unreadable(String),
}

impl From<&'static str> for LoadError {
    fn from(reason: &'static str) -> Self {
        Self::Unreadable(reason.to_owned())
    }
}

impl From<rusqlite::Error> for LoadError {
    fn from(error: rusqlite::Error) -> Self {
        use rusqlite::ErrorCode::*;
        match error.sqlite_error_code() {
            Some(NotADatabase | DatabaseCorrupt) => Self::InvalidArchive,
            Some(DatabaseBusy | DatabaseLocked) => Self::Busy,
            _ => Self::Unreadable(error.to_string()),
        }
    }
}

impl std::fmt::Display for LoadError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(match self {
            Self::Missing => "Локальный архив не найден.",
            Self::InvalidArchive => "Не удалось прочитать базу данных CU Brief.",
            Self::Busy => "Архив занят другой операцией.",
            Self::Unreadable(reason) => reason,
        })
    }
}

#[derive(Debug, Clone)]
pub struct Snapshot {
    pub data: Arc<Schedule>,
    /// False for clock and time-zone transitions with no new archive writes.
    pub archive_changed: bool,
}

#[derive(PartialEq)]
struct FileIdentity {
    path: PathBuf,
    #[cfg(unix)]
    device_inode: (u64, u64),
    #[cfg(not(unix))]
    timestamps: (
        Option<std::time::SystemTime>,
        Option<std::time::SystemTime>,
        u64,
    ),
}

impl FileIdentity {
    fn read(path: &Path) -> Result<Self, LoadError> {
        #[cfg(unix)]
        use std::os::unix::fs::MetadataExt;
        let meta = path.metadata().map_err(|error| {
            if error.kind() == std::io::ErrorKind::NotFound {
                LoadError::Missing
            } else {
                LoadError::Unreadable(error.to_string())
            }
        })?;
        if !meta.is_file() {
            return Err("Не удалось открыть файл архива.".into());
        }
        Ok(Self {
            path: path.to_owned(),
            #[cfg(unix)]
            device_inode: (meta.dev(), meta.ino()),
            #[cfg(not(unix))]
            timestamps: (meta.created().ok(), meta.modified().ok(), meta.len()),
        })
    }
}

struct Previous {
    identity: FileIdentity,
    db: Connection,
    version: i64,
    at: Moment,
    data: Arc<Schedule>,
}

#[derive(Default)]
pub struct Reader {
    previous: Option<Previous>,
}

impl Reader {
    pub fn read(&mut self, path: &Path, at: Moment, zone: Zone) -> Result<Snapshot, LoadError> {
        // Take ownership before opening or reading. Any failure discards the
        // connection instead of blessing a bad version as successfully read.
        let mut previous = self.previous.take();
        let identity = FileIdentity::read(path)?;
        if previous.as_ref().is_some_and(|p| p.identity != identity) {
            previous = None;
        }
        let (db, last) = match previous {
            Some(p) => (p.db, Some((p.version, p.at, p.data))),
            None => (
                schedule::open_at(path).map_err(LoadError::Unreadable)?,
                None,
            ),
        };
        let tx = db.unchecked_transaction()?;
        let version = tx.query_row("PRAGMA data_version", [], |r| r.get::<_, i64>(0))?;
        let archive_changed = last.as_ref().is_none_or(|(v, _, _)| *v != version);
        let data = match last {
            Some((_, old_at, data))
                if !archive_changed
                    && at >= old_at
                    && data.display_zone == zone
                    && !data.date_groups_changed(at) =>
            {
                data
            }
            _ => Arc::new(schedule::load_in_zone(&tx, at, zone)?),
        };
        drop(tx);
        self.previous = Some(Previous {
            identity,
            db,
            version,
            at,
            data: data.clone(),
        });
        Ok(Snapshot {
            data,
            archive_changed,
        })
    }
}
