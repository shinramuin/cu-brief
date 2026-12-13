//! Literal archive queries. Prefix matching remains available for numbers,
//! but expanding a short digit prefix can touch most of the FTS dictionary.
use super::{Query, SearchError};
use std::time::Duration;

fn words(text: &str) -> impl DoubleEndedIterator<Item = &str> {
    text.split(|c: char| !c.is_alphanumeric())
        .filter(|s| !s.is_empty())
}

fn number(word: &str) -> bool {
    word.bytes().all(|c| c.is_ascii_digit())
}

impl Query {
    /// An exact phrase is one FTS match, even across several words.
    pub(super) fn single_term(&self) -> bool {
        self.phrase || words(&self.text).nth(1).is_none()
    }

    pub fn record_number(&self) -> Option<&str> {
        self.text
            .trim()
            .strip_prefix('#')
            .filter(|s| !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit()))
    }

    /// New searches in the desktop field treat assignment numbers as whole
    /// words. Keep the user's choice across edits, pages and source changes.
    pub fn edit_text(&mut self, text: String) {
        if self.text.trim().is_empty() {
            self.whole_numbers = true;
        }
        if text.trim().is_empty() {
            self.added_first = false;
        }
        self.text = text;
    }

    pub fn can_sort(&self) -> bool {
        self.period.is_none()
            && self.record_number().is_none()
            && words(&self.text).next().is_some()
    }

    pub fn toggle_added_first(&mut self) {
        if self.can_sort() {
            self.added_first = !self.added_first;
            self.offset = 0;
        }
    }

    pub fn has_number_filter(&self) -> bool {
        !self.phrase && self.record_number().is_none() && words(&self.text).any(number)
    }

    pub fn toggle_numbers(&mut self) {
        self.whole_numbers = !self.whole_numbers;
        self.offset = 0;
    }

    pub fn typing_delay(&self) -> Duration {
        let short = !self.phrase
            && self.record_number().is_none()
            && words(&self.text).next_back().is_some_and(|word| {
                word.chars().take(2).count() == 1 && !(self.whole_numbers && number(word))
            });
        Duration::from_millis(if short { 600 } else { 180 })
    }

    /// Same matching rules as Archive.search. Only literal alphanumeric
    /// tokens are quoted. FTS operators can never come from the input.
    pub(super) fn expression(&self) -> Result<Option<String>, SearchError> {
        let terms: Vec<_> = words(&self.text).take(33).collect();
        if terms.len() > 32 {
            return Err(SearchError::TooLong);
        }
        if terms.is_empty() {
            return Ok(None);
        }
        if self.phrase {
            return Ok(Some(format!(r#""{}""#, terms.join(" "))));
        }
        let mut expression = String::new();
        for word in terms {
            if !expression.is_empty() {
                expression.push_str(" AND ");
            }
            expression.push('"');
            expression.push_str(word);
            expression.push('"');
            if !(self.whole_numbers && number(word)) {
                expression.push('*');
            }
        }
        Ok(Some(expression))
    }
}
