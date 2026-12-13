//! Chronological chat navigation. Cursors refer to boundary messages, so a
//! refresh can add records without shifting the next page by a numeric offset.
use super::{bridge, Arc, Deserialize, Post, State};

const LIMIT: usize = 7;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Step {
    Center,
    Earlier,
    Later,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Target {
    record: i64,
    anchor: i64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct NearRequest {
    ticket: u64,
    target: Target,
    step: Step,
    cursor: Option<i64>,
}

#[derive(Debug, Deserialize)]
pub struct Neighbours {
    pub record_id: i64,
    pub anchor_id: i64,
    pub posts: Vec<Post>,
    pub earlier: Option<i64>,
    pub later: Option<i64>,
    limit: usize,
}

impl Neighbours {
    pub fn contains_anchor(&self) -> bool {
        self.posts.iter().any(|p| p.id == self.anchor_id)
    }

    fn matches(&self, req: NearRequest) -> bool {
        self.record_id == req.target.record
            && self.anchor_id == req.target.anchor
            && self.limit == LIMIT
            && (1..=LIMIT).contains(&self.posts.len())
            && self.posts.iter().enumerate().all(|(i, p)| {
                p.id > 0
                    && Some(p.id) != req.cursor
                    && (self.record_id == self.anchor_id || p.id != self.record_id)
                    && self.posts[..i].iter().all(|q| q.id != p.id)
            })
            && self.earlier.is_none_or(|id| self.posts[0].id == id)
            && self
                .later
                .is_none_or(|id| self.posts.last().is_some_and(|p| p.id == id))
            && match req.step {
                Step::Center => self.contains_anchor(),
                Step::Earlier => self.later.is_some(),
                Step::Later => self.earlier.is_some(),
            }
    }
}

impl NearRequest {
    pub(super) fn args(&self) -> Vec<String> {
        let mut args = vec!["time-thread".into(), self.target.record.to_string()];
        args.push(
            match self.step {
                Step::Center => "--nearby",
                Step::Earlier => "--before",
                Step::Later => "--after",
            }
            .into(),
        );
        if let Some(id) = self.cursor {
            args.push(id.to_string());
        }
        args.extend(["--limit".into(), LIMIT.to_string()]);
        args
    }

    pub(super) fn run(self) -> Result<Arc<Neighbours>, String> {
        let args = self.args();
        let data = bridge::local_read(&args.iter().map(String::as_str).collect::<Vec<_>>())?;
        serde_json::from_slice(&data).map_err(|_| "Messages unavailable".into())
    }
}

impl State {
    pub fn offer_nearby(&mut self, record: i64, anchor: Option<i64>) {
        self.target = anchor
            .filter(|&id| id > 0 && record > 0)
            .filter(|&id| {
                self.current
                    .as_ref()
                    .is_none_or(|t| t.record_id == record && t.anchor_id == id)
            })
            .map(|anchor| Target { record, anchor });
        self.in_chat = self.current.is_none() && self.target.is_some();
    }

    pub fn can_switch(&self) -> bool {
        self.target.is_some() && self.current.is_some()
    }

    pub(super) fn switch_view(&mut self) {
        if self.open && self.can_switch() {
            self.clear_active();
            self.in_chat = !self.in_chat;
        }
    }

    pub(super) fn begin_nearby(&mut self, step: Step) -> Option<NearRequest> {
        let target = self.target?;
        if !self.in_chat || !self.open || self.busy() {
            return None;
        }
        let cursor = match step {
            Step::Earlier => Some(self.neighbours.as_ref()?.earlier?),
            Step::Later => Some(self.neighbours.as_ref()?.later?),
            Step::Center => None,
        };
        self.clear_active();
        let req = NearRequest {
            ticket: self.ticket,
            target,
            step,
            cursor,
        };
        self.nearby_request = Some(req);
        Some(req)
    }

    pub(super) fn finish_nearby(
        &mut self,
        req: NearRequest,
        result: Result<Arc<Neighbours>, String>,
    ) {
        if self.nearby_request != Some(req) {
            return;
        }
        self.nearby_request = None;
        self.neighbours = result.ok().filter(|page| page.matches(req));
        self.page_error = self.neighbours.is_none();
    }
}
