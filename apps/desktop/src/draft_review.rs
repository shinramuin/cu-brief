//! Isolated native confirmation window. Closing the window produces no approval.
use crate::design::Ui;
use cu_brief_desktop::preferences::{Language, Preferences};
use iced::{
    event, keyboard,
    widget::{button, column, container, horizontal_rule, row, scrollable, text},
    window, Element, Event, Length, Size, Task,
};
use serde::Deserialize;
use std::io::Read;

#[derive(Deserialize)]
struct Preview {
    source: String,
    target: String,
    destination: String,
    live_destination: String,
    sender: String,
    subject: String,
    body: String,
    status: String,
}

struct Review {
    draft: Preview,
    prefs: Preferences,
    answered: bool,
}

#[derive(Clone, Debug)]
enum Choice {
    Close,
    Discard,
    Send,
    Tab(bool),
}

impl Review {
    fn can_send(&self) -> bool {
        self.draft.source == "time"
            && self.draft.status == "pending"
            && !self.draft.sender.is_empty()
            && !self.draft.live_destination.is_empty()
    }

    fn update(&mut self, choice: Choice) -> Task<Choice> {
        if self.answered {
            return Task::none();
        }
        let answer = match choice {
            Choice::Tab(true) => return iced::widget::focus_previous(),
            Choice::Tab(false) => return iced::widget::focus_next(),
            Choice::Close => "cancel",
            Choice::Discard if self.draft.status != "sending" => "discard",
            Choice::Send if self.can_send() => "send",
            _ => return Task::none(),
        };
        self.answered = true;
        println!("{answer}");
        iced::exit()
    }

    fn view(&self) -> Element<'_, Choice> {
        let d = &self.draft;
        let l = self.prefs.language;
        let ui = Ui::new(&self.prefs, true);
        let source = match d.source.as_str() {
            "time" => "Time",
            "mail" => l.t("Яндекс Почта", "Yandex Mail"),
            _ => "LMS",
        };
        let mut content = column![
            text(l.t("Проверка черновика", "Review draft")).size(ui.size(27)),
            text(source).size(ui.size(16)),
            text(&d.destination).size(ui.size(19)),
        ]
        .spacing(ui.gap(12.))
        .width(Length::Fill);
        if d.source != "mail" {
            content = content.push(text(format!("ID · {}", d.target)));
        }
        if !d.sender.is_empty() {
            content = content
                .push(text(format!("{} · {}", l.t("От кого", "From"), d.sender)))
                .push(text(format!(
                    "{} · {}",
                    l.t("Разговор в Time", "Time conversation"),
                    d.live_destination
                )));
        }
        if !d.subject.is_empty() {
            content = content.push(text(format!("{} · {}", l.t("Тема", "Subject"), d.subject)));
        }
        content = content
            .push(horizontal_rule(1))
            .push(text(l.t("Точный текст сообщения", "Exact message")).size(ui.size(14)))
            .push(text(&d.body).size(ui.size(17)))
            .push(horizontal_rule(1));
        if !self.can_send() {
            content = content.push(text(status(&d.status, l)).size(ui.size(15)));
        }
        let control = |label: &'static str, action: Choice, primary: bool| {
            let b = button(text(label).size(ui.size(15))).on_press(action.clone());
            let b = if primary {
                b
            } else {
                b.style(button::secondary)
            };
            crate::keyboard::named_control(label.to_owned(), b, action, ui.accent, true, None)
        };
        let mut actions =
            row![control(l.t("Закрыть", "Close"), Choice::Close, false)].spacing(ui.gap(10.));
        if d.status != "sending" {
            actions = actions.push(control(
                l.t("Убрать черновик", "Discard draft"),
                Choice::Discard,
                false,
            ));
        }
        if self.can_send() {
            actions = actions.push(control(
                l.t("Отправить в Time", "Send to Time"),
                Choice::Send,
                true,
            ));
        }
        scrollable(
            container(content.push(actions.wrap()))
                .padding(24)
                .width(Length::Fill),
        )
        .into()
    }
}

pub fn status(state: &str, l: Language) -> &'static str {
    match state {
        "offline" => l.t("Не удалось проверить аккаунт или разговор в Time. Можно закрыть черновик и повторить проверку позже.", "Could not verify the Time account or conversation. Close the draft and review it again later."),
        "unconfirmed" | "sending" => l.t("Отправка началась, подтверждения пока нет. Проверьте разговор в Time. Повторная отправка отключена.", "Delivery was started without a confirmed receipt. Check the conversation in Time. Resending is disabled."),
        "rejected" => l.t("Time отклонил сообщение. Проверьте доступ к разговору.", "Time rejected the message. Check access to the conversation."),
        "pending" => l.t("Ожидает проверки", "Awaiting review"),
        _ => l.t("В этом сервисе отправка из CU Brief пока недоступна. Черновик сохранён локально.", "Sending from CU Brief is unavailable for this service. This draft is saved locally."),
    }
}

pub fn run() -> iced::Result {
    let draft: Preview = serde_json::from_reader(std::io::stdin().lock().take(262144))
        .unwrap_or_else(|_| {
            eprintln!("Invalid draft preview");
            std::process::exit(2)
        });
    let prefs = Preferences::path()
        .and_then(|path| Preferences::read(&path).ok())
        .unwrap_or_default();
    iced::application(
        |r: &Review| {
            format!(
                "CU Brief · {}",
                r.prefs.language.t("Проверка черновика", "Review draft")
            )
        },
        Review::update,
        Review::view,
    )
    .theme(|r| Ui::new(&r.prefs, true).theme())
    .scale_factor(|r| f64::from(r.prefs.device.scale) / 100.)
    .subscription(|_| {
        event::listen_with(|event, _, _| match event {
            Event::Keyboard(keyboard::Event::KeyPressed {
                key: keyboard::Key::Named(keyboard::key::Named::Escape),
                ..
            }) => Some(Choice::Close),
            Event::Keyboard(keyboard::Event::KeyPressed {
                key: keyboard::Key::Named(keyboard::key::Named::Tab),
                modifiers,
                ..
            }) => Some(Choice::Tab(modifiers.shift())),
            _ => None,
        })
    })
    .font(include_bytes!("../assets/Inter-Regular.ttf").as_slice())
    .default_font(iced::Font::with_name("Inter"))
    .window(window::Settings {
        size: Size::new(700., 540.),
        min_size: Some(Size::new(320., 290.)),
        ..Default::default()
    })
    .run_with(move || {
        (
            Review {
                draft,
                prefs,
                answered: false,
            },
            Task::none(),
        )
    })
}
