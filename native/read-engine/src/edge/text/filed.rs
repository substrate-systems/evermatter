//! A page whose text the caller wrote (`create_file.create_file`): as it came, with an identity in its header, or below a
//! header of one field.

use super::recap::scalar;
use super::Body;
use crate::derive::parse;

/// The page with this text and nothing else.
pub fn page(text: &str) -> Body {
    Body(text.as_bytes().to_vec())
}

/// The text with an identity below the last line of its header (`memory_refs.add_id_to_markdown`). None for a text
/// without a header at its start, or with other line ends than line feeds.
pub fn identified(text: &str, (field, id): (&str, &str)) -> Option<String> {
    const OPENING: &str = "---\n";
    let rest = text.strip_prefix(OPENING).filter(|_| !text.contains('\r'))?;
    let header = parse::split(text).header?;
    // An empty header shares its line end with the line that opens it.
    let line = if rest.starts_with("---") { format!("{field}: {id}\n") } else { format!("\n{field}: {id}") };
    let at = OPENING.len() + header.len();
    Some([&text[..at], &line, &text[at..]].concat())
}

/// The text below a header of this field and the two dates that it does not set (`vault.serialize_frontmatter`).
pub fn headed(field: &str, value: &str, at: &str, content: &str) -> Option<String> {
    let mut header = format!("{field}: {}\n", scalar(value)?);
    for date in ["created", "updated"].into_iter().filter(|date| *date != field) {
        header.push_str(&format!("{date}: {}\n", scalar(at)?));
    }
    let end = if content.ends_with('\n') { "" } else { "\n" };
    Some(format!("---\n{header}---\n{content}{end}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a line of the caller's header that moves.
    #[test]
    fn the_id_goes_below_the_last_line_of_the_header() {
        let made = |text| identified(text, ("page_id", "0bad"));
        let one = made("---\ntype: insight\n\n# kept\n---\nOar\n");
        assert_eq!(one.as_deref(), Some("---\ntype: insight\n\n# kept\npage_id: 0bad\n---\nOar\n"));
        assert_eq!(made("---\ntype: insight\n\n---\n").as_deref(), Some("---\ntype: insight\n\npage_id: 0bad\n---\n"));
        assert_eq!(made("---\n---\nOar\n").as_deref(), Some("---\npage_id: 0bad\n---\nOar\n"));
        for other in ["Oar\n---\n", "---\r\ntype: insight\r\n---\r\n", "\u{feff}---\ntype: insight\n---\n"] {
            assert_eq!(made(other), None, "{other:?}");
        }
    }

    #[test]
    fn a_header_of_one_field_gets_the_dates_that_it_lacks() {
        let made = |field, content| headed(field, "Jar: 7", "2026-03-10T09:00:21Z", content).unwrap();
        let stamp = "\"2026-03-10T09:00:21Z\"";
        assert_eq!(made("title", "Oar"), format!("---\ntitle: \"Jar: 7\"\ncreated: {stamp}\nupdated: {stamp}\n---\nOar\n"));
        assert_eq!(made("created", "\n"), format!("---\ncreated: \"Jar: 7\"\nupdated: {stamp}\n---\n\n"));
    }
}
