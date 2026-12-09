use crate::{bridge, schedule};
use rusqlite::Connection;
use serde::Deserialize;
use std::collections::BTreeMap;

pub const PAGE_SIZE: usize = 3500;

#[derive(Clone, Debug, Deserialize)]
pub struct Detail {
    pub description: String,
    pub facts: BTreeMap<String, String>,
    pub comments: Vec<Comment>,
    pub files: Vec<File>,
    pub material_id: Option<i64>,
    #[serde(default)]
    pub lessons: Vec<Lesson>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Lesson {
    pub id: i64,
    pub title: String,
    pub current: bool,
    pub files: Vec<File>,
    pub notes: Vec<LessonNote>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct LessonNote {
    pub id: i64,
    pub preview: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Comment {
    pub id: i64,
    pub author: String,
    pub published: String,
    pub text: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct File {
    pub id: i64,
    pub title: String,
    pub coverage: String,
    pub saved: bool,
    pub viewable: bool,
    pub original_id: Option<i64>,
    pub comment: bool,
}

#[derive(Clone, Debug)]
pub struct TextPage {
    pub title: String,
    pub text: String,
    pub total: usize,
}

pub struct Reader {
    pub id: i64,
    pub offset: usize,
    pub result: Option<Result<TextPage, String>>,
    pub return_scroll: f32,
}

pub fn load(id: i64) -> Result<Detail, String> {
    let output = bridge::invoke(&["entry", &id.to_string()])
        .map_err(|_| "Не удалось загрузить содержимое из локального архива.".to_string())?;
    serde_json::from_slice(&output).map_err(|_| "Не удалось прочитать ответ CU Brief CLI.".into())
}

pub fn read(id: i64, offset: usize) -> Result<TextPage, String> {
    page(&schedule::open()?, id, offset)
}

fn page(db: &Connection, id: i64, offset: usize) -> Result<TextPage, String> {
    db.query_row(
        "SELECT title, substr(body, ?2 + 1, ?3), length(body) FROM records WHERE id = ?1",
        rusqlite::params![id, offset, PAGE_SIZE],
        |r| {
            Ok(TextPage {
                title: r.get(0)?,
                text: r.get(1)?,
                total: r.get(2)?,
            })
        },
    )
    .map_err(|_| "Не удалось прочитать текст записи.".into())
}

pub fn open_original(id: i64, folder: bool) -> Result<(), String> {
    let record = id.to_string();
    let mut args = vec!["open-original", &record];
    if folder {
        args.push("--folder");
    }
    bridge::invoke(&args)
        .map(|_| ())
        .map_err(|_| "Не удалось открыть сохранённый файл или его папку.".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reads_complete_unicode_text_by_character_without_other_records() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch("CREATE TABLE records (id INTEGER PRIMARY KEY, title TEXT, body TEXT)")
            .unwrap();
        let first = "Я".repeat(PAGE_SIZE - 1) + "📚";
        let full = first.clone() + "задача";
        db.execute("INSERT INTO records VALUES (1,'Условие', ?1)", [&full])
            .unwrap();
        let p = page(&db, 1, 0).unwrap();
        assert_eq!(p.text, first);
        assert_eq!(p.total, PAGE_SIZE + 6);
        assert_eq!(page(&db, 1, PAGE_SIZE).unwrap().text, "задача");
        assert!(page(&db, 9, 0).is_err());
    }
}
