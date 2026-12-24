//! The checks that ask whether a date that an author wrote has passed.

mod days;
mod dump;
mod episodes;
mod experiments;
mod statements;

use std::collections::{BTreeSet, HashMap};

use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::calendar::{self, Day};
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::sha256;
use crate::units::{python_str, status_class};
use crate::yaml::Y;

use super::corpus::{Corpus, Page};
use super::finding::{Finding, Outcome};

const BRIDGES: &str = "bridge_review";

/// The `dates` part of `state.audit` (`read_engine_audit_dates_state.dates_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// The access file, by a frame that refuses when it makes any page read-only.
    access: read::Access,
    /// The keys of the top folders whose pages nobody edits (`access.append_only_areas`).
    append_only: Vec<String>,
    /// The names of the pages that list others, in that letter case alone.
    left_out: Vec<String>,
    /// The lifecycle class of each spelling of a page's status. None while the vault's own have a fault.
    statuses: Option<HashMap<String, String>>,
    experiments: experiments::Rules,
    /// What the backlog of recaps reads. None in a frame that does not ask for it.
    episodes: Option<episodes::Rules>,
    /// What the checks of units read. None while a registry of the vault has a fault, and in a frame of no such check.
    statements: Option<statements::Rules>,
}

/// The access file still bars no write.
pub fn inert(state: &State) -> Result<(), Reason> {
    state.access.inert()
}

/// The categories that this file answers.
const CATEGORIES: [&str; 5] =
    [episodes::CATEGORY, experiments::CATEGORY, statements::PREDICTIONS, statements::QUESTIONS, BRIDGES];

pub fn serves(name: &str) -> bool {
    CATEGORIES.contains(&name)
}

pub fn check(
    corpus: &Corpus, state: &super::State, wanted: &BTreeSet<String>,
) -> Result<Vec<(&'static str, Outcome)>, Reason> {
    let today = calendar::iso_date(&state.common.today).ok_or(Reason::BadFrame)?;
    let state = state.dates.as_ref().ok_or(Reason::BadFrame)?;
    inert(state)?;
    let mut found = Vec::new();
    if wanted.contains(episodes::CATEGORY) {
        let rules = state.episodes.as_ref().ok_or(Reason::BadFrame)?;
        found.push((episodes::CATEGORY, outcome(episodes::check(corpus, state, rules)?)));
    }
    if wanted.contains(experiments::CATEGORY) {
        found.push((experiments::CATEGORY, outcome(experiments::check(corpus, state, today)?)));
    }
    if wanted.contains(statements::PREDICTIONS) || wanted.contains(statements::QUESTIONS) {
        let rules = state.statements.as_ref().ok_or(Reason::RegistrySkew)?;
        for category in [statements::PREDICTIONS, statements::QUESTIONS] {
            if wanted.contains(category) {
                found.push((category, outcome(statements::check(corpus, state, rules, today, category)?)));
            }
        }
    }
    if wanted.contains(BRIDGES) {
        // `audit._check_bridge_review` of a vault without a policy, which is the only one that is let in.
        found.push((BRIDGES, Outcome::default()));
    }
    Ok(found)
}

fn outcome(findings: Vec<Finding>) -> Outcome {
    Outcome { findings, ..Outcome::default() }
}

/// Whether the page can owe anything: it lists no others, its status is a live one, and its folder takes edits.
fn standing(page: &Page, state: &State, managed: &str) -> Result<bool, Reason> {
    let name = page.path.rsplit('/').next().unwrap_or_default();
    if state.left_out.iter().any(|left_out| left_out == name) {
        return Ok(false);
    }
    // A status that no registry has leaves the page live, as none does.
    if status_class(state.statuses.as_ref(), page.front.get("status"))?.is_some_and(|class| class != "live") {
        return Ok(false);
    }
    let below = page.path.strip_prefix(managed).unwrap_or(&page.path);
    let top = fold::casefold(below.split('/').next().unwrap_or_default()).ok_or(Reason::NameUnresolved)?;
    Ok(!state.append_only.contains(&top))
}

/// The digest of the bytes that the store holds of a page, or None for a page that it does not have.
fn stored(corpus: &Corpus, path: &str) -> Result<Option<String>, Reason> {
    corpus
        .reader
        .conn
        .prepare_cached("SELECT sha256 FROM store_pages WHERE path = ?")
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(corpus.reader.fail(Reason::StoreError))
}

/// `audit._page_signal_version`.
fn signal_version(page: &Page) -> Result<String, Reason> {
    let text = format!("{}\n{}", dump::safe_dump(&page.front)?, page.body);
    Ok(sha256::hex_digest(text.as_bytes())[..16].to_owned())
}

/// Python's `str` of a day or a time from a header.
fn python_time(written: &str) -> String {
    written.replace('T', " ").replace('Z', "+00:00")
}

/// Whole days from `then` to `today`.
fn since(then: Day, today: Day) -> i64 {
    today.ordinal() - then.ordinal()
}

/// Whether the type of a page is one of these keys (`note_types.Basis.selects`).
fn typed(kind: Option<&Y>, keys: &[String]) -> Result<bool, Reason> {
    let Some(kind) = kind.filter(|kind| truthy(kind)) else { return Ok(false) };
    let Some(kind) = python_str(kind)? else { return Ok(false) };
    let key = fold::casefold(read::py_strip(&kind)).ok_or(Reason::PageUnported)?;
    Ok(keys.contains(&key))
}

/// `value or ...`: whether Python takes the value for a true one.
fn truthy(value: &Y) -> bool {
    match value {
        Y::Null => false,
        Y::Bool(value) => *value,
        Y::Int(value) => *value != 0,
        Y::Float(value) => *value != 0.0,
        Y::Str(text) => !text.is_empty(),
        Y::Time(_) => true,
        Y::Seq(items) => !items.is_empty(),
        Y::Map(entries) => !entries.is_empty(),
    }
}

fn info(category: &'static str, page: &Page, detail: String, proposed_fix: &str, meta: J) -> Finding {
    Finding {
        category,
        severity: "info",
        path: page.path.clone(),
        detail,
        proposed_fix: Some(proposed_fix.to_owned()),
        paths: Vec::new(),
        meta: Some(meta),
        decided_by: Vec::new(),
    }
}
