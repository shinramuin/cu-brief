use crate::{schedule, sync_progress::SyncOptions};
use chrono::{Datelike, NaiveDate};
use serde::{Deserialize, Serialize};
use std::{
    fs, io,
    path::{Path, PathBuf},
};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Language {
    #[default]
    Ru,
    En,
}

/// Russian cardinal numbers use the last digit, except for 11–14.
pub fn ru_form<T>(n: u64, [one, few, many]: [T; 3]) -> T {
    match (n % 100, n % 10) {
        (11..=14, _) => many,
        (_, 1) => one,
        (_, 2..=4) => few,
        _ => many,
    }
}

impl Language {
    pub fn t<'a>(self, ru: &'a str, en: &'a str) -> &'a str {
        match self {
            Self::Ru => ru,
            Self::En => en,
        }
    }
    pub fn date(self, d: NaiveDate) -> String {
        match self {
            Self::Ru => schedule::short_date(d),
            Self::En => d.format("%-d %B").to_string(),
        }
    }

    pub fn compact_date(self, d: NaiveDate) -> String {
        if self == Language::En {
            return d.format("%-d %b").to_string();
        }
        let months = [
            "янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек",
        ];
        format!("{} {}", d.day(), months[d.month0() as usize])
    }
    pub fn month(self, month: NaiveDate) -> String {
        if self == Language::En {
            return month.format("%B %Y").to_string();
        }
        let names = [
            "Январь",
            "Февраль",
            "Март",
            "Апрель",
            "Май",
            "Июнь",
            "Июль",
            "Август",
            "Сентябрь",
            "Октябрь",
            "Ноябрь",
            "Декабрь",
        ];
        format!("{} {}", names[month.month0() as usize], month.year())
    }

    pub fn agenda_date(self, d: NaiveDate, count: usize) -> String {
        format!("{} {} · {count}", self.weekday(d), d.year())
    }
    pub fn weekday(self, d: NaiveDate) -> String {
        match self {
            Self::Ru => schedule::today_label(d),
            Self::En => d.format("%A, %-d %B").to_string(),
        }
    }
    pub fn day(self, d: NaiveDate, today: NaiveDate) -> String {
        match (d - today).num_days() {
            0 => self.t("Сегодня", "Today").into(),
            1 => self.t("Завтра", "Tomorrow").into(),
            _ if d.year() != today.year() => format!("{} {}", self.date(d), d.year()),
            _ => self.date(d),
        }
    }
    pub fn source(self, key: &str) -> &str {
        match key {
            "handlog" => self.t("Хендбук ЦУ", "CU Handbook"),
            "yandex" => self.t("Яндекс Календарь", "Yandex Calendar"),
            "mail" => self.t("Яндекс Почта", "Yandex Mail"),
            "lms" => "LMS",
            "time" => "Time",
            "telegram" => "Telegram",
            other => other,
        }
    }
}

use crate::schedule::Moment;
use chrono::{NaiveDateTime, TimeZone};
use std::collections::BTreeMap;
use std::io::{Read, Write};

macro_rules! options {
    ($name:ident: $first:ident $(,$other:ident)*)=>{
        #[derive(Debug,Copy,Clone,PartialEq,Eq,Default,Serialize,Deserialize)]
        #[serde(rename_all="snake_case")]
        pub enum $name {#[default] $first,$($other),*}
    }
}
options!(Mode: Dark,Light,System);
options!(Palette: Amber,Sea,Iris);
options!(Typeface: Inter,System,Serif);
options!(Density: Normal,Compact,Spacious);
options!(Motion: System,Reduce,Full);
#[derive(Debug, Copy, Clone, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Start {
    #[default]
    #[serde(alias = "chat")]
    Day,
    Assessments,
    Archive,
    Sources,
}
options!(Horizon: All,Today,Three,Seven,Fourteen);
options!(Zone: Moscow,Utc,London,Yekaterinburg,Novosibirsk);
impl Zone {
    pub fn tz(self) -> chrono_tz::Tz {
        use chrono_tz::{Asia, Europe, UTC};
        match self {
            Self::Moscow => Europe::Moscow,
            Self::London => Europe::London,
            Self::Utc => UTC,
            Self::Yekaterinburg => Asia::Yekaterinburg,
            Self::Novosibirsk => Asia::Novosibirsk,
        }
    }
    pub fn at(self, m: Moment) -> Moment {
        m.with_timezone(&self.tz()).fixed_offset()
    }
    pub fn wall(self, t: NaiveDateTime) -> Option<Moment> {
        let zone = self.tz();
        // Prefer the first occurrence of a repeated hour. In a spring gap use
        // the pre-transition offset, as for a floating iCalendar value.
        zone.from_local_datetime(&t)
            .earliest()
            .or_else(|| {
                let gap = chrono_tz::GapInfo::new(&t, &zone)?;
                gap.end?.checked_add_signed(t - gap.begin?.0)
            })
            .map(|m| m.fixed_offset())
    }
    pub fn caption(self, l: Language) -> &'static str {
        match self {
            Self::Moscow => l.t("МСК", "MSK"),
            Self::Utc => "UTC",
            Self::London => l.t("Лондон", "London"),
            Self::Yekaterinburg => l.t("Екатеринбург", "Yekaterinburg"),
            Self::Novosibirsk => l.t("Новосибирск", "Novosibirsk"),
        }
    }
}
impl Horizon {
    pub fn days(self) -> Option<i64> {
        match self {
            Self::All => None,
            Self::Today => Some(1),
            Self::Three => Some(3),
            Self::Seven => Some(7),
            Self::Fourteen => Some(14),
        }
    }
}
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Overrides {
    pub background: Option<String>,
    pub surface: Option<String>,
    pub primary: Option<String>,
    pub secondary: Option<String>,
    pub border: Option<String>,
    pub accent: Option<String>,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Ink {
    Background,
    Surface,
    Primary,
    Secondary,
    Border,
    Accent,
}
impl Ink {
    pub const ALL: [Self; 6] = [
        Self::Background,
        Self::Surface,
        Self::Primary,
        Self::Secondary,
        Self::Border,
        Self::Accent,
    ];
    pub fn name(self, l: Language) -> &'static str {
        match self {
            Self::Background => l.t("Фон", "Background"),
            Self::Surface => l.t("Поверхность", "Surface"),
            Self::Primary => l.t("Основной текст", "Primary text"),
            Self::Secondary => l.t("Вторичный текст", "Secondary text"),
            Self::Border => l.t("Границы", "Borders"),
            Self::Accent => l.t("Акцент", "Accent"),
        }
    }
}
impl Overrides {
    pub fn get(&self, k: Ink) -> Option<&str> {
        match k {
            Ink::Background => &self.background,
            Ink::Surface => &self.surface,
            Ink::Primary => &self.primary,
            Ink::Secondary => &self.secondary,
            Ink::Border => &self.border,
            Ink::Accent => &self.accent,
        }
        .as_deref()
    }
    pub fn set(&mut self, k: Ink, v: Option<String>) {
        *match k {
            Ink::Background => &mut self.background,
            Ink::Surface => &mut self.surface,
            Ink::Primary => &mut self.primary,
            Ink::Secondary => &mut self.secondary,
            Ink::Border => &mut self.border,
            Ink::Accent => &mut self.accent,
        } = v
    }
}
pub fn rgb(s: &str) -> Option<u32> {
    (s.len() == 7 && s.starts_with('#') && s[1..].bytes().all(|c| c.is_ascii_hexdigit()))
        .then(|| u32::from_str_radix(&s[1..], 16).ok())
        .flatten()
}
#[derive(Clone, Debug, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Appearance {
    pub mode: Mode,
    pub palette: Palette,
    pub high_contrast: bool,
    pub light: Overrides,
    pub dark: Overrides,
}
impl Appearance {
    pub fn is_dark(&self, system_dark: bool) -> bool {
        self.mode == Mode::Dark || (self.mode == Mode::System && system_dark)
    }
    pub fn colors(&self, dark: bool) -> &Overrides {
        if dark {
            &self.dark
        } else {
            &self.light
        }
    }
    pub fn colors_mut(&mut self, dark: bool) -> &mut Overrides {
        if dark {
            &mut self.dark
        } else {
            &mut self.light
        }
    }
}
#[derive(Copy, Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Device {
    pub scale: u16,
    pub text: u16,
    pub leading: u16,
    pub density: Density,
    pub font: Typeface,
    pub motion: Motion,
}
impl Default for Device {
    fn default() -> Self {
        Self {
            scale: 100,
            text: 100,
            leading: 130,
            density: Density::Normal,
            font: Typeface::Inter,
            motion: Motion::System,
        }
    }
}
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CourseStyle {
    pub hidden: bool,
    pub color: Option<String>,
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Dashboard {
    pub start: Start,
    pub calendar_first: bool,
    pub deadlines: bool,
    pub calendar: bool,
    pub past: bool,
    pub horizon: Horizon,
    pub concise: bool,
    pub metadata: bool,
    pub courses: BTreeMap<u64, CourseStyle>,
}
impl Default for Dashboard {
    fn default() -> Self {
        Self {
            start: Start::Day,
            calendar_first: false,
            deadlines: true,
            calendar: true,
            past: false,
            horizon: Horizon::All,
            concise: false,
            metadata: true,
            courses: BTreeMap::new(),
        }
    }
}
#[derive(Copy, Clone, Debug, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Dates {
    pub zone: Zone,
    pub twelve: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub sunday_first: bool,
}
impl Dates {
    pub fn time(self, m: Moment) -> String {
        self.zone
            .at(m)
            .format(if self.twelve { "%-I:%M %p" } else { "%H:%M" })
            .to_string()
    }
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Preferences {
    pub version: u8,
    pub reread_secs: u16,
    pub language: Language,
    pub sync: SyncOptions,
    pub appearance: Appearance,
    pub device: Device,
    pub dashboard: Dashboard,
    pub dates: Dates,
}
impl Default for Preferences {
    fn default() -> Self {
        Self {
            version: 2,
            reread_secs: 30,
            language: Default::default(),
            sync: Default::default(),
            appearance: Default::default(),
            device: Default::default(),
            dashboard: Default::default(),
            dates: Default::default(),
        }
    }
}
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Transfer {
    format: String,
    version: u8,
    reread_secs: u16,
    language: Language,
    appearance: Appearance,
    dashboard: Dashboard,
    dates: Dates,
    sync: SyncOptions,
    #[serde(skip_serializing_if = "Option::is_none")]
    device: Option<Device>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Legacy {
    language: Language,
    sync: SyncOptions,
}
pub const LIMIT: usize = 65536;
fn bad(msg: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, msg)
}
fn bounded(bytes: &[u8]) -> io::Result<()> {
    if bytes.len() > LIMIT {
        Err(bad("JSON exceeds 64 KiB"))
    } else {
        Ok(())
    }
}
pub fn read_file(path: &Path) -> io::Result<Vec<u8>> {
    if !path.metadata()?.is_file() {
        return Err(bad("Expected a regular JSON file"));
    }
    let mut bytes = Vec::new();
    fs::File::open(path)?
        .take((LIMIT + 1) as u64)
        .read_to_end(&mut bytes)?;
    bounded(&bytes)?;
    Ok(bytes)
}
// Keep device presentation local even when an archive folder is copied.
fn device_owner() -> Option<String> {
    use std::hash::{Hash, Hasher};
    let id = fs::read_to_string("/etc/machine-id")
        .ok()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| std::env::var("COMPUTERNAME").ok())
        .or_else(|| std::env::var("HOSTNAME").ok())?;
    let mut h = std::collections::hash_map::DefaultHasher::new();
    id.trim().hash(&mut h);
    std::env::consts::OS.hash(&mut h);
    Some(format!("{:016x}", h.finish()))
}
impl Preferences {
    pub fn path() -> Option<PathBuf> {
        Some(schedule::archive_path()?.with_file_name("desktop-preferences.json"))
    }
    pub fn validate(&self) -> io::Result<()> {
        if self.version != 2 {
            return Err(bad("Unsupported settings version"));
        }
        if ![30, 60, 120, 300].contains(&self.reread_secs) {
            return Err(bad("Unsupported archive interval"));
        }
        let d = self.device;
        for (n, min, max) in [(d.scale, 80, 200), (d.text, 90, 150), (d.leading, 110, 180)] {
            if !(min..=max).contains(&n) || n % 5 != 0 {
                return Err(bad("Size outside supported range or step"));
            }
        }
        for scheme in [&self.appearance.dark, &self.appearance.light] {
            for k in Ink::ALL {
                if scheme.get(k).is_some_and(|s| rgb(s).is_none()) {
                    return Err(bad("Expected #RRGGBB"));
                }
            }
        }
        if self.dashboard.courses.len() > 512
            || self
                .dashboard
                .courses
                .iter()
                .any(|(id, s)| *id == 0 || s.color.as_deref().is_some_and(|c| rgb(c).is_none()))
        {
            return Err(bad("Invalid course preference"));
        }
        Ok(())
    }
    pub fn decode(bytes: &[u8]) -> io::Result<Self> {
        bounded(bytes)?;
        let mut header: serde_json::Value = serde_json::from_slice(bytes)?;
        let owner = header
            .as_object_mut()
            .and_then(|o| o.remove("device_owner"));
        let mut p: Self = match header.get("version") {
            None => {
                let old: Legacy = serde_json::from_slice(bytes)?;
                Self {
                    language: old.language,
                    sync: old.sync,
                    ..Self::default()
                }
            }
            Some(v) if v.as_u64() == Some(2) => serde_json::from_value(header)?,
            _ => return Err(bad("Unsupported settings version")),
        };
        p.validate()?;
        if let Some(owner) = owner {
            let owner = owner.as_str().ok_or_else(|| bad("Invalid device tag"))?;
            if device_owner().as_deref() != Some(owner) {
                p.device = Device::default()
            }
        }
        Ok(p)
    }
    pub fn read(path: &Path) -> io::Result<Self> {
        match read_file(path) {
            Ok(b) => Self::decode(&b),
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(Self::default()),
            Err(e) => Err(e),
        }
    }
    pub fn save(&self, path: &Path) -> io::Result<()> {
        self.validate()?;
        let mut disk = serde_json::to_value(self)?;
        if let Some(id) = device_owner() {
            disk["device_owner"] = serde_json::Value::String(id)
        }
        let bytes = serde_json::to_vec_pretty(&disk)?;
        bounded(&bytes)?;
        let dir = path.parent().unwrap_or(Path::new("."));
        fs::create_dir_all(dir)?;
        let mut f = tempfile::NamedTempFile::new_in(dir)?;
        f.write_all(&bytes)?;
        f.as_file().sync_all()?;
        f.persist(path)?;
        Ok(())
    }
    pub fn export(&self, device: bool) -> io::Result<Vec<u8>> {
        self.validate()?;
        let bytes = serde_json::to_vec_pretty(&Transfer {
            format: "cu-brief.preferences".into(),
            version: 2,
            reread_secs: self.reread_secs,
            language: self.language,
            appearance: self.appearance.clone(),
            dashboard: self.dashboard.clone(),
            dates: self.dates,
            sync: self.sync,
            device: device.then_some(self.device),
        })?;
        bounded(&bytes)?;
        Ok(bytes)
    }
    pub fn import(&self, bytes: &[u8], device: bool) -> io::Result<Self> {
        bounded(bytes)?;
        let t: Transfer = serde_json::from_slice(bytes)?;
        if t.format != "cu-brief.preferences" {
            return Err(bad("Unknown file format"));
        }
        let mut p = Self {
            version: t.version,
            reread_secs: t.reread_secs,
            language: t.language,
            appearance: t.appearance,
            dashboard: t.dashboard,
            dates: t.dates,
            sync: t.sync,
            device: t.device.unwrap_or(self.device),
        };
        p.validate()?;
        if !device {
            p.device = self.device;
        }
        Ok(p)
    }
}
