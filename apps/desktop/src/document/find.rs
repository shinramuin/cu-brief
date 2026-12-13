use std::ops::Range;

pub const MAX_NEEDLE: usize = 160;

#[derive(Clone, Copy, Debug)]
pub enum Seek {
    First,
    Next(usize),
    Previous(usize),
}

#[derive(Clone, Debug)]
pub struct Found {
    pub number: usize,
    pub count: usize,
    pub range: Range<usize>,
    pub context: String,
    pub context_start: usize,
}

fn lower(c: char) -> char {
    if c.is_ascii() {
        return c.to_ascii_lowercase();
    }
    // Keep a one-to-one mapping between source and display characters.
    let mut chars = c.to_lowercase();
    let first = chars.next().unwrap_or(c);
    if chars.next().is_none() {
        first
    } else {
        c
    }
}

/// Literal, non-overlapping matches in one pass. Keep only the selected
/// result and wrap targets, even in a textbook with millions of matches.
pub(super) fn locate(text: &str, term: &str, seek: Seek) -> Option<Found> {
    let needle: Vec<_> = term.chars().take(MAX_NEEDLE + 1).map(lower).collect();
    if needle.is_empty() || needle.len() > MAX_NEEDLE {
        return None;
    }
    let mut prefix = vec![0; needle.len()];
    let advance = |prefix: &[usize], mut n: usize, c: char| {
        while n > 0 && needle[n] != c {
            n = prefix[n - 1];
        }
        n + usize::from(needle[n] == c)
    };
    for i in 1..needle.len() {
        prefix[i] = advance(&prefix, prefix[i - 1], needle[i]);
    }
    let (mut n, mut count) = (0, 0);
    let (mut first, mut last, mut wanted) = (None, None, None);
    for (i, c) in text.chars().enumerate() {
        n = advance(&prefix, n, lower(c));
        if n < needle.len() {
            continue;
        }
        let start = i + 1 - n;
        count += 1;
        first.get_or_insert((count, start));
        last = Some((count, start));
        match seek {
            Seek::Next(from) if from < start && wanted.is_none() => wanted = last,
            Seek::Previous(from) if from > start => wanted = last,
            _ => {}
        }
        n = 0;
    }
    let (number, start) = wanted.or(match seek {
        Seek::Previous(_) => last,
        _ => first,
    })?;
    let mut context_start = start.saturating_sub(60);
    let mut context = super::section(
        text,
        context_start,
        start - context_start + needle.len() + 60,
    );
    if context_start > 0 {
        let preceding = super::section(context, 0, start - context_start);
        if let Some((_, line)) = preceding.rsplit_once(['\r', '\n']) {
            let skip = &preceding[..preceding.len() - line.len()];
            context_start += skip.chars().count();
            context = &context[skip.len()..];
        }
    }
    Some(Found {
        number,
        count,
        range: start..start + needle.len(),
        context: context.to_owned(),
        context_start,
    })
}
