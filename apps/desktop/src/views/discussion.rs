use super::*;
use crate::discussion::{Action, Post, Step};
use iced::widget::column;

impl Ui {
    pub(super) fn discussion<'a>(self, app: &'a App) -> E<'a> {
        let l = app.language();
        let state = &app.discussion;
        let page = state.current.as_deref();
        let nearby = l.t("Сообщения рядом", "Nearby messages");
        let thread = if page.is_some_and(|p| p.total == 0 && p.anchor_id != p.record_id) {
            l.t("Сообщение с файлом", "Message with file")
        } else {
            l.t("Обсуждение в Time", "Time discussion")
        };
        let title = if state.in_chat { nearby } else { thread };
        let mut c =
            column![self.disclosure(title, "", state.open, Message::Discussion(Action::Toggle),)]
                .spacing(self.gap(7.))
                .width(Length::Fill);
        if !state.open {
            return c.into();
        }
        if state.can_switch() {
            let (label, icon) = if state.in_chat {
                (thread, '\u{e04c}')
            } else {
                (nearby, ARROW)
            };
            c = c.push(self.entry_button(
                label,
                icon,
                Message::Discussion(Action::SwitchView),
                self.raised,
            ));
        }
        if state.in_chat {
            return c.push(self.nearby_messages(app)).into();
        }
        let Some(page) = page else { return c.into() };
        if page.root.is_none() {
            c = c.push(self.warning(l.t(
                "Исходное сообщение не найдено. Ниже только сохранённые ответы.",
                "Original post missing. Only archived replies are shown.",
            )));
        } else if page.incomplete {
            c = c.push(self.warning(l.t(
                "Не удалось загрузить всю ветку при обновлении. Здесь только сохранённые сообщения.",
                "The last import missed part of this discussion. Only archived messages are shown.",
            )));
        }
        if let Some(root) = page.root.as_ref().filter(|r| r.id != page.record_id) {
            c = c.push(self.discussion_post(app, page.record_id, page.anchor_id, root, true));
        }
        if page.total > 0 {
            let last = page.offset + page.replies.len();
            let replies = l.t("Ответы", "Replies");
            let label = if last == page.total && page.offset == 0 {
                format!("{replies} · {}", page.total)
            } else {
                format!(
                    "{replies} {}–{last} {} {}",
                    page.offset + 1,
                    l.t("из", "of"),
                    page.total
                )
            };
            let mut controls = row![self.bold(label, 14, self.muted)]
                .spacing(self.gap(8.))
                .align_y(Alignment::Center);
            if state.busy() {
                controls = controls.push(self.body(l.t("Загрузка…", "Loading…"), 14, self.muted));
            } else {
                let button = |name, icon, offset| {
                    self.entry_button(
                        name,
                        icon,
                        Message::Discussion(Action::Page(offset)),
                        self.raised,
                    )
                };
                let prev = page.offset.saturating_sub(page.limit);
                if page.offset > 0 {
                    controls = controls.push(button(l.t("Раньше", "Earlier"), '\u{e04c}', prev));
                }
                if last < page.total {
                    controls = controls.push(button(l.t("Дальше", "Later"), ARROW, last));
                }
                if page.anchor_offset != page.offset
                    && page.root.as_ref().is_none_or(|p| page.anchor_id != p.id)
                    && page.anchor_offset != prev
                    && page.anchor_offset != last
                {
                    controls = controls.push(button(
                        l.t("К ответу", "Selected reply"),
                        BOOK,
                        page.anchor_offset,
                    ));
                }
            }
            c = c.push(controls.wrap());
        }
        if state.page_error {
            c = c.push(self.warning(l.t(
                "Не удалось открыть другую страницу. Попробуйте ещё раз или откройте запись заново.",
                "Could not load that page. Try again or reopen the record.",
            )));
        }
        for reply in &page.replies {
            c = c.push(self.discussion_post(app, page.record_id, page.anchor_id, reply, false));
        }
        c.into()
    }

    fn nearby_messages<'a>(self, app: &'a App) -> E<'a> {
        let l = app.language();
        let state = &app.discussion;
        let button = |label, icon, step| {
            self.entry_button(
                label,
                icon,
                Message::Discussion(Action::Nearby(step)),
                self.raised,
            )
        };
        if state.page_error {
            return column![
                self.warning(l.t(
                    "Не удалось показать переписку. Проверьте доступ к чату в архиве.",
                    "Could not load messages. Check that the chat is still available in Archive.",
                )),
                button(l.t("Повторить", "Retry"), REFRESH, Step::Center),
            ]
            .spacing(self.gap(6.))
            .into();
        }
        let Some(page) = &state.neighbours else {
            return self
                .body(
                    l.t("Загрузка сообщений…", "Loading messages…"),
                    14,
                    self.muted,
                )
                .into();
        };
        let today = self.dates.zone.at(now()).date_naive();
        let day = |p: &Post| moscow(&p.published).map(|t| self.dates.zone.at(t).date_naive());
        let mut previous = page.posts.first().and_then(day);
        let archive = l.t("Из архива", "From Archive");
        let label = previous
            .map(|d| format!("{} · {archive}", l.day(d, today)))
            .unwrap_or_else(|| archive.into());
        let mut controls = row![self.body(label, 14, self.muted)]
            .spacing(self.gap(8.))
            .align_y(Alignment::Center);
        if page.earlier.is_some() {
            controls = controls.push(button(l.t("Раньше", "Earlier"), '\u{e04c}', Step::Earlier));
        }
        if page.later.is_some() {
            controls = controls.push(button(l.t("Дальше", "Later"), ARROW, Step::Later));
        }
        if !page.contains_anchor() {
            controls = controls.push(button(
                l.t("К сообщению", "Selected message"),
                BOOK,
                Step::Center,
            ));
        }
        let mut posts = column![controls.wrap()]
            .width(Length::Fill)
            .spacing(self.gap(6.));
        for post in &page.posts {
            let current = day(post);
            if let Some(d) = current.filter(|_| current != previous) {
                posts = posts
                    .push(self.line())
                    .push(self.bold(l.day(d, today), 14, self.muted));
            }
            previous = current;
            posts =
                posts.push(self.discussion_post(app, page.record_id, page.anchor_id, post, false));
        }
        posts.into()
    }

    fn discussion_post<'a>(
        self,
        app: &'a App,
        record: i64,
        anchor: i64,
        post: &Post,
        root: bool,
    ) -> E<'a> {
        let l = app.language();
        let state = &app.discussion;
        let selected = anchor == post.id;
        let open = state.expanded == Some(post.id);
        let author = if post.own {
            l.t("Вы", "You")
        } else if post.author.is_empty() {
            l.t("Автор неизвестен", "Unknown author")
        } else {
            &post.author
        };
        let mut meta = row![self.bold(author, 15, if selected { self.accent } else { self.text })]
            .align_y(Alignment::Center)
            .spacing(self.gap(9.));
        if !post.published.is_empty() {
            let stamp = if state.in_chat {
                moscow(&post.published)
                    .map(|t| self.dates.time(t))
                    .unwrap_or_else(|| l.t("Время неизвестно", "Time unknown").into())
            } else {
                self.stamp(&post.published, l)
            };
            meta = meta.push(self.body(stamp, 13, self.muted));
        }
        if post.reply {
            meta = meta.push(self.body(l.t("Ответ", "Reply"), 13, self.muted));
        }
        if post.id == record {
            let marker = if state.in_chat {
                l.t("Выбрано", "Selected")
            } else {
                l.t("Открыто выше", "Open above")
            };
            meta = meta.push(self.bold(marker, 13, self.accent));
        } else if selected {
            meta =
                meta.push(self.bold(l.t("С этим файлом", "Contains this file"), 13, self.accent));
        } else if root {
            meta = meta.push(self.body(l.t("Начало ветки", "Original post"), 13, self.muted));
        }
        if post.file_count > 0 && !selected {
            meta = meta.push(self.body(
                format!("{} · {}", l.t("Файлы", "Files"), post.file_count),
                13,
                self.muted,
            ));
        }
        let mut body = column![meta.wrap()]
            .spacing(self.gap(4.))
            .width(Length::Fill);
        let detail = if open { state.detail.as_ref() } else { None };
        if let Some(Ok(d)) = detail {
            if !d.description.is_empty() {
                body = body.push(self.body(&d.description, 15, self.text));
            }
        } else if !post.preview.is_empty() && (state.in_chat || post.id != record) {
            let suffix = if post.truncated { "…" } else { "" };
            body = body.push(self.body(format!("{}{suffix}", post.preview), 15, self.text));
        }
        if post.id == record {
            return container(body)
                .padding(self.pad([9, 12]))
                .width(Length::Fill)
                .style(move |_| skin(self.tint, self.accent_edge, 7.))
                .into();
        }
        let fill = if selected {
            self.tint
        } else if root || open {
            self.surface
        } else {
            self.bg
        };
        let head = self.press(
            row![
                body,
                self.glyph(if open { '\u{e074}' } else { ARROW }, 15, self.muted)
            ]
            .spacing(self.gap(8.))
            .align_y(Alignment::Center),
            Message::Discussion(Action::Post(post.id)),
            !state.busy(),
            fill,
            if selected { self.accent_edge } else { fill },
            [9, 12],
            Length::Fill,
        );
        if !open {
            return head;
        }
        let mut c = column![head].spacing(self.gap(6.)).width(Length::Fill);
        match detail {
            None => {
                c = c.push(self.body(
                    l.t("Загрузка сообщения…", "Loading message…"),
                    14,
                    self.muted,
                ))
            }
            Some(Err(_)) => {
                c = c.push(self.warning(l.t(
                    "Не удалось открыть сообщение в архиве.",
                    "Could not open this archived message.",
                )))
            }
            Some(Ok(d)) => {
                for file in &d.files {
                    if file.id != record {
                        c = c.push(self.file_row(file, app, self.bg));
                    }
                }
            }
        }
        let mut actions = row![self.link(
            format!("{} #{}", l.t("Запись", "Record"), post.id),
            BOOK,
            Message::ReadText(post.id, 0)
        )]
        .spacing(self.gap(10.));
        if !post.url.is_empty() {
            actions = actions.push(self.link(
                l.t("Открыть в Time", "Open in Time"),
                EXTERNAL,
                Message::OpenSource(post.id),
            ));
        }
        c.push(actions.wrap()).into()
    }
}
