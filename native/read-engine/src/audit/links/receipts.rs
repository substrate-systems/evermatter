//! The receipts that say which page replaced a captured Source (`source_corrections._receipt`).

use std::sync::LazyLock;

use regex::Regex;
use serde_json::Value;

use crate::audit::corpus::{Corpus, Entry};
use crate::calendar;
use crate::protocol::Reason;
use crate::read::{self, py_strip};
use crate::silence;
use crate::yaml::Y;

use super::Rules;

/// How long the reference and the reason of a correction can be (`source_corrections.SourceCorrection`).
const MOST_REASON: usize = 2048;

#[derive(Debug, PartialEq)]
pub enum Receipt {
    Absent,
    Unreadable,
    /// The id of the page that replaced the Source, and where it was.
    Read { id: String, path: String },
}

/// `memory_refs.canonical_id`.
pub fn named_id<'v>(rules: &Rules, reference: &'v str) -> Option<&'v str> {
    let id = rules.ref_prefixes.iter().find_map(|prefix| reference.strip_prefix(prefix.as_str()))?;
    read::canonical_uuid(id).then_some(id)
}

/// `memory_refs.read_identity(front).id`: none for a page whose keys hold no id or two different ones.
pub fn page_id(front: &Y, keys: &[String]) -> Result<Option<String>, Reason> {
    let mut held: Option<Option<String>> = None;
    for value in keys.iter().filter_map(|key| front.get(key)).filter(|value| **value != Y::Null) {
        let id = match value {
            Y::Str(text) => silence::identity(text).map_err(|_| Reason::PageUnported)?,
            // Python reads the digits of a number as an id too.
            Y::Int(number) if number.to_string().len() == 32 => return Err(Reason::PageUnported),
            _ => None,
        };
        match &held {
            Some(other) if *other != id => return Ok(None),
            _ => held = Some(id),
        }
    }
    Ok(held.flatten())
}

/// The path of the receipt of the Source with this id.
pub fn path_of(corpus: &Corpus, id: &str) -> Result<String, Reason> {
    let folder = corpus.reader.state.sources.corrections.as_str();
    let below = folder.strip_prefix(corpus.reader.state.vault.root.as_str()).ok_or(Reason::VaultLayout)?;
    Ok(format!("{}/{id}.json", below.trim_start_matches('/')))
}

pub fn read(corpus: &Corpus, rules: &Rules, id: &str) -> Result<Receipt, Reason> {
    let path = path_of(corpus, id)?;
    match corpus.entry(&path)? {
        Entry::Nothing => return Ok(Receipt::Absent),
        Entry::File => {}
        Entry::Folder => return Err(Reason::VaultLayout),
    }
    let raw = corpus.bytes(&path)?;
    if raw.len() as u64 > rules.receipt_bytes {
        return Err(Reason::Replaced);
    }
    parse(rules, id, &raw)
}

fn parse(rules: &Rules, id: &str, raw: &[u8]) -> Result<Receipt, Reason> {
    let Ok(receipt) = serde_json::from_slice::<Value>(raw) else {
        // Python's reader takes a little more than JSON has: other encodings, numbers that are none, half a pair.
        let text = std::str::from_utf8(raw).ok().filter(|text| !text.contains(['\u{feff}', '\0']));
        let more = |text: &str| {
            ["NaN", "Infinity", "\\u"].iter().any(|word| text.contains(word)) || text.matches(['[', '{']).count() > 100
        };
        // Bytes that are no text at all are none for Python either, but it guesses their encoding first.
        return if text.is_none_or(more) { Err(Reason::Replaced) } else { Ok(Receipt::Unreadable) };
    };
    let text = |name: &str| receipt.get(name).and_then(Value::as_str);
    let keys = ["version", "old_ref", "new_ref", "new_path", "expected_hash", "reason", "timestamp"];
    let whole = receipt.as_object().is_some_and(|entries| {
        entries.len() == keys.len() && keys.iter().all(|key| entries.contains_key(*key))
    });
    let hash = text("expected_hash").is_some_and(|hash| {
        hash.len() == 64 && hash.bytes().all(|digit| digit.is_ascii_digit() || (b'a'..=b'f').contains(&digit))
    });
    let reason = text("reason").is_some_and(|why| !py_strip(why).is_empty() && why.chars().count() <= MOST_REASON);
    let old = text("old_ref").and_then(|old| named_id(rules, old)) == Some(id);
    let new = text("new_ref").and_then(|new| named_id(rules, new));
    let (Some(new), Some(path), Some(time)) = (new, text("new_path"), text("timestamp")) else {
        return Ok(Receipt::Unreadable);
    };
    if !whole || receipt["version"].as_u64() != Some(1) || !old || !hash || !reason || !dated(time)? {
        return Ok(Receipt::Unreadable);
    }
    Ok(Receipt::Read { id: new.to_owned(), path: path.to_owned() })
}

/// Whether `datetime.fromisoformat` reads a receipt's time. One in a form that no build writes refuses.
fn dated(time: &str) -> Result<bool, Reason> {
    static TIME: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            r"\A([0-9]{4}-[0-9]{2}-[0-9]{2})(T([01][0-9]|2[0-3])(:[0-5][0-9]){1,2}(\.[0-9]{3}|\.[0-9]{6})?(Z|[+-](0[0-9]|1[0-4]):[0-5][0-9])?)?\z",
        )
        .expect("a constant pattern")
    });
    match TIME.captures(time) {
        Some(found) => Ok(calendar::iso_date(&found[1]).is_some()),
        None if !time.starts_with(|first: char| first.is_ascii_digit()) => Ok(false),
        None => Err(Reason::Replaced),
    }
}
