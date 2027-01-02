//! What one part hands to a later one beside the packet (`Draft::hold` and `Draft::held`). The types stand here, so that
//! the folder that makes a value and the folder that reads it share no other file.

use std::collections::{BTreeMap, BTreeSet};

use crate::json::J;

/// The path and the reference of each page that the turn slice serves, in its order.
pub struct Listed(pub Vec<(String, String)>);

/// The pages that the task context serves, and why it stopped before it knew them all (`context_task.Reach`).
pub struct Reached {
    pub pages: BTreeSet<String>,
    pub gap: Option<String>,
}

/// The domains of the profiles that the turn touches, each with those above it (`domain_profiles.Reading.domains`).
pub struct Touched(pub Vec<String>);

/// The pages of the profiles that the block read, also of those that it had no room for
/// (`domain_profiles.touched_pages`).
pub struct Profiled(pub BTreeSet<String>);

/// What the caller holds of each block once this packet has served it, for the packet's continuity token: the stance's
/// generation (`working_set_runtime.held_session_generation`), and those of the profiles and of the registers by their
/// domains (`held_profile_generations` and `held_register_generations`).
pub struct HeldStance(pub Option<String>);
pub struct HeldProfiles(pub Vec<(String, String)>);
pub struct HeldRegisters(pub Vec<(String, String)>);

/// The Records collections that the leads link, each by its manifest's path with the lead's reference, and whether the
/// packet reaches any collection strongly (`records_digest.linked_collections` and `reaches_strongly`).
pub struct Linked {
    pub collections: Vec<(String, String)>,
    pub strongly: bool,
}

/// Whether rows of a reached collection could not be read, so that a name in them may stand there unseen.
pub struct Unread(pub bool);

/// The collections whose rows the Records block cut, each by its title with the arguments of the call that reads them,
/// spelled for the caller's surface (`records_digest.Cut`).
pub struct Cuts(pub Vec<(String, J)>);

/// The agenda's counts in one sentence, which the reply's `user_summary` ends with (`agenda.counts_line`).
pub struct AgendaLine(pub String);

/// The collections and link fields whose rows a ledger entry lists already, by the lead's reference
/// (`subject_records.for_packet`).
pub struct Ledgers(pub BTreeMap<String, BTreeSet<(String, String)>>);
