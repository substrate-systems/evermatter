//! `query_plan_items`: the query of one plan, for the vault owner. Python's path is `planning.query` ->
//! `record_governance.query_collection_and_links` -> `planning._project_query` -> `collection_refs.mark_rows`; each part
//! here names what it ports. `state.records.plans` (`read_engine_client.records_frame_state`) states every word that
//! decides something. The rules for a stored item are also those of a review of the plans (`progress`).

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::path::Path;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use super::{
    aggregates, header_value, identify, name, saved, source, Collection, Direction, Kept, Kind, Name, Query, RawFilter, Schema,
    Shown, Smallest, Spec, State,
    AMBIGUOUS, COLLECTION_ID, INFERRED, ITEM_VERSION, MAX_FILTERS, RECORD_ID,
};
use crate::calendar::{self, Day};
use crate::cells::Memo;
use crate::filters::{self, Filter, Op};
use crate::json::J;
use crate::links::{self, Links, SCHEMES};
use crate::list;
use crate::note;
use crate::page::{self, BASE64, TOKEN_CHUNK};
use crate::protocol::{Reason, Record, Request};
use crate::read;
use crate::sha256;
use crate::store::{Window, STORE_FILE};
use crate::yaml::Y;

/// The type of a plan, as the store names it.
pub(crate) const PLANNING: &str = "planning";

/// `state.records.plans`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Plans {
    /// The name that a reply gives to the key of an item.
    key: String,
    /// The clock of the reply.
    generated_at: String,
    /// The call's filters as JSON text: the reply repeats them, and the frame's `args` lose the order of their keys.
    filters: String,
    /// What `planning.query` takes where the call names nothing.
    defaults: Defaults,
    /// The lifecycle that selects the items of every lifecycle.
    every_lifecycle: String,
    /// None when Python cannot read the vault's Planning values.
    rules: Option<Rules>,
    /// The field by which an item names the one above it.
    parent: String,
    /// For a list of the plans, what Python says last where the vault has none, as compact JSON text.
    first: Option<String>,
    lists: Lists,
    limits: Limits,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Defaults {
    limit: i64,
    lifecycle: String,
    hierarchy_mode: Mode,
    hierarchy_depth: i64,
    hierarchy_limit: i64,
    output_format: Format,
}

/// The fields of an item that hold a list with rules of its own, and the most entries of each.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Lists {
    pub(crate) evidence: String,
    pub(crate) motivation: String,
    pub(crate) roles: Vec<String>,
    pub(crate) most_evidence: usize,
    pub(crate) most_motivation: usize,
}

/// What the reply to a query can hold (`planning._valid_query_payload`), and how large a plan the port reads.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    string_bytes: usize,
    reply_bytes: usize,
    nodes: usize,
    items: usize,
}

/// The closed set of `output_format` that this port writes.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Format {
    Json,
    Markdown,
}

impl Format {
    fn name(self) -> &'static str {
        match self {
            Format::Json => "json",
            Format::Markdown => "markdown",
        }
    }
}

/// The closed set of `hierarchy_mode`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Mode {
    None,
    Ancestors,
    Descendants,
}

impl Mode {
    fn name(self) -> &'static str {
        match self {
            Mode::None => "none",
            Mode::Ancestors => "ancestors",
            Mode::Descendants => "descendants",
        }
    }
}

// --- What a stored item may hold ----------------------------------------------------------------------------------------

/// What an item of a plan may hold (`planning.normalize_item`), and which items the review takes. An item that these
/// rules do not take can still be one that Python reads.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Rules {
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
    pub(crate) selected: BTreeMap<String, String>,
    /// The fields that Python shows in the current scheme, however the plan spells them.
    pub(crate) references: Vec<String>,
    pub(crate) fields: Fields,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Standing {
    lifecycle: Vec<String>,
    commitment: Vec<String>,
    horizon: Vec<String>,
}

/// The names of the fields that have a rule of their own.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Fields {
    pub(crate) title: String,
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
    pub(crate) fn reads(&self, item: &J, lists: &Lists, governed: bool) -> bool {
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
        self.reads_optional(item, lists, governed)
    }

    /// `planning._validate_optional`.
    fn reads_optional(&self, item: &J, lists: &Lists, governed: bool) -> bool {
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
                && matches!(entry.get("role"), Some(J::Str(role)) if lists.roles.contains(role))
                && is_text(entry.get("view"), 128)
        };
        let is_execution = |entry: &J| {
            has_members(entry, &["kind", "ref"], Some("label"))
                && matches!(entry.get("kind"), Some(J::Str(kind)) if is_execution_kind(kind))
                && is_text(entry.get("ref"), 2048)
                && (entry.get("label").is_none() || is_text(entry.get("label"), 256))
        };
        tagged
            && list(&lists.evidence, lists.most_evidence, &is_evidence)
            && list(&self.fields.execution, 16, &is_execution)
            && (!governed || list(&lists.motivation, lists.most_motivation, &|entry| names_a_page(Some(entry))))
    }
}

/// The id in a reference to a page or a collection. None for a spelling that Python reads by other rules.
pub(crate) fn referenced(text: &str) -> Option<&str> {
    let id = SCHEMES.iter().find_map(|scheme| text.strip_prefix(scheme))?.strip_prefix("memory/")?;
    read::canonical_uuid(id).then_some(id)
}

/// The vault keeps its pages in the store, at a place that this port reads.
pub(crate) fn placed(vault: &read::Vault) -> Result<(), Reason> {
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


// --- The call -----------------------------------------------------------------------------------------------------------

/// The arguments of `plan_memory(action="query")`. Another argument that holds a value is a query that the port does not
/// serve.
#[derive(Debug, Default, PartialEq, Deserialize)]
struct Args {
    action: String,
    collection: Option<String>,
    plan_id: Option<String>,
    filters: Option<Vec<Value>>,
    columns: Option<Vec<String>>,
    sort_by: Option<String>,
    descending: Option<bool>,
    date_from: Option<String>,
    date_to: Option<String>,
    date_column: Option<String>,
    limit: Option<i64>,
    lifecycle: Option<String>,
    hierarchy_mode: Option<Mode>,
    hierarchy_depth: Option<i64>,
    hierarchy_limit: Option<i64>,
    continuation: Option<String>,
    output_format: Option<Format>,
    aggregate: Option<String>,
    view: Option<String>,
    #[serde(flatten)]
    other: BTreeMap<String, Value>,
}

/// What a query selects and shows, as the reply repeats it.
struct Shape {
    /// The filters in their written order, with the reference fields' values as a row shows them.
    filters: Vec<J>,
    columns: Option<Vec<String>>,
    sort_by: Option<String>,
    descending: bool,
    date_from: Option<String>,
    date_to: Option<String>,
    date_column: Option<String>,
    aggregate: Option<String>,
    limit: i64,
}

pub(super) struct Admitted {
    read: read::State,
    plans: Plans,
    work: Work,
}

enum Work {
    /// `plan_memory(action="inspect")` without a collection.
    List,
    Query(Box<Asked>),
}

/// The query of one plan.
struct Asked {
    rules: Rules,
    collection: Name,
    /// The one item that the call names.
    plan_id: Option<String>,
    /// The saved view that takes the place of the shape.
    view: Option<String>,
    shape: Shape,
    lifecycle: String,
    hierarchy_mode: Mode,
    hierarchy_depth: usize,
    hierarchy_limit: usize,
    continuation: Option<String>,
    format: Format,
}

/// The decisions that read no store.
pub(super) fn admit(request: &Request, state: &State, mut plans: Plans) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &["mcp"])?;
    placed(&read.vault)?;
    read::governance_inert(&read.vault)?;
    let args: Args = serde_json::from_value(request.args.clone()).map_err(|_| Reason::ArgsUnported)?;
    let absent = |value: &Value| value.is_null() || *value == Value::Bool(false);
    if args.action == "inspect" {
        // Any other argument is for the inspection of one plan.
        let bare = Args { action: args.action.clone(), other: args.other.clone(), ..Args::default() };
        let listed = args == bare && args.other.values().all(absent);
        return if listed { Ok(Admitted { read, plans, work: Work::List }) } else { Err(Reason::ArgsUnported) };
    }
    let rules = plans.rules.take().ok_or(Reason::RegistrySkew)?;
    if args.action != "query"
        || !args.other.values().all(absent)
        // Python reads an empty text as one that was not given, but not everywhere.
        || [&args.sort_by, &args.date_from, &args.date_to, &args.date_column, &args.aggregate, &args.view]
            .into_iter()
            .flatten()
            .any(String::is_empty)
    {
        return Err(Reason::ArgsUnported);
    }
    let collection = name(args.collection.as_deref().ok_or(Reason::ArgsUnported)?, &state.ref_prefix)?;

    let J::Arr(mut filters) = J::from_compact(&plans.filters).ok_or(Reason::BadFrame)? else { return Err(Reason::BadFrame) };
    let sent = args.filters.as_deref().unwrap_or_default().iter().map(super::from_value).collect::<Option<Vec<_>>>();
    if J::Arr(sent.ok_or(Reason::ArgsUnported)?).canonical() != J::Arr(filters.clone()).canonical() {
        return Err(Reason::BadFrame);
    }
    let equal = |column: &str, value: &str| {
        J::obj([("column", J::str(column)), ("op", J::str("eq")), ("value", J::str(value))])
    };
    let Defaults { limit, lifecycle, hierarchy_mode, hierarchy_depth, hierarchy_limit, output_format } = &plans.defaults;
    let (mut limit, mut lifecycle) = (args.limit.unwrap_or(*limit), args.lifecycle.clone().unwrap_or_else(|| lifecycle.clone()));
    if let Some(key) = &args.plan_id {
        // `plan_memory._validate_arguments` words the refusal of any other argument beside the id.
        let alone = Args {
            action: args.action.clone(),
            collection: args.collection.clone(),
            plan_id: Some(key.clone()),
            other: args.other.clone(),
            ..Args::default()
        };
        if args != alone {
            return Err(Reason::ArgsUnported);
        }
        filters = vec![equal(&plans.key, key)];
        limit = 1;
        lifecycle = plans.every_lifecycle.clone();
    }
    if let Some(name) = &args.view {
        // A view takes the place of the filters and of the lifecycle. Python words the refusal of either beside it.
        let beside = Args {
            action: args.action.clone(),
            collection: args.collection.clone(),
            view: Some(name.clone()),
            hierarchy_mode: args.hierarchy_mode,
            hierarchy_depth: args.hierarchy_depth,
            hierarchy_limit: args.hierarchy_limit,
            continuation: args.continuation.clone(),
            output_format: args.output_format,
            other: args.other.clone(),
            ..Args::default()
        };
        if args != beside {
            return Err(Reason::ArgsUnported);
        }
    } else if lifecycle != plans.every_lifecycle {
        if !rules.lifecycles.contains(&lifecycle) {
            return Err(Reason::ArgsUnported);
        }
        filters.push(equal(&rules.fields.lifecycle, &lifecycle));
    }
    let hierarchy_mode = args.hierarchy_mode.unwrap_or(*hierarchy_mode);
    let hierarchy_depth = args.hierarchy_depth.unwrap_or(*hierarchy_depth);
    let hierarchy_limit = args.hierarchy_limit.unwrap_or(*hierarchy_limit);
    if args.aggregate.is_some() && (hierarchy_mode != Mode::None || args.continuation.is_some()) {
        return Err(Reason::ArgsUnported);
    }
    // `planning._valid_query_descriptor`.
    if !(0..=8).contains(&hierarchy_depth) || !(1..=MOST_NODES as i64).contains(&hierarchy_limit) {
        return Err(Reason::ArgsUnported);
    }
    let (hierarchy_depth, hierarchy_limit) = (hierarchy_depth as usize, hierarchy_limit as usize);
    let shape = Shape {
        filters,
        columns: args.columns,
        sort_by: args.sort_by,
        descending: args.descending.unwrap_or(false),
        date_from: args.date_from,
        date_to: args.date_to,
        date_column: args.date_column,
        aggregate: args.aggregate,
        limit,
    };
    let format = args.output_format.unwrap_or(*output_format);
    let asked = Asked {
        rules, collection, plan_id: args.plan_id, view: args.view, shape, lifecycle, hierarchy_mode, hierarchy_depth,
        hierarchy_limit, continuation: args.continuation, format,
    };
    Ok(Admitted { read, plans, work: Work::Query(Box::new(asked)) })
}

// --- The reply ----------------------------------------------------------------------------------------------------------

/// `context_refs.emitted_values`.
fn emitted(value: J) -> J {
    match value {
        J::Str(text) => J::Str(links::emitted(&text)),
        J::Arr(items) => J::Arr(items.into_iter().map(emitted).collect()),
        J::Obj(entries) => J::Obj(entries.into_iter().map(|(name, value)| (name, emitted(value))).collect()),
        value => value,
    }
}

/// `planning._valid_hierarchy`: the most nodes, and the most edges, of a reply.
const MOST_NODES: usize = 500;

/// One item of the plan, as a hierarchy knows it.
struct Item {
    /// Where the plan's own order has it: its file, then its key.
    place: (String, String),
    row_id: i64,
    /// The key of the item above it, which the plan may no longer have.
    parent: Option<String>,
}

/// What the one pass over the plan found.
#[derive(Default)]
struct Found {
    matched: usize,
    /// The rows of the page, in answer order.
    page: Vec<i64>,
    /// The first rows in the plan's own order, which name the columns of a page.
    leading: Vec<i64>,
    /// Every item of the plan, for a hierarchy.
    items: Vec<Item>,
}

/// One query of a plan on the store's snapshot.
struct Reading<'a> {
    plans: &'a Plans,
    asked: &'a Asked,
    query: &'a Query<'a>,
    collection: &'a Collection,
}

impl Reading<'_> {
    fn is_reference(&self, name: &str) -> bool {
        self.asked.rules.references.iter().any(|field| field == name)
    }

    /// Whether a filter or a sort can read the column: a plain field, or the key of the item.
    fn selects(&self, name: &str) -> bool {
        name == self.plans.key || self.collection.field(name).is_some_and(Spec::selects)
    }

    /// The value that a filter or a sort reads: a reference as the row shows it (`record_formats.projected_roots`).
    fn value(&self, item: &J, key: &str, name: &str) -> J {
        if name == self.plans.key {
            return J::str(key);
        }
        let value = item.get(name).cloned().unwrap_or(J::Null);
        if self.is_reference(name) { emitted(value) } else { value }
    }

    fn filter(&self, column: String, op: Op, value: &J) -> Result<Filter, Reason> {
        if !self.selects(&column) {
            return Err(Reason::ArgsUnported);
        }
        let as_string = self.collection.field(&column).is_some_and(|spec| spec.kind == Kind::String);
        Filter::new(column, op, value, as_string).map_err(|_| Reason::ArgsUnported)
    }

    /// The filters of the query as the reply repeats them (`record_formats._emitted_link_filters`), and as they select.
    fn filters(&self, shape: &Shape) -> Result<(Vec<J>, Vec<Filter>), Reason> {
        let (mut shown, mut filters) = (Vec::new(), Vec::new());
        if shape.filters.len() > MAX_FILTERS {
            return Err(Reason::ArgsUnported);
        }
        for written in &shape.filters {
            let raw = serde_json::from_str(&written.canonical()).ok();
            let RawFilter { column, op, .. } = raw.ok_or(Reason::ArgsUnported)?;
            let J::Obj(mut members) = written.clone() else { return Err(Reason::ArgsUnported) };
            if self.is_reference(&column) {
                for (name, value) in &mut members {
                    if name == "value" {
                        *value = emitted(std::mem::replace(value, J::Null));
                    }
                }
            }
            let written = J::Obj(members);
            filters.push(self.filter(column, op, written.get("value").unwrap_or(&J::Null))?);
            shown.push(written);
        }
        for (op, bound) in [(Op::Gte, &shape.date_from), (Op::Lte, &shape.date_to)] {
            let Some(bound) = bound else { continue };
            let column = match &shape.date_column {
                Some(column) => column.as_str(),
                None => match self.query.dated(self.collection) {
                    Ok(column) => column,
                    // Python ignores the bounds of a plan that declares no such column.
                    Err(Reason::ArgsUnported) if self.collection.field(DATE).is_none() => continue,
                    Err(reason) => return Err(reason),
                },
            };
            filters.push(self.filter(column.to_owned(), op, &J::str(bound.as_str()))?);
        }
        Ok((shown, filters))
    }

    /// Read every row of the plan once: refuse the call for one that Python could refuse to read
    /// (`planning._validate_authorized_snapshot`), and select the page (`query_data.evaluate_rows`).
    fn scan(
        &self, filters: &[Filter], sort_by: Option<&str>, descending: bool, window: std::ops::Range<usize>, lead: usize,
    ) -> Result<Found, Reason> {
        let Reading { plans, asked: Asked { rules, hierarchy_mode, .. }, query, collection } = self;
        let governed = collection.field(&plans.lists.motivation).is_some_and(|spec| spec.kind == Kind::Array);
        let mut ids = query
            .conn
            .prepare("SELECT row_id FROM items WHERE collection_id=? ORDER BY row_id")
            .map_err(|error| query.failed(error))?;
        let ids = ids
            .query_map([&collection.id], |row| row.get(0))
            .and_then(|ids| ids.take(plans.limits.items + 1).collect::<rusqlite::Result<Vec<i64>>>())
            .map_err(|error| query.failed(error))?;
        // Python counts the rows that a request visits, and refuses one that visits too many.
        if ids.len() > plans.limits.items {
            return Err(Reason::ArgsUnported);
        }
        let mut statement = query.whole_row(collection)?;
        let (mut page, mut leading) = (Smallest::new(window.end), Smallest::new(lead));
        let (mut matched, mut items) = (0, Vec::new());
        for row_id in ids {
            if query.control.late() {
                return Err(Reason::Deadline);
            }
            let (head, stored) = query.stored_row(&mut statement, collection, row_id)?;
            if !rules.reads(&stored, &plans.lists, governed) {
                return Err(Reason::PageUnported);
            }
            let file = match (collection.kept, &head.file) {
                (Kept::Summary, _) => "",
                (Kept::Files, Some(file)) if *file != collection.source && links::under(&collection.source, file) => file,
                _ => return Err(Reason::PageUnported),
            };
            let place = (file, head.key.as_str(), 0, 0);
            leading.push((None, place, row_id));
            if *hierarchy_mode != Mode::None {
                // The check above took only a reference in its plain form, whose last part is the key.
                let parent = match stored.get(&plans.parent) {
                    Some(J::Str(text)) => text.rsplit('/').next().map(str::to_owned),
                    _ => None,
                };
                items.push(Item { place: (file.to_owned(), head.key.clone()), row_id, parent });
            }
            let mut selected = true;
            for filter in filters {
                selected = filter
                    .matches(&self.value(&stored, &head.key, &filter.column))
                    .map_err(|_| Reason::ArgsUnported)?;
                if !selected {
                    break;
                }
            }
            if !selected {
                continue;
            }
            matched += 1;
            let order = match sort_by {
                Some(name) => {
                    let key = filters::sort_key(&self.value(&stored, &head.key, name)).map_err(|_| Reason::ArgsUnported)?;
                    Some(Direction { key, descending })
                }
                None => None,
            };
            page.push((order, place, row_id));
        }
        let mut page = page.finish();
        page.drain(..window.start.min(page.len()));
        Ok(Found { matched, page, leading: leading.finish(), items })
    }

    /// One number, or the values of one column, for the rows that the filters select. It reads each value as it is
    /// stored, which can be another one than a reference shows.
    fn reduced(&self, aggregate: &str, filters: &[Filter], matched: usize) -> Result<J, Reason> {
        let reduction = self.query.state.aggregate.as_ref().ok_or(Reason::ArgsUnported)?;
        let is_stored = |name: &str| self.collection.field(name).is_some() && !self.is_reference(name);
        let column = aggregate.split_once(':').map(|(_, column)| column.trim_matches(crate::fold::is_space));
        if aggregate.trim_matches(crate::fold::is_space) == "count" {
            return Ok(J::obj([("count", J::Int(matched as i64))]));
        }
        if !column.is_some_and(is_stored) || !filters.iter().all(|filter| is_stored(&filter.column)) {
            return Err(Reason::ArgsUnported);
        }
        let (reply, _) = aggregates::serve(self.query, self.collection, reduction, aggregate, filters, J::Null)?;
        reply.get("aggregate").cloned().ok_or(Reason::StoreError)
    }

    /// The columns of a page that names none (`query_data._infer_columns`): the names that the first rows hold, each
    /// where a row shows it first.
    fn inferred(&self, leading: &[i64]) -> Result<Vec<String>, Reason> {
        if leading.is_empty() {
            return Ok(Vec::new());
        }
        let fields: Vec<&str> = self.collection.fields.iter().map(|(name, _)| name.as_str()).collect();
        let held = self.query.held(self.collection, &fields, leading)?;
        let mut held: Vec<(usize, &str)> = fields.iter().zip(held).filter_map(|(name, place)| Some((place?, *name))).collect();
        // The sort keeps the order that a row has its fields in.
        held.sort_by_key(|(place, _)| *place);
        let first = held.partition_point(|(place, _)| *place == 0);
        let names = held[..first].iter().map(|(_, name)| *name).chain(self.system()).chain(held[first..].iter().map(|(_, name)| *name));
        Ok(names.map(str::to_owned).collect())
    }

    /// The names that a row holds beside its fields, in their order.
    fn system(&self) -> [&str; 5] {
        [COLLECTION_ID, &self.plans.key, INFERRED, AMBIGUOUS, ITEM_VERSION]
    }

    /// Read the rows, with each reference as Python shows it. Each shows every field, or the declared ones of `columns`.
    fn rows(&self, columns: Option<&[String]>, row_ids: &[i64]) -> Result<Vec<Shown>, Reason> {
        let declared: Option<Vec<String>> = columns
            .map(|columns| columns.iter().filter(|name| self.collection.field(name).is_some()).cloned().collect());
        let mut statement = self.query.whole_row(self.collection)?;
        let mut rows = Vec::with_capacity(row_ids.len());
        for row_id in row_ids {
            if self.query.control.late() {
                return Err(Reason::Deadline);
            }
            let mut shown = self.query.row(&mut statement, self.collection, declared.as_deref(), *row_id)?;
            for (name, value) in &mut shown.row {
                if self.is_reference(name) {
                    *value = emitted(std::mem::replace(value, J::Null));
                }
            }
            rows.push(shown);
        }
        Ok(rows)
    }

    /// The members of a row in the reply's order. The key keeps the name that `identify` finds it by.
    fn members(&self, shown: &Shown, columns: Option<&[String]>) -> Vec<(String, J)> {
        let Some(columns) = columns else { return shown.row.clone() };
        let stored = |name: &str| if name == self.plans.key { RECORD_ID } else { name }.to_owned();
        columns
            .iter()
            .map(|name| stored(name))
            .map(|name| {
                let value = shown.row.iter().find(|(held, _)| *held == name).map_or(J::Null, |(_, value)| value.clone());
                (name, value)
            })
            .collect()
    }

    fn named(&self, mut row: Vec<(String, J)>) -> J {
        for (name, _) in &mut row {
            if name == RECORD_ID {
                name.clone_from(&self.plans.key);
            }
        }
        J::Obj(row)
    }

    /// What the reply rests on beside the plan itself: each row, and each page or row that a link of one names.
    fn rests_on(&self, parts: &[Shown], records: &mut Records) -> Result<(), Reason> {
        let mut texts = BTreeSet::new();
        for part in parts {
            let key = part.row.iter().find(|(name, _)| name == RECORD_ID);
            if let Some((_, J::Str(key))) = key {
                records.add(&part.source.0, key, part.row_version);
            }
            for (name, value) in &part.row {
                if let Some(spec) = self.collection.field(name) {
                    link_texts(value, spec, &mut texts);
                }
            }
        }
        for text in texts {
            let (path, unit, revision) = self.linked(text)?.ok_or(Reason::ProjectedLinks)?;
            records.add(&path, &unit, revision);
        }
        Ok(())
    }

    /// The page or the row that a proved link names (`links::Targets`).
    fn linked(&self, text: &str) -> Result<Option<(String, String, i64)>, Reason> {
        let conn = self.query.conn;
        let page = |sql: &str, name: &str| {
            conn.query_row(sql, [name], |row| {
                let path: String = row.get(0)?;
                Ok((path.clone(), path, row.get(1)?))
            })
            .optional()
            .map_err(|error| self.query.failed(error))
        };
        if let Some(rest) = links::unschemed(text) {
            if let Some(id) = rest.strip_prefix("memory/") {
                return page(
                    "SELECT p.path,p.revision FROM identities i JOIN store_pages p ON p.path=i.path \
                     WHERE i.status='valid' AND i.exomem_id=?",
                    id,
                );
            }
            let mut parts = rest.splitn(3, '/').skip(1);
            let (Some(collection), Some(key)) = (parts.next(), parts.next()) else { return Ok(None) };
            return conn
                .query_row(
                    "SELECT COALESCE(i.view_path,c.manifest_path),i.item_key,i.row_version FROM collections c \
                     JOIN items i ON i.collection_id=c.collection_id WHERE c.collection_id=? AND i.item_key=?",
                    [collection, key],
                    |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
                )
                .optional()
                .map_err(|error| self.query.failed(error));
        }
        let inner = text.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).unwrap_or(text);
        let target = inner.split(['|', '#']).next().unwrap_or_default().trim_matches(crate::fold::is_space);
        let path = format!("{}.md", target.strip_suffix(".md").unwrap_or(target));
        const PAGE: &str = "SELECT path,revision FROM store_pages WHERE path=?";
        match page(PAGE, &path)? {
            Some(found) => Ok(Some(found)),
            None => page(PAGE, &format!("{}{path}", self.query.state.managed_prefix)),
        }
    }
}

/// The items around the rows of a page (`planning._hierarchy`), by their keys.
struct Hierarchy<'a> {
    roots: Vec<&'a str>,
    nodes: BTreeSet<&'a str>,
    /// The item above, then the one below.
    edges: Vec<(&'a str, &'a str)>,
    truncated: bool,
}

impl<'a> Hierarchy<'a> {
    fn around(mut roots: Vec<&'a str>, items: &'a [Item], mode: Mode, depth: usize, limit: usize) -> Self {
        let mut truncated = roots.len() > limit;
        roots.truncate(limit);
        let (mut above, mut below) = (BTreeMap::new(), BTreeMap::<&str, Vec<&str>>::new());
        for item in items {
            let key = item.place.1.as_str();
            above.insert(key, item.parent.as_deref());
            if let Some(parent) = &item.parent {
                below.entry(parent).or_default().push(key);
            }
        }
        below.values_mut().for_each(|keys| keys.sort_unstable());
        let mut nodes: BTreeSet<&str> = roots.iter().copied().collect();
        let (mut edges, mut known) = (Vec::new(), HashSet::new());
        let mut frontier = roots.clone();
        for _ in 0..depth {
            let mut next = Vec::new();
            for node in std::mem::take(&mut frontier) {
                let related = match mode {
                    Mode::Ancestors => above.get(node).copied().flatten().into_iter().collect(),
                    _ => below.get(node).cloned().unwrap_or_default(),
                };
                for other in related {
                    if !above.contains_key(other) {
                        continue;
                    }
                    if !nodes.contains(other) && nodes.len() >= limit {
                        truncated = true;
                        break;
                    }
                    let edge = if mode == Mode::Ancestors { (other, node) } else { (node, other) };
                    if known.insert(edge) {
                        edges.push(edge);
                    }
                    if nodes.insert(other) {
                        next.push(other);
                    }
                }
                if truncated {
                    break;
                }
            }
            if truncated || next.is_empty() {
                break;
            }
            frontier = next;
        }
        Hierarchy { roots, nodes, edges, truncated }
    }

    fn shown(&self, nodes: Vec<J>, asked: &Asked) -> J {
        let edges = self.edges.iter().map(|(above, below)| J::obj([("parent", J::str(*above)), ("child", J::str(*below))]));
        J::obj([
            ("mode", J::str(asked.hierarchy_mode.name())),
            ("roots", J::Arr(self.roots.iter().map(|key| J::str(*key)).collect())),
            ("nodes", J::Arr(nodes)),
            ("edges", J::Arr(edges.collect())),
            ("max_depth", J::Int(asked.hierarchy_depth as i64)),
            ("max_nodes", J::Int(asked.hierarchy_limit as i64)),
            ("truncated", J::Bool(self.truncated)),
        ])
    }
}

/// `query_compat.DEFAULT_DATE_COLUMN`.
const DATE: &str = "date";

/// Each text that a value of the field shows for a link.
fn link_texts<'a>(value: &'a J, spec: &Spec, texts: &mut BTreeSet<&'a str>) {
    match value {
        J::Str(text) if spec.kind == Kind::Link => {
            texts.insert(text.trim_matches(crate::fold::is_space));
        }
        J::Arr(items) => {
            if let Some(spec) = &spec.items {
                items.iter().for_each(|item| link_texts(item, spec, texts));
            }
        }
        J::Obj(entries) => {
            for (name, value) in entries {
                if let Some(spec) = spec.properties.as_ref().and_then(|members| members.get(name)) {
                    link_texts(value, spec, texts);
                }
            }
        }
        _ => {}
    }
}

/// What the reply rests on, each unit once.
#[derive(Default)]
struct Records {
    named: HashSet<(String, String)>,
    listed: Vec<Record>,
}

impl Records {
    fn add(&mut self, path: &str, unit: &str, revision: i64) {
        if self.named.insert((path.to_owned(), unit.to_owned())) {
            let (path, unit) = (path.to_owned(), unit.to_owned());
            self.listed.push(Record { path, unit, revision, fragment: String::new(), whole: false });
        }
    }
}

/// The query that a saved view of the plan stores, and the view as the reply names it
/// (`structured_collections.resolve_saved_view`).
fn viewed(query: &Query, collection: &Collection, name: &str, limit: i64) -> Result<(Shape, J), Reason> {
    let (manifest, schema): (String, String) = query
        .conn
        .query_row(
            "SELECT m.manifest_text,m.schema_json FROM collections c JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version WHERE c.collection_id=?",
            [&collection.id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .map_err(|error| query.failed(error))?;
    let views =
        header_value(&manifest, "views", query.control).ok_or_else(|| query.control.refusal(Reason::CollectionShape))?;
    let read = || {
        // Another view may be outside the port.
        let one = Y::Map(vec![(name.to_owned(), views?.get(name)?.clone())]);
        let (_, once) = saved::all(&one, &schema)?.pop()?;
        let definition = saved::normal(&once, &serde_json::from_str::<Schema>(&schema).ok()?)?;
        let stored = definition.get("query")?;
        // An aggregate answers by a part of the frame that only a call with one carries.
        if stored.get("aggregate").is_some() {
            return None;
        }
        let text = |name| if let Some(J::Str(text)) = stored.get(name) { Some(text.clone()) } else { None };
        let columns = match stored.get("columns") {
            Some(J::Arr(names)) => {
                Some(names.iter().filter_map(|name| if let J::Str(name) = name { Some(name.clone()) } else { None }).collect())
            }
            _ => None,
        };
        let shape = Shape {
            filters: if let Some(J::Arr(filters)) = stored.get("filters") { filters.clone() } else { Vec::new() },
            columns,
            sort_by: text("sort_by"),
            descending: stored.get("descending") == Some(&J::Bool(true)),
            date_from: text("date_from"),
            date_to: text("date_to"),
            date_column: text("date_column"),
            aggregate: None,
            limit: if let Some(J::Int(limit)) = stored.get("limit") { *limit } else { limit },
        };
        let bound = J::obj([
            (COLLECTION_ID, J::str(collection.id.as_str())),
            ("manifest_path", J::str(collection.path.as_str())),
            ("manifest_hash", J::str(collection.manifest_hash.as_str())),
            ("name", J::str(name)),
            ("definition", definition.clone()),
        ]);
        let identity = J::Str(sha256::hex_digest(bound.canonical().as_bytes()));
        Some((shape, J::obj([("name", J::str(name)), ("definition", definition), ("identity", identity)])))
    };
    read().ok_or(Reason::ArgsUnported)
}

/// The token of a page's rest (`record_formats._encode_continuation`), which repeats the query. None for one that Python
/// refuses to write, since it is too long.
fn token(collection: &Collection, query: J, offset: usize) -> Option<String> {
    /// `record_formats._MAX_TOKEN_PAYLOAD_BYTES`.
    const MOST_BYTES: usize = 4 * 1024;
    let payload = J::obj([
        (COLLECTION_ID, J::str(collection.id.as_str())),
        ("snapshot", J::str(collection.snapshot.as_str())),
        ("query", query),
        ("offset", J::Int(offset as i64)),
    ])
    .canonical();
    if payload.len() > MOST_BYTES {
        return None;
    }
    let encoded = page::base64(payload.as_bytes());
    let chunks: Vec<&str> = encoded
        .as_bytes()
        .chunks(TOKEN_CHUNK)
        .map(|chunk| std::str::from_utf8(chunk).expect("base64 is ASCII"))
        .collect();
    let signed = [b"exomem.record-continuation.v1\0", payload.as_bytes()].concat();
    Some(format!("v1.{}.{}", chunks.join("~"), sha256::hex_digest(&signed)))
}

/// The offset of a token, or none for one that this query on this snapshot did not mint: Python says what is wrong.
fn offset(sent: &str, collection: &Collection, query: J) -> Option<usize> {
    let encoded = sent.strip_prefix("v1.")?.split('.').next()?;
    let (mut payload, mut bits, mut held) = (Vec::new(), 0u32, 0);
    for byte in encoded.bytes().filter(|byte| *byte != b'~') {
        bits = bits << 6 | BASE64.iter().position(|known| *known == byte)? as u32;
        held += 6;
        if held >= 8 {
            held -= 8;
            payload.push((bits >> held) as u8);
            bits &= (1 << held) - 1;
        }
    }
    let J::Int(offset) = *J::from_canonical(std::str::from_utf8(&payload).ok()?)?.get("offset")? else { return None };
    let offset = usize::try_from(offset).ok()?;
    (token(collection, query, offset)? == sent).then_some(offset)
}

/// `str(value)`.
fn python_str(value: &J) -> Result<String, Reason> {
    fn repr(value: &J) -> Result<String, Reason> {
        match value {
            J::Str(text) => note::links::repr(text).map_err(|_| Reason::ArgsUnported),
            J::Arr(_) | J::Obj(_) => python_str(value),
            value => filters::python_str(value).map_err(|_| Reason::ArgsUnported),
        }
    }
    Ok(match value {
        J::Arr(items) => format!("[{}]", items.iter().map(repr).collect::<Result<Vec<_>, _>>()?.join(", ")),
        J::Obj(entries) => {
            let entries = entries.iter().map(|(name, value)| Ok(format!("{}: {}", repr(&J::str(name.as_str()))?, repr(value)?)));
            format!("{{{}}}", entries.collect::<Result<Vec<_>, Reason>>()?.join(", "))
        }
        value => filters::python_str(value).map_err(|_| Reason::ArgsUnported)?,
    })
}

/// `json.dumps(value, ensure_ascii=False)`.
fn dumps(value: &J) -> String {
    match value {
        J::Arr(items) => format!("[{}]", items.iter().map(dumps).collect::<Vec<_>>().join(", ")),
        J::Obj(entries) => {
            let entries = entries.iter().map(|(name, value)| format!("{}: {}", J::str(name.as_str()).canonical(), dumps(value)));
            format!("{{{}}}", entries.collect::<Vec<_>>().join(", "))
        }
        value => value.canonical(),
    }
}

fn compact(value: &J) -> String {
    let mut text = String::new();
    value.write_compact(&mut text, false);
    text
}

/// The page as text (`record_formats._render_query`).
struct Rendering<'a> {
    collection: &'a Collection,
    generated_at: &'a str,
    /// The query as the text repeats it.
    query: J,
    sources: &'a [(String, String)],
    /// The columns of the table, which only a table needs.
    columns: &'a [String],
    rows: &'a [J],
    aggregate: &'a J,
}

impl Rendering<'_> {
    fn text(&self, format: Format) -> Result<String, Reason> {
        let hashes = |sources: &mut dyn Iterator<Item = &(String, String)>| {
            J::Obj(sources.map(|(path, hash)| (path.clone(), J::str(hash.as_str()))).collect())
        };
        let Rendering { collection, generated_at, query, .. } = self;
        if format == Format::Json {
            return Ok(compact(&J::obj([
                (COLLECTION_ID, J::str(collection.id.as_str())),
                ("query", query.clone()),
                ("snapshot", J::str(collection.snapshot.as_str())),
                ("source_hashes", hashes(&mut self.sources.iter())),
                ("generated_at", J::str(*generated_at)),
                ("derived", J::Bool(true)),
                ("rows", J::Arr(self.rows.to_vec())),
                ("aggregate", self.aggregate.clone()),
            ])));
        }
        let sorted: BTreeMap<&str, &(String, String)> =
            self.sources.iter().map(|source| (source.0.as_str(), source)).collect();
        let mut lines = vec![
            "---".to_owned(),
            format!("collection_id: {}", collection.id),
            format!("snapshot: {}", collection.snapshot),
            format!("source_hashes: {}", dumps(&hashes(&mut sorted.into_values()))),
            format!("query: {}", query.canonical()),
            format!("generated_at: {generated_at}"),
            "derived: true".to_owned(),
            "---".to_owned(),
            String::new(),
        ];
        let line = |cells: Vec<String>| format!("| {} |", cells.join(" | "));
        if !self.columns.is_empty() {
            lines.push(line(self.columns.to_vec()));
            lines.push(line(vec!["---".to_owned(); self.columns.len()]));
        }
        for row in self.rows {
            let cells = self.columns.iter().map(|name| row.get(name).map_or(Ok(String::new()), python_str));
            lines.push(line(cells.collect::<Result<_, _>>()?));
        }
        if *self.aggregate != J::Null {
            let block = ["", "## Aggregate", "", "```json", &dumps(self.aggregate), "```"];
            lines.extend(block.map(str::to_owned));
        }
        Ok(lines.join("\n") + "\n")
    }
}

/// Whether the reply is well within what Python can send (`planning._valid_query_payload`), so that no detail of how it
/// counts decides.
fn fits(reply: &J, limits: &Limits) -> bool {
    const ROOM: usize = 512;
    fn walk(value: &J, depth: usize, most: usize, nodes: &mut usize) -> bool {
        *nodes += 1;
        depth <= 8
            && match value {
                J::Str(text) => text.len() <= most,
                J::Arr(items) => items.iter().all(|item| walk(item, depth + 1, most, nodes)),
                J::Obj(entries) => entries.iter().all(|(name, value)| name.len() <= 512 && walk(value, depth + 1, most, nodes)),
                _ => true,
            }
    }
    let mut nodes = 0;
    walk(reply, 0, limits.string_bytes - ROOM, &mut nodes)
        && nodes + ROOM / 8 <= limits.nodes
        && compact(reply).len() + ROOM <= limits.reply_bytes
}

/// `record_governance` accepts no other path as a source (`planning._safe_path`).
fn is_safe(path: &str) -> bool {
    path.len() <= 2_048 && !path.contains(['\\', '\0']) && path.split('/').all(|part| !matches!(part, "" | "." | ".."))
}

pub(super) fn serve(state: &State, today: Day, admitted: &Admitted, window: &mut Window) -> Result<(J, Vec<Record>), Reason> {
    let reply = match &admitted.work {
        Work::List => list::serve(state, PLANNING, admitted.plans.first.as_deref(), window)?,
        Work::Query(asked) => query(state, today, &admitted.plans, asked, window)?,
    };
    // A policy that came while the store was read decides what this reply may hold.
    read::governance_inert(&admitted.read.vault)?;
    Ok(reply)
}

fn query(
    state: &State, today: Day, plans: &Plans, asked: &Asked, window: &mut Window,
) -> Result<(J, Vec<Record>), Reason> {
    let control = window.control();
    let query = Query {
        conn: window.read(Path::new(STORE_FILE))?,
        control: &control,
        memo: Memo::default(),
        links: Links::default(),
        state,
        today,
        type_name: PLANNING,
    };
    answer(plans, asked, &query)
}

/// `planning.query`.
fn answer(plans: &Plans, asked: &Asked, query: &Query) -> Result<(J, Vec<Record>), Reason> {
    let collection = query.collection(&asked.collection)?;
    if !query.released_whole(&collection)? {
        return Err(Reason::Governance);
    }
    // A field of such a name would take the place of what every row holds.
    if collection.field(&plans.key).is_some() || collection.field("body").is_some() {
        return Err(Reason::CollectionShape);
    }
    let reading = Reading { plans, asked, query, collection: &collection };
    let viewed = asked.view.as_deref().map(|name| viewed(query, &collection, name, plans.defaults.limit)).transpose()?;
    let shape = viewed.as_ref().map_or(&asked.shape, |(shape, _)| shape);
    let view = viewed.as_ref().map_or(J::Null, |(_, view)| view.clone());
    let columns = shape.columns.as_deref().filter(|columns| !columns.is_empty());
    let known = |name: &String| collection.field(name).is_some() || reading.system().contains(&name.as_str());
    let selects = |name: &Option<String>| name.as_deref().is_none_or(|name| reading.selects(name));
    if !columns.is_none_or(|columns| columns.len() <= collection.fields.len() + 5 && columns.iter().all(known))
        || !selects(&shape.sort_by)
        || !selects(&shape.date_column)
    {
        return Err(Reason::ArgsUnported);
    }
    let (filters_shown, filters) = reading.filters(shape)?;
    let named = |names: &[String]| J::Arr(names.iter().map(|name| J::str(name.as_str())).collect());
    let given = |text: &Option<String>| text.as_deref().map_or(J::Null, J::str);
    let repeated = vec![
        ("filters", J::Arr(filters_shown)),
        ("columns", shape.columns.as_deref().map_or(J::Null, named)),
        ("sort_by", given(&shape.sort_by)),
        ("descending", J::Bool(shape.descending)),
        ("aggregate", given(&shape.aggregate)),
        ("date_from", given(&shape.date_from)),
        ("date_to", given(&shape.date_to)),
        ("date_column", given(&shape.date_column)),
        ("expand_children", J::Bool(false)),
    ];
    // `query_data._bounded_limit`.
    let limit = match shape.limit {
        limit if limit > 0 => usize::try_from(limit).unwrap_or(usize::MAX).min(query.state.limits.max_rows),
        _ => query.state.limits.default_rows,
    };
    let cursor = || {
        let mut query = repeated.clone();
        if view != J::Null {
            query.extend([("limit", J::Int(limit as i64)), ("view", view.clone())]);
        }
        J::obj(query)
    };
    let from = match &asked.continuation {
        Some(sent) => offset(sent, &collection, cursor()).ok_or(Reason::ArgsUnported)?,
        None => 0,
    };
    // A row that the call gives columns shows the names of its own beside them. An aggregate has the names that the
    // first rows show, whatever columns the call gives.
    let columns = columns.filter(|_| shape.aggregate.is_none());
    let columns: Option<Vec<String>> = columns.map(|columns| {
        let mut all: Vec<String> = Vec::new();
        for name in columns.iter().map(String::as_str).chain(reading.system()) {
            if all.iter().all(|known| known != name) {
                all.push(name.to_owned());
            }
        }
        all
    });
    let infers = asked.format == Format::Markdown && columns.is_none();
    let lead = if infers { query.state.limits.inference_rows } else { 0 };
    let until = from.checked_add(limit).ok_or(Reason::ArgsUnported)?;
    let mut found = reading.scan(&filters, shape.sort_by.as_deref(), shape.descending, from..until, lead)?;

    let aggregate = match shape.aggregate.as_deref() {
        None => J::Null,
        Some(aggregate) => {
            found.page.clear();
            reading.reduced(aggregate, &filters, found.matched)?
        }
    };

    let parts = reading.rows(columns.as_deref(), &found.page)?;
    query.proved(&parts)?;
    let mut rows: Vec<Vec<(String, J)>> = parts.iter().map(|part| reading.members(part, columns.as_deref())).collect();
    let mut sources = vec![(collection.path.clone(), collection.manifest_hash.clone())];
    if collection.kept == Kept::Files {
        // Python lists the sources in the order that the plan keeps its rows in, however the query sorts them.
        let files: BTreeMap<&str, &str> = parts.iter().map(|part| (part.source.0.as_str(), part.source.1.as_str())).collect();
        sources.extend(files.into_iter().map(|(path, version)| (path.to_owned(), version.to_owned())));
    }
    // The text of the page names the sources of its rows alone.
    let of_rows = sources.len();
    let mut shown_nodes = Vec::new();
    let hierarchy = match asked.hierarchy_mode {
        Mode::None => J::Null,
        mode => {
            let mut roots: Vec<&str> = Vec::with_capacity(rows.len());
            for row in &rows {
                match row.iter().find(|(name, _)| name == RECORD_ID) {
                    Some((_, J::Str(key))) => roots.push(key),
                    _ => return Err(Reason::PageUnported),
                }
            }
            let hierarchy = Hierarchy::around(roots, &found.items, mode, asked.hierarchy_depth, asked.hierarchy_limit);
            if hierarchy.edges.len() > MOST_NODES {
                return Err(Reason::PageUnported);
            }
            let mut held: Vec<&Item> =
                found.items.iter().filter(|item| hierarchy.nodes.contains(item.place.1.as_str())).collect();
            held.sort_unstable_by_key(|item| item.place.1.as_str());
            let row_ids: Vec<i64> = held.iter().map(|item| item.row_id).collect();
            shown_nodes = reading.rows(None, &row_ids)?;
            query.proved(&shown_nodes)?;
            if collection.kept == Kept::Files {
                let known: HashSet<String> = sources.iter().map(|(path, _)| path.clone()).collect();
                let more: BTreeMap<&str, &str> = shown_nodes
                    .iter()
                    .map(|node| (node.source.0.as_str(), node.source.1.as_str()))
                    .filter(|(path, _)| !known.contains(*path))
                    .collect();
                sources.extend(more.into_iter().map(|(path, version)| (path.to_owned(), version.to_owned())));
            }
            let nodes = shown_nodes.iter().map(|node| {
                // A node has its fields and its key alone.
                let is_shown = |(name, _): &&(String, J)| name == RECORD_ID || collection.field(name).is_some();
                reading.named(node.row.iter().filter(is_shown).cloned().collect())
            });
            hierarchy.shown(nodes.collect(), asked)
        }
    };
    if !sources.iter().all(|(path, _)| is_safe(path)) {
        return Err(Reason::PageUnported);
    }
    let next = from + rows.len();
    let continuation = match next < found.matched && aggregate == J::Null {
        true => J::Str(token(&collection, cursor(), next).ok_or(Reason::ArgsUnported)?),
        false => J::Null,
    };
    let shown_columns = match columns {
        Some(columns) => columns,
        None if infers => reading.inferred(&found.leading)?,
        None => Vec::new(),
    };
    let plain: Vec<J> = rows.iter().map(|row| reading.named(row.clone())).collect();
    let mut rendered_query = repeated.clone();
    if view != J::Null {
        rendered_query.push(("view", view.clone()));
    }
    let rendered_query = J::obj(rendered_query);
    let rendered = Rendering {
        collection: &collection,
        generated_at: &plans.generated_at,
        query: rendered_query,
        sources: &sources[..of_rows],
        columns: &shown_columns,
        rows: &plain,
        aggregate: &aggregate,
    }
    .text(asked.format)?;
    let mut query_shown = repeated;
    query_shown.extend([
        ("lifecycle", J::str(asked.lifecycle.as_str())),
        ("hierarchy_mode", J::str(asked.hierarchy_mode.name())),
        ("hierarchy_depth", J::Int(asked.hierarchy_depth as i64)),
        ("hierarchy_limit", J::Int(asked.hierarchy_limit as i64)),
    ]);
    let reply = |rows: Vec<J>| {
        J::obj([
            (COLLECTION_ID, J::str(collection.id.as_str())),
            ("snapshot", J::str(collection.snapshot.as_str())),
            ("rows", J::Arr(rows)),
            ("returned", J::Int(parts.len() as i64)),
            ("total_matched", J::Int(found.matched as i64)),
            ("truncated", J::Bool(continuation != J::Null)),
            ("continuation", continuation.clone()),
            ("derived", J::Bool(true)),
            ("generated_at", J::str(plans.generated_at.as_str())),
            ("rendered", J::str(rendered.as_str())),
            ("output_format", J::str(asked.format.name())),
            ("aggregate", aggregate.clone()),
            ("query", J::obj(query_shown.clone())),
            ("source_versions", J::Arr(sources.iter().map(|(path, hash)| source(path, hash)).collect())),
            ("view", view.clone()),
            // Each link of the reply is proved to name something.
            ("unresolved_links", J::Null),
            ("links_without_page", J::Null),
            ("hierarchy", hierarchy.clone()),
            ("agent_history", J::Null),
        ])
    };
    // Python counts the reply before the rows get their ids.
    if !fits(&reply(plain), &plans.limits) {
        return Err(Reason::PageUnported);
    }
    rows.iter_mut().for_each(identify);
    let mut reply = reply(rows.into_iter().map(|row| reading.named(row)).collect());
    let mut records = Records::default();
    records.add(&collection.path, &collection.id, collection.revision);
    reading.rests_on(&parts, &mut records)?;
    reading.rests_on(&shown_nodes, &mut records)?;
    if let (Some(row_id), true, J::Obj(members)) = (found.page.first(), asked.plan_id.is_some(), &mut reply) {
        // `writer.row_body`, for a caller who reads every field.
        let body: Option<String> = query
            .conn
            .query_row("SELECT body FROM items WHERE row_id=?", [row_id], |row| row.get(0))
            .map_err(|error| query.failed(error))?;
        members.push(("body".to_owned(), body.map_or(J::Null, J::Str)));
    }
    Ok((reply, records.listed))
}
