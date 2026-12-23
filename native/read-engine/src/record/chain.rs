//! The tokens of the collection store, and the chain that its transactions form (`collection_store.tokens`, `chain`).
//!
//! Each transaction names the one before it, in its collection and in the store. A save of this engine goes on from a
//! head that Python has verified (`collections.verified_through_txn`). `verify` reads the save again before it moves
//! that mark.

use rusqlite::{params, Connection, OptionalExtension};

use super::{object, plan, Profile, Target};
use crate::fold::Unicode;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{CollectionShape, StoreError};
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// `tokens._digest`.
fn token(domain: &str, parts: &[&str]) -> String {
    hex_digest(format!("{domain}\0{}", parts.join("\0")).as_bytes())
}

pub fn container(collection_id: &str, generation: i64, audit_head: &str) -> String {
    token("exomem-collection-generation:v1", &[collection_id, &generation.to_string(), audit_head])
}

pub fn item(collection_id: &str, key: &str, version: i64, payload: &str) -> String {
    token("exomem-collection-row:v1", &[collection_id, key, &version.to_string(), payload])
}

/// `tokens.payload_hash`: what one version of a row says, under the Python of `unicode`. None where the row has a
/// character that this Python does not know.
pub fn payload(
    unicode: Unicode, schema_version: i64, key: &str, values: &[(String, J)], body: &str,
) -> Option<String> {
    let mut ordered: Vec<_> = values.iter().collect();
    ordered.sort_by(|left, right| left.0.cmp(&right.0));
    let ordered = ordered.into_iter().map(|(name, value)| Some(J::Arr(vec![J::str(name), composed(unicode, value)?])));
    let ordered = J::Arr(ordered.collect::<Option<_>>()?);
    let said = J::Arr(vec![J::Int(schema_version), J::str(key), ordered, J::Str(unicode.nfc(body)?)]);
    Some(hex_digest(said.canonical().as_bytes()))
}

/// `tokens._normalize_json`, which leaves the names of an object as they are. The canonical text sorts them.
fn composed(unicode: Unicode, value: &J) -> Option<J> {
    Some(match value {
        J::Str(text) => J::Str(unicode.nfc(text)?),
        J::Arr(items) => J::Arr(items.iter().map(|item| composed(unicode, item)).collect::<Option<_>>()?),
        J::Obj(entries) => {
            let entries = entries.iter().map(|(name, value)| Some((name.clone(), composed(unicode, value)?)));
            J::Obj(entries.collect::<Option<_>>()?)
        }
        value => value.clone(),
    })
}

/// `writer.request_digest`: what a second call with the same request identity must repeat.
pub fn request(action: &str, collection: &str, arguments: J) -> String {
    let said = J::obj([("action", J::str(action)), ("collection", J::str(collection)), ("arguments", arguments)]);
    hex_digest(format!("exomem-collection-request:v1\0{}", said.canonical()).as_bytes())
}

/// What a transaction of one collection writes into the chain (`writer._txn`).
pub struct Entry<'a> {
    pub target: &'a Target,
    pub operation: &'static str,
    pub transition: &'a str,
    pub at: &'a str,
    pub actor: &'a str,
    pub why: &'a str,
    pub request_id: &'a str,
    pub request_hash: &'a str,
    /// `effects` of the event.
    pub effects: J,
    /// Whether what cites the version, and what cited the one before it, is known in full. One pair for each effect.
    pub complete: Vec<(bool, bool)>,
    /// What the write states of the time of one row, for a write that does (`timeline.Write.member`).
    pub timeline: Option<J>,
}

/// The number and the links of a transaction whose row is still to be written.
pub struct Link {
    pub id: i64,
    pub event: String,
    seq: i64,
    head: String,
}

impl Entry<'_> {
    /// Take the place after the store's last transaction. The collection's own last one must be the one that Python
    /// verified, and the store's head must be what the last row left.
    pub fn link(&self, tx: &Connection) -> Result<Link, Refusal> {
        let held = self.target;
        let last: Option<(i64, i64, String, String)> = tx
            .query_row(
                "SELECT txn_id,commit_seq,store_head_hash,event_hash FROM txns ORDER BY commit_seq DESC LIMIT 1",
                [],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
            )
            .optional()?;
        let (last_id, seq, head, _) = last.ok_or_else(|| back(StoreError))?;
        let recorded = |key: &str| tx.query_row("SELECT value FROM store_meta WHERE key=?", [key], |row| row.get(0));
        let (recorded_seq, recorded_head): (String, String) = (recorded("commit_seq")?, recorded("store_head_hash")?);
        require(recorded_seq == seq.to_string() && recorded_head == head, StoreError)?;
        let verified: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM collections c JOIN txns t ON t.txn_id=c.verified_through_txn \
             WHERE c.collection_id=?1 AND t.collection_id=?1 AND t.event_hash=c.audit_head \
             AND t.txn_id=(SELECT MAX(txn_id) FROM txns WHERE collection_id=?1))",
            [&held.found.id],
            |row| row.get(0),
        )?;
        // Python reads the chain from its first row where its last save did not check it.
        require(verified, CollectionShape)?;
        let next: i64 = tx.query_row("SELECT COALESCE(MAX(txn_id),0)+1 FROM txns", [], |row| row.get(0))?;
        debug_assert!(next > last_id);
        let event = self.event(tx)?;
        let head = token("exomem-store-head:v1", &[&head, &(seq + 1).to_string(), &event]);
        Ok(Link { id: next, event, seq: seq + 1, head })
    }

    fn event(&self, tx: &Connection) -> Result<String, Refusal> {
        let held = self.target;
        let store: String = tx.query_row("SELECT value FROM store_meta WHERE key='store_id'", [], |row| row.get(0))?;
        let complete = self.complete.iter().enumerate().map(|(ordinal, (current, prior))| {
            J::obj([
                ("effect_ordinal", J::Int(ordinal as i64)), ("current", J::Bool(*current)), ("prior", J::Bool(*prior)),
            ])
        });
        let mut event = vec![
            ("transition_id", J::str(self.transition)),
            ("collection_id", J::str(&held.found.id)),
            ("operation", J::str(self.operation)),
            ("generation_before", J::Int(held.found.revision)),
            ("generation_after", J::Int(held.found.revision + 1)),
            ("manifest_version_before", J::Int(held.manifest_version)),
            ("manifest_version_after", J::Int(held.manifest_version)),
            ("manifest_hash", J::str(&held.found.manifest_hash)),
            ("prev_event_hash", J::str(&held.audit_head)),
            ("committed_at", J::str(self.at)),
            ("why", J::str(self.why)),
            ("request_hash", J::str(self.request_hash)),
            ("effects", self.effects.clone()),
            ("store_id", J::Str(store)),
            ("source_bindings", J::Arr(Vec::new())),
            ("source_completeness", J::Arr(complete.collect())),
        ];
        event.extend(self.timeline.clone().map(|member| ("timeline", J::Arr(vec![member]))));
        Ok(token("exomem-collection-event:v2", &[&object(event).canonical()]))
    }

    /// Move the collection to its next state (`writer._advance`), once the rows of the transaction are there.
    pub fn advance(&self, tx: &Connection, link: &Link) -> Result<(), Refusal> {
        let moved = tx.execute(
            "UPDATE collections SET generation=?1,audit_head=?2,updated_txn=?3 WHERE collection_id=?4",
            params![self.target.found.revision + 1, link.event, link.id, self.target.found.id],
        )?;
        require(moved == 1, StoreError)
    }

    /// Write the row of the transaction. A trigger moves the store's head with it.
    pub fn insert(&self, tx: &Connection, link: &Link, receipt: &J) -> Result<(), Refusal> {
        let held = self.target;
        tx.execute(
            "INSERT INTO txns(txn_id,transition_id,collection_id,operation,generation_before,generation_after,\
             manifest_version_before,manifest_version_after,actor,why,request_id,request_hash,receipt_json,committed_at,\
             prev_event_hash,event_hash,commit_seq,store_head_hash,timeline_version,profile_operation,event_version) \
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,2)",
            params![
                link.id, self.transition, held.found.id, self.operation, held.found.revision, held.found.revision + 1,
                held.manifest_version, held.manifest_version, self.actor, self.why, self.request_id, self.request_hash,
                receipt.canonical(), self.at, held.audit_head, link.event, link.seq, link.head,
                self.timeline.as_ref().map(|_| 1),
                (held.profile == Profile::Planning).then(|| format!("plan_{}", plan::operation(self.operation))),
            ],
        )?;
        Ok(())
    }
}
