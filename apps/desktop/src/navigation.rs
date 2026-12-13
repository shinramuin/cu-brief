//! The keyboard and both forms of the navigation bar share one tab order.
use crate::{archive_ui, discussion, keyboard, reader_ui, score_ui, App, Edit, Message};
use cu_brief_desktop::{assessments::Action as PlanAction, calendar::Action as CalendarAction};
use iced::{
    keyboard::{key::Named, Key, Modifiers},
    Task,
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Page {
    Day,
    Assessments,
    Archive,
    Sources,
    Settings,
}

impl Page {
    pub const ALL: [Self; 5] = [
        Self::Day,
        Self::Assessments,
        Self::Archive,
        Self::Sources,
        Self::Settings,
    ];

    pub fn icon(self) -> char {
        match self {
            Self::Day => '\u{e1c0}',
            Self::Assessments => '\u{e233}',
            Self::Archive => '\u{e0fa}',
            Self::Sources => '\u{e038}',
            Self::Settings => '\u{e157}',
        }
    }

    pub fn shortcut(self) -> String {
        let n = Self::ALL
            .iter()
            .position(|p| *p == self)
            .expect("all tabs are listed")
            + 1;
        if cfg!(target_os = "macos") {
            format!("⌘{n}")
        } else {
            format!("Ctrl+{n}")
        }
    }
}

pub(super) fn key_press(key: Key, mods: Modifiers) -> Option<Message> {
    use reader_ui::{Action, Field};
    match key {
        Key::Character(c) if mods == Modifiers::COMMAND => match c.as_str() {
            "k" | "K" | "л" | "Л" => Some(Message::FocusArchive),
            "f" | "F" | "а" | "А" => Some(Message::Reader(Action::Open(Field::Find))),
            "g" | "G" | "п" | "П" => Some(Message::Reader(Action::Open(Field::Page))),
            "," | "б" | "Б" => Some(Message::Navigate(Page::Settings)),
            s if s.len() == 1 => {
                let index = s.as_bytes()[0].checked_sub(b'1')? as usize;
                Page::ALL.get(index).copied().map(Message::Navigate)
            }
            _ => None,
        },
        Key::Character(c) if mods.command() && mods.shift() && matches!(c.as_str(), "0" | ")") => {
            Some(Message::Edit(Edit::Recover))
        }
        Key::Named(Named::F9) => Some(Message::Edit(Edit::Recover)),
        Key::Named(Named::Tab) => Some(Message::Tab(mods.shift())),
        Key::Named(Named::Escape) => Some(Message::Escape),
        Key::Named(code @ (Named::ArrowUp | Named::ArrowDown)) if mods.is_empty() => Some(
            Message::Archive(archive_ui::Action::MoveRow(code == Named::ArrowDown)),
        ),
        _ => None,
    }
}

impl App {
    pub(super) fn toggle_nav(&mut self) -> Task<Message> {
        if let Some(y) = self.menu_return.take() {
            return Task::batch([
                Self::scroll_to(y),
                keyboard::focus(Message::Edit(Edit::Menu).focus_key()),
            ]);
        }
        self.menu = None;
        self.menu_return = Some(self.scroll.get());
        Task::batch([
            Self::scroll_to(0.),
            keyboard::focus(Message::Navigate(self.page).focus_key()),
        ])
    }

    // Re-focusing an open archive must not cancel an in-flight query or
    // restart a large prefix search. Pickers still close on a fresh visit.
    pub(super) fn focus_archive(&mut self) -> Task<Message> {
        if self.page == Page::Archive
            && self.selected.is_none()
            && self.search.query.picker.is_none()
            && self.search.query.review.is_none()
            && !self.search.query.chat_picker
        {
            self.menu_return = None;
            return Task::batch([
                Self::scroll_to(0.),
                keyboard::focus(archive_ui::INPUT.into()),
                self.refresh_results(),
            ]);
        }
        self.navigate(Page::Archive)
    }

    pub(super) fn navigate(&mut self, page: Page) -> Task<Message> {
        self.origin = Default::default();
        self.scores.leave();
        if self.page == Page::Archive {
            self.search.leave();
        }
        self.page = page;
        self.menu_return = None;
        self.start_animation();
        self.menu = None;
        self.selected = None;
        self.discussion.reset(None);
        self.entry = None;
        self.reader = None;
        if page == Page::Archive {
            return Task::batch([Self::scroll_to(0.), self.enter_archive()]);
        }
        Task::batch([Self::scroll_to(0.), self.update_display_clock()])
    }

    pub(super) fn escape(&mut self) -> Task<Message> {
        if self.menu_return.is_some() {
            return self.toggle_nav();
        }
        if let Some(h) = self.menu.take() {
            return keyboard::focus(
                if h {
                    Message::ToggleHistoryMenu
                } else {
                    Message::ToggleContentMenu
                }
                .focus_key(),
            );
        }
        if self.reader.as_ref().is_some_and(|r| r.field.is_some()) {
            return self.reader_action(reader_ui::Action::Close);
        }
        if self.reader.is_some() {
            return self.update_inner(Message::BackToEntry);
        }
        if let Some(id) = self.discussion.expanded {
            return self.discussion_action(discussion::Action::Post(id));
        }
        if self.discussion.open && self.discussion.in_chat && self.discussion.can_switch() {
            return self.discussion_action(discussion::Action::SwitchView);
        }
        if self.selected.is_some() {
            return self.update_inner(Message::CloseItem);
        }
        if self.page == Page::Archive && self.search.query.review.is_some() {
            return self.archive_action(archive_ui::Action::CloseReview);
        }
        if self.page == Page::Archive && self.search.query.chat_picker {
            return self.archive_action(archive_ui::Action::CloseChats);
        }
        if self.page == Page::Day {
            if self.calendar.open {
                return self.update_inner(Message::Calendar(CalendarAction::Toggle));
            }
            if self.calendar.selected.is_some() {
                return self.update_inner(Message::Calendar(CalendarAction::Reset));
            }
        }
        if self.page == Page::Archive && self.search.query.picker.is_some() {
            return self.archive_action(archive_ui::Action::Course(
                cu_brief_desktop::catalog::Choice::Close,
            ));
        }
        if self.page == Page::Archive && self.search.formats_open {
            return self.archive_action(archive_ui::Action::Formats);
        }
        if self.page == Page::Archive && self.search.filters_open {
            return self.archive_action(archive_ui::Action::Filters);
        }
        if self.page == Page::Assessments {
            if self.scores.open {
                return self.score_action(score_ui::Action::Back);
            }
            if self.plan.picker {
                return self.update_inner(Message::Plan(PlanAction::TogglePicker));
            }
            if self.plan.filtered_by_date() {
                return self.update_inner(Message::Plan(PlanAction::ClearDate));
            }
        }
        Task::none()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(s: &str, mods: Modifiers) -> Option<Message> {
        key_press(Key::Character(s.into()), mods)
    }

    #[test]
    fn only_unmodified_arrows_step_through_archive_results() {
        use crate::archive_ui::Action::MoveRow;
        for (code, down) in [(Named::ArrowUp, false), (Named::ArrowDown, true)] {
            assert!(matches!(key_press(Key::Named(code), Modifiers::empty()),
                Some(Message::Archive(MoveRow(actual))) if actual == down));
            for other in [Modifiers::COMMAND, Modifiers::ALT, Modifiers::SHIFT] {
                assert!(key_press(Key::Named(code), other).is_none());
            }
        }
        for key in [Named::ArrowLeft, Named::ArrowRight] {
            assert!(key_press(Key::Named(key), Modifiers::empty()).is_none());
        }
    }

    #[test]
    fn digits_follow_the_same_order_as_the_visible_tabs() {
        let expected = [
            Page::Day,
            Page::Assessments,
            Page::Archive,
            Page::Sources,
            Page::Settings,
        ];
        assert_eq!(Page::ALL, expected);
        for (index, page) in expected.into_iter().enumerate() {
            let digit = (index + 1).to_string();
            assert!(
                matches!(key(&digit, Modifiers::COMMAND), Some(Message::Navigate(p)) if p == page)
            );
            assert!(page.shortcut().ends_with(&digit));
            for other in [
                Modifiers::empty(),
                Modifiers::SHIFT,
                Modifiers::COMMAND | Modifiers::ALT,
                Modifiers::COMMAND | Modifiers::SHIFT,
            ] {
                assert!(key(&digit, other).is_none());
            }
        }
        for s in ["0", "6", "10", "-1", ""] {
            assert!(key(s, Modifiers::COMMAND).is_none());
        }
    }

    #[test]
    fn search_settings_and_reader_keys_work_with_both_layouts() {
        let cmd = Modifiers::COMMAND;
        for s in ["k", "K", "л", "Л"] {
            assert!(matches!(key(s, cmd), Some(Message::FocusArchive)));
            assert!(key(s, Modifiers::empty()).is_none());
        }
        for s in [",", "б", "Б"] {
            assert!(matches!(
                key(s, cmd),
                Some(Message::Navigate(Page::Settings))
            ));
        }
        for (s, field) in [
            ("f", reader_ui::Field::Find),
            ("а", reader_ui::Field::Find),
            ("G", reader_ui::Field::Page),
            ("П", reader_ui::Field::Page),
        ] {
            assert!(
                matches!(key(s,cmd), Some(Message::Reader(reader_ui::Action::Open(actual))) if actual == field)
            );
        }
        assert!(matches!(
            key(")", cmd | Modifiers::SHIFT),
            Some(Message::Edit(Edit::Recover))
        ));
        assert!(matches!(
            key_press(Key::Named(Named::Escape), Modifiers::empty()),
            Some(Message::Escape)
        ));
        assert!(matches!(
            key_press(Key::Named(Named::Tab), Modifiers::SHIFT),
            Some(Message::Tab(true))
        ));
    }
}
