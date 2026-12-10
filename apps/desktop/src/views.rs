use crate::personalize::Edit;
use crate::{design::Ui, keyboard, now, App, Message, Page};
use cu_brief_desktop::preferences::{rgb, Dashboard};
mod entry;
mod settings;
use cu_brief_desktop::{
    preferences::Language,
    schedule::{moscow, EventState, Freshness, Item, Moment},
    sync_progress::{Content, History, Phase},
};
use iced::widget::{
    button, column, container, horizontal_space, row, scrollable, text, text_input, tooltip,
    Column, Row, Space,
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

fn day_heading(item: &Item, today: chrono::NaiveDate, l: Language) -> String {
    let d = item.when.date_naive();
    let name = l.day(d, today);
    if d == today || today.succ_opt() == Some(d) {
        format!("{name}  ·  {}", l.date(d))
    } else {
        name
    }
}

pub fn page_name(p: Page, l: Language) -> &'static str {
    match p {
        Page::Day => l.t("Мой день", "My day"),
        Page::Assessments => l.t("Аттестации", "Assessments"),
        Page::Sources => l.t("Источники", "Sources"),
        Page::Settings => l.t("Настройки", "Settings"),
    }
}

fn simultaneous(n: usize, l: Language) -> String {
    let noun = if n % 10 == 1 && n % 100 != 11 {
        "событие"
    } else if (2..=4).contains(&(n % 10)) && !(12..=14).contains(&(n % 100)) {
        "события"
    } else {
        "событий"
    };
    match l {
        Language::Ru => format!("{n} {noun} одновременно"),
        Language::En => format!("{n} simultaneous events"),
    }
}

fn phase(p: Phase, l: Language) -> &'static str {
    if l == Language::Ru {
        return p.label();
    }
    match p {
        Phase::Queued => "Queued",
        Phase::Reading => "Reading source",
        Phase::Local => "Processing saved files",
        Phase::Files => "Checking linked files",
        Phase::Done => "Updated",
        Phase::Partial => "Partially updated",
        Phase::Failed => "Import failed",
        Phase::Busy => "Skipped · another import is running",
        Phase::Interrupted => "Interrupted",
        Phase::Skipped => "Skipped · import did not start",
    }
}

fn history(h: History, l: Language) -> &'static str {
    match h {
        History::New => l.t("Только новые", "New entries only"),
        History::Full => l.t("Вся история", "Full history"),
        History::Saved => l.t("Отложенные файлы", "Deferred files"),
    }
}

fn content(c: Content, l: Language) -> &'static str {
    match c {
        Content::Text => l.t("Текст и документы", "Text and documents"),
        Content::Ocr => l.t("Текст и OCR", "Text and OCR"),
        Content::All => l.t("Всё, включая речь", "Everything, including speech"),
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
        "Подключение проверено." => "Connection checked.",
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
        "Загрузчик завершился без полного отчёта." => {
            "The importer finished with an incomplete report."
        }
        "Обновление прервалось. Проверь доступ к источникам." => {
            "Import interrupted. Check source access."
        }
        "Не удалось загрузить содержимое из локального архива." => "Could not load this entry from the local archive.",
        "Не удалось прочитать текст записи." => "Could not read the archived text.",
        "Не удалось открыть сохранённый файл или его папку." => "Could not open the saved file or its folder.",
        other => other,
    }
    .into()
}

pub fn view(app: &App) -> E<'_> {
    iced::widget::responsive(move |size| {
        let ui = app.ui();
        Ui {
            tight: size.width < 350. * ui.device.text as f32 / 100.,
            ..ui
        }
        .layout(app, size.width)
    })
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

    fn pill<'a>(self, c: Color, size: u16) -> E<'a> {
        container(Space::new(size, size))
            .style(move |_| skin(c, c, 10.))
            .into()
    }

    fn panel<'a>(self, e: impl Into<E<'a>>) -> E<'a> {
        container(e)
            .width(Length::Fill)
            .padding(18)
            .style(move |_| skin(self.surface, self.border, 10.))
            .into()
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
            .style(move |_, state| button::Style {
                background: Some(
                    if matches!(state, button::Status::Hovered | button::Status::Pressed) {
                        self.raised
                    } else {
                        fill
                    }
                    .into(),
                ),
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
            })
            .padding(self.pad(pad))
            .width(width)
            .on_press_maybe(enabled.then(|| msg.clone()));
        if enabled {
            keyboard::control(b, msg, self.accent)
        } else {
            b.into()
        }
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
            [8, 12],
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
        let narrow = width < 820. * self.device.text as f32 / 100.;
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
        if width < 345. * self.device.text as f32 / 100. {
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
        for (p, icon) in [
            (Page::Day, '\u{e1c0}'),
            (Page::Assessments, '\u{e233}'),
            (Page::Sources, '\u{e038}'),
            (Page::Settings, '\u{e157}'),
        ] {
            let name = page_name(p, l);
            let active = p == app.page;
            let c = if active { self.accent } else { self.muted };
            let mut r = row![self.glyph(icon, if phone { 17 } else { 18 }, c)]
                .align_y(Alignment::Center)
                .spacing(self.gap(7.0));
            let show_label = !narrow || (active && !phone);
            if show_label {
                r = r.push(self.bold(name, 14, c));
            }
            // The focusable button owns the icon hint so Iced can traverse it at every width.
            let contents: E = if show_label {
                r.into()
            } else {
                self.nav_hint(r, name)
            };
            let b = self.press(
                contents,
                Message::Navigate(p),
                true,
                self.bg,
                self.bg,
                [10, if phone && width < 355. { 6 } else { 10 }],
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

    fn entry_info<'a>(self, item: &Item, l: Language, current: bool) -> Column<'a, Message> {
        let mut info = column![self.bold(&item.title, 16, self.text)]
            .width(Length::Fill)
            .spacing(self.gap(3.0));
        if self.metadata && !item.context.is_empty() {
            info = info.push(self.body(self.context(item), 13, self.muted));
        }
        if let Some(c) = self.course_color {
            info = column![row![self.pill(c, 8), info]
                .spacing(6)
                .align_y(Alignment::Center)]
            .width(Length::Fill);
        }
        if current {
            info = info.push(self.bold(l.t("Сейчас", "Now"), 13, self.accent));
        }
        info
    }

    fn entry<'a>(self, item: &Item, l: Language, agenda: bool, current: bool) -> E<'a> {
        if self.tight {
            return self.press(
                column![
                    self.bold(self.clock(item, l), 14, self.accent),
                    self.entry_info(item, l, current)
                ]
                .spacing(4),
                Message::Select(item.clone()),
                true,
                self.bg,
                self.bg,
                [8, 2],
                Length::Fill,
            );
        }
        let mut r = row![self
            .bold(
                self.clock(item, l),
                15,
                if current { self.accent } else { self.text }
            )
            .width(self.size(if self.dates.twelve { 82 } else { 65 }))]
        .spacing(self.gap(10.0))
        .align_y(Alignment::Start);
        if agenda {
            r = r.push(
                container(self.pill(if current { self.accent } else { self.muted }, 6))
                    .padding([7, 0]),
            );
        }
        r = r
            .push(self.entry_info(item, l, current))
            .push(self.glyph(ARROW, 13, self.muted));
        self.press(
            r,
            Message::Select(item.clone()),
            true,
            self.bg,
            self.bg,
            [10, 4],
            Length::Fill,
        )
    }

    fn simultaneous_entries<'a>(self, items: &[&Item], l: Language, at: Moment) -> E<'a> {
        let mut branch = Column::new().spacing(self.gap(2.0));
        for item in items {
            let current = item.event_state(at) == EventState::Current;
            let row = row![
                container(self.pill(if current { self.accent } else { self.muted }, 6))
                    .padding([7, 0]),
                self.entry_info(item, l, current),
                self.glyph(ARROW, 13, self.muted)
            ]
            .spacing(self.gap(8.0));
            branch = branch.push(self.press(
                row,
                Message::Select((*item).clone()),
                true,
                self.bg,
                self.bg,
                [9, 8],
                Length::Fill,
            ));
        }
        let time = self.clock(items[0], l);
        let list = column![
            self.bold(simultaneous(items.len(), l), 14, self.muted),
            iced::widget::stack![branch, self.vline(self.border, 1)]
        ]
        .spacing(self.gap(6.0));
        if self.tight {
            return column![self.bold(time, 15, self.text), list]
                .spacing(self.gap(5.))
                .into();
        }
        row![
            self.bold(time, 15, self.text)
                .width(self.size(if self.dates.twelve { 82 } else { 65 })),
            list.width(Length::Fill)
        ]
        .padding([5, 4])
        .spacing(self.gap(10.0))
        .into()
    }

    fn hero<'a>(self, item: &Item, app: &App, width: f32) -> E<'a> {
        let l = app.language();
        let narrow = width < 620. || self.device.text > 120 && width < 1450.;
        let title = self.bold(&item.title, if narrow { 18 } else { 19 }, self.text);
        let title: E = if let Some(c) = self.course_color {
            row![self.pill(c, 8), title]
                .spacing(6)
                .align_y(Alignment::Center)
                .into()
        } else {
            title.into()
        };
        let primary = self.press(
            column![
                title,
                self.body(
                    if self.metadata {
                        self.context(item)
                    } else {
                        ""
                    },
                    14,
                    self.muted
                )
            ]
            .spacing(self.gap(5.0)),
            Message::Select(item.clone()),
            true,
            self.tint,
            self.tint,
            [2, 0],
            Length::Fill,
        );
        let cta = self.press(
            row![
                self.bold(l.t("Открыть задание", "Open assignment"), 14, self.accent),
                self.glyph(EXTERNAL, 15, self.accent)
            ]
            .spacing(self.gap(6.0))
            .align_y(Alignment::Center),
            Message::OpenSource(item.id),
            true,
            self.tint,
            self.tint,
            [5, 0],
            Length::Shrink,
        );
        let time = self.bold(
            self.clock(item, l),
            if item.all_day { 19 } else { 30 },
            self.accent,
        );
        let content: E = if narrow {
            column![time, primary, cta].spacing(self.gap(6.0)).into()
        } else {
            row![
                time.width(95),
                container(Space::new(1, 48))
                    .style(move |_| container::Style::default().background(self.accent_edge)),
                primary,
                cta
            ]
            .spacing(self.gap(15.0))
            .align_y(Alignment::Center)
            .into()
        };
        let base = container(content)
            .padding(if narrow { 18 } else { 22 })
            .width(Length::Fill);
        container(iced::widget::stack![base, self.vline(self.accent, 4)])
            .style(move |_| skin(self.tint, self.tint, 10.))
            .clip(true)
            .width(Length::Fill)
            .into()
    }

    fn deadlines(self, app: &App, at: Moment, width: f32) -> E<'_> {
        let l = app.language();
        let pref = &app.saved.dashboard;
        let visible = |r: &&Item| {
            app.show_all
                || !r
                    .course_id
                    .and_then(|id| pref.courses.get(&id))
                    .is_some_and(|s| s.hidden)
        };
        let items: Vec<_> = app
            .data
            .deadlines
            .iter()
            .filter(visible)
            .filter(|r| {
                app.show_all
                    || pref
                        .horizon
                        .days()
                        .is_none_or(|n| (r.when.date_naive() - at.date_naive()).num_days() < n)
            })
            .collect();
        let overdue: Vec<_> = app.data.overdue.iter().filter(visible).collect();
        let today = at.date_naive();
        let mut c = column![self.section(
            FLAG,
            l.t("Ближайшие дедлайны", "Upcoming deadlines"),
            items.len().to_string()
        )]
        .spacing(self.gap(10.0));
        let mut prev = None;
        for (i, item) in items
            .iter()
            .take(if app.more { usize::MAX } else { 4 })
            .enumerate()
        {
            let d = item.when.date_naive();
            if prev != Some(d) {
                c = c.push(
                    container(self.heading(
                        day_heading(item, today, l).to_uppercase(),
                        13,
                        self.muted,
                        3,
                    ))
                    .padding([4, 3]),
                );
            }
            c = if i == 0 {
                c.push(self.for_course(item, pref).hero(item, app, width))
            } else {
                c.push(self.for_course(item, pref).entry(item, l, false, false))
                    .push(self.line())
            };
            prev = Some(d);
        }
        if items.is_empty() {
            c = c.push(self.body(
                l.t(
                    "Нет дедлайнов для этого периода и фильтров.",
                    "No deadlines match this period and these filters.",
                ),
                15,
                self.muted,
            ));
        }
        if items.len() > 4 {
            c = c.push(self.link(
                if app.more {
                    l.t("Свернуть список", "Show fewer")
                } else {
                    l.t("Все дедлайны", "All deadlines")
                },
                ARROW,
                Message::MoreDeadlines,
            ));
        }
        if !overdue.is_empty() {
            let name = if app.overdue {
                l.t("Скрыть просроченные", "Hide overdue")
            } else {
                l.t("Просроченные задания", "Overdue assignments")
            };
            c = c.push(self.action(
                if app.overdue { '\u{e074}' } else { ARROW },
                &format!("{name} ({})", overdue.len()),
                Message::ToggleOverdue,
                true,
            ));
            if app.overdue {
                let mut prev = None;
                for item in overdue {
                    if prev != Some(item.when.date_naive()) {
                        c = c.push(self.bold(l.date(item.when.date_naive()), 13, self.muted));
                        prev = Some(item.when.date_naive());
                    }
                    c = c
                        .push(self.for_course(item, pref).entry(item, l, false, false))
                        .push(self.line());
                }
            }
        }
        c.into()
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

    fn agenda(self, app: &App, at: Moment) -> E<'_> {
        let l = app.language();
        let day = app.data.day.unwrap_or(at.date_naive());
        let fresh = app.data.freshness("yandex", at);
        let mut c = column![self.section(CAL, l.t("Календарь", "Calendar"), l.date(day))]
            .spacing(self.gap(10.0));
        if fresh != Freshness::Fresh || app.archive_error.is_some() {
            let pull = app.data.pulls.iter().find(|p| p.source == "yandex");
            c = c.push(
                self.warning(match pull.filter(|p| !p.success.is_empty()) {
                    Some(p) => format!(
                        "{} · {}",
                        l.t(
                            "Сохранённое расписание может быть устаревшим",
                            "Saved schedule may be out of date"
                        ),
                        self.stamp(&p.success, l)
                    ),
                    None => l
                        .t(
                            "Пока нет подтверждённой загрузки календаря.",
                            "Calendar has no successful refresh yet.",
                        )
                        .to_owned(),
                }),
            );
        }
        for (index, items) in [&app.data.today, &app.data.tomorrow].iter().enumerate() {
            let first = index == 0;
            let d = if first { day } else { day.succ_opt().unwrap() };
            let caption = l.day(d, at.date_naive());
            c = c.push(
                container(
                    row![
                        self.heading(caption, 16, self.text, 3),
                        horizontal_space(),
                        self.body(
                            if first { String::new() } else { l.date(d) },
                            13,
                            self.muted
                        )
                    ]
                    .align_y(Alignment::Center),
                )
                .padding([4, 2]),
            );
            let past = items
                .iter()
                .filter(|i| i.event_state(at) == EventState::Past)
                .count();
            if first && past > 0 {
                let name = if app.show_past {
                    l.t("Свернуть прошедшие", "Hide past events")
                } else {
                    l.t("Прошедшие события", "Past events")
                };
                c = c.push(self.action(
                    if app.show_past { '\u{e074}' } else { ARROW },
                    &format!("{name} ({past})"),
                    Message::TogglePast,
                    true,
                ));
            }
            let visible: Vec<_> = items
                .iter()
                .filter(|i| !first || app.show_past || i.event_state(at) != EventState::Past)
                .collect();
            if items.is_empty() {
                let msg = if fresh == Freshness::Fresh && app.archive_error.is_none() {
                    l.t("Нет событий", "No events")
                } else {
                    l.t(
                        "В сохранённом расписании нет событий",
                        "No events in the saved schedule",
                    )
                };
                c = c.push(self.body(msg, 14, self.muted));
            }
            let mut pos = 0;
            while pos < visible.len() {
                let item = visible[pos];
                let count = if item.all_day {
                    1
                } else {
                    visible[pos..]
                        .iter()
                        .take_while(|r| !r.all_day && r.when == item.when)
                        .count()
                };
                c = if count > 1 {
                    c.push(self.simultaneous_entries(&visible[pos..pos + count], l, at))
                } else {
                    c.push(self.entry(item, l, true, item.event_state(at) == EventState::Current))
                };
                pos += count;
            }
            if first {
                c = c.push(self.line());
            }
        }
        c.into()
    }

    fn summary(self, app: &App) -> (String, bool) {
        let l = app.language();
        if let Some(run) = &app.sync {
            let n = run.sources.len();
            if run.result.is_none() {
                if n == 0 {
                    return (
                        l.t("Подготовка обновления…", "Preparing refresh…").into(),
                        false,
                    );
                }
                return (
                    format!(
                        "{} {} {} {}",
                        l.t("Проверено", "Checked"),
                        run.counts().checked,
                        l.t("из", "of"),
                        n
                    ),
                    false,
                );
            }
            if n == 0 {
                return if run.result.as_ref().is_some_and(Result::is_err) {
                    (
                        l.t("Обновление не выполнено", "Refresh did not complete")
                            .into(),
                        true,
                    )
                } else {
                    (
                        l.t("Нет отложенных файлов", "No deferred files").into(),
                        false,
                    )
                };
            }
            let mut label = run.summary(l);
            if app.run_history == History::Saved {
                label = format!("{} · {label}", l.t("Локальные файлы", "Local files"));
            }
            let c = run.counts();
            let unexpected = run.result.as_ref().is_some_and(Result::is_err) && c.updated == n;
            if unexpected {
                label.push_str(l.t(" · ошибка отчёта", " · report error"));
            }
            return (label, c.updated != n || unexpected);
        }
        let latest = app
            .data
            .pulls
            .iter()
            .filter_map(|p| moscow(&p.success))
            .max();
        (
            match latest {
                Some(t) => format!(
                    "{} · {}",
                    l.t("Последняя загрузка", "Latest successful import"),
                    self.stamp(&t.to_rfc3339(), l)
                ),
                None if !app.loaded && app.archive_error.is_none() => {
                    l.t("Читаем архив…", "Reading archive…").into()
                }
                None => l
                    .t("Нет успешных загрузок", "No successful imports yet")
                    .into(),
            },
            false,
        )
    }

    fn refresh(self, app: &App) -> E<'_> {
        let l = app.language();
        let busy = app.syncing();
        self.action(
            REFRESH,
            if busy {
                l.t("Обновляем…", "Refreshing…")
            } else if app.sync_options.history == History::Saved {
                l.t("Обработать файлы", "Process files")
            } else {
                l.t("Обновить", "Refresh")
            },
            Message::Sync,
            !busy && !app.connecting,
        )
    }

    fn day_status(self, app: &App) -> E<'_> {
        let l = app.language();
        let (msg, warning) = self.summary(app);
        let status = row![
            self.glyph(
                if warning { WARN } else { REFRESH },
                17,
                if warning { self.warning } else { self.muted }
            ),
            self.bold(msg, 14, self.text).width(Length::Fill)
        ]
        .spacing(self.gap(8.0))
        .align_y(Alignment::Center);
        let mut group = column![status].spacing(self.gap(2.0));
        if app.syncing() {
            if let Some(src) = app.sync.as_ref().and_then(|r| {
                r.sources
                    .iter()
                    .find(|s| matches!(s.phase, Phase::Reading | Phase::Files | Phase::Local))
            }) {
                group = group.push(self.body(
                    format!("{} · {}", l.source(&src.key), phase(src.phase, l)),
                    13,
                    self.muted,
                ));
            }
        }
        group = group.push(self.link(l.t("Подробнее", "Details"), ARROW, Message::SourceDetails));
        if self.tight {
            return column![group, self.refresh(app)]
                .spacing(self.gap(6.))
                .into();
        }
        row![group.width(Length::Fill), self.refresh(app)]
            .align_y(Alignment::Center)
            .spacing(self.gap(10.0))
            .into()
    }

    fn header(self, app: &App, width: f32) -> E<'_> {
        let l = app.language();
        let at = self.dates.zone.at(now());
        let title = column![
            self.body(
                format!(
                    "{}   ·   {}",
                    l.weekday(at.date_naive()),
                    self.dates.zone.caption(l)
                ),
                14,
                self.muted
            ),
            self.heading(page_name(app.page, l), 34, self.text, 1)
        ]
        .spacing(self.gap(3.0));
        if app.page != Page::Day || app.selected.is_some() {
            return title.into();
        }
        if width < 660. {
            column![title, self.day_status(app)]
                .spacing(self.gap(8.0))
                .into()
        } else {
            row![
                title.width(Length::Fill),
                container(self.day_status(app)).width(if width >= 1100. { 445 } else { 340 })
            ]
            .spacing(self.gap(12.0))
            .align_y(Alignment::Center)
            .into()
        }
    }

    fn day(self, app: &App, width: f32) -> E<'_> {
        let at = self.dates.zone.at(now());
        let p = &app.saved.dashboard;
        let visible_deadlines = p.deadlines || app.show_all;
        let visible_calendar = p.calendar || app.show_all;
        let mut out = Column::new().spacing(self.gap(12.));
        let restricted = !p.deadlines
            || !p.calendar
            || p.horizon.days().is_some()
            || p.courses.values().any(|c| c.hidden);
        if restricted {
            let hidden = |r: &Item| {
                r.course_id
                    .and_then(|id| p.courses.get(&id))
                    .is_some_and(|s| s.hidden)
            };
            let count = app
                .data
                .deadlines
                .iter()
                .filter(|r| {
                    !p.deadlines
                        || hidden(r)
                        || p.horizon.days().is_some_and(|n| {
                            (r.when.date_naive() - at.date_naive()).num_days() >= n
                        })
                })
                .count();
            let past = app
                .data
                .overdue
                .iter()
                .filter(|r| !p.deadlines || hidden(r))
                .count();
            let events = if p.calendar {
                0
            } else {
                app.data.today.len() + app.data.tomorrow.len()
            };
            let l = app.language();
            let msg = if app.show_all {
                l.t("Показано всё", "Showing everything").into()
            } else if l == Language::Ru {
                format!(
                    "Скрыто фильтрами · дедлайны {count} · просрочено {past} · события {events}"
                )
            } else {
                format!(
                    "Hidden by preferences · deadlines {count} · overdue {past} · events {events}"
                )
            };
            let links = iced::widget::row![
                self.link(
                    if app.show_all {
                        l.t("Вернуть фильтры", "Use filters")
                    } else {
                        l.t("Показать всё", "Show all")
                    },
                    ARROW,
                    Message::Edit(Edit::ShowAll)
                ),
                self.link(
                    l.t("Настроить", "Customize"),
                    ARROW,
                    Message::Edit(Edit::DashboardSettings)
                )
            ]
            .spacing(5)
            .wrap();
            let mut active = Vec::new();
            if let Some(days) = p.horizon.days() {
                active.push(if days == 1 {
                    l.t("Сегодня", "Today").into()
                } else {
                    format!("{} · {days}", l.t("Период в днях", "Horizon in days"))
                });
            }
            for (off, ru, en) in [
                (!p.deadlines, "Дедлайны скрыты", "Deadlines hidden"),
                (!p.calendar, "Календарь скрыт", "Calendar hidden"),
            ] {
                if off {
                    active.push(l.t(ru, en).into());
                }
            }
            for (id, style) in &p.courses {
                if style.hidden {
                    let name = app
                        .data
                        .courses
                        .get(id)
                        .cloned()
                        .unwrap_or_else(|| format!("LMS #{id}"));
                    active.push(format!("{} · {name}", l.t("Скрыт курс", "Hidden course")));
                }
            }
            if !app.show_all {
                out = out.push(self.body(active.join("  /  "), 13, self.muted));
            }
            out = out.push(self.body(msg, 13, self.muted)).push(links);
        }
        let sections: E = match (visible_deadlines, visible_calendar) {
            (true, true) => {
                let tasks = self.deadlines(app, at, width);
                let calendar = self.agenda(app, at);
                let (first, second, ratio) = if p.calendar_first {
                    (calendar, tasks, 42)
                } else {
                    (tasks, calendar, 58)
                };
                if width >= 1100. * self.device.text as f32 / 100. {
                    row![
                        container(first).width(Length::FillPortion(ratio)),
                        iced::widget::stack![
                            container(second)
                                .padding(iced::Padding {
                                    left: 18.,
                                    ..Default::default()
                                })
                                .width(Length::Fill),
                            self.vline(self.border, 1)
                        ]
                        .width(Length::FillPortion(100 - ratio))
                    ]
                    .spacing(self.gap(18.))
                    .height(Length::Shrink)
                    .into()
                } else {
                    column![first, self.line(), second]
                        .spacing(self.gap(24.))
                        .into()
                }
            }
            (true, false) => self.deadlines(app, at, width),
            (false, true) => self.agenda(app, at),
            (false, false) => Space::new(1, 1).into(),
        };
        out.push(sections).into()
    }

    fn assessments(self, app: &App) -> E<'_> {
        let l = app.language();
        let mut c = column![self.section(
            '\u{e233}',
            l.t("Зачёты, контрольные и защиты", "Tests, exams and defenses"),
            app.data.assessments.len().to_string()
        )]
        .spacing(self.gap(10.0));
        if app.data.assessments.is_empty() {
            c = c.push(self.body(
                l.t(
                    "В сохранённом календаре нет предстоящих аттестаций.",
                    "No upcoming assessments in the saved calendar.",
                ),
                15,
                self.muted,
            ));
        }
        let mut prev = None;
        for r in &app.data.assessments {
            if prev != Some(r.when.date_naive()) {
                c = c.push(self.bold(
                    day_heading(r, self.dates.zone.at(now()).date_naive(), l),
                    14,
                    self.muted,
                ));
                prev = Some(r.when.date_naive());
            }
            c = c.push(self.entry(r, l, false, false)).push(self.line());
        }
        c.into()
    }

    fn check(self, app: &App, key: &str) -> (&'static str, Color) {
        let l = app.language();
        let v = app.checks.get(key).and_then(|v| v.as_str());
        match v {
            Some("ok") => (l.t("Доступ есть", "Access verified"), self.success),
            Some("signin") => (l.t("Нужен вход", "Sign-in required"), self.warning),
            Some("missing") => (l.t("Не подключён", "Disconnected"), self.muted),
            Some("keyring") => (l.t("Хранилище закрыто", "Keyring locked"), self.warning),
            Some("alternate") => (
                l.t("По результату загрузки", "Verified during import"),
                self.muted,
            ),
            Some("unavailable") => (l.t("Недоступен", "Unavailable"), self.error),
            _ if app.checking => (l.t("Проверяем", "Checking"), self.muted),
            _ => (l.t("Нет проверки", "Not checked"), self.muted),
        }
    }

    fn selector(self, app: &App, is_history: bool) -> E<'_> {
        let l = app.language();
        let open = app.menu == Some(is_history);
        let selected = if is_history {
            history(app.sync_options.history, l)
        } else {
            content(app.sync_options.content, l)
        };
        let title = if is_history {
            l.t("Что обработать", "Import range")
        } else {
            l.t("Содержимое", "Content")
        };
        let msg = if is_history {
            Message::ToggleHistoryMenu
        } else {
            Message::ToggleContentMenu
        };
        let mut c = column![
            self.body(title, 13, self.muted),
            self.press(
                row![
                    self.body(selected, 15, self.text).width(Length::Fill),
                    self.glyph(if open { '\u{e074}' } else { '\u{e071}' }, 15, self.accent)
                ]
                .spacing(self.gap(6.0))
                .align_y(Alignment::Center),
                msg,
                !app.syncing(),
                self.bg,
                self.border,
                [8, 10],
                Length::Fill
            )
        ]
        .spacing(self.gap(4.0));
        if open {
            let opts: Vec<(&str, Message)> = if is_history {
                [History::New, History::Full, History::Saved]
                    .into_iter()
                    .map(|h| (history(h, l), Message::SetHistory(h)))
                    .collect()
            } else {
                [Content::Text, Content::Ocr, Content::All]
                    .into_iter()
                    .map(|p| (content(p, l), Message::SetContent(p)))
                    .collect()
            };
            for (name, msg) in opts {
                c = c.push(self.press(
                    self.body(
                        name,
                        14,
                        if name == selected {
                            self.accent
                        } else {
                            self.text
                        },
                    ),
                    msg,
                    true,
                    self.raised,
                    self.border,
                    [7, 9],
                    Length::Fill,
                ));
            }
        }
        c.width(Length::Fill).into()
    }

    fn agent_drafts(self, app: &App) -> E<'_> {
        let l = app.language();
        let mut panel = column![
            self.bold(l.t("Черновики агента", "Agent drafts"), 18, self.text),
            self.action(
                REFRESH,
                if app.drafts.is_some() {
                    l.t("Обновить список", "Refresh drafts")
                } else {
                    l.t("Показать черновики", "Show drafts")
                },
                Message::ListDrafts,
                !app.draft_busy
            ),
        ]
        .spacing(self.gap(8.));
        let result = match app.draft_status.as_str() {
            "sent" => l.t("Time подтвердил отправку.", "Time confirmed delivery."),
            "changed" => l.t(
                "Аккаунт или разговор не прошёл повторную проверку. Откройте черновик ещё раз.",
                "The account or conversation could not be reverified. Open the draft again.",
            ),
            "discarded" => l.t("Черновик убран.", "Draft discarded."),
            "unconfirmed" | "rejected" => crate::draft_review::status(&app.draft_status, l),
            _ => "",
        };
        if !result.is_empty() {
            panel = panel.push(self.body(result, 15, self.text));
        }
        if let Some(rows) = app.drafts.as_ref().and_then(|v| v.as_array()) {
            if rows.is_empty() {
                panel = panel.push(self.body(
                    l.t("Нет черновиков для проверки.", "No drafts awaiting review."),
                    14,
                    self.muted,
                ));
            }
            for d in rows {
                let (Some(id), Some(dest), Some(src)) = (
                    d["id"].as_str(),
                    d["destination"].as_str(),
                    d["source"].as_str(),
                ) else {
                    continue;
                };
                let label = format!("{} · {}", l.source(src), dest);
                panel = panel.push(self.action(
                    ARROW,
                    &label,
                    Message::ReviewDraft(id.to_owned()),
                    !app.draft_busy,
                ));
                if let Some(subject) = d["subject"].as_str().filter(|s| !s.is_empty()) {
                    panel = panel.push(self.body(subject, 14, self.muted));
                }
                if let Some(state) = d["state"].as_str().filter(|s| *s != "pending") {
                    panel = panel.push(self.body(
                        crate::draft_review::status(state, l),
                        14,
                        self.muted,
                    ));
                }
            }
        }
        self.panel(panel)
    }
    fn sources(self, app: &App, width: f32) -> E<'_> {
        let l = app.language();
        let mut c = Column::new().spacing(self.gap(14.0));
        let (msg, warn) = self.summary(app);
        let state: E = if warn {
            self.warning(msg)
        } else {
            self.bold(msg, 15, self.text).into()
        };
        let status: E = if self.tight {
            column![state, self.refresh(app)]
                .spacing(self.gap(8.))
                .into()
        } else {
            row![container(state).width(Length::Fill), self.refresh(app)]
                .align_y(Alignment::Center)
                .spacing(self.gap(8.))
                .into()
        };
        let mut options = column![status].spacing(self.gap(12.0));
        let selectors: E = if width < 620. {
            column![self.selector(app, true), self.selector(app, false)]
                .spacing(self.gap(10.0))
                .into()
        } else {
            row![self.selector(app, true), self.selector(app, false)]
                .spacing(self.gap(12.0))
                .into()
        };
        options = options.push(selectors);
        options = options
            .push(self.body(
                match app.sync_options.content {
                    Content::Text => l.t(
                        "Сообщения и текст документов. Оригиналы файлов сохраняются.",
                        "Message and document text. Original files are saved.",
                    ),
                    Content::Ocr => l.t(
                        "Текст документов и OCR для изображений и сканов. Оригиналы сохраняются.",
                        "Document text and OCR for images and scans. Original files are saved.",
                    ),
                    Content::All => l.t(
                        "Текст, OCR и расшифровка речи. Оригиналы сохраняются.",
                        "Text, OCR and speech transcription. Original files are saved.",
                    ),
                },
                14,
                self.muted,
            ))
            .push(self.body(
                match app.sync_options.history {
                    History::New => l.t(
                        "Для изменений в старых записях выбери «Вся история».",
                        "Choose Full history to pick up edits to older entries.",
                    ),
                    History::Full => l.t(
                        "Повторная проверка истории учитывает изменения и удаления.",
                        "Rechecks history for edits and removals.",
                    ),
                    History::Saved => l.t(
                        "Обрабатываются сохранённые файлы без обращения к сайтам.",
                        "Processes saved files offline.",
                    ),
                },
                13,
                self.muted,
            ));
        if let Some(run) = &app.sync {
            let n = run.counts();
            let tally = match l {
                Language::Ru => format!(
                    "Проверено {} из {} · Обновлено {} · Пропущено {} · Частично {} · Ошибок {}",
                    n.checked,
                    run.sources.len(),
                    n.updated,
                    n.skipped,
                    n.partial,
                    n.failed
                ),
                Language::En => format!(
                    "Checked {} of {} · Updated {} · Skipped {} · Partial {} · Failed {}",
                    n.checked,
                    run.sources.len(),
                    n.updated,
                    n.skipped,
                    n.partial,
                    n.failed
                ),
            };
            options = options.push(self.body(tally, 13, self.muted));
            if let Some(Err(message)) = &run.result {
                if message != "Обновление завершено с замечаниями." {
                    options = options.push(self.warning(feedback(message, l)));
                }
            }
            if app.syncing() && !run.sources.is_empty() {
                options = options.push(
                    iced::widget::progress_bar(0.0..=run.sources.len() as f32, n.checked as f32)
                        .height(4),
                );
            }
        }
        c = c.push(self.panel(options));
        let verify = self.action(
            REFRESH,
            if app.checking {
                l.t("Проверяем…", "Checking…")
            } else {
                l.t("Проверить доступ", "Check access")
            },
            Message::Check,
            !app.checking,
        );
        let signin = self.action(
            '\u{e110}',
            if app.connecting {
                l.t("Выполняется вход…", "Signing in…")
            } else {
                l.t("Вход через ЦУ", "CU sign-in")
            },
            Message::Connect,
            !app.connecting && !app.syncing(),
        );
        c = c.push(row![verify, signin].spacing(self.gap(6.0)).wrap());
        c = c.push(self.agent_drafts(app));
        let mut keys = vec!["handlog", "lms", "time", "mail", "yandex"];
        if app
            .sync
            .as_ref()
            .is_some_and(|r| r.get("telegram").is_some())
            || app.data.pulls.iter().any(|p| p.source == "telegram")
        {
            keys.push("telegram");
        }
        for key in keys {
            let p = app.data.pulls.iter().find(|p| p.source == key);
            let mut cell = column![self.bold(l.source(key), 17, self.text)].spacing(self.gap(4.0));
            if ["lms", "time", "mail", "yandex"].contains(&key) {
                let (s, col) = self.check(app, key);
                cell = cell.push(
                    row![self.pill(col, 7), self.body(s, 13, col)]
                        .align_y(Alignment::Center)
                        .spacing(self.gap(6.0)),
                );
            }
            if let Some(s) = app.sync.as_ref().and_then(|r| r.get(key)) {
                let inc = matches!(
                    s.phase,
                    Phase::Busy
                        | Phase::Partial
                        | Phase::Failed
                        | Phase::Skipped
                        | Phase::Interrupted
                );
                let mut value = phase(s.phase, l).to_owned();
                if s.records > 0 {
                    value.push_str(&format!(" · {} {}", s.records, l.t("зап.", "records")));
                }
                cell = if inc {
                    cell.push(self.warning(value))
                } else {
                    cell.push(self.body(value, 14, self.muted))
                };
            } else if let Some(p) = p {
                let result = match p.result.as_str() {
                    "ok" => l.t("Успешно", "Successful"),
                    "running" => l.t("Выполняется", "Running"),
                    "partial" => l.t("Частично", "Partial"),
                    "failed" => l.t("Ошибка", "Failed"),
                    _ => l.t("Нет подтверждения", "Unconfirmed"),
                };
                cell = cell.push(self.body(
                    format!("{} · {}", result, self.stamp(&p.started, l)),
                    13,
                    self.muted,
                ));
            }
            cell = cell.push(self.body(
                format!(
                    "{} · {}",
                    l.t("Последняя успешная загрузка", "Last successful import"),
                    self.stamp(p.map(|p| p.success.as_str()).unwrap_or(""), l)
                ),
                13,
                self.muted,
            ));
            c = c.push(cell).push(self.line());
        }
        if !app.checked_at.is_empty() {
            c = c.push(self.body(
                format!(
                "{} {} {}",
                l.t("Доступ проверен в", "Access checked at"),
                moscow(&app.checked_at).map(|t|self.dates.time(t)).unwrap_or_default(),
                self.dates.zone.caption(l)
            ),
                13,
                self.muted,
            ));
        }
        c.into()
    }

    fn detail<'a>(self, app: &'a App, item: &Item, width: f32) -> E<'a> {
        let l = app.language();
        if let Some(reader) = &app.reader {
            return self.text_reader(reader, l);
        }
        let source = if item.source == "lms" {
            l.t("Открыть в LMS", "Open in LMS")
        } else {
            l.t("Первоисточник", "Open source")
        };
        let nav = row![
            self.entry_button(
                page_name(app.page, l),
                '\u{e04c}',
                Message::CloseItem,
                self.bg
            ),
            horizontal_space(),
            self.entry_button(source, EXTERNAL, Message::OpenSource(item.id), self.bg)
        ]
        .spacing(self.gap(8.))
        .align_y(Alignment::Center);
        let mut when = format!(
            "{} · {}",
            l.weekday(item.when.date_naive()),
            self.clock(item, l)
        );
        if let Some(end) = item.end {
            when = format!(
                "{when} – {} {}",
                l.date(end.date_naive()),
                self.dates.time(end)
            );
        }
        let mut header = column![self.heading(&item.original_title, 32, self.text, 1)];
        let activity = app
            .entry
            .as_ref()
            .and_then(|result| result.as_ref().ok())
            .and_then(|d| d.facts.get("activity"))
            .map(|v| entry::fact_value("activity", v, l));
        let course = [Some(item.context.as_str()), activity]
            .into_iter()
            .flatten()
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join("  ·  ");
        if !course.is_empty() {
            header = header.push(self.body(course, 16, self.muted));
        }
        header = header.push(
            row![
                self.glyph(CAL, 15, self.accent),
                self.bold(
                    format!("{when} {}", self.dates.zone.caption(l)),
                    15,
                    self.accent
                )
            ]
            .spacing(self.gap(8.))
            .align_y(Alignment::Center),
        );
        let mut c = column![nav, header.spacing(self.gap(7.))].spacing(self.gap(16.));
        for (i, url) in app.meetings.iter().enumerate() {
            c = c.push(self.link(url, EXTERNAL, Message::OpenMeeting(i)));
        }
        c.push(self.entry_contents(app, item, width)).into()
    }

    fn layout(self, app: &App, width: f32) -> E<'_> {
        let l = app.language();
        let narrow = width < 660.;
        let mut content = Column::new().spacing(self.gap(if narrow { 14. } else { 22. }));
        if app.nav_open {
            for page in [Page::Day, Page::Assessments, Page::Sources, Page::Settings] {
                content = content.push(self.action(
                    ARROW,
                    page_name(page, l),
                    Message::Navigate(page),
                    true,
                ));
            }
        }
        if app.page != Page::Settings && app.selected.is_none() {
            content = content.push(self.header(app, width));
        }
        if let Some(err) = &app.archive_error {
            content = content.push(self.warning(feedback(err, l)));
        }
        if !app.notice.is_empty() {
            content = content.push(self.warning(feedback(&app.notice, l)));
        }
        if let Some(item) = &app.selected {
            content = content.push(self.detail(app, item, width));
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
                Page::Assessments => self.assessments(app),
                Page::Sources => self.sources(app, width),
                Page::Settings => self.settings(app, width),
            });
        }
        let main = container(content)
            .width(Length::Fill)
            .max_width(if app.selected.is_some() { 1140 } else { 1352 })
            .padding(if narrow { [17, 14] } else { [24, 28] });
        let scroller = scrollable(
            container(main)
                .height(Length::Shrink)
                .width(Length::Fill)
                .align_x(alignment::Horizontal::Center),
        )
        .id(scrollable::Id::new("main"))
        .on_scroll(|v| Message::Scrolled(v.absolute_offset().y))
        .height(Length::Fill);
        container(column![self.nav(app, width), scroller])
            .width(Length::Fill)
            .height(Length::Fill)
            .style(move |_| container::Style {
                background: Some(self.bg.into()),
                text_color: Some(self.text),
                ..Default::default()
            })
            .into()
    }
}
