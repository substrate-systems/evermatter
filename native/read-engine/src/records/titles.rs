//! `query_records` with a title. Python's path is `collection_store.title_lookup.lookup`.
//!
//! With the index of row names (`row_name_index.py`), a title finds the rows that it names as a whole, in each
//! collection that the index holds. What the index does not hold is searched only where a manifest declares which field
//! its titles are in, and there for exactly this text. The reply counts every collection that was not searched whole.
//!
//! While row names are off, a title is looked up in the declared fields alone. Incomplete collections count separately
//! from ones without a declaration, so the caller can tell a partial search from a miss.
//!
//! A page that needs a cursor is always Python's.

use std::collections::hash_map::Entry;
use std::collections::{BTreeMap, HashMap, HashSet};

use rusqlite::{params, Connection, OptionalExtension, Statement};
use serde::Deserialize;

use super::{
    age_members, header_text, header_value, text_of, Collection, Kept, Kind, Name, Query, Schema, Shown, Spec,
    PENDING_CREATE,
};
use crate::filters::{Filter, Op, Reading};
use crate::json::J;
use crate::links;
use crate::operand;
use crate::protocol::{Reason, Record};
use crate::recall::row_names::{Rules, Standing, MAX_ROWS};
use crate::rows::{self, Stored};
use crate::store::Control;
use crate::yaml::Y;

/// `state.records.titles`, from the constants of `title_lookup` that a lookup reads.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Lookup {
    /// The index of row names. None while row names are off.
    pub(super) names: Option<Names>,
    /// `ir.Page().limit` and `_MAX_PAGE`.
    default_rows: usize,
    max_rows: usize,
    /// `structured_collections._MAX_DISCOVERY_CANDIDATES`.
    max_collections: i64,
    /// `_PAGE_WIRE_BYTES`.
    page_bytes: usize,
    /// `structured_collections.RECORD_REF_PREFIX`.
    record_prefix: String,
    /// The `_SUMMARIES` of `TITLE_LOOKUP_NOT_SET_UP` and `TITLE_LOOKUP_UNSUPPORTED`.
    not_set_up: String,
    unsupported: String,
}

/// The index of row names: its file beside the store, and the rules that make its names.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Names {
    pub file: String,
    rules: Rules,
}

/// The arguments of the leaf action `find_title`.
pub(super) struct Wanted {
    pub title: String,
    pub collection: Option<Name>,
    pub limit: Option<i64>,
}

/// `structured_collections.TitleLookup`: the title's field and the details that tell namesakes apart.
struct Declared {
    field: String,
    details: Vec<String>,
    /// The collection declares the index on the title alone that a lookup by this field reads.
    indexed: bool,
}

/// `structured_collections._parse_title_lookup`. The inner None is a collection without a declaration.
fn declared(listed: &Listed, control: &Control, by_names: bool) -> Option<Option<Declared>> {
    let manifest = &listed.manifest;
    let declaration = match header_value(manifest, "title_lookup", control)? {
        None | Some(Y::Null) => return Some(None),
        Some(declaration) => declaration,
    };
    let field = text_of(declaration.get("field")?)?;
    let details = match declaration.get("details") {
        None => Vec::new(),
        Some(Y::Seq(names)) => names.iter().map(text_of).collect::<Option<_>>()?,
        Some(_) => return None,
    };
    // A current name index needs only the declared details, even if the title has no index of its own.
    let indexed = !by_names && indexed(listed, &field, control)?;
    Some(Some(Declared { field, details, indexed }))
}

/// `query_engine.indexes.normalize_indexes`: a composite prefix suppresses a field's automatic index.
fn indexed(listed: &Listed, field: &str, control: &Control) -> Option<bool> {
    let mut keys = Vec::new();
    match header_value(&listed.manifest, "indexes", control)? {
        None | Some(Y::Null) => {}
        Some(Y::Map(indexes)) => {
            for (_, index) in &indexes {
                let Some(Y::Seq(fields)) = index.get("keys") else { return None };
                keys.push(fields.iter().map(|key| text_of(key.get("field")?)).collect::<Option<Vec<_>>>()?);
            }
        }
        Some(_) => return None,
    }
    if keys.iter().any(|fields| fields.first().is_some_and(|first| first == field)) {
        return Some(keys.iter().any(|fields| *fields == [field]));
    }
    // The writer stores the parsed item_schema alongside this manifest. Its fields can span several YAML lines.
    let schema = J::from_canonical(&listed.schema)?;
    let spec = schema.get("fields")?.get(field)?;
    Some(["filterable", "sortable"].iter().any(|flag| spec.get(flag) == Some(&J::Bool(true))))
}

/// The place of the index on the title alone in the projection that the store has published, or none without it.
fn title_index(query: &Query, id: &str, title: &str) -> Result<Option<i64>, Reason> {
    query
        .conn
        .query_row(
            "SELECT x.key FROM query_projection_mappings p,json_each(p.plan_json,'$.indexes') x \
             WHERE p.collection_id=?1 AND p.state='ready' AND json_array_length(x.value,'$.keys')=1 \
             AND json_extract(x.value,'$.keys[0].field')=?2 AND json_extract(x.value,'$.keys[0].fold') IS NULL \
             ORDER BY x.key LIMIT 1",
            [id, title],
            |row| row.get(0),
        )
        .optional()
        .map_err(|error| query.failed(error))
}

/// `query_freshness.uniform_bases`: whether the store counts the changes of each field that the reply depends on.
fn revised(query: &Query, id: &str, read: &[&str]) -> Result<bool, Reason> {
    let revisions: Option<String> = query
        .conn
        .query_row("SELECT fields_json FROM query_cursor_state WHERE collection_id=?", [id], |row| row.get(0))
        .optional()
        .map_err(|error| query.failed(error))?;
    let Some(text) = revisions else { return Ok(false) };
    let fields = J::from_canonical(&text).ok_or(Reason::CollectionShape)?;
    Ok(read.iter().all(|name| *name == "item_key" || fields.get(name).is_some()))
}

/// What `query_engine.wire.wire_bytes` adds to the compact text: a space after each separator.
fn spaces(value: &J) -> usize {
    match value {
        J::Arr(items) => items.len().saturating_sub(1) + items.iter().map(spaces).sum::<usize>(),
        J::Obj(entries) => {
            (2 * entries.len()).saturating_sub(1) + entries.iter().map(|(_, value)| spaces(value)).sum::<usize>()
        }
        _ => 0,
    }
}

fn wire_bytes(value: &J) -> usize {
    let mut text = String::new();
    value.write_compact(&mut text, false);
    text.len() + spaces(value)
}

/// `title_lookup._unchecked_note`: the visible collections that a lookup in the declared fields left out.
fn left_out(not_set_up: usize, unsupported: usize, incomplete: usize) -> String {
    let mut parts = Vec::new();
    for (count, one, more) in [
        (not_set_up, "is not set up for exact-title lookup", "are not set up for exact-title lookup"),
        (unsupported, "cannot use exact-title lookup", "cannot use exact-title lookup"),
        (incomplete, "could not be checked in full", "could not be checked in full"),
    ] {
        if count > 0 {
            let plural = if count > 1 { "s" } else { "" };
            let noun = if parts.is_empty() { format!(" Records collection{plural}") } else { String::new() };
            parts.push(format!("{count}{noun} {}", if count > 1 { more } else { one }));
        }
    }
    if parts.is_empty() { String::new() } else { format!(" {}.", parts.join(" and ")) }
}

/// A Records collection that a title can be looked up in, as the store has it.
struct Listed {
    id: String,
    path: String,
    source: String,
    encoding: String,
    view_mode: String,
    generation: i64,
    manifest_hash: String,
    manifest: String,
    schema: String,
}

/// `title_lookup._visible_manifests`: these collections, by id. One that could be hidden from the caller leaves the
/// answer to Python.
fn listed(query: &Query, only: Option<&str>) -> Result<Vec<Listed>, Reason> {
    let mut statement = query
        .conn
        .prepare(
            "SELECT c.collection_id,c.manifest_path,c.source_path,c.encoding,c.view_mode,c.generation,m.manifest_hash,\
             m.manifest_text,m.schema_json FROM collections c \
             JOIN collection_manifests m ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
             WHERE c.type_name='records' AND (?1 IS NULL OR c.collection_id=?1) ORDER BY c.collection_id",
        )
        .map_err(|error| query.failed(error))?;
    let found = statement
        .query_map([only], |row| {
            Ok(Listed {
                id: row.get(0)?,
                path: row.get(1)?,
                source: row.get(2)?,
                encoding: row.get(3)?,
                view_mode: row.get(4)?,
                generation: row.get(5)?,
                manifest_hash: row.get(6)?,
                manifest: row.get(7)?,
                schema: row.get(8)?,
            })
        })
        .and_then(Iterator::collect::<Result<Vec<_>, _>>)
        .map_err(|error| query.failed(error))?;
    let tombstones = query.state.tombstones.as_deref().ok_or(Reason::Governance);
    for Listed { id, path, source, .. } in &found {
        if !query.state.admitted.contains(id) {
            return Err(Reason::StoreClosed);
        }
        let folder = path.rsplit_once('/').map_or("", |(folder, _)| folder);
        if !links::untouched(tombstones?, id, &[folder, source]) {
            return Err(Reason::Governance);
        }
    }
    Ok(found)
}

/// The rows that a reply shows, and what they take of its size.
struct Page<'a> {
    query: &'a Query<'a>,
    lookup: &'a Lookup,
    matches: Vec<J>,
    records: Vec<Record>,
    size: usize,
}

/// A stored row that a search found by the value of one field.
struct Hit<'a> {
    row_id: i64,
    field: &'a str,
    /// The search was by row names, so the reply says which field holds the name.
    named: bool,
}

/// A row that fits alone can still displace the last shared filter on the first page.
enum Fit {
    Added,
    TooLarge,
    Displaced,
}

impl Page<'_> {
    fn collection(&self, collection: &Collection, title: &str) -> J {
        J::obj([
            ("title", J::str(title)),
            ("ref", J::Str(format!("{}{}", self.query.state.ref_prefix, collection.id))),
        ])
    }

    /// The reply names this collection, so the door decides its release too.
    fn names(&mut self, collection: &Collection) {
        if !self.records.iter().any(|record| record.unit == collection.id) {
            self.records.push(Record {
                path: collection.path.clone(),
                unit: collection.id.clone(),
                revision: collection.revision,
                fragment: String::new(),
                whole: false,
            });
        }
    }

    /// Show a row, once `holds` agrees that the value it holds now is the one that the search found.
    fn add(
        &mut self, collection: &Collection, title: &str, details: &[String], statement: &mut Statement, hit: &Hit,
        holds: impl Fn(&str) -> bool,
    ) -> Result<Fit, Reason> {
        let (head, stored) = self.query.stored_row(statement, collection, hit.row_id)?;
        let J::Obj(mut values) = stored else { return Err(Reason::PageUnported) };
        let found = match values.iter().find(|(name, _)| name == hit.field) {
            Some((_, J::Str(text))) if holds(text) => J::str(text.as_str()),
            _ => return Err(Reason::PageUnported),
        };
        // The details stand in the order that the store keeps its fields in.
        values.retain(|(name, _)| details.contains(name));
        let reference = format!("{}{}/{}", self.lookup.record_prefix, collection.id, head.key);
        let mut row = vec![
            ("title".to_owned(), found),
            ("details".to_owned(), J::Obj(values.clone())),
            ("collection".to_owned(), self.collection(collection, title)),
            ("record_ref".to_owned(), J::Str(reference)),
        ];
        if hit.named {
            row.push(("field".to_owned(), J::str(hit.field)));
        }
        let age = age_members(collection);
        // `row_ages.reserve_bytes`: the members of the widest age and a comma for each.
        let cost = wire_bytes(&J::Obj(row.clone())) + J::Obj(age.clone()).canonical().len() - 2 + age.len();
        self.size += cost + if self.matches.is_empty() { 0 } else { 2 };
        if self.size > self.lookup.page_bytes {
            if hit.named && cost + 2 > self.lookup.page_bytes {
                // A grant too small even for the references and age cannot establish a usable page.
                let payload = wire_bytes(&row[0].1) + wire_bytes(&row[1].1) - 4;
                if cost + 2 - payload <= self.lookup.page_bytes {
                    return Ok(Fit::TooLarge);
                }
            } else if hit.named && self.matches.is_empty() {
                return Ok(Fit::Displaced);
            }
            return Err(Reason::PageUnported);
        }
        let source = (collection.path.clone(), String::new());
        let shown =
            Shown { row_version: head.row_version, row: values, source, changed: head.changed, bounded: head.bounded };
        self.query.mark(collection, &shown, &mut row)?;
        self.names(collection);
        self.records.push(Record {
            path: collection.path.clone(),
            unit: head.key,
            revision: shown.row_version,
            fragment: String::new(),
            whole: false,
        });
        self.matches.push(J::Obj(row));
        Ok(Fit::Added)
    }
}

/// `index` is the index of row names, which `lookup.names` asks for.
pub(super) fn serve(
    query: &Query, lookup: &Lookup, wanted: &Wanted, index: Option<&Connection>,
) -> Result<(J, Vec<Record>), Reason> {
    let limit = match wanted.limit {
        None => Some(lookup.default_rows),
        Some(limit) => usize::try_from(limit).ok().filter(|limit| (1..=lookup.max_rows).contains(limit)),
    };
    let limit = limit.ok_or(Reason::ArgsUnported)?;
    if wanted.title.is_empty() || wanted.title.len() > lookup.page_bytes {
        return Err(Reason::ArgsUnported);
    }
    if query.exists(PENDING_CREATE, [])? {
        return Err(Reason::StoreClosed);
    }
    if query.exists("SELECT 1 FROM collections LIMIT 1 OFFSET ?", [lookup.max_collections])? {
        return Err(Reason::CollectionShape);
    }
    match (&lookup.names, index) {
        (None, None) => by_declaration(query, lookup, wanted, limit),
        // Python answers a page that is too long, and one whose rows are no longer what the index says.
        (Some(names), Some(index)) => {
            by_names(query, lookup, wanted, limit, &names.rules, index).map_err(|reason| match reason {
                Reason::PageUnported => Reason::TitleNames,
                reason => reason,
            })
        }
        _ => Err(Reason::BadFrame),
    }
}

/// `title_lookup._page`: the rows that hold exactly this title in a declared field.
fn by_declaration(
    query: &Query, lookup: &Lookup, wanted: &Wanted, limit: usize,
) -> Result<(J, Vec<Record>), Reason> {
    let title = J::str(wanted.title.as_str());
    let only = wanted.collection.as_ref().map(|name| query.without_tables(name)).transpose()?.map(|named| named.id);
    let (mut not_set_up, mut incomplete) = (0, 0);
    // Python counts the collections that are files when the caller names none.
    let unsupported = if only.is_none() { query.state.file_titles()?.len() } else { 0 };
    let mut searched = Vec::new();
    for listed in listed(query, only.as_deref())? {
        let refused = || query.control.refusal(Reason::CollectionShape);
        let declared = declared(&listed, query.control, false).ok_or_else(refused)?.filter(|declared| declared.indexed);
        let Some(Declared { field, details, .. }) = declared else {
            not_set_up += 1;
            continue;
        };
        let name = header_text(&listed.manifest, "title", query.control).ok_or_else(refused)?;
        let collection = query.without_tables(&Name::Id(listed.id))?;
        if !query.released_whole(&collection)? {
            return Err(Reason::Governance);
        }
        let read: Vec<&str> =
            collection.natural_key.iter().chain(&details).chain([&field]).map(String::as_str).collect();
        let referenced = |name: &str| collection.field(name).map(|spec| spec.references.is_some());
        if collection.kept != Kept::Summary || !collection.field(&field).is_some_and(|spec| spec.kind == Kind::String)
            || details.iter().chain([&field]).any(|name| referenced(name) != Some(false))
            || read.iter().any(|name| referenced(name).is_none())
        {
            return Err(Reason::CollectionShape);
        }
        // A reference in the key would identify a row of another collection. Python skips the whole register.
        if collection.natural_key.iter().any(|name| referenced(name) == Some(true))
            || matches!(collection.stored, Stored::Document)
            || title_index(query, &collection.id, &field)?.is_none() || !revised(query, &collection.id, &read)?
        {
            incomplete += 1;
            continue;
        }
        searched.push((collection, name, field, details));
    }

    if searched.is_empty() {
        let (code, summary) = match (not_set_up, unsupported) {
            _ if incomplete > 0 => (
                "TITLE_LOOKUP_INCOMPLETE",
                "No Records collection set up for exact-title lookup could be checked in full. \
                 Query one collection with a filter on its title field instead.",
            ),
            (0, 0) => {
                let reply = [
                    ("summary", J::str("No Records collections are available to check.")),
                    ("coverage", J::str("complete")),
                    ("matches", J::Arr(Vec::new())),
                ];
                return Ok((J::obj(reply), Vec::new()));
            }
            (0, _) => ("TITLE_LOOKUP_UNSUPPORTED", lookup.unsupported.as_str()),
            _ => ("TITLE_LOOKUP_NOT_SET_UP", lookup.not_set_up.as_str()),
        };
        let reply = [
            ("summary", J::str(summary)),
            ("coverage", J::str("unavailable")),
            ("matches", J::Arr(Vec::new())),
            ("diagnostics", J::obj([("code", J::str(code))])),
        ];
        return Ok((J::obj(reply), Vec::new()));
    }

    let mut page = Page { query, lookup, matches: Vec::new(), records: Vec::new(), size: 2 };
    for (collection, name, field, details) in &searched {
        let filter = Filter::new(field.clone(), Op::Eq, &title, Reading::Text).map_err(|_| Reason::ArgsUnported)?;
        let found = query.select(collection, &[filter], None, false, 0..limit + 1 - page.matches.len(), 0)?;
        // The next page needs a cursor that only Python can make.
        if page.matches.len() + found.page.len() > limit {
            return Err(Reason::PageUnported);
        }
        let mut statement = query.whole_row(collection)?;
        for row_id in found.page {
            let hit = Hit { row_id, field, named: false };
            page.add(collection, name, details, &mut statement, &hit, |text| text == wanted.title)?;
        }
    }

    let said = if page.matches.is_empty() {
        "Found no matching title in the collections checked."
    } else {
        "Found matching Records rows."
    };
    let reply = [
        ("summary", J::Str(format!("{said}{}", left_out(not_set_up, unsupported, incomplete)))),
        ("coverage", J::str(if not_set_up + unsupported + incomplete > 0 { "partial" } else { "complete" })),
        ("matches", J::Arr(page.matches)),
    ];
    Ok((J::obj(reply), page.records))
}

/// `title_lookup._NAMED`: how many collections a reply names that could not give their matches.
const NAMED: usize = 3;

/// How a search finds the rows of a collection.
enum By {
    /// By the index of row names, in every field whose values it holds.
    Names,
    /// By the index of the declared title's field, which is at this place in the store's projection.
    Title { field: String, index: i64 },
}

/// A collection that a search by row names reads (`title_lookup._Admitted`).
struct Scope {
    collection: Collection,
    title: String,
    /// The natural key, then the details that the manifest declares.
    details: Vec<String>,
    by: By,
}

/// `record_word_index.indexable_fields`.
fn holds_names(spec: &Spec) -> bool {
    spec.kind == Kind::String && spec.references.is_none()
}

/// Whether a search can read a collection (`title_lookup._scope`).
enum Reach {
    Read(Box<Scope>),
    /// Nothing names the rows: the index does not hold the collection, and its manifest declares no title.
    NotSetUp,
    /// Python could show only some of the rows, or cannot read them yet. The reply gives the title.
    Incomplete(String),
}

fn reach(query: &Query, listed: Listed, by_names: bool) -> Result<Reach, Reason> {
    let refused = || query.control.refusal(Reason::CollectionShape);
    let declared = declared(&listed, query.control, by_names).ok_or_else(refused)?;
    let Listed { id, path, source, encoding, view_mode, generation, manifest_hash, manifest, schema } = listed;
    if !by_names && !declared.as_ref().is_some_and(|declared| declared.indexed) {
        return Ok(Reach::NotSetUp);
    }
    let title = header_text(&manifest, "title", query.control).ok_or_else(refused)?;
    let storage = header_value(&manifest, "storage", query.control).flatten().ok_or_else(refused)?;
    let strategy = storage.get("strategy").and_then(text_of).ok_or_else(refused)?;
    if view_mode != "summary" || strategy != "sqlite" {
        return Ok(Reach::Incomplete(title));
    }
    let stored = match Stored::open(query.conn, &id, &encoding).map_err(|error| query.failed(error))? {
        // No projection holds the values of documents, so only the index of row names finds them.
        Some(Stored::Document) if !by_names => return Ok(Reach::Incomplete(title)),
        Some(stored) => stored,
        // `title_lookup._older_layout`: the index of row names finds the rows of an older row format in any state of its
        // projection, and this build cannot read that format.
        None if by_names && encoding == "typed-v1" => return Err(Reason::TitleNames),
        None => {
            // `ready_native_layouts(skip_invalid=True)` discards a missing pair or a changed descriptor.
            // A sound pair in a format this build cannot read still needs Python.
            let pair = query.conn.query_row(
                "SELECT p.plan_json,p.plan_hash,t.layout_json,t.layout_hash FROM query_projection_mappings p \
                 JOIN typed_encoding_mappings t USING(collection_id) \
                 WHERE p.collection_id=? AND p.state='ready' AND t.state='ready'",
                [&id],
                |row| {
                    let agrees = |at: usize| -> rusqlite::Result<bool> {
                        let text: String = row.get(at)?;
                        Ok(crate::sha256::hex_digest(text.as_bytes()) == row.get::<_, String>(at + 1)?)
                    };
                    Ok(agrees(0)? && agrees(2)?)
                },
            ).optional().map_err(|error| query.failed(error))?;
            return if pair == Some(true) { Err(Reason::TitleNames) } else { Ok(Reach::Incomplete(title)) };
        }
    };
    let Schema { fields, natural_key } = serde_json::from_str(&schema).map_err(|_| Reason::CollectionShape)?;
    let collection = Collection {
        id,
        path,
        source,
        kept: Kept::Summary,
        manifest_hash,
        // The reply of a title search shows no state of a collection, no whole row and no table.
        snapshot: String::new(),
        revision: generation,
        natural_key,
        fields: fields.into_iter().collect(),
        long_text: Vec::new(),
        tables: Vec::new(),
        stored,
    };
    if !query.released_whole(&collection)? {
        return Err(Reason::Governance);
    }
    let plain = |name: &String| collection.field(name).is_some_and(|spec| spec.references.is_none());
    if !collection.natural_key.iter().all(plain) {
        return Ok(Reach::Incomplete(title));
    }
    let mut details: Vec<String> = collection.natural_key.clone();
    let mut field = None;
    if let Some(declared) = declared {
        for name in declared.details {
            if !details.contains(&name) {
                details.push(name);
            }
        }
        field = Some(declared.field);
    }
    let by = match field {
        Some(field) if !by_names => {
            let text = collection.field(&field).is_some_and(|spec| spec.kind == Kind::String);
            match title_index(query, &collection.id, &field)? {
                Some(index) if text => By::Title { field, index },
                _ => return Ok(Reach::Incomplete(title)),
            }
        }
        _ => By::Names,
    };
    let scope = Scope { collection, title, details, by };
    let mut read: Vec<&str> = scope.collection.natural_key.iter().chain(&scope.details).map(String::as_str).collect();
    match &scope.by {
        By::Names => read.extend(scope.names()),
        By::Title { field, .. } => read.push(field),
    }
    if !revised(query, &scope.collection.id, &read)? {
        return Ok(Reach::Incomplete(scope.title));
    }
    Ok(Reach::Read(Box::new(scope)))
}

impl Scope {
    /// The fields whose values the index of row names holds.
    fn names(&self) -> impl Iterator<Item = &str> {
        self.collection.fields.iter().filter(|(_, spec)| holds_names(spec)).map(|(name, _)| name.as_str())
    }

    /// `title_lookup._declared_hits`: the first rows that hold exactly this title in the field at `index`.
    fn titled(&self, query: &Query, index: i64, title: &str, limit: usize) -> Result<Vec<i64>, Reason> {
        let (table, index) = self.collection.stored.index(index).ok_or(Reason::CollectionShape)?;
        let made: Option<String> = query
            .conn
            .query_row("SELECT sql FROM sqlite_schema WHERE type='index' AND name=?", [&index], |row| row.get(0))
            .optional()
            .map_err(|error| query.failed(error))?;
        let keys = made.as_deref().and_then(|made| rows::index_terms(made, 1)).ok_or(Reason::CollectionShape)?;
        let [rank, tag, band, key] = keys[0][..] else { return Err(Reason::CollectionShape) };
        // The index is made by the store's own function.
        operand::register(query.conn, None).map_err(|error| query.failed(error))?;
        let mut statement = query
            .conn
            .prepare(&format!(
                "SELECT row_id FROM \"{table}\" INDEXED BY \"{index}\" WHERE ({rank})=0 AND ({tag})={} AND ({band})=0 \
                 AND ({key})=? ORDER BY row_id LIMIT ?",
                operand::STRING
            ))
            .map_err(|error| query.failed(error))?;
        let found = statement.query_map(params![title, limit as i64], |row| row.get(0));
        found.and_then(Iterator::collect).map_err(|error| query.failed(error))
    }
}

/// The names of one field that share a key of the title.
struct Group<'a> {
    scope: usize,
    field: String,
    key: &'a str,
    form: Form,
}

/// How a row holds the title, in the order of the answer: as it was typed, in another spelling, or without its article.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Form {
    Typed,
    Spelled,
    Short,
}

/// `title_lookup._name_groups`: the fields whose rows are few enough to show, or that hold titles, and what the reply
/// says of a value that more rows share, with the place of its collection. The values of a collection stand together.
fn groups<'a>(
    page: &Page, scopes: &[Scope], keys: &'a [String], index: &Connection, omitted: &mut HashSet<usize>,
) -> Result<(Vec<Group<'a>>, Vec<(usize, J)>), Reason> {
    let lost = |_: rusqlite::Error| page.query.control.refusal(Reason::TitleNames);
    let mut counted =
        index.prepare_cached("SELECT collection,field,flags,n FROM counts WHERE key=?").map_err(lost)?;
    let mut spelled = index
        .prepare_cached("SELECT DISTINCT spelling FROM names WHERE key=? AND collection=? AND field=? ORDER BY spelling")
        .map_err(lost)?;
    let (mut groups, mut shared) = (Vec::new(), Vec::<(usize, J)>::new());
    let mut before = HashMap::new();
    let mut used = 0;
    // A title that starts with a common word is looked for as it is typed first.
    for (key, form) in keys.iter().zip([Form::Spelled, Form::Short]) {
        let fields = counted
            .query_map([key], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?, row.get::<_, i64>(2)?, row.get::<_, i64>(3)?))
            })
            .and_then(Iterator::collect::<Result<Vec<_>, _>>)
            .map_err(lost)?;
        for (id, field, flags, rows) in fields {
            let Ok(at) = scopes.binary_search_by(|scope| scope.collection.id.as_str().cmp(&id)) else { continue };
            let scope = &scopes[at];
            let known = matches!(scope.by, By::Names) && scope.names().any(|name| name == field);
            // Each row with the whole title has the form without the article too, so an equal count adds no row.
            if omitted.contains(&at) || !known || before.insert((at, field.clone()), rows) == Some(rows) {
                continue;
            }
            if flags != 0 || rows <= MAX_ROWS {
                groups.push(Group { scope: at, field, key, form });
                continue;
            }
            let (mut spellings, mut size) = (Vec::new(), 0);
            let mut found = spelled.query([key, &id, &field]).map_err(lost)?;
            while let Some(row) = found.next().map_err(lost)? {
                let spelling = J::Str(row.get(0).map_err(lost)?);
                size += wire_bytes(&spelling);
                if used + size > page.lookup.page_bytes {
                    break;
                }
                spellings.push(spelling);
            }
            let value = J::obj([
                ("collection", page.collection(&scope.collection, &scope.title)),
                ("field", J::str(field.as_str())),
                ("rows", J::Int(rows)),
                ("filters", J::Arr(vec![J::obj([
                    ("column", J::str(field.as_str())), ("op", J::str("in")), ("value", J::Arr(spellings)),
                ])])),
            ]);
            // A non-empty array costs two extra bytes per item, including the brackets.
            let cost = wire_bytes(&value) + 2;
            if used + size > page.lookup.page_bytes || used + cost > page.lookup.page_bytes {
                omitted.insert(at);
                shared.retain(|(other, prior)| {
                    if *other == at {
                        used -= wire_bytes(prior) + 2;
                    }
                    *other != at
                });
                continue;
            }
            used += cost;
            let place = shared.iter().rposition(|(other, _)| *other == at).map_or(shared.len(), |last| last + 1);
            shared.insert(place, (at, value));
        }
    }
    Ok((groups, shared))
}

/// Where a row stands in the answer: by the form in which it holds the title, then by collection and row.
type Position = (Form, usize, i64);

/// `title_lookup._ranked_hits`: the first `limit` rows of each group, one more than the page holds. A row that
/// holds the title in several forms is found only in the first. The later forms are read only while the page may still
/// have room, for a value that very many rows share takes long to look through.
fn named(
    query: &Query, scopes: &[Scope], groups: &[Group], index: &Connection, title: &str, limit: usize,
    hits: &mut BTreeMap<Position, String>,
) -> Result<(), Reason> {
    let lost = |_: rusqlite::Error| query.control.refusal(Reason::TitleNames);
    let mut alike = index
        .prepare_cached(
            "SELECT row_id FROM names WHERE key=?1 AND collection=?2 AND field=?3 AND spelling=?4 \
             ORDER BY row_id LIMIT ?5",
        )
        .map_err(lost)?;
    let mut otherwise = index
        .prepare_cached(
            "SELECT row_id FROM names n WHERE key=?1 AND collection=?2 AND field=?3 AND spelling<>?4 \
             AND NOT EXISTS (SELECT 1 FROM names e WHERE e.collection=n.collection AND e.row_id=n.row_id \
             AND e.spelling=?4 AND e.field IN (SELECT value FROM json_each(?6))) ORDER BY row_id LIMIT ?5",
        )
        .map_err(lost)?;
    let mut without_article = index
        .prepare_cached(
            "SELECT row_id FROM names n WHERE key=?1 AND collection=?2 AND field=?3 \
             AND NOT EXISTS (SELECT 1 FROM names e WHERE e.collection=n.collection AND e.row_id=n.row_id \
             AND e.key=?4 AND e.field IN (SELECT value FROM json_each(?6))) ORDER BY row_id LIMIT ?5",
        )
        .map_err(lost)?;
    let whole = || groups.iter().filter(|group| group.form == Form::Spelled);
    // The first field that holds the name is the one that the reply gives.
    for group in whole() {
        // One row more than the page holds is enough to leave the search to Python.
        if hits.len() >= limit {
            return Ok(());
        }
        let id = &scopes[group.scope].collection.id;
        let exact = alike
            .query_map(params![group.key, id, group.field, title, limit as i64], |row| row.get::<_, i64>(0))
            .and_then(Iterator::collect::<Result<Vec<_>, _>>)
            .map_err(lost)?;
        for row_id in exact {
            hits.entry((Form::Typed, group.scope, row_id)).or_insert_with(|| group.field.clone());
        }
    }
    for form in [Form::Spelled, Form::Short] {
        // Beside a page that the forms before this one fill, any other row says that the answer goes on.
        let each = if hits.len() + 1 == limit { 1 } else { limit as i64 };
        for group in groups.iter().filter(|group| group.form == form) {
            if hits.len() >= limit {
                return Ok(());
            }
            let id = &scopes[group.scope].collection.id;
            let fields: Vec<&str> =
                whole().filter(|other| other.scope == group.scope).map(|other| other.field.as_str()).collect();
            let fields = serde_json::to_string(&fields).map_err(|_| Reason::TitleNames)?;
            let (statement, apart) = match form {
                Form::Short => (&mut without_article, whole().next().map_or(group.key, |other| other.key)),
                _ => (&mut otherwise, title),
            };
            let found = statement
                .query_map(params![group.key, id, group.field, apart, each, fields], |row| row.get::<_, i64>(0))
                .and_then(Iterator::collect::<Result<Vec<_>, _>>)
                .map_err(lost)?;
            for row_id in found {
                hits.entry((form, group.scope, row_id)).or_insert_with(|| group.field.clone());
            }
        }
    }
    Ok(())
}

/// The collection that the caller names. Python says of a name without one whether a file has it.
fn chosen(query: &Query, name: &Name) -> Result<String, Reason> {
    let (by, name) = match name {
        Name::Id(id) => ("collection_id", id),
        Name::Path(path) => ("manifest_path", path),
        Name::Title(key) => return query.titled(key)?.ok_or(Reason::NameUnresolved),
    };
    query
        .conn
        .query_row(
            &format!("SELECT collection_id FROM collections WHERE {by}=? AND type_name='records'"),
            [name],
            |row| row.get(0),
        )
        .optional()
        .map_err(|error| query.failed(error))?
        .ok_or(Reason::NameUnresolved)
}

/// `title_lookup._name_page`: the rows that the title names, and which collections were not searched whole.
fn by_names(
    query: &Query, lookup: &Lookup, wanted: &Wanted, limit: usize, rules: &Rules, index: &Connection,
) -> Result<(J, Vec<Record>), Reason> {
    let title = wanted.title.as_str();
    let coverage = rules
        .standing(index, query.conn)
        .map_err(|_| query.control.refusal(Reason::TitleNames))?
        .ok_or(Reason::TitleNames)?;
    let keys = rules.keys(title).map_err(|_| Reason::TitleNames)?;
    let only = wanted.collection.as_ref().map(|name| chosen(query, name)).transpose()?;
    // Python counts the collections that are files when the caller names none.
    let mut unchecked = if only.is_none() { query.state.file_titles()?.len() } else { 0 };
    let (mut behind, mut undeclared, mut unread) = (false, false, BTreeMap::new());
    let mut checked = HashSet::new();
    let mut scopes: Vec<Scope> = Vec::new();
    for listed in listed(query, only.as_deref())? {
        let standing = *coverage.collections.get(&listed.id).ok_or(Reason::TitleNames)?;
        // No name stands for a title of signs alone or for a very long one. Then the declared fields are all there is to
        // search, however the index stands to the collection.
        let held = matches!(standing, Standing::Current | Standing::Behind);
        let by_names = standing == Standing::Current && !keys.is_empty();
        let id = listed.id.clone();
        let reached = reach(query, listed, by_names)?;
        let whole = matches!(reached, Reach::Read(_)) && (by_names || held && keys.is_empty());
        if whole {
            checked.insert(scopes.len());
        } else {
            unchecked += 1;
            behind |= standing == Standing::Behind && !keys.is_empty();
            undeclared |= standing == Standing::Uncovered && matches!(reached, Reach::NotSetUp);
        }
        match reached {
            Reach::Read(scope) => scopes.push(*scope),
            Reach::Incomplete(title) => {
                unread.insert(id, title);
            }
            Reach::NotSetUp => {}
        }
    }

    let mut page = Page { query, lookup, matches: Vec::new(), records: Vec::new(), size: 0 };
    let mut omitted = HashSet::new();
    let (mut groups, mut shared) = groups(&page, &scopes, &keys, index, &mut omitted)?;
    // `title_lookup._name_page` drops a whole collection, including its earlier matches and release records.
    // Re-rank from the start: a group past the previous page boundary can now contribute a row.
    'retry: loop {
        groups.retain(|group| !omitted.contains(&group.scope));
        shared.retain(|(at, _)| !omitted.contains(at));
        page.matches.clear();
        page.records.clear();
        page.size = shared.iter().map(|(_, item)| wire_bytes(item) + 2).sum::<usize>().max(2);
        let mut hits = BTreeMap::new();
        for (at, scope) in scopes.iter().enumerate() {
            if omitted.contains(&at) {
                continue;
            }
            if let By::Title { field, index } = &scope.by {
                for row_id in scope.titled(query, *index, title, limit + 1)? {
                    hits.insert((Form::Typed, at, row_id), field.clone());
                }
            }
        }
        named(query, &scopes, &groups, index, title, limit + 1, &mut hits)?;
        let mut statements = HashMap::new();
        for ((form, at, row_id), field) in hits.iter().take(limit) {
            let Scope { collection, title: name, details, by } = &scopes[*at];
            let statement = match statements.entry(*at) {
                Entry::Occupied(held) => held.into_mut(),
                Entry::Vacant(free) => free.insert(query.whole_row(collection)?),
            };
            // An index cannot outlive the row's own value.
            let holds = |text: &str| match by {
                By::Title { .. } => text == title,
                By::Names => {
                    rules.keys(text).is_ok_and(|held| {
                        let now = match keys.first() {
                            _ if text == title => Form::Typed,
                            Some(key) if held.contains(key) => Form::Spelled,
                            _ => Form::Short,
                        };
                        now == *form && held.iter().any(|key| keys.contains(key))
                    })
                }
            };
            let hit = Hit { row_id: *row_id, field, named: true };
            let drop = match page.add(collection, name, details, statement, &hit, holds)? {
                Fit::Added => continue,
                Fit::TooLarge => *at,
                Fit::Displaced => shared.last().ok_or(Reason::TitleNames)?.0,
            };
            omitted.insert(drop);
            continue 'retry;
        }
        // A fitting prefix still needs Python's cursor.
        if hits.len() > limit {
            return Err(Reason::TitleNames);
        }
        break;
    }
    unchecked += omitted.intersection(&checked).count();
    let (sharing, shared): (Vec<usize>, Vec<J>) = shared.into_iter().unzip();
    let shared = J::Arr(shared);
    for at in sharing {
        page.names(&scopes[at].collection);
    }

    let (found, shares) = (!page.matches.is_empty(), shared != J::Arr(Vec::new()));
    let mut said = String::from(if found {
        "Found matching Records rows."
    } else if shares {
        "Several rows share this value. Use the filters to list them."
    } else if unchecked > 0 {
        "The title may still be stored."
    } else {
        "No row has this title in the fields checked."
    });
    if unchecked > 0 {
        let noun = if unchecked == 1 { "collection" } else { "collections" };
        said += &format!(" The lookup did not fully check {unchecked} Records {noun}.");
        if found || shares {
            said += " The title may still be stored there.";
        }
        if behind {
            said += " The name index is catching up. Try again shortly.";
        }
        if undeclared {
            said += " For stored collections outside the index, declare title_lookup with an index on the title.";
        }
        // Only omissions discovered during the search are named beside a match.
        if found || shares {
            unread.clear();
        }
        for &at in &omitted {
            let scope = &scopes[at];
            unread.insert(scope.collection.id.clone(), scope.title.clone());
        }
        if !unread.is_empty() {
            let more = unread.len().saturating_sub(NAMED);
            let names: Vec<_> = unread.values().take(NAMED).map(|name| format!("\"{name}\"")).collect();
            let more = if more > 0 { format!(" and {more} more") } else { String::new() };
            said += &format!(
                " Search {}{more} directly: call query_records with the collection, a filter and only the columns needed.",
                names.join(", ")
            );
        }
    }
    if !found {
        said += " The name index skips long text and links. Only declared title indexes can find titles over 300 \
                 characters or made only of signs, using their exact spelling.";
    }
    let covered = match (unchecked, scopes.len() == omitted.len()) {
        (0, _) => "complete",
        (_, false) => "partial",
        (_, true) => "unavailable",
    };
    let mut reply = vec![
        ("summary", J::Str(said)),
        ("coverage", J::str(covered)),
        ("matches", J::Arr(page.matches)),
    ];
    if shares {
        reply.push(("shared", shared));
    }
    Ok((J::Obj(reply.into_iter().map(|(name, value)| (name.to_owned(), value)).collect()), page.records))
}
