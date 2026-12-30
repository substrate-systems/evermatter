//! The newest rows of a collection that a turn reaches (`records_rows.read_store`).

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};

use rusqlite::{params, OptionalExtension};
use serde::Deserialize;

use crate::cells::{Fault, Memo};
use crate::json::J;
use crate::links;
use crate::operand;
use crate::protocol::{Reason, Record};
use crate::read::{canonical_uuid, part_id, split_frontmatter, Reader};
use crate::rows::{self, Stored};
use crate::sha256;
use crate::yaml::{self, Mode, Y};

use super::super::agenda;
use super::super::manifest::{Column, Manifest};
use super::reach::{self, Reach};

/// The limits of one read, as Python's constants and the vault's conventions set them.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Limits {
    rows: usize,
    /// The largest collection whose rows are sorted without an index.
    scan_rows: i64,
    /// The largest exact total.
    counted: i64,
    /// Columns of a row beside its key.
    fields: usize,
    value_chars: usize,
    key_chars: usize,
    /// The row visits and the bytes that Python's query engine allows.
    visits: i64,
    bytes: usize,
}

/// Why a collection has no rows in the block.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Why {
    /// Its sums stand in the block of subject records.
    ServedAbove,
    NotRead,
    TooLarge,
    KeyNotShown,
    Building,
}

/// How a collection orders its rows.
#[derive(Clone, Debug, PartialEq)]
pub enum Order {
    By(String),
    LastChange,
}

#[derive(Clone, Debug)]
pub struct Row {
    pub key: Option<String>,
    pub reference: Option<String>,
    /// The commit that last changed it, and whether that commit is an import, which only bounds the change.
    pub changed: String,
    pub bound: bool,
    pub id: String,
    /// The key and the version of the row in the store, which its record names.
    pub item: String,
    pub version: i64,
    pub values: Vec<(String, J)>,
    /// The dates of the row, its key's included, as a note reads them.
    pub dates: Vec<(String, String)>,
}

/// The rows that one read serves.
#[derive(Debug)]
pub struct Page {
    pub order: Order,
    pub rows: Vec<Row>,
    /// None past the bound of the count.
    pub total: Option<i64>,
    pub fields_left: usize,
    pub select: Vec<String>,
    /// The units that the shown fields declare, by field.
    pub units: Vec<(String, String)>,
}

/// What the read of a collection found.
#[derive(Clone, Debug)]
pub enum Found {
    Rows(Arc<Page>),
    Nothing(Why),
}

/// A reached collection with its title in the store, when it is there and was read.
pub struct Read {
    pub title: String,
    pub found: Found,
}

/// A collection of the store.
struct Source {
    id: String,
    path: String,
    encoding: String,
    scheme: Option<String>,
    log: bool,
    stamp: Stamp,
}

/// The state of a collection that decides its page.
#[derive(Clone, Debug, PartialEq)]
struct Stamp {
    generation: i64,
    audit_head: Option<String>,
    manifest: String,
    /// The ready projection, which the store can make again without a commit to the collection.
    projection: Option<i64>,
}

/// What a read found, and the visits that Python's engine charges for it, at most.
type Visited = (Found, i64);

/// The page of each collection that some recall reached, until a commit to that collection or other limits.
static HELD: LazyLock<Mutex<HashMap<String, (Stamp, Limits, Visited)>>> = LazyLock::new(Mutex::default);

/// Read each of these collections. None is one that Python leaves out of the block.
pub fn read(
    reader: &Reader, limits: &Limits, reached: &[Reach], served: &HashSet<String>, sql: bool, spent: i64,
) -> Result<(Vec<Option<Read>>, Vec<Record>), Reason> {
    let sources = sources(reader, reached)?;
    let (mut reads, mut records) = (Vec::new(), Vec::new());
    let mut visits = spent;
    for reach in reached {
        let Some(source) = held(&sources, reach)? else {
            // A collection of files is read from its files, and the port does not have that.
            reach.path.is_none().then_some(()).ok_or(Reason::CollectionShape)?;
            reads.push(Some(Read { title: reach.title.clone(), found: Found::Nothing(Why::NotRead) }));
            continue;
        };
        if served.contains(&source.id) {
            reads.push(Some(Read { title: reach.title.clone(), found: Found::Nothing(Why::ServedAbove) }));
            continue;
        }
        let manifest = agenda::manifest(reader, &source.id, &source.stamp.manifest)?;
        if !manifest.records {
            reads.push(None);
            continue;
        }
        // Rows that a plan keeps outside the store, and views that Python names beside the rows.
        if manifest.derived || (sql && manifest.sql_views != Some(false)) {
            return Err(Reason::CollectionShape);
        }
        let (found, charged) = page(reader, limits, source, &manifest)?;
        visits += charged;
        // Python refuses the read that passes the bound and goes on with a smaller one.
        if visits > limits.visits {
            return Err(Reason::PageUnported);
        }
        records.push(Record {
            path: source.path.clone(),
            unit: source.id.clone(),
            revision: source.stamp.generation,
            fragment: String::new(),
            whole: false,
        });
        // A row can stand in the block with its short id alone, so the door needs the row that the id is made of.
        if let Found::Rows(page) = &found {
            records.extend(page.rows.iter().map(|row| Record {
                path: source.path.clone(),
                unit: row.item.clone(),
                revision: row.version,
                fragment: String::new(),
                whole: false,
            }));
        }
        reads.push(Some(Read { title: manifest.title.clone(), found }));
    }
    Ok((reads, records))
}

/// The collections of the store that these paths and identities name.
fn sources(reader: &Reader, reached: &[Reach]) -> Result<Vec<Source>, Reason> {
    let fail = reader.fail(Reason::StoreError);
    let paths: Vec<&str> = reached.iter().filter_map(|reach| reach.path.as_deref()).collect();
    let mut ids = Vec::new();
    for reference in reached.iter().filter_map(|reach| reach.reference.as_deref()) {
        ids.extend(reach::identity(reference)?);
    }
    let [paths, ids] = [serde_json::to_string(&paths), serde_json::to_string(&ids)];
    let mut statement = reader
        .conn
        .prepare_cached(
            "SELECT c.collection_id,c.manifest_path,c.encoding,c.item_key_scheme,c.generation,c.audit_head,\
             m.manifest_hash,(SELECT generation FROM query_projection_mappings \
             WHERE collection_id=c.collection_id AND state='ready'), c.layout='markdown-log' \
             FROM collections c JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
             WHERE c.manifest_path IN (SELECT value FROM json_each(?)) \
             OR c.collection_id IN (SELECT value FROM json_each(?))",
        )
        .map_err(&fail)?;
    let rows = statement.query_map(
        [paths.map_err(|_| Reason::StoreError)?, ids.map_err(|_| Reason::StoreError)?],
        |row| {
            Ok(Source {
                id: row.get(0)?,
                path: row.get(1)?,
                encoding: row.get(2)?,
                scheme: row.get(3)?,
                log: row.get(8)?,
                stamp: Stamp {
                    generation: row.get(4)?,
                    audit_head: row.get(5)?,
                    manifest: row.get(6)?,
                    projection: row.get(7)?,
                },
            })
        },
    );
    let found = rows.map_err(&fail)?.collect::<Result<_, _>>().map_err(&fail);
    found
}

/// `records_digest._store_held`: the collection at the path, or else the one with the identity.
fn held<'a>(sources: &'a [Source], reach: &Reach) -> Result<Option<&'a Source>, Reason> {
    let at = reach.path.as_ref().and_then(|path| sources.iter().find(|source| source.path == *path));
    let named = reach.reference.as_deref().map(reach::identity).transpose()?.flatten();
    Ok(at.or_else(|| sources.iter().find(|source| Some(&source.id) == named.as_ref())))
}

fn page(reader: &Reader, limits: &Limits, source: &Source, manifest: &Manifest) -> Result<Visited, Reason> {
    let lock = || HELD.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some((stamp, under, visited)) = lock().get(&source.id) {
        if *stamp == source.stamp && under == limits {
            return Ok(visited.clone());
        }
    }
    let visited = fresh(reader, limits, source, manifest)?;
    lock().insert(source.id.clone(), (source.stamp.clone(), limits.clone(), visited.clone()));
    Ok(visited)
}

fn fresh(reader: &Reader, limits: &Limits, source: &Source, manifest: &Manifest) -> Result<Visited, Reason> {
    let fail = reader.fail(Reason::StoreError);
    let special = |column: &Column| {
        column.name.contains('.') || crate::records::SYSTEM.contains(&column.name.as_str())
    };
    let recovered;
    let columns = match manifest.columns.as_deref() {
        Some(columns) if !columns.iter().any(special) => columns,
        _ => {
            recovered = written_columns(reader, source)?;
            &recovered
        }
    };
    // The owner holds each top-level subtree. The display checks the first segment of a dotted path,
    // but the typed query binds the literal field. A log can also grant a synthetic heading note field.
    let admits = |column: &Column| column.name.split_once('.').is_none_or(|(prefix, _)| {
        columns.iter().any(|root| root.name == prefix)
    });
    if source.log && columns.iter().any(|column| !admits(column)) {
        return Err(Reason::CollectionShape);
    }
    let named = |name: &String| columns.iter().find(|column| column.name == *name).ok_or(Reason::CollectionShape);
    let natural: Vec<&Column> = manifest.natural_key.iter().map(named).collect::<Result<_, _>>()?;
    // The key shows as text while each part of it is a plain value. Otherwise the row's reference stands for it, and
    // only a hashed key makes a reference that spells nothing.
    let referred = natural.iter().any(|column| !column.plain());
    if referred && source.scheme.as_deref() != Some("hashed-v1") {
        return Ok((Found::Nothing(Why::KeyNotShown), 0));
    }
    let key: Vec<&Column> = if referred { Vec::new() } else { natural };
    let eligible = |column: &&Column| {
        column.plain() && admits(column) && !key.iter().any(|part| part.name == column.name)
    };
    let mut shown: Vec<&Column> = columns.iter().filter(eligible).collect();
    let fields_left = shown.len().saturating_sub(limits.fields);
    shown.truncate(limits.fields);
    let Some(plan) = source.stamp.projection.map(|made| Plan::read(reader, &source.id, made)).transpose()? else {
        return Ok((Found::Nothing(Why::Building), 0));
    };
    let order = plan.order(manifest, columns)?;
    let sorted = match &order {
        Order::By(field) => plan.sorted(reader, field)?,
        Order::LastChange => Sorted { terms: String::new(), index: None },
    };
    let count = |most: i64| -> Result<i64, Reason> {
        reader
            .conn
            .prepare_cached("SELECT count(*) FROM (SELECT 1 FROM items WHERE collection_id=? LIMIT ?)")
            .and_then(|mut statement| statement.query_row(params![source.id, most], |row| row.get(0)))
            .map_err(&fail)
    };
    let wanted = limits.rows as i64 + 1;
    let mut known = None;
    let mut visits = wanted;
    if sorted.index.is_none() {
        let found = count(limits.scan_rows + 1)?;
        if found > limits.scan_rows {
            return Ok((Found::Nothing(Why::TooLarge), found));
        }
        known = Some(found);
        // The count, and a sort of the rows over each index of the projection, at most.
        let deep = i64::from(i64::BITS - found.leading_zeros()).max(1);
        visits = found + 2 * found + found * (2 + (plan.indexes.len() as i64 + 2) * deep) + wanted;
    }
    let mut rows: Vec<i64> = {
        let (statement, bound) = match &order {
            Order::By(_) => {
                let index = sorted.index.as_ref().map_or_else(String::new, |index| format!(" INDEXED BY \"{index}\""));
                // The key of a date in a native projection is made by the store's own function.
                if sorted.terms.contains(operand::OPERAND) {
                    operand::register(reader.conn, None).map_err(&fail)?;
                }
                let table = &plan.table;
                (format!("SELECT row_id FROM \"{table}\"{index} ORDER BY {} LIMIT ?", sorted.terms), params![wanted])
            }
            Order::LastChange => (
                "SELECT row_id FROM items WHERE collection_id=? ORDER BY updated_txn DESC,item_key ASC LIMIT ?"
                    .to_owned(),
                params![source.id, wanted],
            ),
        };
        let mut statement = reader.conn.prepare(&statement).map_err(&fail)?;
        let rows = statement.query_map(bound, |row| row.get(0)).map_err(&fail)?;
        rows.collect::<Result<_, _>>().map_err(&fail)?
    };
    let more = rows.len() > limits.rows;
    rows.truncate(limits.rows);
    let mut rows = served(reader, limits, source, columns, (&key, &shown), &rows)?;
    if !referred {
        rows.iter_mut().for_each(|row| row.reference = None);
    }
    let total = match known {
        Some(known) => Some(known),
        None if !more => Some(rows.len() as i64),
        None => {
            let found = count(limits.counted + 1)?;
            visits += found;
            (found <= limits.counted).then_some(found)
        }
    };
    let selected = |column: &&Column| [&key, &shown].iter().any(|all| all.iter().any(|one| one.name == column.name));
    let mut select: Vec<String> = columns.iter().filter(selected).map(|column| column.name.clone()).collect();
    if referred {
        select.push("item_key".to_owned());
    }
    let units = shown.iter().filter_map(|column| Some((column.name.clone(), column.unit.clone()?))).collect();
    Ok((Found::Rows(Arc::new(Page { order, rows, total, fields_left, select, units })), visits))
}

/// The digest selects only top-level scalars. A child presentation adds query paths for other callers, but
/// does not change this selection. Read the mapping itself to keep its order even when it is written inline.
fn written_columns(reader: &Reader, source: &Source) -> Result<Vec<Column>, Reason> {
    let (text, schema): (String, String) = reader
        .conn
        .prepare_cached(
            "SELECT m.manifest_text,m.schema_json FROM collections c JOIN collection_manifests m \
             USING (collection_id,manifest_version) WHERE c.collection_id=?",
        )
        .and_then(|mut statement| statement.query_row([&source.id], |row| {
            Ok((row.get(0)?, row.get(1)?))
        }))
        .map_err(reader.fail(Reason::StoreError))?;
    let shape = || reader.control.refusal(Reason::CollectionShape);
    let (header, _) = split_frontmatter(&text).ok_or_else(shape)?;
    let header = yaml::parse_while(header, Mode::Frontmatter, &|| !reader.control.late()).map_err(|_| shape())?;
    if header.get("lifecycle") != Some(&Y::Str("active".to_owned())) {
        return Err(Reason::CollectionShape);
    }
    let written = header.get("item_schema").ok_or(Reason::CollectionShape)?;
    let stored: serde_json::Value = serde_json::from_str(&schema).map_err(|_| Reason::CollectionShape)?;
    // The writer's sorted schema is the independent check that the YAML subset read the same declaration.
    let parsed = serde_json::from_str::<serde_json::Value>(&compact(&written.to_json()));
    if parsed.ok().as_ref() != Some(&stored) {
        return Err(Reason::CollectionShape);
    }
    let Some(Y::Map(fields)) = written.get("fields") else { return Err(Reason::CollectionShape) };
    fields.iter().map(|(name, spec)| {
        // The binder substitutes the logical row identity for this field, even when it is declared.
        if name == "item_key" {
            return Err(Reason::CollectionShape);
        }
        let Some(Y::Str(kind)) = spec.get("type") else { return Err(Reason::CollectionShape) };
        let text = |key| match spec.get(key) {
            Some(Y::Str(text)) => Some(text.clone()),
            _ => None,
        };
        // The query binder rejects enums whose choices bind to more than one scalar type.
        if kind == "enum" {
            let Some(Y::Seq(choices)) = spec.get("enum") else { return Err(Reason::CollectionShape) };
            let family = |value: &Y| match value {
                Y::Str(_) => Some(0),
                Y::Int(_) | Y::Float(_) => Some(1),
                Y::Bool(_) => Some(2),
                _ => None,
            };
            let first = choices.first().and_then(family).ok_or(Reason::CollectionShape)?;
            if choices.iter().any(|value| family(value) != Some(first)) {
                return Err(Reason::CollectionShape);
            }
        }
        Ok(Column {
            name: name.clone(),
            kind: kind.clone(),
            references: spec.get("references").is_some_and(|value| *value != Y::Null),
            unit: text("unit"),
            description: text("description"),
        })
    }).collect()
}

/// The ready projection of a collection (`index_migrations.ready_plan`).
struct Plan {
    table: String,
    indexes: Vec<Index>,
}

#[derive(Deserialize)]
struct Index {
    keys: Vec<Key>,
    /// The projection of the title search, which has an index of its own.
    #[serde(default)]
    fold: Option<serde_json::Value>,
}

#[derive(Deserialize)]
struct Key {
    field: String,
    direction: String,
}

/// The terms that sort the projection by a date, newest first, and the index that has the rows in that order.
struct Sorted {
    terms: String,
    index: Option<String>,
}

impl Plan {
    fn read(reader: &Reader, id: &str, generation: i64) -> Result<Plan, Reason> {
        #[derive(Deserialize)]
        struct Mapping {
            indexes: Vec<Index>,
        }
        let (plan, hash): (String, String) = reader
            .conn
            .prepare_cached(
                "SELECT plan_json,plan_hash FROM query_projection_mappings WHERE collection_id=? AND generation=?",
            )
            .and_then(|mut statement| {
                statement.query_row(params![id, generation], |row| Ok((row.get(0)?, row.get(1)?)))
            })
            .map_err(reader.fail(Reason::StoreError))?;
        if sha256::hex_digest(plan.as_bytes()) != hash {
            return Err(Reason::CollectionShape);
        }
        let Mapping { indexes } = serde_json::from_str(&plan).map_err(|_| Reason::CollectionShape)?;
        let table = format!("cq_{}_{generation}", id.replace('-', ""));
        Ok(Plan { table, indexes })
    }

    /// `records_rows._order_field`.
    fn order(&self, manifest: &Manifest, columns: &[Column]) -> Result<Order, Reason> {
        let dated = |name: &str| columns.iter().any(|column| column.name == name && column.dated());
        let projected = |name: &str| self.indexes.iter().flat_map(|index| &index.keys).any(|key| key.field == name);
        let subject = manifest.subject.as_ref().ok_or(Reason::CollectionShape)?;
        let declared = subject.as_ref().and_then(|subject| subject.order.as_deref());
        if let Some(name) = declared.filter(|name| dated(name) && projected(name)) {
            return Ok(Order::By(name.to_owned()));
        }
        let mut leading = self.indexes.iter().filter_map(|index| index.keys.first());
        if let Some(key) = leading.find(|key| dated(&key.field)) {
            return Ok(Order::By(key.field.clone()));
        }
        let mut only = columns.iter().filter(|column| column.dated()).map(|column| &column.name);
        Ok(match (only.next(), only.next()) {
            (Some(name), None) if projected(name) => Order::By(name.clone()),
            _ => Order::LastChange,
        })
    }

    /// The order's terms as the store's own index spells them. The first index that has the date tells them, and an
    /// index of this date alone, newest first, has the rows in that order.
    fn sorted(&self, reader: &Reader, field: &str) -> Result<Sorted, Reason> {
        // The projection makes the title search's indexes last.
        let plain = self.indexes.iter().filter(|index| index.fold.is_none());
        let mut found: Option<Sorted> = None;
        for (at, index) in plain.enumerate() {
            let Some(place) = index.keys.iter().position(|key| key.field == field) else { continue };
            let alone = index.keys.len() == 1 && index.keys[0].direction == "desc";
            if found.is_some() && !alone {
                continue;
            }
            let name = format!("{}_i{at}", self.table);
            let made: Option<String> = reader
                .conn
                .prepare_cached("SELECT sql FROM sqlite_schema WHERE type='index' AND name=?")
                .and_then(|mut statement| statement.query_row([&name], |row| row.get(0)).optional())
                .map_err(reader.fail(Reason::StoreError))?;
            let terms = made.and_then(|made| newest(&made, index.keys.len(), place)).ok_or(Reason::CollectionShape)?;
            found = Some(Sorted { terms, index: alone.then_some(name) });
            if alone {
                break;
            }
        }
        found.ok_or(Reason::CollectionShape)
    }
}

/// The terms of the key at `place` of an index with `keys` keys, for the newest first: the ranks of a missing and of a
/// strange value go up in every order, and the value goes down.
fn newest(made: &str, keys: usize, place: usize) -> Option<String> {
    let terms = rows::index_terms(made, keys)?.swap_remove(place);
    let sorted = terms.iter().enumerate().map(|(at, term)| format!("{term} {}", if at < 2 { "ASC" } else { "DESC" }));
    Some(sorted.collect::<Vec<_>>().join(",") + ",item_key ASC")
}

/// The bytes of one selected value as Python's engine decodes it, at most.
const DECODED: usize = 256 * 1024;

/// These rows as the block serves them, in this order.
fn served(
    reader: &Reader, limits: &Limits, source: &Source, columns: &[Column], (key, shown): (&[&Column], &[&Column]),
    wanted: &[i64],
) -> Result<Vec<Row>, Reason> {
    let fail = reader.fail(Reason::StoreError);
    let fault = |fault| match fault {
        Fault::Cell(_) => Reason::PageUnported,
        Fault::Sql(error) => fail(error),
    };
    let id = &source.id;
    let stored = Stored::open(reader.conn, id, &source.encoding).map_err(&fail)?.ok_or(Reason::CollectionShape)?;
    let fields: Vec<&str> = key.iter().chain(shown).map(|column| column.name.as_str()).collect();
    let mut statement = reader
        .conn
        .prepare(&format!(
            "SELECT i.row_id,i.item_key,i.row_version,i.payload_hash,t.committed_at,\
             t.operation='legacy_import' AND t.legacy_event_json IS NULL,{},{} \
             FROM {} JOIN txns t ON t.txn_id=i.updated_txn \
             WHERE i.collection_id=? AND i.row_id IN (SELECT value FROM json_each(?))",
            stored.current(),
            stored.columns(&fields),
            stored.join()
        ))
        .map_err(&fail)?;
    let named = serde_json::to_string(wanted).map_err(|_| Reason::StoreError)?;
    let memo = Memo::default();
    let mut found = HashMap::new();
    let mut bytes = 2;
    let mut rows = statement.query([id, &named]).map_err(&fail)?;
    while let Some(row) = rows.next().map_err(&fail)? {
        let held = |at: usize| row.get::<_, Option<bool>>(at).map(Option::unwrap_or_default);
        let item: String = row.get(1).map_err(&fail)?;
        if !held(6).map_err(&fail)? || !canonical_uuid(&item) {
            return Err(Reason::PageUnported);
        }
        let (version, payload): (i64, String) = (row.get(2).map_err(&fail)?, row.get(3).map_err(&fail)?);
        let named = ["exomem-collection-row:v1", id, &item, &version.to_string(), &payload].join("\0");
        let cells = stored.cells(row, 7, &fields, DECODED).map_err(&fault)?;
        let mut values = Vec::with_capacity(fields.len());
        for (at, name) in fields.iter().enumerate() {
            let value = cells.value(reader.conn, &memo, row, at, name).map_err(&fault)?;
            bytes += 2 * name.len() + 8 + compact(&value).len();
            if value != J::Null {
                values.push((at, (*name).to_owned(), value));
            }
        }
        let dated = |name: &str| columns.iter().any(|column| column.name == *name && column.day());
        let dates = values.iter().filter(|(_, name, _)| dated(name)).filter_map(|(_, name, value)| match value {
            J::Str(day) => Some((name.clone(), day.clone())),
            _ => None,
        });
        let dates = dates.collect();
        let mut parts = Vec::new();
        for (_, _, value) in values.iter().filter(|(at, ..)| *at < key.len()) {
            parts.extend(agenda::text(value)?);
        }
        let label = parts.join(" \u{b7} ");
        let mut told = Vec::with_capacity(shown.len());
        for (_, name, value) in values.into_iter().filter(|(at, ..)| *at >= key.len()) {
            told.push((name, match value {
                J::Str(text) => J::Str(bounded(&text, limits.value_chars)),
                J::Bool(_) | J::Int(_) | J::Big(_) | J::Float(_) => value,
                J::Null | J::Arr(_) | J::Obj(_) => return Err(Reason::PageUnported),
            }));
        }
        let served = Row {
            key: (!label.is_empty()).then(|| bounded(&label, limits.key_chars)),
            reference: links::row_ref("records", id, &item),
            changed: row.get(4).map_err(&fail)?,
            bound: held(5).map_err(&fail)?,
            id: part_id(&item, &sha256::hex_digest(named.as_bytes())),
            item,
            version,
            values: told,
            dates,
        };
        found.insert(row.get::<_, i64>(0).map_err(&fail)?, served);
    }
    // Python ends a page where the rows, with room for each row's age, pass its bound. The largest age is counted here.
    let age: usize = columns.iter().map(|column| if column.day() { 2 * column.name.len() + 80 } else { 12 }).sum();
    if bytes + found.len() * (age + 500) > limits.bytes {
        return Err(Reason::PageUnported);
    }
    wanted.iter().map(|row| found.remove(row).ok_or(Reason::PageUnported)).collect()
}

pub fn compact(value: &J) -> String {
    let mut out = String::new();
    value.write_compact(&mut out, false);
    out
}

/// `working_set_state.bounded_statement`: at most `limit` characters, and never a part of a link.
fn bounded(text: &str, limit: usize) -> String {
    let Some((end, _)) = text.char_indices().nth(limit) else {
        return text.to_owned();
    };
    let cut = &text[..end];
    match cut.rfind("[[") {
        Some(opened) if !cut[opened..].contains("]]") => cut[..opened].trim_end_matches(crate::fold::is_space).to_owned(),
        _ => cut.to_owned(),
    }
}

/// The names of the collections whose rows the engine's own block above serves (`records_digest._served_ids`).
pub fn above(block: Option<&J>) -> Result<HashSet<String>, Reason> {
    let mut found = HashSet::new();
    if let Some(J::Arr(entries)) = block.and_then(|block| block.get("entries")) {
        for entry in entries.iter().filter(|entry| reach::text(entry, "state") == Some("ready")) {
            let reference = entry.get("collection").and_then(|collection| reach::text(collection, "ref"));
            found.extend(reach::identity(reference.unwrap_or_default())?);
        }
    }
    Ok(found)
}
