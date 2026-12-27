//! `review_memory` with `mode: "plan-progress"`, for the vault owner: the plans that name what they rest on, beside
//! what those views and pages say now. Python's path is `plan_progress.review`; each part here names what it ports.
//! `state.progress` (`read_engine_progress_state.py`) states every word that decides something.
//!
//! Python counts a plan that it cannot read, and a reply does not say which. So this port reads only what it is sure
//! that Python reads alike, and leaves the review to Python for anything else.

use std::collections::BTreeMap;
use std::path::Path;

use serde::Deserialize;
use serde_json::Value;

use crate::calendar::{self, Day};
use crate::cells::Memo;
use crate::filters::{Filter, Op};
use crate::json::J;
use crate::links::{self, Links, SCHEMES};
use crate::protocol::{Reason, Record, Reply, Request, Status};
use crate::read;
use crate::records::{self, Collection, Kind, Name, Query, Spec, PENDING_CREATE, RECORD_ID};
use crate::store::{Control, Window, STORE_FILE};

mod evidence;
mod motivation;

use evidence::Observed;

/// `state.progress`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    mode: String,
    /// The clock of the reply.
    generated_at: String,
    /// No collection of the vault lies in a file, readable or not.
    in_store: bool,
    /// `plan_progress._INTENT_FIELDS`, `_EVIDENCE_FIELD`, `_MOTIVATION_FIELD` and `ROLES`.
    intent: Vec<String>,
    evidence: String,
    motivation: String,
    roles: Vec<String>,
    /// `plan_progress.UNAVAILABLE_REASONS`, in the order of the reply.
    unavailable: Vec<String>,
    /// The status of a page that another one replaced.
    superseded: String,
    /// None when Python cannot read the vault's Planning values.
    rules: Option<Rules>,
    limits: Limits,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    default_items: usize,
    max_items: usize,
    /// The most views that one review runs, and the most identities that it looks up.
    executions: usize,
    identities: usize,
    /// The most entries that one item holds of each.
    evidence: usize,
    motivation: usize,
    /// The rows of a view that sets no limit, and the most bytes of its rendering.
    view_rows: usize,
    view_bytes: usize,
    /// The most bytes that the token of a page's rest holds, which repeats the view.
    token_bytes: usize,
    /// What the reply to a query of a plan can hold: one text, all of it, and how many values.
    string_bytes: usize,
    reply_bytes: usize,
    nodes: usize,
}

/// What an item of a plan may hold (`planning.normalize_item`), and which items the review takes. An item that these
/// rules do not take can still be one that Python reads.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    /// The fields whose values the registry governs. A stored value stays readable whatever the registry says of it.
    governed: Vec<String>,
    /// Those that an item has to have, and what an area may not have.
    required: Vec<String>,
    not_in_areas: Vec<String>,
    /// The kinds of area.
    areas: Vec<String>,
    lifecycles: Vec<String>,
    /// For each status, what an item of it may be.
    standings: BTreeMap<String, Standing>,
    /// The lifecycle, the status and the commitment of an item that the review takes, by field.
    selected: BTreeMap<String, String>,
    /// The fields that Python shows in the current scheme, however the plan spells them.
    references: Vec<String>,
    fields: Fields,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Standing {
    lifecycle: Vec<String>,
    commitment: Vec<String>,
    horizon: Vec<String>,
}

/// The names of the fields that have a rule of their own.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Fields {
    title: String,
    kind: String,
    status: String,
    lifecycle: String,
    commitment: String,
    horizon: String,
    tags: String,
    execution: String,
    window: [String; 2],
}

/// Whether the value is a text of 1 to `most` bytes (`planning._bounded_string`).
fn is_text(value: Option<&J>, most: usize) -> bool {
    matches!(value, Some(J::Str(text)) if (1..=most).contains(&text.len()))
}

/// Whether the value is an object with these members, and perhaps `optional`.
fn has_members(value: &J, members: &[&str], optional: Option<&str>) -> bool {
    let J::Obj(entries) = value else { return false };
    members.iter().all(|name| value.get(name).is_some())
        && entries.iter().all(|(name, _)| members.contains(&name.as_str()) || optional == Some(name.as_str()))
}

/// `planning._EXECUTION_KIND`, of at most 64 characters.
fn is_execution_kind(kind: &str) -> bool {
    let is_part = |part: &str| !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit());
    kind.len() <= 64 && kind.starts_with(|first: char| first.is_ascii_lowercase()) && kind.split(['.', '_', '-']).all(is_part)
}

impl Rules {
    /// Whether Python surely reads the stored item. `governed` says that the plan declares its motivation as a list.
    fn reads(&self, item: &J, state: &State, governed: bool) -> bool {
        let fields = &self.fields;
        let text = |name: &str| if let Some(J::Str(text)) = item.get(name) { Some(text.as_str()) } else { None };
        let one_of = |allowed: &[String], name: &str| text(name).is_some_and(|value| allowed.iter().any(|allowed| allowed == value));
        let filled = |name: &String| text(name).is_some_and(|value| !value.is_empty());
        if !is_text(item.get(&fields.title), 512) || !filled(&fields.kind) || !one_of(&self.lifecycles, &fields.lifecycle) {
            return false;
        }
        if !self.governed.iter().all(|name| item.get(name).is_none() || filled(name)) {
            return false;
        }
        if one_of(&self.areas, &fields.kind) {
            if self.not_in_areas.iter().any(|name| item.get(name).is_some()) {
                return false;
            }
        } else {
            let standing = text(&fields.status).and_then(|status| self.standings.get(status));
            let stands = standing.is_some_and(|standing| {
                one_of(&standing.lifecycle, &fields.lifecycle)
                    && one_of(&standing.commitment, &fields.commitment)
                    && one_of(&standing.horizon, &fields.horizon)
            });
            if !stands || !self.required.iter().all(filled) {
                return false;
            }
        }
        self.reads_optional(item, state, governed)
    }

    /// `planning._validate_optional`.
    fn reads_optional(&self, item: &J, state: &State, governed: bool) -> bool {
        let days = self.fields.window.each_ref().map(|name| match item.get(name) {
            None => Some(None),
            Some(J::Str(text)) => calendar::iso_date(text).map(|day| Some(day.ordinal())),
            Some(_) => None,
        });
        let [Some(start), Some(end)] = days else { return false };
        if start.zip(end).is_some_and(|(start, end)| start > end) {
            return false;
        }
        // The hierarchy's own fields.
        let names_a_plan = |name: &String| match item.get(name) {
            None => true,
            Some(J::Str(text)) => {
                let rest = SCHEMES.iter().find_map(|scheme| text.strip_prefix(scheme)).and_then(|rest| rest.strip_prefix("plan/"));
                rest.and_then(|rest| rest.split_once('/')).is_some_and(|(plan, key)| read::canonical_uuid(plan) && read::canonical_uuid(key))
            }
            Some(_) => false,
        };
        if !self.references.iter().all(names_a_plan) {
            return false;
        }
        let tagged = match item.get(&self.fields.tags) {
            None => true,
            Some(J::Arr(tags)) => {
                tags.len() <= 32 && tags.iter().enumerate().all(|(at, tag)| is_text(Some(tag), 128) && !tags[..at].contains(tag))
            }
            Some(_) => false,
        };
        let list = |name: &str, most: usize, reads: &dyn Fn(&J) -> bool| match item.get(name) {
            None | Some(J::Null) => true,
            Some(J::Arr(entries)) => entries.len() <= most && entries.iter().all(reads),
            Some(_) => false,
        };
        let names_a_page = |value: Option<&J>| matches!(value, Some(J::Str(text)) if referenced(text).is_some());
        let is_evidence = |entry: &J| {
            has_members(entry, &["collection", "role", "view"], None)
                && names_a_page(entry.get("collection"))
                && matches!(entry.get("role"), Some(J::Str(role)) if state.roles.contains(role))
                && is_text(entry.get("view"), 128)
        };
        let is_execution = |entry: &J| {
            has_members(entry, &["kind", "ref"], Some("label"))
                && matches!(entry.get("kind"), Some(J::Str(kind)) if is_execution_kind(kind))
                && is_text(entry.get("ref"), 2048)
                && (entry.get("label").is_none() || is_text(entry.get("label"), 256))
        };
        tagged
            && list(&state.evidence, state.limits.evidence, &is_evidence)
            && list(&self.fields.execution, 16, &is_execution)
            && (!governed || list(&state.motivation, state.limits.motivation, &|entry| names_a_page(Some(entry))))
    }
}

/// Why an entry has no answer (`plan_progress.UNAVAILABLE_REASONS`), but for the two that this port never settles.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Missing {
    Collection,
    Profile,
    View,
    Budget,
    Motivation,
    MotivationBudget,
}

impl Missing {
    const ALL: [Missing; 6] = [
        Missing::Collection, Missing::Profile, Missing::View, Missing::Budget, Missing::Motivation, Missing::MotivationBudget,
    ];

    fn name(self) -> &'static str {
        match self {
            Missing::Collection => "collection_unavailable",
            Missing::Profile => "profile_mismatch",
            Missing::View => "view_unavailable",
            Missing::Budget => "budget_exhausted",
            Missing::Motivation => "motivation_unavailable",
            Missing::MotivationBudget => "motivation_budget_exhausted",
        }
    }
}

pub struct Admitted {
    read: read::State,
    records: records::State,
    state: State,
    rules: Rules,
    today: Day,
    selector: Option<Name>,
    /// The most items that the reply shows.
    limit: usize,
}

/// One authored evidence entry.
struct Binding {
    /// The reference as the plan holds it, and the id in it.
    collection: String,
    id: String,
    role: String,
    view: String,
}

/// One item that the review takes.
struct Item {
    collection: String,
    path: String,
    plan: String,
    version: i64,
    intent: J,
    evidence: Vec<Binding>,
    /// The references as the plan holds them, each with the id in it.
    motivation: Vec<(String, String)>,
}

/// The id in a reference to a page or a collection. None for a spelling that Python reads by other rules.
fn referenced(text: &str) -> Option<&str> {
    let id = SCHEMES.iter().find_map(|scheme| text.strip_prefix(scheme))?.strip_prefix("memory/")?;
    read::canonical_uuid(id).then_some(id)
}

/// The decisions that read no store.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &["mcp"])?;
    let records = records::State::released(&request.state, &request.digests)?;
    let mut state: State = request
        .state
        .get("progress")
        .cloned()
        .and_then(|sent| serde_json::from_value(sent).ok())
        .ok_or(Reason::BadFrame)?;
    let (selector, limit) = arguments(&request.args, &state, &records.ref_prefix)?;
    placed(&read.vault)?;
    if !state.in_store {
        return Err(Reason::FileMode);
    }
    read::governance_inert(&read.vault)?;
    if records.tombstones.as_ref().is_none_or(|tombstones| !tombstones.is_empty()) {
        return Err(Reason::Governance);
    }
    let rules = state.rules.take().ok_or(Reason::RegistrySkew)?;
    let shown = state.intent.iter().chain([&state.evidence, &state.motivation]);
    // Python shows such a field in another scheme than the plan holds.
    if shown.into_iter().any(|name| rules.references.contains(name)) {
        return Err(Reason::RegistrySkew);
    }
    if !Missing::ALL.iter().all(|reason| state.unavailable.iter().any(|name| name == reason.name())) {
        return Err(Reason::BadFrame);
    }
    let today = calendar::iso_date(&records.day.today).ok_or(Reason::BadFrame)?;
    Ok(Admitted { read, records, state, rules, today, selector, limit })
}

/// The collection and the limit that the call names. Python ignores the other arguments that this mode does not read,
/// or refuses them, so a call that gives one is Python's.
fn arguments(args: &Value, state: &State, ref_prefix: &str) -> Result<(Option<Name>, usize), Reason> {
    let args = args.as_object().ok_or(Reason::ArgsUnported)?;
    let given = |name: &str| args.get(name).filter(|value| !value.is_null());
    let read = |name: &str| matches!(name, "mode" | "path" | "limit");
    if given("mode").and_then(Value::as_str) != Some(&state.mode) || args.iter().any(|(name, value)| !read(name) && !value.is_null()) {
        return Err(Reason::ArgsUnported);
    }
    let selector = match given("path") {
        None => None,
        Some(Value::String(named)) => match records::name(named, ref_prefix)? {
            // Whether a title names a plan depends on the collections of every type.
            Name::Title(_) => return Err(Reason::NameUnresolved),
            name if named.trim() == named => Some(name),
            _ => return Err(Reason::NameUnresolved),
        },
        Some(_) => return Err(Reason::ArgsUnported),
    };
    // `plan_progress._bounded`.
    let limit = match given("limit") {
        Some(Value::Number(limit)) => match (limit.as_u64(), limit.as_i64(), limit.as_f64()) {
            (Some(0), ..) | (None, Some(_), _) => state.limits.default_items,
            (Some(limit), ..) => usize::try_from(limit).unwrap_or(usize::MAX).min(state.limits.max_items),
            // JSON parsing makes a fraction of a whole number that is too large, and Python does not.
            (.., limit) if limit.is_some_and(|limit| limit.abs() < 9_000_000_000_000_000_000.0) => state.limits.default_items,
            _ => return Err(Reason::ArgsUnported),
        },
        _ => state.limits.default_items,
    };
    Ok((selector, limit))
}

/// The vault keeps its pages in the store, at a place that this port reads.
fn placed(vault: &read::Vault) -> Result<(), Reason> {
    if !vault.store_mode {
        return Err(Reason::FileMode);
    }
    let root = Path::new(&vault.root);
    let prefix = vault.managed_prefix.strip_suffix('/').unwrap_or(&vault.managed_prefix);
    let named = match vault.layout.as_str() {
        "nested" => read::plain_segment(prefix),
        "root" => prefix.is_empty(),
        _ => false,
    };
    if vault.custody || !named || !root.is_absolute() || Path::new(&vault.managed) != root.join(prefix) {
        return Err(Reason::VaultLayout);
    }
    Ok(())
}

/// One collection as the store lists it.
struct Listed {
    id: String,
    path: String,
    type_name: String,
    derived: bool,
}

/// The type of a plan, as the store names it.
const PLANNING: &str = "planning";
const RECORDS: &str = "records";
/// `structured_collections._MAX_DISCOVERY_CANDIDATES`. Python refuses to list more.
const MAX_COLLECTIONS: usize = 512;

/// The work of one review on the store's snapshot.
struct Review<'a> {
    admitted: &'a Admitted,
    reader: read::Reader<'a>,
    listed: Vec<Listed>,
}

impl<'a> Review<'a> {
    fn open(admitted: &'a Admitted, reader: read::Reader<'a>) -> Result<Review<'a>, Reason> {
        let mut review = Review { admitted, reader, listed: Vec::new() };
        let plans = review.query(PLANNING);
        if plans.exists(PENDING_CREATE, [])? {
            return Err(Reason::StoreClosed);
        }
        let mut rows = plans
            .conn
            .prepare("SELECT collection_id,manifest_path,type_name,derived FROM collections ORDER BY manifest_path")
            .map_err(|error| plans.failed(error))?;
        let listed = rows
            .query_map([], |row| {
                Ok(Listed { id: row.get(0)?, path: row.get(1)?, type_name: row.get(2)?, derived: row.get(3)? })
            })
            .and_then(Iterator::collect::<rusqlite::Result<Vec<Listed>>>)
            .map_err(|error| plans.failed(error))?;
        drop(rows);
        if listed.len() > MAX_COLLECTIONS {
            return Err(Reason::ArgsUnported);
        }
        if !listed.iter().all(|found| admitted.records.admitted.contains(&found.id)) {
            return Err(Reason::StoreClosed);
        }
        // Another type says in its manifest alone whether it is a plan.
        let known = |found: &Listed| found.type_name == RECORDS || found.type_name == PLANNING && !found.derived;
        if !listed.iter().all(known) {
            return Err(Reason::CollectionShape);
        }
        review.listed = listed;
        Ok(review)
    }

    /// The reads of a query over the collections of one type.
    fn query(&self, type_name: &'static str) -> Query<'a> {
        Query {
            conn: self.reader.conn,
            control: self.reader.control,
            memo: Memo::default(),
            links: Links::default(),
            state: &self.admitted.records,
            today: self.admitted.today,
            type_name,
        }
    }

    fn collection(&self, query: &Query, id: &str) -> Result<Collection, Reason> {
        let collection = query.without_tables(&Name::Id(id.to_owned()))?;
        if query.released_whole(&collection)? { Ok(collection) } else { Err(Reason::Governance) }
    }

    /// The plans to read, and how many Python counts as unavailable (`plan_progress._planning_manifests`).
    fn plans(&self) -> Result<(Vec<&Listed>, i64), Reason> {
        let found = match &self.admitted.selector {
            None => return Ok((self.listed.iter().filter(|found| found.type_name == PLANNING).collect(), 0)),
            Some(Name::Id(id)) => self.listed.iter().find(|found| found.id == *id),
            // Python reads other spellings of a path, and the vault can hold a file there.
            Some(Name::Path(path)) => {
                Some(self.listed.iter().find(|found| found.path == *path).ok_or(Reason::NameUnresolved)?)
            }
            Some(Name::Title(_)) => return Err(Reason::NameUnresolved),
        };
        Ok(match found {
            Some(found) if found.type_name == PLANNING => (vec![found], 0),
            _ => (Vec::new(), 1),
        })
    }

    /// The items of a plan that the review takes, and whether more than one query's rows are open
    /// (`plan_progress._planning_page`, `selects_item`).
    fn page(&self, plan: &Listed) -> Result<(Vec<Item>, bool), Reason> {
        let Admitted { state, rules, .. } = self.admitted;
        let query = self.query(PLANNING);
        let collection = self.collection(&query, &plan.id)?;
        let governed = collection.field(&state.motivation).is_some_and(|spec| spec.kind == Kind::Array);
        self.readable(&query, &collection, governed)?;

        let mut columns: Vec<String> = state
            .intent
            .iter()
            .chain([&state.evidence])
            .filter(|name| collection.field(name).is_some())
            .cloned()
            .collect();
        if governed {
            columns.push(state.motivation.clone());
        }
        if columns.iter().filter_map(|name| collection.field(name)).any(Spec::links) {
            return Err(Reason::ProjectedLinks);
        }
        let plain = |name: &String| collection.field(name).filter(|spec| spec.selects()).ok_or(Reason::CollectionShape);
        let filters = rules
            .selected
            .iter()
            .map(|(name, word)| {
                let as_string = plain(name)?.kind == Kind::String;
                Filter::new(name.clone(), Op::Eq, &J::str(word.as_str()), as_string).map_err(|_| Reason::CollectionShape)
            })
            .collect::<Result<Vec<_>, _>>()?;
        plain(&rules.fields.title)?;
        for name in state.intent.iter().filter(|name| collection.field(name).is_some()) {
            plain(name)?;
        }
        let rows = state.limits.max_items;
        let found = query.select(&collection, &filters, Some(&rules.fields.title), false, 0..rows, 0)?;

        let mut statement = query.whole_row(&collection)?;
        let mut size = Size::default();
        let mut items = Vec::new();
        for row_id in &found.page {
            if query.control.late() {
                return Err(Reason::Deadline);
            }
            let shown = query.row(&mut statement, &collection, Some(&columns), *row_id)?;
            let row = J::Obj(shown.row);
            size.add(&row, &shown.source.0);
            // Python counts a plan unavailable when the reply to its own query gets too large.
            if !size.fits(&state.limits) {
                return Err(Reason::PageUnported);
            }
            let list = |name: &str| match row.get(name) {
                Some(J::Arr(entries)) => entries.as_slice(),
                _ => &[],
            };
            let Some(J::Str(key)) = row.get(RECORD_ID) else { return Err(Reason::PageUnported) };
            let evidence = list(&state.evidence).iter().map(binding).collect::<Option<Vec<_>>>();
            let motivation = list(&state.motivation).iter().filter(|_| governed).map(|reference| match reference {
                J::Str(text) => Some((text.clone(), referenced(text)?.to_owned())),
                _ => None,
            });
            let evidence = evidence.ok_or(Reason::PageUnported)?;
            let motivation = motivation.collect::<Option<Vec<_>>>().ok_or(Reason::PageUnported)?;
            if evidence.is_empty() && motivation.is_empty() {
                continue;
            }
            let intent = state.intent.iter().map(|name| (name.clone(), row.get(name).cloned().unwrap_or(J::Null)));
            items.push(Item {
                collection: collection.id.clone(),
                path: shown.source.0.clone(),
                plan: key.clone(),
                version: shown.row_version,
                intent: J::Obj(intent.collect()),
                evidence,
                motivation,
            });
        }
        Ok((items, found.matched > found.page.len()))
    }

    /// Refuse a plan with an item that Python could refuse to read, since it then counts the whole plan as unavailable
    /// (`planning._validate_authorized_snapshot`).
    fn readable(&self, query: &Query, collection: &Collection, governed: bool) -> Result<(), Reason> {
        let Admitted { state, rules, .. } = self.admitted;
        let mut ids = query
            .conn
            .prepare("SELECT row_id FROM items WHERE collection_id=? ORDER BY row_id")
            .map_err(|error| query.failed(error))?;
        let ids = ids
            .query_map([&collection.id], |row| row.get(0))
            .and_then(Iterator::collect::<rusqlite::Result<Vec<i64>>>)
            .map_err(|error| query.failed(error))?;
        let mut statement = query.whole_row(collection)?;
        for row_id in ids {
            if query.control.late() {
                return Err(Reason::Deadline);
            }
            let (_, item) = query.stored_row(&mut statement, collection, row_id)?;
            if !rules.reads(&item, state, governed) {
                return Err(Reason::PageUnported);
            }
        }
        Ok(())
    }
}

fn binding(entry: &J) -> Option<Binding> {
    let text = |name: &str| if let Some(J::Str(text)) = entry.get(name) { Some(text.clone()) } else { None };
    let collection = text("collection")?;
    let id = referenced(&collection)?.to_owned();
    Some(Binding { collection, id, role: text("role")?, view: text("view")? })
}

/// The most that Python's reply to its query of a plan can be: `planning._valid_query_payload` holds each row twice, once
/// as text inside a text.
#[derive(Default)]
struct Size {
    rows: usize,
    escaped: usize,
    sources: usize,
    nodes: usize,
}

impl Size {
    /// The members around the rows: the query with its columns and filters, the hashes and the note on links.
    const AROUND: usize = 3 * 1024;
    const NODES_AROUND: usize = 128;

    fn add(&mut self, row: &J, source: &str) {
        fn nodes(value: &J) -> usize {
            1 + match value {
                J::Arr(items) => items.iter().map(nodes).sum(),
                J::Obj(entries) => entries.iter().map(|(_, value)| nodes(value)).sum(),
                _ => 0usize,
            }
        }
        let text = row.canonical();
        self.rows += text.len() + 1;
        self.escaped += J::Str(text).canonical().len();
        // A hash and the names beside it.
        self.sources += J::str(source).canonical().len() + 100;
        // A row gets its id and names its source.
        self.nodes += nodes(row) + 4;
    }

    fn fits(&self, limits: &Limits) -> bool {
        self.rows + self.sources + Size::AROUND <= limits.string_bytes
            && self.rows + self.escaped + 3 * self.sources + 3 * Size::AROUND <= limits.reply_bytes
            && self.nodes + Size::NODES_AROUND <= limits.nodes
    }
}

/// How often each reason holds, in Python's order.
struct Counts<'a>(Vec<(&'a str, i64)>);

impl Counts<'_> {
    fn add(&mut self, reason: Missing) {
        let count = self.0.iter_mut().find(|(name, _)| *name == reason.name());
        count.expect("the frame names every reason").1 += 1;
    }
}

fn count(count: usize) -> J {
    J::Int(count as i64)
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    let revision = window.commit_seq;
    let conn = window.read(Path::new(STORE_FILE))?;
    let (reply, records) = review(admitted, conn, &control)?;
    // A policy that came while the review ran decides what this reply may hold.
    read::governance_inert(&admitted.read.vault)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents: Vec::new(),
        revision,
        timings: Default::default(),
    })
}

/// `plan_progress.review`.
fn review(admitted: &Admitted, conn: &rusqlite::Connection, control: &Control) -> Result<(J, Vec<Record>), Reason> {
    let state = &admitted.state;
    let review = Review::open(admitted, read::Reader { conn, control, state: &admitted.read })?;
    let (plans, unresolved) = review.plans()?;
    let mut records = Records::default();
    let (mut items, mut more) = (Vec::new(), false);
    for plan in &plans {
        let (found, truncated) = review.page(plan)?;
        records.add(&plan.path, &plan.id, review.generation(&plan.id)?);
        items.extend(found);
        more |= truncated;
    }
    // Rust orders texts by their UTF-8 bytes, which is Python's order by code point.
    items.sort_by(|left, right| (&left.collection, &left.plan).cmp(&(&right.collection, &right.plan)));
    let matched = items.len();
    items.truncate(admitted.limit);

    let premises = motivation::read(&review, &items, &mut records)?;
    let mut views = evidence::Views::new(&review);
    let mut unavailable = Counts(state.unavailable.iter().map(|name| (name.as_str(), 0)).collect());
    let mut shown = Vec::with_capacity(items.len());
    for item in &items {
        if control.late() {
            return Err(Reason::Deadline);
        }
        records.add(&item.path, &item.plan, item.version);
        let mut tally = Tally::new(&state.roles);
        let mut evidence = Vec::with_capacity(item.evidence.len());
        for binding in &item.evidence {
            let outcome = views.observe(binding, &mut records)?;
            tally.observed(binding, &outcome);
            evidence.push(shown_evidence(binding, &outcome, &mut unavailable));
        }
        let mut motivation = Vec::with_capacity(item.motivation.len());
        for (reference, id) in &item.motivation {
            let outcome = premises.superseded(id);
            tally.premise(outcome);
            motivation.push(shown_motivation(reference, outcome, &mut unavailable));
        }
        let plan_ref = links::row_ref(PLANNING, &item.collection, &item.plan).ok_or(Reason::PageUnported)?;
        shown.push(J::obj([
            ("plan_ref", J::Str(plan_ref)),
            ("collection_id", J::str(item.collection.as_str())),
            ("plan_id", J::str(item.plan.as_str())),
            ("intent", item.intent.clone()),
            ("evidence", J::Arr(evidence)),
            ("motivation", J::Arr(motivation)),
            ("divergence", tally.shown()),
        ]));
    }
    let reply = J::obj([
        ("mode", J::str(state.mode.as_str())),
        ("derived", J::Bool(true)),
        ("read_only", J::Bool(true)),
        ("generated_at", J::str(state.generated_at.as_str())),
        ("collections_scanned", count(plans.len())),
        ("collections_unavailable", J::Int(unresolved)),
        ("items_matched", count(matched)),
        ("items_reviewed", count(shown.len())),
        ("truncated", J::Bool(matched > admitted.limit || more)),
        ("bindings_executed", count(views.executed)),
        ("bindings_truncated", J::Bool(views.truncated)),
        ("motivation_consulted", count(premises.consulted)),
        ("motivation_truncated", J::Bool(premises.truncated)),
        ("unavailable", J::obj(unavailable.0.into_iter().map(|(name, count)| (name, J::Int(count))))),
        ("items", J::Arr(shown)),
    ]);
    // `review_ids.mark_items` gives an id to what holds a `ref` and a `fingerprint`. Nothing here holds one.
    Ok((reply, records.0.into_values().collect()))
}

fn shown_evidence(binding: &Binding, outcome: &Result<Observed, Missing>, unavailable: &mut Counts) -> J {
    let (reason, observed) = match outcome {
        Ok(observed) => (J::Null, observed.shown()),
        Err(reason) => {
            unavailable.add(*reason);
            (J::str(reason.name()), J::Null)
        }
    };
    J::obj([
        ("role", J::str(binding.role.as_str())),
        ("view", J::str(binding.view.as_str())),
        ("collection", J::str(binding.collection.as_str())),
        ("resolved", J::Bool(outcome.is_ok())),
        ("unresolved_reason", reason),
        ("observed", observed),
    ])
}

fn shown_motivation(reference: &str, outcome: Result<bool, Missing>, unavailable: &mut Counts) -> J {
    let (reason, superseded) = match outcome {
        Ok(superseded) => (J::Null, J::Bool(superseded)),
        Err(reason) => {
            unavailable.add(reason);
            (J::str(reason.name()), J::Null)
        }
    };
    J::obj([
        ("memory", J::str(reference)),
        ("resolved", J::Bool(outcome.is_ok())),
        ("unresolved_reason", reason),
        ("superseded", superseded),
    ])
}

/// `plan_progress.divergence`: the counts of one item.
struct Tally<'a> {
    /// Each role with its entries and with the rows that their views matched.
    roles: Vec<(&'a str, i64, i64)>,
    bindings: i64,
    resolved: i64,
    premises: i64,
    known: i64,
    superseded: i64,
}

impl<'a> Tally<'a> {
    fn new(roles: &'a [String]) -> Tally<'a> {
        let roles = roles.iter().map(|role| (role.as_str(), 0, 0)).collect();
        Tally { roles, bindings: 0, resolved: 0, premises: 0, known: 0, superseded: 0 }
    }

    fn observed(&mut self, binding: &Binding, outcome: &Result<Observed, Missing>) {
        self.bindings += 1;
        self.resolved += i64::from(outcome.is_ok());
        if let Some((_, entries, rows)) = self.roles.iter_mut().find(|(role, ..)| *role == binding.role) {
            *entries += 1;
            *rows += outcome.as_ref().map_or(0, |observed| observed.matched as i64);
        }
    }

    fn premise(&mut self, outcome: Result<bool, Missing>) {
        self.premises += 1;
        self.known += i64::from(outcome.is_ok());
        self.superseded += i64::from(outcome == Ok(true));
    }

    fn shown(&self) -> J {
        let named = |name: &str, count: i64| (name.to_owned(), J::Int(count));
        let mut counts = vec![
            named("evidence_bindings", self.bindings),
            named("resolved_bindings", self.resolved),
            named("unresolved_bindings", self.bindings - self.resolved),
        ];
        counts.extend(self.roles.iter().map(|(role, entries, _)| (format!("{role}_bindings"), J::Int(*entries))));
        counts.extend(self.roles.iter().map(|(role, _, rows)| (format!("{role}_observations"), J::Int(*rows))));
        counts.extend([
            named("motivation_refs", self.premises),
            named("motivation_resolved", self.known),
            named("motivation_unresolved", self.premises - self.known),
            named("motivation_superseded", self.superseded),
        ]);
        J::Obj(counts)
    }
}

/// What the reply rests on, each unit once.
#[derive(Default)]
struct Records(BTreeMap<(String, String), Record>);

impl Records {
    fn add(&mut self, path: &str, unit: &str, revision: i64) {
        self.0.entry((path.to_owned(), unit.to_owned())).or_insert_with(|| Record {
            path: path.to_owned(),
            unit: unit.to_owned(),
            revision,
            fragment: String::new(),
            whole: false,
        });
    }
}

impl Review<'_> {
    /// The generation of a collection, which moves with each of its commits.
    fn generation(&self, id: &str) -> Result<i64, Reason> {
        self.reader
            .conn
            .query_row("SELECT generation FROM collections WHERE collection_id=?", [id], |row| row.get(0))
            .map_err(self.reader.fail(Reason::StoreError))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_reference_is_read_only_in_the_spelling_that_every_reader_takes() {
        let id = "00000000-0000-4000-8000-00000000000a";
        for scheme in SCHEMES {
            assert_eq!(referenced(&format!("{scheme}memory/{id}")), Some(id));
        }
        for text in [id.to_owned(), format!("EXOMEM://memory/{id}"), format!(" exomem://memory/{id}"), format!("exomem://plan/{id}"),
                     format!("exomem://memory/{}", id.to_uppercase())] {
            assert_eq!(referenced(&text), None, "{text}");
        }
    }

    #[test]
    fn the_counts_keep_each_role_apart_and_never_add_an_unanswered_view() {
        let roles = ["built".to_owned(), "done".to_owned()];
        let binding = |role: &str| Binding { collection: String::new(), id: String::new(), role: role.into(), view: String::new() };
        let observed = |matched| Ok(Observed { collection_id: String::new(), snapshot: String::new(), matched, returned: 0, truncated: true });
        let mut tally = Tally::new(&roles);
        tally.observed(&binding("done"), &observed(3));
        tally.observed(&binding("built"), &observed(4));
        tally.observed(&binding("built"), &Err(Missing::View));
        for outcome in [Ok(true), Ok(false), Err(Missing::Motivation)] {
            tally.premise(outcome);
        }
        assert_eq!(tally.shown(), J::Obj([
            ("evidence_bindings", 3), ("resolved_bindings", 2), ("unresolved_bindings", 1), ("built_bindings", 2),
            ("done_bindings", 1), ("built_observations", 4), ("done_observations", 3), ("motivation_refs", 3),
            ("motivation_resolved", 2), ("motivation_unresolved", 1), ("motivation_superseded", 1),
        ].map(|(name, count)| (name.to_owned(), J::Int(count))).to_vec()));
    }
}
