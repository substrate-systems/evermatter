//! The store's native row codecs (`native_rows`, `native_numbers`, `native_temporal`, `native_enum`): the
//! read side of the typed-v2 wire. A cell that Python refuses is refused here, and so is a spelling that this
//! port does not decide. A caller never sees a value that the two sides could read differently.

use std::cell::RefCell;
use std::collections::HashMap;

use rusqlite::types::ValueRef;
use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use crate::calendar::{self, Day, COORDINATE_LIMIT, MICROSECONDS_PER_DAY};
use crate::json::J;

/// A stored cell that is damaged, or one whose reading Python leaves to its own version.
#[derive(Debug)]
pub enum Fault {
    Cell(&'static str),
    Sql(rusqlite::Error),
}

impl From<rusqlite::Error> for Fault {
    fn from(error: rusqlite::Error) -> Fault {
        Fault::Sql(error)
    }
}

type Read<T> = Result<T, Fault>;

fn fault<T>(what: &'static str) -> Read<T> {
    Err(Fault::Cell(what))
}

/// The reserved prefix of a value that its field's codec cannot hold: canonical JSON follows it.
const ESCAPE: &[u8] = b"\xff\x01";
/// The byte budget that Python gives an instant format's JSON.
const FORMAT_BYTES: usize = 256;
/// The format an integer instant cell uses; a framed cell names a later one.
const INITIAL_FORMAT: i64 = 1;
pub const MASK_BITS: usize = 63;

// The frozen codec names of the typed-v2 layout (`native_layout.Codec`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
pub enum Codec {
    #[serde(rename = "text-v1")]
    Text,
    #[serde(rename = "number-key-v1")]
    Number,
    #[serde(rename = "boolean-v1")]
    Boolean,
    #[serde(rename = "date-delta-v1")]
    Date,
    #[serde(rename = "instant-delta-v1")]
    Instant,
    #[serde(rename = "enum-json-id-v1")]
    Enum,
    #[serde(rename = "json-v1")]
    Json,
}

impl Codec {
    pub fn named(name: &str) -> Option<Codec> {
        serde_json::from_value(name.into()).ok()
    }
}

/// How one stored instant format spells a coordinate (`scalars.InstantSpelling`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Spelling {
    separator: String,
    fraction_separator: String,
    fraction_digits: u32,
    offset: String,
}

/// A validated format with what each cell needs of it (`native_temporal._ReconstructionFormat`).
#[derive(Clone)]
struct InstantFormat {
    separator: char,
    fraction_separator: String,
    fraction_digits: usize,
    offset: String,
    shift: i64,
}

impl InstantFormat {
    fn parse(raw: &str) -> Read<InstantFormat> {
        let Ok(found) = serde_json::from_str::<Spelling>(raw) else {
            return fault("instant format");
        };
        let separator = match found.separator.as_str() {
            "T" => 'T',
            "t" => 't',
            " " => ' ',
            _ => return fault("instant format separator"),
        };
        let fraction = found.fraction_separator.as_str();
        if !matches!(
            (found.fraction_digits, fraction),
            (0, "") | (1.., "." | ",")
        ) {
            return fault("instant format fraction");
        }
        let Some(minutes) = calendar::offset_minutes(&found.offset) else {
            return fault("instant format offset");
        };
        Ok(InstantFormat {
            separator,
            fraction_digits: found.fraction_digits as usize,
            shift: minutes * 60_000_000,
            fraction_separator: found.fraction_separator,
            offset: found.offset,
        })
    }

    fn text_bytes(&self) -> usize {
        let fraction = if self.fraction_digits > 0 {
            1 + self.fraction_digits
        } else {
            0
        };
        19 + self.offset.len() + fraction
    }

    /// The coordinate in local time, once its range and its precision fit the format (`native_temporal._view`).
    fn local(&self, coordinate: i64) -> Read<i64> {
        let low = (-self.shift).max(0);
        let high = COORDINATE_LIMIT.min(COORDINATE_LIMIT - self.shift);
        if !(low..high).contains(&coordinate) {
            return fault("instant outside the calendar");
        }
        let local = coordinate + self.shift;
        let quantum = 10i64.pow(6 - self.fraction_digits.min(6) as u32);
        if local % quantum != 0 {
            return fault("instant precision");
        }
        Ok(local)
    }

    fn render(&self, coordinate: i64) -> Read<String> {
        let local = self.local(coordinate)?;
        let Some(day) = Day::from_ordinal(local / MICROSECONDS_PER_DAY + 1) else {
            return fault("instant outside the calendar");
        };
        let rest = local % MICROSECONDS_PER_DAY;
        let (seconds, micros) = (rest / 1_000_000, rest % 1_000_000);
        let mut text = day.iso();
        text.push(self.separator);
        text += &format!(
            "{:02}:{:02}:{:02}",
            seconds / 3600,
            seconds / 60 % 60,
            seconds % 60
        );
        if self.fraction_digits > 0 {
            let fraction = format!(
                "{micros:06}{}",
                "0".repeat(self.fraction_digits.saturating_sub(6))
            );
            text += &self.fraction_separator;
            text += &fraction[..self.fraction_digits];
        }
        text += &self.offset;
        Ok(text)
    }
}

/// One field's reconstruction rows. The store only ever appends them (`native_metadata`), so what one read
/// finds stays true for as long as its connection has the same file.
#[derive(Default)]
struct FieldMemo {
    epoch: Option<i64>,
    instants: HashMap<i64, InstantFormat>,
    values: HashMap<i64, (usize, J)>,
}

/// Values kept for one field. A field with more distinct values than this reads the rest from the store.
const MEMO_VALUES: usize = 1024;

/// The reconstruction metadata of one field of one layout generation.
pub struct Metadata<'a> {
    pub connection: &'a Connection,
    pub collection_id: &'a str,
    pub generation: i64,
    pub ordinal: i64,
    memo: &'a RefCell<FieldMemo>,
}

impl Metadata<'_> {
    fn epoch(&self) -> Read<i64> {
        if let Some(epoch) = self.memo.borrow().epoch {
            return Ok(epoch);
        }
        let found = self
            .connection
            .query_row(
                "SELECT epoch FROM typed_field_epochs WHERE collection_id=? AND generation=? AND field_ordinal=?",
                (self.collection_id, self.generation, self.ordinal),
                |row| row.get(0),
            )
            .optional()?;
        let Some(epoch) = found else {
            return fault("temporal epoch is absent");
        };
        self.memo.borrow_mut().epoch = Some(epoch);
        Ok(epoch)
    }

    fn format(&self, id: i64) -> Read<String> {
        let found: Option<String> = self
            .connection
            .query_row(
                "SELECT format_json FROM typed_value_formats \
                 WHERE collection_id=? AND generation=? AND field_ordinal=? AND format_id=?",
                (self.collection_id, self.generation, self.ordinal, id),
                |row| row.get(0),
            )
            .optional()?;
        found.map_or_else(|| fault("reconstruction format is absent"), Ok)
    }

    fn instant<T>(&self, id: i64, read: impl FnOnce(&InstantFormat) -> Read<T>) -> Read<T> {
        if let Some(found) = self.memo.borrow().instants.get(&id) {
            return read(found);
        }
        let raw = self.format(id)?;
        if raw.len() > FORMAT_BYTES {
            return fault("instant format budget");
        }
        let format = InstantFormat::parse(&raw)?;
        let result = read(&format);
        let mut memo = self.memo.borrow_mut();
        if memo.instants.len() < MEMO_VALUES {
            memo.instants.insert(id, format);
        }
        result
    }

    /// `native_enum.decode`: the scalar behind an enum cell's id.
    fn value(&self, id: i64, budget: usize) -> Read<J> {
        if id < 1 {
            return fault("enum identity");
        }
        if let Some((size, value)) = self.memo.borrow().values.get(&id) {
            return if *size > budget {
                fault("enum budget")
            } else {
                Ok(value.clone())
            };
        }
        let raw = self.format(id)?;
        if raw.len() > budget {
            return fault("enum budget");
        }
        let value = match J::from_canonical(&raw) {
            Some(value @ (J::Str(_) | J::Int(_) | J::Big(_) | J::Float(_) | J::Bool(_))) => value,
            _ => return fault("enum value"),
        };
        let mut memo = self.memo.borrow_mut();
        if memo.values.len() < MEMO_VALUES {
            memo.values.insert(id, (raw.len(), value.clone()));
        }
        Ok(value)
    }
}

/// The memo of every field that one connection has read.
#[derive(Default)]
pub struct Memo(RefCell<HashMap<String, Generation>>);
type Generation = HashMap<(i64, i64), RefCell<FieldMemo>>;

impl Memo {
    /// Run `read` with one field's metadata.
    pub fn field<T>(
        &self,
        connection: &Connection,
        (collection_id, generation, ordinal): (&str, i64, i64),
        read: impl FnOnce(&Metadata) -> T,
    ) -> T {
        let known = |held: &HashMap<String, Generation>| {
            held.get(collection_id)
                .is_some_and(|fields| fields.contains_key(&(generation, ordinal)))
        };
        if !known(&self.0.borrow()) {
            let mut held = self.0.borrow_mut();
            let fields = held.entry(collection_id.to_owned()).or_default();
            fields.insert((generation, ordinal), RefCell::default());
        }
        let held = self.0.borrow();
        read(&Metadata {
            connection,
            collection_id,
            generation,
            ordinal,
            memo: &held[collection_id][&(generation, ordinal)],
        })
    }
}

fn text<'a>(cell: ValueRef<'a>) -> Option<Result<&'a str, Fault>> {
    match cell {
        ValueRef::Text(bytes) => {
            Some(std::str::from_utf8(bytes).or_else(|_| fault("text is not UTF-8")))
        }
        _ => None,
    }
}

/// The JSON behind an escaped cell.
pub fn escaped(cell: ValueRef<'_>) -> Option<&[u8]> {
    match cell {
        ValueRef::Blob(bytes) => bytes.strip_prefix(ESCAPE),
        _ => None,
    }
}

pub fn canonical_json(payload: &[u8], budget: usize) -> Read<J> {
    if payload.len() > budget {
        return fault("JSON budget");
    }
    if let Ok(value) = serde_json::from_slice::<J>(payload) {
        if standard_json(&value) && serde_json::to_vec(&value).is_ok_and(|written| written == payload) {
            return Ok(value);
        }
    }
    std::str::from_utf8(payload)
        .ok()
        .and_then(J::from_canonical)
        .map_or_else(|| fault("JSON is not canonical"), Ok)
}

/// Where serde's compact writer spells every scalar as the store does, byte equality proves canonical JSON.
/// The ordered reader preserves duplicates, so the object keys still need their own strict order check.
fn standard_json(value: &J) -> bool {
    match value {
        J::Float(_) | J::Big(_) => false,
        J::Arr(items) => items.iter().all(standard_json),
        J::Obj(fields) => {
            fields.windows(2).all(|pair| pair[0].0 < pair[1].0)
                && fields.iter().all(|(_, value)| standard_json(value))
        }
        _ => true,
    }
}

/// Whether a float is inside the band of plain numeric cells, by exact comparison with `i64`'s bounds.
fn plain_float(value: f64) -> bool {
    (-9_223_372_036_854_775_808.0..9_223_372_036_854_775_808.0).contains(&value)
}

/// `scalars.number_key_bytes_v1` for a number outside the plain band, or none for one inside it. Every such
/// number is whole, so its decimal digits are exact.
pub fn overflow_key(value: &J) -> Option<Vec<u8>> {
    let digits = match value {
        J::Big(digits) => digits.clone(),
        J::Float(value) if !plain_float(*value) => format!("{value:.0}"),
        _ => return None,
    };
    let magnitude = digits.trim_start_matches('-');
    let mut key = vec![2];
    key.extend((magnitude.len() as u64 - 1 + (1 << 63)).to_be_bytes());
    key.extend(
        magnitude
            .trim_end_matches('0')
            .bytes()
            .map(|digit| digit - b'0' + 1),
    );
    key.push(0);
    if digits.starts_with('-') {
        key.iter_mut().skip(1).for_each(|byte| *byte = 255 - *byte);
        key[0] = 0;
    }
    Some(key)
}

/// `native_numbers.decode`: an ordinary cell is its own value, and a frame holds a canonical number outside
/// the plain band.
pub fn number(cell: ValueRef<'_>, budget: usize) -> Read<J> {
    let frame = match cell {
        ValueRef::Integer(value) => return Ok(J::Int(value)),
        ValueRef::Real(value) if plain_float(value) => return Ok(J::Float(value)),
        ValueRef::Blob(frame) if frame.len() >= 12 && frame[0] <= 1 => frame,
        _ => return fault("numeric cell"),
    };
    let (key, negative) = (&frame[1..], frame[1] == 0);
    let flip = |byte: u8| if negative { 255 - byte } else { byte };
    let digits: Vec<u8> = key[9..key.len() - 1]
        .iter()
        .map(|byte| flip(*byte))
        .collect();
    if !matches!(key[0], 0 | 2)
        || flip(key[key.len() - 1]) != 0
        || digits.iter().any(|digit| !(1..=10).contains(digit))
        || digits[0] == 1
        || digits[digits.len() - 1] == 1
    {
        return fault("numeric frame");
    }
    let adjusted = u64::from_be_bytes(std::array::from_fn(|at| flip(key[1 + at])));
    let length = adjusted
        .checked_sub(1 << 63)
        .and_then(|adjusted| usize::try_from(adjusted).ok()?.checked_add(1));
    let Some(length) = length.filter(|length| (digits.len()..=budget).contains(length)) else {
        return fault("numeric budget");
    };
    let mut spelled = if negative {
        "-".to_owned()
    } else {
        String::new()
    };
    spelled.extend(digits.iter().map(|digit| char::from(digit - 1 + b'0')));
    spelled.push_str(&"0".repeat(length - digits.len()));
    let value = if frame[0] == 1 {
        J::Float(spelled.parse().or_else(|_| fault("numeric frame"))?)
    } else if spelled.parse::<i64>().is_ok() {
        return fault("numeric frame inside the plain band");
    } else {
        J::Big(spelled)
    };
    if matches!(value, J::Float(value) if !value.is_finite())
        || overflow_key(&value).as_deref() != Some(key)
    {
        return fault("numeric frame is not canonical");
    }
    Ok(value)
}

/// `native_temporal.operand` for an instant: its exact microseconds since 0001-01-01 UTC.
pub fn instant_coordinate(cell: ValueRef<'_>, metadata: &Metadata, budget: usize) -> Read<i64> {
    match text(cell) {
        Some(value) => {
            let value = value?;
            match calendar::instant(value) {
                Some(coordinate) if value.len() <= budget => Ok(coordinate),
                _ => fault("instant text"),
            }
        }
        None => {
            let (coordinate, id) = instant_cell(cell, metadata)?;
            metadata.instant(id, |format| format.local(coordinate))?;
            Ok(coordinate)
        }
    }
}

/// The coordinate and the format id of a compact instant cell.
fn instant_cell(cell: ValueRef<'_>, metadata: &Metadata) -> Read<(i64, i64)> {
    let (delta, id) = match cell {
        ValueRef::Integer(delta) => (delta, INITIAL_FORMAT),
        ValueRef::Blob(frame) if frame.len() == 17 && frame[0] == 1 => {
            let part = |at: usize| i64::from_be_bytes(std::array::from_fn(|byte| frame[at + byte]));
            if part(9) <= INITIAL_FORMAT {
                return fault("instant frame");
            }
            (part(1), part(9))
        }
        _ => return fault("instant cell"),
    };
    match metadata.epoch()?.checked_add(delta) {
        Some(coordinate) => Ok((coordinate, id)),
        None => fault("instant outside the calendar"),
    }
}

/// `native_temporal.operand` for a date: its proleptic ordinal.
pub fn date_ordinal(cell: ValueRef<'_>, metadata: &Metadata, budget: usize) -> Read<i64> {
    let day = match text(cell) {
        Some(value) => {
            let value = value?;
            calendar::iso_date(value).filter(|_| value.len() <= budget)
        }
        None => match cell {
            ValueRef::Integer(delta) => metadata
                .epoch()?
                .checked_add(delta)
                .and_then(Day::from_ordinal),
            _ => None,
        },
    };
    day.map_or_else(|| fault("date cell"), |day| Ok(day.ordinal()))
}

/// `native_rows.decode_cell`: one cell's value within `budget` bytes.
pub fn decode(codec: Codec, cell: ValueRef<'_>, metadata: &Metadata, budget: usize) -> Read<J> {
    if cell == ValueRef::Null {
        return Ok(J::Null);
    }
    if let Some(payload) = escaped(cell) {
        return canonical_json(payload, budget);
    }
    let within = |value: &str| {
        if value.len() > budget {
            return fault("text budget");
        }
        Ok(J::str(value))
    };
    match (codec, cell) {
        (Codec::Text, _) => text(cell).map_or_else(|| fault("text cell"), |value| within(value?)),
        (Codec::Number, _) => number(cell, budget),
        (Codec::Boolean, ValueRef::Integer(value @ (0 | 1))) => Ok(J::Bool(value == 1)),
        (Codec::Date, ValueRef::Text(_)) => {
            date_ordinal(cell, metadata, budget)?;
            within(text(cell).expect("a text cell")?)
        }
        (Codec::Date, _) => {
            let day =
                Day::from_ordinal(date_ordinal(cell, metadata, budget)?).expect("a date's ordinal");
            within(&day.iso())
        }
        (Codec::Instant, ValueRef::Text(_)) => {
            let value = text(cell).expect("a text cell")?;
            match calendar::is_iso_datetime(value) {
                Some(true) => within(value),
                _ => fault("instant text"),
            }
        }
        (Codec::Instant, _) => {
            let (coordinate, id) = instant_cell(cell, metadata)?;
            metadata.instant(id, |format| {
                if format.text_bytes() > budget {
                    return fault("instant budget");
                }
                format.render(coordinate).map(J::Str)
            })
        }
        (Codec::Enum, ValueRef::Integer(id)) => metadata.value(id, budget),
        (Codec::Json, ValueRef::Text(payload)) => canonical_json(payload, budget),
        _ => fault("cell does not match its codec"),
    }
}
