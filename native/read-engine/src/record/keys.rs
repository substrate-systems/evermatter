//! The key of a row, from the values of its natural key (`structured_collections.derived_item_key`).
//!
//! The text is frozen: another spelling would give a stored row a second identity. A collection whose rows people write
//! has the hashed scheme; the store's own check keeps the ordered one for the rows that an import derives.

use sha1::{Digest, Sha1};

use crate::calendar::{self, iso_date};
use crate::fold::Unicode;
use crate::json::J;
use crate::links::stored;
use crate::records::Kind;
use crate::save::terminal::dashed;
use crate::sha256;

/// One field of a natural key: its name, its kind and its value, which is not null.
pub type Part<'a> = (&'a str, Kind, &'a J);

/// `natural_key_serialization`: the text that the store keeps beside the row and that its key is made from, under the
/// Python of `unicode`. None for a value that Python reads in a way of its own.
pub fn serialized(unicode: Unicode, schema_version: i64, parts: &[Part]) -> Option<String> {
    let pairs = parts.iter().map(|(name, kind, value)| Some(J::Arr(vec![J::str(*name), normal(unicode, *kind, value)?])));
    let pairs = J::Arr(pairs.collect::<Option<_>>()?);
    // No object is in it, so the order of keys says nothing.
    Some(J::Arr(vec![J::Int(schema_version), pairs]).canonical())
}

/// `_natural_key_value`. A day in another spelling would need Python's own.
fn normal(unicode: Unicode, kind: Kind, value: &J) -> Option<J> {
    match (kind, value) {
        (Kind::Date, J::Str(text)) => iso_date(text).filter(|day| day.iso() == *text).map(|_| value.clone()),
        (Kind::Datetime, J::Str(text)) => isoformat(text).map(J::Str),
        (Kind::String | Kind::Enum, J::Str(text)) => unicode.nfc(text).map(J::Str),
        // A link names one row in either scheme.
        (Kind::Link, J::Str(text)) => unicode.nfc(text).map(|text| J::Str(stored(&text))),
        (Kind::Integer | Kind::Number, J::Int(_)) | (Kind::Boolean, J::Bool(_)) => Some(value.clone()),
        (Kind::Number, J::Float(number)) if number.is_finite() => Some(value.clone()),
        _ => None,
    }
}

/// `_normalize_datetime` of a time that is already in the spelling of `isoformat`, but for a `Z`.
fn isoformat(text: &str) -> Option<String> {
    let text = text.replace('Z', "+00:00");
    let clock = text.len().checked_sub(6).filter(|at| *at == 19 || *at == 26)?;
    // Python leaves out a zero fraction and writes a zero offset with a plus.
    let is_written = text.as_bytes()[10] == b'T'
        && (clock == 19 || (text.as_bytes()[19] == b'.' && text.get(20..26)? != "000000"))
        && text.as_bytes()[clock + 3] == b':'
        && !text.ends_with("-00:00");
    (is_written && calendar::instant(&text).is_some()).then_some(text)
}

/// `structured_collections.inferred_item_key`: the version 5 UUID of `name` in the namespace of the collection.
pub fn derived(collection_id: &str, name: &str) -> Option<String> {
    let mut bytes = uuid_bytes(collection_id)?;
    bytes.extend(name.as_bytes());
    let mut id = Sha1::digest(&bytes)[..16].to_vec();
    id[6] = id[6] & 0x0f | 0x50;
    id[8] = id[8] & 0x3f | 0x80;
    dashed(&sha256::hex(&id)).ok()
}

/// The 16 bytes of a UUID in its canonical spelling (`native_identity.encode` of `uuid16`).
pub fn uuid_bytes(text: &str) -> Option<Vec<u8>> {
    if !crate::read::canonical_uuid(text) {
        return None;
    }
    let digits: String = text.chars().filter(|letter| *letter != '-').collect();
    (0..16).map(|at| u8::from_str_radix(&digits[2 * at..2 * at + 2], 16).ok()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `structured_collections.derived_item_key` made the expected key. Another key would save the same row twice.
    #[test]
    fn a_natural_key_gives_the_key_that_python_gives() {
        let values = [
            J::str("sail cafe\u{301} \"x\""), J::str("2026-03-07"), J::Int(-70_000), J::Float(-2.5),
            J::str("2026-03-07T10:20:30.250000Z"), J::Bool(true),
        ];
        let parts = [
            ("item", Kind::String, &values[0]), ("date", Kind::Date, &values[1]), ("count", Kind::Integer, &values[2]),
            ("weight", Kind::Number, &values[3]), ("at", Kind::Datetime, &values[4]), ("whole", Kind::Boolean, &values[5]),
        ];
        let unicode = Unicode::named("16.0.0").unwrap();
        let text = serialized(unicode, 3, &parts).unwrap();
        assert_eq!(
            text,
            "[3,[[\"item\",\"sail caf\u{e9} \\\"x\\\"\"],[\"date\",\"2026-03-07\"],[\"count\",-70000],\
             [\"weight\",-2.5],[\"at\",\"2026-03-07T10:20:30.250000+00:00\"],[\"whole\",true]]]"
        );
        let key = derived("0e4a3b56-1f0c-4a55-8c53-0a55d5d1a001", &text).unwrap();
        assert_eq!(key, "c6fec73a-415b-5cb3-9e81-d3f50b3ed69d");
        for other in ["2026-03-07T10:20:30.000000Z", "2026-03-07 10:20:30Z", "2026-03-07T10:20:30-00:00"] {
            assert_eq!(serialized(unicode, 3, &[("at", Kind::Datetime, &J::str(other))]), None, "{other}");
        }
    }
}
