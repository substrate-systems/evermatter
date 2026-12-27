//! `query_dataset`: rows, one aggregate or the profile of one CSV, TSV or JSON file, for the vault's owner. Python's path
//! is `commands.op_query_dataset` -> `op_query_data` -> `query_data.query_data` -> `evaluate_rows`.
//!
//! Every reply that Python words as an error is refused, and so is a file or a value that this port does not hold
//! exactly as Python does. For the unrestricted owner of a vault without a policy, a tombstone or a hidden folder,
//! `_authorize_dataset_path` and `egress.annotate_dataset` change nothing.

mod csv;
mod profile;
mod reduce;
pub(crate) mod rows;
mod source;

use std::collections::{BTreeSet, HashSet};
use std::path::Path;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Map, Value};

use crate::browse;
use crate::filters::Op;
use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status};
use crate::read;
use crate::sha256;
use crate::store::{Window, STORE_FILE};

use rows::{Row, Table};

/// `read_engine_dataset_state.dataset_frame_state`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    /// The vault binds no store of originals, so the bytes of a dataset are in the file at its path.
    local: bool,
    hosted: bool,
    paths: source::Paths,
    limits: Limits,
    /// The keys under which an object holds its records, in the order in which they are tried.
    record_keys: Vec<String>,
    /// The column that date bounds and `latest` read when the call names none and the columns hold it.
    date_column: String,
    operators: BTreeSet<String>,
    default_operator: Op,
    patterns: Patterns,
    compensated: bool,
    /// The key by which the page beside a file binds it to a container, which then decides whether it is shown.
    claim: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    file_bytes: usize,
    parsed_rows: usize,
    response_bytes: usize,
    default_rows: usize,
    max_rows: usize,
    inference_rows: usize,
    max_distinct: usize,
    field_chars: usize,
}

/// The patterns by which Python reads a number or a date out of a text. `filters` and `profile` have them as code.
#[derive(Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
struct Patterns {
    date_like: String,
    number_prefix: String,
    leading_number: String,
    uuid: String,
}

impl Patterns {
    fn ported(&self) -> bool {
        self.date_like == r"\d{1,4}[-/]\d"
            && self.number_prefix == r"^[<>≤≥=~\s]+"
            && self.leading_number == r"[+-]?\d+(?:[.,]\d+)?"
            && self.uuid == r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
    }
}

/// The arguments of the call. An empty text is one that was not given, as Python reads each of them.
struct Args {
    path: String,
    record_path: Option<String>,
    filters: Vec<Value>,
    columns: Vec<String>,
    sort_by: Option<String>,
    descending: bool,
    limit: Option<i64>,
    offset: i64,
    aggregate: Option<String>,
    date_from: Option<String>,
    date_to: Option<String>,
    date_column: Option<String>,
}

/// More columns, filters and listed values than this in one call are left to Python: all of them are read before the
/// first look at the clock.
const MOST_GIVEN: usize = 100_000;

impl Args {
    /// How many columns, filters and values of filters the call names.
    fn given(&self) -> usize {
        let listed = |filter: &Value| 1 + filter.get("value").and_then(Value::as_array).map_or(0, Vec::len);
        self.columns.len() + self.filters.iter().map(listed).sum::<usize>()
    }

    fn read(given: &Value) -> Option<Args> {
        const NAMES: [&str; 12] = [
            "path", "record_path", "filters", "columns", "sort_by", "descending", "limit", "offset", "aggregate",
            "date_from", "date_to", "date_column",
        ];
        let given = given.as_object()?;
        if !given.keys().all(|name| NAMES.contains(&name.as_str())) {
            return None;
        }
        let list = |name: &str| match given.get(name) {
            None | Some(Value::Null) => Some(Vec::new()),
            Some(Value::Array(items)) => Some(items.clone()),
            Some(_) => None,
        };
        Some(Args {
            path: text(given, "path")??,
            record_path: text(given, "record_path")?,
            filters: list("filters")?,
            columns: list("columns")?.iter().map(|name| name.as_str().map(str::to_owned)).collect::<Option<_>>()?,
            sort_by: text(given, "sort_by")?,
            descending: given.get("descending").map_or(Some(false), Value::as_bool)?,
            limit: match given.get("limit") {
                None | Some(Value::Null) => None,
                Some(limit) => Some(limit.as_i64()?),
            },
            offset: given.get("offset").map_or(Some(0), Value::as_i64)?,
            aggregate: text(given, "aggregate")?,
            date_from: text(given, "date_from")?,
            date_to: text(given, "date_to")?,
            date_column: text(given, "date_column")?,
        })
    }
}

fn text(given: &Map<String, Value>, name: &str) -> Option<Option<String>> {
    match given.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(text)) => Some((!text.is_empty()).then(|| text.clone())),
        Some(_) => None,
    }
}

pub struct Admitted {
    state: State,
    args: Args,
    vault: read::Vault,
    suffix: source::Suffix,
}

/// The decisions that read neither the store nor the file.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &["mcp"])?;
    let state: State = request
        .state
        .get("dataset")
        .cloned()
        .and_then(|value| serde_json::from_value(value).ok())
        .ok_or(Reason::BadFrame)?;
    let vault = &read.vault;
    if !vault.store_mode {
        return Err(Reason::FileMode);
    }
    if !vault.held_fs {
        return Err(Reason::HeldFs);
    }
    // The closed values of `kbdir.Layout`; a vault with unmanaged entries has neither.
    if !matches!(vault.layout.as_str(), "nested" | "root") || vault.custody || !state.local || state.hosted {
        return Err(Reason::VaultLayout);
    }
    const OPERATORS: usize = 13;
    let known = |name: &String| serde_json::from_value::<Op>(Value::String(name.clone())).is_ok();
    if !state.patterns.ported() || state.operators.len() != OPERATORS || !state.operators.iter().all(known) {
        return Err(Reason::RegistrySkew);
    }
    let args = Args::read(&request.args).filter(|args| args.given() <= MOST_GIVEN).ok_or(Reason::ArgsUnported)?;
    let suffix = source::admit(&args.path, &vault.managed_prefix, &state.paths)?;
    read::governance_inert(vault)?;
    Ok(Admitted { state, args, vault: read.vault, suffix })
}

/// The page beside the file binds it to no container (`document_containers.parent_binding_for_path`). A page that the
/// store does not hold is left to Python.
fn unbound(admitted: &Admitted, window: &mut Window) -> Result<(), Reason> {
    let page = format!("{}.md", admitted.args.path);
    let control = window.control();
    let body: Option<Vec<u8>> = window
        .read(Path::new(STORE_FILE))?
        .query_row("SELECT body FROM store_pages WHERE path = ?", [&page], |row| row.get(0))
        .optional()
        .map_err(|_| control.stop_reason().unwrap_or(Reason::StoreError))?;
    match body {
        Some(body) => browse::unclaimed(&body, &admitted.state.claim),
        None if read::present(&Path::new(&admitted.vault.root).join(page))? => Err(Reason::Governance),
        None => Ok(()),
    }
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { state, args, vault, suffix } = admitted;
    let bytes = source::read(&vault.root, &args.path, state.limits.file_bytes)?;
    unbound(admitted, window)?;
    window.check()?;
    let reply = answer(state, args, *suffix, &bytes, window)?;
    window.check()?;
    // A tombstone or a policy that landed while the file was read would decide it anew.
    read::governance_inert(vault)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        // The door releases a dataset at the full level or not at all.
        records: vec![Record {
            path: args.path.clone(),
            unit: args.path.clone(),
            revision: window.commit_seq.unwrap_or_default(),
            fragment: String::new(),
            whole: true,
        }],
        intents: Vec::new(),
        revision: window.commit_seq,
        timings: Default::default(),
    })
}

/// The file whose rows answer, and what every reply says of them.
struct Answer<'a> {
    path: &'a str,
    table: Table,
    total_matched: usize,
    /// None once the reply has no room for it.
    provenance: Option<Vec<(String, J)>>,
    /// The bytes that the provenance takes in the reply, before the numbers of the rows.
    overhead: usize,
    truncated: bool,
}

const NO_PROVENANCE: &str = "provenance unavailable: source descriptor exceeds response size cap";

/// `load_rows_bytes`, then `evaluate_rows`.
fn answer(state: &State, args: &Args, suffix: source::Suffix, bytes: &[u8], window: &Window) -> Result<J, Reason> {
    let limits = &state.limits;
    let mut table = match suffix {
        source::Suffix::Json => rows::json(bytes, args.record_path.as_deref(), state)?,
        source::Suffix::Csv => csv::read(bytes, ',', limits)?,
        source::Suffix::Tsv => csv::read(bytes, '\t', limits)?,
    };
    window.check()?;
    if table.columns.is_empty() {
        table.columns = rows::infer(&table.rows, limits.inference_rows);
    }
    let held = table.columns.iter().flatten().any(|name| *name == state.date_column);
    let date_column = args.date_column.clone().or(held.then(|| state.date_column.clone()));
    if (args.date_from.is_some() || args.date_to.is_some()) && date_column.is_none() {
        table.warnings.push("date_from/date_to ignored: no date column found (pass date_column=)".into());
    }
    let filters = rows::filters_of(args, date_column.as_deref(), state.default_operator)?;
    let all = std::mem::take(&mut table.rows);
    let total_rows = all.len();
    let matched = rows::select(&all, &filters, window)?;

    let mut provenance = vec![
        ("sha256".to_owned(), J::Str(sha256::hex_digest(bytes))),
        ("size".to_owned(), count(bytes.len())),
        ("record_kind".to_owned(), J::str(table.kind)),
        ("record_path".to_owned(), table.record_path.as_deref().map_or(J::Null, J::str)),
    ];
    let answers = if args.aggregate.is_some() { "aggregate" } else { "rows" };
    if args.aggregate.is_none() {
        provenance.push(("row_indices".to_owned(), J::Arr(Vec::new())));
    }
    let described = J::obj([("provenance", J::Obj(provenance.clone())), (answers, J::Arr(Vec::new()))]);
    let mut answer = Answer {
        path: &args.path,
        total_matched: matched.len(),
        overhead: rows::size(&described) - 2,
        provenance: Some(provenance),
        truncated: false,
        table,
    };
    if answer.overhead + 2 > limits.response_bytes {
        answer.undescribed();
        answer.overhead = 0;
    }
    if let Some(asked) = &args.aggregate {
        let matched: Vec<&Row> = matched.into_iter().map(|(_, row)| row).collect();
        let value = if reduce::strip(asked) == reduce::PROFILE {
            profile::payload(&matched, &answer.table, &args.path, state, window)?
        } else {
            reduce::aggregate(&matched, asked, date_column.as_deref(), state, window)?
        };
        return answer.aggregate(value, total_rows, limits);
    }
    let matched = match &args.sort_by {
        Some(column) => rows::order(matched, column, args.descending)?,
        None => matched,
    };
    window.check()?;
    let limit = match args.limit {
        Some(limit @ 1..) => usize::try_from(limit).unwrap_or(usize::MAX).min(limits.max_rows),
        _ => limits.default_rows,
    };
    let offset = usize::try_from(args.offset).unwrap_or(0);
    let page = matched.get(offset..).unwrap_or_default();
    let page = &page[..page.len().min(limit)];
    answer.page(page, offset, &args.columns, total_rows, limits, window)
}

fn count(count: usize) -> J {
    J::Int(count as i64)
}

impl Answer<'_> {
    fn undescribed(&mut self) {
        self.provenance = None;
        self.truncated = true;
        self.table.warnings.push(NO_PROVENANCE.into());
    }

    /// `present_rows`.
    fn page(
        mut self, page: &[(usize, &Row)], offset: usize, columns: &[String], total_rows: usize, limits: &Limits,
        window: &Window,
    ) -> Result<J, Reason> {
        self.truncated |= offset.saturating_add(page.len()) < self.total_matched;
        let mut named = HashSet::new();
        let once: Vec<&String> = columns.iter().filter(|name| named.insert(*name)).collect();
        let shown = |row: &Row| if once.is_empty() { row.shown() } else { rows::projected(row, &once, window) };
        if !columns.is_empty() {
            self.table.columns = columns.iter().cloned().map(Some).collect();
        }
        // Each row is made when its turn comes: the reply has room for few rows with long names.
        let page = page.iter().map(|(at, row)| Ok::<_, Reason>((*at, shown(row)?)));
        let numbered = self.provenance.is_some();
        let (kept, cut) = rows::bounded(page, self.overhead, numbered, limits.response_bytes)?;
        let (places, kept): (Vec<J>, Vec<J>) = kept.into_iter().map(|(at, row)| (count(at), row)).unzip();
        if let Some((_, numbers)) = self.provenance.as_mut().and_then(|described| described.last_mut()) {
            *numbers = J::Arr(places);
        }
        if cut {
            self.truncated = true;
            self.table.warnings.push("response size cap truncated returned rows".into());
        }
        self.reply(total_rows, kept, J::Null)
    }

    /// `present_aggregate`.
    fn aggregate(mut self, value: J, total_rows: usize, limits: &Limits) -> Result<J, Reason> {
        if !sendable(&value) {
            return Err(Reason::PageUnported);
        }
        let whole = rows::size(&value);
        let too_large = || {
            J::obj([("truncated", J::Bool(true)), ("reason", J::str("aggregate exceeds response size cap"))])
        };
        let mut cut = whole + self.overhead > limits.response_bytes;
        let shown = if cut { rows::size(&too_large()) } else { whole };
        if self.overhead + shown > limits.response_bytes {
            self.undescribed();
            cut = whole > limits.response_bytes;
        }
        if cut {
            self.truncated = true;
            self.table.warnings.push("response size cap truncated aggregate".into());
        }
        self.reply(total_rows, Vec::new(), if cut { too_large() } else { value })
    }

    /// `QueryDataResult.as_dict`.
    fn reply(self, total_rows: usize, rows: Vec<J>, aggregate: J) -> Result<J, Reason> {
        let columns = self.table.columns.into_iter().map(|name| name.map_or(J::Null, J::Str)).collect();
        let mut reply = vec![
            ("path", J::str(self.path)),
            ("format", J::str(self.table.format)),
            ("total_rows", count(total_rows)),
            ("total_matched", count(self.total_matched)),
            ("returned", count(rows.len())),
            ("columns", J::Arr(columns)),
            ("rows", J::Arr(rows)),
            ("aggregate", aggregate),
            ("truncated", J::Bool(self.truncated)),
            ("warnings", J::Arr(self.table.warnings.into_iter().map(J::Str).collect())),
        ];
        reply.extend(self.provenance.map(|described| ("provenance", J::Obj(described))));
        let reply = J::obj(reply);
        if sendable(&reply) { Ok(reply) } else { Err(Reason::PageUnported) }
    }
}

/// A reply holds no whole number past 64 bits and no float that JSON has no text for.
fn sendable(value: &J) -> bool {
    match value {
        J::Big(_) => false,
        J::Float(value) => value.is_finite(),
        J::Arr(items) => items.iter().all(sendable),
        J::Obj(entries) => entries.iter().all(|(_, value)| sendable(value)),
        J::Null | J::Bool(_) | J::Int(_) | J::Str(_) => true,
    }
}
