//! The history of a page (`part: history`): what the log says of each change, and the versions that were kept.
//!
//! Python reads the log in `vault.read_log_entries` and the versions in `compiled_history.read`. A kept version may
//! leave only under rules that need Python: its own text and place, each page that it links to, and the search for
//! secrets. So the door asks Python's own rule about every version that this port shows
//! (`compiled_history.shown_admitted`), and the worker answers when one may not leave.
//!
//! The port leaves out one kind by itself. Where the vault needs the index of names to release a link, Python never has
//! that index in store mode, so it leaves out each version with a link that names its page by a title.

use rusqlite::OptionalExtension;
use serde::Deserialize;

use super::{py_strip, Reader};
use crate::fold;
use crate::json::J;
use crate::links;
use crate::protocol::Reason;
use crate::sha256;

/// The `history` part of a page read's state. Null in the frame of any other read.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Rules {
    /// The log of the vault's changes.
    log: String,
    /// `compiled_history.history_root`: the folder that holds a folder of versions for each page.
    kept: String,
    /// `record_history.PAGE_DEFAULT`: how many versions one read shows.
    page: usize,
    /// `compiled_history.ENTRY_VERSION`.
    entry_version: i64,
    /// `compiled_history.FOLD_OPERATION`: a version of a recap, which Python binds to its page by another rule.
    fold: String,
    /// `egress.name_lookup_required`: whether a link by a title needs the index of names.
    names_closed: bool,
}

/// `history`: the log's entries for the page at `path`, whose title there is its path without the managed root.
pub(super) fn logged(reader: &Reader, rules: &Rules, path: &str) -> Result<J, Reason> {
    let log: Option<Vec<u8>> = reader
        .conn
        .query_row("SELECT body FROM store_pages WHERE path = ?", [&rules.log], |row| row.get(0))
        .optional()
        .map_err(reader.fail(Reason::StoreError))?;
    let log = String::from_utf8(log.unwrap_or_default()).map_err(|_| Reason::PageUnported)?;
    let title = path.strip_suffix(".md").unwrap_or(path);
    let title = title.strip_prefix(&reader.state.vault.managed_prefix).unwrap_or(title);
    Ok(J::Arr(entries(&log, title)?))
}

pub(crate) fn entries(log: &str, title: &str) -> Result<Vec<J>, Reason> {
    // As Python opens a text file.
    let log = log.replace("\r\n", "\n").replace('\r', "\n");
    let entry = |(date, operation, from): (&str, &str, usize), to: usize| {
        J::obj([
            ("date", J::str(date)),
            ("op", J::str(operation)),
            ("summary", J::str(py_strip(&log[from..to]))),
        ])
    };
    let mut found = Vec::new();
    // The page's entry that the next lines belong to, and where its text starts.
    let mut open: Option<(&str, &str, usize)> = None;
    let mut at = 0;
    for line in log.split('\n') {
        if let Some((date, operation, named)) = first_line(line)? {
            found.extend(open.take().map(|held| entry(held, at)));
            if py_strip(named) == title {
                open = Some((date, operation, at + line.len()));
            }
        }
        at += line.len() + 1;
    }
    found.extend(open.map(|held| entry(held, log.len())));
    Ok(found)
}

/// The date, the operation and the page of an entry's first line (`vault._LOG_ENTRY_HEADER_RE`).
fn first_line(line: &str) -> Result<Option<(&str, &str, &str)>, Reason> {
    let Some((date, rest)) = line.strip_prefix("## [").and_then(|rest| rest.split_once("] ")) else {
        return Ok(None);
    };
    let Some((operation, named)) = rest.split_once(" | ") else {
        return Ok(None);
    };
    let worded = !operation.is_empty() && !operation.contains(fold::is_space) && !named.is_empty();
    Ok((worded && dated(date)?).then_some((date, operation, named)))
}

fn dated(date: &str) -> Result<bool, Reason> {
    let shaped = |shape: &str| {
        date.chars().count() == shape.len()
            && date.chars().zip(shape.chars()).all(|(c, place)| if place == '0' { c.is_numeric() } else { c == place })
    };
    if !shaped("0000-00-00") && !shaped("0000-00-00T00:00:00Z") {
        return Ok(false);
    }
    // Python's `\d` takes the digits of other scripts too, but not everything that is numeric.
    if date.is_ascii() { Ok(true) } else { Err(Reason::PageUnported) }
}

/// `revision_history`: the kept versions of the page with `parent_ref`, the newest first.
pub(super) fn kept(reader: &Reader, rules: &Rules, parent_ref: &str) -> Result<J, Reason> {
    let folder = format!("{}/{}/", rules.kept, sha256::hex_digest(links::stored(parent_ref).as_bytes()));
    let mut held = reader
        .conn
        .prepare("SELECT path, body FROM store_pages WHERE path >= ?1 AND path < ?1 || ?2 ORDER BY path DESC")
        .map_err(reader.fail(Reason::StoreError))?;
    let mut rows = held.query([folder.as_str(), "\u{10ffff}"]).map_err(reader.fail(Reason::StoreError))?;
    let mut revisions = Vec::new();
    while let Some(row) = rows.next().map_err(reader.fail(Reason::StoreError))? {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        let path: String = row.get(0).map_err(reader.fail(Reason::StoreError))?;
        let Some(version) = path[folder.len()..].strip_suffix(".json").filter(|name| !name.contains('/')) else {
            continue;
        };
        let body: Vec<u8> = row.get(1).map_err(reader.fail(Reason::StoreError))?;
        revisions.extend(revision(&body, version, rules)?);
        // Python then shows the first ones, with the place where the next read goes on.
        if revisions.len() > rules.page {
            return Err(Reason::PageUnported);
        }
    }
    let mut fields = vec![
        ("parent_ref", J::str(parent_ref)),
        ("unit_ref", J::Null),
        ("status", J::str(if revisions.is_empty() { "unavailable" } else { "retained" })),
        ("coverage", J::str("unverified")),
        ("returned", J::Int(revisions.len() as i64)),
        ("truncated", J::Bool(false)),
        ("continuation", J::Null),
        ("revisions", J::Arr(revisions)),
    ];
    if rules.names_closed {
        fields.push(("lookup", J::str("unavailable")));
    }
    Ok(J::obj(fields))
}

/// One kept version as Python shows it to the vault's owner, or None for one that it leaves out.
fn revision(body: &[u8], version: &str, rules: &Rules) -> Result<Option<J>, Reason> {
    let text = std::str::from_utf8(body).map_err(|_| Reason::PageUnported)?;
    let text = text.strip_suffix('\n').unwrap_or(text);
    let entry = J::from_canonical(text).ok_or(Reason::PageUnported)?;
    if rules.names_closed && links_by_name(text) {
        return Ok(None);
    }
    let ordinary = entry.get("version") == Some(&J::Int(rules.entry_version))
        && entry.get("operation") != Some(&J::str(&rules.fold))
        && entry.get("status").is_none();
    let J::Obj(mut fields) = entry else {
        return Err(Reason::PageUnported);
    };
    if !ordinary {
        return Err(Reason::PageUnported);
    }
    for (field, value) in &mut fields {
        if field == "version" {
            *value = J::str(version);
        }
    }
    fields.push(("status".to_owned(), J::str("available")));
    Ok(Some(J::Obj(fields)))
}

/// Whether a link in the text names its page by something other than its file, as `egress.direct_text_references_verdict`
/// reads the links of a text. Any `[[` and `]]` around a run without brackets make a link.
fn links_by_name(text: &str) -> bool {
    let mut at = 0;
    text.split(['[', ']']).any(|run| {
        let (from, to) = (at, at + run.len());
        at = to + 1;
        // `egress._unwrap_reference`.
        let target = py_strip(run).split(['|', '#']).next().unwrap_or_default();
        let target = py_strip(target).trim_matches(['/', '\\']);
        // A link without a target leads into its own page.
        text[..from].ends_with("[[") && text[to..].starts_with("]]") && !target.is_empty() && !target.ends_with(".md")
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rules(names_closed: bool) -> Rules {
        serde_json::from_value(serde_json::json!({
            "log": "Knowledge Base/log.md", "kept": "Knowledge Base/_Compiled/history", "page": 20, "entry_version": 1,
            "fold": "episode_fold", "names_closed": names_closed,
        }))
        .unwrap()
    }

    fn told(log: &str, title: &str) -> Vec<(String, String, String)> {
        let word = |entry: &J, name: &str| match entry.get(name) {
            Some(J::Str(text)) => text.clone(),
            other => panic!("{name}: {other:?}"),
        };
        entries(log, title).unwrap().iter().map(|entry| (word(entry, "date"), word(entry, "op"), word(entry, "summary"))).collect()
    }

    /// Catches a reason that is told of another page, and one that runs on into the next entry.
    #[test]
    fn a_page_gets_the_entries_under_its_own_name_and_each_ends_at_the_next() {
        let log = "# Log\n\n## [2026-01-03T10:00:00Z] edit | Notes/Tides\n\nThe range was wrong.\n\n- old -> new\n\n\
                   ## [2026-01-02] edit | Notes/Tides at night\nAnother page.\n\
                   ## [2026-01-02 edit | Notes/Tides\nno entry of its own\n\
                   ## [2026-01-01] create | Notes/Tides \n";
        let of = |date: &str, operation: &str, summary: &str| (date.to_owned(), operation.to_owned(), summary.to_owned());
        assert_eq!(
            told(log, "Notes/Tides"),
            [of("2026-01-03T10:00:00Z", "edit", "The range was wrong.\n\n- old -> new"), of("2026-01-01", "create", "")]
        );
        assert_eq!(told(&log.replace('\n', "\r\n"), "Notes/Tides"), told(log, "Notes/Tides"));
        assert!(told(log, "Notes/Tide").is_empty());
    }

    #[test]
    fn a_line_is_an_entry_only_in_the_form_that_a_save_writes() {
        for line in ["## [2026-01-01] two words | A", "## [2026-01-01] edit |  ", "## [26-01-01] edit | A", "## [2026-01-01]edit | A"] {
            let named = first_line(line).unwrap().map(|(_, _, named)| py_strip(named));
            assert!(named.is_none_or(str::is_empty), "{line}");
        }
        assert_eq!(first_line("## [2026-01-01] edit | A | B"), Ok(Some(("2026-01-01", "edit", "A | B"))));
        assert_eq!(first_line("## [\u{662}026-01-01] edit | A"), Err(Reason::PageUnported));
    }

    /// Catches a version that Python withholds, and one that is lost because it links to a file.
    #[test]
    fn a_version_that_links_by_a_title_is_left_out_only_where_names_need_the_index() {
        for (text, by_name) in [
            ("no link", false),
            ("[[Tides]]", true),
            ("[[Notes/Tides|the tides]]", true),
            ("[[[Tides]]]", true),
            ("[[Notes/Tides.md#Range|the range]]", false),
            ("[[ Notes/Tides.md ]]", false),
            ("[[#Range]]", false),
            ("[[]] [Tides] [[Tides] ]", false),
            ("[[Notes/Tides.md]] and [[Tides]]", true),
        ] {
            assert_eq!(links_by_name(text), by_name, "{text}");
        }
        let kept = br#"{"operation":"edit","prior":{"source":"[[Tides]]"},"version":1}"#;
        assert_eq!(revision(kept, "v", &rules(true)), Ok(None));
        let shown = revision(kept, "v", &rules(false)).unwrap().unwrap();
        assert_eq!(
            shown.mcp_text(),
            r#"{"operation":"edit","prior":{"source":"[[Tides]]"},"version":"v","status":"available"}"#
        );
    }

    #[test]
    fn a_version_that_is_written_in_another_way_is_pythons() {
        for kept in [
            "not JSON",
            "[]",
            r#"{"operation": "edit","version":1}"#,
            r#"{"operation":"edit"}"#,
            r#"{"operation":"edit","version":2}"#,
            r#"{"operation":"edit","version":"1"}"#,
            r#"{"operation":"episode_fold","version":1}"#,
            r#"{"operation":"edit","status":"open","version":1}"#,
        ] {
            assert_eq!(revision(kept.as_bytes(), "v", &rules(false)), Err(Reason::PageUnported), "{kept}");
        }
        assert!(revision(b"{\"version\":1}\n", "v", &rules(false)).unwrap().is_some());
        assert_eq!(revision(&[0xff], "v", &rules(false)), Err(Reason::PageUnported));
    }
}
