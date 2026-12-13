use super::*;
use crate::archive_ui::Action;
use cu_brief_desktop::{
    catalog::{Choice, Node, Panel, Place},
    search::Query,
};
use iced::widget::column;

pub(super) fn choose(action: Choice) -> Message {
    Message::Archive(Action::Course(action))
}

fn name(place: Place, l: Language) -> &'static str {
    match place {
        Place::All => l.t("Курсы", "Courses"),
        Place::Course(_) => l.t("Темы", "Topics"),
        Place::Topic(_, _) => l.t("Занятия", "Lessons"),
        Place::Lesson(_, _, _) => l.t("Материалы", "Materials"),
    }
}

fn label(n: &Node, duplicate: bool) -> String {
    if n.title.is_empty() || duplicate {
        format!("{} · LMS #{}", n.title, n.place.number())
    } else {
        n.title.clone()
    }
}

impl Ui {
    pub(super) fn courses_button<'a>(self, l: Language) -> E<'a> {
        self.link(
            name(Place::All, l),
            BOOK,
            choose(Choice::Browse(Place::All)),
        )
    }

    pub(super) fn directory<'a>(self, app: &App, parent: Place, tight: bool) -> E<'a> {
        let l = app.language();
        let mut page = column![self.action(
            '\u{e04c}',
            l.t("К поиску", "Back to search"),
            choose(Choice::Close),
            true,
        )]
        .spacing(self.gap(12.))
        .width(Length::Fill);
        let Some(results) = &app.search.results else {
            return page
                .push(self.body(l.t("Загрузка…", "Loading…"), 15, self.muted))
                .into();
        };
        let Some(panel) = results.as_ref().ok().and_then(|r| r.panel.as_ref()) else {
            return page
                .push(self.warning(l.t(
                    "Не удалось прочитать список. Повтори поиск.",
                    "Could not load the list. Try the search again.",
                )))
                .into();
        };
        if let Some(at) = panel.trail.last() {
            page = page.push(self.body(label(at, false), 15, self.muted));
        }
        let count = panel.children.len();
        if count == 0 {
            let hint = if parent == Place::All {
                l.t(
                    "В архиве пока нет курсов. Обнови LMS в источниках.",
                    "No courses in this archive yet. Refresh LMS in Sources.",
                )
            } else {
                l.t(
                    "Здесь пока нет разделов. Записи по-прежнему доступны через поиск.",
                    "No sections here yet. You can still find records through search.",
                )
            };
            return page
                .push(self.body(hint, 16, self.muted))
                .push(self.link(page_name(Page::Sources, l), ARROW, Message::SourceDetails))
                .into();
        }
        page = page.push(self.heading(format!("{} · {count}", name(parent, l)), 22, self.text, 2));
        if !app.search.query.text.trim().is_empty() {
            page = page.push(self.body(
                l.t(
                    "Поиск по тексту продолжится в выбранном разделе.",
                    "Your text search will continue in the selected section.",
                ),
                14,
                self.muted,
            ));
        }
        let mut names = std::collections::HashMap::new();
        for n in &panel.children {
            *names.entry(n.title.as_str()).or_insert(0_u32) += 1;
        }
        let mut list = Column::new().width(Length::Fill);
        let mut no_outline = false;
        for n in &panel.children {
            if n.id.is_none() && !no_outline {
                no_outline = true;
                list = list.push(
                    container(self.heading(
                        l.t("Курсы без оглавления", "Courses without an outline"),
                        17,
                        self.muted,
                        3,
                    ))
                    .padding(self.pad([14, 6])),
                );
            }
            let title = self.bold(
                label(n, names[n.title.as_str()] > 1),
                16,
                if app.search.query.within == n.place {
                    self.accent
                } else {
                    self.text
                },
            );
            let counts = format!(
                "{} {}   ·   {} {}",
                l.t("Задания", "Assignments"),
                n.assignments,
                l.t("Файлы", "Files"),
                n.files
            );
            let detail = self.body(counts, 14, self.muted);
            let mut line = Row::new().spacing(self.gap(14.)).align_y(Alignment::Center);
            if tight {
                line = line.push(
                    column![title, detail]
                        .spacing(self.gap(5.))
                        .width(Length::Fill),
                );
            } else {
                line = line
                    .push(self.glyph(BOOK, 17, self.muted))
                    .push(title.width(Length::Fill))
                    .push(detail);
            }
            if !self.short_labels {
                line = line.push(self.glyph(ARROW, 16, self.muted));
            }
            list = list.push(self.line()).push(self.press(
                line,
                choose(Choice::Select(n.place)),
                true,
                self.bg,
                self.bg,
                [15, if tight { 4 } else { 12 }],
                Length::Fill,
            ));
        }
        page.push(list.push(self.line())).into()
    }

    pub(super) fn course_scope<'a>(self, query: &Query, panel: &Panel, l: Language) -> E<'a> {
        if panel.missing {
            return column![
                self.warning(l.t(
                    "Раздела больше нет в архиве.",
                    "This section is no longer in the archive."
                )),
                self.courses_button(l),
            ]
            .into();
        }
        let mut scope = Column::new().spacing(self.gap(8.)).width(Length::Fill);
        let mut parents = Row::new().spacing(self.gap(4.)).align_y(Alignment::Center);
        for at in panel.trail.iter().filter(|n| n.place != query.within) {
            parents =
                parents.push(self.link(label(at, false), ARROW, choose(Choice::Select(at.place))));
        }
        if panel.trail.len() > 1 {
            scope = scope.push(parents.wrap());
        }
        if let Some(at) = panel.trail.last() {
            scope = scope.push(self.heading(label(at, false), 20, self.text, 2));
        }
        let mut options = Row::new().spacing(self.gap(7.)).align_y(Alignment::Center);
        if !panel.children.is_empty() {
            let title = format!("{} · {}", name(query.within, l), panel.children.len());
            options =
                options.push(self.action(BOOK, &title, choose(Choice::Browse(query.within)), true));
        }
        options = options
            .push(self.choice(
                if query.assignments_only {
                    l.t("✓ Задания", "✓ Assignments")
                } else {
                    l.t("Задания", "Assignments")
                },
                query.assignments_only,
                choose(Choice::Assignments),
            ))
            .push(self.link(
                l.t("Снять фильтр курса", "Clear course filter"),
                REFRESH,
                choose(Choice::Select(Place::All)),
            ));
        scope.push(options.wrap()).into()
    }
}
