//! The owner's local day (`agenda.local_day` and its `_Day`), read off the offsets of their zone.

use serde::Deserialize;

use crate::calendar::{instant, iso_date, Day, MICROSECONDS_PER_DAY};
use crate::protocol::Reason;

/// `date(1970, 1, 1).toordinal()`.
const EPOCH: i64 = 719_163;
const SECONDS_PER_DAY: i64 = 86_400;

/// The owner's time zone, as `time_zone_setting.current` found it.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Zone {
    /// None when the day is read in UTC.
    pub name: Option<String>,
    /// Why there is no zone.
    pub why: Option<String>,
    /// `[from, offset]` in seconds, by the Unix time that each offset starts to hold from, up to `until`.
    pub offsets: Vec<(i64, i64)>,
    pub until: i64,
}

impl Zone {
    /// The offset that holds at a Unix time. None outside the years that the worker sent.
    fn offset(&self, at: i64) -> Option<i64> {
        let next = self.offsets.partition_point(|(from, _)| *from <= at);
        (at < self.until).then_some(())?;
        self.offsets.get(next.checked_sub(1)?).map(|(_, offset)| *offset)
    }

    /// The local date at a Unix time, as `date.toordinal` counts it. None outside the years that the worker sent.
    pub fn date(&self, at: i64) -> Option<i64> {
        self.offset(at).map(|offset| (at + offset).div_euclid(SECONDS_PER_DAY) + EPOCH)
    }

    /// The Unix time of a day's first moment. A midnight that the clocks skip or repeat is read as Python's
    /// `fold=0` reads it: with the offset that held before the change.
    fn midnight(&self, ordinal: i64) -> Option<i64> {
        let wall = (ordinal - EPOCH) * SECONDS_PER_DAY;
        let mut held = self.offsets.first()?.1;
        for (from, offset) in self.offsets.iter().skip(1) {
            if wall < from + held.max(*offset) {
                break;
            }
            held = *offset;
        }
        let at = wall - held;
        (self.offsets[0].0 <= at && at < self.until).then_some(at)
    }
}

/// How the index stores a date: as a calendar date, or as a UTC instant of fixed width.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Date,
    Instant,
}

/// A stored date. Two of one kind compare as text.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct When {
    pub text: String,
    pub kind: Kind,
}

/// The days that the agenda's rules compare with.
#[derive(Clone, Copy)]
pub enum Bound {
    Today,
    Tomorrow,
    /// The day after the last one that `next_days` covers.
    Beyond,
}

/// One local day of the owner, with the bounds as the index compares them.
#[derive(Clone, Debug, PartialEq)]
pub struct Today {
    pub iso: String,
    pub label: String,
    /// How many days after today the agenda looks, and how many before it a day to act by still counts.
    pub week: i64,
    ordinal: i64,
    zone: Zone,
    dates: [String; 3],
    instants: [String; 3],
}

impl Today {
    /// The day that holds `now`, in seconds of the Unix clock.
    pub fn at(now: i64, zone: Zone, horizon: i64) -> Result<Today, Reason> {
        zone.date(now).and_then(|ordinal| Today::on(ordinal, zone, horizon)).ok_or(Reason::BadFrame)
    }

    fn on(ordinal: i64, zone: Zone, horizon: i64) -> Option<Today> {
        let days = [0, 1, horizon + 1].map(|after| ordinal + after);
        let [today, tomorrow, beyond] = days.map(|day| Day::from_ordinal(day).map(Day::iso));
        let [first, next, last] = days.map(|day| zone.midnight(day).and_then(stored));
        let iso = today?;
        let label = match &zone.name {
            Some(name) => format!("{iso} in {name}"),
            None => {
                let why = zone.why.as_deref().filter(|why| !why.is_empty()).unwrap_or("no time zone is set");
                format!("{iso}, the UTC date: {why}")
            }
        };
        Some(Today {
            label,
            week: horizon,
            ordinal,
            dates: [iso.clone(), tomorrow?, beyond?],
            instants: [first?, next?, last?],
            iso,
            zone,
        })
    }

    pub fn before(&self, when: &When, bound: Bound) -> bool {
        let bounds = match when.kind {
            Kind::Date => &self.dates,
            Kind::Instant => &self.instants,
        };
        when.text < bounds[bound as usize]
    }

    pub fn within(&self, when: Option<&When>, low: Bound, high: Bound) -> bool {
        when.is_some_and(|when| !self.before(when, low) && self.before(when, high))
    }

    /// The days from today to a stored date, by the owner's local day (`_Day.day`). A past day gives less than 0.
    pub fn away(&self, when: &When) -> Option<i64> {
        let day = match when.kind {
            Kind::Date => iso_date(&when.text)?.ordinal(),
            Kind::Instant => {
                let at = unix(&when.text)?;
                // Outside the years that the worker sent, the UTC day ranks a row that is decades away.
                self.zone.date(at).unwrap_or(at.div_euclid(SECONDS_PER_DAY) + EPOCH)
            }
        };
        Some(day - self.ordinal)
    }

    /// How near a stored date is to today: twice the days between them, and one more for a past day (`_Day.near`). So
    /// of two dates equally near, the one ahead comes first.
    pub fn near(&self, when: &When) -> Option<i64> {
        self.away(when).map(|away| 2 * away.abs() + i64::from(away < 0))
    }

    /// The bound as each kind of date stores it, for a statement that seeks by it.
    pub fn bounds(&self, bound: Bound) -> [(&'static str, &str); 2] {
        [("date", self.dates[bound as usize].as_str()), ("datetime", self.instants[bound as usize].as_str())]
    }

    /// A stored date as the owner reads it: an instant in their zone to the minute.
    pub fn local(&self, when: &When) -> Result<String, Reason> {
        if when.kind == Kind::Date {
            return Ok(when.text.clone());
        }
        let at = unix(&when.text).ok_or(Reason::StoreError)?;
        // The worker sends the offsets of some years, and Python reads the zone's own rule for the others.
        let offset = self.zone.offset(at).ok_or(Reason::PageUnported)?;
        let (day, seconds) = split(at + offset).ok_or(Reason::PageUnported)?;
        let sign = if offset < 0 { '-' } else { '+' };
        let away = offset.abs();
        let mut text = format!("{day}T{:02}:{:02}{sign}{:02}:{:02}", seconds / 3_600, seconds / 60 % 60,
            away / 3_600, away / 60 % 60);
        if away % 60 != 0 {
            text.push_str(&format!(":{:02}", away % 60));
        }
        Ok(text)
    }
}

/// The seconds from 0001-01-01 to 1970-01-01.
const EPOCH_SECONDS: i64 = (EPOCH - 1) * (MICROSECONDS_PER_DAY / 1_000_000);

/// The Unix time of a stored instant.
pub fn unix(text: &str) -> Option<i64> {
    Some(instant(text)?.div_euclid(MICROSECONDS_PER_DAY / SECONDS_PER_DAY) - EPOCH_SECONDS)
}

/// The UTC date of a Unix time, and the seconds of that day.
pub fn split(at: i64) -> Option<(String, i64)> {
    let day = Day::from_ordinal(at.div_euclid(SECONDS_PER_DAY) + EPOCH)?;
    Some((day.iso(), at.rem_euclid(SECONDS_PER_DAY)))
}

/// A Unix time as the index stores an instant.
fn stored(at: i64) -> Option<String> {
    let (day, seconds) = split(at)?;
    Some(format!("{day}T{:02}:{:02}:{:02}.000000+00:00", seconds / 3_600, seconds / 60 % 60, seconds % 60))
}
