//! The values of a row: which ones this engine stores, and the cells of the native layout that keep them
//! (`records._validate_values`, `native_rows.encode_row`).
//!
//! It stores a value only in its declared type. One that Python would convert, refuse or resolve goes back to Python.

use rusqlite::types::Value as Cell;
use rusqlite::{params, Connection, OptionalExtension};

use super::links::Links;
use super::{governance, Target};
use crate::calendar::{self, iso_date};
use crate::cells::{Codec, MASK_BITS};
use crate::edge::text::recap::scalar;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape};
use crate::records::Spec;
use crate::rows::Layout;
use crate::save::Refusal;

/// A row's values as JSON may take this many bytes here, half of what Python lets one value have.
const MAX_BYTES: usize = 16 * 1024;
/// `native_temporal._INITIAL_FORMAT`.
const INITIAL_FORMAT: i64 = 1;

/// The values of a row in the order of the caller, once each is one that Python stores as it was sent, or a link by the
/// reference of its page. An edit goes on from the values that are `stored`, and `given` names what the call gives.
pub fn accepted(
    store: &Connection, target: &Target, links: &mut Links, mut sent: Vec<(String, J)>, given: &[String],
    stored: Option<&[(String, J)]>,
) -> Result<Vec<(String, J)>, Refusal> {
    let (fields, key) = (&target.found.fields, &target.found.natural_key);
    for (name, spec) in fields {
        let value = sent.iter_mut().find(|(sent, _)| sent == name).map(|(_, value)| value);
        let held = stored.and_then(|stored| stored.iter().find(|(held, _)| held == name)).map(|(_, held)| held);
        governance::require_registered(&links.rules, name, spec, value.as_deref(), held)?;
        if let Some(value) = value {
            // Python reads a new number in its unit.
            let is_kept = held == Some(&*value);
            require(is_kept || spec.unit.is_none(), CollectionShape)?;
            *value = links.canonical(store, name, spec, value, given.contains(name), key.contains(name))?;
        }
    }
    checked(fields, sent, target.is_filed)
}

/// The values, once each is of its declared type and one that YAML gives back as it is. Python takes a list or a name of
/// a field that the header of a file would not give back, except in a collection that `is_filed`.
pub fn checked(fields: &[(String, Spec)], values: Vec<(String, J)>, is_filed: bool) -> Result<Vec<(String, J)>, Refusal> {
    let is_known = |name: &str| fields.iter().any(|(field, _)| field == name) && (!is_filed || is_key(name));
    require(values.iter().all(|(name, _)| is_known(name)), ArgsUnported)?;
    for (name, spec) in fields {
        let value = values.iter().find(|(sent, _)| sent == name).map(|(_, value)| value);
        require(!spec.required || value.is_some_and(|value| *value != J::Null), ArgsUnported)?;
        let is_given_back = |value| plain(value) && (!is_filed || stands_on_a_line(value));
        require(value.is_none_or(|value| spec.admits(value) && complete(spec, value) && is_given_back(value)), ArgsUnported)?;
    }
    let values = J::Obj(values);
    require(values.canonical().len() <= MAX_BYTES, ArgsUnported)?;
    let J::Obj(values) = values else { unreachable!("it is built above") };
    Ok(values)
}

/// Whether a written object holds a value for each property that is required (`_validate_field_value` with `non_null`).
fn complete(spec: &Spec, value: &J) -> bool {
    match value {
        J::Arr(items) => spec.items.as_deref().is_none_or(|spec| items.iter().all(|item| complete(spec, item))),
        J::Obj(_) => spec.properties.iter().flatten().all(|(name, spec)| match value.get(name) {
            None | Some(J::Null) => !spec.required,
            Some(value) => complete(spec, value),
        }),
        _ => true,
    }
}

/// Whether YAML gives back the value that it was given, which Python proves for each row by a round trip. The rule here
/// is narrower: it leaves out what a reader of YAML could take for something else.
fn plain(value: &J) -> bool {
    match value {
        J::Null | J::Bool(_) | J::Int(_) => true,
        J::Big(_) => false,
        J::Float(number) => *number == 0.0 || (1e-4..1e15).contains(&number.abs()),
        J::Str(text) => text.chars().all(|letter| {
            letter == '\n' || !(letter.is_control() || matches!(letter, '\u{2028}' | '\u{2029}' | '\u{feff}' | '\u{fffe}' | '\u{ffff}'))
        }),
        J::Arr(items) => items.iter().all(plain),
        J::Obj(entries) => entries.iter().all(|(name, value)| plain(&J::str(name)) && plain(value)),
    }
}

/// Whether the line of a field gives its value back (`vault._format_yaml_line`). A list that holds neither a list nor an
/// object stands on that line, each of its items as a text, so a number, a truth or nothing comes back as a text. An item
/// that starts with a question mark comes back as a key.
fn stands_on_a_line(value: &J) -> bool {
    let J::Arr(items) = value else { return true };
    items.iter().any(|item| matches!(item, J::Arr(_) | J::Obj(_)))
        || items.iter().all(|item| matches!(item, J::Str(text) if !text.starts_with('?')))
}

/// Whether the name of a field, which Python writes without quotes, comes back as itself: `on` comes back as a truth.
fn is_key(name: &str) -> bool {
    plain(&J::str(name)) && scalar(name).is_some_and(|written| written == name)
}

/// Encode the values as the cells of `layout`: the size of the values, the masks of absent fields, a cell for each
/// field, and nothing beside them. A field's first value fixes the origin that its later ones are kept from.
pub fn cells(conn: &Connection, layout: &Layout, values: &[(String, J)]) -> Result<Vec<Cell>, Refusal> {
    let document = J::Obj(values.to_vec());
    require(values.iter().all(|(name, _)| layout.fields().iter().any(|field| field == name)), CollectionShape)?;
    let mut masks = vec![0i64; layout.fields().len().div_ceil(MASK_BITS)];
    let mut cells = Vec::with_capacity(layout.fields().len());
    for (ordinal, (name, codec)) in layout.fields().iter().zip(layout.codecs()).enumerate() {
        cells.push(match document.get(name) {
            None => {
                masks[ordinal / MASK_BITS] |= 1 << (ordinal % MASK_BITS);
                Cell::Null
            }
            Some(value) => Field { conn, layout, ordinal: ordinal as i64 }.cell(*codec, value)?,
        });
    }
    let size = i64::try_from(document.canonical().len()).map_err(|_| back(ArgsUnported))?;
    let masks = masks.into_iter().map(Cell::Integer);
    Ok(std::iter::once(Cell::Integer(size)).chain(masks).chain(cells).chain([Cell::Null]).collect())
}

/// Where one field of one layout keeps what its cells are read by (`native_metadata.FieldMetadata`).
struct Field<'a> {
    conn: &'a Connection,
    layout: &'a Layout,
    ordinal: i64,
}

impl Field<'_> {
    /// `native_rows.encode_cell`, for a value of the codec's own type.
    fn cell(&self, codec: Codec, value: &J) -> Result<Cell, Refusal> {
        Ok(match (codec, value) {
            (_, J::Null) => Cell::Null,
            (Codec::Text, J::Str(text)) => Cell::Text(text.clone()),
            (Codec::Number, J::Int(number)) => Cell::Integer(*number),
            (Codec::Number, J::Float(number)) => Cell::Real(*number),
            (Codec::Boolean, J::Bool(value)) => Cell::Integer(i64::from(*value)),
            (Codec::Json, value) => Cell::Text(value.canonical()),
            (Codec::Enum, J::Str(_) | J::Int(_) | J::Float(_) | J::Bool(_)) => {
                Cell::Integer(self.interned(&value.canonical())?)
            }
            (Codec::Date, J::Str(text)) => {
                let day = iso_date(text).ok_or_else(|| back(ArgsUnported))?;
                let epoch = self.epoch(day.ordinal())?.0;
                // Another spelling of the day keeps its text.
                if day.iso() == *text { Cell::Integer(day.ordinal() - epoch) } else { Cell::Text(text.clone()) }
            }
            (Codec::Instant, J::Str(text)) => self.instant(text)?,
            // A revision gave the field another type, and Python keeps the value in an escape.
            _ => return Err(back(CollectionShape)),
        })
    }

    /// `native_temporal.encode` for a time that says its offset.
    fn instant(&self, text: &str) -> Result<Cell, Refusal> {
        let spelling = spelling(text).ok_or_else(|| back(ArgsUnported))?;
        let coordinate = calendar::instant(text).ok_or_else(|| back(ArgsUnported))?;
        let (epoch, is_first) = self.epoch(coordinate)?;
        let format = self.interned(&spelling)?;
        require(!is_first || format == INITIAL_FORMAT, CollectionShape)?;
        let delta = coordinate - epoch;
        if format == INITIAL_FORMAT {
            return Ok(Cell::Integer(delta));
        }
        let mut frame = vec![1u8];
        frame.extend(delta.to_be_bytes());
        frame.extend(format.to_be_bytes());
        Ok(Cell::Blob(frame))
    }

    /// The origin of the field's compact values, and whether this value set it (`native_metadata.ensure_epoch`).
    fn epoch(&self, first: i64) -> Result<(i64, bool), Refusal> {
        let (id, generation) = (self.layout.collection_id(), self.layout.generation());
        let held = "SELECT epoch FROM typed_field_epochs WHERE collection_id=? AND generation=? AND field_ordinal=?";
        let held = self.conn.query_row(held, params![id, generation, self.ordinal], |row| row.get(0)).optional()?;
        if let Some(epoch) = held {
            return Ok((epoch, false));
        }
        self.conn.execute(
            "INSERT INTO typed_field_epochs(collection_id,generation,field_ordinal,epoch) VALUES(?,?,?,?)",
            params![id, generation, self.ordinal, first],
        )?;
        Ok((first, true))
    }

    /// `native_metadata.intern_format`: the number of an exact JSON text within the field.
    fn interned(&self, text: &str) -> Result<i64, Refusal> {
        let (id, generation) = (self.layout.collection_id(), self.layout.generation());
        let held = "SELECT format_id FROM typed_value_formats \
                    WHERE collection_id=? AND generation=? AND field_ordinal=? AND format_json=?";
        let held = self.conn.query_row(held, params![id, generation, self.ordinal, text], |row| row.get(0)).optional()?;
        if let Some(number) = held {
            return Ok(number);
        }
        Ok(self.conn.query_row(
            "INSERT INTO typed_value_formats(collection_id,generation,field_ordinal,format_id,format_json) \
             SELECT ?1,?2,?3,COALESCE(MAX(format_id),0)+1,?4 FROM typed_value_formats \
             WHERE collection_id=?1 AND generation=?2 AND field_ordinal=?3 RETURNING format_id",
            params![id, generation, self.ordinal, text],
            |row| row.get(0),
        )?)
    }
}

/// The canonical JSON of `scalars.InstantSpelling` for `YYYY-MM-DDTHH:MM:SS[.f…](Z|±HH:MM)`, or none for a spelling
/// that keeps its text or that Python reads in its own way.
fn spelling(text: &str) -> Option<String> {
    let (clock, offset) = match text.strip_suffix('Z') {
        Some(clock) => (clock, "Z"),
        None => text.split_at_checked(text.len().checked_sub(6)?)?,
    };
    let is_offset = offset == "Z" || (offset.starts_with(['+', '-']) && calendar::offset_minutes(offset).is_some());
    let (whole, fraction) = clock.split_at_checked(19)?;
    let digits = match fraction.strip_prefix('.') {
        Some(digits) if (1..=6).contains(&digits.len()) && digits.bytes().all(|digit| digit.is_ascii_digit()) => digits.len(),
        None if fraction.is_empty() => 0,
        _ => return None,
    };
    let is_clock = whole.bytes().enumerate().all(|(at, byte)| match at {
        4 | 7 => byte == b'-',
        10 => byte == b'T',
        13 | 16 => byte == b':',
        _ => byte.is_ascii_digit(),
    });
    let spelling = J::obj([
        ("fraction_digits", J::Int(digits as i64)),
        ("fraction_separator", J::str(if digits > 0 { "." } else { "" })),
        ("offset", J::str(offset)),
        ("separator", J::str("T")),
    ]);
    (is_offset && is_clock).then(|| spelling.canonical())
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    /// Whether a row with `value` in a field called `name` is one that this engine stores in a filed collection, once it
    /// has shown that it stores it in every other one.
    fn is_stored(name: &str, spec: serde_json::Value, value: serde_json::Value) -> bool {
        let value: J = serde_json::from_value(value).expect("a value");
        let is_checked = |is_filed| {
            let spec: Spec = serde_json::from_value(spec.clone()).expect("a type of a field");
            checked(&[(name.to_owned(), spec)], vec![(name.to_owned(), value.clone())], is_filed).is_ok()
        };
        assert!(is_checked(false) || !plain(&value), "{name}");
        is_checked(true)
    }

    /// Catches a row that Python refuses, since its text gives another value back than the caller sent.
    #[test]
    fn a_list_on_the_line_of_its_field_holds_texts_only() {
        let list = |of: &str| json!({"type": "array", "items": {"type": of}});
        for (of, value, expected) in [
            ("string", json!([]), true),
            ("string", json!(["a", "7", "true", "a?", "a\tb"]), false),
            ("string", json!(["a", "7", "true", "a?"]), true),
            ("string", json!(["?a"]), false),
            ("string", json!(["a", null]), false),
            ("integer", json!([1, 2]), false),
            ("number", json!([1.5]), false),
            ("boolean", json!([true]), false),
            ("object", json!([{"a": 1}, {"b": [1, null, "?a"]}]), true),
        ] {
            assert_eq!(is_stored("berths", list(of), value.clone()), expected, "{value}");
        }
        assert!(is_stored("mast", json!({"type": "object"}), json!({"berths": [1, true, null]})));
    }

    /// Catches a row whose text names another field than the caller did.
    #[test]
    fn a_field_is_called_what_yaml_reads_as_a_text() {
        for name in ["berth", "due date", "on time", "a-b", "?a"] {
            assert!(is_stored(name, json!({"type": "string"}), json!("x")), "{name}");
        }
        for name in ["on", "No", "null", "7", "1.5", "2026-10-24", "a: b", "a #b", " a", "a\u{2028}b"] {
            assert!(!is_stored(name, json!({"type": "string"}), json!("x")), "{name}");
        }
    }
}
