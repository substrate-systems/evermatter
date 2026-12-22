//! An ordered JSON value for the replies the engine renders. A served reply keeps Python's key order
//! (`page_names._name_read` puts `title`, `id` and `ref` first), and serde_json's `Value` sorts its keys
//! without the `preserve_order` feature, which would pull in another crate.

use serde::ser::{Serialize, SerializeMap, SerializeSeq, Serializer};

#[derive(Clone, Debug, PartialEq)]
pub enum J {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(String),
    Arr(Vec<J>),
    Obj(Vec<(String, J)>),
}

impl J {
    pub fn str(text: impl Into<String>) -> J {
        J::Str(text.into())
    }

    pub fn obj<const N: usize>(entries: [(&str, J); N]) -> J {
        J::Obj(
            entries
                .into_iter()
                .map(|(key, value)| (key.to_owned(), value))
                .collect(),
        )
    }
}

impl Serialize for J {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        match self {
            J::Null => serializer.serialize_unit(),
            J::Bool(value) => serializer.serialize_bool(*value),
            J::Int(value) => serializer.serialize_i64(*value),
            // pydantic's JSON mode writes an infinite or NaN float as null (`ser_json_inf_nan`), and the
            // MCP reply passes through it, so the engine writes the same.
            J::Float(value) if !value.is_finite() => serializer.serialize_unit(),
            J::Float(value) => serializer.serialize_f64(*value),
            J::Str(value) => serializer.serialize_str(value),
            J::Arr(items) => {
                let mut seq = serializer.serialize_seq(Some(items.len()))?;
                for item in items {
                    seq.serialize_element(item)?;
                }
                seq.end()
            }
            J::Obj(entries) => {
                let mut map = serializer.serialize_map(Some(entries.len()))?;
                for (key, value) in entries {
                    map.serialize_entry(key, value)?;
                }
                map.end()
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_object_keeps_its_key_order_and_a_float_stays_a_float() {
        let value = J::obj([
            ("title", J::str("T")),
            ("id", J::Int(3)),
            ("a", J::Float(1500.0)),
            ("inf", J::Float(f64::INFINITY)),
        ]);
        assert_eq!(
            serde_json::to_string(&value).unwrap(),
            r#"{"title":"T","id":3,"a":1500.0,"inf":null}"#
        );
    }
}
