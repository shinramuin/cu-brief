use super::*;
use crate::archive_ui::{Action, INPUT};
use cu_brief_desktop::search::chats::{Category, Chat, ChatKind};
use iced::widget::column;

fn kind(chat: &Chat, l: Language) -> &'static str {
    match chat.kind {
        ChatKind::Direct => l.t("Личная", "Direct"),
        ChatKind::Group => l.t("Группа", "Group"),
        ChatKind::Private => l.t("Закрытый канал", "Private channel"),
        ChatKind::Public => l.t("Канал", "Channel"),
        ChatKind::Unknown => l.t("Переписка", "Conversation"),
    }
}

fn name(chat: &Chat, l: Language) -> &str {
    if chat.name.trim().is_empty() {
        l.t("Без названия", "Untitled")
    } else {
        &chat.name
    }
}

impl Ui {
    pub(super) fn chat_scope<'a>(
        self,
        room: Option<&Chat>,
        anchor: i64,
        filtered: bool,
        l: Language,
    ) -> E<'a> {
        let label = room.map_or_else(
            || format!("Time · #{anchor}"),
            |c| format!("{} · {} · #{}", name(c, l), kind(c, l), c.id),
        );
        let mut scope = row![self.bold(label, 15, self.text)];
        if filtered && room.is_some() {
            scope = scope.push(self.link(
                l.t("Все сообщения", "Show all messages"),
                ARROW,
                Message::Archive(Action::ChatMessages),
            ));
        }
        scope
            .push(self.link(
                l.t("Весь Time", "All of Time"),
                ARROW,
                Message::Archive(Action::ClearChat),
            ))
            .align_y(Alignment::Center)
            .spacing(self.gap(12.))
            .wrap()
            .into()
    }

    pub(super) fn chat_directory<'a>(self, app: &App, width: f32) -> E<'a> {
        let l = app.language();
        let state = &app.search;
        let dir = &state.directory;
        let tight = width < self.size(720);
        let rooms = state
            .results
            .as_ref()
            .and_then(|result| result.as_ref().ok())
            .and_then(|page| page.chats.as_deref());
        let matches = rooms.map(|rooms| dir.page(rooms));
        let mut input = text_input(
            if width < self.size(270) {
                l.t("Название", "Name")
            } else {
                l.t("Имя или название канала", "Name or channel")
            },
            &dir.filter,
        )
        .padding(self.pad([12, 14]))
        .id(text_input::Id::new(INPUT))
        .on_input(|s| Message::Archive(Action::Input(s)))
        .width(Length::Fill)
        .font(self.font())
        .size(self.size(16))
        .style(self.input_style());
        if let Some(first) = matches.as_ref().and_then(|p| p.rows.first()) {
            input = input.on_submit(Message::Archive(Action::Chat(first.id)));
        }
        let mut options = Row::new().spacing(self.gap(6.)).align_y(Alignment::Center);
        for (c, label) in [
            (Category::All, l.t("Все", "All")),
            (Category::Direct, l.t("Личные", "Direct")),
            (Category::Groups, l.t("Группы", "Groups")),
            (Category::Channels, l.t("Каналы", "Channels")),
        ] {
            options = options.push(self.choice(
                label,
                dir.category == c,
                Message::Archive(Action::ChatCategory(c)),
            ));
        }
        let mut content = column![
            self.link(
                l.t("К поиску", "Back to search"),
                '\u{e04c}',
                Message::Archive(Action::CloseChats)
            ),
            self.heading(
                l.t("Переписки Time", "Time conversations"),
                22,
                self.text,
                2
            ),
            crate::keyboard::editable(input).width(Length::Fill),
            options.wrap(),
        ]
        .spacing(self.gap(12.))
        .width(Length::Fill);
        let Some(page) = matches else {
            if state.results.is_none() {
                return content
                    .push(self.body(l.t("Загрузка…", "Loading…"), 15, self.muted))
                    .into();
            }
            return content
                .push(self.warning(l.t(
                    "Не удалось загрузить список переписок.",
                    "Could not read the conversation list.",
                )))
                .push(self.action(
                    REFRESH,
                    l.t("Повторить", "Retry"),
                    Message::Archive(Action::Retry),
                    true,
                ))
                .into();
        };
        if rooms.is_some_and(|r| r.is_empty()) {
            return content
                .push(self.body(
                    l.t(
                        "В архиве пока нет переписок. Обнови Time в источниках.",
                        "No conversations saved yet. Refresh Time in Sources.",
                    ),
                    15,
                    self.muted,
                ))
                .push(self.link(page_name(Page::Sources, l), ARROW, Message::SourceDetails))
                .into();
        }
        if page.total == 0 {
            return content
                .push(self.body(
                    l.t(
                        "Нет совпадений. Проверь название или выбери другой тип переписки.",
                        "No matches. Check the name or choose another conversation type.",
                    ),
                    15,
                    self.muted,
                ))
                .into();
        }
        if !state.query.text.trim().is_empty()
            || state.query.files_only
            || state.query.period.is_some()
        {
            content = content.push(self.body(
                l.t(
                    "Поиск и фильтры сохранятся внутри переписки.",
                    "Your search and filters will stay active in the conversation.",
                ),
                14,
                self.muted,
            ));
        }
        let range = format!(
            "{}–{} {} {}",
            page.start + 1,
            page.start + page.rows.len(),
            l.t("из", "of"),
            page.total
        );
        let mut list = Column::new().width(Length::Fill);
        for chat in page.rows {
            let title = self.bold(name(chat, l), 16, self.text);
            let meta = self.body(
                format!(
                    "{} · #{}   ·   {} {}",
                    kind(chat, l),
                    chat.id,
                    l.t("Сообщений", "Messages"),
                    chat.messages
                ),
                13,
                self.muted,
            );
            let mut item = column![title, meta]
                .spacing(self.gap(4.))
                .width(Length::Fill);
            let stamp = (!chat.last_message_at.is_empty())
                .then(|| self.body(self.stamp(&chat.last_message_at, l), 14, self.muted));
            let mut line = Row::new().align_y(Alignment::Center).spacing(self.gap(14.));
            if tight {
                if let Some(date) = stamp {
                    item = item.push(date);
                }
                line = line.push(item);
            } else {
                line = line.push(item);
                if let Some(date) = stamp {
                    line = line.push(date);
                }
            }
            if !self.short_labels {
                line = line.push(self.glyph(ARROW, 16, self.muted));
            }
            list = list.push(self.line()).push(self.press(
                line,
                Message::Archive(Action::Chat(chat.id)),
                true,
                self.bg,
                self.bg,
                [12, if tight { 4 } else { 12 }],
                Length::Fill,
            ));
        }
        let mut foot = Row::new().spacing(self.gap(12.)).align_y(Alignment::Center);
        if let Some(previous) = page.previous {
            foot = foot.push(self.action(
                '\u{e04c}',
                l.t("Назад", "Previous"),
                Message::Archive(Action::ChatPage(previous)),
                true,
            ));
        }
        foot = foot.push(self.body(range, 14, self.muted));
        if let Some(next) = page.next {
            foot = foot.push(self.action(
                ARROW,
                l.t("Далее", "Next"),
                Message::Archive(Action::ChatPage(next)),
                true,
            ));
        }
        content
            .push(list.push(self.line()))
            .push(foot.wrap())
            .into()
    }
}
