use crate::{App, Message, Page};
use cu_brief_desktop::preferences::*;
use iced::{futures::channel::mpsc, Task};
use std::{
    io::{BufRead, BufReader, Write},
    process::{Child, Command, Stdio},
    time::{Duration, Instant},
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Section {
    Appearance,
    Text,
    Day,
    Dates,
    Data,
    Transfer,
}
impl Section {
    pub const ALL: [Self; 6] = [
        Self::Appearance,
        Self::Text,
        Self::Day,
        Self::Dates,
        Self::Data,
        Self::Transfer,
    ];
    pub fn title(self, l: Language) -> &'static str {
        match self {
            Self::Appearance => l.t("Внешний вид", "Appearance"),
            Self::Text => l.t("Текст и масштаб", "Text and scale"),
            Self::Day => l.t("Мой день", "My day"),
            Self::Dates => l.t("Дата и время", "Date and time"),
            Self::Data => l.t("Данные и обновление", "Data and refresh"),
            Self::Transfer => l.t("Перенос и сброс настроек", "Transfer and reset"),
        }
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Metric {
    Scale,
    Text,
    Leading,
}
impl Metric {
    pub fn range(self) -> (u16, u16) {
        match self {
            Self::Scale => (80, 200),
            Self::Text => (90, 150),
            Self::Leading => (110, 180),
        }
    }
    pub fn get(self, d: Device) -> u16 {
        match self {
            Self::Scale => d.scale,
            Self::Text => d.text,
            Self::Leading => d.leading,
        }
    }
    fn set(self, d: &mut Device, n: u16) {
        let (min, max) = self.range();
        let n = (n.clamp(min, max) / 5) * 5;
        match self {
            Self::Scale => d.scale = n,
            Self::Text => d.text = n,
            Self::Leading => d.leading = n,
        }
    }
}
#[derive(Debug, Clone)]
pub enum Edit {
    Section(Section),
    Mode(Mode),
    Palette(Palette),
    Contrast,
    Advanced,
    Picker,
    SectionMenu,
    Preview,
    Hex(Ink, String),
    ClearInk(Ink),
    Font(Typeface),
    Metric(Metric, u16),
    Step(Metric, i16),
    Density(Density),
    Motion(Motion),
    Start(Start),
    Order,
    Deadlines,
    Calendar,
    Past,
    Horizon(Horizon),
    Concise,
    Metadata,
    Course(u64),
    CourseColor(u64, Option<String>),
    Zone(Zone),
    Clock(bool),
    Interval(u16),
    IncludeDevice,
    Import,
    Export,
    Imported(Result<Option<Vec<u8>>, String>),
    Exported(Result<bool, String>),
    ResetSection,
    ResetAll,
    ConfirmAll,
    CancelAll,
    Recover,
    Cancel,
    Save,
    DashboardSettings,
    ShowAll,
    Menu,
    Frame,
}
#[derive(Debug)]
pub struct Editor {
    pub draft: Preferences,
    pub section: Section,
    pub advanced: bool,
    pub picker: bool,
    pub section_menu: bool,
    pub preview: bool,
    pub device_transfer: bool,
    pub confirm_all: bool,
    pub replacement: bool,
    pub transfer_busy: bool,
    pub report: String,
    pub error: bool,
}
impl Editor {
    pub fn new(p: &Preferences) -> Self {
        Self {
            draft: p.clone(),
            section: Section::Appearance,
            advanced: false,
            picker: false,
            section_menu: false,
            preview: false,
            device_transfer: false,
            confirm_all: false,
            replacement: false,
            transfer_busy: false,
            report: String::new(),
            error: false,
        }
    }
    fn report(&mut self, text: impl Into<String>, error: bool) {
        self.report = text.into();
        self.error = error;
    }
}
#[derive(Debug, Copy, Clone, Default)]
pub struct SystemStyle {
    pub dark: bool,
    pub reduce: bool,
}
pub struct Watch(Option<Child>);
impl Drop for Watch {
    fn drop(&mut self) {
        if let Some(mut c) = self.0.take() {
            let _ = c.kill();
            let _ = c.wait();
        }
    }
}
impl SystemStyle {
    pub fn listen() -> (Self, Watch, Task<Message>) {
        let domain = "org.gnome.desktop.interface";
        let get = |key: &str| {
            Command::new("gsettings")
                .args(["get", domain, key])
                .output()
                .ok()
                .filter(|v| v.status.success())
                .map(|v| String::from_utf8_lossy(&v.stdout).trim().to_owned())
        };
        let mut system = Self {
            dark: get("color-scheme").map_or(true, |v| v.contains("dark")),
            reduce: get("enable-animations").is_some_and(|v| v == "false"),
        };
        let initial = system;
        let Ok(mut child) = Command::new("gsettings")
            .args(["monitor", domain])
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
        else {
            return (initial, Watch(None), Task::none());
        };
        let stdout = child.stdout.take().unwrap();
        let (send, recv) = mpsc::unbounded();
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                let Some((key, value)) = line.split_once(':') else {
                    continue;
                };
                match key {
                    "color-scheme" => system.dark = value.contains("dark"),
                    "enable-animations" => system.reduce = value.trim() == "false",
                    _ => continue,
                }
                if send.unbounded_send(Message::SystemStyle(system)).is_err() {
                    break;
                }
            }
        });
        (initial, Watch(Some(child)), Task::stream(recv))
    }
}
impl App {
    pub fn active_preferences(&self) -> &Preferences {
        if self.page == Page::Settings {
            &self.editor.draft
        } else {
            &self.saved
        }
    }
    pub fn language(&self) -> Language {
        self.active_preferences().language
    }
    pub fn ui(&self) -> crate::design::Ui {
        crate::design::Ui::new(self.active_preferences(), self.system_style.dark)
    }
    pub fn reduced(&self) -> bool {
        match self.active_preferences().device.motion {
            Motion::System => self.system_style.reduce,
            Motion::Full => false,
            Motion::Reduce => true,
        }
    }
    pub fn navigation_progress(&self) -> f32 {
        if self.reduced() {
            return 1.;
        }
        self.animation
            .map_or(1., |t| (t.elapsed().as_secs_f32() / 0.16).min(1.))
    }
    pub fn start_animation(&mut self) {
        self.animation = (!self.reduced()).then(Instant::now);
    }
    fn commit(&mut self, p: Preferences, replace: bool) -> Result<(), String> {
        let path = Preferences::path().ok_or("Archive directory unavailable")?;
        if self.unreadable && !replace {
            return Err(self
                .language()
                .t(
                    "Исходный файл настроек защищён. Для замены подтвердите полный сброс.",
                    "The original preferences file is protected. Confirm Reset all to replace it.",
                )
                .into());
        }
        // An older running app must also leave a newly written future schema intact.
        if !replace {
            Preferences::read(&path).map_err(|e| e.to_string())?;
        }
        p.save(&path).map_err(|e| e.to_string())?;
        self.saved = p;
        self.lang = self.saved.language;
        self.sync_options = self.saved.sync;
        self.unreadable = false;
        Ok(())
    }
    pub fn save_import_options(&mut self, options: cu_brief_desktop::sync_progress::SyncOptions) {
        let mut p = self.saved.clone();
        p.sync = options;
        if let Err(e) = self.commit(p, false) {
            self.notice = e;
        } else {
            self.editor.draft.sync = options;
        }
    }
    pub fn edit(&mut self, e: Edit) -> Task<Message> {
        use Edit::*;
        let l = self.language();
        let dark = self.editor.draft.appearance.is_dark(self.system_style.dark);
        let p = &mut self.editor.draft;
        match e {
            Frame => {
                if self.navigation_progress() >= 1. {
                    self.animation = None;
                }
                return Task::none();
            }
            Menu => {
                self.nav_open = !self.nav_open;
                return Self::scroll_to(0.);
            }
            DashboardSettings => {
                self.editor.section = crate::personalize::Section::Day;
                return self.update_inner(Message::Navigate(Page::Settings));
            }
            ShowAll => {
                self.show_all = !self.show_all;
                return Task::none();
            }
            SectionMenu => {
                self.editor.section_menu = !self.editor.section_menu;
                return Task::none();
            }
            Preview => {
                self.editor.preview = !self.editor.preview;
                return Task::none();
            }
            Section(s) => {
                self.editor.section_menu = false;
                self.editor.section = s;
                self.editor.confirm_all = false;
                return Self::scroll_to(0.);
            }
            Mode(v) => p.appearance.mode = v,
            Palette(v) => p.appearance.palette = v,
            Contrast => p.appearance.high_contrast = !p.appearance.high_contrast,
            Advanced => {
                self.editor.advanced = !self.editor.advanced;
                return Task::none();
            }
            Picker => {
                self.editor.picker = !self.editor.picker;
                return Task::none();
            }
            Hex(k, v) => p.appearance.colors_mut(dark).set(k, Some(v)),
            ClearInk(k) => p.appearance.colors_mut(dark).set(k, None),
            Font(v) => p.device.font = v,
            Metric(m, n) => m.set(&mut p.device, n),
            Step(m, delta) => {
                let n = m.get(p.device).saturating_add_signed(delta);
                m.set(&mut p.device, n)
            }
            Density(v) => p.device.density = v,
            Motion(v) => p.device.motion = v,
            Start(v) => p.dashboard.start = v,
            Order => p.dashboard.calendar_first = !p.dashboard.calendar_first,
            Deadlines => p.dashboard.deadlines = !p.dashboard.deadlines,
            Calendar => p.dashboard.calendar = !p.dashboard.calendar,
            Past => p.dashboard.past = !p.dashboard.past,
            Horizon(v) => p.dashboard.horizon = v,
            Concise => p.dashboard.concise = !p.dashboard.concise,
            Metadata => p.dashboard.metadata = !p.dashboard.metadata,
            Course(id) => {
                let c = p.dashboard.courses.entry(id).or_default();
                c.hidden = !c.hidden;
            }
            CourseColor(id, color) => p.dashboard.courses.entry(id).or_default().color = color,
            Zone(v) => p.dates.zone = v,
            Clock(v) => p.dates.twelve = v,
            Interval(s) => p.reread_secs = s,
            IncludeDevice => {
                self.editor.device_transfer = !self.editor.device_transfer;
                return Task::none();
            }
            ResetSection => match self.editor.section {
                crate::personalize::Section::Appearance => {
                    p.appearance = Default::default();
                    p.language = Language::Ru
                }
                crate::personalize::Section::Text => p.device = Device::default(),
                crate::personalize::Section::Day => p.dashboard = Default::default(),
                crate::personalize::Section::Dates => p.dates = Default::default(),
                crate::personalize::Section::Data => {
                    p.reread_secs = 30;
                    p.sync = Default::default()
                }
                crate::personalize::Section::Transfer => self.editor.device_transfer = false,
            },
            Recover => {
                p.appearance = Default::default();
                p.device = Default::default();
                self.page = Page::Settings;
                self.selected = None;
                self.nav_open = false;
                self.editor.section = crate::personalize::Section::Appearance;
                self.editor.report(
                    l.t(
                        "Оформление восстановлено в предпросмотре.",
                        "Default appearance restored in preview.",
                    ),
                    false,
                );
                return Self::scroll_to(0.);
            }
            ResetAll => {
                self.editor.confirm_all = true;
                return Task::none();
            }
            CancelAll => {
                self.editor.confirm_all = false;
                return Task::none();
            }
            ConfirmAll => {
                self.editor.draft = Preferences::default();
                self.editor.confirm_all = false;
                self.editor.replacement = true;
            }
            Cancel => {
                self.editor.draft = self.saved.clone();
                self.editor.replacement = false;
                self.editor.confirm_all = false;
                self.editor
                    .report(l.t("Изменения отменены.", "Changes discarded."), false);
                return Task::none();
            }
            Save => {
                let p = self.editor.draft.clone();
                let zone_changed = p.dates.zone != self.saved.dates.zone;
                let past_changed = p.dashboard.past != self.saved.dashboard.past;
                if self.syncing() && p.sync != self.saved.sync {
                    self.editor.report(
                        l.t(
                            "Дождитесь окончания импорта, чтобы изменить его параметры.",
                            "Wait for the import to finish before changing import options.",
                        ),
                        true,
                    );
                    return Task::none();
                }
                if let Err(e) = self.commit(p, self.editor.replacement) {
                    self.editor.report(e, true);
                    return Task::none();
                }
                self.editor.replacement = false;
                self.notice.clear();
                self.show_all = false;
                if past_changed {
                    self.show_past = self.saved.dashboard.past
                }
                self.editor.report(
                    self.lang.t("Настройки сохранены.", "Preferences saved."),
                    false,
                );
                if zone_changed {
                    self.loaded = false;
                    return self.reload();
                }
                return Task::none();
            }
            Import | Export if self.editor.transfer_busy => return Task::none(),
            Import => {
                self.editor.transfer_busy = true;
                return crate::background(
                    || {
                        let file = rfd::FileDialog::new()
                            .add_filter("JSON", &["json"])
                            .pick_file();
                        file.map(|p| read_file(&p).map_err(|e| e.to_string()))
                            .transpose()
                    },
                    |r| Message::Edit(Imported(r)),
                );
            }
            Export => {
                let bytes = match self.saved.export(self.editor.device_transfer) {
                    Ok(b) => b,
                    Err(e) => {
                        self.editor.report(e.to_string(), true);
                        return Task::none();
                    }
                };
                self.editor.transfer_busy = true;
                return crate::background(
                    move || {
                        let Some(path) = rfd::FileDialog::new()
                            .set_file_name("cu-brief-preferences.json")
                            .add_filter("JSON", &["json"])
                            .save_file()
                        else {
                            return Ok(false);
                        };
                        let dir = path.parent().ok_or("Missing destination directory")?;
                        let mut temp =
                            tempfile::NamedTempFile::new_in(dir).map_err(|e| e.to_string())?;
                        temp.write_all(&bytes)
                            .and_then(|_| temp.as_file().sync_all())
                            .map_err(|e| e.to_string())?;
                        temp.persist_noclobber(path).map_err(|e| e.to_string())?;
                        Ok(true)
                    },
                    |r| Message::Edit(Exported(r)),
                );
            }
            Exported(result) => {
                self.editor.transfer_busy = false;
                match result {
                    Ok(true) => self
                        .editor
                        .report(l.t("Файл экспортирован.", "Preferences exported."), false),
                    Ok(false) => {}
                    Err(e) => self.editor.report(e, true),
                }
                return Task::none();
            }
            Imported(result) => {
                self.editor.transfer_busy = false;
                match result.and_then(|b| {
                    b.map(|b| {
                        self.editor
                            .draft
                            .import(&b, self.editor.device_transfer)
                            .map_err(|e| e.to_string())
                    })
                    .transpose()
                }) {
                    Ok(Some(next)) => {
                        let old = &self.editor.draft;
                        let mut changes = Vec::new();
                        for (diff, name) in [
                            (
                                old.appearance != next.appearance || old.language != next.language,
                                crate::personalize::Section::Appearance,
                            ),
                            (old.device != next.device, crate::personalize::Section::Text),
                            (
                                old.dashboard != next.dashboard,
                                crate::personalize::Section::Day,
                            ),
                            (old.dates != next.dates, crate::personalize::Section::Dates),
                            (
                                old.sync != next.sync || old.reread_secs != next.reread_secs,
                                crate::personalize::Section::Data,
                            ),
                        ] {
                            if diff {
                                changes.push(name.title(l));
                            }
                        }
                        self.editor.draft = next;
                        let summary = if changes.is_empty() {
                            l.t("Различий нет.", "No differences.").into()
                        } else {
                            format!(
                                "{} {}",
                                l.t("В предпросмотре изменены", "Preview changes in"),
                                changes.join(", ")
                            )
                        };
                        self.editor.report(summary, false);
                    }
                    Ok(None) => {}
                    Err(e) => self.editor.report(e, true),
                }
                return Task::none();
            }
        }
        self.editor
            .draft
            .dashboard
            .courses
            .retain(|_, c| c.hidden || c.color.is_some());
        self.editor.report.clear();
        self.editor.error = false;
        Task::none()
    }
}
pub const FRAME: Duration = Duration::from_millis(32);
