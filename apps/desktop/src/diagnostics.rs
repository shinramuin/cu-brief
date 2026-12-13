//! Read-only diagnostics. The issue log can span several incremental imports.
//! Keep raw scope IDs, remote errors and URLs out of the desktop state.
use crate::{
    preferences::Language,
    schedule::{Freshness, Moment, Schedule},
    sync_progress::{History, Phase, SyncRun},
};
use rusqlite::Connection;
use std::collections::BTreeMap;

pub const SOURCES: [&str; 6] = ["handlog", "lms", "time", "mail", "yandex", "telegram"];

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum IssueKind {
    Expired,
    Keyring,
    Temporary,
    Article,
    DateRange,
    CalendarData,
    Thread,
    Incomplete,
    MissingFile,
    Restricted,
    Linked,
    Retained,
    File,
    Other,
}

impl IssueKind {
    fn classify(source: &str, file: bool, linked: bool, detail: &str) -> Self {
        match detail {
            "Session expired (HTTP 401). Sign in again"
            | "Yandex session expired. Sign in again"
            | "Yandex session expired (HTTP 401). Sign in again"
            | "Yandex session expired. Run cu-brief connect mail"
            | "Yandex session expired. Run cu-brief connect yandex" => Self::Expired,
            "Desktop keyring is locked" => Self::Keyring,
            "Could not upgrade attachment extraction; kept the previously indexed version." => {
                Self::Retained
            }
            "Time returned an incomplete thread" | "Unexpected Time thread" => Self::Thread,
            "Calendar returned an incomplete collection"
            | "Calendar returned invalid event data"
            | "CalDAV resource contained no calendar data"
            | "CalDAV returned no readable calendar collections"
            | "Unexpected CalDAV response"
                if source == "yandex" =>
            {
                Self::CalendarData
            }
            "Mail did not return its folder list"
            | "Mail did not return a message list"
            | "Unexpected Mail folder or message identifier"
            | "Unexpected Mail page details"
            | "Unexpected Mail pagination flag"
            | "Unexpected Mail folder count"
            | "Unexpected Mail subfolder list" => Self::Incomplete,
            "Unrecognized Handlog article format"
            | "Article body missing from mirror response"
            | "Handlog returned a different article" => Self::Article,
            _ if source == "handlog" && detail.starts_with("The mirror lists ") => Self::Article,
            _ if source == "yandex"
                && detail.starts_with("Shared Calendar date-range view covers ") =>
            {
                Self::DateRange
            }
            _ if linked || detail.ends_with(" linked handbook files could not be saved.") => {
                Self::Linked
            }
            _ if file && (detail.contains("HTTP 404") || detail.contains("HTTP 410")) => {
                Self::MissingFile
            }
            _ if detail.contains("HTTP 403") || detail.contains("HTTP 401") => Self::Restricted,
            "ReadTimeout" | "Timeout" | "ConnectTimeout" | "ConnectionError" | "ProxyError"
            | "RetryError" => Self::Temporary,
            _ if detail.contains("HTTP 429") || detail.contains("HTTP 5") => Self::Temporary,
            _ if detail.contains("before the")
                || detail.contains("before its reported")
                || detail.starts_with("Fewer individual messages")
                || detail.contains("cursor repeated")
                || detail.contains("response limit") =>
            {
                Self::Incomplete
            }
            _ if file => Self::File,
            _ => Self::Other,
        }
    }

    pub fn label(self, l: Language) -> &'static str {
        match self {
            Self::Expired => l.t("Во время загрузки истёк сеанс. Проверь доступ.", "A session expired during import. Check access."),
            Self::Keyring => l.t("Разблокируй системное хранилище паролей.", "Unlock the system keyring."),
            Self::Temporary => l.t("Источник не ответил или ограничил запросы. Повтори позже.", "The source was unavailable or rate-limited. Try later."),
            Self::Article => l.t("Не удалось прочитать содержимое статей.", "Some article contents could not be read."),
            Self::DateRange => l.t("Общий календарь охватывает по 365 дней в обе стороны. Полная история доступна через CalDAV.", "The shared calendar covers 365 days either side of the import date. Use CalDAV for the full collection."),
            Self::CalendarData => l.t("Календарь вернул неполные данные. Часть событий может быть устаревшей. Повтори обновление.", "Calendar returned incomplete data. Some events may be out of date. Try refreshing again."),
            Self::Thread => l.t("Time вернул неполную ветку обсуждения.", "Time returned an incomplete discussion."),
            Self::Incomplete => l.t("Источник вернул неполный список записей.", "The source returned an incomplete list."),
            Self::MissingFile => l.t("Источник больше не отдаёт вложение (404 или 410).", "The source could not find an attachment (404 or 410)."),
            Self::Restricted => l.t("Источник ограничил доступ к отдельным данным.", "The source restricted access to some items."),
            Self::Linked => l.t("Не удалось сохранить файлы по ссылкам.", "Some linked files could not be saved."),
            Self::Retained => l.t("Повторное извлечение текста не удалось. Сохранена предыдущая версия.", "Text extraction failed. The earlier version was kept."),
            Self::File => l.t("Не удалось загрузить вложение.", "An attachment could not be downloaded."),
            Self::Other => l.t("Не удалось полностью обработать часть данных.", "Some data could not be processed."),
        }
    }
}

#[derive(Clone, Debug, Default)]
pub struct KnownIssues {
    pub groups: BTreeMap<IssueKind, usize>,
}

impl KnownIssues {
    pub fn reports(&self) -> usize {
        self.groups.values().sum()
    }

    pub fn read(db: &Connection) -> rusqlite::Result<BTreeMap<String, Self>> {
        let mut results = BTreeMap::new();
        if !db.table_exists(None, "issues")? {
            return Ok(results);
        }
        // Same visibility boundary as Archive.status. An older archive without
        // membership information cannot safely expose Time diagnostics.
        let visibility = if db.table_exists(None, "channels")? {
            "(i.source!='time' OR NOT EXISTS(SELECT 1 FROM channels c
                WHERE c.id=substr(i.scope,1,instr(i.scope || '/','/')-1) AND c.joined=0))"
        } else {
            "i.source!='time'"
        };
        let mut query = db.prepare(&format!(
            "SELECT i.source, instr(coalesce(i.scope,''),'/file/')>0,
               coalesce(i.scope,'')='linked files', substr(coalesce(i.detail,''),1,256)
             FROM issues i WHERE {visibility}"
        ))?;
        let mut rows = query.query([])?;
        while let Some(row) = rows.next()? {
            let source: String = row.get(0)?;
            if !SOURCES.contains(&source.as_str()) {
                continue;
            }
            let kind =
                IssueKind::classify(&source, row.get(1)?, row.get(2)?, &row.get::<_, String>(3)?);
            let entry = results.entry(source).or_insert_with(Self::default);
            *entry.groups.entry(kind).or_default() += 1;
        }
        Ok(results)
    }
}

impl Schedule {
    /// A snapshot contains one *latest* result per source. It is not a batch
    /// report, so never derive an "updated X of Y" total from these rows.
    pub fn status_notice(&self, at: Moment, l: Language) -> Option<String> {
        self.notices(at, l, |_| false)
    }

    /// A one-source import can't fix warnings for other sources. Processing
    /// local files leaves all remote import results untouched.
    pub fn additional_notice(&self, at: Moment, l: Language, run: &SyncRun) -> Option<String> {
        self.notices(at, l, |key| {
            !run.limited_for(key)
                && run.history != History::Saved
                && run.report_for(key).is_some_and(|item| {
                    item.phase != Phase::Done
                        || item.during_history
                        || self.freshness(key, at) == Freshness::Fresh
                })
        })
    }

    fn notices(&self, at: Moment, l: Language, covered: impl Fn(&str) -> bool) -> Option<String> {
        let mut groups = [Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new()];
        for key in SOURCES {
            if covered(key) {
                continue;
            }
            let Some(p) = self.pulls.iter().find(|p| p.source == key) else {
                continue;
            };
            let group = match p.result.as_str() {
                "failed" => 0,
                "partial" => 1,
                "ok" if self.freshness(key, at) == Freshness::Fresh => continue,
                "ok" => 3,
                "stopped" => 4,
                _ => 2,
            };
            groups[group].push(l.source(key));
        }
        let total: usize = groups.iter().map(Vec::len).sum();
        if total == 0 {
            return None;
        }
        if total > 2 {
            return Some(format!(
                "{} · {total}",
                l.t("Источники с замечаниями", "Sources to check")
            ));
        }
        let labels = [
            l.t("Ошибка", "Failed"),
            l.t("Частично", "Partial"),
            l.t("Нет отчёта о завершении", "No final report"),
            l.t("Данные устарели", "Out of date"),
            l.t("Остановлено", "Stopped"),
        ];
        let parts: Vec<_> = labels
            .into_iter()
            .zip(groups)
            .filter(|(_, group)| !group.is_empty())
            .map(|(label, group)| format!("{label} · {}", group.join(", ")))
            .collect();
        Some(parts.join("  /  "))
    }
}
