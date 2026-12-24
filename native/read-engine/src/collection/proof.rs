//! The proof of a collection's history that Python runs before it answers an inspection (`history.verify`): the chain
//! of the whole store, each event of the collection from the material that it names, and the head and the generation
//! that the collection's row states.
//!
//! The mark that the store keeps of an earlier proof is not evidence (`collections.verified_through_txn`). The first
//! call proves from the first transaction. What a whole pass proved stays in memory, by the identity of the store, and
//! a later call proves what came after it. A chain that does not hold goes back as `StoreError`, and an event that this
//! port does not read as `CollectionShape`; Python then says what is wrong, or serves.

use std::collections::BTreeMap;
use std::sync::Mutex;

use rusqlite::types::ValueRef;
use rusqlite::{Connection, OptionalExtension, Row};

use crate::cells::{Fault, Memo};
use crate::json::J;
use crate::links;
use crate::protocol::{Place, Reason};
use crate::read;
use crate::rows::{self, Descriptor, Layout};
use crate::sha256;
use crate::store::Control;

/// A chain that does not hold.
const BROKEN: Reason = Reason::StoreError;
/// An event that this port does not read.
const UNPORTED: Reason = Reason::CollectionShape;

/// How many collections of one store, and how many stores, keep their proof (`history.PrefixProofs`).
const MAX_COLLECTIONS: usize = 128;
const MAX_STORES: usize = 4;

/// The store that a proof is of: its file, and the two ids that it states.
pub(crate) type Identity = (Place, String, String);

/// What a whole pass proved of one collection.
#[derive(Clone, Debug, Default, PartialEq)]
pub(crate) struct Prefix {
    /// The last transaction of the collection that was proved.
    through: i64,
    /// The hash of that transaction's event, so that a store which was put back to an older state is proved again.
    last: Option<String>,
    pub(crate) head: Option<String>,
    pub(crate) generation: i64,
}

#[derive(Clone, Debug, Default)]
struct Kept {
    sequence: i64,
    head: Option<String>,
    collections: BTreeMap<String, Prefix>,
}

/// The proofs that are kept between two calls.
#[derive(Default)]
pub(crate) struct Proofs(Mutex<Vec<(Identity, Kept)>>);

impl Proofs {
    pub(crate) const fn new() -> Proofs {
        Proofs(Mutex::new(Vec::new()))
    }

    fn of(&self, store: &Identity) -> Kept {
        let kept = self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        kept.iter().find(|(known, _)| known == store).map(|(_, kept)| kept.clone()).unwrap_or_default()
    }

    /// Keep a whole pass, unless another thread kept a longer one of the store's chain meanwhile.
    fn keep(&self, store: &Identity, sequence: i64, head: Option<String>, id: &str, prefix: Prefix) {
        let mut stores = self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let mut kept = match stores.iter().position(|(known, _)| known == store) {
            Some(at) => stores.remove(at).1,
            None => Kept::default(),
        };
        if sequence < kept.sequence {
            // An older snapshot, or a store that was put back. The next call proves what it finds.
            kept = Kept::default();
        }
        (kept.sequence, kept.head) = (sequence, head);
        if !kept.collections.contains_key(id) && kept.collections.len() >= MAX_COLLECTIONS {
            kept.collections.pop_first();
        }
        kept.collections.insert(id.to_owned(), prefix);
        if stores.len() >= MAX_STORES {
            stores.remove(0);
        }
        stores.push((store.clone(), kept));
    }
}

/// One proof on one read transaction. `controls` are the operations whose receipt states the whole effect
/// (`mutation_terminal.CONTROL_OPERATIONS`).
pub(crate) struct Proof<'a> {
    pub(crate) conn: &'a Connection,
    pub(crate) control: &'a Control,
    pub(crate) controls: &'a [String],
}

/// A transaction by the names of its columns. A store of before the timeline has fewer.
struct Txn(BTreeMap<String, J>);

impl Txn {
    fn read(names: &[String], row: &Row) -> rusqlite::Result<Option<Txn>> {
        let mut values = BTreeMap::new();
        for (at, name) in names.iter().enumerate() {
            let Some(value) = cell(row.get_ref(at)?) else { return Ok(None) };
            values.insert(name.clone(), value);
        }
        Ok(Some(Txn(values)))
    }

    fn value(&self, name: &str) -> Result<J, Reason> {
        self.0.get(name).cloned().ok_or(BROKEN)
    }

    fn text(&self, name: &str) -> Result<&str, Reason> {
        match self.0.get(name) {
            Some(J::Str(text)) => Ok(text),
            _ => Err(BROKEN),
        }
    }

    fn whole(&self, name: &str) -> Result<i64, Reason> {
        match self.0.get(name) {
            Some(J::Int(value)) => Ok(*value),
            _ => Err(BROKEN),
        }
    }

    fn optional(&self, name: &str) -> Option<String> {
        match self.0.get(name) {
            Some(J::Str(text)) => Some(text.clone()),
            _ => None,
        }
    }
}

/// A cell as the canonical JSON of an event holds it. The tables are strict, so no other kind comes.
fn cell(value: ValueRef) -> Option<J> {
    Some(match value {
        ValueRef::Null => J::Null,
        ValueRef::Integer(value) => J::Int(value),
        ValueRef::Text(text) => J::str(std::str::from_utf8(text).ok()?),
        _ => return None,
    })
}

fn is_sha256(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

/// `tokens.store_head_hash`.
fn store_head(previous: Option<&str>, sequence: i64, event: &str) -> Option<String> {
    let sound = previous.is_none_or(is_sha256) && is_sha256(event);
    sound.then(|| {
        let parts = ["exomem-store-head:v1", previous.unwrap_or(""), &sequence.to_string(), event];
        sha256::hex_digest(parts.join("\0").as_bytes())
    })
}

/// `tokens._normalize_json`: composed text, and the keys as they are. Writing the value sorts them.
fn normal(value: J) -> J {
    use unicode_normalization::UnicodeNormalization;
    match value {
        J::Str(text) => J::Str(text.nfc().collect()),
        J::Arr(items) => J::Arr(items.into_iter().map(normal).collect()),
        J::Obj(entries) => J::Obj(entries.into_iter().map(|(key, value)| (key, normal(value))).collect()),
        value => value,
    }
}

/// `tokens.payload_hash`.
fn payload_hash(schema: i64, key: &str, values: J, body: J) -> Option<String> {
    let J::Obj(mut entries) = values else { return None };
    entries.sort_by(|left, right| left.0.cmp(&right.0));
    let entries = entries.into_iter().map(|(name, value)| J::Arr(vec![J::Str(name), normal(value)])).collect();
    let payload = J::Arr(vec![J::Int(schema), J::str(key), J::Arr(entries), normal(body)]);
    Some(sha256::hex_digest(payload.canonical().as_bytes()))
}

/// How the versions of one group of effects keep their values.
enum Versions {
    Document,
    Native(Layout),
}

impl Proof<'_> {
    fn failed(&self, _error: rusqlite::Error) -> Reason {
        self.control.refusal(BROKEN)
    }

    /// A row that the store does not hold as Python would write it is a damaged one or one of another build.
    fn fault(&self, fault: Fault) -> Reason {
        match fault {
            Fault::Cell(_) => self.control.refusal(BROKEN),
            Fault::Sql(error) => self.failed(error),
        }
    }

    fn live(&self) -> Result<(), Reason> {
        self.control.stop_reason().map_or(Ok(()), Err)
    }

    /// `history.verify`. The head and the generation that it gives are those of the collection's row.
    pub(crate) fn verify(&self, proofs: &Proofs, store: &Identity, id: &str) -> Result<Prefix, Reason> {
        let kept = proofs.of(store);
        let kept = if self.holds(&kept)? { kept } else { Kept::default() };
        let (sequence, head) = self.chain(kept.sequence, kept.head)?;
        let prefix = kept.collections.get(id).cloned().unwrap_or_default();
        let prefix = if self.starts(id, &prefix)? { prefix } else { Prefix::default() };
        let prefix = self.events(id, prefix)?;
        proofs.keep(store, sequence, head, id, prefix.clone());
        Ok(prefix)
    }

    /// Whether the store still holds the head that was proved (`chain.verify_store_chain_range`).
    fn holds(&self, kept: &Kept) -> Result<bool, Reason> {
        if kept.sequence == 0 {
            return Ok(true);
        }
        let found: Option<String> = self
            .conn
            .query_row("SELECT store_head_hash FROM txns WHERE commit_seq=?", [kept.sequence], |row| row.get(0))
            .optional()
            .map_err(|error| self.failed(error))?;
        Ok(found == kept.head)
    }

    fn chain(&self, mut sequence: i64, mut head: Option<String>) -> Result<(i64, Option<String>), Reason> {
        let mut statement = self
            .conn
            .prepare_cached("SELECT commit_seq,event_hash,store_head_hash FROM txns WHERE commit_seq>? ORDER BY commit_seq")
            .map_err(|error| self.failed(error))?;
        let mut rows = statement.query([sequence]).map_err(|error| self.failed(error))?;
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            self.live()?;
            let read = || -> rusqlite::Result<(i64, String, String)> { Ok((row.get(0)?, row.get(1)?, row.get(2)?)) };
            let (found, event, stated) = read().map_err(|error| self.failed(error))?;
            sequence += 1;
            if found != sequence || store_head(head.as_deref(), sequence, &event).as_ref() != Some(&stated) {
                return Err(BROKEN);
            }
            head = Some(stated);
        }
        // `chain.recorded_head`
        let recorded: (Option<String>, Option<String>) = self
            .conn
            .query_row(
                "SELECT (SELECT value FROM store_meta WHERE key='commit_seq'),\
                 (SELECT value FROM store_meta WHERE key='store_head_hash')",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .map_err(|error| self.failed(error))?;
        if recorded.0.unwrap_or_else(|| "0".into()) != sequence.to_string() || recorded.1 != head {
            return Err(BROKEN);
        }
        Ok((sequence, head))
    }

    /// Whether the collection's later events may be proved from this prefix on. The mark that the store keeps is only
    /// asked whether it names a transaction of the collection.
    fn starts(&self, id: &str, prefix: &Prefix) -> Result<bool, Reason> {
        let sound: Option<bool> = self
            .conn
            .query_row(
                "SELECT (verified_through_txn IS NULL OR EXISTS(SELECT 1 FROM txns t \
                 WHERE t.txn_id=verified_through_txn AND t.collection_id=c.collection_id)) \
                 AND (?2=0 OR EXISTS(SELECT 1 FROM txns t WHERE t.txn_id=?2 AND t.collection_id=c.collection_id \
                 AND t.event_hash=?3)) FROM collections c WHERE c.collection_id=?1",
                (id, prefix.through, &prefix.last),
                |row| row.get(0),
            )
            .optional()
            .map_err(|error| self.failed(error))?;
        sound.ok_or(BROKEN)
    }

    fn events(&self, id: &str, mut prefix: Prefix) -> Result<Prefix, Reason> {
        let memo = Memo::default();
        let mut statement = self
            .conn
            .prepare_cached("SELECT * FROM txns WHERE collection_id=? AND txn_id>? ORDER BY txn_id")
            .map_err(|error| self.failed(error))?;
        let names: Vec<String> = statement.column_names().map(str::to_owned).collect();
        // A store of before the timeline has no column for the marker, and no facts.
        if names.iter().any(|name| name == "timeline_version") && self.unmarked(id, prefix.through)? {
            return Err(BROKEN);
        }
        let mut rows = statement.query((id, prefix.through)).map_err(|error| self.failed(error))?;
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            self.live()?;
            let txn = Txn::read(&names, row).map_err(|error| self.failed(error))?.ok_or(BROKEN)?;
            let hash = txn.text("event_hash")?;
            if self.event(&txn, &memo)? != hash {
                return Err(self.control.refusal(BROKEN));
            }
            if txn.optional("prev_event_hash") != prefix.head || txn.whole("generation_before")? != prefix.generation {
                return Err(BROKEN);
            }
            let after = txn.whole("generation_after")?;
            if after != prefix.generation {
                if after != prefix.generation + 1 {
                    return Err(BROKEN);
                }
                (prefix.head, prefix.generation) = (Some(hash.to_owned()), after);
            }
            (prefix.through, prefix.last) = (txn.whole("txn_id")?, Some(hash.to_owned()));
        }
        let stated: (Option<String>, i64) = self
            .conn
            .query_row("SELECT audit_head,generation FROM collections WHERE collection_id=?", [id], |row| {
                Ok((row.get(0)?, row.get(1)?))
            })
            .map_err(|error| self.failed(error))?;
        if stated != (prefix.head.clone(), prefix.generation) {
            return Err(BROKEN);
        }
        Ok(prefix)
    }

    /// `timeline.unmarked_facts`: whether a later transaction holds a fact of the timeline without its marker.
    fn unmarked(&self, id: &str, through: i64) -> Result<bool, Reason> {
        self.conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM txns t WHERE t.collection_id=? AND t.txn_id>? AND t.timeline_version IS NULL \
                 AND (EXISTS(SELECT 1 FROM timeline_points p WHERE p.txn_id=t.txn_id) OR EXISTS(SELECT 1 FROM \
                 audit_effects e JOIN version_effective v ON v.row_id=e.row_id AND v.row_version=e.version_after \
                 WHERE e.txn_id=t.txn_id)))",
                (id, through),
                |row| row.get(0),
            )
            .map_err(|error| self.failed(error))
    }

    /// The hash of an event over the material that the store holds for it (`history.verify_event`).
    fn event(&self, txn: &Txn, memo: &Memo) -> Result<String, Reason> {
        if txn.text("operation")? == "legacy_import" {
            return Err(UNPORTED);
        }
        let id = txn.whole("txn_id")?;
        let manifest: Option<String> = match txn.value("manifest_version_after")? {
            J::Int(version) => self
                .conn
                .query_row(
                    "SELECT manifest_hash FROM collection_manifests WHERE collection_id=? AND manifest_version=?",
                    (txn.text("collection_id")?, version),
                    |row| row.get(0),
                )
                .optional()
                .map_err(|error| self.failed(error))?,
            _ => None,
        };
        let mut event = Vec::new();
        for name in [
            "transition_id", "collection_id", "operation", "generation_before", "generation_after",
            "manifest_version_before", "manifest_version_after", "prev_event_hash", "committed_at", "why", "request_hash",
        ] {
            event.push((name.to_owned(), txn.value(name)?));
        }
        event.push(("manifest_hash".into(), J::Str(manifest.ok_or(BROKEN)?)));
        event.push(("effects".into(), self.effects(txn, memo)?));
        // The versions of the event format are the closed protocol of the store.
        let version = match txn.0.get("event_version") {
            None | Some(J::Int(1)) => 1,
            Some(J::Int(2)) => 2,
            _ => return Err(BROKEN),
        };
        if version == 2 {
            self.sources(id, txn, &mut event)?;
        }
        if !matches!(txn.0.get("timeline_version"), None | Some(J::Null)) {
            event.push(("timeline".into(), self.timeline(id)?));
        }
        let mut material = format!("exomem-collection-event:v{version}\0");
        J::Obj(event).write_compact(&mut material, true);
        Ok(sha256::hex_digest(material.as_bytes()))
    }

    /// The members of an operation's receipt. A receipt that is not canonical has members that two readers can differ on.
    fn receipt(&self, txn: &Txn, members: &[&str]) -> Result<Vec<J>, Reason> {
        let receipt = J::from_canonical(txn.text("receipt_json")?).ok_or(BROKEN)?;
        members.iter().map(|name| receipt.get(name).cloned().ok_or(BROKEN)).collect()
    }

    /// `history.effects`.
    fn effects(&self, txn: &Txn, memo: &Memo) -> Result<J, Reason> {
        let operation = txn.text("operation")?;
        let stated = |members: &[&str]| -> Result<J, Reason> {
            let values = self.receipt(txn, members)?;
            Ok(J::obj(members.iter().copied().zip(values)))
        };
        // Python reads each receipt before it decides by the operation.
        self.receipt(txn, &[])?;
        if operation == "retract" {
            return self.retraction(txn);
        }
        if self.controls.iter().any(|control| control == operation) {
            return stated(&["counts", "ids"]);
        }
        if operation == "rebaseline" {
            return stated(&["acknowledged_gap_codes", "gap_fingerprint", "checkpoint_snapshot_hash"]);
        }
        let moved = operation == "view_move";
        if self.unbound(txn, moved)? {
            return Err(BROKEN);
        }
        if moved {
            let first: Option<Option<i64>> = self
                .conn
                .query_row(
                    "SELECT version_before FROM audit_effects WHERE txn_id=? ORDER BY ordinal LIMIT 1",
                    [txn.whole("txn_id")?],
                    |row| row.get(0),
                )
                .optional()
                .map_err(|error| self.failed(error))?;
            let version = first.ok_or(BROKEN)?.map_or(J::Null, J::Int);
            let paths = self.receipt(txn, &["affected_paths"])?;
            let [J::Arr(paths)] = paths.as_slice() else { return Err(BROKEN) };
            let [old, new, ..] = paths.as_slice() else { return Err(BROKEN) };
            return Ok(J::obj([
                ("old_path", old.clone()), ("path", new.clone()),
                ("generation", txn.value("generation_before")?), ("version", version),
            ]));
        }
        let material = self.material(txn, memo)?;
        Ok(match operation {
            "bulk_upsert" => J::Arr(material),
            _ => material.into_iter().next().unwrap_or(J::Null),
        })
    }

    /// `history._refuse_unbound_effects`: whether an effect does not name its immutable version and the one before it.
    fn unbound(&self, txn: &Txn, moved: bool) -> Result<bool, Reason> {
        self.conn
            .prepare_cached(
                "SELECT EXISTS(SELECT 1 FROM audit_effects e LEFT JOIN item_rows i ON i.row_id=e.row_id \
                 LEFT JOIN version_identity v ON v.row_id=e.row_id AND v.row_version=e.version_after \
                 LEFT JOIN version_identity p ON p.row_id=e.row_id AND p.row_version=e.version_before \
                 WHERE e.txn_id=?1 AND (i.row_id IS NULL OR v.row_id IS NULL OR i.collection_id IS NOT ?2 \
                 OR i.item_key IS NOT e.item_key OR v.payload_hash IS NOT e.hash_after \
                 OR e.version_after IS NOT CASE WHEN ?3 THEN e.version_before \
                 WHEN e.version_before IS NULL THEN 1 ELSE e.version_before + 1 END \
                 OR (NOT ?3 AND v.txn_id IS NOT ?1) OR p.payload_hash IS NOT e.hash_before))",
            )
            .and_then(|mut statement| {
                let bound = (txn.0.get("txn_id").and_then(whole), txn.optional("collection_id"), moved);
                statement.query_row(bound, |row| row.get(0))
            })
            .map_err(|error| self.failed(error))
    }

    /// `history._retract_material`.
    fn retraction(&self, txn: &Txn) -> Result<J, Reason> {
        type Found = (Option<String>, Option<i64>, Option<String>, bool);
        let mut statement = self
            .conn
            .prepare_cached(
                "SELECT e.item_key,e.version_before,e.hash_before,e.effect='retract' AND e.version_before IS NOT NULL \
                 AND e.version_after IS NULL AND e.hash_after IS NULL AND i.collection_id IS ?2 \
                 AND i.item_key IS e.item_key AND p.payload_hash IS e.hash_before FROM audit_effects e \
                 LEFT JOIN item_rows i ON i.row_id=e.row_id \
                 LEFT JOIN version_identity p ON p.row_id=e.row_id AND p.row_version=e.version_before \
                 WHERE e.txn_id=?1 ORDER BY e.ordinal",
            )
            .map_err(|error| self.failed(error))?;
        let found: Vec<Found> = statement
            .query_map((txn.whole("txn_id")?, txn.text("collection_id")?), |row| {
                Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
            })
            .and_then(Iterator::collect)
            .map_err(|error| self.failed(error))?;
        let [(Some(key), Some(version), digest, true)] = found.as_slice() else { return Err(BROKEN) };
        Ok(J::obj([
            ("key", J::str(key.as_str())), ("retracted_version", J::Int(*version)),
            ("payload_hash", digest.as_deref().map_or(J::Null, J::str)),
        ]))
    }

    /// `history._effect_material`: each effect's key, hash and sources, once its stored version gives the hash it names.
    fn material(&self, txn: &Txn, memo: &Memo) -> Result<Vec<J>, Reason> {
        let txn_id = txn.whole("txn_id")?;
        let mut groups = self
            .conn
            .prepare_cached(
                "SELECT v.encoding,v.payload_generation,i.collection_id FROM audit_effects e \
                 JOIN version_identity v ON v.row_id=e.row_id AND v.row_version=e.version_after \
                 JOIN item_rows i ON i.row_id=e.row_id WHERE e.txn_id=? \
                 GROUP BY v.encoding,v.payload_generation,i.collection_id",
            )
            .map_err(|error| self.failed(error))?;
        let groups: Vec<(String, Option<i64>, String)> = groups
            .query_map([txn_id], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))
            .and_then(Iterator::collect)
            .map_err(|error| self.failed(error))?;
        let mut material = BTreeMap::new();
        for (encoding, generation, collection) in groups {
            let versions = match (encoding.as_str(), generation) {
                ("json-v1", _) => Versions::Document,
                ("typed-v2", Some(generation)) => Versions::Native(self.version_layout(&collection, generation)?),
                _ => return Err(UNPORTED),
            };
            let (join, body, values) = match &versions {
                // `rows::document` reads one column.
                Versions::Document => ("item_versions".to_owned(), "q.body", "q.values_json".to_owned()),
                Versions::Native(layout) => (layout.table.clone(), "q.body", layout.row_columns()),
            };
            let mut statement = self
                .conn
                .prepare_cached(&format!(
                    "SELECT e.ordinal,e.item_key,e.hash_after,v.payload_hash,v.schema_version,{body},{values} \
                     FROM audit_effects e JOIN version_identity v ON v.row_id=e.row_id AND v.row_version=e.version_after \
                     JOIN item_rows i ON i.row_id=e.row_id \
                     JOIN {join} q ON q.row_id=v.row_id AND q.row_version=v.row_version \
                     WHERE e.txn_id=? AND v.encoding=? AND v.payload_generation IS ? AND i.collection_id=? \
                     ORDER BY e.ordinal"
                ))
                .map_err(|error| self.failed(error))?;
            let mut rows = statement
                .query((txn_id, &encoding, generation, &collection))
                .map_err(|error| self.failed(error))?;
            while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
                self.live()?;
                let head = || -> rusqlite::Result<(i64, String, String, String, i64, Option<J>)> {
                    Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, cell(row.get_ref(5)?)))
                };
                let (ordinal, key, after, stated, schema, body) = head().map_err(|error| self.failed(error))?;
                let values = match &versions {
                    Versions::Document => rows::document(row, 6, usize::MAX),
                    Versions::Native(layout) => layout.row(self.conn, memo, row, 6, usize::MAX - 2).map(J::Obj),
                };
                let values = values.map_err(|fault| self.fault(fault))?;
                let hash = payload_hash(schema, &key, values, body.ok_or(BROKEN)?).ok_or(BROKEN)?;
                if stated != after || hash != stated {
                    return Err(BROKEN);
                }
                let sources = self.cited(txn_id, ordinal)?;
                let shown = J::obj([
                    ("key", J::Str(key)), ("payload_hash", J::Str(after)), ("sources", J::Arr(sources)),
                ]);
                material.insert(ordinal, shown);
            }
        }
        // An effect whose version has no stored payload joins none of the statements above. Python fails on it.
        let effects: i64 = self
            .conn
            .prepare_cached("SELECT COUNT(*) FROM audit_effects WHERE txn_id=?")
            .and_then(|mut statement| statement.query_row([txn_id], |row| row.get(0)))
            .map_err(|error| self.failed(error))?;
        if usize::try_from(effects).ok() != Some(material.len()) {
            return Err(BROKEN);
        }
        Ok(material.into_values().collect())
    }

    /// The sources that a version cites, in their order.
    fn cited(&self, txn: i64, ordinal: i64) -> Result<Vec<J>, Reason> {
        let mut statement = self
            .conn
            .prepare_cached(
                "SELECT s.source_ref FROM audit_effects e JOIN item_sources s \
                 ON s.row_id=e.row_id AND s.row_version=e.version_after WHERE e.txn_id=? AND e.ordinal=? \
                 ORDER BY s.ordinal,s.source_ref",
            )
            .map_err(|error| self.failed(error))?;
        let cited = statement
            .query_map((txn, ordinal), |row| row.get::<_, String>(0).map(J::Str))
            .and_then(Iterator::collect);
        cited.map_err(|error| self.failed(error))
    }

    /// `typed_storage.version_layout`: the layout that an immutable version was written in, also a retired one.
    fn version_layout(&self, collection: &str, generation: i64) -> Result<Layout, Reason> {
        let found: Option<(String, String)> = self
            .conn
            .prepare_cached(
                "SELECT layout_json,layout_hash FROM typed_encoding_mappings WHERE collection_id=? AND generation=? \
                 AND state IN ('ready','retired')",
            )
            .and_then(|mut statement| {
                statement.query_row((collection, generation), |row| Ok((row.get(0)?, row.get(1)?))).optional()
            })
            .map_err(|error| self.failed(error))?;
        let (text, hash) = found.ok_or(BROKEN)?;
        if sha256::hex_digest(text.as_bytes()) != hash {
            return Err(BROKEN);
        }
        // The canonical text proves that no key stands twice.
        J::from_canonical(&text).ok_or(UNPORTED)?;
        let found: Descriptor = serde_json::from_str(&text).map_err(|_| UNPORTED)?;
        let known = found.version == 2
            && found.identity == "uuid16"
            && found.escape == "json-escape-v1"
            && found.metadata == "append-only-v1"
            && found.extent == "canonical-values-bytes-v1"
            && found.fields.len() == found.codecs.len()
            && found.fields.windows(2).all(|pair| pair[0] < pair[1])
            && read::canonical_uuid(collection);
        if !known {
            return Err(UNPORTED);
        }
        Ok(Layout {
            table: format!("tv_{}_{generation}", collection.replace('-', "")),
            collection_id: collection.to_owned(),
            generation,
            fields: found.fields,
            codecs: found.codecs,
        })
    }

    /// `version_sources.event_fields`: the sources that the event bound to its versions.
    fn sources(&self, id: i64, txn: &Txn, event: &mut Vec<(String, J)>) -> Result<(), Reason> {
        let store: Option<String> = self
            .conn
            .query_row("SELECT value FROM store_meta WHERE key='store_id'", [], |row| row.get(0))
            .optional()
            .map_err(|error| self.failed(error))?;
        event.push(("store_id".into(), J::Str(store.ok_or(BROKEN)?)));
        let mut statement = self
            .conn
            .prepare_cached(
                "SELECT b.auth_effect_ordinal,i.item_key,b.row_version,v.payload_hash,creation.transition_id,b.canonical_ref,\
                 b.dep_epoch,b.dep_operation,i.collection_id IS ?2 AND e.row_id IS b.row_id AND e.item_key IS i.item_key \
                 AND (b.row_version IS e.version_before OR b.row_version IS e.version_after) \
                 FROM version_source_bindings b LEFT JOIN item_rows i ON i.row_id=b.row_id \
                 LEFT JOIN version_identity v ON v.row_id=b.row_id AND v.row_version=b.row_version \
                 LEFT JOIN txns creation ON creation.txn_id=v.txn_id \
                 LEFT JOIN audit_effects e ON e.txn_id=b.auth_txn_id AND e.ordinal=b.auth_effect_ordinal \
                 WHERE b.auth_txn_id=?1",
            )
            .map_err(|error| self.failed(error))?;
        let mut rows = statement
            .query((id, txn.text("collection_id")?))
            .map_err(|error| self.failed(error))?;
        let mut bindings = Vec::new();
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            self.live()?;
            let text = |at: usize| row.get::<_, Option<String>>(at);
            let read = || -> rusqlite::Result<_> {
                Ok((
                    (row.get::<_, i64>(0)?, text(1)?, row.get::<_, i64>(2)?, text(3)?),
                    (text(4)?, text(5)?, text(6)?, text(7)?, row.get::<_, bool>(8)?),
                ))
            };
            let ((ordinal, key, version, payload), (creation, reference, epoch, operation, bound)) =
                read().map_err(|error| self.failed(error))?;
            let (Some(key), Some(payload), Some(creation), Some(reference), Some(operation), true) =
                (key, payload, creation, reference, operation, bound)
            else {
                return Err(BROKEN);
            };
            // `version_sources.Binding`
            let named = |text: &str| (1..=1024).contains(&text.chars().count());
            let stored = links::stored(&reference);
            let identified = stored.strip_prefix(links::SCHEMES[0]).and_then(|rest| rest.strip_prefix("memory/"));
            let sound = ordinal >= 0
                && !key.is_empty()
                && version >= 1
                && is_sha256(&payload)
                && creation.len() == 24
                && creation.bytes().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
                && identified.is_some_and(read::canonical_uuid)
                && epoch.as_deref().is_none_or(named)
                && named(&operation);
            if !sound {
                return Err(BROKEN);
            }
            let shown = J::obj([
                ("effect_ordinal", J::Int(ordinal)), ("item_key", J::str(key.as_str())), ("row_version", J::Int(version)),
                ("payload_hash", J::Str(payload)), ("creation_transition", J::Str(creation)),
                ("canonical_ref", J::str(stored.as_str())), ("dep_epoch", epoch.map_or(J::Null, J::Str)),
                ("dep_operation", J::Str(operation)),
            ]);
            bindings.push(((ordinal, key, version, stored), shown));
        }
        bindings.sort_by(|left, right| left.0.cmp(&right.0));
        event.push(("source_bindings".into(), J::Arr(bindings.into_iter().map(|(_, shown)| shown).collect())));
        let mut statement = self
            .conn
            .prepare_cached(
                "SELECT ordinal,dependency_current_complete,dependency_prior_complete FROM audit_effects \
                 WHERE txn_id=? ORDER BY ordinal",
            )
            .map_err(|error| self.failed(error))?;
        let complete = statement
            .query_map([id], |row| {
                let stated = |at| Ok::<_, rusqlite::Error>(row.get::<_, Option<bool>>(at)?.map_or(J::Null, J::Bool));
                Ok(J::obj([
                    ("effect_ordinal", J::Int(row.get(0)?)), ("current", stated(1)?), ("prior", stated(2)?),
                ]))
            })
            .and_then(Iterator::collect)
            .map_err(|error| self.failed(error))?;
        event.push(("source_completeness".into(), J::Arr(complete)));
        Ok(())
    }

    /// `timeline.stored_member`: what the event says of when its rows held.
    fn timeline(&self, id: i64) -> Result<J, Reason> {
        #[derive(Default)]
        struct Entry {
            effective_at: Option<String>,
            points: Vec<(String, J)>,
        }
        let mut entries: BTreeMap<String, Entry> = BTreeMap::new();
        let mut statement = self
            .conn
            .prepare_cached(
                "SELECT e.item_key,v.effective_at FROM audit_effects e JOIN version_effective v \
                 ON v.row_id=e.row_id AND v.row_version=e.version_after WHERE e.txn_id=?",
            )
            .map_err(|error| self.failed(error))?;
        let stated: Vec<(String, Option<String>)> = statement
            .query_map([id], |row| Ok((row.get(0)?, row.get(1)?)))
            .and_then(Iterator::collect)
            .map_err(|error| self.failed(error))?;
        for (key, at) in stated {
            entries.entry(key).or_default().effective_at = at;
        }
        let mut statement = self
            .conn
            .prepare_cached(
                "SELECT e.item_key,e.version_after IS p.row_version AND (p.corrects_txn IS NULL OR c.transition_id IS NOT NULL),\
                 p.field_path,p.placement,p.effective_at,p.value_json,c.transition_id FROM timeline_points p \
                 LEFT JOIN audit_effects e ON e.txn_id=p.txn_id AND e.row_id=p.row_id \
                 LEFT JOIN txns c ON c.txn_id=p.corrects_txn WHERE p.txn_id=?",
            )
            .map_err(|error| self.failed(error))?;
        let mut rows = statement.query([id]).map_err(|error| self.failed(error))?;
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            self.live()?;
            let read = || -> rusqlite::Result<(Option<String>, bool, String, [Option<J>; 4])> {
                let value = |at| Ok::<_, rusqlite::Error>(cell(row.get_ref(at)?));
                Ok((row.get(0)?, row.get(1)?, row.get(2)?, [value(3)?, value(4)?, value(5)?, value(6)?]))
            };
            let (key, bound, field, values) = read().map_err(|error| self.failed(error))?;
            let [Some(placement), Some(at), Some(value), Some(corrects)] = values else { return Err(BROKEN) };
            let entry = entries.entry(key.filter(|_| bound).ok_or(BROKEN)?).or_default();
            // Python sorts by the field alone, so two facts of one field would stand in the order of its rows.
            if entry.points.iter().any(|(known, _)| *known == field) {
                return Err(UNPORTED);
            }
            let point = J::obj([
                ("field", J::str(field.as_str())), ("placement", placement), ("effective_at", at),
                ("value_json", value), ("corrects", corrects),
            ]);
            entry.points.push((field, point));
        }
        let shown = entries.into_iter().map(|(key, mut entry)| {
            entry.points.sort_by(|left, right| left.0.cmp(&right.0));
            J::obj([
                ("key", J::Str(key)), ("effective_at", entry.effective_at.map_or(J::Null, J::Str)),
                ("points", J::Arr(entry.points.into_iter().map(|(_, point)| point).collect())),
            ])
        });
        Ok(J::Arr(shown.collect()))
    }
}

fn whole(value: &J) -> Option<i64> {
    if let J::Int(value) = value { Some(*value) } else { None }
}
