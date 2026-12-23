//! The parts that serve the work at hand: the task's pages and methods, the skills that fit it, and what recurs.

mod citations;
mod continuity;
mod corpus;
mod links;
mod methods;
mod near;
mod okapi;
mod ordering;
mod packing;
mod recurrence;
mod routing;
mod skills;
mod task;

use crate::protocol::{Reason, Record};

use super::parts::{Draft, Entry};
use super::Recall;

pub use corpus::{Corpora, Stand};
pub use methods::Rules as WordRules;

pub const PARTS: &[Entry] = &[
    // `context_task.compile_context` over `working_set.task_candidates`.
    Entry::ported("task_context", &["map", "turn_slice"], task::admit),
    // `context_views._recurrence_block`.
    Entry::ported("recurrence", &["map", "turn_slice", "task_context"], recurrence::admit),
    // `skills_context.compile_listing` and `finish`.
    Entry::ported("skills", &["task_context", "domain_profiles"], skills::admit),
    // `context_task.continuity_token` and `working_set_runtime.maps_continuity_state`.
    Entry::ported("continuity", &["map", "stance", "skills", "task_context", "domain_registers"], continuity::admit),
    // `commands._cite_packet_leads`.
    Entry::ported("citations", &["turn_slice", "subject_records", "records"], citations::admit),
    // `capture_carrier.stamp`, for both blocks.
    Entry::ported("continuity_stamp", &["continuity", "capture_policy", "capture_scopes"], continuity::stamp),
];

/// Record a served line, so that the door decides the release of its page.
fn record(recall: &Recall, draft: &mut Draft, path: &str, unit: &str, fragment: String) -> Result<(), Reason> {
    // A collection's manifest has no revision among the pages.
    let revision = if recall.pages.in_layer(path) { recall.generation(path)? } else { recall.pages.revision(path)? };
    draft.records.push(Record { path: path.to_owned(), unit: unit.to_owned(), revision, fragment });
    Ok(())
}
