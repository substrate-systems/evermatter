//! A page that gains text at its end (`append_to_file.append_to_file`).

use super::Body;

/// What an append makes of a page, and how many bytes the page gains, the joint included.
pub struct Appended {
    pub body: Body,
    pub bytes: usize,
}

/// The page `stored` with `text` below it. The text takes the page's line ends (`vault.document_newline`), and one of
/// them joins the two where the page does not end with a line feed.
pub fn appended(stored: &str, text: &str) -> Appended {
    let newline = if stored.contains("\r\n") { "\r\n" } else { "\n" };
    let text = text.replace("\r\n", "\n").replace('\n', newline);
    let joint = if stored.is_empty() || stored.ends_with('\n') { "" } else { newline };
    let body = [stored, joint, &text].concat();
    Appended { bytes: body.len() - stored.len(), body: Body(body.into_bytes()) }
}

/// Python's `f"{number:,}"`.
pub fn grouped(number: usize) -> String {
    let digits = number.to_string();
    let mut out = String::new();
    for (at, digit) in digits.chars().enumerate() {
        if at > 0 && (digits.len() - at).is_multiple_of(3) {
            out.push(',');
        }
        out.push(digit);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn made(stored: &str, text: &str) -> (String, usize) {
        let made = appended(stored, text);
        (String::from_utf8(made.body.0).unwrap(), made.bytes)
    }

    /// Catches a joint that is missing, doubled or not counted, and characters counted for bytes.
    #[test]
    fn a_text_goes_below_the_page() {
        assert_eq!(made("Quay.\n", "Oar"), ("Quay.\nOar".to_owned(), 3));
        assert_eq!(made("Quay.", "Öl 🛶\r\n"), ("Quay.\nÖl 🛶\n".to_owned(), 10));
        assert_eq!(made("Quay.\n", "\n\nOar\n"), ("Quay.\n\n\nOar\n".to_owned(), 6));
        assert_eq!(made("Quay.", ""), ("Quay.\n".to_owned(), 1));
        assert_eq!(made("Quay.\r\nBay.", "Oar\nRope\r\n"), ("Quay.\r\nBay.\r\nOar\r\nRope\r\n".to_owned(), 13));
        assert_eq!(made("Quay.\r\nBay.\n", "Oar"), ("Quay.\r\nBay.\nOar".to_owned(), 3));
    }

    #[test]
    fn thousands_have_commas_between_them() {
        let shown = [0, 999, 1_000, 12_345, 123_456, 1_234_567].map(grouped);
        assert_eq!(shown, ["0", "999", "1,000", "12,345", "123,456", "1,234,567"]);
    }
}
