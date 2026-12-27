//! `query_records` with one SELECT of the caller over the collections that it names. Python's path is
//! `query_engine.governed_sql.run`. The engine finds the collections, copies what the statement reads and words the
//! reply; `sandbox` compiles and runs the statement in a process of its own.
//!
//! Python writes each copy to a file, and keeps it for the next call. The engine sends its process the few columns that
//! the statement reads, which is faster than either, so its reply names no source as `cached`.

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::{json, Value};

use super::{header_text, units_of, visible, Collection, Kept, Kind, Name, Query, Spec};
use crate::calendar::{Day, MICROSECONDS_PER_DAY};
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::sandbox::{Ask, Compiled, Run, Sandbox, Start, Told};
use crate::{calendar, fold};

/// The rows of a copy that go to the process in one line.
const BATCH: usize = 256;

/// `state.records.sql`, from the constants and the functions that `governed_sql` reads. None where Python answers no
/// statement.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Policy {
    /// `QueryLimits.bounds()` of each execution profile, as the JSON text that the reply shows.
    bounds: BTreeMap<String, String>,
    /// `sql_policy.available_functions()` and `TABLE_FUNCTIONS`.
    functions: Vec<String>,
    table_functions: Vec<String>,
    /// `sql_policy.DISCOVERY_LIMITS` and `SANDBOX_LIMITS`.
    discovery_limits: Vec<(i32, i32)>,
    run_limits: Vec<(i32, i32)>,
    /// `sql_policy.STATEMENT_BYTES` and `validation.LIMITS["query_bytes"]`.
    statement_bytes: usize,
    query_bytes: usize,
    /// `governed_sql.ROW_CAP`, `_RESULT_RESERVE`, `LINKS_WITHOUT_PAGE_MAX_BYTES` and `MAX_RESULT_BYTES`.
    max_rows: usize,
    reserve: usize,
    links_note: usize,
    result_bytes: usize,
    /// `capability.records_summary_enabled`: this release answers from collections that keep no file for a row.
    summaries: bool,
    /// The release of SQLite that Python runs a statement with.
    sqlite: String,
    /// The answer is only compared with Python's, so another release of SQLite may plan it.
    compared: bool,
}

/// One statement and the profile that bounds it.
pub(super) struct Wanted {
    sql: String,
    profile: String,
    bounds: J,
}

/// The request of `query`, as `validation.normalize_sql` takes it, or none for one that the port does not serve.
pub(super) fn wanted(asked: &Value, policy: &Policy) -> Option<Wanted> {
    let members = asked.as_object()?;
    let text = |name: &str, default: &str| match members.get(name) {
        None => Some(default.to_owned()),
        Some(value) => value.as_str().map(str::to_owned),
    };
    let (sql, profile) = (members.get("sql")?.as_str()?, text("execution_profile", "interactive")?);
    let known = members.keys().all(|name| ["version", "sql", "mode", "execution_profile"].contains(&name.as_str()));
    let served = known
        && members.get("version") == Some(&json!(1))
        && text("mode", "execute")? == "execute"
        && !sql.trim_matches(fold::is_space).is_empty()
        && !sql.contains('\0')
        && sql.len() <= policy.statement_bytes
        && asked.to_string().len() <= policy.query_bytes;
    let bounds = J::from_compact(policy.bounds.get(&profile)?)?;
    served.then(|| Wanted { sql: sql.to_owned(), profile, bounds })
}

/// Where a column takes its values from.
#[derive(Clone, PartialEq, Eq)]
enum Origin {
    Key,
    /// The field of the same name.
    Field,
    /// The local day of the instant in this field, whose UTC offset another field can hold.
    Day { instant: String, offset: Option<String> },
    /// The row that a reference names, which the port does not look up.
    Target,
}

/// One column that a statement can name (`governed_sql._columns`).
struct Column {
    name: String,
    from: Origin,
    kind: &'static str,
    unit: Option<String>,
}

/// A collection that the statement names.
struct Relation {
    collection: Collection,
    columns: Vec<Column>,
    /// The names that the statement reads it by, in the order of its reads.
    names: Vec<String>,
    /// Whether the statement reads each column.
    read: Vec<bool>,
}

impl Relation {
    fn read(&self) -> impl Iterator<Item = &Column> {
        self.columns.iter().zip(&self.read).filter(|(_, read)| **read).map(|(column, _)| column)
    }

    /// Whether the statement reads a column that shows links.
    fn links(&self) -> bool {
        let shows = |column: &Column| {
            column.from == Origin::Field && self.collection.field(&column.name).is_some_and(Spec::links)
        };
        self.read().any(shows)
    }

    /// Whether Python keeps the copy of these columns for the next statement (`sql_copy.Column.cacheable`).
    fn kept(&self) -> bool {
        !self.links() && self.read().all(|column| matches!(column.from, Origin::Key | Origin::Field))
    }
}

impl Kind {
    fn token(self) -> &'static str {
        match self {
            Kind::String => "string",
            Kind::Integer => "integer",
            Kind::Number => "number",
            Kind::Boolean => "boolean",
            Kind::Date => "date",
            Kind::Datetime => "datetime",
            Kind::Enum => "enum",
            Kind::Link => "link",
            Kind::Array => "array",
            Kind::Object => "object",
        }
    }
}

/// The columns of a collection that is released whole, or none where two names differ in their case alone.
fn columns(collection: &Collection) -> Option<Vec<Column>> {
    let plain = |name: &str, from, kind| Column { name: name.to_owned(), from, kind, unit: None };
    let mut columns = vec![plain("item_key", Origin::Key, "item_key")];
    for (name, spec) in &collection.fields {
        columns.push(Column { name: name.clone(), from: Origin::Field, kind: spec.kind.token(), unit: spec.unit.clone() });
        if spec.references.is_some() {
            columns.push(plain(&format!("{name}__ref"), Origin::Target, "item_key"));
        }
        if spec.kind == Kind::Datetime {
            let day = Origin::Day { instant: name.clone(), offset: spec.offset.clone() };
            columns.push(plain(&format!("{name}__day"), day, "date"));
        }
    }
    let mut folded = columns.iter().map(|column| fold::casefold(&column.name)).collect::<Option<Vec<_>>>()?;
    folded.sort_unstable();
    let distinct = folded.windows(2).all(|pair| pair[0] != pair[1]) && folded.iter().all(|name| !name.contains('\0'));
    distinct.then_some(columns)
}

/// What the statement can read: each collection that it names, and the tables that stand for it.
#[derive(Default)]
struct Catalogue {
    relations: Vec<Relation>,
    /// Each table's name with the place of its collection.
    tables: Vec<(String, usize)>,
    /// The type and the unit that a declared column type stands for, by its number.
    types: Vec<(&'static str, Option<String>)>,
    /// The folded title, the title and the id of every collection of the store, once a statement names one by title.
    titles: Option<Vec<(String, String, String)>>,
}

/// The declared type of a column. It keeps each value as it is given, as a column without a type does.
const DECLARED: &str = "BLOB_";

impl Catalogue {
    /// The table that `name` stands for (`governed_sql.Catalogue.add`).
    fn add(&mut self, query: &Query, policy: &Policy, name: &str) -> Result<Ask, Reason> {
        // Each of these spells a saved view, a table with the rows' texts, or a schema.
        let other = |folded: &String| {
            folded.contains('@') || folded.ends_with(":text") || ["main.", "sqlite_"].iter().any(|start| folded.starts_with(start))
        };
        let folded = fold::casefold(name).filter(|folded| !other(folded));
        let folded = folded.ok_or(Reason::StatementRefused)?;
        let (id, table) = match folded.strip_prefix("ref:") {
            Some(id) => (id.to_owned(), folded.clone()),
            None => self.titled(query, &folded)?,
        };
        // SQLite does not find the table that stands for this name, for it folds ASCII letters alone.
        if self.tables.iter().any(|(known, _)| *known == table) {
            return Err(Reason::StatementRefused);
        }
        let at = match self.relations.iter().position(|relation| relation.collection.id == id) {
            Some(at) => at,
            None => {
                let collection = query.collection(&Name::Id(id))?;
                if !query.released_whole(&collection)? {
                    return Err(Reason::Governance);
                }
                if collection.kept == Kept::Summary && !policy.summaries {
                    return Err(Reason::Surface);
                }
                let columns = columns(&collection).ok_or(Reason::CollectionShape)?;
                let read = vec![false; columns.len()];
                self.relations.push(Relation { collection, columns, names: Vec::new(), read });
                self.relations.len() - 1
            }
        };
        let mut declared = Vec::new();
        for column in &self.relations[at].columns {
            let kind = (column.kind, column.unit.clone());
            let number = self.types.iter().position(|known| *known == kind).unwrap_or_else(|| {
                self.types.push(kind);
                self.types.len() - 1
            });
            declared.push((column.name.clone(), format!("{DECLARED}{number}")));
        }
        self.tables.push((table.clone(), at));
        Ok(Ask::Table { names: vec![table], columns: declared, unread: false })
    }

    /// The id and the title of the one collection that carries a title, whatever its type.
    fn titled(&mut self, query: &Query, folded: &str) -> Result<(String, String), Reason> {
        if self.titles.is_none() {
            self.titles = Some(titles(query)?);
        }
        let mut found = self.titles.iter().flatten().filter(|(title, ..)| title == folded);
        match (found.next(), found.next()) {
            (Some((_, title, id)), None) => Ok((id.clone(), title.clone())),
            _ => Err(Reason::NameUnresolved),
        }
    }

    /// Note what the statement reads, and return the places of its collections in the order of the reads.
    fn read(&mut self, reads: &[(String, String)]) -> Result<Vec<usize>, Reason> {
        let mut order = Vec::new();
        for (table, column) in reads {
            let (_, at) = self.tables.iter().find(|(name, _)| name == table).ok_or(Reason::Sandbox)?;
            if !order.contains(at) {
                order.push(*at);
            }
            let relation = &mut self.relations[*at];
            if !relation.names.contains(table) {
                relation.names.push(table.clone());
            }
            if let Some(place) = relation.columns.iter().position(|own| own.name == *column) {
                if relation.columns[place].from == Origin::Target {
                    return Err(Reason::StatementColumn);
                }
                relation.read[place] = true;
            }
        }
        Ok(order)
    }
}

fn titles(query: &Query) -> Result<Vec<(String, String, String)>, Reason> {
    let failed = |error| query.failed(error);
    let mut statement = query
        .conn
        .prepare(
            "SELECT c.collection_id,m.manifest_text FROM collections c JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version",
        )
        .map_err(failed)?;
    let mut rows = statement.query([]).map_err(failed)?;
    let mut titles = Vec::new();
    while let Some(row) = rows.next().map_err(failed)? {
        let manifest = row.get_ref(1).map_err(failed)?.as_str().map_err(|_| Reason::NameUnresolved)?;
        let title = header_text(manifest, "title", query.control)
            .and_then(|title| Some((fold::casefold(&title)?, title)))
            .ok_or_else(|| query.control.refusal(Reason::NameUnresolved))?;
        titles.push((title.0, title.1, row.get(0).map_err(failed)?));
    }
    Ok(titles)
}

/// The SQLite value of a stored one by its field's type (`sql_copy.converter`), or none where SQLite has no such value.
fn converted(kind: Kind, value: J) -> Option<J> {
    match (kind, value) {
        (Kind::Integer | Kind::Number | Kind::Enum, J::Int(value)) => Some(J::Int(value)),
        (Kind::Integer | Kind::Number | Kind::Enum, J::Float(value)) => value.is_finite().then_some(J::Float(value)),
        (Kind::Boolean | Kind::Enum, J::Bool(value)) => Some(J::Int(value.into())),
        (Kind::String | Kind::Date | Kind::Enum | Kind::Link, J::Str(text)) => Some(J::Str(text)),
        (Kind::Datetime, J::Str(text)) => utc_text(&text).map(J::Str),
        (Kind::Link | Kind::Array | Kind::Object, value) => Some(J::Str(value.canonical())),
        _ => None,
    }
}

/// `native_temporal.utc_text`: an instant in a fixed width, so that its text sorts as the instants do.
fn utc_text(text: &str) -> Option<String> {
    let coordinate = calendar::instant(text)?;
    let day = Day::from_ordinal(coordinate / MICROSECONDS_PER_DAY + 1)?.iso();
    let (seconds, micros) = (coordinate % MICROSECONDS_PER_DAY / 1_000_000, coordinate % 1_000_000);
    Some(format!("{day}T{:02}:{:02}:{:02}.{micros:06}Z", seconds / 3600, seconds / 60 % 60, seconds % 60))
}

/// The day of an instant where it was written, or none where nothing says so (`buckets.Basis.locate`). `declared` is the
/// value of the field that holds its offset, or none where the collection has no such field. The outer none is a day
/// that lies outside of the calendar, which Python refuses.
fn local_day(text: &str, declared: Option<&J>) -> Option<Option<String>> {
    let Some(coordinate) = calendar::instant(text) else { return Some(None) };
    // A `Z` is no offset of a place, and RFC 3339 writes one that nobody knows as `-00:00`.
    let supplied = |text: &str| if matches!(text, "Z" | "-00:00") { None } else { calendar::offset_minutes(text) };
    let own = if text.ends_with('Z') { Some(0) } else { supplied(&text[text.len() - 6..]) };
    let minutes = match declared {
        Some(J::Null) if text.ends_with('Z') => None,
        None | Some(J::Null) => own,
        Some(J::Str(offset)) => supplied(offset),
        Some(_) => None,
    };
    let Some(minutes) = minutes else { return Some(None) };
    if Some(minutes) == own {
        return Some(Some(text[..10].to_owned()));
    }
    let shifted = coordinate + minutes * 60_000_000;
    let day = Day::from_ordinal(shifted.div_euclid(MICROSECONDS_PER_DAY) + 1)?;
    Some(Some(day.iso()))
}

/// A column that the copy fills, with the place of each stored value that it needs.
enum Cell<'a> {
    Key,
    Field(usize, &'a Spec),
    Day(usize, Option<usize>),
}

/// The stored fields that the columns need, each once, and how each column takes its values from them.
fn needed<'a>(collection: &'a Collection, read: &[&'a Column]) -> Result<(Vec<&'a str>, Vec<Cell<'a>>), Reason> {
    let mut fields: Vec<&str> = Vec::new();
    let mut place = |name: &'a str| {
        fields.iter().position(|field| *field == name).unwrap_or_else(|| {
            fields.push(name);
            fields.len() - 1
        })
    };
    let cell = |column: &&'a Column| match &column.from {
        Origin::Key => Ok(Cell::Key),
        Origin::Field => {
            Ok(Cell::Field(place(&column.name), collection.field(&column.name).ok_or(Reason::CollectionShape)?))
        }
        Origin::Day { instant, offset } => Ok(Cell::Day(place(instant), offset.as_deref().map(&mut place))),
        Origin::Target => Err(Reason::StatementColumn),
    };
    let cells: Vec<Cell> = read.iter().map(cell).collect::<Result<_, Reason>>()?;
    Ok((fields, cells))
}

/// Send the process what the statement reads of one collection, and return how many rows it holds and, for each column
/// that the statement reads, how many values SQLite cannot hold (`sql_copy.copy`).
fn copy(query: &Query, sandbox: &mut Sandbox, relation: &Relation, most: usize) -> Result<(usize, Vec<i64>), Reason> {
    let collection = &relation.collection;
    let read: Vec<&Column> = relation.read().collect();
    // A statement that only counts rows still needs a table with a column.
    let named = if read.is_empty() { &relation.columns[..1] } else { &[] };
    let columns = read.iter().copied().chain(named).map(|column| (column.name.clone(), String::new())).collect();
    sandbox.send(&Ask::Table { names: relation.names.clone(), columns, unread: read.is_empty() })?;

    let (fields, wanted) = needed(collection, &read)?;
    let stored = &collection.stored;
    let mut statement = query
        .conn
        .prepare(&format!(
            "SELECT i.row_id,i.item_key,{},i.view_path,i.created_txn,{} FROM {} \
             WHERE i.collection_id=? ORDER BY i.item_key",
            stored.current(),
            stored.columns(&fields),
            stored.join()
        ))
        .map_err(|error| query.failed(error))?;
    let mut rows = statement.query([&collection.id]).map_err(|error| query.failed(error))?;
    let (mut count, mut inexact, mut batch) = (0, vec![0; read.len()], Vec::new());
    while let Some(row) = rows.next().map_err(|error| query.failed(error))? {
        if query.control.late() {
            return Err(Reason::Deadline);
        }
        count += 1;
        if count > most {
            return Err(Reason::StatementRefused);
        }
        let (row_id, key) = query.header(row)?;
        query.place(collection, row, key, row_id)?;
        let cells = stored
            .cells(row, 5, &fields, query.state.limits.max_row_bytes)
            .map_err(|fault| query.fault(fault))?;
        let mut held = Vec::with_capacity(fields.len());
        for (at, name) in fields.iter().enumerate() {
            held.push(cells.value(query.conn, &query.memo, row, at, name).map_err(|fault| query.fault(fault))?);
        }
        let mut values = Vec::with_capacity(read.len().max(1));
        for (cell, inexact) in wanted.iter().zip(&mut inexact) {
            values.push(match *cell {
                Cell::Key => J::str(key),
                Cell::Day(instant, offset) => match &held[instant] {
                    J::Str(text) => local_day(text, offset.map(|at| &held[at]))
                        .ok_or(Reason::StatementRefused)?
                        .map_or(J::Null, J::Str),
                    _ => J::Null,
                },
                Cell::Field(at, spec) => {
                    let value = held[at].clone();
                    // Python leaves a list that shows no link out of the row.
                    let shown = if spec.links() { visible(value, Some(spec), &query.links) } else { Some(value) };
                    match shown {
                        None | Some(J::Null) => J::Null,
                        Some(value) => converted(spec.kind, value).unwrap_or_else(|| {
                            *inexact += 1;
                            J::Null
                        }),
                    }
                }
            });
        }
        if read.is_empty() {
            values.push(J::Null);
        }
        batch.push(values);
        if batch.len() == BATCH {
            sandbox.send(&Ask::Rows(std::mem::take(&mut batch)))?;
        }
    }
    sandbox.send(&Ask::Rows(batch))?;
    Ok((count, inexact))
}

/// `governed_sql._measured_members`: the units of the columns by their names. A name that two columns with different
/// units share has none.
fn units<'a>(
    query: &Query, names: impl ExactSizeIterator<Item = &'a str>, measured: &'a [Option<String>],
) -> Vec<(&'static str, J)> {
    if names.len() != measured.len() {
        return Vec::new();
    }
    let mut declared: Vec<(&str, Option<&str>)> = Vec::new();
    for (name, unit) in names.zip(measured) {
        match declared.iter_mut().find(|(known, _)| *known == name) {
            Some((_, known)) if *known != unit.as_deref() => *known = None,
            Some(_) => {}
            None => declared.push((name, unit.as_deref())),
        }
    }
    units_of(declared.into_iter().filter_map(|(name, unit)| Some((name, unit?))), &query.state.units)
}

fn sources(catalogue: &Catalogue, order: &[usize], copied: &[(usize, Vec<i64>)]) -> J {
    let source = |(at, (rows, inexact)): (&usize, &(usize, Vec<i64>))| {
        let relation = &catalogue.relations[*at];
        let names = relation.read().map(|column| J::str(column.name.as_str()));
        let counted = relation.read().zip(inexact).filter(|(column, _)| column.from == Origin::Field);
        J::obj([
            ("relation", J::str(relation.names[0].as_str())),
            ("ref", J::Str(format!("ref:{}", relation.collection.id))),
            ("columns", J::Arr(names.collect())),
            ("rows", J::Int(*rows as i64)),
            ("inexact", J::Obj(counted.map(|(column, count)| (column.name.clone(), J::Int(*count))).collect())),
            // The door serves the reply only when Python holds that copy now, and one byte more or less can cut a page.
            ("cached", J::Bool(relation.kept())),
        ])
    };
    J::Arr(order.iter().zip(copied).map(source).collect())
}

fn joined(parts: [Vec<(&'static str, J)>; 4]) -> J {
    J::obj(parts.into_iter().flatten())
}

pub(super) fn serve(query: &Query, policy: &Policy, wanted: &Wanted) -> Result<(J, Vec<Record>), Reason> {
    let bound = |name: &str| match wanted.bounds.get(name) {
        Some(J::Int(value)) => u64::try_from(*value).map_err(|_| Reason::BadFrame),
        _ => Err(Reason::BadFrame),
    };
    let start = Start {
        sql: wanted.sql.clone(),
        functions: policy.functions.clone(),
        table_functions: policy.table_functions.clone(),
        discovery_limits: policy.discovery_limits.clone(),
        run_limits: policy.run_limits.clone(),
        cpu_seconds: bound("timeout_ms")?.div_ceil(1000),
    };
    let mut sandbox = Sandbox::start(&start, query.control)?;
    let mut catalogue = Catalogue::default();
    let Compiled { reads, shape, compound, opened } = loop {
        match sandbox.told()? {
            Told::Missing(name) => {
                let table = catalogue.add(query, policy, &name)?;
                sandbox.send(&table)?;
            }
            Told::Compiled(compiled) => break compiled,
            Told::Answer { .. } => return Err(Reason::Sandbox),
        }
    };
    if opened > 1 && !policy.compared && policy.sqlite != rusqlite::version() {
        return Err(Reason::SqliteVersion);
    }
    let order = catalogue.read(&reads)?;

    // A column that computes anything declares no type.
    let declared = |token: &str| catalogue.types.get(token.strip_prefix(DECLARED)?.parse::<usize>().ok()?);
    let shape = shape.unwrap_or_default();
    let types = shape.iter().map(|(_, token)| declared(token).map_or("expression", |(kind, _)| *kind).to_owned());
    let measured: Vec<Option<String>> =
        shape.iter().map(|(_, token)| declared(token).filter(|_| !compound)?.1.clone()).collect();
    let types: Vec<String> = types.collect();

    let mut left = usize::try_from(bound("max_row_visits")?).map_err(|_| Reason::BadFrame)?;
    let mut copied = Vec::new();
    for at in &order {
        let part = copy(query, &mut sandbox, &catalogue.relations[*at], left)?;
        left -= part.0;
        copied.push(part);
    }
    let head = vec![
        ("mode", J::str("execute")),
        ("execution_profile", J::str(wanted.profile.as_str())),
        ("bounds", wanted.bounds.clone()),
    ];
    let sources = vec![("sources", sources(&catalogue, &order, &copied))];
    let widest = units(query, shape.iter().map(|(name, _)| name.as_str()), &measured);
    let beside = joined([head.clone(), widest, sources.clone(), Vec::new()]).spaced_bytes() + policy.reserve;
    sandbox.send(&Ask::Run(Run { types, beside, most_bytes: policy.result_bytes, most_rows: policy.max_rows }))?;
    let Told::Answer { columns, rows, has_more, used } = sandbox.told()? else { return Err(Reason::Sandbox) };
    // Python can note the links that name nothing, and keeps room for the note while it fills the page.
    let links = order.iter().any(|at| catalogue.relations[*at].links());
    if links && used + policy.links_note > policy.result_bytes {
        return Err(Reason::ProjectedLinks);
    }

    let J::Arr(named) = &columns else { return Err(Reason::Sandbox) };
    if links {
        query.proved(&rows)?;
        let holds = |column: &J| matches!(column.get("type"), Some(J::Str(kind)) if kind == "array" || kind == "object");
        let places: Vec<usize> = (0..named.len()).filter(|at| holds(&named[*at])).collect();
        for row in &rows {
            let J::Arr(cells) = row else { return Err(Reason::Sandbox) };
            for at in &places {
                if let Some(J::Str(text)) = cells.get(*at) {
                    query.proved([&serde_json::from_str::<J>(text).map_err(|_| Reason::ProjectedLinks)?])?;
                }
            }
        }
    }
    let names = named.iter().map(|column| match column.get("name") {
        Some(J::Str(name)) => name.as_str(),
        _ => "",
    });
    let units = units(query, names, &measured);
    let returned = J::Int(rows.len() as i64);
    let answer =
        vec![("columns", columns), ("rows", J::Arr(rows)), ("returned", returned), ("has_more", J::Bool(has_more))];
    let reply = joined([head, answer, units, sources]);
    if reply.spaced_bytes() > policy.result_bytes {
        return Err(Reason::StatementRefused);
    }
    let records = catalogue.relations.into_iter().map(|relation| Record {
        path: relation.collection.path,
        unit: relation.collection.id,
        revision: relation.collection.revision,
        fragment: String::new(),
        whole: false,
    });
    Ok((reply, records.collect()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_day_outside_of_the_calendar_is_left_to_python() {
        let east = J::str("+02:00");
        assert_eq!(local_day("9999-12-31T21:59:59Z", Some(&east)), Some(Some("9999-12-31".to_owned())));
        assert_eq!(local_day("9999-12-31T22:00:00Z", Some(&east)), None);
        assert_eq!(local_day("0001-01-01T00:59:59Z", Some(&J::str("-01:00"))), None);
    }
}
