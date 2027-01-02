//! What a save of a record stores and answers, as one plan (`collection_store.writer`, `record_inputs`).
//!
//! Python's own save is the reference. A row of a collection whose pages, indexes or policies this engine does not
//! keep, a value that Python would convert, and a call that a rule refuses go back to Python before anything is
//! written. Python also keeps the refused candidate and words the refusal.

mod accumulator;
mod append;
mod chain;
mod change;
mod create;
mod dates;
mod edit;
mod fields;
mod governance;
mod held;
mod index;
mod keys;
mod linked;
mod links;
mod plan;
#[cfg(test)]
pub(crate) mod proof;
mod revise;
mod row;
mod spans;
mod tables;
mod timeline;
mod totals;
mod values;
mod verify;
mod views;

use std::path::PathBuf;

use rusqlite::{params, Connection, OptionalExtension};
use serde::de::DeserializeOwned;
use serde::Deserialize;
use serde_json::Value;

use crate::derive::inputs::Trail;
use crate::derive::unicode::{casefold, strip};
use crate::fold::Unicode;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, BadFrame, CollectionShape, RegistrySkew};
use crate::records::{self, Collection, Kept, State};
use crate::rows::Stored;
use crate::save::plan::{Plan, Rows, SaveRows, Stage, Turn};
use crate::save::{terminal, Decision, Refusal, Request};
use crate::store::Control;
use crate::yaml::Y;

use dates::Dates;
use held::Held;
use index::Index;
use row::Before;
use totals::Moved;

/// `structured_collections.SQLITE_STORAGE`: the rows of a collection that has no files.
const SQLITE: &str = "sqlite";
/// `records._MAX_WHY_BYTES` and `_MAX_VALUE_BYTES`.
const MAX_WHY_BYTES: usize = 512;
const MAX_BODY_BYTES: usize = 32 * 1024;
/// What Python may add to the answer of this save after its commit, and this engine does not work out. The save names
/// each one, so that an answer without it cannot pass for one that had nothing to say.
const ADVICE_SKIPPED: [&str; 3] = [
    "related_pages", // the index of pages is a file beside the store
    "due_state",     // no field of this answer alone, but a count beside the store that follows the save
    "recurrence",    // it is read from that count
];
/// The field of an answer that all its warnings are in.
const WARNINGS: &str = "warnings";
/// `row_binding.ROW_HEAD_MAX_ROWS`: the most rows of a collection that a save reads.
const MAX_ROWS: usize = 100_000;

/// The two built-in types of collection whose rows this engine writes (`_collection_types`).
#[derive(Clone, Copy, PartialEq)]
enum Profile {
    Records,
    Planning,
}

impl Profile {
    /// Its name in `collections.type_name` and as the family of its dates.
    fn name(self) -> &'static str {
        match self {
            Profile::Records => "records",
            Profile::Planning => "planning",
        }
    }
}

/// `state.record` of the frame (`save_state_records.py`): what a save of a record takes from Python beside the state
/// that a query reads by.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    /// The folder of the vault.
    vault: PathBuf,
    /// The names that no field of a page or a row may have, case-folded.
    excluded: Vec<String>,
    /// `unicodedata.unidata_version`: the tables under which Python makes every hash and key of the store.
    unicode: String,
    /// Which changes since leave the registries and the manifests in files as Python read them for this state.
    trail: Trail,
    /// `state.plans`, for a save of a plan item: what Planning rules on.
    #[serde(skip)]
    plans: Option<plan::Rules>,
}

/// A collection that this engine writes rows of, as the decision found it.
struct Target {
    profile: Profile,
    found: Collection,
    manifest_version: i64,
    schema_version: i64,
    /// The tables of the worker's Python.
    unicode: Unicode,
    audit_head: String,
    /// What the manifest gives every row (`governance.row_metadata`): its projects and its sensitivity classes.
    governance: String,
    /// The pages that show the rows (`summary.page_paths`).
    pages: Vec<String>,
    /// The fields that date a row, in a collection that has them.
    dates: Option<Dates>,
    /// Whether the manifest gives each row a file of its own. The store holds the rows of such a collection too, and Python
    /// still proves that the header of a file would give the values of a row back.
    is_filed: bool,
    /// The index over the rows, where they are kept as documents and a field has one.
    index: Option<Index>,
}

type Decided = fn(&Request, &Connection) -> Result<Save, Refusal>;

pub fn add_record(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    if create::is_asked(request) {
        return create::record(request, store);
    }
    decide(append::record, request, store)
}

pub fn edit_record(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    decide(edit::record, request, store)
}

pub fn add_plan_item(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    decide(append::plan, request, store)
}

pub fn edit_plan_item(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    decide(edit::plan, request, store)
}

pub fn change_records(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    change::decide(request, store).map(|plan| Decision::Commit(Box::new(plan)))
}

pub(crate) fn check_frame(request: &Request) -> Result<(), crate::save::wire::BadField> {
    use crate::save::wire::{check, need};
    use crate::save::Command::*;
    use serde_json::Map;

    let args = &request.args;
    let fields = args.as_object().ok_or("args")?;
    match request.command {
        AddRecord if create::is_asked(request) => check::<create::Call>(args, "args"),
        AddPlanItem => check::<append::PlanCall>(args, "args"),
        AddRecord => {
            check::<append::Call>(args, "args")?;
            check::<Map<String, Value>>(need(fields, "args", "item")?, "args.item")
        }
        EditRecord => {
            check::<edit::Call>(args, "args")?;
            check::<Map<String, Value>>(need(fields, "args", "changes")?, "args.changes")
        }
        EditPlanItem => {
            check::<edit::PlanCall>(args, "args")?;
            if let Some(changes) = fields.get("changes").filter(|changes| !changes.is_null()) {
                check::<Map<String, Value>>(changes, "args.changes")?;
            } else if ["status", "body"].iter().all(|key| fields.get(*key).is_none_or(Value::is_null)) {
                return Err("args.changes".to_owned());
            }
            Ok(())
        }
        ChangeRecords => change::check_frame(args),
        _ => unreachable!("a record command"),
    }
}

pub(crate) fn check_state(request: &Request) -> Result<(), crate::save::wire::BadField> {
    use crate::save::wire::{check, need};

    check::<State>(&request.state["records"], "state.records")?;
    check::<Rules>(&request.state["record"], "state.record")?;
    check::<revise::Rules>(&request.state["fields"], "state.fields")?;
    check::<links::Rules>(&request.state["links"], "state.links")?;
    if let Some(plans) = request.state.get("plans") {
        check::<plan::Rules>(plans, "state.plans")?;
    }
    if create::is_asked(request) && request.command == crate::save::Command::AddRecord {
        let create = request.state.get("create").ok_or("state.create")?;
        check::<Option<create::Facts>>(create, "state.create")?;
        need(&request.state, "state", "fields_in_order")?;
    }
    Ok(())
}

fn decide(save: Decided, request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    Ok(Decision::Commit(Box::new(save(request, store)?.plan(request))))
}

/// A part of the frame's state.
fn stated<T: DeserializeOwned>(request: &Request, name: &str) -> Result<T, Refusal> {
    let part = request.state.get(name).cloned().and_then(|part| serde_json::from_value(part).ok());
    part.ok_or_else(|| back(BadFrame))
}

/// What a call names, beside its own arguments.
struct Named {
    rules: Rules,
    links: links::Links,
    target: Target,
    /// The collection as the writer hears it.
    selector: String,
}

impl Named {
    fn read(
        request: &Request, store: &Connection, collection: &str, profile: Profile,
    ) -> Result<Named, Refusal> {
        let mut state = State::released(&request.state, &request.digests)?;
        let mut rules: Rules = stated(request, "record")?;
        request.agrees(rules.trail.leaves(store)?, "a registry or a manifest that the state was read from changed since")?;
        let links: links::Rules = stated(request, "links")?;
        if matches!(profile, Profile::Planning) {
            let mut plans: plan::Rules = stated(request, "plans")?;
            plans.roles.clone_from(&links.roles);
            state.file_titles.clone_from(&plans.file_titles);
            rules.plans = Some(plans);
        }
        let control = request.control();
        let (found, selector) = state.named(store, &control, collection, profile.name())?;
        // Python answers a call that was served before.
        let served = "SELECT EXISTS(SELECT 1 FROM txns WHERE request_id=?)";
        let is_served: bool = store.query_row(served, [&request.given.request_id], |row| row.get(0))?;
        require(!is_served, ArgsUnported)?;
        let unicode = Unicode::named(&rules.unicode).ok_or_else(|| back(RegistrySkew))?;
        let links = links::Links::new(links, rules.vault.clone(), &rules.unicode, request.unplaced.clone())?;
        Ok(Named { rules, links, target: Target::load(store, &control, found, profile, unicode)?, selector })
    }

    /// The fields that a call gives, laid over the part `name` of the refused row that it goes on from. No field may
    /// have a name that a page or a row may not have.
    fn fields(&self, sent: &J, held: Option<&Held>, name: &str) -> Result<Vec<(String, J)>, Refusal> {
        let J::Obj(sent) = sent else { return Err(back(ArgsUnported)) };
        let fields = held.map_or_else(|| Ok(sent.clone()), |held| held.with(name, sent))?;
        let is_excluded = |(name, _): &(String, J)| self.rules.excluded.contains(&casefold(strip(name)));
        require(!fields.iter().any(is_excluded), ArgsUnported)?;
        Ok(fields)
    }

    /// The refused `action` that `id` names, if the call names one.
    fn held(&self, store: &Connection, id: Option<&str>, action: &str) -> Result<Option<Held>, Refusal> {
        let held = id.map(|id| Held::read(store, &self.rules.vault, &self.target, id)).transpose()?;
        require(held.as_ref().is_none_or(|held| held.text("action") == Some(action)), ArgsUnported)?;
        Ok(held)
    }
}

/// The value of one top-level key of a manifest's header, if it has one.
fn header_value(manifest: &str, name: &str, control: &Control) -> Result<Option<Y>, Refusal> {
    records::header_value(manifest, name, control).ok_or_else(|| back(control.refusal(CollectionShape)))
}

/// Whether the store keeps the history of each collection's shape, as every store from schema 26 on does.
fn keeps_shapes(conn: &Connection) -> rusqlite::Result<bool> {
    let kept = "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='collection_shape_history')";
    conn.query_row(kept, [], |row| row.get(0))
}

/// `records._validate_why`, and no space at the ends.
fn is_reason(why: &str) -> bool {
    !why.is_empty() && why.trim() == why && why.len() <= MAX_WHY_BYTES && !why.chars().any(char::is_control)
}

/// Whether a body is stored as it was sent. One that names its origin is bound to it by Python
/// (`records._normalize_item_origin`).
fn is_plain(body: &str) -> bool {
    body.len() <= MAX_BODY_BYTES && !body.contains("<!--")
}

/// Why the collection is Python's to go on with, if it is: an index or a layout of its rows that is still being built, which
/// Python carries on with each row, or totals of a form that this engine does not know.
fn unsettled(conn: &Connection, id: &str) -> rusqlite::Result<Option<Refusal>> {
    let (is_building, is_unknown): (bool, bool) = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM typed_encoding_mappings WHERE collection_id=?1 AND state='building') \
         OR EXISTS(SELECT 1 FROM query_projection_mappings WHERE collection_id=?1 AND state='building'),\
         EXISTS(SELECT 1 FROM rollup_definitions WHERE collection_id=?1 AND json_extract(definition_json,'$.version') IS NOT 1)",
        [id],
        |row| Ok((row.get(0)?, row.get(1)?)),
    )?;
    Ok(if is_building { Some(Refusal::IndexBuilding) } else { is_unknown.then(|| back(CollectionShape)) })
}

impl Target {
    fn rows(&self) -> Rows {
        let mut pages = self.pages.clone();
        pages.push(views::history(&self.found.path));
        Rows { manifest: self.found.path.clone(), source: self.found.source.clone(), pages }
    }

    fn load(
        store: &Connection, control: &Control, found: Collection, profile: Profile, unicode: Unicode,
    ) -> Result<Target, Refusal> {
        require(found.kept == Kept::Summary, CollectionShape)?;
        require(found.path.contains('/'), CollectionShape)?;
        let (manifest_version, audit_head, governance, manifest): (i64, Option<String>, String, String) = store.query_row(
            "SELECT c.manifest_version,c.audit_head,m.governance_json,m.manifest_text FROM collections c \
             JOIN collection_manifests m ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
             WHERE c.collection_id=?",
            [&found.id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
        )?;
        if let Some(refusal) = unsettled(store, &found.id)? {
            return Err(refusal);
        }
        let index = match found.stored {
            Stored::Document => Index::ready(store, &found.id)?,
            Stored::Native(_) => None,
        };
        let Some(Y::Int(schema_version)) = header_value(&manifest, "schema_version", control)? else {
            return Err(back(CollectionShape));
        };
        let storage = header_value(&manifest, "storage", control)?.ok_or_else(|| back(CollectionShape))?;
        Ok(Target {
            is_filed: storage.get("strategy") != Some(&Y::Str(SQLITE.into())),
            pages: views::pages(store, control, &found.id, &found.source, &manifest)?,
            dates: Dates::declared(&manifest, control, &found.fields, profile)?,
            audit_head: audit_head.ok_or_else(|| back(CollectionShape))?,
            governance, profile, manifest_version, schema_version, unicode, found, index,
        })
    }

    /// `collections.complete_natural_key`: its text, or none where the collection has none or the row lacks a part.
    fn natural_key(&self, values: &[(String, J)]) -> Result<Option<String>, Refusal> {
        let mut parts = Vec::new();
        for part in &self.found.natural_key {
            let (name, spec) = self.found.fields.iter().find(|(name, _)| name == part).ok_or_else(|| back(CollectionShape))?;
            match values.iter().find(|(field, _)| field == name).map(|(_, value)| value) {
                None | Some(J::Null) => return Ok(None),
                Some(value) => parts.push((name.as_str(), spec.kind, value)),
            }
        }
        if parts.is_empty() {
            return Ok(None);
        }
        keys::serialized(self.unicode, self.schema_version, &parts).map(Some).ok_or_else(|| back(ArgsUnported))
    }

    /// The hash of a version of the row `key`.
    fn payload(&self, key: &str, values: &[(String, J)], body: &str) -> Result<String, Refusal> {
        chain::payload(self.unicode, self.schema_version, key, values, body).ok_or_else(|| back(ArgsUnported))
    }

    /// Whether the collection is still in the state that the decision read.
    fn stands(&self, tx: &Connection) -> Result<bool, Refusal> {
        let now = "SELECT manifest_version=?2 AND generation=?3 AND audit_head=?4,encoding FROM collections WHERE collection_id=?1";
        let held = params![self.found.id, self.manifest_version, self.found.revision, self.audit_head];
        let now = tx.query_row(now, held, |row| Ok((row.get::<_, bool>(0)?, row.get::<_, String>(1)?))).optional()?;
        let Some((true, encoding)) = now else { return Ok(false) };
        if unsettled(tx, &self.found.id)?.is_some() {
            return Ok(false);
        }
        Ok(match (&self.found.stored, Stored::open(tx, &self.found.id, &encoding)?) {
            (Stored::Native(before), Some(Stored::Native(now))) => {
                now.generation() == before.generation() && now.table() == before.table()
            }
            (Stored::Document, Some(Stored::Document)) => Index::ready(tx, &self.found.id)? == self.index,
            _ => false,
        })
    }
}

/// One version of a row, ready to be stored.
struct Save {
    target: Target,
    operation: &'static str,
    key: String,
    natural_key: Option<String>,
    values: Vec<(String, J)>,
    body: String,
    payload: String,
    before: Option<Before>,
    /// The refused row that the save goes on from, and the token that takes its page away.
    held: Option<(Held, String)>,
    time: timeline::Write,
    why: String,
    request_hash: String,
    transition: String,
    vault: PathBuf,
    /// The links of the call, which must still name the same pages when the save is stored.
    links: links::Links,
    /// What the answer says beside the receipt.
    advice: Vec<(String, J)>,
    /// What gives the collection the fields that the row has and it lacks.
    revise: Option<revise::Revision>,
}

/// Who asks for a save, as the row of its transaction says.
struct Asker {
    audience: String,
    request_id: String,
}

impl Asker {
    fn of(request: &Request) -> Asker {
        Asker { audience: request.given.audience.clone(), request_id: request.given.request_id.clone() }
    }
}

/// The plan of a save in the collection that `rows` names, whose rows and whose result `stage` makes. `is_advised` says that
/// Python would give advice beside it.
fn planned(request: &Request, operation: &str, rows: Rows, is_advised: bool, stage: SaveRows) -> Plan {
    let saved = J::obj([("row_saved", J::str(&rows.manifest))]);
    let given = request.given.clone();
    let skipped = || J::obj([("advice_skipped", J::Arr(ADVICE_SKIPPED.iter().map(|name| J::str(*name)).collect()))]);
    Plan {
        operation: operation.to_owned(),
        writes: Vec::new(),
        reads: Vec::new(),
        relations: None,
        landings: Vec::new(),
        entities: "[]".to_owned(),
        meta: Vec::new(),
        records: Some(Stage::Rows(rows, stage)),
        derived: None,
        collection_free: false,
        governed: None,
        intents: is_advised.then(skipped).into_iter().chain([saved]).collect(),
        finish: Box::new(move |committed| {
            let leaf = &committed.records;
            let list = |name| leaf.get(name).cloned().unwrap_or_else(|| J::Arr(Vec::new()));
            let warnings = if let J::Arr(warnings) = list(WARNINGS) { warnings.len() } else { 0 };
            let marks: &[_] = if is_advised { &[terminal::ADVICE_SKIPPED] } else { &[] };
            terminal::committed(&given, ("paths", list("affected_paths")), warnings, leaf.clone(), marks)
        }),
    }
}

impl Save {
    fn plan(self, request: &Request) -> Plan {
        let asker = Asker::of(request);
        let mut rows = self.target.rows();
        if let Some((held, _)) = &self.held {
            rows.pages.push(held.page.clone());
        }
        planned(request, self.operation, rows, true, Box::new(move |tx, turn| self.commit(tx, turn, &asker)))
    }

    /// Store the version and its link in the chain, and give the result that the caller of the leaf gets
    /// (`records._result`).
    fn commit(mut self, tx: &Connection, turn: &Turn, asker: &Asker) -> Result<J, Refusal> {
        if let Some(revision) = self.revise.take() {
            revision.commit(tx, turn.at_ns, asker, &mut self)?;
        }
        let target = &self.target;
        if !target.stands(tx)? || !self.links.stand(tx) {
            return Err(Refusal::Conflict);
        }
        let id = &target.found.id;
        let at = timeline::written(turn.at_ns);
        let payload = &self.payload;
        let version = row::Version {
            target,
            key: &self.key,
            natural_key: self.natural_key.as_deref(),
            values: &self.values,
            body: &self.body,
            payload,
            before: self.before.as_ref(),
            is_resumed: self.held.is_some(),
        };
        let entry = chain::Entry {
            target,
            operation: self.operation,
            transition: &self.transition,
            at: &at,
            asker,
            why: &self.why,
            request_hash: &self.request_hash,
            effects: J::obj([
                ("key", J::str(&self.key)), ("payload_hash", J::str(payload)), ("sources", J::Arr(Vec::new())),
            ]),
            complete: vec![version.complete()],
            timeline: self.time.member(&self.key),
        };
        let link = entry.link(tx)?;
        let row = version.store(tx, link.id)?;
        let previous = version.replaced().map(|before| before.values.as_slice());
        totals::maintain(tx, target, Moved { row, key: version.key, values: Some(version.values), previous })?;
        links::maintain(tx, &self, row)?;
        self.time.store(tx, link.id, row, version.number())?;
        target.dates.as_ref().map_or(Ok(()), |dates| dates.maintain(tx, id, &target.found.fields, row, &self.values))?;
        self.held.as_ref().map_or(Ok(()), |(held, token)| held.release(tx, token))?;
        views::queue(tx, &self.vault, target)?;
        entry.advance(tx, &link)?;

        let replaced = version.replaced().map(|before| (before.version, before.payload.as_str()));
        let mut result = entry.receipt(&link, &self.key, replaced, Some((version.number(), payload)));
        if target.profile == Profile::Records {
            result.push(("timeline", self.time.receipt(&self.transition, &at)));
        }
        entry.insert(tx, &link, &object(result.clone()))?;
        spans::maintain(tx, target, row)?;
        verify::newest(tx, target)?;
        // The pages that show the row are rendered after the save.
        let mut warnings = vec![J::str("projection_pending")];
        let is_warning = |(name, _): &&(String, J)| name == WARNINGS;
        for (_, more) in self.advice.iter().filter(is_warning) {
            if let J::Arr(more) = more { warnings.extend(more.iter().cloned()) }
        }
        result.push((WARNINGS, J::Arr(warnings)));
        let others = self.advice.iter().filter(|advice| !is_warning(advice));
        result.extend(others.map(|(name, advice)| (name.as_str(), advice.clone())));
        Ok(object(result))
    }
}

/// The part of an id that names a transition.
fn transition(id: &str) -> String {
    id.chars().take(24).collect()
}

fn object(entries: Vec<(&str, J)>) -> J {
    J::Obj(entries.into_iter().map(|(key, value)| (key.to_owned(), value)).collect())
}
