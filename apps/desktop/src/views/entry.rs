use super::*;
use crate::entry::{Detail, File, FileRole, Lesson, LessonNote, Selection, PAGE_SIZE};
use cu_brief_desktop::catalog::Place;
use iced::widget::column;

fn fact_label(key: &str, l: Language) -> &str {
    match key {
        "state" => l.t("Статус", "Status"),
        "activity" => l.t("Вид работы", "Course activity"),
        "score" => l.t("Балл", "Score"),
        "maxScore" => l.t("Максимум баллов", "Maximum score"),
        "isLateDaysEnabled" => l.t("Поздняя сдача", "Late days enabled"),
        "theme" => l.t("Тема", "Topic"),
        "LOCATION" => l.t("Место", "Location"),
        "ORGANIZER" => l.t("Организатор", "Organizer"),
        _ => key,
    }
}

pub(super) fn fact_value<'a>(key: &str, value: &'a str, l: Language) -> &'a str {
    match (key, value) {
        ("activity", "Домашнее задание" | "Домашние задания") if l == Language::En => {
            "Homework"
        }
        ("activity", "Аудиторная работа") if l == Language::En => "Classwork",
        ("isLateDaysEnabled", "True" | "true") => l.t("Да", "Yes"),
        ("isLateDaysEnabled", "False" | "false") => l.t("Нет", "No"),
        ("state", "backlog") => l.t("К выполнению", "Backlog"),
        ("state", "inProgress" | "inprogress") => l.t("В работе", "In progress"),
        ("state", "archived") => l.t("В архиве", "Archived"),
        ("state", "cancelled" | "canceled") => l.t("Отменено", "Cancelled"),
        ("state", "submitted") => l.t("Сдано", "Submitted"),
        ("state", "review") => l.t("На проверке", "Under review"),
        ("state", "reworking") => l.t("На доработке", "Needs revision"),
        ("state", "evaluated" | "graded") => l.t("Оценено", "Graded"),
        ("state", "failed") => l.t("Не зачтено", "Failed"),
        _ => value,
    }
}

fn coverage(status: &str, l: Language) -> &str {
    match status {
        "text" => l.t("Текст доступен", "Text available"),
        "partial" => l.t("Текст извлечён частично", "Partial text available"),
        "pending" => l.t("Ожидает загрузки", "Download pending"),
        "deferred" => l.t("Извлечение текста отложено", "Text extraction deferred"),
        "unparsed" => l.t("Не удалось извлечь текст", "Text extraction failed"),
        _ => l.t("Текст недоступен", "Text unavailable"),
    }
}

// Keep the full source title when it does not begin with a numbered lesson label.
fn lesson_title(title: &str) -> (Option<&str>, &str) {
    if let Some((prefix, rest)) = title.split_once(". ") {
        if let Some((word, number)) = prefix.rsplit_once(' ') {
            if matches!(word, "Lesson" | "Урок" | "Занятие" | "Семинар" | "Лекция")
                && !number.is_empty()
                && number.bytes().all(|b| b.is_ascii_digit())
                && !rest.is_empty()
            {
                return (Some(prefix), rest);
            }
        }
    }
    (None, title)
}

impl Ui {
    fn assignment_actions<'a>(self, app: &'a App, data: &Detail, id: i64) -> E<'a> {
        let l = app.language();
        let current = app.sync.as_ref().filter(|r| r.assignment_id() == Some(id));
        let live = current.is_some() && app.syncing();
        let needs_login = matches!(app.connections.status("lms"), Some("missing" | "signin"));
        let (icon, label, action) = if needs_login {
            (
                ARROW,
                l.t("Подключить LMS", "Connect LMS"),
                Message::SourceDetails,
            )
        } else {
            let label = if live {
                l.t("Загружаем…", "Loading…")
            } else if data.assignment_preview {
                l.t("Загрузить из LMS", "Load from LMS")
            } else {
                l.t("Обновить задание", "Refresh assignment")
            };
            (REFRESH, label, Message::RefreshAssignment(id))
        };
        let mut bar = row![].align_y(Alignment::Center).spacing(self.gap(14.));
        if let Some(state) = data.facts.get("state") {
            let label = fact_value("state", state, l);
            let summary = match data.grade(l) {
                Some(grade) => format!("{label}  ·  {grade}"),
                None => label.to_owned(),
            };
            bar = bar.push(self.bold(summary, 14, self.text));
        }
        bar = bar.push(self.action(icon, label, action, !app.syncing() && !app.login.running()));
        let mut result = column![bar.wrap()].spacing(self.gap(8.));
        if let Some(evidence) = &data.submission {
            if evidence.recorded {
                let caption = match evidence
                    .submitted_at
                    .as_deref()
                    .filter(|t| moscow(t).is_some())
                {
                    Some(stamp) => format!(
                        "{} · {} {}",
                        l.t("Отправлено в LMS", "Submitted in LMS"),
                        self.stamp(stamp, l),
                        self.dates.zone.caption(l)
                    ),
                    None => l
                        .t("В LMS есть запись об ответе", "LMS has a saved response")
                        .into(),
                };
                result = result.push(self.body(caption, 14, self.muted));
            }
            if evidence.missing_uploads > 0 {
                result = result.push(self.warning(format!(
                    "{} · {}",
                    l.t(
                        "В архиве отсутствуют файлы ответа",
                        "Submission files missing from the archive"
                    ),
                    evidence.missing_uploads
                )));
            }
            if let Some(due) = &evidence.material_due {
                if let Some((at, _, all_day)) =
                    cu_brief_desktop::schedule::display_interval(due, "", self.dates.zone)
                {
                    let mut date = l.date(at.date_naive());
                    if !all_day {
                        date.push_str(&format!(
                            " · {} {}",
                            self.dates.time(at),
                            self.dates.zone.caption(l)
                        ));
                    }
                    result = result.push(self.warning(format!(
                        "{} · {}. {}",
                        l.t(
                            "В материале указан другой срок",
                            "Different date on the exercise"
                        ),
                        date,
                        l.t(
                            "Вверху указан твой личный срок.",
                            "Your personal deadline is shown above."
                        )
                    )));
                }
            }
        }
        if let Some(run) = current {
            if live {
                let elapsed =
                    cu_brief_desktop::sync_progress::elapsed_label(run.started.elapsed().as_secs());
                let label = run
                    .preparation_label(l)
                    .or_else(|| run.get("lms").map(|s| sources::live_label(s, l)))
                    .unwrap_or_else(|| l.t("Запрашиваем задание", "Requesting assignment").into());
                result = result.push(self.body(format!("{label} · {elapsed}"), 14, self.muted));
                if let Some((done, total)) = run.preparation_counts() {
                    result = result.push(self.meter(done, total));
                }
                if let Some(started) = sources::stoppable(run) {
                    result = result.push(self.stop_button(l, started));
                } else if run.stop.waiting() {
                    result = result.push(self.body(sources::stopping(l), 14, self.muted));
                }
            } else if run.stopped() {
                result = result.push(self.body(run.summary(l), 14, self.muted));
            } else if run.result.as_ref().is_some_and(Result::is_err) {
                let report = if run.get("lms").is_none() && !run.preparation_failed() {
                    l.t(
                        "Не удалось обновить задание.",
                        "Unable to refresh this assignment.",
                    )
                    .to_owned()
                } else {
                    run.summary_with_access(l, |_| app.connections.verified("lms"))
                };
                result = result.push(self.warning(report));
            } else {
                result = result.push(self.body(
                    l.t("Задание обновлено", "Assignment updated"),
                    13,
                    self.success,
                ));
            }
        }
        if data.assignment_preview && !live {
            let content = sources::content(app.saved.sync.content, l);
            let label = l.t(
                "Загрузи условие, комментарии и файлы этого задания",
                "Get instructions, comments and files for this assignment",
            );
            result = result.push(self.body(format!("{label}  ·  {content}"), 14, self.muted));
        }
        result.into()
    }

    pub(super) fn entry_contents<'a>(self, app: &'a App, item: &Selection, width: f32) -> E<'a> {
        let l = app.language();
        let data: &Detail = match &app.entry {
            Some(Ok(detail)) => detail,
            Some(Err(error)) => {
                return column![
                    self.warning(feedback(error, l)),
                    self.action(
                        REFRESH,
                        l.t("Повторить", "Retry"),
                        Message::LoadEntry(item.id),
                        true
                    ),
                    self.link(
                        l.t("Прочитать запись архива", "Read archived record"),
                        BOOK,
                        Message::ReadText(item.id, 0)
                    ),
                ]
                .spacing(self.gap(8.))
                .into()
            }
            None => {
                return self
                    .body(
                        l.t("Загружаем запись…", "Loading archived entry…"),
                        14,
                        self.muted,
                    )
                    .into()
            }
        };
        let mut c = Column::new().spacing(self.gap(10.)).width(Length::Fill);
        let is_task = item.assignment;
        if item.historical {
            c = c.push(self.body(
                l.t(
                    "Сохранённая копия из прошлой версии хендбука. В текущей статье этого файла уже нет.",
                    "Saved from an earlier handbook. This file is no longer listed in the current article.",
                ),
                15,
                self.muted,
            ));
        }
        if let Some(target) = &data.matched {
            if let Some(hit) = app
                .search
                .results
                .as_ref()
                .and_then(|r| r.as_ref().ok())
                .and_then(|page| page.hits.iter().find(|h| h.id == item.id))
            {
                let snippet = self.marked(&hit.excerpt, &hit.excerpt_marks, 15, self.text, false);
                let label = format!(
                    "{} · {} {}",
                    l.t("Открыть совпадение", "Open match"),
                    l.t("стр.", "p."),
                    target.start / PAGE_SIZE + 1
                );
                c = c.push(
                    self.panel(
                        column![snippet, self.link(label, BOOK, Message::ReadMatch)]
                            .spacing(self.gap(5.))
                            .width(Length::Fill),
                    ),
                );
            }
        }
        if let Some(file) = &data.file {
            let mut actions = row![self.entry_button(
                if matches!(file.coverage.as_str(), "text" | "partial") {
                    l.t("Читать текст", "Read text")
                } else {
                    l.t("Сведения о файле", "File details")
                },
                BOOK,
                Message::ReadText(item.id, 0),
                self.surface
            )]
            .spacing(self.gap(8.));
            if let Some(id) = file.original_id {
                if file.viewable {
                    actions = actions.push(self.entry_button(
                        l.t("Открыть файл", "Open original"),
                        EXTERNAL,
                        Message::OpenOriginal(id, false),
                        self.surface,
                    ));
                }
                actions = actions.push(self.entry_button(
                    l.t("Открыть папку", "Open folder"),
                    ARROW,
                    Message::OpenOriginal(id, true),
                    self.surface,
                ));
            }
            c = c
                .push(self.body(
                    format!(
                        "{} · {}",
                        coverage(&file.coverage, l),
                        if file.saved {
                            l.t("Оригинал сохранён", "Original saved")
                        } else {
                            l.t(
                                "Оригинал недоступен локально",
                                "Original unavailable locally",
                            )
                        }
                    ),
                    14,
                    self.muted,
                ))
                .push(actions.wrap());
            if let Some(origin) = &data.origin {
                let category = archive::kind(origin.kind(), l);
                let title = if origin.title().is_empty() {
                    l.t("Без названия", "Untitled")
                } else {
                    origin.title()
                };
                let hint = if app.origin.loading {
                    l.t("Открываем запись…", "Opening record…")
                } else {
                    l.t("Вложение из записи", "Attached to")
                };
                c = c.push(
                    self.press(
                        row![
                            column![
                                self.body(format!("{hint} · {category}"), 13, self.muted),
                                self.bold(title, 15, self.text)
                            ]
                            .spacing(self.gap(4.))
                            .width(Length::Fill),
                            self.glyph(ARROW, 16, self.accent)
                        ]
                        .spacing(self.gap(9.))
                        .align_y(Alignment::Center),
                        Message::OpenOrigin,
                        !app.origin.loading,
                        self.surface,
                        self.surface,
                        [10, 12],
                        Length::Fill,
                    ),
                );
                if app.origin.unavailable {
                    c = c.push(self.warning(l.t(
                        "Не удалось открыть связанную запись. Найди файл в архиве заново.",
                        "Could not open the linked record. Look up this file in Archive again.",
                    )));
                }
            }
        }
        if is_task {
            c = c.push(self.assignment_actions(app, data, item.id));
            if !data.files.is_empty() || !data.description.is_empty() {
                c = c.push(self.line());
            }
        }
        if is_task
            && data.files.is_empty()
            && data.description.is_empty()
            && !data.assignment_preview
        {
            c = c.push(self.body(
                l.t(
                    "В форме сдачи нет сохранённых инструкций или вложений.",
                    "No instructions or attachments are archived on the submission form.",
                ),
                14,
                self.muted,
            ));
        } else {
            let notice = data.mail.as_ref().and_then(|mail| mail.notice.as_ref());
            if let Some(notice) = notice {
                c = c.push(self.mail_notice(notice, l));
                if !data.description.trim().is_empty() {
                    c = c.push(self.disclosure(
                        l.t("Текст письма", "Message text"),
                        "",
                        app.show_mail_text,
                        Message::ToggleMailText,
                    ));
                }
            } else if data.mail.as_ref().is_some_and(|mail| mail.preview_only) {
                c = c.push(self.warning(l.t(
                    "В архиве только начало письма. Полный текст доступен в Яндекс Почте.",
                    "Only a preview was saved. Open Yandex Mail for the full message.",
                )));
            }
            let show_text = notice.is_none() || app.show_mail_text;
            if show_text && !data.description.trim().is_empty() {
                let title = if is_task {
                    l.t("Условие задания", "Assignment instructions")
                } else if data.file.is_some() {
                    l.t("Предпросмотр", "Preview")
                } else if data.mail.is_some() {
                    l.t("Письмо", "Message")
                } else {
                    l.t("Описание", "Description")
                };
                if !item.post && notice.is_none() {
                    c = c.push(self.heading(title, 19, self.text, 2));
                }
                if data.file.is_some() && data.discussion.is_some() {
                    // Keep the surrounding conversation near the file actions.
                    let summary = data
                        .description
                        .split_whitespace()
                        .collect::<Vec<_>>()
                        .join(" ");
                    let text = summary.chars().take(240).collect::<String>();
                    let suffix = if text.len() < summary.len() || data.truncated {
                        "…"
                    } else {
                        ""
                    };
                    c = c.push(self.body(format!("{text}{suffix}"), 15, self.text));
                } else {
                    c = c.push(self.body(&data.description, 16, self.text));
                }
            }
            if show_text && data.truncated && data.file.is_none() {
                c = c.push(self.link(
                    l.t("Читать полностью", "Read full text"),
                    BOOK,
                    Message::Reader(crate::reader_ui::Action::Readable(item.id)),
                ));
            }
            if !data.notes.is_empty() {
                c = c.push(self.heading(l.t("Заметки занятия", "Lesson notes"), 19, self.text, 2));
                for note in &data.notes {
                    c = c.push(self.lesson_note(note, self.surface));
                }
            }
            if is_task && !data.files.is_empty() {
                c = c.push(self.assignment_files(data, app, width));
            } else if !data.files.is_empty() {
                c = c.push(self.heading(
                    format!("{} · {}", l.t("Вложения", "Attachments"), data.files.len()),
                    19,
                    self.text,
                    2,
                ));
                for file in &data.files {
                    c = c.push(self.file_row(file, app, self.bg));
                }
            }
            if !is_task
                && item.source != "yandex"
                && data.file.is_none()
                && data.files.is_empty()
                && data.notes.is_empty()
                && data.section().is_none()
                && notice.is_none()
                && data.earlier_files.is_empty()
                && data.description.is_empty()
            {
                c = c.push(self.body(
                    l.t(
                        "В архиве нет описания или вложений.",
                        "No description or attachments archived.",
                    ),
                    14,
                    self.muted,
                ));
            }
        }
        if app.discussion.current.is_some() || app.discussion.in_chat {
            c = c.push(self.line()).push(self.discussion(app));
        }
        if !data.earlier_files.is_empty() {
            c = c.push(self.line()).push(self.disclosure(
                l.t("Вложения прошлых версий", "Earlier attachments"),
                &data.earlier_files.len().to_string(),
                app.show_earlier_files,
                Message::ToggleEarlierFiles,
            ));
            if app.show_earlier_files {
                c = c.push(self.body(
                    l.t(
                        "Эти файлы остались в локальном архиве. В текущей статье ссылок на них нет.",
                        "These local copies are no longer linked from the current article.",
                    ),
                    14,
                    self.muted,
                ));
                for file in &data.earlier_files {
                    c = c.push(self.file_row(file, app, self.bg));
                }
            }
        }
        if !data.lessons.is_empty() {
            let current = data.lessons.iter().any(|g| g.current);
            let related = data.lessons.iter().any(|g| !g.current);
            let title = match (current, related) {
                (true, false) => l.t("Материалы занятия", "This lesson’s materials"),
                (false, true) => l.t("Занятия по теме", "Related lessons"),
                _ => l.t("Материалы занятий", "Lesson materials"),
            };
            c = c.push(self.line()).push(self.disclosure(
                title,
                data.facts.get("theme").map_or("", String::as_str),
                app.show_lessons,
                Message::ToggleLessonMaterials,
            ));
            if app.show_lessons {
                let columns = if width >= self.size(930) { 2 } else { 1 };
                for pair in data.lessons.chunks(columns) {
                    if pair.len() == 2 {
                        c = c.push(
                            row![
                                self.lesson_group(&pair[0], app, current && related),
                                self.lesson_group(&pair[1], app, current && related)
                            ]
                            .spacing(self.gap(14.)),
                        );
                    } else {
                        c = c.push(self.lesson_group(&pair[0], app, current && related));
                    }
                }
            }
        }
        if !data.comments.is_empty() {
            c = c.push(self.line()).push(self.heading(
                format!(
                    "{} · {}",
                    l.t("Комментарии", "Comments"),
                    data.comments.len()
                ),
                20,
                self.text,
                3,
            ));
            for comment in &data.comments {
                let mut meta = Vec::new();
                if !comment.author.is_empty() {
                    meta.push(comment.author.clone());
                }
                if !comment.published.is_empty() {
                    meta.push(self.stamp(&comment.published, l));
                }
                if !meta.is_empty() {
                    c = c.push(self.bold(meta.join(" · "), 14, self.muted));
                }
                if !comment.text.is_empty() {
                    c = c.push(self.body(&comment.text, 15, self.text));
                }
                c = c.push(self.link(
                    format!(
                        "{} #{}",
                        l.t("Прочитать комментарий", "Read comment"),
                        comment.id
                    ),
                    BOOK,
                    Message::Reader(crate::reader_ui::Action::Readable(comment.id)),
                ));
            }
        }
        if item.source == "time" && app.search.query.chat_record.is_none() {
            c = c.push(self.link(
                l.t("Вся переписка", "Open conversation"),
                ARROW,
                Message::Archive(crate::archive_ui::Action::FromTime(item.id)),
            ));
        }
        if let Some(section) = data.section() {
            let label = match section {
                Place::Course(_) | Place::All => l.t("Все записи курса", "Browse course records"),
                Place::Topic(_, _) => l.t("Все записи по теме", "Browse topic records"),
                Place::Lesson(_, _, _) => l.t("Все записи занятия", "Browse lesson records"),
            };
            c = c.push(self.link(label, ARROW, Message::BrowseSection(item.id)));
        }
        c = c.push(self.line()).push(self.disclosure(
            l.t("Сведения о записи", "Record details"),
            &format!("{} · #{}", l.source(&item.source), item.id),
            app.record_details,
            Message::ToggleRecordDetails,
        ));
        if !app.record_details {
            return c.into();
        }
        for key in [
            "state",
            "score",
            "maxScore",
            "theme",
            "isLateDaysEnabled",
            "LOCATION",
            "ORGANIZER",
        ] {
            if let Some(value) = data.facts.get(key) {
                c = c.push(
                    row![
                        self.body(fact_label(key, l), 14, self.muted),
                        self.bold(fact_value(key, value, l), 14, self.text),
                    ]
                    .spacing(self.gap(12.))
                    .wrap(),
                );
            }
        }
        let mut records = Row::new().spacing(self.gap(10.));
        if data.file.is_none() && (!data.truncated || data.mail.is_some()) {
            records = records.push(self.link(
                format!("{} #{}", l.t("Запись архива", "Archived record"), item.id),
                BOOK,
                Message::ReadText(item.id, 0),
            ));
        }
        if let Some(id) = data.material_id {
            records = records.push(self.link(
                format!("{} #{id}", l.t("Материал LMS", "LMS exercise record")),
                BOOK,
                Message::ReadText(id, 0),
            ));
        }
        c.push(records.wrap()).into()
    }

    pub(super) fn entry_button<'a>(
        self,
        name: &str,
        icon: char,
        msg: Message,
        surface: Color,
    ) -> E<'a> {
        self.press(
            row![
                self.glyph(icon, 14, self.muted),
                self.bold(name, 13, self.text)
            ]
            .spacing(self.gap(6.))
            .align_y(Alignment::Center),
            msg,
            true,
            surface,
            surface,
            [5, 6],
            Length::Shrink,
        )
    }

    pub(super) fn disclosure<'a>(
        self,
        title: &str,
        aside: &str,
        open: bool,
        msg: Message,
    ) -> E<'a> {
        let mut r = row![self.bold(title, 18, self.text)]
            .align_y(Alignment::Center)
            .spacing(self.gap(9.));
        if !aside.is_empty() {
            r = r.push(self.body(aside, 14, self.muted));
        }
        r = r.push(horizontal_space()).push(self.glyph(
            if open { '\u{e074}' } else { ARROW },
            16,
            self.muted,
        ));
        self.press(r, msg, true, self.bg, self.bg, [7, 3], Length::Fill)
    }

    fn lesson_note<'a>(self, note: &LessonNote, surface: Color) -> E<'a> {
        self.press(
            row![
                self.body(&note.preview, 14, self.text).width(Length::Fill),
                self.glyph(ARROW, 14, self.muted)
            ]
            .spacing(self.gap(7.))
            .align_y(Alignment::Center),
            Message::Reader(crate::reader_ui::Action::Readable(note.id)),
            true,
            surface,
            surface,
            [8, 10],
            Length::Fill,
        )
    }

    fn lesson_group<'a>(self, lesson: &Lesson, app: &App, mixed: bool) -> E<'a> {
        let l = app.language();
        let (prefix, title) = lesson_title(&lesson.title);
        let mut group = Column::new().width(Length::Fill).spacing(self.gap(9.));
        let relation = if mixed {
            Some(if lesson.current {
                l.t("Это занятие", "This lesson")
            } else {
                l.t("По этой теме", "Related lesson")
            })
        } else {
            None
        };
        let eyebrow = [prefix, relation]
            .into_iter()
            .flatten()
            .collect::<Vec<_>>()
            .join("  ·  ");
        if !eyebrow.is_empty() {
            group = group.push(self.bold(eyebrow, 13, self.accent));
        }
        group = group.push(self.heading(title, 18, self.text, 3));
        for file in &lesson.files {
            group = group.push(self.file_row(file, app, self.surface));
        }
        if !lesson.notes.is_empty() {
            let open = app.lesson_notes.contains(&lesson.id);
            let name = format!(
                "{} ({})",
                l.t("Заметки занятия", "Lesson notes"),
                lesson.notes.len()
            );
            group = group.push(self.entry_button(
                &name,
                if open { '\u{e074}' } else { ARROW },
                Message::ToggleLessonNotes(lesson.id),
                self.surface,
            ));
            if open {
                for note in &lesson.notes {
                    group = group.push(self.lesson_note(note, self.raised));
                }
            }
        }
        let edge = crate::design::blend(self.surface, self.border, 0.48);
        container(group)
            .padding(self.pad(16))
            .width(Length::Fill)
            .style(move |_| skin(self.surface, edge, 11.))
            .into()
    }

    fn assignment_files<'a>(self, data: &Detail, app: &App, width: f32) -> E<'a> {
        let l = app.language();
        let mut sections = Column::new().width(Length::Fill).spacing(self.gap(16.));
        let columns = if width >= self.size(930) { 2 } else { 1 };
        for (role, files) in data.file_groups() {
            let name = match role {
                FileRole::Reference => l.t("Файлы задания", "Assignment files"),
                FileRole::Submission => l.t("Файлы ответа", "Submission files"),
                FileRole::Comment => l.t("Из комментариев", "Comment attachments"),
                FileRole::Other => l.t("Другие вложения", "Other attachments"),
            };
            let title = format!("{name} · {}", files.len());
            let mut section = column![self.heading(title, 17, self.text, 2)]
                .spacing(self.gap(9.))
                .width(Length::Fill);
            for pair in files.chunks(columns) {
                let mut line = Row::new().spacing(self.gap(12.)).width(Length::Fill);
                for file in pair {
                    line = line.push(self.file_row(file, app, self.bg));
                }
                section = section.push(line);
            }
            sections = sections.push(section);
        }
        sections.into()
    }

    pub(super) fn file_row<'a>(self, f: &File, app: &App, surface: Color) -> E<'a> {
        let l = app.language();
        let has_text = matches!(f.coverage.as_str(), "text" | "partial");
        let primary = f.original_id.filter(|_| f.viewable);
        let (name, action, icon) = if let Some(id) = primary {
            (
                l.t("Открыть файл", "Open original"),
                Message::OpenOriginal(id, false),
                EXTERNAL,
            )
        } else if has_text {
            (
                l.t("Читать текст", "Read text"),
                Message::ReadText(f.id, 0),
                BOOK,
            )
        } else {
            (
                l.t("Сведения о файле", "File details"),
                Message::ReadText(f.id, 0),
                BOOK,
            )
        };
        let ext = std::path::Path::new(&f.title)
            .extension()
            .and_then(|s| s.to_str())
            .filter(|s| {
                !s.is_empty() && s.len() <= 5 && s.bytes().all(|b| b.is_ascii_alphanumeric())
            });
        let mark: E<'a> = if let Some(ext) = ext {
            self.bold(ext.to_ascii_uppercase(), 12, self.accent).into()
        } else {
            self.glyph(BOOK, 16, self.accent).into()
        };
        let mark = container(mark)
            .padding(self.pad([7, 6]))
            .style(move |_| skin(self.tint, self.tint, 5.));
        let caption = row![
            self.body(name, 13, self.muted),
            self.glyph(icon, 13, self.muted)
        ]
        .spacing(self.gap(6.))
        .align_y(Alignment::Center);
        let file = self.press(
            row![
                mark,
                column![self.bold(&f.title, 14, self.text), caption]
                    .spacing(self.gap(4.))
                    .width(Length::Fill)
            ]
            .spacing(self.gap(9.))
            .align_y(Alignment::Center),
            action,
            true,
            self.raised,
            self.raised,
            [9, 10],
            Length::Fill,
        );
        let open = app.file_options == Some(f.id);
        let mut file_line = row![file].align_y(Alignment::Center).spacing(self.gap(4.));
        if f.original_id.is_some() {
            file_line = file_line.push(self.entry_button(
                l.t("Ещё", "More"),
                if open { '\u{e074}' } else { '\u{e071}' },
                Message::ToggleFileOptions(f.id),
                surface,
            ));
        }
        let mut c = column![file_line].spacing(self.gap(5.));
        let show_comment = f.comment && f.role != FileRole::Comment;
        if open || !has_text || !f.saved || f.coverage == "partial" || show_comment {
            let mut meta = vec![
                coverage(&f.coverage, l),
                if f.saved {
                    l.t("Оригинал сохранён", "Original saved")
                } else {
                    l.t(
                        "Оригинал недоступен локально",
                        "Original unavailable locally",
                    )
                },
            ];
            if show_comment {
                meta.push(l.t("Из комментария", "From a comment"));
            }
            c = c.push(self.body(meta.join(" · "), 13, self.muted));
        }
        if open {
            let mut actions = Row::new().spacing(self.gap(6.));
            if primary.is_some() {
                actions = actions.push(self.entry_button(
                    if has_text {
                        l.t("Читать текст", "Read text")
                    } else {
                        l.t("Сведения о файле", "File details")
                    },
                    BOOK,
                    Message::ReadText(f.id, 0),
                    surface,
                ));
            }
            if let Some(id) = f.original_id {
                actions = actions.push(self.entry_button(
                    l.t("Открыть папку", "Open folder"),
                    EXTERNAL,
                    Message::OpenOriginal(id, true),
                    surface,
                ));
            }
            c = c.push(actions.wrap());
        }
        c.into()
    }
}
