//! The checks that ask what recurs in the vault: a subject that many units tell of and no collection holds, and a trial
//! whose units tell of a method to keep or of a result that another one still waits for, and a name that many pages
//! reach for and no page has.
//!
//! They count over every page of the vault, so each page that counted has a record in the reply.

mod covered;
mod names;
mod roles;
mod subjects;

use std::collections::BTreeSet;

use serde::Deserialize;

use crate::protocol::Reason;

use super::corpus::Corpus;
use super::finding::Outcome;

const SUBJECTS: &str = subjects::CATEGORY;

/// The `recurring` part of `state.audit` (`read_engine_audit_recurring_state.recurring_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// The part of each check. A frame carries those that its call needs.
    subjects: Option<subjects::Rules>,
    roles: Option<roles::Rules>,
    names: Option<names::Rules>,
}

/// The categories that this file answers.
const CATEGORIES: [&str; 4] = [SUBJECTS, roles::PROMOTION, roles::TRANSIENT, names::CATEGORY];

pub fn serves(name: &str) -> bool {
    CATEGORIES.contains(&name)
}

/// Whether a check reads the collections, by the part of the state that the checks of outcomes read.
pub fn rests_on_records(name: &str) -> bool {
    name == SUBJECTS
}

/// Whether a check asks what a link can name.
pub fn links(name: &str) -> bool {
    name == names::CATEGORY
}

/// What the checks read beside the store still stands.
pub fn inert(state: &super::State) -> Result<(), Reason> {
    let Some(rules) = &state.recurring else { return Ok(()) };
    rules.roles.as_ref().map_or(Ok(()), roles::inert)?;
    rules.names.as_ref().map_or(Ok(()), names::inert)
}

pub fn check(
    corpus: &Corpus, state: &super::State, wanted: &BTreeSet<String>,
) -> Result<Vec<(&'static str, Outcome)>, Reason> {
    let rules = state.recurring.as_ref().ok_or(Reason::BadFrame)?;
    let mut found = Vec::new();
    // One pass gives both families, and the findings stand in the order of their pages.
    if let Some(name) = [roles::PROMOTION, roles::TRANSIENT].into_iter().find(|name| wanted.contains(*name)) {
        found.push((name, roles::check(corpus, rules.roles.as_ref().ok_or(Reason::BadFrame)?, wanted)?));
    }
    if wanted.contains(SUBJECTS) {
        let outcomes = state.outcomes.as_ref().ok_or(Reason::BadFrame)?;
        let rules = rules.subjects.as_ref().ok_or(Reason::BadFrame)?;
        found.push((SUBJECTS, subjects::check(corpus, outcomes, rules)?));
    }
    if wanted.contains(names::CATEGORY) {
        let rules = rules.names.as_ref().ok_or(Reason::BadFrame)?;
        // Python answers this category alone from a store of its own.
        found.push((names::CATEGORY, names::check(corpus, rules, wanted.len() == 1)?));
    }
    Ok(found)
}
