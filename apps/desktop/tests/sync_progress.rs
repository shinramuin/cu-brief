use cu_brief_desktop::sync_progress::{Phase, SyncRun};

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
