//! The disposition of one family of signals (`commands._set_family_disposition` with
//! `review_state.ReviewStateStore.set_disposition`): how loud a kind of advice may be.
//!
//! The families that exist, and those that ship with a disposition of their own, come with the call.

use serde::Deserialize;

use super::advisory::{named, replacing, state_name};
use super::state::{self, Outcome, Place};
use super::{
    at, compact_if_due, entries_of, loaded, lower, micros, object, put, read_iso, reason, settled, stamp, strip, text,
    write, Applied, Iso, Rules, J,
};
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
    /// The mark of an earlier offer is no text. No release wrote such a mark.
    Offer,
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
            Refusal::Offer => "offer",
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
    let now = match read_iso(now) {
        Ok(Some(Iso::Instant(moment))) if moment.offset.is_some() => micros(&moment).ok_or(super::Refusal::Clock)?,
        _ => return Err(super::Refusal::Clock.into()),
    };
    let mut record = vec![
        ("family", J::str(family)),
        ("disposition", J::str(&disposition)),
        ("reason", J::str(reason)),
        ("why", why.map_or(J::Null, J::str)),
        ("updated_at", J::Str(stamp(now))),
        ("origin", J::str(&rules.manual)),
    ];
    replacing(place, rules, Refusal::State, |stored| {
        let mut payload = loaded(stored, rules)?;
        let held = object(&mut payload, "dispositions").ok_or(super::Refusal::StateInvalid)?;
        let mut reply = vec![("ref", J::Str(format!("{}{family}", names.prefix)))];
        if disposition == names.normal {
            let is_cleared = at(held, family).is_some_and(|record| *record != J::Null);
            held.retain(|(name, _)| name != family);
            if names.shipped.iter().any(|shipped| shipped == family) {
                // The person's `normal` outlives the disposition that the family ships with.
                put(held, family, settled(J::obj(record.clone())));
            }
            reply.extend(record);
            reply.push(("cleared", J::Bool(is_cleared)));
            let resets = object(&mut payload, "adaptation_resets").ok_or(super::Refusal::StateInvalid)?;
            put(resets, family, J::Str(stamp(now)));
        } else {
            // The offer to quiet a family is made once, so its mark stays. The reply does not say whose result made it.
            let previous = entries_of(at(held, family));
            let carrier = previous.and_then(|row| at(row, "_quiet_offer_carrier")).filter(|carrier| matches!(carrier, J::Obj(_)));
            let offered = match previous.and_then(|row| at(row, "quiet_offered_at")) {
                None | Some(J::Null) => None,
                Some(offered) => Some(text(offered).ok_or(Refusal::Offer)?).filter(|offered| !offered.is_empty()),
            };
            record.extend(offered.map(|offered| ("quiet_offered_at", J::str(offered))));
            reply.extend(record.clone());
            record.extend(offered.and(carrier).map(|carrier| ("_quiet_offer_carrier", carrier.clone())));
            put(held, family, settled(J::obj(record)));
        }
        compact_if_due(&mut payload, stored.map_or(0, <[u8]>::len), now, rules)?;
        let mut bytes = String::new();
        write(&J::Obj(payload), 0, &mut bytes);
        bytes.push('\n');
        Ok(Applied { bytes, reply: J::obj(reply) })
    })
}
