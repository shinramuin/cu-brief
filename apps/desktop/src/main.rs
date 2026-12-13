#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

#[cfg(target_os = "linux")]
mod accessibility;
mod archive_ui;
mod bridge;
mod design;
mod discussion;
mod draft_review;
mod entry;
mod navigation;
mod origin_ui;
mod personalize;
mod reader_ui;
mod refresh;
mod score_ui;
mod source_jobs;
use cu_brief_desktop::preferences::{Start, Zone};
use personalize::{Edit, Editor, SystemStyle, Watch};
use refresh::RefreshState;
mod keyboard;
mod views;

use chrono::Utc;
use cu_brief_desktop::assessments::{Action as PlanAction, Planner};
use cu_brief_desktop::calendar::{self, Action as CalendarAction};
use cu_brief_desktop::preferences::{Language, Preferences};
use cu_brief_desktop::schedule::{self, Schedule};
use cu_brief_desktop::sign_in;
use cu_brief_desktop::snapshots::{LoadError, Reader as SnapshotReader, Snapshot};
use cu_brief_desktop::sync_progress::{Content, History, ProgressEvent, SyncOptions, SyncRun};
use iced::{event, window, Event, Font, Size, Subscription, Task};
use serde_json::Value;
use std::{
    sync::{Arc, Mutex},
    time::Duration,
};

use navigation::Page;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
enum SourceInfo {
    Files,
    Reports,
}

#[derive(Debug, Clone)]
enum Message {
    Edit(Edit),
    SystemStyle(SystemStyle),
    #[cfg(target_os = "linux")]
    Access(accessibility::Event),
    Navigate(Page),
    FocusArchive,
    Archive(archive_ui::Action),
    Discussion(discussion::Action),
    Plan(PlanAction),
    Calendar(CalendarAction),
    Scores(score_ui::Action),
    SourceDetails,
    ListDrafts,
    ListedDrafts(Result<Value, String>),
    ReviewDraft(String),
    ReviewedDraft(Result<Value, String>),
    Scrolled(f32),
    Tick,
    AgendaTick,
    UpdateElapsed,
    Loaded(Result<Snapshot, LoadError>),
    Check,
    Checked(Result<Value, String>),
    ApplySnapshot(Snapshot, Option<String>),
    Connect(&'static str),
    Connecting(sign_in::Event),
    Sync(Option<&'static str>),
    StopSync(std::time::Instant),
    CheckDay,
    CheckDeadlines,
    RefreshAssignment(i64),
    ToggleSourceInfo(&'static str, SourceInfo),
    SetHistory(History),
    SetContent(Content),
    SyncUpdate(ProgressEvent),
    SyncFinished(Result<(), String>),
    Connected(Result<(), String>),
    Select(i64),
    CloseItem,
    OpenOrigin,
    OriginLoaded(u64, Option<Arc<cu_brief_desktop::search::Hit>>),
    BrowseSection(i64),
    LoadEntry(i64),
    ToggleEarlierFiles,
    ToggleLessonMaterials,
    ToggleLessonNotes(i64),
    ToggleFileOptions(i64),
    ToggleRecordDetails,
    ToggleMailText,
    EntryLoaded(i64, u64, Result<Arc<entry::Detail>, String>),
    ReadText(i64, usize),
    ReadMatch,
    CopyRecord(i64),
    Reader(reader_ui::Action),
    BackToEntry,
    OpenOriginal(i64, bool),
    MoreDeadlines,
    TogglePast,
    ToggleOverdue,
    ToggleHistoryMenu,
    ToggleContentMenu,
    Language(Language),
    Tab(bool),
    Resized(iced::Size),
    Reveal(Option<f32>),
    Meetings(Result<(i64, Vec<String>), String>),
    MeetingChanged(i64, Vec<String>),
    OpenMeeting(usize),
    Escape,
    OpenSource(i64),
    Opened(Result<(), String>),
}

impl Message {
    fn focus_key(&self) -> String {
        match self {
            Self::Edit(Edit::Hex(k, _)) => format!("color-{k:?}"),
            Self::Edit(e) => format!("setting-{e:?}"),
            Self::ReviewDraft(id) => format!("review-{id}"),
            Self::Reader(action) => action.key(),
            Self::ReadText(id, offset) => format!("text-{id}-{offset}"),
            Self::CopyRecord(id) => format!("copy-record-{id}"),
            Self::OpenOriginal(id, folder) => format!("original-{id}-{folder}"),
            Self::ToggleLessonNotes(id) => format!("lesson-notes-{id}"),
            Self::ToggleFileOptions(id) => format!("file-options-{id}"),
            Self::Sync(Some(key)) | Self::Connect(key) => format!("source-action-{key}"),
            Self::ToggleSourceInfo(key, info) => format!("source-{info:?}-{key}"),
            Self::RefreshAssignment(id) => format!("refresh-assignment-{id}"),
            Self::Select(id) => format!("record-{id}"),
            Self::BrowseSection(id) => format!("browse-section-{id}"),
            Self::OpenSource(id) => format!("source-{id}"),
            Self::OpenMeeting(i) => format!("meeting-{i}"),
            Self::Archive(action) => action.key(),
            Self::Discussion(action) => action.key(),
            Self::Plan(action) => format!("assessment-{action:?}"),
            Self::Calendar(action) => format!("calendar-{action:?}"),
            Self::Scores(action) => action.key(),
            Self::Navigate(p) => format!("nav-{p:?}"),
            Self::SetHistory(h) => format!("history-{h:?}"),
            Self::SetContent(c) => format!("content-{c:?}"),
            Self::Language(l) => format!("lang-{l:?}"),
            _ => format!("{:?}", std::mem::discriminant(self)),
        }
    }
}

#[cfg(test)]
mod message_tests {
    #[test]
    fn controls_do_not_store_a_whole_schedule_or_entry_inline() {
        // Every Iced button stores a message, as do the keyboard and accessibility layers.
        // Keep large reader results behind a pointer even for simple navigation messages.
        let bytes = std::mem::size_of::<super::Message>();
        println!("UI message size: {bytes} bytes");
        assert!(bytes <= 160, "UI message grew to {bytes} bytes");
    }
}

struct App {
    saved: Preferences,
    editor: Editor,
    system_style: SystemStyle,
    _watch: Watch,
    unreadable: bool,
    menu_return: Option<f32>,
    show_all: bool,
    plan: Planner,
    calendar: calendar::Browse,
    scores: score_ui::Screen,
    animation: Option<std::time::Instant>,
    #[cfg(target_os = "linux")]
    access: accessibility::Access,
    loaded: bool,
    overdue: bool,
    menu: Option<bool>,
    meetings: Vec<String>,
    return_scroll: f32,
    scroll: std::cell::Cell<f32>,
    page: Page,
    data: Arc<Schedule>,
    snapshots: Arc<Mutex<SnapshotReader>>,
    agenda_delay: Duration,
    archive_error: Option<LoadError>,
    reading: RefreshState,
    connections: source_jobs::AccessChecks,
    login: sign_in::Progress,
    sync: Option<SyncRun>,
    import_input: bridge::ImportInput,
    open_source_info: std::collections::HashSet<(&'static str, SourceInfo)>,
    notice: String,
    drafts: Option<Value>,
    draft_busy: bool,
    draft_status: String,
    search: cu_brief_desktop::search::SearchState,
    search_dirty: bool,
    selected: Option<entry::Selection>,
    origin: origin_ui::Navigation,
    entry: Option<Result<Arc<entry::Detail>, String>>,
    entry_request: u64,
    discussion: discussion::State,
    show_earlier_files: bool,
    show_lessons: bool,
    show_mail_text: bool,
    lesson_notes: std::collections::BTreeSet<i64>,
    file_options: Option<i64>,
    record_details: bool,
    reader: Option<reader_ui::Reader>,
    reader_request: u64,
    more: bool,
    show_past: bool,
}

fn background<T: Send + 'static>(
    work: impl FnOnce() -> Result<T, String> + Send + 'static,
    done: impl Fn(Result<T, String>) -> Message + Send + 'static,
) -> Task<Message> {
    background_result(work, done)
}

fn background_result<T: Send + 'static, E: From<&'static str> + Send + 'static>(
    work: impl FnOnce() -> Result<T, E> + Send + 'static,
    done: impl Fn(Result<T, E>) -> Message + Send + 'static,
) -> Task<Message> {
    let (sender, receiver) = iced::futures::channel::oneshot::channel();
    std::thread::spawn(move || {
        let _ = sender.send(work());
    });
    Task::perform(
        async move {
            receiver
                .await
                .unwrap_or_else(|_| Err("Фоновая операция прервалась.".into()))
        },
        done,
    )
}

fn now() -> schedule::Moment {
    Utc::now().with_timezone(&schedule::zone())
}
fn snapshot(reader: &mut SnapshotReader, zone: Zone) -> Result<Snapshot, LoadError> {
    let path = schedule::archive_path().ok_or("Не указан каталог архива.")?;
    reader.read(&path, now(), zone)
}

fn open_url(url: &str) -> Result<(), String> {
    if !url.starts_with("https://") || url.chars().any(char::is_control) {
        return Err("У этой записи нет ссылки на сайт.".into());
    }
    #[cfg(target_os = "windows")]
    let mut cmd = {
        let mut c = std::process::Command::new("rundll32.exe");
        c.arg("url.dll,FileProtocolHandler");
        c
    };
    #[cfg(target_os = "macos")]
    let mut cmd = std::process::Command::new("open");
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut cmd = std::process::Command::new("xdg-open");
    cmd.arg(url)
        .status()
        .map_err(|e| e.to_string())?
        .success()
        .then_some(())
        .ok_or("Не удалось открыть ссылку.".into())
}

impl App {
    fn new() -> (Self, Task<Message>) {
        let prefs = Preferences::path()
            .map(|path| Preferences::read(&path))
            .transpose();
        let notice = if prefs.is_err() {
            "Не удалось прочитать настройки.".to_string()
        } else {
            String::new()
        };
        let unreadable = prefs.is_err();
        let prefs = prefs.ok().flatten().unwrap_or_default();
        #[cfg(target_os = "linux")]
        let (access, listener) = accessibility::Access::new();
        let (system_style, _watch, watch_task) = SystemStyle::listen();
        let mut app = Self {
            saved: prefs.clone(),
            editor: Editor::new(&prefs),
            system_style,
            _watch,
            unreadable,
            menu_return: None,
            show_all: false,
            plan: Planner::default(),
            calendar: calendar::Browse::default(),
            scores: score_ui::Screen::default(),
            animation: None,
            #[cfg(target_os = "linux")]
            access,
            loaded: false,
            overdue: false,
            menu: None,
            meetings: Vec::new(),
            scroll: std::cell::Cell::new(0.),
            return_scroll: 0.,
            page: match prefs.dashboard.start {
                Start::Day => Page::Day,
                Start::Assessments => Page::Assessments,
                Start::Archive => Page::Archive,
                Start::Sources => Page::Sources,
            },
            data: Arc::default(),
            snapshots: Default::default(),
            agenda_delay: Duration::from_secs(60),
            archive_error: None,
            reading: RefreshState::default(),
            connections: Default::default(),
            login: Default::default(),
            sync: None,
            import_input: Default::default(),
            open_source_info: Default::default(),
            notice,
            drafts: None,
            draft_busy: false,
            draft_status: String::new(),
            search: Default::default(),
            search_dirty: false,
            selected: None,
            origin: Default::default(),
            entry: None,
            entry_request: 0,
            discussion: Default::default(),
            show_earlier_files: false,
            show_lessons: false,
            show_mail_text: false,
            lesson_notes: Default::default(),
            file_options: None,
            record_details: false,
            reader: None,
            reader_request: 0,
            more: false,
            show_past: prefs.dashboard.past,
        };
        let archive = if app.page == Page::Archive {
            app.enter_archive()
        } else {
            Task::none()
        };
        let task = Task::batch([app.reload(), app.check(), watch_task, archive]);
        #[cfg(target_os = "linux")]
        let task = Task::batch([task, listener]);
        (app, task)
    }
    fn scroll_to(y: f32) -> Task<Message> {
        iced::widget::scrollable::scroll_to(
            iced::widget::scrollable::Id::new("main"),
            iced::widget::scrollable::AbsoluteOffset { x: 0., y },
        )
    }
    fn reload(&mut self) -> Task<Message> {
        if !self.reading.request() {
            return Task::none();
        }
        let zone = self.saved.dates.zone;
        let reader = self.snapshots.clone();
        background_result(
            move || {
                let mut reader = reader.lock().unwrap_or_else(|e| e.into_inner());
                snapshot(&mut reader, zone)
            },
            Message::Loaded,
        )
    }
    fn apply_snapshot(&mut self, snapshot: Snapshot, key: Option<String>) -> Task<Message> {
        let pending = self.reading.finish();
        let data = snapshot.data;
        if snapshot.archive_changed && self.scores.open {
            self.scores.dirty = true;
        }
        if self.page == Page::Archive
            && (self.loaded || self.archive_error.is_some())
            && (snapshot.archive_changed || self.search.expired(now()))
        {
            self.search_dirty = true;
        }
        if data.display_zone != self.saved.dates.zone {
            return self.reload();
        }
        if let Some(today) = data.day {
            self.plan.advance(today);
            self.calendar.advance(today);
        }
        // A request made before the command finished can still have an
        // in-progress snapshot. Only compare stable post-command results.
        if !pending
            && self
                .sync
                .as_mut()
                .is_some_and(|run| run.superseded(&data.pulls, &data.deadline_check))
        {
            self.sync = None;
        }
        self.loaded = true;
        self.data = data;
        self.archive_error = None;
        let focus = key
            .filter(|_| matches!(self.page, Page::Day | Page::Assessments))
            .map_or_else(Task::none, keyboard::focus);
        if pending {
            Task::batch([focus, self.reload()])
        } else {
            Task::batch([
                focus,
                self.update_display_clock(),
                self.refresh_results(),
                self.refresh_scores(),
            ])
        }
    }
    fn showing_agenda(&self) -> bool {
        self.loaded
            && self.selected.is_none()
            && matches!(self.page, Page::Day | Page::Assessments)
            && self.archive_error.is_none()
    }

    fn update_display_clock(&mut self) -> Task<Message> {
        if self.showing_agenda() && !self.reading.active() {
            let at = now();
            if self.data.date_groups_changed(at) {
                // Midnight, an expired deadline or the end of an assessment
                // changes the groups. Only re-read local SQLite, never sync.
                return self.reload();
            }
            let day = (self.page == Page::Day).then_some((&self.saved.dashboard, self.show_all));
            self.agenda_delay = self.data.delay_for(at, day);
        }
        Task::none()
    }
    fn needs_setup(&self) -> bool {
        cu_brief_desktop::setup::needs_setup(self.loaded, self.archive_error.as_ref(), &self.data)
    }
    fn update(&mut self, msg: Message) -> Task<Message> {
        #[cfg(target_os = "linux")]
        if let Message::Access(e) = msg {
            use accessibility::Event::*;
            return match e {
                Listening(active) => {
                    self.access.active = active;
                    if active {
                        accessibility::snapshot()
                    } else {
                        Task::none()
                    }
                }
                Request(r) => self.access.request(r),
                Geometry(p, s) => {
                    self.access.geometry(p, s);
                    if self.access.active {
                        accessibility::snapshot()
                    } else {
                        Task::none()
                    }
                }
                WindowFocused(f) => {
                    self.access.adapter.update_window_focus_state(f);
                    Task::none()
                }
                Snapshot(m) => {
                    accessibility::publish(self, m);
                    Task::none()
                }
            };
        }
        let task = self.update_inner(msg);
        #[cfg(target_os = "linux")]
        if self.access.active {
            return Task::batch([task, accessibility::snapshot()]);
        }
        task
    }
    fn open_item(&mut self, item: entry::Selection) -> Task<Message> {
        self.origin = Default::default();
        self.return_scroll = self.scroll.get();
        self.show_item(item)
    }
    fn show_item(&mut self, item: entry::Selection) -> Task<Message> {
        let id = item.id;
        self.meetings.clear();
        let event = item.meeting;
        self.selected = Some(item);
        self.reader = None;
        let links = if event {
            background(
                move || schedule::destinations(id).map(|urls| (id, urls)),
                Message::Meetings,
            )
        } else {
            Task::none()
        };
        Task::batch([
            Self::scroll_to(0.),
            keyboard::focus(Message::CloseItem.focus_key()),
            links,
            self.update(Message::LoadEntry(id)),
        ])
    }
    fn read_entry(&mut self, id: i64) -> Task<Message> {
        self.entry_request = self.entry_request.wrapping_add(1);
        let request = self.entry_request;
        let anchor = self.selected.as_ref().and_then(|s| s.anchor.clone());
        background(
            move || entry::load(id, anchor).map(Arc::new),
            move |r| Message::EntryLoaded(id, request, r),
        )
    }
    fn update_inner(&mut self, msg: Message) -> Task<Message> {
        match msg {
            #[cfg(target_os = "linux")]
            Message::Access(_) => unreachable!(),
            Message::Edit(e) => return self.edit(e),
            Message::Discussion(action) => return self.discussion_action(action),
            Message::SystemStyle(s) => self.system_style = s,
            Message::ListDrafts if !self.draft_busy => {
                self.draft_busy = true;
                return background(|| bridge::json(&["drafts"]), Message::ListedDrafts);
            }
            Message::ListedDrafts(result) => {
                self.draft_busy = false;
                match result {
                    Ok(rows) => self.drafts = Some(rows),
                    Err(e) => self.notice = e,
                }
            }
            Message::ReviewDraft(id) if !self.draft_busy => {
                self.draft_busy = true;
                return background(
                    move || bridge::json(&["review-draft", &id]),
                    Message::ReviewedDraft,
                );
            }
            Message::ReviewedDraft(result) => {
                self.draft_busy = false;
                match result {
                    Ok(r) => self.draft_status = r["status"].as_str().unwrap_or("").to_string(),
                    Err(e) => self.notice = e,
                }
                return self.update(Message::ListDrafts);
            }
            Message::ListDrafts | Message::ReviewDraft(_) => {}
            Message::SourceDetails => return self.update(Message::Navigate(Page::Sources)),
            Message::Archive(action) => return self.archive_action(action),
            Message::Scores(action) => return self.score_action(action),
            Message::Calendar(action) => {
                if self.page != Page::Day
                    || self.selected.is_some()
                    || (!self.show_all && !self.saved.dashboard.calendar)
                {
                    return Task::none();
                }
                let Some(today) = self.data.day else {
                    return Task::none();
                };
                self.calendar.apply(action, today);
                let focus = match action {
                    CalendarAction::Month(day) if self.calendar.open => {
                        CalendarAction::Day(day.max(today))
                    }
                    CalendarAction::Previous
                        if self.calendar.selected.is_some_and(|d| d > today) =>
                    {
                        action
                    }
                    CalendarAction::Next
                        if self
                            .calendar
                            .selected
                            .is_some_and(|d| d < calendar::last_date(today)) =>
                    {
                        action
                    }
                    _ => CalendarAction::Toggle,
                };
                return keyboard::focus(Message::Calendar(focus).focus_key())
                    .chain(keyboard::reveal());
            }
            Message::Plan(action) => {
                if self.page != Page::Assessments || self.selected.is_some() {
                    return Task::none();
                }
                self.plan.apply(action);
                let focus = match action {
                    PlanAction::Day(_) if self.plan.picker => {
                        self.plan.picker = false;
                        PlanAction::TogglePicker
                    }
                    PlanAction::Month(_) => PlanAction::ClearDate,
                    PlanAction::ClearDate => PlanAction::Scope(self.plan.scope),
                    _ => action,
                };
                return keyboard::focus(Message::Plan(focus).focus_key());
            }
            Message::Navigate(page) => return self.navigate(page),
            Message::FocusArchive => return self.focus_archive(),
            Message::UpdateElapsed => {}
            Message::AgendaTick => return self.update_display_clock(),
            Message::Tick => {
                // A slow read should not turn timer ticks into a continuous read loop.
                if !self.reading.active() {
                    return self.reload();
                }
            }
            Message::Loaded(result) => match result {
                Ok(data) if self.showing_agenda() && !Arc::ptr_eq(&data.data, &self.data) => {
                    return keyboard::current_focus()
                        .map(move |key| Message::ApplySnapshot(data.clone(), key));
                }
                Ok(data) => return self.apply_snapshot(data, None),
                Err(e) => {
                    self.archive_error = Some(e);
                    if self.reading.finish() {
                        return self.reload();
                    }
                }
            },
            Message::ApplySnapshot(data, key) => return self.apply_snapshot(data, key),
            Message::Check => {
                if self.login.running() {
                    return Task::none();
                }
                self.login.clear();
                return self.check();
            }
            Message::Checked(result) => return self.checked(result),
            Message::SetHistory(history) => {
                if !self.syncing() {
                    let options = SyncOptions {
                        history,
                        ..self.saved.sync
                    };
                    self.menu = None;
                    self.save_import_options(options);
                    return keyboard::focus(Message::ToggleHistoryMenu.focus_key());
                }
            }
            Message::SetContent(content) => {
                if !self.syncing() {
                    let options = SyncOptions {
                        content,
                        ..self.saved.sync
                    };
                    self.menu = None;
                    self.save_import_options(options);
                    return keyboard::focus(Message::ToggleContentMenu.focus_key());
                }
            }
            Message::ToggleSourceInfo(key, info) => {
                if !self.open_source_info.remove(&(key, info)) {
                    self.open_source_info.insert((key, info));
                }
                return keyboard::focus(Message::ToggleSourceInfo(key, info).focus_key());
            }
            Message::Sync(target) => {
                return self.start_import(SyncRun {
                    history: self.saved.sync.history,
                    target,
                    ..SyncRun::default()
                })
            }
            Message::CheckDay => return self.start_import(SyncRun::day()),
            Message::CheckDeadlines => return self.start_import(SyncRun::deadlines()),
            Message::RefreshAssignment(id) => {
                if self
                    .selected
                    .as_ref()
                    .is_some_and(|s| s.assignment && s.id == id)
                {
                    return self.start_import(SyncRun::assignment(id));
                }
            }
            Message::StopSync(started) => self.stop_import(started),
            Message::SyncUpdate(event) => self.import_progress(event),
            Message::SyncFinished(result) => return self.finish_import(result),
            Message::Connect(key) => return self.connect(key),
            Message::Connecting(event) => self.login.apply(event),
            Message::Connected(result) => return self.connected(result),
            Message::Select(id) => {
                if let Some(item) = self.data.item(id) {
                    return self.open_item(item.clone().into());
                }
            }
            Message::BrowseSection(id) => return self.browse_section(id),
            Message::ToggleEarlierFiles => {
                self.show_earlier_files = !self.show_earlier_files;
                return keyboard::focus(Message::ToggleEarlierFiles.focus_key());
            }
            Message::ToggleLessonMaterials => self.show_lessons = !self.show_lessons,
            Message::ToggleLessonNotes(id) => {
                if !self.lesson_notes.remove(&id) {
                    self.lesson_notes.insert(id);
                }
            }
            Message::ToggleFileOptions(id) => {
                self.file_options = (self.file_options != Some(id)).then_some(id);
            }
            Message::ToggleRecordDetails => self.record_details = !self.record_details,
            Message::ToggleMailText => self.show_mail_text = !self.show_mail_text,
            Message::LoadEntry(id) => {
                self.origin.reset_request();
                self.show_mail_text = false;
                self.discussion.reset(None);
                self.show_earlier_files = false;
                self.lesson_notes.clear();
                self.file_options = None;
                self.record_details = false;
                self.entry = None;
                return self.read_entry(id);
            }
            Message::EntryLoaded(id, request, result) => {
                if self.entry_request != request {
                    return Task::none();
                }
                if let Some(selected) = self.selected.as_mut().filter(|s| s.id == id) {
                    if selected.assignment {
                        if let Some(header) = result
                            .as_ref()
                            .ok()
                            .and_then(|d| d.assignment_header.as_ref())
                        {
                            selected.original_title.clone_from(&header.title);
                            if !header.channel.is_empty() {
                                selected.context = header
                                    .channel
                                    .trim_start_matches(['🔴', '🔵', '⚫', '️', ' '])
                                    .to_owned();
                            }
                            selected.interval = header.interval(self.saved.dates.zone);
                        }
                    }
                    self.discussion.reset(
                        result
                            .as_ref()
                            .ok()
                            .and_then(|d| d.discussion.clone())
                            .filter(|p| p.record_id == id),
                    );
                    self.discussion
                        .offer_nearby(id, result.as_ref().ok().and_then(|d| d.nearby_anchor));
                    if self.entry.is_none() {
                        self.show_lessons = result
                            .as_ref()
                            .is_ok_and(|d| d.files.is_empty() && d.description.is_empty());
                    }
                    self.entry = Some(result);
                }
            }
            Message::ReadMatch => return self.read_match(),
            Message::ReadText(id, offset) => return self.reader_page(id, offset),
            Message::CopyRecord(id) => {
                let selected = self.selected.as_ref().map(|item| item.id);
                let reader = self.reader.as_ref().map(|reader| reader.id);
                if let Some(text) = entry::reference(id, selected, reader) {
                    return iced::clipboard::write(text);
                }
            }
            Message::Reader(action) => return self.reader_action(action),
            Message::BackToEntry => {
                if let Some(reader) = self.reader.take() {
                    return Task::batch([
                        Self::scroll_to(reader.return_scroll),
                        keyboard::focus(reader.return_focus),
                    ]);
                }
            }
            Message::OpenOriginal(id, folder) => {
                return background(move || entry::open_original(id, folder), Message::Opened);
            }
            Message::OpenSource(id) => {
                return background(
                    move || {
                        let db = schedule::open()?;
                        let sql = format!(
                            "SELECT url FROM records r WHERE r.id=? AND {}",
                            cu_brief_desktop::search::VISIBLE_RECORD
                        );
                        let url: String = db
                            .query_row(&sql, [id], |r| r.get(0))
                            .map_err(|_| "У этой записи нет ссылки на сайт.".to_string())?;
                        open_url(&url)
                    },
                    Message::Opened,
                )
            }
            Message::Opened(result) => {
                if let Err(e) = result {
                    self.notice = e
                }
            }
            Message::OpenOrigin => return self.open_origin(),
            Message::OriginLoaded(request, hit) => return self.origin_loaded(request, hit),
            Message::CloseItem => {
                self.discussion.reset(None);
                self.entry = None;
                self.reader = None;
                self.origin.reset_request();
                if self.origin.from_file() {
                    return self.back_to_file();
                }
                if let Some(item) = self.selected.take() {
                    return Task::batch([
                        Self::scroll_to(self.return_scroll),
                        keyboard::focus(item.return_focus),
                        self.update_display_clock(),
                        self.refresh_results(),
                        self.refresh_scores(),
                    ]);
                }
            }
            Message::Meetings(Ok((id, urls)))
                if self.selected.as_ref().is_some_and(|i| i.id == id) =>
            {
                self.meetings = urls
            }
            Message::Meetings(_) => {}
            Message::MeetingChanged(id, urls) => {
                if let Some(item) = self.selected.as_mut().filter(|item| item.id == id) {
                    item.meeting_changed = true;
                    self.meetings = urls;
                    return self.read_entry(id);
                }
            }
            Message::OpenMeeting(index) => {
                if let (Some(id), Some(url)) = (
                    self.selected
                        .as_ref()
                        .filter(|item| item.meeting)
                        .map(|item| item.id),
                    self.meetings.get(index).cloned(),
                ) {
                    // A second client can reschedule a meeting while this
                    // detail stays open. Never follow a stale or replaced URL.
                    return background(
                        move || {
                            let links = schedule::destinations(id)
                                .map_err(|_| "Не удалось открыть ссылку.".to_string())?;
                            if !links.contains(&url) {
                                return Ok(Some(links));
                            }
                            open_url(&url).map(|_| None)
                        },
                        move |result| match result {
                            Ok(Some(links)) => Message::MeetingChanged(id, links),
                            other => Message::Opened(other.map(|_| ())),
                        },
                    );
                }
            }
            Message::Scrolled(y) => self.scroll.set(y),
            Message::ToggleOverdue => self.overdue = !self.overdue,
            Message::ToggleHistoryMenu => {
                self.menu = if self.menu == Some(true) {
                    None
                } else {
                    Some(true)
                }
            }
            Message::ToggleContentMenu => {
                self.menu = if self.menu == Some(false) {
                    None
                } else {
                    Some(false)
                }
            }
            Message::Language(l) => {
                self.editor.draft.language = l;
                self.editor.report.clear();
            }
            Message::Tab(reverse) => {
                let step = if reverse {
                    iced::widget::focus_previous()
                } else {
                    iced::widget::focus_next()
                };
                return step.chain(keyboard::reveal());
            }
            Message::Resized(_size) => {
                #[cfg(target_os = "linux")]
                self.access.geometry(None, Some(_size));
                // A result may gain several lines when the list stacks.
                // Reveal the focused control after Iced has reflowed the page.
                if self.page == Page::Archive
                    && self.selected.is_none()
                    && self.menu_return.is_none()
                {
                    return keyboard::reveal();
                }
            }
            Message::Reveal(Some(y)) => return Self::scroll_to(y),
            Message::Reveal(None) => {}
            Message::Escape => return self.escape(),
            Message::MoreDeadlines => self.more = !self.more,
            Message::TogglePast => self.show_past = !self.show_past,
        }
        Task::none()
    }
    fn subscription(&self) -> Subscription<Message> {
        Subscription::batch([
            self.archive_subscription(),
            if self.showing_agenda() && !self.reading.active() {
                iced::time::every(self.agenda_delay)
                    .with("agenda")
                    .map(|_| Message::AgendaTick)
            } else {
                Subscription::none()
            },
            iced::time::every(Duration::from_secs(self.saved.reread_secs.into()))
                .map(|_| Message::Tick),
            if self.syncing()
                && (matches!(self.page, Page::Day | Page::Sources)
                    || self.page == Page::Assessments && self.scores.open
                    || self.selected.as_ref().is_some_and(|s| s.assignment))
            {
                iced::time::every(Duration::from_secs(1)).map(|_| Message::UpdateElapsed)
            } else {
                Subscription::none()
            },
            if self.animation.is_some() {
                iced::time::every(personalize::FRAME).map(|_| Message::Edit(Edit::Frame))
            } else {
                Subscription::none()
            },
            event::listen_with(|event, _, _| match event {
                Event::Keyboard(iced::keyboard::Event::KeyPressed { key, modifiers, .. }) => {
                    navigation::key_press(key, modifiers)
                }
                #[cfg(target_os = "linux")]
                Event::Window(window::Event::Opened { position, size }) => Some(Message::Access(
                    accessibility::Event::Geometry(position, Some(size)),
                )),
                Event::Window(window::Event::Resized(size)) => Some(Message::Resized(size)),
                #[cfg(target_os = "linux")]
                Event::Window(window::Event::Moved(p)) => Some(Message::Access(
                    accessibility::Event::Geometry(Some(p), None),
                )),
                #[cfg(target_os = "linux")]
                Event::Window(window::Event::Focused) => {
                    Some(Message::Access(accessibility::Event::WindowFocused(true)))
                }
                #[cfg(target_os = "linux")]
                Event::Window(window::Event::Unfocused) => {
                    Some(Message::Access(accessibility::Event::WindowFocused(false)))
                }
                _ => None,
            }),
        ])
    }
}

fn main() -> iced::Result {
    if std::env::args().nth(1).as_deref() == Some("--confirm-draft") {
        return draft_review::run();
    }
    if std::env::args().any(|arg| arg == "--check") {
        match snapshot(&mut SnapshotReader::default(), Zone::Moscow){
            Ok(Snapshot { data, .. })=>println!("Upcoming deadlines: {}; calendar today: {}; tomorrow: {}; assessment events: {}; source histories: {}",data.deadlines.len(),data.today.len(),data.tomorrow.len(),data.assessments.len(),data.pulls.len()),
            Err(e)=>{eprintln!("{e}");std::process::exit(1);}
        }
        return Ok(());
    }
    let window = window::Settings {
        size: Size::new(1140., 800.),
        min_size: Some(Size::new(320., 380.)),
        #[cfg(target_os = "linux")]
        platform_specific: window::settings::PlatformSpecific {
            application_id: "ru.cu_brief.Desktop".into(),
            ..Default::default()
        },
        ..Default::default()
    };
    iced::application(
        |app: &App| format!("CU Brief · {}", views::page_name(app.page, app.language())),
        App::update,
        views::view,
    )
    .window(window)
    .font(include_bytes!("../assets/Inter-Regular.ttf").as_slice())
    .font(include_bytes!("../assets/Inter-SemiBold.ttf").as_slice())
    .font(include_bytes!("../assets/Inter-Bold.ttf").as_slice())
    .font(include_bytes!("../assets/Lucide.ttf").as_slice())
    .default_font(Font::with_name("Inter"))
    .font(include_bytes!("../assets/LiberationSerif-Regular.ttf").as_slice())
    .font(include_bytes!("../assets/LiberationSerif-Bold.ttf").as_slice())
    .scale_factor(|app| f64::from(app.active_preferences().device.scale) / 100.)
    .theme(|app| app.ui().theme())
    .subscription(App::subscription)
    .run_with(App::new)
}
