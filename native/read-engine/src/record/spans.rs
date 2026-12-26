//! The index of the values that a field had over time, kept current by each write (`collection_store.timeline_index`).

use rusqlite::{params, Connection};

use super::{timeline, Target};
use crate::calendar;
use crate::derive::pyjson::{dumps, SORTED};
use crate::json::J;
use crate::note::back;
use crate::protocol::Reason::CollectionShape;
use crate::records::Kind;
use crate::save::Refusal;
use crate::sha256;

/// `timeline_index.KEY_FORMAT`.
const KEY_FORMAT: i64 = 2;
/// The tags of a value (`scalars.MISSING_TAG` and its siblings), and of one that does not fit its field
/// (`timeline_index.UNKEYED_TAG`).
const MISSING: i64 = 0;
const NULL: i64 = 1;
const BOOLEAN: i64 = 2;
const NUMBER: i64 = 3;
const STRING: i64 = 4;
const DATE: i64 = 5;
const DATETIME: i64 = 6;
const LINK: i64 = 7;
const UNKEYED: i64 = 255;

/// One row of `field_spans`, without its field and its row.
#[derive(PartialEq, Eq, PartialOrd, Ord)]
struct Entry {
    tag: i64,
    key: String,
    start: i64,
    seq: i64,
    end: Option<i64>,
    /// The value and the start of the span before it, for a link alone.
    prior_tag: Option<i64>,
    prior_key: Option<String>,
    prior_start: Option<i64>,
}

/// An index of the collection that takes the row.
struct Index {
    field_key: i64,
    field: String,
    kind: Kind,
}

/// `timeline_index.encoding_hash`: what the entries of a field of this type depend on. A field that is no scalar has no
/// index.
fn encoding_hash(kind: Kind) -> Option<String> {
    let name = match kind {
        Kind::String => "string",
        Kind::Integer => "integer",
        Kind::Number => "number",
        Kind::Boolean => "boolean",
        Kind::Date => "date",
        Kind::Datetime => "datetime",
        Kind::Enum => "enum",
        Kind::Link => "link",
        Kind::Array | Kind::Object => return None,
    };
    let encoding = J::obj([("type", J::str(name)), ("key_format", J::Int(KEY_FORMAT))]);
    Some(sha256::hex_digest(dumps(&encoding, SORTED).as_bytes()))
}

/// `timeline_index.keyed`: the tag and the key of a value, which its canonical text says.
fn keyed(value: Option<&str>, kind: Kind) -> Result<(i64, String), Refusal> {
    let Some(text) = value else { return Ok((MISSING, String::new())) };
    let tag = match (kind, J::from_canonical(text).ok_or_else(|| back(CollectionShape))?) {
        (_, J::Null) => NULL,
        (Kind::Boolean | Kind::Enum, J::Bool(_)) => BOOLEAN,
        (Kind::Integer | Kind::Number | Kind::Enum, J::Int(_) | J::Big(_)) => NUMBER,
        (Kind::Number | Kind::Enum, J::Float(_)) => NUMBER,
        (Kind::String | Kind::Enum, J::Str(_)) => STRING,
        (Kind::Link, J::Str(_)) => LINK,
        (Kind::Date, J::Str(text)) if calendar::iso_date(&text).is_some() => DATE,
        (Kind::Datetime, J::Str(text)) if calendar::instant(&text).is_some() => DATETIME,
        _ => UNKEYED,
    };
    Ok((tag, text.to_owned()))
}

/// The entries of one field, from its points in their order (`timeline.spans`, `timeline_index._entry`). Points that
/// follow each other with one value are one span.
fn entries(points: &[timeline::Point], kind: Kind) -> Result<Vec<Entry>, Refusal> {
    let mut found: Vec<Entry> = Vec::new();
    let mut previous: Option<&timeline::Point> = None;
    for point in points {
        if previous.is_some_and(|previous| previous.value == point.value) {
            continue;
        }
        let (tag, key) = keyed(point.value.as_deref(), kind)?;
        if let Some(last) = found.last_mut() {
            last.end = Some(point.order.0);
        }
        let prior = previous.filter(|_| kind == Kind::Link);
        let (prior_tag, prior_key) = prior.map(|prior| keyed(prior.value.as_deref(), kind)).transpose()?.unzip();
        let prior_start = prior.map(|prior| prior.order.0);
        found.push(Entry { tag, key, start: point.order.0, seq: point.order.1, end: None, prior_tag, prior_key, prior_start });
        // The first point of a span stands for it: the next one takes its value and its start.
        previous = Some(point);
    }
    Ok(found)
}

/// The indexes of the collection that take `row` (`timeline_index._reconciled`). The index of a field that the manifest
/// no longer declares goes away. One that is still being built takes only a row that its build has passed.
fn indexes(tx: &Connection, target: &Target, row: i64) -> Result<Vec<Index>, Refusal> {
    let mut stated = tx.prepare(
        "SELECT field_key,field_path,encoding_hash,ready!=0 OR built_through>=? FROM field_span_state \
         WHERE collection_id=? ORDER BY field_key",
    )?;
    let stated = stated.query_map(params![row, target.found.id], |state| {
        Ok((state.get::<_, i64>(0)?, state.get::<_, String>(1)?, state.get::<_, String>(2)?, state.get::<_, bool>(3)?))
    })?;
    let mut found = Vec::new();
    for (field_key, field, hash, is_reached) in stated.collect::<rusqlite::Result<Vec<_>>>()? {
        let kind = target.found.fields.iter().find(|(name, _)| *name == field).map(|(_, spec)| spec.kind);
        let Some((kind, declared)) = kind.and_then(|kind| Some((kind, encoding_hash(kind)?))) else {
            tx.execute("DELETE FROM field_spans WHERE field_key=?", [field_key])?;
            tx.execute("DELETE FROM field_span_state WHERE field_key=?", [field_key])?;
            continue;
        };
        // Python sets such an index back with its next save, and this engine goes on after that.
        if hash != declared {
            return Err(Refusal::Conflict);
        }
        if is_reached {
            found.push(Index { field_key, field, kind });
        }
    }
    Ok(found)
}

/// Bring each index of the collection up to the version of `row` that the transaction stored. The spans read the row's
/// transactions, so this comes after the transaction has its own row (`timeline_index.maintain`).
pub fn maintain(tx: &Connection, target: &Target, row: i64) -> Result<(), Refusal> {
    let indexes = indexes(tx, target, row)?;
    if indexes.is_empty() {
        return Ok(());
    }
    let before = timeline::Before { conn: tx, stored: &target.found.stored, row, values: &[], is_retracted: false };
    let versions = timeline::versions(&before)?;
    for Index { field_key, field, kind } in indexes {
        let mut fresh = entries(&timeline::live(&versions, &field)?, kind)?;
        fresh.sort();
        if fresh == held(tx, field_key, row)? {
            continue;
        }
        tx.execute("DELETE FROM field_spans WHERE field_key=? AND row_id=?", [field_key, row])?;
        for entry in fresh {
            tx.execute(
                "INSERT INTO field_spans(field_key,value_tag,value_key,start_at,start_seq,end_at,row_id,prior_tag,prior_key,\
                 prior_start_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                params![
                    field_key, entry.tag, entry.key, entry.start, entry.seq, entry.end, row, entry.prior_tag, entry.prior_key,
                    entry.prior_start,
                ],
            )?;
        }
    }
    Ok(())
}

/// Take a row that is no longer present out of each index of the collection. A write that brings it back gives it all the
/// spans that its history has (`timeline_index.maintain`).
pub fn forget(tx: &Connection, target: &Target, row: i64) -> Result<(), Refusal> {
    for index in indexes(tx, target, row)? {
        tx.execute("DELETE FROM field_spans WHERE field_key=? AND row_id=?", [index.field_key, row])?;
    }
    Ok(())
}

/// The entries that the index has of the row, in their own order.
fn held(tx: &Connection, field_key: i64, row: i64) -> Result<Vec<Entry>, Refusal> {
    let mut held = tx.prepare(
        "SELECT value_tag,value_key,start_at,start_seq,end_at,prior_tag,prior_key,prior_start_at FROM field_spans \
         WHERE row_id=? AND field_key=?",
    )?;
    let held = held.query_map([row, field_key], |entry| {
        Ok(Entry {
            tag: entry.get(0)?, key: entry.get(1)?, start: entry.get(2)?, seq: entry.get(3)?, end: entry.get(4)?,
            prior_tag: entry.get(5)?, prior_key: entry.get(6)?, prior_start: entry.get(7)?,
        })
    })?;
    let mut held = held.collect::<rusqlite::Result<Vec<_>>>()?;
    held.sort();
    Ok(held)
}
