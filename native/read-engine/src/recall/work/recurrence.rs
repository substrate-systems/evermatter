//! What went wrong several times before and is still open, on the pages that this recall serves
//! (`context_views._recurrence_block`).

use std::collections::HashSet;

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::asked::Asked;
use crate::recall::parts::{self, Draft, Part};
use crate::recall::{pyjson, Recall};

/// The most groups that a packet tells of.
const MOST: usize = 2;
/// What a served page's item may name it by (`context_views._served_paths_and_refs`).
const NAMES: [&str; 4] = ["source_ref", "read_ref", "ref", "path"];

/// One group of the worker's due state (`due_state.recurrence_view`), in the order in which a packet tells of them.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Group {
    path: String,
    #[serde(rename = "ref")]
    reference: String,
    collection: String,
    /// The collection's manifest claims the pages of a project.
    by_project: bool,
    /// The JSON text of what a packet tells of the group.
    pointer: String,
}

struct Recurrence {
    groups: Vec<Group>,
}

pub fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Recurrence { groups: parts::rules(sent)? }))
}

impl Part for Recurrence {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        if self.groups.is_empty() {
            return Ok(());
        }
        let mut served = HashSet::new();
        if let Some(block) = draft.get("task_context") {
            let methods = block.get("methods").and_then(|methods| methods.get("items"));
            for items in [block.get("candidates"), methods].into_iter().flatten() {
                let J::Arr(items) = items else { return Err(Reason::NotPorted) };
                served.extend(items.iter().flat_map(|item| NAMES.map(|name| item.get(name))).filter_map(|name| {
                    match name {
                        Some(J::Str(name)) if !name.is_empty() => Some(name.as_str()),
                        _ => None,
                    }
                }));
            }
        }
        let mut told = Vec::new();
        for group in &self.groups {
            if [&group.path, &group.reference, &group.collection].iter().any(|name| served.contains(name.as_str())) {
                told.push(group);
            } else if group.by_project && !served.is_empty() {
                // Python reads the project of a served page from its file, which can differ from the stored page.
                return Err(Reason::NotPorted);
            }
        }
        let (mut items, mut over, mut omitted, mut used) = (Vec::new(), Vec::new(), 0, draft.used);
        for group in told.iter().take(MOST) {
            let pointer = J::from_compact(&group.pointer).ok_or(Reason::BadFrame)?;
            let (whole, short) =
                (pyjson::sorted_as_written(&pointer)?.chars().count() as i64 + 1, group.reference.chars().count() as i64 + 4);
            if used + whole <= draft.limit {
                items.push(pointer);
                used += whole;
            } else if used + short <= draft.limit {
                over.push(J::str(&group.reference));
                used += short;
            } else {
                omitted += 1;
            }
        }
        if items.is_empty() && over.is_empty() {
            return Ok(());
        }
        draft.used = used;
        // A group can be told because its collection is served, and then nothing else names its page.
        for group in told.iter().take(MOST) {
            super::record(recall, draft, &group.path, &group.reference, String::new())?;
        }
        draft.put(
            "recurrence",
            J::obj([("items", J::Arr(items)), ("overflow_refs", J::Arr(over)), ("omitted", J::Int(omitted))]),
        )
    }
}
