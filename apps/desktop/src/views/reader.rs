use super::*;
use crate::{
    entry::page_mark,
    reader_ui::{Action, Direction, Edge, Field, Reader},
};
use cu_brief_desktop::document::{Mode, TextPage, MAX_NEEDLE, PAGE_SIZE};
use iced::widget::column;

mod position;

fn open(field: Field) -> Message {
    Message::Reader(Action::Open(field))
}

impl Ui {
    pub(super) fn text_reader<'a>(
        self,
        reader: &'a Reader,
        l: Language,
        matched: Option<&std::ops::Range<usize>>,
        width: f32,
    ) -> E<'a> {
        let mut tools = row![self.action(
            '\u{e04c}',
            l.t("К записи", "Back to entry"),
            Message::BackToEntry,
            true
        )]
        .spacing(self.gap(8.))
        .align_y(Alignment::Center);
        if reader
            .result
            .as_ref()
            .is_some_and(|p| p.as_ref().is_ok_and(|p| p.total > 0))
        {
            let find = if self.short_labels {
                l.t("Поиск", "Find")
            } else if cfg!(target_os = "macos") {
                l.t("Найти   ⌘ F", "Find   ⌘ F")
            } else {
                l.t("Найти   Ctrl+F", "Find   Ctrl+F")
            };
            tools =
                tools.push(self.choice(find, reader.field == Some(Field::Find), open(Field::Find)));
        }
        if reader.copy_text().is_some() {
            let copy = if self.short_labels {
                l.t("Копировать", "Copy")
            } else {
                l.t("Копировать страницу", "Copy page")
            };
            tools = tools.push(self.choice(copy, false, Message::Reader(Action::CopyPage)));
        }
        let mut c = column![
            tools.wrap(),
            row![
                self.body(l.t("Архив", "Archive"), 13, self.muted),
                self.copy_record(l, reader.id),
            ]
            .spacing(self.gap(4.))
            .align_y(Alignment::Center)
            .wrap(),
        ]
        .spacing(self.gap(12.))
        .width(Length::Fill);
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
                if page.can_switch {
                    let mut modes = Row::new().spacing(self.gap(8.));
                    for (mode, label) in [
                        (Mode::Readable, l.t("Текст", "Text")),
                        (Mode::Original, l.t("Исходная запись", "Original record")),
                    ] {
                        modes = modes.push(self.choice(
                            label,
                            mode == page.mode,
                            Message::Reader(Action::Switch(mode)),
                        ));
                    }
                    c = c.push(modes.wrap());
                }
                let total_pages = page.total.div_ceil(PAGE_SIZE).max(1);
                c = c.push(self.heading(
                    &page.title,
                    if self.short_labels { 18 } else { 26 },
                    self.text,
                    1,
                ));
                if total_pages > 1 {
                    c = c.push(self.page_controls(reader, total_pages, l, width, Edge::Top));
                }
                if let Some(field) = reader.field {
                    c = c.push(self.document_controls(reader, field, page, l, width));
                }
                let body = if page.text.is_empty() {
                    l.t("Текст записи пуст.", "This record contains no text.")
                } else {
                    &page.text
                };
                let active = if reader.has_searched() {
                    page.found.as_ref().map(|m| &m.range)
                } else {
                    matched.filter(|_| page.mode == Mode::Original)
                };
                let mark = active.and_then(|target| page_mark(&page.text, reader.offset, target));
                let text = self.marked(body, mark.as_slice(), 16, self.text, false);
                c = c.push(self.line()).push(
                    container(text)
                        .id(container::Id::new(position::BODY))
                        .width(Length::Fill),
                );
                if total_pages > 1 {
                    c = c.push(self.line()).push(self.page_controls(
                        reader,
                        total_pages,
                        l,
                        width,
                        Edge::Bottom,
                    ));
                }
                c.into()
            }
        }
    }

    fn page_controls<'a>(
        self,
        reader: &Reader,
        pages: usize,
        l: Language,
        width: f32,
        edge: Edge,
    ) -> E<'a> {
        let compact = width < self.size(580);
        let mut number = format!("{} / {pages}", reader.offset / PAGE_SIZE + 1);
        if !compact {
            number = format!("{} {number}", l.t("Страница", "Page"));
            if edge == Edge::Top {
                number.push_str(if cfg!(target_os = "macos") {
                    "   ⌘ G"
                } else {
                    "   Ctrl+G"
                });
            }
        }
        let current = if edge == Edge::Top {
            self.choice(
                &number,
                reader.field == Some(Field::Page),
                open(Field::Page),
            )
        } else {
            self.body(number, 14, self.muted)
                .width(Length::Shrink)
                .into()
        };
        let turn = |direction, icon, label| {
            self.action(
                icon,
                label,
                Message::Reader(Action::Turn(direction, edge)),
                reader.adjacent(direction).is_some(),
            )
        };
        row![
            current,
            turn(
                Direction::Previous,
                '\u{e04c}',
                if compact {
                    l.t("Назад", "Prev")
                } else {
                    l.t("Предыдущая", "Previous")
                }
            ),
            turn(
                Direction::Next,
                ARROW,
                if compact {
                    l.t("Далее", "Next")
                } else {
                    l.t("Следующая", "Next")
                }
            ),
        ]
        .spacing(self.gap(8.))
        .align_y(Alignment::Center)
        .wrap()
        .into()
    }

    fn document_controls<'a>(
        self,
        reader: &'a Reader,
        field: Field,
        page: &TextPage,
        l: Language,
        width: f32,
    ) -> E<'a> {
        let term = match field {
            Field::Find => &reader.draft,
            Field::Page => &reader.number,
        };
        let pages = page.total.div_ceil(PAGE_SIZE);
        let hint = match field {
            Field::Find => l.t("Поиск в тексте", "Find in text").to_string(),
            Field::Page => format!("{} 1–{pages}", l.t("Страница", "Page")),
        };
        let submit = Message::Reader(Action::Submit(field));
        let input = text_input(&hint, term)
            .id(text_input::Id::new(field.id()))
            .on_input(move |value| Message::Reader(Action::Input(field, value)))
            .on_submit(submit.clone())
            .font(self.font())
            .size(self.size(15))
            .padding(self.pad([9, 11]))
            .style(self.input_style());
        let search = crate::keyboard::editable(input)
            .width(Length::Fill)
            .max_width(self.size(if field == Field::Find { 360 } else { 200 }));
        let mut actions = Row::new().spacing(self.gap(8.)).align_y(Alignment::Center);
        let mut notice = None;
        match field {
            Field::Page => {
                let ready = reader.jump_offset().is_some();
                actions = actions.push(self.action(ARROW, l.t("Перейти", "Go"), submit, ready));
                if !term.is_empty() && !ready {
                    notice = Some(format!(
                        "{} 1–{pages}",
                        l.t("Допустимые страницы", "Page range")
                    ));
                }
            }
            Field::Find => {
                if reader.busy {
                    notice = Some(l.t("Идёт поиск…", "Searching…").into());
                } else if term.trim().chars().count() > MAX_NEEDLE {
                    notice = Some(format!(
                        "{} {MAX_NEEDLE}",
                        l.t("Ограничение по длине", "Character limit")
                    ));
                } else if reader.has_searched() {
                    if let Some(hit) = &page.found {
                        actions = actions.push(self.bold(
                            format!("{} / {}", hit.number, hit.count),
                            14,
                            self.text,
                        ));
                    } else {
                        notice = Some(l.t("Совпадений нет", "No matches").into());
                    }
                }
                let multiple =
                    reader.has_searched() && page.found.as_ref().is_some_and(|m| m.count > 1);
                if multiple {
                    actions = actions.push(self.action(
                        '\u{e04c}',
                        l.t("Назад", "Previous"),
                        Message::Reader(Action::Previous),
                        true,
                    ));
                }
                let name = if multiple {
                    l.t("Далее", "Next")
                } else {
                    l.t("Найти", "Find")
                };
                actions = actions.push(self.action(
                    ARROW,
                    name,
                    submit,
                    reader.valid_term() && !reader.busy,
                ));
            }
        }
        actions = actions.push(self.choice(
            l.t("Закрыть", "Close"),
            false,
            Message::Reader(Action::Close),
        ));
        let bar: E = if width < self.size(840) {
            column![search, actions.wrap()].spacing(self.gap(7.)).into()
        } else {
            row![search, actions.wrap()]
                .spacing(self.gap(10.))
                .align_y(Alignment::Center)
                .into()
        };
        let mut controls = column![bar].spacing(self.gap(7.)).width(Length::Fill);
        if let Some(message) = notice {
            controls = controls.push(self.body(message, 14, self.muted));
        }
        if reader.has_searched() {
            if let Some(hit) = &page.found {
                if width < self.size(580)
                    || hit.range.start > page.offset + 280
                    || hit.range.end > page.offset + PAGE_SIZE
                {
                    let mark = page_mark(&hit.context, hit.context_start, &hit.range);
                    controls = controls.push(self.marked(
                        &hit.context,
                        mark.as_slice(),
                        15,
                        self.text,
                        false,
                    ));
                    controls = controls.push(self.link(
                        l.t("Показать в тексте", "Show in text"),
                        BOOK,
                        Message::Reader(Action::ShowMatch),
                    ));
                }
            }
        }
        controls.into()
    }
}
