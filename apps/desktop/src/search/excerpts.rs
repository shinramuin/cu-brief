//! Match excerpts from the local FTS tokenizer, with reversible reader offsets.
use super::VISIBLE_RECORD;
use rusqlite::Connection;
use std::ops::Range;

// snippet scores candidate passages across the document. For a single
// term, use the first exact tokenizer highlight in larger documents. Bound
// the second copy inside SQLite and never send a whole document to the UI.
pub(super) const FIRST: &str = "CASE WHEN length(CAST(r.body AS BLOB)) BETWEEN 32768 AND 2097152
    THEN highlight(idx,1,char(57344),char(57345))
    ELSE snippet(idx,1,char(57344),char(57345),char(57346),26) END";
pub(super) const BEST: &str =
    "substr(snippet(idx,1,char(57344),char(57345),char(57346),26),1,32768)";

/// Byte ranges belong to the displayed strings. Reader pages and SQLite
/// substr()/instr() use character counts, so the two never share offsets.
#[derive(Clone, Debug)]
pub struct Anchor {
    quote: String,
    prefix: usize,
    word: usize,
}

impl Anchor {
    pub fn locate(&self, db: &Connection, id: i64) -> Option<Range<usize>> {
        let pos: usize = db
            .query_row(
                &format!("SELECT instr(body,?1) FROM records r WHERE r.id=?2 AND {VISIBLE_RECORD}"),
                rusqlite::params![self.quote, id],
                |r| r.get(0),
            )
            .ok()?;
        // A refresh may have edited the record since the results were shown.
        let start = pos.checked_sub(1)? + self.prefix;
        Some(start..start + self.word)
    }
}

pub(super) const BEGIN: char = '\u{e000}';
const END: char = '\u{e001}';
const ELLIPSIS: char = '\u{e002}';

pub(super) fn unmark(text: &str) -> (String, Vec<Range<usize>>) {
    let mut output = String::new();
    let mut ranges = Vec::new();
    let mut start = None;
    for c in text.chars() {
        match c {
            BEGIN => start = Some(output.len()),
            END => {
                if let Some(from) = start.take().filter(|from| *from < output.len()) {
                    ranges.push(from..output.len());
                }
            }
            _ => output.push(c),
        }
    }
    (output, ranges)
}

// A PDF can have a very long separator or whitespace run before a match.
// Crop relative to the token before flattening whitespace. Preserve the
// exact original quote for instr(), without any display-only ellipses.
fn window(text: &str) -> Range<usize> {
    let first = text.find(BEGIN).unwrap_or_default();
    let mut start = text[..first]
        .char_indices()
        .rev()
        .nth(88)
        .map_or(0, |(i, _)| i);
    if start > 0 {
        // Start on a word or line boundary. Section dividers from PDF
        // extraction can otherwise occupy a whole row on a narrow screen.
        let context = &text[start..first];
        let skip = context
            .rfind(['\r', '\n'])
            .or_else(|| context.find(char::is_whitespace));
        start += skip.map_or(context.len(), |cut| {
            context.len() - context[cut..].trim_start().len()
        });
    }
    let tail = &text[start..];
    let end = tail.char_indices().nth(512).map_or(tail.len(), |(i, _)| i);
    start..start + end
}

pub(super) fn passage(raw: &str, ranked: bool) -> (String, Vec<Range<usize>>, Option<Anchor>) {
    let flat = |s: &str| s.split_whitespace().collect::<Vec<_>>().join(" ");
    if !ranked {
        let mut preview = flat(raw);
        if raw.chars().count() > 180 {
            preview = preview.chars().take(179).collect();
            preview.push('…');
        }
        return (preview, Vec::new(), None);
    }
    let bounds = window(raw);
    let fragment = &raw[bounds.clone()];
    let (quote, ranges) = unmark(fragment.trim_matches(ELLIPSIS));
    let anchor = ranges.first().map(|r| Anchor {
        prefix: quote[..r.start].chars().count(),
        word: quote[r.clone()].chars().count(),
        quote,
    });
    let mut display = flat(&fragment.replace(ELLIPSIS, " … "));
    if bounds.start > 0 {
        display.insert_str(0, "… ");
    }
    if bounds.end < raw.len() {
        display.push_str(" …");
    }
    let (mut preview, mut marks) = unmark(&display);
    if let Some((end, _)) = preview.char_indices().nth(319) {
        let cut = preview[..end]
            .char_indices()
            .rev()
            .take(32)
            .find_map(|(i, c)| c.is_whitespace().then_some(i))
            .unwrap_or(end);
        preview.truncate(cut);
        preview.push('…');
        marks.retain(|r| r.end <= cut);
    }
    (preview, marks, anchor)
}
