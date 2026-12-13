//! One local discussion inside an archive entry. Only the expanded message
//! needs a second detail request, and paging never touches the Time API.

use crate::{background, bridge, entry, keyboard, App, Message};
use iced::Task;
use serde::Deserialize;
use std::sync::Arc;

mod nearby;
pub use nearby::Step;
use nearby::{NearRequest, Neighbours, Target};

#[derive(Debug, Deserialize)]
pub struct Page {
    pub record_id: i64,
    pub anchor_id: i64,
    pub root: Option<Post>,
    pub replies: Vec<Post>,
    pub total: usize,
    pub offset: usize,
    pub limit: usize,
    pub anchor_offset: usize,
    pub incomplete: bool,
}

#[derive(Debug, Deserialize)]
pub struct Post {
    pub id: i64,
    #[serde(default)]
    pub reply: bool,
    pub author: String,
    pub own: bool,
    pub published: String,
    pub url: String,
    pub preview: String,
    pub truncated: bool,
    pub file_count: usize,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Request {
    ticket: u64,
    record: i64,
    offset: usize,
    limit: usize,
}

impl Request {
    fn run(self) -> Result<Arc<Page>, String> {
        let output = bridge::local_read(&[
            "time-thread",
            &self.record.to_string(),
            "--offset",
            &self.offset.to_string(),
            "--limit",
            &self.limit.to_string(),
        ])?;
        serde_json::from_slice(&output).map_err(|_| "Discussion unavailable".into())
    }
}

#[derive(Debug, Clone)]
pub enum Action {
    Toggle,
    SwitchView,
    Nearby(Step),
    NearbyLoaded(NearRequest, Result<Arc<Neighbours>, String>),
    Post(i64),
    Page(usize),
    PageLoaded(Request, Result<Arc<Page>, String>),
    PostLoaded(u64, i64, Result<Arc<entry::Detail>, String>),
}

impl Action {
    pub fn key(&self) -> String {
        match self {
            Self::Post(id) => format!("discussion-post-{id}"),
            Self::Page(offset) => format!("discussion-page-{offset}"),
            Self::SwitchView => "discussion-switch".into(),
            Self::Nearby(step) => format!("discussion-nearby-{step:?}"),
            _ => "discussion".into(),
        }
    }
}

#[derive(Default)]
pub struct State {
    pub open: bool,
    pub current: Option<Arc<Page>>,
    pub in_chat: bool,
    pub neighbours: Option<Arc<Neighbours>>,
    target: Option<Target>,
    nearby_request: Option<NearRequest>,
    pub expanded: Option<i64>,
    pub detail: Option<Result<Arc<entry::Detail>, String>>,
    pub page_error: bool,
    request: Option<Request>,
    ticket: u64,
}

impl State {
    pub fn reset(&mut self, current: Option<Arc<Page>>) {
        *self = Self {
            open: current.is_some(),
            current,
            ticket: self.ticket.wrapping_add(1),
            ..Self::default()
        };
    }

    pub fn busy(&self) -> bool {
        self.request.is_some() || self.nearby_request.is_some()
    }

    fn clear_active(&mut self) {
        self.ticket = self.ticket.wrapping_add(1);
        self.detail = None;
        self.expanded = None;
        self.page_error = false;
        self.request = None;
        self.nearby_request = None;
        self.neighbours = None;
    }

    fn toggle(&mut self) {
        self.clear_active();
        self.open = !self.open && (self.current.is_some() || self.target.is_some());
    }

    fn toggle_post(&mut self, id: i64) -> Option<u64> {
        if !self.open || self.busy() {
            return None;
        }
        let visible = if self.in_chat {
            let page = self.neighbours.as_ref()?;
            id != page.record_id && page.posts.iter().any(|p| p.id == id)
        } else {
            let page = self.current.as_ref()?;
            id != page.record_id && page.root.iter().chain(&page.replies).any(|p| p.id == id)
        };
        if !visible {
            return None;
        }
        self.ticket = self.ticket.wrapping_add(1);
        self.detail = None;
        self.expanded = (self.expanded != Some(id)).then_some(id);
        self.expanded.map(|_| self.ticket)
    }

    fn finish_post(&mut self, ticket: u64, id: i64, response: Result<Arc<entry::Detail>, String>) {
        if ticket == self.ticket && self.expanded == Some(id) {
            self.detail = Some(response);
        }
    }

    fn begin_page(&mut self, offset: usize) -> Option<Request> {
        let page = self.current.as_deref()?;
        if self.in_chat
            || !self.open
            || self.busy()
            || offset == page.offset
            || offset >= page.total
        {
            return None;
        }
        self.ticket = self.ticket.wrapping_add(1);
        self.detail = None;
        self.expanded = None;
        self.page_error = false;
        let request = Request {
            ticket: self.ticket,
            record: page.record_id,
            offset,
            limit: page.limit,
        };
        self.request = Some(request);
        Some(request)
    }

    fn finish_page(&mut self, request: Request, response: Result<Arc<Page>, String>) {
        if self.request != Some(request) {
            return;
        }
        self.request = None;
        match response {
            Ok(page)
                if page.record_id == request.record
                    && page.offset == request.offset
                    && page.offset < page.total
                    && page.replies.len() == (page.total - page.offset).min(request.limit)
                    && page.limit == request.limit =>
            {
                self.current = Some(page);
            }
            _ => self.page_error = true,
        }
    }
}

impl App {
    pub fn discussion_action(&mut self, action: Action) -> Task<Message> {
        let state = &mut self.discussion;
        match action {
            Action::Toggle | Action::SwitchView | Action::Nearby(_) => {
                let focus = match action {
                    Action::SwitchView => Action::SwitchView,
                    _ => Action::Toggle,
                };
                let step = match action {
                    Action::Nearby(step) => step,
                    Action::SwitchView => {
                        state.switch_view();
                        Step::Center
                    }
                    _ => {
                        state.toggle();
                        Step::Center
                    }
                };
                let focus = keyboard::focus(focus.key()).chain(keyboard::reveal());
                if let Some(req) = state.begin_nearby(step) {
                    return Task::batch([
                        focus,
                        background(
                            move || req.run(),
                            move |result| Message::Discussion(Action::NearbyLoaded(req, result)),
                        ),
                    ]);
                }
                return focus;
            }
            Action::NearbyLoaded(req, response) => state.finish_nearby(req, response),
            Action::Page(offset) => {
                if let Some(req) = state.begin_page(offset) {
                    return Task::batch([
                        keyboard::focus(Action::Toggle.key()).chain(keyboard::reveal()),
                        background(
                            move || req.run(),
                            move |r| Message::Discussion(Action::PageLoaded(req, r)),
                        ),
                    ]);
                }
            }
            Action::PageLoaded(req, response) => state.finish_page(req, response),
            Action::Post(id) => {
                let focus = keyboard::focus(Action::Post(id).key()).chain(keyboard::reveal());
                if let Some(ticket) = state.toggle_post(id) {
                    return Task::batch([
                        focus,
                        background(
                            move || entry::load(id, None).map(Arc::new),
                            move |r| Message::Discussion(Action::PostLoaded(ticket, id, r)),
                        ),
                    ]);
                }
                return focus;
            }
            Action::PostLoaded(ticket, id, response) => state.finish_post(ticket, id, response),
        }
        Task::none()
    }
}

#[cfg(test)]
mod tests;
