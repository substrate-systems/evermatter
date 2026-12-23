//! The envelope that Python stores around the result of a committed save (`mutation_terminal.committed_terminal`).

use super::{Given, Refusal};
use crate::json::J;

/// The mark that Python's own save has for advice that it could not give.
pub const ADVICE_SKIPPED: (&str, &str) = ("_worker_advice_unavailable", "advice_skipped");

/// The terminal of a save that changed `path` and answers `leaf`, with `warnings` warnings in it.
pub fn committed(given: &Given, path: &str, warnings: usize, leaf: J, marks: &[(&str, &str)]) -> J {
    let fields = [
        ("_terminal", J::str("exomem.mutation-terminal")),
        ("version", J::Int(1)),
        ("ok", J::Bool(true)),
        ("state", J::str("committed")),
        ("status", J::str("committed")),
        ("terminal", J::Bool(true)),
        ("mutated", J::Bool(true)),
        ("path", J::str(path)),
        ("request_id", J::str(&given.request_id)),
        ("receipt_id", given.receipt_id.as_ref().map_or(J::Null, J::str)),
        ("warnings_count", J::Int(warnings as i64)),
        ("leaf_result", leaf),
    ];
    let key = given.idempotency_key.as_ref().map(|key| ("idempotency_key", J::str(key)));
    let marks = marks.iter().map(|(name, mark)| (*name, J::str(*mark)));
    J::Obj(fields.into_iter().chain(key).chain(marks).map(|(name, value)| (name.to_owned(), value)).collect())
}

/// A UUID with its dashes, from its 32 digits.
pub fn dashed(id: &str) -> Result<String, Refusal> {
    let part = |from: usize, to: usize| id.get(from..to).ok_or(Refusal::NoIds);
    Ok([part(0, 8)?, part(8, 12)?, part(12, 16)?, part(16, 20)?, part(20, 32)?].join("-"))
}
