//! Only the service and its stage cross the sign-in progress boundary.
use crate::preferences::Language;
use serde::Deserialize;
use std::collections::BTreeMap;

#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Service {
    Lms,
    Time,
    Mail,
    Yandex,
}

impl Service {
    fn key(self) -> &'static str {
        match self {
            Self::Lms => "lms",
            Self::Time => "time",
            Self::Mail => "mail",
            Self::Yandex => "yandex",
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Stage {
    Checking,
    Reused,
    Alternate,
    Needed,
    Browser,
    Waiting,
    Verified,
    Unavailable,
    Keyring,
    Store,
    Runtime,
    Navigation,
    Closed,
    Timeout,
    Failed,
}

impl Stage {
    pub fn label(self, l: Language) -> &'static str {
        match self {
            Self::Checking => l.t("Проверяем сеанс", "Checking session"),
            Self::Reused => l.t("Сохранённый вход работает", "Saved session verified"),
            Self::Alternate => l.t("Проверка при загрузке", "Checked during import"),
            Self::Needed => l.t("Нужен вход", "Sign-in needed"),
            Self::Browser => l.t("Вход в браузере", "Continue in browser"),
            Self::Waiting => l.t("Ждём подтверждения", "Awaiting confirmation"),
            Self::Verified => l.t("Доступ подтверждён", "Access verified"),
            Self::Unavailable => l.t("Сервис недоступен", "Service unavailable"),
            Self::Keyring => l.t("Хранилище закрыто", "Keyring locked"),
            Self::Store => l.t("Хранилище недоступно", "Keyring unavailable"),
            Self::Runtime => l.t("Браузер не запустился", "Browser could not start"),
            Self::Navigation => l.t("Страница не загрузилась", "Page did not load"),
            Self::Closed => l.t("Окно закрыто", "Window closed"),
            Self::Timeout => l.t("Время входа истекло", "Sign-in timed out"),
            Self::Failed => l.t("Вход не завершён", "Sign-in incomplete"),
        }
    }

    fn problem(self, l: Language) -> Option<&'static str> {
        Some(match self {
            Self::Unavailable => l.t("Сервис не ответил на проверку. Повтори проверку позже.", "The service could not be verified. Check access again later."),
            Self::Keyring => l.t("Разблокируй системное хранилище паролей и проверь доступ.", "Unlock the system keyring and check access again."),
            Self::Store => l.t("Не удалось открыть хранилище паролей. Проверь доступ к нему в системе.", "CU Brief could not access the system keyring. Check that it is available."),
            Self::Runtime => l.t("Не удалось открыть браузер. Проверь установку Chrome, Chromium или Edge и компонентов Playwright.", "The browser could not start. Check Chrome, Chromium or Edge and the Playwright runtime."),
            Self::Navigation => l.t("Страница входа не загрузилась. Проверь подключение и повтори вход.", "The sign-in page did not load. Check your connection and try again."),
            Self::Closed => l.t("Окно входа закрыто до подтверждения. Повтори вход для этого сервиса.", "The browser closed before confirmation. Try signing in to this service again."),
            Self::Timeout => l.t("Время ожидания истекло. Начни вход заново.", "Sign-in timed out. Start sign-in again."),
            Self::Failed => l.t("Вход не завершён. Проверь доступ в источниках.", "Sign-in could not finish. Check access in Sources."),
            _ => return None,
        })
    }

    pub fn is_problem(self) -> bool {
        self.problem(Language::En).is_some()
    }
}

#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Event {
    source: Service,
    stage: Stage,
}

#[derive(Debug, Default)]
pub struct Progress {
    running: bool,
    states: BTreeMap<&'static str, Stage>,
    current: Option<Event>,
}

impl Progress {
    pub fn begin(&mut self) {
        *self = Self {
            running: true,
            ..Default::default()
        };
    }

    pub fn running(&self) -> bool {
        self.running
    }

    pub fn apply(&mut self, event: Event) {
        if self.running {
            self.states.insert(event.source.key(), event.stage);
            self.current = Some(event);
        }
    }

    pub fn finish(&mut self) {
        self.running = false;
    }

    pub fn clear(&mut self) {
        if !self.running {
            *self = Self::default();
        }
    }

    pub fn status(&self, key: &str) -> Option<Stage> {
        if self.running {
            self.states.get(key).copied()
        } else {
            None
        }
    }

    pub fn activity(&self, l: Language) -> Option<String> {
        let event = self.current.filter(|_| self.running)?;
        let mut checking = self
            .states
            .iter()
            .filter_map(|(&k, &stage)| (stage == Stage::Checking).then_some(k));
        if let Some(key) = checking.next() {
            let remaining = 1 + checking.count();
            if remaining == 1 {
                return Some(format!("{} · {}", l.source(key), Stage::Checking.label(l)));
            }
            return Some(match l {
                Language::Ru => format!("Проверяем доступ · осталось {remaining}"),
                Language::En => format!("Checking access · {remaining} remaining"),
            });
        }
        Some(format!(
            "{} · {}",
            l.source(event.source.key()),
            event.stage.label(l)
        ))
    }

    pub fn awaiting_browser(&self) -> bool {
        self.running
            && self
                .current
                .is_some_and(|e| matches!(e.stage, Stage::Browser | Stage::Waiting))
    }

    pub fn issue(&self, l: Language) -> Option<String> {
        if self.running {
            return None;
        }
        let problems = self
            .states
            .iter()
            .filter_map(|(key, stage)| stage.problem(l).map(|s| format!("{} · {s}", l.source(key))))
            .collect::<Vec<_>>();
        (!problems.is_empty()).then(|| problems.join("\n"))
    }
}
