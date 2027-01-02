//! One decision on a review item, as a function from the bytes of `.review-state.json` to its new bytes and the reply
//! (`review_state.ReviewStateStore.apply`). It takes no lock, reads no file and writes none: the caller owns all three.
//! The words of the vocabulary and the limits of retention come with the call (`Rules`), so Python stays their one
//! home. Where Python raises, and where this port does not decide, the call is refused by name and Python answers it.

// No command decides an item yet (`apply`), and only its parity test calls it. Remove this with the first one.
#![allow(dead_code)]

pub mod advisory;
pub mod dispose;
pub mod due;
pub mod family;
pub mod state;
pub(crate) mod approvals;

use std::collections::BTreeMap;

use serde::de::IgnoredAny;
use serde::{Deserialize, Serialize};

use crate::calendar::{iso_date, Day, MICROSECONDS_PER_DAY};
use crate::derive::pyjson::{dumps, Style, UNICODE};
use crate::derive::temporal::{read_iso, Date, DateTime, Iso};
use crate::derive::unicode::{lower, strip};
use crate::json::J;

/// What `review_state` fixes in code: each value is a constant of the module, by its name in lower case.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    schema_version: i64,
    readable_schema_versions: Vec<i64>,
    state_read_limit: usize,
    /// Each action, and the state that it leaves an item in.
    action_state: BTreeMap<String, String>,
    /// The action that takes a date and lapses, the one that forgets, and those that retention never drops.
    snooze: String,
    reopen: String,
    standing: Vec<String>,
    reason_codes: Vec<String>,
    default_reason: String,
    origins: Vec<String>,
    manual: String,
    automatic: String,
    review_prefix: String,
    /// The state of a vocabulary recovery that is over.
    recovered: String,
    snooze_retention_days: i64,
    ledger_retention_days: i64,
    compact_byte_threshold: usize,
    compact_record_threshold: usize,
    compact_rescan_growth: f64,
    compact_rescan_after_seconds: i64,
}

/// The arguments of `apply`. `now` is the caller's clock as ISO text with its offset.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Decision {
    review_id: String,
    fingerprint: String,
    action: String,
    until: Option<String>,
    why: Option<String>,
    origin: String,
    family: Option<String>,
    now: String,
}

#[derive(Debug)]
pub struct Applied {
    pub bytes: String,
    pub reply: J,
}

/// `action`, `snooze_date`, `reference` and `state_invalid` are errors of Python's too. The other calls it may answer.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Refusal {
    Action,
    SnoozeDate,
    Reference,
    /// The caller's clock is no instant with an offset.
    Clock,
    StateInvalid,
    /// No JSON that both sides read alike. Python reads `NaN`, a number past the floats and deeper nesting.
    StateUnreadable,
    /// A stamp or a count of an earlier compaction in a spelling that Python may read and this port does not.
    StampSpelling,
    CompactionMarker,
    /// The mark of an earlier offer is no text. No release wrote such a mark.
    Offer,
    /// The choice to take away is not there, or it is no record.
    Unrecorded,
    /// The caller does not wait for the change any more.
    Late,
    /// The state changed since the caller read it.
    Moved,
}

/// The entries of an object of the state, in the order of their keys, each key once.
type Entries = Vec<(String, J)>;

pub fn apply(stored: Option<&[u8]>, decision: &Decision, rules: &Rules) -> Result<Applied, Refusal> {
    apply_if(stored, decision, rules, |_| Ok(()))
}

/// `apply`, when `check` takes the records that the state holds before the decision.
fn apply_if(
    stored: Option<&[u8]>,
    decision: &Decision,
    rules: &Rules,
    check: impl FnOnce(&Entries) -> Result<(), Refusal>,
) -> Result<Applied, Refusal> {
    let action = lower(strip(&decision.action));
    let state = rules.action_state.get(&action).ok_or(Refusal::Action)?;
    let until = match decision.until.as_deref().filter(|until| !until.is_empty()) {
        until if action == rules.snooze => Some(until.and_then(iso_date).ok_or(Refusal::SnoozeDate)?.iso()),
        Some(_) => return Err(Refusal::Action),
        None => None,
    };
    let reference = lower(strip(&decision.review_id));
    // Python finds this out only when its file is written already, so its caller gets an error for a decision that holds.
    if reference.len() != 24 || !reference.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f')) {
        return Err(Refusal::Reference);
    }
    let now = clock(&decision.now, rules)?;
    let mut payload = loaded(stored, rules)?;
    let records = object(&mut payload, "records").ok_or(Refusal::StateInvalid)?;
    check(records)?;
    let id = &decision.review_id;
    let made = if action == rules.reopen {
        let prefix = format!("{id}:");
        records.retain(|(key, _)| !key.starts_with(&prefix));
        J::Null
    } else {
        let why = decision.why.as_deref().map(strip).filter(|why| !why.is_empty());
        let origin = if rules.origins.contains(&decision.origin) { &decision.origin } else { &rules.manual };
        let mut record = vec![
            ("item_id", J::str(id)),
            ("fingerprint", J::str(&decision.fingerprint)),
            ("action", J::Str(action)),
            ("until", until.map_or(J::Null, J::Str)),
            ("why", why.map_or(J::Null, J::str)),
            ("reason", J::str(reason(why, rules))),
            ("origin", J::str(origin)),
            ("updated_at", J::Str(stamp(now))),
        ];
        if let Some(family) = decision.family.as_deref().filter(|family| !family.is_empty()) {
            record.push(("family", J::str(family)));
        }
        let record = J::obj(record);
        put(records, &format!("{id}:{}", decision.fingerprint), settled(record.clone()));
        record
    };
    compact_if_due(&mut payload, stored.map_or(0, <[u8]>::len), now, rules)?;
    let bytes = encoded(payload);
    let reply = J::obj([
        ("item_id", J::str(id)),
        ("ref", J::Str(format!("{}{reference}", rules.review_prefix))),
        ("fingerprint", J::str(&decision.fingerprint)),
        ("state", J::str(state)),
        ("decision", made),
    ]);
    Ok(Applied { bytes, reply })
}

/// The bytes of a state (`ReviewStateStore._write`).
fn encoded(payload: Entries) -> String {
    let mut bytes = String::new();
    write(&J::Obj(payload), 0, UNICODE, &mut bytes);
    bytes.push('\n');
    bytes
}

/// `ReviewStateStore.load`, with `empty_state` for a file that is not there and `_migrated` for the rest.
fn loaded(stored: Option<&[u8]>, rules: &Rules) -> Result<Entries, Refusal> {
    let empty = || J::Obj(Vec::new());
    let vocabulary = || settled(J::obj(["items", "decisions", "notifications"].map(|name| (name, empty()))));
    let mut payload = match stored {
        None => Vec::from([("records", empty()), ("version", J::Int(rules.schema_version)), ("vocabulary", vocabulary())]
            .map(|(name, value)| (name.to_owned(), value))),
        Some(bytes) if bytes.len() > rules.state_read_limit => return Err(Refusal::StateUnreadable),
        Some(bytes) => read(bytes)?,
    };
    // Python compares numbers, so `1.0` and `true` are version 1 there too.
    let version = match at(&payload, "version") {
        Some(J::Float(version)) => *version,
        Some(J::Bool(true)) => 1.0,
        version => version.and_then(whole).ok_or(Refusal::StateInvalid)?,
    };
    let is_current = version == rules.schema_version as f64;
    if !is_current && at(&payload, "vocabulary").is_none() {
        put(&mut payload, "vocabulary", vocabulary());
    }
    let is_object = |entries: &Entries, name: &str| matches!(at(entries, name), Some(J::Obj(_)));
    let is_valid = rules.readable_schema_versions.iter().any(|readable| *readable as f64 == version)
        && is_object(&payload, "records")
        && matches!(at(&payload, "vocabulary"), Some(J::Obj(held))
            if ["items", "decisions", "notifications"].iter().all(|name| is_object(held, name))
                && (at(held, "recoveries").is_none() || is_object(held, "recoveries")));
    if !is_valid {
        return Err(Refusal::StateInvalid);
    }
    for name in ["dispositions", "adaptation_resets", "surfaced", "stats", "promotions"] {
        if !is_object(&payload, name) {
            put(&mut payload, name, empty());
        }
    }
    if is_current {
        return Ok(payload);
    }
    for (_, record) in object(&mut payload, "records").into_iter().flatten() {
        let J::Obj(record) = record else { continue };
        if at(record, "origin").is_none() {
            put(record, "origin", J::str(&rules.manual));
        }
        if at(record, "reason").is_none() {
            // A `why` that is no text never starts with a code, whatever Python's `str` makes of it.
            let code = reason(at(record, "why").and_then(text).map(strip), rules).to_owned();
            put(record, "reason", J::Str(code));
        }
    }
    put(&mut payload, "version", J::Int(rules.schema_version));
    Ok(payload)
}

/// `_parse_until` of what a record holds. An empty value, and one that is no text and no number, spells no day.
fn put_off_until(record: &Entries) -> Option<Day> {
    at(record, "until").and_then(spelled).and_then(|until| iso_date(&until))
}

/// `parse_reason`'s code for a stripped `why`.
fn reason<'r>(why: Option<&str>, rules: &'r Rules) -> &'r str {
    let code = why.and_then(|why| why.split_once(':')).map(|(head, _)| lower(strip(head)).replace('-', "_"));
    rules.reason_codes.iter().find(|reason| Some(*reason) == code.as_ref()).unwrap_or(&rules.default_reason)
}

/// `_compact_if_due`. `size` is the file's before this decision, as Python measures it.
fn compact_if_due(payload: &mut Entries, size: usize, now: i64, rules: &Rules) -> Result<(), Refusal> {
    let count = |payload: &Entries, name: &str| entries_of(at(payload, name)).map_or(0, Vec::len);
    if count(payload, "records") < rules.compact_record_threshold && size < rules.compact_byte_threshold {
        return Ok(());
    }
    if let Some(marker) = entries_of(at(payload, "stats")).and_then(|stats| entries_of(at(stats, "compaction_scan"))) {
        let grew = |name: &str| -> Result<bool, Refusal> {
            Ok(count(payload, name) as f64 > marked(at(marker, name))? * (1.0 + rules.compact_rescan_growth))
        };
        if !grew("records")? && !grew("surfaced")? {
            let is_recent = |scanned: i64| now - scanned < rules.compact_rescan_after_seconds * 1_000_000;
            if stamped(at(marker, "at"))?.is_some_and(is_recent) {
                return Ok(());
            }
        }
    }
    let report = compact(payload, now, rules)?;
    let number = |name: &str| J::Int(count(payload, name) as i64);
    let scan = J::obj([("at", J::Str(stamp(now))), ("records", number("records")), ("surfaced", number("surfaced"))]);
    let stats = object(payload, "stats").ok_or(Refusal::StateInvalid)?;
    if let Some(report) = report {
        put(stats, "compaction", settled(report));
    }
    put(stats, "compaction_scan", settled(scan));
    Ok(())
}

/// `_compact_payload`: the report of what retention dropped, or none when it dropped nothing.
fn compact(payload: &mut Entries, now: i64, rules: &Rules) -> Result<Option<J>, Refusal> {
    let is = |row: &J, name: &str, word: &str| {
        matches!(row, J::Obj(row) if at(row, name).and_then(text) == Some(word))
    };
    let mut dropped = [("records", 0), ("surfaced", 0), ("vocabulary_recoveries", 0)];
    let oldest = now.div_euclid(MICROSECONDS_PER_DAY) + 1 - rules.snooze_retention_days;
    let mut records = object(payload, "records").map(std::mem::take).unwrap_or_default();
    dropped[0].1 = keep(&mut records, |_, record| {
        let until = entries_of(Some(record)).and_then(put_off_until);
        !is(record, "action", &rules.snooze) || until.is_none_or(|until| until.ordinal() >= oldest)
    });
    let horizon = now - rules.ledger_retention_days * MICROSECONDS_PER_DAY;
    let mut spelling = Ok(());
    dropped[1].1 = object(payload, "surfaced").map_or(0, |ledger| keep(ledger, |key, row| {
        let is_standing = at(&records, key).is_some_and(|held| rules.standing.iter().any(|word| is(held, "action", word)));
        let first = entries_of(Some(row)).and_then(|row| at(row, "first_surfaced_at"));
        is_standing || stamped(first).map_err(|refusal| spelling = Err(refusal)).ok().flatten().is_none_or(|at| at >= horizon)
    }));
    spelling?;
    put(payload, "records", J::Obj(records));
    let recoveries = object(payload, "vocabulary").and_then(|vocabulary| object(vocabulary, "recoveries"));
    dropped[2].1 = recoveries.map_or(0, |rows| keep(rows, |_, row| !is(row, "state", &rules.recovered)));
    if dropped.iter().all(|(_, count)| *count == 0) {
        return Ok(None);
    }
    let counts = dropped.into_iter().filter(|(name, count)| *name != "vocabulary_recoveries" || *count > 0);
    let days = [("lapsed_snooze", rules.snooze_retention_days), ("surfaced", rules.ledger_retention_days)];
    Ok(Some(J::obj([
        ("at", J::Str(stamp(now))),
        ("origin", J::str(&rules.automatic)),
        ("dropped", J::obj(counts.map(|(name, count)| (name, J::Int(count as i64))))),
        ("retention_days", J::obj(days.map(|(name, days)| (name, J::Int(days))))),
    ])))
}

/// `int(value or 0)` of a count that an earlier compaction kept. Python also reads a count from text.
fn marked(value: Option<&J>) -> Result<f64, Refusal> {
    match value {
        None | Some(J::Null) => Ok(0.0),
        Some(value) => whole(value).ok_or(Refusal::CompactionMarker),
    }
}

fn whole(value: &J) -> Option<f64> {
    if let J::Int(number) = value { Some(*number as f64) } else { None }
}

/// `str(value)` of what a date can be read from: a text, or a whole number that spells one.
fn spelled(value: &J) -> Option<String> {
    match value {
        J::Int(number) => Some(number.to_string()),
        _ => text(value).map(str::to_owned),
    }
}

fn text(value: &J) -> Option<&str> {
    if let J::Str(text) = value { Some(text) } else { None }
}

/// The moment of the call, in microseconds since year 1. Python raises for one that leaves the calendar in UTC, and for
/// one from which retention cannot count its days back.
fn clock(text: &str, rules: &Rules) -> Result<i64, Refusal> {
    let now = match read_iso(text) {
        Ok(Some(Iso::Instant(moment))) if moment.offset.is_some() => micros(&moment).ok_or(Refusal::Clock)?,
        _ => return Err(Refusal::Clock),
    };
    let day = now.div_euclid(MICROSECONDS_PER_DAY);
    let first = rules.ledger_retention_days.max(rules.snooze_retention_days);
    if day >= first && Day::from_ordinal(day + 1).is_some() { Ok(now) } else { Err(Refusal::Clock) }
}

/// `_parse_stamp`, in microseconds since year 1. A naive stamp is in UTC.
fn stamped(value: Option<&J>) -> Result<Option<i64>, Refusal> {
    if let Some(J::Float(_) | J::Big(_)) = value {
        return Err(Refusal::StampSpelling);
    }
    let Some(text) = value.and_then(spelled) else { return Ok(None) };
    let text = text.replace('Z', "+00:00");
    let moment = match read_iso(&text).map_err(|_| Refusal::StampSpelling)? {
        Some(Iso::Day(date)) => DateTime { date, seconds: 0, micros: 0, offset: None },
        Some(Iso::Instant(moment)) => moment,
        // Python reads more spellings than `read_iso`, and every one of them starts with the digits of a year.
        None if text.len() >= 4 && text.bytes().take(4).all(|byte| byte.is_ascii_digit()) => return Err(Refusal::StampSpelling),
        None => return Ok(None),
    };
    Ok(micros(&moment))
}

fn micros(moment: &DateTime) -> Option<i64> {
    let Date { year, month, day } = moment.date;
    let day = Day::new(year.into(), month.into(), day.into())?.ordinal() - 1;
    let seconds = i64::from(moment.seconds) - i64::from(moment.offset.unwrap_or(0));
    Some(day * MICROSECONDS_PER_DAY + seconds * 1_000_000 + i64::from(moment.micros))
}

/// `_stamp` of a moment in microseconds since year 1.
fn stamp(moment: i64) -> String {
    let day = Day::from_ordinal(moment.div_euclid(MICROSECONDS_PER_DAY) + 1).expect("the clock's day is in the calendar");
    let of_day = moment.rem_euclid(MICROSECONDS_PER_DAY);
    let (seconds, micros) = (of_day / 1_000_000, of_day % 1_000_000);
    let clock = format!("{}T{:02}:{:02}:{:02}", day.iso(), seconds / 3600, seconds / 60 % 60, seconds % 60);
    if micros == 0 { clock + "Z" } else { format!("{clock}.{micros:06}Z") }
}

/// `json.loads` of an object.
fn read(bytes: &[u8]) -> Result<Entries, Refusal> {
    match parsed(bytes).map(settled) {
        Some(J::Obj(payload)) => Ok(payload),
        Some(_) => Err(Refusal::StateInvalid),
        None => Err(Refusal::StateUnreadable),
    }
}

/// `json.loads`, with the members of each object in the order of the file, also one that comes twice. None for what is no
/// JSON to both sides. serde judges the grammar, which `J::parse` leaves to its caller.
pub(crate) fn parsed(bytes: &[u8]) -> Option<J> {
    let text = std::str::from_utf8(bytes).ok()?;
    serde_json::from_str::<IgnoredAny>(text).ok()?;
    let (mut packed, mut is_text, mut is_escaped) = (String::with_capacity(text.len()), false, false);
    for c in text.chars() {
        if is_text || !matches!(c, ' ' | '\t' | '\n' | '\r') {
            packed.push(c);
        }
        is_text ^= c == '"' && !is_escaped;
        is_escaped = is_text && c == '\\' && !is_escaped;
    }
    J::parse(&packed, false)
}

/// Every object in the order of its keys. Of a key that comes twice, Python keeps the last value.
fn settled(value: J) -> J {
    match value {
        J::Arr(items) => J::Arr(items.into_iter().map(settled).collect()),
        J::Obj(mut entries) => {
            entries.sort_by(|left, right| left.0.cmp(&right.0));
            let mut kept: Entries = Vec::with_capacity(entries.len());
            for (key, value) in entries {
                kept.pop_if(|(last, _)| *last == key);
                kept.push((key, settled(value)));
            }
            J::Obj(kept)
        }
        _ => value,
    }
}

fn at<'e>(entries: &'e Entries, key: &str) -> Option<&'e J> {
    entries.binary_search_by(|(held, _)| held.as_str().cmp(key)).ok().map(|place| &entries[place].1)
}

fn put(entries: &mut Entries, key: &str, value: J) {
    match entries.binary_search_by(|(held, _)| held.as_str().cmp(key)) {
        Ok(place) => entries[place].1 = value,
        Err(place) => entries.insert(place, (key.to_owned(), value)),
    }
}

fn object<'e>(entries: &'e mut Entries, key: &str) -> Option<&'e mut Entries> {
    let place = entries.binary_search_by(|(held, _)| held.as_str().cmp(key)).ok()?;
    if let J::Obj(object) = &mut entries[place].1 { Some(object) } else { None }
}

fn entries_of(value: Option<&J>) -> Option<&Entries> {
    if let Some(J::Obj(entries)) = value { Some(entries) } else { None }
}

/// Keep the rows that `is_kept` says, and count the others.
fn keep(entries: &mut Entries, mut is_kept: impl FnMut(&str, &J) -> bool) -> usize {
    let held = entries.len();
    entries.retain(|(key, row)| is_kept(key, row));
    held - entries.len()
}

/// `json.dumps(value, indent=2)` in the order of the members, which a settled value has sorted. `style` says how a text is
/// escaped.
pub(crate) fn write(value: &J, depth: usize, style: Style, out: &mut String) {
    let line = |depth: usize, out: &mut String| {
        out.push('\n');
        out.push_str(&"  ".repeat(depth));
    };
    match value {
        J::Arr(items) if !items.is_empty() => {
            for (place, item) in items.iter().enumerate() {
                out.push(if place == 0 { '[' } else { ',' });
                line(depth + 1, out);
                write(item, depth + 1, style, out);
            }
            line(depth, out);
            out.push(']');
        }
        J::Obj(entries) if !entries.is_empty() => {
            for (place, (key, item)) in entries.iter().enumerate() {
                out.push(if place == 0 { '{' } else { ',' });
                line(depth + 1, out);
                out.push_str(&dumps(&J::str(key), style));
                out.push_str(": ");
                write(item, depth + 1, style, out);
            }
            line(depth, out);
            out.push('}');
        }
        _ => out.push_str(&dumps(value, style)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The folder of the parity test: `cases.json`, and `<name>.state` for each case that has a file.
    const CASES: &str = "EVERMATTER_REVIEW_CASES";

    #[derive(Deserialize)]
    struct Case {
        name: String,
        rules: usize,
        decision: Decision,
    }

    #[test]
    #[ignore = "native/test_review_state_parity.py writes the cases and runs it"]
    fn apply_the_cases() {
        let folder = std::path::PathBuf::from(std::env::var_os(CASES).expect("the folder of the cases"));
        let given = std::fs::read(folder.join("cases.json")).expect("the cases");
        let (rules, cases): (Vec<Rules>, Vec<Case>) = serde_json::from_slice(&given).expect("the cases are JSON");
        for case in cases {
            let stored = std::fs::read(folder.join(format!("{}.state", case.name))).ok();
            let reply = match apply(stored.as_deref(), &case.decision, &rules[case.rules]) {
                Ok(applied) => {
                    std::fs::write(folder.join(format!("{}.made", case.name)), applied.bytes).expect("the new file");
                    applied.reply
                }
                Err(refusal) => J::obj([("refused", J::str(serde_json::to_value(refusal).unwrap().as_str().unwrap()))]),
            };
            std::fs::write(folder.join(format!("{}.reply", case.name)), dumps(&reply, UNICODE)).expect("the reply");
        }
    }
    #[test]
    fn a_stamp_keeps_its_instant() {
        let read = |text: &str| stamped(Some(&J::str(text))).map(|found| found.map(stamp));
        assert_eq!(read("2026-07-01T01:30:00.000120+05:30"), Ok(Some("2026-06-30T20:00:00.000120Z".to_owned())));
        assert_eq!((read("soon"), read("20260701")), (Ok(None), Err(Refusal::StampSpelling)));
    }
}
