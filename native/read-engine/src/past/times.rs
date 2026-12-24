//! The times that a revision says (`collection_store.timeline`): each field's points from the versions of a row and its
//! stored facts, and what one transaction recorded, corrected and had replaced later.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use rusqlite::Row;

use super::{payload_hash, Reads, UNPROVED};
use crate::calendar::{self, Day, MICROSECONDS_PER_DAY};
use crate::json::J;
use crate::protocol::Reason;

/// `timeline.Effective`: the text and the instant that it orders at, in microseconds since 0001-01-01.
#[derive(Clone, Debug, PartialEq, Eq)]
struct Effective {
    text: String,
    order: i64,
}

/// `timeline.parse`: a calendar day, or an instant with its offset.
fn parse(text: &str) -> Option<Effective> {
    if text.chars().count() == 10 {
        let day = calendar::iso_date(text).filter(|day| day.iso() == text)?;
        return Some(Effective { text: text.to_owned(), order: (day.ordinal() - 1) * MICROSECONDS_PER_DAY });
    }
    calendar::instant(text).and_then(instant)
}

/// The time of a commit, as `writer` writes it: `2026-03-07T09:00:00Z`, with a fraction or without.
pub(super) fn committed(text: &str) -> Option<i64> {
    let bytes = text.as_bytes();
    let plain = bytes.len() >= 20 && bytes[10] == b'T' && text.ends_with('Z') && !text.contains(',');
    // `datetime.fromisoformat` takes a fraction of any length on all supported Pythons, but not a point alone.
    calendar::instant(text).filter(|_| plain)
}

fn instant(at: i64) -> Option<Effective> {
    let (day, seconds, micros) = clock(at)?;
    let fraction = if micros == 0 { String::new() } else { format!(".{micros:06}") };
    let time = format!("{:02}:{:02}:{:02}", seconds / 3600, seconds / 60 % 60, seconds % 60);
    Some(Effective { text: format!("{}T{time}{fraction}Z", day.iso()), order: at })
}

/// The day, its second and the microsecond of an instant.
fn clock(at: i64) -> Option<(Day, i64, i64)> {
    let day = Day::from_ordinal(at / MICROSECONDS_PER_DAY + 1)?;
    // `strftime("%Y")` writes an earlier year with fewer digits on some systems.
    (day.year >= 1000).then_some((day, at % MICROSECONDS_PER_DAY / 1_000_000, at % 1_000_000))
}

/// The moment of `registry_history.version_id`: `20260307T090000000001Z`.
pub(super) fn moment(at: i64) -> Option<String> {
    let (day, seconds, micros) = clock(at)?;
    Some(format!(
        "{:04}{:02}{:02}T{:02}{:02}{:02}{micros:06}Z",
        day.year, day.month, day.day, seconds / 3600, seconds / 60 % 60, seconds % 60
    ))
}

/// `timeline.Version`.
struct Version {
    number: i64,
    txn: i64,
    transition: String,
    sequence: i64,
    committed: String,
    stated: Option<String>,
    /// Each value with its canonical text, by which two values are the same.
    values: BTreeMap<String, (J, String)>,
}

/// `timeline.Fact`.
struct Fact {
    field: String,
    version: i64,
    past: bool,
    at: String,
    value: Option<J>,
    corrects: Option<i64>,
}

/// `timeline.Point`.
struct Point {
    field: String,
    value: Option<J>,
    at: Effective,
    stated: bool,
    /// Its instant and its commit.
    order: (i64, i64),
    txn: i64,
    transition: String,
    written_at: String,
    past: bool,
    corrects: Option<String>,
}

/// `timeline.Timeline`, for the fields that a revision reads.
pub(super) struct Line {
    /// Every point that a write recorded, in the order of the writes and then of the fields.
    points: Vec<Point>,
    /// A replaced point and the one that replaced it.
    replaced: HashMap<usize, usize>,
    /// The time that each transaction with a version stated, if it did.
    stated: HashMap<i64, Option<String>>,
}

/// The line of one row (`timeline.histories` and `timeline.fold`). Each version proves its own content once more.
pub(super) fn line(reads: &Reads, collection: &str, key: &str, row_id: i64) -> Result<Line, Reason> {
    let found = reads.all(
        "SELECT v.row_version,v.txn_id,t.transition_id,t.commit_seq,t.committed_at,e.effective_at,v.schema_version,\
         v.payload_hash FROM version_identity v JOIN txns t ON t.txn_id=v.txn_id \
         LEFT JOIN version_effective e ON e.row_id=v.row_id AND e.row_version=v.row_version \
         WHERE v.row_id=? ORDER BY v.row_version",
        [row_id],
        |row: &Row| {
            let version = Version {
                number: row.get(0)?,
                txn: row.get(1)?,
                transition: row.get(2)?,
                sequence: row.get(3)?,
                committed: row.get(4)?,
                stated: row.get(5)?,
                values: BTreeMap::new(),
            };
            Ok((version, row.get::<_, i64>(6)?, row.get::<_, String>(7)?))
        },
    )?;
    let mut versions = Vec::with_capacity(found.len());
    for (mut version, schema, hash) in found {
        reads.check()?;
        let held = reads.version(collection, (row_id, version.number))?;
        if payload_hash(schema, key, &held) != hash {
            return Err(UNPROVED);
        }
        version.values = held.values.into_iter().map(|(name, value)| (name, (value.clone(), value.canonical()))).collect();
        versions.push(version);
    }
    let facts = reads
        .all(
            "SELECT field_path,row_version,placement,effective_at,value_json,corrects_txn FROM timeline_points \
             WHERE row_id=? ORDER BY txn_id",
            [row_id],
            |row: &Row| {
                let value: Option<String> = row.get(4)?;
                let read = value.as_deref().map(J::from_canonical);
                let fact = Fact {
                    field: row.get(0)?,
                    version: row.get(1)?,
                    past: row.get::<_, String>(2)? == "past",
                    at: row.get(3)?,
                    value: read.clone().flatten(),
                    corrects: row.get(5)?,
                };
                // A stored value of another spelling is none that this port reads.
                Ok((fact, read == Some(None)))
            },
        )?
        .into_iter()
        .map(|(fact, odd)| (!odd).then_some(fact))
        .collect::<Option<Vec<_>>>()
        .ok_or(UNPROVED)?;
    fold(versions, facts).ok_or(UNPROVED)
}

fn fold(versions: Vec<Version>, facts: Vec<Fact>) -> Option<Line> {
    let fields: BTreeSet<String> = versions
        .iter()
        .flat_map(|version| version.values.keys())
        .chain(facts.iter().map(|fact| &fact.field))
        .cloned()
        .collect();
    let mut own: HashMap<(i64, String), Fact> =
        facts.into_iter().map(|fact| ((fact.version, fact.field.clone()), fact)).collect();
    let mut line = Line { points: Vec::new(), replaced: HashMap::new(), stated: HashMap::new() };
    let mut live: HashMap<&str, Vec<usize>> = HashMap::new();
    let mut alive: HashMap<(&str, i64), usize> = HashMap::new();
    let mut previous: Option<&Version> = None;
    for version in &versions {
        // A row has one version in a transaction at most.
        if line.stated.insert(version.txn, version.stated.clone()).is_some() {
            return None;
        }
        let effective = match &version.stated {
            Some(text) => parse(text)?,
            None => instant(committed(&version.committed)?)?,
        };
        let stated = version.stated.is_some();
        for name in &fields {
            let points = live.entry(name).or_default();
            let last = |points: &[usize], line: &Line| points.last().map(|at| line.points[*at].order.0);
            let value = version.values.get(name);
            let mut replaces = None;
            let mut point = Point {
                field: name.clone(),
                value: value.map(|(value, _)| value.clone()),
                at: effective.clone(),
                stated,
                order: (effective.order, version.sequence),
                txn: version.txn,
                transition: version.transition.clone(),
                written_at: version.committed.clone(),
                past: false,
                corrects: None,
            };
            match own.remove(&(version.number, name.clone())) {
                None => {
                    let text = |version: &Version| version.values.get(name).map(|(_, text)| text.clone());
                    if previous.is_some_and(|previous| text(previous) == text(version)) {
                        continue;
                    }
                    point.order.0 = last(points, &line).map_or(effective.order, |last| last.max(effective.order));
                }
                Some(fact) => {
                    if let Some(corrects) = fact.corrects {
                        let replaced = alive.remove(&(name.as_str(), corrects))?;
                        points.retain(|at| *at != replaced);
                        point.corrects = Some(line.points[replaced].transition.clone());
                        replaces = Some(replaced);
                    }
                    point.at = parse(&fact.at)?;
                    point.order.0 = point.at.order;
                    match replaces {
                        // A correction that states no time keeps the place of the point that it replaces.
                        Some(replaced) if !stated => {
                            (point.order, point.stated) = (line.points[replaced].order, line.points[replaced].stated);
                        }
                        _ if !fact.past => {
                            point.order.0 = last(points, &line).map_or(point.at.order, |last| last.max(point.at.order));
                        }
                        _ => {}
                    }
                    if fact.past {
                        (point.past, point.value) = (true, fact.value);
                    }
                }
            }
            let at = line.points.len();
            points.insert(points.partition_point(|held| line.points[*held].order <= point.order), at);
            alive.insert((name, version.txn), at);
            if let Some(replaced) = replaces {
                line.replaced.insert(replaced, at);
            }
            line.points.push(point);
        }
        previous = Some(version);
    }
    // Python reads a fact by the version that it names, so one of no version decides nothing there. It is no sound store.
    own.is_empty().then_some(line)
}

impl Line {
    /// `timeline.revision`: what the revision that `txn` made says of times.
    pub(super) fn revision(&self, txn: i64, committed_at: &str) -> Option<Vec<(&'static str, J)>> {
        let recorded: Vec<usize> = (0..self.points.len()).filter(|at| self.points[*at].txn == txn).collect();
        let points = || recorded.iter().map(|at| &self.points[*at]);
        let corrects = points().find_map(|point| point.corrects.clone());
        let inherited: BTreeSet<(&str, bool)> = points().map(|point| (point.at.text.as_str(), point.stated)).collect();
        let written = instant(committed(committed_at)?)?.text;
        let (at, stated) = match (self.stated.get(&txn).cloned().flatten(), inherited.first()) {
            (Some(text), _) => (text, true),
            (None, Some((text, stated))) if corrects.is_some() && inherited.len() == 1 => ((*text).to_owned(), *stated),
            _ => (written, false),
        };
        let mut replaced: Vec<(&Point, Vec<J>)> = Vec::new();
        for old in &recorded {
            let Some(later) = self.replaced.get(old).map(|later| &self.points[*later]) else { continue };
            let field = J::str(self.points[*old].field.as_str());
            match replaced.iter_mut().find(|(known, _)| known.transition == later.transition) {
                Some((_, fields)) => fields.push(field),
                None => replaced.push((later, vec![field])),
            }
        }
        replaced.sort_by(|left, right| left.0.written_at.cmp(&right.0.written_at));
        let replaced = replaced.into_iter().map(|(later, fields)| {
            J::obj([
                ("transition_id", J::str(later.transition.as_str())), ("written_at", J::str(later.written_at.as_str())),
                ("fields", J::Arr(fields)),
            ])
        });
        let placed = points().map(|point| (point.field.clone(), J::str(if point.past { "past" } else { "current" })));
        let past = points().filter(|point| point.past);
        Some(vec![
            ("effective_at", J::Str(at)),
            ("effective_basis", J::str(if stated { "stated" } else { "written" })),
            ("placements", J::Obj(placed.collect())),
            ("past_values", J::Obj(past.map(|point| (point.field.clone(), point.value.clone().unwrap_or(J::Null))).collect())),
            ("corrects", corrects.map_or(J::Null, J::Str)),
            ("replaced_by", J::Arr(replaced.collect())),
        ])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_time_reads_as_python_reads_it() {
        assert_eq!(parse("2026-03-07T10:00:00.5+01:00").unwrap().text, "2026-03-07T09:00:00.500000Z");
        assert_eq!(parse("2026-03-07").unwrap().order, parse("2026-03-07T00:00:00Z").unwrap().order);
        for other in ["2026-W10-6", "20260307", "2026-03-07T10:00:00", "2026-02-30", ""] {
            assert_eq!(parse(other), None, "{other}");
        }
        let at = committed("2026-03-07T09:05:06Z").unwrap();
        assert_eq!(moment(at + 12).unwrap(), "20260307T090506000012Z");
        assert_eq!(moment(committed("2026-12-31T23:59:59.999999Z").unwrap() + 1).unwrap(), "20270101T000000000000Z");
        for other in ["2026-03-07 09:05:06Z", "2026-03-07T09:05:06+00:00", "2026-03-07T09:05Z", "2026-03-07"] {
            assert_eq!(committed(other), None, "{other}");
        }
    }

    fn version(number: i64, stated: Option<&str>, color: &str) -> Version {
        let value = J::str(color);
        Version {
            number,
            txn: number * 10,
            transition: format!("t{number}"),
            sequence: number,
            committed: format!("2026-03-0{number}T00:00:00Z"),
            stated: stated.map(str::to_owned),
            values: [("color".to_owned(), (value.clone(), value.canonical()))].into(),
        }
    }

    /// A correction of a past point: it takes the place of the point, and the old revision names the new one.
    #[test]
    fn a_correction_replaces_the_point_that_it_names() {
        let fact = |version, value: &str, corrects| Fact {
            field: "color".into(), version, past: true, at: "2026-02-01".into(), value: Some(J::str(value)), corrects,
        };
        let versions = || vec![version(1, None, "red"), version(2, Some("2026-02-01"), "red"), version(3, None, "red")];
        let line = fold(versions(), vec![fact(2, "blue", None), fact(3, "green", Some(20))]).unwrap();
        let shown = |txn, at: &str| J::obj(line.revision(txn, at).unwrap());
        let old = shown(20, "2026-03-02T00:00:00Z");
        assert_eq!(old.get("past_values"), Some(&J::obj([("color", J::str("blue"))])));
        let J::Arr(later) = old.get("replaced_by").unwrap() else { panic!("a list") };
        assert_eq!(later[0].get("transition_id"), Some(&J::str("t3")));
        let new = shown(30, "2026-03-03T00:00:00Z");
        assert_eq!((new.get("corrects"), new.get("effective_basis")), (Some(&J::str("t2")), Some(&J::str("stated"))));
        assert!(fold(versions(), vec![fact(3, "green", Some(10)), fact(2, "blue", Some(10))]).is_none(), "no live point");
    }
}
