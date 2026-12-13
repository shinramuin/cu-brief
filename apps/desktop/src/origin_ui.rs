//! A single detour from a saved file to its parent, with a way back to
//! precisely the same file and search page. No open-ended navigation stack.
use crate::{
    background,
    entry::{Detail, Selection},
    keyboard, schedule, App, Message,
};
use cu_brief_desktop::search::Hit;
use iced::Task;
use std::sync::Arc;

#[derive(Default)]
pub struct Navigation {
    pub loading: bool,
    pub unavailable: bool,
    previous: Option<FilePage>,
}

struct FilePage {
    selection: Selection,
    detail: Arc<Detail>,
    scroll: f32,
    expanded: bool,
}

impl Navigation {
    pub fn from_file(&self) -> bool {
        self.previous.is_some()
    }

    pub fn reset_request(&mut self) {
        self.loading = false;
        self.unavailable = false;
    }
}

impl App {
    pub fn open_origin(&mut self) -> Task<Message> {
        if self.origin.loading || self.origin.from_file() || self.reader.is_some() {
            return Task::none();
        }
        let Some(link) = self
            .entry
            .as_ref()
            .and_then(|d| d.as_ref().ok())
            .and_then(|d| d.origin.clone())
        else {
            return Task::none();
        };
        self.origin.loading = true;
        self.origin.unavailable = false;
        let request = self.entry_request;
        background(
            move || {
                Ok(schedule::open()
                    .ok()
                    .and_then(|db| link.resolve(&db))
                    .map(Arc::new))
            },
            move |result| Message::OriginLoaded(request, result.ok().flatten()),
        )
    }

    pub fn origin_loaded(&mut self, request: u64, hit: Option<Arc<Hit>>) -> Task<Message> {
        if self.entry_request != request || !self.origin.loading {
            return Task::none();
        }
        self.origin.loading = false;
        if self.reader.is_some() || self.selected.is_none() {
            return Task::none();
        }
        let Some(hit) = hit else {
            self.origin.unavailable = true;
            return Task::none();
        };
        let Some(Ok(detail)) = self.entry.as_ref() else {
            return Task::none();
        };
        let Some(selection) = self.selected.take() else {
            return Task::none();
        };
        self.origin.previous = Some(FilePage {
            selection,
            detail: detail.clone(),
            scroll: self.scroll.get(),
            expanded: self.record_details,
        });
        self.show_item(Selection::from_hit(&hit, self.saved.dates.zone))
    }

    pub fn back_to_file(&mut self) -> Task<Message> {
        let Some(previous) = self.origin.previous.take() else {
            return Task::none();
        };
        self.meetings.clear();
        let id = previous.selection.id;
        self.selected = Some(previous.selection);
        self.entry = Some(Ok(previous.detail));
        self.record_details = previous.expanded;
        self.lesson_notes.clear();
        self.file_options = None;
        self.show_mail_text = false;
        self.show_earlier_files = false;
        let refresh = if self.search_dirty {
            self.read_entry(id)
        } else {
            Task::none()
        };
        Task::batch([
            Self::scroll_to(previous.scroll),
            keyboard::focus(Message::OpenOrigin.focus_key()),
            refresh,
        ])
    }
}
