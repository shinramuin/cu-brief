use super::*;
use crate::{
    design::{color, contrast, hex},
    personalize::{Metric, Section},
};
use cu_brief_desktop::preferences::{
    Density, Device, Horizon, Ink, Mode, Motion, Palette, Start, Typeface, Zone,
};
use iced::widget::column;

impl Ui {
    pub(super) fn choice<'a>(self, name: &str, selected: bool, msg: Message) -> E<'a> {
        self.press(
            self.bold(name, 14, if selected { self.accent } else { self.text }),
            msg,
            true,
            if selected { self.tint } else { self.surface },
            if selected {
                self.accent_edge
            } else {
                self.border
            },
            if self.short_labels { [6, 6] } else { [7, 11] },
            Length::Shrink,
        )
    }
    fn choices<'a, T: Copy + PartialEq>(
        self,
        current: T,
        items: &[(T, &str)],
        change: fn(T) -> Edit,
    ) -> E<'a> {
        items
            .iter()
            .fold(Row::new().spacing(self.gap(6.)), |r, (v, n)| {
                r.push(self.choice(n, *v == current, Message::Edit(change(*v))))
            })
            .wrap()
            .into()
    }
    fn field<'a>(self, title: &str, widget: impl Into<E<'a>>) -> E<'a> {
        column![self.bold(title, 15, self.text), widget.into()]
            .spacing(self.gap(8.))
            .into()
    }
    fn toggle<'a>(self, name: &str, on: bool, msg: Edit) -> E<'a> {
        let mark = container(self.bold(
            if on { "✓" } else { "–" },
            14,
            if on { self.accent } else { self.muted },
        ))
        .padding([0, 5])
        .style(move |_| {
            skin(
                if on { self.tint } else { self.bg },
                if on { self.accent_edge } else { self.border },
                5.,
            )
        });
        self.press(
            row![mark, self.body(name, 15, self.text)]
                .align_y(Alignment::Center)
                .spacing(10),
            Message::Edit(msg),
            true,
            self.bg,
            self.bg,
            [5, 0],
            Length::Fill,
        )
    }
    fn swatch<'a>(self, c: Color, w: u16, h: u16) -> E<'a> {
        container(Space::new(w, h))
            .style(move |_| skin(c, self.border, 4.))
            .into()
    }
    fn field_hex<'a>(self, app: &App, k: Ink) -> E<'a> {
        let l = app.language();
        let p = &app.editor.draft.appearance;
        let value = p
            .colors(p.is_dark(app.system_style.dark))
            .get(k)
            .map(str::to_owned)
            .unwrap_or_else(|| hex(self.ink(k)));
        let input = text_input("#RRGGBB", &value)
            .id(text_input::Id::new(format!("color-{k:?}")))
            .on_input(move |s| Message::Edit(Edit::Hex(k, s)))
            .padding(7)
            .width(self.size(113))
            .font(self.font())
            .size(self.size(14))
            .style(self.input_style());
        let input = crate::keyboard::editable(input);
        let mut field = column![
            row![
                self.swatch(self.ink(k), 20, 20),
                self.body(k.name(l), 14, self.text)
            ]
            .align_y(Alignment::Center)
            .spacing(7),
            row![
                input,
                self.link(
                    l.t("Сброс", "Reset"),
                    ARROW,
                    Message::Edit(Edit::ClearInk(k))
                )
            ]
            .spacing(7)
            .wrap()
        ]
        .spacing(4);
        if rgb(&value).is_none() {
            field = field.push(self.body(
                l.t("Введите цвет в формате #RRGGBB", "Enter a color as #RRGGBB"),
                13,
                self.error,
            ));
        }
        field.into()
    }
    fn palette_tile<'a>(self, app: &App, palette: Palette, name: &str) -> E<'a> {
        let mut p = app.editor.draft.clone();
        p.appearance.palette = palette;
        p.appearance.dark = Default::default();
        p.appearance.light = Default::default();
        let ui = Ui::new(&p, app.system_style.dark);
        let active = app.editor.draft.appearance.palette == palette;
        let colors = row![
            self.swatch(ui.accent, 26, 10),
            self.swatch(ui.surface, 24, 10),
            self.swatch(ui.muted, 24, 10)
        ]
        .spacing(3);
        self.press(
            column![
                colors,
                self.bold(name, 14, if active { self.accent } else { self.text })
            ]
            .spacing(7),
            Message::Edit(Edit::Palette(palette)),
            true,
            if active { self.tint } else { self.surface },
            if active {
                self.accent_edge
            } else {
                self.border
            },
            [10, 12],
            Length::Shrink,
        )
    }
    fn appearance<'a>(self, app: &App) -> E<'a> {
        let l = app.language();
        let p = &app.editor.draft.appearance;
        let dark = p.is_dark(app.system_style.dark);
        let scheme = self.choices(
            p.mode,
            &[
                (Mode::Dark, l.t("Тёмная", "Dark")),
                (Mode::Light, l.t("Светлая", "Light")),
                (Mode::System, l.t("Как в системе", "System")),
            ],
            Edit::Mode,
        );
        let palettes = row![
            self.palette_tile(app, Palette::Amber, l.t("Янтарь", "Amber")),
            self.palette_tile(app, Palette::Sea, l.t("Море", "Sea")),
            self.palette_tile(app, Palette::Iris, l.t("Ирис", "Iris"))
        ]
        .spacing(7)
        .wrap();
        let mut c = column![
            self.field(l.t("Тема", "Theme"), scheme),
            self.field(l.t("Палитра", "Palette"), palettes),
            self.toggle(
                l.t("Высокая контрастность", "High contrast"),
                p.high_contrast,
                Edit::Contrast
            ),
            self.line(),
            self.field_hex(app, Ink::Accent),
            self.link(
                l.t("Подобрать цвет", "Mix a color"),
                ARROW,
                Message::Edit(Edit::Picker)
            )
        ]
        .spacing(self.gap(14.));
        if app.editor.picker {
            let [r, g, b, _] = self.accent.into_rgba8();
            for (i, (name, n)) in [
                (l.t("Красный", "Red"), r),
                (l.t("Зелёный", "Green"), g),
                (l.t("Синий", "Blue"), b),
            ]
            .into_iter()
            .enumerate()
            {
                c = c
                    .push(self.body(format!("{name} · {n}"), 13, self.muted))
                    .push(iced::widget::slider(0..=255, n, move |v| {
                        let mut ch = [r, g, b];
                        ch[i] = v;
                        Message::Edit(Edit::Hex(
                            Ink::Accent,
                            format!("#{:02X}{:02X}{:02X}", ch[0], ch[1], ch[2]),
                        ))
                    }));
            }
        }
        let scheme = if dark {
            l.t("тёмная тема", "dark theme")
        } else {
            l.t("светлая тема", "light theme")
        };
        c = c.push(self.link(
            format!(
                "{} · {scheme}",
                l.t("Дополнительные цвета", "Advanced colors")
            ),
            if app.editor.advanced {
                '\u{e074}'
            } else {
                ARROW
            },
            Message::Edit(Edit::Advanced),
        ));
        if app.editor.advanced {
            for k in Ink::ALL.into_iter().filter(|k| *k != Ink::Accent) {
                c = c.push(self.field_hex(app, k));
            }
        }
        let mut ratios =
            column![self.bold(l.t("Контраст текста", "Text contrast"), 14, self.text)].spacing(4);
        for (name, fg) in [
            (l.t("Основной", "Primary"), self.text),
            (l.t("Вторичный", "Secondary"), self.muted),
            (l.t("Акцент", "Accent"), self.accent),
        ] {
            let ratio = contrast(fg, self.bg)
                .min(contrast(fg, self.surface))
                .min(contrast(fg, self.tint));
            ratios = ratios.push(self.body(
                format!(
                    "{name}   {ratio:.1}∶1  ·  {}",
                    if ratio >= 4.5 {
                        "AA"
                    } else {
                        l.t("ниже 4,5∶1", "below 4.5∶1")
                    }
                ),
                13,
                if ratio >= 4.5 {
                    self.muted
                } else {
                    self.warning
                },
            ));
        }
        let edge = contrast(self.border, self.bg).min(contrast(self.border, self.surface));
        ratios = ratios.push(self.body(
            format!(
                "{}   {edge:.1}∶1 · {}",
                l.t("Граница", "Border"),
                if edge >= 3. {
                    "AA"
                } else {
                    l.t("ниже 3∶1", "below 3∶1")
                }
            ),
            13,
            self.muted,
        ));
        c.push(ratios)
            .push(self.line())
            .push(
                self.field(
                    l.t("Язык интерфейса", "Interface language"),
                    row![
                        self.choice(
                            "Русский",
                            l == Language::Ru,
                            Message::Language(Language::Ru)
                        ),
                        self.choice(
                            "English",
                            l == Language::En,
                            Message::Language(Language::En)
                        )
                    ]
                    .spacing(6)
                    .wrap(),
                ),
            )
            .into()
    }
    fn metric<'a>(self, l: Language, d: Device, m: Metric, title: &str) -> E<'a> {
        let n = m.get(d);
        let (lo, hi) = m.range();
        let controls = row![
            self.press(
                self.bold("−", 17, self.text),
                Message::Edit(Edit::Step(m, -5)),
                n > lo,
                self.surface,
                self.border,
                [5, 11],
                Length::Shrink
            ),
            self.bold(format!("{n}%"), 16, self.accent),
            self.press(
                self.bold("+", 17, self.text),
                Message::Edit(Edit::Step(m, 5)),
                n < hi,
                self.surface,
                self.border,
                [5, 11],
                Length::Shrink
            )
        ]
        .spacing(10)
        .align_y(Alignment::Center)
        .wrap();
        let mut c = column![
            self.field(title, controls),
            iced::widget::slider(lo..=hi, n, move |n| Message::Edit(Edit::Metric(m, n))).step(5u16)
        ]
        .spacing(8);
        if m == Metric::Scale {
            let mut presets = Row::new().spacing(5);
            for v in [100, 110, 125, 150, 175, 200] {
                presets = presets.push(self.choice(
                    &format!("{v}%"),
                    n == v,
                    Message::Edit(Edit::Metric(m, v)),
                ));
            }
            c = c.push(presets.wrap()).push(self.link(
                l.t("Сбросить до 100%", "Reset to 100%"),
                ARROW,
                Message::Edit(Edit::Metric(m, 100)),
            ));
        }
        c.into()
    }
    fn typography<'a>(self, app: &App) -> E<'a> {
        let l = app.language();
        let d = app.editor.draft.device;
        column![
            self.metric(
                l,
                d,
                Metric::Scale,
                l.t("Масштаб интерфейса", "Interface scale")
            ),
            self.line(),
            self.field(
                l.t("Гарнитура", "Font family"),
                self.choices(
                    d.font,
                    &[
                        (Typeface::Inter, "Inter"),
                        (Typeface::Serif, "Liberation Serif"),
                        (Typeface::System, l.t("Системная", "System font"))
                    ],
                    Edit::Font
                )
            ),
            self.metric(l, d, Metric::Text, l.t("Размер текста", "Text size")),
            self.metric(
                l,
                d,
                Metric::Leading,
                l.t("Межстрочный интервал", "Line spacing")
            ),
            self.line(),
            self.field(
                l.t("Плотность", "Density"),
                self.choices(
                    d.density,
                    &[
                        (Density::Compact, l.t("Компактная", "Compact")),
                        (Density::Normal, l.t("Обычная", "Normal")),
                        (Density::Spacious, l.t("Просторная", "Spacious"))
                    ],
                    Edit::Density
                )
            ),
            self.field(
                l.t("Уменьшение движения", "Reduced motion"),
                self.choices(
                    d.motion,
                    &[
                        (Motion::System, l.t("Как в системе", "System")),
                        (Motion::Reduce, l.t("Всегда уменьшать", "Always reduce")),
                        (Motion::Full, l.t("Не уменьшать", "Full motion"))
                    ],
                    Edit::Motion
                )
            )
        ]
        .spacing(self.gap(17.))
        .into()
    }
    fn day_preferences<'a>(self, app: &App) -> E<'a> {
        let l = app.language();
        let p = &app.editor.draft.dashboard;
        let opts = [
            (Start::Day, page_name(Page::Day, l)),
            (Start::Assessments, page_name(Page::Assessments, l)),
            (Start::Archive, page_name(Page::Archive, l)),
            (Start::Sources, page_name(Page::Sources, l)),
        ];
        let mut c = column![
            self.field(
                l.t("При запуске", "Start page"),
                self.choices(p.start, &opts, Edit::Start)
            ),
            self.field(
                l.t("Разделы дня", "Day sections"),
                column![
                    self.toggle(
                        l.t("Ближайшие дедлайны", "Upcoming deadlines"),
                        p.deadlines,
                        Edit::Deadlines
                    ),
                    self.toggle(l.t("Календарь", "Calendar"), p.calendar, Edit::Calendar),
                    self.toggle(
                        l.t("Календарь перед дедлайнами", "Calendar before deadlines"),
                        p.calendar_first,
                        Edit::Order
                    )
                ]
            ),
            self.field(
                l.t("Период дедлайнов", "Deadline horizon"),
                self.choices(
                    p.horizon,
                    &[
                        (Horizon::Today, l.t("Сегодня", "Today")),
                        (Horizon::Three, l.t("3 дня", "3 days")),
                        (Horizon::Seven, l.t("7 дней", "7 days")),
                        (Horizon::Fourteen, l.t("14 дней", "14 days")),
                        (Horizon::All, l.t("Все", "All"))
                    ],
                    Edit::Horizon
                )
            ),
            self.toggle(
                l.t(
                    "Раскрывать прошедшие события",
                    "Expand past events by default"
                ),
                p.past,
                Edit::Past
            ),
            self.toggle(
                l.t("Краткие названия курсов", "Concise course labels"),
                p.concise,
                Edit::Concise
            ),
            self.toggle(
                l.t(
                    "Показывать курс и место события",
                    "Show course and location details"
                ),
                p.metadata,
                Edit::Metadata
            ),
            self.line(),
            self.heading(l.t("Курсы LMS", "LMS courses"), 17, self.text, 3)
        ]
        .spacing(self.gap(13.));
        if app.data.courses.is_empty() {
            c = c.push(self.body(
                l.t(
                    "В архиве пока нет курсов с идентификатором LMS.",
                    "No courses with LMS identifiers in this archive yet.",
                ),
                14,
                self.muted,
            ));
        }
        for (&id, name) in &app.data.courses {
            let style = p.courses.get(&id);
            let visible = !style.is_some_and(|c| c.hidden);
            let value = style.and_then(|c| c.color.as_deref());
            let mut palette = Row::new().spacing(5);
            for code in ["#F3AF55", "#72CCC4", "#BAA1E3", "#78A9E0"] {
                let col = color(rgb(code).unwrap());
                let tile =
                    column![self.swatch(col, 21, 10), self.body(code, 11, self.muted)].spacing(3);
                palette = palette.push(self.press(
                    tile,
                    Message::Edit(Edit::CourseColor(id, Some(code.into()))),
                    true,
                    self.surface,
                    if value == Some(code) {
                        self.accent
                    } else {
                        self.border
                    },
                    4,
                    Length::Shrink,
                ));
            }
            c = c
                .push(self.toggle(name, visible, Edit::Course(id)))
                .push(palette.wrap())
                .push(self.link(
                    l.t("Убрать цвет", "Clear color"),
                    ARROW,
                    Message::Edit(Edit::CourseColor(id, None)),
                ))
                .push(self.line());
        }
        c.into()
    }
    fn dates_preferences<'a>(self, app: &App) -> E<'a> {
        let l = app.language();
        let d = app.editor.draft.dates;
        let zones = [
            Zone::Moscow,
            Zone::Utc,
            Zone::London,
            Zone::Yekaterinburg,
            Zone::Novosibirsk,
        ]
        .map(|z| (z, z.tz().name()));
        column![
            self.field(
                l.t("Часовой пояс", "Display timezone"),
                self.choices(d.zone, &zones, Edit::Zone)
            ),
            self.field(
                l.t("Формат времени", "Clock format"),
                row![
                    self.choice(
                        l.t("24 часа", "24-hour"),
                        !d.twelve,
                        Message::Edit(Edit::Clock(false))
                    ),
                    self.choice(
                        l.t("12 часов", "12-hour"),
                        d.twelve,
                        Message::Edit(Edit::Clock(true))
                    )
                ]
                .spacing(5)
                .wrap()
            ),
            self.field(
                l.t("Начало недели в «Аттестациях»", "First day in Assessments"),
                self.choices(
                    d.sunday_first,
                    &[
                        (false, l.t("Понедельник", "Monday")),
                        (true, l.t("Воскресенье", "Sunday"))
                    ],
                    Edit::SundayFirst
                )
            ),
            self.body(
                l.t(
                    "События на весь день сохраняют календарную дату.",
                    "All-day events keep their calendar date."
                ),
                14,
                self.muted
            )
        ]
        .spacing(self.gap(18.))
        .into()
    }
    fn data_preferences<'a>(self, app: &App) -> E<'a> {
        let l = app.language();
        let p = &app.editor.draft;
        let intervals = [
            (30, l.t("30 секунд", "30 seconds")),
            (60, l.t("1 минута", "1 minute")),
            (120, l.t("2 минуты", "2 minutes")),
            (300, l.t("5 минут", "5 minutes")),
        ];
        let timer = self.field(
            l.t(
                "Проверять изменения в локальном архиве",
                "Check for local archive changes",
            ),
            self.choices(p.reread_secs, &intervals, Edit::Interval),
        );
        let imports = self.body(l.t("Импорт с сайтов запускается в «Источниках». Внешний таймер systemd управляется отдельно.",
            "Start a source import in Sources. The external systemd timer is managed separately."),14,self.muted);
        let sources = self.link(
            l.t(
                "Подключения и параметры импорта",
                "Connections and import settings",
            ),
            ARROW,
            Message::SourceDetails,
        );
        let reminders = self.body(
            l.t(
                "Напоминания об учебных событиях в настольном приложении пока недоступны.",
                "Study reminders are currently unavailable in the desktop app.",
            ),
            14,
            self.muted,
        );
        column![timer, imports, sources, self.line(), reminders]
            .spacing(self.gap(15.))
            .into()
    }
    fn transfer<'a>(self, app: &App) -> E<'a> {
        let l = app.language();
        let ed = &app.editor;
        let intro=self.body(l.t("В JSON входят только настройки. Файл экспорта содержит сохранённую версию. Импорт сначала открывается в предпросмотре.",
            "JSON contains preferences only. Export uses your saved configuration. Import opens a preview first."),15,self.text);
        let device = self.toggle(
            l.t(
                "Включать настройки устройства при переносе",
                "Include device settings in transfers",
            ),
            ed.device_transfer,
            Edit::IncludeDevice,
        );
        let device_fields = self.body(
            l.t(
                "Масштаб, гарнитура, размеры, плотность и движение.",
                "Scale, font, sizing, density and motion.",
            ),
            13,
            self.muted,
        );
        let export = self.action(
            EXTERNAL,
            l.t("Экспорт JSON", "Export JSON"),
            Message::Edit(Edit::Export),
            !ed.transfer_busy,
        );
        let import = self.action(
            '\u{e07b}',
            l.t("Импорт JSON", "Import JSON"),
            Message::Edit(Edit::Import),
            !ed.transfer_busy,
        );
        let reset = self.bold(
            l.t("Сброс всех настроек", "Reset all preferences"),
            16,
            self.text,
        );
        let scope=self.body(l.t("Сброс включает оформление, фильтры, язык и параметры импорта. Архив и подключения сохраняются.",
            "Reset includes appearance, filters, language and import choices. Your archive and accounts are preserved."),14,self.muted);
        let mut c = column![
            intro,
            device,
            device_fields,
            row![export, import].spacing(7).wrap(),
            self.line(),
            reset,
            scope
        ]
        .spacing(self.gap(12.));
        if ed.confirm_all {
            let confirmation=self.body(l.t("Подготовить полный сброс? Для записи потребуется нажать «Сохранить изменения».",
                "Prepare a full reset? Save changes to write it to disk."),14,self.warning);
            let confirm = self.choice(
                l.t("Подтвердить сброс", "Confirm reset"),
                false,
                Message::Edit(Edit::ConfirmAll),
            );
            let cancel = self.choice(l.t("Назад", "Back"), false, Message::Edit(Edit::CancelAll));
            c = c
                .push(confirmation)
                .push(row![confirm, cancel].spacing(5).wrap());
        } else {
            c = c.push(self.link(
                l.t("Сбросить все настройки", "Reset all preferences"),
                ARROW,
                Message::Edit(Edit::ResetAll),
            ));
        }
        c.into()
    }
    fn preview<'a>(self, app: &App) -> E<'a> {
        let l = app.language();
        let p = &app.editor.draft;
        let at = p.dates.zone.at(now());
        let date = self.body(
            format!(
                "{} · {}",
                l.weekday(at.date_naive()),
                p.dates.zone.caption(l)
            ),
            13,
            self.muted,
        );
        let deadline = self.panel(
            column![
                self.bold(l.t("Ближайший дедлайн", "Next deadline"), 13, self.muted),
                self.bold(
                    p.dates.time(
                        at.date_naive()
                            .and_hms_opt(17, 0, 0)
                            .and_then(|d| Zone::Moscow.wall(d))
                            .unwrap()
                    ),
                    25,
                    self.accent
                ),
                self.bold(l.t("Разбор выборки", "Sample analysis"), 16, self.text),
                self.body(
                    if !p.dashboard.metadata {
                        ""
                    } else if p.dashboard.concise {
                        l.t("Статистика", "Statistics")
                    } else {
                        l.t("Прикладная статистика", "Applied statistics")
                    },
                    13,
                    self.muted
                )
            ]
            .spacing(4),
        );
        let event = column![
            self.bold(l.t("Календарь", "Calendar"), 14, self.text),
            self.body(
                format!("{}   {}", p.dates.time(at), l.t("Семинар", "Seminar")),
                15,
                self.text
            ),
            self.body(
                if p.dashboard.metadata { "B218" } else { "" },
                13,
                self.muted
            )
        ]
        .spacing(4);
        let mut c = column![
            self.body(l.t("ПРЕДПРОСМОТР", "LIVE PREVIEW"), 12, self.accent),
            self.heading(l.t("Мой день", "My day"), 23, self.text, 3),
            date
        ]
        .spacing(self.gap(8.));
        if p.dashboard.calendar_first && p.dashboard.calendar {
            c = c.push(event)
        } else if p.dashboard.calendar {
            if p.dashboard.deadlines {
                c = c.push(deadline)
            }
            return self.panel(c.push(event));
        }
        if p.dashboard.deadlines {
            c = c.push(deadline)
        }
        self.panel(c)
    }
    pub(super) fn settings<'a>(self, app: &'a App, width: f32) -> E<'a> {
        let l = app.language();
        let ed = &app.editor;
        let section = ed.section;
        let dirty = ed.draft != app.saved || ed.replacement;
        let can_save = dirty && ed.draft.validate().is_ok();
        let save = self.press(
            self.bold(
                if self.short_labels {
                    l.t("Сохранить", "Save")
                } else {
                    l.t("Сохранить изменения", "Save changes")
                },
                14,
                if can_save { self.text } else { self.muted },
            ),
            Message::Edit(Edit::Save),
            can_save,
            if can_save { self.tint } else { self.bg },
            if can_save {
                self.accent_edge
            } else {
                self.border
            },
            [9, 13],
            Length::Shrink,
        );
        let actions = row![
            save,
            self.action(
                '\u{e04c}',
                l.t("Отмена", "Cancel"),
                Message::Edit(Edit::Cancel),
                dirty
            )
        ]
        .spacing(6)
        .wrap();
        let title = self.heading(
            page_name(Page::Settings, l),
            self.title_size.min(32),
            self.text,
            1,
        );
        let head: E = if width > 770. * f32::from(self.device.text) / 100. {
            row![container(title).width(Length::Fill), actions]
                .align_y(Alignment::Center)
                .into()
        } else {
            column![title, actions].spacing(7).into()
        };
        let tabs = |s: Section| {
            let active = section == s;
            let icon = match s {
                Section::Appearance => '\u{e0fa}',
                Section::Text => '\u{e12f}',
                Section::Day => '\u{e1c0}',
                Section::Dates => CAL,
                Section::Data => REFRESH,
                Section::Transfer => '\u{e07b}',
            };
            self.press(
                row![
                    self.glyph(icon, 15, if active { self.accent } else { self.muted }),
                    self.bold(s.title(l), 14, if active { self.accent } else { self.text })
                ]
                .spacing(9)
                .align_y(Alignment::Center),
                Message::Edit(Edit::Section(s)),
                true,
                if active { self.tint } else { self.bg },
                if active { self.accent_edge } else { self.bg },
                [8, 9],
                Length::Shrink,
            )
        };
        let form = match section {
            Section::Appearance => self.appearance(app),
            Section::Text => self.typography(app),
            Section::Day => self.day_preferences(app),
            Section::Dates => self.dates_preferences(app),
            Section::Data => self.data_preferences(app),
            Section::Transfer => self.transfer(app),
        };
        let mut form = column![
            self.heading(section.title(l), self.title_size.min(22), self.text, 2),
            form
        ]
        .spacing(self.gap(16.));
        if section != Section::Transfer || ed.device_transfer {
            form = form.push(self.line()).push(self.link(
                l.t("Сбросить этот раздел", "Reset this section"),
                ARROW,
                Message::Edit(Edit::ResetSection),
            ));
        }
        // Keep the form at the same widget-tree index when editing first makes the draft dirty.
        let mut banner = column![head, self.line()].spacing(self.gap(12.));
        if dirty || !ed.report.is_empty() {
            banner = banner.push(self.body(
                if ed.report.is_empty() {
                    l.t(
                        "Предпросмотр · есть несохранённые изменения",
                        "Preview · unsaved changes",
                    )
                } else {
                    &ed.report
                },
                14,
                if ed.error { self.error } else { self.muted },
            ));
        }
        let mut content = column![banner].spacing(self.gap(12.));
        let recover = keyboard::control(
            button(
                text(if self.short_labels {
                    l.t("Сбросить вид · F9", "Reset look · F9")
                } else {
                    l.t(
                        "Восстановить оформление по умолчанию · F9",
                        "Restore default appearance · F9",
                    )
                })
                .size(13)
                .font(Font::with_name("Inter"))
                .color(Color::WHITE),
            )
            .padding(8)
            .style(|_, _| button::Style {
                background: Some(color!(0x253444).into()),
                border: Border {
                    width: 1.,
                    color: Color::WHITE,
                    radius: 5.into(),
                },
                text_color: Color::WHITE,
                ..Default::default()
            })
            .on_press(Message::Edit(Edit::Recover)),
            Message::Edit(Edit::Recover),
            Color::WHITE,
            true,
        );
        let effective = width / (f32::from(self.device.text) / 100.);
        if effective >= 880. {
            let mut nav = Column::new().spacing(4);
            for s in Section::ALL {
                nav = nav.push(tabs(s));
            }
            nav = nav.push(self.line()).push(recover);
            let edit: E = if effective >= 1190. {
                row![
                    container(form).width(Length::FillPortion(64)),
                    container(self.preview(app)).width(Length::FillPortion(36))
                ]
                .spacing(22)
                .into()
            } else {
                form.push(self.preview(app)).into()
            };
            content = content.push(
                row![
                    container(nav).width(self.size(200)),
                    container(edit).width(Length::Fill)
                ]
                .spacing(self.gap(26.)),
            );
        } else {
            let mut nav = Row::new().spacing(4);
            for s in Section::ALL {
                nav = nav.push(tabs(s));
            }
            if effective < 650. {
                content = content.push(self.action(
                    ARROW,
                    &if self.short_labels {
                        l.t("Разделы", "Sections").to_owned()
                    } else {
                        format!("{} · {}", l.t("Раздел", "Section"), section.title(l))
                    },
                    Message::Edit(Edit::SectionMenu),
                    true,
                ));
                if ed.section_menu {
                    content = content.push(nav.wrap());
                }
            } else {
                content = content.push(nav.wrap());
            }
            content = content.push(self.link(
                l.t("Предпросмотр", "Live preview"),
                if ed.preview { '\u{e074}' } else { ARROW },
                Message::Edit(Edit::Preview),
            ));
            if ed.preview {
                content = content.push(self.preview(app));
            }
            content = content.push(recover).push(self.line()).push(form);
        }
        content.into()
    }
}
