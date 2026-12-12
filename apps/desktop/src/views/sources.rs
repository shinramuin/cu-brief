use super::*;
use iced::widget::column;

fn phase(p: Phase, l: Language) -> &'static str {
    if l == Language::Ru {
        return p.label();
    }
    match p {
        Phase::Queued => "Queued",
        Phase::Reading => "Reading source",
        Phase::Local => "Processing saved files",
        Phase::Files => "Checking linked files",
        Phase::Done => "Updated",
        Phase::Partial => "Partially updated",
        Phase::Failed => "Import failed",
        Phase::Busy => "Skipped · another import is running",
        Phase::Interrupted => "Interrupted",
        Phase::Skipped => "Skipped · import did not start",
    }
}

fn history(h: History, l: Language) -> &'static str {
    match h {
        History::New => l.t("Только новые", "New entries only"),
        History::Full => l.t("Вся история", "Full history"),
        History::Saved => l.t("Отложенные файлы", "Deferred files"),
    }
}

fn content(c: Content, l: Language) -> &'static str {
    match c {
        Content::Text => l.t("Текст и документы", "Text and documents"),
        Content::Ocr => l.t("Текст и OCR", "Text and OCR"),
        Content::All => l.t("Всё, включая речь", "Everything, including speech"),
    }
}

impl Ui {
    fn summary(self, app: &App) -> (String, bool) {
        let l = app.language();
        if let Some(run) = &app.sync {
            let n = run.sources.len();
            if run.result.is_none() {
                if n == 0 {
                    return (
                        l.t("Подготовка обновления…", "Preparing refresh…").into(),
                        false,
                    );
                }
                return (
                    format!(
                        "{} {} {} {}",
                        l.t("Проверено", "Checked"),
                        run.counts().checked,
                        l.t("из", "of"),
                        n
                    ),
                    false,
                );
            }
            if n == 0 {
                return if run.result.as_ref().is_some_and(Result::is_err) {
                    (
                        l.t("Обновление не выполнено", "Refresh did not complete")
                            .into(),
                        true,
                    )
                } else {
                    (
                        l.t("Нет отложенных файлов", "No deferred files").into(),
                        false,
                    )
                };
            }
            let mut label = run.summary(l);
            if run.history == History::Saved {
                label = format!("{} · {label}", l.t("Локальные файлы", "Local files"));
            }
            let c = run.counts();
            let unexpected = run.result.as_ref().is_some_and(Result::is_err) && c.updated == n;
            if unexpected {
                label.push_str(l.t(" · ошибка отчёта", " · report error"));
            }
            return (label, c.updated != n || unexpected);
        }
        let latest = app
            .data
            .pulls
            .iter()
            .filter_map(|p| moscow(&p.success))
            .max();
        (
            match latest {
                Some(t) => format!(
                    "{} · {}",
                    l.t("Последняя загрузка", "Latest successful import"),
                    self.stamp(&t.to_rfc3339(), l)
                ),
                None if !app.loaded && app.archive_error.is_none() => {
                    l.t("Читаем архив…", "Reading archive…").into()
                }
                None => l
                    .t("Нет успешных загрузок", "No successful imports yet")
                    .into(),
            },
            false,
        )
    }

    fn refresh(self, app: &App) -> E<'_> {
        let l = app.language();
        let busy = app.syncing();
        self.action(
            REFRESH,
            if busy {
                l.t("Обновляем…", "Refreshing…")
            } else if app.saved.sync.history == History::Saved {
                l.t("Обработать файлы", "Process files")
            } else {
                l.t("Обновить", "Refresh")
            },
            Message::Sync,
            !busy && !app.connecting,
        )
    }

    pub(super) fn day_status(self, app: &App) -> E<'_> {
        let l = app.language();
        let (msg, warning) = self.summary(app);
        let status = row![
            self.glyph(
                if warning { WARN } else { REFRESH },
                17,
                if warning { self.warning } else { self.muted }
            ),
            self.bold(msg, 14, self.text).width(Length::Fill)
        ]
        .spacing(self.gap(8.0))
        .align_y(Alignment::Center);
        let mut group = column![status].spacing(self.gap(2.0));
        if app.syncing() {
            if let Some(src) = app.sync.as_ref().and_then(|r| {
                r.sources
                    .iter()
                    .find(|s| matches!(s.phase, Phase::Reading | Phase::Files | Phase::Local))
            }) {
                group = group.push(self.body(
                    format!("{} · {}", l.source(&src.key), phase(src.phase, l)),
                    13,
                    self.muted,
                ));
            }
        }
        group = group.push(self.link(l.t("Подробнее", "Details"), ARROW, Message::SourceDetails));
        if self.tight {
            return column![group, self.refresh(app)]
                .spacing(self.gap(6.))
                .into();
        }
        row![group.width(Length::Fill), self.refresh(app)]
            .align_y(Alignment::Center)
            .spacing(self.gap(10.0))
            .into()
    }

    fn check(self, app: &App, key: &str) -> (&'static str, Color) {
        let l = app.language();
        let v = app.checks.get(key).and_then(|v| v.as_str());
        match v {
            Some("ok") => (l.t("Доступ есть", "Access verified"), self.success),
            Some("signin") => (l.t("Нужен вход", "Sign-in required"), self.warning),
            Some("missing") => (l.t("Не подключён", "Disconnected"), self.muted),
            Some("keyring") => (l.t("Хранилище закрыто", "Keyring locked"), self.warning),
            Some("alternate") => (
                l.t("По результату загрузки", "Verified during import"),
                self.muted,
            ),
            Some("unavailable") => (l.t("Недоступен", "Unavailable"), self.error),
            _ if app.checking.active() => (l.t("Проверяем", "Checking"), self.muted),
            _ => (l.t("Нет проверки", "Not checked"), self.muted),
        }
    }

    fn selector(self, app: &App, is_history: bool) -> E<'_> {
        let l = app.language();
        let open = app.menu == Some(is_history);
        let selected = if is_history {
            history(app.saved.sync.history, l)
        } else {
            content(app.saved.sync.content, l)
        };
        let title = if is_history {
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
                    self.body(selected, 15, self.text).width(Length::Fill),
                    self.glyph(if open { '\u{e074}' } else { '\u{e071}' }, 15, self.accent)
                ]
                .spacing(self.gap(6.0))
                .align_y(Alignment::Center),
                msg,
                !app.syncing(),
                self.bg,
                self.border,
                [8, 10],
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
                    [7, 9],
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
    pub(super) fn sources(self, app: &App, width: f32) -> E<'_> {
        let l = app.language();
        let mut c = Column::new().spacing(self.gap(14.0));
        let (msg, warn) = self.summary(app);
        let state: E = if warn {
            self.warning(msg)
        } else {
            self.bold(msg, 15, self.text).into()
        };
        let status: E = if self.tight {
            column![state, self.refresh(app)]
                .spacing(self.gap(8.))
                .into()
        } else {
            row![container(state).width(Length::Fill), self.refresh(app)]
                .align_y(Alignment::Center)
                .spacing(self.gap(8.))
                .into()
        };
        let mut options = column![status].spacing(self.gap(12.0));
        let selectors: E = if width < 620. {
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
                        "Для изменений в старых записях выбери «Вся история».",
                        "Choose Full history to pick up edits to older entries.",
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
        if let Some(run) = &app.sync {
            let n = run.counts();
            let tally = match l {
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
            options = options.push(self.body(tally, 13, self.muted));
            if let Some(Err(message)) = &run.result {
                if message != "Обновление завершено с замечаниями." {
                    options = options.push(self.warning(feedback(message, l)));
                }
            }
            if app.syncing() && !run.sources.is_empty() {
                options = options.push(
                    iced::widget::progress_bar(0.0..=run.sources.len() as f32, n.checked as f32)
                        .height(4),
                );
            }
        }
        c = c.push(self.panel(options));
        let verify = self.action(
            REFRESH,
            if app.checking.active() {
                l.t("Проверяем…", "Checking…")
            } else {
                l.t("Проверить доступ", "Check access")
            },
            Message::Check,
            !app.checking.active(),
        );
        let signin = self.action(
            '\u{e110}',
            if app.connecting {
                l.t("Выполняется вход…", "Signing in…")
            } else {
                l.t("Вход через ЦУ", "CU sign-in")
            },
            Message::Connect,
            !app.connecting && !app.syncing(),
        );
        c = c.push(row![verify, signin].spacing(self.gap(6.0)).wrap());
        c = c.push(self.agent_drafts(app));
        let mut keys = vec!["handlog", "lms", "time", "mail", "yandex"];
        if app
            .sync
            .as_ref()
            .is_some_and(|r| r.get("telegram").is_some())
            || app.data.pulls.iter().any(|p| p.source == "telegram")
        {
            keys.push("telegram");
        }
        for key in keys {
            let p = app.data.pulls.iter().find(|p| p.source == key);
            let mut cell = column![self.bold(l.source(key), 17, self.text)].spacing(self.gap(4.0));
            if ["lms", "time", "mail", "yandex"].contains(&key) {
                let (s, col) = self.check(app, key);
                cell = cell.push(
                    row![self.pill(col, 7), self.body(s, 13, col)]
                        .align_y(Alignment::Center)
                        .spacing(self.gap(6.0)),
                );
            }
            if let Some(s) = app.sync.as_ref().and_then(|r| r.get(key)) {
                let inc = matches!(
                    s.phase,
                    Phase::Busy
                        | Phase::Partial
                        | Phase::Failed
                        | Phase::Skipped
                        | Phase::Interrupted
                );
                let mut value = phase(s.phase, l).to_owned();
                if s.records > 0 {
                    value.push_str(&format!(" · {} {}", s.records, l.t("зап.", "records")));
                }
                cell = if inc {
                    cell.push(self.warning(value))
                } else {
                    cell.push(self.body(value, 14, self.muted))
                };
            } else if let Some(p) = p {
                let result = match p.result.as_str() {
                    "ok" => l.t("Успешно", "Successful"),
                    "running" => l.t("Выполняется", "Running"),
                    "partial" => l.t("Частично", "Partial"),
                    "failed" => l.t("Ошибка", "Failed"),
                    _ => l.t("Нет подтверждения", "Unconfirmed"),
                };
                cell = cell.push(self.body(
                    format!("{} · {}", result, self.stamp(&p.started, l)),
                    13,
                    self.muted,
                ));
            }
            cell = cell.push(self.body(
                format!(
                    "{} · {}",
                    l.t("Последняя успешная загрузка", "Last successful import"),
                    self.stamp(p.map(|p| p.success.as_str()).unwrap_or(""), l)
                ),
                13,
                self.muted,
            ));
            c = c.push(cell).push(self.line());
        }
        if !app.checked_at.is_empty() {
            c = c.push(self.body(
                format!(
                "{} {} {}",
                l.t("Доступ проверен в", "Access checked at"),
                moscow(&app.checked_at).map(|t|self.dates.time(t)).unwrap_or_default(),
                self.dates.zone.caption(l)
            ),
                13,
                self.muted,
            ));
        }
        c.into()
    }
}
