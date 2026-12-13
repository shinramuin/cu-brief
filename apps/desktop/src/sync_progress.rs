use crate::preferences::Language;
use crate::schedule::{DeadlineCheck, Pull};
use serde::{Deserialize, Serialize};
use std::fmt;
use std::time::Instant;

mod timing;
pub use timing::duration_label;

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum History {
    #[default]
    New,
    Full,
    Saved,
}

pub fn uses_cu_account(key: &str) -> bool {
    matches!(key, "lms" | "time" | "mail" | "yandex")
}

impl History {
    pub fn offer_sign_in(self, key: &str, access: Option<&str>) -> bool {
        self != Self::Saved && uses_cu_account(key) && matches!(access, Some("signin" | "missing"))
    }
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

impl Content {
    fn argument(self) -> &'static str {
        match self {
            Content::Text => "text",
            Content::Ocr => "ocr",
            Content::All => "all",
        }
    }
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
    pub fn for_source(self, target: Option<&'static str>) -> Vec<&'static str> {
        let mut args = self.arguments().to_vec();
        if let Some(key) = target {
            args.extend(["--source", key]);
        }
        args
    }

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
            self.content.argument(),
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
    #[serde(skip)]
    Stopped,
}

impl Phase {
    pub fn terminal(self) -> bool {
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
            Self::Busy => "Пропущен · шёл другой импорт",
            Self::Interrupted => "Загрузка прервалась",
            Self::Skipped => "Загрузка не началась",
            Self::Stopped => "Остановлено",
        }
    }
}

pub fn elapsed_label(seconds: u64) -> String {
    if seconds < 3600 {
        format!("{}:{:02}", seconds / 60, seconds % 60)
    } else {
        format!(
            "{}:{:02}:{:02}",
            seconds / 3600,
            seconds / 60 % 60,
            seconds % 60
        )
    }
}

#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Activity {
    Ocr,
    Speech,
    #[serde(other)]
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Unit {
    Chats,
    Tasks,
    Revisions,
    Courses,
    Articles,
    Links,
    Folders,
    Emails,
    Calendars,
    Files,
    #[serde(other)]
    Unknown,
}

/// Counts refer to checked items within a phase, never successful updates.
#[derive(Debug, Clone, Copy, Deserialize)]
pub struct Work {
    unit: Unit,
    processed: u64,
    total: u64,
}

/// The importer must explicitly opt in and confirm. An old reader, a delayed
/// click after completion, or an unexpected exit must never look like a stop.
pub const STOPPED: &str = "Обновление остановлено.";

#[derive(Debug, Default, PartialEq, Eq, Clone, Copy)]
pub enum Stop {
    #[default]
    Hidden,
    Available,
    Requested,
    Acknowledged,
    Stopped,
}

impl Stop {
    pub fn waiting(self) -> bool {
        matches!(self, Self::Requested | Self::Acknowledged)
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Control {
    Ready,
    Stopped,
}

#[derive(Debug, Clone, Copy, Deserialize)]
pub struct Preparation {
    completed: u64,
    total: u64,
    #[serde(default)]
    waiting: bool,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(untagged)]
pub enum ProgressEvent {
    Control {
        control: Control,
    },
    Preparing {
        preparing: Preparation,
    },
    Plan {
        sources: Vec<String>,
    },
    Source {
        source: String,
        stage: Phase,
        records: u64,
        activity: Option<Activity>,
        work: Option<Work>,
        #[serde(default)]
        sign_in_required: bool,
        #[serde(default)]
        during_history: bool,
    },
}

#[derive(Debug)]
pub struct SourceProgress {
    pub key: String,
    pub phase: Phase,
    pub records: u64,
    pub session_expired: bool,
    pub during_history: bool,
    activity: Option<Activity>,
    work: Option<Work>,
    started: Option<Instant>,
    finished: Option<Instant>,
}

impl SourceProgress {
    fn active(&self) -> bool {
        matches!(self.phase, Phase::Reading | Phase::Local | Phase::Files)
    }

    pub fn work_counts(&self) -> Option<(u64, u64)> {
        let w = self.work?;
        (self.active() && w.unit != Unit::Unknown && w.total > 0 && w.processed <= w.total)
            .then_some((w.processed, w.total))
    }

    pub fn work_label(&self, l: Language) -> Option<String> {
        let (done, total) = self.work_counts()?;
        let label = match self.work?.unit {
            Unit::Chats => l.t("Чаты", "Chats"),
            Unit::Tasks => l.t("Задания", "Assignments"),
            Unit::Revisions => l.t("Изменённые задания", "Changed assignments"),
            Unit::Courses => l.t("Курсы", "Courses"),
            Unit::Articles => l.t("Статьи", "Articles"),
            Unit::Links => l.t("Ссылки на файлы", "File links"),
            Unit::Folders => l.t("Папки", "Folders"),
            Unit::Emails => l.t("Письма в папке", "Emails in folder"),
            Unit::Calendars => l.t("Календари", "Calendars"),
            Unit::Files => l.t("Локальные файлы", "Local files"),
            Unit::Unknown => return None,
        };
        Some(format!("{label} {done} {} {total}", l.t("из", "of")))
    }

    pub fn activity_label(&self, l: Language) -> Option<&'static str> {
        if !self.active() {
            return None;
        }
        match self.activity? {
            Activity::Ocr => Some(l.t("Распознавание текста", "Recognizing text")),
            Activity::Speech => Some(l.t("Расшифровка речи", "Transcribing speech")),
            Activity::Unknown => None,
        }
    }
}

#[derive(Default, Debug, Clone, Copy, PartialEq, Eq)]
pub enum Scope {
    #[default]
    Import,
    Day,
    Deadlines,
    Scores,
    Assignment(i64),
}

pub struct SyncRun {
    pub stop: Stop,
    pub preparing: Option<Preparation>,
    pub stop_clicked: Option<Instant>,
    pub target: Option<&'static str>,
    pub scope: Scope,
    pub history: History,
    pub sources: Vec<SourceProgress>,
    pub result: Option<Result<(), String>>,
    pub started: Instant,
    pub finished: Option<Instant>,
    pub planned: bool,
    /// The first stable archive status after this command exited. A later
    /// import from another client supersedes the completed on-screen report.
    pub observed: Option<(Vec<Pull>, Option<DeadlineCheck>)>,
}

impl Default for SyncRun {
    fn default() -> Self {
        Self {
            stop: Stop::Hidden,
            preparing: None,
            stop_clicked: None,
            history: History::default(),
            target: None,
            scope: Scope::Import,
            sources: Vec::new(),
            result: None,
            started: Instant::now(),
            finished: None,
            planned: false,
            observed: None,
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
    pub stopped: usize,
}

impl SyncRun {
    pub fn day() -> Self {
        Self {
            scope: Scope::Day,
            ..Self::default()
        }
    }

    pub fn deadlines() -> Self {
        Self {
            target: Some("lms"),
            scope: Scope::Deadlines,
            ..Self::default()
        }
    }

    pub fn assignment(id: i64) -> Self {
        Self {
            target: Some("lms"),
            scope: Scope::Assignment(id),
            ..Self::default()
        }
    }

    pub fn scores() -> Self {
        Self {
            target: Some("lms"),
            scope: Scope::Scores,
            ..Self::default()
        }
    }

    pub fn limited_label(&self, l: Language) -> Option<&'static str> {
        match self.scope {
            Scope::Import => None,
            Scope::Day if self.get("lms").is_some_and(|s| s.phase.terminal()) => {
                Some(l.t("Проверяем календарь", "Checking calendar"))
            }
            Scope::Assignment(_) => Some(l.t("Обновляем задание", "Updating assignment")),
            Scope::Day | Scope::Deadlines => {
                Some(l.t("Проверяем дедлайны LMS", "Checking LMS deadlines"))
            }
            Scope::Scores => Some(l.t("Проверяем баллы LMS", "Checking LMS scores")),
        }
    }

    pub fn assignment_id(&self) -> Option<i64> {
        match self.scope {
            Scope::Assignment(id) => Some(id),
            _ => None,
        }
    }

    pub fn entry_to_reload(&self) -> Option<i64> {
        let id = self.assignment_id()?;
        (self.result.is_some() && matches!(self.get("lms")?.phase, Phase::Done | Phase::Partial))
            .then_some(id)
    }

    pub fn limited(&self) -> bool {
        self.scope != Scope::Import
    }

    // A day check imports the calendar normally, but leaves the LMS course
    // archive untouched. Only the latter needs a separate coverage warning.
    pub fn limited_for(&self, key: &str) -> bool {
        self.limited() && key == "lms"
    }

    pub fn arguments(&self, options: SyncOptions) -> Vec<String> {
        match self.scope {
            Scope::Import => options
                .for_source(self.target)
                .into_iter()
                .map(str::to_owned)
                .collect(),
            Scope::Day => vec!["check-day".into(), "--progress-json".into()],
            Scope::Deadlines => vec!["check-deadlines".into(), "--progress-json".into()],
            Scope::Scores => vec!["check-scores".into(), "--progress-json".into()],
            Scope::Assignment(id) => vec![
                "refresh-assignment".into(),
                id.to_string(),
                "--progress-json".into(),
                "--content".into(),
                options.content.argument().into(),
            ],
        }
    }

    pub fn superseded(&mut self, pulls: &[Pull], check: &Option<DeadlineCheck>) -> bool {
        if self.result.is_none() {
            return false;
        }
        let (previous, previous_check) = self
            .observed
            .get_or_insert_with(|| (pulls.to_vec(), check.clone()));
        previous.len() != pulls.len()
            || previous.iter().any(|p| !pulls.contains(p))
            || (self.scope != Scope::Import && previous_check != check)
    }

    pub fn recheck_access(&self) -> bool {
        !self.stopped()
            && !self.preparation_failed()
            && self.history != History::Saved
            && ((self.scope == Scope::Import && self.target.is_none())
                || self.sources.iter().any(|s| s.session_expired))
    }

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
                Phase::Stopped => c.stopped += 1,
                Phase::Failed | Phase::Interrupted => c.failed += 1,
                _ => {}
            }
        }
        c
    }
    pub fn summary(&self, l: Language) -> String {
        self.summary_with_access(l, |_| false)
    }

    pub fn source_summary(&self, item: &SourceProgress, l: Language, verified: bool) -> String {
        let key = item.key.as_str();
        let scope = match self.scope {
            Scope::Day if key == "lms" => Scope::Deadlines,
            other => other,
        };
        let name = match scope {
            Scope::Import | Scope::Day => l.source(key),
            Scope::Assignment(_) => l.t("Задание LMS", "LMS assignment"),
            Scope::Deadlines => l.t("Дедлайны LMS", "LMS deadlines"),
            Scope::Scores => l.t("Баллы LMS", "LMS scores"),
        };
        let state = match item.phase {
            Phase::Done | Phase::Partial if scope == Scope::Scores => {
                let count = item.records;
                let note = if item.phase == Phase::Partial {
                    l.t("частично", "partial update")
                } else {
                    l.t("обновлено", "updated")
                };
                return match l {
                    Language::En => format!(
                        "{name} · {note} · {count} {}",
                        if count == 1 { "course" } else { "courses" }
                    ),
                    Language::Ru => {
                        let noun = crate::preferences::ru_form(count, ["курс", "курса", "курсов"]);
                        format!("{name} · {note} · {count} {noun}")
                    }
                };
            }
            Phase::Done if scope == Scope::Deadlines => {
                let count = item.records;
                return match l {
                    Language::En => format!("{name} · {count} changed"),
                    Language::Ru => format!("{name} · изменений {count}"),
                };
            }
            Phase::Partial if scope == Scope::Deadlines => l.t(
                "Есть неподтверждённые задания",
                "Some assignments unconfirmed",
            ),
            Phase::Done if item.during_history => l.t(
                "Загружены только новые сообщения",
                "Updated recent messages only",
            ),
            Phase::Done => l.t("Обновлено", "Updated"),
            Phase::Busy => l.t(
                "Пропущено · шёл другой импорт",
                "Skipped · another import was active",
            ),
            Phase::Skipped => l.t("Пропущено", "Skipped"),
            Phase::Partial => l.t("Обновлено частично", "Partially updated"),
            Phase::Failed if item.session_expired && verified => {
                l.t("Повтори загрузку", "Retry refresh")
            }
            Phase::Failed if item.session_expired => l.t("Сеанс истёк", "Session expired"),
            Phase::Failed => l.t("Ошибка загрузки", "Import failed"),
            Phase::Interrupted => l.t("Прервано", "Interrupted"),
            Phase::Stopped => l.t("Остановлено", "Stopped"),
            _ => l.t("Обновляем…", "Refreshing…"),
        };
        format!("{name} · {state}")
    }

    pub fn summary_with_access(&self, l: Language, verified: impl Fn(&str) -> bool) -> String {
        if !self.planned && self.stopped() {
            return l
                .t("Остановлено до начала импорта", "Stopped before import")
                .into();
        }
        if self.preparation_failed() {
            return l
                .t(
                    "Не удалось подготовить локальный архив. Повтори обновление.",
                    "Could not prepare the local archive. Retry refresh.",
                )
                .into();
        }
        if let Some(label) = self.preparation_label(l) {
            return label;
        }
        if (self.scope == Scope::Day || self.target.is_some())
            && !self.sources.is_empty()
            && (!self.stopped() || self.counts().stopped > 0)
        {
            return self
                .sources
                .iter()
                .map(|s| self.source_summary(s, l, verified(&s.key)))
                .collect::<Vec<_>>()
                .join("\n");
        }
        let c = self.counts();
        let mut text = match l {
            Language::Ru => format!("Обновлено {} из {}", c.updated, self.sources.len()),
            Language::En => format!("Updated {} of {}", c.updated, self.sources.len()),
        };
        if self.stopped() && c.stopped == 0 {
            text.push_str(l.t(" · Остановлено", " · Stopped"));
        }
        for s in &self.sources {
            let note = match s.phase {
                Phase::Stopped => l.t("остановлен", "stopped"),
                Phase::Skipped if self.stopped() => continue,
                Phase::Done if s.during_history => {
                    l.t("только новые сообщения", "recent messages only")
                }
                Phase::Busy | Phase::Skipped => l.t("пропущен", "skipped"),
                Phase::Partial => l.t("частично", "partial"),
                Phase::Failed if s.session_expired && verified(&s.key) => {
                    l.t("нужно обновить", "needs refresh")
                }
                Phase::Failed if s.session_expired => l.t("сеанс истёк", "session expired"),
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
    pub fn preparation_counts(&self) -> Option<(u64, u64)> {
        let p = self.preparing?;
        self.result.is_none().then_some((p.completed, p.total))
    }

    pub fn waiting_for_archive(&self) -> bool {
        self.result.is_none() && self.preparing.is_some_and(|p| p.waiting)
    }

    pub fn preparation_label(&self, l: Language) -> Option<String> {
        let (done, total) = self.preparation_counts()?;
        if self.waiting_for_archive() {
            return Some(match l {
                Language::Ru => format!("Ждём доступа к архиву · {done} из {total}"),
                Language::En => format!("Waiting for archive access · {done} of {total}"),
            });
        }
        Some(match l {
            Language::Ru => format!("Индексы локального архива · {done} из {total}"),
            Language::En => format!("Local archive indexes · {done} of {total}"),
        })
    }

    pub fn preparation_failed(&self) -> bool {
        self.preparing.is_some_and(|p| p.completed < p.total)
            && self.result.as_ref().is_some_and(Result::is_err)
            && !self.stopped()
    }

    pub fn get(&self, key: &str) -> Option<&SourceProgress> {
        self.sources.iter().find(|s| s.key == key)
    }

    pub fn skipped_after_stop(&self, key: &str) -> bool {
        self.stopped() && self.get(key).is_some_and(|s| s.phase == Phase::Skipped)
    }

    /// Keep a previous warning or timestamp visible for an untouched source.
    pub fn report_for(&self, key: &str) -> Option<&SourceProgress> {
        if self.skipped_after_stop(key) {
            None
        } else {
            self.get(key)
        }
    }

    pub fn accepts_refresh(&self, at: Instant) -> bool {
        // A fast stop can put Refresh back under the pointer between clicks.
        // Suppress only the second activation, never delay a running job.
        self.result.is_some()
            && self.stop_clicked.is_none_or(|click| {
                at.saturating_duration_since(click) >= std::time::Duration::from_millis(650)
            })
    }

    pub fn completed(&self) -> usize {
        self.sources.iter().filter(|s| s.phase.terminal()).count()
    }

    pub fn request_stop(&mut self, send: impl FnOnce() -> bool) -> bool {
        if self.result.is_some() || self.stop != Stop::Available {
            return false;
        }
        self.stop_clicked = Some(Instant::now());
        let sent = send();
        self.stop = if sent { Stop::Requested } else { Stop::Hidden };
        sent
    }

    pub fn stopped(&self) -> bool {
        self.stop == Stop::Stopped
    }

    pub fn apply(&mut self, event: ProgressEvent) {
        self.apply_at(event, Instant::now());
    }

    fn apply_at(&mut self, event: ProgressEvent, at: Instant) {
        if self.result.is_some() {
            return;
        }
        match event {
            ProgressEvent::Control { control } => match (&self.stop, control) {
                (Stop::Hidden, Control::Ready) => self.stop = Stop::Available,
                (Stop::Requested, Control::Stopped) => self.stop = Stop::Acknowledged,
                _ => {}
            },
            ProgressEvent::Preparing { preparing: p } => {
                if !self.planned
                    && p.total > 0
                    && p.completed <= p.total
                    && self
                        .preparing
                        .is_none_or(|old| old.total == p.total && old.completed <= p.completed)
                {
                    self.preparing = Some(p);
                }
            }
            ProgressEvent::Plan { sources } => {
                if self.planned || (self.scope == Scope::Day && sources != ["lms", "yandex"]) {
                    return;
                }
                if let Some(target) = self.target {
                    if !(sources.len() == 1 && sources[0] == target
                        || self.history == History::Saved && sources.is_empty())
                    {
                        // Only the process exit may release the UI's busy state.
                        // Without a matching plan finish() reports an incomplete run.
                        return;
                    }
                }
                self.planned = true;
                self.preparing = None;
                let mut seen = std::collections::HashSet::new();
                self.sources = sources
                    .into_iter()
                    .filter(|key| seen.insert(key.clone()))
                    .map(|key| SourceProgress {
                        key,
                        phase: Phase::Queued,
                        records: 0,
                        session_expired: false,
                        during_history: false,
                        activity: None,
                        work: None,
                        started: None,
                        finished: None,
                    })
                    .collect();
            }
            ProgressEvent::Source {
                source,
                stage,
                records,
                activity,
                work,
                sign_in_required,
                during_history,
            } => {
                if let Some(item) = self.sources.iter_mut().find(|s| s.key == source) {
                    if !item.phase.terminal() {
                        item.phase = stage;
                        if item.active() {
                            item.started.get_or_insert(at);
                        } else if item.phase.terminal() {
                            item.finished = Some(at);
                        }
                        item.during_history |=
                            during_history && self.history == History::New && source == "time";
                        item.session_expired = sign_in_required
                            && stage == Phase::Failed
                            && self.history != History::Saved
                            && uses_cu_account(&source);
                        item.activity = activity;
                        item.work = work;
                        item.records = item.records.max(records);
                    }
                }
            }
        }
    }

    pub fn finish(&mut self, result: Result<(), String>) {
        self.finish_at(result, Instant::now());
    }

    fn finish_at(&mut self, result: Result<(), String>, at: Instant) {
        if self.result.is_some() {
            return;
        }
        self.finished = Some(at);
        let missing = self.sources.is_empty() || self.completed() < self.sources.len();
        let stopped =
            self.stop == Stop::Acknowledged && matches!(result.as_ref(), Err(s) if s == STOPPED);
        self.stop = if stopped { Stop::Stopped } else { Stop::Hidden };
        self.result = Some(if stopped {
            result
        } else if matches!(result.as_ref(), Err(s) if s == STOPPED) {
            Err("Обновление прервалось. Проверь доступ к источникам.".into())
        } else if self.planned && self.sources.is_empty() {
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
                item.finished = Some(at);
                item.phase = if stopped {
                    Phase::Stopped
                } else {
                    Phase::Interrupted
                };
            }
        }
    }
}
