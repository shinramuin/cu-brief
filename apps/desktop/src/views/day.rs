use super::*;
use iced::widget::column;

fn day_heading(item: &Item, today: chrono::NaiveDate, l: Language) -> String {
    let d = item.when.date_naive();
    let name = l.day(d, today);
    if d == today || today.succ_opt() == Some(d) {
        format!("{name}  ·  {}", l.date(d))
    } else {
        name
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

impl Ui {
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

    pub(super) fn day(self, app: &App, width: f32) -> E<'_> {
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

    pub(super) fn assessments(self, app: &App) -> E<'_> {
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
}
