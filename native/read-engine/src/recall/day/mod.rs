//! The parts that serve what is dated, counted or told once: the agenda, the Records rows, and the notices.

use super::parts::Entry;

pub const PARTS: &[Entry] = &[
    // `agenda.prepare`, `reserve` and `attach`.
    Entry::missing("agenda", &[]),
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
    // `sensed_model.for_packet`.
    Entry::missing("sensed_model", &[]),
    // `episode_nudge.on_activation`.
    Entry::missing("episode_due", &[]),
    // `read_next_action.later_turns_reserve` and `attach_later_turns`.
    Entry::missing("later_turns", &[]),
    // `capture_carrier.current`.
    Entry::missing("capture_policy", &[]),
    // `capture_carrier.scopes_current`.
    Entry::missing("capture_scopes", &["capture_policy"]),
    // `hook_cadence_carrier.current`.
    Entry::missing("hook_cadence", &["capture_scopes"]),
    // `owner_identity.block_for_caller`.
    Entry::missing("owner_page", &[]),
    // `vocabulary_delta.for_packet`.
    Entry::missing("vocabulary_delta", &[]),
    // `vault_store.read.request_registry_notice`.
    Entry::missing("registry_notice", &[]),
];
