//! One page of the list of pages whose name does not follow their title, as `name_drift.listing` writes it.

use std::collections::BTreeMap;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use super::names::leaf;
use super::scan::{Page, State};
use crate::derive::unicode::is_space;
use crate::json::J;
use crate::protocol::Reason::{self, NameUnresolved, StoreError};
use crate::protocol::Record;

/// How a row names its page (`review_state.refs_for_paths`), each as the start of the reference.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Refs {
    /// The folder of the Sources, from the vault root.
    sources: String,
    source: String,
    vault: String,
}

/// What the caller asks for.
#[derive(Debug, PartialEq, Eq)]
pub struct Asked {
    pub cursor: Option<String>,
    pub limit: usize,
}

/// The reply to `asked`, where `next_batch` is the call that renames the next pages, and `memory` starts a reference to
/// a page by its id.
pub fn reply(
    store: &Connection, found: &[Page], asked: &Asked, next_batch: Option<&str>, refs: &Refs, memory: &str,
) -> Result<J, Reason> {
    let count = |state: State| found.iter().filter(|page| page.state == state).count();
    let [drifted, untitled, refused] = [State::Drifted, State::Untitled, State::Refused].map(count);
    let mut codes: BTreeMap<&str, i64> = BTreeMap::new();
    for page in found.iter().filter(|page| page.state == State::Refused) {
        *codes.entry(&page.code).or_default() += 1;
    }
    let outcome = if found.is_empty() {
        "Every page's file name follows its title.".to_owned()
    } else {
        summary(drifted, untitled, refused, &codes)
    };
    let start = asked.cursor.as_ref().map_or(0, |cursor| found.partition_point(|page| page.path <= *cursor));
    let rows = &found[start..];
    let shown = &rows[..rows.len().min(asked.limit)];
    let pages = shown.iter().map(|page| Ok(row(page, refs.of(store, memory, &page.path)?)));
    let mut reply = vec![
        ("outcome", J::Str(outcome)),
        ("complete", J::Bool(true)),
        ("total_drifted", J::Int(drifted as i64)),
        ("no_usable_title", J::Int(untitled as i64)),
        ("refused", J::Int(refused as i64)),
        ("refused_codes", J::obj(codes.iter().map(|(code, count)| (*code, J::Int(*count))))),
        ("pages", J::Arr(pages.collect::<Result<_, Reason>>()?)),
    ];
    if let Some(call) = next_batch.filter(|_| drifted > 0) {
        reply.push(("rename_next_batch", J::str(call)));
    }
    if let Some(last) = shown.last().filter(|_| rows.len() > shown.len()) {
        reply.push(("next_cursor", J::str(&last.path)));
    }
    Ok(J::obj(reply))
}

fn row(page: &Page, reference: String) -> J {
    let state = match page.state {
        State::Drifted => "drifted",
        State::Untitled => "no_usable_title",
        State::Refused => "refused",
    };
    let mut row = vec![
        ("ref", J::Str(reference)),
        ("state", J::str(state)),
        ("title", J::str(&page.title)),
        ("current_name", J::str(leaf(&page.path))),
    ];
    if page.state == State::Drifted {
        row.push(("planned_name", J::str(&page.planned)));
    }
    if !page.code.is_empty() {
        row.push(("code", J::str(&page.code)));
    }
    J::obj(row)
}

/// `name_drift._summary`.
pub fn summary(drifted: usize, untitled: usize, refused: usize, codes: &BTreeMap<&str, i64>) -> String {
    let mut text = match drifted {
        1 => "1 page has a file name that no longer follows its title.".to_owned(),
        _ => format!("{drifted} pages have file names that no longer follow their titles."),
    };
    match untitled {
        0 => {}
        1 => text.push_str(" 1 more has no usable title and is left as it is."),
        _ => text.push_str(&format!(" {untitled} more have no usable title and are left as they are.")),
    }
    let by_code = codes.iter().map(|(code, count)| format!("{code} {count}")).collect::<Vec<_>>().join(", ");
    match refused {
        0 => {}
        1 => text.push_str(&format!(" 1 more cannot be renamed now and is left as it is ({by_code}).")),
        _ => text.push_str(&format!(" {refused} more cannot be renamed now and are left as they are ({by_code}).")),
    }
    text
}

impl Refs {
    /// The reference by the id of the page, or by its path where it has no valid one.
    fn of(&self, store: &Connection, memory: &str, path: &str) -> Result<String, Reason> {
        // Python reads such a path in another spelling.
        if path.contains('\\') || path.starts_with(|c| is_space(c) || c == '/') {
            return Err(NameUnresolved);
        }
        let known = "SELECT exomem_id, (SELECT count(*) FROM identities o WHERE o.status = 'valid' AND \
                     o.exomem_id = i.exomem_id) FROM identities i WHERE path = ? AND status = 'valid' AND exomem_id IS NOT NULL";
        let held: Option<(String, i64)> = store
            .prepare_cached(known)
            .and_then(|mut known| known.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))).optional())
            .map_err(|_| StoreError)?;
        match held {
            Some((id, 1)) => Ok(format!("{memory}{id}")),
            // Python looks which of the pages with one id the caller may see.
            Some(_) => Err(NameUnresolved),
            None if path.starts_with(&self.sources) => {
                let name = if path.to_lowercase().ends_with(".md") { &path[..path.len() - 3] } else { path };
                Ok(format!("{}{}", self.source, quoted(name)))
            }
            None => Ok(format!("{}{}", self.vault, quoted(path))),
        }
    }
}

/// `urllib.parse.quote(path, safe="/-._~")`.
fn quoted(path: &str) -> String {
    let mut out = String::with_capacity(path.len());
    for byte in path.bytes() {
        match byte {
            b'/' | b'-' | b'.' | b'_' | b'~' => out.push(byte.into()),
            _ if byte.is_ascii_alphanumeric() => out.push(byte.into()),
            _ => out.push_str(&format!("%{byte:02X}")),
        }
    }
    out
}

/// One record for each page that the reply names or only counts, so that the door can take the reply back.
pub fn records(found: &[Page]) -> Vec<Record> {
    let record = |page: &Page| Record {
        path: page.path.clone(),
        unit: page.path.clone(),
        revision: page.revision,
        fragment: String::new(),
        whole: false,
    };
    found.iter().map(record).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a plural of one, a part that says nothing of zero pages, and codes out of order.
    #[test]
    fn the_sentence_counts_each_kind_of_page() {
        let codes = BTreeMap::from([("B", 1), ("A", 2)]);
        for (counts, text) in [
            ((1, 0, 0), "1 page has a file name that no longer follows its title."),
            ((0, 1, 0), "0 pages have file names that no longer follow their titles. 1 more has no usable title and is left as it is."),
            ((2, 3, 1), "2 pages have file names that no longer follow their titles. 3 more have no usable title and are left as they \
                         are. 1 more cannot be renamed now and is left as it is (A 2, B 1)."),
            ((1, 0, 3), "1 page has a file name that no longer follows its title. 3 more cannot be renamed now and are left as they are \
                         (A 2, B 1)."),
        ] {
            assert_eq!(summary(counts.0, counts.1, counts.2, &codes), text);
        }
    }

    #[test]
    fn a_path_is_quoted_by_its_bytes() {
        assert_eq!(quoted("Tools/a_b~c-d.e (é).md"), "Tools/a_b~c-d.e%20%28%C3%A9%29.md");
    }
}
