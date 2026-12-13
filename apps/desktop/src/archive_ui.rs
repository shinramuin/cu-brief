use crate::{background, bridge, entry::Selection, keyboard, App, Message, Page};
use cu_brief_desktop::catalog::{Choice, Place};
use cu_brief_desktop::search::{
    chats, review::Review, FileType, Period, Query, Results, SearchError,
};
use iced::{advanced::widget::Id, Subscription, Task};

pub const INPUT: &str = "archive-query";

fn row_step(keys: &[String], focused: &Id, down: bool, from_input: bool) -> Option<usize> {
    let at = keys
        .iter()
        .position(|key| Id::new(key.clone()) == *focused)?;
    if from_input && at != 0 {
        return None;
    }
    if down {
        (at + 1 < keys.len()).then_some(at + 1)
    } else {
        at.checked_sub(1)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn arrows_follow_display_order_without_stealing_filter_or_stale_focus() {
        let rows = [
            INPUT.to_owned(),
            Action::Open(92).key(),
            Action::Open(3).key(),
        ];
        let next = |from: &str, down: bool| row_step(&rows, &Id::new(from.to_owned()), down, false);
        assert_eq!(next(INPUT, true), Some(1));
        assert_eq!(next(&rows[1], true), Some(2));
        assert_eq!(next(&rows[1], false), Some(0));
        assert_eq!(next(&rows[2], false), Some(1));
        assert_eq!(next(INPUT, false), None);
        assert_eq!(next(&rows[2], true), None);
        assert_eq!(next(&Action::Files.key(), true), None);
        assert_eq!(next(&Action::Open(28).key(), true), None);
        assert_eq!(row_step(&rows, &Id::new(rows[1].clone()), true, true), None);
        assert_eq!(row_step(&rows[..1], &Id::new(INPUT), true, false), None);
    }
}

#[derive(Clone, Debug)]
pub enum Action {
    Input(String),
    MoveRow(bool),
    Submit,
    Retry,
    Clear,
    Filters,
    ClearFilters,
    Reset,
    Source(Option<&'static str>),
    Course(Choice),
    BrowseChats,
    CloseChats,
    Review,
    CloseReview,
    ReviewHours(u16),
    ReviewSource(&'static str),
    ReviewPage(usize),
    ChatCategory(chats::Category),
    ChatPage(usize),
    Chat(i64),
    FromTime(i64),
    ChatMessages,
    ClearChat,
    Files,
    Formats,
    Format(FileType),
    NameOnly,
    AllFiles,
    Phrase,
    Numbers,
    AddedFirst,
    Broaden,
    Changes,
    Recent,
    Window(Period),
    Offset(usize),
    Open(i64),
    Ready(u64),
    Loaded(u64, Result<Results, SearchError>),
}

impl Action {
    pub fn key(&self) -> String {
        match self {
            Self::Input(_) => INPUT.into(),
            Self::Open(id) => format!("archive-record-{id}"),
            Self::Source(key) => format!("archive-source-{}", key.unwrap_or("all")),
            Self::Window(period) => format!("archive-period-{period:?}"),
            Self::Course(choice) => format!("archive-course-{choice:?}"),
            Self::ChatCategory(category) => format!("archive-chat-type-{category:?}"),
            Self::ChatPage(offset) => format!("archive-chats-{offset}"),
            Self::ReviewHours(hours) => format!("review-hours-{hours}"),
            Self::ReviewSource(key) => format!("review-source-{key}"),
            Self::ReviewPage(offset) => format!("review-page-{offset}"),
            Self::Chat(id) => format!("archive-chat-{id}"),
            Self::Format(kind) => format!("archive-format-{kind:?}"),
            Self::Offset(offset) => format!("archive-page-{offset}"),
            _ => format!("archive-{:?}", std::mem::discriminant(self)),
        }
    }
}

impl App {
    pub fn browse_section(&mut self, id: i64) -> Task<Message> {
        if self.reader.is_some()
            || !self
                .selected
                .as_ref()
                .is_some_and(|s| s.id == id && s.source == "lms")
        {
            return Task::none();
        }
        let Some(section) = self
            .entry
            .as_ref()
            .and_then(|e| e.as_ref().ok())
            .and_then(|d| d.section())
        else {
            return Task::none();
        };
        let mut query = Query::default();
        query.choose(Choice::Select(section));
        if self.page == Page::Archive && self.search.query == query {
            return self.update(Message::CloseItem);
        }
        self.search.query = query;
        self.update(Message::Navigate(Page::Archive))
    }

    fn run_search(&mut self) -> Task<Message> {
        let Some(job) = self.search.begin() else {
            return Task::none();
        };
        let revision = job.revision;
        background(
            move || {
                if let Some(review) = job.query.review {
                    if job.cancelled() {
                        return Ok(Err(SearchError::Unavailable));
                    }
                    let args = review.arguments();
                    return Ok(bridge::local_read(&args.each_ref().map(String::as_str))
                        .map_err(|_| SearchError::Unavailable)
                        .and_then(|bytes| review.decode(&bytes)));
                }
                Ok(job.run())
            },
            move |result| {
                Message::Archive(Action::Loaded(
                    revision,
                    result.unwrap_or(Err(SearchError::Unavailable)),
                ))
            },
        )
    }

    pub fn archive_subscription(&self) -> Subscription<Message> {
        if let Some(revision) = self.search.waiting() {
            iced::time::every(self.search.query.typing_delay())
                .with(revision)
                .map(|(r, _)| Message::Archive(Action::Ready(r)))
        } else {
            Subscription::none()
        }
    }

    pub fn refresh_results(&mut self) -> Task<Message> {
        if !self.search_dirty
            || self.page != Page::Archive
            || self.selected.is_some()
            || self.syncing()
        {
            return Task::none();
        }
        self.search_dirty = false;
        self.search.refresh();
        self.run_search()
    }

    pub fn enter_archive(&mut self) -> Task<Message> {
        self.search_dirty = false;
        self.search.query.picker = None;
        self.search.query.chat_picker = false;
        self.search.query.review = None;
        self.search.invalidate(false);
        Task::batch([keyboard::focus(INPUT.into()), self.run_search()])
    }

    fn review_action(&mut self, action: Action) -> Task<Message> {
        let query = &mut self.search.query;
        let (next, focus) = match (query.review, action) {
            (None, Action::Review) if !query.chat_picker && query.picker.is_none() => {
                (Some(Review::default()), Action::CloseReview)
            }
            (Some(_), Action::CloseReview) => (None, Action::Review),
            (Some(q), Action::ReviewSource(key)) if key != q.source => {
                (Some(q.filter(key)), Action::ReviewSource(key))
            }
            (Some(q), Action::ReviewHours(hours)) if hours != q.hours => {
                (Some(q.window(hours)), Action::ReviewHours(hours))
            }
            (Some(q), Action::ReviewPage(offset)) => {
                (Some(q.page(offset)), Action::ReviewSource(q.source))
            }
            _ => return Task::none(),
        };
        if query.review == next {
            return Task::none();
        }
        // Keep the search, filters, and result offset untouched underneath.
        query.review = next;
        self.search.invalidate(false);
        Task::batch([
            Self::scroll_to(0.),
            keyboard::focus(focus.key()),
            self.run_search(),
        ])
    }

    fn move_row(&mut self, down: bool, from_input: bool) -> Task<Message> {
        if self.menu_return.is_some() || self.search.query.picker.is_some() {
            return Task::none();
        }
        let Some(Ok(page)) = &self.search.results else {
            self.search.queue_first(down);
            return self.run_search();
        };
        let anchor = if self.search.query.review.is_some() {
            Action::CloseReview.key()
        } else {
            INPUT.to_owned()
        };
        let mut keys = vec![anchor];
        if let Some(chats) = page.chats.as_deref() {
            let visible = self.search.directory.page(chats);
            keys.extend(visible.rows.iter().map(|room| Action::Chat(room.id).key()));
        } else {
            keys.extend(page.hits.iter().map(|hit| Action::Open(hit.id).key()));
        }
        keyboard::focused_id().then(move |focused| {
            match row_step(&keys, &focused, down, from_input) {
                Some(0) => Task::batch([Self::scroll_to(0.), keyboard::focus(keys[0].clone())]),
                Some(index) => keyboard::focus(keys[index].clone()).chain(keyboard::reveal()),
                None => Task::none(),
            }
        })
    }

    pub fn archive_action(&mut self, action: Action) -> Task<Message> {
        use Action::*;
        let mut focus = None;
        let mut debounce = false;
        let mut offset = 0;
        match action {
            Loaded(revision, result) => {
                self.search.finish(revision, result);
                if let Some(id) = self.search.take_open() {
                    return self.archive_action(Open(id));
                }
                if self.search.take_first() && self.page == Page::Archive && self.selected.is_none()
                {
                    return self.move_row(true, true);
                }
                return self.run_search();
            }
            Recent => {
                if self.page != Page::Sources || self.selected.is_some() {
                    return Task::none();
                }
                self.search.query = Query {
                    period: Some(Period::Day),
                    ..Query::default()
                };
                return self.update(Message::Navigate(Page::Archive));
            }
            FromTime(id) => {
                if self.reader.is_some()
                    || !self
                        .selected
                        .as_ref()
                        .is_some_and(|s| s.source == "time" && s.id == id)
                {
                    return Task::none();
                }
                let mut query = Query::default();
                query.choose_chat(id);
                self.search.query = query;
                return self.update(Message::Navigate(Page::Archive));
            }
            _ if self.page != Page::Archive || self.selected.is_some() => return Task::none(),
            MoveRow(down) => return self.move_row(down, false),
            Review | CloseReview | ReviewHours(_) | ReviewSource(_) | ReviewPage(_) => {
                return self.review_action(action);
            }
            _ if self.search.query.review.is_some() && !matches!(action, Open(_) | Retry) => {
                return Task::none()
            }
            BrowseChats => {
                self.search.query.chat_picker = true;
                self.search.directory = chats::Directory::default();
                offset = self.search.query.offset;
                focus = Some(INPUT.into());
            }
            CloseChats => {
                self.search.query.chat_picker = false;
                offset = self.search.query.offset;
                focus = Some(BrowseChats.key());
            }
            Input(text) if self.search.query.chat_picker => {
                self.search.queue_first(false);
                self.search.directory.filter = text.chars().take(120).collect();
                self.search.directory.offset = 0;
                return Task::none();
            }
            ChatCategory(category) => {
                self.search.directory.category = category;
                self.search.directory.offset = 0;
                return Task::none();
            }
            ChatPage(start) => {
                self.search.directory.offset = start;
                return Task::batch([Self::scroll_to(0.), keyboard::focus(INPUT.into())]);
            }
            Chat(id) => {
                let Some(chats) = self
                    .search
                    .results
                    .as_ref()
                    .and_then(|result| result.as_ref().ok())
                    .and_then(|page| page.chats.as_deref())
                else {
                    return Task::none();
                };
                if !self.search.query.chat_picker
                    || !self
                        .search
                        .directory
                        .page(chats)
                        .rows
                        .iter()
                        .any(|room| room.id == id)
                {
                    return Task::none();
                }
                self.search.query.choose_chat(id);
                focus = Some(INPUT.into());
            }
            ClearChat => {
                self.search.query.select_source(Some("time"));
                focus = Some(BrowseChats.key());
            }
            ChatMessages => {
                let Some(id) = self.search.query.chat_record else {
                    return Task::none();
                };
                self.search.query = Query::default();
                self.search.query.choose_chat(id);
                focus = Some(INPUT.into());
            }
            Ready(revision) => {
                self.search.ready(revision);
                return self.run_search();
            }
            Open(id) => {
                let Some(hit) = self
                    .search
                    .results
                    .as_ref()
                    .and_then(|result| result.as_ref().ok())
                    .and_then(|page| page.hits.iter().find(|h| h.id == id))
                else {
                    return Task::none();
                };
                let selected = Selection::from_hit(hit, self.saved.dates.zone);
                return self.open_item(selected);
            }
            Input(text) => {
                if self.search.query.text == text {
                    return Task::none();
                }
                debounce = !text.trim().is_empty();
                self.search.query.edit_text(text);
            }
            Clear => {
                self.search.query.edit_text(String::new());
                focus = Some(INPUT.into());
            }
            Filters => {
                self.search.toggle_filters();
                return Task::batch([Self::scroll_to(0.), keyboard::focus(Filters.key())]);
            }
            ClearFilters => {
                self.search.query.clear_filters();
                self.search.filters_open = false;
                focus = Some(INPUT.into());
            }
            Reset => {
                self.search.query = Query::default();
                self.search.filters_open = false;
                focus = Some(INPUT.into());
            }
            Source(source) => self.search.query.select_source(source),
            Files => self.search.query.toggle_files(),
            Formats => {
                if !self.search.query.files_only {
                    return Task::none();
                }
                self.search.toggle_formats();
                let focus = if self.search.formats_open {
                    Format(self.search.query.file_type)
                } else {
                    Formats
                };
                return keyboard::focus(focus.key());
            }
            Format(kind) => {
                if !self.search.formats_open || !self.search.query.files_only {
                    return Task::none();
                }
                self.search.formats_open = false;
                if kind == self.search.query.file_type {
                    return keyboard::focus(Formats.key());
                }
                self.search.query.set_file_type(kind);
                focus = Some(Formats.key());
            }
            NameOnly => {
                if !self.search.query.files_only {
                    return Task::none();
                }
                self.search.query.toggle_name_only();
                focus = Some(NameOnly.key());
            }
            AllFiles => {
                if !self.search.query.files_only {
                    return Task::none();
                }
                self.search.query.set_file_type(FileType::All);
                self.search.query.name_only = false;
                focus = Some(INPUT.into());
            }
            Phrase => self.search.query.toggle_phrase(),
            AddedFirst => {
                if !self.search.query.can_sort() {
                    return Task::none();
                }
                self.search.query.toggle_added_first();
            }
            Numbers => {
                if !self.search.query.has_number_filter() {
                    return Task::none();
                }
                self.search.query.toggle_numbers();
            }
            Broaden => {
                let query = &mut self.search.query;
                if query.phrase {
                    query.toggle_phrase();
                } else if query.has_number_filter() && query.whole_numbers {
                    query.toggle_numbers();
                } else {
                    return Task::none();
                }
                focus = Some(INPUT.into());
            }
            Changes => {
                self.search.query.period =
                    self.search.query.period.is_none().then_some(Period::Day);
            }
            Window(period) => self.search.query.period = Some(period),
            Course(choice) => {
                let query = &mut self.search.query;
                focus = match choice {
                    Choice::Browse(_) => Some(Course(Choice::Close).key()),
                    Choice::Close => {
                        let origin = query
                            .picker
                            .filter(|at| *at == query.within)
                            .unwrap_or(Place::All);
                        Some(Course(Choice::Browse(origin)).key())
                    }
                    Choice::Select(_) => Some(INPUT.into()),
                    Choice::Assignments => None,
                };
                query.choose(choice);
                offset = query.offset;
            }
            Offset(page) => {
                offset = page;
                focus = Some(INPUT.into());
            }
            Submit => {
                self.search.submit();
                if let Some(id) = self.search.take_open() {
                    return self.archive_action(Open(id));
                }
                return self.run_search();
            }
            Retry => offset = self.search.query.offset,
        }
        self.search.query.offset = offset;
        self.search.formats_open = false;
        self.search.invalidate(debounce);
        let input = focus.map_or_else(Task::none, keyboard::focus);
        Task::batch([Self::scroll_to(0.), input, self.run_search()])
    }
}
