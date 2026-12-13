use cu_brief_desktop::sync_progress::{Phase, SyncRun};

#[test]
fn local_preparation_is_separate_from_remote_progress_and_finishes_at_plan() {
    use cu_brief_desktop::preferences::Language::{En, Ru};
    let mut run = SyncRun::day();
    for (done, total) in [(0, 0), (3, 2)] {
        run.apply(
            serde_json::from_value(serde_json::json!({
                "preparing": {"completed":done, "total":total}
            }))
            .unwrap(),
        );
        assert!(run.preparation_counts().is_none());
    }
    for (done, total) in [(0, 7), (3, 7), (1, 7), (5, 6)] {
        run.apply(
            serde_json::from_value(serde_json::json!({
                "preparing": {"completed":done, "total":total}
            }))
            .unwrap(),
        );
    }
    assert_eq!(run.preparation_counts(), Some((3, 7)));
    assert!(run.preparation_label(En).unwrap().contains("3 of 7"));
    assert!(run.preparation_label(Ru).unwrap().contains("3 из 7"));
    run.apply(
        serde_json::from_str(r#"{"preparing":{"completed":3,"total":7,"waiting":true}}"#).unwrap(),
    );
    assert!(run.preparation_label(En).unwrap().contains("Waiting"));
    assert!(run.preparation_label(Ru).unwrap().contains("Ждём"));
    assert!(run.waiting_for_archive());
    run.apply(serde_json::from_str(r#"{"preparing":{"completed":4,"total":7}}"#).unwrap());
    assert_eq!(run.preparation_counts(), Some((4, 7)));
    assert!(!run.waiting_for_archive());
    assert!(!run.preparation_label(En).unwrap().contains("Waiting"));
    assert!(run.sources.is_empty());
    assert_eq!(run.counts().checked, 0);
    assert!(!run.planned);
    run.apply(serde_json::from_str(r#"{"sources":["lms","yandex"]}"#).unwrap());
    run.apply(serde_json::from_str(r#"{"preparing":{"completed":6,"total":7}}"#).unwrap());
    assert!(run.preparation_counts().is_none());
    assert!(run.preparation_label(En).is_none());
    assert_eq!(run.sources.len(), 2);
}

#[test]
fn stop_or_failure_before_import_is_not_an_authorization_or_source_failure() {
    use cu_brief_desktop::{preferences::Language::En, sync_progress::STOPPED};
    for stop in [true, false] {
        let mut run = SyncRun::default();
        run.apply(serde_json::from_str(r#"{"control":"ready"}"#).unwrap());
        run.apply(serde_json::from_str(r#"{"preparing":{"completed":0,"total":2}}"#).unwrap());
        if stop {
            assert!(run.request_stop(|| true));
            run.apply(serde_json::from_str(r#"{"control":"stopped"}"#).unwrap());
            run.finish(Err(STOPPED.into()));
            assert_eq!(run.summary(En), "Stopped before import");
        } else {
            run.finish(Err("Reader failed".into()));
            assert!(run.summary(En).contains("local archive"));
        }
        assert_eq!(run.stopped(), stop);
        assert_eq!(run.counts().failed, 0);
        assert!(run.preparation_counts().is_none());
        assert!(!run.recheck_access());
    }
}

#[test]
fn stopped_import_retains_partial_progress_and_waits_for_the_owned_child() {
    use cu_brief_desktop::{
        preferences::Language::{En, Ru},
        sync_progress::{Stop, STOPPED},
    };
    let mut run = SyncRun::default();
    assert!(!run.request_stop(|| panic!("no control pipe")));
    for line in [
        r#"{"control":"ready"}"#,
        r#"{"sources":["lms","time","mail"]}"#,
        r#"{"source":"lms","stage":"done","records":5}"#,
        r#"{"source":"time","stage":"reading","records":32}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    assert_eq!(run.stop, Stop::Available);
    assert!(run.request_stop(|| true));
    assert!(run.stop.waiting());
    for reply in ["ready", "stopped"] {
        run.apply(serde_json::from_value(serde_json::json!({"control":reply})).unwrap());
        assert!(run.result.is_none());
        assert!(!run.request_stop(|| panic!("a second stop was issued")));
    }
    run.finish(Err(STOPPED.into()));
    assert!(run.stopped());
    let clicked = run.stop_clicked.unwrap();
    assert!(!run.accepts_refresh(clicked + std::time::Duration::from_millis(490)));
    assert!(run.accepts_refresh(clicked + std::time::Duration::from_secs(1)));
    assert_eq!(run.get("time").unwrap().phase, Phase::Stopped);
    assert_eq!(run.get("time").unwrap().records, 32);
    assert_eq!(run.get("mail").unwrap().phase, Phase::Skipped);
    assert!(run.skipped_after_stop("mail"));
    assert!(run.report_for("mail").is_none());
    assert!(!run.skipped_after_stop("yandex"));
    assert!(!run.skipped_after_stop("time"));
    assert!(!run.skipped_after_stop("lms"));
    let n = run.counts();
    assert_eq!(
        (n.updated, n.checked, n.skipped, n.failed, n.stopped),
        (1, 1, 1, 0, 1)
    );
    assert!(!run.recheck_access());
    assert!(run.summary(En).contains("Time stopped"));
    assert!(run.summary(Ru).contains("Time остановлен"));
    assert!(!run.request_stop(|| panic!("no job left")));
}

#[test]
fn a_late_request_an_unavailable_pipe_or_a_crash_cannot_fabricate_a_stop() {
    use cu_brief_desktop::sync_progress::{Stop, STOPPED};
    for (send, code) in [(true, Ok(())), (true, Err("broken")), (false, Err(STOPPED))] {
        let mut run = SyncRun::day();
        for line in [
            r#"{"control":"ready"}"#,
            r#"{"sources":["lms","yandex"]}"#,
            r#"{"source":"lms","stage":"done","records":1}"#,
            r#"{"source":"yandex","stage":"reading","records":2}"#,
        ] {
            run.apply(serde_json::from_str(line).unwrap());
        }
        assert_eq!(run.request_stop(|| send), send);
        if code.is_ok() {
            run.apply(
                serde_json::from_str(r#"{"source":"yandex","stage":"done","records":3}"#).unwrap(),
            );
        } else if !send {
            run.apply(serde_json::from_str(r#"{"control":"stopped"}"#).unwrap());
        }
        run.finish(code.map_err(str::to_string));
        assert!(!run.stopped());
        assert_eq!(run.stop, Stop::Hidden);
        if code.is_ok() {
            assert_eq!(run.counts().updated, 2);
            assert_eq!(run.result, Some(Ok(())));
        } else {
            assert_eq!(run.get("yandex").unwrap().phase, Phase::Interrupted);
            assert_eq!(run.counts().failed, 1);
        }
    }
}

#[test]
fn progress_counts_terminal_sources_and_preserves_partial_and_busy_outcomes() {
    let mut run = SyncRun::default();
    for line in [
        r#"{"sources":["lms","time","mail","handlog"]}"#,
        r#"{"source":"lms","stage":"done","records":30}"#,
        r#"{"source":"time","stage":"reading","records":4}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    assert_eq!(run.completed(), 1);
    assert_eq!(run.get("time").unwrap().records, 4);
    assert_eq!(run.get("mail").unwrap().phase, Phase::Queued);
    for line in [
        r#"{"source":"time","stage":"partial","records":8}"#,
        r#"{"source":"mail","stage":"busy","records":0}"#,
        r#"{"source":"handlog","stage":"files","records":2}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    run.finish(Err("Связь прервалась.".into()));
    assert_eq!(run.completed(), 3);
    assert_eq!(run.get("time").unwrap().phase, Phase::Partial);
    assert_eq!(run.get("mail").unwrap().phase, Phase::Busy);
    assert_eq!(run.get("handlog").unwrap().phase, Phase::Interrupted);
}

#[test]
fn unfinished_queue_is_not_reported_as_a_success() {
    let mut run = SyncRun::default();
    run.apply(serde_json::from_str(r#"{"sources":["lms"]}"#).unwrap());
    run.finish(Ok(()));
    assert!(matches!(run.result, Some(Err(_))));
    assert_eq!(run.get("lms").unwrap().phase, Phase::Skipped);
    assert_eq!(run.completed(), 0);
}

#[test]
fn desktop_import_choices_reach_the_cli() {
    use cu_brief_desktop::sync_progress::{Content, History, SyncOptions};
    assert_eq!(
        SyncOptions::default().arguments(),
        ["sync", "--progress-json", "--new-only", "--content", "text"]
    );
    for (profile, value) in [
        (Content::Text, "text"),
        (Content::Ocr, "ocr"),
        (Content::All, "all"),
    ] {
        assert_eq!(
            SyncOptions {
                history: History::Full,
                content: profile
            }
            .arguments(),
            ["sync", "--progress-json", "--full", "--content", value]
        );
    }
}

#[test]
fn saved_files_runs_offline_and_accepts_an_empty_queue() {
    use cu_brief_desktop::sync_progress::{Content, History, SyncOptions};
    let options = SyncOptions {
        history: History::Saved,
        content: Content::All,
    };
    assert_eq!(
        options.arguments(),
        [
            "sync",
            "--progress-json",
            "--saved-files",
            "--content",
            "all"
        ]
    );
    let mut run = SyncRun {
        history: options.history,
        ..SyncRun::default()
    };
    run.apply(serde_json::from_str(r#"{"sources":[]}"#).unwrap());
    run.finish(Ok(()));
    assert!(matches!(run.result, Some(Ok(()))));
}

#[test]
fn a_later_import_supersedes_a_completed_report_but_never_an_active_one() {
    use cu_brief_desktop::schedule::Pull;
    let mut run = SyncRun::default();
    let mut pulls = vec![
        Pull {
            source: "time".into(),
            result: "running".into(),
            ..Default::default()
        },
        Pull {
            source: "mail".into(),
            result: "running".into(),
            ..Default::default()
        },
    ];
    run.apply(serde_json::from_str(r#"{"sources":["mail","time"]}"#).unwrap());
    assert!(!run.superseded(&pulls, &None));
    pulls[1].result = "ok".into();
    for line in [
        r#"{"source":"time","stage":"busy","records":0}"#,
        r#"{"source":"mail","stage":"done","records":4}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    run.finish(Err("busy".into()));
    assert!(!run.superseded(&pulls, &None));
    pulls.reverse();
    assert!(!run.superseded(&pulls, &None));
    pulls[1].result = "ok".into();
    assert!(run.superseded(&pulls, &None));
}

#[test]
fn recent_time_refresh_does_not_claim_to_finish_a_running_history_import() {
    use cu_brief_desktop::preferences::Language::{En, Ru};
    use cu_brief_desktop::sync_progress::History;
    for (key, history, recent) in [
        ("time", History::New, true),
        ("time", History::Full, false),
        ("lms", History::New, false),
    ] {
        let mut run = SyncRun {
            target: Some(key),
            history,
            ..Default::default()
        };
        run.apply(serde_json::from_value(serde_json::json!({"sources":[key]})).unwrap());
        run.apply(
            serde_json::from_value(
                serde_json::json!({"source":key,"stage":"done","records":2,"during_history":true}),
            )
            .unwrap(),
        );
        run.finish(Ok(()));
        assert_eq!(run.get(key).unwrap().during_history, recent);
        assert_eq!(run.summary(En).contains("recent"), recent);
        assert_eq!(run.summary(Ru).contains("новые"), recent);
        assert_eq!(run.counts().updated, 1);
    }
}

#[test]
fn repeated_or_late_reports_cannot_erase_a_failure() {
    let mut run = SyncRun::default();
    for line in [
        r#"{"sources":["time","time"]}"#,
        r#"{"source":"time","stage":"reading","records":65}"#,
        r#"{"source":"time","stage":"failed","records":0}"#,
        r#"{"sources":["lms"]}"#,
        r#"{"source":"time","stage":"done","records":3}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    run.finish(Ok(()));
    assert_eq!(run.sources.len(), 1);
    assert_eq!(run.counts().failed, 1);
    assert_eq!(run.get("time").unwrap().records, 65);
    assert!(matches!(run.result, Some(Err(_))));
    run.finish(Ok(()));
    assert!(matches!(run.result, Some(Err(_))));
}

#[test]
fn empty_source_plan_is_distinct_from_an_empty_offline_queue() {
    use cu_brief_desktop::sync_progress::History;
    let mut online = SyncRun::default();
    online.apply(serde_json::from_str(r#"{"sources":[]}"#).unwrap());
    online.finish(Ok(()));
    assert!(matches!(online.result, Some(Err(_))));

    let mut offline = SyncRun {
        history: History::Saved,
        ..SyncRun::default()
    };
    offline.apply(serde_json::from_str(r#"{"sources":[]}"#).unwrap());
    offline.finish(Err("Local file error".into()));
    assert_eq!(offline.result, Some(Err("Local file error".into())));
}

#[test]
fn completion_freezes_progress_even_if_later_events_arrive() {
    let mut run = SyncRun::default();
    run.apply(serde_json::from_str(r#"{"sources":["mail"]}"#).unwrap());
    run.apply(serde_json::from_str(r#"{"source":"mail","stage":"reading","records":2}"#).unwrap());
    run.finish(Err("interrupted".into()));
    run.apply(serde_json::from_str(r#"{"source":"mail","stage":"done","records":9}"#).unwrap());
    assert_eq!(run.get("mail").unwrap().phase, Phase::Interrupted);
    assert_eq!(run.get("mail").unwrap().records, 2);
}

#[test]
fn single_source_refresh_preserves_modes_and_names_the_source() {
    use cu_brief_desktop::preferences::Language;
    use cu_brief_desktop::sync_progress::{Content, History, SyncOptions};
    let options = SyncOptions {
        history: History::Full,
        content: Content::Ocr,
    };
    assert_eq!(
        options.for_source(Some("time")),
        [
            "sync",
            "--progress-json",
            "--full",
            "--content",
            "ocr",
            "--source",
            "time"
        ]
    );
    assert_eq!(options.for_source(None), options.arguments());
    let saved = SyncOptions {
        history: History::Saved,
        content: Content::All,
    };
    assert_eq!(
        saved.for_source(Some("mail")),
        [
            "sync",
            "--progress-json",
            "--saved-files",
            "--content",
            "all",
            "--source",
            "mail"
        ]
    );
    let mut run = SyncRun {
        target: Some("time"),
        ..SyncRun::default()
    };
    for line in [
        r#"{"sources":["time"]}"#,
        r#"{"source":"time","stage":"done","records":6}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    run.finish(Ok(()));
    assert_eq!(run.summary(Language::En), "Time · Updated");
    assert_eq!(run.summary(Language::Ru), "Time · Обновлено");
}

#[test]
fn single_source_run_rejects_an_unrelated_success_report() {
    let mut run = SyncRun {
        target: Some("time"),
        ..SyncRun::default()
    };
    for line in [
        r#"{"sources":["mail"]}"#,
        r#"{"source":"mail","stage":"done","records":1}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    run.finish(Ok(()));
    assert!(matches!(run.result, Some(Err(_))));
    assert_eq!(run.counts().updated, 0);
}

#[test]
fn invalid_report_keeps_the_ui_busy_until_the_process_exits() {
    let mut run = SyncRun {
        target: Some("lms"),
        ..SyncRun::default()
    };
    run.apply(serde_json::from_str(r#"{"sources":["mail"]}"#).unwrap());
    assert!(run.result.is_none());
    run.finish(Ok(()));
    assert!(matches!(run.result, Some(Err(_))));
}

#[test]
fn active_decoder_is_shown_only_for_the_current_operation() {
    use cu_brief_desktop::preferences::Language;
    let mut run = SyncRun::default();
    for line in [
        r#"{"sources":["lms"]}"#,
        r#"{"source":"lms","stage":"reading","records":80,"activity":"speech"}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    let item = run.get("lms").unwrap();
    assert_eq!(
        item.activity_label(Language::En),
        Some("Transcribing speech")
    );
    assert_eq!(item.activity_label(Language::Ru), Some("Расшифровка речи"));
    run.apply(
        serde_json::from_str(r#"{"source":"lms","stage":"reading","records":81,"activity":"ocr"}"#)
            .unwrap(),
    );
    assert_eq!(
        run.get("lms").unwrap().activity_label(Language::En),
        Some("Recognizing text")
    );
    run.apply(serde_json::from_str(r#"{"source":"lms","stage":"done","records":82}"#).unwrap());
    assert_eq!(run.get("lms").unwrap().activity_label(Language::En), None);
    assert_eq!(run.counts().updated, 1);
}

#[test]
fn active_time_distinguishes_minutes_from_hours() {
    use cu_brief_desktop::sync_progress::elapsed_label;
    assert_eq!(elapsed_label(6), "0:06");
    assert_eq!(elapsed_label(128), "2:08");
    assert_eq!(elapsed_label(3702), "1:01:42");
}

#[test]
fn mail_progress_shows_checked_letters_in_the_current_folder() {
    use cu_brief_desktop::preferences::Language;
    let mut run = SyncRun::default();
    for line in [
        r#"{"sources":["mail"]}"#,
        r#"{"source":"mail","stage":"reading","records":1,"work":{"unit":"emails","processed":47,"total":80}}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    let item = run.get("mail").unwrap();
    assert_eq!(
        item.work_label(Language::Ru).as_deref(),
        Some("Письма в папке 47 из 80")
    );
    assert_eq!(
        item.work_label(Language::En).as_deref(),
        Some("Emails in folder 47 of 80")
    );
    assert_eq!(item.records, 1);
}

#[test]
fn live_unit_counts_are_localized_and_independent_of_source_results() {
    use cu_brief_desktop::preferences::Language;
    let mut run = SyncRun::default();
    for line in [
        r#"{"sources":["time"]}"#,
        r#"{"source":"time","stage":"reading","records":2,"activity":"ocr","work":{"unit":"chats","processed":17,"total":46}}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    let item = run.get("time").unwrap();
    assert_eq!(
        item.work_label(Language::Ru).as_deref(),
        Some("Чаты 17 из 46")
    );
    assert_eq!(
        item.work_label(Language::En).as_deref(),
        Some("Chats 17 of 46")
    );
    assert_eq!(item.work_counts(), Some((17, 46)));
    assert_eq!(item.activity_label(Language::En), Some("Recognizing text"));
    assert_eq!(run.counts().updated, 0);
    run.finish(Err("cancelled".to_owned()));
    assert_eq!(run.get("time").unwrap().work_counts(), None);
    assert_eq!(run.get("time").unwrap().work_label(Language::En), None);
}

#[test]
fn changed_assignment_details_have_their_own_progress_without_claiming_an_update() {
    use cu_brief_desktop::preferences::Language;
    let mut run = SyncRun::deadlines();
    for line in [
        r#"{"sources":["lms"]}"#,
        r#"{"source":"lms","stage":"reading","records":0,"work":{"unit":"tasks","processed":351,"total":351}}"#,
        r#"{"source":"lms","stage":"reading","records":0,"work":{"unit":"revisions","processed":1,"total":3}}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    let item = run.get("lms").unwrap();
    assert_eq!(
        item.work_label(Language::Ru).as_deref(),
        Some("Изменённые задания 1 из 3")
    );
    assert_eq!(
        item.work_label(Language::En).as_deref(),
        Some("Changed assignments 1 of 3")
    );
    assert_eq!(run.counts().updated, 0);
    assert_eq!(item.records, 0);
}

#[test]
fn ignore_bad_counts_unknown_units_and_completed_progress() {
    let mut run = SyncRun::default();
    run.apply(serde_json::from_str(r#"{"sources":["lms"]}"#).unwrap());
    for line in [
        r#"{"source":"lms","stage":"reading","records":3,"work":{"unit":"tasks","processed":9,"total":8}}"#,
        r#"{"source":"lms","stage":"reading","records":3,"work":{"unit":"tasks","processed":0,"total":0}}"#,
        r#"{"source":"lms","stage":"reading","records":4,"work":{"unit":"secret","processed":1,"total":7}}"#,
        r#"{"source":"lms","stage":"files","records":4}"#,
        r#"{"source":"lms","stage":"partial","records":4,"work":{"unit":"tasks","processed":8,"total":8}}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
        assert_eq!(run.get("lms").unwrap().work_counts(), None);
    }
    assert_eq!(run.counts().partial, 1);
    assert_eq!(run.counts().updated, 0);
}

#[test]
fn only_confirmed_account_failures_request_sign_in_and_a_targeted_recheck() {
    use cu_brief_desktop::{preferences::Language, sync_progress::History};
    for (key, stage, confirmed, history, expired) in [
        ("time", "failed", true, History::New, true),
        ("lms", "failed", true, History::Full, true),
        ("mail", "failed", false, History::New, false),
        ("yandex", "failed", true, History::New, true),
        ("handlog", "failed", true, History::New, false),
        ("time", "busy", true, History::New, false),
        ("time", "partial", true, History::New, false),
        ("time", "failed", true, History::Saved, false),
    ] {
        let mut run = SyncRun {
            target: Some(key),
            history,
            ..SyncRun::default()
        };
        run.apply(serde_json::from_value(serde_json::json!({"sources":[key]})).unwrap());
        run.apply(
            serde_json::from_value(serde_json::json!({
                "source":key,"stage":stage,"records":0,"sign_in_required":confirmed
            }))
            .unwrap(),
        );
        run.finish(Err("incomplete".into()));
        assert_eq!(
            run.get(key).unwrap().session_expired,
            expired,
            "{key} {stage}"
        );
        assert_eq!(run.recheck_access(), expired);
        assert_eq!(
            run.summary(Language::En).contains("Session expired"),
            expired
        );
        assert_eq!(run.summary(Language::Ru).contains("Сеанс истёк"), expired);
    }
    assert!(SyncRun::default().recheck_access());
}

#[test]
fn each_service_offers_sign_in_only_when_needed_and_online() {
    use cu_brief_desktop::sync_progress::History;
    for key in ["lms", "time", "mail", "yandex"] {
        assert!(History::New.offer_sign_in(key, Some("signin")));
        assert!(History::Full.offer_sign_in(key, Some("missing")));
        assert!(!History::Saved.offer_sign_in(key, Some("signin")));
        for state in [
            None,
            Some("ok"),
            Some("unavailable"),
            Some("keyring"),
            Some("alternate"),
        ] {
            assert!(!History::New.offer_sign_in(key, state));
        }
    }
    assert!(!History::New.offer_sign_in("handlog", Some("signin")));
    assert!(!History::New.offer_sign_in("telegram", Some("signin")));
}

#[test]
fn restored_access_calls_for_a_retry_without_claiming_an_import_succeeded() {
    use cu_brief_desktop::preferences::Language;
    let mut run = SyncRun {
        target: Some("time"),
        ..SyncRun::default()
    };
    run.apply(serde_json::from_str(r#"{"sources":["time"]}"#).unwrap());
    run.apply(
        serde_json::from_str(
            r#"{"source":"time","stage":"failed","records":0,"sign_in_required":true}"#,
        )
        .unwrap(),
    );
    run.finish(Err("login".into()));
    assert_eq!(
        run.summary_with_access(Language::En, |key| key == "time"),
        "Time · Retry refresh"
    );
    assert_eq!(
        run.summary_with_access(Language::Ru, |key| key == "time"),
        "Time · Повтори загрузку"
    );
    assert_eq!(
        run.summary_with_access(Language::En, |_| false),
        "Time · Session expired"
    );
    assert_eq!(run.counts().updated, 0);
    assert_eq!(run.counts().failed, 1);
}

#[test]
fn quick_deadline_check_uses_a_dedicated_command_and_does_not_cover_lms_failures() {
    use cu_brief_desktop::{
        preferences::Language::{En, Ru},
        schedule::{moscow, Pull, Schedule},
        sync_progress::{Content, History, SyncOptions},
    };
    let mut run = SyncRun::deadlines();
    let options = SyncOptions {
        history: History::Saved,
        content: Content::All,
    };
    assert_eq!(
        run.arguments(options),
        ["check-deadlines", "--progress-json"]
    );
    assert_eq!(run.target, Some("lms"));
    run.apply(serde_json::from_str(r#"{"sources":["lms"]}"#).unwrap());
    run.apply(serde_json::from_str(r#"{"source":"lms","stage":"done","records":3}"#).unwrap());
    run.finish(Ok(()));
    assert!(!run.recheck_access());
    assert_eq!(run.summary(En), "LMS deadlines · 3 changed");
    assert_eq!(run.summary(Ru), "Дедлайны LMS · изменений 3");
    let s = Schedule {
        pulls: vec![Pull {
            source: "lms".into(),
            result: "partial".into(),
            ..Default::default()
        }],
        ..Default::default()
    };
    assert!(s
        .additional_notice(moscow("2026-12-10T10:00:00Z").unwrap(), En, &run)
        .unwrap()
        .contains("LMS"));
    for (stage, auth, expected) in [
        ("failed", true, "Session expired"),
        ("busy", false, "Skipped"),
        ("partial", false, "unconfirmed"),
    ] {
        let mut r = SyncRun::deadlines();
        r.apply(serde_json::from_str(r#"{"sources":["lms"]}"#).unwrap());
        r.apply(serde_json::from_value(serde_json::json!({"source":"lms","stage":stage,"records":0,"sign_in_required":auth})).unwrap());
        r.finish(Err("fail".into()));
        assert!(r.summary(En).contains(expected));
        assert_eq!(r.recheck_access(), auth);
    }
}

#[test]
fn refresh_one_assignment_never_inherits_history_flags_or_marks_lms_synced() {
    use cu_brief_desktop::{
        preferences::Language::{En, Ru},
        schedule::{moscow, Pull, Schedule},
        sync_progress::{Content, History, SyncOptions},
    };
    for (profile, expected) in [
        (Content::Text, "text"),
        (Content::Ocr, "ocr"),
        (Content::All, "all"),
    ] {
        let options = SyncOptions {
            history: History::Saved,
            content: profile,
        };
        let mut run = SyncRun::assignment(318);
        assert_eq!(
            run.arguments(options),
            [
                "refresh-assignment",
                "318",
                "--progress-json",
                "--content",
                expected
            ]
        );
        assert_eq!(run.assignment_id(), Some(318));
        assert_eq!(run.target, Some("lms"));
        run.apply(serde_json::from_str(r#"{"sources":["lms"]}"#).unwrap());
        run.apply(serde_json::from_str(r#"{"source":"lms","stage":"done","records":6}"#).unwrap());
        run.finish(Ok(()));
        assert_eq!(run.summary(En), "LMS assignment · Updated");
        assert_eq!(run.summary(Ru), "Задание LMS · Обновлено");
        let s = Schedule {
            pulls: vec![Pull {
                source: "lms".into(),
                result: "failed".into(),
                ..Default::default()
            }],
            ..Default::default()
        };
        assert!(s
            .additional_notice(moscow("2026-12-10T12:00:00Z").unwrap(), En, &run)
            .unwrap()
            .contains("LMS"));
        assert!(!run.recheck_access());
        assert_eq!(run.entry_to_reload(), Some(318));
    }
    for (stage, load) in [("failed", false), ("busy", false), ("partial", true)] {
        let mut run = SyncRun::assignment(700);
        assert_eq!(run.entry_to_reload(), None);
        run.apply(serde_json::from_str(r#"{"sources":["lms"]}"#).unwrap());
        run.apply(
            serde_json::from_value(serde_json::json!({"source":"lms","stage":stage,"records":1}))
                .unwrap(),
        );
        run.finish(Err("fail".into()));
        assert_eq!(run.entry_to_reload().is_some(), load);
    }
}

#[test]
fn checking_my_day_keeps_lms_import_coverage_separate_from_calendar() {
    use cu_brief_desktop::{
        preferences::Language::{En, Ru},
        schedule::{moscow, Pull, Schedule},
        sync_progress::{Content, History, SyncOptions},
    };
    let mut run = SyncRun::day();
    let options = SyncOptions {
        history: History::Saved,
        content: Content::All,
    };
    assert_eq!(run.arguments(options), ["check-day", "--progress-json"]);
    assert!(run.limited_for("lms"));
    assert!(!run.limited_for("yandex"));
    assert!(!run.recheck_access());
    assert_eq!(run.limited_label(En), Some("Checking LMS deadlines"));
    run.apply(serde_json::from_str(r#"{"sources":["lms","yandex"]}"#).unwrap());
    run.apply(serde_json::from_str(r#"{"source":"lms","stage":"done","records":2}"#).unwrap());
    assert_eq!(run.limited_label(Ru), Some("Проверяем календарь"));
    run.apply(serde_json::from_str(r#"{"source":"yandex","stage":"done","records":84}"#).unwrap());
    run.finish(Ok(()));
    assert!(!run.recheck_access());
    assert_eq!(run.counts().updated, 2);
    assert_eq!(
        run.summary(En),
        "LMS deadlines · 2 changed\nYandex Calendar · Updated"
    );
    assert_eq!(
        run.summary(Ru),
        "Дедлайны LMS · изменений 2\nЯндекс Календарь · Обновлено"
    );
    let s = Schedule {
        pulls: vec![
            Pull {
                source: "lms".into(),
                result: "partial".into(),
                ..Default::default()
            },
            Pull {
                source: "yandex".into(),
                result: "ok".into(),
                success: "2026-12-10T09:59:31Z".into(),
                ..Default::default()
            },
        ],
        ..Default::default()
    };
    let warning = s
        .additional_notice(moscow("2026-12-10T10:00:00Z").unwrap(), En, &run)
        .unwrap();
    assert!(warning.contains("LMS"));
    assert!(!warning.contains("Calendar"));
}

#[test]
fn day_check_never_accepts_an_unrelated_progress_plan_or_hides_expiry() {
    use cu_brief_desktop::preferences::Language::En;
    for plan in [
        r#"{"sources":["lms"]}"#,
        r#"{"sources":["time","yandex"]}"#,
        r#"{"sources":["lms","yandex","mail"]}"#,
    ] {
        let mut run = SyncRun::day();
        run.apply(serde_json::from_str(plan).unwrap());
        run.finish(Ok(()));
        assert!(run.result.unwrap().is_err());
    }
    let mut run = SyncRun::day();
    for line in [
        r#"{"sources":["lms","yandex"]}"#,
        r#"{"source":"lms","stage":"busy","records":0}"#,
        r#"{"source":"yandex","stage":"failed","records":0,"sign_in_required":true}"#,
    ] {
        run.apply(serde_json::from_str(line).unwrap());
    }
    run.finish(Err("partial".into()));
    assert_eq!(run.counts().skipped, 1);
    assert_eq!(run.counts().failed, 1);
    assert!(run.recheck_access());
    assert_eq!(
        run.summary(En),
        "LMS deadlines · Skipped · another import was active\nYandex Calendar · Session expired"
    );
    assert!(run
        .summary_with_access(En, |key| key == "yandex")
        .contains("Retry refresh"));
}
