//! The parts that serve single units of a page (the stance, the rules in force, the positions and the profiles), and
//! those that open and close the packet.

use super::parts::Entry;

pub const PARTS: &[Entry] = &[
    // `stance.compile_block`.
    Entry::missing("stance", &[]),
    // `standing_rules.compile_block`.
    Entry::missing("standing_rules", &["turn_slice"]),
    // `positions.compile_block`.
    Entry::missing("positions", &["task_context"]),
    // `domain_profiles.read` and `compile_block`.
    Entry::missing("domain_profiles", &[]),
    // `domain_registers.compile_block`.
    Entry::missing("domain_registers", &["domain_profiles"]),
    // `read_next_action.attach`.
    Entry::missing("next_action", &["turn_slice", "task_context", "positions", "skills", "records_links"]),
    // `read_next_action.settle_records`.
    Entry::missing("next_action_settled", &["next_action", "records"]),
    // `working_set_heat.client_label`.
    Entry::missing("initiator", &[]),
    // `recall_summary.attach`.
    Entry::missing("user_summary", &["next_action", "agenda", "records", "registry_notice"]),
    // The budget, the generation and the abstention, once every other key is in the packet
    // (`working_set.abstained_packet` and `context_views.serialized_chars`).
    Entry::missing("packet", &["map", "user_summary"]),
    // The served context, the query log and the usage that the worker writes for the engine.
    Entry::missing("log", &["packet"]),
];
