//! Schema metadata for a subject entry, whose own roles supply the display order.

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::Value;

use crate::protocol::Reason;
use crate::read::Reader;
use crate::records::header_value;
use crate::sha256;
use crate::yaml::Y;

use super::super::manifest::{Column, Subject};

/// Subject rows choose their fields by role. A child table or a flow schema can prevent the Records reader
/// from proving its display columns, while subject sums only need the published fields by name.
pub(super) fn read(reader: &Reader, id: &str, hash: &str, subject: &Subject) -> Result<Vec<Column>, Reason> {
    let (text, schema): (String, String) = reader
        .conn
        .prepare_cached(
            "SELECT manifest_text,schema_json FROM collection_manifests WHERE collection_id=? AND manifest_hash=?",
        )
        .and_then(|mut statement| statement.query_row([id, hash], |row| Ok((row.get(0)?, row.get(1)?))))
        .map_err(reader.fail(Reason::StoreError))?;
    let lifecycle = header_value(&text, "lifecycle", reader.control);
    reader.control.stop_reason().map_or(Ok(()), Err)?;
    if !matches!(lifecycle, Some(Some(Y::Str(ref state))) if state == "active")
        || sha256::hex_digest(text.as_bytes()) != hash
    {
        return Err(Reason::CollectionShape);
    }
    let schema: Schema = serde_json::from_str(&schema).map_err(|_| Reason::CollectionShape)?;
    let columns: Vec<_> = schema
        .fields
        .into_iter()
        .map(|(name, field)| Column {
            name,
            kind: field.kind,
            references: !field.references.is_null(),
            unit: field.unit,
            description: field.description.as_str().map(str::to_owned),
        })
        .collect();
    let roles = [&subject.measure].into_iter().chain(&subject.state).chain(&subject.order).chain(&subject.show);
    if roles.into_iter().any(|name| !columns.iter().any(|column| column.name == *name && column.plain())) {
        return Err(Reason::CollectionShape);
    }
    Ok(columns)
}

#[derive(Deserialize)]
struct Schema {
    fields: BTreeMap<String, Field>,
}

#[derive(Deserialize)]
struct Field {
    #[serde(rename = "type")]
    kind: String,
    #[serde(default)]
    references: Value,
    unit: Option<String>,
    #[serde(default)]
    description: Value,
}
