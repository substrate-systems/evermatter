//! The parts that serve the work at hand: the task's pages and methods, the skills that fit it, and what recurs.

use super::parts::Entry;

pub const PARTS: &[Entry] = &[
    // `context_task.compile_context` over `working_set.task_candidates`.
    Entry::missing("task_context", &["map", "turn_slice"]),
    // `context_views._recurrence_block`.
    Entry::missing("recurrence", &["map", "turn_slice", "task_context"]),
    // `skills_context.compile_listing` and `finish`.
    Entry::missing("skills", &["task_context", "domain_profiles"]),
    // `context_task.continuity_token` and `working_set_runtime.maps_continuity_state`.
    Entry::missing("continuity", &["map", "stance", "skills", "task_context", "domain_registers"]),
    // `commands._cite_packet_leads`.
    Entry::missing("citations", &["turn_slice", "subject_records", "records"]),
    // `capture_carrier.stamp`, for both blocks.
    Entry::missing("continuity_stamp", &["continuity", "capture_policy", "capture_scopes"]),
];
