//! What a save of a delta would register, and which entries it resembles (`contract.propose`).

use serde_json::Value;

use super::delta::{apply, find, token, Entry};
use super::{Held, Registry};
use crate::json::J;
use crate::note::back;
use crate::protocol::Reason::RegistrySkew;
use crate::save::Refusal;

/// `contract.NEAR_DUPLICATE_DISTANCE`.
pub const NEAR: usize = 2;

pub fn propose(registry: &Registry, held: &Held, delta: &Value) -> Result<J, Refusal> {
    let change = apply(registry, &held.overlay, delta)?;
    let before = &held.overlay.entries;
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
        let same = colliding(before, entry);
        near.extend(resembling(before, entry, &same));
        collisions.extend(same.into_iter().map(|(owner, field, value, held)| {
            J::obj([
                ("key", J::str(owner)),
                ("field", J::str(field)),
                ("value", J::str(value)),
                ("existing_field", J::str(held)),
            ])
        }));
        // An entry takes attributes from its parent alone, and no registry of this kind has parents.
        let inherited = ("inherited", J::Obj(Vec::new()));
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
        ("counts", J::str("unavailable")),
        ("findings", J::Arr(Vec::new())),
        ("save", contract),
    ];
    if !change.removal.is_empty() {
        reply.push(("removal", change.report()?));
    }
    Ok(J::obj(reply))
}

/// `contract._tokens`: each word that the entry claims, with the field that claims it.
pub fn tokens(entry: &Entry) -> Vec<(String, &'static str)> {
    let label = (!entry.label.is_empty()).then_some((&entry.label, "label"));
    let named = [(&entry.key, "key")].into_iter().chain(label).chain(entry.aliases.iter().map(|alias| (alias, "aliases")));
    let mut tokens: Vec<(String, &'static str)> = Vec::new();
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
fn colliding<'a>(before: &'a [Entry], entry: &Entry) -> Vec<(&'a str, &'static str, String, &'static str)> {
    let others: Vec<_> = before.iter().filter(|other| other.key != entry.key).map(|other| (other, tokens(other))).collect();
    let owner = |word: &str| {
        let held = others.iter().map(|(other, words)| (other, words.iter().find(|(held, _)| held == word)));
        held.filter_map(|(other, word)| Some((other.key.as_str(), word?.1))).next()
    };
    let found = tokens(entry).into_iter().filter_map(|(word, field)| {
        let (key, held) = owner(&word)?;
        Some((key, field, word, held))
    });
    found.collect()
}

/// `contract._near_duplicates`.
fn resembling(before: &[Entry], entry: &Entry, same: &[(&str, &str, String, &str)]) -> Vec<J> {
    let mine = tokens(entry);
    let mut near: Vec<(usize, &Entry)> = Vec::new();
    for other in before {
        if other.key == entry.key || same.iter().any(|(owner, ..)| *owner == other.key) {
            continue;
        }
        let theirs = tokens(other);
        let pairs = mine.iter().flat_map(|(one, _)| theirs.iter().map(move |(two, _)| distance(one, two)));
        if let Some(distance) = pairs.min().filter(|distance| *distance <= NEAR) {
            near.push((distance, other));
        }
    }
    near.sort_by(|(one, first), (two, second)| (one, &first.key).cmp(&(two, &second.key)));
    let row = |(distance, other): (usize, &Entry)| {
        J::obj([
            ("key", J::str(&other.key)),
            ("distance", J::Int(distance as i64)),
            ("status", J::str(&other.status)),
        ])
    };
    near.into_iter().map(row).collect()
}

/// `project_keys._levenshtein` of two tokens, which are ASCII. Past `NEAR` any larger number.
pub fn distance(one: &str, two: &str) -> usize {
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
