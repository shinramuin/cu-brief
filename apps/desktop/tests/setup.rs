use cu_brief_desktop::{
    schedule::Schedule,
    setup::{needs_setup, Step},
    snapshots::LoadError,
    sync_progress::History,
};
use serde_json::{json, Value};

#[test]
fn first_run_is_distinct_from_loading_and_losing_access_to_a_database() {
    let mut data = Schedule::default();
    assert!(!needs_setup(false, None, &data));
    assert!(needs_setup(false, Some(&LoadError::Missing), &data));
    assert!(!needs_setup(true, Some(&LoadError::Missing), &data));
    assert!(!needs_setup(
        false,
        Some(&LoadError::Unreadable("database locked".into())),
        &data
    ));
    data.needs_setup = true;
    assert!(needs_setup(true, None, &data));
    assert!(!needs_setup(
        true,
        Some(&LoadError::Unreadable("corrupt".into())),
        &data
    ));
}

#[test]
fn initial_actions_are_based_on_verified_access_and_import_mode() {
    let state = |v: &str| json!({"lms":v,"time":v,"mail":v,"yandex":v});
    assert_eq!(Step::next(&state("missing"), History::New), Step::SignIn);
    assert_eq!(Step::next(&state("signin"), History::New), Step::Reconnect);
    assert_eq!(
        Step::next(&state("unavailable"), History::Full),
        Step::Check
    );
    assert_eq!(Step::next(&Value::Null, History::New), Step::Check);
    assert_eq!(Step::next(&state("keyring"), History::New), Step::Unlock);
    assert_eq!(Step::next(&state("ok"), History::Saved), Step::ChooseMode);
    assert_eq!(Step::next(&state("ok"), History::New), Step::Import);
    let mut access = state("missing");
    access["lms"] = json!("ok");
    assert_eq!(Step::next(&access, History::Full), Step::Import);
    assert!(Step::can_connect(&access));
    access["lms"] = json!("unavailable");
    assert_eq!(Step::next(&access, History::New), Step::Check);
    access["yandex"] = json!("alternate");
    assert_eq!(Step::next(&access, History::New), Step::Import);
    assert!(!Step::can_connect(&state("ok")));
    assert!(!Step::can_connect(&state("unavailable")));
}

#[test]
fn quick_day_requires_both_services_and_supports_calendar_feeds() {
    use cu_brief_desktop::setup::can_check_day;
    assert!(!can_check_day(&Value::Null));
    for s in ["unavailable", "signin", "missing", "keyring", "store"] {
        assert!(!can_check_day(&json!({"lms":s,"yandex":"ok"})));
        assert!(!can_check_day(&json!({"lms":"ok","yandex":s})));
    }
    assert!(can_check_day(&json!({"lms":"ok","yandex":"ok"})));
    assert!(can_check_day(&json!({"lms":"ok","yandex":"alternate"})));
}
