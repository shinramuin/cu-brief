//! Sources page and the import options shared with first-run setup.
mod connections;
mod progress;
use super::*;
use iced::widget::column;
pub(super) use progress::{live_label, stoppable, stopping, Refresh};

pub(super) fn history(h: History, l: Language) -> &'static str {
    match h {
        History::New => l.t("Только новые", "New entries only"),
        History::Full => l.t("Вся история", "Full history"),
        History::Saved => l.t("Отложенные файлы", "Deferred files"),
    }
}

pub(super) fn content(c: Content, l: Language) -> &'static str {
    match c {
        Content::Text => l.t("Текст и документы", "Text and documents"),
        Content::Ocr => l.t("Текст и OCR", "Text and OCR"),
        Content::All => l.t("Всё, включая речь", "Everything, including speech"),
    }
}

impl Ui {
    fn selector(self, app: &App, is_history: bool) -> E<'_> {
        let l = app.language();
        let open = app.menu == Some(is_history);
        let selected = if is_history {
            history(app.saved.sync.history, l)
        } else {
            content(app.saved.sync.content, l)
        };
        let title = if self.short_labels {
            if is_history {
                l.t("Охват", "Range")
            } else {
                l.t("Данные", "Content")
            }
        } else if is_history {
            l.t("Что обработать", "Import range")
        } else {
            l.t("Содержимое", "Content")
        };
        let msg = if is_history {
            Message::ToggleHistoryMenu
        } else {
            Message::ToggleContentMenu
        };
        let mut c = column![
            self.body(title, 13, self.muted),
            self.press(
                row![
                    self.body(selected, if self.short_labels { 13 } else { 15 }, self.text)
                        .width(Length::Fill),
                    self.glyph(
                        if open { '\u{e074}' } else { '\u{e071}' },
                        if self.short_labels { 12 } else { 15 },
                        self.accent
                    )
                ]
                .spacing(self.gap(if self.short_labels { 3. } else { 6.0 }))
                .align_y(Alignment::Center),
                msg,
                !app.syncing(),
                self.bg,
                self.border,
                if self.short_labels { [6, 4] } else { [8, 10] },
                Length::Fill
            )
        ]
        .spacing(self.gap(4.0));
        if open {
            let opts: Vec<(&str, Message)> = if is_history {
                [History::New, History::Full, History::Saved]
                    .into_iter()
                    .map(|h| (history(h, l), Message::SetHistory(h)))
                    .collect()
            } else {
                [Content::Text, Content::Ocr, Content::All]
                    .into_iter()
                    .map(|p| (content(p, l), Message::SetContent(p)))
                    .collect()
            };
            for (name, msg) in opts {
                c = c.push(self.press(
                    self.body(
                        name,
                        14,
                        if name == selected {
                            self.accent
                        } else {
                            self.text
                        },
                    ),
                    msg,
                    true,
                    self.raised,
                    self.border,
                    if self.short_labels { [6, 4] } else { [7, 9] },
                    Length::Fill,
                ));
            }
        }
        c.width(Length::Fill).into()
    }

    fn agent_drafts(self, app: &App) -> E<'_> {
        let l = app.language();
        let mut panel = column![
            self.bold(l.t("Черновики агента", "Agent drafts"), 18, self.text),
            self.action(
                REFRESH,
                if app.drafts.is_some() {
                    l.t("Обновить список", "Refresh drafts")
                } else {
                    l.t("Показать черновики", "Show drafts")
                },
                Message::ListDrafts,
                !app.draft_busy
            ),
        ]
        .spacing(self.gap(8.));
        let result = match app.draft_status.as_str() {
            "sent" => l.t("Time подтвердил отправку.", "Time confirmed delivery."),
            "changed" => l.t(
                "Аккаунт или разговор не прошёл повторную проверку. Откройте черновик ещё раз.",
                "The account or conversation could not be reverified. Open the draft again.",
            ),
            "discarded" => l.t("Черновик убран.", "Draft discarded."),
            "unconfirmed" | "rejected" => crate::draft_review::status(&app.draft_status, l),
            _ => "",
        };
        if !result.is_empty() {
            panel = panel.push(self.body(result, 15, self.text));
        }
        if let Some(rows) = app.drafts.as_ref().and_then(|v| v.as_array()) {
            if rows.is_empty() {
                panel = panel.push(self.body(
                    l.t("Нет черновиков для проверки.", "No drafts awaiting review."),
                    14,
                    self.muted,
                ));
            }
            for d in rows {
                let (Some(id), Some(dest), Some(src)) = (
                    d["id"].as_str(),
                    d["destination"].as_str(),
                    d["source"].as_str(),
                ) else {
                    continue;
                };
                let label = format!("{} · {}", l.source(src), dest);
                panel = panel.push(self.action(
                    ARROW,
                    &label,
                    Message::ReviewDraft(id.to_owned()),
                    !app.draft_busy,
                ));
                if let Some(subject) = d["subject"].as_str().filter(|s| !s.is_empty()) {
                    panel = panel.push(self.body(subject, 14, self.muted));
                }
                if let Some(state) = d["state"].as_str().filter(|s| *s != "pending") {
                    panel = panel.push(self.body(
                        crate::draft_review::status(state, l),
                        14,
                        self.muted,
                    ));
                }
            }
        }
        self.panel(panel)
    }
    fn import_options(self, app: &App, width: f32) -> E<'_> {
        let l = app.language();
        let (msg, warn) = self.import_summary(app);
        let state: E = if warn {
            self.warning(msg)
        } else {
            self.bold(msg, 15, self.text).into()
        };
        let mut options = column![self.heading(l.t("Импорт", "Import"), 19, self.text, 2)]
            .spacing(self.gap(13.0));
        let selectors: E = if width < self.size(620) {
            column![self.selector(app, true), self.selector(app, false)]
                .spacing(self.gap(10.0))
                .into()
        } else {
            row![self.selector(app, true), self.selector(app, false)]
                .spacing(self.gap(12.0))
                .into()
        };
        options = options.push(selectors);
        options = options
            .push(self.body(
                match app.saved.sync.content {
                    Content::Text => l.t(
                        "Сообщения и текст документов. Оригиналы файлов сохраняются.",
                        "Message and document text. Original files are saved.",
                    ),
                    Content::Ocr => l.t(
                        "Текст документов и OCR для изображений и сканов. Оригиналы сохраняются.",
                        "Document text and OCR for images and scans. Original files are saved.",
                    ),
                    Content::All => l.t(
                        "Текст, OCR и расшифровка речи. Оригиналы сохраняются.",
                        "Text, OCR and speech transcription. Original files are saved.",
                    ),
                },
                14,
                self.muted,
            ))
            .push(self.body(
                match app.saved.sync.history {
                    History::New => l.t(
                        "Расписание учитывает переносы и отмены. Для правок в старых записях выбери «Вся история».",
                        "The agenda checks for moves and cancellations. Choose Full history for edits to earlier records.",
                    ),
                    History::Full => l.t(
                        "Повторная проверка истории учитывает изменения и удаления.",
                        "Rechecks history for edits and removals.",
                    ),
                    History::Saved => l.t(
                        "Обрабатываются сохранённые файлы без обращения к сайтам.",
                        "Processes saved files offline.",
                    ),
                },
                13,
                self.muted,
            ));
        let refresh = Refresh::from(app);
        let button = if let Some(started) = refresh.stop {
            self.stop_button(l, started)
        } else {
            self.refresh(l, refresh, true)
        };
        options = options.push(button).push(state);
        if let Some(run) = &app.sync {
            if let Some(summary) = run.timing_summary(l) {
                options = options.push(self.body(summary, 14, self.muted));
            }
            let n = run.counts();
            let mut tally = match l {
                Language::Ru => format!(
                    "Проверено {} из {} · Обновлено {} · Пропущено {} · Частично {} · Ошибок {}",
                    n.checked,
                    run.sources.len(),
                    n.updated,
                    n.skipped,
                    n.partial,
                    n.failed
                ),
                Language::En => format!(
                    "Checked {} of {} · Updated {} · Skipped {} · Partial {} · Failed {}",
                    n.checked,
                    run.sources.len(),
                    n.updated,
                    n.skipped,
                    n.partial,
                    n.failed
                ),
            };
            if n.stopped > 0 {
                tally.push_str(&format!(
                    " · {} {}",
                    l.t("Остановлено", "Stopped"),
                    n.stopped
                ));
            }
            if run.sources.len() > 1 && (app.syncing() || n.updated != run.sources.len()) {
                options = options.push(self.body(tally, 13, self.muted));
            }
            if let Some(Err(message)) = &run.result {
                if !run.stopped()
                    && !run.preparation_failed()
                    && message != "Обновление завершено с замечаниями."
                {
                    options = options.push(self.warning(feedback(message, l)));
                }
            }
            if let Some((completed, total)) = run.preparation_counts() {
                let hint = if run.waiting_for_archive() {
                    l.t(
                        "Архив занят. Подготовка продолжится, когда он освободится.",
                        "The archive is busy. Setup will resume when it becomes available.",
                    )
                } else {
                    l.t(
                        "Готовим поиск на этом устройстве. При остановке сохраним готовые индексы.",
                        "Preparing local search. If you stop, completed indexes are kept.",
                    )
                };
                options = options
                    .push(self.meter(completed, total))
                    .push(self.body(hint, 13, self.muted));
            } else if app.syncing() && run.sources.len() > 1 {
                options = options.push(self.meter(n.checked as u64, run.sources.len() as u64));
            }
        }
        options = options.push(self.link(
            l.t("Изменения за 24 часа", "Changes in the last 24 hours"),
            ARROW,
            Message::Archive(crate::archive_ui::Action::Recent),
        ));
        if self.short_labels {
            options.into()
        } else {
            self.panel(options)
        }
    }

    pub(super) fn sources(self, app: &App, width: f32) -> E<'_> {
        let available = (width - 56.).min(1352.);
        let wide = available >= self.size(1010);
        let controls = if wide { self.size(352) } else { available };
        let gap = self.gap(32.);
        let list = if wide {
            available - controls - gap
        } else {
            available
        };
        if wide {
            row![
                container(self.import_options(app, controls)).width(controls),
                column![self.connections(app, list), self.agent_drafts(app)]
                    .spacing(self.gap(26.))
                    .width(Length::Fill)
            ]
            .spacing(gap)
            .into()
        } else {
            column![
                self.import_options(app, controls),
                self.connections(app, list),
                self.agent_drafts(app)
            ]
            .spacing(self.gap(22.))
            .into()
        }
    }
}
