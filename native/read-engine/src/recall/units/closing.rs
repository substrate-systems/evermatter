//! What closes the packet once its blocks stand: who asked, the budget and the generation, and the row that the worker
//! logs (`op_activate_context`).

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::asked::Asked;
use crate::recall::handed::Unread;
use crate::recall::parts::{rules, Draft, Entry, Part};
use crate::recall::slice::Intent;
use crate::recall::Recall;

pub const INITIATOR: Entry = Entry::ported("initiator", &[], admit_initiator);
pub const PART: Entry = Entry::ported("packet", &["map", "turn_slice"], admit);
pub const LOG: Entry = Entry::ported("log", &["packet"], admit_log);

/// The `trigger` of a recall whose agent looks for a new subject in the same turn.
const REFRESH: &str = "task_refresh";

/// The caller's own name for itself, empty when it gives none that Python takes (`working_set_heat.client_label`).
struct Initiator(String);

fn admit_initiator(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Initiator(rules(sent)?)))
}

impl Part for Initiator {
    fn attach(&self, _: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        if self.0.is_empty() {
            return Ok(());
        }
        draft.put("initiator", J::str(&self.0))
    }
}

/// `read_engine_recall_units._packet`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Sent {
    /// The JSON text of the two blocks that say which roles and conventions are in force, in Python's order.
    generation: String,
}

struct Packet {
    generation: Vec<(String, J)>,
    refresh: bool,
}

fn admit(asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    match J::from_compact(&rules::<Sent>(sent)?.generation) {
        Some(J::Obj(generation)) => Ok(Box::new(Packet { generation, refresh: asked.refresh })),
        _ => Err(Reason::BadFrame),
    }
}

impl Part for Packet {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let map = draft.get("map").and_then(|map| map.get("generation")).ok_or(Reason::NotPorted)?.clone();
        // A map from older rows names their state, and says that it is behind (`context_views._built_at`).
        let (state, built, behind) = match &recall.trail {
            Some(trail) => (&trail.freshness_key, trail.index_generation, Some(("index_stale", J::Bool(true)))),
            None => (&recall.stamp, recall.anchors.token.generation(), None),
        };
        // The four that `_op_activate_context_body` starts from. The roles' own block then says two of them again.
        let mut generation: Vec<(String, J)> = Vec::new();
        let opened = [
            ("freshness_key", J::str(state)),
            ("index_generation", J::Int(built)),
            ("roles_hash", J::Null),
            ("continuity", J::str(&recall.asked.token.state)),
        ];
        let closed = [("map_generation", map), ("continuity_thread", J::str("absent")), ("conversation", J::str(&recall.frame.conversation.state))];
        let named = |entry: (&str, J)| (entry.0.to_owned(), entry.1);
        let closed = behind.into_iter().chain(closed);
        for (key, value) in opened.into_iter().map(named).chain(self.generation.clone()).chain(closed.map(named)) {
            match generation.iter_mut().find(|(known, _)| *known == key) {
                Some((_, held)) => *held = value,
                None => generation.push((key, value)),
            }
        }
        if let Some(names) = &recall.names {
            let status = match () {
                _ if names.cut || draft.held::<Unread>().is_ok_and(|rows| rows.0) => "incomplete",
                _ if names.uncovered || recall.filed => "uncovered",
                _ => "complete",
            };
            generation.push(("row_names".to_owned(), J::str(status)));
            if let Some(title) = &names.weak {
                generation.push(("weak_row_name".to_owned(), J::str(title)));
            }
        }
        draft.put("generation", J::Obj(generation))?;
        draft.put("abstained", J::Bool(false))?;
        if self.refresh {
            let Intent(status) = *draft.held()?;
            draft.put("trigger", J::str(REFRESH))?;
            draft.put("intent_resolution", J::obj([("status", J::str(status))]))?;
        }
        draft.emit_references();
        let budget = |rest: Option<(&'static str, J)>, draft: &Draft| {
            J::obj([("limit_chars", J::Int(draft.limit)), ("used_chars", J::Int(draft.used))].into_iter().chain(rest))
        };
        draft.put("budget", budget(None, draft))?;
        // The length of the packet as it stands without this count.
        let chars = J::Int(draft.chars());
        draft.put("budget", budget(Some(("serialized_chars", chars)), draft))
    }
}

/// The row that the worker writes of a recall it served (`query_log.log_activation_call`). The rest of the row comes from
/// the reply and from the request, which the worker has.
struct Log {
    trigger: &'static str,
}

fn admit_log(asked: &Asked, _: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Log { trigger: if asked.refresh { REFRESH } else { "user_turn" } }))
}

impl Part for Log {
    fn attach(&self, _: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        draft.intents.push(J::obj([
            ("kind", J::str("query_log")),
            ("tool", J::str("activate_context")),
            ("trigger", J::str(self.trigger)),
        ]));
        Ok(())
    }
}
