//! A refused row that Python kept, and that a call goes on from (`writer._held`, `writer._release`).

use std::io::ErrorKind::NotFound;
use std::path::Path;

use rusqlite::{params, Connection, OptionalExtension};
use serde_json::Value;

use super::{object, views, Target};
use crate::derive::pyjson::{dumps, COMPACT};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape};
use crate::records::from_value;
use crate::save::Refusal;
use crate::sha256;

/// The marks of a number that JSON cannot hold (`records._HELD_RESERVED_SHAPES`). Python reads them.
const MARKS: [&str; 2] = ["\"__float__\"", "\"__escaped__\""];

/// The files of an installation (`views.STAGE_PREFIX`, `ASIDE_PREFIX`).
const STAGE: &str = ".exomem-collection-stage-";
const ASIDE: &str = ".exomem-collection-aside-";

pub struct Held {
    /// The id as the store has it.
    id: String,
    page: String,
    /// What put the page there, as the store has it.
    installed: String,
    candidate: J,
    /// What takes the page away once the save stands (`views.PublicationBatch.retire`), but for its token.
    retired: Vec<(&'static str, J)>,
}

impl Held {
    /// The refused `action` that `id` names. Python answers for one that is not there, and for a page of it that
    /// somebody changed or that is not yet published.
    pub fn read(conn: &Connection, vault: &Path, target: &Target, id: &str, action: &str) -> Result<Held, Refusal> {
        let kept = "SELECT h.candidate_json,h.view_path,p.install_json,p.published_row_version,p.published_sha256 \
                    FROM held_candidates h JOIN projection_state p ON p.path=h.view_path \
                    WHERE h.held_id=?1 AND h.collection_id=?2 AND h.kind='write-refusal' AND h.quarantined=0 \
                    AND p.kind='held' AND p.collection_id=?2 AND p.state='current' AND p.pending_sha256 IS NULL \
                    AND p.install_json IS NOT NULL AND p.published_sha256 IS NOT NULL";
        type Row = (String, String, String, i64, String);
        let found: Option<Row> = conn
            .query_row(kept, [id, &target.found.id], |row| {
                Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?))
            })
            .optional()?;
        let (candidate, page, installed, version, digest) = found.ok_or_else(|| back(ArgsUnported))?;
        let bytes = views::read(vault, &page).ok_or_else(|| back(CollectionShape))?;
        require(sha256::hex_digest(&bytes) == digest, CollectionShape)?;
        require(!MARKS.iter().any(|mark| candidate.contains(mark)), ArgsUnported)?;
        let candidate: Value = serde_json::from_str(&candidate).map_err(|_| back(ArgsUnported))?;
        let candidate = from_value(&candidate).ok_or_else(|| back(ArgsUnported))?;
        require(candidate.get("action") == Some(&J::str(action)), ArgsUnported)?;

        let pair = || J::Arr(vec![J::Int(version), J::str(&digest)]);
        let retired = vec![
            ("retired", J::Bool(true)), ("source_pairs", J::Arr(vec![pair()])),
            ("previous_published", pair()), ("previous_pending", J::Null), ("preserved", J::Arr(Vec::new())),
            ("source_contexts", J::Arr(vec![published(vault, &page, &installed, &pair())?])),
        ];
        Ok(Held { id: id.to_owned(), page, candidate, installed, retired })
    }

    /// The part `name` of what was refused, with what the call says of each field in its place; null takes a field away
    /// (`records._apply_held_overrides`).
    pub fn with(&self, name: &str, sent: &[(String, J)]) -> Result<Vec<(String, J)>, Refusal> {
        let Some(J::Obj(refused)) = self.candidate.get(name) else { return Err(back(ArgsUnported)) };
        let mut fields = refused.clone();
        for (name, value) in sent {
            match fields.iter().position(|(field, _)| field == name) {
                Some(at) if *value == J::Null => drop(fields.remove(at)),
                Some(at) => fields[at].1 = value.clone(),
                None if *value == J::Null => {}
                None => fields.push((name.clone(), value.clone())),
            }
        }
        Ok(fields)
    }

    /// The text part `name` of what was refused, if it has one.
    pub fn text(&self, name: &str) -> Option<&str> {
        self.candidate.get(name).and_then(|value| if let J::Str(text) = value { Some(text.as_str()) } else { None })
    }

    /// Whether the refused change took no field away.
    pub fn keeps_all(&self) -> bool {
        matches!(self.candidate.get("delete_fields"), Some(J::Arr(names)) if names.is_empty())
    }

    /// Give the refused row up: the save holds what it was to become. Python takes its page away, under `token`.
    pub fn release(&self, tx: &Connection, token: &str) -> Result<(), Refusal> {
        let retired = object([vec![("token", J::str(token))], self.retired.clone()].concat());
        let gone = tx.execute("DELETE FROM held_candidates WHERE held_id=?", [&self.id])?;
        let queued = tx.execute(
            "UPDATE projection_state SET pending_row_version=NULL,pending_sha256=NULL,state='pending',install_json=? \
             WHERE path=? AND state='current' AND install_json=?",
            params![dumps(&retired, COMPACT), self.page, self.installed],
        )?;
        if (gone, queued) == (1, 1) { Ok(()) } else { Err(Refusal::Conflict) }
    }
}

/// Under what the page `pair` was published, by which Python may take it away (`views.PublicationBatch.capture_previous`).
/// An installation that left a file of its own behind is Python's to end.
fn published(vault: &Path, page: &str, installed: &str, pair: &J) -> Result<J, Refusal> {
    let context = J::parse(installed, false)
        .filter(|descriptor| dumps(descriptor, COMPACT) == installed)
        .and_then(|descriptor| {
            let is_empty = |name| descriptor.get(name) == Some(&J::Arr(Vec::new()));
            let is_done = is_empty("preserved") && is_empty("source_contexts") && descriptor.get("install_ready") == Some(pair)
                && ["retired", "accepted", "unresolved_target_provenance"].iter().all(|name| descriptor.get(name).is_none());
            let Some(J::Str(token)) = descriptor.get("token") else { return None };
            let folder = vault.join(page).parent()?.to_path_buf();
            let mut left = [format!("{STAGE}{token}"), format!("{ASIDE}{token}-0"), format!("{ASIDE}{token}-1")].into_iter();
            let is_clean = left.all(|name| matches!(folder.join(name).symlink_metadata(), Err(error) if error.kind() == NotFound));
            let context = descriptor.get("render_context").filter(|_| is_done && is_clean)?;
            let is_of_page = context.get("path") == Some(&J::str(page))
                && Some(&J::Arr(vec![context.get("row_version")?.clone(), context.get("sha256")?.clone()])) == Some(pair);
            is_of_page.then(|| context.clone())
        });
    context.ok_or_else(|| back(CollectionShape))
}
