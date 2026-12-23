//! `query_records` with a title: the rows that hold exactly this title, over every collection whose manifest says which
//! field its titles are in. Python's path is `collection_store.title_lookup.lookup`. A collection that Python would
//! count as only partly readable leaves the whole answer to Python, and so does a page that needs a cursor.

use rusqlite::OptionalExtension;
use serde::Deserialize;

use super::{age_members, header_text, header_value, text_of, Collection, Kept, Kind, Lacks, Name, Query, Shown, PENDING_CREATE};
use crate::filters::{Filter, Op};
use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Record};
use crate::yaml::Y;

/// `state.records.titles`, from the constants of `title_lookup` that a lookup reads.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Lookup {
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

/// The arguments of the leaf action `find_title`.
pub(super) struct Wanted {
    pub title: String,
    pub collection: Option<Name>,
    pub limit: Option<i64>,
}

/// `structured_collections._parse_title_lookup`: the title's field and the details that tell namesakes apart. The inner
/// None is a collection without a declaration, or without the index on the title alone that a lookup reads.
fn declared(manifest: &str) -> Option<Option<(String, Vec<String>)>> {
    let declaration = match header_value(manifest, "title_lookup")? {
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
    match header_value(manifest, "indexes")? {
        None => {}
        Some(Y::Map(indexes)) => {
            for (_, index) in &indexes {
                let Some(Y::Seq(fields)) = index.get("keys") else { return None };
                keys.push(fields.iter().map(|key| text_of(key.get("field")?)).collect::<Option<Vec<_>>>()?);
            }
        }
        Some(_) => return None,
    }
    let schema = header_value(manifest, "item_schema")??;
    let spec = schema.get("fields")?.get(&field)?;
    let flagged = ["filterable", "sortable"].iter().any(|flag| spec.get(flag) == Some(&Y::Bool(true)));
    let covered = keys.iter().any(|fields| fields.first() == Some(&field));
    let indexed = keys.iter().any(|fields| *fields == [field.as_str()]) || (flagged && !covered);
    Some(indexed.then_some((field, details)))
}

/// Whether the store has published what Python's lookup reads of the collection: an index on the title alone, and a
/// revision for each field that the reply depends on.
fn ready(query: &Query, id: &str, title: &str, read: &[&str]) -> Result<bool, Reason> {
    let indexed = query.exists(
        "SELECT 1 FROM query_projection_mappings p,json_each(p.plan_json,'$.indexes') x \
         WHERE p.collection_id=?1 AND p.state='ready' AND json_array_length(x.value,'$.keys')=1 \
         AND json_extract(x.value,'$.keys[0].field')=?2 AND json_extract(x.value,'$.keys[0].fold') IS NULL",
        [id, title],
    )?;
    let revisions: Option<String> = query
        .conn
        .query_row("SELECT fields_json FROM query_cursor_state WHERE collection_id=?", [id], |row| row.get(0))
        .optional()
        .map_err(|error| query.failed(error))?;
    let revisions = revisions.as_deref().and_then(J::from_canonical);
    Ok(indexed && revisions.is_some_and(|fields| read.iter().all(|name| fields.get(name).is_some())))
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

pub(super) fn serve(query: &Query, lookup: &Lookup, wanted: &Wanted) -> Result<(J, Vec<Record>), Reason> {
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
    let only = wanted.collection.as_ref().map(|name| query.collection(name)).transpose()?.map(|named| named.id);
    let mut statement = query
        .conn
        .prepare(
            "SELECT c.collection_id,c.manifest_path,c.source_path,m.manifest_text FROM collections c \
             JOIN collection_manifests m ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
             WHERE c.type_name='records' AND (?1 IS NULL OR c.collection_id=?1) ORDER BY c.collection_id",
        )
        .map_err(|error| query.failed(error))?;
    let rows = statement
        .query_map([&only], |row| Ok([row.get::<_, String>(0)?, row.get(1)?, row.get(2)?, row.get(3)?]))
        .and_then(Iterator::collect::<Result<Vec<_>, _>>)
        .map_err(|error| query.failed(error))?;

    let mut not_set_up = 0;
    // Python counts the collections that are files when the caller names none.
    let unsupported = if only.is_none() { state.file_titles.len() } else { 0 };
    let mut searched = Vec::new();
    for [id, path, source, manifest] in rows {
        if !state.admitted.contains(&id) {
            return Err(Reason::StoreClosed);
        }
        let folder = path.rsplit_once('/').map_or("", |(folder, _)| folder);
        let tombstones = state.tombstones.as_deref().ok_or(Reason::Governance)?;
        if !links::untouched(tombstones, &id, &[folder, &source]) {
            return Err(Reason::Governance);
        }
        let Some((field, details)) = declared(&manifest).ok_or(Reason::CollectionShape)? else {
            not_set_up += 1;
            continue;
        };
        let name = header_text(&manifest, "title").ok_or(Reason::CollectionShape)?;
        let collection = query.collection(&Name::Id(id))?;
        if !query.released_whole(&collection)? {
            return Err(Reason::Governance);
        }
        let read: Vec<&str> =
            collection.natural_key.iter().chain(&details).chain([&field]).map(String::as_str).collect();
        let plain = |name: &&str| collection.field(name).is_some_and(|spec| spec.references.is_none());
        let text = collection.field(&field).is_some_and(|spec| spec.kind == Kind::String);
        if collection.kept != Kept::Summary || !text || !read.iter().all(plain)
            || !ready(query, &collection.id, &field, &read)?
        {
            return Err(Reason::CollectionShape);
        }
        searched.push((collection, name, field, details));
    }

    let mut lacks = Lacks::new(state.pending_saves);
    if searched.is_empty() {
        let (code, summary) = match (not_set_up, unsupported) {
            (0, 0) => {
                let reply = [
                    ("summary", J::str("No Records collections are available to check.")),
                    ("coverage", J::str("complete")),
                    ("matches", J::Arr(Vec::new())),
                ];
                return Ok((J::obj(lacks.member().into_iter().chain(reply)), Vec::new()));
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
        return Ok((J::obj(lacks.member().into_iter().chain(reply)), Vec::new()));
    }

    let (mut matches, mut records, mut size) = (Vec::new(), Vec::new(), 2);
    let mut unread = Vec::new();
    for (collection, name, field, details) in &searched {
        let filter = Filter::new(field.clone(), Op::Eq, &title, true).map_err(|_| Reason::ArgsUnported)?;
        let found = query.select(collection, &[filter], None, false, 0..limit + 1 - matches.len(), 0)?;
        if found.cut_after.is_some() {
            unread.push(J::str(name.as_str()));
        }
        // The next page needs a cursor that only Python can make.
        if matches.len() + found.page.len() > limit {
            return Err(Reason::PageUnported);
        }
        if !found.page.is_empty() {
            records.push(Record {
                path: collection.path.clone(),
                unit: collection.id.clone(),
                revision: collection.revision,
                fragment: String::new(),
                whole: false,
            });
        }
        let mut whole_row = query.whole_row(collection)?;
        for row_id in found.page {
            let (key, part) = detailed(query, collection, &mut whole_row, row_id, &title, field, details)?;
            let mut row = vec![
                ("title".to_owned(), title.clone()),
                ("details".to_owned(), J::Obj(part.row.clone())),
                ("collection".to_owned(), J::obj([
                    ("title", J::str(name.as_str())),
                    ("ref", J::Str(format!("{}{}", state.ref_prefix, collection.id))),
                ])),
                ("record_ref".to_owned(), J::Str(format!("{}{}/{key}", lookup.record_prefix, collection.id))),
            ];
            let age = age_members(collection);
            // `row_ages.reserve_bytes`: the members of the widest age and a comma for each.
            size += wire_bytes(&J::Obj(row.clone())) + J::Obj(age.clone()).canonical().len() - 2 + age.len()
                + if matches.is_empty() { 0 } else { 2 };
            if size > lookup.page_bytes {
                return Err(Reason::PageUnported);
            }
            query.mark(collection, &part, &mut row)?;
            records.push(Record {
                path: collection.path.clone(),
                unit: key,
                revision: part.row_version,
                fragment: String::new(),
                whole: false,
            });
            matches.push(J::Obj(row));
        }
    }

    if unread.len() == searched.len() && matches.is_empty() {
        return Err(Reason::Deadline);
    }
    let partial = not_set_up + unsupported + unread.len() > 0;
    if !unread.is_empty() {
        lacks.add(
            format!(
                "The time for this call ended before {} collections were searched in full, so a row with this title can \
                 be missing. Name one of them in `collection` to search it alone.",
                unread.len()
            ),
            ("unsearched", J::Arr(unread)),
        );
    }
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
    Ok((J::obj(lacks.member().into_iter().chain(reply)), records))
}

/// A matching row's key and its details, in the order that the store keeps its fields in.
fn detailed(
    query: &Query, collection: &Collection, statement: &mut rusqlite::Statement, row_id: i64, title: &J, field: &str,
    details: &[String],
) -> Result<(String, Shown), Reason> {
    let (head, stored) = query.stored_row(statement, collection, row_id)?;
    let J::Obj(mut row) = stored else { return Err(Reason::PageUnported) };
    if row.iter().find(|(name, _)| name == field).map(|(_, held)| held) != Some(title) {
        return Err(Reason::PageUnported);
    }
    row.retain(|(name, _)| details.contains(name));
    let source = (collection.path.clone(), String::new());
    Ok((
        head.key,
        Shown { row_version: head.row_version, row, source, changed: head.changed, bounded: head.bounded },
    ))
}
