//! Some window systems also emit printable text for command shortcuts like
//! Ctrl+1. Keep those keystrokes out of the editor before it moves the caret.
use crate::{navigation, Message};
use iced::{
    advanced::{
        layout, mouse, renderer,
        widget::{tree, Operation, Tree},
        Clipboard, Layout, Shell, Widget,
    },
    event,
    keyboard::{self, Key},
    widget::{container, Container, TextInput},
    Element, Event, Length, Rectangle, Renderer, Size, Theme,
};

pub fn editable(input: TextInput<'_, Message>) -> Container<'_, Message> {
    container(Element::new(Field(input))).id(container::Id::new("editable-field-bounds"))
}

struct Field<'a>(TextInput<'a, Message>);

impl Widget<Message, Theme, Renderer> for Field<'_> {
    fn on_event(
        &mut self,
        tree: &mut Tree,
        event: Event,
        layout: Layout<'_>,
        cursor: mouse::Cursor,
        renderer: &Renderer,
        clipboard: &mut dyn Clipboard,
        shell: &mut Shell<'_, Message>,
        viewport: &Rectangle,
    ) -> event::Status {
        if let Event::Keyboard(keyboard::Event::KeyPressed {
            key: key @ Key::Character(_),
            modifiers,
            ..
        }) = &event
        {
            if modifiers.command() && navigation::key_press(key.clone(), *modifiers).is_some() {
                // The application subscription dispatches it exactly once.
                return event::Status::Ignored;
            }
        }
        self.0.on_event(
            tree, event, layout, cursor, renderer, clipboard, shell, viewport,
        )
    }

    fn tag(&self) -> tree::Tag {
        self.0.tag()
    }
    fn state(&self) -> tree::State {
        self.0.state()
    }
    fn diff(&self, tree: &mut Tree) {
        self.0.diff(tree);
    }
    fn size(&self) -> Size<Length> {
        Widget::size(&self.0)
    }
    fn layout(
        &self,
        tree: &mut Tree,
        renderer: &Renderer,
        limits: &layout::Limits,
    ) -> layout::Node {
        Widget::layout(&self.0, tree, renderer, limits)
    }
    fn operate(
        &self,
        tree: &mut Tree,
        layout: Layout<'_>,
        renderer: &Renderer,
        op: &mut dyn Operation,
    ) {
        self.0.operate(tree, layout, renderer, op);
    }
    fn draw(
        &self,
        tree: &Tree,
        renderer: &mut Renderer,
        theme: &Theme,
        style: &renderer::Style,
        layout: Layout<'_>,
        cursor: mouse::Cursor,
        viewport: &Rectangle,
    ) {
        Widget::draw(
            &self.0, tree, renderer, theme, style, layout, cursor, viewport,
        );
    }
    fn mouse_interaction(
        &self,
        tree: &Tree,
        layout: Layout<'_>,
        cursor: mouse::Cursor,
        viewport: &Rectangle,
        renderer: &Renderer,
    ) -> mouse::Interaction {
        self.0
            .mouse_interaction(tree, layout, cursor, viewport, renderer)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::archive_ui::Action;
    use iced::{
        advanced::clipboard,
        keyboard::{key, Event as KeyEvent, Location, Modifiers},
        widget::text_input,
        Font, Point,
    };

    #[test]
    fn tab_shortcuts_do_not_modify_the_focused_field() {
        let renderer = Renderer::Secondary(iced_tiny_skia::Renderer::new(
            Font::DEFAULT,
            iced::Pixels(16.),
        ));
        let mut widget: Element<Message> =
            editable(text_input("Search", "").on_input(|s| Message::Archive(Action::Input(s))))
                .into();
        let mut tree = Tree::new(widget.as_widget());
        let bounds = Rectangle::new(Point::ORIGIN, Size::new(280., 60.));
        let node = widget.as_widget().layout(
            &mut tree,
            &renderer,
            &layout::Limits::new(Size::ZERO, bounds.size()),
        );
        let mut send = |event| {
            let mut messages = vec![];
            widget.as_widget_mut().on_event(
                &mut tree,
                event,
                Layout::new(&node),
                mouse::Cursor::Available(Point::new(18., 12.)),
                &renderer,
                &mut clipboard::Null,
                &mut Shell::new(&mut messages),
                &bounds,
            );
            messages
        };
        send(Event::Mouse(mouse::Event::ButtonPressed(
            mouse::Button::Left,
        )));
        send(Event::Mouse(mouse::Event::ButtonReleased(
            mouse::Button::Left,
        )));
        let stroke = |s: &str, mods| {
            Event::Keyboard(KeyEvent::KeyPressed {
                key: Key::Character(s.into()),
                modified_key: Key::Character(s.into()),
                physical_key: key::Physical::Code(key::Code::Digit1),
                location: Location::Standard,
                modifiers: mods,
                text: Some(s.into()),
            })
        };
        send(Event::Keyboard(KeyEvent::ModifiersChanged(
            Modifiers::COMMAND,
        )));
        for ch in ["1", "5", ",", "б", "л", "f"] {
            assert!(
                send(stroke(ch, Modifiers::COMMAND)).is_empty(),
                "{ch} entered the text"
            );
        }
        send(Event::Keyboard(KeyEvent::ModifiersChanged(
            Modifiers::empty(),
        )));
        assert!(matches!(send(stroke("1", Modifiers::empty())).as_slice(),
            [Message::Archive(Action::Input(value))] if value == "1"
        ));
    }
}
