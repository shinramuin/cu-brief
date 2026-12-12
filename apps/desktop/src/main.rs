#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

#[cfg(target_os = "linux")]
mod accessibility;
mod bridge;
mod design;
mod draft_review;
mod entry;
mod personalize;
mod refresh;
use cu_brief_desktop::preferences::{Start, Zone};
use personalize::{Edit, Editor, SystemStyle, Watch};
use refresh::RefreshState;
mod keyboard;
mod views;

use chrono::Utc;
use cu_brief_desktop::preferences::{Language, Preferences};
use cu_brief_desktop::schedule::{self, Item, Schedule};
use cu_brief_desktop::sync_progress::{Content, History, ProgressEvent, SyncOptions, SyncRun};
use iced::{event, window, Event, Font, Size, Subscription, Task};
use serde_json::Value;
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Page {
    Day,
    Assessments,
    Sources,
    Settings,
}

#[derive(Debug, Clone)]
enum Message {
    Edit(Edit),
    SystemStyle(SystemStyle),
    #[cfg(target_os = "linux")]
    Access(accessibility::Event),
    Navigate(Page),
    SourceDetails,
    ListDrafts,
    ListedDrafts(Result<Value, String>),
    ReviewDraft(String),
    ReviewedDraft(Result<Value, String>),
    Scrolled(f32),
    Tick,
    Loaded(Result<Schedule, String>),
    Check,
    Checked(Result<Value, String>),
    ApplySnapshot(Schedule, Option<String>),
    Connect,
    Sync,
    SetHistory(History),
    SetContent(Content),
    SyncUpdate(ProgressEvent),
    SyncFinished(Result<(), String>),
    Connected(Result<String, String>),
    Select(Item),
    CloseItem,
    LoadEntry(i64),
    ToggleLessonMaterials,
    ToggleLessonNotes(i64),
    ToggleFileOptions(i64),
    ToggleRecordDetails,
    EntryLoaded(i64, Result<entry::Detail, String>),
    ReadText(i64, usize),
    TextLoaded(i64, i64, usize, Result<entry::TextPage, String>),
    BackToEntry,
    OpenOriginal(i64, bool),
    MoreDeadlines,
    TogglePast,
    ToggleOverdue,
    ToggleHistoryMenu,
    ToggleContentMenu,
    Language(Language),
    Tab(bool),
    Reveal(Option<f32>),
    Meetings(Result<(i64, Vec<String>), String>),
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
            Self::ReadText(id, offset) => format!("text-{id}-{offset}"),
            Self::OpenOriginal(id, folder) => format!("original-{id}-{folder}"),
            Self::ToggleLessonNotes(id) => format!("lesson-notes-{id}"),
            Self::ToggleFileOptions(id) => format!("file-options-{id}"),
            Self::Select(i) => format!("record-{}", i.id),
            Self::OpenSource(id) => format!("source-{id}"),
            Self::OpenMeeting(i) => format!("meeting-{i}"),
            Self::Navigate(p) => format!("nav-{p:?}"),
            Self::SetHistory(h) => format!("history-{h:?}"),
            Self::SetContent(c) => format!("content-{c:?}"),
            Self::Language(l) => format!("lang-{l:?}"),
            _ => format!("{:?}", std::mem::discriminant(self)),
        }
    }
}

struct App {
    saved: Preferences,
    editor: Editor,
    system_style: SystemStyle,
    _watch: Watch,
    unreadable: bool,
    nav_open: bool,
    show_all: bool,
    animation: Option<std::time::Instant>,
    #[cfg(target_os = "linux")]
    access: accessibility::Access,
    loaded: bool,
    overdue: bool,
    menu: Option<bool>,
    meetings: Vec<String>,
    return_scroll: f32,
    scroll: f32,
    page: Page,
    data: Schedule,
    archive_error: Option<String>,
    reading: RefreshState,
    checks: Value,
    checking: RefreshState,
    checked_at: String,
    connecting: bool,
    sync: Option<SyncRun>,
    notice: String,
    drafts: Option<Value>,
    draft_busy: bool,
    draft_status: String,
    selected: Option<Item>,
    entry: Option<Result<entry::Detail, String>>,
    show_lessons: bool,
    lesson_notes: std::collections::BTreeSet<i64>,
    file_options: Option<i64>,
    record_details: bool,
    reader: Option<entry::Reader>,
    more: bool,
    show_past: bool,
}

fn background<T: Send + 'static>(
    work: impl FnOnce() -> Result<T, String> + Send + 'static,
    done: impl Fn(Result<T, String>) -> Message + Send + 'static,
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
fn snapshot(zone: Zone) -> Result<Schedule, String> {
    let db = schedule::open()?;
    let read = db.unchecked_transaction().map_err(|e| e.to_string())?;
    schedule::load_in_zone(&read, now(), zone).map_err(|e| e.to_string())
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
            nav_open: false,
            show_all: false,
            animation: None,
            #[cfg(target_os = "linux")]
            access,
            loaded: false,
            overdue: false,
            menu: None,
            meetings: Vec::new(),
            scroll: 0.,
            return_scroll: 0.,
            page: match prefs.dashboard.start {
                Start::Day => Page::Day,
                Start::Assessments => Page::Assessments,
                Start::Sources => Page::Sources,
            },
            data: Schedule::default(),
            archive_error: None,
            reading: RefreshState::default(),
            checks: Value::Null,
            checking: RefreshState::default(),
            checked_at: String::new(),
            connecting: false,
            sync: None,
            notice,
            drafts: None,
            draft_busy: false,
            draft_status: String::new(),
            selected: None,
            entry: None,
            show_lessons: false,
            lesson_notes: Default::default(),
            file_options: None,
            record_details: false,
            reader: None,
            more: false,
            show_past: prefs.dashboard.past,
        };
        let task = Task::batch([app.reload(), app.check(), watch_task]);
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
        background(move || snapshot(zone), Message::Loaded)
    }
    fn apply_snapshot(&mut self, data: Schedule, key: Option<String>) -> Task<Message> {
        let pending = self.reading.finish();
        if data.display_zone != self.saved.dates.zone {
            return self.reload();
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
            focus
        }
    }
    fn syncing(&self) -> bool {
        self.sync.as_ref().is_some_and(|run| run.result.is_none())
    }
    fn check(&mut self) -> Task<Message> {
        if !self.checking.request() {
            return Task::none();
        }
        background(|| bridge::json(&["check-connections"]), Message::Checked)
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
    fn update_inner(&mut self, msg: Message) -> Task<Message> {
        match msg {
            #[cfg(target_os = "linux")]
            Message::Access(_) => unreachable!(),
            Message::Edit(e) => return self.edit(e),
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
            Message::Navigate(page) => {
                self.page = page;
                self.nav_open = false;
                self.start_animation();
                self.menu = None;
                self.selected = None;
                self.entry = None;
                self.reader = None;
                return Self::scroll_to(0.);
            }
            Message::Tick => {
                // A slow read should not turn timer ticks into a continuous read loop.
                if !self.reading.active() {
                    return self.reload();
                }
            }
            Message::Loaded(result) => match result {
                Ok(data) if self.loaded && matches!(self.page, Page::Day | Page::Assessments) => {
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
            Message::Check => return self.check(),
            Message::Checked(result) => {
                if self.checking.finish() {
                    return self.check();
                }
                self.checked_at = now().to_rfc3339();
                match result {
                    Ok(data) => self.checks = data,
                    Err(e) => {
                        self.checks = Value::Null;
                        self.notice = e;
                    }
                }
            }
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
            Message::Sync => {
                if self.syncing() || self.connecting {
                    return Task::none();
                }
                self.menu = None;
                self.sync = Some(SyncRun {
                    history: self.saved.sync.history,
                    ..SyncRun::default()
                });
                self.notice.clear();
                let (send, receive) = iced::futures::channel::mpsc::unbounded();
                let options = self.saved.sync;
                std::thread::spawn(move || {
                    let result = bridge::sync(options, |event| {
                        let _ = send.unbounded_send(Message::SyncUpdate(event));
                    });
                    let _ = send.unbounded_send(Message::SyncFinished(result));
                });
                return Task::stream(receive);
            }
            Message::SyncUpdate(event) => {
                if let Some(run) = &mut self.sync {
                    run.apply(event);
                }
            }
            Message::SyncFinished(result) => {
                if let Some(run) = &mut self.sync {
                    run.finish(result);
                    if run.history == History::Saved {
                        return self.reload();
                    }
                }
                return Task::batch([self.reload(), self.check()]);
            }
            Message::Connect => {
                if self.connecting || self.syncing() {
                    return Task::none();
                }
                self.connecting = true;
                self.notice.clear();
                return background(
                    || {
                        bridge::invoke(&["connect", "account"])?;
                        Ok("Подключение проверено.".into())
                    },
                    Message::Connected,
                );
            }
            Message::Connected(result) => {
                self.connecting = false;
                self.notice = result.unwrap_or_else(|e| e);
                return Task::batch([self.reload(), self.check()]);
            }
            Message::Select(item) => {
                let id = item.id;
                self.return_scroll = self.scroll;
                self.meetings.clear();
                let event = item.source == "yandex";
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
                return Task::batch([
                    Self::scroll_to(0.),
                    keyboard::focus(Message::CloseItem.focus_key()),
                    links,
                    self.update(Message::LoadEntry(id)),
                ]);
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
            Message::LoadEntry(id) => {
                self.lesson_notes.clear();
                self.file_options = None;
                self.record_details = false;
                self.entry = None;
                return background(
                    move || entry::load(id),
                    move |r| Message::EntryLoaded(id, r),
                );
            }
            Message::EntryLoaded(id, result) => {
                if self.selected.as_ref().is_some_and(|s| s.id == id) {
                    self.show_lessons = result
                        .as_ref()
                        .is_ok_and(|d| d.files.is_empty() && d.description.is_empty());
                    self.entry = Some(result);
                }
            }
            Message::ReadText(id, offset) => {
                if let Some(selected) = &self.selected {
                    let owner = selected.id;
                    let return_scroll = self
                        .reader
                        .as_ref()
                        .map_or(self.scroll, |r| r.return_scroll);
                    self.reader = Some(entry::Reader {
                        id,
                        offset,
                        result: None,
                        return_scroll,
                    });
                    return Task::batch([
                        Self::scroll_to(0.),
                        keyboard::focus(Message::BackToEntry.focus_key()),
                        background(
                            move || entry::read(id, offset),
                            move |r| Message::TextLoaded(owner, id, offset, r),
                        ),
                    ]);
                }
            }
            Message::TextLoaded(owner, id, offset, result) => {
                if self.selected.as_ref().is_some_and(|s| s.id == owner) {
                    if let Some(reader) = self
                        .reader
                        .as_mut()
                        .filter(|r| r.id == id && r.offset == offset)
                    {
                        reader.result = Some(result);
                    }
                }
            }
            Message::BackToEntry => {
                if let Some(reader) = self.reader.take() {
                    return Task::batch([
                        Self::scroll_to(reader.return_scroll),
                        keyboard::focus(Message::ReadText(reader.id, 0).focus_key()),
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
                        let url: String = db
                            .query_row("SELECT url FROM records WHERE id=?", [id], |r| r.get(0))
                            .map_err(|e| e.to_string())?;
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
            Message::CloseItem => {
                self.entry = None;
                self.reader = None;
                if let Some(item) = self.selected.take() {
                    return Task::batch([
                        Self::scroll_to(self.return_scroll),
                        keyboard::focus(Message::Select(item).focus_key()),
                    ]);
                }
            }
            Message::Meetings(Ok((id, urls)))
                if self.selected.as_ref().is_some_and(|i| i.id == id) =>
            {
                self.meetings = urls
            }
            Message::Meetings(_) => {}
            Message::OpenMeeting(index) => {
                if let Some(url) = self.meetings.get(index).cloned() {
                    return background(move || open_url(&url), Message::Opened);
                }
            }
            Message::Scrolled(y) => self.scroll = y,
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
            Message::Reveal(Some(y)) => return Self::scroll_to(y),
            Message::Reveal(None) => {}
            Message::Escape => {
                if let Some(h) = self.menu.take() {
                    return keyboard::focus(
                        if h {
                            Message::ToggleHistoryMenu
                        } else {
                            Message::ToggleContentMenu
                        }
                        .focus_key(),
                    );
                }
                if self.reader.is_some() {
                    return self.update(Message::BackToEntry);
                }
                if self.selected.is_some() {
                    return self.update(Message::CloseItem);
                }
            }
            Message::MoreDeadlines => self.more = !self.more,
            Message::TogglePast => self.show_past = !self.show_past,
        }
        Task::none()
    }
    fn subscription(&self) -> Subscription<Message> {
        Subscription::batch([
            iced::time::every(Duration::from_secs(self.saved.reread_secs.into()))
                .map(|_| Message::Tick),
            if self.animation.is_some() {
                iced::time::every(personalize::FRAME).map(|_| Message::Edit(Edit::Frame))
            } else {
                Subscription::none()
            },
            event::listen_with(|event, status, _| match event {
                Event::Keyboard(iced::keyboard::Event::KeyPressed {
                    key: iced::keyboard::Key::Character(c),
                    modifiers,
                    ..
                }) if modifiers.command()
                    && modifiers.shift()
                    && matches!(c.as_str(), "0" | ")") =>
                {
                    Some(Message::Edit(Edit::Recover))
                }
                Event::Keyboard(iced::keyboard::Event::KeyPressed {
                    key: iced::keyboard::Key::Named(iced::keyboard::key::Named::F9),
                    ..
                }) => Some(Message::Edit(Edit::Recover)),
                Event::Keyboard(iced::keyboard::Event::KeyPressed {
                    key: iced::keyboard::Key::Named(iced::keyboard::key::Named::Tab),
                    modifiers,
                    ..
                }) => Some(Message::Tab(modifiers.shift())),
                Event::Keyboard(iced::keyboard::Event::KeyPressed {
                    key: iced::keyboard::Key::Named(iced::keyboard::key::Named::Escape),
                    ..
                }) if status == event::Status::Ignored => Some(Message::Escape),
                #[cfg(target_os = "linux")]
                Event::Window(window::Event::Opened { position, size }) => Some(Message::Access(
                    accessibility::Event::Geometry(position, Some(size)),
                )),
                #[cfg(target_os = "linux")]
                Event::Window(window::Event::Resized(size)) => Some(Message::Access(
                    accessibility::Event::Geometry(None, Some(size)),
                )),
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
        match snapshot(Zone::Moscow){
            Ok(data)=>println!("Upcoming deadlines: {}; calendar today: {}; tomorrow: {}; assessment events: {}; source histories: {}",data.deadlines.len(),data.today.len(),data.tomorrow.len(),data.assessments.len(),data.pulls.len()),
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
