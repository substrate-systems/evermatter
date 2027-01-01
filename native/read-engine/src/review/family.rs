//! The disposition of one family of signals (`commands._set_family_disposition` with
//! `review_state.ReviewStateStore.set_disposition`): how loud a kind of advice may be.
//!
//! The families that exist, and those that ship with a disposition of their own, come with the call.

use serde::Deserialize;

use super::advisory::{named, replacing, state_name};
use super::dispose::{dispose, Choice, Disposition};
use super::state::{self, Outcome, Place};
use super::{lower, reason, strip, Applied, Rules, J};
use crate::protocol::Principal;

/// The arguments of a family's decision. One with any other argument is not for this module.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Call {
    #[serde(rename = "ref")]
    reference: String,
    action: String,
    until: Option<String>,
    why: Option<String>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Names {
    /// `context_refs.SCHEMES`.
    schemes: Vec<String>,
    /// `review_state.FAMILY_NAMESPACE`, and the start of the reference that a reply gives.
    namespace: String,
    prefix: String,
    /// `review_state.registered_families()`, and the families of `DEFAULT_DISPOSITIONS`.
    registered: Vec<String>,
    shipped: Vec<String>,
    /// `review_state.DISPOSITIONS`, and the one that clears the record.
    dispositions: Vec<String>,
    normal: String,
}

/// Why nothing changed.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refusal {
    NotOwner,
    ConnectorBoundary,
    /// Not the reference of a family.
    OtherReference,
    /// A family that is not registered. Its letters count.
    Family,
    /// No disposition, or one with a date.
    Action,
    /// A family is quieted only for a reason of the closed vocabulary.
    Reason,
    State(state::Refusal),
}

impl Refusal {
    pub fn as_str(self) -> &'static str {
        match self {
            Refusal::NotOwner => "not_owner",
            Refusal::ConnectorBoundary => "connector_boundary",
            Refusal::OtherReference => "other_reference",
            Refusal::Family => "family",
            Refusal::Action => "action",
            Refusal::Reason => "reason",
            Refusal::State(refusal) => state_name(refusal),
        }
    }
}

impl From<super::Refusal> for Refusal {
    fn from(refusal: super::Refusal) -> Refusal {
        Refusal::State(state::Refusal::Change(refusal))
    }
}

/// Save the disposition. `now` is the caller's clock as ISO text with its offset.
pub fn decide(who: &Principal, place: &Place, call: &Call, now: &str, names: &Names, rules: &Rules) -> Result<Outcome, Refusal> {
    if !who.is_owner {
        return Err(Refusal::NotOwner);
    }
    if !who.reads_everything() {
        return Err(Refusal::ConnectorBoundary);
    }
    let family = strip(named(&call.reference, &names.schemes, &names.namespace).ok_or(Refusal::OtherReference)?);
    if !names.registered.iter().any(|registered| registered == family) {
        return Err(Refusal::Family);
    }
    let disposition = lower(strip(&call.action));
    if !names.dispositions.contains(&disposition) || call.until.as_deref().is_some_and(|until| !until.is_empty()) {
        return Err(Refusal::Action);
    }
    let why = call.why.as_deref().map(strip).filter(|why| !why.is_empty());
    let reason = reason(why, rules);
    if disposition != names.normal && reason == rules.default_reason {
        return Err(Refusal::Reason);
    }
    let asked = Disposition {
        family: family.to_owned(),
        now: now.to_owned(),
        choice: Some(Choice {
            reason: reason.to_owned(),
            why: why.map(str::to_owned),
            origin: rules.manual.clone(),
            clears: disposition == names.normal,
            is_kept: names.shipped.iter().any(|shipped| shipped == family),
            disposition,
        }),
    };
    super::clock(now, rules)?; // a bad clock waits for no lock
    replacing(place, rules, Refusal::State, |stored| {
        let Applied { bytes, reply } = dispose(stored, &asked, rules)?;
        let J::Obj(record) = reply else { unreachable!("a choice that is stored answers with its record") };
        let reference = ("ref".to_owned(), J::Str(format!("{}{family}", names.prefix)));
        Ok(Applied { bytes, reply: J::Obj(std::iter::once(reference).chain(record).collect()) })
    })
}
