//! Read access, import results and actionable exceptions are separate signals.
use super::*;
use crate::SourceInfo;
use cu_brief_desktop::diagnostics::{KnownIssues, SOURCES};
use cu_brief_desktop::sync_progress::duration_label;
use iced::widget::column;
use std::time::Instant;

impl Ui {
    pub(in crate::views) fn check(self, app: &App, key: &str) -> (&'static str, Color) {
        let l = app.language();
        if let Some(stage) = app.login.status(key) {
            use cu_brief_desktop::sign_in::Stage;
            let color = match stage {
                Stage::Reused | Stage::Verified => self.success,
                Stage::Checking | Stage::Alternate => self.muted,
                _ if stage.is_problem() => self.error,
                _ => self.warning,
            };
            return (stage.label(l), color);
        }
        let v = app.connections.status(key);
        match v {
            Some("ok") => (l.t("Доступ есть", "Access verified"), self.success),
            Some("signin") => (l.t("Нужен вход", "Sign-in required"), self.warning),
            Some("missing") => (l.t("Не подключён", "Disconnected"), self.muted),
            Some("keyring") => (l.t("Хранилище закрыто", "Keyring locked"), self.warning),
            Some("store") => (
                l.t("Хранилище недоступно", "Keyring unavailable"),
                self.warning,
            ),
            Some("alternate") => (
                l.t("Проверка при загрузке", "Checked during import"),
                self.muted,
            ),
            Some("unavailable") => (l.t("Недоступен", "Unavailable"), self.error),
            _ if app.connections.active() => (l.t("Проверяем", "Checking"), self.muted),
            _ => (l.t("Нет проверки", "Not checked"), self.muted),
        }
    }

    fn warning_toggle<'a>(
        self,
        key: &'static str,
        info: SourceInfo,
        label: String,
        open: bool,
    ) -> E<'a> {
        self.press(
            row![
                self.glyph(WARN, 15, self.warning),
                self.bold(label, 13, self.warning),
                self.glyph(if open { '\u{e074}' } else { '\u{e071}' }, 14, self.warning)
            ]
            .spacing(self.gap(6.))
            .align_y(Alignment::Center),
            Message::ToggleSourceInfo(key, info),
            true,
            self.bg,
            self.bg,
            [4, 0],
            Length::Shrink,
        )
    }

    fn issue_log<'a>(self, app: &'a App, key: &'static str, issues: &KnownIssues) -> E<'a> {
        let l = app.language();
        let info = SourceInfo::Reports;
        let open = app.open_source_info.contains(&(key, info));
        let name = l.t("Журнал замечаний", "Issue log");
        let toggle = self.warning_toggle(key, info, format!("{name} · {}", issues.reports()), open);
        if !open {
            return toggle;
        }
        let mut lines = column![toggle].spacing(self.gap(7.));
        for (kind, count) in &issues.groups {
            lines = lines.push(
                row![
                    self.bold(count.to_string(), 14, self.text)
                        .width(self.size(36)),
                    self.body(kind.label(l), 14, self.text).width(Length::Fill)
                ]
                .spacing(self.gap(6.)),
            );
        }
        lines.push(self.body(l.t(
            "Числа показывают записи в журнале. В нём остаются и замечания к прошлым загрузкам.",
            "Counts refer to log entries. These can include issues from earlier imports.",
        ), 13, self.muted)).into()
    }

    fn file_warning<'a>(
        self,
        app: &'a App,
        key: &'static str,
        gaps: &cu_brief_desktop::file_gaps::FileGaps,
    ) -> E<'a> {
        let l = app.language();
        let info = SourceInfo::Files;
        let open = app.open_source_info.contains(&(key, info));
        let toggle = self.warning_toggle(key, info, gaps.label(l), open);
        let mut cell = column![toggle].spacing(self.gap(6.));
        if open {
            for file in &gaps.examples {
                let mut line = if key == "time" && file.title == "Time attachment" {
                    format!("{} #{}", l.t("Вложение", "Attachment"), file.id)
                } else {
                    file.title.clone()
                };
                if !file.channel.is_empty() {
                    line.push_str(&format!(" · {}", file.channel));
                }
                if let Some(code) = file.http {
                    line.push_str(&format!(" · HTTP {code}"));
                }
                cell = cell.push(self.body(line, 14, self.text));
                if let Some(retry) = file.retry_after {
                    let note = if retry > now() {
                        format!(
                            "{} {}",
                            l.t(
                                "Повторная попытка при обновлении после",
                                "Eligible for retry after"
                            ),
                            self.stamp(&retry.to_rfc3339(), l)
                        )
                    } else {
                        l.t(
                            "Можно повторить при обновлении.",
                            "Ready to retry on refresh.",
                        )
                        .to_owned()
                    };
                    cell = cell.push(self.body(note, 13, self.muted));
                }
                if let Some(id) = file.parent_id {
                    cell = cell.push(self.link(
                        match key {
                            "time" => l.t("Открыть сообщение", "Open message"),
                            "mail" => l.t("Открыть письмо", "Open email"),
                            "lms" => l.t("Открыть в LMS", "Open in LMS"),
                            _ => l.t("Открыть статью", "Open article"),
                        },
                        EXTERNAL,
                        Message::OpenSource(id),
                    ));
                }
            }
            if gaps.count > gaps.examples.len() {
                cell = cell.push(self.body(
                    l.t(
                        "Показаны первые три файла.",
                        "Showing the first three files.",
                    ),
                    13,
                    self.muted,
                ));
            }
        }
        cell.into()
    }

    fn source_row<'a>(self, app: &'a App, key: &'static str, compact: bool) -> E<'a> {
        let l = app.language();
        let history = app.data.pulls.iter().find(|p| p.source == key);
        let live = app.sync.as_ref().and_then(|run| run.report_for(key));
        let skipped = app
            .sync
            .as_ref()
            .is_some_and(|run| run.skipped_after_stop(key));
        let local = app.saved.sync.history == History::Saved;
        let mut identity = column![self.bold(l.source(key), 16, self.text)].spacing(self.gap(5.));
        let (auth, color) = match key {
            "handlog" => (l.t("Открытый справочник", "Public directory"), self.muted),
            "telegram" => (
                l.t("По результату загрузки", "Verified during import"),
                self.muted,
            ),
            _ => self.check(app, key),
        };
        identity = identity.push(
            row![
                self.pill(color, 6),
                self.body(auth, 13, color).width(Length::Fill)
            ]
            .align_y(Alignment::Center)
            .spacing(self.gap(6.)),
        );
        let access = app.connections.status(key);
        let mut details = Column::new().spacing(self.gap(3.));
        let mut show_last = true;
        if skipped {
            details = details.push(self.body(
                l.t("Пропущено при остановке", "Skipped when import stopped"),
                14,
                self.muted,
            ));
        }
        if let Some(s) = live {
            let quick = app.sync.as_ref().filter(|run| run.limited_for(key));
            let mut value = if let Some(run) = quick.filter(|_| s.phase.terminal()) {
                run.source_summary(s, l, access == Some("ok"))
            } else if s.phase == Phase::Done
                && app
                    .sync
                    .as_ref()
                    .is_some_and(|run| run.history == History::Saved)
            {
                l.t("Обработаны сохранённые файлы", "Saved files processed")
                    .to_owned()
            } else if s.session_expired && access == Some("ok") {
                l.t(
                    "Доступ восстановлен · повтори загрузку",
                    "Access restored · retry refresh",
                )
                .to_owned()
            } else {
                live_label(s, l)
            };
            if s.records > 0 && quick.is_none() {
                value.push_str(&format!(" · {} {}", s.records, l.t("зап.", "records")));
            }
            if let Some(duration) = s
                .duration_at(Instant::now())
                .and_then(|d| duration_label(d, l))
            {
                value.push_str(&format!(" · {duration}"));
            }
            details = details.push(match s.phase {
                Phase::Busy
                | Phase::Partial
                | Phase::Failed
                | Phase::Skipped
                | Phase::Interrupted => self.warning(value),
                Phase::Done => self.body(value, 14, self.success).into(),
                _ => self.body(value, 14, self.muted).into(),
            });
            if let Some((checked, total)) = s.work_counts() {
                details = details.push(self.meter(checked, total));
            }
        }
        let local_report = app
            .sync
            .as_ref()
            .is_some_and(|run| run.history == History::Saved || run.limited_for(key));
        if let Some(p) = history
            .filter(|_| live.is_none() || local_report || live.is_some_and(|s| s.during_history))
            .filter(|p| !skipped || p.result != "ok")
        {
            let stamp = self.stamp(&p.started, l);
            let result = match p.result.as_str() {
                "ok" => {
                    show_last = false;
                    let mut label = format!(
                        "{} · {}",
                        l.t("Обновлено", "Updated"),
                        self.stamp(&p.success, l)
                    );
                    if let Some(duration) =
                        p.success_duration(now()).and_then(|d| duration_label(d, l))
                    {
                        label.push_str(&format!(" · {duration}"));
                    }
                    self.body(label, 14, self.text).into()
                }
                "running" => self
                    .body(
                        format!("{} · {stamp}", l.t("Начато", "Started")),
                        14,
                        self.muted,
                    )
                    .into(),
                "partial" => self.warning(format!(
                    "{} · {stamp}",
                    l.t("Загружено частично", "Partial import")
                )),
                "stopped" => self
                    .body(
                        format!(
                            "{} · {stamp}",
                            l.t("Загрузка остановлена", "Import stopped")
                        ),
                        14,
                        self.muted,
                    )
                    .into(),
                "failed" => self.warning(format!(
                    "{} · {stamp}",
                    l.t("Ошибка загрузки", "Import failed")
                )),
                _ => self
                    .body(l.t("Нет подтверждения", "Unconfirmed"), 14, self.muted)
                    .into(),
            };
            details = details.push(result);
        }
        if show_last {
            let stamp = history
                .map(|p| p.success.as_str())
                .filter(|s| !s.is_empty());
            let note = match stamp {
                Some(at) => format!(
                    "{} · {}",
                    l.t("Последнее успешное", "Last success"),
                    self.stamp(at, l)
                ),
                None => l
                    .t("Пока нет успешных загрузок", "No successful imports yet")
                    .into(),
            };
            details = details.push(self.body(note, 13, self.muted));
        }
        if key == "lms" {
            if let Some(report) = &app.data.deadline_check {
                let stamp = self.stamp(&report.checked, l);
                let n = report.total;
                let label = match l {
                    Language::Ru => format!("Сверено заданий · {n} · {stamp}"),
                    Language::En => format!("Assignments compared · {n} · {stamp}"),
                };
                details = details.push(self.body(label, 13, self.muted));
            }
        }
        let idle = !app.syncing() && !app.login.running();
        let go = if app.saved.sync.history.offer_sign_in(key, access) {
            self.action(
                '\u{e110}',
                l.t("Войти", "Sign in"),
                Message::Connect(key),
                idle && !app.connections.active(),
            )
        } else {
            let allowed = history.is_some() || matches!(access, Some("ok" | "alternate"));
            self.action(
                REFRESH,
                if local {
                    l.t("Обработать", "Process")
                } else {
                    l.t("Обновить", "Refresh")
                },
                Message::Sync(Some(key)),
                idle && allowed,
            )
        };
        let mut cell = Column::new().spacing(self.gap(6.));
        if compact {
            if self.tight {
                cell = cell.push(identity).push(details).push(go);
            } else {
                cell = cell
                    .push(
                        row![identity.width(Length::Fill), go]
                            .spacing(self.gap(6.))
                            .align_y(Alignment::Center),
                    )
                    .push(details);
            }
        } else {
            cell = cell.push(
                row![
                    identity.width(Length::FillPortion(2)),
                    details.width(Length::FillPortion(3)),
                    go
                ]
                .spacing(self.gap(16.))
                .align_y(Alignment::Center),
            );
        }
        if let Some(gaps) = app.data.file_gaps.get(key) {
            cell = cell.push(self.file_warning(app, key, gaps));
        }
        if let Some(issues) = app.data.issues.get(key) {
            cell = cell.push(self.issue_log(app, key, issues));
        }
        cell.into()
    }

    pub(super) fn connections(self, app: &App, width: f32) -> E<'_> {
        let l = app.language();
        let verify = self.action(
            REFRESH,
            if app.connections.active() {
                l.t("Проверяем…", "Checking…")
            } else {
                l.t("Проверить доступ", "Check access")
            },
            Message::Check,
            !app.connections.active() && !app.login.running(),
        );
        let signin = self.action(
            '\u{e110}',
            if app.login.running() {
                l.t("Выполняется вход…", "Signing in…")
            } else {
                l.t("Вход через ЦУ", "CU sign-in")
            },
            Message::Connect("account"),
            !app.login.running() && !app.syncing() && !app.connections.active(),
        );
        let actions = row![verify, signin].spacing(self.gap(8.)).wrap();
        let heading = self.heading(l.t("Подключения", "Connections"), 20, self.text, 2);
        let mut c = Column::new().spacing(self.gap(12.0));
        if width >= self.size(620) {
            c = c.push(row![heading.width(Length::Fill), actions].align_y(Alignment::Center));
        } else {
            c = c.push(heading).push(actions);
        }
        if let Some(activity) = app.login.activity(l) {
            c = c.push(self.bold(activity, 14, self.text));
        } else if let Some(error) = &app.connections.error {
            c = c.push(self.warning(connection_error(error, l)));
        } else if !app.connections.checked_at.is_empty() {
            c = c.push(self.body(
                format!(
                    "{} · {} {}",
                    l.t("Доступ проверен", "Access checked"),
                    self.stamp(&app.connections.checked_at, l),
                    self.dates.zone.caption(l)
                ),
                13,
                self.muted,
            ));
        }
        let telegram = app
            .sync
            .as_ref()
            .is_some_and(|r| r.get("telegram").is_some())
            || app.data.pulls.iter().any(|p| p.source == "telegram");
        for key in SOURCES {
            if key == "telegram" && !telegram {
                continue;
            }
            c = c
                .push(self.line())
                .push(self.source_row(app, key, width < self.size(570)));
        }
        c.into()
    }
}
