//! The grammars of the overlays. A registry's adapter in Python has one, and the state names it with its closed values.
//!
//! An overlay asks its grammar for four things: to read the text into rows and entries, to put an entry, to remove one,
//! and to write the document. All the rest of `schema` is the same for every registry.

pub mod calls;
mod entity_types;
mod fixed;
mod ordered;
#[cfg(test)]
mod proof;

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::json;

use super::delta::Entry;
use super::Registry;
use crate::derive::value::V;
use crate::note::back;
use crate::protocol::Reason::RegistrySkew;
use crate::save::Refusal;

/// The grammar that the word `grammar` of the state names, with the values of `grammar_state`.
#[derive(Clone, Deserialize)]
#[serde(tag = "grammar", content = "grammar_state", rename_all = "snake_case", deny_unknown_fields)]
pub enum Grammar {
    /// `registry.FixedPackAdapter`.
    Fixed {},
    /// `entity_types._Adapter`.
    EntityTypes(Box<entity_types::State>),
}

impl Grammar {
    pub fn stated(registry: &Registry) -> Result<Grammar, Refusal> {
        let stated = json!({"grammar": registry.grammar, "grammar_state": registry.grammar_state});
        serde_json::from_value(stated).map_err(|_| back(RegistrySkew))
    }

    /// The document of an overlay's text, or the one that a vault without an overlay starts from.
    pub fn document(&self, text: Option<&str>) -> Result<V, Refusal> {
        match self {
            Grammar::Fixed {} => fixed::document(text),
            Grammar::EntityTypes(_) => entity_types::document(text),
        }
    }

    /// The shipped entries, and after them those of the document in its own order.
    pub fn entries(&self, registry: &Registry, shipped: &[Entry], document: &V) -> Result<Vec<Entry>, Refusal> {
        match self {
            Grammar::Fixed {} => fixed::entries(registry, shipped, document),
            Grammar::EntityTypes(state) => state.entries(shipped, document),
        }
    }

    pub fn put(&self, document: &mut V, entry: &Entry) -> Result<(), Refusal> {
        match self {
            Grammar::Fixed {} => fixed::put(document, entry),
            Grammar::EntityTypes(_) => entity_types::put(document, entry),
        }
    }

    pub fn remove(&self, document: &mut V, key: &str) -> Result<(), Refusal> {
        match self {
            Grammar::Fixed {} => take_out(document, fixed::ROWS, key),
            Grammar::EntityTypes(_) => take_out(document, entity_types::ROWS, key),
        }
    }

    /// The text of the document.
    pub fn write(&self, document: &V) -> Result<String, Refusal> {
        match self {
            Grammar::Fixed {} => crate::edge::text::registry::rendered(document),
            Grammar::EntityTypes(_) => ordered::rendered(document),
        }
    }

    /// The attributes that claim a name for their entry as its label does (`contract._tokens`).
    fn named_by(&self) -> &[String] {
        match self {
            Grammar::Fixed {} => &[],
            Grammar::EntityTypes(state) => &state.named_by,
        }
    }

    /// How many pages use each key. None where nobody counted them.
    fn counts(&self) -> Option<&BTreeMap<String, i64>> {
        match self {
            Grammar::Fixed {} => None,
            Grammar::EntityTypes(state) => state.counts.as_ref(),
        }
    }
}

/// The entries of the mapping `document` below `part`.
fn below<'a>(document: &'a mut V, part: &str) -> Result<&'a mut Vec<(V, V)>, Refusal> {
    let V::Map(parts) = document else { return Err(back(RegistrySkew)) };
    match parts.iter_mut().find(|(name, _)| name.as_str() == Some(part)) {
        Some((_, V::Map(rows))) => Ok(rows),
        _ => Err(back(RegistrySkew)),
    }
}

fn take_out(document: &mut V, part: &str, key: &str) -> Result<(), Refusal> {
    below(document, part)?.retain(|(name, _)| name.as_str() != Some(key));
    Ok(())
}

/// Sets a field of a mapping as Python's `dict` does: a new one comes last, and an old one keeps its place.
fn set(fields: &mut Vec<(V, V)>, name: &str, value: V) {
    match fields.iter_mut().find(|(held, _)| held.as_str() == Some(name)) {
        Some((_, held)) => *held = value,
        None => fields.push((V::str(name), value)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_row_keeps_its_place_until_it_is_taken_out() {
        let row = |text: &str| V::Map(vec![(V::str("label"), V::str(text))]);
        let mut document = Grammar::Fixed {}.document(None).expect("an empty overlay");
        let rows = below(&mut document, fixed::ROWS).expect("its rows");
        for (key, text) in [("oar", "Oar"), ("net", "Net"), ("oar", "Long oar")] {
            set(rows, key, row(text));
        }
        assert_eq!(*rows, [(V::str("oar"), row("Long oar")), (V::str("net"), row("Net"))]);
        Grammar::Fixed {}.remove(&mut document, "oar").expect("a document");
        assert_eq!(*below(&mut document, fixed::ROWS).expect("its rows"), [(V::str("net"), row("Net"))]);
    }
}
