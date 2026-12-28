//! A title in the index of row names (`collection_store.title_lookup._name_page`): the rows that hold the title in any
//! field of text, in the spelling of the caller first. The worker builds the index after each save. While it lags, or
//! lacks a part, the whole answer is Python's, which says so and asks for a new build.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::path::PathBuf;

use rusqlite::Connection;
use serde::Deserialize;

use super::titles::{covers, declared, detailed, named, wire_bytes, Held, Lookup, Matches};
use super::{header_text, header_value, text_of, Collection, Kind, Name, Query};
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::recall::row_names::{Rules, MAX_ROWS};
use crate::rows::Stored;

/// `structured_collections.SQLITE_STORAGE`
const SQLITE_STORAGE: &str = "sqlite";

/// `state.records.titles.names`
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Index {
    pub file: PathBuf,
    rules: Rules,
    /// `row_name_index._schema_objects`: the type and the name of each part of the file.
    parts: Vec<(String, String)>,
    /// `QueryLimits.max_row_visits`
    max_visits: usize,
}

/// A collection whose rows the lookup finds and shows.
struct Scope {
    collection: Collection,
    title: String,
    /// The fields that tell namesakes apart: the natural key, then what the title's declaration names.
    details: Vec<String>,
}

/// A field that holds the title in some rows. `key` is the form of the title that found it.
struct Group<'a> {
    scope: usize,
    field: String,
    key: &'a str,
}

/// What the lookup did not check, for its summary.
#[derive(Default)]
struct Unchecked {
    collections: usize,
    /// One of them is outside the index and declares no title.
    undeclared: bool,
}

/// The collections whose rows the store has published for queries, each with the revisions of its fields, in one query
/// (`index_migrations.ready_native_layouts`, `query_freshness.uniform_bases`).
fn published(query: &Query, considered: &[Held]) -> Result<HashMap<String, String>, Reason> {
    let ids = J::Arr(considered.iter().map(|held| J::str(held.id.as_str())).collect()).canonical();
    let mut statement = query
        .conn
        .prepare(
            "SELECT p.collection_id,s.fields_json FROM query_projection_mappings p JOIN query_cursor_state s \
             ON s.collection_id=p.collection_id WHERE p.state='ready' \
             AND p.collection_id IN (SELECT value FROM json_each(?))",
        )
        .map_err(|error| query.failed(error))?;
    let rows = statement.query_map([ids], |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)));
    rows.and_then(Iterator::collect).map_err(|error| query.failed(error))
}

/// `title_lookup._scope`: the collections to look in. One that Python would call incomplete for a reason that this port
/// does not read leaves the answer to Python.
fn scopes(
    query: &Query, considered: Vec<Held>, outside: &HashSet<String>, unchecked: &mut Unchecked,
) -> Result<Vec<Scope>, Reason> {
    let control = query.control;
    let refused = || control.refusal(Reason::CollectionShape);
    let published = published(query, &considered)?;
    let mut scopes = Vec::new();
    for Held { id, manifest, derived, summary } in considered {
        let declaration = declared(&manifest, control).ok_or_else(refused)?;
        if outside.contains(&id) {
            // Python looks in such a collection by its declared title.
            if declaration.is_some_and(|declaration| declaration.indexed) {
                return Err(Reason::CollectionShape);
            }
            unchecked.collections += 1;
            unchecked.undeclared |= !derived;
            continue;
        }
        let storage = header_value(&manifest, "storage", control).ok_or_else(refused)?.ok_or_else(refused)?;
        let strategy = storage.get("strategy").and_then(text_of).ok_or_else(refused)?;
        // `governance.admits_all_native_summary_rows`: rows with files are released one by one, so Python looks in none.
        if !summary || strategy != SQLITE_STORAGE {
            unchecked.collections += 1;
            continue;
        }
        let title = header_text(&manifest, "title", control).ok_or_else(refused)?;
        let collection = query.collection(&Name::Id(id))?;
        if !query.released_whole(&collection)? {
            return Err(Reason::Governance);
        }
        let mut details = Vec::new();
        let mut refers = false;
        for name in &collection.natural_key {
            let spec = collection.field(name).ok_or(Reason::CollectionShape)?;
            refers |= spec.references.is_some();
            if !matches!(spec.kind, Kind::Array | Kind::Object) {
                details.push(name.clone());
            }
        }
        if refers {
            unchecked.collections += 1;
            continue;
        }
        for name in declaration.map(|declaration| declaration.details).unwrap_or_default() {
            if collection.field(&name).is_none() {
                return Err(Reason::CollectionShape);
            }
            if !details.contains(&name) {
                details.push(name);
            }
        }
        let scope = Scope { collection, title, details };
        let read: Vec<&str> = scope
            .collection
            .natural_key
            .iter()
            .chain(&scope.details)
            .map(String::as_str)
            .chain(scope.fields())
            .collect();
        let native = matches!(scope.collection.stored, Stored::Native(_));
        if !native || published.get(&scope.collection.id).is_none_or(|revisions| !covers(revisions, &read)) {
            return Err(Reason::CollectionShape);
        }
        scopes.push(scope);
    }
    Ok(scopes)
}

impl Scope {
    /// `record_word_index.indexable_fields`: the fields whose text the index holds.
    fn fields(&self) -> impl Iterator<Item = &str> {
        let texts = self.collection.fields.iter();
        texts.filter(|(_, spec)| spec.kind == Kind::String && spec.references.is_none()).map(|(name, _)| name.as_str())
    }
}

/// `title_lookup._name_groups`: the fields that hold the title, and beside them each value that too many rows share to
/// be a name, with its collection.
fn groups<'a>(
    query: &Query, lookup: &Lookup, index: &Connection, scopes: &[Scope], keys: &'a [String],
) -> Result<(Vec<Group<'a>>, Vec<(usize, J)>), Reason> {
    let failed = |error| query.failed(error);
    let mut counts = index
        .prepare("SELECT collection,field,flags,n FROM counts WHERE key=? ORDER BY collection,field")
        .map_err(failed)?;
    let mut spelled = index
        .prepare("SELECT DISTINCT spelling FROM names WHERE key=? AND collection=? AND field=? ORDER BY spelling")
        .map_err(failed)?;
    let (mut found, mut shared, mut seen) = (Vec::new(), Vec::new(), HashSet::new());
    // The title as it was typed goes first, and a field that holds it is not read again for the other form.
    for key in keys {
        let counted = counts
            .query_map([key], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?, row.get::<_, i64>(2)?, row.get::<_, i64>(3)?))
            })
            .and_then(Iterator::collect::<Result<Vec<_>, _>>)
            .map_err(failed)?;
        for (id, field, flags, rows) in counted {
            let Some(at) = scopes.iter().position(|scope| scope.collection.id == id) else { continue };
            let scope = &scopes[at];
            if !scope.fields().any(|name| name == field) || !seen.insert((at, field.clone())) {
                continue;
            }
            if flags != 0 || rows <= MAX_ROWS {
                found.push(Group { scope: at, field, key });
                continue;
            }
            let spellings = spelled
                .query_map([key.as_str(), &id, &field], |row| row.get::<_, String>(0))
                .and_then(Iterator::collect::<Result<Vec<_>, _>>)
                .map_err(failed)?;
            let spellings: Vec<J> = spellings.into_iter().map(J::Str).collect();
            if spellings.iter().map(wire_bytes).sum::<usize>() > lookup.page_bytes {
                return Err(Reason::PageUnported);
            }
            let value = J::obj([
                ("collection", named(query, &scope.collection, &scope.title)),
                ("field", J::str(field.as_str())),
                ("rows", J::Int(rows)),
                (
                    "filters",
                    J::Arr(vec![J::obj([
                        ("column", J::str(field)),
                        ("op", J::str("in")),
                        ("value", J::Arr(spellings)),
                    ])]),
                ),
            ]);
            shared.push((at, value));
        }
    }
    Ok((found, shared))
}

/// `title_lookup._name_hits`, sorted: each row once, by whether it spells the title otherwise, then by its collection
/// and its id, with the first field that holds the title. At most the first `limit` rows of each field are read.
fn hits<'a>(
    query: &Query, index: &Connection, names: &Index, scopes: &[Scope], groups: &'a [Group<'a>], title: &str, limit: usize,
) -> Result<BTreeMap<(bool, usize, i64), &'a Group<'a>>, Reason> {
    let failed = |error| query.failed(error);
    let mut same = index
        .prepare(
            "SELECT row_id FROM names WHERE key=?1 AND collection=?2 AND field=?3 AND spelling=?4 \
             ORDER BY row_id LIMIT ?6",
        )
        .map_err(failed)?;
    let mut other = index
        .prepare(
            "SELECT row_id FROM names n WHERE key=?1 AND collection=?2 AND field=?3 AND spelling<>?4 \
             AND NOT EXISTS (SELECT 1 FROM names e WHERE e.collection=n.collection AND e.row_id=n.row_id \
             AND e.spelling=?4 AND e.field IN (SELECT value FROM json_each(?5))) ORDER BY row_id LIMIT ?6",
        )
        .map_err(failed)?;
    let (mut found, mut visits) = (BTreeMap::new(), 0);
    for (different, statement) in [(false, &mut same), (true, &mut other)] {
        for group in groups {
            let beside = groups.iter().filter(|other| other.scope == group.scope);
            let fields = J::Arr(beside.map(|other| J::str(other.field.as_str())).collect()).canonical();
            let rows = statement
                .query_map(
                    rusqlite::params![
                        group.key, scopes[group.scope].collection.id, group.field, title, fields, limit as i64
                    ],
                    |row| row.get::<_, i64>(0),
                )
                .and_then(Iterator::collect::<Result<Vec<_>, _>>)
                .map_err(failed)?;
            visits += rows.len();
            if visits > names.max_visits {
                return Err(Reason::PageUnported);
            }
            for row_id in rows {
                found.entry((different, group.scope, row_id)).or_insert(group);
            }
        }
    }
    Ok(found)
}

/// The summary of `title_lookup._name_page`.
fn summary(matched: bool, shared: bool, unchecked: &Unchecked) -> String {
    let count = unchecked.collections;
    let mut said = match (matched, shared, count) {
        (true, ..) => "Found matching Records rows.",
        (_, true, _) => "Several rows share this value. Use the filters to list them.",
        (.., 0) => "No row has this title in the fields checked.",
        _ => "The title may still be stored.",
    }
    .to_owned();
    if count > 0 {
        let noun = if count == 1 { "collection" } else { "collections" };
        said.push_str(&format!(" The lookup did not fully check {count} Records {noun}."));
        if matched || shared {
            said.push_str(" The title may still be stored there.");
        }
        if unchecked.undeclared {
            said.push_str(
                " For stored collections outside the index, declare title_lookup with an index on the title.",
            );
        }
    }
    if !matched {
        said.push_str(
            " The name index skips long text and links. Only declared title indexes can find titles over 300 characters \
             or made only of signs, using their exact spelling.",
        );
    }
    said
}

#[expect(clippy::too_many_arguments, reason = "the lookup, its index and what the caller asked for")]
pub(super) fn serve(
    query: &Query, lookup: &Lookup, names: &Index, index: &Connection, title: &str, limit: usize, one: bool,
    considered: Vec<Held>,
) -> Result<(J, Vec<Record>), Reason> {
    let failed = |error| query.failed(error);
    let mut parts = index.prepare("SELECT type,name FROM sqlite_schema").map_err(failed)?;
    let held = parts
        .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
        .and_then(Iterator::collect::<Result<HashSet<(String, String)>, _>>)
        .map_err(failed)?;
    if !names.parts.iter().all(|part| held.contains(part)) {
        return Err(Reason::IndexBehind);
    }
    let behind = |_| query.control.refusal(Reason::IndexBehind);
    let outside = names.rules.coverage(index, query.conn).map_err(behind)?;
    let keys = names.rules.keys(title)?;
    if keys.is_empty() {
        return Err(Reason::TitleNames);
    }

    // Python counts the collections that are files when the caller names none.
    let mut unchecked =
        Unchecked { collections: if one { 0 } else { query.state.file_titles.len() }, undeclared: false };
    let scopes = scopes(query, considered, &outside, &mut unchecked)?;
    let (groups, shared) = groups(query, lookup, index, &scopes, &keys)?;
    let mut told: BTreeSet<usize> = shared.iter().map(|(scope, _)| *scope).collect();
    let any_shared = !shared.is_empty();
    let shared = J::Arr(shared.into_iter().map(|(_, value)| value).collect());
    let mut matches = Matches { shown: Vec::new(), records: Vec::new(), size: wire_bytes(&shared) };
    if matches.size > lookup.page_bytes {
        return Err(Reason::PageUnported);
    }
    let hits = hits(query, index, names, &scopes, &groups, title, limit + 1)?;
    // The next page needs a cursor that only Python can make.
    if hits.len() > limit {
        return Err(Reason::PageUnported);
    }
    told.extend(hits.keys().map(|(_, scope, _)| *scope));
    for scope in told {
        matches.of(&scopes[scope].collection);
    }
    for ((different, _, row_id), group) in hits {
        let scope = &scopes[group.scope];
        let mut whole_row = query.whole_row(&scope.collection)?;
        let (key, held, part) =
            detailed(query, &scope.collection, &mut whole_row, row_id, &group.field, &scope.details)?;
        let J::Str(text) = &held else { return Err(Reason::PageUnported) };
        // The row must still hold what the index says of it.
        if (text != title) != different || !names.rules.keys(text)?.iter().any(|key| keys.contains(key)) {
            return Err(Reason::PageUnported);
        }
        matches.add(query, lookup, &scope.collection, &scope.title, key, &part, held, Some(&group.field))?;
    }

    let coverage = match (unchecked.collections, scopes.is_empty()) {
        (0, _) => "complete",
        (_, false) => "partial",
        (_, true) => "unavailable",
    };
    let Matches { shown, records, .. } = matches;
    let mut reply = vec![
        ("summary", J::Str(summary(!shown.is_empty(), any_shared, &unchecked))),
        ("coverage", J::str(coverage)),
        ("matches", J::Arr(shown)),
    ];
    if any_shared {
        reply.push(("shared", shared));
    }
    Ok((J::obj(reply), records))
}
