//! A save of a delta (`contract.save`, `contract.receipt`).

use rusqlite::Connection;

use super::commit::{Saved, Saving};
use super::delta::{apply, find, Change};
use super::{filled, Asked, Held, Registry};
use crate::derive::inputs::Inputs;
use crate::edge::text::registry::rendered;
use crate::json::J;
use crate::note::back;
use crate::protocol::Reason::ArgsUnported;
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};

pub fn save(
    request: &Request, store: &Connection, inputs: Inputs, registry: &Registry, held: &Held, asked: &Asked,
) -> Result<Plan, Refusal> {
    let why = asked.reason()?;
    held.is_expected(asked)?;
    let change = apply(registry, &held.overlay, &asked.proposal)?;
    let text = rendered(&change.after.document())?;
    let saving = Saving { request, registry, held, operation: "save", why, text, after: &change.after };
    saving.plan(store, inputs, |saved| answer(registry, held, &change, why, saved))
}

pub fn answer(registry: &Registry, held: &Held, change: &Change, why: &str, saved: Saved) -> Result<J, Refusal> {
    let mut answer = vec![
        ("subject", J::str(&registry.name)),
        ("valid", J::Bool(true)),
        ("findings", J::Arr(Vec::new())),
        ("why", J::str(why)),
        ("changed_keys", J::Arr(change.touched.iter().map(J::str).collect())),
    ];
    if !change.removal.is_empty() {
        answer.push(("removal", change.report()?));
    }
    answer.push(("vocabulary_receipt", J::Arr(receipt(registry, held, change, &saved.route)?)));
    if let Some(step) = next_step(registry, change, &saved.added)? {
        answer.push(("next_action", J::Str(step)));
    }
    answer.push(("saved", saved.saved));
    Ok(J::obj(answer))
}

/// `contract.receipt_lines`.
fn receipt(registry: &Registry, held: &Held, change: &Change, route: &str) -> Result<Vec<J>, Refusal> {
    let name = &registry.name;
    let line = |key: &String| {
        let entry = change.entry(key)?;
        let before = find(&held.overlay.entries, key);
        let successor = entry.replaced_by.as_ref().map(|next| format!(" in favour of {next}")).unwrap_or_default();
        if change.removal.contains(key) {
            return Ok(J::Str(format!("{name}: deprecated {key}{successor}. Revert: {route}")));
        }
        let verb = match before {
            None => "registered".to_owned(),
            Some(before) if before.is_active() && !entry.is_active() => format!("deprecated{successor}"),
            Some(_) => "changed".to_owned(),
        };
        let parent = entry.parent.as_ref().map_or_else(|| "no parent".to_owned(), |parent| format!("parent {parent}"));
        Ok(J::Str(format!("{name}: {verb} {key} ({parent}); in effect now for every agent. Revert: {route}")))
    };
    change.touched.iter().map(line).collect()
}

/// The call that ties a new key to a domain. A key that takes the place of a deprecated one keeps the ties of that one.
fn next_step(registry: &Registry, change: &Change, added: &[String]) -> Result<Option<String>, Refusal> {
    let is_successor = |key: &String| {
        let left = change.touched.iter().filter_map(|key| change.entry(key).ok()).filter(|entry| !entry.is_active());
        left.filter_map(|entry| entry.replaced_by.as_ref()).any(|next| next == key)
    };
    let new: Vec<&String> = added.iter().filter(|key| change.touched.contains(key) && !is_successor(key)).collect();
    match (new.as_slice(), &registry.tie) {
        ([], _) | (_, None) => Ok(None),
        ([key], Some(step)) => Ok(Some(filled(step, key))),
        _ => Err(back(ArgsUnported)), // Python names several keys in other words
    }
}
