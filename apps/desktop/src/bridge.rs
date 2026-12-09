use cu_brief_desktop::sync_progress::{ProgressEvent, SyncOptions};
use serde_json::Value;
use std::{
    env,
    io::{BufRead, BufReader},
    path::PathBuf,
    process::{Command, Stdio},
};

fn cli() -> PathBuf {
    if let Some(path) = env::var_os("CU_BRIEF_CLI") {
        return path.into();
    }
    "cu-brief".into()
}

pub fn sync(options: SyncOptions, mut publish: impl FnMut(ProgressEvent)) -> Result<(), String> {
    let mut child = Command::new(cli())
        .env("PYTHONIOENCODING", "utf-8")
        .args(options.arguments())
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "Не удалось запустить загрузчик CU Brief.".to_owned())?;
    let output = child.stdout.take().expect("piped stdout");
    // Keep draining the pipe on a malformed report so the importer can finish.
    let mut valid = true;
    for line in BufReader::new(output).lines() {
        let Ok(line) = line else {
            valid = false;
            break;
        };
        match serde_json::from_str(&line) {
            Ok(event) => publish(event),
            Err(_) => valid = false,
        }
    }
    let status = child
        .wait()
        .map_err(|_| "Потеряна связь с загрузчиком.".to_string())?;
    match (valid, status.code()) {
        (false, _) => Err("Не удалось прочитать отчёт загрузчика.".into()),
        (_, Some(0)) => Ok(()),
        (_, Some(2)) => Err("Обновление завершено с замечаниями.".into()),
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
