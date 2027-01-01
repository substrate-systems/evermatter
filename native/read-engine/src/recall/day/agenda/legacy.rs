//! Agenda fields in the older typed layout (`typed_storage.Layout`).

use std::collections::BTreeSet;

use rusqlite::types::ValueRef;
use rusqlite::{OptionalExtension, Row};
use serde::Deserialize;

use crate::cells::{canonical_json, Fault};
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{canonical_uuid, Reader};
use crate::sha256;

use super::DECODED;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Descriptor {
    version: i64,
    fields: Vec<String>,
}

pub(super) struct Legacy {
    pub(super) source: String,
    pub(super) columns: String,
    slots: Vec<Option<usize>>,
    residual: usize,
}

impl Legacy {
    pub(super) fn open(reader: &Reader, id: &str, fields: &[&str]) -> Result<Self, Reason> {
        let mapping = reader.conn.query_row(
            "SELECT generation,layout_json,layout_hash FROM typed_encoding_mappings \
             WHERE collection_id=? AND state='ready'",
            [id],
            |row| Ok((row.get::<_, i64>(0)?, row.get::<_, String>(1)?, row.get::<_, String>(2)?)),
        ).optional().map_err(reader.fail(Reason::StoreError))?;
        let (generation, descriptor, hash) = mapping.ok_or(Reason::CollectionShape)?;
        if !canonical_uuid(id) || generation < 1 || sha256::hex_digest(descriptor.as_bytes()) != hash {
            return Err(Reason::CollectionShape);
        }
        let Descriptor { version: 1, fields: stored } =
            serde_json::from_str(&descriptor).map_err(|_| Reason::CollectionShape)?
        else {
            return Err(Reason::CollectionShape);
        };
        let canonical = J::from_canonical(&descriptor).is_some();
        if !canonical || stored.iter().collect::<BTreeSet<_>>().len() != stored.len() {
            return Err(Reason::CollectionShape);
        }
        let mut columns = Vec::new();
        let slots: Vec<_> = fields.iter().map(|name| {
            let ordinal = stored.iter().position(|field| field == name)?;
            let slot = columns.len();
            columns.extend([format!("q.t{ordinal}"), format!("q.v{ordinal}")]);
            Some(slot)
        }).collect();
        let residual = columns.len();
        // Fields declared after cutover live in the residual, and Python's fallback charges the selected object.
        let fallback = slots.iter().any(Option::is_none);
        columns.push(if fallback { "q.r" } else { "NULL" }.to_owned());
        let source = format!("items i LEFT JOIN tc_{}_{generation} q ON q.row_id=i.row_id", id.replace('-', ""));
        Ok(Self { source, columns: columns.join(","), slots, residual })
    }

    pub(super) fn values(&self, row: &Row, first: usize, fields: &[&str]) -> Result<Vec<J>, Fault> {
        let residual = match row.get_ref(first + self.residual)? {
            ValueRef::Null => J::Null,
            ValueRef::Text(payload) => match canonical_json(payload, DECODED)? {
                object @ J::Obj(_) => object,
                _ => return Err(Fault::Cell("typed residual is not an object")),
            },
            _ => return Err(Fault::Cell("typed residual is not text")),
        };
        let fallback = self.slots.iter().any(Option::is_none);
        let mut selected = Vec::new();
        let mut values = Vec::with_capacity(fields.len());
        for (&name, slot) in fields.iter().zip(&self.slots) {
            let value = match slot {
                Some(at) => decode(row.get_ref(first + at)?, row.get_ref(first + at + 1)?)?,
                None => residual.get(name).cloned(),
            };
            if fallback {
                if let Some(value) = &value {
                    if !selected.iter().any(|(held, _)| held == name) {
                        selected.push((name.to_owned(), value.clone()));
                    }
                }
            }
            values.push(value.unwrap_or(J::Null));
        }
        if !selected.is_empty() && J::Obj(selected).canonical().len() > DECODED {
            return Err(Fault::Cell("selected typed values exceed the budget"));
        }
        Ok(values)
    }
}

/// `typed_storage.decode_value`: the tag determines the Python type independently of SQLite's storage class.
fn decode(tag: ValueRef<'_>, value: ValueRef<'_>) -> Result<Option<J>, Fault> {
    use ValueRef::{Blob, Integer, Null, Text};

    let invalid = || Fault::Cell("typed value does not match its tag");
    let value = match (tag, value) {
        (Integer(0), Null) => return Ok(None),
        (Integer(1), Null) => J::Null,
        (Integer(2), Integer(number @ 0..=1)) => J::Bool(number == 1),
        (Integer(3), Integer(number)) => J::Int(number),
        (Integer(4), Text(bytes)) if bytes.len() <= DECODED => {
            let digits = std::str::from_utf8(bytes).map_err(|_| invalid())?;
            match J::from_canonical(digits) {
                Some(number @ J::Big(_)) => number,
                _ => return Err(invalid()),
            }
        }
        (Integer(5), Blob(bytes)) => {
            let number = f64::from_be_bytes(bytes.try_into().map_err(|_| invalid())?);
            if !number.is_finite() {
                return Err(invalid());
            }
            J::Float(number)
        }
        (Integer(6), Text(bytes)) if bytes.len() <= DECODED => {
            J::str(std::str::from_utf8(bytes).map_err(|_| invalid())?)
        }
        (Integer(7), Text(bytes)) => canonical_json(bytes, DECODED)?,
        _ => return Err(invalid()),
    };
    Ok(Some(value))
}
