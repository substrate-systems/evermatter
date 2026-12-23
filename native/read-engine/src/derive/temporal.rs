//! Days and instants: `datetime.date`, `datetime.datetime` and the readings of `evermatter.temporal`.

use super::unicode::strip;
use super::value::V;
use super::{Derived, Refusal};

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Date {
    pub year: i32,
    pub month: u32,
    pub day: u32,
}

/// An instant as Python holds it: a wall clock, microseconds, and the zone's offset when it states one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DateTime {
    pub date: Date,
    /// Seconds of the day.
    pub seconds: u32,
    pub micros: u32,
    /// Offset from UTC in seconds; None for a naive value.
    pub offset: Option<i32>,
}

/// `temporal.Moment`: a day, and the instant in UTC when the value states one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Moment {
    pub day: Date,
    pub instant: Option<DateTime>,
}

fn days_in(year: i32, month: u32) -> u32 {
    match month {
        2 if year % 4 == 0 && (year % 100 != 0 || year % 400 == 0) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    }
}

fn digits(text: &str) -> Option<u32> {
    (!text.is_empty() && text.bytes().all(|b| b.is_ascii_digit())).then(|| text.parse().ok()).flatten()
}

impl Date {
    pub fn new(year: i32, month: u32, day: u32) -> Option<Date> {
        ((1..=9999).contains(&year) && (1..=12).contains(&month) && (1..=days_in(year, month)).contains(&day))
            .then_some(Date { year, month, day })
    }

    /// `YYYY-MM-DD` alone.
    pub fn parse(text: &str) -> Option<Date> {
        let b = text.as_bytes();
        if b.len() != 10 || b[4] != b'-' || b[7] != b'-' || !text.is_ascii() {
            return None;
        }
        Date::new(digits(&text[..4])? as i32, digits(&text[5..7])?, digits(&text[8..])?)
    }

    pub fn iso(&self) -> String {
        format!("{:04}-{:02}-{:02}", self.year, self.month, self.day)
    }

    /// Days since 1970-01-01, by the civil calendar.
    fn epoch(&self) -> i64 {
        let y = self.year as i64 - (self.month <= 2) as i64;
        let era = y.div_euclid(400);
        let yoe = y.rem_euclid(400);
        let doy = (153 * ((self.month as i64 + 9) % 12) + 2) / 5 + self.day as i64 - 1;
        era * 146097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719468
    }

    fn from_epoch(days: i64) -> Date {
        let z = days + 719468;
        let era = z.div_euclid(146097);
        let doe = z.rem_euclid(146097);
        let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
        let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
        let mp = (5 * doy + 2) / 153;
        let month = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
        let year = (yoe + era * 400 + (month <= 2) as i64) as i32;
        Date { year, month, day: (doy - (153 * mp + 2) / 5 + 1) as u32 }
    }
}

impl DateTime {
    /// The instant `ns` nanoseconds after the epoch, to the microsecond as Python's clock gives it, in UTC.
    pub fn at(ns: i64) -> DateTime {
        let micros = ns.div_euclid(1_000);
        let seconds = micros.div_euclid(1_000_000);
        DateTime {
            date: Date::from_epoch(seconds.div_euclid(86_400)),
            seconds: seconds.rem_euclid(86_400) as u32,
            micros: micros.rem_euclid(1_000_000) as u32,
            offset: Some(0),
        }
    }

    /// The ISO text that `yaml.rs` renders a timestamp as: `T` between day and time, `Z` for a zero offset.
    pub fn parse(text: &str) -> Option<DateTime> {
        let date = Date::parse(text.get(..10)?)?;
        clock(date, text.get(11..)?)
    }

    /// `datetime.isoformat(separator)`.
    pub fn iso(&self, separator: char) -> String {
        let s = self.seconds;
        let mut out = format!("{}{separator}{:02}:{:02}:{:02}", self.date.iso(), s / 3600, s / 60 % 60, s % 60);
        if self.micros != 0 {
            out.push_str(&format!(".{:06}", self.micros));
        }
        if let Some(offset) = self.offset {
            let (sign, offset) = if offset < 0 { ('-', -offset) } else { ('+', offset) };
            out.push_str(&format!("{sign}{:02}:{:02}", offset / 3600, offset / 60 % 60));
            if offset % 60 != 0 {
                out.push_str(&format!(":{:02}", offset % 60));
            }
        }
        out
    }

    /// The instant in UTC to the second; a naive value is read as UTC.
    pub fn utc(&self) -> Derived<DateTime> {
        let total = self.date.epoch() * 86400 + self.seconds as i64 - self.offset.unwrap_or(0) as i64;
        let date = Date::from_epoch(total.div_euclid(86400));
        // Python raises `OverflowError` past its calendar.
        if !(1..=9999).contains(&date.year) {
            return Err(Refusal("instant outside the calendar"));
        }
        Ok(DateTime { date, seconds: total.rem_euclid(86400) as u32, micros: 0, offset: Some(0) })
    }
}

/// `temporal.stamp`.
pub fn stamp(moment: &Moment) -> String {
    match &moment.instant {
        Some(instant) => instant.iso('T').replace("+00:00", "Z"),
        None => moment.day.iso(),
    }
}

/// `temporal.parse`: a day or an instant, settled to UTC; None for a value that states neither.
pub fn parse(value: Option<&V>) -> Derived<Option<Moment>> {
    let settle = |moment: DateTime| {
        let utc = moment.utc()?;
        Ok(Some(Moment { day: utc.date, instant: Some(utc) }))
    };
    match value {
        Some(V::DateTime(moment)) => settle(*moment),
        Some(V::Date(day)) => Ok(Some(Moment { day: *day, instant: None })),
        Some(V::Str(text)) => {
            let text = strip(text);
            if text.is_empty() {
                return Ok(None);
            }
            match read_iso(text)? {
                Some(Iso::Day(day)) => Ok(Some(Moment { day, instant: None })),
                Some(Iso::Instant(moment)) => settle(moment),
                None => Ok(None),
            }
        }
        _ => Ok(None),
    }
}

pub enum Iso {
    Day(Date),
    Instant(DateTime),
}

/// `date.fromisoformat`, then `datetime.fromisoformat`. The other forms that Python also reads are refused rather than
/// ported: no answer here means that Python has none either.
pub fn read_iso(text: &str) -> Derived<Option<Iso>> {
    if !text.starts_with(|c: char| c.is_ascii_digit()) {
        return Ok(None);
    }
    let b = text.as_bytes();
    if b.len() >= 7 && b[..4].iter().all(u8::is_ascii_digit) {
        let compact = b[4..].iter().take(4).filter(|b| b.is_ascii_digit()).count() == 4 && b.len() >= 8;
        if b[4] == b'W' || (b[4] == b'-' && b[5] == b'W') || compact {
            return Err(Refusal("compact iso date"));
        }
    }
    let Some((day, rest)) = text.split_at_checked(10).and_then(|(day, rest)| Some((Date::parse(day)?, rest))) else {
        return Ok(None);
    };
    // Any one character may stand between the day and the time.
    let mut time = rest.chars();
    if time.next().is_none() {
        return Ok(Some(Iso::Day(day)));
    }
    let time = time.as_str();
    match clock(day, time) {
        Some(moment) => Ok(Some(Iso::Instant(moment))),
        // Python takes a mark or a space before the offset, and an hour of 24. Each time that it reads starts so.
        None if time.len() > 1 && time.bytes().take(2).all(|b| b.is_ascii_digit()) => Err(Refusal("an unusual iso time")),
        None => Ok(None),
    }
}

/// `HH[:MM[:SS[.ffffff]]]` and a `Z` or `+HH:MM[:SS]` offset. None for every other form.
fn clock(date: Date, text: &str) -> Option<DateTime> {
    let (time, zone) = text.split_at(text.find(['Z', '+', '-']).unwrap_or(text.len()));
    let (seconds, micros) = hours(time)?;
    let offset = match zone {
        "" => None,
        "Z" => Some(0),
        zone => {
            let (sign, zone) = zone.split_at(1);
            let (offset, 0) = hours(zone).filter(|_| sign != "Z")? else { return None };
            Some(if sign == "-" { -(offset as i32) } else { offset as i32 })
        }
    };
    Some(DateTime { date, seconds, micros, offset })
}

/// The seconds of the day and the microseconds of a time of two digits to a part.
fn hours(text: &str) -> Option<(u32, u32)> {
    let (whole, fraction) = text.split_once(['.', ',']).map_or((text, None), |(whole, part)| (whole, Some(part)));
    let parts: Vec<&str> = whole.split(':').collect();
    if parts.len() > 3 || parts.iter().any(|part| part.len() != 2) || (fraction.is_some() && parts.len() != 3) {
        return None;
    }
    let mut numbers = [0u32; 3];
    for (slot, part) in numbers.iter_mut().zip(&parts) {
        *slot = digits(part)?;
    }
    let micros = match fraction {
        None => 0,
        Some(part) if part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()) => return None,
        Some(part) => format!("{part:0<6}")[..6].parse().ok()?,
    };
    let [hour, minute, second] = numbers;
    (hour <= 23 && minute <= 59 && second <= 59).then_some((hour * 3600 + minute * 60 + second, micros))
}
