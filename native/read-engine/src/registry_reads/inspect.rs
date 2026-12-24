//! `inspect`: one page of a registry's entries (`vocabulary.contract.inspect`).

use std::cmp::Reverse;

use serde::Deserialize;

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::Reader;

use super::usage::{Counts, Usage};
use super::{record, Admitted, Given};

/// How many hex digits of the registry's digest a continuation holds.
const CURSOR: usize = 16;

/// What `inspect` shows of the registry. Each text is a part of the reply as the worker writes it, or none when no JSON
/// text says what the worker holds.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Listed {
    effective_digest: String,
    /// In the order of the registry.
    entries: Vec<Entry>,
    findings: Option<String>,
    save: Option<String>,
    usage: Usages,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    key: String,
    active: bool,
    /// None also for a row that the adapter changes for its caller.
    row: Option<String>,
}

/// How the entries are counted. The worker counts them in a way that the port does not have when there is neither.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Usages {
    /// Why the registry has no counts.
    uncounted: Option<String>,
    counted: Option<Usage>,
}

pub struct Asked {
    size: usize,
    offset: usize,
}

pub fn asked(given: &Given, limits: (i64, i64), listed: &Listed) -> Result<Asked, Reason> {
    given.only(&["limit", "continuation"])?;
    let size = given.value("limit")?.as_i64().filter(|size| (limits.0..=limits.1).contains(size));
    let offset = match given.value("continuation")? {
        serde_json::Value::Null => 0,
        // Python names a continuation of another registry, and one that is none, as an error.
        sent => sent.as_str().and_then(|sent| offset(sent, listed.cursor()?)).ok_or(Reason::ArgsUnported)?,
    };
    Ok(Asked { size: size.and_then(|size| usize::try_from(size).ok()).ok_or(Reason::ArgsUnported)?, offset })
}

/// Where the page starts that a continuation of this registry asks for (`contract._CONTINUATION_RE`).
fn offset(sent: &str, cursor: &str) -> Option<usize> {
    let digits = sent.strip_prefix("v1:")?.strip_prefix(cursor)?.strip_prefix(':')?;
    let plain = (1..=6).contains(&digits.len()) && digits.bytes().all(|digit| digit.is_ascii_digit());
    if plain { digits.parse().ok() } else { None }
}

impl Listed {
    fn cursor(&self) -> Option<&str> {
        self.effective_digest.get(..CURSOR)
    }
}

/// A part of the reply from the text that the worker wrote.
fn part(text: &Option<String>) -> Result<J, Reason> {
    text.as_deref().and_then(J::from_compact).ok_or(Reason::PageUnported)
}

pub fn serve(reader: &Reader, admitted: &Admitted, asked: &Asked) -> Result<(J, Vec<Record>), Reason> {
    let registry = &admitted.registry;
    let listed = registry.listed.as_ref().ok_or(Reason::NotPorted)?;
    let cursor = listed.cursor().ok_or(Reason::BadFrame)?;
    let mut ordered: Vec<&Entry> = listed.entries.iter().collect();
    // What was counted, or why nothing was. Without counts the entries stay in the order of the registry.
    let (counts, told) = match &listed.usage {
        Usages { counted: Some(usage), uncounted: None } => {
            let known = listed.entries.iter().map(|entry| entry.key.as_str()).collect();
            let counts = usage.read(reader, &admitted.derived, &known)?;
            ordered.sort_by_key(|entry| (!entry.active, Reverse(counts.of(&entry.key)), &entry.key));
            (Some(counts), ("count_source", J::str(&usage.source)))
        }
        Usages { counted: None, uncounted: Some(reason) } => (None, ("reason", J::str(reason))),
        _ => return Err(Reason::NotPorted),
    };
    let page = ordered.iter().skip(asked.offset).take(asked.size);
    let rows = page.map(|entry| row(entry, counts.as_ref())).collect::<Result<Vec<J>, Reason>>()?;
    let following = asked.offset + rows.len();
    let continuation =
        if following < ordered.len() { J::str(format!("v1:{cursor}:{following}")) } else { J::Null };
    let reply = J::obj([
        ("subject", J::str(&registry.subject)),
        ("content_hash", J::str(&registry.content_hash)),
        ("effective_digest", J::str(&listed.effective_digest)),
        ("total", J::Int(ordered.len() as i64)),
        ("returned", J::Int(rows.len() as i64)),
        ("counts", J::str(if counts.is_some() { "available" } else { "unavailable" })),
        ("entries", J::Arr(rows)),
        ("findings", part(&listed.findings)?),
        ("save", part(&listed.save)?),
        ("continuation", continuation),
        told,
    ]);
    let mut records: Vec<Record> = admitted.overlay_record(reader, &reply)?.into_iter().collect();
    // The counts and the order of the entries tell of every page that was counted, also of those of another page of entries.
    for page in counts.iter().flat_map(|counts| &counts.pages) {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        records.push(record(reader, page, None)?);
    }
    Ok((reply, records))
}

/// An entry as the reply shows it: its own fields, and then its count.
fn row(entry: &Entry, counts: Option<&Counts>) -> Result<J, Reason> {
    let J::Obj(mut fields) = part(&entry.row)? else { return Err(Reason::BadFrame) };
    fields.extend(counts.map(|counts| ("count".to_owned(), J::Int(counts.of(&entry.key)))));
    Ok(J::Obj(fields))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_continuation_of_this_registry_names_a_page() {
        let cursor = "0123456789abcdef";
        assert_eq!(offset("v1:0123456789abcdef:20", cursor), Some(20));
        assert_eq!(offset("v1:0123456789abcdef:000999", cursor), Some(999));
        for other in ["", "v1", "v1:0123456789abcdef:", "v1:0123456789abcdee:20", "v1:0123456789abcdef:1234567",
                      "v2:0123456789abcdef:20", "v1:0123456789abcdef:+2", "v1:0123456789abcdef:20\n",
                      "v1:0123456789abcdef:\u{662}", "v1:0123456789abcdef:20:0123456789abcdef"] {
            assert_eq!(offset(other, cursor), None, "{other}");
        }
    }
}
