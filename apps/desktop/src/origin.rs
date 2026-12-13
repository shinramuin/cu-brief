//! Navigate from an attachment to the exact local record it belongs to.
//! Time files already have their own membership-aware discussion view.
use crate::search::{find, Hit, Query};
use rusqlite::Connection;

#[derive(Clone, Debug)]
pub struct Origin {
    file_id: i64,
    source: String,
    scope: String,
    file: String,
    key: String,
    id: i64,
    kind: String,
    title: String,
}

impl Origin {
    pub fn load(db: &Connection, file_id: i64) -> Option<Self> {
        db.query_row(
            "SELECT f.source,f.scope,f.key,f.parent,p.id,p.kind,p.title
               FROM records f JOIN records p
                 ON f.source=p.source AND f.scope=p.scope AND f.parent=p.key
              WHERE f.id=? AND f.source!='time' AND f.parent!=''
                AND f.kind IN ('attachment','linked attachment','archived attachment')
                AND p.kind NOT IN ('attachment','linked attachment','archived attachment')",
            [file_id],
            |r| {
                Ok(Self {
                    file_id,
                    source: r.get(0)?,
                    scope: r.get(1)?,
                    file: r.get(2)?,
                    key: r.get(3)?,
                    id: r.get(4)?,
                    kind: r.get(5)?,
                    title: r.get(6)?,
                })
            },
        )
        .ok()
    }

    pub fn title(&self) -> &str {
        &self.title
    }
    pub fn kind(&self) -> &str {
        &self.kind
    }

    /// The file and parent can be moved or replaced during a sync. Resolve
    /// both identities again, using the same snapshot as the entry header.
    pub fn resolve(&self, db: &Connection) -> Option<Hit> {
        let tx = db.unchecked_transaction().ok()?;
        let current = Self::load(&tx, self.file_id)?;
        if self.source != current.source
            || self.scope != current.scope
            || self.file != current.file
            || self.key != current.key
            || self.id != current.id
            || self.kind != current.kind
        {
            return None;
        }
        find(&tx, &Query::text(&format!("#{}", self.id)))
            .ok()?
            .hits
            .pop()
    }
}
