//! The rows that one version of a record is made of (`writer._write_item`, `typed_storage.write_version`).

use rusqlite::types::Value as Cell;
use rusqlite::{params, params_from_iter, Connection, OptionalExtension};

use super::values::cells;
use super::{keys, Profile, Target};
use crate::cells::Memo;
use crate::json::J;
use crate::note::{back, require};
use crate::operand;
use crate::protocol::Reason::{CollectionShape, StoreError};
use crate::rows::{Layout, Stored};
use crate::save::Refusal;

/// The most bytes that a row is read back with. `values::accepted` holds a row far below it.
const MAX_ROW_BYTES: usize = 1024 * 1024;

/// A version of a row, ready to be stored.
pub struct Version<'a> {
    pub target: &'a Target,
    pub key: &'a str,
    /// The text of the natural key, for a collection that has one and a row that fills it.
    pub natural_key: Option<&'a str>,
    pub values: &'a [(String, J)],
    pub body: &'a str,
    pub payload: &'a str,
    pub before: Option<&'a Before>,
    /// Whether the version is what a refused row became.
    pub is_resumed: bool,
}

/// The present version of a row that an edit goes on from.
pub struct Before {
    pub row: i64,
    pub key: String,
    pub version: i64,
    pub payload: String,
    pub values: Vec<(String, J)>,
    pub body: String,
    governance: String,
    /// Whether every source that the version cites is known. The save that wrote it counted them.
    is_complete: bool,
}

impl Before {
    /// The present version of the row `key`. A version that cites a source is Python's to go on from.
    pub fn read(conn: &Connection, target: &Target, key: &str) -> Result<Before, Refusal> {
        let Stored::Native(layout) = &target.found.stored else { return Err(back(CollectionShape)) };
        let found = conn.query_row(
            "SELECT i.row_id,i.row_version,i.payload_hash,i.governance_json,COALESCE(e.dependency_current_complete,0),\
             EXISTS(SELECT 1 FROM version_source_bindings b WHERE b.row_id=i.row_id AND b.row_version=i.row_version) \
             FROM item_rows i LEFT JOIN audit_effects e \
             ON e.txn_id=i.updated_txn AND e.row_id=i.row_id AND e.version_after=i.row_version \
             WHERE i.collection_id=? AND i.item_key=? AND i.retracted_txn IS NULL",
            [&target.found.id, key],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?)),
        );
        let (row, version, payload, governance, is_complete, cites): (i64, i64, String, String, bool, bool) = found?;
        let (values, body) =
            read(conn, &target.found.stored, layout, &Memo::default(), row, version)?.ok_or_else(|| back(CollectionShape))?;
        require(!cites && super::is_plain(&body), CollectionShape)?;
        Ok(Before { row, key: key.to_owned(), version, payload, values, body, governance, is_complete })
    }
}

impl Version<'_> {
    pub fn number(&self) -> i64 {
        self.before.map_or(1, |before| before.version + 1)
    }

    /// Whether what cites this version, and what cited the one before it, is known in full.
    pub fn complete(&self) -> (bool, bool) {
        (true, self.before.is_none_or(|before| before.is_complete))
    }

    /// Store the version in transaction `txn`, and what the audit says of it. Gives the id of its row.
    pub fn store(&self, tx: &Connection, txn: i64) -> Result<i64, Refusal> {
        let Stored::Native(layout) = &self.target.found.stored else { return Err(back(CollectionShape)) };
        let (id, governance) = (&self.target.found.id, &self.target.governance);
        let row = match self.before {
            None => {
                tx.execute(
                    "INSERT INTO item_rows(collection_id,item_key,natural_key,row_version,schema_version,body,\
                     payload_hash,created_txn,updated_txn,governance_json,encoding) \
                     VALUES(?,?,?,1,?,?,?,?,?,?,'typed-v2')",
                    params![
                        id, self.key, self.natural_key, self.target.schema_version, self.body, self.payload, txn, txn,
                        governance,
                    ],
                )?;
                tx.last_insert_rowid()
            }
            Some(before) => {
                if before.governance != *governance {
                    // The rules of the history that a caller may see are taken from the row (`_history_reselection`).
                    let stale = "UPDATE projection_state SET state='pending' WHERE collection_id=? AND kind='history' \
                                 AND state!='pending'";
                    tx.execute(stale, [id])?;
                }
                let moved = tx.execute(
                    "UPDATE item_rows SET natural_key=?,row_version=?,values_json=NULL,body=?,payload_hash=?,\
                     updated_txn=?,governance_json=? WHERE row_id=? AND row_version=?",
                    params![
                        self.natural_key, self.number(), self.body, self.payload, txn, governance, before.row,
                        before.version,
                    ],
                )?;
                require(moved == 1, StoreError)?;
                before.row
            }
        };
        self.payload(tx, layout, row, txn)?;
        count(tx, id, self.values, self.before.map(|before| before.values.as_slice()))?;
        let (current, prior) = self.complete();
        let (effect, label) = if self.before.is_some() { ("update", Some("correction")) } else { ("insert", None) };
        // The audit says the same of every change of a plan.
        let label = if self.target.profile == Profile::Planning { Some("replan") } else { label };
        let effect = if self.is_resumed { "resume" } else { effect };
        tx.execute(
            "INSERT INTO audit_effects(txn_id,ordinal,row_id,item_key,effect,effect_label,version_before,version_after,\
             hash_before,hash_after,dependency_current_complete,dependency_prior_complete) \
             VALUES(?,0,?,?,?,?,?,?,?,?,?,?)",
            params![
                txn, row, self.key, effect, label, self.before.map(|before| before.version), self.number(),
                self.before.map(|before| &before.payload), self.payload, current, prior,
            ],
        )?;
        Ok(row)
    }

    /// The cells of the version, in the table of the current rows and in the one that keeps every version.
    fn payload(&self, tx: &Connection, layout: &Layout, row: i64, txn: i64) -> Result<(), Refusal> {
        let cells = cells(tx, layout, self.values)?;
        let masks = (0..layout.masks()).map(|at| format!("m{at}"));
        let columns = std::iter::once("values_bytes".to_owned()).chain(masks);
        let columns = columns.chain((0..layout.fields().len()).map(|at| format!("v{at}"))).chain(["r".to_owned()]);
        let columns = columns.collect::<Vec<_>>();
        let write = |statement: String, first: Vec<Cell>, last: Vec<Cell>| {
            let values = params_from_iter(first.into_iter().chain(cells.iter().cloned()).chain(last));
            tx.execute(&statement, values)
        };
        let insert = |table: &str, own: &str| {
            let marks = vec!["?"; own.split(',').count() + columns.len()].join(",");
            format!("INSERT INTO {table}({own},{}) VALUES({marks})", columns.join(","))
        };
        let version = Cell::Integer(self.number());
        // The indexes over the current rows are written through functions that read the formats that `cells` stored.
        operand::register_for(tx, layout.table())?;
        match self.before {
            None => {
                let key = keys::uuid_bytes(self.key).ok_or_else(|| back(CollectionShape))?;
                let statement = insert(layout.table(), "row_id,item_key,row_version");
                write(statement, vec![row.into(), key.into(), version.clone()], Vec::new())?;
            }
            Some(_) => {
                let set = columns.iter().map(|column| format!("{column}=?")).collect::<Vec<_>>().join(",");
                let statement = format!("UPDATE {} SET row_version=?,{set} WHERE row_id=?", layout.table());
                require(write(statement, vec![version.clone()], vec![row.into()])? == 1, StoreError)?;
            }
        }
        let statement = insert(&layout.versions(), "row_id,row_version,body");
        write(statement, vec![row.into(), version, self.body.to_owned().into()], Vec::new())?;
        tx.execute(
            "INSERT INTO version_identity(row_id,row_version,encoding,payload_hash,txn_id,schema_version,\
             payload_generation) VALUES(?,?,'typed-v2',?,?,?,?)",
            params![row, self.number(), self.payload, txn, self.target.schema_version, layout.generation()],
        )?;
        Ok(())
    }
}

/// The values and the body of a stored version.
type Contents = (Vec<(String, J)>, String);

/// The contents of one stored version, or none where the layout does not hold it.
pub fn read(
    conn: &Connection, stored: &Stored, layout: &Layout, memo: &Memo, row: i64, version: i64,
) -> Result<Option<Contents>, Refusal> {
    let (columns, versions) = (stored.row_columns(), layout.versions());
    let mut kept = conn.prepare(&format!("SELECT q.body,{columns} FROM {versions} q WHERE q.row_id=? AND q.row_version=?"))?;
    let found = kept
        .query_row([row, version], |row| {
            let body: String = row.get(0)?;
            Ok(match stored.row(conn, memo, row, 1, MAX_ROW_BYTES) {
                Ok(J::Obj(values)) => Some((values, body)),
                _ => None,
            })
        })
        .optional()?;
    Ok(found.flatten())
}

/// Count each field that a write changes, and a new row, so that a cursor over the rows before it ends
/// (`query_freshness.maintain`).
fn count(tx: &Connection, id: &str, values: &[(String, J)], before: Option<&[(String, J)]>) -> Result<(), Refusal> {
    let held = "SELECT fields_json FROM query_cursor_state WHERE collection_id=?";
    let held: Option<String> = tx.query_row(held, [id], |row| row.get(0)).optional()?;
    let Some(held) = held else { return Ok(()) };
    let Some(J::Obj(mut fields)) = J::from_canonical(&held) else { return Err(back(StoreError)) };
    for (_, field) in &mut fields {
        let J::Arr(field) = field else { return Err(back(StoreError)) };
        let [J::Arr(path), J::Int(revision)] = field.as_mut_slice() else { return Err(back(StoreError)) };
        if before.is_none_or(|before| at(before, path) != at(values, path)) {
            *revision += 1;
        }
    }
    let counted = J::Obj(fields).canonical();
    if before.is_none() || counted != held {
        tx.execute(
            "UPDATE query_cursor_state SET membership_revision=membership_revision+?,fields_json=? WHERE collection_id=?",
            params![before.is_none(), counted, id],
        )?;
    }
    Ok(())
}

/// The canonical text of the value at a path of names and places, none where the values have nothing there.
fn at(values: &[(String, J)], path: &[J]) -> Option<String> {
    let (first, rest) = path.split_first()?;
    let J::Str(first) = first else { return None };
    let value = values.iter().find(|(name, _)| name == first).map(|(_, value)| value);
    let found = rest.iter().try_fold(value?, |value, part| match (value, part) {
        (J::Obj(_), J::Str(name)) => value.get(name),
        (J::Arr(items), J::Int(at)) => items.get(usize::try_from(*at).ok()?),
        _ => None,
    });
    found.map(J::canonical)
}
