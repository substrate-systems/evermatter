//! The parts that serve what is dated, counted or told once: the agenda, the Records rows, and the notices.

mod agenda;
mod carried;
mod manifest;
mod owner;

use serde_json::Value;

use super::asked::Asked;
use super::parts::{Draft, Entry, Part};
use super::Recall;
use crate::protocol::Reason;

#[allow(unused_imports, reason = "the packet's token names these digests, and it is not ported yet")]
pub use carried::Holds;

pub const PARTS: &[Entry] = &[
    // `agenda.prepare`, `reserve` and `attach`.
    Entry::ported("agenda", &[], agenda::admit),
    // `subject_records.reserve` and `for_packet`.
    Entry::missing("subject_records", &["turn_slice"]),
    // `records_digest.linked_collections` and `reaches_strongly`.
    Entry::missing("records_links", &["turn_slice", "task_context"]),
    // `records_digest.for_packet`.
    Entry::missing("records", &["records_links", "next_action", "subject_records"]),
    // `due_state.for_activation`.
    Entry::missing("relevant_due_refs", &["turn_slice", "task_context"]),
    // `upkeep.for_packet`.
    Entry::missing("upkeep", &[]),
    // `sensed_model.for_packet` adds to the packet's `anchors`, and a packet in the maps mode has none.
    Entry::ported("sensed_model", &[], nothing),
    // `episode_nudge.on_activation`.
    Entry::missing("episode_due", &[]),
    // `read_next_action.later_turns_reserve` and `attach_later_turns`.
    Entry::ported("later_turns", &[], carried::later_turns),
    // `capture_carrier.current`.
    Entry::ported("capture_policy", &[], carried::capture_policy),
    // `capture_carrier.scopes_current`.
    Entry::ported("capture_scopes", &["capture_policy"], carried::capture_scopes),
    // `hook_cadence_carrier.current`.
    Entry::ported("hook_cadence", &["capture_scopes"], carried::hook_cadence),
    // `owner_identity.block_for_caller`.
    Entry::ported("owner_page", &[], owner::admit),
    // `vocabulary_delta.for_packet`.
    Entry::missing("vocabulary_delta", &[]),
    // `vault_store.read.request_registry_notice` speaks while stored rows are behind. `search::current` refuses then.
    Entry::ported("registry_notice", &[], nothing),
];

/// A part that adds nothing to any recall that the engine serves.
struct Nothing;

impl Part for Nothing {
    fn attach(&self, _recall: &Recall, _draft: &mut Draft) -> Result<(), Reason> {
        Ok(())
    }
}

fn nothing(_asked: &Asked, _sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Nothing))
}
