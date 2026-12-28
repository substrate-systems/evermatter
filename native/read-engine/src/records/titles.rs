//! `query_records` with a title: the rows that hold exactly this title, over every collection whose manifest says which
//! field its titles are in. Python's path is `collection_store.title_lookup.lookup`. A collection that Python would
//! count as only partly readable leaves the whole answer to Python, and so does a page that needs a cursor.
//!
//! While the worker keeps an index of row names, `names` finds the rows by it instead.

use std::path::Path;

use rusqlite::{Connection, OptionalExtension, Statement};
use serde::Deserialize;

use super::{
    age_members, header_text, header_value, names, text_of, Collection, Kept, Kind, Name, Query, Shown, PENDING_CREATE,
};
use crate::filters::{Filter, Op};
use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Record};
use crate::store::Control;
use crate::yaml::Y;

/// `state.records.titles`, from the constants of `title_lookup` that a lookup reads.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Lookup {
    /// None while the worker keeps no index of row names, or may not search it for this caller.
    names: Option<names::Index>,
    /// `ir.Page().limit` and `_MAX_PAGE`.
    default_rows: usize,
    max_rows: usize,
    /// `structured_collections._MAX_DISCOVERY_CANDIDATES`.
    max_collections: i64,
    /// `_PAGE_WIRE_BYTES`.
    pub(super) page_bytes: usize,
    /// `structured_collections.RECORD_REF_PREFIX`.
    record_prefix: String,
    /// The `_SUMMARIES` of `TITLE_LOOKUP_NOT_SET_UP` and `TITLE_LOOKUP_UNSUPPORTED`.
    not_set_up: String,
    unsupported: String,
}

impl Lookup {
    /// The file of the index of row names.
    pub(super) fn index(&self) -> Option<&Path> {
        self.names.as_ref().map(|names| names.file.as_path())
    }
}

/// The arguments of the leaf action `find_title`.
pub(super) struct Wanted {
    pub title: String,
    pub collection: Option<Name>,
    pub limit: Option<i64>,
}

/// `structured_collections._parse_title_lookup`: the title's field and the details that tell namesakes apart.
pub(super) struct Declared {
    field: String,
    pub details: Vec<String>,
    /// The title alone has the index that a lookup reads.
    pub indexed: bool,
}

/// The inner None is a collection without a declaration.
pub(super) fn declared(manifest: &str, control: &Control) -> Option<Option<Declared>> {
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
    // `query_engine.indexes.normalize_indexes`
    let mut keys = Vec::new();
    match header_value(manifest, "indexes", control)? {
        None => {}
        Some(Y::Map(indexes)) => {
            for (_, index) in &indexes {
                let Some(Y::Seq(fields)) = index.get("keys") else { return None };
                keys.push(fields.iter().map(|key| text_of(key.get("field")?)).collect::<Option<Vec<_>>>()?);
            }
        }
        Some(_) => return None,
    }
    let schema = header_value(manifest, "item_schema", control)??;
    let spec = schema.get("fields")?.get(&field)?;
    let flagged = ["filterable", "sortable"].iter().any(|flag| spec.get(flag) == Some(&Y::Bool(true)));
    let covered = keys.iter().any(|fields| fields.first() == Some(&field));
    let indexed = keys.iter().any(|fields| *fields == [field.as_str()]) || (flagged && !covered);
    Some(Some(Declared { field, details, indexed }))
}

/// Whether the store has published an index on the title alone.
fn indexed(query: &Query, id: &str, title: &str) -> Result<bool, Reason> {
    query.exists(
        "SELECT 1 FROM query_projection_mappings p,json_each(p.plan_json,'$.indexes') x \
         WHERE p.collection_id=?1 AND p.state='ready' AND json_array_length(x.value,'$.keys')=1 \
         AND json_extract(x.value,'$.keys[0].field')=?2 AND json_extract(x.value,'$.keys[0].fold') IS NULL",
        [id, title],
    )
}

/// Whether the store has published a revision for each field that the reply depends on.
fn revised(query: &Query, id: &str, read: &[&str]) -> Result<bool, Reason> {
    let revisions: Option<String> = query
        .conn
        .query_row("SELECT fields_json FROM query_cursor_state WHERE collection_id=?", [id], |row| row.get(0))
        .optional()
        .map_err(|error| query.failed(error))?;
    Ok(revisions.is_some_and(|revisions| covers(&revisions, read)))
}

/// Whether the published revisions of a collection name each of these fields.
pub(super) fn covers(revisions: &str, read: &[&str]) -> bool {
    J::from_canonical(revisions).is_some_and(|fields| read.iter().all(|name| fields.get(name).is_some()))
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

pub(super) fn wire_bytes(value: &J) -> usize {
    let mut text = String::new();
    value.write_compact(&mut text, false);
    text.len() + spaces(value)
}

/// `title_lookup._unchecked_note`: the visible collections that the lookup left out.
fn left_out(not_set_up: usize, unsupported: usize) -> String {
    let mut parts = Vec::new();
    for (count, one, more) in [
        (not_set_up, "is not set up for exact-title lookup", "are not set up for exact-title lookup"),
        (unsupported, "cannot use exact-title lookup", "cannot use exact-title lookup"),
    ] {
        if count > 0 {
            let plural = if count > 1 { "s" } else { "" };
            let noun = if parts.is_empty() { format!(" Records collection{plural}") } else { String::new() };
            parts.push(format!("{count}{noun} {}", if count > 1 { more } else { one }));
        }
    }
    if parts.is_empty() { String::new() } else { format!(" {}.", parts.join(" and ")) }
}

/// A Records collection that the lookup considers.
pub(super) struct Held {
    pub id: String,
    pub manifest: String,
    pub derived: bool,
    /// Its rows have no files.
    pub summary: bool,
}

/// The one Records collection, or all of them, by their ids.
fn considered(query: &Query, only: Option<&str>) -> Result<Vec<Held>, Reason> {
    let state = query.state;
    let mut statement = query
        .conn
        .prepare(
            "SELECT c.collection_id,m.manifest_text,c.derived,c.view_mode='summary',c.manifest_path,c.source_path \
             FROM collections c JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
             WHERE c.type_name='records' AND (?1 IS NULL OR c.collection_id=?1) ORDER BY c.collection_id",
        )
        .map_err(|error| query.failed(error))?;
    let rows = statement
        .query_map([only], |row| {
            let held = Held { id: row.get(0)?, manifest: row.get(1)?, derived: row.get(2)?, summary: row.get(3)? };
            Ok((held, row.get::<_, String>(4)?, row.get::<_, String>(5)?))
        })
        .and_then(Iterator::collect::<Result<Vec<_>, _>>)
        .map_err(|error| query.failed(error))?;
    let mut seen = Vec::with_capacity(rows.len());
    for (held, path, source) in rows {
        if !state.admitted.contains(&held.id) {
            return Err(Reason::StoreClosed);
        }
        let folder = path.rsplit_once('/').map_or("", |(folder, _)| folder);
        let tombstones = state.tombstones.as_deref().ok_or(Reason::Governance)?;
        if !links::untouched(tombstones, &held.id, &[folder, &source]) {
            return Err(Reason::Governance);
        }
        seen.push(held);
    }
    Ok(seen)
}

/// The matches of a page so far, and what they take of its bytes.
pub(super) struct Matches {
    pub shown: Vec<J>,
    pub records: Vec<Record>,
    pub size: usize,
}

impl Matches {
    /// The next match, whose title stands in `field` where the reply names it.
    #[expect(clippy::too_many_arguments, reason = "the parts of one row of the reply")]
    pub fn add(
        &mut self, query: &Query, lookup: &Lookup, collection: &Collection, name: &str, key: String, part: &Shown,
        title: J, field: Option<&str>,
    ) -> Result<(), Reason> {
        let mut row = vec![
            ("title".to_owned(), title),
            ("details".to_owned(), J::Obj(part.row.clone())),
            ("collection".to_owned(), named(query, collection, name)),
            ("record_ref".to_owned(), J::Str(format!("{}{}/{key}", lookup.record_prefix, collection.id))),
        ];
        row.extend(field.map(|field| ("field".to_owned(), J::str(field))));
        let age = age_members(collection);
        // `row_ages.reserve_bytes`: the members of the widest age and a comma for each.
        self.size += wire_bytes(&J::Obj(row.clone())) + J::Obj(age.clone()).canonical().len() - 2 + age.len()
            + if self.shown.is_empty() { 0 } else { 2 };
        if self.size > lookup.page_bytes {
            return Err(Reason::PageUnported);
        }
        query.mark(collection, part, &mut row)?;
        self.records.push(Record {
            path: collection.path.clone(),
            unit: key,
            revision: part.row_version,
            fragment: String::new(),
            whole: false,
        });
        self.shown.push(J::Obj(row));
        Ok(())
    }

    /// The reply shows something of the collection itself.
    pub fn of(&mut self, collection: &Collection) {
        self.records.push(Record {
            path: collection.path.clone(),
            unit: collection.id.clone(),
            revision: collection.revision,
            fragment: String::new(),
            whole: false,
        });
    }
}

/// A collection as a match names it.
pub(super) fn named(query: &Query, collection: &Collection, name: &str) -> J {
    J::obj([("title", J::str(name)), ("ref", J::Str(format!("{}{}", query.state.ref_prefix, collection.id)))])
}

pub(super) fn serve(
    query: &Query, lookup: &Lookup, index: Option<&Connection>, wanted: &Wanted,
) -> Result<(J, Vec<Record>), Reason> {
    let state = query.state;
    let limit = match wanted.limit {
        None => Some(lookup.default_rows),
        Some(limit) => usize::try_from(limit).ok().filter(|limit| (1..=lookup.max_rows).contains(limit)),
    };
    let limit = limit.ok_or(Reason::ArgsUnported)?;
    let title = J::str(wanted.title.as_str());
    if wanted.title.is_empty() || wanted.title.len() > lookup.page_bytes {
        return Err(Reason::ArgsUnported);
    }
    if query.exists(PENDING_CREATE, [])? {
        return Err(Reason::StoreClosed);
    }
    if query.exists("SELECT 1 FROM collections LIMIT 1 OFFSET ?", [lookup.max_collections])? {
        return Err(Reason::CollectionShape);
    }
    if let Some(names) = &lookup.names {
        let index = index.ok_or(Reason::BadFrame)?;
        let only = wanted.collection.as_ref().map(|name| query.collection(name)).transpose()?.map(|named| named.id);
        let considered = considered(query, only.as_deref())?;
        return names::serve(query, lookup, names, index, &wanted.title, limit, only.is_some(), considered);
    }
    let only = wanted.collection.as_ref().map(|name| query.without_tables(name)).transpose()?.map(|named| named.id);

    let mut not_set_up = 0;
    // Python counts the collections that are files when the caller names none.
    let unsupported = if only.is_none() { state.file_titles.len() } else { 0 };
    let mut searched = Vec::new();
    for Held { id, manifest, .. } in considered(query, only.as_deref())? {
        let refused = || query.control.refusal(Reason::CollectionShape);
        let titled = declared(&manifest, query.control).ok_or_else(refused)?.filter(|titled| titled.indexed);
        let Some(Declared { field, details, .. }) = titled else {
            not_set_up += 1;
            continue;
        };
        let name = header_text(&manifest, "title", query.control).ok_or_else(refused)?;
        let collection = query.without_tables(&Name::Id(id))?;
        if !query.released_whole(&collection)? {
            return Err(Reason::Governance);
        }
        let read: Vec<&str> =
            collection.natural_key.iter().chain(&details).chain([&field]).map(String::as_str).collect();
        let plain = |name: &&str| collection.field(name).is_some_and(|spec| spec.references.is_none());
        let text = collection.field(&field).is_some_and(|spec| spec.kind == Kind::String);
        if collection.kept != Kept::Summary || !text || !read.iter().all(plain)
            || !indexed(query, &collection.id, &field)? || !revised(query, &collection.id, &read)?
        {
            return Err(Reason::CollectionShape);
        }
        searched.push((collection, name, field, details));
    }

    if searched.is_empty() {
        let (code, summary) = match (not_set_up, unsupported) {
            (0, 0) => {
                let reply = [
                    ("summary", J::str("No Records collections are available to check.")),
                    ("coverage", J::str("complete")),
                    ("matches", J::Arr(Vec::new())),
                ];
                return Ok((J::obj(reply), Vec::new()));
            }
            (0, _) => ("TITLE_LOOKUP_UNSUPPORTED", &lookup.unsupported),
            _ => ("TITLE_LOOKUP_NOT_SET_UP", &lookup.not_set_up),
        };
        let reply = [
            ("summary", J::str(summary.as_str())),
            ("coverage", J::str("unavailable")),
            ("matches", J::Arr(Vec::new())),
            ("diagnostics", J::obj([("code", J::str(code))])),
        ];
        return Ok((J::obj(reply), Vec::new()));
    }

    let mut matches = Matches { shown: Vec::new(), records: Vec::new(), size: 2 };
    for (collection, name, field, details) in &searched {
        let filter = Filter::new(field.clone(), Op::Eq, &title, true).map_err(|_| Reason::ArgsUnported)?;
        let found = query.select(collection, &[filter], None, false, 0..limit + 1 - matches.shown.len(), 0)?;
        // The next page needs a cursor that only Python can make.
        if matches.shown.len() + found.page.len() > limit {
            return Err(Reason::PageUnported);
        }
        if !found.page.is_empty() {
            matches.of(collection);
        }
        let mut whole_row = query.whole_row(collection)?;
        for row_id in found.page {
            let (key, held, part) = detailed(query, collection, &mut whole_row, row_id, field, details)?;
            if held != title {
                return Err(Reason::PageUnported);
            }
            matches.add(query, lookup, collection, name, key, &part, held, None)?;
        }
    }

    let Matches { shown: matches, records, .. } = matches;
    let partial = not_set_up + unsupported > 0;
    let said = if matches.is_empty() {
        "Found no matching title in the collections checked."
    } else {
        "Found matching Records rows."
    };
    let reply = [
        ("summary", J::Str(format!("{said}{}", left_out(not_set_up, unsupported)))),
        ("coverage", J::str(if partial { "partial" } else { "complete" })),
        ("matches", J::Arr(matches)),
    ];
    Ok((J::obj(reply), records))
}

/// A matching row's key, its title and its details, in the order that the store keeps its fields in.
pub(super) fn detailed(
    query: &Query, collection: &Collection, statement: &mut Statement, row_id: i64, field: &str, details: &[String],
) -> Result<(String, J, Shown), Reason> {
    let (head, stored) = query.stored_row(statement, collection, row_id)?;
    let J::Obj(mut row) = stored else { return Err(Reason::PageUnported) };
    let title = row.iter().find(|(name, _)| name == field).map(|(_, held)| held.clone()).ok_or(Reason::PageUnported)?;
    row.retain(|(name, _)| details.contains(name));
    let source = (collection.path.clone(), String::new());
    Ok((
        head.key,
        title,
        Shown { row_version: head.row_version, row, source, changed: head.changed, bounded: head.bounded },
    ))
}
