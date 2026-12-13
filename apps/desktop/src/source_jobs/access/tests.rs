use super::*;
use cu_brief_desktop::sync_progress::{History, SyncRun, STOPPED};
use serde_json::json;

fn progress(statuses: &[(&str, &str)]) -> cu_brief_desktop::sign_in::Progress {
    let mut login = cu_brief_desktop::sign_in::Progress::default();
    login.begin();
    for (service, stage) in statuses {
        login.apply(serde_json::from_value(json!({"source": service, "stage": stage})).unwrap());
    }
    login
}

#[test]
fn complete_signin_can_supply_access_without_a_second_probe() {
    let mut checks = AccessChecks {
        values: json!({"time":"signin"}),
        error: Some("previous failure".into()),
        ..AccessChecks::default()
    };
    let login = progress(&[
        ("lms", "reused"),
        ("mail", "verified"),
        ("yandex", "alternate"),
        ("time", "browser"),
        ("time", "verified"),
    ]);
    assert!(checks.accept_signin(&login, "completed".into()));
    assert!(!checks.active());
    assert!(checks.error.is_none());
    assert_eq!(checks.checked_at, "completed");
    assert_eq!(
        checks.values,
        json!({"lms":"ok", "time":"ok", "mail":"ok", "yandex":"alternate"})
    );
    assert!(checks.request());
    assert!(!checks.accept_signin(&login, "late".into()));
    assert_eq!(checks.checked_at, "completed");
}

#[test]
fn incomplete_or_failed_login_cannot_refresh_an_untested_service() {
    let mut checks = start();
    let prior = checks.values.clone();
    for stage in [
        None,
        Some("waiting"),
        Some("unavailable"),
        Some("closed"),
        Some("alternate"),
    ] {
        let mut events = vec![
            ("time", "reused"),
            ("mail", "verified"),
            ("yandex", "verified"),
        ];
        if let Some(stage) = stage {
            events.push(("lms", stage));
        }
        let login = progress(&events);
        assert!(!checks.accept_signin(&login, "incomplete".into()));
        assert_eq!(checks.values, prior);
        assert_eq!(checks.checked_at, "first");
        assert!(!checks.active());
    }
}

fn start() -> AccessChecks {
    let mut checks = AccessChecks::default();
    assert!(checks.request());
    assert!(!checks.finish(Ok(json!({"lms":"ok", "time":"ok"})), "first".into()));
    checks
}

fn emit(checks: &mut AccessChecks, run: &mut SyncRun, line: &str) {
    checks.observe(run, serde_json::from_str(line).unwrap());
}

const EXPIRED: &str = r#"{"source":"lms","stage":"failed","records":0,"sign_in_required":true}"#;

fn checked_import(phase: &str) -> (AccessChecks, SyncRun) {
    let mut checks = AccessChecks::default();
    assert!(checks.request());
    assert!(!checks.finish(
        Ok(json!({"lms":"ok", "time":"ok", "mail":"missing", "yandex":"alternate"})),
        "2026-12-12T23:59:40+03:00".into()
    ));
    let mut run = SyncRun::default();
    emit(
        &mut checks,
        &mut run,
        r#"{"sources":["lms","time","yandex","handlog"]}"#,
    );
    for (source, stage) in [
        ("time", phase),
        ("lms", "done"),
        ("yandex", "done"),
        ("handlog", "done"),
    ] {
        let line = json!({"source":source, "stage":stage, "records":0});
        emit(&mut checks, &mut run, &line.to_string());
    }
    run.finish(if phase == "done" {
        Ok(())
    } else {
        Err("partial".into())
    });
    (checks, run)
}

#[test]
fn recent_access_survives_quick_sync_without_advancing_its_timestamp() {
    use chrono::Duration;
    for phase in ["done", "busy"] {
        let (mut checks, run) = checked_import(phase);
        let checked = cu_brief_desktop::schedule::moscow(&checks.checked_at).unwrap();
        let recheck =
            |seconds| checks.needs_check_after(&run, checked + Duration::seconds(seconds));
        assert!(recheck(-1));
        assert!(!recheck(0));
        assert!(!recheck(119));
        assert!(recheck(120));
        assert_eq!(checks.checked_at, "2026-12-12T23:59:40+03:00");
        assert!(checks.request(), "manual access check must still start");
    }
}

#[test]
fn incomplete_access_or_a_changed_service_set_still_requires_a_probe() {
    let at = cu_brief_desktop::schedule::moscow("2026-12-12T21:00:00Z").unwrap();
    for phase in ["failed", "partial", "reading"] {
        let (checks, run) = checked_import(phase);
        assert!(checks.needs_check_after(&run, at));
    }
    for (service, state) in [
        ("time", "missing"),
        ("time", "alternate"),
        ("time", "keyring"),
        ("lms", "signin"),
        ("mail", "ok"),
        ("yandex", "unavailable"),
    ] {
        let (mut checks, run) = checked_import("done");
        checks.values[service] = state.into();
        assert!(checks.needs_check_after(&run, at));
    }
    let (mut checks, run) = checked_import("done");
    checks.checked_at.clear();
    assert!(checks.needs_check_after(&run, at));
    assert!(!checks.needs_check_after(&SyncRun::day(), at));
}

#[test]
fn expired_access_wins_over_stale_checks_during_an_import_and_after_stop() {
    let mut checks = start();
    let mut run = SyncRun::default();
    assert!(checks.request());
    emit(&mut checks, &mut run, r#"{"control":"ready"}"#);
    emit(
        &mut checks,
        &mut run,
        r#"{"sources":["lms","time","mail"]}"#,
    );
    emit(&mut checks, &mut run, EXPIRED);
    assert_eq!(checks.values["lms"], "signin");
    assert_eq!(checks.values["time"], "ok");
    assert_eq!(checks.checked_at, "first");
    emit(
        &mut checks,
        &mut run,
        r#"{"source":"time","stage":"reading","records":3}"#,
    );
    assert!(!checks.finish(Ok(json!({"lms":"ok","time":"unavailable"})), "late".into()));
    assert_eq!(checks.values["lms"], "signin");
    assert_eq!(checks.values["time"], "unavailable");
    assert!(run.request_stop(|| true));
    emit(&mut checks, &mut run, r#"{"control":"stopped"}"#);
    run.finish(Err(STOPPED.into()));
    assert!(!run.recheck_access());
    assert_eq!(checks.values["lms"], "signin");
    assert!(checks.request());
    assert!(!checks.finish(Ok(json!({"lms":"ok"})), "verified".into()));
    assert_eq!(checks.values["lms"], "ok");
    assert_eq!(checks.checked_at, "verified");
    emit(&mut checks, &mut run, EXPIRED);
    assert_eq!(checks.values["lms"], "ok");
}

#[test]
fn coalescing_and_failed_probes_cannot_reuse_a_stale_success() {
    let mut checks = start();
    let mut run = SyncRun::default();
    assert!(checks.request());
    assert!(!checks.request());
    emit(&mut checks, &mut run, r#"{"sources":["lms","time"]}"#);
    emit(&mut checks, &mut run, EXPIRED);
    assert!(checks.finish(Ok(json!({"lms":"ok"})), "late".into()));
    assert_eq!(checks.values["lms"], "signin");
    assert!(checks.request());
    assert!(!checks.finish(Err("offline".into()), "bad".into()));
    assert_eq!(checks.values["lms"], "signin");
    assert_ne!(checks.values["time"], "ok");
    assert!(checks.checked_at.is_empty());
    assert!(!checks.active());
    assert!(checks.request());
    assert!(!checks.finish(Ok(json!(true)), "bad".into()));
    assert!(checks.error.is_some());
    assert_eq!(checks.values["lms"], "signin");
}

#[test]
fn failed_check_warning_is_scoped_to_the_probe_and_clears_on_retry() {
    let mut checks = start();
    assert!(checks.request());
    checks.finish(Err("offline".into()), "bad".into());
    assert_eq!(checks.error.as_deref(), Some("offline"));
    assert!(checks.request());
    assert!(checks.error.is_none());
    checks.finish(Ok(json!({"lms": "ok"})), "fresh".into());
    assert!(checks.error.is_none());
    assert!(checks.verified("lms"));
}

#[test]
fn only_a_new_confirmed_service_failure_invalidates_the_probe() {
    for history in [History::New, History::Saved] {
        let mut checks = start();
        let mut run = SyncRun {
            history,
            ..SyncRun::default()
        };
        emit(&mut checks, &mut run, EXPIRED);
        assert_eq!(checks.values["lms"], "ok");
        emit(&mut checks, &mut run, r#"{"sources":["lms","time"]}"#);
        if history == History::New {
            emit(
                &mut checks,
                &mut run,
                r#"{"source":"lms","stage":"busy","records":0}"#,
            );
        }
        emit(&mut checks, &mut run, EXPIRED);
        emit(
            &mut checks,
            &mut run,
            r#"{"source":"time","stage":"failed","records":0}"#,
        );
        assert_eq!(checks.values["lms"], "ok");
        assert_eq!(checks.values["time"], "ok");
    }
}

#[test]
fn expiry_before_the_first_probe_is_visible_and_a_later_probe_can_recover() {
    let mut checks = AccessChecks::default();
    let mut run = SyncRun::default();
    emit(&mut checks, &mut run, r#"{"sources":["lms","time"]}"#);
    emit(&mut checks, &mut run, EXPIRED);
    assert_eq!(checks.values["lms"], "signin");
    assert!(checks.request());
    assert!(!checks.finish(Ok(json!({"lms":"ok"})), "fresh".into()));
    emit(&mut checks, &mut run, EXPIRED);
    emit(
        &mut checks,
        &mut run,
        r#"{"source":"time","stage":"failed","records":1,"sign_in_required":true}"#,
    );
    assert_eq!(checks.values["lms"], "ok");
    assert_eq!(checks.values["time"], "signin");
}
