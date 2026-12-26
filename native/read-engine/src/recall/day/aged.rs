//! What a row's last change says of the dates that it holds (`record_currency.notes`).

use crate::calendar::{iso_date, Day};
use crate::protocol::Reason;

use super::agenda::day::{unix, Zone};

/// A note for each date that is later than the row's last change and earlier than the owner's today.
pub fn notes(zone: &Zone, now: i64, changed: &str, dates: &[(String, String)]) -> Result<Vec<String>, Reason> {
    let mut notes = Vec::new();
    if dates.is_empty() {
        return Ok(notes);
    }
    let today = zone.date(now).ok_or(Reason::BadFrame)?;
    // The worker sends the offsets of some years, and Python reads the zone's own rule for the others.
    let last = unix(changed).and_then(|at| zone.date(at)).ok_or(Reason::PageUnported)?;
    for (name, date) in dates {
        let when = iso_date(date).ok_or(Reason::PageUnported)?;
        if last < when.ordinal() && when.ordinal() < today {
            let last = Day::from_ordinal(last).ok_or(Reason::PageUnported)?.iso();
            // A row keeps its date as it was written, such as a week and its day.
            notes.push(format!("{name} {} has passed since this row last changed ({last})", when.iso()));
        }
    }
    Ok(notes)
}
