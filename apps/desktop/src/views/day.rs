use super::*;
use chrono::{Datelike, NaiveDate};
use cu_brief_desktop::calendar::{last_date, Action as CalendarAction};
use cu_brief_desktop::dashboard::{AgendaTime, DeadlineList};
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
    let noun = cu_brief_desktop::preferences::ru_form(n as u64, ["событие", "события", "событий"]);
    match l {
        Language::Ru => format!("{n} {noun} одновременно"),
        Language::En => format!("{n} simultaneous events"),
    }
}

impl Ui {
    pub(super) fn entry_info<'a>(
        self,
        item: &Item,
        l: Language,
        current: bool,
        time_note: Option<&str>,
    ) -> Column<'a, Message> {
        let mut info = column![self.bold(&item.title, 16, self.text)]
            .width(Length::Fill)
            .spacing(self.gap(3.0));
        let context = (self.metadata && !item.context.is_empty()).then(|| self.context(item));
        match (context, time_note) {
            (Some(label), Some(note)) => {
                info = info.push(self.body(format!("{label} · {note}"), 13, self.muted))
            }
            (Some(text), _) | (_, Some(text)) => info = info.push(self.body(text, 13, self.muted)),
            _ => {}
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

    fn entry<'a>(self, item: &Item, l: Language, event: Option<(NaiveDate, Moment)>) -> E<'a> {
        let current = event.is_some_and(|(day, at)| item.current_on(day, at));
        let color = if current { self.accent } else { self.text };
        let time = event.map_or_else(
            || AgendaTime {
                start: self.clock(item, l),
                end: None,
                note: None,
            },
            |(day, _)| self.dates.agenda_time(item, day, l),
        );
        let info = self.entry_info(item, l, current, time.note.as_deref());
        if self.tight {
            let when = match time.end {
                Some(end) => format!("{} – {end}", time.start),
                None => time.start,
            };
            return self.press(
                column![self.bold(when, 14, color), info].spacing(4),
                Message::Select(item.id),
                true,
                self.bg,
                self.bg,
                [8, 2],
                Length::Fill,
            );
        }
        let mut clock = column![self.bold(time.start, 15, color)].spacing(self.gap(3.));
        if let Some(end) = time.end {
            clock = clock.push(self.body(format!("{} {end}", l.t("до", "to")), 12, self.muted));
        }
        let mut r = row![clock.width(self.size(if self.dates.twelve { 88 } else { 65 }))]
            .spacing(self.gap(10.))
            .align_y(Alignment::Start);
        if event.is_some() {
            r = r.push(
                container(self.pill(if current { self.accent } else { self.muted }, 6))
                    .padding([7, 0]),
            );
        }
        r = r.push(info).push(self.glyph(ARROW, 13, self.muted));
        self.press(
            r,
            Message::Select(item.id),
            true,
            self.bg,
            self.bg,
            [10, 4],
            Length::Fill,
        )
    }

    fn simultaneous_entries<'a>(
        self,
        items: &[&Item],
        l: Language,
        day: NaiveDate,
        at: Moment,
    ) -> E<'a> {
        let mut branch = Column::new().spacing(self.gap(2.0));
        for item in items {
            let current = item.current_on(day, at);
            let time = self.dates.agenda_time(item, day, l);
            let note = time
                .note
                .or_else(|| time.end.map(|end| format!("{} {end}", l.t("до", "until"))));
            let row = row![
                container(self.pill(if current { self.accent } else { self.muted }, 6))
                    .padding([7, 0]),
                self.entry_info(item, l, current, note.as_deref()),
                self.glyph(ARROW, 13, self.muted)
            ]
            .spacing(self.gap(8.0));
            branch = branch.push(self.press(
                row,
                Message::Select(item.id),
                true,
                self.bg,
                self.bg,
                [9, 8],
                Length::Fill,
            ));
        }
        let time = self.dates.agenda_time(items[0], day, l).start;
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

    fn hero<'a>(self, item: &Item, app: &App, width: f32, at: Moment) -> E<'a> {
        let l = app.language();
        let narrow = width < self.size(if self.dates.twelve { 650 } else { 575 });
        let title = self.bold(
            &item.title,
            if self.short_labels {
                16
            } else if narrow {
                18
            } else {
                19
            },
            self.text,
        );
        let title: E = if let Some(c) = self.course_color {
            row![self.pill(c, 8), title]
                .spacing(6)
                .align_y(Alignment::Center)
                .into()
        } else {
            title.into()
        };
        let mut description = column![title].spacing(self.gap(5.0));
        if self.metadata && !item.context.is_empty() {
            description = description.push(self.body(self.context(item), 14, self.muted));
        }
        let primary = self.press(
            description,
            Message::Select(item.id),
            true,
            self.tint,
            self.tint,
            [2, 0],
            Length::Fill,
        );
        let cta = self.press(
            row![
                self.bold(
                    if self.short_labels {
                        l.t("Открыть", "Open")
                    } else {
                        l.t("Открыть задание", "Open assignment")
                    },
                    14,
                    self.accent
                ),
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
            if item.all_day {
                19
            } else if self.short_labels {
                if self.dates.twelve {
                    18
                } else {
                    23
                }
            } else if self.dates.twelve {
                26
            } else {
                30
            },
            self.accent,
        );
        let content: E = if narrow {
            let mut description = column![time, primary].spacing(self.gap(6.0));
            if self.short_labels {
                if let Some(remaining) = item.remaining(at, l) {
                    description = description.push(self.body(remaining, 13, self.accent));
                }
            }
            description.push(cta).into()
        } else {
            row![
                time.width(self.size(if self.dates.twelve { 136 } else { 95 })),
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
            .padding(if self.short_labels {
                8
            } else if self.tight {
                12
            } else if narrow {
                18
            } else {
                22
            })
            .width(Length::Fill);
        container(iced::widget::stack![base, self.vline(self.accent, 4)])
            .style(move |_| skin(self.tint, self.tint, 10.))
            .clip(true)
            .width(Length::Fill)
            .into()
    }

    pub(super) fn deadline_check(self, app: &App, at: Moment) -> E<'_> {
        let l = app.language();
        let active = app.syncing()
            && app
                .sync
                .as_ref()
                .is_some_and(|run| run.scope == cu_brief_desktop::sync_progress::Scope::Deadlines);
        let needs_login = matches!(app.connections.status("lms"), Some("missing" | "signin"));
        let (name, action, icon) = if needs_login {
            (
                l.t("Подключить LMS", "Connect LMS"),
                Message::SourceDetails,
                ARROW,
            )
        } else {
            let name = if active {
                l.t("Проверяем…", "Checking…")
            } else if self.short_labels {
                l.t("Сверить LMS", "Check LMS")
            } else {
                l.t("Проверить в LMS", "Check LMS dates")
            };
            (name, Message::CheckDeadlines, REFRESH)
        };
        let enabled = !app.syncing() && !app.login.running();
        let quick = self.press(
            row![
                self.glyph(icon, 14, self.muted),
                self.bold(name, 13, if enabled { self.text } else { self.muted })
            ]
            .spacing(self.gap(6.))
            .align_y(Alignment::Center),
            action,
            enabled,
            self.bg,
            self.border,
            [5, 9],
            Length::Shrink,
        );
        let mut status = row![quick]
            .spacing(self.gap(10.))
            .align_y(Alignment::Center);
        if self.metadata && !active && app.data.deadline_freshness(at) == Freshness::Fresh {
            if let Some(t) = app
                .data
                .deadline_check
                .as_ref()
                .and_then(|c| moscow(&c.checked))
            {
                let stamp =
                    if self.dates.zone.at(t).date_naive() == self.dates.zone.at(at).date_naive() {
                        self.dates.time(t)
                    } else {
                        self.stamp(&t.to_rfc3339(), l)
                    };
                status = status.push(self.body(
                    format!("{} {stamp}", l.t("Проверено", "Checked")),
                    13,
                    self.muted,
                ));
            }
        }
        status.wrap().into()
    }

    fn deadline_header<'a>(self, app: &'a App, width: f32, count: usize, at: Moment) -> E<'a> {
        let l = app.language();
        let section = self.section(
            FLAG,
            if self.short_labels {
                l.t("Дедлайны", "Deadlines")
            } else {
                l.t("Ближайшие дедлайны", "Upcoming deadlines")
            },
            count.to_string(),
        );
        if self.short_labels && count > 0 {
            return section;
        }
        let status = self.deadline_check(app, at);
        if width < self.size(640) {
            column![section, status].spacing(self.gap(6.)).into()
        } else {
            row![container(section).width(Length::Fill), status]
                .spacing(self.gap(14.))
                .align_y(Alignment::Center)
                .into()
        }
    }

    fn deadlines<'a>(self, app: &'a App, list: &DeadlineList, at: Moment, width: f32) -> E<'a> {
        let l = app.language();
        let pref = &app.saved.dashboard;
        let items = &list.upcoming;
        let overdue = &list.overdue;
        let today = app.data.day.unwrap_or(at.date_naive());
        let mut c =
            column![self.deadline_header(app, width, items.len(), at)].spacing(self.gap(10.0));
        let check = app.data.deadline_check.as_ref();
        let fresh =
            app.data.deadline_freshness(at) == Freshness::Fresh && app.archive_error.is_none();
        if let Some(status) = check.filter(|s| s.changed != 0 || s.missing != 0) {
            if status.changed > 0 {
                let n = status.changed;
                c = c.push(self.warning(match l {
                    Language::Ru => format!(
                        "LMS сообщает об изменениях в заданиях ({n}). Проверь сроки и статусы."
                    ),
                    Language::En => format!(
                        "LMS reports changes to {n} saved assignments. Check dates and status."
                    ),
                }));
            }
            if status.missing > 0 {
                let n = status.missing;
                c = c.push(self.warning(match l {
                    Language::Ru => format!("LMS не подтвердил часть заданий ({n}). Сохранённые записи оставлены до полной загрузки."),
                    Language::En => format!("{n} assignments absent from the LMS feed. Saved entries stay until a full import."),
                }));
            }
        } else if !fresh {
            let checked = check.map(|c| c.checked.as_str()).or_else(|| {
                app.data
                    .pulls
                    .iter()
                    .find(|p| p.source == "lms")
                    .map(|p| p.success.as_str())
            });
            let note = if let Some(t) = checked.and_then(moscow) {
                format!(
                    "{} · {}",
                    l.t(
                        "Дедлайны LMS могут быть устаревшими",
                        "LMS deadlines may be out of date"
                    ),
                    self.stamp(&t.to_rfc3339(), l)
                )
            } else {
                l.t(
                    "Дедлайны LMS ещё не проверены.",
                    "LMS deadlines have not been checked yet.",
                )
                .into()
            };
            c = c.push(self.warning(note));
        }
        if let Some(status) = check.filter(|s| s.pending != 0) {
            let n = status.pending;
            let message = match l {
                Language::Ru => format!(
                    "Материалы загружены не полностью · {n}. Их можно получить в самом задании."
                ),
                Language::En => {
                    format!("Materials pending · {n}. Open an assignment to load them.")
                }
            };
            c = c.push(self.body(message, 13, self.muted));
        }
        let mut prev = None;
        for (i, item) in items
            .iter()
            .take(if app.more { usize::MAX } else { 4 })
            .enumerate()
        {
            let d = item.when.date_naive();
            if prev != Some(d) {
                let label = if self.short_labels {
                    l.day(d, today)
                } else {
                    day_heading(item, today, l)
                };
                let mut date = row![self.heading(label.to_uppercase(), 13, self.muted, 3)]
                    .spacing(self.gap(12.))
                    .align_y(Alignment::Center);
                if i == 0 && !self.short_labels {
                    if let Some(remaining) = item.remaining(at, l) {
                        date = date.push(self.bold(remaining, 13, self.accent));
                    }
                }
                c = c.push(container(date.wrap()).padding([4, 3]));
            }
            c = if i == 0 {
                let c = c.push(self.for_course(item, pref).hero(item, app, width, at));
                if self.short_labels {
                    c.push(self.deadline_check(app, at))
                } else {
                    c
                }
            } else {
                c.push(self.for_course(item, pref).entry(item, l, None))
                    .push(self.line())
            };
            prev = Some(d);
        }
        if let Some(state) = list.empty_state(fresh) {
            c = c.push(self.body(state.label(l), 15, self.muted));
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
                        c = c.push(self.bold(l.day(item.when.date_naive(), today), 13, self.muted));
                        prev = Some(item.when.date_naive());
                    }
                    c = c
                        .push(self.for_course(item, pref).entry(item, l, None))
                        .push(self.line());
                }
            }
        }
        c.into()
    }

    fn calendar_header<'a>(self, app: &App, width: f32, day: NaiveDate) -> E<'a> {
        let l = app.language();
        let selection = &app.calendar;
        let label = if selection.open {
            l.t("Скрыть даты", "Hide dates")
        } else if width < self.size(308) {
            l.t("Дата", "Date")
        } else {
            l.t("Выбрать дату", "Choose date")
        };
        let title = self.section(CAL, l.t("Календарь", "Calendar"), "");
        let choose = self.link(
            label,
            if selection.open { '\u{e074}' } else { ARROW },
            Message::Calendar(CalendarAction::Toggle),
        );
        let mut header = Column::new().spacing(self.gap(8.)).width(Length::Fill);
        if width < self.size(240) {
            header = header.push(title).push(choose);
        } else {
            header = header.push(
                row![container(title).width(Length::Fill), choose]
                    .spacing(self.gap(6.))
                    .align_y(Alignment::Center),
            );
        }
        if selection.open {
            let grid = selection.grid(day, &app.data.calendar);
            let size = width.min(self.size(460));
            header = header.push(
                container(self.month_picker(
                    app,
                    super::month::Picker::Calendar(&grid),
                    size - 36.,
                    day,
                ))
                .width(size),
            );
        } else if let Some(selected) = selection.selected {
            let step = |icon, label: &str, action, enabled| {
                self.press(
                    self.nav_hint(
                        self.glyph(icon, 16, if enabled { self.text } else { self.muted }),
                        label,
                    ),
                    Message::Calendar(action),
                    enabled,
                    self.bg,
                    self.border,
                    [7, 8],
                    Length::Shrink,
                )
            };
            let previous = step(
                '\u{e04c}',
                l.t("Предыдущий день", "Previous day"),
                CalendarAction::Previous,
                selected > day,
            );
            let next = step(
                '\u{e04d}',
                l.t("Следующий день", "Next day"),
                CalendarAction::Next,
                selected < last_date(day),
            );
            let reset = self.link(
                l.t("Сегодня и завтра", "Today and tomorrow"),
                ARROW,
                Message::Calendar(CalendarAction::Reset),
            );
            header = header.push(
                row![row![previous, next].spacing(6.), reset]
                    .spacing(self.gap(10.))
                    .align_y(Alignment::Center)
                    .wrap(),
            );
        }
        header.into()
    }

    fn agenda(self, app: &App, at: Moment, width: f32) -> E<'_> {
        let l = app.language();
        let day = app.data.day.unwrap_or(at.date_naive());
        let fresh = app.data.freshness("yandex", at);
        let mut c = column![self.calendar_header(app, width, day)].spacing(self.gap(10.0));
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
        let chosen = app.calendar.selected;
        let dates = std::iter::once(chosen.unwrap_or(day))
            .chain(day.succ_opt().filter(|_| chosen.is_none()));
        for d in dates {
            let first = d == day;
            let calendar = &app.data.calendar;
            let total = calendar.count(d);
            let caption = if chosen.is_none() {
                l.day(d, day)
            } else if d.year() != day.year() {
                format!("{} {}", l.weekday(d), d.year())
            } else {
                l.weekday(d)
            };
            c = c.push(
                container(
                    row![
                        self.heading(caption, 16, self.text, 3).width(Length::Fill),
                        self.body(
                            if chosen.is_some() || self.short_labels {
                                String::new()
                            } else {
                                l.date(d)
                            },
                            13,
                            self.muted
                        )
                    ]
                    .align_y(Alignment::Center),
                )
                .padding([4, 2]),
            );
            let past = calendar
                .on(d)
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
            let visible: Vec<_> = calendar
                .on(d)
                .filter(|i| !first || app.show_past || i.event_state(at) != EventState::Past)
                .collect();
            if total == 0 {
                let msg =
                    if chosen.is_none() && fresh == Freshness::Fresh && app.archive_error.is_none()
                    {
                        l.t("Нет событий", "No events")
                    } else {
                        l.t(
                            "В сохранённом расписании нет событий",
                            "No events in the saved schedule",
                        )
                    };
                c = c.push(self.body(msg, 14, self.muted));
            }
            if first
                && total > 0
                && past == total
                && fresh == Freshness::Fresh
                && app.archive_error.is_none()
            {
                c = c.push(self.body(
                    l.t("На сегодня больше нет событий.", "No more events today."),
                    14,
                    self.muted,
                ));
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
                    c.push(self.simultaneous_entries(&visible[pos..pos + count], l, d, at))
                } else {
                    c.push(self.entry(item, l, Some((d, at))))
                };
                pos += count;
            }
            if first && chosen.is_none() {
                c = c.push(self.line());
            }
        }
        c.into()
    }

    pub(super) fn day(self, app: &App, width: f32) -> E<'_> {
        let at = self.dates.zone.at(now());
        let p = &app.saved.dashboard;
        let list = DeadlineList::new(&app.data, p, app.show_all);
        let visible_deadlines = p.deadlines || app.show_all;
        let visible_calendar = p.calendar || app.show_all;
        let mut out = Column::new().spacing(self.gap(12.));
        let restricted = !p.deadlines
            || !p.calendar
            || p.horizon.days().is_some()
            || p.courses.values().any(|c| c.hidden);
        if restricted {
            let count = list.hidden;
            let past = list.hidden_overdue;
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
        let content_width = width.min(1352.) - self.insets(width).horizontal();
        let side_by_side = width >= self.size(1100) && visible_deadlines && visible_calendar;
        let task_width = if side_by_side {
            (content_width - self.gap(18.)) * 0.58 - if p.calendar_first { 18. } else { 0. }
        } else {
            content_width
        };
        let calendar_width = if side_by_side {
            (content_width - self.gap(18.)) * 0.42 - if p.calendar_first { 0. } else { 18. }
        } else {
            content_width
        };
        let sections: E = match (visible_deadlines, visible_calendar) {
            (true, true) => {
                let tasks = self.deadlines(app, &list, at, task_width);
                let calendar = self.agenda(app, at, calendar_width);
                let (first, second, ratio) = if p.calendar_first {
                    (calendar, tasks, 42)
                } else {
                    (tasks, calendar, 58)
                };
                if side_by_side {
                    self.divided(first, second, ratio, 18.)
                } else {
                    column![first, self.line(), second]
                        .spacing(self.gap(24.))
                        .into()
                }
            }
            (true, false) => self.deadlines(app, &list, at, task_width),
            (false, true) => self.agenda(app, at, calendar_width),
            (false, false) => Space::new(1, 1).into(),
        };
        out.push(sections).into()
    }
}
