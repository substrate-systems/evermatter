//! A sealed plan and whether it still holds (`curation.preview`).
//!
//! A person approves a plan on this reply, so a page or a registry that changed since the plan was sealed is named here.

use std::collections::BTreeSet;

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;
use crate::sha256;

use super::pages::Pages;
use super::plan::{array, holds, Bound, Plan};
use super::{question, State};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// How many rows of a list the summary of a derived plan shows.
    sample: usize,
    /// What a plan says whose links could not all be looked for.
    unchecked: String,
    /// A step of this vault can select a private instance of a registry.
    private_instances: bool,
    /// None when the owner wants no such question.
    question: Option<question::Rules>,
}

pub fn reply(pages: &Pages, state: &State, run: &str, plan: &Plan) -> Result<J, Reason> {
    let rules = &state.preview;
    let private = |kind: &super::plan::Kind| rules.private_instances && kind.selects_instance;
    holds(!plan.steps.iter().any(|step| private(step.kind)))?;
    let mut blockers = blockers(pages, state, plan)?;
    let health = J::str(if blockers.is_empty() { "current" } else { "stale" });
    let mut reply = vec![
        ("action", J::str("preview")),
        ("mutated", J::Bool(false)),
        ("run_id", J::str(run)),
        ("plan_id", J::str(&plan.id)),
        ("plan_fingerprint", J::str(&plan.fingerprint)),
        ("title", J::str(&plan.title)),
    ];
    if let Some(approved) = &plan.derived {
        let count = J::Int(blockers.len() as i64);
        blockers.truncate(rules.sample);
        reply.extend([
            ("summary", summary(plan, approved, rules.sample)?),
            ("binding_health", health),
            ("blockers", J::Arr(blockers)),
            ("blocker_count", count),
        ]);
        return Ok(J::obj(reply));
    }

    let action = |step: &super::plan::Step| {
        // Python builds each step again, and its arguments keep the order of the sealed file.
        J::obj([("step_id", J::str(&step.id)), ("kind", J::str(&step.kind_name)), ("args", step.args.clone())])
    };
    reply.extend([
        ("actions", J::Arr(plan.steps.iter().map(action).collect())),
        ("binding_manifest", J::Arr(plan.steps.iter().map(|step| step.binding.clone()).collect())),
        ("binding_health", health),
        ("blockers", J::Arr(blockers)),
    ]);
    let warnings = warnings(plan, &rules.unchecked)?;
    if !warnings.is_empty() {
        reply.push(("warnings", J::Arr(warnings)));
    }
    let undone = plan.steps.iter().map(|step| J::str(if step.pointer { &step.kind.pointer_undone_by } else { &step.kind.undone_by }));
    reply.push(("compensation_classes", J::Arr(undone.collect())));
    if let Some(rules) = &rules.question {
        reply.extend(question::asked(pages, state, rules, plan)?.map(|asked| ("ownership_question", asked)));
    }
    Ok(J::obj(reply))
}

/// `_binding_blockers`, for steps that bind each page by its hash or by its absence.
fn blockers(pages: &Pages, state: &State, plan: &Plan) -> Result<Vec<J>, Reason> {
    let now = pages.registries(&state.registries)?;
    let mut blockers = Vec::new();
    for (name, sealed) in &plan.registries {
        // One that this plan is not bound to today counts as another one.
        if !now.iter().any(|(held, identity)| held == name && *identity == J::str(sealed)) {
            blockers.push(J::obj([
                ("code", J::str("CURATION_REGISTRY_CHANGED")),
                ("registry", J::str(name)),
                ("reason", J::str("registry identity changed")),
            ]));
        }
    }
    let ids: BTreeSet<&str> = plan.steps.iter().map(|step| step.id.as_str()).collect();
    for step in &plan.steps {
        for (path, bound) in &step.before {
            // An earlier step of the plan writes this page first.
            if step.chained.get(path).is_some_and(|earlier| ids.contains(earlier.as_str())) {
                continue;
            }
            let reason = match bound {
                Bound::Absent if pages.stored(path)?.is_some() => "expected absence changed",
                Bound::Content(hash) if hash_of(pages, path)?.as_ref() != Some(hash) => "content hash changed",
                // No plan expects a page without its hash.
                Bound::There => return Err(super::plan::UNREAD),
                _ => continue,
            };
            blockers.push(J::obj([
                ("code", J::str("CURATION_BINDING_STALE")),
                ("path", J::str(path)),
                ("reason", J::str(reason)),
            ]));
        }
    }
    Ok(blockers)
}

/// `_bound_hash`: none for a page that is gone or is no text.
fn hash_of(pages: &Pages, path: &str) -> Result<Option<String>, Reason> {
    let bytes = pages.stored(path)?;
    Ok(bytes.filter(|bytes| std::str::from_utf8(bytes).is_ok()).map(|bytes| sha256::hex_digest(&bytes)))
}

/// `_plan_warnings`. The words for relations that a step leaves out are Python's.
fn warnings(plan: &Plan, unchecked: &str) -> Result<Vec<J>, Reason> {
    let mut warned = false;
    for step in &plan.steps {
        let prepared = |name: &str| step.binding.get("prepared").and_then(|prepared| prepared.get(name));
        holds(prepared("relations_left_out").is_none())?;
        match prepared("mentions_unchecked") {
            None | Some(J::Bool(false)) => {}
            Some(J::Bool(true)) => warned = true,
            Some(_) => return Err(super::plan::UNREAD),
        }
    }
    Ok(if warned { vec![J::str(unchecked)] } else { Vec::new() })
}

/// `summary_group`.
fn group(mut rows: Vec<J>, sample: usize) -> J {
    let count = rows.len();
    rows.truncate(sample);
    J::obj([("count", J::Int(count as i64)), ("shown", J::Arr(rows)), ("truncated", J::Bool(count > sample))])
}

/// `derived_summary`, with what the person approved beside it or in its place.
fn summary(plan: &Plan, approved: &[(String, J)], sample: usize) -> Result<J, Reason> {
    let (mut moves, mut corrected, mut referrers) = (Vec::new(), Vec::new(), 0);
    let mut kinds: Vec<(String, J)> = Vec::new();
    for step in &plan.steps {
        match kinds.iter_mut().find(|(kind, _)| *kind == step.kind_name) {
            Some((_, J::Int(count))) => *count += 1,
            _ => kinds.push((step.kind_name.clone(), J::Int(1))),
        }
        if step.kind.repoints {
            for page in array(step.binding.get("prepared").and_then(|prepared| prepared.get("pages")))? {
                let (before, after) = (page.get("before_hash"), page.get("after_hash"));
                holds(before.is_some() && after.is_some())?;
                referrers += i64::from(before != after);
            }
        } else if step.path == step.destination {
            corrected.push(J::str(&step.path));
        } else {
            moves.push(J::obj([("from", J::str(&step.path)), ("to", J::str(&step.destination))]));
        }
    }
    let mut summary = vec![
        ("steps".to_owned(), J::Int(plan.steps.len() as i64)),
        ("by_kind".to_owned(), J::Obj(kinds)),
        ("moves".to_owned(), group(moves, sample)),
        ("corrected_in_place".to_owned(), group(corrected, sample)),
        ("referrers_rewritten".to_owned(), J::Int(referrers)),
    ];
    for (name, value) in approved {
        match summary.iter_mut().find(|(held, _)| held == name) {
            Some((_, held)) => *held = value.clone(),
            None => summary.push((name.clone(), value.clone())),
        }
    }
    Ok(J::Obj(summary))
}
