//! The agenda's reading of the store (`agenda.read`).
//!
//! Python classifies every open row of every plan on each recall. Here each collection's part of it is held: a commit to
//! the collection, a new day or a changed vocabulary makes it again, and another collection's commit does not.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};

use rusqlite::{named_params, Row};

use crate::calendar;
use crate::cells::{Fault, Memo};
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{canonical_uuid, part_id, Reader};
use crate::rows::{Cells, Stored};
use crate::sha256;

use super::super::manifest::Manifest;
use super::block::{Plan, Reading, Shown};
use super::day::{Bound, Kind, Today, When};
use super::rows::{choose, Dated, Placed, Tally, AGREED, ENDED};
use super::Rules;

#[path = "legacy.rs"]
mod legacy;

/// The state of a collection that decides its tally.
#[derive(Clone, Debug, Default, PartialEq)]
struct Stamp {
    generation: i64,
    audit_head: Option<String>,
    manifest: String,
    built_through: i64,
}

/// The tallies of one day under one set of rules, by collection.
struct Held {
    day: Today,
    rules: Arc<Rules>,
    tallies: HashMap<String, (Stamp, Arc<Tally>)>,
}

static HELD: LazyLock<Mutex<Option<Held>>> = LazyLock::new(Mutex::default);

/// A collection of the store.
pub struct Source {
    pub id: String,
    /// The path of its manifest.
    path: String,
    pub manifest: Arc<Manifest>,
    /// Whether its index of dates is ready, and why not. None for a collection without a state row.
    pub index: Option<(bool, String)>,
    encoding: String,
    missing_layout: bool,
    stamp: Stamp,
}

#[cfg(test)]
impl Source {
    pub fn test(id: String, manifest: Arc<Manifest>, index: Option<(bool, String)>) -> Source {
        Source {
            id, path: String::new(), manifest, index, encoding: String::new(), missing_layout: false,
            stamp: Stamp::default(),
        }
    }
}

/// A chosen row as the store holds it now.
pub struct Named {
    pub title: String,
    pub id: String,
    /// The key and the version of the row in the store, which its record names.
    pub key: String,
    pub version: i64,
    pub deferral: Option<(J, J)>,
}

/// `date_index.UPGRADE`, the cause of a collection that has no state row yet, and of one that this build does not know.
const UPGRADE: &str = "upgrade";

pub fn read(reader: &Reader, rules: &Arc<Rules>, day: &Today) -> Result<Reading, Reason> {
    gather(
        &collections(reader)?,
        rules,
        day,
        |source| tally(reader, rules, day, source),
        |source, rows, names| name(reader, rules, source, rows, names),
    )
}

/// The whole agenda of the collections, from the tally of each one and the names of the rows that are chosen of all.
pub fn gather(
    all: &[Source],
    rules: &Rules,
    day: &Today,
    tally: impl Fn(&Source) -> Result<Arc<Tally>, Reason>,
    name: impl Fn(&Source, &[i64], &mut HashMap<i64, Named>) -> Result<(), Reason>,
) -> Result<Reading, Reason> {
    let mut reading = Reading { day: day.label.clone(), today: day.iso.clone(), ..Reading::default() };
    let mut read: BTreeMap<&str, (&Source, Arc<Tally>)> = BTreeMap::new();
    for source in all.iter().filter(|source| !source.manifest.derived) {
        let manifest = &source.manifest;
        // Python admits the collection before using the date index. An absent ready mapping gives a gap by id.
        let dated = manifest.planning || manifest.dated.is_some();
        if source.missing_layout && (dated || source.index.is_some() || manifest.follow_up.is_some()) {
            reading.unavailable.insert(source.id.clone());
            reading.from.push((source.path.clone(), source.id.clone(), source.stamp.generation));
            continue;
        }
        // Whether the block can name the collection or count a row of it, so that the door decides its release.
        let mut told = manifest.planning || manifest.follow_up.is_some();
        if !manifest.planning && manifest.follow_up.is_some() {
            reading.in_records.insert(manifest.title.clone());
        }
        if dated && source.index.as_ref().is_some_and(|(ready, _)| *ready) {
            let tally = tally(source)?;
            told |= tally.closed > 0 || tally.counts.iter().any(|count| *count > 0);
            add(&mut reading, source, &tally, rules);
            read.insert(&source.id, (source, tally));
        } else if dated {
            told = true;
            let causes = &rules.texts.causes;
            let cause = source.index.as_ref().and_then(|(_, cause)| causes.get(cause)).or_else(|| causes.get(UPGRADE));
            reading.warming.insert(format!("{} ({})", manifest.title, cause.ok_or(Reason::BadFrame)?));
        }
        if told {
            reading.from.push((source.path.clone(), source.id.clone(), source.stamp.generation));
        }
    }
    let chosen = choose(read.iter().map(|(id, (_, tally))| (*id, &**tally)), rules.kept);
    let mut wanted: BTreeMap<&str, Vec<i64>> = BTreeMap::new();
    for (id, placed) in [&chosen.live, &chosen.ended, &chosen.agreed].into_iter().flatten() {
        wanted.entry(id).or_default().push(placed.row.row);
    }
    let mut names = HashMap::new();
    for (id, rows) in wanted {
        let source = read[id].0;
        name(source, &rows, &mut names)?;
        // The block shows a row by its short id alone, so the door needs the row that the id is made of.
        let named = rows.iter().filter_map(|row| names.get(row));
        reading.from.extend(named.map(|named| (source.path.clone(), named.key.clone(), named.version)));
    }
    let shown = |(id, placed): &(&str, &Placed)| shown(read[id].0, placed, &names, day);
    reading.live = chosen.live.iter().map(shown).collect::<Result<_, _>>()?;
    for (row, (_, placed)) in reading.live.iter_mut().zip(&chosen.live) {
        row.raised = chosen.raised.contains(&placed.row.row);
    }
    reading.agreed = chosen.agreed.iter().map(shown).collect::<Result<_, _>>()?;
    let ended: Vec<Shown> = chosen.ended.iter().map(shown).collect::<Result<_, _>>()?;
    reading.ended = ended.into_iter().map(|row| row.title).filter(|title| !title.is_empty()).collect();
    Ok(reading)
}

/// Add what one collection holds to the whole agenda (`agenda._count` and `_follow_gap`).
fn add(reading: &mut Reading, source: &Source, tally: &Tally, rules: &Rules) {
    let Source { id, manifest, .. } = source;
    let title = &manifest.title;
    for (sum, count) in reading.counts.iter_mut().zip(tally.counts) {
        *sum += count;
    }
    reading.closed += tally.closed;
    *reading.per.entry(title.clone()).or_default() += tally.counts[..ENDED].iter().sum::<i64>();
    if !manifest.planning {
        return;
    }
    let values = &rules.values;
    reading.agreed_values.clone_from(&values.agreed);
    reading.open_statuses = values.open.iter().filter(|status| !values.awaits.contains(status)).cloned().collect();
    reading.plans.insert(
        id.clone(),
        Plan { title: title.clone(), follow_up: manifest.follow_up.clone(), agreed: tally.counts[AGREED] },
    );
    if manifest.undated(&rules.window_start) {
        reading.undated.insert(title.clone());
    }
    reading.statuses.extend(tally.strange.iter().cloned());
    reading.put_off += tally.put_off;
    reading.unknown += tally.unknown;
    if tally.undeclared > 0 {
        *reading.undeclared.entry(title.clone()).or_default() += tally.undeclared;
        if !manifest.follow_up.as_ref().is_some_and(|follow_up| follow_up.answers()) {
            reading.unanswered.insert(title.clone());
        }
    }
}

fn collections(reader: &Reader) -> Result<Vec<Source>, Reason> {
    let fail = reader.fail(Reason::StoreError);
    let mut statement = reader
        .conn
        .prepare_cached(
            "SELECT c.collection_id,c.encoding,c.generation,c.audit_head,m.manifest_hash,s.built_through,s.ready,s.cause,\
             c.manifest_path,CASE WHEN c.encoding='typed-v2' THEN NOT EXISTS( \
                SELECT 1 FROM typed_encoding_mappings t WHERE t.collection_id=c.collection_id AND t.state='ready' \
             ) ELSE 0 END \
             FROM collections c JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
             LEFT JOIN item_date_state s ON s.collection_id=c.collection_id",
        )
        .map_err(&fail)?;
    let mut rows = statement.query([]).map_err(&fail)?;
    let mut found = Vec::new();
    while let Some(row) = rows.next().map_err(&fail)? {
        let listed = |row: &Row| -> rusqlite::Result<_> {
            let ready: Option<bool> = row.get(6)?;
            let index = ready.map(|ready| Ok::<_, rusqlite::Error>((ready, row.get(7)?))).transpose()?;
            let stamp = Stamp {
                generation: row.get(2)?,
                audit_head: row.get(3)?,
                manifest: row.get(4)?,
                built_through: row.get::<_, Option<i64>>(5)?.unwrap_or_default(),
            };
            Ok((row.get::<_, String>(0)?, row.get(1)?, stamp, index, row.get(8)?, row.get(9)?))
        };
        let (id, encoding, stamp, index, path, missing_layout) = listed(row).map_err(&fail)?;
        let manifest = manifest(reader, &id, &stamp.manifest)?;
        found.push(Source { id, path, manifest, index, encoding, missing_layout, stamp });
    }
    Ok(found)
}

/// The manifest that a collection of the store has now, whose hash the caller read.
pub fn manifest(reader: &Reader, id: &str, hash: &str) -> Result<Arc<Manifest>, Reason> {
    Manifest::held(hash, reader.control, || {
        reader
            .conn
            .query_row(
                "SELECT m.manifest_text,m.schema_json FROM collections c JOIN collection_manifests m \
                 ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version WHERE c.collection_id=?",
                [id],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .map_err(reader.fail(Reason::StoreError))
    })
}

fn tally(reader: &Reader, rules: &Arc<Rules>, day: &Today, source: &Source) -> Result<Arc<Tally>, Reason> {
    let Source { id, stamp, manifest, .. } = source;
    let current = |held: &Held| held.day == *day && *held.rules == **rules;
    let lock = || HELD.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((known, tally)) = lock().as_ref().filter(|held| current(held)).and_then(|held| held.tallies.get(id)) {
        if known == stamp {
            return Ok(tally.clone());
        }
    }
    let tally = Arc::new(match &manifest.dated {
        _ if manifest.planning => {
            let rows = open_rows(reader, id, &rules.values.open)?;
            let paired = manifest.paired(&rules.window_end);
            let mut tally = Tally::plan(rows, day, &rules.values, manifest.follow_up.as_ref(), paired, rules.kept);
            tally.strange = statuses(reader, id)?;
            tally.strange.retain(|status| !rules.values.statuses.contains(status));
            tally
        }
        Some(dates) => Tally::records(upcoming(reader, id, day)?, day, &dates.closed, rules.kept),
        None => return Err(Reason::CollectionShape),
    });
    let mut held = lock();
    if !held.as_ref().is_some_and(current) {
        *held = Some(Held { day: day.clone(), rules: rules.clone(), tallies: HashMap::new() });
    }
    if let Some(held) = held.as_mut() {
        held.tallies.insert(id.clone(), (stamp.clone(), tally.clone()));
    }
    Ok(tally)
}

const COLUMNS: &str = "row_id,status,starts,starts_kind,finishes,finishes_kind,due,due_kind,commitment,follow_owner,\
                       deferred,deferred_kind";

fn dated(row: &Row) -> rusqlite::Result<Dated> {
    let when = |at: usize| -> rusqlite::Result<Option<When>> {
        let kind = match row.get_ref(at + 1)?.as_str_or_null()? {
            None => return Ok(None),
            Some("date") => Kind::Date,
            Some(_) => Kind::Instant,
        };
        Ok(Some(When { text: row.get(at)?, kind }))
    };
    Ok(Dated {
        row: row.get(0)?,
        status: row.get(1)?,
        starts: when(2)?,
        finishes: when(4)?,
        due: when(6)?,
        commitment: row.get(8)?,
        owner: row.get(9)?,
        deferred: when(10)?,
        ending: false,
    })
}

fn open_rows(reader: &Reader, id: &str, open: &[String]) -> Result<Vec<Dated>, Reason> {
    let fail = reader.fail(Reason::StoreError);
    let open = serde_json::to_string(open).map_err(|_| Reason::BadFrame)?;
    let mut statement = reader
        .conn
        .prepare_cached(&format!(
            "SELECT {COLUMNS} FROM item_dates WHERE family='planning' AND collection_id=? \
             AND status IN (SELECT value FROM json_each(?))"
        ))
        .map_err(&fail)?;
    let found = statement.query_map([id, &open], dated).map_err(&fail)?.collect::<Result<_, _>>().map_err(&fail);
    found
}

/// The statuses that a plan's rows have. Each step seeks the next one on the index, so this costs the number of
/// statuses and not of rows.
fn statuses(reader: &Reader, id: &str) -> Result<Vec<String>, Reason> {
    let fail = reader.fail(Reason::StoreError);
    let mut statement = reader
        .conn
        .prepare_cached(
            "WITH RECURSIVE seen(status) AS (\
             SELECT MIN(status) FROM item_dates WHERE family='planning' AND collection_id=?1 \
             UNION ALL SELECT (SELECT MIN(status) FROM item_dates WHERE family='planning' AND collection_id=?1 \
             AND status>seen.status) FROM seen WHERE seen.status IS NOT NULL) \
             SELECT status FROM seen WHERE status IS NOT NULL",
        )
        .map_err(&fail)?;
    let found = statement.query_map([id], |row| row.get(0)).map_err(&fail)?.collect::<Result<_, _>>().map_err(&fail);
    found
}

/// The rows of one collection that a date in the days ahead can name, each by a seek (`agenda._RECORDS_UPCOMING`).
static UPCOMING: LazyLock<String> = LazyLock::new(|| {
    let kinds = [("date", "d"), ("datetime", "t")];
    let mut seeks = Vec::new();
    for role in ["starts", "due"] {
        for (kind, bound) in kinds {
            seeks.push(format!(
                "SELECT row_id FROM item_dates WHERE family='records' AND collection_id=:id AND {role}_kind='{kind}' \
                 AND {role}>=:{bound}0 AND {role}<:{bound}8"
            ));
        }
    }
    for (role, index) in [("starts", "start"), ("finishes", "finish")] {
        for (finish_kind, finish) in kinds {
            for (start_kind, start) in kinds {
                seeks.push(format!(
                    "SELECT row_id FROM json_each(:{role}_{finish}) AS pivot \
                     CROSS JOIN item_dates INDEXED BY item_dates_window_by_{index} \
                     WHERE family='records' AND collection_id=:id AND window_pivot IS NOT NULL \
                     AND window_pivot=pivot.value AND finishes_kind='{finish_kind}' AND finishes>=:{finish}0 \
                     AND starts_kind='{start_kind}' AND starts<:{start}0"
                ));
            }
        }
    }
    format!("SELECT {COLUMNS} FROM item_dates WHERE row_id IN ({})", seeks.join(" UNION ALL "))
});

fn upcoming(reader: &Reader, id: &str, day: &Today) -> Result<Vec<Dated>, Reason> {
    let fail = reader.fail(Reason::StoreError);
    let [(_, d0), (_, t0)] = day.bounds(Bound::Today);
    let [(_, d8), (_, t8)] = day.bounds(Bound::Beyond);
    let [d, t] = [d0, t0].map(|bound| bound.get(..10).and_then(calendar::iso_date).map(calendar::Day::ordinal));
    let (d, t) = (d.ok_or(Reason::BadFrame)?, t.ok_or(Reason::BadFrame)?);
    let pivots: BTreeSet<i64> = [d, t].into_iter().flat_map(pivots).collect();
    // On the earlier side of a finish bound a window is sought by its finish, and on the later side by its start.
    let split = |bound: i64, later: bool| {
        J::Arr(pivots.iter().filter(|pivot| (**pivot > bound) == later).map(|pivot| J::Int(*pivot)).collect()).canonical()
    };
    let mut statement = reader.conn.prepare_cached(&UPCOMING).map_err(&fail)?;
    let found = statement
        .query_map(
            named_params! {
                ":id": id, ":d0": d0, ":d8": d8, ":t0": t0, ":t8": t8,
                ":starts_d": split(d, true), ":starts_t": split(t, true),
                ":finishes_d": split(d, false), ":finishes_t": split(t, false),
            },
            dated,
        )
        .map_err(&fail)?
        .collect::<Result<_, _>>()
        .map_err(&fail);
    found
}

/// `date_index.window_pivots`: the pivots of the windows that can contain a day.
fn pivots(day: i64) -> impl Iterator<Item = i64> {
    // The bits of the calendar's last day.
    const BITS: u32 = i64::BITS - (calendar::COORDINATE_LIMIT / calendar::MICROSECONDS_PER_DAY).leading_zeros();
    std::iter::once(day).chain((0..BITS).map(move |bit| ((day >> bit) | 1) << bit))
}

/// Read the title, the id and the deferral of a collection's chosen rows, in one statement (`agenda._title`).
fn name(
    reader: &Reader, rules: &Rules, source: &Source, rows: &[i64], names: &mut HashMap<i64, Named>,
) -> Result<(), Reason> {
    let Source { id, manifest, encoding, .. } = source;
    let fail = reader.fail(Reason::StoreError);
    let fault = |fault| match fault {
        Fault::Cell(_) => Reason::PageUnported,
        Fault::Sql(error) => fail(error),
    };
    let label = if manifest.planning {
        Some(&rules.title_field)
    } else {
        manifest.dated.as_ref().and_then(|dated| dated.label.as_ref())
    };
    let mut labels: Vec<&str> = label.map_or_else(
        || manifest.natural_key.iter().map(String::as_str).collect(),
        |label| vec![label.as_str()],
    );
    labels.retain(|name| manifest.declares(name));
    let deferral = manifest.follow_up.as_ref().filter(|_| manifest.planning).and_then(|follow_up| {
        Some([follow_up.deferred_until.as_deref()?, follow_up.deferral_note.as_deref()?])
    });
    let mut fields = labels.clone();
    fields.extend(deferral.iter().flatten());
    enum Payload {
        Current(Stored),
        Legacy(legacy::Legacy),
    }
    let payload = if encoding == "typed-v1" {
        Payload::Legacy(legacy::Legacy::open(reader, id, &fields)?)
    } else {
        Payload::Current(Stored::open(reader.conn, id, encoding).map_err(&fail)?.ok_or(Reason::CollectionShape)?)
    };
    let (source, columns, current) = match &payload {
        Payload::Current(stored) => (stored.join(), stored.columns(&fields), stored.current()),
        Payload::Legacy(legacy) => (legacy.source.clone(), legacy.columns.clone(), "i.row_version=q.row_version"),
    };
    let mut statement = reader
        .conn
        .prepare(&format!(
            "SELECT i.row_id,i.item_key,i.row_version,i.payload_hash,i.natural_key,{current},{columns} FROM {source} \
             WHERE i.collection_id=? AND i.row_id IN (SELECT value FROM json_each(?))",
        ))
        .map_err(&fail)?;
    let wanted = serde_json::to_string(rows).map_err(|_| Reason::StoreError)?;
    let memo = Memo::default();
    let mut rows = statement.query([id, &wanted]).map_err(&fail)?;
    while let Some(row) = rows.next().map_err(&fail)? {
        if !row.get::<_, Option<bool>>(5).map_err(&fail)?.unwrap_or(false) {
            return Err(Reason::PageUnported);
        }
        let key: String = row.get(1).map_err(&fail)?;
        if !canonical_uuid(&key) {
            return Err(Reason::PageUnported);
        }
        let (version, payload_hash): (i64, String) = (row.get(2).map_err(&fail)?, row.get(3).map_err(&fail)?);
        let named = ["exomem-collection-row:v1", id, &key, &version.to_string(), &payload_hash].join("\0");
        enum Selected<'a> {
            Current(Cells<'a>),
            Legacy(Vec<J>),
        }
        let selected = match &payload {
            Payload::Current(stored) => Selected::Current(stored.cells(row, 6, &fields, DECODED).map_err(fault)?),
            Payload::Legacy(layout) => Selected::Legacy(layout.values(row, 6, &fields).map_err(fault)?),
        };
        let value = |at: usize| match &selected {
            Selected::Current(cells) => cells.value(reader.conn, &memo, row, at, fields[at]).map_err(fault),
            Selected::Legacy(values) => values.get(at).cloned().ok_or(Reason::PageUnported),
        };
        let mut parts = Vec::new();
        for at in 0..labels.len() {
            parts.extend(text(&value(at)?)?);
        }
        let mut title = parts.join(" \u{b7} ");
        if title.is_empty() && label.is_none() {
            title = row.get::<_, Option<String>>(4).map_err(&fail)?.unwrap_or_default();
        }
        let deferral = match deferral {
            None => None,
            Some(_) => {
                let (until, words) = (value(labels.len())?, value(labels.len() + 1)?);
                let holds = |value: &J| !matches!(value, J::Null) && !matches!(value, J::Str(text) if text.is_empty());
                (holds(&until) && holds(&words)).then_some((until, words))
            }
        };
        let id = part_id(&key, &sha256::hex_digest(named.as_bytes()));
        names.insert(row.get(0).map_err(&fail)?, Named { title, id, key, version, deferral });
    }
    Ok(())
}

/// `reductions._MAX_DECODE_BYTES`.
const DECODED: usize = 256 * 1024;

/// Python's `str` of a value in a title. None for one that the row lacks.
pub fn text(value: &J) -> Result<Option<String>, Reason> {
    Ok(Some(match value {
        J::Null => return Ok(None),
        J::Str(text) => text.clone(),
        J::Bool(true) => "True".to_owned(),
        J::Bool(false) => "False".to_owned(),
        J::Int(_) | J::Big(_) | J::Float(_) => {
            let mut out = String::new();
            value.write_compact(&mut out, false);
            out
        }
        J::Arr(_) | J::Obj(_) => return Err(Reason::PageUnported),
    }))
}

/// A chosen row as the block shows it. One that the store no longer has keeps its place without a title.
fn shown(source: &Source, placed: &Placed, names: &HashMap<i64, Named>, day: &Today) -> Result<Shown, Reason> {
    let Placed { part, row } = placed;
    let mut shown = Shown { part: *part, collection: source.id.clone(), state: row.status.clone(), ..Shown::default() };
    let Some(named) = names.get(&row.row) else {
        return Ok(shown);
    };
    let local = |when: &Option<When>| when.as_ref().map(|when| day.local(when)).transpose();
    shown.title.clone_from(&named.title);
    shown.id = Some(named.id.clone());
    shown.label = Some(source.manifest.title.clone());
    shown.starts = local(&row.starts)?;
    shown.due = local(&row.due)?;
    // A window that ends where it starts shows its start alone.
    let same = matches!((&row.starts, &row.finishes), (Some(starts), Some(finishes)) if starts.text == finishes.text);
    shown.ends = if same { None } else { local(&row.finishes)? };
    shown.ending = row.ending;
    if row.ending {
        std::mem::swap(&mut shown.ends, &mut shown.due);
    }
    if *part == AGREED && row.deferred.is_some() {
        shown.deferral.clone_from(&named.deferral);
    }
    Ok(shown)
}
