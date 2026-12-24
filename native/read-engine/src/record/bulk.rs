//! Many rows in one save (`collection_store.bulk_inputs`, `writer.bulk_upsert_records`).
//!
//! The rows are decided in the order of the call. A row that a rule of the batch rejects is left out where the call says
//! `skip`, and the reply names it. Everything that Python words from a value of a row goes back to Python with the whole
//! call, and so does a call that writes nothing. The rows that are left make one transaction with one effect for each.

use std::collections::BTreeMap;

use rusqlite::{params, Connection};
use serde::Deserialize;
use serde_json::{Map, Value};

use super::cited::Sources;
use super::governance::{self, VIEW};
use super::row::{self, Before};
use super::totals::Moved;
use super::{
    chain, is_plain, is_reason, keys, links, object, planned, spans, timeline, totals, transition, values, verify, views,
    Asker, Named, Profile, Target, MAX_WHY_BYTES, WARNINGS,
};
use crate::derive::unicode::{casefold, strip};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape, PageUnported};
use crate::records::{from_value, Kind};
use crate::save::plan::{Plan, Turn};
use crate::save::terminal::dashed;
use crate::save::{Refusal, Request};
use crate::store::Control;

/// The field of a row that also holds what it cites (`records._bulk_sources_field`).
const SOURCES: &str = "sources";
/// What the call says of a rejected row: leave out the row, or the whole call (`bulk_inputs.validate`).
const ABORT: &str = "abort";
const SKIP: &str = "skip";
/// The keys of a row (`records._BULK_STORE_ROW_KEYS`).
const ITEM: &str = "item";
const BODY: &str = "body";
const SOURCE: &str = "source";
const EFFECTIVE: &str = "effective_at";
/// The digits of a batch's id.
const BATCH_DIGITS: usize = 12;
/// `timeline.before_current`: what the reply tells a caller whose time is too early.
const TOO_EARLY: &str = "Adding and bulk upsert change current state only. Record a past value with edit_record and the \
                         same effective_at, or state an effective_at no earlier than each field's latest effective time.";

/// `state.record.bulk` of the frame (`save_state_records.py`).
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The most rows of a call.
    most_rows: usize,
    /// The folders whose pages a row may cite, each with its last slash.
    lanes: Vec<String>,
    /// The folder of the custody of each source.
    custody: String,
}

/// `records.bulk_upsert`.
#[derive(Deserialize)]
pub struct Upsert {
    collection: String,
    rows: Value,
    why: String,
    expected_container_hash: String,
    /// The page that each row without its own cites.
    source: Option<String>,
    on_reject: Option<Value>,
    effective_at: Option<String>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// A row of the call once its values are read.
struct Candidate {
    key: String,
    /// Whether the key is made from the row's natural key.
    is_derived: bool,
    natural_key: Option<String>,
    values: Vec<(String, J)>,
    body: Option<String>,
    /// The place of its page in `Sources`.
    source: usize,
    stated: Option<String>,
}

/// A version that the save writes.
struct Effect {
    key: String,
    natural_key: Option<String>,
    values: Vec<(String, J)>,
    body: String,
    payload: String,
    before: Option<Before>,
    source: usize,
    time: timeline::Write,
}

/// What became of a row: its entry in the reply, and the place of its version among the effects, if it has one.
struct Outcome {
    said: Vec<(&'static str, J)>,
    effect: Option<usize>,
}

/// What each row of a call became, before anything is stored.
struct Batch {
    target: Target,
    links: links::Links,
    sources: Sources,
    effects: Vec<Effect>,
    outcomes: Vec<Outcome>,
    /// The refused rows of the collection, none of which has a key of this save.
    held: Vec<String>,
    why: String,
    id: String,
    request_hash: String,
    /// What each binding of a source names as its cause.
    operation: String,
    transition: String,
    on_reject: &'static str,
    vault: std::path::PathBuf,
    control: Control,
}

pub fn upsert(request: &Request, store: &Connection, call: Upsert) -> Result<Plan, Refusal> {
    require(call.other.values().all(Value::is_null) && is_reason(&call.why), ArgsUnported)?;
    let on_reject = match &call.on_reject {
        None => ABORT,
        Some(Value::String(said)) if said == ABORT => ABORT,
        Some(Value::String(said)) if said == SKIP => SKIP,
        Some(_) => return Err(back(ArgsUnported)),
    };
    let control = request.control();
    let mut named = Named::read(request, store, &call.collection, Profile::Records)?;
    require(call.expected_container_hash == named.target.found.snapshot, ArgsUnported)?;
    let rules = named.rules.bulk.clone();
    let Value::Array(rows) = &call.rows else { return Err(back(ArgsUnported)) };
    require((1..=rules.most_rows).contains(&rows.len()), ArgsUnported)?;
    // A malformed time of the call refuses it, also where each row has a time of its own.
    timeline::check(call.effective_at.as_deref(), request.given.at_ns)?;
    // A link in the key would give the row another key once it has the spelling of the store.
    let target = &named.target;
    let is_link = |name: &String| target.found.fields.iter().any(|(field, spec)| field == name && spec.kind == Kind::Link);
    require(!target.found.natural_key.iter().any(is_link), CollectionShape)?;
    require(!named.links.has_tombstones(), PageUnported)?;

    let mut ids = request.given.ids();
    let mut sources = Sources::new(named.rules.vault.clone(), target.unicode, rules.lanes, rules.custody);
    let mut candidates = Vec::with_capacity(rows.len());
    for row in rows {
        on_time(&control)?;
        candidates.push(candidate(request, store, &mut named, &mut sources, &mut ids, &call, row)?);
    }
    let target = &named.target;
    let refused = refused(store, target)?;
    let batch = ids.take()?.chars().take(BATCH_DIGITS).collect::<String>();
    let (mut effects, mut outcomes) = (Vec::new(), Vec::with_capacity(candidates.len()));
    let mut seen: BTreeMap<String, i64> = BTreeMap::new();
    let count = candidates.len();
    for (at, candidate) in candidates.into_iter().enumerate() {
        on_time(&control)?;
        let index = at as i64;
        let Some(row) = candidate else {
            outcomes.push(rejected(index, "SOURCE_REQUIRED", "a row needs a preserved source reference", Vec::new(), None));
            continue;
        };
        let page = sources.found[row.source].page.as_str();
        let base = base(&row, page);
        let before = Before::cited(store, target, &row.key)?;
        require(!refused.iter().any(|refused| refused.is_of(&row.key, row.natural_key.as_deref())), ArgsUnported)?;
        let late = before.as_ref().map(|before| late(store, target, request, &row, before)).transpose()?.flatten();
        if let Some(late) = late {
            outcomes.push(late.told(index, base));
            continue;
        }
        if let Some(earlier) = seen.get(&row.key).filter(|_| row.is_derived) {
            let said = "an earlier row in this request already holds this natural key";
            outcomes.push(rejected(index, "DUPLICATE_ROW_KEY", said, vec![("duplicate_of", J::Int(*earlier))], Some(base)));
            continue;
        }
        let holders = holders(store, target, &row)?;
        if !holders.is_empty() {
            let said = "an existing item already holds this natural key under another identity";
            let holders = vec![("item_keys", J::Arr(holders.into_iter().map(J::Str).collect()))];
            outcomes.push(rejected(index, "RECORD_NATURAL_KEY_CONFLICT", said, holders, Some(base)));
            continue;
        }
        let present = before.as_ref().filter(|before| !before.is_retracted);
        let body = row.body.unwrap_or_else(|| present.map(|before| before.body.clone()).unwrap_or_default());
        let payload = target.payload(&row.key, &row.values, &body)?;
        if present.is_some_and(|before| before.payload == payload) {
            if row.is_derived {
                seen.insert(row.key, index);
            }
            outcomes.push(told(index, base, "unchanged", None));
            continue;
        }
        let cites = if has_sources(target) { String::new() } else { format!(" src {page}") };
        if format!("{} | bulk {batch} {}/{count}{cites}", call.why, at + 1).len() > MAX_WHY_BYTES {
            let said = "the audit rationale for this row exceeds its bound";
            outcomes.push(rejected(index, "AUDIT_RATIONALE_TOO_LONG", said, Vec::new(), Some(base)));
            continue;
        }
        if let Some(before) = &before {
            require_classes(&named.links, target, before, &row.values)?;
            for reference in cited_by(store, before)? {
                require(!sources.is_kept(store, &reference)?, PageUnported)?;
            }
        }
        let mut values = row.values;
        let time = place(store, target, request, &mut values, row.stated.as_deref(), before.as_ref())?;
        if row.is_derived {
            seen.insert(row.key.clone(), index);
        }
        outcomes.push(told(index, base, if present.is_some() { "updated" } else { "inserted" }, Some(effects.len())));
        effects.push(Effect {
            key: row.key, natural_key: row.natural_key, source: row.source, values, body, payload, before, time,
        });
    }
    // Python stores nothing for either call, and its answer is no commit.
    let is_whole = outcomes.iter().all(|outcome| !outcome.is_rejected());
    require(!effects.is_empty() && (on_reject == SKIP || is_whole), ArgsUnported)?;

    let sent = |value: &Value| from_value(value).ok_or_else(|| back(ArgsUnported));
    let mut arguments = vec![
        ("rows", sent(&call.rows)?), ("why", J::str(&call.why)),
        ("expected_container_hash", J::Str(call.expected_container_hash)),
        ("source", call.source.map_or(J::Null, J::Str)), ("on_reject", J::str(on_reject)),
    ];
    arguments.extend(call.effective_at.map(|text| (EFFECTIVE, J::Str(text))));
    let batch = Batch {
        request_hash: chain::request(chain::BULK, &named.selector, object(arguments)),
        id: batch,
        operation: dashed(ids.take()?)?,
        transition: transition(ids.take()?),
        held: refused.into_iter().map(|refused| refused.id).collect(),
        why: call.why,
        vault: named.rules.vault,
        target: named.target,
        links: named.links,
        sources, effects, outcomes, on_reject, control,
    };
    let (asker, path) = (Asker::of(request), batch.target.found.path.clone());
    // Python looks again at the page of each row that it writes.
    let reads = batch.sources.found.iter().map(|source| source.base()).collect();
    let plan = planned(request, chain::BULK, &path, true, Box::new(move |tx, turn| batch.commit(tx, turn, &asker)));
    Ok(Plan { reads, ..plan })
}

fn on_time(control: &Control) -> Result<(), Refusal> {
    control.stop_reason().map_or(Ok(()), |reason| Err(back(reason)))
}

/// A row as the call gives it, or none for one that no page is cited for. A row of another shape, and one with a value that
/// Python converts or refuses, goes back with the call (`bulk_inputs.prepare`).
fn candidate(
    request: &Request, store: &Connection, named: &mut Named, sources: &mut Sources, ids: &mut crate::save::Ids,
    call: &Upsert, row: &Value,
) -> Result<Option<Candidate>, Refusal> {
    let Value::Object(row) = row else { return Err(back(ArgsUnported)) };
    require(row.keys().all(|key| [ITEM, BODY, SOURCE, EFFECTIVE].contains(&key.as_str())), ArgsUnported)?;
    let text = |name: &str| match row.get(name) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(text)) => Ok(Some(text.clone())),
        Some(_) => Err(back(ArgsUnported)),
    };
    let item = row.get(ITEM).and_then(from_value).ok_or_else(|| back(ArgsUnported))?;
    let stated = text(EFFECTIVE)?.or_else(|| call.effective_at.clone());
    timeline::check(stated.as_deref(), request.given.at_ns)?;
    let mut given = named.fields(&item, None, ITEM)?;
    require(!given.iter().any(|(name, _)| casefold(strip(name)) == VIEW), ArgsUnported)?;
    let body = text(BODY)?;
    require(body.as_deref().is_none_or(is_plain), ArgsUnported)?;
    let Some(reference) = text(SOURCE)?.or_else(|| call.source.clone()) else { return Ok(None) };

    let source = sources.cite(store, &reference)?;
    let page = &sources.found[source].page;
    if has_sources(&named.target) {
        let link = format!("[[{}]]", page.as_str().strip_suffix(".md").unwrap_or(page.as_str()));
        cite(&mut given, link);
    }
    let fields: Vec<String> = given.iter().map(|(name, _)| name.clone()).collect();
    let values = values::accepted(store, &named.target, &mut named.links, given, &fields, None)?;
    let target = &named.target;
    let natural_key = target.natural_key(&values)?;
    let key = match &natural_key {
        Some(text) => keys::derived(&target.found.id, text).ok_or_else(|| back(CollectionShape))?,
        None => dashed(ids.take()?)?,
    };
    Ok(Some(Candidate { key, is_derived: natural_key.is_some(), natural_key, values, body, source, stated }))
}

/// Whether the rows of the collection keep links to what they cite.
fn has_sources(target: &Target) -> bool {
    let is_list = |spec: &crate::records::Spec| {
        spec.kind == Kind::Array && spec.items.as_deref().is_some_and(|item| item.kind == Kind::Link)
    };
    target.found.fields.iter().any(|(name, spec)| name == SOURCES && is_list(spec))
}

/// Add the link of a row's page to the links that the row gives (`records._bulk_row_values`).
fn cite(values: &mut Vec<(String, J)>, link: String) {
    match values.iter_mut().find(|(name, _)| name == SOURCES).map(|(_, value)| value) {
        None => values.push((SOURCES.to_owned(), J::Arr(vec![J::Str(link)]))),
        Some(value @ J::Null) => *value = J::Arr(vec![J::Str(link)]),
        Some(J::Arr(listed)) => {
            let link = J::Str(link);
            if !listed.contains(&link) {
                listed.push(link);
            }
        }
        // The schema refuses it.
        Some(_) => {}
    }
}

/// A refused row of the collection that somebody may still go on from.
struct Refused {
    id: String,
    key: Option<String>,
    natural_key: Option<String>,
}

impl Refused {
    fn is_of(&self, key: &str, natural_key: Option<&str>) -> bool {
        self.key.as_deref() == Some(key) || (natural_key.is_some() && self.natural_key.as_deref() == natural_key)
    }
}

const REFUSED: &str = "SELECT held_id,candidate_json FROM held_candidates WHERE collection_id=? AND kind='write-refusal' \
                       ORDER BY held_id";

fn refused(store: &Connection, target: &Target) -> Result<Vec<Refused>, Refusal> {
    let mut held = store.prepare(REFUSED)?;
    let held = held.query_map([&target.found.id], |row| Ok((row.get(0)?, row.get(1)?)))?;
    let held = held.collect::<rusqlite::Result<Vec<(String, Option<String>)>>>()?;
    held.into_iter()
        .map(|(id, candidate)| {
            let candidate = candidate.and_then(|text| J::parse(&text, false)).ok_or_else(|| back(ArgsUnported))?;
            let key = if let Some(J::Str(key)) = candidate.get("item_key") { Some(key.clone()) } else { None };
            let item = if let Some(J::Obj(item)) = candidate.get(ITEM) { item.as_slice() } else { &[] };
            Ok(Refused { id, key, natural_key: target.natural_key(item)? })
        })
        .collect()
}

/// The keys of the other present rows that hold the natural key of `row`.
fn holders(store: &Connection, target: &Target, row: &Candidate) -> Result<Vec<String>, Refusal> {
    let holders = "SELECT item_key FROM item_rows WHERE collection_id=? AND natural_key=? AND item_key!=? \
                   AND retracted_txn IS NULL ORDER BY item_key";
    let mut holders = store.prepare_cached(holders)?;
    let holders = holders.query_map(params![target.found.id, row.natural_key, row.key], |row| row.get(0))?;
    Ok(holders.collect::<rusqlite::Result<_>>()?)
}

/// The references that the last version of a row is bound to.
fn cited_by(store: &Connection, before: &Before) -> Result<Vec<String>, Refusal> {
    let cited = "SELECT canonical_ref FROM version_source_bindings WHERE row_id=? AND row_version=?";
    let mut cited = store.prepare_cached(cited)?;
    let cited = cited.query_map([before.row, before.version], |row| row.get(0))?;
    Ok(cited.collect::<rusqlite::Result<_>>()?)
}

/// A row that replaces another one gives up no sensitivity class of it. Python says who may take one away.
fn require_classes(links: &links::Links, target: &Target, before: &Before, now: &[(String, J)]) -> Result<(), Refusal> {
    let of = |values: &[(String, J)], name: &str| values.iter().find(|(field, _)| field == name).map(|(_, value)| value.clone());
    target.found.fields.iter().try_for_each(|(name, spec)| {
        let (now, held) = (of(now, name), of(&before.values, name));
        governance::require_registered(&links.rules, name, spec, now.as_ref(), held.as_ref())
    })
}

/// The row that a version goes on from, as the times of its fields are read. A row of a batch changes the present state
/// alone, so it is placed as a row that comes back is.
fn of_time<'a>(store: &'a Connection, target: &'a Target, before: &'a Before) -> timeline::Before<'a> {
    timeline::Before {
        conn: store, stored: &target.found.stored, row: before.row, values: &before.values, is_retracted: true,
    }
}

/// The fields that a row would change before their latest value.
struct Late(Vec<(String, String)>);

impl Late {
    fn told(self, index: i64, base: Vec<(&'static str, J)>) -> Outcome {
        let names = self.0.iter().map(|(name, _)| name.as_str()).collect::<Vec<_>>().join(", ");
        let fields = self.0.iter().map(|(name, at)| J::obj([("field", J::str(name)), ("latest_effective_at", J::str(at))]));
        let more = vec![("fields", J::Arr(fields.collect())), ("remediation", J::str(TOO_EARLY))];
        let said = format!("EFFECTIVE_BEFORE_CURRENT: effective_at lies before the latest point of {names}");
        rejected(index, "EFFECTIVE_BEFORE_CURRENT", &said, more, Some(base))
    }
}

fn late(
    store: &Connection, target: &Target, request: &Request, row: &Candidate, before: &Before,
) -> Result<Option<Late>, Refusal> {
    let before = of_time(store, target, before);
    let late = timeline::late(&row.values, row.stated.as_deref(), request.given.at_ns, &before)?;
    Ok((!late.is_empty()).then_some(Late(late)))
}

fn place(
    store: &Connection, target: &Target, request: &Request, values: &mut Vec<(String, J)>, stated: Option<&str>,
    before: Option<&Before>,
) -> Result<timeline::Write, Refusal> {
    // The row also loses the fields that the call leaves out.
    let mut placed: Vec<String> = values.iter().map(|(name, _)| name.clone()).collect();
    let held = before.iter().flat_map(|before| before.values.iter().map(|(name, _)| name));
    let gone: Vec<String> = held.filter(|name| !placed.contains(name)).cloned().collect();
    placed.extend(gone);
    let before = before.map(|before| of_time(store, target, before));
    timeline::place(values, &placed, stated, request.given.at_ns, before.as_ref())
}

/// What the reply says of a row whose page is known (`bulk_inputs.Candidate.base`).
fn base(row: &Candidate, page: &str) -> Vec<(&'static str, J)> {
    let identity = if row.is_derived { "natural-key" } else { "generated" };
    vec![("item_key", J::str(&row.key)), ("identity", J::str(identity)), (SOURCE, J::str(page))]
}

fn told(index: i64, base: Vec<(&'static str, J)>, outcome: &str, effect: Option<usize>) -> Outcome {
    let mut said = vec![("index", J::Int(index))];
    said.extend(base);
    said.push(("outcome", J::str(outcome)));
    Outcome { said, effect }
}

/// `records._bulk_reject`.
fn rejected(
    index: i64, code: &str, message: &str, more: Vec<(&'static str, J)>, base: Option<Vec<(&'static str, J)>>,
) -> Outcome {
    let mut said =
        vec![("index", J::Int(index)), ("outcome", J::str("rejected")), ("code", J::str(code)), ("message", J::str(message))];
    said.extend(more);
    said.extend(base.into_iter().flatten());
    Outcome { said, effect: None }
}

impl Outcome {
    fn is(&self, outcome: &str) -> bool {
        self.said.iter().any(|(name, said)| *name == "outcome" && *said == J::str(outcome))
    }

    fn is_rejected(&self) -> bool {
        self.is("rejected")
    }
}

impl Batch {
    /// The entry of each effect that cites a page with a reference (`version_sources.material`). A version never gains a
    /// page after its own transaction, so the version before it has none to add.
    fn bindings(&self) -> Vec<J> {
        let binding = |(ordinal, effect): (usize, &Effect)| {
            let reference = self.sources.found[effect.source].reference.as_ref()?;
            Some(J::obj([
                ("effect_ordinal", J::Int(ordinal as i64)), ("item_key", J::str(&effect.key)),
                ("row_version", J::Int(self.version(ordinal, effect).number())), ("payload_hash", J::str(&effect.payload)),
                ("creation_transition", J::str(&self.transition)), ("canonical_ref", J::str(reference)),
                ("dep_epoch", J::Null), ("dep_operation", J::str(&self.operation)),
            ]))
        };
        self.effects.iter().enumerate().filter_map(binding).collect()
    }

    fn version<'a>(&'a self, ordinal: usize, effect: &'a Effect) -> row::Version<'a> {
        let source = &self.sources.found[effect.source];
        row::Version {
            target: &self.target,
            key: &effect.key,
            natural_key: effect.natural_key.as_deref(),
            values: &effect.values,
            body: &effect.body,
            payload: &effect.payload,
            before: effect.before.as_ref(),
            is_resumed: false,
            ordinal: ordinal as i64,
            source: Some((source.page.as_str(), source.reference.is_some())),
        }
    }

    /// Whether everything that the decision read beside its rows is as it was.
    fn stands(&self, tx: &Connection) -> Result<bool, Refusal> {
        let mut held = tx.prepare(REFUSED)?;
        let held = held.query_map([&self.target.found.id], |row| row.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
        Ok(self.target.stands(tx)? && self.links.stand(tx) && self.sources.stand(tx) && held == self.held)
    }

    /// Store the versions and their one link in the chain, and give the result that the caller of the leaf gets.
    fn commit(self, tx: &Connection, turn: &Turn, asker: &Asker) -> Result<J, Refusal> {
        if !self.stands(tx)? {
            return Err(Refusal::Conflict);
        }
        let target = &self.target;
        let at = timeline::written(turn.at_ns);
        let versions = self.effects.iter().enumerate().map(|(ordinal, effect)| self.version(ordinal, effect));
        let versions: Vec<_> = versions.collect();
        let mut members: Vec<_> = self.effects.iter().filter_map(|effect| Some((&effect.key, effect.time.member(&effect.key)?))).collect();
        members.sort_by_key(|(key, _)| *key);
        let entry = chain::Entry {
            target,
            operation: chain::BULK,
            transition: &self.transition,
            at: &at,
            asker,
            why: &self.why,
            request_hash: &self.request_hash,
            effects: J::Arr(self.effects.iter().map(|effect| J::obj([
                ("key", J::str(&effect.key)), ("payload_hash", J::str(&effect.payload)),
                ("sources", J::Arr(vec![J::str(self.sources.found[effect.source].page.as_str())])),
            ])).collect()),
            complete: versions.iter().map(row::Version::complete).collect(),
            bindings: self.bindings(),
            timeline: members.into_iter().map(|(_, member)| member).collect(),
        };
        let link = entry.link(tx)?;
        let mut rows = Vec::with_capacity(versions.len());
        for (version, effect) in versions.iter().zip(&self.effects) {
            on_time(&self.control)?;
            let row = version.store(tx, link.id)?;
            let previous = version.replaced().map(|before| before.values.as_slice());
            totals::maintain(tx, target, Moved { row, key: version.key, values: Some(version.values), previous })?;
            links::maintain(tx, target, version.values, row)?;
            effect.time.store(tx, link.id, row, version.number())?;
            let (id, fields) = (&target.found.id, &target.found.fields);
            target.dates.as_ref().map_or(Ok(()), |dates| dates.maintain(tx, id, fields, row, version.values))?;
            if let Some(reference) = &self.sources.found[effect.source].reference {
                tx.execute(
                    "INSERT INTO version_source_bindings(row_id,row_version,canonical_ref,dep_epoch,dep_operation,\
                     auth_txn_id,auth_effect_ordinal) VALUES(?,?,?,NULL,?,?,?)",
                    params![row, version.number(), reference, self.operation, link.id, version.ordinal],
                )?;
            }
            rows.push(row);
        }
        views::queue(tx, &self.vault, target)?;
        entry.advance(tx, &link)?;

        let mut result = self.result(&link, &at);
        entry.insert(tx, &link, &object(result.clone()))?;
        for row in rows {
            on_time(&self.control)?;
            spans::maintain(tx, target, row)?;
        }
        verify::newest(tx, target)?;
        // The pages that show the rows are rendered after the save.
        let mut warnings = vec![J::str("projection_pending")];
        let (more, notes): (Vec<_>, Vec<_>) = self.links.notes().into_iter().partition(|(name, _)| name == WARNINGS);
        warnings.extend(more.into_iter().filter_map(|(_, more)| if let J::Arr(more) = more { Some(more) } else { None }).flatten());
        result.push((WARNINGS, J::Arr(warnings)));
        result.extend(notes.iter().map(|(name, note)| (name.as_str(), note.clone())));
        // What the door says of the rows that the call left out (`record_memory._name_unapplied_rows`).
        let left = self.outcomes.iter().enumerate().filter(|(_, outcome)| outcome.is_rejected());
        let left: Vec<J> = left.map(|(index, _)| J::Int(index as i64)).collect();
        if !left.is_empty() {
            result.push(("unapplied", J::obj([("count", J::Int(left.len() as i64)), ("positions", J::Arr(left))])));
        }
        Ok(object(result))
    }

    /// The receipt of the transaction, which its row keeps.
    fn result(&self, link: &chain::Link, at: &str) -> Vec<(&str, J)> {
        let found = &self.target.found;
        let rows = self.outcomes.iter().map(|outcome| {
            let mut said = outcome.said.clone();
            if let Some(effect) = outcome.effect {
                let time = self.effects[effect].time.receipt(&self.transition, at);
                let named = ["transition_id", EFFECTIVE, "effective_basis"];
                said.extend(named.map(|name| (name, time.get(name).cloned().unwrap_or(J::Null))));
            }
            object(said)
        });
        let counted = |outcome: &'static str| {
            let count = self.outcomes.iter().filter(|said| said.is(outcome)).count();
            (outcome, J::Int(count as i64))
        };
        vec![
            ("operation", J::str(chain::BULK)),
            ("collection_id", J::str(&found.id)),
            ("batch_id", J::str(&self.id)),
            ("committed", J::Bool(true)),
            ("on_reject", J::str(self.on_reject)),
            ("rows", J::Arr(rows.collect())),
            ("counts", J::obj(["inserted", "updated", "unchanged", "rejected"].map(counted))),
            ("before_container_hash", J::str(&found.snapshot)),
            ("after_container_hash", J::Str(chain::container(&found.id, found.revision + 1, &link.event))),
            ("first_transition", J::str(&self.transition)),
            ("last_transition", J::str(&self.transition)),
        ]
    }
}
