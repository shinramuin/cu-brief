//! Optional second view of the archive. No network request or task mutation.
use super::*;
use cu_brief_desktop::search::{
    review::{Review, Summary, HOURS, SOURCES},
    Results,
};
use iced::widget::column;

impl Ui {
    pub(in crate::views) fn archive_header<'a>(
        self,
        l: Language,
        width: f32,
        at: Moment,
        active: bool,
    ) -> E<'a> {
        let name = l.t("Просьбы и сроки", "Requests & deadlines");
        let text = if active {
            name
        } else {
            page_name(Page::Archive, l)
        };
        let compact = width < self.size(480);
        let mut title = Column::new().spacing(self.gap(3.));
        if !self.tight {
            let date = if compact {
                l.compact_date(at.date_naive())
            } else {
                l.weekday(at.date_naive())
            };
            title = title.push(self.body(
                format!("{date} · {}", self.dates.zone.caption(l)),
                14,
                self.muted,
            ));
        }
        let size = if compact {
            self.title_size.min(if active { 22 } else { 27 })
        } else {
            self.title_size
        };
        let title = title.push(self.heading(text, size, self.text, 1));
        let button = if active {
            self.action(
                '\u{e04c}',
                if compact {
                    l.t("К поиску", "Search")
                } else {
                    l.t("К поиску", "Back to search")
                },
                Message::Archive(Action::CloseReview),
                true,
            )
        } else {
            self.action(FLAG, name, Message::Archive(Action::Review), true)
        };
        if width < self.size(345) {
            column![title, button].spacing(self.gap(8.)).into()
        } else {
            row![title.width(Length::Fill), button]
                .spacing(self.gap(12.))
                .align_y(Alignment::Center)
                .into()
        }
    }

    fn review_filters<'a>(
        self,
        l: Language,
        q: Review,
        summary: Option<&Summary>,
        telegram: bool,
        compact: bool,
    ) -> E<'a> {
        let mut period = Row::new().spacing(self.gap(6.)).align_y(Alignment::Center);
        for (hours, label) in HOURS.into_iter().zip([
            l.t("24 ч", "24 h"),
            l.t("3 дня", "3 days"),
            l.t("7 дней", "7 days"),
            l.t("14 дней", "14 days"),
        ]) {
            period = period.push(self.choice(
                label,
                q.hours == hours,
                Message::Archive(Action::ReviewHours(hours)),
            ));
        }
        let mut sources = Row::new().spacing(self.gap(6.)).align_y(Alignment::Center);
        for key in std::iter::once("all").chain(SOURCES) {
            if key == "telegram"
                && !telegram
                && key != q.source
                && !summary.is_some_and(|s| s.visible(key))
            {
                continue;
            }
            let name = if key == "all" {
                l.t("Все", "All")
            } else if key == "mail" && compact {
                l.t("Почта", "Mail")
            } else {
                l.source(key)
            };
            let count = summary.map_or_else(String::new, |s| format!(" · {}", s.count(key)));
            sources = sources.push(self.choice(
                &format!("{name}{count}"),
                q.source == key,
                Message::Archive(Action::ReviewSource(key)),
            ));
        }
        row![period.wrap(), sources.wrap()]
            .spacing(self.gap(if compact { 8. } else { 20. }))
            .align_y(Alignment::Center)
            .wrap()
            .into()
    }

    fn review_coverage<'a>(self, l: Language, q: Review, summary: &Summary) -> Option<E<'a>> {
        let (stale, unavailable) = summary.issues(q.source);
        let mut messages = Vec::new();
        for (keys, label) in [
            (stale, l.t("Данные могли устареть", "May be outdated")),
            (
                unavailable,
                l.t("Нет успешных обновлений", "No successful refresh"),
            ),
        ] {
            if !keys.is_empty() {
                let names = keys
                    .iter()
                    .map(|k| l.source(k))
                    .collect::<Vec<_>>()
                    .join(", ");
                messages.push(format!("{label} · {names}"));
            }
        }
        if messages.is_empty() {
            return None;
        }
        Some(
            row![
                self.glyph(WARN, 16, self.warning),
                self.body(messages.join("   /   "), 13, self.muted),
                self.link(page_name(Page::Sources, l), ARROW, Message::SourceDetails)
            ]
            .spacing(self.gap(8.))
            .align_y(Alignment::Center)
            .wrap()
            .into(),
        )
    }

    pub(in crate::views) fn message_review<'a>(
        self,
        l: Language,
        width: f32,
        q: Review,
        result: Option<&'a Result<Results, SearchError>>,
        telegram: bool,
    ) -> E<'a> {
        let summary = result
            .and_then(|r| r.as_ref().ok())
            .and_then(|p| p.review.as_deref());
        let mut body = column![
            self.review_filters(l, q, summary, telegram, width < self.size(720)),
            self.body(l.t(
                "Поиск по словам в заголовке и начале сообщения. Проверь, кому адресована просьба.",
                "Matches words in the subject and start of a message. Check who the request is for."
            ),14,self.muted)
        ]
        .spacing(self.gap(12.))
        .width(Length::Fill);
        let Some(result) = result else {
            return body
                .push(self.body(
                    l.t("Проверяем сообщения в архиве…", "Checking saved messages…"),
                    15,
                    self.muted,
                ))
                .into();
        };
        let (Ok(page), Some(summary)) = (result, summary) else {
            return body
                .push(self.warning(l.t(
                    "Не удалось прочитать сообщения в архиве.",
                    "Couldn’t read saved messages.",
                )))
                .push(self.action(
                    REFRESH,
                    l.t("Повторить", "Try again"),
                    Message::Archive(Action::Retry),
                    true,
                ))
                .into();
        };
        body = body.push_maybe(self.review_coverage(l, q, summary));
        if page.hits.is_empty() {
            if q.offset > 0 {
                return body
                    .push(self.body(
                        l.t(
                            "На этой странице больше нет сообщений.",
                            "There are no more messages on this page.",
                        ),
                        15,
                        self.muted,
                    ))
                    .push(self.link(
                        l.t("На первую страницу", "First page"),
                        ARROW,
                        Message::Archive(Action::ReviewPage(0)),
                    ))
                    .into();
            }
            return body.push(self.line())
                .push(self.heading(l.t("Нет совпадений в архиве","No matches in the archive"),19,self.text,2))
                .push(self.body(l.t(
                    "Попробуй другой период или источник. Сообщения без знакомых формулировок можно найти через обычный поиск.",
                    "Try a different period or source. Regular search also finds messages without these phrases."
                ),15,self.muted)).into();
        }
        let range = if page.hits.len() == 1 {
            (q.offset + 1).to_string()
        } else {
            format!("{}–{}", q.offset + 1, q.offset + page.hits.len())
        };
        body = body.push(
            row![
                self.heading(l.t("Сообщения", "Messages"), 19, self.text, 2),
                self.body(
                    format!("{range} {} {}", l.t("из", "of"), summary.total),
                    14,
                    self.muted
                )
            ]
            .spacing(self.gap(10.))
            .align_y(Alignment::Center)
            .wrap(),
        );
        let mut list = Column::new().width(Length::Fill);
        for hit in &page.hits {
            list = list
                .push(self.line())
                .push(self.hit_row(hit, l, width < self.size(720), None));
        }
        body = body.push(list.push(self.line()));
        if q.offset > 0 || page.more {
            body = body.push(self.archive_pages(l, q.offset, page.more, Action::ReviewPage));
        }
        body.into()
    }
}
