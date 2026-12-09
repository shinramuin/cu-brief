// Iced 0.13 does not publish an AT-SPI tree. Read semantic labels and bounds
// from the actual widget layout when a Linux accessibility client connects.
use crate::{keyboard, views, App, Message};
use accesskit::{
    Action, ActionHandler, ActionRequest, ActivationHandler, DeactivationHandler, Node, NodeId,
    Rect, Role, TreeId, TreeInfo, TreeUpdate,
};
use iced::{
    advanced::widget::{self, operation::Outcome, Operation},
    futures::channel::mpsc,
    Rectangle, Task,
};
use std::{
    any::Any,
    collections::{hash_map::DefaultHasher, HashMap},
    hash::{Hash, Hasher},
};
const ROOT: NodeId = NodeId(0);
#[derive(Debug, Clone)]
pub enum Event {
    Listening(bool),
    Request(ActionRequest),
    Snapshot(Vec<Mark>),
    WindowFocused(bool),
    Geometry(Option<iced::Point>, Option<iced::Size>),
}
#[derive(Clone, Debug)]
pub struct Mark {
    pub text: String,
    pub level: usize,
    pub action: Option<Message>,
    pub bounds: Rectangle,
    pub focus: bool,
}
#[derive(Clone)]
struct Dispatch(mpsc::UnboundedSender<Message>);
impl ActivationHandler for Dispatch {
    fn request_initial_tree(&mut self) -> Option<TreeUpdate> {
        let _ = self
            .0
            .unbounded_send(Message::Access(Event::Listening(true)));
        None
    }
}
impl DeactivationHandler for Dispatch {
    fn deactivate_accessibility(&mut self) {
        let _ = self
            .0
            .unbounded_send(Message::Access(Event::Listening(false)));
    }
}
impl ActionHandler for Dispatch {
    fn do_action(&mut self, r: ActionRequest) {
        let _ = self.0.unbounded_send(Message::Access(Event::Request(r)));
    }
}
pub struct Access {
    pub active: bool,
    pub adapter: accesskit_unix::Adapter,
    actions: HashMap<NodeId, Message>,
    bounds: Rect,
}
impl Access {
    pub fn new() -> (Self, Task<Message>) {
        let (tx, rx) = mpsc::unbounded();
        let h = Dispatch(tx);
        (
            Self {
                active: false,
                bounds: Rect::ZERO,
                adapter: accesskit_unix::Adapter::new(h.clone(), h.clone(), h),
                actions: HashMap::new(),
            },
            Task::stream(rx),
        )
    }
    pub fn geometry(&mut self, position: Option<iced::Point>, size: Option<iced::Size>) {
        let x = position.map_or(self.bounds.x0, |p| p.x as f64);
        let y = position.map_or(self.bounds.y0, |p| p.y as f64);
        let w = size.map_or(self.bounds.width(), |s| s.width as f64);
        let h = size.map_or(self.bounds.height(), |s| s.height as f64);
        self.bounds = Rect::new(x, y, x + w, y + h);
        self.adapter
            .set_root_window_bounds(self.bounds, self.bounds);
    }
    pub fn request(&self, r: ActionRequest) -> Task<Message> {
        let Some(action) = self.actions.get(&r.target_node) else {
            return Task::none();
        };
        match r.action {
            Action::SetValue if matches!(action, Message::Edit(crate::Edit::Hex(_, _))) => {
                match (action, r.data) {
                    (
                        Message::Edit(crate::Edit::Hex(k, _)),
                        Some(accesskit::ActionData::Value(v)),
                    ) => Task::done(Message::Edit(crate::Edit::Hex(*k, v.into_string()))),
                    _ => Task::none(),
                }
            }
            Action::Click if !matches!(action, Message::Edit(crate::Edit::Hex(_, _))) => {
                Task::done(action.clone())
            }
            Action::Focus => keyboard::focus(action.focus_key()).chain(keyboard::reveal()),
            _ => Task::none(),
        }
    }
}
#[derive(Default)]
struct Collect {
    marks: Vec<Mark>,
    offset: f32,
    control: Option<usize>,
    input_bounds: Rectangle,
}
pub const CONTENT: &str = "accessible-control-content";
impl Operation<Vec<Mark>> for Collect {
    fn container(
        &mut self,
        id: Option<&widget::Id>,
        bounds: Rectangle,
        children: &mut dyn FnMut(&mut dyn Operation<Vec<Mark>>),
    ) {
        if id == Some(&widget::Id::new("editable-field-bounds")) {
            self.input_bounds = bounds;
            self.input_bounds.y -= self.offset;
        }
        let previous = self.control;
        if id == Some(&widget::Id::new(CONTENT)) {
            self.control = self.marks.len().checked_sub(1);
        }
        children(self);
        self.control = previous;
    }
    fn scrollable(
        &mut self,
        _: &mut dyn widget::operation::Scrollable,
        _: Option<&widget::Id>,
        _: Rectangle,
        _: Rectangle,
        translation: iced::Vector,
    ) {
        self.offset = translation.y;
    }
    fn custom(&mut self, state: &mut dyn Any, _: Option<&widget::Id>) {
        let Some(mark) = state.downcast_ref::<Mark>() else {
            return;
        };
        if let Some(i) = self.control {
            if !mark.text.is_empty() {
                let name = &mut self.marks[i].text;
                if !name.is_empty() {
                    name.push_str(", ")
                }
                name.push_str(&mark.text);
            }
        } else if !mark.text.is_empty() || mark.action.is_some() {
            let mut m = mark.clone();
            m.bounds.y -= self.offset;
            self.marks.push(m);
        }
    }
    fn focusable(&mut self, state: &mut dyn widget::operation::Focusable, id: Option<&widget::Id>) {
        let action = cu_brief_desktop::preferences::Ink::ALL
            .into_iter()
            .find(|k| id == Some(&widget::Id::new(format!("color-{k:?}"))))
            .map(|k| Message::Edit(crate::Edit::Hex(k, String::new())));
        if let Some(action) = action {
            self.marks.push(Mark {
                text: String::new(),
                level: 0,
                bounds: self.input_bounds,
                focus: state.is_focused(),
                action: Some(action),
            });
        }
    }
    fn finish(&self) -> Outcome<Vec<Mark>> {
        Outcome::Some(self.marks.clone())
    }
}
pub fn snapshot() -> Task<Message> {
    widget::operate(Collect::default()).map(|m| Message::Access(Event::Snapshot(m)))
}
pub fn publish(app: &mut App, marks: Vec<Mark>) {
    let mut root = Node::new(Role::Window);
    let mut focus = ROOT;
    let mut nodes = Vec::new();
    root.set_label(format!(
        "CU Brief · {}",
        views::page_name(app.page, app.language())
    ));
    root.set_bounds(Rect::new(
        0.,
        0.,
        app.access.bounds.width(),
        app.access.bounds.height(),
    ));
    root.set_language(app.language().t("ru", "en"));
    let mut counts = HashMap::<String, usize>::new();
    let mut actions = HashMap::new();
    for m in marks {
        let identity = m
            .action
            .as_ref()
            .map(Message::focus_key)
            .unwrap_or_else(|| m.text.clone());
        let seq = counts.entry(identity.clone()).or_default();
        let mut hash = DefaultHasher::new();
        identity.hash(&mut hash);
        seq.hash(&mut hash);
        *seq += 1;
        let id = NodeId(hash.finish().max(1));
        let role = match m.action.as_ref() {
            Some(Message::Edit(crate::Edit::Hex(_, _))) => Role::TextInput,
            Some(Message::Navigate(_)) => Role::Tab,
            Some(Message::OpenSource(_) | Message::OpenMeeting(_)) => Role::Link,
            Some(_) => Role::Button,
            None if m.level > 0 => Role::Heading,
            None => Role::Label,
        };
        let mut node = Node::new(role);
        let mut label = m.text;
        if let Some(msg) = m.action {
            node.add_action(Action::Focus);
            if matches!(msg, Message::Edit(crate::Edit::Hex(_, _))) {
                node.add_action(Action::SetValue);
            } else {
                node.add_action(Action::Click);
            }
            match &msg {
                Message::Navigate(p) => {
                    label = views::page_name(*p, app.language()).into();
                    node.set_selected(*p == app.page);
                }
                Message::ToggleLessonMaterials => node.set_expanded(app.show_lessons),
                Message::ToggleLessonNotes(id) => node.set_expanded(app.lesson_notes.contains(id)),
                Message::ToggleFileOptions(id) => node.set_expanded(app.file_options == Some(*id)),
                Message::ToggleRecordDetails => node.set_expanded(app.record_details),
                Message::MoreDeadlines => node.set_expanded(app.more),
                Message::TogglePast => node.set_expanded(app.show_past),
                Message::ToggleOverdue => node.set_expanded(app.overdue),
                Message::ToggleHistoryMenu => node.set_expanded(app.menu == Some(true)),
                Message::ToggleContentMenu => node.set_expanded(app.menu == Some(false)),
                Message::Edit(crate::Edit::Hex(k, _)) => {
                    label = format!("{} · HEX", k.name(app.language()));
                    let a = &app.editor.draft.appearance;
                    node.set_value(
                        a.colors(a.is_dark(app.system_style.dark))
                            .get(*k)
                            .map(str::to_owned)
                            .unwrap_or_else(|| crate::design::hex(app.ui().ink(*k))),
                    );
                }
                Message::Edit(crate::Edit::Preview) => node.set_expanded(app.editor.preview),
                Message::Edit(crate::Edit::SectionMenu) => {
                    node.set_expanded(app.editor.section_menu)
                }
                Message::Edit(crate::Edit::Recover) => {
                    label = app
                        .language()
                        .t(
                            "Восстановить оформление по умолчанию · F9",
                            "Restore default appearance · F9",
                        )
                        .into()
                }
                Message::Edit(crate::Edit::Advanced) => node.set_expanded(app.editor.advanced),
                Message::Edit(crate::Edit::Picker) => node.set_expanded(app.editor.picker),
                Message::Edit(crate::Edit::Menu) => {
                    node.set_expanded(app.nav_open);
                }
                Message::Edit(crate::Edit::Section(s)) => {
                    node.set_selected(*s == app.editor.section)
                }
                Message::Edit(e) => {
                    use crate::personalize::{Edit, Metric};
                    let p = &app.editor.draft;
                    let selected = match e {
                        Edit::Mode(v) => Some(*v == p.appearance.mode),
                        Edit::Palette(v) => Some(*v == p.appearance.palette),
                        Edit::Font(v) => Some(*v == p.device.font),
                        Edit::Density(v) => Some(*v == p.device.density),
                        Edit::Motion(v) => Some(*v == p.device.motion),
                        Edit::Metric(m, n) => Some(m.get(p.device) == *n),
                        Edit::Start(v) => Some(*v == p.dashboard.start),
                        Edit::Horizon(v) => Some(*v == p.dashboard.horizon),
                        Edit::Zone(v) => Some(*v == p.dates.zone),
                        Edit::Clock(v) => Some(*v == p.dates.twelve),
                        Edit::Interval(v) => Some(*v == p.reread_secs),
                        Edit::Contrast => Some(p.appearance.high_contrast),
                        Edit::Order => Some(p.dashboard.calendar_first),
                        Edit::Deadlines => Some(p.dashboard.deadlines),
                        Edit::Calendar => Some(p.dashboard.calendar),
                        Edit::Past => Some(p.dashboard.past),
                        Edit::Concise => Some(p.dashboard.concise),
                        Edit::Metadata => Some(p.dashboard.metadata),
                        Edit::Course(id) => {
                            Some(!p.dashboard.courses.get(id).is_some_and(|c| c.hidden))
                        }
                        Edit::CourseColor(id, Some(value)) => Some(
                            p.dashboard.courses.get(id).and_then(|c| c.color.as_ref())
                                == Some(value),
                        ),
                        Edit::IncludeDevice => Some(app.editor.device_transfer),
                        Edit::Step(m, n) => {
                            let l = app.language();
                            let metric = match m {
                                Metric::Scale => l.t("Масштаб интерфейса", "Interface scale"),
                                Metric::Text => l.t("Размер текста", "Text size"),
                                Metric::Leading => l.t("Межстрочный интервал", "Line spacing"),
                            };
                            label = format!("{metric} {n:+}%");
                            None
                        }
                        _ => None,
                    };
                    if let Some(selected) = selected {
                        node.set_selected(selected);
                    }
                }
                Message::Language(l) => node.set_selected(*l == app.language()),
                _ => {}
            }
            actions.insert(id, msg);
        }
        if m.level > 0 {
            node.set_level(m.level);
        }
        if m.focus {
            focus = id;
        }
        if role == Role::Label {
            node.set_value(label.clone());
        }
        node.set_label(label);
        let b = m.bounds;
        let scale = f64::from(app.active_preferences().device.scale) / 100.;
        node.set_bounds(Rect::new(
            b.x as f64 * scale,
            b.y as f64 * scale,
            (b.x + b.width) as f64 * scale,
            (b.y + b.height) as f64 * scale,
        ));
        root.push_child(id);
        nodes.push((id, node));
    }
    nodes.push((ROOT, root));
    app.access.actions = actions;
    app.access.adapter.update_if_active(|| TreeUpdate {
        tree: Some(TreeInfo::new(ROOT)),
        tree_id: TreeId::ROOT,
        nodes,
        focus,
    });
}

use iced::{
    advanced::{layout, mouse, renderer, widget::Tree, Layout, Widget},
    Element, Length, Renderer, Size, Theme,
};
// The marker wraps only static Text; actionable children use the real Button.
struct Label<'a> {
    child: Element<'a, Message>,
    value: String,
    level: usize,
}
pub fn label<'a>(child: Element<'a, Message>, value: String, level: usize) -> Element<'a, Message> {
    Element::new(Label {
        child,
        value,
        level,
    })
}
impl Widget<Message, Theme, Renderer> for Label<'_> {
    fn size(&self) -> Size<Length> {
        self.child.as_widget().size()
    }
    fn children(&self) -> Vec<Tree> {
        vec![Tree::new(&self.child)]
    }
    fn diff(&self, t: &mut Tree) {
        t.diff_children(std::slice::from_ref(&self.child))
    }
    fn layout(&self, t: &mut Tree, r: &Renderer, l: &layout::Limits) -> layout::Node {
        self.child.as_widget().layout(&mut t.children[0], r, l)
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
            .draw(&t.children[0], r, th, st, l, c, v)
    }
    fn operate(&self, _: &mut Tree, l: Layout<'_>, _: &Renderer, op: &mut dyn Operation) {
        op.custom(
            &mut Mark {
                text: self.value.clone(),
                level: self.level,
                bounds: l.bounds(),
                action: None,
                focus: false,
            },
            None,
        );
    }
}
