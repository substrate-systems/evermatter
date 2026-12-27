//! The checks that ask about one page: whether it grew past a size step, whether it belongs where it is, whether
//! a facet of an entity holds a claim that nothing can address, and whether its name follows its title.

mod cohesion;
mod facets;
mod names;
mod ownership;

use std::collections::BTreeSet;
use std::fs::{self, Metadata};
use std::io;
use std::os::unix::fs::MetadataExt;

use serde::Deserialize;

use crate::fold;
use crate::protocol::Reason;
use crate::read::{self, Vault};
use crate::store::{Control, Window};
use crate::units::{self, python_str, Units, Vocabulary};
use crate::yaml::Y;

use super::corpus::{Corpus, Page};
use super::finding::Outcome;
use super::{dates, fields};

/// The `pages` part of `state.audit` (`read_engine_audit_pages_state.pages_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// What the registries say. None while one of them has a fault, or where a page selects its own.
    rules: Option<Rules>,
    /// What each check reads beside them. None in a frame that does not ask for it.
    cohesion: Option<cohesion::Rules>,
    ownership: Option<ownership::Rules>,
    facets: Option<facets::Rules>,
    names: Option<names::Rules>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    /// The files of the registries that the rest comes from.
    sources: Vec<fields::Source>,
    /// Which pages take an edit that a question can ask for (`note_cohesion.is_askable`).
    standing: dates::State,
    /// The page types that are compiled.
    compiled: Vec<String>,
    /// The folded names of the pages that lead to others, and the tags of a page that is broad by intent.
    navigation: Vec<String>,
    breadth: Vec<String>,
    /// What makes a unit. None in a frame whose checks count no unit.
    units: Option<Vocabulary>,
}

/// The categories that this file answers.
const CATEGORIES: [&str; 4] = [cohesion::CATEGORY, ownership::CATEGORY, facets::CATEGORY, names::CATEGORY];

pub fn serves(name: &str) -> bool {
    CATEGORIES.contains(&name)
}

/// Whether the call plans names, for which the request carries `state.search`.
pub fn searches(wanted: &BTreeSet<String>) -> bool {
    wanted.contains(names::CATEGORY)
}

/// The decision on a call that plans names, which reads no store. A worker that sends no parts for the plan asks for a
/// category that it does not know to be served.
pub fn admit(state: Option<&mut State>, vault: &Vault, has_search: bool) -> Result<(), Reason> {
    let names = state.and_then(|state| state.names.as_mut()).filter(|_| has_search).ok_or(Reason::ArgsUnported)?;
    names.place(vault);
    Ok(())
}

/// What a check asks before the store opens.
pub fn open(window: &mut Window, read: &read::State, wanted: &BTreeSet<String>, control: &Control) -> Result<(), Reason> {
    if searches(wanted) { names::settled(window, read, control) } else { Ok(()) }
}

/// A file, its length and its times in nanoseconds.
type Stamp = (u64, u64, u64, i64, i64);

fn stamp(found: &Metadata) -> Stamp {
    let time = |seconds: i64, more: i64| seconds * 1_000_000_000 + more;
    (
        found.dev(),
        found.ino(),
        found.size(),
        time(found.mtime(), found.mtime_nsec()),
        time(found.ctime(), found.ctime_nsec()),
    )
}

/// The file at a path that the frame names, or None where nothing stands. A link is itself.
fn now(path: &str) -> Result<Option<Stamp>, Reason> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        found => Ok(Some(stamp(&found.map_err(|_| Reason::PageUnported)?))),
    }
}

/// What the checks took as given and that can change while they read: the access file, the ledger and the refusals.
pub fn inert(state: &State, wanted: &BTreeSet<String>) -> Result<(), Reason> {
    if wanted.contains(cohesion::CATEGORY) || wanted.contains(ownership::CATEGORY) {
        dates::inert(&state.rules.as_ref().ok_or(Reason::RegistrySkew)?.standing)?;
    }
    if let Some(ownership) = state.ownership.as_ref().filter(|_| wanted.contains(ownership::CATEGORY)) {
        ownership.inert()?;
    }
    if let Some(names) = state.names.as_ref().filter(|_| wanted.contains(names::CATEGORY)) {
        names.inert()?;
    }
    Ok(())
}

pub fn check(
    corpus: &Corpus, state: &super::State, wanted: &BTreeSet<String>,
) -> Result<Vec<(&'static str, Outcome)>, Reason> {
    let common = &state.common;
    let state = state.pages.as_ref().ok_or(Reason::BadFrame)?;
    inert(state, wanted)?;
    let mut found = Vec::new();
    if wanted.contains(names::CATEGORY) {
        let (own, search) = state.names.as_ref().zip(corpus.search).ok_or(Reason::BadFrame)?;
        found.push((names::CATEGORY, names::check(corpus, own, search)?.into()));
    }
    if wanted.iter().all(|name| name == names::CATEGORY || !serves(name)) {
        return Ok(found);
    }
    let rules = state.rules.as_ref().ok_or(Reason::RegistrySkew)?;
    // Each registry says of every page whether it is asked about.
    corpus.counted.borrow_mut().extend(fields::held(&rules.sources, corpus)?);
    if wanted.contains(cohesion::CATEGORY) {
        let own = state.cohesion.as_ref().ok_or(Reason::BadFrame)?;
        found.push((cohesion::CATEGORY, cohesion::check(corpus, rules, own, &common.today)?.into()));
    }
    if wanted.contains(ownership::CATEGORY) {
        let own = state.ownership.as_ref().ok_or(Reason::BadFrame)?;
        found.push((ownership::CATEGORY, ownership::check(corpus, rules, own)?.into()));
    }
    if wanted.contains(facets::CATEGORY) {
        let own = state.facets.as_ref().ok_or(Reason::RegistrySkew)?;
        found.push((facets::CATEGORY, facets::check(corpus, rules, own)?.into()));
    }
    Ok(found)
}

impl Rules {
    /// `note_cohesion.is_candidate` and `note_cohesion.is_askable`.
    fn asks(&self, corpus: &Corpus, page: &Page) -> Result<bool, Reason> {
        if !dates::typed(page.front.get("type"), &self.compiled)? || self.leads(page)? || self.broad(page)? {
            return Ok(false);
        }
        match page.front.get("status") {
            None | Some(Y::Null | Y::Str(_)) => dates::standing(page, &self.standing, corpus.prefix()),
            // Python looks its text up.
            Some(_) => Err(Reason::PageUnported),
        }
    }

    /// Whether the page is one of those that lead to others, by its name in any letter case.
    fn leads(&self, page: &Page) -> Result<bool, Reason> {
        let name = page.path.rsplit('/').next().unwrap_or_default();
        Ok(self.navigation.contains(&fold::casefold(name).ok_or(Reason::NameUnresolved)?))
    }

    /// `note_cohesion._breadth_declared`.
    fn broad(&self, page: &Page) -> Result<bool, Reason> {
        let tags = match page.front.get("tags") {
            Some(tag @ Y::Str(_)) => std::slice::from_ref(tag),
            Some(Y::Seq(tags)) => tags.as_slice(),
            _ => return Ok(false),
        };
        for tag in tags {
            // The text of a collection starts with its bracket.
            if matches!(tag, Y::Null | Y::Seq(_) | Y::Map(_)) {
                continue;
            }
            let tag = python_str(tag)?.unwrap_or_default();
            let tag = fold::casefold(tag.trim_matches(fold::is_space)).ok_or(Reason::PageUnported)?;
            if self.breadth.iter().any(|broad| broad == tag.trim_start_matches('#')) {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Where each unit that Python's index selects of the page starts and ends in its body, in characters
    /// (`semantic_index.selected_parent_index_state`).
    fn units(&self, corpus: &Corpus, page: &Page) -> Result<Vec<(usize, usize)>, Reason> {
        let vocabulary = self.units.as_ref().ok_or(Reason::RegistrySkew)?;
        // Python reads the units of a page that only the disk has from its text.
        let sha256 = &dates::stored(corpus, &page.path)?.ok_or(Reason::DerivationBehind)?;
        let parent = units::vault_ref(&page.path);
        let source = units::Source { path: &page.path, sha256, revision: page.revision, body: &page.body, parent };
        let read = Units::read(corpus.reader, vocabulary, source)?;
        Ok(read.units.iter().map(|shown| shown.unit.span).collect())
    }
}
