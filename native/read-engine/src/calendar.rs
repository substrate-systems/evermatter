//! The calendar rules of the store's date and instant cells: Python's proleptic Gregorian ordinals
//! (`date.toordinal`), `date.fromisoformat`, and the typed-v1 instant grammar (`scalars.parse_instant`).

use std::time::Duration;

pub const MICROSECONDS_PER_DAY: i64 = 86_400 * 1_000_000;
/// `date.max.toordinal()`.
const LAST_ORDINAL: i64 = 3_652_059;
/// The first coordinate past the calendar, in microseconds since 0001-01-01T00:00:00 UTC.
pub const COORDINATE_LIMIT: i64 = LAST_ORDINAL * MICROSECONDS_PER_DAY;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Day {
    pub year: i64,
    pub month: i64,
    pub day: i64,
}

pub fn leap(year: i64) -> bool {
    year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)
}

fn month_length(year: i64, month: i64) -> i64 {
    match month {
        2 if leap(year) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    }
}

impl Day {
    pub fn new(year: i64, month: i64, day: i64) -> Option<Day> {
        ((1..=9999).contains(&year)
            && (1..=12).contains(&month)
            && (1..=month_length(year, month)).contains(&day))
        .then_some(Day { year, month, day })
    }

    pub fn ordinal(self) -> i64 {
        let before = self.year - 1;
        let months: i64 = (1..self.month)
            .map(|month| month_length(self.year, month))
            .sum();
        before * 365 + before / 4 - before / 100 + before / 400 + months + self.day
    }

    pub fn from_ordinal(ordinal: i64) -> Option<Day> {
        if !(1..=LAST_ORDINAL).contains(&ordinal) {
            return None;
        }
        let days = ordinal - 1;
        let (cycles, rest) = (days / 146_097, days % 146_097);
        let centuries = (rest / 36_524).min(3);
        let rest = rest - centuries * 36_524;
        let (fours, rest) = (rest / 1_461, rest % 1_461);
        let years = (rest / 365).min(3);
        let mut day = rest - years * 365 + 1;
        let year = cycles * 400 + centuries * 100 + fours * 4 + years + 1;
        let mut month = 1;
        while day > month_length(year, month) {
            day -= month_length(year, month);
            month += 1;
        }
        Some(Day { year, month, day })
    }

    pub fn iso(self) -> String {
        format!("{:04}-{:02}-{:02}", self.year, self.month, self.day)
    }
}

/// `datetime.isoformat` of an instant in UTC, with `Z` for its offset. It names no part of a second for a whole one.
pub fn utc_iso(since_epoch: Duration) -> Option<String> {
    /// `date(1970, 1, 1).toordinal()`.
    const UNIX_EPOCH: i64 = 719_163;
    let (days, clock) = (since_epoch.as_secs() / 86_400, since_epoch.as_secs() % 86_400);
    let day = Day::from_ordinal(UNIX_EPOCH + i64::try_from(days).ok()?)?;
    let fraction = match since_epoch.subsec_micros() {
        0 => String::new(),
        micros => format!(".{micros:06}"),
    };
    Some(format!("{}T{:02}:{:02}:{:02}{fraction}Z", day.iso(), clock / 3600, clock / 60 % 60, clock % 60))
}

/// `count` ASCII digits at `at`.
fn digits(text: &[u8], at: usize, count: usize) -> Option<i64> {
    let found = text.get(at..at + count)?;
    found.iter().try_fold(0, |value, byte| {
        byte.is_ascii_digit()
            .then(|| value * 10 + i64::from(byte - b'0'))
    })
}

/// `YYYY-MM-DD` and nothing else.
fn extended_date(text: &[u8]) -> Option<Day> {
    if text.len() != 10 || text[4] != b'-' || text[7] != b'-' {
        return None;
    }
    Day::new(
        digits(text, 0, 4)?,
        digits(text, 5, 2)?,
        digits(text, 8, 2)?,
    )
}

/// The day of an ISO week date (`_isoweek_to_gregorian`).
fn week_day(year: i64, week: i64, weekday: i64) -> Option<Day> {
    let first = Day::new(year, 1, 1)?.ordinal();
    // Monday is 0, as `date.weekday` counts.
    let first_weekday = (first + 6) % 7;
    let long = first_weekday == 3 || (first_weekday == 2 && leap(year));
    if !(1..=52 + i64::from(long)).contains(&week) || !(1..=7).contains(&weekday) {
        return None;
    }
    let monday = first - first_weekday + if first_weekday > 3 { 7 } else { 0 };
    Day::from_ordinal(monday + (week - 1) * 7 + weekday - 1)
}

/// `date.fromisoformat`: the extended, basic and week spellings.
pub fn iso_date(text: &str) -> Option<Day> {
    let text = text.as_bytes();
    match text.len() {
        10 if text[5] != b'W' => extended_date(text),
        8 if text[4].is_ascii_digit() => Day::new(
            digits(text, 0, 4)?,
            digits(text, 4, 2)?,
            digits(text, 6, 2)?,
        ),
        7 | 8 if text[4] == b'W' => {
            let weekday = if text.len() == 8 {
                digits(text, 7, 1)?
            } else {
                1
            };
            week_day(digits(text, 0, 4)?, digits(text, 5, 2)?, weekday)
        }
        8 | 10 if text[4] == b'-' && text[5] == b'W' => {
            let weekday = match text.len() {
                10 if text[8] == b'-' => digits(text, 9, 1)?,
                10 => return None,
                _ => 1,
            };
            week_day(digits(text, 0, 4)?, digits(text, 6, 2)?, weekday)
        }
        _ => None,
    }
}

/// Minutes east of UTC for a typed-v1 offset: `Z` or `±HH:MM` (`scalars.offset_minutes`).
pub fn offset_minutes(text: &str) -> Option<i64> {
    let text = text.as_bytes();
    if text == b"Z" {
        return Some(0);
    }
    if text.len() != 6 || !matches!(text[0], b'+' | b'-') || text[3] != b':' {
        return None;
    }
    let (hours, minutes) = (digits(text, 1, 2)?, digits(text, 4, 2)?);
    if hours > 23 || minutes > 59 {
        return None;
    }
    let total = hours * 60 + minutes;
    Some(if text[0] == b'-' { -total } else { total })
}

/// `HH:MM:SS` as microseconds of the day.
fn clock(text: &[u8]) -> Option<i64> {
    if text.len() != 8 || text[2] != b':' || text[5] != b':' {
        return None;
    }
    let (hours, minutes, seconds) = (
        digits(text, 0, 2)?,
        digits(text, 3, 2)?,
        digits(text, 6, 2)?,
    );
    (hours < 24 && minutes < 60 && seconds < 60)
        .then_some(((hours * 60 + minutes) * 60 + seconds) * 1_000_000)
}

/// The length of the run of ASCII digits at the start of `text`.
fn digit_run(text: &[u8]) -> usize {
    text.iter().take_while(|byte| byte.is_ascii_digit()).count()
}

/// Microseconds since 0001-01-01T00:00:00 UTC of a typed-v1 instant, or none where the grammar, the
/// precision or the calendar refuses it (`scalars.parse_instant`).
pub fn instant(text: &str) -> Option<i64> {
    let bytes = text.as_bytes();
    if bytes.len() < 20 || !matches!(bytes[10], b'T' | b't' | b' ') {
        return None;
    }
    let day = extended_date(&bytes[..10])?;
    let time = clock(&bytes[11..19])?;
    let mut at = 19;
    let mut micros = 0;
    if matches!(bytes[at], b'.' | b',') {
        let run = digit_run(&bytes[at + 1..]);
        if run == 0 {
            return None;
        }
        let fraction = &bytes[at + 1..at + 1 + run];
        if fraction.iter().skip(6).any(|digit| *digit != b'0') {
            return None;
        }
        for place in 0..6 {
            micros = micros * 10
                + fraction
                    .get(place)
                    .map_or(0, |digit| i64::from(digit - b'0'));
        }
        at += 1 + run;
    }
    let offset = offset_minutes(text.get(at..)?)?;
    let coordinate =
        (day.ordinal() - 1) * MICROSECONDS_PER_DAY + time + micros - offset * 60_000_000;
    (0..COORDINATE_LIMIT)
        .contains(&coordinate)
        .then_some(coordinate)
}

/// Whether `datetime.fromisoformat` accepts the text after Python writes `Z` as `+00:00`. None where this port does not
/// decide it: a spelling that not every supported Python takes, such as hour 24 or another separator than `T` or a space.
pub fn is_iso_datetime(text: &str) -> Option<bool> {
    let (day, time) = text.split_at(text.find(['T', ' ']).unwrap_or(text.len()));
    iso_date(day)?;
    let Some(time) = time.get(1..) else {
        return Some(true);
    };
    let (time, zone) = time.split_at(time.find(['Z', '+', '-']).unwrap_or(time.len()));
    let (clock, fraction) = match time.split_once(['.', ',']) {
        Some((clock, fraction)) => (clock, Some(fraction.as_bytes())),
        None => (time, None),
    };
    let numbers = clock_numbers(clock)?;
    let counted = fraction.is_none_or(|part| numbers == 3 && !part.is_empty() && digit_run(part) == part.len());
    let placed = match zone {
        "" | "Z" => true,
        // An offset with seconds is left out: no client writes one.
        _ => zone.strip_prefix(['+', '-']).and_then(clock_numbers).is_some_and(|numbers| numbers < 3),
    };
    (counted && placed).then_some(true)
}

/// How many numbers the clock `HH`, `HH:MM` or `HH:MM:SS` has, with its colons or without. None for any other text.
fn clock_numbers(text: &str) -> Option<usize> {
    let text = text.as_bytes();
    let places: &[usize] = match (text.len(), text.get(2)) {
        (2, _) => &[0],
        (5, Some(b':')) => &[0, 3],
        (8, Some(b':')) if text[5] == b':' => &[0, 3, 6],
        (4, _) => &[0, 2],
        (6, _) => &[0, 2, 4],
        _ => return None,
    };
    let holds = |(at, limit): (&usize, i64)| digits(text, *at, 2).is_some_and(|number| number < limit);
    places.iter().zip([24, 60, 60]).all(holds).then_some(places.len())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_ordinal_and_day_convert_to_each_other() {
        let mut expected = 1;
        for year in 1..=9999 {
            for month in 1..=12 {
                for day in [1, month_length(year, month)] {
                    let found = Day::new(year, month, day).unwrap();
                    assert_eq!(Day::from_ordinal(found.ordinal()), Some(found));
                }
                assert_eq!(Day::new(year, month, 1).unwrap().ordinal(), expected);
                expected += month_length(year, month);
            }
        }
        assert_eq!(expected, LAST_ORDINAL + 1);
        assert_eq!(Day::from_ordinal(0), None);
        assert_eq!(Day::from_ordinal(LAST_ORDINAL + 1), None);
    }

    /// Catches a time that Python writes in another form: `isoformat` leaves out a fraction of zero, and no other.
    #[test]
    fn an_instant_is_written_as_python_writes_it() {
        let written = |micros| utc_iso(Duration::from_micros(micros)).expect("a year that Python has");
        assert_eq!(written(0), "1970-01-01T00:00:00Z");
        assert_eq!(written(951_782_399_000_040), "2000-02-28T23:59:59.000040Z");
        assert_eq!(written(951_782_400_000_000), "2000-02-29T00:00:00Z");
        assert_eq!(utc_iso(Duration::MAX), None);
    }

    /// Catches a stored datetime that Python reads and the engine leaves to it, and one that Python refuses. Python
    /// 3.11 to 3.15 take each of the first and refuse each of the last but the four that the comment names.
    #[test]
    fn a_datetime_is_read_in_each_spelling_that_python_takes() {
        let days = ["2030-02-16", "20300216", "2030W07", "2030W071", "2030-W07", "2030-W07-1"];
        let clocks = ["10", "10:30", "1030", "10:30:15", "103015", "10:30:15.5", "103015,1234567"];
        let zones = ["", "Z", "+02", "-0330", "+03:30", "-00:00", "+23:59"];
        for day in days {
            assert_eq!(is_iso_datetime(day), Some(true), "{day}");
            for (clock, zone) in clocks.iter().flat_map(|clock| zones.map(|zone| (clock, zone))) {
                for text in [format!("{day}T{clock}{zone}"), format!("{day} {clock}{zone}")] {
                    assert_eq!(is_iso_datetime(&text), Some(true), "{text}");
                }
            }
        }
        for text in [
            "", "2030", "2030-02", "2030-02-30", "2030W54", "2030-02-16T", "2030-02-16T1", "2030-02-16T10:3",
            "2030-02-16T10:60", "2030-02-16T1030:15", "2030-02-16T10:3015", "2030-02-16T10:30:15.", "2030-02-16T10:30:15.5x",
            "2030-02-16T10:30+", "2030-02-16T10:30+24:00", "2030-02-16T10:30ZZ", "2030-02-16T10:30Z02", "2030-02-16T\u{661}\u{660}",
            // Some Pythons take the first and the second, and all take the others.
            "2030-02-16T24:00", "2030-02-16T10:30.5", "2030-02-16t10:30", "2030-02-16T10:30+02:00:15",
        ] {
            assert_eq!(is_iso_datetime(text), None, "{text}");
        }
    }
}
