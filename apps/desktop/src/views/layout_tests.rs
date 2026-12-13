//! Exercise actual Iced layout constraints without opening a window, using the
//! existing CPU renderer. Scrollers give their content infinite vertical space.

use super::*;
use cu_brief_desktop::{preferences::Preferences, snapshots::LoadError};
use iced::advanced::{layout, widget::Tree};
use iced::Size;

fn cpu() -> iced::Renderer {
    iced::Renderer::Secondary(iced_tiny_skia::Renderer::new(
        Font::DEFAULT,
        iced::Pixels(16.),
    ))
}

fn layout_in_scroller(element: E<'_>, width: f32, renderer: &iced::Renderer) -> Size {
    fn verify(node: &layout::Node, width: f32) {
        let bounds = node.bounds();
        for n in [bounds.x, bounds.y, bounds.width, bounds.height] {
            assert!(n.is_finite(), "non-finite widget geometry {bounds:?}");
        }
        assert!(
            bounds.height >= 0. && bounds.width >= 0. && bounds.width <= width + 1.,
            "widget wider than its viewport {bounds:?} at {width}"
        );
        for child in node.children() {
            verify(child, width);
        }
    }
    let mut tree = Tree::new(element.as_widget());
    let limits = layout::Limits::new(Size::ZERO, Size::new(width, f32::INFINITY));
    let node = element.as_widget().layout(&mut tree, renderer, &limits);
    verify(&node, width);
    node.size()
}

#[test]
fn keyboard_focus_survives_a_busy_button_without_allowing_a_second_press() {
    use iced::{
        advanced::{clipboard, mouse, Layout, Shell},
        keyboard::{key, Event as KeyEvent, Key, Location, Modifiers},
        Event, Point, Rectangle,
    };
    let ui = Ui::new(&Preferences::default(), true);
    let renderer = cpu();
    let bounds = Rectangle::new(Point::ORIGIN, Size::new(280., 60.));
    let check = |ready| ui.action(REFRESH, "Check access", Message::Check, ready);
    let mut tree = Tree::new(check(true).as_widget());
    let mut send = |mut control: E<'_>, event| {
        tree.diff(control.as_widget());
        let node = control.as_widget().layout(
            &mut tree,
            &renderer,
            &layout::Limits::new(Size::ZERO, bounds.size()),
        );
        let mut messages = vec![];
        control.as_widget_mut().on_event(
            &mut tree,
            event,
            Layout::new(&node),
            mouse::Cursor::Available(Point::new(14., 11.)),
            &renderer,
            &mut clipboard::Null,
            &mut Shell::new(&mut messages),
            &bounds,
        );
        messages
    };
    let enter = || {
        Event::Keyboard(KeyEvent::KeyPressed {
            key: Key::Named(key::Named::Enter),
            modified_key: Key::Named(key::Named::Enter),
            physical_key: key::Physical::Code(key::Code::Enter),
            location: Location::Standard,
            modifiers: Modifiers::empty(),
            text: None,
        })
    };
    send(
        check(true),
        Event::Mouse(mouse::Event::ButtonPressed(mouse::Button::Left)),
    );
    assert!(matches!(
        send(
            check(true),
            Event::Mouse(mouse::Event::ButtonReleased(mouse::Button::Left))
        )
        .as_slice(),
        [Message::Check]
    ));
    assert!(send(check(false), enter()).is_empty());
    assert!(matches!(
        send(check(true), enter()).as_slice(),
        [Message::Check]
    ));
    let different = ui.action(REFRESH, "Refresh", Message::Sync(None), true);
    assert!(send(different, enter()).is_empty());
}

#[test]
fn flat_controls_only_paint_chrome_when_interactive() {
    let ui = Ui::new(&Preferences::default(), true);
    for status in [button::Status::Active, button::Status::Disabled] {
        let flat = ui.press_style(status, ui.bg, ui.bg);
        assert!(flat.background.is_none());
        assert_eq!(flat.border.width, 0.);
        assert_eq!(flat.text_color, ui.text);
        let action = ui.press_style(status, ui.bg, ui.border);
        assert_eq!(action.background, Some(ui.bg.into()));
        assert_eq!(action.border.color, ui.border);
        let active = ui.press_style(status, ui.tint, ui.tint);
        assert_eq!(active.background, Some(ui.tint.into()));
    }
    let hovered = ui.press_style(button::Status::Hovered, ui.bg, ui.bg);
    assert_eq!(hovered.background, Some(ui.raised.into()));
    assert_eq!(hovered.border.color, ui.muted);
    assert_eq!(hovered.border.width, 1.);
    let pressed = ui.press_style(button::Status::Pressed, ui.bg, ui.bg);
    assert_eq!(pressed.background, Some(ui.raised.into()));
}

#[test]
fn the_column_divider_stays_within_the_measured_content() {
    let ui = Ui::new(&Preferences::default(), true);
    let renderer = cpu();
    for (left, right, ratio) in [(282., 120., 58), (140., 400., 53), (80., 80., 42)] {
        let view = ui.divided(
            Space::new(Length::Fill, left).into(),
            Space::new(Length::Fill, right).into(),
            ratio,
            18.,
        );
        let size = layout_in_scroller(view, 1120., &renderer);
        assert_eq!(size.height, left.max(right));
        assert_eq!(size.width, 1120.);
    }
}

#[test]
fn archive_recovery_fits_with_large_type_in_a_zoomed_window() {
    let renderer = cpu();
    let mut prefs = Preferences::default();
    for scale in [100., 200.] {
        for text in [100, 150] {
            prefs.device.text = text;
            let width = 390. * 100. / scale;
            let ui = Ui::new(&prefs, true).at_width(width);
            let area = width - ui.insets(width).horizontal();
            for language in [Language::Ru, Language::En] {
                for err in [
                    LoadError::Busy,
                    LoadError::InvalidArchive,
                    LoadError::Missing,
                ] {
                    let view = ui.archive_retry(language, true, false, &err);
                    let size = layout_in_scroller(view, area, &renderer);
                    assert!(size.height > ui.size(40));
                }
            }
        }
    }
}

#[test]
fn keyboard_hint_fits_the_results_heading_without_pushing_down_the_first_row() {
    let renderer = cpu();
    let mut prefs = Preferences::default();
    for (width, scale, text) in [
        (1440., 1., 100),
        (768., 1., 100),
        (390., 1., 100),
        (390., 2., 150),
    ] {
        prefs.device.text = text;
        let width = width / scale;
        let ui = Ui::new(&prefs, true).at_width(width);
        let area = width - ui.insets(width).horizontal();
        for language in [Language::Ru, Language::En] {
            let heading = language.t("Последние сообщения", "Latest messages");
            let [plain, with_hint] = [false, true].map(|arrows| {
                let view = ui.results_header(language, area, heading, "181–195".into(), arrows);
                layout_in_scroller(view, area, &renderer).height
            });
            assert!(plain > 0.);
            assert!(
                (plain - with_hint).abs() <= 1.,
                "{width}: {plain} vs {with_hint}"
            );
        }
    }
}

#[test]
fn archive_filters_reflow_without_burying_results_on_a_phone() {
    use cu_brief_desktop::search::Query;
    let renderer = cpu();
    let mut prefs = Preferences::default();
    for (width, scale, text) in [
        (1440., 1., 100),
        (768., 1., 100),
        (390., 1., 100),
        (390., 2., 150),
        (320., 2., 150),
    ] {
        prefs.device.text = text;
        let width = width / scale;
        let ui = Ui::new(&prefs, true).at_width(width);
        let area = width - ui.insets(width).horizontal();
        for language in [Language::Ru, Language::En] {
            let mut query = Query::text("Сходимость случайных величин и распределений");
            let heights = [false, true].map(|open| {
                let view = ui.archive_controls(&query, language, area, open, false, |_| true);
                layout_in_scroller(view, area, &renderer).height
            });
            if width <= 390. {
                assert!(heights[0] < heights[1] * 0.75, "{heights:?} at {width}");
                if width == 390. {
                    assert!(heights[0] < 128., "{heights:?}");
                }
            } else {
                assert_eq!(heights[0], heights[1]);
            }
            query.edit_text(String::new());
            query.edit_text("Статистика 13".into());
            query.toggle_added_first();
            for open in [true, false] {
                let view = ui.archive_controls(&query, language, area, open, false, |_| true);
                layout_in_scroller(view, area, &renderer);
            }
            query.toggle_phrase();
            query.select_source(Some("yandex"));
            query.toggle_files();
            for open in [true, false] {
                let view = ui.archive_controls(&query, language, area, open, false, |_| true);
                layout_in_scroller(view, area, &renderer);
            }
        }
    }
}

#[test]
fn the_two_refresh_actions_stay_compact_without_squeezing_the_status() {
    let renderer = cpu();
    let mut prefs = Preferences::default();
    for (width, scale, text) in [
        (1440., 1., 100),
        (1280., 1., 100),
        (768., 1., 100),
        (390., 1., 100),
        (768., 1.5, 125),
        (390., 2., 150),
    ] {
        prefs.device.text = text;
        let width = width / scale;
        let ui = Ui::new(&prefs, true).at_width(width);
        let area = ui.day_status_width(width - ui.insets(width).horizontal());
        for l in [Language::Ru, Language::En] {
            let msg = l.t(
                "Дедлайны LMS · изменений 2\nЯндекс Календарь · Обновлено",
                "LMS deadlines · 2 changed\nYandex Calendar · Updated",
            );
            let buttons = sources::Refresh {
                busy: false,
                enabled: true,
                local: false,
                quick: true,
                stop: None,
            };
            let view = ui.day_controls(l, area, (msg.into(), false), None, buttons);
            let size = layout_in_scroller(view, area, &renderer);
            if text == 100 {
                assert!(
                    size.height <= if width > 1100. { 96. } else { 124. },
                    "{size:?} at {width}"
                );
            }
            let view = ui.day_controls(
                l,
                area,
                (msg.into(), true),
                Some("Calendar · 4 / 8".into()),
                sources::Refresh {
                    busy: true,
                    enabled: false,
                    local: true,
                    stop: Some(std::time::Instant::now()),
                    ..buttons
                },
            );
            layout_in_scroller(view, area, &renderer);
        }
    }
}

#[test]
fn narrow_archive_date_leaves_room_for_the_timezone_on_the_same_line() {
    let renderer = cpu();
    let prefs = Preferences::default();
    let at = chrono::DateTime::parse_from_rfc3339("2026-12-13T10:00:00+03:00").unwrap();
    for width in [375., 390., 420.] {
        let ui = Ui::new(&prefs, true).at_width(width);
        let area = width - ui.insets(width).horizontal();
        for language in [Language::Ru, Language::En] {
            let size = layout_in_scroller(
                ui.archive_header(language, area, at, false),
                area,
                &renderer,
            );
            assert!(size.height < 60., "{language:?} at {width}: {size:?}");
        }
    }
}

#[test]
fn message_review_reflows_and_handles_missing_or_stale_sources_and_empty_pages() {
    use cu_brief_desktop::search::{review::Review, SearchError};
    let renderer = cpu();
    let mut prefs = Preferences::default();
    let q = Review::default();
    let result = q.decode(
        serde_json::json!({
            "hours":72,"source":"all","offset":0,"total":0,
            "source_counts":{"time":0,"mail":0,"lms":0,"telegram":0},
            "sources":{
                "lms":{"result":"ok","freshness":"fresh"},
                "time":{"result":"partial","freshness":"stale"},
                "mail":{"result":"failed","freshness":"unavailable"},
                "telegram":{"result":"never synced","freshness":"unavailable"}
            },"items":[]
        })
        .to_string()
        .as_bytes(),
    );
    assert!(result.is_ok());
    for (width, scale, text) in [
        (1440., 1., 100),
        (1280., 1., 100),
        (768., 1., 100),
        (390., 1., 100),
        (390., 2., 150),
        (320., 2., 150),
    ] {
        prefs.device.text = text;
        let width = width / scale;
        let ui = Ui::new(&prefs, true).at_width(width);
        let area = width - ui.insets(width).horizontal();
        for l in [Language::Ru, Language::En] {
            for active in [true, false] {
                let header =
                    layout_in_scroller(ui.archive_header(l, area, now(), active), area, &renderer);
                if width == 390. {
                    assert!(
                        header.height < 75.,
                        "Archive actions displaced the first message: {header:?}"
                    );
                }
            }
            if width == 390. {
                let content = layout_in_scroller(
                    ui.message_review(l, area, q, Some(&result), false),
                    area,
                    &renderer,
                );
                assert!(
                    content.height < 400.,
                    "Controls crowded out the results: {content:?}"
                );
            }
            for value in [None, Some(&result), Some(&Err(SearchError::Unavailable))] {
                layout_in_scroller(ui.message_review(l, area, q, value, true), area, &renderer);
            }
        }
    }
}

#[test]
fn format_choices_reflow_and_collapsing_them_keeps_the_selected_format_visible() {
    use cu_brief_desktop::search::{FileType, Query};
    let renderer = cpu();
    let mut prefs = Preferences::default();
    let mut q = Query::text("lecture");
    q.toggle_name_only();
    for (width, scale, text) in [
        (1440., 1., 100),
        (1280., 1., 100),
        (768., 1., 100),
        (390., 1., 100),
        (390., 2., 150),
        (320., 2., 150),
    ] {
        prefs.device.text = text;
        let width = width / scale;
        let ui = Ui::new(&prefs, true).at_width(width);
        let area = width - ui.insets(width).horizontal();
        for l in [Language::Ru, Language::En] {
            for format in [FileType::All, FileType::Code, FileType::Media] {
                q.set_file_type(format);
                let [compact, expanded] = [false, true].map(|open| {
                    layout_in_scroller(ui.file_controls(&q, l, open), area, &renderer).height
                });
                assert!(compact < expanded);
                if width >= 768. {
                    assert!(compact < 50.);
                }
            }
        }
    }
}
