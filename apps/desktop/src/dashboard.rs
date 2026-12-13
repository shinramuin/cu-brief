//! Presentation rules shared by the dashboard, counters and the display clock.
use crate::{
    preferences::{Dashboard, Dates, Language},
    schedule::{EventState, Item, Moment, Schedule},
};
use chrono::{Datelike, Duration, NaiveDate};

pub struct DeadlineList<'a> {
    pub upcoming: Vec<&'a Item>,
    pub overdue: Vec<&'a Item>,
    pub hidden: usize,
    pub hidden_overdue: usize,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum EmptyState {
    NoDeadlines,
    Unconfirmed,
    Filtered,
}

impl EmptyState {
    pub fn label(self, l: Language) -> &'static str {
        match self {
            Self::NoDeadlines => l.t("Ближайших дедлайнов нет.", "No upcoming deadlines."),
            Self::Unconfirmed => l.t(
                "В архиве нет ближайших дедлайнов.",
                "No upcoming deadlines in the saved archive.",
            ),
            Self::Filtered => l.t(
                "Нет дедлайнов для этого периода и фильтров.",
                "No deadlines match this period and these filters.",
            ),
        }
    }
}

impl<'a> DeadlineList<'a> {
    fn visible(item: &Item, pref: &Dashboard, all: bool) -> bool {
        all || (pref.deadlines
            && !item
                .course_id
                .and_then(|id| pref.courses.get(&id))
                .is_some_and(|style| style.hidden))
    }

    fn upcoming_visible(item: &Item, day: Option<NaiveDate>, pref: &Dashboard, all: bool) -> bool {
        Self::visible(item, pref, all)
            && (all
                || day
                    .zip(pref.horizon.days())
                    .is_none_or(|(day, n)| (item.when.date_naive() - day).num_days() < n))
    }

    pub fn new(s: &'a Schedule, pref: &Dashboard, all: bool) -> Self {
        let upcoming: Vec<_> = s
            .deadlines
            .iter()
            .filter(|item| Self::upcoming_visible(item, s.day, pref, all))
            .collect();
        let overdue: Vec<_> = s
            .overdue
            .iter()
            .filter(|item| Self::visible(item, pref, all))
            .collect();
        Self {
            hidden: s.deadlines.len() - upcoming.len(),
            hidden_overdue: s.overdue.len() - overdue.len(),
            upcoming,
            overdue,
        }
    }
    pub fn empty_state(&self, fresh: bool) -> Option<EmptyState> {
        if !self.upcoming.is_empty() {
            None
        } else if self.hidden != 0 {
            Some(EmptyState::Filtered)
        } else if fresh {
            Some(EmptyState::NoDeadlines)
        } else {
            Some(EmptyState::Unconfirmed)
        }
    }
}

impl Item {
    pub fn current_on(&self, day: NaiveDate, at: Moment) -> bool {
        day == at.date_naive() && self.event_state(at) == EventState::Current
    }

    pub fn remaining(&self, at: Moment, l: Language) -> Option<String> {
        let delta = self.when - at;
        if self.all_day || delta < Duration::zero() || delta > Duration::hours(24) {
            return None;
        }
        let minutes = delta.num_minutes();
        if minutes == 0 {
            return Some(l.t("Меньше минуты", "Under 1 min left").into());
        }
        let h = minutes / 60;
        let m = minutes % 60;
        let hours = l.t("ч", "h");
        let mins = l.t("мин", "min");
        let amount = match (h, m) {
            (0, _) => format!("{m} {mins}"),
            (_, 0) => format!("{h} {hours}"),
            _ => format!("{h} {hours} {m} {mins}"),
        };
        Some(match l {
            Language::Ru => format!("Осталось {amount}"),
            Language::En => format!("{amount} left"),
        })
    }
}

pub struct AgendaTime {
    pub start: String,
    pub end: Option<String>,
    pub note: Option<String>,
}

impl Dates {
    /// Full dates also disambiguate letters from previous academic years.
    pub fn entry_interval(
        self,
        start: Moment,
        end: Option<Moment>,
        all_day: bool,
        l: Language,
    ) -> String {
        let start = self.zone.at(start);
        let day = start.date_naive();
        let end = end.filter(|t| *t > start).map(|t| self.zone.at(t));
        let mut label = format!("{} {}", l.weekday(day), day.year());
        if all_day {
            // iCalendar date-only DTEND is exclusive.
            if let Some(last) = end
                .and_then(|m| m.date_naive().pred_opt())
                .filter(|last| *last > day)
            {
                label.push_str(&format!(" – {} {}", l.date(last), last.year()));
            }
            return format!("{label} · {}", l.t("Весь день", "All day"));
        }
        label.push_str(&format!(" · {}", self.time(start)));
        if let Some(end) = end {
            label.push_str(" – ");
            if end.date_naive() != day {
                label.push_str(&format!("{} {}, ", l.date(end.date_naive()), end.year()));
            }
            label.push_str(&self.time(end));
        }
        format!("{label} {}", self.zone.caption(l))
    }

    /// Only same-day times share the narrow clock column. A continuation
    /// shows the original date so yesterday's start cannot look like tonight.
    pub fn agenda_time(self, item: &Item, day: NaiveDate, l: Language) -> AgendaTime {
        if item.all_day {
            return AgendaTime {
                start: l.t("Весь день", "All day").into(),
                end: None,
                note: None,
            };
        }
        let start = self.zone.at(item.when);
        let mut clock = AgendaTime {
            start: self.time(start),
            end: None,
            note: None,
        };
        let Some(end) = item.end.filter(|t| *t > start).map(|t| self.zone.at(t)) else {
            return clock;
        };
        let with_date = |t: Moment| {
            let d = t.date_naive();
            let year = if d.year() == day.year() {
                String::new()
            } else {
                format!(" {}", d.year())
            };
            format!("{}{year}, {}", l.date(d), self.time(t))
        };
        if start.date_naive() < day {
            clock.start = l.t("Ранее", "Earlier").into();
            let finish = if day == end.date_naive() {
                self.time(end)
            } else {
                with_date(end)
            };
            clock.note = Some(format!("{} – {finish}", with_date(start)));
        } else if end.date_naive() != day {
            clock.note = Some(format!("{} {}", l.t("До", "Until"), with_date(end)));
        } else {
            clock.end = Some(self.time(end));
        }
        clock
    }
}

impl Schedule {
    /// Only changes to the groups need a new *local* snapshot. The display
    /// itself can update the clock and current-event tags without any I/O.
    pub fn date_groups_changed(&self, at: Moment) -> bool {
        let at = self.display_zone.at(at);
        self.day != Some(at.date_naive())
            || self.deadlines.iter().any(|r| !r.all_day && r.when < at)
            || self
                .assessments
                .iter()
                .any(|r| r.source != "lms" && r.event_state(at) == EventState::Past)
    }

    pub fn next_display_delay(&self, at: Moment) -> std::time::Duration {
        self.delay_for(at, Some((&Dashboard::default(), true)))
    }

    /// Only the first visible deadline has a live countdown. Every deadline,
    /// including one hidden by a course filter, still changes groups when due.
    pub fn delay_for(
        &self,
        at: Moment,
        day_view: Option<(&Dashboard, bool)>,
    ) -> std::time::Duration {
        let at = self.display_zone.at(at);
        let midnight = at
            .date_naive()
            .succ_opt()
            .and_then(|tomorrow| self.display_zone.wall(tomorrow.and_hms_opt(0, 0, 0)?));
        let mut next = midnight.map_or(Duration::hours(1), |time| time - at);
        for item in &self.today {
            for boundary in [Some(item.when), item.end].into_iter().flatten() {
                if boundary > at {
                    next = next.min(boundary - at);
                }
            }
        }
        if let Some(first) = self.deadlines.iter().find(|item| !item.all_day) {
            next = next.min(first.when - at + Duration::milliseconds(1));
        }
        let highlighted = day_view.and_then(|(pref, all)| {
            self.deadlines
                .iter()
                .find(|item| DeadlineList::upcoming_visible(item, self.day, pref, all))
        });
        if let Some(task) = highlighted.filter(|item| !item.all_day) {
            // Align with the displayed minute, including non-zero due seconds
            // and the instant when the countdown first becomes visible.
            let until = task.when - at;
            let change = if until > Duration::hours(24) {
                until - Duration::hours(24)
            } else if until < Duration::minutes(1) {
                until
            } else {
                until - Duration::minutes(until.num_minutes())
            };
            next = next.min(change + Duration::milliseconds(1));
        }
        next.max(Duration::milliseconds(100))
            .to_std()
            .unwrap_or(std::time::Duration::from_secs(60))
    }
}
