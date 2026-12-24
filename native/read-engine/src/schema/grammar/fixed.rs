//! The plain grammar (`registry.FixedPackAdapter`): a row holds the generic fields of its entry, and the text sorts its
//! keys.

use super::super::delta::{find, is_key, patched, Entry};
use super::super::Registry;
use super::{below, set};
use crate::derive::value::{load, Loaded, V};
use crate::note::{back, require};
use crate::protocol::Reason::PageUnported;
use crate::save::Refusal;

const VERSION: &str = "schema_version";
/// The part of the document that holds the rows by their key.
pub const ROWS: &str = "entries";

/// `FixedPackAdapter.document`. Python also reads `true` and `1.0` as the version one.
pub fn document(text: Option<&str>) -> Result<V, Refusal> {
    let mut rows = Vec::new();
    if let Some(text) = text {
        let Loaded::Value { value: V::Map(document), unique: true } = load(text)? else { return Err(back(PageUnported)) };
        let mut is_versioned = false;
        for (name, value) in document {
            match (name.as_str(), value) {
                (Some(VERSION), V::Int(1)) => is_versioned = true,
                (Some(ROWS), V::Map(entries)) => rows = entries,
                _ => return Err(back(PageUnported)),
            }
        }
        require(is_versioned, PageUnported)?;
    }
    Ok(V::Map(vec![(V::str(VERSION), V::Int(1)), (V::str(ROWS), V::Map(rows))]))
}

/// `FixedPackAdapter.parse_document` without the adapter's own check, which `delta::check` makes.
pub fn entries(registry: &Registry, shipped: &[Entry], document: &V) -> Result<Vec<Entry>, Refusal> {
    let Some(V::Map(rows)) = document.get(ROWS) else { return Err(back(PageUnported)) };
    let mut entries = shipped.to_vec();
    for (key, row) in rows {
        let key = key.as_str().filter(|key| is_key(key)).ok_or_else(|| back(PageUnported))?;
        require(find(&entries, key).is_none(), PageUnported)?;
        entries.push(patched(registry, key, row, None)?);
    }
    Ok(entries)
}

/// `FixedPackAdapter.put`.
pub fn put(document: &mut V, entry: &Entry) -> Result<(), Refusal> {
    let mut row = vec![("status", V::str(&entry.status))];
    row.extend(entry.texts().map(|(name, text)| (name, V::str(text))));
    if !entry.aliases.is_empty() {
        row.push(("aliases", V::Seq(entry.aliases.iter().map(V::str).collect())));
    }
    if !entry.attributes.is_empty() {
        let attributes = entry.attributes.iter().map(|(name, value)| (V::str(name), value.clone()));
        row.push(("attributes", V::Map(attributes.collect())));
    }
    let row = row.into_iter().map(|(name, value)| (V::str(name), value)).collect();
    set(below(document, ROWS)?, &entry.key, V::Map(row));
    Ok(())
}
