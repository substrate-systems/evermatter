//! A row of a list with an open field, found by its words and filled in (`set_take.set_take`).

use crate::derive::text::mask_code;
use crate::derive::unicode::{is_space, lower, strip};

/// The field that such a row has (`set_take.FIELD`).
const FIELD: &str = "take";

/// The one row of `body` whose words before the field hold `key`, and the same row with `value` in its field. A row that
/// has a value counts only where `is_overwritten`. None where no row matches or several do.
pub fn filled(body: &str, key: &str, value: &str, is_overwritten: bool) -> Option<(String, String)> {
    let key = folded(key);
    let masked: String = mask_code(&body.chars().collect::<Vec<_>>()).into_iter().collect();
    let (lines, masked) = (body.split('\n'), masked.split('\n'));
    if lines.clone().count() != masked.clone().count() {
        return None;
    }
    let mut rows = lines.zip(masked).filter(|(line, masked)| {
        // Code has the length of its mask, in characters and not in bytes.
        let words = field(masked).map(|open| line.chars().take(masked[..open.start].chars().count()));
        is_item(line)
            && words.is_some_and(|words| folded(&words.collect::<String>()).contains(&key))
            && (is_overwritten || value_of(line).or(value_of(masked)).is_some_and(str::is_empty))
    });
    let (line, _) = rows.next()?;
    let open = field(line).filter(|_| rows.next().is_none())?;
    let filled = format!("{}[{FIELD}: {}]{}", &line[..open.start], strip(value), &line[open.end..]);
    Some((line.to_owned(), filled))
}

/// `_LIST_ITEM_RE`.
fn is_item(line: &str) -> bool {
    let rest = line.trim_start_matches(is_space).strip_prefix(['-', '*']);
    rest.is_some_and(|rest| rest.starts_with(is_space))
}

/// The bytes of the line's first field (`_FIELD_RE`).
fn field(line: &str) -> Option<std::ops::Range<usize>> {
    let start = line.find(&format!("[{FIELD}:"))?;
    Some(start..start + line[start..].find(']')? + 1)
}

fn value_of(line: &str) -> Option<&str> {
    let field = field(line)?;
    Some(strip(&line[field.start + FIELD.len() + 2..field.end - 1]))
}

/// `_normalize`: how two texts are compared.
fn folded(text: &str) -> String {
    let text = lower(text).replace(['—', '–'], "-");
    text.split(is_space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")
}

#[cfg(test)]
mod tests {
    use super::filled;

    fn row(body: &str, key: &str, value: &str, is_overwritten: bool) -> Option<String> {
        filled(body, key, value, is_overwritten).map(|(_, row)| row)
    }

    /// Catches a row found by other words than Python's, or a value put in another place.
    #[test]
    fn a_row_is_found_by_its_words_and_filled() {
        let body = "Words [take: ]\n- Slow — Tide (1999) [take: ] and [take: ]\n\t*\u{a0}ÜBER  Quay [take:]\n-No item [take: ]";
        let slow = "- Slow — Tide (1999) [take: calm] and [take: ]";
        assert_eq!(row(body, " slow -\u{2003}tide", "\u{3000}calm\n", false).as_deref(), Some(slow));
        assert_eq!(row(body, "über quay", "loud", false).as_deref(), Some("\t*\u{a0}ÜBER  Quay [take: loud]"));
        assert_eq!(row(body, "words", "calm", false), None);
        assert_eq!(row(body, "no item", "calm", false), None);
        assert_eq!(row(body, "and", "calm", false), None, "only the words before the field count");
    }

    /// Catches a second row that passes for the only one, and a value that goes without the caller's word.
    #[test]
    fn a_row_with_a_value_counts_only_to_be_overwritten() {
        let body = "- Tide [take: fine]\n- Tide two [take: ]\n- Quay [take: good]";
        assert_eq!(row(body, "tide", "calm", false).as_deref(), Some("- Tide two [take: calm]"));
        assert_eq!(row(body, "tide", "calm", true), None);
        assert_eq!(row(body, "quay", "calm", false), None);
        assert_eq!(row(body, "quay", "calm", true).as_deref(), Some("- Quay [take: calm]"));
    }

    /// Catches a row in code, and a place counted in bytes.
    #[test]
    fn code_holds_no_field() {
        let body = "```\n- Tide [take: ]\n```\n- `[take: ]` Tide\n- 港口 `港口` Tide [take: ]";
        assert_eq!(row(body, "港口 `港口` tide", "calm", false).as_deref(), Some("- 港口 `港口` Tide [take: calm]"));
        assert_eq!(row("- `[take: x]` Tide [take: ]", "tide", "calm", false), None, "Python reads the value of the line");
    }
}
