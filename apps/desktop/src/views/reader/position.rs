//! Locate a reader match only on explicit jumps. The body stays a regular
//! accessible rich-text widget while scrolling, resizing or changing focus.
use crate::{design::Ui, reader_ui::Action, Message};
use iced::{
    advanced::{
        text::{self, Paragraph},
        widget::{self, operation::Outcome, Operation},
    },
    alignment, Font, Rectangle, Renderer, Size, Task,
};
use std::ops::Range;

pub(super) const BODY: &str = "reader-body";

struct Reveal {
    ui: Ui,
    spans: Vec<text::Span<'static, (), Font>>,
    index: usize,
    viewport: Option<(Rectangle, f32)>,
    target: Option<f32>,
}

impl Reveal {
    fn new(ui: Ui, value: &str, mark: Range<usize>) -> Self {
        let index = usize::from(mark.start > 0);
        let (spans, _) = ui.marked_spans(value, &[mark]);
        Self {
            ui,
            spans,
            index,
            viewport: None,
            target: None,
        }
    }

    fn first_line(&self, width: f32) -> Option<Rectangle> {
        // Iced's rich text keeps its paragraph private. Shape just this page
        // once with the same spans and actual logical viewport width.
        let paragraph = <Renderer as text::Renderer>::Paragraph::with_spans(text::Text {
            content: &self.spans,
            bounds: Size::new(width, f32::INFINITY),
            size: self.ui.size(16).into(),
            line_height: text::LineHeight::Relative(self.ui.device.leading as f32 / 100.),
            font: self.ui.font(),
            horizontal_alignment: alignment::Horizontal::Left,
            vertical_alignment: alignment::Vertical::Top,
            shaping: text::Shaping::Advanced,
            wrapping: text::Wrapping::WordOrGlyph,
        });
        paragraph.span_bounds(self.index).into_iter().next()
    }
}

fn match_offset(offset: f32, height: f32, top: f32, line: f32) -> Option<f32> {
    if top >= offset && top + line <= offset + height {
        return None;
    }
    Some((top - ((height - line) / 3.).max(0.)).max(0.))
}

impl Operation<Option<f32>> for Reveal {
    fn scrollable(
        &mut self,
        _: &mut dyn widget::operation::Scrollable,
        _: Option<&widget::Id>,
        bounds: Rectangle,
        _: Rectangle,
        translation: iced::Vector,
    ) {
        self.viewport = Some((bounds, translation.y));
    }

    fn container(
        &mut self,
        id: Option<&widget::Id>,
        bounds: Rectangle,
        children: &mut dyn FnMut(&mut dyn Operation<Option<f32>>),
    ) {
        if id == Some(&widget::Id::new(BODY)) {
            if let (Some((view, offset)), Some(line)) =
                (self.viewport, self.first_line(bounds.width))
            {
                self.target =
                    match_offset(offset, view.height, bounds.y - view.y + line.y, line.height);
            }
        } else {
            children(self);
        }
    }

    fn finish(&self) -> Outcome<Option<f32>> {
        Outcome::Some(self.target)
    }
}

impl Ui {
    pub(crate) fn reveal_passage(
        self,
        value: &str,
        mark: Range<usize>,
        revision: u64,
    ) -> Task<Message> {
        widget::operate(Reveal::new(self, value, mark))
            .map(move |top| Message::Reader(Action::Positioned(revision, top)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use cu_brief_desktop::preferences::Preferences;

    #[test]
    fn wrapped_match_moves_into_view_after_a_long_multilingual_passage() {
        let _renderer = iced::Renderer::Secondary(iced_tiny_skia::Renderer::new(
            iced::Font::DEFAULT,
            iced::Pixels(16.),
        ));
        let mut prefs = Preferences::default();
        let prefix = "A line of text, раздел учебника. ".repeat(65);
        let text = format!("{prefix}Submission requirements");
        let mark = prefix.len()..prefix.len() + "Submission".len();
        let mut previous = 0.;
        for (width, size) in [(720., 100), (312., 100), (312., 150)] {
            prefs.device.text = size;
            let ui = Ui::new(&prefs, true);
            let target = Reveal::new(ui, &text, mark.clone());
            let line = target.first_line(width).unwrap();
            assert!(line.y > previous);
            previous = line.y;
            let y = match_offset(0., 410., 196. + line.y, line.height).unwrap();
            assert!((196. + line.y - y) > 40.);
            assert!((196. + line.y + line.height - y) < 400.);
        }
    }

    #[test]
    fn an_already_visible_match_stays_still_and_an_earlier_match_can_scroll_up() {
        assert_eq!(match_offset(15., 500., 200., 20.), None);
        assert_eq!(match_offset(450., 500., 60., 20.), Some(0.));
        assert_eq!(match_offset(0., 500., 0., 20.), None);
    }
}
