//! What a save of a delta would register, and which entries it resembles (`contract.propose`).

use std::collections::BTreeMap;

use serde_json::Value;

use super::delta::{apply, find, token, Entry};
use super::grammar::Grammar;
use super::{Held, Registry};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, RegistrySkew};
use crate::save::Refusal;

/// `contract.NEAR_DUPLICATE_DISTANCE`.
const NEAR: usize = 2;

pub fn propose(registry: &Registry, held: &Held, delta: &Value) -> Result<J, Refusal> {
    let change = apply(registry, &held.overlay, delta)?;
    require(registry.grammar.orders_mappings() || shows_no_order(delta), ArgsUnported)?;
    let before = &held.overlay.entries;
    let grammar = &held.overlay.grammar;
    let (claims, counts) = (grammar.claims(), grammar.counts());
    let (mut rows, mut collisions, mut near) = (Vec::new(), Vec::new(), Vec::new());
    for key in &change.touched {
        let entry = change.entry(key)?;
        let row = |key: &str, is_there: bool| {
            Ok::<_, Refusal>(vec![
                ("key", J::str(key)),
                ("exists", J::Bool(is_there)),
                ("valid", J::Bool(true)),
                ("entry", entry.as_dict()?),
            ])
        };
        if change.removal.contains(key) {
            rows.push(J::obj(row(key, true)?.into_iter().chain([("action", J::str("deprecated"))])));
            continue;
        }
        let same = colliding(before, entry, claims);
        near.extend(resembling(before, entry, &same, claims, counts));
        collisions.extend(same.into_iter().map(|(owner, field, value, held)| {
            J::obj([
                ("key", J::str(owner)),
                ("field", J::Str(field)),
                ("value", J::str(value)),
                ("existing_field", J::Str(held)),
            ])
        }));
        let inherited = ("inherited", inherited(registry, grammar, before, entry)?);
        rows.push(J::obj(row(key, find(before, key).is_some())?.into_iter().chain([inherited])));
    }
    let contract = J::parse(&registry.contract, false).ok_or_else(|| back(RegistrySkew))?;
    let mut reply = vec![
        ("subject", J::str(&registry.name)),
        ("expected_hash", J::str(&held.hash)),
        ("valid", J::Bool(true)),
        ("entries", J::Arr(rows)),
        ("collisions", J::Arr(collisions)),
        ("near_duplicates", J::Arr(near)),
        ("counts", J::str(if counts.is_some() { "available" } else { "unavailable" })),
        ("findings", J::Arr(Vec::new())),
        ("save", contract),
    ];
    if !change.removal.is_empty() {
        reply.push(("removal", change.report()?));
    }
    Ok(J::obj(reply))
}

/// Whether no attribute of a new row is a mapping of several names. The answer shows them in the caller's order, which
/// the engine's own reading of the call has lost.
fn shows_no_order(delta: &Value) -> bool {
    let rows = delta.get("upsert").and_then(Value::as_object).into_iter().flat_map(|rows| rows.values());
    let given = rows.filter_map(|row| row.get("attributes")?.as_object()).flat_map(|given| given.values());
    given.filter_map(Value::as_object).all(|names| names.len() <= 1)
}

/// `contract._inherited`: what the entry takes from its parent because it does not say it.
fn inherited(registry: &Registry, grammar: &Grammar, before: &[Entry], entry: &Entry) -> Result<J, Refusal> {
    let parent = entry.parent.as_ref().and_then(|parent| find(before, parent));
    let mut taken = Vec::new();
    for (name, value) in parent.iter().flat_map(|parent| &parent.attributes) {
        if entry.attribute(name).is_some() {
            continue;
        }
        if registry.attributes.contains(name) {
            taken.push((name.clone(), value.json()?));
        } else {
            // Python names the owner's value too. Any other one is the product's, which no entry inherits.
            require(!grammar.is_owners(name), ArgsUnported)?;
        }
    }
    if let Some(parent) = parent {
        grammar.inherits(parent, &mut taken)?;
    }
    Ok(J::Obj(taken))
}

/// `contract._tokens`: each word that the entry claims, with the field that claims it.
fn tokens(entry: &Entry, claims: &[String]) -> Vec<(String, String)> {
    let label = (!entry.label.is_empty()).then(|| (entry.label.as_str(), "label".to_owned()));
    let aliases = entry.aliases.iter().map(|alias| (alias.as_str(), "aliases".to_owned()));
    let claimed = claims.iter().filter_map(|name| Some((entry.attribute(name)?.as_str()?, format!("attributes.{name}"))));
    let named = [(entry.key.as_str(), "key".to_owned())].into_iter().chain(label).chain(aliases).chain(claimed);
    let mut tokens: Vec<(String, String)> = Vec::new();
    for (text, field) in named {
        let token = token(text);
        if !token.is_empty() && tokens.iter().all(|(held, _)| *held != token) {
            tokens.push((token, field));
        }
    }
    tokens
}

/// `contract._collisions`: the owner of a word, the field and the word, and the field of the owner. The first entry that
/// claims a word owns it.
fn colliding<'a>(before: &'a [Entry], entry: &Entry, claims: &[String]) -> Vec<(&'a str, String, String, String)> {
    let others: Vec<_> = before.iter().filter(|other| other.key != entry.key).map(|other| (other, tokens(other, claims))).collect();
    let owner = |word: &str| {
        let held = others.iter().map(|(other, words)| (other, words.iter().find(|(held, _)| held == word)));
        held.filter_map(|(other, word)| Some((other.key.as_str(), word?.1.clone()))).next()
    };
    let found = tokens(entry, claims).into_iter().filter_map(|(word, field)| {
        let (key, held) = owner(&word)?;
        Some((key, field, word, held))
    });
    found.collect()
}

/// `contract._near_duplicates`.
fn resembling(
    before: &[Entry], entry: &Entry, same: &[(&str, String, String, String)], claims: &[String],
    counts: Option<&BTreeMap<String, i64>>,
) -> Vec<J> {
    let mine = tokens(entry, claims);
    let mut near: Vec<(usize, &Entry)> = Vec::new();
    for other in before {
        if other.key == entry.key || same.iter().any(|(owner, ..)| *owner == other.key) {
            continue;
        }
        let theirs = tokens(other, claims);
        let pairs = mine.iter().flat_map(|(one, _)| theirs.iter().map(move |(two, _)| distance(one, two)));
        if let Some(distance) = pairs.min().filter(|distance| *distance <= NEAR) {
            near.push((distance, other));
        }
    }
    near.sort_by(|(one, first), (two, second)| (one, &first.key).cmp(&(two, &second.key)));
    let row = |(distance, other): (usize, &Entry)| {
        let count = counts.map(|counts| ("count", J::Int(counts.get(&other.key).copied().unwrap_or(0))));
        let row = [
            ("key", J::str(&other.key)),
            ("distance", J::Int(distance as i64)),
            ("status", J::str(&other.status)),
        ];
        J::obj(row.into_iter().chain(count))
    };
    near.into_iter().map(row).collect()
}

/// `project_keys._levenshtein` of two tokens, which are ASCII. Past `NEAR` any larger number.
fn distance(one: &str, two: &str) -> usize {
    if one.len().abs_diff(two.len()) > NEAR {
        return NEAR + 1;
    }
    let mut last: Vec<usize> = (0..=two.len()).collect();
    for (row, left) in one.bytes().enumerate() {
        let mut line = vec![row + 1];
        for (at, right) in two.bytes().enumerate() {
            line.push((line[at] + 1).min(last[at + 1] + 1).min(last[at] + usize::from(left != right)));
        }
        if line.iter().all(|cost| *cost > NEAR) {
            return NEAR + 1;
        }
        last = line;
    }
    last[two.len()]
}

#[cfg(test)]
mod tests {
    use super::distance;

    #[test]
    fn two_words_are_near_by_their_edits() {
        let pairs = [("plane", "plane", 0), ("plane", "plan", 1), ("plane", "crane", 2), ("saw", "", 3), ("abcd", "wxyz", 3)];
        for (one, two, edits) in pairs {
            assert_eq!((distance(one, two), distance(two, one)), (edits, edits), "{one} {two}");
        }
    }
}
