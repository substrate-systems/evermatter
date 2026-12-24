//! The parts that serve what is dated, counted or told once: the agenda, the Records rows, and the notices.

mod aged;
mod agenda;
mod carried;
mod due;
mod manifest;
mod owner;
pub(super) mod records;
mod subject;
mod vocabulary;

use serde::Deserialize;
use serde_json::Value;

use super::asked::Asked;
use super::parts::{rules, Draft, Entry, Part};
use super::Recall;
use crate::protocol::Reason;
pub use carried::Holds;

pub const PARTS: &[Entry] = &[
    // `agenda.prepare`, `reserve` and `attach`.
    Entry::ported("agenda", &[], agenda::admit),
    // `subject_records.reserve` and `for_packet`.
    Entry::ported("subject_records", &["turn_slice"], subject::admit),
    // `records_digest.linked_collections` and `reaches_strongly`.
    Entry::ported("records_links", &["turn_slice", "task_context", "skills"], records::admit_links),
    // `records_digest.for_packet`.
    Entry::ported(
        "records",
        &["turn_slice", "task_context", "skills", "records_links", "next_action", "subject_records"],
        records::admit,
    ),
    // `due_state.for_activation`.
    Entry::ported("relevant_due_refs", &["turn_slice"], due::admit),
    // `upkeep.for_packet`.
    Entry::ported("upkeep", &[], upkeep),
    // `sensed_model.for_packet` adds to the packet's `anchors`, and a packet in the maps mode has none.
    Entry::ported("sensed_model", &[], nothing),
    // `episode_nudge.on_activation`.
    Entry::ported("episode_due", &[], episode_due),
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
    Entry::ported("vocabulary_delta", &[], vocabulary::admit),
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

/// A block that is recorded as it is delivered, so the worker serves the recall that may bring one.
fn delivered(sent: Option<&Value>, reason: Reason) -> Result<Box<dyn Part>, Reason> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Delivered {
        due: bool,
    }
    let Delivered { due } = rules(sent)?;
    if due { Err(reason) } else { Ok(Box::new(Nothing)) }
}

fn upkeep(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    delivered(sent, Reason::UpkeepDue)
}

fn episode_due(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    delivered(sent, Reason::EpisodeDue)
}

fn nothing(_asked: &Asked, _sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Nothing))
}
