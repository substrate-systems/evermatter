//! The proof that a history rests on (`collection_store.history.verify`): the store's chain from its first commit to the
//! head that the store names, and each transaction of one collection from its immutable effects and versions. The store's
//! own mark of what was proved (`verified_through_txn`) is never taken as a proof. Any break goes back to Python.
//!
//! `prove` is the one door of this module, so that another port of the same proof can take its place.

use std::sync::{LazyLock, Mutex, PoisonError};

use rusqlite::Row;

use super::{payload_hash, Reads, UNPROVED};
use crate::json::J;
use crate::links;
use crate::protocol::{Place, Reason};
use crate::read;
use crate::sha256;

/// The store that a proof is about: its file, its id and the id of its instance.
#[derive(Clone, PartialEq, Eq)]
pub(super) struct Identity {
    pub place: Place,
    pub store_id: String,
    pub instance_id: String,
}

/// How far one collection is proved: its last transaction, its head and its generation.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct Prefix {
    through: i64,
    head: Option<String>,
    generation: i64,
}

/// What this process proved of one store (`history.PrefixProofs`), the last collection asked for at the end.
#[derive(Clone, Default)]
struct Proofs {
    sequence: i64,
    head: Option<String>,
    collections: Vec<(String, Prefix)>,
}

/// The collections of one store and the stores that are remembered.
const COLLECTIONS: usize = 128;
const STORES: usize = 4;

static PROVED: LazyLock<Mutex<Vec<(Identity, Proofs)>>> = LazyLock::new(Mutex::default);

/// Prove the store's chain and every transaction of `collection`, but only what this process has not proved yet. The
/// transactions `shown` decide the reply, so they are proved on every call.
pub(super) fn prove(
    reads: &Reads, store: &Identity, collection: &str, controls: &[String], shown: &[i64],
) -> Result<(), Reason> {
    let known = |held: &[(Identity, Proofs)]| held.iter().find(|(held, _)| held == store).map(|(_, proofs)| proofs.clone());
    let mut proofs = known(&PROVED.lock().unwrap_or_else(PoisonError::into_inner)).unwrap_or_default();
    // A store that was put back to an older state holds another transaction there, or none.
    let fresh = proofs.sequence > 0 && reads.head_at(proofs.sequence)? != proofs.head;
    if fresh {
        proofs = Proofs::default();
    }
    let walk = Walk { reads, controls, store_id: &store.store_id };
    let done = walk.store(&mut proofs).and_then(|()| walk.collection(&mut proofs, collection, shown));
    let mut held = PROVED.lock().unwrap_or_else(PoisonError::into_inner);
    let other = held.iter().position(|(held, _)| held == store).map(|at| held.remove(at).1);
    let keep = match done {
        Ok(()) => Some(proofs),
        // What is proved up to here stays proved, so that the next call gets further.
        Err(Reason::Deadline | Reason::DoorGone | Reason::StoreClosed) => Some(proofs),
        Err(_) => None,
    };
    if let Some(mut keep) = keep {
        // Another request may have proved more in the meantime.
        if let Some(other) = other.filter(|other| !fresh && other.sequence > keep.sequence) {
            (keep.sequence, keep.head) = (other.sequence, other.head);
        }
        held.push((store.clone(), keep));
        if held.len() > STORES {
            held.remove(0);
        }
    }
    done
}

/// One row of `txns`.
struct Txn {
    id: i64,
    transition: String,
    collection: String,
    operation: String,
    generation: (i64, i64),
    manifest: (Option<i64>, Option<i64>),
    why: String,
    request_hash: Option<String>,
    receipt: String,
    committed_at: String,
    previous: Option<String>,
    event_hash: String,
    imported: bool,
    version: i64,
    timeline: Option<i64>,
}

const TXN: &str = "SELECT txn_id,transition_id,collection_id,operation,generation_before,generation_after,\
    manifest_version_before,manifest_version_after,why,request_hash,receipt_json,committed_at,prev_event_hash,event_hash,\
    legacy_event_json IS NOT NULL,event_version,timeline_version FROM txns";

impl Txn {
    fn read(row: &Row) -> rusqlite::Result<Txn> {
        Ok(Txn {
            id: row.get(0)?,
            transition: row.get(1)?,
            collection: row.get(2)?,
            operation: row.get(3)?,
            generation: (row.get(4)?, row.get(5)?),
            manifest: (row.get(6)?, row.get(7)?),
            why: row.get(8)?,
            request_hash: row.get(9)?,
            receipt: row.get(10)?,
            committed_at: row.get(11)?,
            previous: row.get(12)?,
            event_hash: row.get(13)?,
            imported: row.get(14)?,
            version: row.get(15)?,
            timeline: row.get(16)?,
        })
    }
}

fn hex(text: &str, length: usize) -> bool {
    text.len() == length && text.bytes().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn opt(text: Option<&str>) -> J {
    text.map_or(J::Null, J::str)
}

/// `tokens.store_head_hash`.
fn store_head(previous: Option<&str>, sequence: i64, event: &str) -> Option<String> {
    (previous.is_none_or(|previous| hex(previous, 64)) && hex(event, 64)).then(|| {
        let whole = ["exomem-store-head:v1", previous.unwrap_or_default(), &sequence.to_string(), event].join("\0");
        sha256::hex_digest(whole.as_bytes())
    })
}

/// How an effect that does not name its immutable version and predecessor is found (`history._refuse_unbound_effects`).
const UNBOUND: &str = "SELECT EXISTS(SELECT 1 FROM audit_effects e LEFT JOIN item_rows i ON i.row_id=e.row_id \
    LEFT JOIN version_identity v ON v.row_id=e.row_id AND v.row_version=e.version_after \
    LEFT JOIN version_identity p ON p.row_id=e.row_id AND p.row_version=e.version_before \
    WHERE e.txn_id=:txn AND (i.row_id IS NULL OR v.row_id IS NULL OR i.collection_id IS NOT :collection \
    OR i.item_key IS NOT e.item_key OR v.payload_hash IS NOT e.hash_after \
    OR e.version_after IS NOT CASE WHEN :moved THEN e.version_before WHEN e.version_before IS NULL THEN 1 \
    ELSE e.version_before + 1 END OR (NOT :moved AND v.txn_id IS NOT :txn) OR p.payload_hash IS NOT e.hash_before))";

/// The Source bindings that a transaction made (`version_sources.reconstruct`).
const BINDINGS: &str = "SELECT b.auth_effect_ordinal,i.collection_id,i.item_key,b.row_version,v.payload_hash,\
    creation.transition_id,b.canonical_ref,b.dep_epoch,b.dep_operation,\
    e.row_id IS b.row_id AND e.item_key IS i.item_key AND (b.row_version IS e.version_before OR b.row_version IS e.version_after) \
    FROM version_source_bindings b LEFT JOIN item_rows i ON i.row_id=b.row_id \
    LEFT JOIN version_identity v ON v.row_id=b.row_id AND v.row_version=b.row_version \
    LEFT JOIN txns creation ON creation.txn_id=v.txn_id \
    LEFT JOIN audit_effects e ON e.txn_id=b.auth_txn_id AND e.ordinal=b.auth_effect_ordinal WHERE b.auth_txn_id=?";

impl Reads<'_> {
    fn head_at(&self, sequence: i64) -> Result<Option<String>, Reason> {
        self.one("SELECT store_head_hash FROM txns WHERE commit_seq=?", [sequence], |row| row.get(0))
    }
}

/// `version_sources.Binding`: a Source that a version of a row cites, and the effect that says so.
struct Binding {
    ordinal: i64,
    collection: String,
    key: String,
    version: i64,
    payload: String,
    creator: String,
    source: String,
    epoch: Option<String>,
    operation: String,
    /// The effect is one on this version of this row.
    bound: bool,
}

impl Binding {
    fn sound(&self, collection: &str) -> bool {
        let sized = |text: &str| (1..=1024).contains(&text.chars().count());
        self.bound
            && self.collection == collection
            && self.ordinal >= 0
            && self.version >= 1
            && !self.key.is_empty()
            && hex(&self.payload, 64)
            && hex(&self.creator, 24)
            && page_ref(&self.source)
            && self.epoch.as_deref().is_none_or(sized)
            && sized(&self.operation)
    }

    fn shown(self) -> J {
        J::obj([
            ("effect_ordinal", J::Int(self.ordinal)), ("item_key", J::Str(self.key)), ("row_version", J::Int(self.version)),
            ("payload_hash", J::Str(self.payload)), ("creation_transition", J::Str(self.creator)),
            ("canonical_ref", J::Str(self.source)), ("dep_epoch", self.epoch.map_or(J::Null, J::Str)),
            ("dep_operation", J::Str(self.operation)),
        ])
    }
}

struct Walk<'a> {
    reads: &'a Reads<'a>,
    /// `mutation_terminal.CONTROL_OPERATIONS`: the operations that change no row.
    controls: &'a [String],
    store_id: &'a str,
}

impl Walk<'_> {
    /// Every commit follows from the one before it, and the last one is the head that the store names.
    fn store(&self, proofs: &mut Proofs) -> Result<(), Reason> {
        let reads = self.reads;
        let failed = |error| reads.failed(error);
        let mut statement = reads
            .conn
            .prepare_cached("SELECT commit_seq,event_hash,store_head_hash FROM txns WHERE commit_seq>? ORDER BY commit_seq")
            .map_err(failed)?;
        let mut rows = statement.query([proofs.sequence]).map_err(failed)?;
        while let Some(row) = rows.next().map_err(failed)? {
            let read = || Ok((row.get::<_, i64>(0)?, row.get::<_, String>(1)?, row.get::<_, String>(2)?));
            let (sequence, event, head) = read().map_err(failed)?;
            let derived = store_head(proofs.head.as_deref(), sequence, &event);
            if sequence != proofs.sequence + 1 || derived.as_ref() != Some(&head) {
                return Err(UNPROVED);
            }
            (proofs.sequence, proofs.head) = (sequence, derived);
            if sequence % 1024 == 0 {
                reads.check()?;
            }
        }
        // `chain.recorded_head`.
        let recorded = |key: &str| {
            reads.one("SELECT value FROM store_meta WHERE key=?", [key], |row| row.get::<_, String>(0))
        };
        let sequence = recorded("commit_seq")?.unwrap_or_else(|| "0".to_owned());
        if sequence != proofs.sequence.to_string() || recorded("store_head_hash")? != proofs.head {
            return Err(UNPROVED);
        }
        Ok(())
    }

    fn collection(&self, proofs: &mut Proofs, id: &str, shown: &[i64]) -> Result<(), Reason> {
        let reads = self.reads;
        let mut prefix = match proofs.collections.iter().position(|(known, _)| known == id) {
            Some(at) => proofs.collections.remove(at).1,
            None => Prefix::default(),
        };
        let named = "SELECT c.verified_through_txn IS NULL OR EXISTS(SELECT 1 FROM txns t \
             WHERE t.txn_id=c.verified_through_txn AND t.collection_id=c.collection_id) \
             FROM collections c WHERE c.collection_id=?";
        // A mark that names no transaction of the collection makes Python begin again.
        if !reads.one(named, [id], |row| row.get::<_, bool>(0))?.ok_or(UNPROVED)? {
            prefix = Prefix::default();
        }
        let start = prefix.through;
        let done = self.events(&mut prefix, id).and_then(|()| {
            let current = reads.one(
                "SELECT audit_head,generation FROM collections WHERE collection_id=?",
                [id],
                |row| Ok((row.get::<_, Option<String>>(0)?, row.get::<_, i64>(1)?)),
            )?;
            if current.as_ref() != Some(&(prefix.head.clone(), prefix.generation)) {
                return Err(UNPROVED);
            }
            for txn in shown.iter().filter(|txn| **txn <= start) {
                reads.check()?;
                let found = reads.one(&format!("{TXN} WHERE txn_id=? AND collection_id=?"), (txn, id), Txn::read)?;
                let txn = found.ok_or(UNPROVED)?;
                self.event(&txn)?;
                self.link(&txn)?;
            }
            Ok(())
        });
        proofs.collections.push((id.to_owned(), prefix));
        if proofs.collections.len() > COLLECTIONS {
            proofs.collections.remove(0);
        }
        done
    }

    /// The head of the commit follows from the head of the one before it.
    fn link(&self, txn: &Txn) -> Result<(), Reason> {
        let sql = "SELECT t.commit_seq,t.store_head_hash,p.store_head_hash FROM txns t \
                   LEFT JOIN txns p ON p.commit_seq=t.commit_seq-1 WHERE t.txn_id=?";
        let read = |row: &Row| Ok((row.get::<_, i64>(0)?, row.get::<_, String>(1)?, row.get::<_, Option<String>>(2)?));
        let (sequence, head, previous) = self.reads.one(sql, [txn.id], read)?.ok_or(UNPROVED)?;
        let first = (sequence == 1) == previous.is_none();
        let follows = first && store_head(previous.as_deref(), sequence, &txn.event_hash).as_ref() == Some(&head);
        follows.then_some(()).ok_or(UNPROVED)
    }

    /// The transactions of the collection after the proved ones, in their order.
    fn events(&self, prefix: &mut Prefix, id: &str) -> Result<(), Reason> {
        let reads = self.reads;
        let failed = |error| reads.failed(error);
        let mut statement = reads
            .conn
            .prepare_cached(&format!("{TXN} WHERE collection_id=? AND txn_id>? ORDER BY txn_id"))
            .map_err(failed)?;
        let mut rows = statement.query((id, prefix.through)).map_err(failed)?;
        while let Some(row) = rows.next().map_err(failed)? {
            reads.check()?;
            let txn = Txn::read(row).map_err(failed)?;
            self.event(&txn)?;
            let (before, after) = txn.generation;
            if txn.previous != prefix.head || before != prefix.generation {
                return Err(UNPROVED);
            }
            if after != before {
                if after != before + 1 {
                    return Err(UNPROVED);
                }
                (prefix.head, prefix.generation) = (Some(txn.event_hash), after);
            }
            prefix.through = txn.id;
        }
        Ok(())
    }

    /// `history.verify_event`: the hash of a transaction follows from its own columns, its manifest, its effects and the
    /// versions that they name. An imported one is another envelope, which Python reads.
    fn event(&self, txn: &Txn) -> Result<(), Reason> {
        if txn.imported || txn.operation == "legacy_import" || !matches!(txn.version, 1 | 2) {
            return Err(UNPROVED);
        }
        let manifest: String = self
            .reads
            .one(
                "SELECT manifest_hash FROM collection_manifests WHERE collection_id=? AND manifest_version=?",
                (&txn.collection, txn.manifest.1),
                |row| row.get(0),
            )?
            .ok_or(UNPROVED)?;
        let count = |number: Option<i64>| number.map_or(J::Null, J::Int);
        let mut event = vec![
            ("transition_id", J::str(txn.transition.as_str())),
            ("collection_id", J::str(txn.collection.as_str())),
            ("operation", J::str(txn.operation.as_str())),
            ("generation_before", J::Int(txn.generation.0)),
            ("generation_after", J::Int(txn.generation.1)),
            ("manifest_version_before", count(txn.manifest.0)),
            ("manifest_version_after", count(txn.manifest.1)),
            ("prev_event_hash", opt(txn.previous.as_deref())),
            ("committed_at", J::str(txn.committed_at.as_str())),
            ("why", J::str(txn.why.as_str())),
            ("request_hash", opt(txn.request_hash.as_deref())),
            ("manifest_hash", J::Str(manifest)),
            ("effects", self.effects(txn)?),
        ];
        if txn.version == 2 {
            event.push(("store_id", J::str(self.store_id)));
            event.push(("source_bindings", self.bindings(txn)?));
            event.push(("source_completeness", self.completeness(txn)?));
        }
        match txn.timeline {
            Some(_) => event.push(("timeline", self.timeline(txn)?)),
            None if self.states_times(txn)? => return Err(UNPROVED),
            None => {}
        }
        let text = format!("exomem-collection-event:v{}\0{}", txn.version, J::obj(event).canonical());
        if sha256::hex_digest(text.as_bytes()) == txn.event_hash { Ok(()) } else { Err(UNPROVED) }
    }

    /// `history.effects`.
    fn effects(&self, txn: &Txn) -> Result<J, Reason> {
        let receipt = J::from_canonical(&txn.receipt).ok_or(UNPROVED)?;
        let members = |names: &[&str]| -> Result<J, Reason> {
            let member = |name: &&str| Some(((*name).to_owned(), receipt.get(name)?.clone()));
            names.iter().map(member).collect::<Option<_>>().map(J::Obj).ok_or(UNPROVED)
        };
        match txn.operation.as_str() {
            "retract" => return self.retraction(txn),
            control if self.controls.iter().any(|known| known == control) => return members(&["counts", "ids"]),
            "rebaseline" => return members(&["acknowledged_gap_codes", "gap_fingerprint", "checkpoint_snapshot_hash"]),
            _ => {}
        }
        let moved = txn.operation == "view_move";
        let bound = rusqlite::named_params! { ":txn": txn.id, ":collection": txn.collection, ":moved": moved };
        if self.reads.one(UNBOUND, bound, |row| row.get::<_, bool>(0))? != Some(false) {
            return Err(UNPROVED);
        }
        if moved {
            let first = "SELECT version_before FROM audit_effects WHERE txn_id=? ORDER BY ordinal LIMIT 1";
            let version = self.reads.one(first, [txn.id], |row| row.get::<_, Option<i64>>(0))?.ok_or(UNPROVED)?;
            let Some(J::Arr(paths)) = receipt.get("affected_paths") else { return Err(UNPROVED) };
            let [old, new, ..] = paths.as_slice() else { return Err(UNPROVED) };
            return Ok(J::obj([
                ("old_path", old.clone()), ("path", new.clone()), ("generation", J::Int(txn.generation.0)),
                ("version", version.map_or(J::Null, J::Int)),
            ]));
        }
        let mut found = self.material(txn)?;
        Ok(match txn.operation.as_str() {
            "bulk_upsert" => J::Arr(found),
            _ if found.is_empty() => J::Null,
            _ => found.swap_remove(0),
        })
    }

    /// `history._retract_material`.
    fn retraction(&self, txn: &Txn) -> Result<J, Reason> {
        let found = self.reads.all(
            "SELECT e.item_key,e.version_before,e.hash_before,e.effect='retract' AND e.version_after IS NULL \
             AND e.hash_after IS NULL AND i.collection_id IS ? AND i.item_key IS e.item_key AND p.payload_hash IS e.hash_before \
             FROM audit_effects e LEFT JOIN item_rows i ON i.row_id=e.row_id \
             LEFT JOIN version_identity p ON p.row_id=e.row_id AND p.row_version=e.version_before WHERE e.txn_id=?",
            (&txn.collection, txn.id),
            |row| {
                let text = |at| row.get::<_, Option<String>>(at);
                Ok((text(0)?, row.get::<_, Option<i64>>(1)?, text(2)?, row.get::<_, bool>(3)?))
            },
        )?;
        match found.as_slice() {
            [(Some(key), Some(version), Some(digest), true)] => Ok(J::obj([
                ("key", J::str(key.as_str())), ("retracted_version", J::Int(*version)),
                ("payload_hash", J::str(digest.as_str())),
            ])),
            _ => Err(UNPROVED),
        }
    }

    /// `history._effect_material`: each version decodes to the hash that its effect names.
    fn material(&self, txn: &Txn) -> Result<Vec<J>, Reason> {
        let effects = self.reads.all(
            "SELECT e.item_key,e.hash_after,v.schema_version,e.row_id,e.version_after FROM audit_effects e \
             JOIN version_identity v ON v.row_id=e.row_id AND v.row_version=e.version_after WHERE e.txn_id=? ORDER BY e.ordinal",
            [txn.id],
            |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?, row.get::<_, i64>(2)?, (row.get(3)?, row.get(4)?))),
        )?;
        let mut found = Vec::with_capacity(effects.len());
        for (key, hash, schema, named) in effects {
            self.reads.check()?;
            if payload_hash(schema, &key, &self.reads.version(&txn.collection, named)?) != hash {
                return Err(UNPROVED);
            }
            let sources = self.reads.all(
                "SELECT source_ref FROM item_sources WHERE row_id=? AND row_version=? ORDER BY ordinal",
                [named.0, named.1],
                |row| row.get::<_, String>(0).map(J::Str),
            )?;
            found.push(J::obj([("key", J::Str(key)), ("payload_hash", J::Str(hash)), ("sources", J::Arr(sources))]));
        }
        Ok(found)
    }

    /// `version_sources.material` of the bindings that the transaction made.
    fn bindings(&self, txn: &Txn) -> Result<J, Reason> {
        let mut found = self.reads.all(BINDINGS, [txn.id], |row| {
            let text = |at| row.get::<_, Option<String>>(at);
            Ok(Binding {
                ordinal: row.get(0)?,
                collection: text(1)?.unwrap_or_default(),
                key: text(2)?.unwrap_or_default(),
                version: row.get(3)?,
                payload: text(4)?.unwrap_or_default(),
                creator: text(5)?.unwrap_or_default(),
                source: row.get(6)?,
                epoch: text(7)?,
                operation: row.get(8)?,
                bound: row.get(9)?,
            })
        })?;
        if !found.iter().all(|held| held.sound(&txn.collection)) {
            return Err(UNPROVED);
        }
        let place = |held: &Binding| (held.ordinal, held.key.clone(), held.version, held.source.clone());
        found.sort_by_cached_key(place);
        Ok(J::Arr(found.into_iter().map(Binding::shown).collect()))
    }

    fn completeness(&self, txn: &Txn) -> Result<J, Reason> {
        let flag = |row: &Row, at| Ok::<_, rusqlite::Error>(row.get::<_, Option<bool>>(at)?.map_or(J::Null, J::Bool));
        let sql = "SELECT ordinal,dependency_current_complete,dependency_prior_complete FROM audit_effects \
                   WHERE txn_id=? ORDER BY ordinal";
        let each = |row: &Row| {
            Ok(J::obj([("effect_ordinal", J::Int(row.get(0)?)), ("current", flag(row, 1)?), ("prior", flag(row, 2)?)]))
        };
        self.reads.all(sql, [txn.id], each).map(J::Arr)
    }

    /// Whether the store holds a stated time of the transaction (`timeline.unmarked_facts`).
    fn states_times(&self, txn: &Txn) -> Result<bool, Reason> {
        let sql = "SELECT EXISTS(SELECT 1 FROM timeline_points WHERE txn_id=?1) OR EXISTS(SELECT 1 FROM audit_effects e \
                   JOIN version_effective v ON v.row_id=e.row_id AND v.row_version=e.version_after WHERE e.txn_id=?1)";
        self.reads.one(sql, [txn.id], |row| row.get(0))?.ok_or(UNPROVED)
    }

    /// `timeline.stored_member`: the stated time and the points of each row, by its key.
    fn timeline(&self, txn: &Txn) -> Result<J, Reason> {
        let mut entries: std::collections::BTreeMap<String, (J, Vec<(String, J)>)> = Default::default();
        let stated = self.reads.all(
            "SELECT e.item_key,v.effective_at FROM audit_effects e JOIN version_effective v \
             ON v.row_id=e.row_id AND v.row_version=e.version_after WHERE e.txn_id=?",
            [txn.id],
            |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)),
        )?;
        for (key, at) in stated {
            entries.entry(key).or_insert((J::Null, Vec::new())).0 = J::Str(at);
        }
        let points = self.reads.all(
            "SELECT e.item_key,p.field_path,p.placement,p.effective_at,p.value_json,c.transition_id,\
             e.version_after IS p.row_version AND (p.corrects_txn IS NULL OR c.transition_id IS NOT NULL) \
             FROM timeline_points p LEFT JOIN audit_effects e ON e.txn_id=p.txn_id AND e.row_id=p.row_id \
             LEFT JOIN txns c ON c.txn_id=p.corrects_txn WHERE p.txn_id=?",
            [txn.id],
            |row| {
                let text = |at| row.get::<_, Option<String>>(at);
                let shown = |at| Ok::<_, rusqlite::Error>(text(at)?.map_or(J::Null, J::Str));
                let field: String = row.get(1)?;
                let point = J::obj([
                    ("field", J::str(field.as_str())), ("placement", shown(2)?), ("effective_at", shown(3)?),
                    ("value_json", shown(4)?), ("corrects", shown(5)?),
                ]);
                Ok((text(0)?, field, point, row.get::<_, bool>(6)?))
            },
        )?;
        for (key, field, point, bound) in points {
            let key = key.filter(|_| bound).ok_or(UNPROVED)?;
            entries.entry(key).or_insert((J::Null, Vec::new())).1.push((field, point));
        }
        let shown = |(key, (at, mut points)): (String, (J, Vec<(String, J)>))| {
            points.sort_by(|left, right| left.0.cmp(&right.0));
            let points = points.into_iter().map(|(_, point)| point).collect();
            J::obj([("key", J::Str(key)), ("effective_at", at), ("points", J::Arr(points))])
        };
        Ok(J::Arr(entries.into_iter().map(shown).collect()))
    }
}

/// `version_sources._reference` for a reference as the store keeps it.
fn page_ref(text: &str) -> bool {
    text.strip_prefix(links::SCHEMES[0])
        .and_then(|rest| rest.strip_prefix("memory/"))
        .is_some_and(read::canonical_uuid)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The digests that Python's `tokens.store_head_hash` gives for the same two commits.
    #[test]
    fn a_head_follows_from_the_one_before_it() {
        let event = "a".repeat(64);
        let first = store_head(None, 1, &event).unwrap();
        assert_eq!(first, "07019774918cda308f72a914ba4ec2594dbe9f79b30cf7946c7d785b3490e572");
        assert_eq!(store_head(Some(&first), 2, &event).unwrap(), "23afe0a5dfd712bafdbcc92e779c05e21f4aae033a442d06e5700f8586211196");
        assert_eq!(store_head(Some("short"), 2, &event), None);
        assert_eq!(store_head(None, 1, &"A".repeat(64)), None);
    }

    #[test]
    fn only_a_stored_reference_of_a_page_binds_a_source() {
        assert!(page_ref("exomem://memory/00000000-0000-4000-8000-000000000001"));
        for other in ["evermatter://memory/00000000-0000-4000-8000-000000000001", "exomem://memory/", "exomem://records/x"] {
            assert!(!page_ref(other), "{other}");
        }
    }
}
