//! Each family that its owner made quiet or put off, and what the families showed lately and what became of it
//! (`review_memory` in the mode `dispositions`, `commands._dispositions_view`).
//!
//! The counts are over every decision of the vault, so only an owner who reads all of it gets them. A sidecar or stored
//! due entries that cannot be read give a reply of their own in Python, with a reason that only its own read can tell.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::path::Path;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{Map, Value};

use crate::calendar::{self, Day, MICROSECONDS_PER_DAY};
use crate::json::J;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, py_strip, Reader};
use crate::store::{Control, Window, STORE_FILE};

use super::decisions::{text, Config, Ledger};
use super::item::stored::{self, Entries};
use super::page;
use super::request::{admit_vault, served, Args, DOORS};
use super::upkeep::view::Sidecar;

const UNKNOWN: &str = "unknown";
/// `datetime(1970, 1, 1)`, in microseconds since the first day of the calendar.
const EPOCH: i64 = 719_162 * MICROSECONDS_PER_DAY;

/// The `dispositions` part of a request's `state` (`read_engine_review_item_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    decisions: Config,
    stored: stored::Rules,
    sidecar: Sidecar,
    window: Bounds,
    /// Every family that a disposition can be recorded for, in the order of their names.
    registered: Vec<String>,
    reason_codes: Vec<String>,
    /// What the reference of a family starts with.
    family: String,
    /// The family whose ledger says that its current set is known although it is empty.
    counted_empty: String,
    /// `envelope.resolved()` as compact JSON, whose keys have an order of their own.
    envelope: String,
}

/// The window of the counts: the worker's clock in UTC, and how many days a caller can name.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Bounds {
    now: String,
    default: i64,
    least: i64,
    most: i64,
}

pub struct Admitted {
    read: read::State,
    state: State,
    envelope: Vec<(String, J)>,
    span: Span,
}

/// Whole days in UTC up to the time of the read. Both ends belong to it.
#[derive(Debug, Clone, Copy)]
struct Span {
    days: i64,
    first: Day,
    last: Day,
    until: i64,
}

impl Span {
    fn of(bounds: &Bounds, days: Option<i64>) -> Result<Span, Reason> {
        let days = days.unwrap_or(bounds.default);
        // Python words the error for a number out of bounds.
        if !(bounds.least..=bounds.most).contains(&days) {
            return Err(Reason::ArgsUnported);
        }
        let until = calendar::instant(&bounds.now).ok_or(Reason::BadFrame)?;
        let last = until / MICROSECONDS_PER_DAY + 1;
        let day = |ordinal| Day::from_ordinal(ordinal).ok_or(Reason::BadFrame);
        Ok(Span { days, first: day(last - days + 1)?, last: day(last)?, until })
    }

    fn holds(&self, at: Option<i64>) -> bool {
        at.is_some_and(|at| ((self.first.ordinal() - 1) * MICROSECONDS_PER_DAY..=self.until).contains(&at))
    }
}

/// `review_state._parse_stamp`: a time that the state holds, in microseconds, or none where Python reads none. A time
/// that this port does not read and Python may goes back.
fn stamp(value: Option<&Value>) -> Result<Option<i64>, Reason> {
    let written = match value {
        None | Some(Value::Null | Value::Bool(_) | Value::Array(_) | Value::Object(_)) => return Ok(None),
        Some(Value::String(written)) => written.as_str(),
        // Python reads the digits of a number as a day.
        Some(Value::Number(_)) => return Err(Reason::PageUnported),
    };
    if let Some(at) = calendar::instant(written).or_else(|| calendar::instant(&format!("{written}Z"))) {
        return Ok(Some(at));
    }
    if let Some(day) = calendar::iso_date(written) {
        return Ok(Some((day.ordinal() - 1) * MICROSECONDS_PER_DAY));
    }
    // A time starts with a day in one of its spellings.
    let starts = |length| written.get(..length).and_then(calendar::iso_date).is_some();
    if [7, 8, 10].into_iter().any(starts) { Err(Reason::PageUnported) } else { Ok(None) }
}

/// `datetime.fromtimestamp(seconds, UTC)`.
fn moment(seconds: f64) -> Result<i64, Reason> {
    if !(0.0..=253_402_300_799.0).contains(&seconds) {
        return Err(Reason::IndexMissing);
    }
    Ok(EPOCH + seconds.trunc() as i64 * 1_000_000 + (seconds.fract() * 1e6).round_ties_even() as i64)
}

pub fn admit(request: &Request, args: &Args) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &DOORS)?;
    let state = request.state.get("dispositions").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    admit_vault(&read)?;
    args.only(&["window_days"])?;
    let span = Span::of(&state.window, args.number("window_days")?)?;
    let Some(J::Obj(envelope)) = J::from_compact(&state.envelope) else { return Err(Reason::BadFrame) };
    Ok(Admitted { read, state, envelope, span })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let (read, state) = (&admitted.read, &admitted.state);
    let control = window.control();
    read::custody_known(window, read, &control)?;
    let sidecar = &state.sidecar.file;
    if !window.granted(sidecar) {
        return Err(Reason::IndexMissing);
    }
    state.sidecar.free(&request.store.root)?;
    window.read(Path::new(STORE_FILE))?;
    window.read(sidecar)?;
    let window: &Window = window;
    let members = window.opened(sidecar)?;
    // Python refuses the whole file for a row that this read refuses.
    state.sidecar.view(members, &control)?;
    let worker = Worker::read(members, &control)?;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state: read };
    let (ledger, mark) = stored::ledger(&state.decisions)?;
    let entries = state.stored.read(&reader)?;

    let rows = rows(state, &ledger)?;
    let mut counts = Counts::new(admitted.span, &entries, &worker);
    counts.empty(&ledger, &state.counted_empty);
    let counts = counts.over(&ledger, &worker)?;
    let (span, mut envelope) = (admitted.span, admitted.envelope.clone());
    envelope.push(("note".to_owned(), J::str(ENVELOPE)));
    let texts = |texts: &[String]| J::Arr(texts.iter().map(J::str).collect());
    let window_shown = J::obj([
        ("days", J::Int(span.days)),
        ("since", J::Str(span.first.iso())),
        ("through", J::Str(span.last.iso())),
    ]);
    let effect = J::obj([
        ("dreamer_sidecar", J::str("readable")),
        ("window", window_shown),
        ("sources", J::obj(SOURCES.map(|(name, told)| (name, J::str(told))))),
        ("note", J::str(EFFECT)),
        ("families", counts.families),
        ("unattributed", counts.unattributed),
    ]);
    let reply = J::obj([
        ("dispositions", rows),
        ("effect", effect),
        ("registered_families", texts(&state.registered)),
        ("reason_codes", texts(&state.reason_codes)),
        ("note", J::str(QUIET)),
        ("envelope", J::Obj(envelope)),
    ]);
    control.stop_reason().map_or(Ok(()), Err)?;
    let records = counts.pages.iter().map(|path| Ok(page::record(path, revision(&reader, path)?)));
    let records = records.collect::<Result<Vec<_>, Reason>>()?;
    let revision = window.commit_seq;
    stored::unchanged(&state.decisions, mark)?;
    // A rule that came while the rows were read can hide a page that is counted here.
    read::governance_inert(&read.vault)?;
    Ok(served(request, reply, records, revision))
}

/// The revision that the store has of a page, or 0 for one that it does not have.
pub fn revision(reader: &Reader, path: &str) -> Result<i64, Reason> {
    let held: Option<i64> = reader
        .conn
        .prepare_cached("SELECT revision FROM store_pages WHERE path = ?")
        .and_then(|mut page| page.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::StoreError))?;
    Ok(held.unwrap_or(0))
}

/// The families that are quiet or off, by their names. The state can hold families that no code knows any more.
fn rows(state: &State, ledger: &Ledger) -> Result<J, Reason> {
    let empty = Map::new();
    let held = ledger.section("dispositions").unwrap_or(&empty);
    let mut shipped = Map::new();
    for (family, disposition) in &state.decisions.defaults {
        let row = [("disposition", disposition.as_str()), ("why", SHIPPED), ("origin", "default")];
        let row = row.map(|(name, told)| (name.to_owned(), Value::from(told)));
        shipped.insert(family.clone(), Value::Object(row.into_iter().collect()));
    }
    let named: BTreeSet<&String> = shipped.keys().chain(held.keys()).collect();
    let mut rows = Vec::new();
    for family in named {
        let Some(row) = held.get(family).or_else(|| shipped.get(family)).and_then(Value::as_object) else { continue };
        if !state.registered.contains(family) || !matches!(text(row.get("disposition"))?, Some("quiet" | "off")) {
            continue;
        }
        let told = |name: &str| stored::plain(row.get(name));
        rows.push(J::obj([
            ("family", J::str(family)),
            ("ref", J::Str(format!("{}{}", state.family, py_strip(family)))),
            ("disposition", told("disposition")?),
            ("reason", told("reason")?),
            ("why", told("why")?),
            ("updated_at", told("updated_at")?),
            ("origin", told("origin")?),
            ("manual_dismissals", J::Int(ledger.dismissed(family)? as i64)),
        ]));
    }
    Ok(J::Arr(rows))
}

/// What the worker's sidecar says of its own proposals (`dreamer_store.StoreView`).
struct Worker {
    /// The family of each proposal, in whatever state it is.
    families: HashMap<String, String>,
    /// The family, the id and the page of each open one.
    open: Vec<(String, String, String)>,
    /// When each proposal was first delivered.
    first: Vec<(String, f64)>,
}

impl Worker {
    fn read(conn: &Connection, control: &Control) -> Result<Worker, Reason> {
        let failed = |_| control.refusal(Reason::IndexMissing);
        let read = || -> rusqlite::Result<Worker> {
            let mut worker = Worker { families: HashMap::new(), open: Vec::new(), first: Vec::new() };
            let mut rows = conn.prepare_cached("SELECT id, family, state, subject_path FROM candidates")?;
            let mut rows = rows.query([])?;
            while let Some(row) = rows.next()? {
                let (id, family, state): (String, Option<String>, Option<String>) = (row.get(0)?, row.get(1)?, row.get(2)?);
                let family = family.unwrap_or_default();
                if state.as_deref() == Some("open") {
                    worker.open.push((family.clone(), id.clone(), row.get(3)?));
                }
                worker.families.insert(id, family);
            }
            let mut first = conn.prepare_cached("SELECT id, MIN(delivered_at) FROM deliveries GROUP BY id")?;
            worker.first = first.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?.collect::<rusqlite::Result<_>>()?;
            Ok(worker)
        };
        read().map_err(failed)
    }
}

/// One family's row of the counts. None is a number that nobody knows.
#[derive(Default)]
struct Row {
    surfaced: i64,
    dismissed: i64,
    snoozed: i64,
    known: Option<(i64, i64)>,
}

struct Counts<'a> {
    span: Span,
    /// The page of each item that stands now, by its family.
    current: BTreeMap<String, HashMap<&'a str, &'a str>>,
    /// The items whose standing Python checks again when it reads them.
    checked: BTreeMap<&'a str, HashSet<&'a str>>,
}

struct Counted {
    families: J,
    unattributed: J,
    /// The pages of the items that are counted as open.
    pages: BTreeSet<String>,
}

impl<'a> Counts<'a> {
    fn new(span: Span, entries: &'a Entries, worker: &'a Worker) -> Counts<'a> {
        let mut counts = Counts { span, current: BTreeMap::new(), checked: BTreeMap::new() };
        for (family, entries) in &entries.0 {
            let (_, checked) = stored::standing(entries);
            let plain = entries.iter().filter(|entry| !entry.component);
            let ids = plain.map(|entry| (stored::ref_id(&entry.reference), entry.path.as_str()));
            counts.current.insert(family.clone(), ids.collect());
            counts.checked.insert(family, checked.into_iter().collect());
        }
        for (family, id, page) in &worker.open {
            counts.current.entry(family.clone()).or_default().insert(id, page);
        }
        for (id, _) in &worker.first {
            if let Some(family) = worker.families.get(id).filter(|family| !family.is_empty()) {
                counts.current.entry(family.clone()).or_default();
            }
        }
        counts
    }

    /// A category without entries is absent from the stored ones. Its items that were shown are still counted as gone.
    fn empty(&mut self, ledger: &Ledger, family: &str) {
        let shown = ledger.section("surfaced").into_iter().flat_map(Map::values);
        if shown.filter_map(|row| row.get("family")).any(|named| named.as_str() == Some(family)) {
            self.current.entry(family.to_owned()).or_default();
        }
    }

    /// `review_state.effect_counts`.
    fn over(self, ledger: &Ledger, worker: &Worker) -> Result<Counted, Reason> {
        let records: Vec<&Map<String, Value>> =
            ledger.section("records").into_iter().flat_map(Map::values).filter_map(Value::as_object).collect();
        let item = |row: &Map<String, Value>| text(row.get("item_id")).map(|id| id.unwrap_or_default().to_owned());
        let decided = records.iter().map(|row| item(row)).collect::<Result<HashSet<String>, Reason>>()?;

        let mut first: HashMap<(Option<String>, String), i64> = HashMap::new();
        let mut note = |family: Option<&str>, id: &str, at: Option<i64>| {
            if let Some(at) = at {
                let held = first.entry((family.map(str::to_owned), id.to_owned())).or_insert(at);
                *held = at.min(*held);
            }
        };
        for (key, row) in ledger.section("surfaced").into_iter().flatten() {
            let Some(row) = row.as_object() else { continue };
            note(text(row.get("family"))?, key.split(':').next().unwrap_or_default(), stamp(row.get("first_surfaced_at"))?);
        }
        for (id, at) in &worker.first {
            if let Some(family) = worker.families.get(id).filter(|family| !family.is_empty()) {
                note(Some(family), id, Some(moment(*at)?));
            }
        }

        let attributed: HashSet<&String> = first.keys().filter(|(family, _)| family.is_some()).map(|(_, id)| id).collect();
        let mut families: BTreeMap<String, Row> = BTreeMap::new();
        let (mut pages, mut unattributed) = (BTreeSet::new(), Row::default());
        let fresh = |family: &str| Row { known: self.current.contains_key(family).then_some((0, 0)), ..Row::default() };
        for ((family, id), at) in &first {
            if !self.span.holds(Some(*at)) {
                continue;
            }
            let Some(family) = family else {
                unattributed.surfaced += i64::from(!attributed.contains(id));
                continue;
            };
            let row = families.entry(family.clone()).or_insert_with(|| fresh(family));
            row.surfaced += 1;
            let (Some((cleared, open)), Some(current)) = (&mut row.known, self.current.get(family)) else { continue };
            if decided.contains(id) {
                continue;
            }
            match current.get(id.as_str()) {
                Some(page) => {
                    *open += 1;
                    pages.insert((*page).to_owned());
                }
                None if self.checked.get(family.as_str()).is_some_and(|ids| ids.contains(id.as_str())) => {
                    return Err(Reason::NotPorted);
                }
                None => *cleared += 1,
            }
        }

        type Column = fn(&mut Row) -> &mut i64;
        let columns: [(&str, Column); 2] = [("dismiss", |row| &mut row.dismissed), ("snooze", |row| &mut row.snoozed)];
        for (action, column) in columns {
            let mut named: BTreeMap<&str, HashSet<String>> = BTreeMap::new();
            let mut bare = HashSet::new();
            for row in &records {
                let manual = row.get("origin").is_none_or(|origin| origin.as_str() == Some("manual"));
                let same = row.get("action").and_then(Value::as_str) == Some(action);
                if !same || !manual || !self.span.holds(stamp(row.get("updated_at"))?) {
                    continue;
                }
                match text(row.get("family"))? {
                    Some(family) => named.entry(family).or_default().insert(item(row)?),
                    None => bare.insert(item(row)?),
                };
            }
            for (family, items) in &named {
                *column(families.entry((*family).to_owned()).or_insert_with(|| fresh(family))) = items.len() as i64;
            }
            // A record that two families share has no family. Their own records have.
            bare.retain(|id| !named.values().any(|items| items.contains(id)));
            *column(&mut unattributed) = bare.len() as i64;
        }

        let number = |count: Option<i64>| count.map_or(J::str(UNKNOWN), J::Int);
        let families = families.into_iter().map(|(family, row)| {
            let shown = J::obj([
                ("surfaced", J::Int(row.surfaced)),
                ("dismissed", J::Int(row.dismissed)),
                ("snoozed", J::Int(row.snoozed)),
                ("cleared", number(row.known.map(|(cleared, _)| cleared))),
                ("acted", J::str(UNKNOWN)),
                ("open", number(row.known.map(|(_, open)| open))),
            ]);
            (family, shown)
        });
        Ok(Counted {
            families: J::Obj(families.collect()),
            unattributed: J::obj([
                ("surfaced", J::Int(unattributed.surfaced)),
                ("dismissed", J::Int(unattributed.dismissed)),
                ("snoozed", J::Int(unattributed.snoozed)),
            ]),
            pages,
        })
    }
}

const SHIPPED: &str = "ships with this disposition until `normal` is set";
const QUIET: &str = "A quiet family is silent on the daily surface and on every carrier, and still reviewable by naming \
                     its category. It is not evidence the family is clean.";
const ENVELOPE: &str = "Action classes, not signal families. An envelope `off` means the agent does not initiate that \
                        class on its own; it never blocks an explicit request. A family `off` is the review-state \
                        decision listed above. A ceiling is product law: no level, override or adaptation authorizes \
                        behaviour above it.";
const SOURCES: [(&str, &str); 6] = [
    (
        "surfaced",
        "a lower bound: identities first stamped on the first-surfaced ledger in the window, so an item shown where \
         nothing is recorded is not counted; for upkeep families, first deliveries recorded in the dreamer's sidecar",
    ),
    ("dismissed", "manual dismiss decisions updated in the window, counted by item"),
    ("snoozed", "manual snooze decisions updated in the window, counted by item"),
    (
        "cleared",
        "surfaced in the window, no decision recorded, and no longer in the family's current set (the stored due-state \
         projection, or the dreamer's open candidates); unknown where only an audit could list it",
    ),
    (
        "acted",
        "unknown: current citation or queue state does not prove an action after surfacing; no matching mutation receipt \
         is recorded here",
    ),
    ("open", "surfaced in the window, no decision recorded, still in the current set"),
];
const EFFECT: &str = "The window is whole UTC days, today included: events count from `since` 00:00Z through the time of \
                      this read. Cleared is not acted: deleting or withholding a page clears an item too. Only surfaces \
                      that stamp the first-surfaced ledger or record a dreamer delivery are counted, and a family absent \
                      here surfaced nothing recorded in the window. When the dreamer's sidecar is not readable, every \
                      upkeep family is listed with what it holds as unknown and an unknown_reason. Rows written before \
                      families were stamped are unattributed.";

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn span(now: &str, days: i64) -> Span {
        Span::of(&Bounds { now: now.into(), default: 7, least: 1, most: 90 }, Some(days)).unwrap()
    }

    /// An event at the first moment of the first day counts, and one at the moment of the read too.
    #[test]
    fn both_ends_of_the_window_belong_to_it() {
        let span = span("2026-03-02T09:30:00.000005+00:00", 2);
        assert_eq!((span.first.iso(), span.last.iso()), ("2026-03-01".into(), "2026-03-02".into()));
        for (at, held) in [
            ("2026-03-01T00:00:00Z", true),
            ("2026-02-28T23:59:59.999999Z", false),
            ("2026-03-01", true),
            ("2026-03-01T01:00:00+01:00", true),
            ("2026-03-01T00:59:59+01:00", false),
            ("2026-03-02T09:30:00.000005", true),
            ("2026-03-02 09:30:00.000006", false),
        ] {
            assert_eq!(span.holds(stamp(Some(&json!(at))).unwrap()), held, "{at}");
        }
        assert!(!span.holds(None));
    }

    #[test]
    fn a_time_that_only_python_reads_goes_back() {
        for none in [json!(null), json!(""), json!("soon"), json!("2026-3-1"), json!(true), json!(["2026-03-01"])] {
            assert_eq!(stamp(Some(&none)), Ok(None), "{none}");
        }
        for odd in [json!("2026-03-01T24:00"), json!("2026-03-01T09"), json!("2026-W09-7T10:00"), json!(20260301)] {
            assert_eq!(stamp(Some(&odd)), Err(Reason::PageUnported), "{odd}");
        }
    }

    /// The expected moments are Python's: it rounds half a microsecond to the even one.
    #[test]
    fn a_delivery_has_pythons_microsecond() {
        let at = |text: &str| calendar::instant(text);
        assert_eq!(moment(0.0).ok(), at("1970-01-01T00:00:00Z"));
        assert_eq!(moment(1_772_350_200.25).ok(), at("2026-03-01T07:30:00.25Z"));
        assert_eq!(moment(1.9999999).ok(), at("1970-01-01T00:00:02Z"));
        assert_eq!((moment(-1.0), moment(f64::NAN)), (Err(Reason::IndexMissing), Err(Reason::IndexMissing)));
    }
}
