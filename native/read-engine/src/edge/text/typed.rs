//! The lines of a new note's header that hold what a call says in `fields` (`note._FIELD_LINES`).

use serde::Deserialize;

use super::note::list;
use super::recap::{is_unwritable, scalar};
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
    let is_held = !value.contains(|c: char| matches!(c, '"' | '\\') || c.is_control() || is_unwritable(c));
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

#[cfg(test)]
mod tests {
    use super::*;

    /// The two spellings that check their text share one answer for a character that no header holds.
    #[test]
    fn a_character_that_no_header_holds_is_written_in_no_spelling() {
        for odd in ['\u{7f}', '\u{85}', '\u{9f}', '\u{2028}', '\u{2029}', '\u{feff}', '\u{fffe}', '\u{ffff}'] {
            let text = format!("wax{odd}holds");
            assert_eq!(line("hypothesis", &text, Spelling::Quoted), None, "{text:?}");
            assert_eq!(line("summary", &text, Spelling::Yaml), None, "{text:?}");
            assert!(!is_bare(&text), "{text:?}");
        }
        assert_eq!(line("hypothesis", "Wax holds", Spelling::Quoted).as_deref(), Some("hypothesis: \"Wax holds\""));
    }

    #[test]
    fn a_list_with_a_question_mark_is_left_to_python() {
        for (items, written) in [(["wax", "what?now"], None), (["wax", "tide: low"], Some("topics: [wax, \"tide: low\"]"))] {
            assert_eq!(list("topics", &items.map(str::to_owned)).as_deref(), written);
        }
    }
}
