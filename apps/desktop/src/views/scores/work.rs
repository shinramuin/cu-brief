//! Open LMS work is derived from the agenda. A score check and a deadline
//! check have separate timestamps and can succeed or fail independently.
use super::*;
use iced::widget::column;

impl Ui {
    pub(super) fn work_uncertain(self, app: &App, at: Moment) -> bool {
        !app.loaded
            || app.archive_error.is_some()
            || app.data.deadline_freshness(at) != Freshness::Fresh
    }

    pub(super) fn work_warning<'a>(self, l: Language) -> E<'a> {
        self.warning(l.t(
            "Список дедлайнов может быть неполным. Сверь даты с LMS.",
            "Deadlines may be incomplete. Check dates against LMS.",
        ))
    }

    fn work_stamp(self, item: &Item, l: Language, at: Moment) -> String {
        let day = l.day(item.when.date_naive(), at.date_naive());
        format!("{day} · {}", self.clock(item, l))
    }

    pub(super) fn work_dates<'a>(
        self,
        row: &CourseWork,
        l: Language,
        at: Moment,
        active: CourseFilter,
    ) -> E<'a> {
        let mut dates = Column::new().spacing(self.gap(4.));
        if let Some(next) = row
            .upcoming
            .first()
            .filter(|_| active != CourseFilter::Overdue)
        {
            dates = dates.push(self.body(self.work_stamp(next, l, at), 14, self.text));
        }
        if let Some(late) = row.overdue.first() {
            if active == CourseFilter::Overdue {
                dates = dates.push(self.body(self.work_stamp(late, l, at), 14, self.text));
            }
            dates = dates.push(
                row![
                    self.glyph(WARN, 14, self.warning),
                    self.bold(
                        format!("{} · {}", l.t("Просрочено", "Overdue"), row.overdue.len()),
                        14,
                        self.warning
                    ),
                ]
                .spacing(self.gap(6.))
                .align_y(Alignment::Center),
            );
        }
        if row.total() == 0 {
            dates = dates.push(self.body("—", 14, self.muted));
        }
        dates.into()
    }

    pub(super) fn course_deadlines<'a>(
        self,
        app: &'a App,
        work: &CourseWork,
        wide: bool,
        at: Moment,
    ) -> E<'a> {
        let l = app.language();
        let open = app.scores.work_open;
        let mut section = Column::new().width(Length::Fill).spacing(self.gap(9.));
        if self.work_uncertain(app, at) {
            section = section
                .push(self.work_warning(l))
                .push(self.deadline_check(app, at));
        }
        if work.total() == 0 {
            return section.into();
        }
        let button = self.action(
            if open { '\u{e074}' } else { ARROW },
            &format!(
                "{} · {}",
                l.t("Дедлайны LMS", "LMS deadlines"),
                work.total()
            ),
            Message::Scores(Action::ShowWork),
            true,
        );
        let mut heading = row![button]
            .spacing(self.gap(14.))
            .align_y(Alignment::Center);
        if !open {
            heading = heading.push(self.work_dates(work, l, at, CourseFilter::All));
        }
        section = section.push(heading.wrap());
        if !open {
            return section.into();
        }

        let mut groups = [(false, &work.upcoming), (true, &work.overdue)];
        if app.scores.filter == CourseFilter::Overdue {
            groups.reverse();
        }
        for (past, group) in groups {
            if group.is_empty() {
                continue;
            }
            let (label, color) = if past {
                (l.t("Просрочено", "Overdue"), self.warning)
            } else {
                (l.t("Ближайшие", "Upcoming"), self.text)
            };
            let mut caption = Row::new().spacing(self.gap(7.)).align_y(Alignment::Center);
            if past {
                caption = caption.push(self.glyph(WARN, 15, color));
            }
            section = section.push(caption.push(self.heading(
                format!("{label} · {} · {}", group.len(), self.dates.zone.caption(l)),
                15,
                color,
                3,
            )));
            for item in group {
                let date = self.body(self.work_stamp(item, l, at), 14, color);
                let title = self.bold(&item.original_title, 15, self.text);
                let content: E = if wide {
                    row![date.width(self.size(224)), title.width(Length::Fill)]
                        .align_y(Alignment::Center)
                        .spacing(self.gap(10.))
                        .into()
                } else {
                    column![date, title]
                        .spacing(self.gap(4.))
                        .width(Length::Fill)
                        .into()
                };
                section = section.push(
                    self.press(
                        row![content, self.glyph(ARROW, 16, self.muted)]
                            .spacing(self.gap(8.))
                            .align_y(Alignment::Center),
                        Message::Select(item.id),
                        true,
                        self.bg,
                        self.bg,
                        [4, 8],
                        Length::Fill,
                    ),
                );
            }
        }
        section.into()
    }
}
