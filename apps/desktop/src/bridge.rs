mod reader;
mod reports;
pub(crate) use reader::query as local_read;

use serde_json::Value;
use std::{
    env,
    io::{BufReader, Write},
    path::PathBuf,
    process::{ChildStdin, Command, Stdio},
    sync::{Arc, Mutex},
};

/// One private pipe per native-window import. No global cancellation files or
/// process signals. A disconnected window closes the pipe without a command.
#[derive(Clone, Default)]
pub struct ImportInput(Arc<Mutex<Option<ChildStdin>>>);

impl ImportInput {
    pub fn request(&self) -> bool {
        // The pipe starts empty. Take the only handle for one byte, once.
        self.0
            .lock()
            .ok()
            .and_then(|mut slot| slot.take())
            .is_some_and(|mut input| input.write_all(b"!").is_ok())
    }
}

fn cli() -> PathBuf {
    if let Some(path) = env::var_os("CU_BRIEF_CLI") {
        return path.into();
    }
    "cu-brief".into()
}

pub fn reported<T: serde::de::DeserializeOwned>(
    args: Vec<String>,
    control: Option<ImportInput>,
    publish: impl FnMut(T),
) -> Result<(), String> {
    let connecting = args.first().is_some_and(|s| s == "connect");
    let mut command = Command::new(cli());
    if control.is_some() {
        command
            .env("CU_BRIEF_CONTROL", "stdin")
            .env("CU_BRIEF_ARCHIVE_PROGRESS", "1")
            .stdin(Stdio::piped());
    } else {
        command.env_remove("CU_BRIEF_CONTROL").stdin(Stdio::null());
    }
    let mut child = command
        .env("PYTHONIOENCODING", "utf-8")
        .args(args)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "Не удалось запустить загрузчик CU Brief.".to_owned())?;
    if let Some(input) = control {
        if let Ok(mut slot) = input.0.lock() {
            *slot = child.stdin.take();
        }
    }
    let output = child.stdout.take().expect("piped stdout");
    let valid = reports::drain(BufReader::new(output), publish);
    let status = child
        .wait()
        .map_err(|_| "Потеряна связь с загрузчиком.".to_string())?;
    match (valid, status.code()) {
        (false, _) => Err("Не удалось прочитать отчёт загрузчика.".into()),
        (_, Some(0)) => Ok(()),
        _ if connecting => Err("Не удалось завершить вход. Проверь доступ в источниках.".into()),
        (_, Some(2)) => Err("Обновление завершено с замечаниями.".into()),
        (_, Some(130)) => Err(cu_brief_desktop::sync_progress::STOPPED.into()),
        _ => Err("Обновление прервалось. Проверь доступ к источникам.".into()),
    }
}

pub fn invoke(args: &[&str]) -> Result<Vec<u8>, String> {
    let out = Command::new(cli())
        .env("PYTHONIOENCODING", "utf-8")
        .args(args)
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .map_err(|_| "Не найден CU Brief CLI. Укажи путь в CU_BRIEF_CLI.".to_string())?;
    if out.status.success() {
        Ok(out.stdout)
    } else {
        Err("Операция не завершена. Проверь доступ к аккаунту в разделе «Источники».".into())
    }
}

pub fn json(args: &[&str]) -> Result<Value, String> {
    serde_json::from_slice(&invoke(args)?)
        .map_err(|_| "Не удалось прочитать ответ CU Brief CLI.".into())
}
