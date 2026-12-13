//! Search controls are independent of result rows and database jobs.
use super::*;
use cu_brief_desktop::search::Query;
use iced::widget::column;

fn current_filters(q: &Query, l: Language) -> String {
    let mut labels = Vec::new();
    if let Some(key) = q.source {
        labels.push(l.source(key));
    }
    if q.phrase && q.record_number().is_none() {
        labels.push(l.t("Точная фраза", "Exact phrase"));
    }
    if q.whole_numbers && q.has_number_filter() {
        labels.push(l.t("Числа целиком", "Whole numbers"));
    }
    if q.files_only {
        labels.push(if q.file_type == FileType::All {
            l.t("Только файлы", "Files only")
        } else {
            q.file_type.label(l)
        });
        if q.name_only {
            labels.push(l.t("Только имена", "Names only"));
        }
    }
    if q.assignments_only {
        labels.push(l.t("Задания", "Assignments"));
    }
    if q.period.is_some() {
        labels.push(l.t("Изменения", "Changes"));
    }
    if q.can_sort() && q.added_first {
        labels.push(l.t("Сначала новые в архиве", "Recently added first"));
    }
    labels.join(" · ")
}

impl Ui {
    pub(in crate::views) fn file_controls<'a>(self, q: &Query, l: Language, open: bool) -> E<'a> {
        let kind = q.file_type;
        let name = if kind == FileType::All {
            kind.label(l).to_string()
        } else {
            format!("{} · {}", l.t("Формат", "Format"), kind.label(l))
        };
        let format = self.press(
            row![
                self.bold(
                    name,
                    14,
                    if kind == FileType::All {
                        self.text
                    } else {
                        self.accent
                    }
                ),
                self.glyph(if open { '\u{e074}' } else { '\u{e071}' }, 14, self.accent)
            ]
            .spacing(self.gap(8.))
            .align_y(Alignment::Center),
            Message::Archive(Action::Formats),
            true,
            self.bg,
            self.border,
            if self.short_labels { [6, 6] } else { [7, 11] },
            Length::Shrink,
        );
        let names = self.choice(
            if q.name_only {
                l.t("✓ Только имена файлов", "✓ File names only")
            } else {
                l.t("Только имена файлов", "File names only")
            },
            q.name_only,
            Message::Archive(Action::NameOnly),
        );
        let mut controls = column![row![format, names]
            .spacing(self.gap(8.))
            .align_y(Alignment::Center)
            .wrap()]
        .width(Length::Fill)
        .spacing(self.gap(8.));
        if open {
            let mut list = Row::new().spacing(self.gap(6.)).align_y(Alignment::Center);
            for entry in FileType::OPTIONS {
                list = list.push(self.choice(
                    entry.label(l),
                    kind == entry,
                    Message::Archive(Action::Format(entry)),
                ));
            }
            controls = controls.push(list.wrap());
        }
        controls.into()
    }

    pub(in crate::views) fn archive_controls<'a>(
        self,
        q: &Query,
        l: Language,
        width: f32,
        expanded: bool,
        formats_open: bool,
        has_source: impl Fn(&str) -> bool,
    ) -> E<'a> {
        let tight = width < self.size(720);
        let compact = width < self.size(620);
        let field = text_input(
            if width < self.size(260) {
                l.t("Поиск", "Search")
            } else if q.name_only {
                l.t("Имя файла или #номер", "File name or #ID")
            } else if q.phrase {
                l.t("Слова по порядку", "Words in order")
            } else if tight {
                l.t("Поиск или #номер", "Search or #ID")
            } else {
                l.t(
                    "Задание, сообщение, текст файла или #номер записи",
                    "Assignment, message, file contents or #record ID",
                )
            },
            &q.text,
        )
        .padding(self.pad([12, 14]))
        .id(text_input::Id::new(INPUT))
        .on_input(|s| Message::Archive(Action::Input(s)))
        .on_submit(Message::Archive(Action::Submit))
        .width(Length::Fill)
        .font(self.font())
        .size(self.size(16))
        .style(self.input_style());
        let input = crate::keyboard::editable(field).width(Length::Fill);
        let mut bar = row![input]
            .spacing(self.gap(12.))
            .align_y(Alignment::Center);
        let phrase = || {
            self.choice(
                if q.phrase {
                    l.t("✓ Точная фраза", "✓ Exact phrase")
                } else {
                    l.t("Точная фраза", "Exact phrase")
                },
                q.phrase,
                Message::Archive(Action::Phrase),
            )
        };
        let numbers = || {
            self.choice(
                if q.whole_numbers {
                    l.t("✓ Числа целиком", "✓ Whole numbers")
                } else {
                    l.t("Числа целиком", "Whole numbers")
                },
                q.whole_numbers,
                Message::Archive(Action::Numbers),
            )
        };
        if !tight && q.record_number().is_none() {
            bar = bar.push(phrase());
            if q.has_number_filter() {
                bar = bar.push(numbers());
            }
        }
        if !q.text.is_empty() && width >= self.size(330) {
            bar = bar.push(self.choice(
                l.t("Очистить", "Clear"),
                false,
                Message::Archive(Action::Clear),
            ));
        } else if !tight {
            bar = bar.push(self.body(
                if cfg!(target_os = "macos") {
                    "⌘ K"
                } else {
                    "Ctrl + K"
                },
                14,
                self.muted,
            ));
        }

        let shortcuts = |row: Row<'a, Message>| {
            let row = row.push(self.courses_button(l));
            if q.source == Some("time") || (q.source.is_none() && has_source("time")) {
                row.push(self.link(
                    if compact {
                        l.t("Чаты", "Chats")
                    } else {
                        l.t("Переписки", "Conversations")
                    },
                    ARROW,
                    Message::Archive(Action::BrowseChats),
                ))
            } else {
                row
            }
        };
        let mut controls = column![bar].spacing(self.gap(10.)).width(Length::Fill);
        if compact {
            let label = if expanded && !self.short_labels {
                l.t("Скрыть фильтры", "Hide filters")
            } else {
                l.t("Фильтры", "Filters")
            };
            let menu = row![self.choice(label, expanded, Message::Archive(Action::Filters))]
                .align_y(Alignment::Center)
                .spacing(self.gap(8.));
            controls = controls.push(shortcuts(menu).wrap());
            if !expanded {
                let active = current_filters(q, l);
                if !active.is_empty() {
                    let reset = self.choice(
                        l.t("Снять фильтры", "Clear filters"),
                        false,
                        Message::Archive(Action::ClearFilters),
                    );
                    let note = self.body(active, 13, self.muted);
                    if self.tight {
                        controls = controls.push(note).push(reset);
                    } else {
                        controls = controls.push(
                            row![note.width(Length::Fill), reset]
                                .spacing(self.gap(8.))
                                .align_y(Alignment::Center),
                        );
                    }
                }
                return controls.into();
            }
        }
        let mut filters = Row::new().spacing(self.gap(6.)).align_y(Alignment::Center);
        if tight && q.record_number().is_none() {
            filters = filters.push(phrase());
            if q.has_number_filter() {
                filters = filters.push(numbers());
            }
        }
        for key in [
            None,
            Some("lms"),
            Some("time"),
            Some("mail"),
            Some("yandex"),
            Some("handlog"),
            Some("telegram"),
        ] {
            if key == Some("telegram") && q.source != key && !has_source("telegram") {
                continue;
            }
            filters = filters.push(self.choice(
                key.map_or(l.t("Все", "All"), |s| l.source(s)),
                q.source == key,
                Message::Archive(Action::Source(key)),
            ));
        }
        filters = filters.push(self.choice(
            if q.files_only {
                l.t("✓ Только файлы", "✓ Files only")
            } else {
                l.t("Только файлы", "Files only")
            },
            q.files_only,
            Message::Archive(Action::Files),
        ));

        if !compact {
            filters = shortcuts(filters);
        }
        filters = filters.push(self.choice(
            if q.period.is_some() {
                l.t("✓ Изменения", "✓ Changes")
            } else {
                l.t("Изменения", "Changes")
            },
            q.period.is_some(),
            Message::Archive(Action::Changes),
        ));
        if q.can_sort() {
            filters = filters.push(self.choice(
                if q.added_first {
                    l.t("✓ Сначала новые в архиве", "✓ Recently added first")
                } else {
                    l.t("Сначала новые в архиве", "Recently added first")
                },
                q.added_first,
                Message::Archive(Action::AddedFirst),
            ));
        }

        controls = controls.push(filters.wrap());
        if q.files_only {
            controls = controls.push(self.file_controls(q, l, formats_open));
        }
        controls.into()
    }
}
