//! The checks of indexes, stored originals and receipts: each reads one record, one table or one derived file, and says
//! where it no longer agrees with the vault.
//!
//! A check that finds nothing to read answers Python's empty list only where Python's own cause is that the thing is not
//! there. Damage, a lock or another version hands the call back: Python then says what it says.

mod copies;
mod counts;
mod drift;
mod duplicates;
mod fixity;
mod isolation;
mod pairs;
mod parts;
mod queues;
mod receipts;
mod skills;

use std::collections::BTreeSet;

use serde::Deserialize;

use crate::protocol::Reason;

use super::corpus::Corpus;
use super::finding::Outcome;
use super::Common;

/// The category of a pack part that is held back. The parity test compares it with `domain_packs.HOLD_REVIEW_CATEGORY`.
pub const HELD: &str = "pack_part_held";

/// The `audit.indexes` part of a request's `state` (`read_engine_audit_indexes_state.indexes_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    files: Files,
    counts: counts::Rules,
    fixity: fixity::Rules,
    parts: parts::Rules,
    queues: queues::Rules,
    receipts: receipts::Rules,
    drift: drift::Rules,
    copies: copies::Rules,
    pairs: pairs::Rules,
    duplicates: duplicates::Rules,
    skills: skills::Rules,
    isolation: isolation::Rules,
}

/// The files beside the store that a check reads, by their names in the store's folder.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Files {
    fixity: String,
    governance: String,
    embeddings: String,
    catalogue: String,
}

/// What each check reads of a request.
struct Frame<'a> {
    common: &'a Common,
    indexes: &'a State,
}

type Run = fn(&Corpus, &Frame, &BTreeSet<String>) -> Result<Outcome, Reason>;

/// Each check, by the categories that it answers.
const CHECKS: [(&[&str], Run); 13] = [
    (&["index_drift"], counts::check),
    (&["original_fixity"], fixity::check),
    (&[HELD], parts::check),
    (&["collection_view_corrections"], queues::corrections),
    (&["collection_import_gaps"], queues::gaps),
    (&["governance_receipts"], receipts::check),
    (&["embedding_drift"], drift::embeddings),
    (&["graph_drift"], drift::graph),
    (&["duplicated_sidecar"], copies::check),
    (&["relevance_pairs_pending"], pairs::check),
    (&["duplicate_content", "duplicate_source_url"], duplicates::check),
    (&["skill_findings"], skills::check),
    (&["semantic_recall_isolation"], isolation::check),
];

pub fn serves(name: &str) -> bool {
    CHECKS.iter().any(|(names, _)| names.contains(&name))
}

/// The further files that the wanted checks read, by their names in the store's folder.
pub fn files<'a>(state: &'a State, wanted: &BTreeSet<String>) -> Vec<&'a str> {
    let read = [
        ("original_fixity", &state.files.fixity),
        ("governance_receipts", &state.files.governance),
        ("embedding_drift", &state.files.embeddings),
        ("skill_findings", &state.files.catalogue),
    ];
    let read = read.into_iter().filter(|(name, _)| wanted.contains(*name)).map(|(_, file)| file.as_str());
    let census = state.isolation.files().into_iter().filter(|_| wanted.contains("semantic_recall_isolation"));
    read.chain(census.map(String::as_str)).collect()
}

pub fn check(corpus: &Corpus, state: &super::State, wanted: &BTreeSet<String>) -> Result<Vec<(&'static str, Outcome)>, Reason> {
    let indexes = state.indexes.as_ref().ok_or(Reason::BadFrame)?;
    let state = &Frame { common: &state.common, indexes };
    let mut found = Vec::new();
    for (names, run) in CHECKS {
        if let Some(name) = names.iter().find(|name| wanted.contains(**name)) {
            corpus.control.stop_reason().map_or(Ok(()), Err)?;
            found.push((*name, run(corpus, state, wanted)?));
        }
    }
    Ok(found)
}
