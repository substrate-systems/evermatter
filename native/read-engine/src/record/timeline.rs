//! When the values of a write took effect, and which of its values are then current (`collection_store.timeline`).

use std::cmp::Ordering;
use std::collections::BTreeSet;

use rusqlite::{params, Connection};

use super::row;
use crate::calendar::{self, Day};
use crate::cells::Memo;
use crate::derive::temporal::DateTime;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape};
use crate::rows::Stored;
use crate::save::Refusal;

/// How far an instant may run ahead of its write (`timeline.INSTANT_SKEW`), and a date (`timeline.stated`).
const SKEW: i64 = 5 * 60 * SECOND;
const DATE_SKEW: i64 = 1;
/// Microseconds.
const SECOND: i64 = 1_000_000;
const DAY: i64 = calendar::MICROSECONDS_PER_DAY;

/// A calendar date, or an instant in UTC, as `timeline.Effective` spells it.
#[derive(Clone)]
pub struct Effective {
    pub text: String,
    /// Microseconds since the epoch of the instant that it orders at. A date orders at its first instant.
    order: i64,
    is_date: bool,
}

impl Effective {
    /// `timeline.parse`: none for a text that Python refuses or that lies outside the clock of this engine.
    fn parse(text: &str) -> Option<Effective> {
        let epoch = Day::new(1970, 1, 1)?.ordinal();
        if text.len() == 10 {
            let day = calendar::iso_date(text).filter(|day| day.iso() == text)?;
            return Some(Effective { text: text.to_owned(), order: (day.ordinal() - epoch) * DAY, is_date: true });
        }
        let order = calendar::instant(text)? - (epoch - 1) * DAY;
        Some(Effective { text: instant(order.checked_mul(1_000)?), order, is_date: false })
    }

    /// The time that a caller gives a write of `now`, if it gives one.
    fn given(text: Option<&str>, now: i64) -> Result<Option<Effective>, Refusal> {
        text.map(|text| Effective::stated(text, now).ok_or_else(|| back(ArgsUnported))).transpose()
    }

    /// `timeline.stated`: a time that the caller gives a write of `now`, in nanoseconds since the epoch.
    fn stated(text: &str, now: i64) -> Option<Effective> {
        let now = now.div_euclid(1_000);
        Effective::parse(text).filter(|effective| {
            let latest = if effective.is_date { (now.div_euclid(DAY) + DATE_SKEW) * DAY } else { now + SKEW };
            effective.order <= latest
        })
    }

    /// `timeline.compare`: by the day, unless both are instants.
    fn compare(&self, other: &Effective) -> Ordering {
        let unit = if self.is_date || other.is_date { DAY } else { 1 };
        self.order.div_euclid(unit).cmp(&other.order.div_euclid(unit))
    }
}

/// `timeline.instant`: the text of an instant, in nanoseconds since the epoch.
fn instant(ns: i64) -> String {
    DateTime::at(ns).iso('T').replace("+00:00", "Z")
}

/// The time of a commit: `txns.committed_at`, to the second.
pub fn written(ns: i64) -> String {
    instant(ns - ns.rem_euclid(1_000 * SECOND))
}

/// What one write says of the time of one row (`timeline.Write`).
pub struct Write {
    /// When its values took effect, for a caller that says so and a write that changes a value.
    pub stated: Option<String>,
    /// Each field that it changes, and whether its value is the present one or lies in the past.
    placements: Vec<(String, Placement)>,
    /// What it says beside the version: each value of the past, and each value that a correction gives.
    points: Vec<Fact>,
    corrects: Option<Corrected>,
}

/// The write whose values another one corrects.
struct Corrected {
    transition: String,
    /// When those values took effect and whether a caller said so, for a correction that says no time of its own.
    kept: Option<(String, bool)>,
}

#[derive(Clone, Copy, PartialEq)]
enum Placement {
    Current,
    Past,
}

impl Placement {
    fn name(self) -> &'static str {
        if self == Placement::Past { "past" } else { "current" }
    }
}

/// The row that a write changes, and the layout of its versions.
pub struct Before<'a> {
    pub conn: &'a Connection,
    pub stored: &'a Stored,
    pub row: i64,
    pub values: &'a [(String, J)],
    /// Whether the write brings a row back that was taken back.
    pub is_retracted: bool,
}

/// `timeline.changed` for a new row, and `timeline.place_update` for an edit of the fields `named`. The values of an edit
/// that lie in the past leave `values`, whose fields keep what the row has. A row that comes back has no value of the
/// past: Python refuses a field whose latest value is a later one (`writer._appended_placements`).
pub fn place(
    values: &mut Vec<(String, J)>, named: &[String], stated: Option<&str>, now: i64, before: Option<&Before>,
) -> Result<Write, Refusal> {
    let effective = Effective::given(stated, now)?;
    let versions = match (before, &effective) {
        (Some(before), Some(_)) => versions(before)?,
        _ => Vec::new(),
    };
    let (mut placements, mut points) = (Vec::new(), Vec::new());
    for name in named {
        let new = text_of(values, name);
        let Some(before) = before else {
            placements.push((name.clone(), Placement::Current));
            continue;
        };
        let held = text_of(before.values, name);
        // A write that states no time is the latest one.
        let live = effective.as_ref().map(|_| live(&versions, name)).transpose()?;
        let past = effective.as_ref().zip(live).filter(|(effective, points)| {
            points.last().is_some_and(|last| effective.compare(&last.effective) == Ordering::Less)
        });
        if before.is_retracted {
            let is_latest = |points: &[Point]| points.last().is_some_and(|last| last.value == new);
            require(past.as_ref().is_none_or(|(_, points)| is_latest(points)), ArgsUnported)?;
        }
        let Some((effective, live)) = past.filter(|_| !before.is_retracted) else {
            if new != held {
                placements.push((name.clone(), Placement::Current));
            }
            continue;
        };
        keep(values, name, before);
        let then = live.iter().take_while(|point| point.order.0 <= effective.order).last().and_then(|point| point.value.clone());
        if new != then {
            placements.push((name.clone(), Placement::Past));
            points.push(Fact {
                field: name.clone(), placement: Placement::Past, effective: effective.clone(), value: new, corrects: None,
            });
        }
    }
    placements.sort_by(|left, right| left.0.cmp(&right.0));
    // The event has its points by field (`timeline.event_member`), and a verifier reads them so.
    points.sort_by(|left, right| left.field.cmp(&right.field));
    // A time that dates no field is no fact (`timeline.Write.place`).
    let stated = effective.filter(|_| !placements.is_empty()).map(|effective| effective.text);
    Ok(Write { stated, placements, points, corrects: None })
}

/// Whether Python takes the time that a caller gives a write of `now`, if it gives one.
pub fn check(stated: Option<&str>, now: i64) -> Result<(), Refusal> {
    Effective::given(stated, now).map(|_| ())
}

/// `timeline.late_fields` of one row: each field that a write of `stated` would change before the latest value that the
/// field has, with the time of that value. A write that states no time is never late.
pub fn late(
    values: &[(String, J)], stated: Option<&str>, now: i64, before: &Before,
) -> Result<Vec<(String, String)>, Refusal> {
    let Some(effective) = Effective::given(stated, now)? else { return Ok(Vec::new()) };
    let versions = versions(before)?;
    let held = versions.iter().flat_map(|version| &version.values);
    let names: BTreeSet<&String> = values.iter().chain(held).map(|(name, _)| name).collect();
    let mut late = Vec::new();
    for name in names {
        let live = live(&versions, name)?;
        let last = live.last().ok_or_else(|| back(CollectionShape))?;
        if last.value != text_of(values, name) && effective.compare(&last.effective) == Ordering::Less {
            late.push((name.clone(), last.effective.text.clone()));
        }
    }
    Ok(late)
}

/// The field `name` of an edit keeps the value that the row has.
fn keep(values: &mut Vec<(String, J)>, name: &str, before: &Before) {
    values.retain(|(field, _)| field != name);
    values.extend(before.values.iter().filter(|(field, _)| field == name).cloned());
}

/// `timeline._correct`: an edit that replaces what the write `transition` said of the fields `named`, or only the time
/// of all that it said. Python words the answer to a correction of nothing, and to one that would change which value of
/// a field is its latest.
pub fn correct(
    values: &mut Vec<(String, J)>, named: &[String], stated: Option<&str>, now: i64, before: &Before, transition: &str,
) -> Result<Write, Refusal> {
    let effective = Effective::given(stated, now)?;
    require(!named.is_empty() || effective.is_some(), ArgsUnported)?;
    let versions = versions(before)?;
    let corrected = versions.iter().position(|version| version.transition == transition);
    let corrected = corrected.ok_or_else(|| back(ArgsUnported))?;
    let txn = versions[corrected].txn;
    let mut fields: Vec<&String> = versions.iter().flat_map(|version| {
        version.values.iter().map(|(name, _)| name).chain(version.facts.iter().map(|fact| &fact.field))
    }).collect();
    fields.sort();
    fields.dedup();
    require(named.iter().all(|name| fields.contains(&name)), ArgsUnported)?;
    fields.retain(|name| named.is_empty() || named.contains(name));
    let (mut placements, mut points, mut kept) = (Vec::new(), Vec::new(), Vec::new());
    for name in fields {
        let live = live(&versions, name)?;
        let Some(at) = live.iter().position(|point| point.txn == txn) else {
            require(named.is_empty(), ArgsUnported)?;
            continue;
        };
        let replaced = &live[at];
        // The first version gives a point to every field, so a new time alone moves only those that it set.
        if named.is_empty() && corrected == 0 && replaced.value.is_none() {
            continue;
        }
        let value = if named.is_empty() { replaced.value.clone() } else { text_of(values, name) };
        let effective = effective.as_ref().unwrap_or(&replaced.effective).clone();
        let (placement, stays) = match live.get(at + 1..) {
            Some([.., latest]) => (Placement::Past, effective.compare(&latest.effective) == Ordering::Less),
            _ => (Placement::Current, at == 0 || effective.compare(&live[at - 1].effective) != Ordering::Less),
        };
        // A new time alone leaves the present value as it is.
        let is_kept = !named.is_empty() || placement == Placement::Past || text_of(values, name) == value;
        require(stays && is_kept, ArgsUnported)?;
        if placement == Placement::Past {
            keep(values, name, before);
        }
        kept.push((replaced.effective.text.clone(), replaced.is_stated));
        placements.push((name.clone(), placement));
        let value = value.filter(|_| placement == Placement::Past);
        points.push(Fact { field: name.clone(), placement, effective, value, corrects: Some(txn) });
    }
    require(!points.is_empty(), ArgsUnported)?;
    kept.dedup();
    let kept = if let ([only], None) = (kept.as_slice(), &effective) { Some(only.clone()) } else { None };
    let corrects = Some(Corrected { transition: transition.to_owned(), kept });
    Ok(Write { stated: effective.map(|effective| effective.text), placements, points, corrects })
}

impl Write {
    /// The entry of the row in the event, for a write that says something of a time (`timeline.Write.member`).
    pub fn member(&self, key: &str) -> Option<J> {
        if self.stated.is_none() && self.points.is_empty() {
            return None;
        }
        let text = |text: Option<&String>| text.map_or(J::Null, J::str);
        let corrects = self.corrects.as_ref().map(|corrected| &corrected.transition);
        let points = self.points.iter().map(|point| {
            J::obj([
                ("field", J::str(&point.field)), ("placement", J::str(point.placement.name())),
                ("effective_at", J::str(&point.effective.text)), ("value_json", text(point.value.as_ref())),
                ("corrects", text(corrects)),
            ])
        });
        Some(J::obj([
            ("key", J::str(key)), ("effective_at", text(self.stated.as_ref())), ("points", J::Arr(points.collect())),
        ]))
    }

    /// `timeline.Write.receipt`, for a write of `at`.
    pub fn receipt(&self, transition: &str, at: &str) -> J {
        let placed = self.placements.iter().map(|(name, placement)| (name.clone(), J::str(placement.name())));
        let kept = self.corrects.as_ref().and_then(|corrected| corrected.kept.as_ref());
        let (effective, is_stated) = match (&self.stated, kept) {
            (Some(stated), _) => (stated.as_str(), true),
            (None, Some((kept, is_stated))) => (kept.as_str(), *is_stated),
            (None, None) => (at, false),
        };
        let mut receipt = vec![
            ("transition_id", J::str(transition)),
            ("effective_at", J::str(effective)),
            ("effective_basis", J::str(if is_stated { "stated" } else { "written" })),
            ("placements", J::Obj(placed.collect())),
        ];
        receipt.extend(self.corrects.as_ref().map(|corrected| ("corrects", J::str(&corrected.transition))));
        super::object(receipt)
    }

    /// Store the time beside the version that the write made (`writer._record_timeline`).
    pub fn store(&self, tx: &Connection, txn: i64, row: i64, version: i64) -> Result<(), Refusal> {
        if let Some(stated) = &self.stated {
            let dated = "INSERT INTO version_effective(row_id,row_version,effective_at) VALUES(?,?,?)";
            tx.execute(dated, params![row, version, stated])?;
        }
        for point in &self.points {
            tx.execute(
                "INSERT INTO timeline_points(row_id,field_path,txn_id,row_version,placement,effective_at,value_json,\
                 corrects_txn) VALUES(?,?,?,?,?,?,?,?)",
                params![
                    row, point.field, txn, version, point.placement.name(), point.effective.text, point.value, point.corrects,
                ],
            )?;
        }
        Ok(())
    }
}

/// The canonical text of a field's value, which is what two values are compared by (`timeline.same`).
fn text_of(values: &[(String, J)], name: &str) -> Option<String> {
    values.iter().find(|(field, _)| field == name).map(|(_, value)| value.canonical())
}

/// One stored version of a row, and what later writes said of its time.
pub(super) struct Version {
    txn: i64,
    transition: String,
    seq: i64,
    effective: Effective,
    is_stated: bool,
    values: Vec<(String, J)>,
    facts: Vec<Fact>,
}

/// A row of `timeline_points`: a value of the past, or a correction of a value that an earlier write gave.
struct Fact {
    field: String,
    placement: Placement,
    effective: Effective,
    /// The canonical text of a value of the past, none for one that was absent.
    value: Option<String>,
    corrects: Option<i64>,
}

/// The value that a field had from a time on.
pub(super) struct Point {
    pub(super) value: Option<String>,
    effective: Effective,
    is_stated: bool,
    /// The instant that it orders at, and the place of its write in the store.
    pub(super) order: (i64, i64),
    txn: i64,
}

/// `timeline.histories` of one row, whose every version must have the layout that its collection has now.
pub(super) fn versions(before: &Before) -> Result<Vec<Version>, Refusal> {
    let Stored::Native(layout) = before.stored else { return Err(back(CollectionShape)) };
    let time = |text: String| Effective::parse(&text).ok_or_else(|| back(CollectionShape));
    let mut said = before.conn.prepare(
        "SELECT v.row_version,v.txn_id,t.commit_seq,t.committed_at,e.effective_at,t.transition_id FROM version_identity v \
         JOIN txns t ON t.txn_id=v.txn_id \
         LEFT JOIN version_effective e ON e.row_id=v.row_id AND e.row_version=v.row_version \
         WHERE v.row_id=? ORDER BY v.row_version",
    )?;
    let mut said = said.query([before.row])?;
    let (mut found, memo) = (Vec::new(), Memo::default());
    while let Some(row) = said.next()? {
        let (version, written, stated): (i64, String, Option<String>) = (row.get(0)?, row.get(3)?, row.get(4)?);
        let values = row::read(before.conn, before.stored, layout, &memo, before.row, version)?;
        found.push(Version {
            txn: row.get(1)?,
            transition: row.get(5)?,
            seq: row.get(2)?,
            is_stated: stated.is_some(),
            effective: time(stated.unwrap_or(written))?,
            values: values.ok_or_else(|| back(CollectionShape))?.0,
            facts: facts(before, version, &time)?,
        });
    }
    Ok(found)
}

fn facts(
    before: &Before, version: i64, time: &dyn Fn(String) -> Result<Effective, Refusal>,
) -> Result<Vec<Fact>, Refusal> {
    let mut facts = before.conn.prepare(
        "SELECT field_path,placement,effective_at,value_json,corrects_txn FROM timeline_points \
         WHERE row_id=? AND row_version=?",
    )?;
    let mut facts = facts.query([before.row, version])?;
    let mut found = Vec::new();
    while let Some(row) = facts.next()? {
        let is_past = row.get_ref(1)?.as_str().is_ok_and(|placement| placement == "past");
        found.push(Fact {
            field: row.get(0)?,
            placement: if is_past { Placement::Past } else { Placement::Current },
            effective: time(row.get(2)?)?,
            value: row.get(3)?,
            corrects: row.get(4)?,
        });
    }
    Ok(found)
}

/// The points of one field that no correction replaced, oldest first (`timeline.fold`).
pub(super) fn live(versions: &[Version], field: &str) -> Result<Vec<Point>, Refusal> {
    let mut points: Vec<Point> = Vec::new();
    let mut previous: Option<Option<String>> = None;
    for version in versions {
        let value = text_of(&version.values, field);
        let latest = |points: &[Point], order: i64| points.last().map_or(order, |last| last.order.0.max(order));
        let point = match version.facts.iter().find(|fact| fact.field == field) {
            None if previous.as_ref() == Some(&value) => continue,
            None => {
                let order = (latest(&points, version.effective.order), version.seq);
                let (effective, is_stated) = (version.effective.clone(), version.is_stated);
                Point { value: value.clone(), effective, is_stated, order, txn: version.txn }
            }
            Some(fact) => {
                let replaced = match fact.corrects {
                    None => None,
                    Some(txn) => {
                        let at = points.iter().position(|point| point.txn == txn).ok_or_else(|| back(CollectionShape))?;
                        Some(points.remove(at))
                    }
                };
                let (order, is_stated) = match (replaced, fact.placement) {
                    (Some(replaced), _) if !version.is_stated => (replaced.order, replaced.is_stated),
                    (_, Placement::Current) => ((latest(&points, fact.effective.order), version.seq), version.is_stated),
                    (_, Placement::Past) => ((fact.effective.order, version.seq), version.is_stated),
                };
                let value = if fact.placement == Placement::Current { value.clone() } else { fact.value.clone() };
                Point { value, effective: fact.effective.clone(), is_stated, order, txn: version.txn }
            }
        };
        points.insert(points.partition_point(|held| held.order <= point.order), point);
        previous = Some(value);
    }
    require(!points.is_empty(), CollectionShape)?;
    Ok(points)
}

#[cfg(test)]
mod tests {
    use super::Effective;

    /// The clock is 2026-03-07T09:00:00Z. A wrong bound would store a time that the vault's rule refuses.
    #[test]
    fn a_stated_time_is_at_most_the_write_and_its_skew() {
        let now = 1_772_874_000 * 1_000_000_000;
        let stated = |text| Effective::stated(text, now).map(|effective| effective.text);
        assert_eq!(stated("2026-03-08").as_deref(), Some("2026-03-08"));
        assert_eq!(stated("2026-03-09"), None);
        assert_eq!(stated("2026-03-07T11:05:00+02:00").as_deref(), Some("2026-03-07T09:05:00Z"));
        assert_eq!(stated("2026-03-07T09:05:00.5Z"), None);
        assert_eq!(stated("2026-W10-6"), None);
    }
}
