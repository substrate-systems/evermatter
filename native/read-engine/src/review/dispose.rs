//! The standing choice for one family of notices, as a function from the bytes of `.review-state.json` to its new bytes
//! (`review_state.ReviewStateStore.set_disposition` and `remove_disposition`). Python has judged the words and split the
//! reason before the call, and says what each word does here, so no word of the vocabulary stands in this file.

use serde::Deserialize;

use super::{at, clock, compact_if_due, encoded, loaded, object, put, settled, stamp, state, text, Applied, Entries, Refusal, Rules};
use crate::json::J;
use crate::save::lease::boot_ns;
use crate::settings::file::digest;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Disposition {
    pub family: String,
    /// The caller's clock as ISO text with its offset.
    pub now: String,
    /// None takes the choice away, so that the family has its default again.
    pub choice: Option<Choice>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Choice {
    pub disposition: String,
    pub reason: String,
    pub why: Option<String>,
    pub origin: String,
    /// The choice ends an earlier one and begins a new count of what the person does with the family.
    pub clears: bool,
    /// A choice that clears is kept all the same, because the default of the family says otherwise.
    pub is_kept: bool,
}

/// The time at which the family's quiet state was offered, which a later choice keeps, and what carried the offer.
const OFFERED: &str = "quiet_offered_at";
const CARRIER: &str = "_quiet_offer_carrier";

/// Save one choice in the state with the digest `expected`, and answer with the digest of the new one too. Nothing is
/// written once `boot_ns` has passed `until`, so that no late change lands over a later one.
pub fn save(
    place: &state::Place, expected: &str, asked: &Disposition, rules: &Rules, until: u64,
) -> Result<(state::Outcome, String), state::Refusal> {
    let mut made = String::new();
    let outcome = state::replace(place, rules.state_read_limit, |stored| {
        // Inside the lock, and so after the wait for it.
        if boot_ns() >= until {
            return Err(Refusal::Late);
        }
        if digest(stored) != expected {
            return Err(Refusal::Moved);
        }
        let applied = dispose(stored, asked, rules)?;
        made = digest(Some(applied.bytes.as_bytes()));
        Ok(applied)
    })?;
    Ok((outcome, made))
}

/// The bytes of the state after one choice, and the record that Python's writer returns.
pub fn dispose(stored: Option<&[u8]>, asked: &Disposition, rules: &Rules) -> Result<Applied, Refusal> {
    let now = clock(&asked.now, rules)?;
    let mut payload = loaded(stored, rules)?;
    let held = object(&mut payload, "dispositions").ok_or(Refusal::StateInvalid)?;
    let before = taken(held, &asked.family).filter(|record| *record != J::Null);
    let reply = match &asked.choice {
        None => match before {
            Some(J::Obj(record)) => shown(record),
            _ => return Err(Refusal::Unrecorded),
        },
        Some(choice) => {
            let origin = if rules.origins.contains(&choice.origin) { &choice.origin } else { &rules.manual };
            let mut record = vec![
                ("family".to_owned(), J::str(&asked.family)),
                ("disposition".to_owned(), J::str(&choice.disposition)),
                ("reason".to_owned(), J::str(&choice.reason)),
                ("why".to_owned(), choice.why.as_deref().map_or(J::Null, J::str)),
                ("updated_at".to_owned(), J::Str(stamp(now))),
                ("origin".to_owned(), J::str(origin)),
            ];
            if choice.clears {
                if choice.is_kept {
                    put(held, &asked.family, settled(J::Obj(record.clone())));
                }
                record.push(("cleared".to_owned(), J::Bool(before.is_some())));
                let resets = object(&mut payload, "adaptation_resets").ok_or(Refusal::StateInvalid)?;
                put(resets, &asked.family, J::Str(stamp(now)));
            } else {
                if let Some(J::Obj(before)) = &before {
                    let offered = at(before, OFFERED).filter(|offered| **offered != J::Null);
                    let offered = offered.map(|offered| text(offered).ok_or(Refusal::Offer)).transpose()?;
                    if let Some(offered) = offered.filter(|offered| !offered.is_empty()) {
                        record.push((OFFERED.to_owned(), J::str(offered)));
                        if let Some(carrier @ J::Obj(_)) = at(before, CARRIER) {
                            record.push((CARRIER.to_owned(), carrier.clone()));
                        }
                    }
                }
                put(held, &asked.family, settled(J::Obj(record.clone())));
            }
            shown(record)
        }
    };
    compact_if_due(&mut payload, stored.map_or(0, <[u8]>::len), now, rules)?;
    Ok(Applied { bytes: encoded(payload), reply })
}

/// `dict.pop` of sorted entries.
fn taken(entries: &mut Entries, key: &str) -> Option<J> {
    let place = entries.binary_search_by(|(held, _)| held.as_str().cmp(key)).ok()?;
    Some(entries.remove(place).1)
}

/// A record as its caller gets it: without what carried the offer.
fn shown(mut record: Entries) -> J {
    record.retain(|(name, _)| name != CARRIER);
    J::Obj(record)
}
