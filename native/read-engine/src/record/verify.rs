//! The net under a save of a row, and under the transaction of a manifest that comes before it in the same commit.
//!
//! Before the commit, each transaction after the mark of the collection and its links are read again from what is stored,
//! by the rules of Python's verifier (`collection_store.history.verify`). Only then does the mark move. Nothing here calls
//! the code that wrote the rows or takes a value from it. A fault there gives two hashes that differ, the save rolls back,
//! and Python serves it.
//!
//! Two things are not proven here. Both sides share the decoder of a row with its memo (`cells::Memo`), the JSON text
//! (`J::canonical`), `sha256` and `fold::Unicode`: a fault in one of these is in both hashes, and only the comparison with
//! Python finds it (`native/test_record_save_history.py`). And what lies before the mark is taken as proven, as by a handle
//! of Python that is open. A Python that has just started verifies from the first transaction and refuses a collection
//! with damage there; the daily audit finds it.

use rusqlite::types::ValueRef;
use rusqlite::{params, Connection, OptionalExtension, Params};

use super::{chain, row, Target};
use crate::cells::Memo;
use crate::fold::Unicode;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::StoreError;
use crate::rows::Stored;
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// What an event says of its transaction as the row has it, and the hash of the manifest.
const SAID: [&str; 12] = [
    "transition_id", "collection_id", "operation", "generation_before", "generation_after", "manifest_version_before",
    "manifest_version_after", "prev_event_hash", "committed_at", "why", "request_hash", "manifest_hash",
];
const POINT: [&str; 5] = ["field", "placement", "effective_at", "value_json", "corrects"];

/// The one transaction after the mark, with its manifest, the last one before it that moved the collection, the one
/// before it in the store, and the head that the store records. A new collection has no mark.
const NEWEST: &str = "SELECT t.*,m.manifest_hash,\
    (SELECT value FROM store_meta WHERE key='store_id') AS store_id,\
    (SELECT value FROM store_meta WHERE key='store_head_hash') AS recorded_head,\
    (SELECT CAST(value AS INTEGER) FROM store_meta WHERE key='commit_seq') AS recorded_seq,\
    (SELECT p.store_head_hash FROM txns p WHERE p.commit_seq=t.commit_seq-1) AS head_before,\
    l.event_hash AS last_event,COALESCE(l.generation_after,0) AS last_generation \
    FROM collections c JOIN txns t ON t.collection_id=c.collection_id \
    AND t.txn_id>COALESCE(c.verified_through_txn,0) \
    LEFT JOIN collection_manifests m ON m.collection_id=t.collection_id AND m.manifest_version=t.manifest_version_after \
    LEFT JOIN txns l ON l.txn_id=(SELECT MAX(b.txn_id) FROM txns b WHERE b.collection_id=t.collection_id \
    AND b.txn_id<t.txn_id AND b.generation_after!=b.generation_before) \
    WHERE c.collection_id=?";

/// The pages that the versions of a transaction cite, and whether each entry belongs to an effect of it
/// (`version_sources.reconstruct`). No save of this engine adds a page to a version that is there already.
const BINDINGS: &str = "SELECT b.auth_effect_ordinal AS effect_ordinal,e.item_key,b.row_version,v.payload_hash,\
    t.transition_id AS creation_transition,b.canonical_ref,b.dep_epoch,b.dep_operation,\
    e.row_id IS b.row_id AND e.version_after IS b.row_version AND v.txn_id IS t.txn_id AS is_bound \
    FROM version_source_bindings b JOIN txns t ON t.txn_id=b.auth_txn_id \
    LEFT JOIN audit_effects e ON e.txn_id=b.auth_txn_id AND e.ordinal=b.auth_effect_ordinal \
    LEFT JOIN version_identity v ON v.row_id=b.row_id AND v.row_version=b.row_version WHERE b.auth_txn_id=? \
    ORDER BY b.auth_effect_ordinal,e.item_key,b.row_version,b.canonical_ref";
const BINDING: [&str; 8] = [
    "effect_ordinal", "item_key", "row_version", "payload_hash", "creation_transition", "canonical_ref", "dep_epoch",
    "dep_operation",
];

/// The effects of a transaction, and whether each is bound to its row and to the versions that it names
/// (`history._refuse_unbound_effects`).
const EFFECTS: &str = "SELECT e.ordinal,e.row_id,e.item_key,e.version_after,e.hash_after,v.schema_version,\
    e.dependency_current_complete AS current,e.dependency_prior_complete AS prior,\
    i.collection_id IS t.collection_id AND i.item_key IS e.item_key AND i.row_version IS e.version_after \
    AND i.payload_hash IS e.hash_after AND v.payload_hash IS e.hash_after AND v.txn_id IS e.txn_id \
    AND e.version_after IS COALESCE(e.version_before+1,1) AND p.payload_hash IS e.hash_before AS is_bound \
    FROM audit_effects e JOIN txns t ON t.txn_id=e.txn_id LEFT JOIN item_rows i ON i.row_id=e.row_id \
    LEFT JOIN version_identity v ON v.row_id=e.row_id AND v.row_version=e.version_after \
    LEFT JOIN version_identity p ON p.row_id=e.row_id AND p.row_version=e.version_before WHERE e.txn_id=? \
    ORDER BY e.ordinal";

/// The row that a transaction took back, the version that it ended, and whether the effect is bound to both
/// (`history._retract_material`).
const RETRACTED: &str = "SELECT e.item_key AS key,e.version_before AS retracted_version,e.hash_before AS payload_hash,\
    e.effect IS 'retract' AND e.version_after IS NULL AND e.hash_after IS NULL AND i.collection_id IS t.collection_id \
    AND i.item_key IS e.item_key AND i.row_version IS e.version_before AND i.retracted_txn IS e.txn_id \
    AND i.natural_key IS NULL AND p.payload_hash IS e.hash_before AS is_bound \
    FROM audit_effects e JOIN txns t ON t.txn_id=e.txn_id LEFT JOIN item_rows i ON i.row_id=e.row_id \
    LEFT JOIN version_identity p ON p.row_id=e.row_id AND p.row_version=e.version_before WHERE e.txn_id=?";

/// Prove the transaction of a row that this save added to the collection, and move the collection's mark to it.
pub fn newest(tx: &Connection, target: &Target) -> Result<(), Refusal> {
    prove(tx, &target.found.id, Some(target))
}

/// The same for the transaction that stored a manifest of the collection `id`: its first one, or a revision.
pub fn manifest(tx: &Connection, id: &str) -> Result<(), Refusal> {
    prove(tx, id, None)
}

fn prove(tx: &Connection, id: &str, target: Option<&Target>) -> Result<(), Refusal> {
    let found = rows(tx, NEWEST, [id])?;
    let [txn] = found.as_slice() else { return Err(back(StoreError)) };
    let number = whole(txn, "txn_id")?;
    let is_retraction = txn.get("operation") == Some(&J::str("retract"));
    let mut event = picked(txn, &SAID);
    let (form, more) = match target {
        None => (1, revised(tx, id, txn, number)?),
        Some(_) if is_retraction => (1, retracted(tx, txn, number)?),
        Some(target) => (2, written(tx, target, txn, number)?),
    };
    event.extend(more);
    require(txn.get("event_version") == Some(&J::Int(form)), StoreError)?;
    let event = digest(&format!("exomem-collection-event:v{form}"), &J::Obj(event).canonical());
    require(txn.get("event_hash") == Some(&J::str(&event)), StoreError)?;

    let (seq, generation) = (whole(txn, "commit_seq")?, whole(txn, "generation_before")?);
    let Some(J::Str(before)) = txn.get("head_before") else { return Err(back(StoreError)) };
    let head = J::Str(digest("exomem-store-head:v1", &format!("{before}\0{seq}\0{event}")));
    let is_linked = [part(txn, "store_head_hash"), part(txn, "recorded_head")].iter().all(|stored| *stored == head)
        && whole(txn, "recorded_seq")? == seq
        && part(txn, "last_event") == part(txn, "prev_event_hash")
        && whole(txn, "last_generation")? == generation
        && whole(txn, "generation_after")? == generation + 1;
    require(is_linked, StoreError)?;
    let moved = tx.execute(
        "UPDATE collections SET verified_through_txn=? WHERE collection_id=? AND audit_head=? AND generation=? \
         AND manifest_version=?",
        params![number, id, event, generation + 1, whole(txn, "manifest_version_after")?],
    )?;
    require(moved == 1, StoreError)
}

/// What the event of a transaction says that stored a manifest. Its hash must be that of the stored text.
fn revised(tx: &Connection, id: &str, txn: &J, number: i64) -> Result<Vec<(String, J)>, Refusal> {
    let version = whole(txn, "manifest_version_after")?;
    let before = match part(txn, "manifest_version_before") {
        J::Null => 0,
        _ => whole(txn, "manifest_version_before")?,
    };
    let stored = "SELECT manifest_text FROM collection_manifests WHERE collection_id=? AND manifest_version=? AND txn_id=?";
    let text: Option<String> = tx.query_row(stored, params![id, version, number], |row| row.get(0)).optional()?;
    let hash = text.map(|text| J::Str(hex_digest(text.as_bytes())));
    require(hash.is_some() && hash.as_ref() == txn.get("manifest_hash") && version == before + 1, StoreError)?;
    require(part(txn, "timeline_version") == J::Null, StoreError)?;
    Ok(vec![("effects".to_owned(), J::Null)])
}

/// What the event of a transaction says that took a row back. It wrote no version and says nothing of its time.
fn retracted(tx: &Connection, txn: &J, number: i64) -> Result<Vec<(String, J)>, Refusal> {
    let found = rows(tx, RETRACTED, [number])?;
    let [effect] = found.as_slice() else { return Err(back(StoreError)) };
    require(effect.get("is_bound") == Some(&J::Int(1)) && part(txn, "timeline_version") == J::Null, StoreError)?;
    Ok(vec![("effects".to_owned(), J::Obj(picked(effect, &["key", "retracted_version", "payload_hash"])))])
}

/// What the event of a transaction says that wrote the version of a row, or of each of many.
fn written(tx: &Connection, target: &Target, txn: &J, number: i64) -> Result<Vec<(String, J)>, Refusal> {
    let is_bulk = txn.get("operation") == Some(&J::str(chain::BULK));
    let found = rows(tx, EFFECTS, [number])?;
    require(if is_bulk { !found.is_empty() } else { found.len() == 1 }, StoreError)?;
    let (mut effects, mut complete, mut timeline, mut points) = (Vec::new(), Vec::new(), Vec::new(), 0);
    for (at, effect) in found.iter().enumerate() {
        let (row, version) = (whole(effect, "row_id")?, whole(effect, "version_after")?);
        let payload = payload(tx, target, effect, row, version)?;
        require(effect.get("is_bound") == Some(&J::Int(1)) && effect.get("hash_after") == Some(&payload), StoreError)?;
        require(part(effect, "ordinal") == J::Int(at as i64), StoreError)?;
        let sources = "SELECT source_ref FROM item_sources WHERE row_id=? AND row_version=? ORDER BY ordinal";
        let sources = rows(tx, sources, [row, version])?;
        effects.push(J::obj([
            ("key", part(effect, "item_key")),
            ("payload_hash", payload),
            ("sources", J::Arr(sources.iter().map(|source| part(source, "source_ref")).collect())),
        ]));
        complete.push(J::obj([
            ("effect_ordinal", part(effect, "ordinal")), ("current", flag(effect, "current")), ("prior", flag(effect, "prior")),
        ]));
        let (member, stated) = self::timeline(tx, number, effect, row, version)?;
        timeline.extend(member);
        points += stated;
    }
    // A fact of a row that the transaction did not write would be in no entry.
    let stated: i64 = tx.query_row("SELECT COUNT(*) FROM timeline_points WHERE txn_id=?", [number], |row| row.get(0))?;
    require(stated == points, StoreError)?;
    let bindings = rows(tx, BINDINGS, [number])?;
    let is_bound = |binding: &J| is_bulk && binding.get("is_bound") == Some(&J::Int(1));
    require(bindings.iter().all(is_bound), StoreError)?;

    let mut said = vec![
        ("effects".to_owned(), if is_bulk { J::Arr(effects) } else { effects.remove(0) }),
        ("store_id".to_owned(), part(txn, "store_id")),
        ("source_bindings".to_owned(), J::Arr(bindings.iter().map(|binding| J::Obj(picked(binding, &BINDING))).collect())),
        ("source_completeness".to_owned(), J::Arr(complete)),
    ];
    if part(txn, "timeline_version") != J::Null {
        // `timeline.event_member` has the rows by their keys.
        timeline.sort_by_key(|member| part(member, "key").canonical());
        said.push(("timeline".to_owned(), J::Arr(timeline)));
    } else {
        require(timeline.is_empty(), StoreError)?;
    }
    Ok(said)
}

/// The hash of the stored version that an effect names (`tokens.payload_hash`).
fn payload(tx: &Connection, target: &Target, effect: &J, row: i64, version: i64) -> Result<J, Refusal> {
    let Stored::Native(layout) = &target.found.stored else { return Err(back(StoreError)) };
    let stored = row::read(tx, &target.found.stored, layout, &Memo::default(), row, version)?;
    let (mut values, body) = stored.ok_or_else(|| back(StoreError))?;
    values.sort_by(|left, right| left.0.cmp(&right.0));
    let unicode = target.unicode;
    let values = values.into_iter().map(|(name, value)| J::Arr(vec![J::Str(name), normalized(unicode, value)])).collect();
    let said = [part(effect, "schema_version"), part(effect, "item_key"), J::Arr(values), J::Str(unicode.composed(&body))];
    Ok(J::Str(hex_digest(J::Arr(said.into()).canonical().as_bytes())))
}

/// `tokens._normalize_json`: the text of every value, and no name.
fn normalized(unicode: Unicode, value: J) -> J {
    match value {
        J::Str(text) => J::Str(unicode.composed(&text)),
        J::Arr(items) => J::Arr(items.into_iter().map(|item| normalized(unicode, item)).collect()),
        J::Obj(entries) => J::Obj(entries.into_iter().map(|(name, value)| (name, normalized(unicode, value))).collect()),
        value => value,
    }
}

/// What the stored facts say of the time of the row (`timeline.stored_member`), and how many values they date. A fact must
/// belong to its version.
fn timeline(tx: &Connection, txn: i64, effect: &J, row: i64, version: i64) -> Result<(Option<J>, i64), Refusal> {
    let stated = "SELECT effective_at FROM version_effective WHERE row_id=? AND row_version=?";
    let stated = rows(tx, stated, [row, version])?;
    let points = rows(
        tx,
        "SELECT p.field_path AS field,p.placement,p.effective_at,p.value_json,c.transition_id AS corrects,\
         p.row_version=?3 AND (p.corrects_txn IS NULL)=(c.txn_id IS NULL) AS is_bound \
         FROM timeline_points p LEFT JOIN txns c ON c.txn_id=p.corrects_txn WHERE p.txn_id=?1 AND p.row_id=?2 ORDER BY p.field_path",
        [txn, row, version],
    )?;
    require(points.iter().all(|point| point.get("is_bound") == Some(&J::Int(1))), StoreError)?;
    if stated.is_empty() && points.is_empty() {
        return Ok((None, 0));
    }
    let member = J::obj([
        ("key", part(effect, "item_key")),
        ("effective_at", stated.first().map_or(J::Null, |stated| part(stated, "effective_at"))),
        ("points", J::Arr(points.iter().map(|point| J::Obj(picked(point, &POINT))).collect())),
    ]);
    Ok((Some(member), points.len() as i64))
}

/// `tokens._digest`, of parts that are joined already.
fn digest(domain: &str, parts: &str) -> String {
    hex_digest([domain, "\0", parts].concat().as_bytes())
}

fn part(row: &J, name: &str) -> J {
    row.get(name).cloned().unwrap_or(J::Null)
}

fn picked(row: &J, names: &[&str]) -> Vec<(String, J)> {
    names.iter().map(|name| ((*name).to_owned(), part(row, name))).collect()
}

fn whole(row: &J, name: &str) -> Result<i64, Refusal> {
    if let Some(J::Int(number)) = row.get(name) { Ok(*number) } else { Err(back(StoreError)) }
}

/// A stored 0 or 1, or null for what nobody knows.
fn flag(row: &J, name: &str) -> J {
    if let J::Int(number) = part(row, name) { J::Bool(number != 0) } else { J::Null }
}

/// The rows of a query, each an object of its columns.
fn rows(tx: &Connection, query: &str, values: impl Params) -> Result<Vec<J>, Refusal> {
    let mut query = tx.prepare(query)?;
    let names: Vec<String> = query.column_names().map(str::to_owned).collect();
    let (mut rows, mut found) = (query.query(values)?, Vec::new());
    while let Some(row) = rows.next()? {
        let mut cells = Vec::with_capacity(names.len());
        for (at, name) in names.iter().enumerate() {
            let cell = match row.get_ref(at)? {
                ValueRef::Null => J::Null,
                ValueRef::Integer(number) => J::Int(number),
                text => J::str(text.as_str().map_err(rusqlite::Error::from)?),
            };
            cells.push((name.clone(), cell));
        }
        found.push(J::Obj(cells));
    }
    Ok(found)
}
