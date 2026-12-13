//! Scores are fetched from the local CLI only while the student is looking
//! at them. An explicit check uses the very same LMS lock as an import.
use crate::{
    background, bridge, entry::Selection, keyboard, schedule, App, Message, Page, RefreshState,
};
use cu_brief_desktop::{
    scores::{Book, CourseFilter, Link, Workload},
    search::Hit,
    sync_progress::SyncRun,
};
use iced::Task;
use std::{collections::BTreeSet, sync::Arc};

#[derive(Debug, Clone)]
pub enum Action {
    Show,
    Back,
    Filter(CourseFilter),
    Course(u64),
    Group(u64),
    ShowSources,
    ShowWork,
    Record(Link),
    Linked(u64, Link, Option<Arc<Hit>>),
    Loaded(Result<Arc<Book>, ()>),
    Retry,
    Refresh,
}

impl Action {
    pub fn key(&self) -> String {
        match self {
            Self::Filter(filter) => format!("scores-filter-{filter:?}"),
            Self::Course(id) => format!("scores-course-{id}"),
            Self::Group(id) => format!("scores-group-{id}"),
            Self::Record(link) => format!("scores-record-{link:?}"),
            _ => format!("scores-{:?}", std::mem::discriminant(self)),
        }
    }
}

#[derive(Default)]
pub struct Screen {
    pub open: bool,
    pub selected: Option<u64>,
    pub filter: CourseFilter,
    pub work_open: bool,
    pub expanded: BTreeSet<u64>,
    pub sources: bool,
    pub book: Option<Arc<Book>>,
    pub reading: RefreshState,
    pub read_failed: bool,
    pub broken_link: bool,
    pub dirty: bool,
    schedule_scroll: f32,
    list_scroll: f32,
    request: u64,
}

impl Screen {
    pub fn leave(&mut self) {
        *self = Self {
            request: self.request.wrapping_add(1),
            reading: std::mem::take(&mut self.reading),
            ..Self::default()
        };
    }

    fn course_visible(&self, id: u64, day: &schedule::Schedule) -> bool {
        self.book.as_ref().is_some_and(|book| {
            Workload::new(book, day)
                .get(id)
                .is_some_and(|row| row.matches(self.filter))
        })
    }

    fn leave_course(&mut self, day: &schedule::Schedule) -> Option<(Action, f32)> {
        let id = self.selected.take()?;
        self.request = self.request.wrapping_add(1);
        self.expanded.clear();
        self.sources = false;
        self.work_open = false;
        self.broken_link = false;
        Some(if self.course_visible(id, day) {
            (Action::Course(id), self.list_scroll)
        } else {
            (Action::Filter(self.filter), 0.)
        })
    }

    fn finish(&mut self, result: Result<Arc<Book>, ()>) {
        if self.reading.finish() {
            self.dirty = self.open;
            return;
        }
        if !self.open {
            return;
        }
        self.read_failed = result.is_err();
        self.book = result.ok();
        if self
            .selected
            .is_some_and(|id| self.book.as_ref().and_then(|b| b.get(id)).is_none())
        {
            self.selected = None;
            self.expanded.clear();
            self.sources = false;
            self.work_open = false;
            self.request = self.request.wrapping_add(1);
        }
    }
}

impl App {
    pub fn refresh_scores(&mut self) -> Task<Message> {
        if self.page != Page::Assessments
            || !self.scores.open
            || self.selected.is_some()
            || !self.scores.dirty
            || (self.syncing() && self.scores.book.is_some())
        {
            return Task::none();
        }
        self.scores.dirty = false;
        if !self.scores.reading.request() {
            return Task::none();
        }
        background(
            || {
                Book::parse(&bridge::local_read(&["scores"])?)
                    .map(Arc::new)
                    .map_err(str::to_owned)
            },
            |result| Message::Scores(Action::Loaded(result.map_err(|_| ()))),
        )
    }

    pub fn score_action(&mut self, action: Action) -> Task<Message> {
        if let Action::Loaded(result) = action {
            self.scores.finish(result);
            return self.refresh_scores();
        }
        if self.page != Page::Assessments || self.selected.is_some() {
            return Task::none();
        }
        if !self.scores.open {
            if !matches!(action, Action::Show) {
                return Task::none();
            }
            self.scores.open = true;
            self.scores.schedule_scroll = self.scroll.get();
            self.scores.dirty = true;
            return Task::batch([
                Self::scroll_to(0.),
                keyboard::focus(Action::Back.key()),
                self.refresh_scores(),
            ]);
        }
        match action {
            Action::Back => {
                if let Some((focus, scroll)) = self.scores.leave_course(&self.data) {
                    return Task::batch([Self::scroll_to(scroll), keyboard::focus(focus.key())]);
                }
                let scroll = self.scores.schedule_scroll;
                self.scores.leave();
                return Task::batch([
                    Self::scroll_to(scroll),
                    keyboard::focus(Action::Show.key()),
                    self.update_display_clock(),
                ]);
            }
            Action::Retry => {
                self.scores.dirty = true;
                return self.refresh_scores();
            }
            Action::Refresh => return self.start_import(SyncRun::scores()),
            Action::Filter(filter) if self.scores.selected.is_none() => {
                self.scores.filter = filter;
                return Task::batch([Self::scroll_to(0.), keyboard::focus(action.key())]);
            }
            Action::Course(id)
                if self.scores.selected.is_none() && self.scores.course_visible(id, &self.data) =>
            {
                self.scores.list_scroll = self.scroll.get();
                self.scores.selected = Some(id);
                self.scores.work_open = matches!(
                    self.scores.filter,
                    CourseFilter::Upcoming | CourseFilter::Overdue
                );
                self.scores.broken_link = false;
                return Task::batch([Self::scroll_to(0.), keyboard::focus(Action::Back.key())]);
            }
            Action::ShowWork if self.scores.selected.is_some() => {
                self.scores.work_open = !self.scores.work_open;
                return keyboard::focus(action.key());
            }
            Action::ShowSources => {
                self.scores.sources = !self.scores.sources;
                return keyboard::focus(action.key());
            }
            Action::Group(id) => {
                if !self.scores.expanded.remove(&id) {
                    self.scores.expanded.insert(id);
                }
                return keyboard::focus(action.key());
            }
            Action::Record(link) => {
                let (Some(book), Some(id)) = (self.scores.book.clone(), self.scores.selected)
                else {
                    return Task::none();
                };
                self.scores.broken_link = false;
                self.scores.request = self.scores.request.wrapping_add(1);
                let token = self.scores.request;
                return background(
                    move || {
                        let db = schedule::open()?;
                        book.get(id)
                            .and_then(|c| c.record(&db, link))
                            .map(Arc::new)
                            .ok_or_else(String::new)
                    },
                    move |result| Message::Scores(Action::Linked(token, link, result.ok())),
                );
            }
            Action::Linked(token, link, hit) if token == self.scores.request => {
                if let Some(hit) = hit {
                    let mut item = Selection::from_hit(&hit, self.saved.dates.zone);
                    item.return_focus = Action::Record(link).key();
                    return self.open_item(item);
                }
                self.scores.broken_link = true;
                self.scores.dirty = true;
                return Task::batch([Self::scroll_to(0.), self.refresh_scores()]);
            }
            _ => {}
        }
        Task::none()
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    fn results() -> Arc<Book> {
        Arc::new(Book::parse(br#"{"courses":[{"id":11,"title":"A","course_blocked":true},{"id":22,"title":"B"}]}"#).unwrap())
    }

    #[test]
    fn returning_from_a_course_after_its_last_deadline_leaves_the_filter_in_place() {
        let mut s = Screen {
            open: true,
            book: Some(results()),
            filter: CourseFilter::Upcoming,
            selected: Some(11),
            work_open: true,
            sources: true,
            list_scroll: 80.,
            ..Screen::default()
        };
        let day = schedule::Schedule::default();
        let (focus, scroll) = s.leave_course(&day).unwrap();
        assert!(matches!(focus, Action::Filter(CourseFilter::Upcoming)));
        assert_eq!(scroll, 0.);
        assert_eq!(s.filter, CourseFilter::Upcoming);
        assert!(!s.work_open && !s.sources);
        assert!(s.selected.is_none());

        s.filter = CourseFilter::Blocked;
        s.selected = Some(11);
        let (focus, scroll) = s.leave_course(&day).unwrap();
        assert!(matches!(focus, Action::Course(11)));
        assert_eq!(scroll, 80.);
        assert!(s.leave_course(&day).is_none());
    }

    #[test]
    fn closing_scores_forgets_private_grades_and_does_not_apply_a_late_result() {
        let mut state = Screen {
            open: true,
            book: Some(results()),
            selected: Some(11),
            ..Screen::default()
        };
        state.expanded.insert(301);
        assert!(state.reading.request());
        state.leave();
        assert!(!state.open);
        assert!(state.book.is_none());
        assert!(state.expanded.is_empty());
        state.finish(Ok(results()));
        assert!(state.book.is_none());
        assert!(!state.reading.active());
    }

    #[test]
    fn a_new_snapshot_keeps_stable_selection_and_an_absent_course_returns_to_list() {
        let mut s = Screen {
            open: true,
            selected: Some(11),
            work_open: true,
            ..Screen::default()
        };
        s.expanded.insert(5);
        assert!(s.reading.request());
        assert!(!s.reading.request());
        s.finish(Err(()));
        assert!(s.dirty);
        assert!(!s.read_failed);
        assert!(s.reading.request());
        s.finish(Ok(results()));
        assert_eq!(s.selected, Some(11));
        assert!(s.work_open);
        assert!(s.expanded.contains(&5));
        assert!(s.reading.request());
        s.finish(Ok(Arc::new(Book { courses: vec![] })));
        assert_eq!(s.selected, None);
        assert!(!s.work_open);
        assert!(s.expanded.is_empty());
    }
}
