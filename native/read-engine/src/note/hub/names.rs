//! Whether the name of a new Entity, or another name that it answers to, is free (`link.check_entity_names`,
//! `entity_candidates`).
//!
//! Python reads the pages of the Entities from the store and from the disk, whether or not their rows are derived, so
//! this does too, with the reader that answers `resolve-entity`.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use rusqlite::{Connection, OpenFlags};

use super::super::links::repr;
use super::super::page::stored;
use super::super::{back, require};
use super::call::Call;
use super::State;
use crate::connect::{bytes, entity, front, identity_key, Front};
use crate::derive::pyjson::{dumps, UNICODE_COMPACT_SORTED};
use crate::derive::resolve::Names;
use crate::derive::unicode::strip;
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported};
use crate::read::{self, Reader};
use crate::recall::tokens::normalize;
use crate::save::Refusal;
use crate::sha256::hex_digest;
use crate::yaml::Y;

/// How many candidates `resolve_entity_candidate` shows when nobody asks for another number.
const SHOWN: usize = 8;

/// What the name checks say.
pub enum Checked {
    /// Nothing has the name.
    Free,
    /// The caller decided that the new Entity is another thing than these, each by its reference or its path.
    Distinct(Vec<String>),
    /// Entities of other types have the name, and the caller has to decide. The reply that says so.
    Asked(J),
}

/// An active Entity that has the name.
struct Holder {
    shown: J,
    path: String,
    kind: String,
    by: String,
    reference: Option<String>,
}

impl Holder {
    fn of(shown: J) -> Result<Holder, Refusal> {
        let text = |name: &str| match &shown {
            J::Obj(fields) => fields.iter().find(|(key, _)| key == name).and_then(|(_, value)| match value {
                J::Str(text) => Some(text.clone()),
                _ => None,
            }),
            _ => None,
        };
        let known = |name| text(name).ok_or_else(|| back(PageUnported));
        let (path, kind, by) = (known("path")?, known("entity_type")?, known("matched_by")?);
        Ok(Holder { path, kind, by, reference: text("ref"), shown })
    }

    /// What a fingerprint binds of it.
    fn bound(&self) -> [&str; 4] {
        [self.reference.as_deref().unwrap_or_default(), &self.path, &self.kind, &self.by]
    }
}

/// The pages directly in the folders of the Entities, in the order of the registry and then of their names.
fn pages(reader: &Reader, state: &State) -> Result<Vec<String>, Refusal> {
    let mut pages = Vec::new();
    for kind in &state.find.types {
        pages.extend(entity::pages(reader, &format!("{}/{}", state.find.root, kind.folder))?);
    }
    Ok(pages)
}

/// `check_entity_names`. A name that Python refuses gives the call back, and so does a decision on other pages.
pub fn check(
    store: &Connection,
    reader: &Reader,
    state: &State,
    call: &Call,
    names: &Names,
) -> Result<Checked, Refusal> {
    let pages = pages(reader, state)?;
    let needle = identity_key(&call.name)?;
    require(!needle.is_empty(), ArgsUnported)?;
    let mut holders = Vec::new();
    for path in &pages {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        if let Some(found) = entity::entity(reader, &state.find, path, &needle)? {
            holders.push(Holder::of(found.shown(reader, path.clone()))?);
        }
    }
    let omitted = holders.len().saturating_sub(SHOWN);
    holders.truncate(SHOWN);
    let claimed = claimed(reader, state, &pages, &call.aliases, names)?;
    if holders.is_empty() && claimed.is_empty() {
        // Python calls a decision on a name that nothing has stale.
        require(call.decision.is_none(), ArgsUnported)?;
        return Ok(Checked::Free);
    }
    let print = if claimed.is_empty() {
        named(&needle, call.kind.0, &holders, omitted)
    } else {
        claims(store, &claimed, &holders, omitted)?
    };
    if let Some(decision) = &call.decision {
        require(decision.candidate_fingerprint == print, ArgsUnported)?;
        let mut from: Vec<String> =
            holders.iter().map(|held| held.reference.as_ref().unwrap_or(&held.path).clone()).collect();
        for path in claimed.iter().flat_map(|(_, paths)| paths) {
            if !from.contains(path) {
                from.push(path.clone());
            }
        }
        return Ok(Checked::Distinct(from));
    }
    let is_other = omitted == 0 && holders.iter().all(|held| held.kind != call.kind.0);
    require(!holders.is_empty() && is_other, ArgsUnported)?;
    let asked = J::obj([
        ("name", J::str(&call.name)),
        ("entity_type", J::str(call.kind.0)),
        ("candidates", J::Arr(holders.into_iter().map(|held| held.shown).collect())),
        ("omitted_candidate_count", J::Int(omitted as i64)),
        ("candidate_fingerprint", J::Str(print)),
        ("outcomes", J::Arr(vec![J::str("distinct")])),
    ]);
    Ok(Checked::Asked(J::obj([
        ("mutated", J::Bool(false)),
        ("identity_preparation", asked),
        ("identity_decision", J::str("required")),
    ])))
}

fn digest(bound: J) -> String {
    hex_digest(dumps(&bound, UNICODE_COMPACT_SORTED).as_bytes())
}

fn candidates(holders: &[Holder]) -> J {
    let mut rows: Vec<[&str; 4]> = holders.iter().map(Holder::bound).collect();
    rows.sort_unstable();
    J::Arr(rows.into_iter().map(|row| J::Arr(row.map(J::str).into())).collect())
}

/// `candidate_fingerprint`, of a name in the form of `identity_key`.
fn named(name: &str, kind: &str, holders: &[Holder], omitted: usize) -> String {
    digest(J::obj([
        ("name", J::str(name)),
        ("entity_type", J::str(kind)),
        ("candidates", candidates(holders)),
        ("omitted", J::Int(omitted as i64)),
    ]))
}

/// `claim_set_fingerprint` of the aliases that a page answers to, with the holders of the name.
fn claims(
    store: &Connection,
    claimed: &[(String, BTreeSet<String>)],
    holders: &[Holder],
    omitted: usize,
) -> Result<String, Refusal> {
    let title = match holders {
        [] => J::Null,
        _ => J::obj([("candidates", candidates(holders)), ("omitted", J::Int(omitted as i64))]),
    };
    let mut prints = Vec::new();
    for (alias, paths) in claimed {
        let mut versions = Vec::new();
        for path in paths {
            // The hash is of the text as Python reads it from the file, which for a stored page is its own.
            let held = stored(store, path)?.ok_or_else(|| back(NameUnresolved))?;
            require(hex_digest(held.text.as_bytes()) == held.base.sha256, PageUnported)?;
            versions.push(J::Arr(vec![J::str(path), J::Str(held.base.sha256)]));
        }
        let folds: BTreeSet<String> = keys(alias)?.into();
        prints.push(digest(J::obj([
            ("kind", J::str("alias_claim")),
            ("folds", J::Arr(folds.into_iter().filter(|fold| !fold.is_empty()).map(J::Str).collect())),
            ("claimants", J::Arr(versions)),
        ])));
    }
    prints.sort_unstable();
    Ok(digest(J::obj([
        ("kind", J::str("claim_set")),
        ("title", title),
        ("aliases", J::Arr(prints.into_iter().map(J::Str).collect())),
    ])))
}

/// The two forms in which an alias is compared.
fn keys(name: &str) -> Result<[String; 2], Refusal> {
    Ok([normalize(name)?, identity_key(name)?])
}

/// `link._clean_aliases`.
pub fn aliases(name: &str, written: &[String], state: &State) -> Result<Vec<String>, Refusal> {
    let mut kept = Vec::new();
    if written.is_empty() {
        return Ok(kept);
    }
    let mut seen: BTreeSet<String> = keys(name)?.into();
    for alias in written {
        let alias = strip(alias);
        let is_line = !alias.is_empty() && !alias.contains(char::is_control) && alias.chars().count() <= state.alias_chars;
        require(is_line && repr(alias).is_ok(), ArgsUnported)?;
        let keys = keys(alias)?;
        if keys.iter().any(|key| seen.contains(key)) {
            continue;
        }
        seen.extend(keys);
        kept.push(alias.to_owned());
    }
    require(kept.len() <= state.aliases, ArgsUnported)?;
    Ok(kept)
}

/// `claimed_names`: the aliases that a page answers to, in the order in which Python finds them, with those pages.
fn claimed(
    reader: &Reader,
    state: &State,
    pages: &[String],
    aliases: &[String],
    names: &Names,
) -> Result<Vec<(String, BTreeSet<String>)>, Refusal> {
    let mut found: Vec<(String, BTreeSet<String>)> = Vec::new();
    if aliases.is_empty() {
        return Ok(found);
    }
    let mut wanted: BTreeMap<String, &String> = BTreeMap::new();
    for alias in aliases {
        for key in keys(alias)?.into_iter().filter(|key| !key.is_empty()) {
            wanted.entry(key).or_insert(alias);
        }
    }
    let mut asked = BTreeSet::new();
    for alias in aliases {
        asked.insert(normalize(alias)?);
    }
    for (name, path) in indexed(&state.names_index, &asked)? {
        if let Some(alias) = wanted.get(&name) {
            claim(&mut found, alias, path);
        }
    }
    let by_index = found.len();
    for path in pages {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        for name in answers_to(reader, state, path)? {
            for key in keys(&name)? {
                if let Some(alias) = wanted.get(&key) {
                    claim(&mut found, alias, path.clone());
                }
            }
        }
    }
    // Python finds these in the order of the directory.
    require(found.len() <= by_index + 1, NameUnresolved)?;
    // The index follows the store late. A page that has the name already and is not in it makes a second one.
    for alias in aliases {
        let mut known = names.titled(alias)?;
        known.extend(names.stemmed(alias)?);
        let held = found.iter().find(|(claimed, _)| claimed == alias).map(|(_, paths)| paths);
        require(known.iter().all(|path| held.is_some_and(|held| held.contains(path))), NameUnresolved)?;
    }
    Ok(found)
}

/// Add a page that answers to this alias. The aliases keep the order in which they were found.
fn claim(found: &mut Vec<(String, BTreeSet<String>)>, alias: &str, path: String) {
    match found.iter_mut().find(|(known, _)| known == alias) {
        Some((_, paths)) => drop(paths.insert(path)),
        None => found.push((alias.to_owned(), BTreeSet::from([path]))),
    }
}

/// The pages that the index of names has under these keys (`WorkingSetIndex.resolve_names`).
fn indexed(path: &str, keys: &BTreeSet<String>) -> Result<Vec<(String, String)>, Refusal> {
    require(Path::new(path).is_file(), NameUnresolved)?;
    let lost = |_| back(NameUnresolved);
    let index = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX);
    let index = index.map_err(lost)?;
    let mut rows = index.prepare("SELECT path FROM page_names WHERE name = ?1 ORDER BY path").map_err(lost)?;
    let mut found = Vec::new();
    for key in keys {
        for path in rows.query_map([key], |row| row.get(0)).map_err(lost)? {
            found.push((key.clone(), path.map_err(lost)?));
        }
    }
    Ok(found)
}

/// The title and the aliases of the page of an Entity, whatever its type and its status.
fn answers_to(reader: &Reader, state: &State, path: &str) -> Result<Vec<String>, Refusal> {
    let Some(text) = bytes(reader, path)?.and_then(|raw| String::from_utf8(raw).ok()) else { return Ok(Vec::new()) };
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let header = match front(&text, reader.control)? {
        Front::None => return Ok(Vec::new()),
        Front::Unread => return Err(back(PageUnported)),
        Front::Held(header) => header,
    };
    let is_hub = match header.get("type") {
        Some(Y::Str(kind)) => {
            let kind = crate::fold::casefold(read::py_strip(kind)).ok_or_else(|| back(NameUnresolved))?;
            state.find.hubs.contains(&kind)
        }
        _ => false,
    };
    if !is_hub {
        return Ok(Vec::new());
    }
    let name = path.rsplit('/').next().unwrap_or(path);
    let stem = name.strip_suffix(".md").unwrap_or(name).to_owned();
    let mut names = vec![match header.get("title") {
        None | Some(Y::Null) => stem,
        Some(Y::Str(title)) if title.is_empty() => stem,
        Some(Y::Str(title)) => title.clone(),
        Some(_) => return Err(back(PageUnported)),
    }];
    match header.get("aliases") {
        Some(Y::Str(alias)) => names.push(alias.clone()),
        Some(Y::Seq(aliases)) => names.extend(aliases.iter().filter_map(|alias| match alias {
            Y::Str(alias) => Some(alias.clone()),
            _ => None,
        })),
        _ => {}
    }
    Ok(names)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn holder(path: &str, kind: &str) -> Holder {
        let shown = [("path", path), ("entity_type", kind), ("matched_by", "title")];
        Holder::of(J::obj(shown.map(|(name, text)| (name, J::str(text))))).unwrap()
    }

    /// Catches a decision that still holds after another page took the name.
    #[test]
    fn a_fingerprint_binds_each_page_that_has_the_name_and_not_their_order() {
        let print = |holders: &[Holder], omitted| named("quay", "concept", holders, omitted);
        let (one, two) = (|| holder("a.md", "person"), || holder("b.md", "library"));
        assert_eq!(print(&[one(), two()], 0), print(&[two(), one()], 0));
        for other in [print(&[one()], 0), print(&[one(), two()], 1), print(&[one(), holder("b.md", "person")], 0)] {
            assert_ne!(print(&[one(), two()], 0), other);
        }
        // `candidate_fingerprint(name="Quay", entity_type="concept", resolution={"candidates": [the first one]})`.
        let encoded = r#"{"candidates":[["","a.md","person","title"]],"entity_type":"concept","name":"quay","omitted":0}"#;
        assert_eq!(print(&[one()], 0), hex_digest(encoded.as_bytes()));
    }

    #[test]
    fn an_index_that_is_not_there_gives_the_call_back() {
        assert!(indexed("/nowhere/names.sqlite", &BTreeSet::from(["quay".to_owned()])).is_err());
    }
}
