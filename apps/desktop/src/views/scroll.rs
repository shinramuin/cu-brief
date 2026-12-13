//! The position is a Back-navigation bookmark. Nothing on the page depends on
//! it, so recording each frame should not reconstruct the page being scrolled.
use crate::Message;
use iced::{
    advanced::{layout, mouse, renderer, widget::Tree, Layout, Widget},
    widget::{scrollable, stack},
    Element, Length, Rectangle, Renderer, Size, Theme,
};
use std::cell::Cell;

struct Bookmark<'a>(&'a Cell<f32>);

impl Widget<Message, Theme, Renderer> for Bookmark<'_> {
    fn size(&self) -> Size<Length> {
        Size::new(Length::Fill, Length::Fill)
    }

    fn layout(&self, _: &mut Tree, _: &Renderer, limits: &layout::Limits) -> layout::Node {
        layout::Node::new(limits.max())
    }

    fn draw(
        &self,
        _: &Tree,
        _: &mut Renderer,
        _: &Theme,
        _: &renderer::Style,
        layout: Layout<'_>,
        _: mouse::Cursor,
        viewport: &Rectangle,
    ) {
        // Scrollable translates the viewport into content coordinates. This
        // also tracks keyboard jumps and clamps after resizing or reflow.
        self.0.set((viewport.y - layout.bounds().y).max(0.));
    }
}

pub(super) fn pane<'a>(
    content: impl Into<Element<'a, Message>>,
    position: &'a Cell<f32>,
    notify: bool,
) -> Element<'a, Message> {
    // The base layer alone determines the content size. The observer paints
    // nothing, captures no events and never becomes a focus target.
    let body = stack![content.into(), Element::new(Bookmark(position))];
    let pane = scrollable(body)
        .id(scrollable::Id::new("main"))
        .height(Length::Fill);
    if notify {
        // AccessKit needs updated screen coordinates while scrolling.
        pane.on_scroll(|v| Message::Scrolled(v.absolute_offset().y))
            .into()
    } else {
        pane.into()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use iced::{
        advanced::{clipboard, layout, mouse, renderer, widget::Tree, Layout, Shell},
        widget::Space,
        Event, Font, Point, Rectangle, Renderer, Size, Theme,
    };

    #[test]
    fn wheel_remembers_position_and_only_notifies_an_active_accessibility_client() {
        let mut renderer = Renderer::Secondary(iced_tiny_skia::Renderer::new(
            Font::DEFAULT,
            iced::Pixels(16.),
        ));
        let viewport = Rectangle::new(Point::new(0., 64.), Size::new(360., 300.));
        for notify in [false, true] {
            let position = Cell::new(0.);
            let content = |height| {
                pane(
                    Space::new(Length::Fill, Length::Fixed(height)),
                    &position,
                    notify,
                )
            };
            let mut view = content(1200.);
            let mut tree = Tree::new(view.as_widget());
            let limits = layout::Limits::new(Size::ZERO, viewport.size());
            let node = view
                .as_widget()
                .layout(&mut tree, &renderer, &limits)
                .move_to(viewport.position());
            let cursor = mouse::Cursor::Available(Point::new(85., 112.));
            let mut messages = vec![];
            view.as_widget_mut().on_event(
                &mut tree,
                Event::Mouse(mouse::Event::WheelScrolled {
                    delta: mouse::ScrollDelta::Pixels { x: 0., y: -96. },
                }),
                Layout::new(&node),
                cursor,
                &renderer,
                &mut clipboard::Null,
                &mut Shell::new(&mut messages),
                &viewport,
            );
            assert_eq!(messages.len(), usize::from(notify));
            view.as_widget().draw(
                &tree,
                &mut renderer,
                &Theme::Dark,
                &renderer::Style::default(),
                Layout::new(&node),
                cursor,
                &viewport,
            );
            assert_eq!(position.get(), 96.);

            // A smaller result list can remove the scrollbar without a wheel event.
            let view = content(180.);
            tree.diff(view.as_widget());
            let node = view
                .as_widget()
                .layout(&mut tree, &renderer, &limits)
                .move_to(viewport.position());
            view.as_widget().draw(
                &tree,
                &mut renderer,
                &Theme::Dark,
                &renderer::Style::default(),
                Layout::new(&node),
                cursor,
                &viewport,
            );
            assert_eq!(position.get(), 0.);
        }
    }
}
