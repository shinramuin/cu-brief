//! First run uses the same account checks, source settings and job coordinator as Sources.
use super::*;
use cu_brief_desktop::setup::{can_check_day, Step, SERVICES};
use cu_brief_desktop::snapshots::LoadError;
use iced::widget::column;

const SIGN_IN: char = '\u{e110}';

impl Ui {
    pub(super) fn archive_retry<'a>(
        self,
        l: Language,
        loaded: bool,
        reading: bool,
        error: &LoadError,
    ) -> E<'a> {
        let (title, hint) = match error {
            LoadError::Missing => (
                l.t("Архив не найден", "Archive not found"),
                l.t("Проверь, доступна ли папка с архивом.", "Check that the archive folder is available."),
            ),
            LoadError::InvalidArchive => (
                l.t("Не удалось прочитать базу данных", "Cannot read the database"),
                l.t("Файл повреждён или имеет другой формат. Проверь файл archive.sqlite3 перед следующей загрузкой.", "This file may be damaged or in a different format. Check archive.sqlite3 before importing again."),
            ),
            LoadError::Busy => (
                l.t("Архив занят", "Archive busy"),
                l.t("Другая операция использует архив. Повтори чтение через несколько секунд.", "Another operation is using the archive. Try reading it again in a few seconds."),
            ),
            LoadError::Unreadable(_) => (
                l.t("Не удалось открыть архив", "Cannot open the archive"),
                l.t("Проверь права доступа и формат базы данных CU Brief.", "Check file access and the CU Brief database format."),
            ),
        };
        let mut detail = column![
            row![
                self.glyph(WARN, 18, self.warning),
                self.heading(title, 18, self.text, 2).width(Length::Fill)
            ]
            .spacing(self.gap(8.))
            .align_y(Alignment::Center),
            self.body(hint, 15, self.muted),
        ]
        .spacing(self.gap(9.));
        if loaded {
            detail = detail.push(self.body(
                l.t(
                    "Показаны данные последнего чтения. Они могут быть устаревшими.",
                    "Showing the last readable snapshot. It may be out of date.",
                ),
                14,
                self.muted,
            ));
        }
        detail
            .push(self.action(
                REFRESH,
                l.t("Повторить чтение", "Read archive again"),
                Message::Tick,
                !reading,
            ))
            .into()
    }

    pub(super) fn setup(self, app: &App, width: f32) -> E<'_> {
        let step = Step::next(&app.connections.values, app.saved.sync.history);
        let wide = width >= self.size(930);
        let first = self.setup_action(app, step);
        let services = self.setup_services(app, step, width);
        let content: E = if wide {
            self.divided(first, services, 53, 28.)
        } else {
            column![first, self.line(), services]
                .spacing(self.gap(22.))
                .into()
        };
        column![self.line(), content]
            .spacing(self.gap(if wide { 32. } else { 18. }))
            .into()
    }

    fn setup_action(self, app: &App, step: Step) -> E<'_> {
        let l = app.language();
        let signing_in = app.login.running();
        let busy = app.syncing();
        let checking = app.connections.active();
        let ready = matches!(step, Step::Import | Step::ChooseMode);
        let (title, hint) = if busy {
            (
                l.t("Загружаем данные", "Importing your data"),
                l.t(
                    "Задания и занятия появятся здесь по мере загрузки.",
                    "Your tasks and classes will appear here as they arrive.",
                ),
            )
        } else if app.login.awaiting_browser() {
            (
                l.t("Заверши вход в браузере", "Continue in your browser"),
                l.t("Подтверди вход через ЦУ и вернись в приложение. Уже подключённые сервисы останутся доступны.", "Complete CU verification, then return here. Your existing connections will stay in place."),
            )
        } else if checking || signing_in {
            (
                l.t("Проверяем доступ", "Checking access"),
                l.t(
                    "Проверяем каждый сервис ЦУ отдельно.",
                    "Checking each CU service separately.",
                ),
            )
        } else {
            match step {
                Step::SignIn => (
                    l.t("Подключи аккаунт ЦУ", "Connect your CU account"),
                    l.t("Войди через ЦУ в окне браузера. Пароль и код подтверждения вводи только там.", "Sign in with CU in the browser window. Enter your password and verification code there."),
                ),
                Step::Reconnect => (
                    l.t("Войди в ЦУ ещё раз", "Sign in to CU again"),
                    l.t("Сохранённый сеанс истёк. Подтверди вход в браузере, чтобы загрузить данные.", "Your saved session expired. Confirm sign-in in the browser to import your data."),
                ),
                Step::Storage => (
                    l.t("Проверь хранилище паролей", "Check your keyring"),
                    l.t("CU Brief не может открыть системное хранилище. Проверь доступ к нему в текущем сеансе.", "CU Brief cannot access your system keyring. Check that it is available in this desktop session."),
                ),
                Step::Unlock => (
                    l.t("Открой хранилище паролей", "Unlock your keyring"),
                    l.t("CU Brief не может прочитать сохранённые сеансы. Разблокируй системное хранилище и проверь доступ ещё раз.", "CU Brief cannot read saved sessions. Unlock your system keyring and check access again."),
                ),
                Step::Check => (
                    l.t("Проверь доступ к сервисам", "Check service access"),
                    l.t("Пока не удалось подтвердить доступ. Проверь подключение к интернету или открой нужный сервис в источниках.", "Access could not be verified. Check your connection or open Sources to check an individual service."),
                ),
                Step::ChooseMode => (
                    l.t("Выбери режим загрузки", "Choose an import mode"),
                    l.t("Сейчас выбран режим «Отложенные файлы». Для первой загрузки выбери «Только новые» или «Вся история» в источниках.", "Deferred files only processes saved files. In Sources, select New entries only or Full history for your first import."),
                ),
                Step::Import if !app.connections.verified("lms") => (
                    l.t("Загрузи первые данные", "Start your first import"),
                    l.t("Можно загрузить данные из доступных сервисов. Для дедлайнов проверь доступ к LMS.", "You can import from available services now. Check LMS access to load your deadlines."),
                ),
                Step::Import if can_check_day(&app.connections.values) => (
                    l.t("Загрузи первые данные", "Start your first import"),
                    l.t("Чтобы сразу увидеть свой день, загрузи дедлайны LMS и календарь. Сообщения и материалы можно добавить позже.", "Start with LMS deadlines and your calendar to see your day right away. You can import messages and course materials later."),
                ),
                Step::Import => (
                    l.t("Загрузи первые данные", "Start your first import"),
                    l.t("Первая загрузка может занять время. Можно начать с дедлайнов LMS и загрузить остальное позже.", "Your first import can take a while. You can start with LMS deadlines and import the rest later."),
                ),
            }
        };
        let stage = if ready || busy {
            l.t("Шаг 2 из 2", "Step 2 of 2")
        } else {
            l.t("Шаг 1 из 2", "Step 1 of 2")
        };
        let mut content = column![
            self.bold(stage, 14, self.accent),
            self.heading(title, self.title_size.min(24), self.text, 2),
            self.body(hint, 16, self.muted),
        ]
        .spacing(self.gap(11.));
        if let Some(activity) = app.login.activity(l) {
            content = content.push(self.bold(activity, 15, self.text));
        } else if busy || app.sync.is_some() {
            let (summary, issue) = self.summary(app);
            if issue {
                content = content.push(self.warning(summary));
            } else if busy || app.sync.as_ref().is_some_and(|run| run.stopped()) {
                content = content.push(self.bold(summary, 15, self.text));
                if let Some(run) = app.sync.as_ref().filter(|_| busy) {
                    if let Some((completed, total)) = run.preparation_counts() {
                        content = content.push(self.meter(completed, total));
                    } else if !run.sources.is_empty() {
                        content = content.push(
                            self.meter(run.counts().checked as u64, run.sources.len() as u64),
                        );
                    }
                    if let Some(started) = sources::stoppable(run) {
                        content = content.push(self.stop_button(l, started));
                    }
                }
            }
        }
        let mut actions = Row::new().spacing(self.gap(12.)).align_y(Alignment::Center);
        if !busy && !signing_in && !checking {
            let (icon, name, msg) = match step {
                Step::SignIn | Step::Reconnect => (
                    SIGN_IN,
                    l.t("Войти через ЦУ", "Sign in with CU"),
                    Message::Connect("account"),
                ),
                Step::Check | Step::Unlock | Step::Storage => (
                    REFRESH,
                    l.t("Проверить доступ", "Check access"),
                    Message::Check,
                ),
                Step::ChooseMode => (
                    ARROW,
                    l.t("Открыть источники", "Open Sources"),
                    Message::SourceDetails,
                ),
                Step::Import => (
                    REFRESH,
                    l.t("Загрузить данные", "Import data"),
                    Message::Sync(None),
                ),
            };
            actions = actions.push(
                self.press(
                    row![
                        self.glyph(icon, 16, self.accent),
                        self.bold(name, 15, self.text)
                    ]
                    .align_y(Alignment::Center)
                    .spacing(self.gap(8.)),
                    msg,
                    true,
                    self.tint,
                    self.accent_edge,
                    if self.short_labels { [7, 6] } else { [10, 14] },
                    Length::Shrink,
                ),
            );
            if ready && can_check_day(&app.connections.values) {
                actions = actions.push(self.action(
                    FLAG,
                    l.t("Дедлайны и календарь", "Deadlines and calendar"),
                    Message::CheckDay,
                    true,
                ));
            } else if ready && app.connections.verified("lms") {
                actions = actions.push(self.action(
                    FLAG,
                    l.t("Только дедлайны LMS", "LMS deadlines only"),
                    Message::CheckDeadlines,
                    true,
                ));
            }
            content = content.push(actions.wrap());
        }
        if ready && !checking && !busy && !signing_in && step == Step::Import {
            content = content.push(self.body(
                format!(
                    "{} · {}",
                    sources::history(app.saved.sync.history, l),
                    sources::content(app.saved.sync.content, l)
                ),
                14,
                self.muted,
            ));
        }
        if step != Step::ChooseMode || checking || busy || signing_in {
            content = content.push(self.link(
                l.t(
                    "Источники и параметры загрузки",
                    "Sources and import settings",
                ),
                ARROW,
                Message::SourceDetails,
            ));
        }
        content
            .push(self.body(
                l.t(
                    "Архив хранится на этом компьютере.",
                    "Your archive is stored on this computer.",
                ),
                14,
                self.muted,
            ))
            .into()
    }

    fn setup_services(self, app: &App, step: Step, width: f32) -> E<'_> {
        let l = app.language();
        let mut top = row![self.heading(l.t("Сервисы ЦУ", "CU services"), 19, self.text, 2)]
            .spacing(self.gap(10.))
            .align_y(Alignment::Center);
        if !app.login.running() && !app.syncing() && !app.connections.active() {
            if matches!(step, Step::Import | Step::ChooseMode)
                && Step::can_connect(&app.connections.values)
            {
                top = top.push(self.action(
                    SIGN_IN,
                    l.t("Подключить ещё", "Connect more"),
                    Message::Connect("account"),
                    true,
                ));
            } else if !matches!(step, Step::Unlock | Step::Storage | Step::Check) {
                top = top.push(self.action(
                    REFRESH,
                    l.t("Проверить доступ", "Check access"),
                    Message::Check,
                    true,
                ));
            }
        }
        let mut services = column![top.wrap()].spacing(self.gap(14.));
        if let Some(error) = app
            .connections
            .error
            .as_ref()
            .filter(|_| !app.login.running())
        {
            services = services.push(self.warning(connection_error(error, l)));
        }
        for key in SERVICES {
            let detail = match key {
                "lms" => l.t("Задания и оценки", "Assignments and grades"),
                "yandex" => l.t("Занятия и встречи", "Classes and meetings"),
                "time" => l.t("Каналы и чаты", "Channels and chats"),
                _ => l.t("Письма и вложения", "Email and attachments"),
            };
            let (status, color) = if app.connections.active() {
                (l.t("Проверяем", "Checking"), self.muted)
            } else {
                self.check(app, key)
            };
            let name = column![
                self.bold(l.source(key), 15, self.text),
                self.body(detail, 14, self.muted)
            ]
            .spacing(self.gap(2.));
            let state = row![self.pill(color, 6), self.body(status, 14, color)]
                .spacing(self.gap(7.))
                .align_y(Alignment::Center);
            services = services.push(self.line());
            services = if width < self.size(360) || (app.login.running() && width < self.size(420))
            {
                services.push(column![name, state].spacing(self.gap(5.)))
            } else {
                services.push(
                    row![name.width(Length::Fill), state]
                        .spacing(self.gap(10.))
                        .align_y(Alignment::Center),
                )
            };
        }
        services.into()
    }
}
