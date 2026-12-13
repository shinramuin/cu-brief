//! Join saved coursework to the scorebook strictly by LMS course ID. The
//! agenda already owns open/closed state, local time and date-only boundaries.
use super::{Book, Course};
use crate::schedule::{Item, Schedule};
use std::{cmp::Reverse, collections::BTreeMap};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum CourseFilter {
    #[default]
    All,
    Blocked,
    Upcoming,
    Overdue,
}

pub struct CourseWork<'a> {
    pub course: &'a Course,
    pub upcoming: Vec<&'a Item>,
    pub overdue: Vec<&'a Item>,
}

impl CourseWork<'_> {
    pub fn matches(&self, filter: CourseFilter) -> bool {
        match filter {
            CourseFilter::All => true,
            CourseFilter::Blocked => self.course.blocked(),
            CourseFilter::Upcoming => !self.upcoming.is_empty(),
            CourseFilter::Overdue => !self.overdue.is_empty(),
        }
    }

    pub fn total(&self) -> usize {
        self.upcoming.len() + self.overdue.len()
    }
}

pub struct Workload<'a> {
    rows: Vec<CourseWork<'a>>,
    pub unlinked: usize,
}

impl<'a> Workload<'a> {
    pub fn new(book: &'a Book, day: &'a Schedule) -> Self {
        let mut rows: Vec<_> = book
            .courses
            .iter()
            .map(|course| CourseWork {
                course,
                upcoming: vec![],
                overdue: vec![],
            })
            .collect();
        let indexes: BTreeMap<_, _> = rows
            .iter()
            .enumerate()
            .map(|(i, row)| (row.course.id, i))
            .collect();
        let mut unlinked = 0;
        // Keep each group's existing agenda order and ignore calendar tasks.
        for (items, past) in [(&day.deadlines, false), (&day.overdue, true)] {
            for item in items.iter().filter(|item| item.source == "lms") {
                if let Some(&i) = item.course_id.and_then(|id| indexes.get(&id)) {
                    if past {
                        rows[i].overdue.push(item);
                    } else {
                        rows[i].upcoming.push(item);
                    }
                } else {
                    unlinked += 1;
                }
            }
        }
        Self { rows, unlinked }
    }

    pub fn get(&self, id: u64) -> Option<&CourseWork<'a>> {
        self.rows.iter().find(|row| row.course.id == id)
    }

    pub fn count(&self, filter: CourseFilter) -> usize {
        self.rows.iter().filter(|row| row.matches(filter)).count()
    }

    pub fn visible(&self, filter: CourseFilter) -> Vec<&CourseWork<'a>> {
        let mut rows: Vec<_> = self.rows.iter().filter(|row| row.matches(filter)).collect();
        match filter {
            CourseFilter::Upcoming => rows.sort_by_key(|row| row.upcoming[0].when),
            CourseFilter::Overdue => rows.sort_by_key(|row| Reverse(row.overdue[0].when)),
            _ => {}
        }
        rows
    }
}
