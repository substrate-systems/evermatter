//! The header of a page whose place another one took (`replace._mark_superseded`).
//!
//! This is another rule than that of an edit: a field changes on its own line, wherever that stands, only the first one
//! does, and all behind its colon goes. A field that is missing comes in at the end.

use super::note::link_value;
use super::Body;
use crate::derive::parse;
use crate::derive::unicode::is_space;

/// The fence above a header, and the one below it.
const FENCE: &str = "---\n";
/// What a page says once another one has its place.
const REPLACED: &str = "superseded";
/// The field that names the page that has it now.
const SUCCESSOR: &str = "superseded_by";

/// The page `stored`, replaced at `second` by the page that the link text `successor` leads to. None for a page without a
/// header, for one that names a successor already, and for one with other line ends than line feeds.
///
/// The old values of two fields go with no history entry, as Python lets them go (`save::plan::Write::Superseded`).
pub fn marked(stored: &str, successor: &str, second: &str) -> Option<Body> {
    let header = parse::split(stored).header?;
    let body = stored.strip_prefix(FENCE)?.strip_prefix(header)?.strip_prefix('\n')?.strip_prefix(FENCE)?;
    if stored.contains('\r') || line_of(header, SUCCESSOR).is_some() {
        return None;
    }
    let header = stated(&stated(header, "status", REPLACED), "updated", second);
    let header = header.trim_end_matches(is_space);
    Some(Body(format!("{FENCE}{header}\n{SUCCESSOR}:\n  - {}\n{FENCE}{body}", link_value(successor)?).into_bytes()))
}

/// The header whose first line of `field` says `value`, or that has this line at its end.
fn stated(header: &str, field: &str, value: &str) -> String {
    match line_of(header, field) {
        Some((from, to)) => format!("{}{field}: {value}{}", &header[..from], &header[to..]),
        None => format!("{}\n{field}: {value}", header.trim_end_matches(is_space)),
    }
}

/// Where the first line that starts with `field` and a colon begins and ends.
fn line_of(header: &str, field: &str) -> Option<(usize, usize)> {
    let mut from = 0;
    for line in header.split('\n') {
        if line.strip_prefix(field).is_some_and(|rest| rest.starts_with(':')) {
            return Some((from, from + line.len()));
        }
        from += line.len() + 1;
    }
    None
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use serde_json::{json, Value};

    use super::*;
    use crate::edge::text::note::New;
    use crate::edge::text::sensitivity::Classes;

    const AT: &str = "2026-03-10T09:00:24Z";

    fn text(body: Body) -> String {
        String::from_utf8(body.bytes().to_vec()).expect("a page is text")
    }

    fn header(old: &str) -> Option<String> {
        let page = text(marked(&format!("---\n{old}\n---\n\n# Bell rope\n"), "Insights/Bell chain", AT)?);
        let named = "\nsuperseded_by:\n  - \"[[Insights/Bell chain]]\"\n---\n\n# Bell rope\n";
        Some(page.strip_prefix("---\n")?.strip_suffix(named)?.to_owned())
    }

    /// A page that keeps its old status stays among the current ones, beside the page that has its place.
    #[test]
    fn the_first_line_of_a_field_changes_and_a_missing_one_comes_last() {
        for (old, new) in [
            ("status: active # so\nupdated: 2026-01-01\ntags: []", format!("status: superseded\nupdated: {AT}\ntags: []")),
            ("updated:\nstatus:\nstatus: active", format!("updated: {AT}\nstatus: superseded\nstatus: active")),
            ("tags: []\n\n", format!("tags: []\nstatus: superseded\nupdated: {AT}")),
            ("status : a\n  status: b", format!("status : a\n  status: b\nstatus: superseded\nupdated: {AT}")),
        ] {
            assert_eq!(header(old), Some(new), "{old}");
        }
    }

    /// Python extends the list of a page that has one, by rules of its own.
    #[test]
    fn a_page_in_another_form_is_given_back() {
        assert_eq!(header("superseded_by:\nstatus: active"), None);
        for other in ["# Bell rope\n", "---\ntags: []\n", "---\r\ntags: []\r\n---\r\n", "---\ntags: []\n---\na\r\n"] {
            assert_eq!(marked(other, "Insights/Bell chain", AT), None, "{other}");
        }
    }

    /// The file of pages.
    const PAGES: &str = "EVERMATTER_NOTE_SUPERSEDED";

    #[test]
    #[ignore = "native/test_note_supersede.py gives the pages and runs it"]
    fn write_the_headers() {
        let file = PathBuf::from(std::env::var_os(PAGES).expect("the file of pages"));
        let given: Value = serde_json::from_slice(&std::fs::read(&file).expect("the pages")).expect("the pages are JSON");
        let said = |value: &Value| value.as_str().expect("a text").to_owned();
        let all = |name: &str| given[name].as_array().expect("a list").iter().map(said).collect::<Vec<_>>();
        let (link, at) = (said(&given["link"]), said(&given["at"]));
        let older = all("pages").iter().map(|page| marked(page, &link, &at).map(text)).collect::<Vec<_>>();
        let newer = all("tags").into_iter().map(|tag| {
            let page = |supersedes| {
                let (id, tags) = (("evermatter_id", "00000000-0000-4000-8000-000000000001"), std::slice::from_ref(&tag));
                New {
                    note_type: "insight", id, title: "Bell chain", top: &[], classes: Classes { field: "sensitivity", names: &[] },
                    project: None, status: "active", made: &at, lead: &[], sources: &[], projects: &[], filed: None, tail: &[], tags,
                    supersedes, content: "Hang a chain.\n\n---\n\nsupersedes: nothing",
                }
                .page()
                .map(text)
            };
            json!([page(None), page(Some(&link))])
        });
        let made = json!({"older": older, "newer": newer.collect::<Vec<_>>()});
        std::fs::write(file.with_extension("made"), made.to_string()).expect("the answer");
    }
}
