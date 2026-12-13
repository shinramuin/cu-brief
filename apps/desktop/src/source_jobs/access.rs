//! Access probes and imports can overlap. A slower response from a probe
//! started before a confirmed session failure cannot restore access.
use crate::refresh::RefreshState;
use chrono::Duration;
use cu_brief_desktop::schedule::Moment;
use cu_brief_desktop::setup::SERVICES;
use cu_brief_desktop::sign_in::{Progress, Stage};
use cu_brief_desktop::sync_progress::{Phase, ProgressEvent, SyncRun};
use serde_json::Value;
use std::collections::BTreeSet;

#[cfg(test)]
mod tests;

#[derive(Default)]
pub(crate) struct AccessChecks {
    pub values: Value,
    pub checked_at: String,
    pub error: Option<String>,
    pending: RefreshState,
    expired_since_request: BTreeSet<String>,
}

impl AccessChecks {
    pub fn status(&self, key: &str) -> Option<&str> {
        self.values.get(key).and_then(Value::as_str)
    }

    pub fn verified(&self, key: &str) -> bool {
        self.status(key) == Some("ok")
    }

    pub fn active(&self) -> bool {
        self.pending.active()
    }

    /// Only a recent independent probe can be reused. The import itself
    /// neither confirms an identity nor advances the access timestamp.
    pub(super) fn needs_check_after(&self, run: &SyncRun, now: Moment) -> bool {
        if !run.recheck_access() {
            return false;
        }
        let Ok(at) = Moment::parse_from_rfc3339(&self.checked_at) else {
            return true;
        };
        if self.error.is_some() || now < at || now - at >= Duration::minutes(2) || !run.planned {
            return true;
        }
        SERVICES.into_iter().any(|key| {
            let Some(source) = run.get(key) else {
                return self.status(key) != Some("missing");
            };
            let known =
                self.verified(key) || (key == "yandex" && self.status(key) == Some("alternate"));
            !known || source.session_expired || !matches!(source.phase, Phase::Done | Phase::Busy)
        })
    }

    /// Sign-in checks the same read endpoints as check-connections. Replace
    /// the group only if this run accounted for all four services.
    pub(super) fn accept_signin(&mut self, login: &Progress, at: String) -> bool {
        if self.active() {
            return false;
        }
        let mut states = Value::default();
        for key in SERVICES {
            let status = match login.status(key) {
                Some(Stage::Verified | Stage::Reused) => "ok",
                Some(Stage::Alternate) if key == "yandex" => "alternate",
                _ => return false,
            };
            states[key] = status.into();
        }
        self.expired_since_request.clear();
        self.values = states;
        self.checked_at = at;
        self.error = None;
        true
    }

    pub(super) fn request(&mut self) -> bool {
        if !self.pending.request() {
            return false;
        }
        self.expired_since_request.clear();
        self.error = None;
        true
    }

    pub(super) fn observe(&mut self, run: &mut SyncRun, event: ProgressEvent) {
        // Only accept the first transition to an expired state. Ignore
        // duplicate reports after the user has completed a newer check.
        let candidate = match &event {
            ProgressEvent::Source {
                source,
                sign_in_required: true,
                ..
            } if run.get(source).is_some_and(|s| !s.session_expired) => Some(source.clone()),
            _ => None,
        };
        run.apply(event);
        if let Some(key) = candidate.filter(|k| run.get(k).is_some_and(|s| s.session_expired)) {
            self.values[&key] = Value::String("signin".into());
            if self.active() {
                self.expired_since_request.insert(key);
            }
        }
    }

    /// True asks the coordinator to start the one coalesced follow-up.
    pub(super) fn finish(&mut self, result: Result<Value, String>, at: String) -> bool {
        if self.pending.finish() {
            return true;
        }
        let result = result.and_then(|v| {
            if v.is_object() {
                Ok(v)
            } else {
                Err("Не удалось прочитать ответ CU Brief CLI.".into())
            }
        });
        match result {
            Ok(mut states) => {
                for key in &self.expired_since_request {
                    states[key] = Value::String("signin".into());
                }
                self.values = states;
                self.checked_at = at;
            }
            Err(error) => {
                // A failed probe cannot confirm access or fix an expired login.
                self.checked_at.clear();
                if let Some(states) = self.values.as_object_mut() {
                    states.retain(|_, state| state == "signin");
                }
                self.error = Some(error);
            }
        }
        false
    }
}
