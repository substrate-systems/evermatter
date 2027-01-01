//! The index over a collection whose rows are kept as documents: a row for each present record, with a sort key for each
//! indexed field (`query_indexes.ProjectionPlan`, `index_migrations._maintain_indexes`, `scalars.scalar_key`).
//!
//! Where a row has a cell for each field, the indexes lie over the cells and need no row of their own.

use std::collections::BTreeMap;

use rusqlite::{params, Connection, OptionalExtension};
use serde::de::IgnoredAny;
use serde::Deserialize;

use super::accumulator::number_key;
use crate::calendar;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::CollectionShape;
use crate::records::Kind;
use crate::save::Refusal;
use crate::sha256;

/// The version of a stored plan over documents.
const VERSION: i64 = 1;

/// A stored plan. A key that this build does not know makes it another plan.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Descriptor {
    version: i64,
    fields: BTreeMap<String, Typed>,
    paths: BTreeMap<String, Vec<Step>>,
    indexes: Vec<Named>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Typed {
    #[serde(rename = "type")]
    kind: Kind,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Named {
    #[serde(rename = "name")]
    _name: IgnoredAny,
    keys: Vec<Key>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Key {
    field: String,
    #[serde(rename = "direction")]
    _direction: IgnoredAny,
}

/// A step on the way to a value: a name in an object, a place in a list.
#[derive(Debug, PartialEq, Deserialize)]
#[serde(untagged)]
enum Step {
    Name(String),
    Place(usize),
}

#[derive(Debug, PartialEq)]
struct Scalar {
    field: String,
    kind: Kind,
    path: Vec<Step>,
}

/// The published index of a collection.
#[derive(Debug, PartialEq)]
pub struct Index {
    generation: i64,
    hash: String,
    table: String,
    scalars: Vec<Scalar>,
}

impl Index {
    /// The index that the store publishes for the collection, or none for one without.
    pub fn ready(conn: &Connection, id: &str) -> Result<Option<Index>, Refusal> {
        let found = "SELECT generation,plan_json,plan_hash FROM query_projection_mappings WHERE collection_id=? AND state='ready'";
        let found = conn.query_row(found, [id], |row| {
            Ok((row.get::<_, i64>(0)?, row.get::<_, String>(1)?, row.get::<_, String>(2)?))
        });
        let Some((generation, plan, hash)) = found.optional()? else { return Ok(None) };
        require(sha256::hex_digest(plan.as_bytes()) == hash, CollectionShape)?;
        let scalars = scalars(&plan).ok_or_else(|| back(CollectionShape))?;
        Ok(Some(Index { generation, hash, table: format!("cq_{}_{generation}", id.replace('-', "")), scalars }))
    }

    /// Write the keys of a present row in the place of its old ones.
    pub fn put(&self, tx: &Connection, row: i64, key: &str, version: i64, values: &J) -> Result<(), Refusal> {
        let keys = self.scalars.iter().map(|scalar| {
            let (tag, payload) = scalar_key(scalar.find(values), scalar.kind)?;
            Some(J::Arr(vec![J::Int(tag), J::Str(payload)]))
        });
        // Python refuses the save, and says why.
        let keys = J::Arr(keys.collect::<Option<_>>().ok_or(Refusal::IndexValue)?).canonical();
        tx.execute(
            &format!(
                "INSERT INTO {}(row_id,item_key,row_version,keys_json) VALUES(?,?,?,?) ON CONFLICT(row_id) DO UPDATE SET \
                 item_key=excluded.item_key,row_version=excluded.row_version,keys_json=excluded.keys_json",
                self.table
            ),
            params![row, key, version, keys],
        )?;
        Ok(())
    }

    /// Take out the keys of a row that is no longer present.
    pub fn forget(&self, tx: &Connection, row: i64) -> Result<(), Refusal> {
        tx.execute(&format!("DELETE FROM {} WHERE row_id=?", self.table), [row])?;
        Ok(())
    }
}

/// The indexed fields of a stored plan, each at the first place where an index names it.
fn scalars(plan: &str) -> Option<Vec<Scalar>> {
    let Descriptor { version, fields, mut paths, indexes } = serde_json::from_str(plan).ok()?;
    let mut found: Vec<Scalar> = Vec::new();
    for Key { field, .. } in indexes.into_iter().flat_map(|index| index.keys) {
        if !found.iter().any(|scalar| scalar.field == field) {
            let kind = fields.get(&field)?.kind;
            let path = paths.remove(&field).unwrap_or_else(|| vec![Step::Name(field.clone())]);
            found.push(Scalar { field, kind, path });
        }
    }
    (version == VERSION).then_some(found)
}

impl Scalar {
    /// The value at the path, or none where the row has nothing there.
    fn find<'a>(&self, values: &'a J) -> Option<&'a J> {
        self.path.iter().try_fold(values, |value, step| match (value, step) {
            (J::Obj(_), Step::Name(name)) => value.get(name),
            (J::Arr(items), Step::Place(at)) => items.get(*at),
            _ => None,
        })
    }
}

/// The tag of a value and the text that orders it among the values of its tag, or none for one that Python refuses.
fn scalar_key(value: Option<&J>, kind: Kind) -> Option<(i64, String)> {
    let value = match value {
        None => return Some((0, String::new())),
        Some(J::Null) => return Some((1, String::new())),
        Some(value) => value,
    };
    Some(match (kind, value) {
        (Kind::Boolean | Kind::Enum, J::Bool(value)) => (2, sha256::hex(&[u8::from(*value)])),
        (Kind::Integer | Kind::Number | Kind::Enum, J::Int(_) | J::Big(_)) => (3, number_key(value)?),
        (Kind::Number | Kind::Enum, J::Float(number)) if number.is_finite() => (3, number_key(value)?),
        (Kind::String | Kind::Enum, J::Str(text)) => (4, sha256::hex(text.as_bytes())),
        (Kind::Link, J::Str(text)) => (7, sha256::hex(text.as_bytes())),
        (Kind::Date, J::Str(text)) => {
            let day = u32::try_from(calendar::iso_date(text)?.ordinal()).ok()?;
            (5, sha256::hex(&day.to_be_bytes()))
        }
        (Kind::Datetime, J::Str(text)) => (6, sha256::hex(&calendar::instant(text)?.to_be_bytes())),
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a sort key that differs from Python's by one byte, and a value that only one of the two refuses. Python
    /// wrote each line: the type, the value (none for a missing one) and its tag and key (null where it refuses).
    #[test]
    fn each_key_is_the_one_that_python_makes() {
        let mut tags = [0; 8];
        for line in include_str!("index_vectors.txt").lines() {
            let case = J::parse(line, false).expect("a line of JSON");
            let kind = serde_json::from_str(&case.get("type").expect("a type").canonical()).expect("a type");
            let made = scalar_key(case.get("value"), kind);
            if let Some((tag, _)) = &made {
                tags[*tag as usize] += 1;
            }
            let made = made.map_or(J::Null, |(tag, key)| J::Arr(vec![J::Int(tag), J::Str(key)]));
            assert_eq!(Some(&made), case.get("key"), "{line}");
        }
        assert!(tags.iter().all(|seen| *seen >= 4), "{tags:?}");
    }

    /// Catches fields in another order than the indexes name them, a value looked for at its field's name in place of its
    /// path, and a plan of a later form that is read as this one.
    #[test]
    fn a_plan_names_its_fields_in_the_order_of_its_indexes() {
        let plan = r#"{"fields":{"a":{"type":"date"},"b":{"type":"number"},"c":{"type":"string"}},"indexes":[{"keys":[{"direction":"asc","field":"c"},{"direction":"desc","field":"a"}],"name":"x"},{"keys":[{"direction":"asc","field":"a"},{"direction":"asc","field":"b"}],"name":"y"}],"paths":{"a":["a"],"b":["at",1],"c":["c"]},"version":1}"#;
        let found = scalars(plan).expect("a plan");
        assert_eq!(found.iter().map(|scalar| scalar.field.as_str()).collect::<Vec<_>>(), ["c", "a", "b"]);
        let values = J::parse(r#"{"b":7,"at":[1,2.5]}"#, false).expect("values");
        assert_eq!(found[2].find(&values), Some(&J::Float(2.5)));
        assert_eq!(found[0].find(&values), None);
        for (known, other) in [
            (r#""version":1"#, r#""version":2"#), (r#""field":"b""#, r#""field":"b","fold":"title""#),
            (r#""b":{"type":"number"},"#, ""), (r#""version":1"#, r#""file_role":"store","version":1"#),
        ] {
            assert!(plan.contains(known) && scalars(&plan.replace(known, other)).is_none(), "{other}");
        }
    }
}
