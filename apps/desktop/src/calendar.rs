//! A bounded local calendar index. Keep one item per occurrence, even when it
//! spans multiple display dates. Calendar reads do not trigger Yandex requests.
use crate::schedule::Item;
use chrono::{Datelike, Days, Months, NaiveDate};
use std::collections::BTreeMap;

pub fn last_date(today: NaiveDate) -> NaiveDate {
    today
        .checked_add_days(Days::new(90))
        .unwrap_or(NaiveDate::MAX)
}

#[derive(Clone, Debug, Default)]
pub struct Calendar {
    events: Vec<Item>,
    slots: BTreeMap<NaiveDate, Vec<usize>>,
}

impl Calendar {
    pub(crate) fn add(&mut self, item: Item, today: NaiveDate) {
        let start = item.when.date_naive();
        // Midnight is exclusive for both all-day and timed intervals.
        let end = item
            .end
            .filter(|e| *e > item.when)
            .map_or(start, |end| {
                let day = end.date_naive();
                if end.time() == chrono::NaiveTime::MIN {
                    day.pred_opt().unwrap_or(day)
                } else {
                    day
                }
            })
            .min(last_date(today));
        let first = start.max(today);
        if first > end {
            return;
        }
        let index = self.events.len();
        self.events.push(item);
        for day in first.iter_days().take_while(|d| *d <= end) {
            self.slots.entry(day).or_default().push(index);
        }
    }

    pub(crate) fn sort(&mut self) {
        for day in self.slots.values_mut() {
            day.sort_unstable_by_key(|i| {
                let item = &self.events[*i];
                (item.when, !item.all_day, item.id)
            });
        }
    }

    pub fn on(&self, day: NaiveDate) -> impl Iterator<Item = &Item> {
        self.slots
            .get(&day)
            .into_iter()
            .flatten()
            .map(|&i| &self.events[i])
    }

    pub fn count(&self, day: NaiveDate) -> usize {
        self.slots.get(&day).map_or(0, Vec::len)
    }

    pub(crate) fn find(&self, id: i64) -> Option<&Item> {
        self.events.iter().find(|item| item.id == id)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    Toggle,
    Month(NaiveDate),
    Day(NaiveDate),
    Previous,
    Next,
    Reset,
}

/// Selection applies only to the calendar column, never to the deadline list.
#[derive(Default)]
pub struct Browse {
    pub open: bool,
    pub selected: Option<NaiveDate>,
    month: Option<NaiveDate>,
}

pub struct Grid {
    pub days: BTreeMap<NaiveDate, usize>,
    pub month: NaiveDate,
    pub previous: Option<NaiveDate>,
    pub next: Option<NaiveDate>,
}

fn first(day: NaiveDate) -> NaiveDate {
    day.with_day(1).expect("first of a calendar month")
}

impl Browse {
    pub fn advance(&mut self, today: NaiveDate) {
        let until = last_date(today);
        self.selected = self.selected.filter(|d| (today..=until).contains(d));
        self.month = self
            .month
            .filter(|d| (first(today)..=first(until)).contains(d));
    }

    pub fn apply(&mut self, action: Action, today: NaiveDate) {
        let until = last_date(today);
        match action {
            Action::Reset => *self = Self::default(),
            Action::Toggle => {
                self.open = !self.open;
                self.month = None;
            }
            Action::Month(day) if self.open => {
                let m = first(day);
                if (first(today)..=first(until)).contains(&m) {
                    self.month = Some(m);
                }
            }
            Action::Month(_) => {}
            Action::Day(day) if (today..=until).contains(&day) => {
                self.selected = Some(day);
                self.open = false;
                self.month = None;
            }
            Action::Day(_) => {}
            Action::Previous | Action::Next => {
                let adjacent = if action == Action::Previous {
                    self.selected.and_then(|d| d.pred_opt())
                } else {
                    self.selected.and_then(|d| d.succ_opt())
                };
                if let Some(day) = adjacent {
                    self.apply(Action::Day(day), today);
                }
            }
        }
    }

    pub fn grid(&self, today: NaiveDate, calendar: &Calendar) -> Grid {
        let until = last_date(today);
        let month = self
            .month
            .unwrap_or_else(|| first(self.selected.unwrap_or(today)));
        let previous = month
            .checked_sub_months(Months::new(1))
            .filter(|m| *m >= first(today));
        let next = month
            .checked_add_months(Months::new(1))
            .filter(|m| *m <= until);
        let days = month
            .max(today)
            .iter_days()
            .take_while(|d| *d <= until && d.month() == month.month())
            .map(|day| (day, calendar.count(day)))
            .collect();
        Grid {
            days,
            month,
            previous,
            next,
        }
    }
}
