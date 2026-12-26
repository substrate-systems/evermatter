//! The checks of the audit that read a page's own fields and tags, and the registries that name what they may hold.
//!
//! The worker computes `state.audit.fields` (`read_engine_audit_fields_state.fields_state`): finished tables and texts
//! of the registries, and the digests of the files that they came from.

mod advice;
mod compliance;
mod debt;
pub(in crate::audit) mod entities;
mod owner;
pub(crate) mod projects;
mod relations;
mod roles;
mod share;
mod tags;
mod variants;

use std::collections::BTreeSet;

use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::recall::spell;

use super::corpus::Corpus;
use super::finding::Outcome;
use super::header;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// The projects' registry, or null where Python falls back to another one or cannot read it.
    projects: Option<projects::Config>,
    /// The note types and the statuses, or null where a registry is damaged or a page selects its own.
    compliance: Option<compliance::Config>,
    /// The entity types and the relationship roles, each or null for the same reasons.
    entities: Option<entities::Config>,
    roles: Option<roles::Config>,
    variants: variants::Config,
    advice: advice::Config,
    /// The checks that read the graph, each or null as above.
    owner: Option<owner::Config>,
    relations: Option<relations::Config>,
    share: Option<share::Config>,
    debt: Option<debt::Config>,
}

/// The categories whose checks read the rows that a search reads, for which the request carries `state.search`.
const SEARCHED: [&str; 4] = [owner::CATEGORY, relations::CATEGORY, share::CATEGORY, debt::CATEGORY];

pub fn searches(wanted: &BTreeSet<String>) -> bool {
    SEARCHED.iter().any(|category| wanted.contains(*category))
}

/// The file of the context catalogue, for the check that asks it for the owner's page.
pub fn catalogue<'s>(state: &'s State, wanted: &BTreeSet<String>) -> Option<&'s str> {
    state.owner.as_ref().filter(|_| wanted.contains(owner::CATEGORY)).map(|owner| owner.catalogue.as_str())
}

/// The access file, by which a check left out the pages that take no edit, still bars no write.
pub fn inert(state: &State, wanted: &BTreeSet<String>) -> Result<(), Reason> {
    state.debt.as_ref().filter(|_| wanted.contains(debt::CATEGORY)).map_or(Ok(()), debt::Config::inert)
}

/// A registry's file and the digest of the bytes that the worker read, or none when the vault has no such file.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Source {
    path: String,
    sha256: Option<String>,
}

/// The store still holds the bytes that the worker read. The paths are pages that decide a finding.
pub(in crate::audit) fn held(sources: &[Source], corpus: &Corpus) -> Result<Vec<String>, Reason> {
    let mut paths = Vec::new();
    for source in sources {
        let held: Option<String> = corpus
            .reader
            .conn
            .prepare_cached("SELECT sha256 FROM store_pages WHERE path = ?")
            .and_then(|mut found| found.query_row([&source.path], |row| row.get(0)).optional())
            .map_err(corpus.reader.fail(Reason::StoreError))?;
        if held != source.sha256 {
            return Err(Reason::RegistrySkew);
        }
        if held.is_some() {
            paths.push(source.path.clone());
        } else if read::present(&std::path::Path::new(&corpus.reader.state.vault.root).join(&source.path))? {
            return Err(Reason::RegistrySkew);
        }
    }
    Ok(paths)
}

/// The categories in the order in which they are checked here.
const NAMES: [&str; 12] = [
    tags::CATEGORY,
    compliance::CATEGORY,
    entities::CATEGORY,
    roles::CATEGORY,
    projects::UNREGISTERED,
    projects::BINDING,
    owner::CATEGORY,
    relations::CATEGORY,
    share::CATEGORY,
    debt::CATEGORY,
    variants::CATEGORY,
    advice::CATEGORY,
];

pub fn serves(category: &str) -> bool {
    NAMES.contains(&category)
}

pub fn check(corpus: &Corpus, state: &super::State, wanted: &BTreeSet<String>) -> Result<Vec<(&'static str, Outcome)>, Reason> {
    let common = &state.common;
    let state = state.fields.as_ref().ok_or(Reason::BadFrame)?;
    let mut found = Vec::new();
    let mut add = |category: &'static str, outcome: &dyn Fn() -> Result<Outcome, Reason>| {
        if wanted.contains(category) {
            corpus.live()?;
            found.push((category, outcome()?));
        }
        Ok::<(), Reason>(())
    };
    let projects = || state.projects.as_ref().ok_or(Reason::RegistrySkew);
    add(tags::CATEGORY, &|| tags::check(corpus))?;
    add(compliance::CATEGORY, &|| compliance::check(corpus, state.compliance.as_ref().ok_or(Reason::RegistrySkew)?, projects()?))?;
    add(entities::CATEGORY, &|| entities::check(corpus, state.entities.as_ref().ok_or(Reason::RegistrySkew)?))?;
    add(roles::CATEGORY, &|| roles::check(corpus, state.roles.as_ref().ok_or(Reason::RegistrySkew)?))?;
    add(projects::UNREGISTERED, &|| projects::unregistered(corpus, projects()?))?;
    add(projects::BINDING, &|| projects::bindings(corpus, projects()?))?;
    add(owner::CATEGORY, &|| owner::check(corpus, state.owner.as_ref().ok_or(Reason::RegistrySkew)?))?;
    add(relations::CATEGORY, &|| relations::check(corpus, state.relations.as_ref().ok_or(Reason::RegistrySkew)?))?;
    add(share::CATEGORY, &|| share::check(corpus, state.share.as_ref().ok_or(Reason::RegistrySkew)?))?;
    add(debt::CATEGORY, &|| debt::check(corpus, state.debt.as_ref().ok_or(Reason::RegistrySkew)?))?;
    add(variants::CATEGORY, &|| variants::check(corpus, common, &state.variants))?;
    add(advice::CATEGORY, &|| advice::check(corpus, &state.advice))?;
    Ok(found)
}

/// Python's `repr` of a text.
pub(super) fn quoted(text: &str) -> Result<String, Reason> {
    listed(&J::str(text))
}

/// Python's `repr` of a list of texts.
fn quoted_all<'t>(texts: impl IntoIterator<Item = &'t String>) -> Result<String, Reason> {
    listed(&J::Arr(texts.into_iter().map(|text| J::str(text.as_str())).collect()))
}

fn listed(value: &J) -> Result<String, Reason> {
    let mut out = String::new();
    spell(value, &mut out).map_err(|_| Reason::PageUnported)?;
    Ok(out)
}
