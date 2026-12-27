//! The day of a front matter value (`audit._parse_fm_date`, `temporal.parse`).

use crate::calendar::{self, Day, MICROSECONDS_PER_DAY};
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::yaml::Y;

/// The day that a value states, in UTC for a time with a zone. None for a value that states none.
pub fn day_of(value: Option<&Y>) -> Result<Option<Day>, Reason> {
    match value {
        Some(Y::Time(text)) => match text.split_once('T') {
            None => calendar::iso_date(text).map(Some).ok_or(Reason::PageUnported),
            Some((day, time)) if !time.contains(['Z', '+', '-']) => {
                calendar::iso_date(day).map(Some).ok_or(Reason::PageUnported)
            }
            // Python fails on a time whose day in UTC is outside its calendar.
            Some(_) => {
                let at = calendar::instant(text).ok_or(Reason::PageUnported)?;
                Day::from_ordinal(at / MICROSECONDS_PER_DAY + 1).map(Some).ok_or(Reason::PageUnported)
            }
        },
        Some(Y::Str(text)) => written(py_strip(text)),
        _ => Ok(None),
    }
}

/// `date.fromisoformat`, else `datetime.fromisoformat`. Refuses a time that not every supported Python reads alike.
fn written(text: &str) -> Result<Option<Day>, Reason> {
    if let Some(day) = calendar::iso_date(text) {
        return Ok(Some(day));
    }
    // A time starts with a day in one of its spellings.
    let starts = |length| text.get(..length).and_then(calendar::iso_date).is_some();
    if ![7, 8, 10].into_iter().any(starts) {
        return Ok(None);
    }
    if calendar::is_iso_datetime(text) != Some(true) {
        return Err(Reason::PageUnported);
    }
    let (day, time) = text.split_once(['T', ' ']).ok_or(Reason::PageUnported)?;
    let day = calendar::iso_date(day).ok_or(Reason::PageUnported)?;
    let (clock, zone) = time.split_at(time.find(['Z', '+', '-']).unwrap_or(time.len()));
    let offset = match zone {
        "" | "Z" => 0,
        _ => seconds(&zone[1..]) * if zone.starts_with('-') { -1 } else { 1 },
    };
    let clock = clock.split(['.', ',']).next().unwrap_or_default();
    let shift = (seconds(clock) - offset).div_euclid(86_400);
    Day::from_ordinal(day.ordinal() + shift).map(Some).ok_or(Reason::PageUnported)
}

/// The seconds of `HH`, `HH:MM` or `HH:MM:SS`, with its colons or without, which `is_iso_datetime` has checked.
pub fn seconds(clock: &str) -> i64 {
    let digits: Vec<i64> = clock.bytes().filter(u8::is_ascii_digit).map(|digit| i64::from(digit - b'0')).collect();
    digits.chunks(2).zip([3600, 60, 1]).map(|(pair, unit)| pair.iter().fold(0, |sum, digit| sum * 10 + digit) * unit).sum()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn day(value: Y) -> Result<Option<String>, Reason> {
        day_of(Some(&value)).map(|day| day.map(Day::iso))
    }

    /// The expected days are Python's. A zone that is dropped moves a due date by one day.
    #[test]
    fn a_time_with_a_zone_gives_its_day_in_utc() {
        let on = |day: &str| Ok(Some(day.to_owned()));
        for (text, expected) in [
            ("2026-03-01T23:30:00-01:00", "2026-03-02"),
            ("2026-03-01T00:30:00+01:00", "2026-02-28"),
            ("2026-03-01T23:30:00Z", "2026-03-01"),
            ("2026-03-01T23:30:00", "2026-03-01"),
        ] {
            assert_eq!(day(Y::Time(text.into())), on(expected), "{text}");
            assert_eq!(day(Y::Str(format!(" {} ", text.replace('T', " ")))), on(expected), "{text}");
        }
        assert_eq!(day(Y::Str("20260301T2330-0100".into())), on("2026-03-02"));
        assert_eq!(day(Y::Str("2026-W09-7".into())), on("2026-03-01"));
        assert_eq!(day(Y::Str("2026-03-01T00+0030".into())), on("2026-02-28"));
    }

    #[test]
    fn a_value_that_states_no_day_gives_none_and_a_doubtful_one_refuses() {
        for text in ["", "soon", "2026", "2026-03", "2026-3-1", "2026-02-30", "\u{663}026-03-01"] {
            assert_eq!(day(Y::Str(text.into())), Ok(None), "{text}");
        }
        assert_eq!(day(Y::Int(20260301)), Ok(None));
        for text in ["2026-03-01T24:00", "2026-03-01x10:00", "0001-01-01T00:00+01:00"] {
            assert_eq!(day(Y::Str(text.into())), Err(Reason::PageUnported), "{text}");
        }
        assert_eq!(day(Y::Time("0001-01-01T00:00:00+01:00".into())), Err(Reason::PageUnported));
    }
}
