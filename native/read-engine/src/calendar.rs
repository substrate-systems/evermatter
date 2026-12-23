//! The calendar rules of the store's date and instant cells: Python's proleptic Gregorian ordinals
//! (`date.toordinal`), `date.fromisoformat`, and the typed-v1 instant grammar (`scalars.parse_instant`).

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

/// Whether `datetime.fromisoformat` accepts the text after Python writes `Z` as `+00:00`. None where this
/// port does not decide it: only the extended spellings that a client writes are ported.
pub fn is_iso_datetime(text: &str) -> Option<bool> {
    if text.len() < 10 {
        return None;
    }
    let bytes = text.as_bytes();
    extended_date(&bytes[..10])?;
    if bytes.len() == 10 {
        return Some(true);
    }
    if !matches!(bytes[10], b'T' | b' ') || bytes.len() < 16 {
        return None;
    }
    let mut at = 16;
    let seconds = if bytes.get(16) == Some(&b':') {
        at = 19;
        bytes.get(11..19)?.to_vec()
    } else {
        [&bytes[11..16], b":00"].concat()
    };
    clock(&seconds)?;
    if at == 19 && matches!(bytes.get(at), Some(b'.' | b',')) {
        let run = digit_run(&bytes[at + 1..]);
        if run == 0 {
            return None;
        }
        at += 1 + run;
    }
    (at == bytes.len() || offset_minutes(text.get(at..)?).is_some()).then_some(true)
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
}
