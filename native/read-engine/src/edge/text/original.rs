//! The page of a text that a caller keeps as it is.
//!
//! Python's writer gives the same bytes (`add._render_source`).

use super::note::list;
use super::recap::scalar;
use super::Body;
use crate::derive::text::lines;
use crate::derive::unicode::strip;

/// One kept text and what its page says of it.
pub struct Original<'a> {
    /// The header field that holds the page's id, and the id.
    pub id: (&'a str, &'a str),
    /// Without blanks at its ends.
    pub title: &'a str,
    pub kind: &'a str,
    pub domain: Option<&'a str>,
    pub projects: &'a [String],
    /// The time to the second, such as `2026-03-10T09:00:21Z`.
    pub captured: &'a str,
    pub form: Option<&'a str>,
    pub url: Option<&'a str>,
    pub tags: &'a [String],
    pub why: Option<&'a str>,
    /// As the caller sent it. The page has it without the blanks at its ends.
    pub text: &'a str,
}

impl Original<'_> {
    pub fn page(&self) -> Option<Body> {
        let mut page = vec![
            "---".to_owned(),
            "type: source".to_owned(),
            format!("{}: {}", self.id.0, self.id.1),
            format!("title: {}", scalar(self.title)?),
            format!("source_type: {}", self.kind),
        ];
        if let Some(domain) = self.domain {
            page.extend([format!("domain: {domain}"), list("topics", &[domain.to_owned()])?]);
        }
        if !self.projects.is_empty() {
            page.push(list("projects", self.projects)?);
        }
        page.push(format!("captured: {}", self.captured));
        page.extend(self.form.map(|form| format!("document_form: {form}")));
        if let Some(url) = self.url {
            page.push(format!("url: {}", scalar(url)?));
        }
        page.extend([list("tags", self.tags)?, "ingested_into: []".to_owned(), "---".to_owned(), String::new()]);
        page.extend([format!("# {}", self.title), String::new()]);
        if let Some(why) = self.why.map(strip).filter(|why| !why.is_empty()) {
            page.extend(lines(why).iter().map(|line| format!("> {}", line.body)));
            page.push(String::new());
        }
        page.extend(["## Capture".to_owned(), String::new(), strip(self.text).to_owned(), String::new()]);
        Some(Body(page.join("\n").into_bytes()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const BARE: Original = Original {
        id: ("own_id", "1"),
        title: "Rope: price",
        kind: "leaflet",
        domain: None,
        projects: &[],
        captured: "2026-03-10T09:00:21Z",
        form: None,
        url: None,
        tags: &[],
        why: None,
        text: "\u{1f}\n---\r\n# Head\n\u{85}",
    };

    fn text(original: &Original) -> String {
        String::from_utf8(original.page().unwrap().bytes().to_vec()).unwrap()
    }

    /// Python writes the empty list of tags, and leaves out every other field that has no value.
    #[test]
    fn a_field_without_a_value_is_left_out_but_for_the_tags() {
        let page = "---\ntype: source\nown_id: 1\ntitle: \"Rope: price\"\nsource_type: leaflet\n\
                    captured: 2026-03-10T09:00:21Z\ntags: []\ningested_into: []\n---\n\n# Rope: price\n\n\
                    ## Capture\n\n---\r\n# Head\n";
        assert_eq!(text(&BARE), page);
        assert_eq!(text(&Original { why: Some(" \n"), ..BARE }), page);
    }

    #[test]
    fn the_fields_stand_in_the_order_of_pythons_writer() {
        let named = ["pier".to_owned(), "2024".to_owned()];
        let full = Original {
            domain: Some("tides"),
            projects: &named,
            form: Some("leaf"),
            url: Some("https://a.invalid/b"),
            tags: &named[1..],
            why: Some(" One\n\n two "),
            text: "Kept",
            ..BARE
        };
        let page = "source_type: leaflet\ndomain: tides\ntopics: [tides]\nprojects: [pier, \"2024\"]\n\
                    captured: 2026-03-10T09:00:21Z\ndocument_form: leaf\nurl: \"https://a.invalid/b\"\n\
                    tags: [\"2024\"]\ningested_into: []\n---\n\n# Rope: price\n\n> One\n> \n>  two\n\n## Capture\n\nKept\n";
        assert_eq!(text(&full).split_once("price\"\n").unwrap().1, page);
    }
}
