//! The grammar of the overlay that adds values to the fields of a plan item (`planning_values._Adapter`): a key is a field
//! and a value, an attribute belongs to the values of one field, and the text keeps the order of its keys.
//!
//! Python only warns of a row that stands on a shipped key, and goes on. Such an overlay goes back, as one with a fault does.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;
use serde_json::Value;

use super::fixed::{self, ENTRIES, VERSION};
use super::{Document, Said};
use crate::derive::value::{load, Loaded, V};
use crate::note::{back, require};
use crate::protocol::Reason::{PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::Entry;
use crate::schema::Registry;

/// The longest value of a key.
const MAX_VALUE: usize = 64;

/// The closed values that `planning_values` holds (`save_state_schema._planning`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Planning {
    fields: BTreeSet<String>,
    attributes: BTreeMap<String, Attribute>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Attribute {
    /// The one field whose values may have it.
    field: String,
    /// Whether each value of that field must have it.
    is_required: bool,
    holds: Holds,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Holds {
    /// True or false.
    Mark,
    /// A list of values of the same field.
    Siblings,
    OneOf(BTreeSet<String>),
}

/// `_Adapter.document`, whose order the text keeps.
pub fn document(text: Option<&str>) -> Result<Document, Refusal> {
    let Some(text) = text else { return fixed::document(None) };
    let Loaded::Value { value: V::Map(mut document), unique: true } = load(text)? else { return Err(back(PageUnported)) };
    let mut is_versioned = false;
    let mut has_rows = false;
    for (name, value) in &document {
        match (name.as_str(), value) {
            // Python also reads `true` and `1.0` as the version one.
            (Some(VERSION), V::Int(1)) => is_versioned = true,
            (Some(ENTRIES), V::Map(_)) => has_rows = true,
            _ => return Err(back(PageUnported)),
        }
    }
    require(is_versioned, PageUnported)?;
    if !has_rows {
        document.push((V::str(ENTRIES), V::Map(Vec::new())));
    }
    Ok(document)
}

impl Planning {
    pub fn stated(state: &Value) -> Result<Planning, Refusal> {
        Planning::deserialize(state).map_err(|_| back(RegistrySkew))
    }

    /// Whether `_Adapter.normalize_key` leaves the key as it is.
    pub fn is_key(&self, key: &str) -> bool {
        key.split_once('.').is_some_and(|(field, value)| self.fields.contains(field) && is_value(value))
    }

    /// `_Adapter.parse_document`.
    pub fn read(&self, registry: &Registry, document: &Document) -> Result<Said, Refusal> {
        let entries = fixed::entries(registry, document, |key| self.is_key(key))?;
        for entry in entries.iter().filter(|entry| !entry.is_shipped) {
            require(self.is_sound(entry, &entries), PageUnported)?;
        }
        Ok(Said { sharing: vec![(registry.name.clone(), entries.clone())], entries })
    }

    fn is_sound(&self, entry: &Entry, entries: &[Entry]) -> bool {
        let field = field_of(&entry.key);
        let is_sibling = |value: &V| {
            value.as_str().is_some_and(|value| entries.iter().any(|other| other.key.split_once('.') == Some((field, value))))
        };
        let keeps = |(name, rule): (&String, &Attribute)| match (entry.attribute(name), &rule.holds) {
            // Python takes one that is null for one that is missing.
            (None | Some(V::Null), _) => !rule.is_required || rule.field != field,
            _ if rule.field != field => false,
            (Some(V::Bool(_)), Holds::Mark) => true,
            (Some(V::Seq(values)), Holds::Siblings) => values.iter().all(is_sibling),
            (Some(V::Str(value)), Holds::OneOf(values)) => values.contains(value),
            _ => false,
        };
        entry.attributes.iter().all(|(name, _)| self.attributes.contains_key(name))
            && self.attributes.iter().all(keeps)
            && entry.replaced_by.as_ref().is_none_or(|next| field_of(next) == field)
    }
}

fn field_of(key: &str) -> &str {
    key.split_once('.').map_or(key, |(field, _)| field)
}

/// `_VALUE`, and its longest.
fn is_value(value: &str) -> bool {
    let is_part = |part: &str| !part.is_empty() && part.bytes().all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9'));
    value.len() <= MAX_VALUE && value.starts_with(|first: char| first.is_ascii_lowercase()) && value.split('-').all(is_part)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_value_is_words_of_small_letters() {
        for value in ["shed", "tool-shed", "a1-2b", &"n".repeat(64)] {
            assert!(is_value(value), "{value}");
        }
        for value in ["", "1a", "Shed", "a--b", "-a", "a-", "a.b", "a_b", "höfe", "a\n", &"n".repeat(65)] {
            assert!(!is_value(value), "{value}");
        }
    }

    #[test]
    fn a_text_keeps_the_order_of_its_parts() {
        let names = |text| -> Vec<V> {
            document(text).ok().expect("a document").into_iter().map(|(name, _)| name).collect()
        };
        assert_eq!(names(Some("entries: {}\nschema_version: 1\n")), [V::str(ENTRIES), V::str(VERSION)]);
        assert_eq!(names(Some("schema_version: 1\n")), [V::str(VERSION), V::str(ENTRIES)]);
        assert_eq!(names(None), [V::str(VERSION), V::str(ENTRIES)]);
        for text in ["entries: {}\n", "schema_version: 2\n", "schema_version: 1\nentries:\n", "schema_version: 1\nmore: 1\n", "[]\n"] {
            assert!(document(Some(text)).is_err(), "{text}");
        }
    }
}
