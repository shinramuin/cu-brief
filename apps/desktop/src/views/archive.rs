mod filters;
mod review;

use super::*;
use crate::archive_ui::{Action, INPUT};
use cu_brief_desktop::search::{Change, ChangeKind, FileType, Hit, Period, SearchError, PAGE_SIZE};
use iced::widget::column;

pub(super) fn kind<'a>(key: &'a str, l: Language) -> &'a str {
    match key {
        "attachment" | "linked attachment" => l.t("Файл", "File"),
        "archived attachment" => l.t("Архивный файл", "Earlier attachment"),
        "assignment" | "calendar task" => l.t("Задание", "Assignment"),
        "message" => l.t("Сообщение", "Message"),
        "reply" => l.t("Ответ", "Reply"),
        "email" => l.t("Письмо", "Email"),
        "handbook article" => l.t("Статья", "Article"),
        "channel" => l.t("Канал", "Channel"),
        "material" => l.t("Материал", "Material"),
        "lesson" => l.t("Занятие", "Lesson"),
        "course" => l.t("Курс", "Course"),
        "course information" => l.t("О курсе", "Course information"),
        "student information" => l.t("О студенте", "Student information"),
        "event" => l.t("Событие", "Event"),
        "calendar entry" => l.t("Запись календаря", "Calendar record"),
        "theme" => l.t("Тема", "Topic"),
        "comment" => l.t("Комментарий", "Comment"),
        _ => key,
    }
}

impl Ui {
    pub(super) fn marked_spans<Link: 'static>(
        self,
        value: &str,
        ranges: &[std::ops::Range<usize>],
    ) -> (Vec<text::Span<'static, Link, Font>>, Font) {
        use iced::widget::span;
        let emphasis = Font {
            weight: font::Weight::Semibold,
            ..self.font()
        };
        let mut parts = Vec::new();
        let mut start = 0;
        for r in ranges {
            if start < r.start {
                parts.push(span(value[start..r.start].to_owned()));
            }
            parts.push(
                span(value[r.clone()].to_owned())
                    .color(self.accent)
                    .font(emphasis),
            );
            start = r.end;
        }
        if start < value.len() {
            parts.push(span(value[start..].to_owned()));
        }
        (parts, emphasis)
    }

    pub(super) fn marked<'a>(
        self,
        value: &str,
        ranges: &[std::ops::Range<usize>],
        size: u16,
        color: Color,
        bold: bool,
    ) -> E<'a> {
        use iced::widget::rich_text;
        if ranges.is_empty() {
            return if bold {
                self.bold(value, size, color)
            } else {
                self.body(value, size, color)
            }
            .into();
        }
        let (parts, emphasis) = self.marked_spans(value, ranges);
        let rich = rich_text(parts)
            .size(self.size(size))
            .font(if bold { emphasis } else { self.font() })
            .color(color)
            .line_height(text::LineHeight::Relative(
                self.device.leading as f32 / 100.,
            ))
            .wrapping(text::Wrapping::WordOrGlyph);
        #[cfg(target_os = "linux")]
        return crate::accessibility::label(rich.into(), value.to_string(), 0);
        #[cfg(not(target_os = "linux"))]
        rich.into()
    }

    fn observed_at(self, at: Moment, l: Language) -> String {
        let local = self.dates.zone.at(at);
        let today = self.dates.zone.at(now()).date_naive();
        let day = local.date_naive();
        if day == today {
            self.dates.time(local)
        } else {
            format!("{} · {}", l.date(day), self.dates.time(local))
        }
    }

    fn change_label<'a>(self, change: Change, l: Language) -> E<'a> {
        let (what, color) = match change.kind {
            ChangeKind::Added => (l.t("Добавлено", "Added"), self.success),
            ChangeKind::Date => (l.t("Дата изменена", "Date changed"), self.accent),
            ChangeKind::Status => (l.t("Статус изменён", "Status changed"), self.accent),
            ChangeKind::Updated => (l.t("Обновлено", "Updated"), self.text),
        };
        row![
            self.bold(what, 13, color),
            self.body(self.observed_at(change.at, l), 13, self.muted)
        ]
        .spacing(self.gap(6.))
        .align_y(Alignment::Center)
        .wrap()
        .into()
    }

    fn change_window<'a>(self, l: Language, period: Period, since: Option<Moment>) -> E<'a> {
        let mut options = Row::new().spacing(self.gap(6.)).align_y(Alignment::Center);
        for (p, label) in [
            (Period::Day, l.t("24 часа", "24 hours")),
            (Period::Week, l.t("7 дней", "7 days")),
            (Period::Month, l.t("30 дней", "30 days")),
        ] {
            options =
                options.push(self.choice(label, p == period, Message::Archive(Action::Window(p))));
        }
        let mut hint = l
            .t(
                "По времени сохранения в архиве.",
                "By time saved to this archive.",
            )
            .to_string();
        if let Some(start) = since.filter(|t| t.timestamp() > now().timestamp() - period.seconds())
        {
            let local = self.dates.zone.at(start);
            hint.push_str(&format!(
                " {} {} · {}.",
                l.t("Отслеживаем с", "Tracking since"),
                l.date(local.date_naive()),
                self.dates.time(local)
            ));
        }
        row![options.wrap(), self.body(hint, 13, self.muted)]
            .spacing(self.gap(12.))
            .align_y(Alignment::Center)
            .wrap()
            .into()
    }

    pub(super) fn results_header<'a>(
        self,
        l: Language,
        width: f32,
        heading: &'static str,
        range: String,
        arrows: bool,
    ) -> E<'a> {
        let title = row![
            self.heading(heading, 19, self.text, 2),
            self.body(range, 14, self.muted)
        ]
        .align_y(Alignment::Center)
        .spacing(self.gap(10.));
        if width < self.size(720) || !arrows {
            return title.wrap().into();
        }
        title
            .push(Space::new(Length::Fill, 0))
            .push(self.body(
                l.t("↑ ↓  Выбор    Enter  Открыть", "↑ ↓  Select    Enter  Open"),
                13,
                self.muted,
            ))
            .into()
    }

    pub(super) fn archive(self, app: &App, width: f32) -> E<'_> {
        let l = app.language();
        let state = &app.search;
        let q = &state.query;
        let tight = width < self.size(720);
        if let Some(review) = q.review {
            return self.message_review(
                l,
                width,
                review,
                state.results.as_ref(),
                app.data.pulls.iter().any(|p| p.source == "telegram"),
            );
        }
        if q.chat_picker {
            return self.chat_directory(app, width);
        }
        if let Some(parent) = q.picker {
            return self.directory(app, parent, tight);
        }
        let controls = self.archive_controls(
            q,
            l,
            width,
            state.filters_open,
            state.formats_open,
            |source| app.data.pulls.iter().any(|p| p.source == source),
        );
        let mut content = column![controls].spacing(self.gap(12.)).width(Length::Fill);
        let scope = state.course_panel();
        if let Some(panel) = scope {
            content = content.push(self.course_scope(q, panel, l));
        }
        if let Some(id) = q.chat_record {
            let room = state
                .results
                .as_ref()
                .and_then(|r| r.as_ref().ok())
                .and_then(|page| page.conversation.as_deref());
            let filtered = q.files_only || q.period.is_some() || !q.text.trim().is_empty();
            content = content.push(self.chat_scope(room, id, filtered, l));
        }
        if let Some(period) = q.period {
            let since = state
                .results
                .as_ref()
                .and_then(|r| r.as_ref().ok())
                .and_then(|page| page.tracking_since);
            content = content.push(self.change_window(l, period, since));
        }
        let reset = || {
            self.link(
                l.t("Сбросить поиск", "Reset search"),
                REFRESH,
                Message::Archive(Action::Reset),
            )
        };
        match &state.results {
            None => {
                if app.archive_error.is_none() {
                    content = content.push(self.body(
                        l.t("Поиск в архиве…", "Searching archive…"),
                        15,
                        self.muted,
                    ));
                }
            }
            Some(Err(SearchError::ChatUnavailable)) => {
                content = content
                    .push(self.line())
                    .push(self.heading(l.t("Переписка недоступна", "Conversation unavailable"), 19, self.text, 2))
                    .push(self.body(l.t(
                        "Запись удалена из архива или доступ к переписке изменился.",
                        "The saved record was removed or your access to this conversation changed.",
                    ), 15, self.muted))
                    .push(reset());
            }
            Some(Err(SearchError::NoTracking)) => {
                content = content
                    .push(self.line())
                    .push(self.heading(l.t("Пока нет истории изменений", "Change tracking hasn’t started"), 19, self.text, 2))
                    .push(self.body(l.t(
                        "Обнови архив, чтобы видеть новые записи и правки. Прежние записи по-прежнему доступны в обычном поиске.",
                        "Refresh your sources to track arrivals and edits. Earlier records are still available in regular search.",
                    ), 15, self.muted))
                    .push(row![self.link(page_name(Page::Sources, l), ARROW, Message::SourceDetails),reset()].spacing(self.gap(12.)).wrap());
            }
            Some(Err(SearchError::TooLong)) => {
                content = content
                    .push(self.warning(l.t(
                        "Сократи запрос до 320 символов и 32 слов.",
                        "Limit the search to 320 characters and 32 words.",
                    )))
                    .push(reset());
            }
            Some(Err(SearchError::Unavailable)) => {
                if app.archive_error.is_none() {
                    content = content.push(self.warning(l.t(
                        "Не удалось прочитать локальный архив.",
                        "Could not read the local archive.",
                    )));
                }
                content = content.push(
                    row![
                        self.action(
                            REFRESH,
                            l.t("Повторить", "Retry"),
                            Message::Archive(Action::Retry),
                            true
                        ),
                        self.link(page_name(Page::Sources, l), ARROW, Message::SourceDetails)
                    ]
                    .spacing(self.gap(8.))
                    .wrap(),
                );
            }
            Some(Ok(page)) if page.hits.is_empty() => {
                let fresh = q.period.is_none()
                    && q.text.trim().is_empty()
                    && q.source.is_none()
                    && !q.files_only
                    && q.offset == 0;
                let (title, hint) = if q.period.is_some() {
                    (l.t("Нет изменений по этим условиям", "No matching changes"),l.t(
                        "Увеличь период или сбрось фильтры. Время последней загрузки можно проверить в источниках.",
                        "Try a longer period or reset the filters. Check Sources for the last successful refresh.",
                    ))
                } else if page.conversation.is_some()
                    && q.text.trim().is_empty()
                    && !q.files_only
                    && q.offset == 0
                {
                    (
                        l.t("Нет сохранённых сообщений", "No saved messages"),
                        l.t(
                            "Чтобы проверить новые сообщения, обнови Time в источниках.",
                            "Refresh Time in Sources to check for messages.",
                        ),
                    )
                } else if fresh {
                    (l.t("Архив пока пуст","The archive is empty"),l.t(
                        "Подключи источники и обнови архив, чтобы искать по нему без интернета.",
                        "Connect your sources and refresh the archive to search offline.",
                    ))
                } else if q.name_only || q.file_type != FileType::All {
                    (l.t("Файлы не найдены","No matching files"), l.t(
                        "Можно проверить все форматы и текст внутри файлов, сохранив запрос и источник.",
                        "Search all file formats and extracted text while keeping the current query and source.",
                    ))
                } else if q.phrase && !q.text.trim().is_empty() && q.record_number().is_none() {
                    (l.t("Фраза не найдена", "No phrase matches"), l.t(
                        "Ищем целые слова подряд. Выключи «Точная фраза», чтобы искать по началу слов в любом порядке.",
                        "This matches consecutive whole words. Turn off Exact phrase to match word prefixes in any order.",
                    ))
                } else if q.whole_numbers && q.has_number_filter() {
                    (
                        l.t("Ничего не найдено", "No matches"),
                        l.t(
                            "Ищем числа целиком. Например, запрос «кейс 3» не включает «кейс 30».",
                            "Numbers match in full. For example, “case 3” excludes “case 30”.",
                        ),
                    )
                } else {
                    (l.t("Ничего не найдено","No matches"),l.t(
                        "Попробуй начало слова, другой источник или номер записи с #.",
                        "Try a word prefix, another source, or a record number starting with #.",
                    ))
                };
                content = content
                    .push(self.line())
                    .push(self.heading(title, 19, self.text, 2))
                    .push(self.body(hint, 15, self.muted));
                let mut actions = Row::new().spacing(self.gap(12.));
                if q.offset > 0 {
                    actions = actions.push(self.link(
                        l.t("На первую страницу", "First page"),
                        ARROW,
                        Message::Archive(Action::Offset(0)),
                    ));
                }
                if q.phrase && q.record_number().is_none() && !q.text.trim().is_empty() {
                    actions = actions.push(self.choice(
                        l.t("Искать по словам", "Search by word prefixes"),
                        false,
                        Message::Archive(Action::Broaden),
                    ));
                } else if q.whole_numbers && q.has_number_filter() {
                    actions = actions.push(self.choice(
                        l.t("Искать по началу числа", "Include number prefixes"),
                        false,
                        Message::Archive(Action::Broaden),
                    ));
                }
                if q.name_only || q.file_type != FileType::All {
                    actions = actions.push(self.choice(
                        l.t("Искать во всех файлах", "Search all files"),
                        false,
                        Message::Archive(Action::AllFiles),
                    ));
                }
                if !fresh {
                    actions = actions.push(reset());
                }
                if fresh || q.period.is_some() || page.conversation.is_some() {
                    actions = actions.push(self.link(
                        page_name(Page::Sources, l),
                        ARROW,
                        Message::SourceDetails,
                    ));
                }
                content = content.push(actions.wrap());
            }
            Some(Ok(page)) => {
                let heading = if q.period.is_some() {
                    l.t("Последние изменения", "Latest changes")
                } else if page.conversation.is_some() && q.text.trim().is_empty() && !q.files_only {
                    l.t("Последние сообщения", "Latest messages")
                } else if q.text.trim().is_empty() {
                    l.t("Недавно добавленные", "Recently added")
                } else {
                    l.t("Результаты", "Results")
                };
                let range = if q.record_number().is_some() {
                    l.t("Enter · открыть", "Enter · open").to_owned()
                } else if page.hits.len() == 1 {
                    (q.offset + 1).to_string()
                } else {
                    format!("{}–{}", q.offset + 1, q.offset + page.hits.len())
                };
                content = content
                    .push(Space::new(0, self.gap(2.)))
                    .push(self.results_header(
                        l,
                        width,
                        heading,
                        range,
                        q.record_number().is_none(),
                    ));
                let mut list = Column::new().width(Length::Fill);
                for hit in &page.hits {
                    let course = scope
                        .and_then(|p| p.trail.first())
                        .map(|n| n.title.as_str())
                        .or_else(|| page.conversation.as_ref().map(|c| c.name.as_str()));
                    list = list
                        .push(self.line())
                        .push(self.hit_row(hit, l, tight, course));
                }
                content = content.push(list.push(self.line()));
                if q.offset > 0 || page.more {
                    content =
                        content.push(self.archive_pages(l, q.offset, page.more, Action::Offset));
                }
            }
        }
        content.into()
    }

    fn archive_pages<'a>(
        self,
        l: Language,
        offset: usize,
        more: bool,
        change: fn(usize) -> Action,
    ) -> E<'a> {
        row![
            self.action(
                '\u{e04c}',
                l.t("Назад", "Previous"),
                Message::Archive(change(offset.saturating_sub(PAGE_SIZE))),
                offset > 0
            ),
            self.body(
                format!("{} {}", l.t("Страница", "Page"), offset / PAGE_SIZE + 1),
                14,
                self.muted
            ),
            self.action(
                ARROW,
                l.t("Далее", "Next"),
                Message::Archive(change(offset + PAGE_SIZE)),
                more
            )
        ]
        .spacing(self.gap(12.))
        .align_y(Alignment::Center)
        .wrap()
        .into()
    }

    fn hit_row<'a>(self, hit: &Hit, l: Language, tight: bool, course: Option<&str>) -> E<'a> {
        let title = if hit.title.is_empty() {
            kind(&hit.kind, l)
        } else {
            &hit.title
        };
        let mut detail = column![self.marked(title, &hit.title_marks, 16, self.text, true)]
            .spacing(self.gap(4.))
            .width(Length::Fill);
        let context = [hit.channel.as_str(), hit.author.as_str()]
            .into_iter()
            .filter(|s| !s.is_empty() && *s != title && Some(*s) != course)
            .collect::<Vec<_>>()
            .join(" · ");
        if !context.is_empty() && self.metadata {
            detail = detail.push(self.body(&context, 13, self.muted));
        }
        if !hit.excerpt.is_empty() && hit.excerpt != title && hit.excerpt != context {
            detail =
                detail.push(self.marked(&hit.excerpt, &hit.excerpt_marks, 14, self.muted, false));
        }
        let source = l.source(&hit.source);
        let category = if hit.mail_cancellation {
            l.t("Отмена · файл", "Cancellation · file")
        } else {
            hit.inactive
                .map(|state| state.label(l))
                .unwrap_or_else(|| kind(&hit.kind, l))
        };
        let label = format!("{category} · #{}", hit.id);
        let occurrence = hit.interval(self.dates.zone);
        let time = occurrence
            .map(|(start, _, all_day)| (start, all_day))
            .or_else(|| moscow(&hit.published).map(|t| (self.dates.zone.at(t), false)));
        let origin = hit.change.map(|_| {
            if occurrence.is_none() {
                l.t("В источнике", "Source date")
            } else if matches!(hit.kind.as_str(), "assignment" | "calendar task") {
                l.t("Срок", "Due")
            } else {
                l.t("Начало", "Starts")
            }
        });
        let clock = |t, all_day| {
            if all_day {
                l.t("Весь день", "All day").to_owned()
            } else {
                self.dates.time(t)
            }
        };
        let content: E = if tight {
            let mut tags = row![
                self.bold(source, 13, self.accent),
                self.body(label, 13, self.muted)
            ]
            .spacing(self.gap(8.))
            .align_y(Alignment::Center);
            if let Some((t, all_day)) = time {
                let day = l.day(t.date_naive(), self.dates.zone.at(now()).date_naive());
                let date = format!("{day} · {}", clock(t, all_day));
                let stamp = match origin {
                    Some(label) => format!("{label} · {date}"),
                    None => date,
                };
                tags = tags.push(self.body(stamp, 13, self.muted));
            }
            column![tags.wrap()]
                .push_maybe(hit.change.map(|c| self.change_label(c, l)))
                .push(detail)
                .spacing(self.gap(5.))
                .into()
        } else {
            let label = column![
                self.bold(source, 14, self.accent),
                self.body(label, 13, self.muted)
            ]
            .push_maybe(hit.change.map(|c| self.change_label(c, l)))
            .spacing(self.gap(4.))
            .width(self.size(174));
            let mut main = row![label, detail].spacing(self.gap(16.));
            if let Some((t, all_day)) = time {
                let date = l.day(t.date_naive(), self.dates.zone.at(now()).date_naive());
                main = main.push(
                    Column::new()
                        .push_maybe(origin.map(|label| self.bold(label, 13, self.text)))
                        .push(self.body(date, 13, self.muted))
                        .push(self.body(clock(t, all_day), 13, self.muted))
                        .align_x(Alignment::End)
                        .spacing(self.gap(4.)),
                );
            }
            main.push(self.glyph(ARROW, 15, self.muted)).into()
        };
        self.press(
            content,
            Message::Archive(Action::Open(hit.id)),
            true,
            self.bg,
            self.bg,
            [13, if tight { 4 } else { 10 }],
            Length::Fill,
        )
    }
}
