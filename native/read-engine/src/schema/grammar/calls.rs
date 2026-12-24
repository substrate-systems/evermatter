//! The calls of a registry whose text keeps the order of its keys, so that the grammar writes it (`contract.propose`,
//! `contract.save`, `contract.restore`).
//!
//! `super::super::{propose, save, restore}` do the same for the plain grammar, whose text is sorted, whose entries have no
//! parent and whose uses nobody counts. This takes their rules and answers from there and adds those three.

use std::collections::BTreeMap;

use rusqlite::Connection;
use serde_json::Value;

use super::super::commit::Saving;
use super::super::delta::{apply, check, find, token, Change, Entry, Overlay};
use super::super::{propose, restore, save, Asked, Held, Registry};
use crate::derive::inputs::Inputs;
use crate::derive::unicode::{require_assigned, strip};
use crate::derive::value::V;
use crate::edge::text::registry::split;
use crate::json::J;
use crate::note::page::stored;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, RegistrySkew};
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};

/// What the delta does. A key that it takes out is Python's, which counts the pages that use it.
pub fn changed(registry: &Registry, held: &Held, delta: &Value) -> Result<Change, Refusal> {
    let change = apply(registry, &held.overlay, delta)?;
    require(change.removal.is_empty(), ArgsUnported)?;
    Ok(change)
}

pub fn save(
    request: &Request, store: &Connection, inputs: Inputs, registry: &Registry, held: &Held, asked: &Asked,
) -> Result<Plan, Refusal> {
    let why = asked.reason()?;
    held.is_expected(asked)?;
    let change = changed(registry, held, &asked.proposal)?;
    let text = change.after.text()?;
    let saving = Saving { request, registry, held, operation: "save", why, text, after: &change.after };
    saving.plan(store, inputs, |saved| save::answer(registry, held, &change, why, saved))
}

pub fn restore(
    request: &Request, store: &Connection, inputs: Inputs, registry: &Registry, held: &Held, asked: &Asked,
) -> Result<Plan, Refusal> {
    let given = asked.version.as_deref().ok_or_else(|| back(ArgsUnported))?;
    let why = asked.reason()?;
    held.is_expected(asked)?;
    let version = strip(given);
    require(restore::is_version(version), ArgsUnported)?;
    let page = format!("{}/{version}.yaml", registry.kept);
    if store.prepare("SELECT 1 FROM store_held WHERE path = ?1")?.exists([&page])? {
        return Err(Refusal::PathHeld); // Python reads the file, which someone changed outside
    }
    let kept = stored(store, &page)?.ok_or_else(|| back(ArgsUnported))?;
    let text = split(&kept.text);
    require_assigned(inputs.versions.unicode, text)?;
    let shipped: Vec<Entry> = held.overlay.entries.iter().filter(|entry| entry.is_shipped).cloned().collect();
    let after = Overlay::read(registry, &shipped, Some(text))?;
    check(&registry.check, &held.overlay, &after)?;

    let saving = Saving { request, registry, held, operation: "restore", why, text: text.to_owned(), after: &after };
    saving.plan(store, inputs, |saved| Ok(restore::answer(registry, held, &after, why, given, saved)))
}

pub fn propose(registry: &Registry, held: &Held, delta: &Value) -> Result<J, Refusal> {
    let change = changed(registry, held, delta)?;
    let (before, grammar) = (&held.overlay.entries, held.overlay.grammar());
    let (mut rows, mut collisions, mut near) = (Vec::new(), Vec::new(), Vec::new());
    for key in &change.touched {
        let entry = change.entry(key)?;
        let named = Named { before, by: grammar.named_by(), counts: grammar.counts() };
        let same = named.colliding(entry);
        near.extend(named.resembling(entry, &same));
        collisions.extend(same.into_iter().map(|(owner, field, value, held)| {
            J::obj([("key", J::str(owner)), ("field", J::Str(field)), ("value", J::Str(value)), ("existing_field", J::Str(held))])
        }));
        rows.push(J::obj([
            ("key", J::str(key)),
            ("exists", J::Bool(find(before, key).is_some())),
            ("valid", J::Bool(true)),
            ("entry", entry.as_dict()?),
            ("inherited", inherited(registry, before, entry)?),
        ]));
    }
    let contract = J::parse(&registry.contract, false).ok_or_else(|| back(RegistrySkew))?;
    Ok(J::obj([
        ("subject", J::str(&registry.name)),
        ("expected_hash", J::str(&held.hash)),
        ("valid", J::Bool(true)),
        ("entries", J::Arr(rows)),
        ("collisions", J::Arr(collisions)),
        ("near_duplicates", J::Arr(near)),
        ("counts", J::str(if grammar.counts().is_some() { "available" } else { "unavailable" })),
        ("findings", J::Arr(Vec::new())),
        ("save", contract),
    ]))
}

/// `contract._inherited`: the attributes that the entry takes from its parent, as the registry held it before.
fn inherited(registry: &Registry, before: &[Entry], entry: &Entry) -> Result<J, Refusal> {
    let Some(parent) = entry.parent.as_ref().and_then(|parent| find(before, parent)) else { return Ok(J::Obj(Vec::new())) };
    let is_taken = |name: &String| registry.attributes.contains(name) && entry.attribute(name).is_none();
    let taken = parent.attributes.iter().filter(|(name, _)| is_taken(name));
    let taken = taken.map(|(name, value)| Ok((name.clone(), value.json()?)));
    Ok(J::Obj(taken.collect::<Result<_, Refusal>>()?))
}

/// The word that is the same, with its owner and the field of each side.
type Same<'a> = (&'a str, String, String, String);

/// The entries that a new one may resemble.
struct Named<'a> {
    before: &'a [Entry],
    /// The attributes that claim a name.
    by: &'a [String],
    counts: Option<&'a BTreeMap<String, i64>>,
}

impl<'a> Named<'a> {
    /// `contract._tokens`: each word that the entry claims, with the field that claims it.
    fn tokens(&self, entry: &Entry) -> Vec<(String, String)> {
        let mut tokens: Vec<(String, String)> =
            propose::tokens(entry).into_iter().map(|(word, field)| (word, field.to_owned())).collect();
        for name in self.by {
            let word = entry.attribute(name).and_then(V::as_str).map(token).unwrap_or_default();
            if !word.is_empty() && tokens.iter().all(|(held, _)| *held != word) {
                tokens.push((word, format!("attributes.{name}")));
            }
        }
        tokens
    }

    fn others(&self, entry: &Entry) -> Vec<(&'a Entry, Vec<(String, String)>)> {
        self.before.iter().filter(|other| other.key != entry.key).map(|other| (other, self.tokens(other))).collect()
    }

    /// `contract._collisions`. The first entry that claims a word owns it.
    fn colliding(&self, entry: &Entry) -> Vec<Same<'a>> {
        let others = self.others(entry);
        let found = self.tokens(entry).into_iter().filter_map(|(word, field)| {
            let held = others.iter().find_map(|(other, words)| Some((other, words.iter().find(|(held, _)| *held == word)?)));
            held.map(|(other, (_, held))| (other.key.as_str(), field, word, held.clone()))
        });
        found.collect()
    }

    /// `contract._near_duplicates`.
    fn resembling(&self, entry: &Entry, same: &[Same]) -> Vec<J> {
        let mine = self.tokens(entry);
        let mut near: Vec<(usize, &Entry)> = Vec::new();
        for (other, theirs) in self.others(entry) {
            if same.iter().any(|(owner, ..)| *owner == other.key) {
                continue;
            }
            let pairs = mine.iter().flat_map(|(one, _)| theirs.iter().map(move |(two, _)| propose::distance(one, two)));
            if let Some(distance) = pairs.min().filter(|distance| *distance <= propose::NEAR) {
                near.push((distance, other));
            }
        }
        near.sort_by(|(one, first), (two, second)| (one, &first.key).cmp(&(two, &second.key)));
        let row = |(distance, other): (usize, &Entry)| {
            let count = self.counts.map(|counts| ("count", J::Int(counts.get(&other.key).copied().unwrap_or(0))));
            let row = [
                ("key", J::str(&other.key)),
                ("distance", J::Int(distance as i64)),
                ("status", J::str(&other.status)),
            ];
            J::obj(row.into_iter().chain(count))
        };
        near.into_iter().map(row).collect()
    }
}
