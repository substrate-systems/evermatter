//! The totals that a collection declares over its rows, moved on with each row (`collection_store.rollups`).

use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;

use super::accumulator::{present, Accumulator, Basis, Bucket};
use super::{row, Target};
use crate::cells::Memo;
use crate::derive::pyjson::{dumps, COMPACT};
use crate::json::J;
use crate::note::back;
use crate::protocol::Reason::{CollectionShape, StoreError};
use crate::records::Kind;
use crate::rows::Stored;
use crate::save::Refusal;

/// The version of a definition that this engine reads (`rollups.decode`).
const VERSION: i64 = 1;

/// What is kept of a field. The least, the greatest and the latest value need the rows of the bucket beside its state.
#[derive(Clone, Copy, PartialEq, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Reduction {
    Count,
    Sum,
    Avg,
    Min,
    Max,
    Latest,
}

/// `rollup_definitions.definition_json`, but for the values, whose order the text alone says.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Definition {
    version: i64,
    bucket: Bucket,
    basis: Basis,
    group_by: Vec<String>,
    #[serde(rename = "values")]
    _values: serde::de::IgnoredAny,
    kinds: Vec<Kind>,
}

/// A field whose values are reduced.
struct Reduced {
    name: String,
    kind: Kind,
    has_extremes: bool,
}

/// One declared total (`rollups.Rollup`).
struct Rollup {
    id: i64,
    bucket: Bucket,
    basis: Basis,
    groups: Vec<String>,
    values: Vec<Reduced>,
}

/// Where a row counts, and what it brings there (`rollups._place`).
struct Place {
    bucket: String,
    groups: String,
    order: i64,
    values: Vec<J>,
}

/// The state of one bucket.
struct State {
    rows: i64,
    fields: Vec<Accumulator>,
}

/// A row of the collection, as a write leaves it and as it found it: one that is new or comes back was nowhere before,
/// and one that is taken back is nowhere after.
#[derive(Clone, Copy)]
pub struct Moved<'a> {
    pub row: i64,
    pub key: &'a str,
    pub values: Option<&'a [(String, J)]>,
    pub previous: Option<&'a [(String, J)]>,
}

impl Rollup {
    fn decode(id: i64, text: &str) -> Option<Rollup> {
        let definition: Definition = serde_json::from_str(text).ok()?;
        let document = J::parse(text, false)?;
        let Some(J::Obj(values)) = document.get("values") else { return None };
        if definition.version != VERSION || values.len() != definition.kinds.len() {
            return None;
        }
        // Python pairs the stored kinds with the fields as the text has them, which is by name.
        let values = values.iter().zip(&definition.kinds).map(|((name, reductions), kind)| {
            let reductions: Vec<Reduction> = serde_json::from_str(&reductions.canonical()).ok()?;
            let is_extreme = |reduction: &Reduction| matches!(reduction, Reduction::Min | Reduction::Max | Reduction::Latest);
            Some(Reduced { name: name.clone(), kind: *kind, has_extremes: reductions.iter().any(is_extreme) })
        });
        Some(Rollup {
            id, bucket: definition.bucket, basis: definition.basis, groups: definition.group_by,
            values: values.collect::<Option<_>>()?,
        })
    }

    /// Whether the rows of each bucket are kept beside its state.
    fn has_members(&self) -> bool {
        self.values.iter().any(|field| field.has_extremes)
    }

    /// The place of a row, or none for a row without a usable time.
    fn place(&self, values: &[(String, J)]) -> Result<Option<Place>, Refusal> {
        let Some((bucket, order)) = self.basis.locate(values, self.bucket)? else { return Ok(None) };
        let held = |field: &Reduced| present(values, &field.name).cloned().unwrap_or(J::Null);
        Ok(Some(Place { bucket, groups: self.group_text(values), order, values: self.values.iter().map(held).collect() }))
    }

    /// `rollups.group_text`: a missing field, a null and each spelling of a value are groups of their own.
    fn group_text(&self, values: &[(String, J)]) -> String {
        let group = |name: &String| match values.iter().find(|(field, _)| field == name) {
            None => vec![J::str("m")],
            Some((_, J::Null)) => vec![J::str("n")],
            Some((_, value)) => vec![J::str("v"), value.clone()],
        };
        dumps(&J::Arr(self.groups.iter().map(|name| J::Arr(group(name))).collect()), COMPACT)
    }

    fn state(&self, tx: &Connection, place: &Place) -> Result<State, Refusal> {
        let held = "SELECT state_json FROM rollup_buckets WHERE rollup_id=? AND bucket=? AND groups=?";
        let held = tx.query_row(held, params![self.id, place.bucket, place.groups], |row| row.get::<_, String>(0)).optional()?;
        let Some(held) = held else { return Ok(State { rows: 0, fields: self.nothing() }) };
        let read = || {
            let state = J::parse(&held, false)?;
            let (Some(J::Int(rows)), Some(J::Arr(fields))) = (state.get("rows"), state.get("fields")) else { return None };
            let fields = fields.iter().map(Accumulator::read).collect::<Option<Vec<_>>>()?;
            (fields.len() == self.values.len()).then_some(State { rows: *rows, fields })
        };
        read().ok_or_else(|| back(CollectionShape))
    }

    fn nothing(&self) -> Vec<Accumulator> {
        vec![Accumulator::default(); self.values.len()]
    }

    /// Write the state of a bucket. One without a row is no row of the table either.
    fn save(&self, tx: &Connection, place: &Place, state: &State) -> Result<(), Refusal> {
        if state.rows == 0 {
            let gone = "DELETE FROM rollup_buckets WHERE rollup_id=? AND bucket=? AND groups=?";
            tx.execute(gone, params![self.id, place.bucket, place.groups])?;
            return Ok(());
        }
        let fields = state.fields.iter().map(Accumulator::state).collect::<Option<Vec<_>>>();
        let fields = fields.ok_or_else(|| back(CollectionShape))?;
        let text = dumps(&J::obj([("rows", J::Int(state.rows)), ("fields", J::Arr(fields))]), COMPACT);
        tx.execute(
            "INSERT INTO rollup_buckets VALUES(?,?,?,?) ON CONFLICT(rollup_id,bucket,groups) \
             DO UPDATE SET state_json=excluded.state_json",
            params![self.id, place.bucket, place.groups, text],
        )?;
        Ok(())
    }

    /// Take a row out of its bucket (`rollups.Upkeep._remove`).
    fn remove(&self, tx: &Connection, target: &Target, moved: Moved, place: &Place, state: &mut State) -> Result<(), Refusal> {
        let mut is_stale = false;
        for ((field, held), value) in self.values.iter().zip(&mut state.fields).zip(&place.values) {
            is_stale |= held.remove(value, field.kind, moved.key, place.order);
        }
        if self.has_members() {
            let gone = "DELETE FROM rollup_members WHERE rollup_id=? AND bucket=? AND groups=? AND row_id=?";
            tx.execute(gone, params![self.id, place.bucket, place.groups, moved.row])?;
        }
        if is_stale && state.rows > 1 {
            self.hold_again(tx, target, place, state)?;
        }
        state.rows -= 1;
        if state.rows == 0 {
            state.fields = self.nothing();
        }
        Ok(())
    }

    /// Find the least, the greatest and the latest value among the rows that a bucket still has.
    fn hold_again(&self, tx: &Connection, target: &Target, place: &Place, state: &mut State) -> Result<(), Refusal> {
        let Stored::Native(layout) = &target.found.stored else { return Err(back(CollectionShape)) };
        state.fields.iter_mut().for_each(Accumulator::clear_extremes);
        let mut members = tx.prepare(
            "SELECT m.row_id,i.item_key,i.row_version FROM rollup_members m JOIN items i ON i.row_id=m.row_id \
             WHERE m.rollup_id=? AND m.bucket=? AND m.groups=?",
        )?;
        let mut members = members.query(params![self.id, place.bucket, place.groups])?;
        let memo = Memo::default();
        while let Some(member) = members.next()? {
            let (id, key, version): (i64, String, i64) = (member.get(0)?, member.get(1)?, member.get(2)?);
            let read = row::read(tx, &target.found.stored, layout, &memo, id, version)?;
            let (values, _) = read.ok_or_else(|| back(CollectionShape))?;
            let current = self.place(&values)?.filter(|current| (&current.bucket, &current.groups) == (&place.bucket, &place.groups));
            let current = current.ok_or_else(|| back(StoreError))?;
            for ((field, held), value) in self.values.iter().zip(&mut state.fields).zip(&current.values) {
                if *value != J::Null && field.has_extremes {
                    held.extreme(value, field.kind, &key, current.order)?;
                }
            }
        }
        Ok(())
    }

    /// Put a row into its bucket (`rollups.Upkeep._add`).
    fn add(&self, tx: &Connection, moved: Moved, place: &Place, state: &mut State) -> Result<(), Refusal> {
        for ((field, held), value) in self.values.iter().zip(&mut state.fields).zip(&place.values) {
            held.add(value, field.kind, moved.key, place.order, field.has_extremes)?;
        }
        state.rows += 1;
        if self.has_members() {
            let member = "INSERT INTO rollup_members VALUES(?,?,?,?)";
            tx.execute(member, params![self.id, place.bucket, place.groups, moved.row])?;
        }
        Ok(())
    }

    /// Move what a row brings from its old bucket to its new one (`rollups.Upkeep.move`).
    fn carry(&self, tx: &Connection, target: &Target, moved: Moved) -> Result<(), Refusal> {
        let old = moved.previous.map(|values| self.place(values)).transpose()?;
        let new = moved.values.map(|values| self.place(values)).transpose()?;
        if old.as_ref().zip(new.as_ref()).is_some_and(|(old, new)| is_same(old.as_ref(), new.as_ref())) {
            return Ok(());
        }
        let flagged = i64::from(matches!(new, Some(None))) - i64::from(matches!(old, Some(None)));
        if let Some(place) = old.flatten() {
            let mut state = self.state(tx, &place)?;
            self.remove(tx, target, moved, &place, &mut state)?;
            self.save(tx, &place, &state)?;
        }
        if let Some(place) = new.flatten() {
            let mut state = self.state(tx, &place)?;
            self.add(tx, moved, &place, &mut state)?;
            self.save(tx, &place, &state)?;
        }
        if flagged != 0 {
            tx.execute("UPDATE rollup_definitions SET flagged=flagged+? WHERE rollup_id=?", [flagged, self.id])?;
        }
        Ok(())
    }
}

/// `rollups._same`: whether a row brings the same as before. It tells 1 from 1.0 and 0.0 from -0.0.
fn is_same(old: Option<&Place>, new: Option<&Place>) -> bool {
    match (old, new) {
        (Some(old), Some(new)) => {
            let written = |place: &Place| J::Arr(place.values.clone()).canonical();
            (&old.bucket, &old.groups, old.order) == (&new.bucket, &new.groups, new.order) && written(old) == written(new)
        }
        (old, new) => old.is_none() && new.is_none(),
    }
}

/// The totals of the collection that take `row`. One that is still being built takes only a row that its build has passed.
fn declared(tx: &Connection, target: &Target, row: i64) -> Result<Vec<Rollup>, Refusal> {
    let mut stored = tx.prepare(
        "SELECT rollup_id,definition_json,state='building' AND last_row_id<?2 FROM rollup_definitions WHERE collection_id=?1",
    )?;
    let stored = stored.query_map(params![target.found.id, row], |row| {
        Ok((row.get::<_, i64>(0)?, row.get::<_, String>(1)?, row.get::<_, bool>(2)?))
    })?;
    let mut found = Vec::new();
    for (id, definition, is_ahead) in stored.collect::<rusqlite::Result<Vec<_>>>()? {
        let rollup = Rollup::decode(id, &definition).ok_or_else(|| back(CollectionShape))?;
        if !is_ahead {
            found.push(rollup);
        }
    }
    Ok(found)
}

/// Carry a row over into every total of its collection (`rollups.maintain`).
pub fn maintain(tx: &Connection, target: &Target, moved: Moved) -> Result<(), Refusal> {
    declared(tx, target, moved.row)?.iter().try_for_each(|rollup| rollup.carry(tx, target, moved))
}

/// Take a row that is no longer present out of every total of its collection (`rollups.forget`).
pub fn forget(tx: &Connection, target: &Target, left: &row::Present) -> Result<(), Refusal> {
    let declared = declared(tx, target, left.row)?;
    if declared.is_empty() {
        return Ok(());
    }
    let Stored::Native(layout) = &target.found.stored else { return Err(back(CollectionShape)) };
    let read = row::read(tx, &target.found.stored, layout, &Memo::default(), left.row, left.version)?;
    let (values, _) = read.ok_or_else(|| back(CollectionShape))?;
    let moved = Moved { row: left.row, key: &left.key, values: None, previous: Some(&values) };
    declared.iter().try_for_each(|rollup| rollup.carry(tx, target, moved))
}
