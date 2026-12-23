//! When something happened, as `temporal.parse` reads it and `temporal.sort_key` orders it.

use crate::protocol::Reason;
use crate::search::query::space;
use crate::search::rank::calendar_day;

/// A day and, when the text names one, its instant in seconds. A bare day sorts before every instant of its day.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Moment {
    day: i64,
    instant: Option<i64>,
}

impl Moment {
    /// None for text that names no moment. Refuses an ISO spelling that Python reads and this port does not.
    pub fn parse(text: &str) -> Result<Option<Moment>, Reason> {
        let text = text.trim_matches(space);
        if !text.starts_with(|c: char| c.is_ascii_digit()) {
            return Ok(None);
        }
        let shaped = text.get(..10).is_some_and(|day| {
            day.bytes().enumerate().all(|(at, c)| if matches!(at, 4 | 7) { c == b'-' } else { c.is_ascii_digit() })
        });
        if !shaped {
            return Err(Reason::PageUnported);
        }
        let Some((year, month, day)) = calendar_day(&text[..10]) else {
            return Ok(None);
        };
        let day = days(year, month, day);
        if text.len() == 10 {
            return Ok(Some(Moment { day, instant: None }));
        }
        let seconds = clock(&text[10..]).ok_or(Reason::PageUnported)?;
        let instant = day * 86_400 + seconds;
        Ok(Some(Moment { day: instant.div_euclid(86_400), instant: Some(instant) }))
    }
}

/// The seconds after midnight UTC of `THH:MM[:SS[.fff]][Z|+HH:MM]`. Text without a zone is UTC.
fn clock(text: &str) -> Option<i64> {
    let rest = text.strip_prefix(['T', ' '])?;
    let (hours, rest) = number(rest, 24)?;
    let (minutes, mut rest) = number(rest.strip_prefix(':')?, 60)?;
    let mut total = hours * 3_600 + minutes * 60;
    if let Some(after) = rest.strip_prefix(':') {
        let (seconds, after) = number(after, 60)?;
        total += seconds;
        rest = after;
        if let Some(fraction) = rest.strip_prefix('.') {
            let digits = fraction.bytes().take_while(u8::is_ascii_digit).count();
            if digits == 0 {
                return None;
            }
            rest = &fraction[digits..];
        }
    }
    if rest.is_empty() || rest == "Z" {
        return Some(total);
    }
    let sign = if rest.starts_with('+') { 1 } else { -1 };
    let (hours, rest) = number(rest.strip_prefix(['+', '-'])?, 24)?;
    let (minutes, rest) = number(rest.strip_prefix(':')?, 60)?;
    rest.is_empty().then_some(total - sign * (hours * 3_600 + minutes * 60))
}

/// Two digits below `limit`, and the text after them.
fn number(text: &str, limit: i64) -> Option<(i64, &str)> {
    let digits = text.get(..2).filter(|digits| digits.bytes().all(|c| c.is_ascii_digit()))?;
    let value = digits.parse().ok()?;
    (value < limit).then_some((value, &text[2..]))
}

/// Days since 1970-01-01 in the calendar that Python's `date` uses.
fn days(year: u32, month: u32, day: u32) -> i64 {
    let (year, month, day) = (i64::from(year), i64::from(month), i64::from(day));
    let year = if month <= 2 { year - 1 } else { year };
    let era = year.div_euclid(400);
    let of_era = year - era * 400;
    let of_year = (153 * (if month > 2 { month - 3 } else { month + 9 }) + 2) / 5 + day - 1;
    era * 146_097 + of_era * 365 + of_era / 4 - of_era / 100 + of_year - 719_468
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(text: &str) -> Option<Moment> {
        Moment::parse(text).unwrap()
    }

    #[test]
    fn moments_order_as_python_orders_them() {
        // `temporal.sort_key`: the day, then whether there is an instant, then the instant.
        assert_eq!(read("1970-01-02"), Some(Moment { day: 1, instant: None }));
        assert!(read("2026-12-22") < read("2026-12-22T00:00:00Z"));
        assert!(read("2026-12-22T00:00:00Z") < read("2026-12-23"));
        assert_eq!(read("2026-12-22T01:30:05.75+02:00"), read("2026-12-21T23:30:05Z"));
        assert_eq!(read("2026-12-22 10:00"), read("2026-12-22T10:00:00"));
        assert!(read("") < read("0001-01-01"));
        assert_eq!(read("soon"), None);
        assert_eq!(read("2026-13-01"), None);
        assert!(Moment::parse("20261222").is_err());
        assert!(Moment::parse("2026-12-22T24:00").is_err());
    }
}
