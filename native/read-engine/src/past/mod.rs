//! `record_memory` and `plan_memory` with the action `history`: the earlier versions of one row that the store keeps,
//! newest first, for the vault owner. Python's path is `collection_store.preview.dispatch` -> `history.row_history`.
//! `collection::proof` proves the store's chain first, `row` names the row and renders the page, and `times` folds the row's
//! timeline. A wrong answer here is a false past, so whatever this port cannot prove goes back to Python.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use rusqlite::types::ValueRef;
use rusqlite::{Connection, OptionalExtension, Row};
use serde::Deserialize;
use unicode_normalization::UnicodeNormalization;

use crate::cells::{self, Fault, Memo};
use crate::json::J;
use crate::protocol::Reason;
use crate::rows::{Descriptor, Layout};
use crate::sha256;
use crate::store::Control;

mod row;
mod times;

pub use row::{admit, serve, Admitted};

/// A history that does not hold, or that is kept in a way that this build does not read.
const UNPROVED: Reason = Reason::CollectionShape;

/// One request's reads of the store.
struct Reads<'a> {
    conn: &'a Connection,
    control: &'a Control,
    memo: Memo,
    layouts: RefCell<HashMap<(String, i64), Rc<Retained>>>,
}

/// The layout that a retained version was written in (`typed_storage.version_layout`).
enum Retained {
    /// `typed-v1`: a tag, a value and a sort key for each field.
    Tagged { table: String, fields: Vec<String> },
    /// `typed-v2`: a cell for each field, as in the current rows.
    Native(Layout),
}

/// A descriptor of `typed-v1`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Tagged {
    version: i64,
    fields: Vec<String>,
}

/// One immutable version of a row.
struct Version {
    /// Its values, in the order that Python's `typed_storage.version_values` has them in.
    values: Vec<(String, J)>,
    body: String,
}

impl<'a> Reads<'a> {
    fn new(conn: &'a Connection, control: &'a Control) -> Self {
        Reads { conn, control, memo: Memo::default(), layouts: RefCell::default() }
    }

    /// The reason for a failed read. A value of another type than the schema says is a history that does not hold.
    fn failed(&self, error: rusqlite::Error) -> Reason {
        use rusqlite::Error::{FromSqlConversionFailure, IntegralValueOutOfRange, InvalidColumnType, Utf8Error};
        self.control.refusal(match error {
            FromSqlConversionFailure(..) | IntegralValueOutOfRange(..) | InvalidColumnType(..) | Utf8Error(..) => UNPROVED,
            _ => Reason::StoreError,
        })
    }

    fn fault(&self, fault: Fault) -> Reason {
        match fault {
            Fault::Cell(_) => self.control.refusal(UNPROVED),
            Fault::Sql(error) => self.failed(error),
        }
    }

    /// The time is over, the peer has gone or the store closes.
    fn check(&self) -> Result<(), Reason> {
        self.control.stop_reason().map_or(Ok(()), Err)
    }

    /// The first row of a statement, or none.
    fn one<T>(
        &self, sql: &str, bound: impl rusqlite::Params, read: impl FnOnce(&Row<'_>) -> rusqlite::Result<T>,
    ) -> Result<Option<T>, Reason> {
        let read = || self.conn.prepare_cached(sql)?.query_row(bound, read).optional();
        read().map_err(|error| self.failed(error))
    }

    /// Every row of a statement.
    fn all<T>(
        &self, sql: &str, bound: impl rusqlite::Params, read: impl FnMut(&Row<'_>) -> rusqlite::Result<T>,
    ) -> Result<Vec<T>, Reason> {
        let read = || self.conn.prepare_cached(sql)?.query_map(bound, read)?.collect::<rusqlite::Result<Vec<T>>>();
        read().map_err(|error| self.failed(error))
    }

    /// `typed_storage.version_values`: the values and the body of one version, by the layout of its own time.
    fn version(&self, collection: &str, (row_id, row_version): (i64, i64)) -> Result<Version, Reason> {
        let (encoding, generation) = self
            .one(
                "SELECT encoding,payload_generation FROM version_identity WHERE row_id=? AND row_version=?",
                [row_id, row_version],
                |row| Ok((row.get::<_, String>(0)?, row.get::<_, Option<i64>>(1)?)),
            )?
            .ok_or(UNPROVED)?;
        let layout = match (encoding.as_str(), generation) {
            ("json-v1", None) => None,
            ("typed-v1" | "typed-v2", Some(generation)) => Some(self.layout(collection, generation, &encoding)?),
            _ => return Err(UNPROVED),
        };
        let sql = match layout.as_deref() {
            None => "SELECT body,values_json FROM item_versions WHERE row_id=? AND row_version=?".to_owned(),
            Some(Retained::Tagged { table, fields }) => {
                let columns: String = (0..fields.len()).map(|at| format!("t{at},v{at},")).collect();
                format!("SELECT body,{columns}r FROM {table} WHERE row_id=? AND row_version=?")
            }
            Some(Retained::Native(layout)) => format!(
                "SELECT q.body,{} FROM {} q WHERE q.row_id=? AND q.row_version=?", layout.row_columns(), layout.table),
        };
        let mut statement = self.conn.prepare_cached(&sql).map_err(|error| self.failed(error))?;
        let mut rows = statement.query([row_id, row_version]).map_err(|error| self.failed(error))?;
        let row = rows.next().map_err(|error| self.failed(error))?.ok_or(UNPROVED)?;
        let values = match layout.as_deref() {
            None => object(row, 1),
            Some(Retained::Tagged { fields, .. }) => tagged(row, 1, fields),
            // The measured extent of the row is its own bound.
            Some(Retained::Native(layout)) => layout.row(self.conn, &self.memo, row, 1, i32::MAX as usize),
        };
        Ok(Version {
            values: values.map_err(|fault| self.fault(fault))?,
            body: row.get(0).map_err(|error| self.failed(error))?,
        })
    }

    fn layout(&self, collection: &str, generation: i64, encoding: &str) -> Result<Rc<Retained>, Reason> {
        let key = (collection.to_owned(), generation);
        if let Some(known) = self.layouts.borrow().get(&key) {
            return Ok(known.clone());
        }
        let text = self
            .one(
                "SELECT layout_json,layout_hash FROM typed_encoding_mappings WHERE collection_id=? AND generation=? \
                 AND state IN ('ready','retired')",
                (collection, generation),
                |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)),
            )?
            .filter(|(text, hash)| sha256::hex_digest(text.as_bytes()) == *hash && J::from_canonical(text).is_some())
            .map(|(text, _)| text)
            .ok_or(UNPROVED)?;
        let table = format!("tv_{}_{generation}", collection.replace('-', ""));
        let found = match encoding {
            "typed-v1" => tagged_layout(&text, table),
            _ => native_layout(&text, table, collection, generation),
        };
        let found = Rc::new(found.ok_or(UNPROVED)?);
        self.layouts.borrow_mut().insert(key, found.clone());
        Ok(found)
    }
}

fn tagged_layout(text: &str, table: String) -> Option<Retained> {
    tagged_fields(text).map(|fields| Retained::Tagged { table, fields })
}

/// The fields that a descriptor of `typed-v1` names, in their order.
pub(crate) fn tagged_fields(text: &str) -> Option<Vec<String>> {
    let Tagged { version, fields } = serde_json::from_str(text).ok()?;
    (version == 1).then_some(fields)
}

fn native_layout(text: &str, table: String, collection: &str, generation: i64) -> Option<Retained> {
    let found: Descriptor = serde_json::from_str(text).ok()?;
    let known = found.version == 2
        && matches!(found.identity.as_str(), "uuid16" | "utf8" | "ordered")
        && found.escape == "json-escape-v1"
        && found.metadata == "append-only-v1"
        && found.extent == "canonical-values-bytes-v1"
        && found.fields.len() == found.codecs.len()
        // The reader finds a field by its place in the order of the names.
        && found.fields.windows(2).all(|pair| pair[0] < pair[1]);
    known.then(|| {
        Retained::Native(Layout {
            collection_id: collection.to_owned(),
            generation,
            table,
            fields: found.fields,
            codecs: found.codecs,
        })
    })
}

const NO_OBJECT: Fault = Fault::Cell("the values of a version are no canonical object");

fn object(row: &Row, at: usize) -> Result<Vec<(String, J)>, Fault> {
    match row.get_ref(at)? {
        ValueRef::Text(text) => match cells::canonical_json(text, usize::MAX)? {
            J::Obj(values) => Ok(values),
            _ => Err(NO_OBJECT),
        },
        _ => Err(NO_OBJECT),
    }
}

/// `typed_storage.decode_row` for `typed-v1`, whose values come sorted by their names.
pub(crate) fn tagged(row: &Row, first: usize, fields: &[String]) -> Result<Vec<(String, J)>, Fault> {
    let mut values = Vec::new();
    for (at, name) in fields.iter().enumerate() {
        if let Some(value) = tagged_value(row.get(first + 2 * at)?, row.get_ref(first + 2 * at + 1)?)? {
            values.push((name.clone(), value));
        }
    }
    let rest = first + 2 * fields.len();
    if row.get_ref(rest)? != ValueRef::Null {
        let residual = object(row, rest)?;
        if residual.is_empty() || residual.iter().any(|(name, _)| values.iter().any(|(known, _)| known == name)) {
            return Err(Fault::Cell("a typed residual names a declared field"));
        }
        values.extend(residual);
    }
    values.sort_by(|left, right| left.0.cmp(&right.0));
    Ok(values)
}

/// `typed_storage.decode_value`: none for a field that the row lacks. The tags are the fixed wire of `typed-v1`.
fn tagged_value(tag: i64, value: ValueRef<'_>) -> Result<Option<J>, Fault> {
    let text = |text| std::str::from_utf8(text).map_err(|_| Fault::Cell("text is not UTF-8"));
    Ok(Some(match (tag, value) {
        (0, ValueRef::Null) => return Ok(None),
        (1, ValueRef::Null) => J::Null,
        (2, ValueRef::Integer(value @ (0 | 1))) => J::Bool(value == 1),
        (3, ValueRef::Integer(value)) => J::Int(value),
        (4, ValueRef::Text(digits)) => match J::from_canonical(text(digits)?) {
            Some(value @ J::Big(_)) => value,
            _ => return Err(Fault::Cell("a large number is not in its own form")),
        },
        (5, ValueRef::Blob(bytes)) => match bytes.try_into().map(f64::from_be_bytes) {
            Ok(value) if value.is_finite() => J::Float(value),
            _ => return Err(Fault::Cell("a float is not one")),
        },
        (6, ValueRef::Text(value)) => J::str(text(value)?),
        (7, ValueRef::Text(value)) => cells::canonical_json(value, usize::MAX)?,
        _ => return Err(Fault::Cell("a typed value does not match its tag")),
    }))
}

/// `tokens.payload_hash`: the identity of one version's content.
fn payload_hash(schema_version: i64, key: &str, version: &Version) -> String {
    let mut values: Vec<&(String, J)> = version.values.iter().collect();
    values.sort_by(|left, right| left.0.cmp(&right.0));
    let values = values.into_iter().map(|(name, value)| J::Arr(vec![J::str(name.as_str()), composed(value)])).collect();
    let whole = J::Arr(vec![
        J::Int(schema_version), J::str(key), J::Arr(values), J::Str(version.body.nfc().collect()),
    ]);
    sha256::hex_digest(whole.canonical().as_bytes())
}

/// `tokens._normalize_json`: every text in NFC, but no name of a member.
fn composed(value: &J) -> J {
    match value {
        J::Str(text) => J::Str(text.nfc().collect()),
        J::Arr(items) => J::Arr(items.iter().map(composed).collect()),
        J::Obj(entries) => J::Obj(entries.iter().map(|(name, value)| (name.clone(), composed(value))).collect()),
        value => value.clone(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a value of the older layout that comes back as another type, or one that Python refuses.
    #[test]
    fn a_tagged_value_is_the_one_that_its_tag_names() {
        let half = 0.5_f64.to_be_bytes();
        for (tag, value, expected) in [
            (0, ValueRef::Null, None),
            (1, ValueRef::Null, Some(J::Null)),
            (2, ValueRef::Integer(1), Some(J::Bool(true))),
            (3, ValueRef::Integer(1), Some(J::Int(1))),
            (4, ValueRef::Text(b"9223372036854775808"), Some(J::Big("9223372036854775808".into()))),
            (5, ValueRef::Blob(&half), Some(J::Float(0.5))),
            (6, ValueRef::Text(b"1"), Some(J::str("1"))),
            (7, ValueRef::Text(b"[1,1.0]"), Some(J::Arr(vec![J::Int(1), J::Float(1.0)]))),
        ] {
            assert_eq!(tagged_value(tag, value).ok(), Some(expected), "{tag}");
        }
        for (tag, value) in [
            (0, ValueRef::Integer(0)), (2, ValueRef::Integer(2)), (3, ValueRef::Text(b"1")), (4, ValueRef::Text(b"12")),
            (4, ValueRef::Text(b"1.5")), (5, ValueRef::Real(0.5)), (5, ValueRef::Blob(b"half")), (6, ValueRef::Null),
            (7, ValueRef::Text(b"{\"b\":1,\"a\":2}")), (8, ValueRef::Null),
        ] {
            assert!(tagged_value(tag, value).is_err(), "{tag} {value:?}");
        }
    }

    /// The digest that Python's `tokens.payload_hash` gives for the same version.
    #[test]
    fn a_payload_hash_reads_the_values_by_name_and_composes_their_texts() {
        let version = Version {
            values: vec![
                ("wood".into(), J::str("che\u{302}ne")),
                ("size".into(), J::Obj(vec![("w".into(), J::Float(1.0)), ("h".into(), J::Int(1))])),
            ],
            body: "Oak\u{301}".into(),
        };
        assert_eq!(payload_hash(1, "saw", &version), "13c7bd355cd60b2f9335febe743271a4ad34741d53edefdae1e688688c489554");
    }
}
