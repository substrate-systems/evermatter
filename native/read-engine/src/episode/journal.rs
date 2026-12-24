//! The history of one episode: a chain of hashes in one JSON file (`episode_store.EpisodeStore`).
//!
//! The file is read only in the one spelling that Python writes, so each hash is made of the bytes that Python hashes.
//! Any other spelling, a key twice or a lone surrogate among them, is left to Python's own reader.

use super::model::{self, arg, fields, hash, items, shaped, whole, Fault, Rules, State};
use crate::json::J;

/// The version of a history that belongs to one audience.
const VERSION: i64 = 2;

/// Whose history is read, and how long it may be.
pub struct Owner<'a> {
    pub audience: &'a str,
    /// `EpisodeStore.path`'s identity: `episode_id` of the key.
    pub identity: &'a str,
    pub transitions: usize,
}

/// `EpisodeStore._reconstruct`: the state after the last event, and the digest that guards the next one.
pub struct Episode {
    pub revision: i64,
    pub digest: String,
    pub state: State,
}

/// The folder of one audience's histories, below the folder of all of them (`EpisodeStore._owner_directory`).
pub fn owner_folder(audience: &str) -> String {
    hash("exomem-episode-owner-directory-v2", [J::str(audience)])
}

/// Replay the history in `text`. `live` says whether the call still has time, and is asked before each event.
pub fn replay(text: &str, owner: &Owner, rules: &Rules, live: &dyn Fn() -> bool) -> Result<Episode, Fault> {
    let journal = J::from_canonical(text).ok_or(Fault::Unported)?;
    let parts = ["version", "owner_audience_id", "episode_key", "input_evidence", "root_hash", "transitions"];
    // The history of a release without audiences has another shape, and only Python says what it is.
    shaped(&journal, &parts, &[])?;
    let is = |field: &str, value: &J| journal.get(field) == Some(value);
    if !is("version", &J::Int(VERSION)) || !is("owner_audience_id", &J::str(owner.audience)) {
        return Err(Fault::Invalid);
    }
    let events = items(journal.get("transitions"))?;
    let Some(J::Str(key)) = journal.get("episode_key") else { return Err(Fault::Invalid) };
    if events.len() > owner.transitions {
        return Err(Fault::Invalid);
    }
    let mut state = State::start(key, arg(&journal, "input_evidence")?, rules)?;
    let mut digest = hash("exomem-episode-journal-v2", [without(&journal, &["transitions", "root_hash"])?]);
    if state.episode_id != owner.identity || !is("root_hash", &J::str(&digest)) {
        return Err(Fault::Invalid);
    }
    for (at, event) in events.iter().enumerate() {
        if !live() {
            return Err(Fault::Stopped);
        }
        shaped(event, &["revision", "previous_hash", "hash", "action", "args", "evidence"], &[])?;
        let linked = event.get("previous_hash") == Some(&J::str(&digest));
        digest = hash("exomem-episode-event-v1", [without(event, &["hash"])?]);
        if !linked || event.get("revision") != Some(&J::Int(at as i64 + 2)) || event.get("hash") != Some(&J::str(&digest)) {
            return Err(Fault::Invalid);
        }
        apply(&mut state, event, rules)?;
        state.bounded(rules)?;
    }
    Ok(Episode { revision: events.len() as i64 + 1, digest, state })
}

fn without(value: &J, dropped: &[&str]) -> Result<J, Fault> {
    let kept = fields(value)?.iter().filter(|(key, _)| !dropped.contains(&key.as_str()));
    Ok(J::Obj(kept.cloned().collect()))
}

/// `_apply_event`: the action with exactly its own arguments and its own evidence.
fn apply(state: &mut State, event: &J, rules: &Rules) -> Result<(), Fault> {
    let (args, evidence) = (arg(event, "args")?, arg(event, "evidence")?);
    let Some(J::Str(action)) = event.get("action") else { return Err(Fault::Invalid) };
    let takes = |names: &[&str], proof: &[&str]| shaped(args, names, &[]).and_then(|()| shaped(evidence, proof, &[]));
    let get = |name| arg(args, name);
    match action.as_str() {
        "append_input_revision" => {
            takes(&["input_evidence"], &[])?;
            state.append_input_revision(get("input_evidence")?, rules)
        }
        "declare_candidate" => {
            takes(&["key"], &[])?;
            state.declare_candidate(get("key")?, rules)
        }
        "revise_proposal" => {
            takes(&["candidate", "proposal"], &[])?;
            state.revise_proposal(get("candidate")?, get("proposal")?, rules)
        }
        "set_disposition" => {
            takes(&["candidate", "disposition", "reason"], &[])?;
            state.set_disposition(get("candidate")?, get("disposition")?, get("reason")?, rules)
        }
        "bind_curation_leaf" => {
            let names = ["candidate", "leaf", "run_id", "plan_id", "plan_fingerprint", "ordinal"];
            takes(&names, &["sealed_plan"])?;
            state.bind_curation_leaf(args, arg(evidence, "sealed_plan")?, rules)
        }
        "attest_precommit" => {
            takes(&["input_revision"], &[])?;
            state.attest_precommit(whole(args.get("input_revision"))?, rules)
        }
        "mark_attempt_started" => {
            takes(&["candidate", "leaf"], &[])?;
            state.mark_attempt_started(get("candidate")?, get("leaf")?, rules)
        }
        "mark_curation_invocation" => {
            takes(&["candidate", "leaf"], &[])?;
            state.mark_curation_invocation(get("candidate")?, get("leaf")?, rules)
        }
        "reconcile_curation_leaf" => {
            takes(&["candidate", "leaf"], &["outcome"])?;
            state.reconcile_leaf(args, arg(evidence, "outcome")?)
        }
        "attest_postcommit" => {
            takes(&["input_revision", "leaf_ids"], &[])?;
            state.attest_postcommit(whole(args.get("input_revision"))?, get("leaf_ids")?, rules)
        }
        _ => Err(Fault::Invalid),
    }
}

/// The file of the episode with this key, below the folder of all histories.
pub fn file(audience: &str, key: &str) -> Result<(String, String), Fault> {
    let identity = model::episode_id(key)?;
    Ok((format!("{}/{identity}.json", owner_folder(audience)), identity))
}
