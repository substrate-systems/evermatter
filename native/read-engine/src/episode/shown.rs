//! The replies about an episode (`episode_memory.inspect`, `episode_workflow._projection` and `_coverage`), with their keys
//! in Python's order.

use std::collections::BTreeSet;

use super::journal::Episode;
use super::model::{recovery, Candidate, Fault, Leaf, Outcome, Rules, State};
use crate::json::J;

/// `episode_memory.inspect`. `latest` is the reference of the last input when its page can be seen now.
pub fn inspect(key: &str, state: &State, latest: Option<&str>, materials: Option<J>) -> J {
    // A last input that names no page keeps its class. One whose page is not to be seen loses it.
    let lost = state.latest().reference.is_some() && latest.is_none();
    let last = state.inputs.len() - 1;
    let revision = |(at, input): (usize, &super::model::Evidence)| {
        J::obj([
            ("revision", J::Int(at as i64 + 1)),
            ("recovery", J::str(recovery(input.recoverable() && !(lost && at == last)))),
        ])
    };
    let mut reply = vec![
        ("episode", J::str(key)),
        ("revisions", J::Arr(state.inputs.iter().enumerate().map(revision).collect())),
        ("latest_source_ref", latest.map_or(J::Null, J::str)),
        ("recovery_current", J::str("unchecked")),
        ("coverage_current", J::str("unchecked")),
    ];
    reply.extend(materials.map(|materials| ("materials", materials)));
    J::obj(reply)
}

/// `_projection`: ids, routes and outcomes, never the arguments of a leaf or the text of a proposal.
pub fn projection(
    key: &str, episode: &Episode, materials: Option<J>, enabled: bool, rules: &Rules,
) -> Result<Vec<(&'static str, J)>, Fault> {
    let state = &episode.state;
    let pending: BTreeSet<String> = state.pending(rules)?.into_iter().collect();
    let revision = |value: Option<i64>| value.map_or(J::Null, J::Int);
    let mut reply = vec![
        ("operation", J::str("episode_workflow")),
        ("episode", J::str(key)),
        ("episode_id", J::str(&state.episode_id)),
        ("revision", J::Int(episode.revision)),
        ("journal_digest", J::str(&episode.digest)),
        ("input_revision", J::Int(state.current())),
        ("recovery", J::str(recovery(state.latest().recoverable()))),
    ];
    reply.extend(materials.map(|materials| ("materials", materials)));
    reply.extend([
        ("candidates", J::Arr(state.candidates.iter().map(|candidate| shown(candidate, &pending)).collect())),
        ("precommit_input_revision", revision(state.current_precommit.as_ref().map(|(at, _)| *at))),
        ("reviewed_through_input_revision", revision(state.reviewed_through)),
        ("covered_through_input_revision", revision(state.covered_through)),
        ("complete", J::Bool(state.complete)),
        ("coverage", coverage(state, pending.len(), rules)?),
        ("coverage_current", J::str("unchecked")),
        ("execution", J::str(if enabled { "enabled" } else { "disabled" })),
    ]);
    Ok(reply)
}

fn shown(candidate: &Candidate, pending: &BTreeSet<String>) -> J {
    let decision = candidate.disposition.as_ref();
    let waits = pending.contains(&candidate.id) || candidate.leaves.iter().any(|leaf| pending.contains(&leaf.id));
    J::obj([
        ("candidate_key", J::str(&candidate.key)),
        ("candidate_id", J::str(&candidate.id)),
        ("proposal_revision", J::Int(candidate.proposal_revision)),
        ("route", candidate.proposal.as_ref().map_or(J::Null, |proposal| J::str(&proposal.route))),
        ("disposition", decision.map_or(J::Null, |decision| J::str(&decision.value))),
        ("disposition_input_revision", decision.map_or(J::Null, |decision| J::Int(decision.input_revision))),
        ("pending", J::Bool(waits)),
        ("leaves", J::Arr(candidate.leaves.iter().map(leaf).collect())),
    ])
}

fn leaf(leaf: &Leaf) -> J {
    let binding = leaf.binding.as_ref();
    let mut reply = vec![
        ("leaf_key", J::str(&leaf.key)),
        ("leaf_id", J::str(&leaf.id)),
        ("kind", J::str(&leaf.kind)),
        ("effect_revision", J::Int(leaf.effect_revision)),
        ("effect_digest", J::str(&leaf.effect_digest)),
        ("bound", J::Bool(binding.is_some())),
        ("run_id", binding.map_or(J::Null, |binding| J::str(&binding.run_id))),
        ("operation_id", binding.map_or(J::Null, |binding| J::str(&binding.operation_id))),
        ("outcome", J::str(leaf.outcome.as_str())),
        ("attempts", J::Int(leaf.attempts)),
    ];
    reply.extend(leaf.support.clone().map(|support| ("support", support)));
    reply.push(("receipt_digest", leaf.proof.as_ref().map_or(J::Null, |proof| J::str(&proof.receipt_digest))));
    J::obj(reply)
}

/// `_coverage`: what the episode attempted, what waits, and the next step of the agent.
fn coverage(state: &State, pending: usize, rules: &Rules) -> Result<J, Fault> {
    let current = state.current();
    let committed: BTreeSet<&String> =
        state.leaves().filter(|leaf| leaf.outcome == Outcome::Committed).map(|leaf| &leaf.id).collect();
    let mut open = false;
    for candidate in &state.candidates {
        let routed = match &candidate.disposition {
            Some(decision) => rules.routed(&decision.value)?,
            None => false,
        };
        open |= routed && candidate.leaves.iter().any(|leaf| leaf.outcome != Outcome::Committed);
    }
    let undecided = |candidate: &Candidate| {
        candidate.disposition.as_ref().is_none_or(|decision| decision.input_revision != current)
    };
    let attested = state.postcommits.last().is_some_and(|last| last.leaf_ids.iter().collect::<BTreeSet<_>>() == committed);
    let next = if state.candidates.is_empty() {
        "none"
    } else if state.candidates.iter().any(undecided) {
        "decide"
    } else if open {
        "resume"
    } else if state.reviewed_through != Some(current) || !attested {
        "attest"
    } else {
        "none"
    };
    let attempted = |leaf: &&Leaf| leaf.attempts > 0 || leaf.history.iter().any(|past| past.attempts > 0);
    let covered = state.postcommits.iter().filter(|review| review.pending.is_empty()).map(|review| review.input_revision);
    let number = |value: Option<i64>| value.map_or(J::Null, J::Int);
    Ok(J::obj([
        ("attempted", J::Int(state.leaves().filter(attempted).count() as i64)),
        ("pending", J::Int(pending as i64)),
        ("covered_through_input_revision", number(state.covered_through)),
        ("historically_covered_through", number(covered.max())),
        ("next", J::str(next)),
        ("basis", J::str("agent_attestation")),
    ]))
}
