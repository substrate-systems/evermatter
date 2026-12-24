//! `episode_workflow.coverage`: what each committed leaf left, checked again against the live page.
//!
//! A commit is proven by the files of its run: the plan, the approval, the receipt and the witness
//! (`episode_reconciliation._reconcile_held`). Whether it still holds is a chain for each page: every leaf starts from what
//! the one before it left, and only the last one answers for the page as it is now. Python tells much of missing and of
//! broken evidence, and of a page that is gone. None of that has a record for the door, so those calls go back.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;

use super::model::{self, digest, fields, is_hex, items, shaped, Binding, Leaf, Outcome, Rules, Sealed};
use super::{journal::Episode, refused, Admitted, Files, Pages, State};
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::sha256;
use crate::yaml::{self, Y};

/// Which pages are named for the many candidates that landed on them (`episode_workflow._sinks`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Sink {
    clusters: usize,
    guidance: String,
    /// The types of a page that gathers many candidates by its nature.
    exempt_types: Vec<String>,
    exempt_tags: Vec<String>,
}

/// What proves one committed leaf.
struct Proven<'a> {
    candidate: &'a str,
    leaf: &'a Leaf,
    binding: &'a Binding,
    receipt: &'a str,
    /// The page that the plan names as its result (`_written_path`).
    path: String,
    /// The hash that each page had before the leaf ran, or none for a page that was not there.
    before: BTreeMap<String, Option<String>>,
    after: Vec<(String, String)>,
}

pub fn reply(admitted: &Admitted, pages: &Pages, files: &Files, episode: &Episode) -> Result<J, Reason> {
    let state = &episode.state;
    let latest = state.latest();
    // The reference may name a unit of the page, and it is shown whole when the page can be seen.
    let named = latest.reference.as_deref();
    let parent = named.and_then(|reference| reference.split('#').next());
    let input = parent.and_then(|parent| model::page_of(parent, pages.prefixes));
    let shown = input.map(|id| pages.owner(id)).transpose()?.and(named);

    let evidence = Evidence { files, state: &admitted.state };
    let mut proven = Vec::new();
    for candidate in &state.candidates {
        for leaf in candidate.leaves.iter().filter(|leaf| leaf.outcome == Outcome::Committed) {
            pages.reader.control.stop_reason().map_or(Ok(()), Err)?;
            proven.push(evidence.of(&candidate.key, leaf)?);
        }
    }
    let broken = broken(pages, &proven)?;
    let mut receipts = Vec::new();
    let mut current = true;
    for leaf in &proven {
        there(pages, files, &leaf.path)?;
        let changed = broken.contains(leaf.leaf.id.as_str());
        current &= !changed;
        receipts.push(J::obj([
            ("candidate_key", J::str(leaf.candidate)),
            ("leaf_id", J::str(&leaf.leaf.id)),
            ("operation_id", J::str(&leaf.binding.operation_id)),
            ("receipt_digest", J::str(leaf.receipt)),
            ("path", J::str(&leaf.path)),
            ("readback", J::str(if changed { "changed" } else { "verified" })),
        ]));
    }
    let sink = admitted.state.sink.of(pages, files, &proven)?;
    let mut reply = admitted.projection(pages, episode)?;
    for (key, value) in &mut reply {
        if *key == "coverage_current" {
            *value = J::str(if current { "verified" } else { "changed" });
        }
    }
    reply.extend([
        ("action", J::str("coverage")),
        ("input", J::obj([
            ("input_revision", J::Int(state.current())),
            ("ref", shown.map_or(J::Null, J::str)),
            ("recovery", J::str(model::recovery(shown.is_some()))),
        ])),
        ("receipts", J::Arr(receipts)),
    ]);
    let guidance = (!sink.is_empty()).then(|| ("sink_guidance", J::str(&admitted.state.sink.guidance)));
    reply.push(("sink", J::Arr(sink)));
    reply.extend(guidance);
    Ok(J::obj(reply))
}

/// A leaf on one page: its id, what it found there and what it left.
type Node<'a> = (&'a str, Option<&'a str>, &'a str);

/// The leaves whose commitment holds no more (`current_coverage`): every leaf on a page whose chain has a gap, a fork or
/// another end than the page as it is.
fn broken<'a>(pages: &Pages, proven: &'a [Proven]) -> Result<BTreeSet<&'a str>, Reason> {
    let mut chains: BTreeMap<&str, Vec<Node>> = BTreeMap::new();
    for leaf in proven {
        for (path, after) in &leaf.after {
            let before = leaf.before.get(path).map(|before| before.as_deref().unwrap_or("absent"));
            chains.entry(path).or_default().push((&leaf.leaf.id, before, after));
        }
    }
    let mut broken = BTreeSet::new();
    for (path, nodes) in chains {
        // Each page that ends a chain decides, also one that the reply does not name.
        let live = live(pages, path)?;
        if tip(&nodes).is_none_or(|tip| tip != live) {
            broken.extend(nodes.iter().map(|(leaf, _, _)| *leaf));
        }
    }
    Ok(broken)
}

/// What the last leaf of a page left, when its leaves make one chain.
fn tip<'a>(nodes: &[Node<'a>]) -> Option<&'a str> {
    let next = |at: usize| -> Vec<usize> {
        (0..nodes.len()).filter(|other| *other != at && nodes[*other].1 == Some(nodes[at].2)).collect()
    };
    let after: Vec<Vec<usize>> = (0..nodes.len()).map(next).collect();
    let starts: Vec<usize> = (0..nodes.len()).filter(|at| !after.iter().any(|after| after.contains(at))).collect();
    let single = after.iter().all(|after| after.len() <= 1)
        && (0..nodes.len()).all(|at| after.iter().filter(|after| after.contains(&at)).count() <= 1);
    let [start] = starts[..] else { return None };
    if !single || after.iter().filter(|after| after.is_empty()).count() != 1 {
        return None;
    }
    let mut walked = vec![start];
    while let Some(at) = after[walked[walked.len() - 1]].first().filter(|at| !walked.contains(at)) {
        walked.push(*at);
    }
    (walked.len() == nodes.len()).then(|| nodes[walked[walked.len() - 1]].2)
}

/// The hash of a page as the store holds it, which is what Python reads.
fn live(pages: &Pages, path: &str) -> Result<String, Reason> {
    let (bytes, stamp, _) = pages.page(path)?;
    if sha256::hex_digest(&bytes) != stamp || std::str::from_utf8(&bytes).is_err() {
        return Err(Reason::PageUnported);
    }
    pages.decided.borrow_mut().insert(path.to_owned());
    Ok(stamp)
}

/// `_page_is_there`: Python looks for the file of the page, which can come after the page itself.
fn there(pages: &Pages, files: &Files, path: &str) -> Result<(), Reason> {
    pages.page(path)?;
    match files.root.look(path) {
        Ok(meta) if meta.is_file() => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Err(Reason::ProjectionBehind),
        _ => Err(Reason::VaultLayout),
    }
}

/// Reads the files of the runs that the leaves are bound to (`curation.CurationStore`).
struct Evidence<'a> {
    files: &'a Files,
    state: &'a State,
}

/// Evidence that Python takes for broken, or words an error about.
fn unproven<T>() -> Result<T, Reason> {
    Err(Reason::PageUnported)
}

impl Evidence<'_> {
    fn json(&self, path: &str) -> Result<J, Reason> {
        J::from_canonical(&self.files.text(path, self.state.artifact_bytes)?).ok_or(Reason::PageUnported)
    }

    /// `_reconcile_held` for a leaf that the history says is committed: its own files prove what the history recorded.
    fn of<'a>(&self, candidate: &'a str, leaf: &'a Leaf) -> Result<Proven<'a>, Reason> {
        let (binding, proof) = leaf.binding.as_ref().zip(leaf.proof.as_ref()).ok_or(Reason::PageUnported)?;
        let rules = &self.state.rules;
        // `binding.run_id` has the shape of a run and no other character.
        let run = format!("{}/runs/{}", self.state.folder, binding.run_id);
        let plan = self.json(&format!("{run}/plan.json"))?;
        let sealed = rules.sealed(&plan).map_err(refused)?;
        if leaf.bound(&binding.args(), &plan, rules).map_err(refused)? != *binding {
            return unproven();
        }
        let step = rules.steps.get(&leaf.kind).ok_or(Reason::PageUnported)?;
        if step.collection {
            return Err(Reason::CollectionShape);
        }
        // A plan that an episode sealed says so, and no other plan does.
        if sealed.marked != sealed.prepared("episode").map_err(refused)?.is_some_and(|episode| fields(episode).is_ok()) {
            return unproven();
        }
        self.approved(&run, binding)?;
        let receipt = self.receipt(&run, leaf, binding)?;
        let witness = self.json(&format!("{run}/evidence/{}.json", binding.operation_id))?;
        let [manifest] = &sealed.manifest[..] else { return unproven() };
        let (before, after) = witnessed(&witness, &sealed, manifest, binding, &step.leaf_identity, rules)?;
        let result = witness.get("result_digest");
        let seen = [Some(J::Str(digest(&receipt))), result.cloned(), witness.get("after").map(|after| J::Str(digest(after)))];
        let recorded = [Some(&proof.receipt_digest), proof.result_digest.as_ref(), proof.readback_digest.as_ref()];
        if receipt.get("result_digest") != result || seen != recorded.map(|digest| digest.map(J::str)) {
            return unproven();
        }
        let Some(J::Str(path)) = manifest.get("postcondition").and_then(|post| post.get("path")) else { return unproven() };
        Ok(Proven { candidate, leaf, binding, receipt: &proof.receipt_digest, path: path.clone(), before, after })
    }

    /// `identities` and `validated_approval`.
    fn approved(&self, run: &str, binding: &Binding) -> Result<(), Reason> {
        let is = |value: &J, field: &str, text: &str| value.get(field) == Some(&J::str(text));
        let bound = |value: &J| {
            value.get("version") == Some(&J::Int(1))
                && is(value, "plan_id", &binding.plan_id)
                && is(value, "plan_fingerprint", &binding.plan_fingerprint)
        };
        let anchor = self.json(&format!("{run}/identity.json"))?;
        shaped(&anchor, &["version", "plan_id", "plan_fingerprint"], &[]).map_err(refused)?;
        let approval = self.json(&format!("{run}/approval.json"))?;
        let parts =
            ["version", "run_id", "plan_id", "plan_fingerprint", "why", "approved_at", "compensation_plan_id"];
        shaped(&approval, &parts, &[]).map_err(refused)?;
        let why = match approval.get("why") {
            // `curation.MAX_WHY_CHARS`, one line.
            Some(J::Str(why)) => !read::py_strip(why).is_empty() && !why.contains(['\n', '\r']) && why.chars().count() <= 500,
            _ => false,
        };
        let approved = bound(&anchor)
            && bound(&approval)
            && is(&approval, "run_id", &binding.run_id)
            && why
            && matches!(approval.get("approved_at"), Some(J::Str(_)))
            && approval.get("compensation_plan_id") == Some(&J::Null);
        if approved { Ok(()) } else { unproven() }
    }

    /// The one receipt of the commit. A failed attempt before it is allowed, as in `CurationStore.reconstruct`.
    fn receipt(&self, run: &str, leaf: &Leaf, binding: &Binding) -> Result<J, Reason> {
        // The plan has one step, so there is one folder of receipts.
        let folder = format!("{run}/receipts");
        let [step] = &self.names(&folder)?[..] else { return unproven() };
        if *step != format!("000-{}", binding.step_id) {
            return unproven();
        }
        let common = ["version", "attempt", "ordinal", "step_id", "operation_id", "outcome"];
        let mut committed = None;
        for name in self.names(&format!("{folder}/{step}"))? {
            let number = name.strip_suffix(".json").unwrap_or_default();
            if number.len() != 4 || !number.bytes().all(|byte| byte.is_ascii_digit()) {
                return unproven();
            }
            let receipt = self.json(&format!("{folder}/{step}/{name}"))?;
            let valid = receipt.get("version") == Some(&J::Int(1))
                && matches!(receipt.get("attempt"), Some(J::Int(1..)))
                && receipt.get("ordinal") == Some(&J::Int(0))
                && receipt.get("step_id") == Some(&J::str(&binding.step_id))
                && receipt.get("operation_id") == Some(&J::str(&binding.operation_id));
            let Some(J::Str(outcome)) = receipt.get("outcome").filter(|_| valid) else { return unproven() };
            let own = if self.state.committed.contains(outcome) { ["result_digest", "effect"] } else { ["error_code", "retryable"] };
            shaped(&receipt, &[&common[..], &own].concat(), &[]).map_err(refused)?;
            if own[1] == "effect" {
                let kind = receipt.get("effect").and_then(|effect| effect.get("kind"));
                if kind != Some(&J::str(&leaf.kind)) || committed.replace(receipt).is_some() {
                    return unproven();
                }
            } else if outcome != "failed"
                || !matches!((receipt.get("error_code"), receipt.get("retryable")), (Some(J::Str(_)), Some(J::Bool(_))))
            {
                return unproven();
            }
        }
        committed.ok_or(Reason::PageUnported)
    }

    /// The names in a folder of the run, in order.
    fn names(&self, folder: &str) -> Result<Vec<String>, Reason> {
        let entries = self.files.root.list(folder).map_err(super::unopened)?;
        let name = |entry: std::io::Result<std::fs::DirEntry>| {
            entry.ok().and_then(|entry| entry.file_name().into_string().ok()).ok_or(Reason::VaultLayout)
        };
        let mut names = entries.map(name).collect::<Result<Vec<_>, _>>()?;
        names.sort();
        Ok(names)
    }
}

type Marks = (BTreeMap<String, Option<String>>, Vec<(String, String)>);

/// `_validate_witness`: what the leaf found and what it left. A leaf that left a page away goes back.
fn witnessed(
    witness: &J, sealed: &Sealed, manifest: &J, binding: &Binding, writer: &str, rules: &Rules,
) -> Result<Marks, Reason> {
    let basis = [
        "version", "run_id", "plan_id", "ordinal", "step_id", "operation_id", "before", "after", "leaf_identity",
        "parent_compensation_plan_id",
    ];
    shaped(witness, &[&basis[..], &["result_digest", "committed_at"]].concat(), &[]).map_err(refused)?;
    let Some(J::Str(source)) = manifest.get("path") else { return unproven() };
    // A correction of a pointer may write an append-only page, by rules of its own.
    if sealed.prepared("pointer").map_err(refused)?.is_some() {
        return unproven();
    }
    let before = match manifest.get("effect_before") {
        Some(J::Arr(items)) if !items.is_empty() => J::Arr(items.clone()),
        _ => match manifest.get("before_hash") {
            None | Some(J::Null) => J::Arr(Vec::new()),
            Some(hash) => J::Arr(vec![J::obj([("content_hash", hash.clone()), ("path", J::str(source))])]),
        },
    };
    let expected = [
        ("version", J::Int(1)),
        ("run_id", J::str(&binding.run_id)),
        ("plan_id", J::str(&binding.plan_id)),
        ("ordinal", J::Int(0)),
        ("step_id", J::str(&binding.step_id)),
        ("operation_id", J::str(&binding.operation_id)),
        ("before", before),
        ("leaf_identity", J::str(writer)),
        ("parent_compensation_plan_id", J::Null),
    ];
    let own = fields(witness).map_err(refused)?.iter().filter(|(key, _)| basis.contains(&key.as_str())).cloned();
    let own = J::Obj(own.collect());
    if expected.iter().any(|(key, value)| witness.get(key) != Some(value))
        || witness.get("result_digest") != Some(&J::Str(digest(&own)))
    {
        return unproven();
    }
    let mut after = Vec::new();
    for item in items(witness.get("after")).map_err(refused)? {
        let (path, hash) = marked(item)?;
        let path = path.to_owned();
        // An absent page has no record, and Python compares the path as it reads it.
        if rules.target(&J::str(&path), false).map_err(refused)? != path || after.iter().any(|(held, _)| *held == path) {
            return unproven();
        }
        after.push((path, hash.ok_or(Reason::NameUnresolved)?));
    }
    // The pages that the plan says it writes, each with content, are the ones that were written.
    let Some(J::Arr(planned)) = manifest.get("effect_after").filter(|planned| **planned != J::Arr(Vec::new())) else {
        return unproven();
    };
    let planned = planned.iter().map(|item| marked(item).map(|(path, hash)| (path, hash.is_some())));
    let planned = planned.collect::<Result<BTreeSet<_>, _>>()?;
    if planned != after.iter().map(|(path, _)| (path.as_str(), true)).collect() || planned.len() != after.len() {
        return unproven();
    }
    let mut found = BTreeMap::new();
    for item in items(witness.get("before")).map_err(refused)? {
        let (path, hash) = marked(item)?;
        found.insert(path.to_owned(), hash);
    }
    Ok((found, after))
}

/// A page with the hash of its content, or with none for one that is absent.
fn marked(item: &J) -> Result<(&str, Option<String>), Reason> {
    let Some(J::Str(path)) = item.get("path") else { return unproven() };
    let hash = match (item.get("content_hash"), item.get("absent")) {
        (Some(J::Str(hash)), None) if is_hex(hash, 64) => Some(hash.clone()),
        (None, Some(J::Bool(true))) => None,
        _ => return unproven(),
    };
    if fields(item).map_err(refused)?.len() == 2 { Ok((path, hash)) } else { unproven() }
}

impl Sink {
    /// `_sinks`: the pages that this many distinct candidates landed on.
    fn of(&self, pages: &Pages, files: &Files, proven: &[Proven]) -> Result<Vec<J>, Reason> {
        let mut landed: BTreeMap<&str, BTreeSet<&str>> = BTreeMap::new();
        for leaf in proven {
            landed.entry(&leaf.path).or_default().insert(leaf.candidate);
        }
        let mut sinks = Vec::new();
        for (path, candidates) in landed.into_iter().filter(|(_, candidates)| candidates.len() >= self.clusters) {
            let (kind, exempt) = self.kind(pages, files, path)?;
            if !exempt {
                sinks.push(J::obj([
                    ("path", J::str(path)),
                    ("type", kind.map_or(J::Null, J::Str)),
                    ("distinct_candidates", J::Int(candidates.len() as i64)),
                    ("candidates", J::Arr(candidates.into_iter().map(J::str).collect())),
                ]));
            }
        }
        Ok(sinks)
    }

    /// `_page_kind`: the type of the page as its file says it, and whether it gathers many candidates by its nature.
    fn kind(&self, pages: &Pages, files: &Files, path: &str) -> Result<(Option<String>, bool), Reason> {
        let (stored, _, _) = pages.page(path)?;
        let text = files.text(path, stored.len() as u64)?;
        if text.as_bytes() != stored {
            return Err(Reason::ProjectionBehind);
        }
        let (header, _) = read::split_frontmatter(&text).filter(|(header, _)| read::plain_text(header)).ok_or(Reason::PageUnported)?;
        let control = pages.reader.control;
        let front = yaml::parse_while(header, &|| !control.late()).map_err(|_| control.refusal(Reason::PageUnported))?;
        let kind = match front.get("type") {
            Some(Y::Str(kind)) => Some(kind.clone()),
            _ => None,
        };
        let key = kind.as_deref().map(|kind| fold::casefold(read::py_strip(kind)).ok_or(Reason::PageUnported)).transpose()?;
        let hub = |tag: &Y| matches!(tag, Y::Str(tag) if self.exempt_tags.contains(tag));
        let tagged = match front.get("tags") {
            // Python can look up only a scalar among the tags, and fails at a list or a mapping.
            Some(Y::Seq(tags)) if tags.iter().any(|tag| matches!(tag, Y::Seq(_) | Y::Map(_))) => return unproven(),
            Some(Y::Seq(tags)) => tags.iter().any(hub),
            _ => false,
        };
        Ok((kind, tagged || key.is_some_and(|key| self.exempt_types.contains(&key))))
    }
}
