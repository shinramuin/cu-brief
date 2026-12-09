use super::*;
use crate::entry::{Detail, File, Lesson, Reader, PAGE_SIZE};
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
        ("state", "evaluated") => l.t("Оценено", "Graded"),
        ("state", "failed") => l.t("Не зачтено", "Failed"),
        _ => value,
    }
}

fn coverage(status: &str, l: Language) -> &str {
    match status {
        "text" => l.t("Текст доступен", "Text available"),
        "partial" => l.t("Текст извлечён частично", "Partial text available"),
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
    pub(super) fn entry_contents<'a>(self, app: &'a App, item: &Item, width: f32) -> E<'a> {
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
        let is_task = item.source == "lms";
        if is_task && data.files.is_empty() && data.description.is_empty() {
            c = c.push(self.body(
                l.t(
                    "В форме сдачи нет сохранённых инструкций или вложений.",
                    "No instructions or attachments are archived on the submission form.",
                ),
                14,
                self.muted,
            ));
        } else {
            if !data.description.trim().is_empty() {
                let title = if is_task {
                    l.t("Условие задания", "Assignment instructions")
                } else {
                    l.t("Описание", "Description")
                };
                c = c
                    .push(self.heading(title, 19, self.text, 2))
                    .push(self.body(&data.description, 16, self.text));
            }
            if !data.files.is_empty() {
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
            if !is_task && data.files.is_empty() && data.description.is_empty() {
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
                    Message::ReadText(comment.id, 0),
                ));
            }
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
        let mut records = row![self.link(
            format!("{} #{}", l.t("Запись архива", "Archived record"), item.id),
            BOOK,
            Message::ReadText(item.id, 0)
        )]
        .spacing(self.gap(10.));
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

    fn disclosure<'a>(self, title: &str, aside: &str, open: bool, msg: Message) -> E<'a> {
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
                    group = group.push(
                        self.press(
                            row![
                                self.body(&note.preview, 14, self.text).width(Length::Fill),
                                self.glyph(ARROW, 14, self.muted)
                            ]
                            .spacing(self.gap(7.))
                            .align_y(Alignment::Center),
                            Message::ReadText(note.id, 0),
                            true,
                            self.raised,
                            self.raised,
                            [8, 10],
                            Length::Fill,
                        ),
                    );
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

    fn file_row<'a>(self, f: &File, app: &App, surface: Color) -> E<'a> {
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
        if open || !has_text || !f.saved || f.coverage == "partial" || f.comment {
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
            if f.comment {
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

    pub(super) fn text_reader<'a>(self, reader: &Reader, l: Language) -> E<'a> {
        let mut c = column![
            self.action(
                '\u{e04c}',
                l.t("К записи", "Back to entry"),
                Message::BackToEntry,
                true
            ),
            self.body(
                format!("{} #{}", l.t("Архив", "Archive"), reader.id),
                13,
                self.muted
            ),
        ]
        .spacing(self.gap(12.));
        match &reader.result {
            None => c
                .push(self.body(l.t("Читаем текст…", "Loading text…"), 14, self.muted))
                .into(),
            Some(Err(e)) => c
                .push(self.warning(feedback(e, l)))
                .push(self.action(
                    REFRESH,
                    l.t("Повторить", "Retry"),
                    Message::ReadText(reader.id, reader.offset),
                    true,
                ))
                .into(),
            Some(Ok(page)) => {
                let total_pages = page.total.div_ceil(PAGE_SIZE).max(1);
                c = c.push(self.heading(&page.title, 26, self.text, 1));
                if total_pages > 1 {
                    c = c.push(
                        row![
                            self.body(
                                format!(
                                    "{} {} / {total_pages}",
                                    l.t("Страница", "Page"),
                                    reader.offset / PAGE_SIZE + 1
                                ),
                                14,
                                self.muted
                            ),
                            self.action(
                                '\u{e04c}',
                                l.t("Предыдущая", "Previous"),
                                Message::ReadText(
                                    reader.id,
                                    reader.offset.saturating_sub(PAGE_SIZE)
                                ),
                                reader.offset > 0
                            ),
                            self.action(
                                ARROW,
                                l.t("Следующая", "Next"),
                                Message::ReadText(reader.id, reader.offset + PAGE_SIZE),
                                reader.offset + PAGE_SIZE < page.total
                            ),
                        ]
                        .spacing(self.gap(8.))
                        .align_y(Alignment::Center)
                        .wrap(),
                    );
                }
                let body = if page.text.is_empty() {
                    l.t("Текст записи пуст.", "This record contains no text.")
                } else {
                    &page.text
                };
                c.push(self.line())
                    .push(self.body(body, 16, self.text))
                    .into()
            }
        }
    }
}
