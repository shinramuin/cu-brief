//! Native document navigation. Work stays off the UI thread, and a response
//! opened before Back or a mode change cannot overwrite a newer page.
use crate::{background, keyboard, schedule, App, Message};
use cu_brief_desktop::document::{self, Mode, Position, Seek, TextPage, MAX_NEEDLE, PAGE_SIZE};
use iced::Task;
use std::ops::Range;
use std::sync::Arc;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Field {
    Find,
    Page,
}

impl Field {
    pub fn id(self) -> &'static str {
        match self {
            Self::Find => "document-find",
            Self::Page => "document-page",
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub enum Direction {
    Previous,
    Next,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Edge {
    Top,
    Bottom,
}

#[derive(Clone, Debug)]
pub enum Action {
    Readable(i64),
    CopyPage,
    Turn(Direction, Edge),
    Switch(Mode),
    Open(Field),
    Close,
    Input(Field, String),
    Submit(Field),
    Previous,
    ShowMatch,
    Positioned(u64, Option<f32>),
    Loaded(u64, Result<Arc<TextPage>, String>),
}

impl Action {
    pub fn key(&self) -> String {
        match self {
            Self::Readable(id) => format!("readable-{id}"),
            Self::Turn(direction, edge) => format!("reader-{direction:?}-{edge:?}"),
            Self::Switch(mode) => format!("reader-mode-{mode:?}"),
            Self::Input(field, _) => field.id().into(),
            Self::Open(field) => format!("reader-open-{field:?}"),
            Self::Submit(field) => format!("reader-submit-{field:?}"),
            _ => format!("reader-{:?}", std::mem::discriminant(self)),
        }
    }
}

pub struct Reader {
    pub id: i64,
    pub offset: usize,
    pub mode: Mode,
    pub result: Option<Result<Arc<TextPage>, String>>,
    pub return_scroll: f32,
    pub return_focus: String,
    pub field: Option<Field>,
    pub draft: String,
    pub number: String,
    pub busy: bool,
    reveal_on_load: Option<Range<usize>>,
    searched: Option<String>,
}

impl Reader {
    fn new(id: i64, return_scroll: f32, return_focus: String) -> Self {
        Self {
            id,
            return_scroll,
            return_focus,
            offset: 0,
            mode: Mode::Original,
            result: None,
            field: None,
            draft: String::new(),
            number: String::new(),
            busy: false,
            reveal_on_load: None,
            searched: None,
        }
    }

    fn page(&self) -> Option<&TextPage> {
        self.result.as_ref()?.as_ref().ok().map(AsRef::as_ref)
    }

    fn reveal(&self, ui: crate::design::Ui, target: &Range<usize>, revision: u64) -> Task<Message> {
        let Some(page) = self.page() else {
            return Task::none();
        };
        let Some(mark) = crate::entry::page_mark(&page.text, page.offset, target) else {
            return Task::none();
        };
        ui.reveal_passage(&page.text, mark, revision)
    }

    pub fn adjacent(&self, direction: Direction) -> Option<usize> {
        let page = self.page()?;
        match direction {
            Direction::Previous => page.offset.checked_sub(PAGE_SIZE),
            Direction::Next => page
                .offset
                .checked_add(PAGE_SIZE)
                .filter(|n| *n < page.total),
        }
    }

    pub fn copy_text(&self) -> Option<&str> {
        let text = &self.page()?.text;
        (!self.busy && !text.is_empty()).then_some(text)
    }

    pub fn jump_offset(&self) -> Option<usize> {
        let value = self.number.trim();
        if !value.bytes().all(|c| c.is_ascii_digit()) {
            return None;
        }
        value
            .parse::<usize>()
            .ok()?
            .checked_sub(1)?
            .checked_mul(PAGE_SIZE)
            .filter(|offset| self.page().is_some_and(|p| *offset < p.total))
    }

    pub fn has_searched(&self) -> bool {
        self.field == Some(Field::Find)
            && !self.busy
            && self.searched.as_deref() == Some(self.draft.trim())
    }

    pub fn valid_term(&self) -> bool {
        !self.draft.trim().is_empty() && self.draft.trim().chars().count() <= MAX_NEEDLE
    }

    fn search(&mut self, previous: bool) -> Option<Position> {
        if self.busy || !self.valid_term() || self.field != Some(Field::Find) {
            return None;
        }
        let hit = self.page()?.found.as_ref().filter(|_| self.has_searched());
        let seek = match (previous, hit) {
            (true, found) => Seek::Previous(found.map_or(0, |m| m.range.start)),
            (false, Some(found)) => Seek::Next(found.range.start),
            _ => Seek::First,
        };
        let term = self.draft.trim().to_owned();
        self.searched = Some(term.clone());
        self.busy = true;
        Some(Position::Find {
            term,
            seek,
            fallback: self.offset,
        })
    }

    fn accept(&mut self, result: Result<Arc<TextPage>, String>) {
        if self.busy {
            self.busy = false;
            // Keep the visible page when a new term replaced an in-flight
            // search. An access error must still clear it.
            if result.is_ok() && !self.has_searched() {
                self.searched = None;
                return;
            }
        }
        if let Ok(page) = &result {
            self.offset = page.offset;
            self.mode = page.mode;
        } else {
            self.field = None;
        }
        self.result = Some(result);
    }
}

impl App {
    pub fn reader_action(&mut self, action: Action) -> Task<Message> {
        if let Action::Readable(id) = action {
            return self.open_reader(id, 0, Mode::Readable, action.key());
        }
        let ui = self.ui();
        let Some(reader) = self.reader.as_mut() else {
            return Task::none();
        };
        let id = reader.id;
        match action {
            Action::CopyPage => {
                if let Some(text) = reader.copy_text() {
                    return iced::clipboard::write(text.to_owned());
                }
            }
            Action::Turn(direction, _) => {
                if let Some(offset) = reader.adjacent(direction) {
                    return self.reader_page(id, offset);
                }
            }
            Action::Open(field) if reader.page().is_some() => {
                if field == Field::Page && reader.page().is_none_or(|page| page.total <= PAGE_SIZE)
                {
                    return Task::none();
                }
                if reader.field != Some(field) {
                    reader.number.clear();
                    reader.searched = None;
                }
                reader.field = Some(field);
                return Task::batch([Self::scroll_to(0.), keyboard::focus(field.id().into())]);
            }
            Action::Close => {
                if let Some(field) = reader.field.take() {
                    reader.searched = None;
                    return keyboard::focus(Action::Open(field).key()).chain(keyboard::reveal());
                }
            }
            Action::Input(field, value) if reader.field == Some(field) => match field {
                Field::Find => reader.draft = value,
                Field::Page => reader.number = value,
            },
            Action::Submit(Field::Page) if reader.field == Some(Field::Page) => {
                if let Some(offset) = reader.jump_offset() {
                    return self.reader_page(id, offset);
                }
            }
            Action::Submit(Field::Find) | Action::Previous => {
                if let Some(position) = reader.search(matches!(action, Action::Previous)) {
                    let mode = reader.mode;
                    return Task::batch([
                        Self::scroll_to(0.),
                        keyboard::focus(Field::Find.id().into()),
                        self.fetch_text(id, mode, position),
                    ]);
                }
            }
            Action::Switch(mode) => {
                if reader.mode == mode {
                    return keyboard::focus(action.key());
                }
                return self.open_reader(id, 0, mode, action.key());
            }
            Action::ShowMatch if reader.has_searched() => {
                if let Some(hit) = reader.page().and_then(|page| page.found.as_ref()) {
                    return reader.reveal(ui, &hit.range, self.reader_request);
                }
            }
            Action::Positioned(revision, Some(y)) if revision == self.reader_request => {
                return Self::scroll_to(y);
            }
            Action::Loaded(revision, result) if revision == self.reader_request => {
                reader.accept(result);
                if let Some(target) = reader.reveal_on_load.take() {
                    return reader.reveal(ui, &target, revision);
                }
            }
            _ => {}
        }
        Task::none()
    }

    pub fn reader_page(&mut self, id: i64, offset: usize) -> Task<Message> {
        let mode = self
            .reader
            .as_ref()
            .filter(|r| r.id == id)
            .map_or(Mode::Original, |r| r.mode);
        self.open_reader(id, offset, mode, Message::ReadText(id, offset).focus_key())
    }

    pub fn read_match(&mut self) -> Task<Message> {
        let (Some(item), Some(Ok(detail)), None) = (&self.selected, &self.entry, &self.reader)
        else {
            return Task::none();
        };
        let Some(range) = detail.matched.clone() else {
            return Task::none();
        };
        let offset = range.start / PAGE_SIZE * PAGE_SIZE;
        let task = self.open_reader(
            item.id,
            offset,
            Mode::Original,
            Message::ReadMatch.focus_key(),
        );
        if let Some(reader) = self.reader.as_mut() {
            reader.reveal_on_load = Some(range);
        }
        task
    }

    fn open_reader(&mut self, id: i64, offset: usize, mode: Mode, origin: String) -> Task<Message> {
        if self.selected.is_none() {
            return Task::none();
        }
        let reader = self
            .reader
            .get_or_insert_with(|| Reader::new(id, self.scroll.get(), origin));
        if reader.id != id {
            return Task::none();
        }
        reader.offset = offset;
        reader.mode = mode;
        reader.result = None;
        reader.field = None;
        reader.busy = false;
        reader.reveal_on_load = None;
        reader.searched = None;
        Task::batch([
            Self::scroll_to(0.),
            keyboard::focus(Message::BackToEntry.focus_key()),
            self.fetch_text(id, mode, Position::Page(offset)),
        ])
    }

    fn fetch_text(&mut self, id: i64, mode: Mode, position: Position) -> Task<Message> {
        self.reader_request = self.reader_request.wrapping_add(1);
        let token = self.reader_request;
        background(
            move || document::read(&schedule::open()?, id, mode, position).map(Arc::new),
            move |r| Message::Reader(Action::Loaded(token, r)),
        )
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use document::PAGE_SIZE;

    fn reader() -> Reader {
        let mut r = Reader::new(1, 0., String::new());
        r.result = Some(Ok(Arc::new(TextPage {
            title: "Page".to_owned(),
            text: "sample".to_owned(),
            total: PAGE_SIZE * 2 + 1,
            mode: Mode::Original,
            offset: 0,
            can_switch: false,
            found: None,
        })));
        r
    }

    #[test]
    fn document_controls_are_bounded_by_the_current_visible_page() {
        let mut r = reader();
        assert_eq!(r.adjacent(Direction::Previous), None);
        assert_eq!(r.adjacent(Direction::Next), Some(PAGE_SIZE));
        assert_eq!(r.copy_text(), Some("sample"));
        let mut last = r.page().unwrap().clone();
        last.offset = 2 * PAGE_SIZE;
        last.text = "я".into();
        r.accept(Ok(Arc::new(last)));
        assert_eq!(r.adjacent(Direction::Next), None);
        assert_eq!(r.adjacent(Direction::Previous), Some(PAGE_SIZE));
        assert_eq!(r.copy_text(), Some("я"));
        r.busy = true;
        assert!(r.copy_text().is_none());
        r.accept(Err("removed".into()));
        assert!(r.copy_text().is_none());
        assert!(r.adjacent(Direction::Previous).is_none());
        assert_ne!(
            Action::Turn(Direction::Next, Edge::Top).key(),
            Action::Turn(Direction::Next, Edge::Bottom).key()
        );
    }

    #[test]
    fn jump_rejects_bad_page_numbers_and_allows_the_short_last_page() {
        let mut r = reader();
        for input in ["0", "-1", "4", "1.5", "1234567899876543210000", "one", ""] {
            r.number = input.to_owned();
            assert!(r.jump_offset().is_none());
        }
        r.number = " 3 ".into();
        assert_eq!(r.jump_offset(), Some(PAGE_SIZE * 2));
        r.number = "1".into();
        assert_eq!(r.jump_offset(), Some(0));
    }

    #[test]
    fn stale_terms_never_reuse_the_old_find_indicator() {
        let mut r = reader();
        r.field = Some(Field::Find);
        r.draft = "курс".into();
        r.searched = Some("курс".into());
        assert!(r.has_searched());
        r.busy = true;
        assert!(!r.has_searched());
        r.busy = false;
        r.draft = "курс 2".into();
        assert!(!r.has_searched());
        r.draft = "курс".into();
        r.field = None;
        assert!(!r.has_searched());
    }
}
