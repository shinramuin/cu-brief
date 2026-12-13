use super::month::Picker;
use super::*;
use chrono::{Datelike, NaiveDate};
use cu_brief_desktop::assessments::{Action, Scope};
use iced::widget::column;

const PAGE: usize = 16;

fn heading(day: NaiveDate, today: NaiveDate, l: Language) -> String {
    if day == today || Some(day) == today.succ_opt() {
        format!("{} · {}", l.day(day, today), l.date(day))
    } else if day.year() != today.year() {
        format!("{} {}", l.weekday(day), day.year())
    } else {
        l.weekday(day)
    }
}

impl Ui {
    fn assessment_row<'a>(
        &self,
        item: &Item,
        app: &App,
        at: Moment,
        wide: bool,
        late: bool,
    ) -> E<'a> {
        let l = app.language();
        let assignment = item.source == "lms";
        let current = !assignment && item.event_state(at) == EventState::Current;
        let color = if late {
            self.warning
        } else if current || assignment {
            self.accent
        } else {
            self.text
        };
        let icon = if assignment { FLAG } else { CAL };
        let source = if assignment {
            l.t("Дедлайн LMS", "LMS deadline")
        } else {
            l.t("Календарь", "Calendar")
        };
        let origin = row![
            self.glyph(icon, 14, self.muted),
            self.body(source, 13, self.muted)
        ]
        .spacing(6)
        .align_y(Alignment::Center);
        let day = item.when.date_naive().max(at.date_naive());
        let clock = (!assignment).then(|| self.dates.agenda_time(item, day, l));
        let info = self.for_course(item, &app.saved.dashboard).entry_info(
            item,
            l,
            current,
            clock.as_ref().and_then(|c| c.note.as_deref()),
        );
        let start = clock
            .as_ref()
            .map_or_else(|| self.clock(item, l), |c| c.start.clone());
        let end = clock.and_then(|c| c.end);
        let content: E = if !wide {
            let time = end.map_or_else(|| start.clone(), |t| format!("{start} – {t}"));
            column![
                row![self.bold(time, 15, color), origin]
                    .spacing(self.gap(12.))
                    .align_y(Alignment::Center)
                    .wrap(),
                info
            ]
            .spacing(self.gap(5.))
            .into()
        } else {
            let mut clock = column![self.bold(start, 16, color)].spacing(3);
            if let Some(t) = end {
                clock = clock.push(self.body(format!("{} {t}", l.t("до", "to")), 13, self.muted));
            }
            row![
                clock.width(self.size(if self.dates.twelve { 107 } else { 78 })),
                info,
                origin,
                self.glyph(ARROW, 14, self.muted)
            ]
            .spacing(self.gap(12.))
            .align_y(Alignment::Start)
            .into()
        };
        self.press(
            content,
            Message::Select(item.id),
            true,
            self.bg,
            self.bg,
            [12, 3],
            Length::Fill,
        )
    }

    pub(super) fn assessments(self, app: &App, width: f32) -> E<'_> {
        if app.scores.open {
            return self.scores(app, width);
        }
        let l = app.language();
        let at = self.dates.zone.at(now());
        let today = app.data.day.unwrap_or(at.date_naive());
        let plan = &app.plan;
        let list = plan.list(&app.data);
        let available = width.min(1352.) - if width < 660. { 28. } else { 56. };
        let side = available >= self.size(910);
        let month_width = if side {
            self.size(344)
        } else {
            available.min(self.size(460))
        };
        let use_month = !list.days.is_empty();
        let wide = available
            - if side {
                month_width + self.gap(30.)
            } else {
                0.
            }
            >= self.size(510);
        let mut filters = Row::new().spacing(self.gap(7.));
        for (scope, name, count) in [
            (
                Scope::All,
                l.t("Все", "All"),
                list.calendar + list.deadlines,
            ),
            (Scope::Calendar, l.t("Календарь", "Calendar"), list.calendar),
            (
                Scope::Lms,
                if self.short_labels {
                    "LMS"
                } else {
                    l.t("Дедлайны LMS", "LMS deadlines")
                },
                list.deadlines,
            ),
        ] {
            filters = filters.push(self.choice(
                &format!("{name}  {count}"),
                plan.scope == scope,
                Message::Plan(Action::Scope(scope)),
            ));
        }
        if !side && use_month {
            filters = filters.push(self.action(
                CAL,
                if plan.picker {
                    l.t("Скрыть даты", "Hide dates")
                } else if self.short_labels {
                    l.t("Даты", "Dates")
                } else {
                    l.t("Выбрать дату", "Choose date")
                },
                Message::Plan(Action::TogglePicker),
                true,
            ));
        }
        let mut content = column![filters.wrap()].spacing(self.gap(12.));
        let stale: Vec<_> = [
            ("yandex", Scope::Calendar, app.data.freshness("yandex", at)),
            ("lms", Scope::Lms, app.data.deadline_freshness(at)),
        ]
        .into_iter()
        .filter(|(_, scope, freshness)| {
            (plan.scope == Scope::All || *scope == plan.scope) && *freshness != Freshness::Fresh
        })
        .map(|(key, _, _)| l.source(key))
        .collect();
        if !stale.is_empty() {
            content = content.push(self.warning(format!(
                "{} · {}",
                stale.join(", "),
                l.t(
                    "Расписание может быть неполным.",
                    "The schedule may be incomplete."
                )
            )));
        }
        if !side && plan.picker && use_month {
            content = content.push(
                container(self.month_picker(
                    app,
                    Picker::Assessments(&list),
                    month_width - 36.,
                    today,
                ))
                .width(month_width),
            );
        }
        if plan.filtered_by_date() {
            let period = plan
                .selected
                .map(|date| heading(date, today, l))
                .unwrap_or_else(|| l.month(list.month));
            content = content.push(
                row![
                    self.bold(
                        format!("{} · {}", period, list.items.len()),
                        15,
                        self.accent
                    ),
                    self.link(
                        l.t("Все даты", "All dates"),
                        '\u{e04c}',
                        Message::Plan(Action::ClearDate)
                    )
                ]
                .spacing(self.gap(14.))
                .align_y(Alignment::Center)
                .wrap(),
            );
        }
        if list.items.is_empty() {
            let empty = if plan.filtered_by_date() {
                l.t(
                    "На эту дату нет работ по выбранному фильтру.",
                    "No matches for this date and source.",
                )
            } else if !stale.is_empty() {
                l.t(
                    "В локальном архиве пока нет подходящих записей.",
                    "No matching records in the local archive yet.",
                )
            } else {
                l.t(
                    "Нет предстоящих аттестаций по выбранному фильтру.",
                    "No upcoming assessments match this filter.",
                )
            };
            content = content.push(self.body(empty, 15, self.muted));
        }
        let mut rows = Column::new().spacing(self.gap(3.));
        let mut previous = None;
        for item in list
            .items
            .iter()
            .take(if plan.more { usize::MAX } else { PAGE })
        {
            let d = item.when.date_naive().max(today);
            if previous != Some(d) && plan.selected.is_none() {
                rows = rows.push(
                    container(self.heading(
                        heading(d, today, l),
                        15,
                        if d == today { self.accent } else { self.muted },
                        2,
                    ))
                    .padding([9, 3]),
                );
            }
            rows = rows
                .push(self.assessment_row(item, app, at, wide, false))
                .push(self.line());
            previous = Some(d);
        }
        content = content.push(rows);
        if list.items.len() > PAGE {
            let label = if plan.more {
                l.t("Свернуть", "Show fewer").to_owned()
            } else {
                format!(
                    "{} · {}",
                    l.t("Показать ещё", "Show more"),
                    list.items.len() - PAGE
                )
            };
            content = content.push(self.link(label, ARROW, Message::Plan(Action::ToggleAll)));
        }
        if !list.overdue.is_empty() && !plan.filtered_by_date() {
            content = content.push(self.action(
                if plan.overdue { '\u{e074}' } else { ARROW },
                &format!(
                    "{} ({})",
                    l.t("Просроченные работы LMS", "Overdue LMS work"),
                    list.overdue.len()
                ),
                Message::Plan(Action::ToggleOverdue),
                true,
            ));
            if plan.overdue {
                let mut old = Column::new();
                let mut previous = None;
                for item in &list.overdue {
                    let when = item.when.date_naive();
                    if previous != Some(when) {
                        old = old.push(self.bold(heading(when, today, l), 14, self.muted));
                    }
                    old = old
                        .push(self.assessment_row(item, app, at, wide, true))
                        .push(self.line());
                    previous = Some(when);
                }
                content = content.push(old);
            }
        }
        let note=self.body(l.t("Подбор по названиям событий и заданий. Время сдачи в LMS может отличаться от времени встречи.",
            "Matched by event and assignment titles. LMS deadlines can differ from session times."),13,self.muted);
        if side && use_month {
            row![
                content.width(Length::Fill),
                column![
                    self.month_picker(app, Picker::Assessments(&list), month_width - 36., today),
                    note
                ]
                .spacing(self.gap(14.))
                .width(month_width)
            ]
            .spacing(self.gap(30.))
            .into()
        } else {
            content.push(note).into()
        }
    }
}
