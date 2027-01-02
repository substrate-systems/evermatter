//! The parts that serve single units of a page (the stance, the rules in force, the positions, the profiles and the lines
//! that match the message), and those that open and close the packet.

use crate::json::J;

use super::parts::Entry;

mod closing;
mod matching;
mod moves;
mod positions;
mod profiles;
mod ranked;
mod registers;
mod session;
mod stance;
mod standing;
mod summary;

pub const PARTS: &[Entry] = &[
    stance::PART,
    standing::PART,
    positions::PART,
    profiles::PART,
    matching::PART,
    registers::PART,
    moves::PART,
    moves::SETTLED,
    closing::INITIATOR,
    summary::PART,
    closing::PART,
    closing::LOG,
];

/// The items of a block's list. A block that is not there has none.
fn items<'j>(block: Option<&'j J>, list: &str) -> &'j [J] {
    if let Some(J::Arr(items)) = block.and_then(|block| block.get(list)) { items } else { &[] }
}

/// Whether Python takes the value for true.
fn truthy(value: Option<&J>) -> bool {
    match value {
        None | Some(J::Null) => false,
        Some(J::Bool(value)) => *value,
        Some(J::Int(value)) => *value != 0,
        Some(J::Big(_)) => true,
        Some(J::Float(value)) => *value != 0.0,
        Some(J::Str(value)) => !value.is_empty(),
        Some(J::Arr(items)) => !items.is_empty(),
        Some(J::Obj(entries)) => !entries.is_empty(),
    }
}
