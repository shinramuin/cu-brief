use crate::preferences::Language;
use serde::{Deserialize, Serialize};
use std::fmt;
use std::time::Instant;

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum History {
    #[default]
    New,
    Full,
    Saved,
}

impl fmt::Display for History {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        out.write_str(match self {
            Self::New => "Только новые",
            Self::Full => "Вся история",
            Self::Saved => "Отложенные файлы",
        })
    }
}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Content {
    #[default]
    Text,
    Ocr,
    All,
}

impl fmt::Display for Content {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        out.write_str(match self {
            Self::Text => "Текст и документы",
            Self::Ocr => "Текст и OCR",
            Self::All => "Всё, включая речь",
        })
    }
}

#[derive(Default, Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SyncOptions {
    pub history: History,
    pub content: Content,
}

impl SyncOptions {
    pub fn arguments(self) -> [&'static str; 5] {
        [
            "sync",
            "--progress-json",
            match self.history {
                History::New => "--new-only",
                History::Full => "--full",
                History::Saved => "--saved-files",
            },
            "--content",
            match self.content {
                Content::Text => "text",
                Content::Ocr => "ocr",
                Content::All => "all",
            },
        ]
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Phase {
    Queued,
    Reading,
    Local,
    Files,
    Done,
    Partial,
    Failed,
    Busy,
    Interrupted,
    Skipped,
}

impl Phase {
    fn terminal(self) -> bool {
        matches!(self, Self::Done | Self::Partial | Self::Failed | Self::Busy)
    }

    pub fn label(self) -> &'static str {
        match self {
            Self::Queued => "В очереди",
            Self::Reading => "Читаем источник",
            Self::Local => "Разбираем сохранённые файлы",
            Self::Files => "Проверяем ссылки на файлы",
            Self::Done => "Обновлён",
            Self::Partial => "Обновлён частично",
            Self::Failed => "Ошибка загрузки",
            Self::Busy => "Пропущен · занят другим импортом",
            Self::Interrupted => "Загрузка прервалась",
            Self::Skipped => "Загрузка не началась",
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(untagged)]
pub enum ProgressEvent {
    Plan {
        sources: Vec<String>,
    },
    Source {
        source: String,
        stage: Phase,
        records: u64,
    },
}

#[derive(Debug)]
pub struct SourceProgress {
    pub key: String,
    pub phase: Phase,
    pub records: u64,
}

pub struct SyncRun {
    pub history: History,
    pub sources: Vec<SourceProgress>,
    pub result: Option<Result<(), String>>,
    pub started: Instant,
    pub planned: bool,
}

impl Default for SyncRun {
    fn default() -> Self {
        Self {
            history: History::default(),
            sources: Vec::new(),
            result: None,
            started: Instant::now(),
            planned: false,
        }
    }
}

#[derive(Debug, Default)]
pub struct Counts {
    pub checked: usize,
    pub updated: usize,
    pub skipped: usize,
    pub partial: usize,
    pub failed: usize,
}

impl SyncRun {
    pub fn counts(&self) -> Counts {
        let mut c = Counts::default();
        for s in &self.sources {
            if s.phase.terminal() {
                c.checked += 1;
            }
            match s.phase {
                Phase::Done => c.updated += 1,
                Phase::Busy | Phase::Skipped => c.skipped += 1,
                Phase::Partial => c.partial += 1,
                Phase::Failed | Phase::Interrupted => c.failed += 1,
                _ => {}
            }
        }
        c
    }
    pub fn summary(&self, l: Language) -> String {
        let c = self.counts();
        let mut text = match l {
            Language::Ru => format!("Обновлено {} из {}", c.updated, self.sources.len()),
            Language::En => format!("Updated {} of {}", c.updated, self.sources.len()),
        };
        for s in &self.sources {
            let note = match s.phase {
                Phase::Busy | Phase::Skipped => l.t("пропущен", "skipped"),
                Phase::Partial => l.t("частично", "partial"),
                Phase::Failed => l.t("ошибка", "failed"),
                Phase::Interrupted => l.t("прерван", "interrupted"),
                _ => continue,
            };
            text.push_str(&format!(" · {} {}", l.source(&s.key), note));
        }
        text
    }
}
impl SyncRun {
    pub fn get(&self, key: &str) -> Option<&SourceProgress> {
        self.sources.iter().find(|s| s.key == key)
    }

    pub fn completed(&self) -> usize {
        self.sources.iter().filter(|s| s.phase.terminal()).count()
    }

    pub fn apply(&mut self, event: ProgressEvent) {
        if self.result.is_some() {
            return;
        }
        match event {
            ProgressEvent::Plan { sources } => {
                if self.planned {
                    return;
                }
                self.planned = true;
                let mut seen = std::collections::HashSet::new();
                self.sources = sources
                    .into_iter()
                    .filter(|key| seen.insert(key.clone()))
                    .map(|key| SourceProgress {
                        key,
                        phase: Phase::Queued,
                        records: 0,
                    })
                    .collect();
            }
            ProgressEvent::Source {
                source,
                stage,
                records,
            } => {
                if let Some(item) = self.sources.iter_mut().find(|s| s.key == source) {
                    if !item.phase.terminal() {
                        item.phase = stage;
                        item.records = item.records.max(records);
                    }
                }
            }
        }
    }

    pub fn finish(&mut self, result: Result<(), String>) {
        if self.result.is_some() {
            return;
        }
        let missing = self.sources.is_empty() || self.completed() < self.sources.len();
        self.result = Some(if self.planned && self.sources.is_empty() {
            if self.history == History::Saved {
                result
            } else {
                Err("Нет подключённых источников. Открой «Источники» и войди через ЦУ.".into())
            }
        } else if missing && result.is_ok() {
            Err("Загрузчик завершился без полного отчёта.".into())
        } else if result.is_ok() && self.counts().updated != self.sources.len() {
            Err("Не все источники обновлены.".into())
        } else {
            result
        });
        for item in &mut self.sources {
            if item.phase == Phase::Queued {
                item.phase = Phase::Skipped;
            } else if !item.phase.terminal() {
                item.phase = Phase::Interrupted;
            }
        }
    }
}
