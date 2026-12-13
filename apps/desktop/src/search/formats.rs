//! Match the filename's final extension, even if its body or stem names another format.
use super::Query;
use crate::preferences::Language;
use rusqlite::{types::Value, Connection};
use std::{collections::BTreeMap, sync::OnceLock};

/// Older archives stay readable before the next import builds this index.
pub(super) fn has_name_index(db: &Connection) -> rusqlite::Result<bool> {
    db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='file_names')",
        [],
        |r| r.get(0),
    )
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum FileType {
    #[default]
    All,
    Pdf,
    Documents,
    Slides,
    Tables,
    Code,
    Archives,
    Images,
    Media,
    Calendars,
}

impl FileType {
    pub const OPTIONS: [Self; 10] = [
        Self::All,
        Self::Pdf,
        Self::Documents,
        Self::Slides,
        Self::Tables,
        Self::Code,
        Self::Archives,
        Self::Images,
        Self::Media,
        Self::Calendars,
    ];

    pub fn label(self, l: Language) -> &'static str {
        match self {
            Self::All => l.t("Все форматы", "All formats"),
            Self::Pdf => "PDF",
            Self::Documents => l.t("Тексты", "Documents"),
            Self::Slides => l.t("Слайды", "Slides"),
            Self::Tables => l.t("Таблицы", "Tables"),
            Self::Code => l.t("Код и ноутбуки", "Code & notebooks"),
            Self::Archives => l.t("Архивы", "Archives"),
            Self::Images => l.t("Изображения", "Images"),
            Self::Media => l.t("Аудио и видео", "Audio & video"),
            Self::Calendars => l.t("Календари", "Calendars"),
        }
    }

    fn suffixes(self) -> &'static [&'static str] {
        let key = match self {
            Self::All => return &[],
            Self::Pdf => "pdf",
            Self::Documents => "documents",
            Self::Slides => "slides",
            Self::Tables => "tables",
            Self::Code => "code",
            Self::Archives => "archives",
            Self::Images => "images",
            Self::Media => "media",
            Self::Calendars => "calendars",
        };
        static GROUPS: OnceLock<BTreeMap<&str, Vec<&str>>> = OnceLock::new();
        let data = GROUPS.get_or_init(|| {
            serde_json::from_str(include_str!("../../../../cu_brief/file_formats.json"))
                .expect("bundled filename groups")
        });
        &data[key]
    }

    pub(super) fn title_terms(self) -> Value {
        let tokens = self
            .suffixes()
            .iter()
            .map(|ext| format!("\"{ext}\""))
            .collect::<Vec<_>>()
            .join(" OR ");
        format!("title:({tokens})").into()
    }

    pub(super) fn suffix_predicate(self, args: &mut Vec<Value>) -> Option<String> {
        let extensions = self.suffixes();
        if extensions.is_empty() {
            return None;
        }
        let checks = extensions
            .iter()
            .map(|ext| {
                args.push(format!("*.{ext}").into());
                "lower(rtrim(r.title)) GLOB ?"
            })
            .collect::<Vec<_>>();
        Some(format!("({})", checks.join(" OR ")))
    }
}

impl Query {
    pub fn set_file_type(&mut self, kind: FileType) {
        self.file_type = kind;
        self.files_only = true;
        self.assignments_only = false;
        self.offset = 0;
    }

    pub fn toggle_name_only(&mut self) {
        self.name_only = !self.name_only;
        self.set_file_type(self.file_type);
    }

    pub(super) fn clear_file_filters(&mut self) {
        self.file_type = FileType::All;
        self.name_only = false;
        self.files_only = false;
    }

    pub(super) fn files(&self) -> bool {
        self.files_only || self.name_only || self.file_type != FileType::All
    }
}
