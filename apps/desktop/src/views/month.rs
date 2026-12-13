//! One keyboard-accessible month grid for the assessment planner and My day.
use super::*;
use chrono::{Datelike, NaiveDate};
use cu_brief_desktop::{
    assessments::{month_cells, Action, Agenda},
    calendar::{Action as CalendarAction, Grid},
};
use iced::widget::column;

pub(super) enum Picker<'a> {
    Assessments(&'a Agenda<'a>),
    Calendar(&'a Grid),
}

impl Ui {
    pub(super) fn month_picker<'a>(
        self,
        app: &App,
        which: Picker<'_>,
        width: f32,
        today: NaiveDate,
    ) -> E<'a> {
        let l = app.language();
        let for_calendar = matches!(which, Picker::Calendar(_));
        let (month, days, previous_month, next_month, chosen) = match which {
            Picker::Calendar(grid) => (
                grid.month,
                &grid.days,
                grid.previous,
                grid.next,
                app.calendar.selected,
            ),
            Picker::Assessments(plan) => (
                plan.month,
                &plan.days,
                plan.previous_month,
                plan.next_month,
                app.plan.selected,
            ),
        };
        let choose_day = |day| {
            if for_calendar {
                Message::Calendar(CalendarAction::Day(day))
            } else {
                Message::Plan(Action::Day(day))
            }
        };
        let choose_month = |day| {
            if for_calendar {
                Message::Calendar(CalendarAction::Month(day))
            } else {
                Message::Plan(Action::Month(day))
            }
        };
        let move_month = |target_month: Option<NaiveDate>, glyph| {
            let target = target_month.unwrap_or(month);
            let symbol = self.glyph(
                glyph,
                16,
                if target_month.is_some() {
                    self.text
                } else {
                    self.border
                },
            );
            let contents: E = if target_month.is_some() {
                self.nav_hint(symbol, &l.month(target))
            } else {
                symbol.into()
            };
            self.press(
                contents,
                choose_month(target),
                target_month.is_some(),
                self.surface,
                self.border,
                [7, 8],
                Length::Shrink,
            )
        };
        let title = self
            .heading(l.month(month), 17, self.text, 2)
            .center_x(Length::Fill);
        let previous = move_month(previous_month, '\u{e04c}');
        let next = move_month(next_month, '\u{e04d}');
        let mut picker = Column::new().spacing(self.gap(10.));
        if previous_month.is_none() && next_month.is_none() {
            picker = picker.push(title);
        } else if width < self.size(216) {
            picker = picker
                .push(title)
                .push(row![previous, horizontal_space(), next]);
        } else {
            picker = picker.push(
                row![previous, title, next]
                    .spacing(6)
                    .align_y(Alignment::Center),
            );
        }
        if width < self.size(274) {
            let mut dates = Row::new().spacing(self.gap(5.));
            for (&d, n) in days {
                if d.month() == month.month() && d.year() == month.year() {
                    dates = dates.push(self.choice(
                        &format!("{} · {n}", l.compact_date(d)),
                        chosen == Some(d),
                        choose_day(d),
                    ));
                }
            }
            picker = picker.push(dates.wrap());
        } else {
            let mut weekdays = if l == Language::Ru {
                ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
            } else {
                ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
            };
            if self.dates.sunday_first {
                weekdays.rotate_right(1);
            }
            let mut names = Row::new().spacing(3);
            for name in weekdays {
                names = names.push(
                    self.body(name, 12, self.muted)
                        .center_x(Length::FillPortion(1)),
                );
            }
            let mut grid = column![names].spacing(self.gap(4.));
            for week in month_cells(month, self.dates.sunday_first).chunks(7) {
                let mut row = Row::new().spacing(3);
                for day in week {
                    let Some(day) = day else {
                        row = row.push(Space::new(Length::FillPortion(1), 1));
                        continue;
                    };
                    let selected = Some(*day) == chosen;
                    let enabled = days.contains_key(day);
                    let count = days.get(day).copied().unwrap_or_default();
                    let color = if selected || *day == today {
                        self.accent
                    } else if enabled {
                        self.text
                    } else {
                        self.muted
                    };
                    let mut dots = Row::new().spacing(3.);
                    for _ in 0..count.min(4) {
                        dots = dots.push(self.pill(self.accent, 4));
                    }
                    let dot_row: E = if count == 0 {
                        Space::new(1, 4).into()
                    } else {
                        dots.into()
                    };
                    let label = if count == 0 {
                        self.body(day.day().to_string(), 14, color)
                    } else {
                        self.bold(day.day().to_string(), 14, color)
                    };
                    let content = column![label, dot_row]
                        .spacing(3.)
                        .width(Length::Fill)
                        .align_x(Alignment::Center);
                    let label: E = if enabled {
                        self.nav_hint(content, &l.agenda_date(*day, count))
                    } else {
                        content.into()
                    };
                    let button = self.press(
                        label,
                        choose_day(*day),
                        enabled,
                        if selected { self.tint } else { self.surface },
                        if selected {
                            self.accent
                        } else if *day == today {
                            self.accent_edge
                        } else {
                            self.surface
                        },
                        [5, 0],
                        Length::FillPortion(1),
                    );
                    row = row.push(button);
                }
                grid = grid.push(row);
            }
            picker = picker.push(grid);
        }
        let note = if for_calendar {
            l.t(
                "Точки отмечают сохранённые события. Можно выбрать любой день в пределах 90 дней.",
                "Dots mark saved events. Choose any date up to 90 days ahead.",
            )
            .to_owned()
        } else if let Some(date) = chosen {
            format!(
                "{} · {}",
                l.date(date),
                days.get(&date).copied().unwrap_or_default()
            )
        } else {
            l.t(
                "Выбери дату, чтобы увидеть работы на этот день.",
                "Pick a date to see just that day.",
            )
            .to_owned()
        };
        picker = picker
            .push(self.line())
            .push(self.body(note, 13, self.muted));
        self.panel(picker)
    }
}
