use cu_brief_desktop::preferences::{Mode, Palette, Preferences, Zone};
use serde_json::json;

#[test]
fn legacy_migrates_and_transfer_is_strict_and_portable() {
    let old = br#"{"language":"en","sync":{"history":"Full","content":"Ocr"}}"#;
    let mut prefs = Preferences::decode(old).unwrap();
    prefs.device.scale = 175;
    prefs.appearance.mode = Mode::System;
    let bytes = prefs.export(false).unwrap();
    let mut json: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
    assert!(json.get("device").is_none());
    let local = Preferences::default();
    let imported = local.import(&bytes, true).unwrap();
    assert_eq!(imported.device.scale, 100);
    assert_eq!(imported.appearance.mode, Mode::System);
    let bytes = prefs.export(true).unwrap();
    assert_eq!(local.import(&bytes, false).unwrap().device.scale, 100);
    assert_eq!(local.import(&bytes, true).unwrap().device.scale, 175);
    json["messages"] = json!(["private"]);
    assert!(local
        .import(&serde_json::to_vec(&json).unwrap(), true)
        .is_err());
    assert!(Preferences::decode(br#"{"version":99}"#).is_err());
    assert!(local.import(&vec![b' '; 65537], true).is_err());
}
#[test]
fn independent_color_schemes_and_checked_ranges() {
    let mut p = Preferences::default();
    p.appearance.dark.accent = Some("#12AB99".into());
    p.appearance.palette = Palette::Sea;
    assert!(p.appearance.light.accent.is_none());
    assert!(p.validate().is_ok());
    p.device.scale = 102;
    assert!(p.validate().is_err());
    p.device.scale = 100;
    p.appearance.light.background = Some("#zzzzzz".into());
    assert!(p.validate().is_err());
}
#[test]
fn display_zones_respect_moscow_midnight_and_dst() {
    let m = cu_brief_desktop::schedule::moscow("2026-03-29T22:30:00Z").unwrap();
    assert_eq!(
        Zone::Moscow.at(m).format("%d %H:%M").to_string(),
        "30 01:30"
    );
    assert_eq!(
        Zone::London.at(m).format("%d %H:%M").to_string(),
        "29 23:30"
    );
}

#[test]
fn rejects_invalid_transfer_fields_even_when_device_settings_are_excluded() {
    let prefs = Preferences::default();
    let valid: serde_json::Value = serde_json::from_slice(&prefs.export(true).unwrap()).unwrap();
    for (field, invalid) in [
        ("/version", json!(77)),
        ("/device/font", json!("remote")),
        ("/device/scale", json!(79)),
        ("/device/text", json!(151)),
        ("/device/leading", json!(126)),
        ("/reread_secs", json!(1)),
        ("/dates/zone", json!("Unknown")),
        ("/appearance/dark/primary", json!("#ABC")),
        ("/appearance/light/border", json!("red")),
        (
            "/dashboard/courses",
            json!({"0":{"hidden":true,"color":null}}),
        ),
    ] {
        let mut candidate = valid.clone();
        *candidate.pointer_mut(field).unwrap() = invalid;
        assert!(
            prefs
                .import(&serde_json::to_vec(&candidate).unwrap(), false)
                .is_err(),
            "{field}"
        );
    }
}
#[test]
fn local_device_settings_and_damaged_files_are_isolated() {
    use cu_brief_desktop::preferences::{Device, Language};
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("prefs.json");
    assert_eq!(Preferences::read(&path).unwrap(), Preferences::default());
    let mut p = Preferences::default();
    p.language = Language::En;
    p.device.scale = 200;
    p.save(&path).unwrap();
    assert_eq!(Preferences::read(&path).unwrap(), p);
    let mut json: serde_json::Value =
        serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    json["device_owner"] = json!("another-workstation");
    let other = Preferences::decode(&serde_json::to_vec(&json).unwrap()).unwrap();
    assert_eq!(other.language, Language::En);
    assert_eq!(other.device, Device::default());
    std::fs::write(&path, b"{").unwrap();
    assert!(Preferences::read(&path).is_err());
    assert_eq!(std::fs::read(&path).unwrap(), b"{");
    assert!(p.save(temp.path()).is_err());
}
#[test]
fn calendar_preserves_all_day_dates_floating_clocks_and_absolute_ends() {
    use cu_brief_desktop::schedule::{load_in_zone, moscow};
    let db = rusqlite::Connection::open_in_memory().unwrap();
    db.execute_batch("CREATE TABLE records(id,source,kind,title,channel,due,body,state);
        CREATE TABLE runs(source,result,started,success);
        INSERT INTO records VALUES (1,'yandex','event','All day','','2026-03-29T00:00:00+09:00','DTSTART: 20260329
DTEND: 20260330',''),(2,'yandex','event','Floating','','2026-03-29T01:30:00','DTEND: 20260329T043000Z',''),(3,'lms','assignment','Later','','2026-03-29T21:15:00Z','course: id: 501','backlog');").unwrap();
    let s = load_in_zone(&db, moscow("2026-03-29T12:00:00Z").unwrap(), Zone::London).unwrap();
    assert!(s.tomorrow.is_empty());
    assert_eq!(s.today[0].when.format("%d %H:%M").to_string(), "29 00:00");
    assert_eq!(
        s.today[0].end.unwrap().format("%d %H:%M").to_string(),
        "30 00:00"
    );
    assert_eq!(
        s.today[1].when.format("%H:%M %z").to_string(),
        "02:30 +0100"
    );
    assert_eq!(
        s.today[1].end.unwrap().format("%H:%M %z").to_string(),
        "05:30 +0100"
    );
    assert_eq!(s.deadlines[0].course_id, Some(501));
    assert_eq!(
        s.deadlines[0].when.format("%d %H:%M").to_string(),
        "29 22:15"
    );
}

#[test]
fn retired_chat_start_page_opens_my_day_in_saved_and_transferred_preferences() {
    use cu_brief_desktop::preferences::{Language, Start};
    let mut expected = Preferences::default();
    expected.language = Language::En;
    expected.device.scale = 125;

    let mut saved = serde_json::to_value(&expected).unwrap();
    saved["dashboard"]["start"] = json!("chat");
    assert_eq!(
        Preferences::decode(&serde_json::to_vec(&saved).unwrap()).unwrap(),
        expected
    );

    let mut transfer: serde_json::Value =
        serde_json::from_slice(&expected.export(true).unwrap()).unwrap();
    transfer["dashboard"]["start"] = json!("chat");
    let restored = Preferences::default()
        .import(&serde_json::to_vec(&transfer).unwrap(), true)
        .unwrap();
    assert_eq!(restored, expected);
    assert_eq!(restored.dashboard.start, Start::Day);
    assert_eq!(
        serde_json::to_value(restored).unwrap()["dashboard"]["start"],
        "day"
    );
}

#[test]
fn calendar_week_start_defaults_to_monday_and_survives_transfer() {
    let mut prefs = Preferences::default();
    let mut legacy = serde_json::to_value(&prefs).unwrap();
    legacy["dates"]
        .as_object_mut()
        .unwrap()
        .remove("sunday_first");
    assert!(
        !Preferences::decode(&serde_json::to_vec(&legacy).unwrap())
            .unwrap()
            .dates
            .sunday_first
    );
    prefs.dates.sunday_first = true;
    let bytes = prefs.export(false).unwrap();
    assert!(
        Preferences::default()
            .import(&bytes, false)
            .unwrap()
            .dates
            .sunday_first
    );
    let mut invalid: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
    invalid["dates"]["sunday_first"] = json!("true");
    assert!(prefs
        .import(&serde_json::to_vec(&invalid).unwrap(), false)
        .is_err());
}
