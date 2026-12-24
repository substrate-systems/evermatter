//! The grammar of a registry whose shipped entries are fixed, so that an overlay only adds (`FixedPackAdapter`).
//!
//! Some registries add one more check to it (`Rule`). Python words what such a check finds, so each finding is a refusal.

use std::collections::BTreeMap;

use super::carriers::Carriers;
use super::homes::Homes;
use super::topics::Topics;
use super::{Document, Said};
use crate::derive::value::{load, Loaded, V};
use crate::edge::text::registry::rendered;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::Refusal;
use crate::schema::delta::{find, is_key, patched, token, Entry};
use crate::schema::Registry;

pub const VERSION: &str = "schema_version";
pub const ENTRIES: &str = "entries";
/// The most letters of a key that an entry names (`homes._keys`, `topic_carriers._tokens`, `vocabulary_topics._topics`).
const MAX_NAMED: usize = 64;

/// What a registry asks of its entries beyond the grammar.
#[derive(Clone, Debug)]
pub enum Rule {
    /// Nothing. `delta::check` then has the check of the state.
    Plain,
    Homes(Box<Homes>),
    Carriers(Box<Carriers>),
    Topics(Box<Topics>),
}

impl Rule {
    /// The adapter's `_check` of every entry beside the others.
    fn check(&self, entries: &[Entry]) -> Result<(), Refusal> {
        match self {
            Rule::Plain => Ok(()),
            Rule::Homes(homes) => homes.check(entries),
            Rule::Carriers(carriers) => carriers.check(entries),
            Rule::Topics(topics) => topics.check(entries),
        }
    }

    /// Whether `admission` or `save_findings` finds nothing in the vault about the entries that a save touches.
    pub fn admits(&self, entries: &[Entry], sent: &[Entry]) -> Result<(), Refusal> {
        for entry in sent.iter().filter_map(|sent| find(entries, &sent.key)) {
            match self {
                Rule::Plain => {}
                Rule::Homes(homes) => homes.admits(entry)?,
                Rule::Carriers(carriers) => carriers.admits(entry)?,
                Rule::Topics(topics) => topics.admits(entry)?,
            }
        }
        Ok(())
    }

    pub fn claims(&self) -> &[String] {
        match self {
            Rule::Homes(homes) => &homes.claims,
            Rule::Plain | Rule::Carriers(_) | Rule::Topics(_) => &[],
        }
    }

    pub fn counts(&self) -> Option<&BTreeMap<String, i64>> {
        match self {
            Rule::Plain => None,
            Rule::Homes(homes) => homes.counts.as_ref(),
            Rule::Carriers(carriers) => carriers.counts.as_ref(),
            Rule::Topics(topics) => topics.counts.as_ref(),
        }
    }
}

/// The keys that an entry names under `name`, each in the form that a registry gives its own. None is an empty list.
pub fn named<'a>(entry: &'a Entry, name: &str) -> Result<Vec<&'a str>, Refusal> {
    let items = match entry.attribute(name) {
        None => return Ok(Vec::new()),
        Some(V::Seq(items)) => items,
        Some(_) => return Err(back(PageUnported)),
    };
    let is_named = |key: &&str| !key.is_empty() && key.len() <= MAX_NAMED && token(key) == *key;
    items.iter().map(|item| item.as_str().filter(is_named).ok_or_else(|| back(PageUnported))).collect()
}

/// The parts of a folder in the one form that `PurePosixPath` leaves as it is, and none of them an internal folder.
pub fn parts(folder: &str) -> Result<Vec<&str>, Refusal> {
    let is_part = |part: &&str| !matches!(*part, "" | "." | "..") && !part.contains('\\') && !part.starts_with('_');
    folder.split('/').map(|part| Some(part).filter(is_part).ok_or_else(|| back(PageUnported))).collect()
}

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

/// `FixedPackAdapter.parse_document`. A check that the state gives as values is made by `delta::check`.
pub fn read(registry: &Registry, rule: &Rule, document: &Document) -> Result<Said, Refusal> {
    let entries = entries(registry, document, is_key)?;
    rule.check(&entries)?;
    Ok(Said { sharing: vec![(registry.name.clone(), entries.clone())], entries })
}

/// The shipped entries, then each row of the overlay. A row on the key of a shipped entry is Python's to judge.
pub fn entries(registry: &Registry, document: &Document, is_key: impl Fn(&str) -> bool) -> Result<Vec<Entry>, Refusal> {
    let mut entries = registry.shipped()?;
    for (key, row) in rows(document) {
        let key = key.as_str().filter(|key| is_key(key)).ok_or_else(|| back(PageUnported))?;
        require(find(&entries, key).is_none(), PageUnported)?;
        entries.push(patched(registry, key, row, None)?);
    }
    Ok(entries)
}

/// `FixedPackAdapter.put`.
pub fn put(document: &mut Document, entry: &Entry, base: Option<&Entry>) -> Result<(), Refusal> {
    require(base.is_none_or(|base| !base.is_shipped), ArgsUnported)?;
    set(document, &entry.key, row(entry))
}

/// Writes the row of a key: over the one that is there, or as the last one.
pub fn set(document: &mut Document, key: &str, row: V) -> Result<(), Refusal> {
    let Some((_, V::Map(rows))) = document.iter_mut().find(|(name, _)| name.as_str() == Some(ENTRIES)) else {
        return Err(back(PageUnported));
    };
    match rows.iter_mut().find(|(held, _)| held.as_str() == Some(key)) {
        Some((_, held)) => *held = row,
        None => rows.push((V::str(key), row)),
    }
    Ok(())
}

/// `FixedPackAdapter.render`.
pub fn render(document: &Document) -> Result<String, Refusal> {
    rendered(&V::Map(document.clone()))
}

pub fn rows(document: &Document) -> &[(V, V)] {
    let rows = document.iter().find(|(name, _)| name.as_str() == Some(ENTRIES));
    match rows {
        Some((_, V::Map(rows))) => rows,
        _ => &[],
    }
}

pub fn row(entry: &Entry) -> V {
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
