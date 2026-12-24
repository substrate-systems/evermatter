//! The grammar of a registry whose shipped entries are fixed, so that an overlay only adds (`FixedPackAdapter`).

use super::{Document, Said};
use crate::derive::value::{load, Loaded, V};
use crate::edge::text::registry::rendered;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::Refusal;
use crate::schema::delta::{find, is_key, patched, Entry};
use crate::schema::Registry;

const VERSION: &str = "schema_version";
const ENTRIES: &str = "entries";

/// `FixedPackAdapter.document`. Python also reads `true` and `1.0` as the version one.
pub fn document(text: Option<&str>) -> Result<Document, Refusal> {
    let whole = |rows| vec![(V::str(VERSION), V::Int(1)), (V::str(ENTRIES), V::Map(rows))];
    let Some(text) = text else { return Ok(whole(Vec::new())) };
    let Loaded::Value { value: V::Map(document), unique: true } = load(text)? else { return Err(back(PageUnported)) };
    let mut rows = Vec::new();
    let mut is_versioned = false;
    for (name, value) in document {
        match (name.as_str(), value) {
            (Some(VERSION), V::Int(1)) => is_versioned = true,
            (Some(ENTRIES), V::Map(entries)) => rows = entries,
            _ => return Err(back(PageUnported)),
        }
    }
    require(is_versioned, PageUnported)?;
    Ok(whole(rows))
}

/// `FixedPackAdapter.parse_document` without the adapter's own check, which `delta::check` makes.
pub fn read(registry: &Registry, document: &Document) -> Result<Said, Refusal> {
    let mut entries = registry.shipped()?;
    for (key, row) in rows(document) {
        let key = key.as_str().filter(|key| is_key(key)).ok_or_else(|| back(PageUnported))?;
        require(find(&entries, key).is_none(), PageUnported)?;
        entries.push(patched(registry, key, row, None)?);
    }
    Ok(Said { sharing: vec![(registry.name.clone(), entries.clone())], entries })
}

/// `FixedPackAdapter.put`.
pub fn put(document: &mut Document, entry: &Entry, base: Option<&Entry>) -> Result<(), Refusal> {
    require(base.is_none_or(|base| !base.is_shipped), ArgsUnported)?;
    let Some((_, V::Map(rows))) = document.iter_mut().find(|(name, _)| name.as_str() == Some(ENTRIES)) else {
        return Err(back(PageUnported));
    };
    match rows.iter_mut().find(|(key, _)| key.as_str() == Some(&entry.key)) {
        Some((_, held)) => *held = row(entry),
        None => rows.push((V::str(&entry.key), row(entry))),
    }
    Ok(())
}

/// `FixedPackAdapter.render`.
pub fn render(document: &Document) -> Result<String, Refusal> {
    rendered(&V::Map(document.clone()))
}

fn rows(document: &Document) -> &[(V, V)] {
    let rows = document.iter().find(|(name, _)| name.as_str() == Some(ENTRIES));
    match rows {
        Some((_, V::Map(rows))) => rows,
        _ => &[],
    }
}

fn row(entry: &Entry) -> V {
    let mut row = vec![("status", V::str(&entry.status))];
    row.extend(entry.texts().map(|(name, text)| (name, V::str(text))));
    if !entry.aliases.is_empty() {
        row.push(("aliases", V::Seq(entry.aliases.iter().map(V::str).collect())));
    }
    if !entry.attributes.is_empty() {
        let attributes = entry.attributes.iter().map(|(name, value)| (V::str(name), value.clone()));
        row.push(("attributes", V::Map(attributes.collect())));
    }
    V::Map(row.into_iter().map(|(name, value)| (V::str(name), value)).collect())
}
