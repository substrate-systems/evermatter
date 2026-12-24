//! What the grammars share whose overlay may also touch a shipped entry: the row then holds only what it changes.
//!
//! Such a row has the entry's status, the attributes that the registry lets a vault change, and the aliases that it
//! adds. What the entry is stays shipped. An entry of the vault's own has the plain row (`fixed`). Python reports a row
//! that it refuses and keeps the others, and one finding keeps a save back, so any fault is a refusal here.

use std::collections::BTreeMap;

use serde::Deserialize;

use super::{fixed, Document, Said};
use crate::derive::unicode::Version;
use crate::derive::value::V;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::Refusal;
use crate::schema::delta::{find, is_key, patched, same, Entry};
use crate::schema::Registry;

/// The part of the state that the three grammars have (`save_state_schema._narrowed`).
#[derive(Clone, Debug, Deserialize)]
#[serde(try_from = "Stated")]
pub struct Narrowed {
    /// The shipped entries with their attributes in the order of the pack.
    pub shipped: Vec<Entry>,
    /// The version of the worker's tables of letters.
    pub unicode: Version,
    /// The attributes that a row may change on a shipped entry, in the order in which `put` writes them.
    changes: Vec<String>,
    /// Whether a row may add aliases to a shipped entry.
    adds_names: bool,
    map_order: BTreeMap<String, Vec<String>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Stated {
    /// As JSON without spaces, which keeps the order of the fields.
    shipped: String,
    changes: Vec<String>,
    adds_names: bool,
    /// For each attribute of the one new row that is a mapping, its keys in the order of the call.
    map_order: BTreeMap<String, Vec<String>>,
    unicode: Version,
}

impl TryFrom<Stated> for Narrowed {
    type Error = &'static str;

    fn try_from(stated: Stated) -> Result<Narrowed, &'static str> {
        let Stated { shipped, changes, adds_names, map_order, unicode } = stated;
        let Some(J::Arr(rows)) = J::parse(&shipped, false) else { return Err("the shipped entries are no list") };
        let entry = |row: &J| Entry::shipped_in_order(&plain(row)?).ok();
        let shipped = rows.iter().map(entry).collect::<Option<_>>().ok_or("a shipped entry that the engine does not read")?;
        Ok(Narrowed { shipped, unicode, changes, adds_names, map_order })
    }
}

/// The value of a stated text. A shipped entry holds nothing else than these.
fn plain(value: &J) -> Option<V> {
    Some(match value {
        J::Null => V::Null,
        J::Bool(value) => V::Bool(*value),
        J::Int(value) => V::Int(*value),
        J::Float(value) => V::Float(*value),
        J::Str(text) => V::str(text),
        J::Arr(items) => V::Seq(items.iter().map(plain).collect::<Option<_>>()?),
        J::Obj(entries) => V::Map(entries.iter().map(|(name, held)| Some((V::str(name), plain(held)?))).collect::<Option<_>>()?),
        J::Big(_) => return None,
    })
}

impl Narrowed {
    /// `_Adapter.parse_document`: every row over the shipped entry of its key, or as an entry of its own. `judge` is the
    /// registry's own check of an entry and of the shipped one below it, beside the entries as they stand then.
    pub fn read(
        &self, registry: &Registry, document: &Document,
        mut judge: impl FnMut(&Entry, Option<&Entry>, &[Entry]) -> Result<(), Refusal>,
    ) -> Result<Said, Refusal> {
        let mut entries = self.shipped.clone();
        for (key, row) in fixed::rows(document) {
            let key = key.as_str().filter(|key| is_key(key)).ok_or_else(|| back(PageUnported))?;
            let base = find(&self.shipped, key);
            let entry = patched(registry, key, row, base)?;
            require(base.is_none_or(|base| self.keeps_meaning(&entry, base)), PageUnported)?;
            judge(&entry, base, &entries)?;
            match entries.iter_mut().find(|held| held.key == key) {
                Some(held) => *held = entry,
                None => entries.push(entry),
            }
        }
        Ok(Said { sharing: vec![(registry.name.clone(), entries.clone())], entries })
    }

    /// `_narrowed`: whether the entry is still what the pack says it is.
    fn keeps_meaning(&self, entry: &Entry, base: &Entry) -> bool {
        let texts = |entry: &Entry| {
            [Some(entry.label.clone()), Some(entry.description.clone()), Some(entry.guidance.clone()), entry.parent.clone(), entry.replaced_by.clone()]
        };
        let fixed = |entry: &Entry| {
            V::Map(entry.attributes.iter().filter(|(name, _)| !self.changes.contains(name)).map(|(name, held)| (V::str(name), held.clone())).collect())
        };
        // Aliases only grow (`registry._patch`).
        texts(entry) == texts(base) && same(&fixed(entry), &fixed(base)) && (self.adds_names || entry.aliases == base.aliases)
    }

    /// `_Adapter.put` of an entry of the vault's own, and of a shipped one whose row has `parts` beside its status.
    pub fn put(
        &self, document: &mut Document, entry: &Entry, parts: impl FnOnce(&Narrowed, &Entry, &Entry) -> Vec<(V, V)>,
    ) -> Result<(), Refusal> {
        // A row has no field for a replacement. Python then finds a fault, or loses it in the row of a shipped entry.
        require(entry.replaced_by.is_none(), ArgsUnported)?;
        let row = match find(&self.shipped, &entry.key) {
            None => fixed::row(entry),
            Some(base) => {
                require(self.keeps_meaning(entry, base), ArgsUnported)?;
                let mut row = vec![(V::str("status"), V::str(&entry.status))];
                row.extend(parts(self, entry, base));
                V::Map(row)
            }
        };
        fixed::set(document, &entry.key, row)
    }

    /// The attributes of a shipped entry that its row holds.
    pub fn changed(&self, entry: &Entry) -> Vec<(V, V)> {
        self.changes.iter().filter_map(|name| Some((V::str(name), entry.attribute(name)?.clone()))).collect()
    }

    /// The row of the call with the keys of each mapping in the caller's order, which a frame does not keep.
    pub fn ordered(&self, mut row: V) -> Result<V, Refusal> {
        let V::Map(fields) = &mut row else { return Err(back(ArgsUnported)) };
        let Some((_, V::Map(attributes))) = fields.iter_mut().find(|(name, _)| name.as_str() == Some("attributes")) else {
            return Ok(row);
        };
        for (name, held) in attributes {
            let V::Map(entries) = held else { continue };
            let order = name.as_str().and_then(|name| self.map_order.get(name)).ok_or_else(|| back(ArgsUnported))?;
            let place = |key: &V| order.iter().position(|given| Some(given.as_str()) == key.as_str());
            require(entries.len() == order.len() && entries.iter().all(|(key, _)| place(key).is_some()), ArgsUnported)?;
            entries.sort_by_key(|(key, _)| place(key));
        }
        Ok(row)
    }
}
