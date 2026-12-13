use super::*;
use crate::entry::Notice;
use cu_brief_desktop::schedule::display_interval;
use iced::widget::column;

impl Ui {
    pub(super) fn mail_notice<'a>(self, notice: &Notice, l: Language) -> E<'a> {
        let cancelled = notice.method == "CANCEL";
        let label = match notice.method.as_str() {
            "CANCEL" => l.t("Уведомление об отмене", "Cancellation notice"),
            "REQUEST" => l.t("Приглашение", "Invitation"),
            "REPLY" => l.t("Ответ на приглашение", "Invitation response"),
            _ => l.t("Событие из письма", "Event from email"),
        };
        let accent = if cancelled { self.warning } else { self.accent };
        let mut content = column![row![
            self.glyph(CAL, 17, accent),
            self.heading(label, 18, self.text, 2),
        ]
        .spacing(self.gap(8.))
        .align_y(Alignment::Center)]
        .spacing(self.gap(8.))
        .width(Length::Fill);
        for (index, event) in notice.events.iter().enumerate() {
            if index != 0 {
                content = content.push(self.line());
            }
            if !event.summary.is_empty() {
                content = content.push(self.bold(&event.summary, 16, self.text));
            }
            if event.cancelled && !cancelled {
                content = content.push(self.bold(l.t("Отменено", "Cancelled"), 14, self.warning));
            }
            let properties = format!("DTSTART: {}\nDTEND: {}", event.start, event.end);
            let when = display_interval(&event.start, &properties, self.dates.zone)
                .map(|(at, end, all_day)| self.dates.entry_interval(at, end, all_day, l))
                .unwrap_or_else(|| event.start.clone());
            let color = if event.cancelled {
                self.warning
            } else {
                self.accent
            };
            content = content.push(self.bold(when, 15, color));
            if event.instance || event.recurring {
                let repeat = if event.instance {
                    l.t("Отдельная встреча из серии", "One meeting in a series")
                } else {
                    l.t("Начало серии встреч", "Recurring series start")
                };
                content = content.push(self.body(repeat, 14, self.muted));
            }
            if !event.location.is_empty() {
                content = content.push(self.body(&event.location, 14, self.text));
            }
        }
        if notice.total > notice.events.len() {
            let count = notice.events.len();
            let total = notice.total;
            content = content.push(self.body(
                match l {
                    Language::Ru => {
                        format!("Показано {count} из {total}. Все события есть в исходном тексте.")
                    }
                    Language::En => format!(
                        "Showing {count} of {total}. The original text includes all events."
                    ),
                },
                14,
                self.muted,
            ));
        }
        self.panel(content.push(self.body(
            l.t(
                "Данные из письма. Проверь актуальное время в календаре.",
                "Details from the email. Check your calendar for the latest schedule.",
            ),
            13,
            self.muted,
        )))
    }
}
