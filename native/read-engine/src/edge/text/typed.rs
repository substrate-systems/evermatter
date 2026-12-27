//! The lines of a new note's header that hold what a call says in `fields` (`note._FIELD_LINES`).

use serde::Deserialize;

use super::note::list;
use super::recap::scalar;
use crate::derive::text::is_line_end;

/// How a line holds its value.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Spelling {
    Bare,
    /// In quotes and without an escape.
    Quoted,
    Yaml,
}

/// The line of one field. None for a value that its quotes do not hold.
pub fn line(name: &str, value: &str, spelling: Spelling) -> Option<String> {
    let is_held = !value.contains(|c: char| matches!(c, '"' | '\\') || c.is_control() || is_line_end(c));
    match spelling {
        Spelling::Bare => Some(format!("{name}: {value}")),
        Spelling::Quoted => is_held.then(|| format!("{name}: \"{value}\"")),
        Spelling::Yaml => Some(format!("{name}: {}", scalar(value)?)),
    }
}

/// Whether a header may hold the text as it stands. One that ends a line would end the field.
pub fn is_bare(text: &str) -> bool {
    !text.contains(is_line_end) && scalar(text).as_deref() == Some(text)
}

/// The lines below the title.
pub fn top(summary: Option<&str>, topics: Option<&[String]>) -> Option<Vec<String>> {
    let summary = summary.map(|summary| line("summary", summary, Spelling::Yaml));
    let topics = topics.map(|topics| list("topics", topics));
    summary.into_iter().chain(topics).collect()
}
