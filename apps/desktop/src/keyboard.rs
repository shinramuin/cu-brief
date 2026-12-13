// Iced 0.13 buttons handle pointer input. Participate in Iced's native focus
// traversal as well, so the very same actions work with Tab, Enter and Space.
use crate::Message;
mod field;
pub use field::editable;
use iced::{
    advanced::{
        layout, mouse, renderer,
        widget::{
            self,
            operation::{Focusable, Outcome},
            tree, Operation, Tree,
        },
        Clipboard, Layout, Renderer as _, Shell, Widget,
    },
    event,
    keyboard::{self, key::Named, Key},
    Border, Color, Element, Event, Length, Rectangle, Renderer, Size, Task, Theme,
};

struct Control<'a, M> {
    focus_color: Color,
    enabled: bool,
    child: Element<'a, M>,
    action: M,
    #[cfg(target_os = "linux")]
    accessibility_message: Option<fn(&M) -> Message>,
    key: String,
}
struct State {
    key: String,
    focused: bool,
}
impl Focusable for State {
    fn is_focused(&self) -> bool {
        self.focused
    }
    fn focus(&mut self) {
        self.focused = true
    }
    fn unfocus(&mut self) {
        self.focused = false
    }
}
pub fn control<'a>(
    child: impl Into<Element<'a, Message>>,
    action: Message,
    focus_color: Color,
    enabled: bool,
) -> Element<'a, Message> {
    named_control(
        action.focus_key(),
        child,
        action,
        focus_color,
        enabled,
        Some(Message::clone),
    )
}
pub fn named_control<'a, M: Clone + 'a>(
    key: String,
    child: impl Into<Element<'a, M>>,
    action: M,
    focus_color: Color,
    enabled: bool,
    _accessibility_message: Option<fn(&M) -> Message>,
) -> Element<'a, M> {
    Element::new(Control {
        focus_color,
        enabled,
        child: child.into(),
        action,
        #[cfg(target_os = "linux")]
        accessibility_message: _accessibility_message,
        key,
    })
}
impl<M: Clone> Widget<M, Theme, Renderer> for Control<'_, M> {
    fn size(&self) -> Size<Length> {
        self.child.as_widget().size()
    }
    fn tag(&self) -> tree::Tag {
        tree::Tag::of::<State>()
    }
    fn state(&self) -> tree::State {
        tree::State::new(State {
            key: self.key.clone(),
            focused: false,
        })
    }
    fn children(&self) -> Vec<Tree> {
        vec![Tree::new(&self.child)]
    }
    fn diff(&self, t: &mut Tree) {
        let s = t.state.downcast_mut::<State>();
        if s.key != self.key {
            s.key = self.key.clone();
            s.focused = false;
        }
        t.diff_children(std::slice::from_ref(&self.child))
    }
    fn layout(&self, t: &mut Tree, r: &Renderer, l: &layout::Limits) -> layout::Node {
        self.child.as_widget().layout(&mut t.children[0], r, l)
    }
    fn operate(&self, t: &mut Tree, l: Layout<'_>, r: &Renderer, op: &mut dyn Operation) {
        let s = t.state.downcast_mut::<State>();
        // A temporary busy state must not destroy focus. Keep the current
        // position for Tab, but skip disabled controls on a new traversal.
        if self.enabled || s.focused {
            op.focusable(s, Some(&widget::Id::new(self.key.clone())));
        }
        #[cfg(target_os = "linux")]
        {
            use crate::accessibility::{Mark, CONTENT};
            op.custom(
                &mut Mark {
                    text: String::new(),
                    level: 0,
                    bounds: l.bounds(),
                    action: self
                        .accessibility_message
                        .map(|message| message(&self.action)),
                    focus: s.focused,
                    disabled: !self.enabled,
                },
                None,
            );
            op.container(
                Some(&widget::Id::new(CONTENT)),
                l.bounds(),
                &mut |child_op| {
                    self.child
                        .as_widget()
                        .operate(&mut t.children[0], l, r, child_op)
                },
            );
        }
        if s.focused {
            op.custom(&mut CurrentKey(self.key.clone()), None);
        }
        if s.focused {
            op.container(
                Some(&widget::Id::new("focused-control-bounds")),
                l.bounds(),
                &mut |_| {},
            );
        }
    }
    fn draw(
        &self,
        t: &Tree,
        r: &mut Renderer,
        th: &Theme,
        st: &renderer::Style,
        l: Layout<'_>,
        c: mouse::Cursor,
        v: &Rectangle,
    ) {
        self.child
            .as_widget()
            .draw(&t.children[0], r, th, st, l, c, v);
        if t.state.downcast_ref::<State>().focused {
            r.fill_quad(
                renderer::Quad {
                    bounds: l.bounds(),
                    border: Border {
                        width: 2.,
                        radius: 6.into(),
                        color: self.focus_color,
                    },
                    ..Default::default()
                },
                Color::TRANSPARENT,
            );
        }
    }
    fn on_event(
        &mut self,
        t: &mut Tree,
        e: Event,
        l: Layout<'_>,
        c: mouse::Cursor,
        r: &Renderer,
        cb: &mut dyn Clipboard,
        sh: &mut Shell<'_, M>,
        v: &Rectangle,
    ) -> event::Status {
        let s = t.state.downcast_mut::<State>();
        if matches!(
            e,
            Event::Mouse(mouse::Event::ButtonPressed(mouse::Button::Left))
        ) {
            s.focused = (self.enabled || s.focused) && c.is_over(l.bounds()) && c.is_over(*v);
        }
        if self.enabled
            && s.focused
            && matches!(
                &e,
                Event::Keyboard(keyboard::Event::KeyPressed {
                    key: Key::Named(Named::Enter | Named::Space),
                    ..
                })
            )
        {
            sh.publish(self.action.clone());
            return event::Status::Captured;
        }
        self.child
            .as_widget_mut()
            .on_event(&mut t.children[0], e, l, c, r, cb, sh, v)
    }
    fn overlay<'b>(
        &'b mut self,
        tree: &'b mut Tree,
        layout: Layout<'_>,
        renderer: &Renderer,
        translation: iced::Vector,
    ) -> Option<iced::advanced::overlay::Element<'b, M, Theme, Renderer>> {
        self.child
            .as_widget_mut()
            .overlay(&mut tree.children[0], layout, renderer, translation)
    }

    fn mouse_interaction(
        &self,
        t: &Tree,
        l: Layout<'_>,
        c: mouse::Cursor,
        v: &Rectangle,
        r: &Renderer,
    ) -> mouse::Interaction {
        self.child
            .as_widget()
            .mouse_interaction(&t.children[0], l, c, v, r)
    }
}
#[derive(Default)]
struct VisibleFocus {
    scroll: Option<(Rectangle, f32)>,
    target: Option<f32>,
}
fn scroll_target(offset: f32, viewport: f32, top: f32, height: f32) -> Option<f32> {
    let bottom = top + height;
    if top >= offset && bottom <= offset + viewport {
        return None;
    }
    // At high zoom a result may be taller than the viewport. Keep its title
    // and identity visible instead of jumping all the way to its last line.
    let target = if top < offset || height + 6. > viewport {
        top - 6.
    } else {
        bottom - viewport + 6.
    };
    Some(target.max(0.))
}

impl Operation<Option<f32>> for VisibleFocus {
    fn scrollable(
        &mut self,
        _: &mut dyn widget::operation::Scrollable,
        _: Option<&widget::Id>,
        bounds: Rectangle,
        _: Rectangle,
        translation: iced::Vector,
    ) {
        self.scroll = Some((bounds, translation.y));
    }
    fn container(
        &mut self,
        id: Option<&widget::Id>,
        bounds: Rectangle,
        children: &mut dyn FnMut(&mut dyn Operation<Option<f32>>),
    ) {
        if id == Some(&widget::Id::new("focused-control-bounds")) {
            if let Some((view, offset)) = self.scroll {
                let top = bounds.y - view.y;
                self.target = scroll_target(offset, view.height, top, bounds.height);
            }
        }
        children(self)
    }
    fn finish(&self) -> Outcome<Option<f32>> {
        Outcome::Some(self.target)
    }
}
pub fn reveal() -> Task<Message> {
    widget::operate(VisibleFocus::default()).map(Message::Reveal)
}
pub fn focus(key: String) -> Task<Message> {
    widget::operate(widget::operation::focusable::focus(widget::Id::new(key)))
}

pub fn focused_id() -> Task<widget::Id> {
    widget::operate(widget::operation::focusable::find_focused())
}

struct CurrentKey(String);
#[derive(Default)]
struct Current(Option<String>);
impl Operation<Option<String>> for Current {
    fn container(
        &mut self,
        _: Option<&widget::Id>,
        _: Rectangle,
        children: &mut dyn FnMut(&mut dyn Operation<Option<String>>),
    ) {
        children(self)
    }
    fn custom(&mut self, state: &mut dyn std::any::Any, _: Option<&widget::Id>) {
        if let Some(k) = state.downcast_ref::<CurrentKey>() {
            self.0 = Some(k.0.clone())
        }
    }
    fn finish(&self) -> Outcome<Option<String>> {
        Outcome::Some(self.0.clone())
    }
}
pub fn current_focus() -> Task<Option<String>> {
    widget::operate(Current::default())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn arrow_navigation_keeps_the_title_of_an_oversized_result_visible() {
        let target = |top, height| scroll_target(200., 400., top, height);
        assert_eq!(target(210., 90.), None);
        assert_eq!(target(110., 20.), Some(104.));
        assert_eq!(target(500., 200.), Some(306.));
        assert_eq!(target(501., 630.), Some(495.));
        assert_eq!(target(0., 500.), Some(0.));
        assert_eq!(target(500., 397.), Some(494.));
    }
}
