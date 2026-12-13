//! Coordinate native import, sign-in and connection-check lifetimes.
mod access;

use crate::{background, bridge, now, App, Message, Page};
pub(super) use access::AccessChecks;
use cu_brief_desktop::sync_progress::{uses_cu_account, ProgressEvent, SyncRun};
use iced::Task;
use serde_json::Value;
use std::time::Instant;

fn reported<T: serde::de::DeserializeOwned + Send + 'static>(
    args: Vec<String>,
    control: Option<bridge::ImportInput>,
    event: fn(T) -> Message,
    finished: fn(Result<(), String>) -> Message,
) -> Task<Message> {
    let (send, receive) = iced::futures::channel::mpsc::unbounded();
    std::thread::spawn(move || {
        let result = bridge::reported(args, control, |progress| {
            let _ = send.unbounded_send(event(progress));
        });
        let _ = send.unbounded_send(finished(result));
    });
    Task::stream(receive)
}

impl App {
    pub(super) fn syncing(&self) -> bool {
        self.sync.as_ref().is_some_and(|run| run.result.is_none())
    }
    pub(super) fn check(&mut self) -> Task<Message> {
        if !self.connections.request() {
            return Task::none();
        }
        background(|| bridge::json(&["check-connections"]), Message::Checked)
    }

    pub(super) fn checked(&mut self, result: Result<Value, String>) -> Task<Message> {
        if self.connections.finish(result, now().to_rfc3339()) {
            return self.check();
        }
        Task::none()
    }

    pub(super) fn connect(&mut self, key: &'static str) -> Task<Message> {
        if self.login.running()
            || self.connections.active()
            || self.syncing()
            || (key != "account" && !uses_cu_account(key))
        {
            return Task::none();
        }
        self.login.begin();
        self.notice.clear();
        reported(
            vec!["connect".into(), key.into(), "--progress-json".into()],
            None,
            Message::Connecting,
            Message::Connected,
        )
    }

    pub(super) fn connected(&mut self, result: Result<(), String>) -> Task<Message> {
        let checked = result.is_ok()
            && self
                .connections
                .accept_signin(&self.login, now().to_rfc3339());
        self.login.finish();
        if let Err(e) = result {
            if self.login.issue(self.language()).is_none() {
                self.notice = e;
            }
        }
        if checked {
            self.reload()
        } else {
            Task::batch([self.reload(), self.check()])
        }
    }

    pub(super) fn start_import(&mut self, run: SyncRun) -> Task<Message> {
        if self
            .sync
            .as_ref()
            .is_some_and(|last| !last.accepts_refresh(run.started))
            || self.login.running()
        {
            return Task::none();
        }
        self.menu = None;
        let args = run.arguments(self.saved.sync);
        self.sync = Some(run);
        self.notice.clear();
        self.login.clear();
        self.import_input = bridge::ImportInput::default();
        reported(
            args,
            Some(self.import_input.clone()),
            Message::SyncUpdate,
            Message::SyncFinished,
        )
    }

    pub(super) fn stop_import(&mut self, started: Instant) {
        if let Some(run) = self.sync.as_mut().filter(|run| run.started == started) {
            run.request_stop(|| self.import_input.request());
        }
    }

    pub(super) fn import_progress(&mut self, event: ProgressEvent) {
        if let Some(run) = &mut self.sync {
            self.connections.observe(run, event);
        }
    }

    pub(super) fn finish_import(&mut self, result: Result<(), String>) -> Task<Message> {
        let Some(run) = self.sync.as_mut().filter(|run| run.result.is_none()) else {
            return Task::none();
        };
        run.finish(result);
        self.import_input = Default::default();
        self.search_dirty |= self.page == Page::Archive;
        self.scores.dirty |= self.scores.open;
        let reload_entry = run
            .entry_to_reload()
            .filter(|id| self.selected.as_ref().is_some_and(|s| s.id == *id));
        let check = self.connections.needs_check_after(run, now());
        let mut tasks = vec![self.reload()];
        if let Some(id) = reload_entry {
            tasks.push(self.read_entry(id));
        }
        if check {
            tasks.push(self.check());
        }
        Task::batch(tasks)
    }
}
