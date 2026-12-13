//! First-run decisions from confirmed local history and the existing access checks.
use crate::{schedule::Schedule, snapshots::LoadError, sync_progress::History};
use serde_json::Value;

pub const SERVICES: [&str; 4] = ["lms", "yandex", "time", "mail"];

pub fn can_check_day(access: &Value) -> bool {
    access["lms"] == "ok" && matches!(access["yandex"].as_str(), Some("ok" | "alternate"))
}

pub fn needs_setup(loaded: bool, error: Option<&LoadError>, data: &Schedule) -> bool {
    match error {
        Some(LoadError::Missing) => !loaded,
        Some(_) => false,
        None => loaded && data.needs_setup,
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Step {
    SignIn,
    Reconnect,
    Unlock,
    Storage,
    Check,
    ChooseMode,
    Import,
}

impl Step {
    pub fn next(access: &Value, mode: History) -> Self {
        let states = SERVICES.map(|key| access.get(key).and_then(Value::as_str));
        if states.iter().any(|s| matches!(s, Some("ok" | "alternate"))) {
            if mode == History::Saved {
                Self::ChooseMode
            } else {
                Self::Import
            }
        } else if states.contains(&Some("store")) {
            Self::Storage
        } else if states.contains(&Some("keyring")) {
            Self::Unlock
        } else if !states
            .iter()
            .all(|s| matches!(s, Some("signin" | "missing")))
        {
            // A network or keyring problem cannot prove a session expired.
            Self::Check
        } else if states.contains(&Some("signin")) {
            Self::Reconnect
        } else {
            Self::SignIn
        }
    }

    pub fn can_connect(access: &Value) -> bool {
        SERVICES.iter().any(|key| {
            matches!(
                access.get(key).and_then(Value::as_str),
                Some("missing" | "signin")
            )
        })
    }
}
