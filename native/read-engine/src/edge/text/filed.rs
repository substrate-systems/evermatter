//! The page of a file that a caller keeps as it is: that of a kept text (`original`), with what it says of the file.
//!
//! Python's writer gives the same bytes (`add._render_source`, `add._describe_artifact`).

use super::original::Original;
use super::recap::{block, scalar};
use super::Body;

/// The file beside the page.
pub struct File<'a> {
    /// The name that it was uploaded under.
    pub name: &'a str,
    /// Its path in the vault.
    pub path: &'a str,
    pub sha256: &'a str,
    pub size: u64,
    pub content_type: Option<&'a str>,
    /// Its media kind. A later worker reads the text of a file that has one.
    pub media: Option<&'a str>,
    pub preview_requested_sha256: Option<&'a str>,
}

impl File<'_> {
    /// What the page says in place of a text.
    pub fn described(&self) -> String {
        format!("- Original filename: `{}`\n- SHA-256: `{}`\n- Bytes: {}", self.name, self.sha256, self.size)
    }

    /// The page. What `original` keeps as its text is `described`.
    pub fn page(&self, original: &Original) -> Option<Body> {
        let mut page = String::from_utf8(original.page()?.0).ok()?;
        // Each line before these is one field on a line of its own, so the first match is the header's.
        let mut before = format!("\ncaptured: {}\n", original.captured);
        if let Some(form) = original.form {
            before.push_str(&format!("document_form: {form}\n"));
        }
        let at = page.find(&before)? + before.len();
        let mut lines = Vec::new();
        lines.extend(self.media.map(|media| format!("media_type: {media}")));
        lines.push(format!("evidence_file: {}", block(self.path)?));
        lines.extend(self.media.map(|_| "extracted_by: pending".to_owned()));
        lines.push(format!("original_filename: {}", scalar(self.name)?));
        if let Some(content_type) = self.content_type {
            lines.push(format!("original_content_type: {}", scalar(content_type)?));
        }
        lines.extend([format!("binary_sha256: {}", self.sha256), format!("binary_size: {}\n", self.size)]);
        page.insert_str(at, &lines.join("\n"));
        if let Some(digest) = self.preview_requested_sha256 {
            let header_end = page.strip_prefix("---\n")?.find("\n---\n")? + "---\n".len();
            page.insert_str(header_end, &format!("\npreview_requested_sha256: \"{digest}\""));
        }
        Some(Body(page.into_bytes()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FILE: File = File {
        name: "Buoys: a.csv",
        path: "Kept/buoys.csv",
        sha256: "00ff",
        size: 0,
        content_type: None,
        media: None,
        preview_requested_sha256: None,
    };

    fn page(file: &File, form: Option<&str>, url: Option<&str>) -> String {
        let original = Original {
            id: ("own_id", "1"),
            title: "Buoy count",
            kind: "leaflet",
            domain: None,
            projects: &[],
            captured: "2026-03-10T09:00:21Z",
            form,
            url,
            tags: &[],
            why: None,
            text: &file.described(),
        };
        String::from_utf8(file.page(&original).unwrap().bytes().to_vec()).unwrap()
    }

    #[test]
    fn the_lines_of_a_file_stand_after_the_form_and_before_the_address() {
        let text = File { content_type: Some("text/plain"), media: Some("text"), ..FILE };
        let shown = "captured: 2026-03-10T09:00:21Z\ndocument_form: leaf\nmedia_type: text\nevidence_file: Kept/buoys.csv\n\
                     extracted_by: pending\noriginal_filename: \"Buoys: a.csv\"\noriginal_content_type: text/plain\n\
                     binary_sha256: 00ff\nbinary_size: 0\nurl: \"https://a.invalid/b\"\ntags: []\n";
        let made = page(&text, Some("leaf"), Some("https://a.invalid/b"));
        assert!(made.contains(shown), "{made}");
    }

    #[test]
    fn preview_demand_is_the_last_field_of_a_filed_source() {
        let photo = File { media: Some("image"), preview_requested_sha256: Some("00ff"), ..FILE };
        let made = page(&photo, Some("leaf"), Some("https://a.invalid/b"));
        assert!(made.contains("ingested_into: []\npreview_requested_sha256: \"00ff\"\n---\n"), "{made}");
    }

    #[test]
    fn a_file_that_nobody_reads_later_says_nothing_of_its_text() {
        let made = page(&FILE, None, None);
        let shown = "captured: 2026-03-10T09:00:21Z\nevidence_file: Kept/buoys.csv\noriginal_filename: \"Buoys: a.csv\"\n\
                     binary_sha256: 00ff\nbinary_size: 0\ntags: []\n";
        assert!(made.contains(shown), "{made}");
        assert!(made.ends_with("## Capture\n\n- Original filename: `Buoys: a.csv`\n- SHA-256: `00ff`\n- Bytes: 0\n"), "{made}");
    }
}
