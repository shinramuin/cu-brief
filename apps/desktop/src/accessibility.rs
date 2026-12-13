// Iced 0.13 does not publish an AT-SPI tree. Read semantic labels and bounds
// from the actual widget layout when a Linux accessibility client connects.
use crate::archive_ui::{Action as SearchAction, INPUT};
use crate::reader_ui::{Action as ReadAction, Field};
use crate::{keyboard, views, App, Message};
use accesskit::{
    Action, ActionHandler, ActionRequest, ActivationHandler, DeactivationHandler, Node, NodeId,
    Rect, Role, TreeId, TreeInfo, TreeUpdate,
};
use cu_brief_desktop::assessments::Action as PlanAction;
use cu_brief_desktop::calendar::Action as CalendarAction;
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
    pub disabled: bool,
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
            Action::SetValue
                if matches!(
                    action,
                    Message::Edit(crate::Edit::Hex(_, _))
                        | Message::Archive(SearchAction::Input(_))
                        | Message::Reader(ReadAction::Input(_, _))
                ) =>
            {
                match (action, r.data) {
                    (
                        Message::Reader(ReadAction::Input(field, _)),
                        Some(accesskit::ActionData::Value(v)),
                    ) => Task::done(Message::Reader(ReadAction::Input(*field, v.into_string()))),
                    (
                        Message::Archive(SearchAction::Input(_)),
                        Some(accesskit::ActionData::Value(v)),
                    ) => Task::done(Message::Archive(SearchAction::Input(v.into_string()))),
                    (
                        Message::Edit(crate::Edit::Hex(k, _)),
                        Some(accesskit::ActionData::Value(v)),
                    ) => Task::done(Message::Edit(crate::Edit::Hex(*k, v.into_string()))),
                    _ => Task::none(),
                }
            }
            Action::Click
                if !matches!(
                    action,
                    Message::Edit(crate::Edit::Hex(_, _))
                        | Message::Archive(SearchAction::Input(_))
                        | Message::Reader(ReadAction::Input(_, _))
                ) =>
            {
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
            .map(|k| Message::Edit(crate::Edit::Hex(k, String::new())))
            .or_else(|| {
                [Field::Find, Field::Page]
                    .into_iter()
                    .find(|f| id == Some(&widget::Id::new(f.id())))
                    .map(|f| Message::Reader(ReadAction::Input(f, String::new())))
            })
            .or_else(|| {
                (id == Some(&widget::Id::new(INPUT)))
                    .then(|| Message::Archive(SearchAction::Input(String::new())))
            });
        if let Some(action) = action {
            self.marks.push(Mark {
                text: String::new(),
                level: 0,
                bounds: self.input_bounds,
                focus: state.is_focused(),
                disabled: false,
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
    let mut agenda_days = None;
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
            Some(Message::Archive(SearchAction::Input(_))) => Role::SearchInput,
            Some(Message::Reader(ReadAction::Input(Field::Find, _))) => Role::SearchInput,
            Some(Message::Reader(ReadAction::Input(Field::Page, _))) => Role::TextInput,
            Some(Message::Navigate(_)) => Role::Tab,
            Some(Message::OpenSource(_) | Message::OpenMeeting(_)) => Role::Link,
            Some(_) => Role::Button,
            None if m.level > 0 => Role::Heading,
            None => Role::Label,
        };
        let mut node = Node::new(role);
        let mut label = m.text;
        if let Some(msg) = m.action {
            if m.disabled {
                node.set_disabled();
            } else {
                node.add_action(Action::Focus);
                if matches!(
                    msg,
                    Message::Edit(crate::Edit::Hex(_, _))
                        | Message::Archive(SearchAction::Input(_))
                        | Message::Reader(ReadAction::Input(_, _))
                ) {
                    node.add_action(Action::SetValue);
                } else {
                    node.add_action(Action::Click);
                }
            }
            match &msg {
                Message::Navigate(p) => {
                    label = views::page_name(*p, app.language()).into();
                    node.set_selected(*p == app.page);
                }
                Message::Archive(SearchAction::Input(_)) if app.search.query.chat_picker => {
                    label = app
                        .language()
                        .t("Название переписки", "Conversation name")
                        .into();
                    node.set_value(app.search.directory.filter.clone());
                }
                Message::Archive(SearchAction::ChatCategory(category)) => {
                    node.set_selected(*category == app.search.directory.category);
                }
                Message::Archive(SearchAction::ReviewHours(hours)) => {
                    node.set_selected(app.search.query.review.is_some_and(|q| q.hours == *hours));
                }
                Message::Archive(SearchAction::ReviewSource(source)) => {
                    node.set_selected(app.search.query.review.is_some_and(|q| q.source == *source));
                }
                Message::Archive(SearchAction::Input(_)) => {
                    label = app.language().t("Поиск по архиву", "Search archive").into();
                    node.set_value(app.search.query.text.clone());
                }
                Message::Archive(SearchAction::Source(key)) => {
                    node.set_selected(*key == app.search.query.source)
                }
                Message::Archive(SearchAction::Phrase) => {
                    node.set_selected(app.search.query.phrase)
                }
                Message::Archive(SearchAction::Numbers) => {
                    node.set_selected(app.search.query.whole_numbers)
                }
                Message::Archive(SearchAction::Filters) => {
                    node.set_expanded(app.search.filters_open)
                }
                Message::Archive(SearchAction::Formats) => {
                    node.set_expanded(app.search.formats_open)
                }
                Message::Archive(SearchAction::Format(kind)) => {
                    node.set_selected(*kind == app.search.query.file_type)
                }
                Message::Archive(SearchAction::NameOnly) => {
                    node.set_selected(app.search.query.name_only)
                }
                Message::Reader(ReadAction::Open(field)) => {
                    node.set_expanded(app.reader.as_ref().is_some_and(|r| r.field == Some(*field)));
                }
                Message::Reader(ReadAction::Input(field, _)) => {
                    if let Some(reader) = &app.reader {
                        let (name, value) = match field {
                            Field::Find => (
                                app.language().t("Поиск в тексте", "Find in text"),
                                &reader.draft,
                            ),
                            Field::Page => (
                                app.language().t("Номер страницы", "Page number"),
                                &reader.number,
                            ),
                        };
                        label = name.into();
                        node.set_value(value.clone());
                    }
                }
                Message::Reader(ReadAction::Switch(mode)) => {
                    node.set_selected(app.reader.as_ref().is_some_and(|r| r.mode == *mode))
                }
                Message::Archive(SearchAction::Files) => {
                    node.set_selected(app.search.query.files_only)
                }
                Message::Archive(SearchAction::Course(action)) => {
                    use cu_brief_desktop::catalog::Choice;
                    match action {
                        Choice::Assignments => node.set_selected(app.search.query.assignments_only),
                        Choice::Select(place) => {
                            node.set_selected(app.search.query.within == *place)
                        }
                        _ => {}
                    }
                }
                Message::Scores(crate::score_ui::Action::Filter(filter)) => {
                    node.set_selected(*filter == app.scores.filter)
                }
                Message::Scores(crate::score_ui::Action::ShowWork) => {
                    node.set_expanded(app.scores.work_open)
                }
                Message::Scores(crate::score_ui::Action::Group(id)) => {
                    node.set_expanded(app.scores.expanded.contains(id))
                }
                Message::Scores(crate::score_ui::Action::ShowSources) => {
                    node.set_expanded(app.scores.sources)
                }
                Message::Calendar(action) => match action {
                    CalendarAction::Toggle => node.set_expanded(app.calendar.open),
                    CalendarAction::Day(day) => {
                        node.set_selected(Some(*day) == app.calendar.selected);
                        label = app
                            .language()
                            .agenda_date(*day, app.data.calendar.count(*day));
                    }
                    CalendarAction::Month(month) => {
                        label = format!(
                            "{} · {}",
                            app.language().t("Перейти к месяцу", "Go to month"),
                            app.language().month(*month)
                        );
                    }
                    CalendarAction::Previous => {
                        label = app.language().t("Предыдущий день", "Previous day").into()
                    }
                    CalendarAction::Next => {
                        label = app.language().t("Следующий день", "Next day").into()
                    }
                    CalendarAction::Reset => {}
                },
                Message::Plan(action) => match action {
                    PlanAction::Scope(s) => node.set_selected(*s == app.plan.scope),
                    PlanAction::Day(day) => {
                        node.set_selected(Some(*day) == app.plan.selected);
                        let days = agenda_days.get_or_insert_with(|| app.plan.list(&app.data).days);
                        label = app
                            .language()
                            .agenda_date(*day, days.get(day).copied().unwrap_or_default());
                    }
                    PlanAction::Month(day) => {
                        label = format!(
                            "{} · {}",
                            app.language().t("Перейти к месяцу", "Go to month"),
                            app.language().month(*day)
                        );
                    }
                    PlanAction::TogglePicker => node.set_expanded(app.plan.picker),
                    PlanAction::ToggleAll => node.set_expanded(app.plan.more),
                    PlanAction::ToggleOverdue => node.set_expanded(app.plan.overdue),
                    PlanAction::ClearDate => {}
                },
                Message::Sync(None)
                    if app.page == crate::Page::Day
                        && app.saved.sync.history
                            != cu_brief_desktop::sync_progress::History::Saved =>
                {
                    label = app.language().t("Обновить архив", "Refresh archive").into();
                }
                Message::Sync(Some(key)) | Message::Connect(key) if *key != "account" => {
                    let l = app.language();
                    label = format!("{} · {}", l.source(key), label);
                }
                Message::ToggleSourceInfo(key, info) => {
                    label = format!("{} · {}", app.language().source(key), label);
                    node.set_expanded(app.open_source_info.contains(&(*key, *info)));
                }
                Message::Discussion(crate::discussion::Action::Toggle) => {
                    node.set_expanded(app.discussion.open)
                }
                Message::Discussion(crate::discussion::Action::Post(id)) => {
                    node.set_expanded(app.discussion.expanded == Some(*id))
                }
                Message::ToggleEarlierFiles => node.set_expanded(app.show_earlier_files),
                Message::ToggleLessonMaterials => node.set_expanded(app.show_lessons),
                Message::ToggleLessonNotes(id) => node.set_expanded(app.lesson_notes.contains(id)),
                Message::ToggleFileOptions(id) => node.set_expanded(app.file_options == Some(*id)),
                Message::ToggleRecordDetails => node.set_expanded(app.record_details),
                Message::ToggleMailText => node.set_expanded(app.show_mail_text),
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
                    node.set_expanded(app.menu_return.is_some());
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
                        Edit::SundayFirst(v) => Some(*v == p.dates.sunday_first),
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
            if !m.disabled {
                actions.insert(id, msg);
            }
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
                disabled: false,
            },
            None,
        );
    }
}
