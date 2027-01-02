//! The header of a page whose place another one took (`replace._mark_superseded`).
//!
//! This is another rule than that of an edit: a field changes on its own line, wherever that stands, and all behind its
//! colon goes. A field that is missing comes in at the end. The parser judges each change (`replace._set_line`).

use super::note::link_value;
use super::Body;
use crate::derive::parse;
use crate::derive::unicode::is_space;
use crate::derive::value::V;

/// The fence above a header, and the one below it.
const FENCE: &str = "---\n";
/// What a page says once another one has its place.
const REPLACED: &str = "superseded";
/// The field that names the page that has it now.
const SUCCESSOR: &str = "superseded_by";

/// The page `stored`, replaced at `second` by the page that the link text `successor` leads to. None for a page without a
/// header that the strict reading takes, for one that names a successor already, for one with other line ends than line
/// feeds, and for one with a field that takes more than its line ([`stated`]).
///
/// The old values of two fields go with no history entry, as Python lets them go (`save::plan::Write::Superseded`).
pub fn marked(stored: &str, successor: &str, second: &str) -> Option<Body> {
    let header = parse::split(stored).header?;
    let body = stored.strip_prefix(FENCE)?.strip_prefix(header)?.strip_prefix('\n')?.strip_prefix(FENCE)?;
    if stored.contains('\r') || place(&fields(header)?, SUCCESSOR).is_some() {
        return None;
    }
    let header = stated(&stated(header, "status", REPLACED)?, "updated", second)?;
    let header = header.trim_end_matches(is_space);
    Some(Body(format!("{FENCE}{header}\n{SUCCESSOR}:\n  - {}\n{FENCE}{body}", link_value(successor)?).into_bytes()))
}

/// The header whose first line of `field` says `value`, or that has this line at its end. None when that changes another
/// field, or when the field stands there without a line of its own: Python then takes the whole entry out, or refuses.
fn stated(header: &str, field: &str, value: &str) -> Option<String> {
    let line = format!("{field}: {value}");
    let mut expected = fields(header)?;
    let said = fields(&line)?.pop()?;
    let held = place(&expected, field);
    let changed = match (line_of(header, field), held) {
        (Some((from, to)), _) => format!("{}{line}{}", &header[..from], &header[to..]),
        (None, None) => format!("{}\n{line}", header.trim_end_matches(is_space)),
        (None, Some(_)) => return None,
    };
    match held {
        Some(at) => expected[at] = said,
        None => expected.push(said),
    }
    (fields(&changed)? == expected).then_some(changed)
}

/// The fields of a header in their order. None where the strict reading refuses it.
fn fields(header: &str) -> Option<Vec<(V, V)>> {
    let page = format!("{FENCE}{header}\n{FENCE}");
    let (fields, _) = parse::strict_fields(&page).ok()??;
    match fields {
        V::Map(fields) => Some(fields),
        _ => None,
    }
}

fn place(fields: &[(V, V)], field: &str) -> Option<usize> {
    fields.iter().position(|(name, _)| name.as_str() == Some(field))
}

/// Where the first line that starts with `field` and a colon begins and ends. The name may have quotes round it, and
/// blanks behind it.
fn line_of(header: &str, field: &str) -> Option<(usize, usize)> {
    let is_named = |line: &str, quote: &str| {
        let rest = line.strip_prefix(quote).and_then(|line| line.strip_prefix(field)?.strip_prefix(quote));
        rest.is_some_and(|rest| rest.trim_start_matches([' ', '\t']).starts_with(':'))
    };
    let mut from = 0;
    for line in header.split('\n') {
        if ["", "'", "\""].iter().any(|quote| is_named(line, quote)) {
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
            ("updated:\nstatus:\ntags: []", format!("updated: {AT}\nstatus: superseded\ntags: []")),
            ("tags: []\n\n", format!("tags: []\nstatus: superseded\nupdated: {AT}")),
            ("status : a\n'updated': b\ntags: []", format!("status: superseded\nupdated: {AT}\ntags: []")),
            ("note:\n  status: b", format!("note:\n  status: b\nstatus: superseded\nupdated: {AT}")),
        ] {
            assert_eq!(header(old), Some(new), "{old}");
        }
    }

    /// A line that is changed alone would take the value of another field along, or leave a second status. Python takes
    /// the entry out or refuses, and it extends the list of a page that has one, all by rules of its own.
    #[test]
    fn a_page_in_another_form_is_given_back() {
        for old in [
            "superseded_by:\nstatus: active", "updated:\nstatus:\nstatus: active", "status: &at active\nkept: *at",
            "status: >\n  active\ntags: []", "? status\n: active", "{status: active}", "status : a\n  status: b",
            "kept: &at {status: active}\n<<: *at",
        ] {
            assert_eq!(header(old), None, "{old}");
        }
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
