//! The entry that keeps a page's previous text. It is the only proof that a replaced page's bytes are not lost.

use super::Body;
use crate::derive::{page, pyjson};
use crate::json::J;
use crate::model::{HistoryId, PageRef};
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// A history entry that holds the whole text that `of` had before the save. Only this module makes one, from that text.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HistoryEntry {
    id: HistoryId,
    page: PageRef,
    of: PageRef,
    /// The SHA-256 of the kept text, which the transaction compares with the page that it replaces.
    kept_sha256: String,
    body: Body,
}

/// What an entry says of its change beside the old text (`compiled_history.plan_entry`).
#[derive(Clone, Debug)]
pub struct Change {
    pub transition: HistoryId,
    pub of: PageRef,
    /// The folder of all history entries, such as `_Compiled/history`.
    pub folder: PageRef,
    /// The id that the page's header claims, which outlives a move.
    pub memory: String,
    /// The plan's time to the microsecond, such as `2026-03-10T09:00:21.250000Z`.
    pub at: String,
    pub operation: String,
    pub after_sha256: String,
    pub units: Vec<Affected>,
    pub reason: Option<String>,
    pub audience: String,
    pub surface: String,
    /// The origin that the old text declares, or null.
    pub binding: J,
    pub release: String,
}

/// A unit that the change made, altered or removed.
#[derive(Clone, Debug)]
pub struct Affected {
    pub unit_ref: String,
    pub before: Option<String>,
    pub after: Option<String>,
}

/// `compiled_history.ENTRY_VERSION`.
const VERSION: i64 = 1;

impl HistoryEntry {
    /// The entry that keeps `before`, the exact bytes that the page holds until this change.
    pub fn keep(change: Change, before: &[u8]) -> Result<HistoryEntry, Refusal> {
        let source = std::str::from_utf8(before).map_err(|_| Refusal::EdgeCheck)?;
        let kept_sha256 = hex_digest(before);
        let text = |value: Option<String>| value.map_or(J::Null, J::Str);
        let units = change.units.into_iter().map(|unit| {
            J::obj([
                ("unit_ref", J::Str(unit.unit_ref)),
                ("before_fingerprint", text(unit.before)),
                ("after_fingerprint", text(unit.after)),
            ])
        });
        let stamp: String = change.at.chars().filter(|c| !matches!(c, '-' | ':' | '.')).collect();
        let short = change.transition.0.get(..8).ok_or(Refusal::EdgeCheck)?;
        // Named by the stored spelling of the reference, so a page keeps its folder when the shown one changes.
        let folder = hex_digest(format!("{}{}", page::STORED_MEMORY, change.memory).as_bytes());
        let kept_at = PageRef::new(format!("{}/{folder}/{stamp}-{short}.json", change.folder.as_str()));
        let entry = J::obj([
            ("version", J::Int(VERSION)),
            ("parent_ref", J::Str(format!("{}{}", page::MEMORY, change.memory))),
            ("path", J::str(change.of.as_str())),
            ("at", J::Str(change.at)),
            ("operation", J::Str(change.operation)),
            ("transition_id", J::str(&change.transition.0)),
            ("before_hash", J::str(&kept_sha256)),
            ("after_hash", J::Str(change.after_sha256)),
            ("affected_units", J::Arr(units.collect())),
            ("reason", text(change.reason)),
            ("actor", J::obj([("audience", J::Str(change.audience)), ("surface", J::Str(change.surface))])),
            ("prior", J::obj([("source", J::str(source))])),
            ("binding", change.binding),
            ("exomem_version", J::Str(change.release)),
        ]);
        let body = Body((pyjson::dumps(&entry, pyjson::UNICODE_COMPACT_SORTED) + "\n").into_bytes());
        Ok(HistoryEntry { id: change.transition, page: kept_at.ok_or(Refusal::EdgeCheck)?, of: change.of, kept_sha256, body })
    }

    pub fn id(&self) -> &HistoryId {
        &self.id
    }

    /// Where the entry itself is stored.
    pub fn page(&self) -> &PageRef {
        &self.page
    }

    pub fn of(&self) -> &PageRef {
        &self.of
    }

    pub fn kept_sha256(&self) -> &str {
        &self.kept_sha256
    }

    pub fn body(&self) -> &Body {
        &self.body
    }
}
