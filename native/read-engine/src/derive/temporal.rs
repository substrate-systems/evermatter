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
        clock(date, text.get(11..)?).ok().flatten()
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

/// `date.fromisoformat`, then `datetime.fromisoformat`. The compact and week forms that Python also reads are
/// refused rather than ported, and so is a day with anything behind it that `clock` does not read: Python takes any
/// one character between the day and the time, and any one before the offset.
pub fn read_iso(text: &str) -> Derived<Option<Iso>> {
    let b = text.as_bytes();
    if b.len() < 7 || !b[..4].iter().all(u8::is_ascii_digit) {
        return Ok(None);
    }
    let compact = b[4..].iter().take(4).filter(|b| b.is_ascii_digit()).count() == 4 && b.len() >= 8;
    if b[4] == b'W' || (b[4] == b'-' && b[5] == b'W') || compact {
        return Err(Refusal("compact iso date"));
    }
    if let Some(date) = Date::parse(text) {
        return Ok(Some(Iso::Day(date)));
    }
    let Some(day) = text.get(..10).and_then(Date::parse) else { return Ok(None) };
    let moment = text.get(11..).map(|rest| clock(day, rest)).transpose()?.flatten();
    moment.map(|moment| Some(Iso::Instant(moment))).ok_or(Refusal("iso time"))
}

/// The time part of `datetime.fromisoformat`: `HH[:MM[:SS[.ffffff]]]` and a `Z` or `+HH:MM[:SS]` offset.
fn clock(date: Date, text: &str) -> Derived<Option<DateTime>> {
    let zone = text.find(['Z', '+', '-']).unwrap_or(text.len());
    let (time, zone) = text.split_at(zone);
    let Some((seconds, micros)) = hours(time)? else { return Ok(None) };
    let offset = match zone.as_bytes().first() {
        None => None,
        Some(b'Z') if zone.len() == 1 => Some(0),
        Some(b'Z') => return Ok(None),
        Some(sign) => {
            let Some((offset, 0)) = hours(&zone[1..])? else { return Ok(None) };
            Some(if *sign == b'-' { -(offset as i32) } else { offset as i32 })
        }
    };
    Ok(Some(DateTime { date, seconds, micros, offset }))
}

fn hours(text: &str) -> Derived<Option<(u32, u32)>> {
    let (whole, fraction) = match text.find(['.', ',']) {
        Some(at) => (&text[..at], Some(&text[at + 1..])),
        None => (text, None),
    };
    if whole.len() > 2 && whole.bytes().all(|b| b.is_ascii_digit()) {
        return Err(Refusal("compact iso time"));
    }
    let parts: Vec<&str> = whole.split(':').collect();
    if parts.len() > 3 || parts.iter().any(|part| part.len() != 2) || (fraction.is_some() && parts.len() != 3) {
        return Ok(None);
    }
    let mut numbers = [0u32; 3];
    for (slot, part) in numbers.iter_mut().zip(&parts) {
        match digits(part) {
            Some(number) => *slot = number,
            None => return Ok(None),
        }
    }
    let micros = match fraction {
        None => 0,
        Some(fraction) if !fraction.is_empty() && fraction.bytes().all(|b| b.is_ascii_digit()) => {
            format!("{fraction:0<6}")[..6].parse().map_err(|_| Refusal("iso fraction"))?
        }
        Some(_) => return Ok(None),
    };
    let [hour, minute, second] = numbers;
    if hour == 24 {
        return Err(Refusal("hour 24"));
    }
    if hour > 23 || minute > 59 || second > 59 {
        return Ok(None);
    }
    Ok(Some((hour * 3600 + minute * 60 + second, micros)))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a time that stays the text which a person wrote, where Python reads a moment.
    #[test]
    fn a_day_with_something_unread_behind_it_goes_back_to_python() {
        for unread in [
            "2026-10-24 09:30:05 +0200",
            "2026-10-24 09:30:05+0200",
            "2026-10-24 09:30 +02:00",
            "2026-10-24T09:30x+02:00",
            "2026-10-24T09:30é+02:00",
            "2026-10-24é09:30",
            "2026-10-24T09:30:05+02:00:00.000001",
            "2026-10-24 noon",
            "2026-10-24x",
            "20261024é09",
            "2026-10-24 09:30:05, approx – later",
            "2026-10-24T09:30:05,1234567–02:00",
        ] {
            assert!(read_iso(unread).is_err(), "{unread}");
        }
        for text in ["", "noon", "24 October 2026", "2026-10", "2026-2-3", "2026-02-30 09:30", "über Nacht"] {
            assert!(matches!(read_iso(text), Ok(None)), "{text}");
        }
        assert!(matches!(read_iso("2026-10-24"), Ok(Some(Iso::Day(_)))));
        for moment in ["2026-10-24 09:30:05+02:00", "2026-10-24T09:30Z", "2026-10-24x09:30-02:00"] {
            assert!(matches!(read_iso(moment), Ok(Some(Iso::Instant(_)))), "{moment}");
        }
    }
}
