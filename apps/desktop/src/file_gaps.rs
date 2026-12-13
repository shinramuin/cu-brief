//! Optional file diagnostics for shared links and chat attachments. Keep the agenda snapshot bounded.
use crate::{preferences::Language, schedule::Moment};
use chrono::DateTime;
use rusqlite::Connection;
use std::collections::BTreeMap;

#[derive(Clone, Debug)]
pub struct MissingFile {
    pub title: String,
    pub parent_id: Option<i64>,
    pub id: i64,
    pub channel: String,
    pub http: Option<u16>,
    pub retry_after: Option<Moment>,
}

#[derive(Clone, Debug, Default)]
pub struct FileGaps {
    pub count: usize,
    pub examples: Vec<MissingFile>,
}

impl FileGaps {
    pub fn read(db: &Connection) -> rusqlite::Result<BTreeMap<&'static str, Self>> {
        let mut results = BTreeMap::new();
        let mut insert = |key, gaps: Self| {
            if gaps.count > 0 {
                results.insert(key, gaps);
            }
        };
        insert("handlog", Self::handbook(db)?);
        insert("time", Self::time(db)?);
        if !db.table_exists(None, "linked_file_retries")?
            || !db.query_row(
                "SELECT EXISTS(SELECT 1 FROM linked_file_retries)",
                [],
                |r| r.get::<_, bool>(0),
            )?
        {
            return Ok(results);
        }
        // Keep the small file-kind index first. A room must still be joined
        // before any saved file name, parent or retry date becomes visible.
        let mut query = db.prepare(
            "SELECT count(*) OVER (), r.title, p.id, f.code, f.retry_after, r.id, r.channel
             FROM records r CROSS JOIN linked_file_retries f
                ON f.source=r.source AND f.version=r.version
             LEFT JOIN records p ON p.source=r.source AND p.scope=r.scope AND p.key=r.parent
                AND p.url LIKE 'https://%'
             WHERE +r.source=? AND r.kind='linked attachment' AND r.coverage='unavailable'
               AND (r.source!='time' OR EXISTS (
                  SELECT 1 FROM channels c WHERE c.id=r.scope AND c.joined=1))
               AND f.code IN (403,404,410)
             ORDER BY f.retry_after,r.id LIMIT 3",
        )?;
        for key in ["lms", "mail", "time"] {
            let extra = Self::from_rows(query.query([key])?)?;
            if extra.count == 0 {
                continue;
            }
            let group = results.entry(key).or_default();
            group.count += extra.count;
            group.examples.extend(extra.examples);
            group
                .examples
                .sort_by_key(|file| (file.retry_after, file.id));
            group.examples.truncate(3);
        }
        Ok(results)
    }

    pub fn handbook(db: &Connection) -> rusqlite::Result<Self> {
        Self::load(
            db,
            "handlog_file_retries",
            "SELECT count(*) OVER (), r.title, a.id, f.code, f.retry_after, r.id, ''
             FROM records r
             LEFT JOIN handlog_file_retries f ON f.version=r.version
             LEFT JOIN records a ON a.source=r.source AND a.scope=r.scope
                AND a.key=r.parent AND a.kind='handbook article'
             WHERE r.source='handlog' AND r.kind='attachment' AND r.coverage='unavailable'
                AND r.coverage NOT IN ('text','directory')
             ORDER BY f.retry_after, r.id LIMIT 3",
        )
    }

    pub fn time(db: &Connection) -> rusqlite::Result<Self> {
        Self::load(
            db,
            "time_file_retries",
            "SELECT count(*) OVER (), r.title, p.id, f.code, f.retry_after, r.id, r.channel
             FROM time_file_retries f CROSS JOIN records r ON r.id=f.record_id
             JOIN channels c ON c.id=r.scope AND c.joined=1
             LEFT JOIN records p ON p.source='time' AND p.scope=r.scope
                AND p.key=r.parent AND p.kind IN ('message','reply')
             WHERE r.source='time' AND r.kind='attachment' AND r.coverage='unavailable'
                AND f.code IN (404,410)
             ORDER BY f.retry_after, r.id LIMIT 3",
        )
    }

    fn load(db: &Connection, table: &str, sql: &str) -> rusqlite::Result<Self> {
        // Existing archives gain retry metadata at their next writable open.
        if !db.table_exists(None, table)? {
            return Ok(Self::default());
        }
        let mut query = db.prepare(sql)?;
        let rows = query.query([])?;
        Self::from_rows(rows)
    }

    fn from_rows(mut rows: rusqlite::Rows<'_>) -> rusqlite::Result<Self> {
        let mut gaps = Self::default();
        while let Some(row) = rows.next()? {
            gaps.count = row.get(0)?;
            gaps.examples.push(MissingFile {
                title: row.get(1)?,
                parent_id: row.get(2)?,
                id: row.get(5)?,
                channel: row.get(6)?,
                http: row.get(3)?,
                retry_after: row
                    .get::<_, Option<i64>>(4)?
                    .and_then(|secs| DateTime::from_timestamp(secs, 0))
                    .map(|t| t.fixed_offset()),
            });
        }
        Ok(gaps)
    }

    pub fn label(&self, l: Language) -> String {
        let n = self.count;
        match l {
            Language::En if n == 1 => "1 file unavailable".into(),
            Language::En => format!("{n} files unavailable"),
            Language::Ru => {
                let (state, noun) = crate::preferences::ru_form(
                    n as u64,
                    [
                        ("Недоступен", "файл"),
                        ("Недоступны", "файла"),
                        ("Недоступно", "файлов"),
                    ],
                );
                format!("{state} {n} {noun}")
            }
        }
    }
}
