mod course;
mod work;
use super::*;
use crate::score_ui::Action;
use cu_brief_desktop::{
    scores::{
        num, weight, Activity, Assessment, Book, Course, CourseFilter, CourseWork, Flags, Link,
        Workload,
    },
    sync_progress::{elapsed_label, Scope as SyncScope},
};
use iced::widget::column;

pub(super) fn scores_title(l: Language) -> &'static str {
    l.t("Баллы по курсам", "Course scores")
}

fn gap_label(c: &Course, l: Language) -> Option<&'static str> {
    use cu_brief_desktop::scores::CheckIssue;
    Some(match c.check_issue? {
        CheckIssue::NotListed => l.t(
            "Курс не найден в последней сводке LMS",
            "Missing from the last LMS overview",
        ),
        CheckIssue::Unavailable => l.t(
            "Проверка не удалась · сохранены прежние баллы",
            "Check failed · showing previous scores",
        ),
    })
}

fn label(flags: Flags, l: Language) -> &'static str {
    match flags {
        Flags::Both => l.t("Блокеры курса и работ", "Course and activity blockers"),
        Flags::Course => l.t("Блокер курса", "Course blocker"),
        Flags::Activity => l.t("Блокер по работам", "Activity blocker"),
        Flags::Clear => l.t("Нет блокеров", "No blockers"),
        Flags::Unknown => l.t("Статус неизвестен", "Unknown status"),
    }
}

fn enrollment(c: &Course, l: Language) -> &'static str {
    match c.enrollment.as_deref() {
        Some("required") => l.t("Обязательный", "Required"),
        Some("elective") => l.t("По выбору", "Elective"),
        Some("listener") => l.t("Слушатель", "Listener"),
        _ => "LMS",
    }
}

fn summary(c: &Course, l: Language) -> String {
    c.total
        .map(|v| num(v, l))
        .unwrap_or_else(|| l.t("Нет балла", "No score").into())
}

impl Ui {
    pub(super) fn assessments_header(self, app: &App, width: f32, at: Moment) -> E<'_> {
        let l = app.language();
        let state = &app.scores;
        let wide = width >= self.size(570);
        let (left, right): (E, E) = if state.open {
            let back = if self.short_labels {
                l.t("Назад", "Back")
            } else if state.selected.is_some() {
                scores_title(l)
            } else {
                page_name(Page::Assessments, l)
            };
            let checking = app.syncing()
                && app
                    .sync
                    .as_ref()
                    .is_some_and(|s| s.scope == SyncScope::Scores);
            let name = if self.short_labels {
                l.t("Обновить", "Refresh")
            } else if checking {
                l.t("Проверяем баллы…", "Checking scores…")
            } else {
                l.t("Обновить баллы", "Refresh scores")
            };
            (
                self.action('\u{e04c}', back, Message::Scores(Action::Back), true),
                self.action(
                    REFRESH,
                    name,
                    Message::Scores(Action::Refresh),
                    !app.syncing()
                        && !app.login.running()
                        && state.book.as_ref().is_some_and(|b| !b.courses.is_empty()),
                ),
            )
        } else {
            let mut title = Column::new().spacing(self.gap(3.));
            if !self.tight {
                title = title.push(self.body(
                    format!(
                        "{} · {}",
                        l.weekday(at.date_naive()),
                        self.dates.zone.caption(l)
                    ),
                    14,
                    self.muted,
                ));
            }
            (
                title
                    .push(self.heading(
                        page_name(Page::Assessments, l),
                        self.title_size,
                        self.text,
                        1,
                    ))
                    .into(),
                self.action(
                    BOOK,
                    if self.short_labels {
                        l.t("Баллы", "Scores")
                    } else {
                        scores_title(l)
                    },
                    Message::Scores(Action::Show),
                    true,
                ),
            )
        };
        if wide {
            row![left, horizontal_space(), right]
                .align_y(Alignment::Center)
                .into()
        } else {
            row![left, right]
                .spacing(self.gap(10.))
                .align_y(Alignment::Center)
                .wrap()
                .into()
        }
    }

    fn scores_status(self, app: &App) -> Column<'_, Message> {
        let l = app.language();
        let mut c = Column::new().spacing(self.gap(9.)).width(Length::Fill);
        let Some(run) = &app.sync else { return c };
        if !matches!(run.scope, SyncScope::Scores | SyncScope::Deadlines) {
            if app.syncing() {
                c = c.push(self.body(
                    l.t(
                        "Уже идёт обновление. Баллы можно проверить после него.",
                        "An import is running. You can refresh scores when it finishes.",
                    ),
                    14,
                    self.muted,
                ));
            }
            return c;
        }
        let current = run.get("lms");
        if run.result.is_none() {
            let elapsed = elapsed_label(run.started.elapsed().as_secs());
            let title = run
                .preparation_label(l)
                .or_else(|| current.and_then(|s| s.work_label(l)))
                .unwrap_or_else(|| {
                    if run.scope == SyncScope::Deadlines {
                        l.t("Проверяем дедлайны LMS", "Checking LMS dates")
                    } else {
                        l.t("Проверяем баллы LMS", "Checking LMS scores")
                    }
                    .to_string()
                });
            c = c.push(self.body(format!("{title} · {elapsed}"), 14, self.muted));
            if let Some((checked, total)) = run
                .preparation_counts()
                .or_else(|| current.and_then(|s| s.work_counts()))
            {
                c = c.push(self.meter(checked, total));
            }
            if let Some(started) = sources::stoppable(run) {
                c = c.push(self.stop_button(l, started));
            } else if run.stop.waiting() {
                c = c.push(self.body(sources::stopping(l), 14, self.muted));
            }
        } else if run.stopped() {
            c = c.push(self.body(run.summary(l), 14, self.muted));
        } else {
            let status = run.summary_with_access(l, |key| app.connections.verified(key));
            if current.is_some_and(|s| s.phase == Phase::Done) {
                c = c.push(self.body(status, 14, self.success));
            } else {
                c = c.push(self.warning(status));
                if run.scope == SyncScope::Scores
                    && current.is_some_and(|s| s.phase == Phase::Partial)
                {
                    c=c.push(self.body(l.t("Где проверка не удалась, сохранены прежние результаты. Если состав курсов изменился, обнови LMS в «Источниках».","Earlier scores are retained for unconfirmed courses. If enrollment changed, refresh LMS in Sources."),14,self.muted));
                }
                if current.is_some_and(|s| s.session_expired) {
                    c = c.push(self.link(
                        page_name(Page::Sources, l),
                        ARROW,
                        Message::Navigate(Page::Sources),
                    ));
                }
            }
        }
        c
    }

    pub(super) fn scores<'a>(self, app: &'a App, width: f32) -> E<'a> {
        let state = &app.scores;
        let l = app.language();
        let mut c = self.scores_status(app);
        if state.broken_link {
            c = c.push(self.warning(l.t(
                "Запись изменилась или недоступна. Проверяем локальные данные.",
                "The record changed or is unavailable. Rechecking the archive.",
            )));
        }
        let work = state.book.as_ref().map(|b| Workload::new(b, &app.data));
        let course = work.as_ref().and_then(|w| w.get(state.selected?));
        let title = course.map_or_else(|| scores_title(l), |item| item.course.title.as_str());
        c = c.push(self.heading(
            title,
            if course.is_some() {
                self.title_size.min(28)
            } else {
                self.title_size
            },
            self.text,
            1,
        ));
        if state.reading.active() {
            c = c.push(self.body(
                l.t("Читаем локальные результаты…", "Reading saved results…"),
                14,
                self.muted,
            ));
        }
        if state.read_failed && !state.reading.active() {
            return c
                .push(self.warning(l.t(
                    "Не удалось прочитать результаты из архива.",
                    "Unable to read results from the local archive.",
                )))
                .push(self.action(
                    REFRESH,
                    l.t("Повторить", "Retry"),
                    Message::Scores(Action::Retry),
                    true,
                ))
                .into();
        }
        let (Some(book), Some(work)) = (state.book.as_ref(), work.as_ref()) else {
            return c.into();
        };
        if book.courses.is_empty() {
            return c
                .push(self.body(
                    l.t(
                        "В архиве пока нет курсов. Обнови LMS в «Источниках».",
                        "No saved courses yet. Refresh LMS in Sources.",
                    ),
                    16,
                    self.muted,
                ))
                .push(self.link(
                    page_name(Page::Sources, l),
                    ARROW,
                    Message::Navigate(Page::Sources),
                ))
                .into();
        }
        if let Some(course) = course {
            c.push(self.course_result(app, course, width >= self.size(730)))
                .into()
        } else {
            c.push(self.score_list(app, book, work, width)).into()
        }
    }

    fn score_stamp(self, at: Option<Moment>, all: bool, l: Language) -> String {
        match at {
            Some(m) => {
                let local = self.dates.zone.at(m);
                let caption = if all {
                    l.t("Самая ранняя проверка", "Oldest check")
                } else {
                    l.t("Проверено", "Checked")
                };
                format!(
                    "{caption} · {} {} · {} {}",
                    l.date(local.date_naive()),
                    local.format("%Y"),
                    self.dates.time(m),
                    self.dates.zone.caption(l)
                )
            }
            None if all => l
                .t(
                    "Обнови баллы, чтобы сверить их с LMS",
                    "Refresh scores to check them against LMS",
                )
                .to_owned(),
            None => l
                .t("Время проверки неизвестно", "Check time unknown")
                .to_owned(),
        }
    }

    fn flag_text<'a>(self, course: &Course, l: Language) -> E<'a> {
        let status = label(course.flags(), l);
        if course.blocked() {
            row![
                self.glyph(WARN, 15, self.warning),
                self.bold(status, 14, self.warning)
            ]
            .spacing(self.gap(7.))
            .align_y(Alignment::Center)
            .into()
        } else {
            self.body(status, 14, self.muted).into()
        }
    }

    fn score_list<'a>(self, app: &'a App, book: &Book, work: &Workload, width: f32) -> E<'a> {
        let l = app.language();
        let active = app.scores.filter;
        let at = self.dates.zone.at(now());
        let wide = width >= self.size(940);
        let mut filters = Row::new().spacing(self.gap(8.));
        for (filter, label) in [
            (CourseFilter::All, l.t("Все", "All")),
            (CourseFilter::Blocked, l.t("С блокерами", "With blockers")),
            (CourseFilter::Upcoming, l.t("Ближайшие", "Upcoming")),
            (CourseFilter::Overdue, l.t("Просрочено", "Overdue")),
        ] {
            filters = filters.push(self.choice(
                &format!("{label}  {}", work.count(filter)),
                filter == active,
                Message::Scores(Action::Filter(filter)),
            ));
        }
        let filter_bar: E = if wide {
            row![
                container(filters.wrap()).width(Length::Fill),
                self.deadline_check(app, at)
            ]
            .spacing(self.gap(10.))
            .align_y(Alignment::Center)
            .into()
        } else {
            column![filters.wrap(), self.deadline_check(app, at)]
                .spacing(self.gap(9.))
                .into()
        };
        let mut c = column![
            self.body(
                format!(
                    "{} · {}",
                    l.t("Баллы LMS", "LMS scores"),
                    self.score_stamp(book.oldest_check(), true, l)
                ),
                14,
                self.muted
            ),
            filter_bar,
        ]
        .spacing(self.gap(13.))
        .width(Length::Fill);
        if self.work_uncertain(app, at) {
            c = c.push(self.work_warning(l));
        }
        if work.unlinked > 0 {
            c = c.push(self.link(
                format!(
                    "{} · {} · {}",
                    l.t(
                        "Дедлайны вне списка курсов",
                        "Deadlines outside this course list"
                    ),
                    work.unlinked,
                    page_name(Page::Day, l)
                ),
                ARROW,
                Message::Navigate(Page::Day),
            ));
        }
        let courses = work.visible(active);
        if courses.is_empty() {
            return c
                .push(self.body(
                    match active {
                        CourseFilter::Upcoming => l.t(
                            "Для этих курсов нет сохранённых предстоящих дедлайнов.",
                            "No upcoming deadlines linked to these courses.",
                        ),
                        CourseFilter::Overdue => l.t(
                            "Для этих курсов нет сохранённых просроченных заданий.",
                            "No overdue work linked to these courses.",
                        ),
                        _ => l.t(
                            "Среди сохранённых результатов нет отметок LMS о блокерах.",
                            "No blockers were flagged in the saved LMS results.",
                        ),
                    },
                    15,
                    self.muted,
                ))
                .into();
        }
        let d = self.size(214);
        let t = self.size(221);
        let v = self.size(108);
        if wide {
            c = c.push(
                container(
                    row![
                        self.body(l.t("Курс", "Course"), 13, self.muted)
                            .width(Length::Fill),
                        self.body(
                            format!(
                                "{} · {}",
                                l.t("Дедлайны", "Deadlines"),
                                self.dates.zone.caption(l)
                            ),
                            13,
                            self.muted
                        )
                        .width(d),
                        self.body(l.t("Блокеры LMS", "LMS blockers"), 13, self.muted)
                            .width(t),
                        self.body(l.t("Балл LMS", "LMS total"), 13, self.muted)
                            .width(v),
                        Space::with_width(16)
                    ]
                    .spacing(self.gap(12.)),
                )
                .padding(self.pad([0, 8])),
            );
        }
        for row in courses {
            let item = row.course;
            let mut title = column![self.bold(&item.title, 16, self.text)]
                .spacing(self.gap(4.))
                .width(Length::Fill);
            if self.metadata && item.enrollment.is_some() {
                title = title.push(self.body(enrollment(item, l), 13, self.muted));
            }
            if let Some(message) = gap_label(item, l) {
                title = title.push(self.warning(message));
            }
            let score = summary(item, l);
            let flags = self.flag_text(item, l);
            let content: E = if wide {
                row![
                    title,
                    container(self.work_dates(row, l, at, active)).width(d),
                    container(flags).width(t),
                    self.bold(score, if item.total.is_some() { 20 } else { 14 }, self.text)
                        .width(v),
                    self.glyph(ARROW, 16, self.muted)
                ]
                .spacing(self.gap(12.))
                .align_y(Alignment::Center)
                .into()
            } else {
                if row.total() > 0 {
                    title = title.push(self.work_dates(row, l, at, active));
                }
                let score = if item.total.is_some() {
                    format!("LMS · {score}")
                } else {
                    score
                };
                column![
                    title,
                    row![self.bold(score, 16, self.text), flags]
                        .align_y(Alignment::Center)
                        .spacing(self.gap(10.))
                        .wrap()
                ]
                .spacing(self.gap(8.))
                .into()
            };
            c = c.push(self.line()).push(self.press(
                content,
                Message::Scores(Action::Course(item.id)),
                true,
                self.bg,
                self.bg,
                [2, 8],
                Length::Fill,
            ));
        }
        c.into()
    }
}
