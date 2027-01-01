//! What one part hands to a later one beside the packet (`Draft::hold` and `Draft::held`). The types stand here, so that
//! the folder that makes a value and the folder that reads it share no other file.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use crate::json::J;
use crate::search::words::Unit;

/// The path and the reference of each page that the turn slice serves, in its order.
pub struct Listed(pub Vec<(String, String)>);

/// The pages that the task context serves, and why it stopped before it knew them all (`context_task.Reach`).
pub struct Reached {
    pub pages: BTreeSet<String>,
    pub gap: Option<String>,
}

/// What the search for the task's pages learnt of the turn, for the block that ranks single lines of those pages
/// (`working_set.MessageReading`, and `context_task.Reach.leads`).
#[derive(Default)]
pub struct Message {
    /// The pages of the leads that the task context serves, best first, without those that only a link names.
    pub leads: Vec<String>,
    /// The turn's words.
    pub units: Vec<Unit>,
    /// How many pages its words were looked up in, and how many of these hold each stem.
    pub pages: usize,
    pub frequencies: HashMap<String, usize>,
    /// The stems that stand on too many of these pages to tell one from another.
    pub common: HashSet<String>,
    /// Whether its vector was compared with the pages that may lead.
    pub near: bool,
    /// The identities of the pages that a person approved or refused as a method.
    pub decided: HashSet<String>,
}

/// The domains of the profiles that the turn touches, each with those above it (`domain_profiles.Reading.domains`).
pub struct Touched(pub Vec<String>);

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
