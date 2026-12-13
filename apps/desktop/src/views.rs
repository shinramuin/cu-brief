use crate::personalize::Edit;
use crate::{design::Ui, keyboard, now, App, Message, Page};
use cu_brief_desktop::preferences::{rgb, Dashboard};
mod archive;
mod assessments;
mod catalog;
mod chats;
mod day;
mod discussion;
mod entry;
#[cfg(test)]
mod layout_tests;
mod mail;
mod month;
mod reader;
mod scores;
mod scroll;
mod settings;
mod setup;
mod sources;
use cu_brief_desktop::{
    preferences::Language,
    schedule::{moscow, EventState, Freshness, InactiveDate, Item, Moment},
    sync_progress::{Content, History, Phase},
};
use iced::widget::{
    button, column, container, horizontal_space, row, text, text_input, tooltip, Column, Row, Space,
};
use iced::{alignment, color, font, Alignment, Background, Border, Color, Element, Font, Length};

type E<'a> = Element<'a, Message>;
const BOOK: char = '\u{e063}';
const REFRESH: char = '\u{e148}';
const ARROW: char = '\u{e073}';
const WARN: char = '\u{e192}';
const CAL: char = '\u{e2b8}';
const FLAG: char = '\u{e0d6}';
const EXTERNAL: char = '\u{e0bd}';

type Label<'a> = iced::widget::Container<'a, Message>;
fn skin(bg: Color, line: Color, r: f32) -> container::Style {
    container::Style {
        background: Some(Background::Color(bg)),
        border: Border {
            color: line,
            width: 1.,
            radius: r.into(),
        },
        ..Default::default()
    }
}

pub fn page_name(p: Page, l: Language) -> &'static str {
    match p {
        Page::Day => l.t("Мой день", "My day"),
        Page::Assessments => l.t("Аттестации", "Assessments"),
        Page::Archive => l.t("Архив", "Archive"),
        Page::Sources => l.t("Источники", "Sources"),
        Page::Settings => l.t("Настройки", "Settings"),
    }
}

fn connection_error(raw: &str, l: Language) -> String {
    if raw == "Операция не завершена. Проверь доступ к аккаунту в разделе «Источники»."
    {
        l.t(
            "Не удалось проверить доступ. Попробуй ещё раз.",
            "Access check failed. Try again.",
        )
        .into()
    } else {
        feedback(raw, l)
    }
}

fn feedback(raw: &str, l: Language) -> String {
    if l == Language::Ru {
        return raw.into();
    }
    match raw {
        "Не удалось прочитать настройки." => {
            "Could not read preferences."
        }
        "Не удалось сохранить настройки." => {
            "Could not save preferences."
        }
        "Фоновая операция прервалась." => {
            "The background operation was interrupted."
        }
        "Пока нет локального архива. Подключи аккаунт ЦУ и запусти синхронизацию." => {
            "No local archive yet. Connect your CU account and run a refresh."
        }
        "У этой записи нет ссылки на сайт." => {
            "This record has no website link."
        }
        "Не удалось открыть ссылку." => "Could not open the link.",
        "Операция не завершена. Проверь доступ к аккаунту в разделе «Источники»." => {
            "Operation incomplete. Check your account in Sources."
        }
        "Не удалось завершить вход. Проверь доступ в источниках." => {
            "Sign-in could not finish. Check access in Sources."
        }
        "Не найден CU Brief CLI. Укажи путь в CU_BRIEF_CLI." => {
            "CU Brief CLI was not found. Set CU_BRIEF_CLI to its path."
        }
        "Не указан каталог архива." => "The archive directory is unavailable.",
        "Не удалось прочитать ответ CU Brief CLI." => {
            "Could not read the CU Brief CLI response."
        }
        "Недоступен ввод" => "The input stream is unavailable.",
        "Нет подключённых источников. Открой «Источники» и войди через ЦУ." => {
            "No connected sources. Use CU sign-in in Sources."
        }
        "Не удалось запустить загрузчик CU Brief." => {
            "Could not start the CU Brief importer."
        }
        "Потеряна связь с загрузчиком." => {
            "Lost contact with the importer."
        }
        "Не удалось прочитать отчёт загрузчика." => {
            "Could not read the import report."
        }
        "Не все источники обновлены." => "Some sources did not update.",
        "Загрузчик завершился без полного отчёта." => {
            "The importer finished with an incomplete report."
        }
        "Обновление прервалось. Проверь доступ к источникам." => {
            "Import interrupted. Check source access."
        }
        "Не удалось загрузить содержимое из локального архива." => {
            "Could not load this entry from the local archive."
        }
        "Не удалось прочитать текст записи." => {
            "Could not read the archived text."
        }
        "Не удалось открыть сохранённый файл или его папку." => {
            "Could not open the saved file or its folder."
        }
        other => other,
    }
    .into()
}

pub fn view(app: &App) -> E<'_> {
    iced::widget::responsive(move |size| app.ui().at_width(size.width).layout(app, size.width))
        .into()
}

impl Ui {
    fn for_course(self, item: &Item, p: &Dashboard) -> Self {
        let course_color = item
            .course_id
            .and_then(|id| p.courses.get(&id))
            .and_then(|c| c.color.as_deref())
            .and_then(rgb)
            .map(crate::design::color);
        Self {
            course_color,
            ..self
        }
    }
    fn context(self, item: &Item) -> &str {
        if self.concise && item.source == "lms" && item.context.ends_with(')') {
            if let Some((short, alias)) = item.context.rsplit_once(" (") {
                if alias.chars().any(|c| c.is_ascii_alphabetic()) {
                    return short;
                }
            }
        }
        &item.context
    }
    fn input_style(self) -> impl Fn(&iced::Theme, text_input::Status) -> text_input::Style {
        move |_, s| text_input::Style {
            background: self.bg.into(),
            border: Border {
                color: if s == text_input::Status::Focused {
                    self.accent
                } else {
                    self.border
                },
                width: 1.,
                radius: 6.into(),
            },
            icon: self.muted,
            placeholder: self.muted,
            value: self.text,
            selection: crate::design::blend(self.bg, self.accent, 0.42),
        }
    }
    fn label<'a>(
        self,
        s: impl Into<String>,
        size: u16,
        c: Color,
        weight: font::Weight,
        level: usize,
    ) -> Label<'a> {
        let s = s.into();
        let weight = if self.device.font == cu_brief_desktop::preferences::Typeface::Serif
            && weight == font::Weight::Semibold
        {
            font::Weight::Bold
        } else {
            weight
        };
        let t = text(s.clone())
            .font(Font {
                weight,
                ..self.font()
            })
            .size(self.size(size))
            .line_height(text::LineHeight::Relative(
                self.device.leading as f32 / 100.,
            ))
            .color(c)
            .shaping(text::Shaping::Advanced)
            .wrapping(text::Wrapping::WordOrGlyph);
        #[cfg(target_os = "linux")]
        return container(crate::accessibility::label(t.into(), s, level));
        #[cfg(not(target_os = "linux"))]
        container(t)
    }

    fn body<'a>(self, s: impl Into<String>, n: u16, c: Color) -> Label<'a> {
        self.label(s, n, c, font::Weight::Normal, 0)
    }

    fn bold<'a>(self, s: impl Into<String>, n: u16, c: Color) -> Label<'a> {
        self.label(s, n, c, font::Weight::Semibold, 0)
    }

    fn heading<'a>(self, s: impl Into<String>, n: u16, c: Color, level: usize) -> Label<'a> {
        self.label(s, n, c, font::Weight::Semibold, level)
    }

    fn glyph<'a>(self, ch: char, size: u16, c: Color) -> iced::widget::Text<'a> {
        text(ch.to_string())
            .font(Font::with_name("lucide"))
            .size(size)
            .color(c)
    }

    fn line<'a>(self) -> E<'a> {
        container(Space::new(Length::Fill, 1))
            .style(move |_| container::Style::default().background(self.border))
            .into()
    }

    fn vline<'a>(self, c: Color, w: u16) -> E<'a> {
        container(Space::new(w, Length::Fill))
            .height(Length::Fill)
            .style(move |_| container::Style::default().background(c))
            .into()
    }

    fn divided<'a>(self, first: E<'a>, second: E<'a>, share: u16, inset: f32) -> E<'a> {
        // Only the content can define the height inside a scrollable. Drawing
        // a separate fill-height rule here passes infinity to Tiny Skia.
        row![
            container(first).width(Length::FillPortion(share)),
            iced::widget::stack![
                container(second)
                    .padding(iced::Padding {
                        left: inset,
                        ..Default::default()
                    })
                    .width(Length::Fill),
                self.vline(self.border, 1)
            ]
            .width(Length::FillPortion(100 - share))
        ]
        .spacing(self.gap(inset))
        .height(Length::Shrink)
        .into()
    }

    fn pill<'a>(self, c: Color, size: u16) -> E<'a> {
        container(Space::new(size, size))
            .style(move |_| skin(c, c, 10.))
            .into()
    }

    fn panel<'a>(self, e: impl Into<E<'a>>) -> E<'a> {
        container(e)
            .width(Length::Fill)
            .padding(if self.short_labels { 6 } else { 18 })
            .style(move |_| skin(self.surface, self.border, 10.))
            .into()
    }

    fn press_style(self, state: button::Status, fill: Color, edge: Color) -> button::Style {
        let raised = matches!(state, button::Status::Hovered | button::Status::Pressed);
        // Idle flat links and rows already sit on the page. A transparent
        // colored fill would still submit a rounded shape to the renderer.
        if !raised && fill == self.bg && edge == self.bg {
            return button::Style {
                text_color: self.text,
                ..Default::default()
            };
        }
        button::Style {
            background: Some(if raised { self.raised } else { fill }.into()),
            border: Border {
                color: if matches!(state, button::Status::Hovered) {
                    self.muted
                } else {
                    edge
                },
                width: 1.,
                radius: 7.into(),
            },
            text_color: self.text,
            ..Default::default()
        }
    }

    fn press<'a>(
        self,
        e: impl Into<E<'a>>,
        msg: Message,
        enabled: bool,
        fill: Color,
        edge: Color,
        pad: impl Into<iced::Padding>,
        width: Length,
    ) -> E<'a> {
        let b = button(e)
            .style(move |_, state| self.press_style(state, fill, edge))
            .padding(self.pad(pad))
            .width(width)
            .on_press_maybe(enabled.then(|| msg.clone()));
        keyboard::control(b, msg, self.accent, enabled)
    }

    fn action<'a>(self, icon: char, name: &str, msg: Message, enabled: bool) -> E<'a> {
        self.press(
            row![
                self.glyph(icon, 16, self.muted),
                self.bold(name, 14, if enabled { self.text } else { self.muted })
            ]
            .align_y(Alignment::Center)
            .spacing(self.gap(8.0)),
            msg,
            enabled,
            self.bg,
            self.border,
            if self.short_labels { [6, 6] } else { [8, 12] },
            Length::Shrink,
        )
    }

    fn link<'a>(self, name: impl Into<String>, icon: char, msg: Message) -> E<'a> {
        self.press(
            row![
                self.bold(name, 14, self.accent),
                self.glyph(icon, 15, self.accent)
            ]
            .spacing(self.gap(6.0))
            .align_y(Alignment::Center),
            msg,
            true,
            self.bg,
            self.bg,
            [6, 3],
            Length::Shrink,
        )
    }

    fn section<'a>(self, icon: char, name: &str, aside: impl Into<String>) -> E<'a> {
        if self.short_labels {
            let aside = aside.into();
            let label = if aside.is_empty() {
                name.to_owned()
            } else {
                format!("{name} · {aside}")
            };
            return self
                .heading(label, self.title_size.min(16), self.text, 2)
                .into();
        }
        row![
            self.glyph(icon, 23, self.accent),
            self.heading(name, 21, self.text, 2).width(Length::Fill),
            self.body(aside, 14, self.muted)
        ]
        .spacing(self.gap(10.0))
        .align_y(Alignment::Center)
        .into()
    }

    fn stamp(self, raw: &str, l: Language) -> String {
        moscow(raw)
            .map(|t| {
                format!(
                    "{} · {}",
                    l.date(self.dates.zone.at(t).date_naive()),
                    self.dates.time(t)
                )
            })
            .unwrap_or_else(|| l.t("Пока нет", "None yet").into())
    }

    fn clock(self, item: &Item, l: Language) -> String {
        if item.all_day {
            l.t("Весь день", "All day").into()
        } else {
            self.dates.time(item.when)
        }
    }

    fn nav_hint<'a>(self, content: impl Into<E<'a>>, name: &str) -> E<'a> {
        tooltip(
            content,
            self.body(name, 13, self.text),
            tooltip::Position::Bottom,
        )
        .style(move |_| skin(self.surface, self.border, 5.))
        .padding(6)
        .into()
    }

    fn nav(self, app: &App, width: f32) -> E<'_> {
        let progress = app.navigation_progress();
        let narrow = width < 940. * self.device.text as f32 / 100.;
        let phone = width < 550.;
        let l = app.language();
        let brand = row![
            container(self.glyph(BOOK, 21, self.accent))
                .padding(6)
                .style(move |_| skin(self.tint, self.accent_edge, 8.)),
            self.bold("CU Brief", if phone { 16 } else { 20 }, self.text)
        ]
        .spacing(self.gap(9.0))
        .align_y(Alignment::Center);
        if width < 355. * (self.device.text as f32 / 100.).max(1.) {
            return column![
                container(
                    row![
                        self.press(
                            self.nav_hint(
                                self.glyph('\u{e157}', 20, self.accent),
                                page_name(Page::Settings, l)
                            ),
                            Message::Navigate(Page::Settings),
                            true,
                            self.bg,
                            self.border,
                            [7, 9],
                            Length::Shrink
                        ),
                        horizontal_space(),
                        self.action(
                            '\u{e1c0}',
                            l.t("Меню", "Menu"),
                            Message::Edit(Edit::Menu),
                            true
                        )
                    ]
                    .align_y(Alignment::Center)
                )
                .width(Length::Fill)
                .padding(5),
                self.line()
            ]
            .into();
        }
        let mut bar = row![brand, horizontal_space()]
            .spacing(if phone { 2 } else { 7 })
            .align_y(Alignment::Center);
        for p in Page::ALL {
            let icon = p.icon();
            let name = page_name(p, l);
            let active = p == app.page;
            let c = if active { self.accent } else { self.muted };
            let size = if phone { 17 } else { 18 };
            let mut r = row![self.glyph(icon, size, c)]
                .align_y(Alignment::Center)
                .spacing(self.gap(7.0));
            let show_label = !narrow || (active && !phone);
            if show_label {
                r = r.push(self.bold(name, 14, c));
            }
            // The focusable button owns the icon hint so Iced can traverse it at every width.
            let hint = format!("{name} · {}", p.shortcut());
            let contents = self.nav_hint(r, &hint);
            let b = self.press(
                contents,
                Message::Navigate(p),
                true,
                self.bg,
                self.bg,
                [10, if phone && width < 410. { 6 } else { 10 }],
                Length::Shrink,
            );
            let tab = column![
                b,
                container(Space::new(Length::Fill, 2)).style(move |_| container::Style::default()
                    .background(if active {
                        crate::design::blend(self.bg, self.accent, progress)
                    } else {
                        self.bg
                    }))
            ]
            .width(Length::Shrink);
            bar = bar.push(tab);
        }
        column![
            container(bar)
                .width(Length::Fill)
                .padding([if phone { 5 } else { 9 }, if phone { 9 } else { 24 }])
                .align_y(Alignment::Center),
            self.line()
        ]
        .into()
    }

    fn warning<'a>(self, msg: impl Into<String>) -> E<'a> {
        row![
            self.glyph(WARN, 16, self.warning),
            self.body(msg, 13, self.muted).width(Length::Fill)
        ]
        .spacing(self.gap(8.0))
        .align_y(Alignment::Start)
        .into()
    }

    fn header(self, app: &App, width: f32) -> E<'_> {
        let l = app.language();
        let at = self.dates.zone.at(now());
        if app.page == Page::Assessments {
            return self.assessments_header(app, width, at);
        }
        if app.page == Page::Archive
            && !app.needs_setup()
            && app.search.query.picker.is_none()
            && !app.search.query.chat_picker
        {
            let area = width.min(1352.) - self.insets(width).horizontal();
            return self.archive_header(l, area, at, app.search.query.review.is_some());
        }
        if app.page != Page::Day && self.tight {
            return self
                .heading(page_name(app.page, l), self.title_size, self.text, 1)
                .into();
        }
        let date = if self.tight {
            l.compact_date(at.date_naive())
        } else {
            l.weekday(at.date_naive())
        };
        let title = column![
            self.body(
                format!("{date} · {}", self.dates.zone.caption(l)),
                if self.short_labels { 13 } else { 14 },
                self.muted
            ),
            self.heading(page_name(app.page, l), self.title_size, self.text, 1)
        ]
        .spacing(self.gap(3.0));
        if app.page != Page::Day
            || app.selected.is_some()
            || app.needs_setup()
            || (app.archive_error.is_some() && !app.syncing())
        {
            return title.into();
        }
        let area = width.min(1352.) - self.insets(width).horizontal();
        let status_width = self.day_status_width(area);
        let status = self.day_status(app, status_width);
        if status_width == area {
            column![title, status].spacing(self.gap(8.0)).into()
        } else {
            row![
                title.width(Length::Fill),
                container(status).width(status_width)
            ]
            .spacing(self.gap(12.0))
            .align_y(Alignment::Center)
            .into()
        }
    }

    fn copy_record<'a>(self, l: Language, id: i64) -> E<'a> {
        let label = format!("{} #{id}", l.t("Копировать", "Copy"));
        self.press(
            self.bold(label, 13, self.accent),
            Message::CopyRecord(id),
            id > 0,
            self.bg,
            self.bg,
            [5, 6],
            Length::Shrink,
        )
    }

    fn detail<'a>(self, app: &'a App, item: &crate::entry::Selection, width: f32) -> E<'a> {
        let l = app.language();
        if let Some(reader) = &app.reader {
            let matched = app
                .entry
                .as_ref()
                .and_then(|r| r.as_ref().ok())
                .and_then(|d| d.matched.as_ref())
                .filter(|_| reader.id == item.id);
            return self.text_reader(reader, l, matched, width);
        }
        let source = if item.source == "lms" {
            l.t("Открыть в LMS", "Open in LMS")
        } else if item.source == "time" {
            l.t("Открыть в Time", "Open in Time")
        } else {
            l.t("Первоисточник", "Open source")
        };
        let mut nav = row![self.entry_button(
            if app.origin.from_file() {
                l.t("К файлу", "Back to file")
            } else if app.scores.open {
                scores::scores_title(l)
            } else {
                page_name(app.page, l)
            },
            '\u{e04c}',
            Message::CloseItem,
            self.bg
        )]
        .spacing(self.gap(8.))
        .align_y(Alignment::Center);
        let wide_nav = width >= self.size(640);
        if wide_nav {
            nav = nav.push(horizontal_space());
        }
        if item.has_link {
            nav = nav.push(self.entry_button(
                source,
                EXTERNAL,
                Message::OpenSource(item.id),
                self.bg,
            ));
        }
        nav = nav.push(self.copy_record(l, item.id));
        let mut header =
            column![self.heading(&item.original_title, self.title_size.min(32), self.text, 1)];
        let detail = app.entry.as_ref().and_then(|result| result.as_ref().ok());
        let activity = detail
            .and_then(|d| d.facts.get("activity"))
            .map(|v| entry::fact_value("activity", v, l));
        let room = detail
            .filter(|_| item.source == "yandex")
            .and_then(|d| d.facts.get("LOCATION"))
            .map(String::as_str)
            .filter(|s| !item.context.contains(*s));
        let course = [Some(item.context.as_str()), activity, room]
            .into_iter()
            .flatten()
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join("  ·  ");
        if !course.is_empty() {
            header = header.push(self.body(course, 16, self.muted));
        }
        if let Some((at, end, all_day)) = item.interval {
            let when = self.dates.entry_interval(at, end, all_day, l);
            header = header.push(
                row![
                    self.glyph(CAL, 15, self.accent),
                    self.bold(when, 15, self.accent)
                ]
                .spacing(self.gap(8.))
                .align_y(Alignment::Center),
            );
        } else if let Some(at) = item.published {
            let at = self.dates.zone.at(at);
            header = header.push(self.body(
                format!(
                    "{} · {} {}",
                    l.day(at.date_naive(), self.dates.zone.at(now()).date_naive()),
                    self.dates.time(at),
                    self.dates.zone.caption(l)
                ),
                14,
                self.muted,
            ));
        }
        let nav: E = if wide_nav {
            nav.into()
        } else {
            nav.wrap().into()
        };
        let mut c = column![nav, header.spacing(self.gap(7.))].spacing(self.gap(16.));
        let inactive = detail
            .filter(|_| item.source == "yandex")
            .and_then(|d| d.facts.get("state"))
            .and_then(|state| InactiveDate::from_state(state));
        if let Some(state) = inactive {
            c = c.push(self.warning(state.notice(l).to_owned()));
        } else {
            if item.meeting_changed {
                c = c.push(
                    self.warning(
                        l.t(
                            "Ссылка на встречу изменилась. Проверь расписание.",
                            "The meeting link changed. Check your schedule.",
                        )
                        .to_owned(),
                    ),
                );
            }
            for (i, url) in app.meetings.iter().enumerate() {
                c = c.push(self.link(url, EXTERNAL, Message::OpenMeeting(i)));
            }
        }
        c.push(self.entry_contents(app, item, width)).into()
    }

    fn layout(self, app: &App, width: f32) -> E<'_> {
        let l = app.language();
        let narrow = width < 660.;
        let mut content = Column::new().spacing(self.gap(if self.short_labels {
            9.
        } else if narrow {
            14.
        } else {
            22.
        }));
        if app.menu_return.is_some() {
            for page in Page::ALL {
                content = content.push(self.action(
                    page.icon(),
                    page_name(page, l),
                    Message::Navigate(page),
                    true,
                ));
            }
        }
        if app.page != Page::Settings && app.selected.is_none() {
            content = content.push(self.header(app, width));
        }
        let first = app.needs_setup();
        if let Some(err) = app.archive_error.as_ref().filter(|_| !first) {
            content = content.push(self.archive_retry(l, app.loaded, app.reading.active(), err));
        }
        if !app.notice.is_empty() {
            content = content.push(self.warning(feedback(&app.notice, l)));
        }
        if let Some(issue) = app.login.issue(l) {
            content = content.push(self.warning(issue));
        }
        if let Some(item) = &app.selected {
            content = content.push(self.detail(app, item, width));
        } else if first && matches!(app.page, Page::Day | Page::Assessments | Page::Archive) {
            content = content.push(self.setup(app, width));
        } else if !app.loaded && matches!(app.page, Page::Day | Page::Assessments) {
            if app.archive_error.is_none() {
                content = content.push(self.body(
                    l.t("Загружаем расписание…", "Loading schedule…"),
                    15,
                    self.muted,
                ));
            }
        } else {
            content = content.push(match app.page {
                Page::Day => self.day(app, width),
                Page::Assessments => self.assessments(app, width),
                Page::Archive => self.archive(app, width),
                Page::Sources => self.sources(app, width),
                Page::Settings => self.settings(app, width),
            });
        }
        let main = container(content)
            .width(Length::Fill)
            .max_width(if app.reader.is_some() {
                self.size(830)
            } else if app.selected.is_some() {
                1140.
            } else {
                1352.
            })
            .padding(self.insets(width));
        #[cfg(target_os = "linux")]
        let notify = app.access.active;
        #[cfg(not(target_os = "linux"))]
        let notify = false;
        let scroller = scroll::pane(
            container(main)
                .height(Length::Shrink)
                .width(Length::Fill)
                .align_x(alignment::Horizontal::Center),
            &app.scroll,
            notify,
        );
        // The window already clears to the theme's background. A second
        // full-window quad makes software renderers repaint it through a
        // separate clip mask for each damaged region while scrolling.
        column![self.nav(app, width), scroller]
            .width(Length::Fill)
            .height(Length::Fill)
            .into()
    }
}
