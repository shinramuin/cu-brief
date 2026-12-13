//! Progress labels, refresh actions and the compact My day header.
use super::*;
use cu_brief_desktop::setup::can_check_day;
use cu_brief_desktop::sync_progress::{elapsed_label, SourceProgress, Stop, SyncRun};
use iced::widget::column;
use std::time::Instant;

pub(in crate::views) fn stoppable(run: &SyncRun) -> Option<Instant> {
    // Let a double-click on Refresh finish before introducing a new target.
    (run.stop == Stop::Available && run.started.elapsed().as_secs() >= 1).then_some(run.started)
}

pub(in crate::views) fn stopping(l: Language) -> &'static str {
    l.t(
        "Останавливаем после текущего шага…",
        "Stopping after the current step…",
    )
}

#[derive(Clone, Copy)]
pub(in crate::views) struct Refresh {
    pub busy: bool,
    pub enabled: bool,
    pub local: bool,
    pub quick: bool,
    pub stop: Option<Instant>,
}

impl From<&App> for Refresh {
    fn from(app: &App) -> Self {
        Self {
            busy: app.syncing(),
            enabled: !app.syncing() && !app.login.running(),
            local: app.saved.sync.history == History::Saved,
            quick: can_check_day(&app.connections.values),
            stop: app.sync.as_ref().and_then(stoppable),
        }
    }
}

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
        Phase::Busy => "Skipped · another import was active",
        Phase::Interrupted => "Interrupted",
        Phase::Stopped => "Stopped",
        Phase::Skipped => "Skipped · import did not start",
    }
}

pub(in crate::views) fn live_label(src: &SourceProgress, l: Language) -> String {
    if src.during_history && src.phase == Phase::Done {
        return l
            .t(
                "Загружены только новые сообщения",
                "Updated recent messages only",
            )
            .into();
    }
    if src.session_expired {
        return l
            .t("Сеанс истёк при загрузке", "Session expired during import")
            .into();
    }
    match (src.work_label(l), src.activity_label(l)) {
        (Some(progress), Some(activity)) => format!("{progress} · {activity}"),
        (Some(progress), _) => progress,
        (_, activity) => activity.unwrap_or_else(|| phase(src.phase, l)).to_owned(),
    }
}

fn activity(run: &SyncRun, l: Language) -> Option<String> {
    let src = run.current()?;
    Some(format!("{} · {}", l.source(&src.key), live_label(src, l)))
}

impl Ui {
    pub(super) fn import_summary(self, app: &App) -> (String, bool) {
        let l = app.language();
        let current = app
            .sync
            .as_ref()
            .filter(|run| !run.stop.waiting() && !run.limited() && run.result.is_none())
            .and_then(|run| Some((activity(run, l)?, run.started.elapsed())));
        let Some((label, elapsed)) = current else {
            return self.summary(app);
        };
        let total = l.t("всего", "total");
        (
            format!("{label} · {total} {}", elapsed_label(elapsed.as_secs())),
            false,
        )
    }

    pub(in crate::views) fn meter<'a>(self, checked: u64, total: u64) -> E<'a> {
        iced::widget::progress_bar(0.0..=total as f32, checked as f32)
            .height(4)
            .style(move |_| iced::widget::progress_bar::Style {
                background: self.border.into(),
                bar: self.accent.into(),
                border: iced::Border::default().rounded(2),
            })
            .into()
    }

    pub(in crate::views) fn summary(self, app: &App) -> (String, bool) {
        let l = app.language();
        if let Some(run) = &app.sync {
            let n = run.sources.len();
            if run.result.is_none() {
                let elapsed = elapsed_label(run.started.elapsed().as_secs());
                if run.stop.waiting() {
                    return (format!("{} · {elapsed}", stopping(l)), false);
                }
                if let Some(label) = run.preparation_label(l) {
                    return (format!("{label} · {elapsed}"), false);
                }
                if let Some(label) = run.limited_label(l) {
                    return (format!("{label} · {elapsed}"), false);
                }
                if n == 0 {
                    return (
                        format!(
                            "{} · {elapsed}",
                            l.t("Подготовка обновления…", "Preparing refresh…")
                        ),
                        false,
                    );
                }
                if n == 1 {
                    return (
                        format!("{} · {elapsed}", l.t("В процессе", "In progress")),
                        false,
                    );
                }
                return (
                    format!(
                        "{} {} {} {} · {elapsed}",
                        l.t("Проверено", "Checked"),
                        run.counts().checked,
                        l.t("из", "of"),
                        n
                    ),
                    false,
                );
            }
            if n == 0 {
                if run.stopped() || run.preparation_failed() {
                    return (run.summary(l), run.preparation_failed());
                }
                let failed = run.result.as_ref().is_some_and(Result::is_err);
                let label = if failed {
                    l.t("Обновление не выполнено", "Refresh did not complete")
                } else {
                    l.t("Нет отложенных файлов", "No deferred files")
                };
                return match app.data.status_notice(now(), l) {
                    Some(extra) => (format!("{label}  /  {extra}"), true),
                    None => (label.into(), failed),
                };
            }
            let mut label = run.summary_with_access(l, |key| app.connections.verified(key));
            if run.history == History::Saved {
                label = format!("{} · {label}", l.t("Локальные файлы", "Local files"));
            }
            let c = run.counts();
            let unexpected = run.result.as_ref().is_some_and(Result::is_err) && c.updated == n;
            if unexpected {
                label.push_str(l.t(" · ошибка отчёта", " · report error"));
            }
            if let Some(extra) = app.data.additional_notice(now(), l, run) {
                return (format!("{label}  /  {extra}"), true);
            }
            return (
                label,
                if run.stopped() {
                    c.failed + c.partial > 0
                } else {
                    c.updated != n || unexpected
                },
            );
        }
        if let Some(notice) = app.data.status_notice(now(), l) {
            return (notice, true);
        }
        let latest = app
            .data
            .pulls
            .iter()
            .filter_map(|p| moscow(&p.success))
            .max();
        (
            match latest {
                Some(t) if self.tight && app.page == Page::Day => {
                    let at = self.dates.zone.at(t);
                    let when = if at.date_naive() == self.dates.zone.at(now()).date_naive() {
                        self.dates.time(at)
                    } else {
                        format!(
                            "{} · {}",
                            l.compact_date(at.date_naive()),
                            self.dates.time(at)
                        )
                    };
                    format!("{} {when}", l.t("Импорт", "Latest"))
                }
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

    pub(in crate::views) fn stop_button<'a>(self, l: Language, started: Instant) -> E<'a> {
        let size = self.size(10);
        let square = container(iced::widget::Space::new(size, size))
            .style(move |_| skin(self.muted, self.muted, 2.));
        self.press(
            row![square, self.bold(l.t("Остановить", "Stop"), 14, self.text)]
                .spacing(self.gap(8.))
                .align_y(Alignment::Center),
            Message::StopSync(started),
            true,
            self.bg,
            self.border,
            [6, 10],
            Length::Shrink,
        )
    }

    pub(super) fn refresh<'a>(self, l: Language, state: Refresh, all: bool) -> E<'a> {
        self.action(
            REFRESH,
            if state.busy {
                l.t("Обновляем…", "Refreshing…")
            } else if state.local {
                l.t("Обработать файлы", "Process files")
            } else if all {
                l.t("Обновить всё", "Refresh all")
            } else {
                l.t("Обновить", "Refresh")
            },
            Message::Sync(None),
            state.enabled,
        )
    }

    pub(in crate::views) fn day_status_width(self, area: f32) -> f32 {
        if area < self.size(652) {
            area
        } else {
            (area - self.size(236)).min(self.size(538))
        }
    }

    pub(in crate::views) fn day_status(self, app: &App, width: f32) -> E<'_> {
        let l = app.language();
        let activity = app
            .sync
            .as_ref()
            .filter(|run| run.result.is_none())
            .and_then(|run| activity(run, l));
        self.day_controls(l, width, self.summary(app), activity, app.into())
    }

    pub(in crate::views) fn day_controls<'a>(
        self,
        l: Language,
        width: f32,
        (msg, warning): (String, bool),
        activity: Option<String>,
        state: Refresh,
    ) -> E<'a> {
        let mut status = Row::new().spacing(self.gap(8.)).align_y(Alignment::Center);
        if warning || !self.short_labels {
            status = status.push(self.glyph(
                if warning { WARN } else { REFRESH },
                17,
                if warning { self.warning } else { self.muted },
            ));
        }
        let status = status.push(
            self.bold(msg, if self.short_labels { 13 } else { 14 }, self.text)
                .width(Length::Fill),
        );
        let mut group = column![status].spacing(self.gap(2.0));
        if let Some(activity) = activity {
            group = group.push(self.body(activity, 13, self.muted));
        }
        let details = if self.short_labels {
            l.t("Детали", "Details")
        } else {
            l.t("Подробнее", "Details")
        };
        let details = self.link(details, ARROW, Message::SourceDetails);
        let compact = width < self.size(500);
        let mut actions = Row::new().align_y(Alignment::Center).spacing(self.gap(10.));
        if compact && width >= self.size(320) {
            group = column![row![group.width(Length::Fill), details]
                .align_y(Alignment::Center)
                .spacing(self.gap(6.))];
        } else {
            actions = actions.push(details);
        }
        if let Some(started) = state.stop {
            return group
                .push(actions.push(self.stop_button(l, started)).wrap())
                .into();
        }
        if state.quick {
            let enabled = state.enabled;
            let color = if enabled { self.text } else { self.muted };
            actions = actions.push(
                self.press(
                    row![
                        self.glyph(REFRESH, 14, self.muted),
                        self.bold(
                            l.t("Дедлайны и календарь", "Deadlines and calendar"),
                            13,
                            color
                        )
                    ]
                    .spacing(self.gap(6.))
                    .align_y(Alignment::Center),
                    Message::CheckDay,
                    enabled,
                    self.bg,
                    self.bg,
                    [6, 3],
                    Length::Shrink,
                ),
            );
        }
        if self.short_labels && !state.local {
            let refresh = self.press(
                self.nav_hint(
                    self.glyph(REFRESH, 16, self.text),
                    l.t("Обновить всё", "Refresh all"),
                ),
                Message::Sync(None),
                state.enabled,
                self.bg,
                self.border,
                [6, 8],
                Length::Shrink,
            );
            return group.push(actions.push(refresh).wrap()).into();
        }
        let refresh = self.refresh(l, state, state.quick);
        if compact {
            return group
                .spacing(self.gap(5.))
                .push(actions.push(refresh).wrap())
                .into();
        }
        row![group.push(actions.wrap()).width(Length::Fill), refresh]
            .align_y(Alignment::Center)
            .spacing(self.gap(10.0))
            .into()
    }
}
