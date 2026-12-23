//! What one part hands to a later one beside the packet (`Draft::hold` and `Draft::held`). The types stand here, so that
//! the folder that makes a value and the folder that reads it share no other file.

#![allow(dead_code, reason = "the parts that are not ported yet hand these over")]

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;

use super::parts::Draft;

/// The path and the reference of each page that the turn slice serves, in its order.
pub struct Listed(pub Vec<(String, String)>);

/// The pages that the task context serves, and why it stopped before it knew them all (`context_task.Reach`).
#[derive(Clone, Debug, Deserialize)]
pub struct Reached {
    pub pages: BTreeSet<String>,
    pub gap: Option<String>,
}

/// The references of the skills that the listing of this generation offers, by a line or by name (`skills_context.offered_refs`).
pub struct Offered(pub Vec<String>);

/// The domains of the profiles that the turn touches, each with those above it (`domain_profiles.Reading.domains`).
#[derive(Clone, Debug, Deserialize)]
pub struct Touched(pub Vec<String>);

/// What the caller holds of each block once this packet has served it, for the packet's continuity token: the stance's
/// generation (`working_set_runtime.held_session_generation`), and those of the profiles and of the registers by their
/// domains (`held_profile_generations` and `held_register_generations`).
#[derive(Clone, Debug, Deserialize)]
pub struct HeldStance(pub Option<String>);
#[derive(Clone, Debug, Deserialize)]
pub struct HeldProfiles(pub Vec<(String, String)>);
#[derive(Clone, Debug, Deserialize)]
pub struct HeldRegisters(pub Vec<(String, String)>);

/// The Records collections that the leads link, each by its manifest's path with the lead's reference, and whether the
/// packet reaches any collection strongly (`records_digest.linked_collections` and `reaches_strongly`).
#[derive(Clone, Debug, Deserialize)]
pub struct Linked {
    pub collections: Vec<(String, String)>,
    pub strongly: bool,
}

/// The collections whose rows the Records block cut, each by its title with the arguments of the call that reads them,
/// spelled for the caller's surface (`records_digest.Cut`).
pub struct Cuts(pub Vec<(String, J)>);

/// The agenda's counts in one sentence, which the reply's `user_summary` ends with (`agenda.counts_line`).
#[derive(Clone, Debug, Deserialize)]
pub struct AgendaLine(pub String);

/// The collections and link fields whose rows a ledger entry lists already, by the lead's reference
/// (`subject_records.for_packet`).
#[derive(Clone, Debug, Deserialize)]
pub struct Ledgers(pub BTreeMap<String, BTreeSet<(String, String)>>);

/// What Python's recall has of the parts that are missing, and all that one part hands to another. A trial brings it, so
/// that a part can be compared before the ones that it reads are ported.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Stands {
    /// The blocks of the missing parts, as the JSON text of one object by the packet's keys.
    blocks: String,
    reached: Reached,
    touched: Touched,
    stance: HeldStance,
    profiles: HeldProfiles,
    registers: HeldRegisters,
    linked: Linked,
    /// Each title with the JSON text of its call's arguments, whose keys stand in their own order.
    cuts: Vec<(String, String)>,
    agenda: AgendaLine,
    ledgers: Ledgers,
}

impl Stands {
    /// Give the packet all of it. A part that runs replaces what it makes itself.
    pub fn stand(&self, draft: &mut Draft) -> Result<(), Reason> {
        let read = |text: &str| J::from_compact(text).ok_or(Reason::BadFrame);
        let J::Obj(blocks) = read(&self.blocks)? else { return Err(Reason::BadFrame) };
        for (key, block) in blocks {
            draft.put(&key, block)?;
        }
        let cuts = self.cuts.iter().map(|(title, args)| read(args).map(|args| (title.clone(), args)));
        draft.hold(Cuts(cuts.collect::<Result<_, _>>()?));
        draft.hold(self.reached.clone());
        draft.hold(self.touched.clone());
        draft.hold(self.stance.clone());
        draft.hold(self.profiles.clone());
        draft.hold(self.registers.clone());
        draft.hold(self.linked.clone());
        draft.hold(self.agenda.clone());
        draft.hold(self.ledgers.clone());
        Ok(())
    }
}
