//! A local study schedule. The name is a discovery hint, never a grade or an
//! official assessment type. Keep submission deadlines separate from events.
use crate::schedule::{Item, Schedule};
use chrono::{Datelike, NaiveDate};
use std::collections::{BTreeMap, BTreeSet};

// Keep the planner and local study_agenda tool on one vocabulary.
#[derive(serde::Deserialize)]
struct Terms {
    prefixes: Vec<String>,
    words: Vec<String>,
    numbered: Vec<String>,
    lms_only: Vec<String>,
}

pub(crate) fn matches_title(title: &str, lms: bool) -> bool {
    static TERMS: std::sync::OnceLock<Terms> = std::sync::OnceLock::new();
    let terms = TERMS.get_or_init(|| {
        serde_json::from_str(include_str!("../../../cu_brief/assessment_terms.json"))
            .expect("bundled assessment terms")
    });
    let normalized = title.to_lowercase().replace('ё', "е");
    normalized
        .split(|c: char| !c.is_alphanumeric())
        .filter(|s| !s.is_empty())
        .any(|word| {
            terms.prefixes.iter().any(|p| word.starts_with(p))
                || terms.numbered.iter().any(|p| {
                    word.strip_prefix(p)
                        .is_some_and(|s| s.chars().all(|c| c.is_ascii_digit()))
                })
                || terms.words.iter().any(|w| w == word)
                || (lms && terms.lms_only.iter().any(|w| w == word))
        })
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Scope {
    #[default]
    All,
    Calendar,
    Lms,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    Scope(Scope),
    Month(NaiveDate),
    Day(NaiveDate),
    ClearDate,
    TogglePicker,
    ToggleOverdue,
    ToggleAll,
}

#[derive(Default)]
pub struct Planner {
    pub scope: Scope,
    pub selected: Option<NaiveDate>,
    pub picker: bool,
    pub overdue: bool,
    pub more: bool,
    pub month: Option<NaiveDate>,
}

pub struct Agenda<'a> {
    pub items: Vec<&'a Item>,
    pub overdue: Vec<&'a Item>,
    pub days: BTreeMap<NaiveDate, usize>,
    pub calendar: usize,
    pub deadlines: usize,
    pub month: NaiveDate,
    pub previous_month: Option<NaiveDate>,
    pub next_month: Option<NaiveDate>,
}

fn first(day: NaiveDate) -> NaiveDate {
    day.with_day(1).expect("first of a calendar month")
}

impl Planner {
    pub fn filtered_by_date(&self) -> bool {
        self.selected.is_some() || self.month.is_some()
    }

    pub fn advance(&mut self, today: NaiveDate) {
        if self.selected.is_some_and(|d| d < today) || self.month.is_some_and(|m| m < first(today))
        {
            self.apply(Action::ClearDate);
        }
    }

    pub fn apply(&mut self, action: Action) {
        match action {
            Action::Scope(scope) => {
                self.scope = scope;
                self.more = false;
            }
            Action::Day(day) => {
                self.selected = (self.selected != Some(day)).then_some(day);
                self.month = None;
                self.more = false;
            }
            Action::ClearDate => {
                self.month = None;
                self.selected = None;
                self.more = false;
            }
            Action::Month(day) => {
                self.month = Some(first(day));
                self.selected = None;
                self.more = false;
            }
            Action::TogglePicker => self.picker = !self.picker,
            Action::ToggleOverdue => self.overdue = !self.overdue,
            Action::ToggleAll => self.more = !self.more,
        }
    }

    pub fn list<'a>(&self, schedule: &'a Schedule) -> Agenda<'a> {
        let today = schedule.day.unwrap_or_default();
        let mut days = BTreeMap::new();
        let mut items = Vec::new();
        let mut calendar = 0;
        let mut deadlines = 0;
        for item in &schedule.assessments {
            // Date counts follow the source filter. Source counts follow the
            // date filter. Neither control removes alternatives from the other.
            let day = item.when.date_naive().max(today);
            let in_period = self.selected.is_none_or(|d| day == d)
                && self.month.is_none_or(|m| first(day) == m);
            let source = if item.source == "lms" {
                deadlines += usize::from(in_period);
                Scope::Lms
            } else {
                calendar += usize::from(in_period);
                Scope::Calendar
            };
            if self.scope != Scope::All && self.scope != source {
                continue;
            }
            *days.entry(day).or_default() += 1;
            if in_period {
                items.push(item);
            }
        }
        let overdue = if self.scope == Scope::Calendar {
            Vec::new()
        } else {
            schedule
                .overdue
                .iter()
                .filter(|item| item.source == "lms" && matches_title(&item.original_title, true))
                .collect()
        };
        let months: BTreeSet<_> = days.keys().copied().map(first).collect();
        let month = self
            .selected
            .map(first)
            .or(self.month)
            .or_else(|| months.first().copied())
            .unwrap_or_else(|| first(today));
        let previous_month = months.range(..month).next_back().copied();
        let next_month = months.iter().copied().find(|&m| m > month);
        Agenda {
            items,
            overdue,
            days,
            calendar,
            deadlines,
            month,
            previous_month,
            next_month,
        }
    }
}

/// Whole weeks, with empty cells outside the active month.
pub fn month_cells(day: NaiveDate, sunday_first: bool) -> Vec<Option<NaiveDate>> {
    let start = first(day);
    let offset = if sunday_first {
        start.weekday().num_days_from_sunday()
    } else {
        start.weekday().num_days_from_monday()
    };
    let mut cells = vec![None; offset as usize];
    for date in start.iter_days().take_while(|d| d.month() == start.month()) {
        cells.push(Some(date));
    }
    cells.resize(cells.len().div_ceil(7) * 7, None);
    cells
}
