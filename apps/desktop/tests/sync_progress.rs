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
    let mut run = SyncRun::default();
    run.apply(serde_json::from_str(r#"{"sources":[]}"#).unwrap());
    run.finish(Ok(()));
    assert!(matches!(run.result, Some(Ok(()))));
}
