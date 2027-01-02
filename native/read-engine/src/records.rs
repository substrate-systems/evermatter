//! `query_records` on the store: a flat query over one collection, for the vault owner. Python's path is
//! `collection_store.preview.dispatch` -> `record_governance.query_collection` ->
//! `record_formats._selected_query` -> `project_query_result` -> `row_ages.mark_reply`; each part here names
//! what it ports. A collection, an argument or a value outside the port is refused, and Python serves it.

use std::collections::BTreeMap;
use std::path::Path;

use rusqlite::{Connection, OptionalExtension, Row, Statement};
use serde::de::IgnoredAny;
use serde::Deserialize;
use serde_json::{json, Map, Value};

use crate::calendar::{self, Day};
use crate::cells::{Fault, Memo};
use crate::filters::{self, Filter, Op, Reading, SortKey};
use crate::fold;
use crate::json::J;
use crate::links::{self, Links, Targets};
use crate::list;
use crate::page::{self, Fill};
use crate::protocol::{unported, Digests, Reason, Record, Reply, Request, Status};
use crate::read;
use crate::rows::Stored;
use crate::sha256;
use crate::store::{Control, Window, STORE_FILE};
use crate::yaml::{self, Mode, Y};

mod aggregates;
mod notes;
mod selection;
mod titles;
mod whole;

/// `state.records` of the frame (`read_engine_client.records_frame_state`): what the reply depends on beside
/// the store, each value from the function or constant that Python's own query reads.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct State {
    /// `command_surface.serves_no_rendered()`: the caller is the MCP `query_records` tool. Any other gets the rows once more
    /// as a text (`whole`).
    flat: bool,
    /// The vault reads its collections from the store.
    store_mode: bool,
    /// The collections that the store owns, by id (`ownership.current`).
    pub(crate) admitted: Vec<String>,
    /// Governance releases every row of every collection to this caller, but for `tombstones`.
    released: bool,
    /// `not egress.caller_restricted`: a row shows a link that names no page as its saved text, and nothing for
    /// any other caller (`record_governance.LinkText`).
    #[serde(default)]
    link_text: bool,
    /// The tombstoned identities, case-folded. Null when Python cannot read them.
    pub(crate) tombstones: Option<Vec<String>>,
    /// The keys (`vault.title_key`) of the records collections that are files, which the store does not list. Null where
    /// nobody looked for them, as for a save that names its collection by its path.
    pub(crate) file_titles: Option<Vec<String>>,
    /// `memory_refs.REF_PREFIX`.
    pub(crate) ref_prefix: String,
    /// `kbdir.managed_join("")`.
    managed_prefix: String,
    /// `measurement_units.symbols`: the symbol of each unit that a stored row may be in, by key.
    units: BTreeMap<String, String>,
    limits: Limits,
    day: OwnerDay,
    /// `record_governance._BROWSE_HINT`.
    browse_hint: String,
    refusals: Refusals,
    /// Saves of the caller's own login that were still queued when the door stopped waiting for them.
    pending_saves: usize,
    /// For a list of the collections, what it takes from files. None when a collection itself is kept in files.
    pub(crate) list: Option<list::Files>,
    /// For a lookup of a title, what it reads by.
    titles: Option<titles::Lookup>,
    /// For a query with an aggregate, what its reply depends on.
    aggregate: Option<aggregates::Reduction>,
    /// The filters as JSON text, for a reply that repeats the whole query: the frame's `args` lose the order of their keys.
    filters: Option<String>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    /// `query_data.DEFAULT_LIMIT` and `HARD_ROW_CAP`.
    default_rows: usize,
    max_rows: usize,
    /// `query_data.INFERENCE_ROWS`: the leading rows whose links Python projects to infer the columns.
    inference_rows: usize,
    /// `record_page.BUDGET_BYTES` and `ROW_OVERHEAD_BYTES`.
    page_bytes: usize,
    row_overhead: usize,
    /// `record_page.max_row_bytes()`.
    max_row_bytes: usize,
    /// `query_data.MAX_RESPONSE_BYTES`.
    response_bytes: usize,
    /// `record_page.wrapper_reserve()`, and the room that a reply with links keeps for their notes.
    reserve: usize,
    links_reserve: usize,
}

/// `record_currency.owner_day`: today in the owner's zone, and that zone's offsets.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct OwnerDay {
    today: String,
    /// `[from, offset]` in seconds, by the Unix time that each offset starts to hold from.
    offsets: Vec<(i64, i64)>,
}

/// The arguments of the leaf action (`record_memory`), as the door passes them. Another argument that holds a
/// value is a query that the port does not serve.
#[derive(Debug, Default, PartialEq, Deserialize)]
struct Args {
    action: String,
    collection: Option<String>,
    filters: Option<Vec<Value>>,
    columns: Option<Vec<String>>,
    sort_by: Option<String>,
    descending: Option<bool>,
    date_from: Option<String>,
    date_to: Option<String>,
    date_column: Option<String>,
    limit: Option<i64>,
    continuation: Option<String>,
    detail: Option<String>,
    title: Option<String>,
    aggregate: Option<String>,
    #[serde(flatten)]
    other: BTreeMap<String, Value>,
}

impl Args {
    /// Whether the caller names an output format, which keeps `rendered` on every surface.
    fn exported(&self) -> bool {
        self.other.get("output_format").is_some_and(Value::is_string)
    }
}

/// Whether `capabilities.project_call_routes` could respell a part of the reply: it takes an object with a text
/// `tool` for a route, also where a row or a filter holds it.
fn holds_route(value: &J) -> bool {
    match value {
        J::Obj(members) => {
            members.iter().any(|(name, held)| (name == "tool" && matches!(held, J::Str(_))) || holds_route(held))
        }
        J::Arr(items) => items.iter().any(holds_route),
        _ => false,
    }
}

/// A refusal as the surface that asked shows it, worded by Python.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Refused {
    code: String,
    message: String,
}

impl Refused {
    pub(crate) fn reply(&self) -> J {
        self.saying(self.message.as_str())
    }

    fn saying(&self, message: &str) -> J {
        J::obj([("error", J::obj([("code", J::str(self.code.as_str())), ("message", J::str(message))]))])
    }
}

/// The refusals that this call can earn (`read_engine_refusals.records_refusals`), each None where Python has more to
/// judge than the engine knows. The engine says which one is due.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Refusals {
    /// The collection is named by a title that none carries.
    collection: Option<Refused>,
    /// A column that the collection does not declare, with `FIELD_MARK` for its name and `FIELDS_MARK` for the list of
    /// those it does.
    field: Option<Refused>,
    /// The aggregate is none that Python computes.
    aggregate: Option<Refused>,
    /// The continuation is none that Python minted.
    continuation: Option<Refused>,
}

/// `read_engine_refusals.FIELD_MARK`.
const FIELD_MARK: &str = "<field>";
/// `read_engine_refusals.FIELDS_MARK`.
const FIELDS_MARK: &str = "<fields>";
/// `structured_collections.LISTED_BUDGET`.
const LISTED_BUDGET: usize = 300;
/// The characters of an unknown column's name that a refusal repeats (`record_formats.undeclared_field`).
const FIELD_SHOWN: usize = 64;

/// How the caller names the collection (`collection_refs.names_a_manifest`).
#[derive(Debug)]
enum Name {
    Id(String),
    Path(String),
    /// A title, by its key.
    Title(String),
}

fn name(raw: &str, ref_prefix: &str) -> Result<Name, Reason> {
    let raw = raw.trim_matches(fold::is_space);
    let id = raw.strip_prefix(ref_prefix).unwrap_or(raw);
    if read::canonical_uuid(id) {
        return Ok(Name::Id(id.to_owned()));
    }
    if raw.ends_with(".md") || raw.contains('/') {
        return Ok(Name::Path(raw.to_owned()));
    }
    // Python reads other spellings of an id too.
    if raw.is_empty() || raw.chars().filter(char::is_ascii_hexdigit).count() == 32 {
        return Err(Reason::NameUnresolved);
    }
    fold::title_key(raw).map(Name::Title).ok_or(Reason::NameUnresolved)
}

pub struct Admitted {
    pub(crate) state: State,
    today: Day,
    work: Work,
}

enum Work {
    Query { args: Box<Args>, collection: Name },
    Title(titles::Wanted),
    List,
}

impl State {
    /// What a title is compared with. A file can have the same one, so none is resolved where nobody looked for the files.
    pub(crate) fn file_titles(&self) -> Result<&[String], Reason> {
        self.file_titles.as_deref().ok_or(Reason::NameUnresolved)
    }

    /// The frame's state, for a caller to whom every row of every collection is released.
    pub(crate) fn released(state: &Map<String, Value>, digests: &Digests) -> Result<State, Reason> {
        let state: State = state
            .get("records")
            .cloned()
            .and_then(|value| serde_json::from_value(value).ok())
            .ok_or(Reason::BadFrame)?;
        if state.pending_saves > 0 {
            return Err(Reason::SavesPending);
        }
        if !state.store_mode {
            return Err(Reason::FileMode);
        }
        if !state.released || digests.governance.is_none() {
            return Err(Reason::Governance);
        }
        Ok(state)
    }

    /// The collection that `raw` names, for a save into it, and how the writer hears it named: a title has become the
    /// path by then (`collection_refs.resolve_collection`).
    pub(crate) fn named(
        &self, conn: &Connection, control: &Control, raw: &str, type_name: &'static str,
    ) -> Result<(Collection, String), Reason> {
        let today = calendar::iso_date(&self.day.today).ok_or(Reason::BadFrame)?;
        let query = Query { conn, control, memo: Memo::default(), links: Links::default(), state: self, today, type_name };
        let name = name(raw, &self.ref_prefix)?;
        let (found, _) = query.stored(&name)?;
        let selector = if matches!(name, Name::Title(_)) { found.path.clone() } else { raw.to_owned() };
        Ok((found, selector))
    }
}

impl Work {
    /// The title that names the collection, of a call that is right in everything else: Python finds what is wrong with
    /// another argument first.
    fn title(&self) -> Option<&str> {
        match self {
            Work::Query { args, collection: Name::Title(key) } => {
                let bare = Args { action: "query".into(), collection: args.collection.clone(), ..Args::default() };
                (**args == bare).then_some(key)
            }
            Work::Title(titles::Wanted { collection: Some(Name::Title(key)), .. }) => Some(key),
            _ => None,
        }
    }
}

/// The decisions that read no store.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    read::owner(request)?;
    let state = State::released(&request.state, &request.digests)?;
    let mut args: Args = serde_json::from_value(request.args.clone()).map_err(|_| Reason::ArgsUnported)?;
    let today = calendar::iso_date(&state.day.today).ok_or(Reason::BadFrame)?;
    // Python refuses an argument that no query has, whatever it holds.
    let absent = |(name, value): (&String, &Value)| match name.as_str() {
        "expand_children" | "include_agent_history" => value.is_null() || *value == Value::Bool(false),
        "view" | "expand_child" | "query" | "item_key" | "timeline" => value.is_null(),
        // The text of the rows that a reply holds anyway. The other two print each value as Python does.
        "output_format" => value.is_null() || value.as_str() == Some("json"),
        _ => false,
    };
    if args == (Args { action: "inspect".into(), ..Args::default() }) {
        return Ok(Admitted { state, today, work: Work::List });
    }
    if args.action == "find_title" {
        // A token that goes on with a page is Python's own, and so is the next one.
        if args.continuation.is_some() {
            return Err(Reason::TitleNames);
        }
        let title = args.title.take().ok_or(Reason::ArgsUnported)?;
        let collection = args.collection.take().map(|named| name(&named, &state.ref_prefix)).transpose()?;
        let wanted = titles::Wanted { title, collection, limit: args.limit.take() };
        if args != (Args { action: "find_title".into(), ..Args::default() }) {
            return Err(Reason::ArgsUnported);
        }
        return Ok(Admitted { state, today, work: Work::Title(wanted) });
    }
    if let Some((name, _)) = args.other.iter().find(|given| !absent(*given)) {
        return Err(unported(name));
    }
    if !matches!(args.detail.as_deref(), None | Some("full")) {
        return Err(unported("detail"));
    }
    // Python refuses a detail beside an export.
    if args.detail.is_some() && args.exported() {
        return Err(Reason::ArgsUnported);
    }
    if args.action != "query"
        || args.title.is_some()
        // Python reads an empty text as one that was not given, but not everywhere.
        || [&args.sort_by, &args.date_column, &args.aggregate]
            .into_iter()
            .flatten()
            .any(String::is_empty)
    {
        return Err(Reason::ArgsUnported);
    }
    let named = args.collection.as_deref().ok_or(Reason::ArgsUnported)?;
    let collection = name(named, &state.ref_prefix)?;
    Ok(Admitted { state, today, work: Work::Query { args: Box::new(args), collection } })
}

/// A field's declared type (`structured_collections._SUPPORTED_FIELD_TYPES`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Kind {
    String,
    Integer,
    Number,
    Boolean,
    Date,
    Datetime,
    Enum,
    Link,
    Array,
    Object,
}

/// A declared field (`structured_collections.FieldSpec`). A key that this build does not know refuses the
/// collection; one that no owner's reply reads is ignored.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Spec {
    #[serde(rename = "type")]
    pub(crate) kind: Kind,
    #[serde(default)]
    pub(crate) required: bool,
    #[serde(rename = "enum")]
    choices: Option<Vec<Value>>,
    pub(crate) items: Option<Box<Spec>>,
    pub(crate) properties: Option<BTreeMap<String, Spec>>,
    pub(crate) references: Option<Reference>,
    /// The key of its unit in the measurement-units registry. Only a number at the top of a row has one.
    pub(crate) unit: Option<String>,
    #[serde(rename = "units")]
    _units: Option<IgnoredAny>,
    #[serde(rename = "link_kind")]
    _link_kind: Option<IgnoredAny>,
    #[serde(rename = "relation")]
    _relation: Option<IgnoredAny>,
    #[serde(rename = "offset")]
    _offset: Option<IgnoredAny>,
    #[serde(rename = "classification")]
    _classification: Option<IgnoredAny>,
    #[serde(rename = "depends_on")]
    _depends_on: Option<IgnoredAny>,
    #[serde(rename = "description")]
    _description: Option<IgnoredAny>,
    /// Both ask the store for an index, which the published projection names.
    filterable: Option<IgnoredAny>,
    sortable: Option<IgnoredAny>,
}

/// The rows that a field names (`structured_collections.FieldReference`). An option that this build does not know may
/// forbid a save that says nothing of the field, so it refuses the collection as an unknown key of the field does.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Reference {
    #[serde(rename = "collection")]
    _collection: IgnoredAny,
    #[serde(rename = "key")]
    _key: Option<IgnoredAny>,
}

impl Spec {
    /// Whether the field asks for an index of its own.
    pub(crate) fn is_indexed(&self) -> bool {
        self.filterable.is_some() || self.sortable.is_some()
    }

    /// Whether a value of the field, or one inside it, is a link that Python projects
    /// (`record_governance._LinkProjector.carries_links`).
    pub(crate) fn links(&self) -> bool {
        self.kind == Kind::Link
            || self.items.as_deref().is_some_and(Spec::links)
            || self.properties.iter().flatten().any(|(_, spec)| spec.links())
    }

    /// Whether the field is a link or a list of them (`structured_collections._link_spec`).
    fn is_link(&self) -> bool {
        self.kind == Kind::Link
            || (self.kind == Kind::Array && self.items.as_deref().is_some_and(Spec::is_link))
    }

    /// `record_governance._LinkProjector._project_value` for a caller that governance withholds nothing from.
    fn project(&self, value: J, links: &Links, in_object: bool) -> J {
        match value {
            value if !self.links() => value,
            J::Str(text) if self.kind == Kind::Link => J::Str(links.show(&text)),
            J::Arr(items) if self.kind == Kind::Array => {
                let element = self.items.as_deref().expect("an array that holds links declares its items");
                let mut inner = element;
                while let (Kind::Array, Some(items)) = (inner.kind, &inner.items) {
                    inner = items;
                }
                let keep_nulls = in_object || inner.kind == Kind::Object;
                let kept = items.into_iter().filter(|item| keep_nulls || *item != J::Null);
                J::Arr(kept.map(|item| element.project(item, links, in_object)).collect())
            }
            J::Obj(entries) if self.kind == Kind::Object => {
                let project = |(name, value): (String, J)| {
                    let value = match self.properties.as_ref().and_then(|members| members.get(&name)) {
                        Some(member) => member.project(value, links, true),
                        None => value,
                    };
                    (name, value)
                };
                J::Obj(entries.into_iter().map(project).collect())
            }
            value => value,
        }
    }

    /// Whether a filter or a sort reads the stored value as it is, so that the port can too.
    fn selects(&self) -> bool {
        !self.links() && !matches!(self.kind, Kind::Array | Kind::Object)
    }

    /// Whether the port can filter and sort by the field: by its stored value, or for a link by what a row shows.
    /// A list of links stays with Python, which compares it as it prints a list.
    fn orders(&self) -> bool {
        self.selects() || self.kind == Kind::Link
    }

    /// `structured_collections._validate_field_value`. A value that fails it withholds Python's whole reply.
    pub(crate) fn admits(&self, value: &J) -> bool {
        let typed = match (self.kind, value) {
            (_, J::Null) => return true,
            (Kind::String | Kind::Link, J::Str(_)) | (Kind::Integer, J::Int(_)) => true,
            (Kind::Number, J::Int(_)) => true,
            (Kind::Number, J::Float(value)) => value.is_finite(),
            (Kind::Boolean, J::Bool(_)) => true,
            (Kind::Date, J::Str(text)) => calendar::iso_date(text).is_some(),
            (Kind::Datetime, J::Str(text)) => {
                calendar::is_iso_datetime(&text.replace('Z', "+00:00")) == Some(true)
            }
            // A manifest gives such a field its choices, which are scalars.
            (Kind::Enum, _) => self.choices.is_some(),
            (Kind::Array, J::Arr(items)) => self
                .items
                .as_deref()
                .is_some_and(|spec| items.iter().all(|item| spec.admits(item))),
            (Kind::Object, J::Obj(_)) => self.properties.iter().flatten().all(|(name, spec)| {
                match value.get(name) {
                    Some(value) => spec.admits(value),
                    None => !spec.required,
                }
            }),
            _ => false,
        };
        let listed = |choices: &Vec<Value>| {
            choices.is_empty() || choices.iter().any(|choice| from_value(choice).as_ref() == Some(value))
        };
        typed && self.choices.as_ref().is_none_or(listed)
    }
}

/// A request value as Python holds it, or none for a number whose digits JSON parsing may have lost.
pub(crate) fn from_value(value: &Value) -> Option<J> {
    Some(match value {
        Value::Null => J::Null,
        Value::Bool(value) => J::Bool(*value),
        Value::Number(number) => match number.as_i64() {
            Some(whole) => J::Int(whole),
            None => J::Float(number.as_f64().filter(|value| value.abs() < 9_223_372_036_854_775_808.0)?),
        },
        Value::String(text) => J::str(text.as_str()),
        Value::Array(items) => J::Arr(items.iter().map(from_value).collect::<Option<_>>()?),
        Value::Object(entries) => J::Obj(
            entries
                .iter()
                .map(|(key, value)| Some((key.clone(), from_value(value)?)))
                .collect::<Option<_>>()?,
        ),
    })
}

// The names that a query puts beside the declared fields (`record_governance._SYSTEM_FIELDS`), in row order.
const COLLECTION_ID: &str = "collection_id";
const RECORD_ID: &str = "record_id";
const INFERRED: &str = "inferred";
const AMBIGUOUS: &str = "ambiguous";
const ITEM_VERSION: &str = "item_version";
const PARENT_RECORD_ID: &str = "parent_record_id";
pub(crate) const SYSTEM: [&str; 8] = [
    COLLECTION_ID, RECORD_ID, INFERRED, AMBIGUOUS, ITEM_VERSION, PARENT_RECORD_ID, "child_field", "child_index",
];
/// Those that every row holds, so a caller can name them among the columns. The others belong to the rows of a child
/// table, and Python shows no row that names one here.
const BESIDE: [&str; 5] = [COLLECTION_ID, RECORD_ID, INFERRED, AMBIGUOUS, ITEM_VERSION];

#[derive(Deserialize)]
struct Schema {
    fields: BTreeMap<String, Spec>,
    #[serde(default)]
    natural_key: Vec<String>,
}

/// Where the rows of a collection have their files, which decides their order and the source that each one names
/// (`governance.input_order`, `reader.row_source`).
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Kept {
    /// None has a file: the manifest is the source of all.
    Summary,
    /// Each row has its own file.
    Files,
    /// All are entries of one file.
    Log { newest_first: bool },
}

/// One collection as the reply needs it.
pub(crate) struct Collection {
    pub(crate) id: String,
    pub(crate) path: String,
    /// `storage.source`: the folder of the rows' files, or the file of a log.
    pub(crate) source: String,
    pub(crate) kept: Kept,
    pub(crate) manifest_hash: String,
    /// `tokens.container_hash`: the token that names this state of a collection. The owner, who sees each of its rows,
    /// gets it beside any policy, and a write compares it (`governance.visible_snapshot`).
    pub(crate) snapshot: String,
    pub(crate) revision: i64,
    pub(crate) natural_key: Vec<String>,
    /// The declared fields, in the manifest's order.
    pub(crate) fields: Vec<(String, Spec)>,
    /// The fields that a browse leaves out, in the manifest's order.
    long_text: Vec<String>,
    /// The child tables that a query shows. Empty in a collection that a save found (`State::named`).
    tables: Vec<Table>,
    pub(crate) stored: Stored,
}

impl Collection {
    fn field(&self, name: &str) -> Option<&Spec> {
        self.fields.iter().find(|(field, _)| field == name).map(|(_, spec)| spec)
    }

    /// The fields whose values the projection of links reads.
    fn linked(&self) -> impl Iterator<Item = &str> {
        self.fields.iter().filter(|(_, spec)| spec.links()).map(|(name, _)| name.as_str())
    }

    /// The fields that declare a unit.
    fn measured(&self) -> impl Iterator<Item = &str> {
        self.fields.iter().filter(|(_, spec)| spec.unit.is_some()).map(|(name, _)| name.as_str())
    }

    /// The declared `date` fields that hold a date of their own (`record_currency.date_fields`).
    fn dates(&self) -> impl Iterator<Item = &str> {
        self.fields
            .iter()
            .filter(|(_, spec)| spec.kind == Kind::Date && spec.references.is_none())
            .map(|(name, _)| name.as_str())
    }
}

/// A child table (`record_presentation.tables`): the rows inside a field, of which a reply shows the declared columns.
struct Table {
    field: String,
    /// The field needs a value, so Python refuses a row whose table is empty.
    required: bool,
    columns: Vec<(String, Spec)>,
}

impl Table {
    /// `record_formats._safe_presentation_values`: each row with the declared columns alone, in their order, and null
    /// for one that it lacks. None where Python shows no row of the collection.
    fn rows(&self, value: Option<J>, links: &Links) -> Option<J> {
        let rows = match value {
            None if !self.required => Vec::new(),
            Some(J::Arr(rows)) => rows,
            _ => return None,
        };
        let shown = |row: J| {
            let cell = |(name, spec): &(String, Spec)| {
                let value = row.get(name).cloned().unwrap_or(J::Null);
                spec.admits(&value).then(|| (name.clone(), spec.project(value, links, true)))
            };
            let cells = self.columns.iter().map(cell).collect::<Option<_>>();
            matches!(row, J::Obj(_)).then_some(J::Obj(cells?))
        };
        Some(J::Arr(rows.into_iter().map(shown).collect::<Option<_>>()?))
    }
}

/// A creation that has not finished can hold back the collections it touches (`ownership.current`).
pub(crate) const PENDING_CREATE: &str = "SELECT 1 FROM store_meta WHERE key='pending_collection_create'";

/// The value of one top-level key of a manifest's header: `Some(None)` where the header lacks it, and none where this
/// reading of its lines cannot be sure of it or has no time left (`Control::refusal`).
pub(crate) fn header_value(manifest: &str, wanted: &str, control: &Control) -> Option<Option<Y>> {
    let (header, _) = read::split_frontmatter(manifest)?;
    let (mut before, mut lines) = (Vec::new(), Vec::new());
    let mut within = false;
    for line in yaml::lines(header)? {
        // Any other line opens the next key.
        if !line.trim().is_empty() && !line.starts_with([' ', '#', '-']) {
            within = yaml::split_key(line).ok()?.0 == wanted;
            if within && !lines.is_empty() {
                return None;
            }
        }
        if within {
            lines.push(line);
        } else if lines.is_empty() {
            before.push(line);
        }
    }
    if lines.is_empty() {
        return Some(None);
    }
    // A quoted value can go on at the first column. So after a quote, only the text from the start tells a key from a
    // part of that value.
    if before.iter().any(|line| line.contains(['"', '\''])) {
        before.append(&mut lines);
        lines = before;
    }
    let value = yaml::parse_while(&lines.join("\n"), Mode::Frontmatter, &|| !control.late()).ok()?;
    value.get(wanted).cloned().map(Some)
}

/// The text of one top-level key of a manifest's header.
pub(crate) fn header_text(manifest: &str, name: &str, control: &Control) -> Option<String> {
    text_of(&header_value(manifest, name, control)??)
}

fn text_of(value: &Y) -> Option<String> {
    match value {
        Y::Str(text) => Some(text.clone()),
        _ => None,
    }
}

/// Whether a manifest declares child tables, which say what links the rows inside a field hold and give a query more
/// columns to name. None where this reading cannot be sure of it.
pub(crate) fn child_tables(manifest: &str, control: &Control) -> Option<bool> {
    Some(header_value(manifest, "record_presentation", control)?.is_some_and(|recipe| recipe.get("tables").is_some()))
}

/// The child tables of a manifest. `required` tells it of a field that can hold one. None where this reading cannot be
/// sure of them.
fn tables(manifest: &str, control: &Control, required: impl Fn(&str) -> Option<bool>) -> Option<Vec<Table>> {
    let declared = header_value(manifest, "record_presentation", control)?;
    let Some(tables) = declared.as_ref().and_then(|recipe| recipe.get("tables")) else {
        return Some(Vec::new());
    };
    let column = |column: &Y| {
        let spec: Spec = serde_json::from_value(json!({"type": text_of(column.get("type")?)?})).ok()?;
        let scalar = !matches!(spec.kind, Kind::Array | Kind::Object | Kind::Enum);
        Some((text_of(column.get("field")?)?, spec)).filter(|_| scalar)
    };
    let table = |table: &Y| {
        let field = text_of(table.get("field")?)?;
        let Y::Seq(columns) = table.get("columns")? else { return None };
        Some(Table { required: required(&field)?, field, columns: columns.iter().map(column).collect::<Option<_>>()? })
    };
    match tables {
        Y::Seq(tables) => tables.iter().map(table).collect(),
        _ => None,
    }
}

/// The columns that `item_presentation` declares as long text.
fn long_text(manifest: &str, control: &Control) -> Option<Vec<String>> {
    let declared = header_value(manifest, "item_presentation", control)?;
    match declared.as_ref().and_then(|recipe| recipe.get("long_text")) {
        None => Some(Vec::new()),
        Some(Y::Seq(items)) => items.iter().map(|item| text_of(item.get("field").unwrap_or(item))).collect(),
        Some(_) => None,
    }
}

/// A log's order. None where the heading of an entry holds a field that the schema does not declare, since Python
/// shows it beside the declared ones.
fn log(manifest: &str, control: &Control, declared: impl Fn(&str) -> bool) -> Option<Kept> {
    let storage = header_value(manifest, "storage", control)??;
    if let Some(note) = storage.get("item_heading")?.get("note").and_then(|note| note.get("field")) {
        text_of(note).filter(|name| declared(name))?;
    }
    Some(Kept::Log { newest_first: storage.get("insertion") == Some(&Y::Str("newest-first".into())) })
}

/// The declared fields of a manifest in their written order, read from the lines of its header. The stored schema
/// holds the types, with its keys sorted. None for a header that this reading cannot be sure of.
pub(crate) fn field_order(manifest: &str) -> Option<Vec<String>> {
    let (header, _) = read::split_frontmatter(manifest)?;
    let mut order = Vec::new();
    let mut top = String::new();
    let mut schemas = 0;
    // The indent of `item_schema`'s own keys, and of the fields below its `fields` key.
    let (mut member, mut declared) = (None, None);
    let mut within_fields = false;
    for line in yaml::lines(header)? {
        let text = line.trim_start_matches(' ');
        let indent = line.len() - text.len();
        if text.is_empty() || text.starts_with('#') {
            continue;
        }
        if indent == 0 && !text.starts_with("- ") && text != "-" {
            let (key, rest) = yaml::split_key(text).ok()?;
            if key == "item_schema" {
                schemas += 1;
                if !rest.trim().is_empty() {
                    return None;
                }
            }
            if key == "lifecycle" && rest.trim() != "active" {
                return None;
            }
            top = key;
        }
        if top != "item_schema" || indent == 0 {
            continue;
        }
        let member = *member.get_or_insert(indent);
        if indent <= member {
            if indent < member {
                return None;
            }
            within_fields = false;
            if !text.starts_with("- ") {
                let (key, rest) = yaml::split_key(text).ok()?;
                if key == "fields" {
                    if declared.is_some() || !rest.trim().is_empty() {
                        return None;
                    }
                    within_fields = true;
                }
            }
        } else if within_fields {
            let declared = *declared.get_or_insert(indent);
            if indent < declared {
                return None;
            }
            if indent == declared {
                order.push(yaml::split_key(text).ok()?.0);
            }
        }
    }
    (schemas == 1).then_some(order)
}

/// A field's value as a row shows it, or none where the projection leaves the field out.
fn visible(value: J, spec: Option<&Spec>, links: &Links) -> Option<J> {
    let value = match spec {
        Some(spec) => spec.project(value, links, false),
        None => value,
    };
    match value {
        J::Null => None,
        J::Arr(items) if items.is_empty() => None,
        value => Some(value),
    }
}

/// One request's work on the store's connection.
struct Query<'a> {
    conn: &'a Connection,
    control: &'a Control,
    memo: Memo,
    links: Links,
    state: &'a State,
    today: Day,
    /// The type of the collections that it finds (`_collection_types`).
    type_name: &'static str,
}

/// What the store says of a row beside its values.
struct Head {
    key: String,
    row_version: i64,
    payload_hash: String,
    changed: String,
    bounded: bool,
    file: Option<String>,
}

/// The part of a page that a stored row fills.
struct Shown {
    row_version: i64,
    row: Vec<(String, J)>,
    /// The path and the version that the row names as its source.
    source: (String, String),
    changed: String,
    /// The row's last change is only bounded: the legacy import carried it in.
    bounded: bool,
}

/// What the scan of a collection found.
struct Selection {
    matched: usize,
    /// The rows of the page, in answer order.
    page: Vec<i64>,
    /// The first rows in input order, whose links Python projects to infer the columns.
    leading: Vec<i64>,
}

impl Query<'_> {
    fn failed(&self, _error: rusqlite::Error) -> Reason {
        self.control.stop_reason().unwrap_or(Reason::StoreError)
    }

    /// A cell that Python could read otherwise makes the page one that the port does not render.
    fn fault(&self, fault: Fault) -> Reason {
        match fault {
            Fault::Cell(_) => Reason::PageUnported,
            Fault::Sql(error) => self.failed(error),
        }
    }

    fn exists(&self, sql: &str, bound: impl rusqlite::Params) -> Result<bool, Reason> {
        self.conn
            .query_row(&format!("SELECT EXISTS({sql})"), bound, |row| row.get(0))
            .map_err(|error| self.failed(error))
    }

    /// The one collection of the type that carries the title, if any (`collection_refs.resolve_collection`).
    fn titled(&self, key: &str) -> Result<Option<String>, Reason> {
        let mut statement = self
            .conn
            .prepare(
                "SELECT c.collection_id,m.manifest_text FROM collections c JOIN collection_manifests m \
                 ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
                 WHERE c.type_name=?",
            )
            .map_err(|error| self.failed(error))?;
        let mut rows = statement.query([self.type_name]).map_err(|error| self.failed(error))?;
        let mut found = None;
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            let title = row
                .get_ref(1)
                .map_err(|error| self.failed(error))?
                .as_str()
                .ok()
                .and_then(|manifest| header_text(manifest, "title", self.control))
                .and_then(|title| fold::title_key(&title))
                .ok_or_else(|| self.control.refusal(Reason::NameUnresolved))?;
            if title == key {
                let id = row.get(0).map_err(|error| self.failed(error))?;
                if found.replace(id).is_some() {
                    return Err(Reason::NameUnresolved);
                }
            }
        }
        if self.state.file_titles()?.iter().any(|title| title == key) { Err(Reason::NameUnresolved) } else { Ok(found) }
    }

    /// The collection that a query names, with its child tables. A save asks `stored` alone: it keeps the rows inside a
    /// field as the value that they are.
    fn collection(&self, name: &Name) -> Result<Collection, Reason> {
        let (mut found, manifest) = self.stored(name)?;
        let required = |name: &str| {
            let spec = found.field(name)?;
            (spec.kind == Kind::Array).then_some(spec.required)
        };
        found.tables = tables(&manifest, self.control, required)
            .ok_or_else(|| self.control.refusal(Reason::CollectionShape))?;
        Ok(found)
    }

    /// The collection that the caller names, and its manifest (`writer._collection`).
    fn stored(&self, name: &Name) -> Result<(Collection, String), Reason> {
        if self.exists(PENDING_CREATE, [])? {
            return Err(Reason::StoreClosed);
        }
        let (by, name) = match name {
            Name::Id(id) => ("collection_id", id.clone()),
            Name::Path(path) => ("manifest_path", path.clone()),
            Name::Title(key) => ("collection_id", self.titled(key)?.ok_or(Reason::NameUnresolved)?),
        };
        let found = self
            .conn
            .query_row(
                &format!(
                    "SELECT c.collection_id,c.manifest_path,c.generation,c.audit_head,m.manifest_hash,m.manifest_text,\
                     m.schema_json,c.encoding,c.source_path,c.layout,c.view_mode,c.type_name=?2 AND NOT c.derived \
                     FROM collections c JOIN collection_manifests m \
                     ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version WHERE c.{by}=?1"
                ),
                [name.as_str(), self.type_name],
                |row| {
                    Ok((
                        (row.get::<_, String>(0)?, row.get::<_, String>(1)?),
                        (row.get::<_, i64>(2)?, row.get::<_, Option<String>>(3)?),
                        (row.get::<_, String>(4)?, row.get::<_, String>(5)?, row.get::<_, String>(6)?),
                        (row.get::<_, String>(7)?, row.get::<_, String>(8)?),
                        (row.get::<_, String>(9)?, row.get::<_, String>(10)?, row.get::<_, bool>(11)?),
                    ))
                },
            )
            .optional()
            .map_err(|error| self.failed(error))?;
        let Some((
            (id, path),
            (generation, audit_head),
            (hash, manifest, schema),
            (encoding, source),
            (layout, view_mode, ported),
        )) = found
        else {
            return Err(Reason::NameUnresolved);
        };
        if !self.state.admitted.contains(&id) {
            return Err(Reason::StoreClosed);
        }
        if !ported {
            return Err(Reason::CollectionShape);
        }
        let Schema { fields: mut specs, natural_key } =
            serde_json::from_str(&schema).map_err(|_| Reason::CollectionShape)?;
        let order = field_order(&manifest).ok_or(Reason::CollectionShape)?;
        let fields = order
            .into_iter()
            .map(|name| specs.remove(&name).map(|spec| (name, spec)))
            .collect::<Option<Vec<_>>>()
            .filter(|_| specs.is_empty())
            .ok_or(Reason::CollectionShape)?;
        if fields.iter().any(|(name, _)| name.contains('.') || SYSTEM.contains(&name.as_str())) {
            return Err(Reason::CollectionShape);
        }
        let kept = match (layout.as_str(), view_mode.as_str()) {
            ("markdown-items", "summary") => Some(Kept::Summary),
            ("markdown-items", "items") => Some(Kept::Files),
            ("markdown-log", "items") => log(&manifest, self.control, |name| fields.iter().any(|(field, _)| field == name)),
            _ => None,
        }
        .ok_or_else(|| self.control.refusal(Reason::CollectionShape))?;
        // Summary rows ignore the recipes of a row's own file.
        let long_text = match kept {
            Kept::Files => long_text(&manifest, self.control)
                .ok_or_else(|| self.control.refusal(Reason::CollectionShape))?,
            _ => Vec::new(),
        };
        let stored = Stored::open(self.conn, &id, &encoding)
            .map_err(|error| self.failed(error))?
            .ok_or(Reason::CollectionShape)?;
        let snapshot =
            token(&["exomem-collection-generation:v1", &id, &generation.to_string(), audit_head.as_deref().unwrap_or("")]);
        let found = Collection {
            id,
            path,
            source,
            kept,
            manifest_hash: hash,
            snapshot,
            revision: generation,
            natural_key,
            fields,
            long_text,
            tables: Vec::new(),
            stored,
        };
        Ok((found, manifest))
    }

    /// The collection that a title is looked up in. One with a child table goes back to Python.
    fn without_tables(&self, name: &Name) -> Result<Collection, Reason> {
        Some(self.collection(name)?).filter(|found| found.tables.is_empty()).ok_or(Reason::CollectionShape)
    }

    /// Whether every row of the collection is released alike, as `governance._summary_policy_release` decides it.
    /// One tombstone that could name the collection, its folder or a row leaves the decision to Python.
    fn released_whole(&self, collection: &Collection) -> Result<bool, Reason> {
        let Some(tombstones) = &self.state.tombstones else {
            return Ok(false);
        };
        let folder = collection.path.rsplit_once('/').map_or("", |(folder, _)| folder);
        Ok(tombstones.is_empty()
            || (links::untouched(tombstones, &collection.id, &[folder, &collection.source])
                && !self.exists("SELECT 1 FROM held_candidates WHERE collection_id=?", [&collection.id])?))
    }

    /// A row's place in its collection's own order. A row outside the collection's own folder is one whose release
    /// `released_whole` did not decide.
    fn place<'r>(
        &self, collection: &Collection, row: &'r Row, key: &'r str, row_id: i64,
    ) -> Result<Place<&'r str>, Reason> {
        let read = || -> rusqlite::Result<(Option<&str>, i64)> { Ok((row.get_ref(3)?.as_str_or_null()?, row.get(4)?)) };
        let (file, created) = read().map_err(|error| self.failed(error))?;
        match collection.kept {
            Kept::Summary => Ok(("", key, 0, 0)),
            Kept::Files => match file {
                Some(file) if file != collection.source && links::under(&collection.source, file) => {
                    Ok((file, key, 0, 0))
                }
                _ => Err(Reason::PageUnported),
            },
            Kept::Log { newest_first: true } => Ok(("", "", -created, -row_id)),
            Kept::Log { newest_first: false } => Ok(("", "", created, row_id)),
        }
    }

    /// `query_engine.sqlite.scan`: show `visit` each current row's position and the value of `column` when selected.
    /// Check every child table in this scan unless the scan only infers the date column.
    fn scan(
        &self, collection: &Collection, filters: &[Filter], column: Option<&str>, check_tables: bool, listed: bool,
        mut visit: impl FnMut(i64, Place<&str>, Option<J>) -> Result<(), Reason>,
    ) -> Result<(), Reason> {
        let mut roots: Vec<&str> =
            filters.iter().map(|filter| filter.column.as_str()).filter(|name| *name != RECORD_ID).collect();
        roots.extend(column);
        let tables = if check_tables { collection.tables.as_slice() } else { &[] };
        // Where Python selects by projected values, lists values beside links or reads child tables, it projects every
        // link of every row first, and its note can name a dead one that no selected row holds. Read them here too.
        let projected = listed || roots.iter().any(|name| collection.field(name).is_some_and(|spec| !spec.selects()));
        let mut linked = Vec::new();
        if projected || !tables.is_empty() {
            linked.extend(collection.linked());
            roots.extend(linked.iter().copied());
            roots.extend(tables.iter().map(|table| table.field.as_str()));
        }
        roots.sort_unstable();
        roots.dedup();
        let stored = &collection.stored;
        let mut statement = self
            .conn
            .prepare(&format!(
                "SELECT i.row_id,i.item_key,{},i.view_path,i.created_txn,{} FROM {} \
                 WHERE i.collection_id=? ORDER BY i.row_id",
                stored.current(),
                stored.columns(&roots),
                stored.join()
            ))
            .map_err(|error| self.failed(error))?;
        let mut rows = statement.query([&collection.id]).map_err(|error| self.failed(error))?;
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            if self.control.late() {
                return Err(Reason::Deadline);
            }
            let (row_id, key) = self.header(row)?;
            let place = self.place(collection, row, key, row_id)?;
            let cells = stored
                .cells(row, 5, &roots, self.state.limits.max_row_bytes)
                .map_err(|fault| self.fault(fault))?;
            let value = |name: &str| {
                if name == RECORD_ID {
                    return Ok(J::str(key));
                }
                let at = roots.binary_search(&name).expect("a selected root");
                cells.value(self.conn, &self.memo, row, at, name).map_err(|fault| self.fault(fault))
            };
            for name in &linked {
                visible(value(name)?, collection.field(name), &self.links);
            }
            for table in tables {
                let cells = visible(value(&table.field)?, collection.field(&table.field), &self.links);
                // Only links in rows on the page earn a note for a child column.
                table.rows(cells, &Links::default()).ok_or(Reason::PageUnported)?;
            }
            // What a filter or a sort reads: for a link, what a row shows of it.
            let read = |name: &str| -> Result<J, Reason> {
                let stored = value(name)?;
                Ok(match collection.field(name) {
                    Some(spec) if spec.kind == Kind::Link => visible(stored, Some(spec), &self.links).unwrap_or(J::Null),
                    Some(spec) if !spec.selects() => selection::value(stored),
                    _ => stored,
                })
            };
            let mut selected = true;
            let mut last_column = None;
            let mut last_value = J::Null;
            for filter in filters {
                let name = filter.column.as_str();
                if last_column != Some(name) {
                    last_value = read(name)?;
                    last_column = Some(name);
                }
                selected = filter.matches(&last_value).map_err(|_| Reason::ArgsUnported)?;
                if !selected {
                    break;
                }
            }
            let shown = if selected {
                Some(match column {
                    // Listed values stand as they are stored; the text of a list only decides a filter.
                    Some(name) if listed && collection.field(name).is_some_and(|spec| spec.kind != Kind::Link) => value(name)?,
                    Some(_) if column == last_column => last_value,
                    Some(name) => read(name)?,
                    None => J::Null,
                })
            } else {
                None
            };
            visit(row_id, place, shown)?;
        }
        Ok(())
    }

    /// `query_engine.sqlite.execute_legacy`: decide every current row, and keep the page's.
    fn select(
        &self, collection: &Collection, filters: &[Filter], sort_by: Option<&str>, descending: bool,
        window: std::ops::Range<usize>, lead: usize,
    ) -> Result<Selection, Reason> {
        let (mut page, mut leading) = (Smallest::new(window.end), Smallest::new(lead));
        let mut matched = 0;
        self.scan(collection, filters, sort_by, !window.is_empty(), false, |row_id, place, value| {
            leading.push((None, place, row_id));
            let Some(value) = value else { return Ok(()) };
            matched += 1;
            let order = match sort_by {
                Some(_) => {
                    let key = filters::sort_key(&value).map_err(|_| Reason::ArgsUnported)?;
                    Some(Direction { key, descending })
                }
                None => None,
            };
            page.push((order, place, row_id));
            Ok(())
        })?;
        let mut page = page.finish();
        page.drain(..window.start.min(page.len()));
        Ok(Selection { matched, page, leading: leading.finish() })
    }

    /// A scanned row's id and key. The stored cells must be of the row's own version.
    fn header<'r>(&self, row: &'r Row) -> Result<(i64, &'r str), Reason> {
        let read = || -> rusqlite::Result<(i64, &str, Option<bool>)> {
            Ok((row.get(0)?, row.get_ref(1)?.as_str()?, row.get(2)?))
        };
        match read().map_err(|error| self.failed(error))? {
            (row_id, key, Some(true)) => Ok((row_id, key)),
            _ => Err(Reason::PageUnported),
        }
    }

    /// The column that bounds dates when the query names none: `query_compat.DEFAULT_DATE_COLUMN`, when the first
    /// rows hold it. Without it Python ignores the bounds and warns.
    fn dated(&self, collection: &Collection) -> Result<&'static str, Reason> {
        const DATE: &str = "date";
        if !collection.field(DATE).is_some_and(Spec::selects) {
            return Err(Reason::ArgsUnported);
        }
        let first = self.select(collection, &[], None, false, 0..0, self.state.limits.inference_rows)?;
        let read: Vec<&str> = std::iter::once(DATE).chain(collection.linked()).collect();
        match self.held(collection, &read, &first.leading)?[0] {
            Some(_) => Ok(DATE),
            None => Err(Reason::ArgsUnported),
        }
    }

    /// The first of these rows that shows each of `fields`, by its place among them. It reads each link in them.
    fn held(&self, collection: &Collection, fields: &[&str], row_ids: &[i64]) -> Result<Vec<Option<usize>>, Reason> {
        let mut held = vec![None; fields.len()];
        if fields.is_empty() {
            return Ok(held);
        }
        let stored = &collection.stored;
        let mut statement = self
            .conn
            .prepare(&format!("SELECT {} FROM {} WHERE i.row_id=?", stored.columns(fields), stored.join()))
            .map_err(|error| self.failed(error))?;
        for (place, row_id) in row_ids.iter().enumerate() {
            statement
                .query_row([row_id], |row| {
                    let mut read = || {
                        let cells = stored.cells(row, 0, fields, self.state.limits.max_row_bytes)?;
                        for (at, name) in fields.iter().enumerate() {
                            let value = cells.value(self.conn, &self.memo, row, at, name)?;
                            let shown = visible(value, collection.field(name), &self.links).is_some();
                            held[at] = held[at].or(shown.then_some(place));
                        }
                        Ok(())
                    };
                    Ok(read())
                })
                .map_err(|error| self.failed(error))?
                .map_err(|fault| self.fault(fault))?;
        }
        Ok(held)
    }

    /// What a row shows of a declared field, or none where the projection leaves the field out.
    fn shown(&self, collection: &Collection, name: &str, stored: &J) -> Result<Option<J>, Reason> {
        let spec = collection.field(name).ok_or(Reason::PageUnported)?;
        let value = stored.get(name).and_then(|value| visible(value.clone(), Some(spec), &self.links));
        // Python checks the schema after the table drops cells without a column (`_valid_row`).
        let shown = match collection.tables.iter().find(|table| table.field == name) {
            Some(table) => Some(table.rows(value, &self.links).ok_or(Reason::PageUnported)?),
            None => value,
        };
        if !shown.iter().all(|value| spec.admits(value)) {
            return Err(Reason::PageUnported);
        }
        Ok(shown)
    }

    /// Refuse a page that shows a text of a link which names nothing for sure: Python can add a note on it.
    fn proved(&self, parts: &[Shown]) -> Result<(), Reason> {
        self.proved_values(parts.iter().flat_map(|part| &part.row).map(|(_, value)| value))
    }

    /// Python's note names each text of the reply that equals a link with no page (`LinkText.shown_in`).
    fn proved_values<'v>(&self, mut values: impl Iterator<Item = &'v J>) -> Result<(), Reason> {
        let targets = Targets {
            conn: self.conn,
            managed: &self.state.managed_prefix,
            admitted: &self.state.admitted,
            tombstones: self.state.tombstones.as_deref().ok_or(Reason::Governance)?,
        };
        values.try_for_each(|value| {
            if !self.links.prove(value, &targets).map_err(|error| self.failed(error))? {
                return Err(Reason::ProjectedLinks);
            }
            Ok(())
        })
    }

    /// The statement that `row` runs for each row of the page.
    fn whole_row(&self, collection: &Collection) -> Result<Statement<'_>, Reason> {
        self.conn
            .prepare(&format!(
                "SELECT i.item_key,i.row_version,i.payload_hash,t.committed_at,\
                 t.operation='legacy_import' AND t.legacy_event_json IS NULL,i.view_path,{},{} \
                 FROM {} JOIN txns t ON t.txn_id=i.updated_txn WHERE i.row_id=?",
                collection.stored.current(),
                collection.stored.row_columns(),
                collection.stored.join()
            ))
            .map_err(|error| self.failed(error))
    }

    /// A row as the store holds it. The stored cells must be of the row's own version.
    fn stored_row(&self, statement: &mut Statement, collection: &Collection, row_id: i64) -> Result<(Head, J), Reason> {
        self.projected_row(statement, collection, row_id, None)
    }

    fn projected_row(
        &self, statement: &mut Statement, collection: &Collection, row_id: i64, columns: Option<&[String]>,
    ) -> Result<(Head, J), Reason> {
        let mut rows = statement.query([row_id]).map_err(|error| self.failed(error))?;
        let row = rows.next().map_err(|error| self.failed(error))?.ok_or(Reason::PageUnported)?;
        let head = || -> rusqlite::Result<Head> {
            Ok(Head {
                key: row.get(0)?,
                row_version: row.get(1)?,
                payload_hash: row.get(2)?,
                changed: row.get(3)?,
                bounded: row.get(4)?,
                file: row.get(5)?,
            })
        };
        let head = head().map_err(|error| self.failed(error))?;
        if row.get::<_, Option<bool>>(6).map_err(|error| self.failed(error))? != Some(true) {
            return Err(Reason::PageUnported);
        }
        let mut stored = collection
            .stored
            .row(self.conn, &self.memo, row, 7, self.state.limits.max_row_bytes)
            .map_err(|fault| self.fault(fault))?;
        // Python validates the returned row. A wide integer in an omitted field never crosses the wire.
        if let (Some(columns), J::Obj(fields)) = (columns, &mut stored) {
            fields.retain(|(name, _)| columns.contains(name));
        }
        if !read::canonical_uuid(&head.key) || !bounded_json(&stored) {
            return Err(Reason::PageUnported);
        }
        Ok((head, stored))
    }

    /// One row of the page: its released values, its key and its version (`record_formats._query_rows`,
    /// `query_data.present_rows`), with its last change beside it (`row_ages`).
    fn row(
        &self, statement: &mut Statement, collection: &Collection, columns: Option<&[String]>, row_id: i64,
    ) -> Result<Shown, Reason> {
        let (head, stored) = self.projected_row(statement, collection, row_id, columns)?;
        let Head { key, row_version, payload_hash, changed, bounded, file } = head;
        let version = token(&[
            "exomem-collection-row:v1", &collection.id, &key, &row_version.to_string(), &payload_hash,
        ]);
        let system =
            [J::str(collection.id.as_str()), J::Str(key), J::Bool(false), J::Bool(false), J::Str(version.clone())];
        let mut beside: Vec<(String, J)> = BESIDE.map(str::to_owned).into_iter().zip(system).collect();
        let mut shown: Vec<(String, J)> = Vec::new();
        match columns {
            Some(columns) => {
                for name in columns {
                    if shown.iter().any(|(known, _)| known == name) {
                        continue;
                    }
                    // One that stands beside every row stands where the caller names it.
                    let entry = match beside.iter().position(|(known, _)| known == name) {
                        Some(at) => beside.remove(at),
                        // A named column shows null where the projection leaves the value out.
                        None => (name.clone(), self.shown(collection, name, &stored)?.unwrap_or(J::Null)),
                    };
                    shown.push(entry);
                }
            }
            None => {
                for (name, _) in &collection.fields {
                    shown.extend(self.shown(collection, name, &stored)?.map(|value| (name.clone(), value)));
                }
                // Python adds a table without rows behind the fields that the row holds.
                let empty = |(name, value): &(String, J)| match value {
                    J::Arr(rows) if rows.is_empty() => {
                        collection.tables.iter().position(|table| table.field == *name).map(|at| at + 1)
                    }
                    _ => None,
                };
                shown.sort_by_key(empty);
            }
        }
        let source = match collection.kept {
            Kept::Summary => collection.path.clone(),
            Kept::Files => file.ok_or(Reason::PageUnported)?,
            Kept::Log { .. } => collection.source.clone(),
        };
        shown.append(&mut beside);
        // An explicitly named field can add a null where the stored row has no member.
        let row = J::Obj(shown);
        if columns.is_some() && !bounded_json_with_reserve(&row, 0) {
            return Err(Reason::PageUnported);
        }
        let J::Obj(shown) = row else { unreachable!("the row above is an object") };
        Ok(Shown { row_version, row: shown, source: (source, version), changed, bounded })
    }

    /// `record_currency.mark`: the row's last change, its basis, and a note for each date since then that passed.
    fn mark(&self, collection: &Collection, shown: &Shown, row: &mut Vec<(String, J)>) -> Result<(), Reason> {
        let slots: Vec<String> = ["changed", "changed_basis", "date_passed"]
            .iter()
            .map(|name| slot(name, |taken| collection.field(taken).is_some() || row.iter().any(|(key, _)| key == taken)))
            .collect();
        let mut notes = Vec::new();
        for (name, value) in &shown.row {
            let when = match value {
                J::Str(text) if collection.dates().any(|date| date == name) => calendar::iso_date(text),
                _ => None,
            };
            let Some(when) = when.filter(|when| when.ordinal() < self.today.ordinal()) else {
                continue;
            };
            let last = self.local_day(&shown.changed)?;
            if last.ordinal() < when.ordinal() {
                notes.push(J::Str(format!(
                    "{name} {} has passed since this row last changed ({})",
                    when.iso(),
                    last.iso()
                )));
            }
        }
        let [changed, basis, passed] = <[String; 3]>::try_from(slots).expect("three slots");
        row.push((changed, J::str(shown.changed.as_str())));
        if shown.bounded {
            row.push((basis, J::str(AT_OR_BEFORE)));
        }
        if !notes.is_empty() {
            row.push((passed, J::Arr(notes)));
        }
        Ok(())
    }

    /// The day of an instant in the owner's zone.
    fn local_day(&self, instant: &str) -> Result<Day, Reason> {
        const UNIX_EPOCH: i64 = 719_162 * 86_400;
        let seconds = calendar::instant(instant)
            .ok_or(Reason::PageUnported)?
            .div_euclid(1_000_000);
        let offsets = &self.state.day.offsets;
        let after = offsets.partition_point(|(from, _)| *from <= seconds - UNIX_EPOCH);
        let offset = after.checked_sub(1).ok_or(Reason::PageUnported)?;
        Day::from_ordinal((seconds + offsets[offset].1).div_euclid(86_400) + 1).ok_or(Reason::PageUnported)
    }
}

/// `row_ages.AT_OR_BEFORE`.
const AT_OR_BEFORE: &str = "at_or_before";

/// `record_currency._slot`: the first form of `name` that nothing in the row takes.
fn slot(name: &str, taken: impl Fn(&str) -> bool) -> String {
    let mut name = name.to_owned();
    while taken(&name) {
        name = format!("row_{name}");
    }
    name
}

/// `tokens._digest`.
fn token(parts: &[&str]) -> String {
    sha256::hex_digest(parts.join("\0").as_bytes())
}

/// `record_governance._json_value` for a stored row. Its strings are within the row bound already.
fn bounded_json(value: &J) -> bool {
    // Reserve room for the members that a query adds to a stored row.
    bounded_json_with_reserve(value, SYSTEM.len())
}

fn bounded_json_with_reserve(value: &J, mut reserved: usize) -> bool {
    fn walk(value: &J, depth: usize, nodes: &mut usize) -> bool {
        *nodes += 1;
        // `record_governance._MAX_QUERY_NODES` and `_MAX_QUERY_DEPTH`.
        if *nodes > 4_096 || depth > 8 {
            return false;
        }
        match value {
            J::Big(_) => false,
            J::Arr(items) => items.iter().all(|item| walk(item, depth + 1, nodes)),
            J::Obj(entries) => entries
                .iter()
                .all(|(key, value)| key.len() <= 512 && walk(value, depth + 1, nodes)),
            _ => true,
        }
    }
    walk(value, 0, &mut reserved)
}

/// A sort key with its direction. Ties fall to the input order that follows it.
struct Direction {
    key: SortKey,
    descending: bool,
}

/// Where a row stands in its collection's own order: its file, its key, and when it was added to a log.
type Place<S> = (S, S, i64, i64);

type Entry = (Option<Direction>, Place<String>, i64);

/// The `size` smallest entries pushed (`query_engine.sqlite._Smallest`).
struct Smallest {
    size: usize,
    entries: Vec<Entry>,
    /// Entries past `size` are only a buffer; once this is set, an entry not below the last kept one is out.
    full: bool,
}

fn before(left: (&Option<Direction>, Place<&str>), right: (&Option<Direction>, Place<&str>)) -> std::cmp::Ordering {
    let order = match (left.0, right.0) {
        (Some(left), Some(right)) => {
            let order = left.key.partial_cmp(&right.key).expect("no stored number is NaN");
            if left.descending { order.reverse() } else { order }
        }
        _ => std::cmp::Ordering::Equal,
    };
    order.then_with(|| left.1.cmp(&right.1))
}

fn borrowed((file, key, added, row): &Place<String>) -> Place<&str> {
    (file, key, *added, *row)
}

fn entry_order(left: &Entry, right: &Entry) -> std::cmp::Ordering {
    before((&left.0, borrowed(&left.1)), (&right.0, borrowed(&right.1)))
}

impl Smallest {
    fn new(size: usize) -> Smallest {
        Smallest { size, entries: Vec::new(), full: false }
    }

    fn push(&mut self, (order, place, row_id): (Option<Direction>, Place<&str>, i64)) {
        if self.size == 0 {
            return;
        }
        if self.full {
            let last = &self.entries[self.size - 1];
            if before((&order, place), (&last.0, borrowed(&last.1))).is_ge() {
                return;
            }
        }
        let (file, key, added, row) = place;
        self.entries.push((order, (file.to_owned(), key.to_owned(), added, row), row_id));
        if self.entries.len() >= 2 * self.size {
            self.trim();
        }
    }

    fn trim(&mut self) {
        if self.entries.len() > self.size {
            // Only the cutoff needs its final position until the page is returned.
            self.entries.select_nth_unstable_by(self.size - 1, entry_order);
            self.entries.truncate(self.size);
        }
        self.full = self.entries.len() == self.size;
    }

    fn finish(mut self) -> Vec<i64> {
        self.trim();
        self.entries.sort_unstable_by(entry_order);
        self.entries.into_iter().map(|(_, _, row_id)| row_id).collect()
    }
}

/// One predicate as the caller wrote it. A null operator is an error that Python words.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RawFilter {
    column: String,
    #[serde(default = "equal")]
    op: Op,
    #[serde(default)]
    value: Value,
}

/// `query_compat.DEFAULT_OP`.
fn equal() -> Op {
    Op::Eq
}

const MAX_FILTERS: usize = 128;

/// The first column that the call names and the collection does not have, in the order that Python looks
/// (`record_formats._validate_query_projection_fields`). An error where Python can stop at something else before it.
fn undeclared<'a>(collection: &Collection, args: &'a Args, raw: &'a [Value]) -> Option<Result<&'a str, Reason>> {
    let filtered = raw.iter().map(|filter| filter.get("column").and_then(Value::as_str).unwrap_or_default());
    let reduced = args.aggregate.as_deref().filter(|spec| *spec != "count").and_then(|spec| spec.split_once(':'));
    let named = filtered
        .chain(args.columns.iter().flatten().map(String::as_str))
        .chain(args.sort_by.as_deref())
        .chain(args.date_column.as_deref())
        .chain(reduced.map(|(_, column)| column.trim_matches(fold::is_space)));
    let root = |name: &'a str| name.split_once('.').map_or(name, |(root, _)| root);
    let known = |name: &str| {
        collection.field(name).is_some() || BESIDE.contains(&name) || name == PARENT_RECORD_ID
    };
    let unknown = named.clone().find(|name| !known(root(name)))?;
    // While the index of links is built, Python refuses to select by a link before it looks at the columns, and a
    // profile reads every column. It passes over a filter without a column.
    let links = named.clone().any(|name| name.is_empty() || collection.field(root(name)).is_some_and(Spec::links))
        || args.aggregate.as_deref().is_some_and(|spec| spec.trim_matches(fold::is_space) == "profile");
    let conflict = args.detail.is_some() && (args.columns.is_some() || args.aggregate.is_some());
    Some(if links || conflict { Err(Reason::ArgsUnported) } else { Ok(unknown) })
}

/// The refusal of a column that the collection does not have, with the names of those it has
/// (`record_governance._with_readable_columns`).
fn unknown_field(refusals: &Refusals, collection: &Collection, unknown: &str) -> Result<J, Reason> {
    let refused = refusals.field.as_ref().ok_or(Reason::BadFrame)?;
    let (before, rest) = refused.message.split_once(FIELD_MARK).ok_or(Reason::BadFrame)?;
    let (between, after) = rest.split_once(FIELDS_MARK).ok_or(Reason::BadFrame)?;
    let mut names: Vec<&str> = collection.fields.iter().map(|(name, _)| name.as_str()).collect();
    names.extend(BESIDE.into_iter().chain([PARENT_RECORD_ID]));
    names.sort_unstable();
    let listed = listed_within(&names).ok_or(Reason::ArgsUnported)?;
    // Python writes the name as it writes any text in quotes, and gives each run of blanks in the message as one.
    let plain = |byte: u8| byte.is_ascii_graphic() && !matches!(byte, b'\'' | b'\\') || byte == b' ';
    let one_blank = |text: &str| !text.contains("  ") && !text.chars().any(|sign| sign != ' ' && fold::is_space(sign));
    let ends = |text: &str| text.ends_with(['.', '!', '?', ' ']);
    if !unknown.bytes().all(plain) || !one_blank(unknown) || !one_blank(&listed) || ends(&listed) {
        return Err(Reason::ArgsUnported);
    }
    let shown = &unknown[..unknown.len().min(FIELD_SHOWN)];
    Ok(refused.saying(&format!("{before}{shown}{between}{listed}{after}")))
}

/// `structured_collections.listed_within`. None where the first name alone is too long to show.
fn listed_within(names: &[&str]) -> Option<String> {
    let mut listed = (*names.first().filter(|name| name.len() <= LISTED_BUDGET)?).to_owned();
    for (shown, name) in names.iter().enumerate().skip(1) {
        if listed.len() + ", ".len() + name.len() > LISTED_BUDGET {
            return Some(format!("{listed} and {} more", names.len() - shown));
        }
        listed = format!("{listed}, {name}");
    }
    Some(listed)
}

/// Whether each text in a filter's value is already spelled as a row shows a reference (`context_refs.emitted`).
fn as_shown(value: &Value) -> bool {
    match value {
        Value::String(text) => links::emitted(text) == *text,
        Value::Array(items) => items.iter().all(as_shown),
        Value::Object(entries) => entries.values().all(as_shown),
        _ => true,
    }
}

/// The filters of a query over columns that both sides read alike.
fn filters_of(collection: &Collection, raw: &[Value], max_bytes: usize) -> Option<(Vec<Filter>, J)> {
    let written = J::Arr(raw.iter().map(from_value).collect::<Option<_>>()?);
    if raw.len() > MAX_FILTERS || written.canonical().len() > max_bytes || !bounded_json(&written) {
        return None;
    }
    let filters = raw
        .iter()
        .map(|raw| {
            let raw: RawFilter = serde_json::from_value(raw.clone()).ok()?;
            let mut value = from_value(&raw.value)?;
            let reading = match collection.field(&raw.column) {
                // Python respells a reference in a filter on a link, and repeats and fingerprints it respelled
                // (`record_formats._emitted_link_filters`). The port compares and repeats what the caller wrote.
                Some(spec) if spec.kind == Kind::Link && !as_shown(&raw.value) => return None,
                Some(spec) if spec.orders() => match (&spec.kind, raw.op) {
                    (Kind::String, _) => Reading::Text,
                    (Kind::Enum, Op::Eq | Op::Ne) => Reading::Choice,
                    _ => Reading::Number,
                },
                Some(spec) => {
                    value = selection::operand(collection, spec, raw.op, value)?;
                    Reading::Number
                }
                // Python compares a row's key as it compares a field that is not declared a string.
                None => (raw.column == RECORD_ID).then_some(Reading::Number)?,
            };
            Filter::new(raw.column, raw.op, &value, reading).ok()
        })
        .collect::<Option<_>>()?;
    Some((filters, written))
}

/// The reply around a page's rows (`record_governance.project_query_result`).
struct Envelope<'a> {
    notes: notes::Notes,
    collection: &'a Collection,
    fingerprint: String,
    mode: &'static str,
    /// The long-text columns that a browse left out, and what it says about them.
    omitted: Vec<&'a str>,
    browse_hint: &'a str,
    /// The page's columns whose field declares a unit, in their order, and the symbols by key.
    measured: Vec<&'a str>,
    symbols: &'a BTreeMap<String, String>,
}

impl Envelope<'_> {
    /// `sources` are those of the rows, beside the manifest.
    fn reply(
        &self, snapshot: &str, rows: Vec<J>, sources: Vec<J>, total_matched: usize, next: Option<usize>,
    ) -> J {
        let continuation = next.map_or(J::Null, |offset| {
            J::Str(page::continuation(&self.collection.id, snapshot, &self.fingerprint, offset))
        });
        // `record_governance._page_projection`.
        let mut projection = vec![("mode", J::str(self.mode)), ("omitted_columns", J::Int(self.omitted.len() as i64))];
        if !self.omitted.is_empty() {
            projection.push(("omitted", J::Arr(self.omitted.iter().map(|name| J::str(*name)).collect())));
            projection.push(("hint", J::str(self.browse_hint)));
        }
        let notes = self.notes.shown(rows.len());
        let units = self.units(&rows);
        let query = J::obj([("fingerprint", J::str(self.fingerprint.as_str()))]);
        let reply = reply_of(self.collection, snapshot, rows, sources, total_matched, continuation, J::Null, query);
        let reply = reply.into_iter().chain(notes).chain(units);
        J::obj(reply.chain([("projection", J::obj(projection))]))
    }

    /// `measurement_units.shown` for the columns of the page and for the fields that only its rows hold.
    fn units(&self, rows: &[J]) -> Vec<(&'static str, J)> {
        let mut names = self.measured.clone();
        let declared: Vec<&str> = self.collection.measured().collect();
        for row in rows {
            // A row holds its fields in their declared order.
            let late: Vec<&str> =
                declared.iter().copied().filter(|name| !names.contains(name) && row.get(name).is_some()).collect();
            names.extend(late);
        }
        let declared = names.into_iter().filter_map(|name| Some((name, self.collection.field(name)?.unit.as_deref()?)));
        units_of(declared, self.symbols)
    }
}

/// The members that every reply over one collection has, before its notes.
#[allow(clippy::too_many_arguments)]
fn reply_of(
    collection: &Collection, snapshot: &str, rows: Vec<J>, sources: Vec<J>, total_matched: usize,
    continuation: J, aggregate: J, query: J,
) -> [(&'static str, J); 12] {
    let manifest = source(&collection.path, &collection.manifest_hash);
    let truncated = continuation != J::Null;
    let returned = J::Int(rows.len() as i64);
    [
        (COLLECTION_ID, J::str(collection.id.as_str())),
        ("snapshot", J::str(snapshot)),
        ("rows", J::Arr(rows)),
        ("returned", returned),
        ("total_matched", J::Int(total_matched as i64)),
        ("truncated", J::Bool(truncated)),
        ("continuation", continuation),
        ("derived", J::Bool(true)),
        ("aggregate", aggregate),
        ("query", query),
        ("source_versions", J::Arr([manifest].into_iter().chain(sources).collect())),
        ("view", J::Null),
    ]
}

/// `measurement_units.shown`: the symbols of the names that declare a unit, and the names whose unit is not known.
fn units_of<'a>(
    declared: impl IntoIterator<Item = (&'a str, &'a str)>, symbols: &BTreeMap<String, String>,
) -> Vec<(&'static str, J)> {
    let (mut known, mut unknown) = (Vec::new(), Vec::new());
    for (name, key) in declared {
        match symbols.get(key) {
            Some(symbol) => known.push((name.to_owned(), J::str(symbol.as_str()))),
            None => unknown.push((name.to_owned(), J::str(key))),
        }
    }
    [("units", known), ("unresolved_units", unknown)]
        .into_iter()
        .filter(|(_, names)| !names.is_empty())
        .map(|(member, names)| (member, J::Obj(names)))
        .collect()
}

fn source(path: &str, hash: &str) -> J {
    J::obj([("path", J::str(path)), ("hash", J::str(hash))])
}

/// `record_governance._age_bytes`: the most that a last change adds to one row, a comma per member included.
fn age_bytes(collection: &Collection) -> usize {
    let widest = age_members(collection);
    let members = widest.len();
    page::copy_cost(&J::Obj(widest)) - page::copy_cost(&J::Obj(Vec::new())) + 2 * members
}

/// `record_currency.widest`: the largest members that a last change adds to a row.
fn age_members(collection: &Collection) -> Vec<(String, J)> {
    let taken = |name: &str| collection.field(name).is_some();
    let notes: Vec<J> = collection
        .dates()
        .map(|name| {
            J::Str(format!("{name} 0000-00-00 has passed since this row last changed (0000-00-00)"))
        })
        .collect();
    let mut widest = vec![
        (slot("changed", taken), J::str("0000-00-00T00:00:00.000000+00:00")),
        (slot("changed_basis", taken), J::str(AT_OR_BEFORE)),
    ];
    if !notes.is_empty() {
        widest.push((slot("date_passed", taken), J::Arr(notes)));
    }
    widest
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let (reply, records) = match &admitted.work {
        Work::List => list::serve(&admitted.state, window)?,
        work => {
            let control = window.control();
            let names = match (work, &admitted.state.titles) {
                (Work::Title(_), Some(titles)) => titles.names.as_ref().map(|names| Path::new(&names.file)),
                _ => None,
            };
            if let Some(names) = names {
                if !window.granted(names) {
                    return Err(Reason::TitleNames);
                }
                // A file that is no index is made anew once Python reads it.
                window.read(names).map_err(|reason| match reason {
                    Reason::StoreError => Reason::TitleNames,
                    reason => reason,
                })?;
            }
            window.read(Path::new(STORE_FILE))?;
            let window = &*window;
            let query = Query {
                conn: window.opened(Path::new(STORE_FILE))?,
                control: &control,
                memo: Memo::default(),
                links: Links::default(),
                state: &admitted.state,
                today: admitted.today,
                type_name: "records",
            };
            let found = match work {
                Work::Query { args, collection } => page_of(&query, args, collection).and_then(|found| {
                    // Over MCP, Python respells a route in a reply that keeps its rendering, and in an aggregate.
                    let respelled = args.exported() || args.aggregate.is_some();
                    if respelled && holds_route(&found.0) { Err(Reason::PageUnported) } else { Ok(found) }
                }),
                Work::Title(wanted) => {
                    let lookup = admitted.state.titles.as_ref().ok_or(Reason::BadFrame)?;
                    titles::serve(&query, lookup, wanted, names.map(|names| window.opened(names)).transpose()?)
                }
                Work::List => unreachable!("a list opens its own reads"),
            };
            match (found, work.title(), &admitted.state.refusals.collection) {
                (Err(Reason::NameUnresolved), Some(key), Some(refused)) if query.titled(key)?.is_none() => {
                    (refused.reply(), Vec::new())
                }
                (found, ..) => found?,
            }
        }
    };
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents: Vec::new(),
        revision: window.commit_seq,
        timings: Default::default(),
    })
}

/// One flat query over one collection.
fn page_of(query: &Query, args: &Args, collection: &Name) -> Result<(J, Vec<Record>), Reason> {
    let (state, control) = (query.state, query.control);
    let collection = query.collection(collection)?;
    if !query.released_whole(&collection)? {
        return Err(Reason::Governance);
    }

    let limits = &state.limits;
    let raw = args.filters.as_deref().unwrap_or_default();
    if let Some(unknown) = undeclared(&collection, args, raw) {
        return Ok((unknown_field(&state.refusals, &collection, unknown?)?, Vec::new()));
    }
    let (mut filters, written) = filters_of(&collection, raw, limits.page_bytes).ok_or(Reason::ArgsUnported)?;
    let columns = args.columns.as_deref().filter(|columns| !columns.is_empty());
    let sort_by = args.sort_by.as_deref();
    let selectable = |name: &str| collection.field(name).is_some_and(Spec::selects);
    let known = |columns: &[String]| {
        columns.len() <= collection.fields.len() + BESIDE.len()
            && columns.iter().all(|name| collection.field(name).is_some() || BESIDE.contains(&name.as_str()))
    };
    let date_column = args.date_column.as_deref();
    let orders = |name: &str| collection.field(name).is_some_and(|spec| {
        spec.orders() || selection::orders(&collection, spec)
    });
    if !sort_by.is_none_or(orders) || !date_column.is_none_or(selectable) || !columns.is_none_or(known) {
        return Err(Reason::ArgsUnported);
    }
    let link = |name: &str| collection.field(name).is_some_and(|spec| spec.kind == Kind::Link);
    let by_link = filters.iter().any(|filter| link(&filter.column)) || sort_by.is_some_and(link);
    // Without that right Python shows a link that names no page as no value at all, and selects by that.
    if by_link && !state.link_text {
        return Err(Reason::ArgsUnported);
    }
    for (op, bound) in [(Op::Gte, &args.date_from), (Op::Lte, &args.date_to)] {
        let Some(bound) = bound.as_ref().filter(|text| !text.is_empty()) else { continue };
        let column = match date_column {
            Some(column) => column,
            None => query.dated(&collection)?,
        };
        let string = collection.field(column).is_some_and(|spec| spec.kind == Kind::String);
        let reading = if string { Reading::Text } else { Reading::Number };
        let bound = Filter::new(column.to_owned(), op, &J::str(bound.as_str()), reading);
        filters.push(bound.map_err(|_| Reason::ArgsUnported)?);
    }

    let descending = args.descending.unwrap_or(false);
    let dated = [&args.date_from, &args.date_to, &args.date_column]
        .into_iter().flatten().any(|text| !text.is_empty());
    let shaped = !raw.is_empty() || sort_by.is_some() || descending || dated;
    let mode = match (columns, &args.detail) {
        (Some(_), _) => "columns",
        (None, Some(_)) => "full",
        (None, None) if !shaped && !collection.long_text.is_empty() => "browse",
        (None, None) => "default",
    };
    let left_out = if mode == "browse" { collection.long_text.as_slice() } else { &[] };
    let named = |columns: &[String]| J::Arr(columns.iter().map(|name| J::str(name.as_str())).collect());
    let given = |text: &Option<String>| text.as_deref().map_or(J::Null, J::str);
    let repeated = |filters: J, aggregate: J| J::obj([
        ("filters", filters),
        ("columns", args.columns.as_deref().map_or(J::Null, named)),
        ("sort_by", sort_by.map_or(J::Null, J::str)),
        ("descending", J::Bool(descending)),
        ("aggregate", aggregate),
        ("date_from", given(&args.date_from)),
        ("date_to", given(&args.date_to)),
        ("date_column", given(&args.date_column)),
        ("expand_children", J::Bool(false)),
        ("expand_child", J::Null),
    ]);
    let asked = |aggregate: J| -> Result<J, Reason> {
        let shown = state.filters.as_deref().and_then(J::from_compact);
        let shown = shown.filter(|shown| shown.canonical() == written.canonical()).ok_or(Reason::BadFrame)?;
        Ok(repeated(shown, aggregate))
    };
    if let Some(aggregate) = &args.aggregate {
        let reduction = state.aggregate.as_ref().ok_or(Reason::BadFrame)?;
        if args.columns.is_some() || args.detail.is_some() || args.continuation.is_some() {
            return Err(Reason::ArgsUnported);
        }
        let asked = asked(J::str(aggregate.as_str()))?;
        let refused = state.refusals.aggregate.as_ref();
        let named = (aggregate.as_str(), args.date_column.as_deref());
        return aggregates::serve(query, &collection, reduction, named, &filters, asked, refused);
    }
    let limit = match args.limit {
        Some(limit) if limit > 0 => limits.max_rows.min(limit as usize),
        _ => limits.default_rows,
    };
    // Python projects the first rows to infer the columns of a whole row. To find a row by its key it reads the whole
    // collection, and infers them also when the caller names the columns: its note then knows the links in those rows.
    let by_key = filters.iter().any(|filter| filter.column == RECORD_ID);
    if !state.flat {
        let page = whole::Page {
            filters: &filters,
            columns,
            sort_by,
            descending,
            limit,
            continuation: args.continuation.as_deref(),
            infers: columns.is_none() || by_key,
            query: asked(J::Null)?,
        };
        return whole::serve(query, &collection, page);
    }
    let mut envelope = Envelope {
        notes: notes::Notes::default(),
        collection: &collection,
        fingerprint: page::fingerprint(&collection.id, repeated(written, J::Null), mode),
        mode,
        omitted: Vec::new(),
        browse_hint: &state.browse_hint,
        // The columns that the caller names, or those that the first rows show, once they are read.
        measured: columns
            .unwrap_or_default()
            .iter()
            .map(String::as_str)
            .filter(|name| collection.field(name).is_some_and(|spec| spec.unit.is_some()))
            .collect(),
        symbols: &state.units,
    };
    let offset = match &args.continuation {
        Some(token) => {
            if let Some(refused) = &state.refusals.continuation {
                return Ok((refused.reply(), Vec::new()));
            }
            page::offset(token, |offset| {
                Some(page::continuation(&collection.id, &collection.snapshot, &envelope.fingerprint, offset))
            })
            .ok_or(Reason::ArgsUnported)?
        }
        None => 0,
    };

    let left_out: Vec<&str> = left_out.iter().map(String::as_str).collect();
    let inferred: Vec<&str> =
        left_out.iter().copied().chain(collection.measured()).chain(collection.linked()).collect();
    let infers = (columns.is_none() || by_key) && !inferred.is_empty();
    let lead = if infers { limits.inference_rows } else { 0 };
    let found = query.select(&collection, &filters, sort_by, descending, offset..offset + limit, lead)?;
    let total = found.matched;
    // The columns of the page are those of the leading rows, whatever rows it shows.
    let held = query.held(&collection, &inferred, &found.leading)?;
    let (held_out, held) = held.split_at(left_out.len());
    let mut omitted: Vec<bool> = held_out.iter().map(Option::is_some).collect();
    let named =
        |omitted: &[bool]| left_out.iter().zip(omitted).filter(|(_, held)| **held).map(|(name, _)| *name).collect();
    envelope.omitted = named(&omitted);
    if infers && columns.is_none() {
        let place = |(name, place): (_, &Option<usize>)| Some(((*place)?, name));
        let mut first: Vec<_> = collection.measured().zip(held).filter_map(place).collect();
        // The sort keeps the order that a row has its fields in.
        first.sort_by_key(|(place, _)| *place);
        envelope.measured = first.into_iter().map(|(_, name)| name).collect();
    }

    let budget = limits.page_bytes.saturating_sub(limits.reserve);
    let links_reserve =
        if collection.fields.iter().any(|(_, spec)| spec.is_link()) { limits.links_reserve } else { 0 };
    let empty = envelope.reply(&"0".repeat(64), Vec::new(), Vec::new(), 1_000_000, Some(1_000_000));
    let mut fill = Fill {
        room: budget as i64 - links_reserve as i64 - page::mcp_bytes(&empty) as i64,
        row_overhead: limits.row_overhead,
        rows: Vec::new(),
        lookahead: false,
    };
    let mut parts = Vec::new();
    let mut whole_row = query.whole_row(&collection)?;
    for row_id in found.page {
        if control.late() {
            return Err(Reason::Deadline);
        }
        let mut shown = query.row(&mut whole_row, &collection, columns, row_id)?;
        for (name, omitted) in left_out.iter().zip(&mut omitted) {
            *omitted |= shown.row.iter().any(|(held, _)| held == name);
        }
        shown.row.retain(|(name, _)| !left_out.contains(&name.as_str()));
        let (path, version) = &shown.source;
        // Rows that share a source name it once.
        let fresh = parts.iter().all(|part: &Shown| part.source.0 != *path);
        let source = if fresh { page::copy_cost(&source(path, version)) + 2 } else { 0 };
        let row = J::Obj(shown.row.clone());
        // Each absent cell now counts as a null. Python may end the page before this row.
        if !collection.tables.is_empty() && !bounded_json_with_reserve(&row, 0) {
            return Err(Reason::PageUnported);
        }
        let more = fill.take(row, source);
        parts.push(shown);
        if !more {
            break;
        }
    }
    // A child column never shows saved text for a missing target.
    if state.link_text && collection.tables.is_empty() && collection.linked().next().is_some() {
        envelope.notes = notes::Notes::collect(query, &parts)?;
    } else {
        query.proved(&parts)?;
    }

    envelope.omitted = named(&omitted);
    // Where Python reads the whole collection, it names the files in the order of that read.
    let in_order = !collection.tables.is_empty() || sort_by.is_some_and(|name| !selectable(name))
        || filters.iter().any(|filter| !selectable(&filter.column));
    let sources = |count: usize| sources_of(&collection, &parts[..count], in_order);

    // A row's id goes on before the count, its last change after it.
    let marked: Vec<_> = parts.iter().map(with_id).collect();
    let next = |count: usize| Some(offset + count).filter(|next| *next < total);
    let age = age_bytes(&collection);
    let fitting = fill
        .fitting(budget, |count| {
            let rows = marked[..count].iter().cloned().map(J::Obj).collect();
            page::mcp_bytes(&envelope.reply(&collection.snapshot, rows, sources(count), total, next(count))) + count * age
        })
        // A row larger than a page is cut into fragments.
        .ok_or(Reason::PageUnported)?;
    let mut rows = Vec::with_capacity(fitting);
    for (part, mut row) in parts.iter().zip(marked).take(fitting) {
        query.mark(&collection, part, &mut row)?;
        rows.push(J::Obj(row));
    }
    let reply = envelope.reply(&collection.snapshot, rows, sources(fitting), total, next(fitting));
    Ok((reply, records_of(&collection, &parts[..fitting])))
}

/// `collection_refs.mark_rows`: a row with its id.
fn with_id(part: &Shown) -> Vec<(String, J)> {
    let mut row = part.row.clone();
    let text = |name| match row.iter().find(|(key, _)| key == name) {
        Some((_, J::Str(text))) => text.as_str(),
        _ => unreachable!("each row carries its key and its version"),
    };
    let id = read::part_id(text(RECORD_ID), text(ITEM_VERSION));
    // `page_ids.ROW_ID_SLOTS`; a row that holds both names gets no id.
    let free = ["id", "row_id"].into_iter().find(|slot| row.iter().all(|(key, _)| key != slot));
    if let Some(free) = free {
        row.insert(0, (free.to_owned(), J::Str(id)));  // before the key, which no edit takes
    }
    row
}

/// The sources of the rows that a reply shows, beside the manifest: in the order of the rows, or `in_order` of the
/// collection.
fn sources_of(collection: &Collection, parts: &[Shown], in_order: bool) -> Vec<J> {
    match collection.kept {
        Kept::Summary => Vec::new(),
        Kept::Files => {
            let mut files: Vec<_> = parts.iter().map(|part| &part.source).collect();
            if in_order {
                files.sort_unstable();
            }
            files.into_iter().map(|(path, version)| source(path, version)).collect()
        }
        Kept::Log { .. } => {
            (!parts.is_empty()).then(|| source(&collection.source, &collection.snapshot)).into_iter().collect()
        }
    }
}

/// What the door decides the release of: the collection, and each row that the reply shows.
fn records_of(collection: &Collection, parts: &[Shown]) -> Vec<Record> {
    let record = |path: &str, unit: &str, revision| Record {
        path: path.to_owned(),
        unit: unit.to_owned(),
        revision,
        fragment: String::new(),
        whole: false,
    };
    let rows = parts.iter().filter_map(|part| match part.row.iter().find(|(name, _)| name == RECORD_ID) {
        Some((_, J::Str(key))) => Some(record(&part.source.0, key, part.row_version)),
        _ => None,
    });
    [record(&collection.path, &collection.id, collection.revision)].into_iter().chain(rows).collect()
}

#[cfg(test)]
mod tests {
    use std::time::{Duration, Instant};

    use super::*;

    /// Catches a manifest whose header is read to its end after the deadline, or is then refused for its shape.
    #[test]
    fn a_manifest_is_read_only_while_there_is_time() {
        let manifest = "---\ntitle: Tides\nstorage:\n  insertion: newest-first\n---\n";
        let asked = |control: &Control, key| {
            header_text(manifest, key, control).ok_or_else(|| control.refusal(Reason::CollectionShape))
        };
        let late = Control::until(Instant::now());
        assert_eq!(asked(&late, "title"), Err(Reason::Deadline));
        let live = Control::until(Instant::now() + Duration::from_secs(60));
        assert_eq!(asked(&live, "title"), Ok("Tides".into()));
        assert_eq!(asked(&live, "storage"), Err(Reason::CollectionShape));
    }

    /// Catches a list of columns that stops one name early or late, or counts what it left out wrongly.
    #[test]
    fn the_columns_of_a_collection_are_listed_as_far_as_the_budget_goes() {
        assert_eq!(listed_within(&["berth", "vessel"]).as_deref(), Some("berth, vessel"));
        let (half, rest) = ("a".repeat(LISTED_BUDGET / 2), "b".repeat(LISTED_BUDGET / 2 - 2));
        assert_eq!(listed_within(&[&half, &rest]), Some(format!("{half}, {rest}")));
        assert_eq!(listed_within(&[&half, &rest, "c", "d"]), Some(format!("{half}, {rest} and 2 more")));
        assert_eq!(listed_within(&[&half, &format!("{rest}b"), "c"]), Some(format!("{half} and 2 more")));
        assert_eq!(listed_within(&[&"a".repeat(LISTED_BUDGET + 1), "b"]), None);
    }
}
