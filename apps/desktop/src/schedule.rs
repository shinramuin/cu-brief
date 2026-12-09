use crate::preferences::Zone;
use chrono::{DateTime, Datelike, Duration, FixedOffset, NaiveDate, NaiveDateTime, TimeZone};
use rusqlite::{Connection, OpenFlags};
use std::{env, path::PathBuf};

pub type Moment = DateTime<FixedOffset>;
const MONTHS: [&str; 12] = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
];
const DAYS: [&str; 7] = [
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
    "Воскресенье",
];

pub fn zone() -> FixedOffset {
    FixedOffset::east_opt(3 * 3600).unwrap()
}

pub fn moscow(value: &str) -> Option<Moment> {
    if let Ok(t) = DateTime::parse_from_rfc3339(value) {
        return Some(t.with_timezone(&zone()));
    }
    if let Ok(t) = NaiveDateTime::parse_from_str(value, "%Y%m%dT%H%M%SZ") {
        return Some(t.and_utc().with_timezone(&zone()));
    }
    for fmt in ["%Y%m%dT%H%M%S", "%Y-%m-%dT%H:%M:%S"] {
        if let Ok(t) = NaiveDateTime::parse_from_str(value, fmt) {
            return zone().from_local_datetime(&t).single();
        }
    }
    let d = NaiveDate::parse_from_str(value, "%Y-%m-%d")
        .or_else(|_| NaiveDate::parse_from_str(value, "%Y%m%d"))
        .ok()?;
    zone()
        .from_local_datetime(&d.and_hms_opt(0, 0, 0)?)
        .single()
}

pub fn short_date(day: NaiveDate) -> String {
    format!("{} {}", day.day(), MONTHS[day.month0() as usize])
}
pub fn today_label(day: NaiveDate) -> String {
    format!(
        "{}, {}",
        DAYS[day.weekday().num_days_from_monday() as usize],
        short_date(day)
    )
}

pub fn archive_path() -> Option<PathBuf> {
    if let Some(path) = env::var_os("CU_BRIEF_HOME") {
        return Some(PathBuf::from(path).join("archive.sqlite3"));
    }
    let path = if let Some(path) = env::var_os("XDG_DATA_HOME") {
        PathBuf::from(path)
    } else if cfg!(windows) {
        PathBuf::from(env::var_os("LOCALAPPDATA")?)
    } else if cfg!(target_os = "macos") {
        PathBuf::from(env::var_os("HOME")?).join("Library/Application Support")
    } else {
        PathBuf::from(env::var_os("HOME")?).join(".local/share")
    };
    Some(path.join("cu-brief/archive.sqlite3"))
}

pub fn open() -> Result<Connection, String> {
    let path = archive_path().ok_or("Не указан каталог архива.")?;
    if !path.is_file() {
        return Err(
            "Пока нет локального архива. Подключи аккаунт ЦУ и запусти синхронизацию.".into(),
        );
    }
    Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY).map_err(|e| e.to_string())
}

#[derive(Clone, Debug)]
pub struct Item {
    pub id: i64,
    pub title: String,
    pub original_title: String,
    pub context: String,
    pub source: String,
    pub when: Moment,
    pub course_id: Option<u64>,
    pub all_day: bool,
    pub end: Option<Moment>,
}
impl Item {
    pub fn clock(&self) -> String {
        if self.all_day {
            "Весь день".into()
        } else {
            self.when.format("%H:%M").to_string()
        }
    }
}
#[derive(Clone, Debug, Default)]
pub struct Pull {
    pub source: String,
    pub result: String,
    pub started: String,
    pub success: String,
}
#[derive(Clone, Debug, Default)]
pub struct Schedule {
    pub courses: std::collections::BTreeMap<u64, String>,
    pub display_zone: Zone,
    pub day: Option<NaiveDate>,
    pub deadlines: Vec<Item>,
    pub overdue: Vec<Item>,
    pub today: Vec<Item>,
    pub tomorrow: Vec<Item>,
    pub assessments: Vec<Item>,
    pub pulls: Vec<Pull>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum EventState {
    Past,
    Current,
    Upcoming,
}
impl Item {
    pub fn event_state(&self, at: Moment) -> EventState {
        if self.when > at {
            return EventState::Upcoming;
        }
        if let Some(end) = self.end {
            if at < end {
                return EventState::Current;
            }
        } else if self.all_day && self.when.date_naive() == at.date_naive() {
            return EventState::Current;
        } else if self.when == at {
            return EventState::Current;
        }
        EventState::Past
    }
}
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Freshness {
    Fresh,
    Stale,
    Unavailable,
}
impl Schedule {
    pub fn freshness(&self, key: &str, at: Moment) -> Freshness {
        let Some(p) = self.pulls.iter().find(|p| p.source == key) else {
            return Freshness::Unavailable;
        };
        match moscow(&p.success) {
            Some(t) if p.result == "ok" && t <= at && at - t < Duration::hours(24) => {
                Freshness::Fresh
            }
            Some(_) => Freshness::Stale,
            None => Freshness::Unavailable,
        }
    }
}

fn field<'a>(body: &'a str, key: &str) -> Option<&'a str> {
    body.lines()
        .find_map(|s| s.strip_prefix(key))
        .map(str::trim)
        .filter(|s| !s.is_empty())
}

fn civil(raw: &str) -> Option<NaiveDateTime> {
    DateTime::parse_from_rfc3339(raw)
        .map(|d| d.naive_local())
        .ok()
        .or_else(|| moscow(raw).map(|d| d.naive_local()))
}
fn floating(raw: &str) -> bool {
    !raw.ends_with('Z') && DateTime::parse_from_rfc3339(raw).is_err()
}
fn display_interval(due: &str, body: &str, zone: Zone) -> Option<(Moment, Option<Moment>, bool)> {
    let occurrence = moscow(due)?;
    let start = field(body, "DTSTART:");
    let end = field(body, "DTEND:").or_else(|| field(body, "end:"));
    let all_day = matches!(due.len(), 8 | 10) || start.is_some_and(|s| s.len() == 8);
    if all_day {
        let day = civil(due)?.date();
        let midnight = |d: NaiveDate| zone.wall(d.and_hms_opt(0, 0, 0)?);
        let last = end.and_then(|e| {
            let end_date = civil(e)?.date();
            let duration = end_date - start.and_then(civil).map_or(day, |d| d.date());
            midnight(day.checked_add_signed(duration)?)
        });
        return Some((midnight(day)?, last, true));
    }
    let display = if floating(due) {
        zone.wall(occurrence.naive_local())?
    } else {
        zone.at(occurrence)
    };
    let last = end.and_then(|e| {
        if !floating(e) {
            return Some(zone.at(moscow(e)?));
        }
        if floating(due) {
            return zone.wall(civil(e)?);
        }
        if let Some(local_start) = start.filter(|s| floating(s)).and_then(civil) {
            // The archive stores normalized occurrences with original wall-time properties.
            return Some(zone.at(occurrence.checked_add_signed(civil(e)? - local_start)?));
        }
        Some(zone.at(moscow(e)?))
    });
    Some((display, last, false))
}

pub fn load(db: &Connection, at: Moment) -> rusqlite::Result<Schedule> {
    load_in_zone(db, at, Zone::Moscow)
}
pub fn load_in_zone(db: &Connection, at: Moment, zone: Zone) -> rusqlite::Result<Schedule> {
    let at = zone.at(at);
    let mut schedule = Schedule::default();
    let day = at.date_naive();
    schedule.day = Some(day);
    schedule.display_zone = zone;
    let tomorrow = day + Duration::days(1);
    let mut query=db.prepare("SELECT id,source,kind,title,channel,due,CASE WHEN kind='event' THEN body ELSE substr(body,1,8000) END FROM records
        WHERE source IN ('lms','yandex') AND kind IN ('assignment','calendar task','event') AND due!=''
        AND lower(state) NOT IN ('evaluated','done','completed','cancelled','canceled','submitted','review','archived','graded','closed','failed')")?;
    let mut rows = query.query([])?;
    while let Some(row) = rows.next()? {
        let due: String = row.get(5)?;
        let kind: String = row.get(2)?;
        let body: String = row.get(6)?;
        let Some((when, end, all_day)) = display_interval(&due, &body, zone) else {
            continue;
        };
        let course_id = if kind == "assignment" {
            field(&body, "course: id:")
                .and_then(|s| s.parse::<u64>().ok())
                .filter(|id| *id != 0)
        } else {
            None
        };
        let channel: String = row.get(4)?;
        let title: String = row.get(3)?;
        let original_title = title.clone();
        let (title, mut context) = if kind == "event" {
            let (name, rest) = title.split_once(", ").unwrap_or((&title, ""));
            (
                name.trim_start_matches(['🔴', '🔵', '⚫', '️', ' '])
                    .to_owned(),
                rest.to_owned(),
            )
        } else {
            let course = body
                .split_once("\ncourse:")
                .and_then(|(_, part)| field(part, "name:"))
                .unwrap_or(&channel);
            (
                title,
                course
                    .trim_start_matches(['🔴', '🔵', '⚫', '️', ' '])
                    .to_owned(),
            )
        };
        if kind == "event" {
            if let Some(room) = field(&body, "LOCATION:").or_else(|| field(&body, "location:")) {
                let room = room.replace("\\,", ",");
                if !context.contains(&room) {
                    if !context.is_empty() {
                        context.push_str(" · ")
                    }
                    context.push_str(&room);
                }
            }
        }
        let item = Item {
            course_id,
            original_title,
            id: row.get(0)?,
            source: row.get(1)?,
            title,
            context,
            when,
            end,
            all_day,
        };
        if let Some(id) = course_id {
            schedule
                .courses
                .entry(id)
                .or_insert_with(|| item.context.clone());
        }
        if kind == "event" {
            let spans = |d: NaiveDate| {
                when.date_naive() == d
                    || (when.date_naive() < d
                        && end.is_some_and(|e| e.naive_local() > d.and_hms_opt(0, 0, 0).unwrap()))
            };
            if spans(day) {
                schedule.today.push(item.clone());
            }
            if spans(tomorrow) {
                schedule.tomorrow.push(item.clone());
            }
            let label = format!("{} {}", item.title, item.context).to_lowercase();
            if when.date_naive() >= day
                && [
                    "зачет",
                    "зачёт",
                    "экзамен",
                    "защит",
                    "контрольн",
                    "assessment",
                    "defense",
                ]
                .iter()
                .any(|w| label.contains(w))
            {
                schedule.assessments.push(item);
            }
        } else if when >= at || (all_day && when.date_naive() == day) {
            schedule.deadlines.push(item);
        } else {
            schedule.overdue.push(item);
        }
    }
    for group in [
        &mut schedule.deadlines,
        &mut schedule.today,
        &mut schedule.tomorrow,
        &mut schedule.assessments,
    ] {
        group.sort_by_key(|r| (r.when, r.id));
    }
    schedule
        .overdue
        .sort_by_key(|r| (std::cmp::Reverse(r.when), r.id));
    let mut query=db.prepare("SELECT source, result, started, success FROM runs WHERE source IN ('handlog','lms','time','mail','yandex','telegram')")?;
    schedule.pulls = query
        .query_map([], |r| {
            Ok(Pull {
                source: r.get(0)?,
                result: r.get(1)?,
                started: r.get(2)?,
                success: r.get(3)?,
            })
        })?
        .collect::<rusqlite::Result<_>>()?;
    if let Ok(mut q) =
        db.prepare("SELECT scope,title FROM records WHERE source='lms' AND kind='course'")
    {
        for r in q.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))? {
            let (scope, name) = r?;
            if let Some(id) = scope
                .strip_prefix("course/")
                .and_then(|s| s.parse::<u64>().ok())
            {
                schedule.courses.insert(id, name);
            }
        }
    }
    Ok(schedule)
}

/// Archived calendar fields may include more than one meeting or event link.
/// Fetch details only when opened; attendee lists never enter the agenda view.
pub fn destinations(id: i64) -> Result<Vec<String>, String> {
    let db = open()?;
    let (body, source): (String, String) = db
        .query_row(
            "SELECT body,url FROM records WHERE id=? AND source='yandex'",
            [id],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .map_err(|e| e.to_string())?;
    let mut links = Vec::new();
    for line in body.lines() {
        let Some((key, value)) = line.split_once(':') else {
            continue;
        };
        if !matches!(
            key.to_lowercase().as_str(),
            "url"
                | "conference"
                | "location"
                | "description"
                | "videochaturl"
                | "meetingurl"
                | "x-google-conference"
        ) {
            continue;
        }
        for (_, rest) in value
            .match_indices("https://")
            .map(|(i, _)| (i, &value[i..]))
        {
            let url = rest
                .split(|c: char| c.is_whitespace() || matches!(c, '<' | '>' | '"' | '\\'))
                .next()
                .unwrap_or("")
                .trim_end_matches(['.', ',', ';', ')']);
            if url.len() > 8 && url != source && !links.iter().any(|u| u == url) {
                links.push(url.to_owned());
            }
        }
    }
    Ok(links)
}
