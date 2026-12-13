use cu_brief_desktop::{
    preferences::Language::{En, Ru},
    setup::Step,
    sign_in::{Event, Progress, Stage},
    sync_progress::History,
};
use serde_json::json;

fn event(service: &str, stage: &str) -> Event {
    serde_json::from_value(json!({"source": service, "stage": stage})).unwrap()
}

#[test]
fn the_desktop_accepts_only_cu_stage_identifiers() {
    for data in [
        json!({"source":"handlog","stage":"browser"}),
        json!({"source":"mail","stage":"redirect to private URL"}),
        json!({"source":"yandex","stage":"verified","data":{"extra":"hidden"}}),
        json!({"source":"time","message":"provider response"}),
    ] {
        assert!(serde_json::from_value::<Event>(data).is_err());
    }
}

#[test]
fn checking_activity_follows_remaining_services_when_probes_finish_out_of_order() {
    let mut progress = Progress::default();
    progress.begin();
    for service in ["lms", "time", "mail"] {
        progress.apply(event(service, "checking"));
    }
    progress.apply(event("mail", "reused"));
    assert!(progress.activity(En).unwrap().contains('2'));
    assert!(progress.activity(Ru).unwrap().contains('2'));
    progress.apply(event("time", "needed"));
    assert!(progress.activity(En).unwrap().contains("LMS"));
    assert!(progress.activity(Ru).unwrap().contains("LMS"));
    progress.apply(event("lms", "reused"));
    progress.apply(event("time", "browser"));
    assert!(progress.awaiting_browser());
    assert!(progress.activity(En).unwrap().contains("Time"));
}

#[test]
fn alongside_an_outage_only_the_missing_service_is_awaiting_confirmation() {
    let mut progress = Progress::default();
    assert!(!progress.running());
    progress.begin();
    for (key, stage) in [
        ("lms", "checking"),
        ("lms", "reused"),
        ("time", "unavailable"),
        ("mail", "needed"),
        ("yandex", "alternate"),
        ("mail", "browser"),
        ("mail", "waiting"),
    ] {
        progress.apply(event(key, stage));
    }
    assert!(progress.running());
    assert_eq!(progress.status("lms"), Some(Stage::Reused));
    assert_eq!(progress.status("yandex"), Some(Stage::Alternate));
    assert_eq!(progress.status("mail"), Some(Stage::Waiting));
    assert_eq!(progress.status("handlog"), None);
    assert!(progress.activity(En).unwrap().contains("Yandex Mail"));
    assert!(progress.activity(Ru).unwrap().contains("Яндекс Почта"));
    assert!(progress.issue(Ru).is_none());
    progress.apply(event("mail", "verified"));
    progress.finish();
    assert!(!progress.running());
    assert!(progress.activity(En).is_none());
    assert_eq!(progress.status("lms"), None);
    assert!(progress.issue(En).unwrap().contains("Time"));
    progress.begin();
    assert!(progress.status("mail").is_none());
    progress.apply(event("time", "reused"));
    progress.finish();
    assert!(progress.issue(En).is_none());
}

#[test]
fn browser_and_keyring_issues_have_distinct_guidance_and_can_clear() {
    let mut p = Progress::default();
    let mut labels = std::collections::BTreeSet::new();
    for stage in [
        "store",
        "keyring",
        "closed",
        "timeout",
        "runtime",
        "failed",
        "navigation",
        "unavailable",
    ] {
        p.begin();
        p.apply(event("mail", stage));
        p.finish();
        let english = p.issue(En).unwrap();
        assert_ne!(p.issue(Ru).unwrap(), english);
        assert!(labels.insert(english));
        p.clear();
        assert!(p.issue(Ru).is_none());
    }
    let status = json!({"lms":"store","mail":"store","yandex":"store","time":"store"});
    assert_eq!(Step::next(&status, History::New), Step::Storage);
}
