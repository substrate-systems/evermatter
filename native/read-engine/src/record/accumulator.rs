//! The exact totals of one field in one bucket, and the day that a row belongs to (`query_engine.buckets`).

use std::cmp::Ordering;

use serde::Deserialize;

use crate::calendar::{self, iso_date, Day, MICROSECONDS_PER_DAY};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape};
use crate::records::Kind;
use crate::save::Refusal;
use crate::sha256;

/// Python writes no integer of more digits (`sys.get_int_max_str_digits`).
const MOST_DIGITS: usize = 4300;
/// The decimal digits that one step of a conversion takes, and what they count to.
const STEP: usize = 9;
const STEP_VALUE: u32 = 1_000_000_000;
/// The bits that follow the point of a double, and those of its exponent.
const FRACTION_BITS: u32 = 52;
const EXPONENT_MASK: u64 = 0x7ff;
/// Every finite double is a multiple of 2**-1074 (`buckets._SCALE`).
const SCALE: usize = 1074;
/// The place of the decimal point in a number key, so that it sorts without a sign (`scalars.number_key_bytes_v1`).
const KEY_BIAS: i64 = i64::MIN;

/// An integer of any size: its sign, and its magnitude in words with the lowest first and no zero on top.
#[derive(Clone, Default, PartialEq)]
struct Wide {
    is_negative: bool,
    words: Vec<u32>,
}

impl Wide {
    fn new(is_negative: bool, mut words: Vec<u32>) -> Wide {
        while words.last() == Some(&0) {
            words.pop();
        }
        Wide { is_negative: is_negative && !words.is_empty(), words }
    }

    /// An integer as JSON holds it.
    fn read(value: &J) -> Option<Wide> {
        let text = match value {
            J::Int(value) => &value.to_string(),
            J::Big(digits) => digits,
            _ => return None,
        };
        let digits = text.strip_prefix('-').unwrap_or(text);
        let mut words = Vec::new();
        let first = digits.len() % STEP;
        let steps = [&digits[..first]].into_iter().chain((first..digits.len()).step_by(STEP).map(|at| &digits[at..at + STEP]));
        for step in steps.filter(|step| !step.is_empty()) {
            let mut carry = u64::from(step.parse::<u32>().ok()?);
            for word in &mut words {
                carry += u64::from(*word) * u64::from(STEP_VALUE);
                *word = carry as u32;
                carry >>= u32::BITS;
            }
            words.push(carry as u32);
        }
        Some(Wide::new(text.starts_with('-'), words))
    }

    /// `buckets._scaled`: how many times 2**-1074 goes into a finite double.
    fn scaled(value: f64) -> Wide {
        let bits = value.to_bits();
        let (exponent, fraction) = (bits >> FRACTION_BITS & EXPONENT_MASK, bits & ((1 << FRACTION_BITS) - 1));
        // A double without an exponent is that multiple itself.
        let (mantissa, shift) = if exponent == 0 { (fraction, 0) } else { (fraction | 1 << FRACTION_BITS, exponent - 1) };
        Wide::new(value.is_sign_negative(), vec![mantissa as u32, (mantissa >> u32::BITS) as u32]).shifted(shift as usize)
    }

    fn shifted(&self, bits: usize) -> Wide {
        let mut words = vec![0; bits / u32::BITS as usize];
        let mut carry = 0u64;
        for word in &self.words {
            carry |= u64::from(*word) << (bits % u32::BITS as usize);
            words.push(carry as u32);
            carry >>= u32::BITS;
        }
        words.push(carry as u32);
        Wide::new(self.is_negative, words)
    }

    fn negated(&self) -> Wide {
        Wide::new(!self.is_negative, self.words.clone())
    }

    fn plus(&self, other: &Wide) -> Wide {
        let (large, small) = if self.size(other) == Ordering::Less { (other, self) } else { (self, other) };
        let sign = if self.is_negative == other.is_negative { 1 } else { -1 };
        let (mut words, mut carry) = (Vec::with_capacity(large.words.len() + 1), 0i64);
        for (at, word) in large.words.iter().enumerate() {
            carry += i64::from(*word) + sign * i64::from(small.words.get(at).copied().unwrap_or(0));
            words.push(carry as u32);
            carry >>= u32::BITS;
        }
        words.push(carry as u32);
        Wide::new(large.is_negative, words)
    }

    /// Compare the magnitudes.
    fn size(&self, other: &Wide) -> Ordering {
        let length = self.words.len().cmp(&other.words.len());
        length.then_with(|| self.words.iter().rev().cmp(other.words.iter().rev()))
    }

    fn compare(&self, other: &Wide) -> Ordering {
        match (self.is_negative, other.is_negative) {
            (false, false) => self.size(other),
            (true, true) => other.size(self),
            (is_negative, _) => if is_negative { Ordering::Less } else { Ordering::Greater },
        }
    }

    /// Its decimal digits, none where Python would write none.
    fn json(&self) -> Option<J> {
        let (mut words, mut steps) = (self.words.clone(), Vec::new());
        while !words.is_empty() {
            let mut rest = 0u64;
            for word in words.iter_mut().rev() {
                rest = rest << u32::BITS | u64::from(*word);
                *word = (rest / u64::from(STEP_VALUE)) as u32;
                rest %= u64::from(STEP_VALUE);
            }
            steps.push(rest);
            words = Wide::new(false, words).words;
        }
        let mut digits = steps.pop().unwrap_or(0).to_string();
        digits.extend(steps.iter().rev().map(|step| format!("{step:0STEP$}")));
        (digits.len() <= MOST_DIGITS).then(|| J::Big(if self.is_negative { format!("-{digits}") } else { digits }))
    }
}

/// The order of two positions of one kind: numbers by their exact value, and texts by their characters.
fn compare(left: &J, right: &J) -> Option<Ordering> {
    let exact = |value: &J| match value {
        J::Float(value) => Some(Wide::scaled(*value)),
        whole => Wide::read(whole).map(|whole| whole.shifted(SCALE)),
    };
    match (left, right) {
        (J::Str(left), J::Str(right)) => Some(left.cmp(right)),
        (J::Int(left), J::Int(right)) => Some(left.cmp(right)),
        (J::Float(left), J::Float(right)) => left.partial_cmp(right),
        _ => Some(exact(left)?.compare(&exact(right)?)),
    }
}

/// `scalars.number_key_bytes_v1` in hexadecimal digits.
pub(super) fn number_key(value: &J) -> Option<String> {
    // The expansion of a double ends within this many places, so all its digits are exact.
    let text = match value {
        J::Int(value) => value.to_string(),
        J::Big(digits) => digits.clone(),
        J::Float(value) => format!("{value:.SCALE$}"),
        _ => return None,
    };
    let is_negative = text.starts_with('-');
    let (whole, fraction) = text.trim_start_matches('-').split_once('.').unwrap_or((text.trim_start_matches('-'), ""));
    let digits = format!("{whole}{fraction}");
    let leading = digits.len() - digits.trim_start_matches('0').len();
    let digits = digits.trim_matches('0');
    if digits.is_empty() {
        return Some(sha256::hex(&[1]));
    }
    let point = whole.len() as i64 - leading as i64 - 1;
    let mut key = point.wrapping_add(KEY_BIAS).to_be_bytes().to_vec();
    key.extend(digits.bytes().map(|digit| digit - b'0' + 1));
    key.push(0);
    if is_negative {
        key.iter_mut().for_each(|byte| *byte = u8::MAX - *byte);
    }
    key.insert(0, if is_negative { 0 } else { 2 });
    Some(sha256::hex(&key))
}

/// Microseconds since the epoch of an instant (`buckets.instant_order`).
fn instant_order(text: &str) -> Option<i64> {
    Some(calendar::instant(text)? - (Day::new(1970, 1, 1)?.ordinal() - 1) * MICROSECONDS_PER_DAY)
}

/// `buckets.rank`: the position of a value in the order of its kind, none where it has none.
fn rank(value: &J, kind: Kind) -> Option<J> {
    match (kind, value) {
        (Kind::Integer | Kind::Number, J::Int(_) | J::Big(_) | J::Float(_)) => Some(value.clone()),
        (Kind::Datetime, J::Str(text)) => instant_order(text).map(J::Int),
        (Kind::String | Kind::Link | Kind::Date, J::Str(_)) => Some(value.clone()),
        // Choices of several types are ordered by the tag of their type first (`scalars.scalar_key`).
        (Kind::Enum, J::Int(_) | J::Big(_) | J::Float(_)) => number_key(value).map(|key| J::Str(format!("3:{key}"))),
        (Kind::Enum, J::Str(text)) => Some(J::Str(format!("4:{}", sha256::hex(text.as_bytes())))),
        _ => None,
    }
}

/// A value that is held as the least, the greatest or the latest of a bucket.
#[derive(Clone)]
struct Held {
    position: J,
    key: String,
    value: J,
}

impl Held {
    fn read(value: &J) -> Option<Option<Held>> {
        match value {
            J::Null => Some(None),
            J::Arr(parts) => match parts.as_slice() {
                [position, J::Str(key), value] => {
                    Some(Some(Held { position: position.clone(), key: key.clone(), value: value.clone() }))
                }
                _ => None,
            },
            _ => None,
        }
    }

    fn json(&self) -> J {
        J::Arr(vec![self.position.clone(), J::str(&self.key), self.value.clone()])
    }

    fn is(&self, position: &J, key: &str) -> bool {
        self.key == key && compare(&self.position, position) == Some(Ordering::Equal)
    }
}

/// Hold `value` in `place` if it is on the side `wanted` of the one that is held there. A tie is decided by the key.
fn hold(place: &mut Option<Held>, wanted: Ordering, position: &J, key: &str, value: &J) -> Result<(), Refusal> {
    let is_ahead = match place {
        None => true,
        // Python has no order between positions of two kinds either.
        Some(held) => {
            let order = compare(position, &held.position).ok_or_else(|| back(CollectionShape))?;
            order.then_with(|| key.cmp(&held.key)) == wanted
        }
    };
    if is_ahead {
        *place = Some(Held { position: position.clone(), key: key.to_owned(), value: value.clone() });
    }
    Ok(())
}

/// The state of one field in one bucket (`buckets.Accumulator`).
#[derive(Clone, Default)]
pub struct Accumulator {
    count: i64,
    numbers: i64,
    ints: Wide,
    scaled: Wide,
    floats: i64,
    low: Option<Held>,
    high: Option<Held>,
    last: Option<Held>,
}

impl Accumulator {
    pub fn read(state: &J) -> Option<Accumulator> {
        let J::Arr(parts) = state else { return None };
        let [J::Int(count), J::Int(numbers), ints, scaled, J::Int(floats), low, high, last] = parts.as_slice() else {
            return None;
        };
        Some(Accumulator {
            count: *count, numbers: *numbers, ints: Wide::read(ints)?, scaled: Wide::read(scaled)?, floats: *floats,
            low: Held::read(low)?, high: Held::read(high)?, last: Held::read(last)?,
        })
    }

    /// None for a sum that Python would not write.
    pub fn state(&self) -> Option<J> {
        let held = |held: &Option<Held>| held.as_ref().map_or(J::Null, Held::json);
        Some(J::Arr(vec![
            J::Int(self.count), J::Int(self.numbers), self.ints.json()?, self.scaled.json()?, J::Int(self.floats),
            held(&self.low), held(&self.high), held(&self.last),
        ]))
    }

    /// Count a present value in, or out with a `sign` of -1.
    fn count(&mut self, value: &J, sign: i64) {
        let signed = |number: Wide| if sign < 0 { number.negated() } else { number };
        self.count += sign;
        if let J::Float(value) = value {
            self.numbers += sign;
            self.floats += sign;
            self.scaled = self.scaled.plus(&signed(Wide::scaled(*value)));
        } else if let Some(whole) = Wide::read(value) {
            self.numbers += sign;
            self.ints = self.ints.plus(&signed(whole));
        }
    }

    /// Take a value in. `has_extremes` says that the field keeps its least, its greatest or its latest value.
    pub fn add(&mut self, value: &J, kind: Kind, key: &str, order: i64, has_extremes: bool) -> Result<(), Refusal> {
        if *value == J::Null {
            return Ok(());
        }
        self.count(value, 1);
        if has_extremes { self.extreme(value, kind, key, order) } else { Ok(()) }
    }

    /// Consider a value for the least, the greatest and the latest alone.
    pub fn extreme(&mut self, value: &J, kind: Kind, key: &str, order: i64) -> Result<(), Refusal> {
        if let Some(position) = rank(value, kind) {
            hold(&mut self.low, Ordering::Less, &position, key, value)?;
            hold(&mut self.high, Ordering::Greater, &position, key, value)?;
        }
        hold(&mut self.last, Ordering::Greater, &J::Int(order), key, value)
    }

    /// Take a value out. Whether it was held, so that the bucket has to be read again.
    pub fn remove(&mut self, value: &J, kind: Kind, key: &str, order: i64) -> bool {
        if *value == J::Null {
            return false;
        }
        self.count(value, -1);
        let is_held = |place: &Option<Held>, position: &J| place.as_ref().is_some_and(|held| held.is(position, key));
        let ranked = rank(value, kind).is_some_and(|position| is_held(&self.low, &position) || is_held(&self.high, &position));
        ranked || is_held(&self.last, &J::Int(order))
    }

    pub fn clear_extremes(&mut self) {
        (self.low, self.high, self.last) = (None, None, None);
    }
}

/// The span of days that one bucket holds.
#[derive(Clone, Copy, PartialEq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Bucket {
    Day,
    Week,
}

impl Bucket {
    /// `buckets.bucket_key`: the first day of the bucket that holds `day`.
    fn key(self, day: Day) -> Option<String> {
        let ordinal = day.ordinal();
        // The first day of the calendar is a Monday.
        let first = if self == Bucket::Week { ordinal - (ordinal - 1) % 7 } else { ordinal };
        Day::from_ordinal(first).map(Day::iso)
    }
}

/// What the time field of a definition holds.
#[derive(Clone, Copy, PartialEq, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Time {
    Instant,
    Date,
}

/// Where a row says on which day it lies (`buckets.Basis`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Basis {
    field: String,
    kind: Time,
    offset: Option<String>,
}

/// The value of a field, none where the row lacks it or holds a null.
pub fn present<'a>(values: &'a [(String, J)], name: &str) -> Option<&'a J> {
    values.iter().find(|(field, _)| field == name).map(|(_, value)| value).filter(|value| **value != J::Null)
}

/// `buckets.offset_minutes`: the minutes of a numeric offset. `-00:00` says that the offset is not known.
fn offset(text: &str) -> Option<i64> {
    calendar::offset_minutes(text).filter(|_| text != "Z" && text != "-00:00")
}

impl Basis {
    /// The bucket of a row and its place in time, or none for a row that says no day of its own.
    pub fn locate(&self, values: &[(String, J)], bucket: Bucket) -> Result<Option<(String, i64)>, Refusal> {
        require(self.kind == Time::Instant || self.offset.is_none(), CollectionShape)?;
        let Some(J::Str(text)) = present(values, &self.field) else { return Ok(None) };
        let located = match self.kind {
            // Another spelling of a day counts only at the length of the usual one.
            Time::Date => iso_date(text).filter(|_| text.len() == 10).map(|day| Ok((day, day.ordinal()))),
            Time::Instant => self.instant(text, values),
        };
        let Some((day, order)) = located.transpose()? else { return Ok(None) };
        Ok(Some((bucket.key(day).ok_or_else(|| back(ArgsUnported))?, order)))
    }

    fn instant(&self, text: &str, values: &[(String, J)]) -> Option<Result<(Day, i64), Refusal>> {
        let order = instant_order(text)?;
        let written = iso_date(text.get(..10)?)?;
        let own = if text.ends_with('Z') { Some(0) } else { offset(text.get(text.len() - 6..)?) };
        let minutes = match self.offset.as_deref().and_then(|name| present(values, name)) {
            Some(J::Str(supplied)) => offset(supplied),
            Some(_) => None,
            // Such an instant waits for the field that says where it was.
            None if self.offset.is_some() && text.ends_with('Z') => None,
            None => own,
        }?;
        if Some(minutes) == own {
            return Some(Ok((written, order)));
        }
        let local = (calendar::instant(text)? + minutes * 60_000_000).div_euclid(MICROSECONDS_PER_DAY) + 1;
        // Python fails on a day outside its calendar.
        Some(Day::from_ordinal(local).map(|day| (day, order)).ok_or_else(|| back(ArgsUnported)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn wide(text: &str) -> Wide {
        Wide::read(&J::parse(text, false).unwrap()).unwrap()
    }

    fn text(value: &Wide) -> String {
        let Some(J::Big(digits)) = value.json() else { panic!("an integer") };
        digits
    }

    /// Catches a lost carry, a lost sign and a zero that keeps one: each would change a stored sum for ever.
    #[test]
    fn a_wide_integer_adds_and_reads_back_exactly() {
        for number in ["0", "-1", "4294967296", "-18446744073709551616", "1000000000", "999999999999999999000000000"] {
            assert_eq!(text(&wide(number)), number);
        }
        let sums = [
            ("4294967295", "1", "4294967296"), ("18446744073709551616", "-1", "18446744073709551615"),
            ("-5", "5", "0"), ("-5", "3", "-2"), ("3", "-5", "-2"), ("-4294967295", "-1", "-4294967296"),
        ];
        for (left, right, sum) in sums {
            assert_eq!(text(&wide(left).plus(&wide(right))), sum, "{left} + {right}");
        }
        assert_eq!(text(&Wide::scaled(5e-324)), "1");
        assert_eq!(text(&Wide::scaled(-0.0)), "0");
        assert!(Wide::scaled(1.0) == wide("1").shifted(SCALE));
        assert!(Wide::scaled(-1.5).plus(&Wide::scaled(-1.5)) == wide("-3").shifted(SCALE));
        assert!(Wide::scaled(f64::MAX).plus(&Wide::scaled(f64::MIN)) == Wide::default());
    }

    /// Catches an order that rounds an integer to a double. The keys are those of Python's `scalars.scalar_key`.
    #[test]
    fn numbers_of_two_types_are_ordered_by_their_exact_value() {
        let order = |left: &str, right: &str| compare(&J::parse(left, false).unwrap(), &J::parse(right, false).unwrap());
        assert_eq!(order("9007199254740993", "9007199254740992.0"), Some(Ordering::Greater));
        assert_eq!(order("-9007199254740993", "-9007199254740992.0"), Some(Ordering::Less));
        assert_eq!(order("9223372036854775808", "9.223372036854775808e18"), Some(Ordering::Equal));
        assert_eq!(order("0", "-0.0"), Some(Ordering::Equal));
        assert_eq!(order("1", "\"1\""), None);
        let key = |text: &str| number_key(&J::parse(text, false).unwrap()).unwrap();
        assert_eq!(key("0.0"), "01");
        assert_eq!(key("120"), "028000000000000002020300");
        assert_eq!(key("-0.5"), "008000000000000000f9ff");
    }
}
