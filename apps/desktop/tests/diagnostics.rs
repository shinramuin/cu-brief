use cu_brief_desktop::{
    diagnostics::{IssueKind, KnownIssues},
    preferences::Language::{En, Ru},
    schedule::{load, moscow, Freshness},
};
use rusqlite::Connection;

const AT: &str = "2026-12-10T12:00:00Z";

fn fixture() -> Connection {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE records(id INTEGER PRIMARY KEY, source TEXT, kind TEXT, title TEXT,
             channel TEXT, body TEXT, due TEXT, state TEXT);
         CREATE TABLE runs(source,result,started,success);
         INSERT INTO runs VALUES
             ('lms','ok','2026-12-10T11:00:00Z','2026-12-10T11:59:00Z'),
             ('time','partial','2026-12-10T11:04:00Z','2026-12-09T14:00:00Z'),
             ('handlog','partial','2026-12-10T11:04:00Z','');
         CREATE TABLE issues(source TEXT,scope TEXT,detail TEXT);
         CREATE TABLE channels(id TEXT PRIMARY KEY, joined INTEGER);
         INSERT INTO channels VALUES('mine',1),('left',0);
         INSERT INTO issues VALUES
             ('handlog','article/1','Unrecognized Handlog article format'),
             ('handlog','article/2','Unrecognized Handlog article format'),
             ('handlog','index','1 linked handbook files could not be saved.'),
             ('handlog','index','Could not upgrade attachment extraction; kept the previously indexed version.'),
             ('time','mine/file/10','Source returned HTTP 404'),
             ('time','left/file/11','Source returned HTTP 404'),
             ('time','left','Time returned an incomplete thread'),
             ('time','mine','Time returned an incomplete thread'),
             ('time','linked files','2 university-hosted file links unavailable'),
             ('time','mine','internal error with https://example.org/private/lesson'),
             ('lms','something','ReadTimeout');"
    ).unwrap();
    db
}

#[test]
fn rejected_mail_inventories_and_expired_yandex_access_have_specific_labels() {
    let db = fixture();
    db.execute_batch(
        "INSERT INTO issues VALUES
         ('mail','account','Mail did not return its folder list'),
         ('mail','folder/1','Unexpected Mail page details'),
         ('mail','account','Yandex session expired. Run cu-brief connect mail'),
         ('yandex','account','Yandex session expired (HTTP 401). Sign in again');",
    )
    .unwrap();
    let known = KnownIssues::read(&db).unwrap();
    assert_eq!(known["mail"].groups[&IssueKind::Incomplete], 2);
    assert_eq!(known["mail"].groups[&IssueKind::Expired], 1);
    assert_eq!(known["yandex"].groups[&IssueKind::Expired], 1);
}

#[test]
fn current_source_results_and_stored_issues_are_independent() {
    let db = fixture();
    let at = moscow(AT).unwrap();
    let data = load(&db, at).unwrap();
    assert_eq!(data.freshness("lms", at), Freshness::Fresh);
    assert_eq!(data.freshness("time", at), Freshness::Stale);
    assert_eq!(data.freshness("handlog", at), Freshness::Unavailable);
    assert_eq!(
        data.status_notice(at, Ru).as_deref(),
        Some("Частично · Хендбук ЦУ, Time")
    );
    let h = &data.issues["handlog"];
    assert_eq!(h.reports(), 4);
    assert_eq!(h.groups[&IssueKind::Article], 2);
    assert_eq!(h.groups[&IssueKind::Retained], 1);
    assert_eq!(h.groups[&IssueKind::Linked], 1);
    assert_eq!(data.issues["lms"].groups[&IssueKind::Temporary], 1);
    db.execute("UPDATE runs SET result='ok',success=?1", [AT])
        .unwrap();
    let data = load(&db, at).unwrap();
    assert!(data.status_notice(at, En).is_none());
    assert_eq!(data.issues["handlog"].reports(), 4);
}

#[test]
fn an_old_confirmation_cannot_keep_a_stale_source_green() {
    use cu_brief_desktop::sync_progress::SyncRun;
    let db = fixture();
    db.execute_batch("DELETE FROM runs WHERE source!='lms';")
        .unwrap();
    let at = moscow(AT).unwrap();
    let data = load(&db, at).unwrap();
    let mut run = SyncRun {
        target: Some("lms"),
        ..Default::default()
    };
    run.apply(serde_json::from_str(r#"{"sources":["lms"]}"#).unwrap());
    run.apply(serde_json::from_str(r#"{"source":"lms","stage":"done","records":0}"#).unwrap());
    run.finish(Ok(()));
    assert_eq!(data.additional_notice(at, En, &run), None);
    assert_eq!(
        data.additional_notice(at + chrono::Duration::days(1), En, &run)
            .as_deref(),
        Some("Out of date · LMS")
    );
}

#[test]
fn targeted_and_local_refreshes_do_not_hide_another_sources_warnings() {
    use cu_brief_desktop::sync_progress::{History, SyncRun};
    let db = fixture();
    let at = moscow(AT).unwrap();
    let data = load(&db, at).unwrap();
    let mut run = SyncRun {
        target: Some("time"),
        ..Default::default()
    };
    run.apply(serde_json::from_str(r#"{"sources":["time"]}"#).unwrap());
    run.apply(serde_json::from_str(r#"{"source":"time","stage":"busy","records":0}"#).unwrap());
    run.finish(Err("busy".into()));
    assert_eq!(
        data.additional_notice(at, Ru, &run).as_deref(),
        Some("Частично · Хендбук ЦУ")
    );
    run.history = History::Saved;
    assert_eq!(
        data.additional_notice(at, Ru, &run),
        data.status_notice(at, Ru)
    );
}

#[test]
fn stopping_keeps_earlier_warnings_for_sources_that_were_never_started() {
    use cu_brief_desktop::sync_progress::{SyncRun, STOPPED};
    let db = fixture();
    let at = moscow(AT).unwrap();
    let data = load(&db, at).unwrap();
    let mut run = SyncRun::default();
    for event in [
        r#"{"control":"ready"}"#,
        r#"{"sources":["time","handlog"]}"#,
        r#"{"source":"time","stage":"reading","records":0}"#,
    ] {
        run.apply(serde_json::from_str(event).unwrap());
    }
    assert!(run.request_stop(|| true));
    run.apply(serde_json::from_str(r#"{"control":"stopped"}"#).unwrap());
    run.finish(Err(STOPPED.into()));
    assert_eq!(
        data.additional_notice(at, Ru, &run).as_deref(),
        Some("Частично · Хендбук ЦУ")
    );
}

#[test]
fn diagnostics_are_membership_scoped_and_never_echo_provider_strings() {
    let db = fixture();
    let known = KnownIssues::read(&db).unwrap();
    let time = &known["time"];
    assert_eq!(time.reports(), 4);
    assert_eq!(time.groups[&IssueKind::MissingFile], 1);
    assert_eq!(time.groups[&IssueKind::Thread], 1);
    assert_eq!(time.groups[&IssueKind::Other], 1);
    assert_eq!(time.groups[&IssueKind::Linked], 1);
    assert!(!format!("{known:?}").contains("private"));
    for kind in time.groups.keys() {
        assert_ne!(kind.label(En), kind.label(Ru));
    }
    db.execute_batch("DROP TABLE channels;").unwrap();
    assert!(!KnownIssues::read(&db).unwrap().contains_key("time"));
    db.execute_batch("DROP TABLE issues;").unwrap();
    assert!(KnownIssues::read(&db).unwrap().is_empty());
}

#[test]
fn stale_in_progress_and_failed_pulls_are_not_a_successful_batch() {
    let db = fixture();
    let at = moscow(AT).unwrap();
    db.execute_batch(
        "DELETE FROM runs WHERE source='handlog';
         UPDATE runs SET result='failed' WHERE source='time';
         INSERT INTO issues VALUES ('time','account','Session expired (HTTP 401). Sign in again');",
    )
    .unwrap();
    let data = load(&db, at).unwrap();
    assert_eq!(data.status_notice(at, En).as_deref(), Some("Failed · Time"));
    assert_eq!(data.issues["time"].groups[&IssueKind::Expired], 1);
    db.execute_batch("UPDATE runs SET result='running' WHERE source='time';")
        .unwrap();
    assert_eq!(
        load(&db, at).unwrap().status_notice(at, En).as_deref(),
        Some("No final report · Time")
    );
    db.execute_batch("UPDATE runs SET result='stopped' WHERE source='time';")
        .unwrap();
    let data = load(&db, at).unwrap();
    assert_eq!(
        data.status_notice(at, En).as_deref(),
        Some("Stopped · Time")
    );
    assert_eq!(
        data.status_notice(at, Ru).as_deref(),
        Some("Остановлено · Time")
    );
    assert_ne!(data.freshness("time", at), Freshness::Fresh);
    db.execute_batch(
        "UPDATE runs SET result='ok', success='2026-12-09T12:00:00Z' WHERE source='time';",
    )
    .unwrap();
    let data = load(&db, at).unwrap();
    assert_eq!(
        data.status_notice(at, En).as_deref(),
        Some("Out of date · Time")
    );
}

#[test]
fn calendar_coverage_and_external_denials_do_not_imply_expired_logins() {
    let db = fixture();
    db.execute_batch("INSERT INTO issues VALUES
        ('yandex','shared','Shared Calendar date-range view covers the previous and next 365 days. Connect via CalDAV for the full collection'),
        ('mail','folder/1','Fewer individual messages were returned than the folder count. Refresh to reconcile'),
        ('lms','course/1/file/20','Access denied (HTTP 403). Check account access or reconnect'),
        ('lms','account','Desktop keyring is locked');").unwrap();
    let known = KnownIssues::read(&db).unwrap();
    assert_eq!(known["yandex"].groups[&IssueKind::DateRange], 1);
    assert_eq!(known["mail"].groups[&IssueKind::Incomplete], 1);
    assert_eq!(known["lms"].groups[&IssueKind::Restricted], 1);
    assert_eq!(known["lms"].groups[&IssueKind::Keyring], 1);
    assert!(!known["lms"].groups.contains_key(&IssueKind::Expired));
}

#[test]
fn incomplete_calendar_reports_preserved_events_without_a_sign_in_prompt() {
    let db = fixture();
    db.execute_batch(
        "INSERT INTO issues VALUES
        ('yandex','account','Calendar returned an incomplete collection'),
        ('yandex','layer/1','Calendar returned invalid event data');",
    )
    .unwrap();
    let known = KnownIssues::read(&db).unwrap();
    let groups = &known["yandex"].groups;
    assert_eq!(groups.len(), 1);
    let kind = groups.keys().next().unwrap();
    assert_eq!(groups[kind], 2);
    assert!(kind.label(En).contains("Calendar"));
    assert!(kind.label(Ru).contains("Календар"));
    assert!(!groups.contains_key(&IssueKind::Expired));
}
