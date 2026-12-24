//! What became of a run (`curation.status`), for a run whose answer rests on its own files alone.
//!
//! A run that Python calls blocked goes back, and so does one whose next step left a trace: Python then asks the pages of
//! the vault what happened.

use std::collections::{BTreeMap, BTreeSet};

use crate::json::J;
use crate::protocol::Reason;

use super::pages::digest;
use super::plan::{array, bounds, exactly, holds, is_step_id, object, text, worded, Bound, Plan, Reading, Step, UNREAD};
use super::run::Files;

/// What `operation_id` hashes first.
const OPERATION: &str = "exomem-curation-operation-v1";

/// The fields of a receipt that records a committed step, and of one that records a failed one.
const COMMITTED: [&str; 8] = ["version", "attempt", "ordinal", "step_id", "operation_id", "outcome", "result_digest", "effect"];
const FAILED: [&str; 8] = ["version", "attempt", "ordinal", "step_id", "operation_id", "outcome", "error_code", "retryable"];

/// `operation_id`.
fn operation(plan: &Plan, at: usize) -> String {
    digest(&J::Arr(vec![J::str(OPERATION), J::str(&plan.id), J::Int(at as i64), J::str(&plan.steps[at].id)]))
}

/// The name of the folder of a step's receipts, as `_receipt_records` takes it.
fn is_receipts(name: &str) -> bool {
    let number = name.get(..3).is_some_and(|number| number.bytes().all(|byte| byte.is_ascii_digit()));
    number && name[3..].strip_prefix('-').is_some_and(is_step_id)
}

fn is_receipt(name: &str) -> bool {
    name.strip_suffix(".json").is_some_and(|number| number.len() == 4 && number.bytes().all(|byte| byte.is_ascii_digit()))
}

/// The run as Python reads it from its receipts (`reconstruct`), and where it stands now.
pub struct Status<'a> {
    pub reading: &'a Reading<'a>,
    pub files: &'a Files<'a>,
    pub run: &'a str,
}

impl Status<'_> {
    pub fn reply(&self, plan: &Plan) -> Result<J, Reason> {
        holds(self.files.list("compensation")?.is_empty())?;
        let approved = self.approved(plan)?;
        let receipts = self.receipts()?;
        let mut committed: BTreeMap<usize, &J> = BTreeMap::new();
        let mut failed: BTreeMap<usize, bool> = BTreeMap::new();
        for receipt in &receipts {
            // A receipt of a run without an approval, or of another shape, makes the run a blocked one.
            holds(approved)?;
            let at = match receipt.get("ordinal") {
                Some(J::Int(at)) => usize::try_from(*at).ok().filter(|at| *at < plan.steps.len()).ok_or(UNREAD)?,
                _ => return Err(UNREAD),
            };
            let operation = operation(plan, at);
            holds(
                receipt.get("version") == Some(&J::Int(1))
                    && matches!(receipt.get("attempt"), Some(J::Int(1..)))
                    && text(receipt.get("step_id"))? == plan.steps[at].id
                    && text(receipt.get("operation_id"))? == operation,
            )?;
            let outcome = text(receipt.get("outcome"))?;
            if self.reading.rules.committed.iter().any(|known| known == outcome) {
                self.committed(plan, at, &operation, receipt)?;
                holds(committed.insert(at, receipt).is_none_or(|before| before == receipt))?;
            } else {
                holds(outcome == "failed")?;
                exactly(receipt, &FAILED)?;
                text(receipt.get("error_code"))?;
                let Some(J::Bool(retryable)) = receipt.get("retryable") else { return Err(UNREAD) };
                failed.insert(at, *retryable);
            }
        }

        let refused = failed.iter().find(|(at, _)| !committed.contains_key(at)).map(|(at, retryable)| (*at, *retryable));
        let next = (0..plan.steps.len()).find(|at| !committed.contains_key(at));
        let (phase, then) = match refused {
            _ if next.is_none() => ("completed", None),
            Some((_, true)) => (if committed.is_empty() { "failed" } else { "partial" }, Some("resume")),
            Some((_, false)) if committed.is_empty() => ("failed", None),
            Some((_, false)) => ("partial", Some("propose-compensation")),
            None if !approved => ("proposed", Some("apply")),
            None => (if committed.is_empty() { "approved" } else { "executing" }, Some("resume")),
        };
        let (mut phase, mut recovery, mut active) = (phase, None, None);
        let prepared = self.prepared()?;
        if let Some(next) = next {
            let final_refusal = refused == Some((next, false));
            // A failed run is as its receipts say, but for a step that was refused for good: that one can still have
            // left its evidence.
            if refused.is_none() || final_refusal {
                let evidence = self.files.json(&format!("evidence/{}.json", operation(plan, next)))?;
                holds(evidence.is_none())?;
            }
            if refused.is_none() {
                active = Some(next);
                if let Some(at) = prepared.filter(|at| *at < plan.steps.len()) {
                    if plan.steps[at].kind.renames {
                        holds(self.files.json(&format!("prepared/{}.json", operation(plan, at)))?.is_none())?;
                    }
                    (phase, recovery, active) = ("executing", Some("retry-uncommitted"), Some(at));
                }
            }
        }

        let word = |word: Option<&str>| word.map_or(J::Null, J::str);
        let done = committed.keys().map(|at| J::str(&plan.steps[*at].id)).collect();
        let mut reply = vec![
            ("run_id", J::str(self.run)),
            ("plan_id", J::str(&plan.id)),
            ("plan_fingerprint", J::str(&plan.fingerprint)),
            ("phase", J::str(phase)),
            ("committed_steps", J::Arr(done)),
            ("failed_step", word(refused.map(|(at, _)| plan.steps[at].id.as_str()))),
            ("retryable", J::Bool(refused.is_some_and(|(_, retryable)| retryable))),
            ("receipts", J::Arr(receipts.clone())),
            ("next_action", word(then)),
            ("action", J::str("status")),
            ("mutated", J::Bool(false)),
            ("recovery", word(recovery)),
        ];
        reply.extend(active.map(|at| ("active_step", J::str(&plan.steps[at].id))));
        Ok(J::obj(reply))
    }

    /// `validated_approval`.
    fn approved(&self, plan: &Plan) -> Result<bool, Reason> {
        let Some(held) = self.files.json("approval.json")? else { return Ok(false) };
        exactly(&held, &["version", "run_id", "plan_id", "plan_fingerprint", "why", "approved_at", "compensation_plan_id"])?;
        worded(held.get("why"), self.reading.rules.why_chars, true)?;
        text(held.get("approved_at"))?;
        holds(
            held.get("version") == Some(&J::Int(1))
                && text(held.get("run_id"))? == self.run
                && text(held.get("plan_id"))? == plan.id
                && text(held.get("plan_fingerprint"))? == plan.fingerprint
                && held.get("compensation_plan_id") == Some(&J::Null),
        )?;
        Ok(true)
    }

    /// `_receipt_records`: by the name of the step's folder, then by attempt.
    fn receipts(&self) -> Result<Vec<J>, Reason> {
        let mut receipts = Vec::new();
        for (step, folder) in self.files.list("receipts")? {
            holds(folder && is_receipts(&step))?;
            for (name, folder) in self.files.list(&format!("receipts/{step}"))? {
                holds(!folder && is_receipt(&name))?;
                receipts.push(self.files.json(&format!("receipts/{step}/{name}"))?.ok_or(UNREAD)?);
            }
        }
        Ok(receipts)
    }

    /// The step that the run's state names as begun. A state that Python calls blocked goes back.
    fn prepared(&self) -> Result<Option<usize>, Reason> {
        let Some(state) = self.files.json("state.json")? else { return Ok(None) };
        object(Some(&state))?;
        holds(state.get("phase") != Some(&J::str("blocked")))?;
        match state.get("prepared") {
            Some(prepared @ J::Obj(_)) => match prepared.get("ordinal") {
                Some(J::Int(at)) => Ok(usize::try_from(*at).ok()),
                _ => Ok(None),
            },
            _ => Ok(None),
        }
    }

    /// The receipt of a committed step says what its evidence says, and the evidence is of this step and its binding.
    fn committed(&self, plan: &Plan, at: usize, operation: &str, receipt: &J) -> Result<(), Reason> {
        let step = &plan.steps[at];
        exactly(receipt, &COMMITTED)?;
        let witness = self.files.json(&format!("evidence/{operation}.json"))?.ok_or(UNREAD)?;
        self.witness(plan, at, operation, &witness)?;
        let effect = receipt.get("effect").ok_or(UNREAD)?;
        holds(receipt.get("result_digest") == witness.get("result_digest") && text(effect.get("kind"))? == step.kind_name)
    }

    /// `_validate_witness`.
    fn witness(&self, plan: &Plan, at: usize, operation: &str, witness: &J) -> Result<(), Reason> {
        let step = &plan.steps[at];
        let after = witness.get("after").ok_or(UNREAD)?;
        let basis = [
            ("version", J::Int(1)),
            ("run_id", J::str(self.run)),
            ("plan_id", J::str(&plan.id)),
            ("ordinal", J::Int(at as i64)),
            ("step_id", J::str(&step.id)),
            ("operation_id", J::str(operation)),
            ("before", J::Arr(array(step.binding.get("effect_before"))?.to_vec())),
            ("after", after.clone()),
            ("leaf_identity", J::str(&step.kind.leaf)),
            ("parent_compensation_plan_id", J::Null),
        ];
        let mut keys: Vec<&str> = basis.iter().map(|(key, _)| *key).collect();
        keys.extend(["result_digest", "committed_at"]);
        exactly(witness, &keys)?;
        holds(basis.iter().all(|(key, value)| witness.get(key) == Some(value)))?;
        holds(text(witness.get("result_digest"))? == digest(&J::obj(basis)))?;
        self.scope(step, &bounds(Some(after))?)
    }

    /// The step left what it was sealed to leave: the same paths, each there or gone.
    fn scope(&self, step: &Step, left: &[(String, Bound)]) -> Result<(), Reason> {
        let kept = |rows: &[(String, Bound)]| -> BTreeSet<(String, bool)> {
            rows.iter().map(|(path, bound)| (path.clone(), *bound == Bound::Absent)).collect()
        };
        for (path, bound) in left {
            holds(*bound != Bound::There)?;
            let Reading { targets, state, .. } = self.reading;
            holds(targets.path(path, step.append_only(), state)? == *path)?;
        }
        holds(kept(left).len() == left.len() && kept(left) == kept(&step.after))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_names_that_python_gives_are_receipts() {
        for name in ["000-a", "063-A.b_c-d", "999-0"] {
            assert!(is_receipts(name), "{name}");
        }
        for name in ["", "00-a", "000-", "000a", "0000-a", "000--a", "000-é", "é00-a"] {
            assert!(!is_receipts(name), "{name}");
        }
        assert!(is_receipt("0001.json"));
        for name in ["001.json", "0001.json.tmp", "00001.json", "000a.json", ".json"] {
            assert!(!is_receipt(name), "{name}");
        }
    }
}
