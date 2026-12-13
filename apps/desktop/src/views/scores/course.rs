use super::*;
use crate::views::entry::fact_value;
use iced::widget::column;

fn activity_label(activity: &Activity, l: Language) -> String {
    let mut pieces = Vec::new();
    if let Some(value) = activity.weight {
        pieces.push(format!("{} {}", l.t("Вес", "Weight"), weight(value, l)));
    }
    if let Some(n) = activity.graded {
        let amount = if let Some(max) = activity.expected.filter(|&max| max >= n && max > 0) {
            format!("{n} {} {max}", l.t("из", "of"))
        } else {
            n.to_string()
        };
        pieces.push(format!("{} {amount}", l.t("Оценено", "Graded")));
    }
    if let Some(k) = activity.best_count {
        pieces.push(format!(
            "{} {k}",
            l.t("Учитываются лучшие", "Best results counted")
        ));
    }
    pieces.join(" · ")
}

impl Ui {
    pub(super) fn course_result<'a>(self, app: &'a App, work: &CourseWork, wide: bool) -> E<'a> {
        let course = work.course;
        let l = app.language();
        let top = row![
            self.bold(
                summary(course, l),
                if course.total.is_some() { 28 } else { 16 },
                self.accent
            ),
            self.body(l.t("Балл LMS", "LMS total"), 14, self.muted),
            self.flag_text(course, l)
        ]
        .spacing(self.gap(12.))
        .align_y(Alignment::Center)
        .wrap();
        let mut c = column![
            top,
            self.body(
                format!(
                    "{} · {}",
                    enrollment(course, l),
                    self.score_stamp(course.last_check(), false, l)
                ),
                14,
                self.muted
            )
        ]
        .spacing(self.gap(12.))
        .width(Length::Fill);

        if let Some(message) = gap_label(course, l) {
            c = c.push(self.warning(message));
        }
        let mut rules = Vec::new();
        if let Some(v) = course.pass_threshold {
            rules.push(format!(
                "{} {}",
                l.t("Минимум по программе", "Syllabus minimum"),
                num(v, l)
            ));
        }
        if let Some(v) = course
            .blocker_score
            .filter(|_| course.blocker_enabled == Some(true))
        {
            rules.push(format!(
                "{} {}",
                l.t("Порог блокера LMS", "LMS blocker threshold"),
                num(v, l)
            ));
        }
        if !rules.is_empty() {
            c = c.push(self.body(rules.join(" · "), 15, self.text));
        }
        if let Some(blockers) = &course.official_blockers {
            for b in blockers {
                let mut reasons = vec![b
                    .name
                    .clone()
                    .unwrap_or_else(|| l.t("Работы", "Activities").into())];
                if let (Some(n), Some(minimum)) = (b.needed, b.threshold) {
                    reasons.push(match l {
                        Language::Ru => {
                            let noun = cu_brief_desktop::preferences::ru_form(
                                u64::from(n),
                                ["работа", "работы", "работ"],
                            );
                            format!("{n} {noun} с оценкой от {}", num(minimum, l))
                        }
                        Language::En => {
                            let noun = if n == 1 { "result" } else { "results" };
                            format!("{n} {noun} at or above {}", num(minimum, l))
                        }
                    });
                }
                if let Some(v) = b.average_threshold {
                    reasons.push(format!(
                        "{} {}",
                        l.t("средний балл от", "minimum average"),
                        num(v, l)
                    ));
                }
                c = c.push(self.warning(reasons.join(" · ")));
            }
        }
        let mut links = Row::new().spacing(self.gap(8.));
        let has_syllabus = course.record_id(Link::Syllabus).is_some();
        if has_syllabus {
            links = links.push(self.action(
                BOOK,
                l.t("Программа курса", "Syllabus"),
                Message::Scores(Action::Record(Link::Syllabus)),
                true,
            ));
        }
        let sources = [
            (Link::Performance, l.t("Результаты", "Results")),
            (Link::Activities, l.t("Виды работ", "Activities")),
            (Link::Overview, l.t("Сводка", "Overview")),
        ];
        let has_sources = sources
            .iter()
            .any(|(link, _)| course.record_id(*link).is_some());
        if has_sources {
            links = links.push(self.action(
                if app.scores.sources {
                    '\u{e074}'
                } else {
                    ARROW
                },
                l.t("Записи LMS", "LMS records"),
                Message::Scores(Action::ShowSources),
                true,
            ));
        }
        if has_sources || has_syllabus {
            c = c.push(links.wrap());
        }
        if has_sources && app.scores.sources {
            let mut rows = Row::new().spacing(self.gap(9.));
            for (link, title) in sources {
                if let Some(id) = course.record_id(link) {
                    rows = rows.push(self.link(
                        format!("{title} #{id}"),
                        BOOK,
                        Message::Scores(Action::Record(link)),
                    ));
                }
            }
            c = c.push(rows.wrap());
        }
        let at = self.dates.zone.at(now());
        if work.total() > 0 || self.work_uncertain(app, at) {
            c = c
                .push(self.line())
                .push(self.course_deadlines(app, work, wide, at));
        }
        c = c.push(self.line()).push(self.heading(
            l.t("Виды работ", "Activities"),
            20,
            self.text,
            2,
        ));
        if course.activities.is_empty() && course.other_assessments.is_empty() {
            return c
                .push(self.body(
                    l.t(
                        "Нет сохранённых результатов по отдельным работам.",
                        "No individual results saved for this course.",
                    ),
                    15,
                    self.muted,
                ))
                .into();
        }
        for activity in &course.activities {
            let name = if activity.name.is_empty() {
                format!("{} #{}", l.t("Вид работы", "Activity"), activity.id)
            } else {
                activity.name.clone()
            };
            let heading = activity_label(activity, l);
            c = c.push(self.score_group(
                app,
                activity.id,
                name,
                heading,
                &activity.assessments,
                wide,
            ));
        }
        if !course.other_assessments.is_empty() {
            c = c.push(
                self.score_group(
                    app,
                    0,
                    l.t("Другие работы", "Other results").into(),
                    l.t(
                        "Не удалось определить вид работы",
                        "Activity type unavailable",
                    )
                    .into(),
                    &course.other_assessments,
                    wide,
                ),
            );
        }
        c.push(self.body(l.t("Оценки приведены в шкале каждой работы. Для итогового балла используется значение из LMS.","Each score uses the assignment’s own scale. The course total comes directly from LMS."),13,self.muted)).into()
    }

    fn score_group<'a>(
        self,
        app: &App,
        id: u64,
        title: String,
        details: String,
        tasks: &[Assessment],
        wide: bool,
    ) -> E<'a> {
        let open = app.scores.expanded.contains(&id);
        let l = app.language();
        let heading = self.bold(title, 16, self.text);
        let count = self.body(details, 14, self.muted);
        let labels: E = if wide {
            row![heading.width(Length::Fill), count.width(Length::Fill)]
                .spacing(self.gap(12.))
                .align_y(Alignment::Center)
                .into()
        } else {
            column![heading, count].spacing(self.gap(4.)).into()
        };
        let row = row![
            container(labels).width(Length::Fill),
            self.glyph(
                if open { '\u{e074}' } else { ARROW },
                16,
                if open { self.accent } else { self.muted }
            )
        ]
        .spacing(self.gap(8.))
        .align_y(Alignment::Center);
        let mut c = column![self.press(
            row,
            Message::Scores(Action::Group(id)),
            true,
            if open { self.raised } else { self.surface },
            self.surface,
            if self.short_labels { [8, 6] } else { [13, 14] },
            Length::Fill
        )]
        .spacing(self.gap(5.))
        .width(Length::Fill);
        if open {
            if tasks.is_empty() {
                c = c.push(self.body(
                    l.t(
                        "В этой группе нет сохранённых результатов.",
                        "No individual results saved in this activity.",
                    ),
                    14,
                    self.muted,
                ));
            }
            for task in tasks {
                c = c.push(self.score_task(task, l, wide)).push(self.line());
            }
        }
        c.into()
    }

    fn score_task<'a>(self, task: &Assessment, l: Language, wide: bool) -> E<'a> {
        let score = task.display_score(l);
        let text = score
            .as_deref()
            .unwrap_or_else(|| l.t("Нет оценки", "Not graded"));
        let raw = self.bold(
            text,
            if score.is_some() { 16 } else { 14 },
            if score.is_some() {
                self.text
            } else {
                self.muted
            },
        );
        let mut info = Vec::new();
        if let Some(state) = task.state.as_deref() {
            info.push(fact_value("state", state, l).to_owned());
        }
        if let Some(n) = task
            .normalized_score
            .filter(|_| score.is_some() && task.max_score != Some(10.))
        {
            let short = (n * 1e3).round() / 1e3;
            let sign = if (short - n).abs() > 1e-10 {
                "≈ "
            } else {
                ""
            };
            info.push(format!(
                "{} {sign}{}",
                l.t("Приведённый балл", "Normalized"),
                num(short, l)
            ));
        }
        if task.record_id.is_none() {
            info.push(
                l.t("Задания нет в архиве", "Assignment missing from archive")
                    .into(),
            );
        }
        let name = if task.record_id.is_none()
            && l == Language::En
            && task.title.starts_with("Задание LMS №")
        {
            format!("LMS assignment #{}", task.task_id)
        } else {
            task.title.clone()
        };
        let inner: E = if wide {
            row![
                self.body(name, 15, self.text).width(Length::FillPortion(3)),
                self.body(info.join(" · "), 14, self.muted)
                    .width(Length::FillPortion(2)),
                raw
            ]
            .align_y(Alignment::Center)
            .spacing(self.gap(14.))
            .into()
        } else {
            column![
                self.body(name, 15, self.text),
                raw,
                self.body(info.join(" · "), 14, self.muted)
            ]
            .spacing(self.gap(5.))
            .into()
        };
        let mut row = row![container(inner).width(Length::Fill)]
            .align_y(Alignment::Center)
            .spacing(self.gap(12.));
        if task.record_id.is_some() {
            row = row.push(self.glyph(ARROW, 14, self.muted));
        }
        self.press(
            row,
            Message::Scores(Action::Record(Link::Task(task.task_id))),
            task.record_id.is_some(),
            self.bg,
            self.bg,
            if self.short_labels { [6, 5] } else { [9, 14] },
            Length::Fill,
        )
    }
}
