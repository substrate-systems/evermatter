//! The derived rows of a save, written in the save's own transaction as Python's derivation writes them
//! (`vault_store.derive._Derivation`). Whoever reads next, in any process, finds what was saved.
//!
//! A step of one page may read what the step before it left of every other page of the save, so each step goes over all
//! pages before the next one begins.

use std::collections::BTreeSet;
use std::sync::Arc;

use rusqlite::types::ValueRef;
use rusqlite::{params_from_iter, Connection, OptionalExtension, ToSql};

use super::canonical::exists;
use super::moved::{self, Paths};
use super::{lineage, names, parts, Refusal};
use crate::derive::graph::path_keys;
use crate::derive::inputs::{Inputs, Layout};
use crate::derive::land::Catalogue;
use crate::derive::mentions::Index;
use crate::derive::resolve::title_key;
use crate::derive::rows::{Cell, Row};
use crate::derive::tokens::Tokenizer;
use crate::derive::unicode::{casefold, Version};
use crate::derive::{standing, Derivation, Source};
use crate::protocol::Reason;

/// The catalogue whose rows this engine writes, `lexstore.SCHEMA_VERSION` as a text. A test compares the two.
pub const CATALOGUE_SCHEMA: &str = "23";
/// How many pages outside the save, whose links it moves, one save derives again (`derivation.BATCH_PAGES`).
pub const DEPENDENTS: usize = 32;
/// The tier of a folder that its owner protects (`access.TIER_READONLY`).
pub(crate) const READONLY: &str = "readonly";
/// The tier of a folder that no caller sees (`access.TIER_EXCLUDED`).
pub(crate) const EXCLUDED: &str = "excluded";
/// The full-text tables whose rows take the number of the page's row.
const PAGE_TEXTS: [&str; 4] = ["fts", "name_mention_fts", "title_fts", "tri"];
/// The full-text table whose rows take the number of the unit's row.
pub(super) const UNIT_TEXTS: &str = "unit_fts";
/// How many statements the save's connection keeps ready. The rows take one for each table and form, so a page brings the
/// same ones as the page before it. rusqlite keeps 16, and a page needs more.
pub const STATEMENTS: usize = 128;
/// The key of a full-text row, which its number stands for.
const TEXT_KEYS: [&str; 3] = ["path", "parent_path", "unit_ref"];

/// What the derivation takes from outside the store, made ready before the turn.
pub struct Known {
    inputs: Arc<Inputs>,
    entities: Index,
}

impl Known {
    pub fn of(inputs: Arc<Inputs>) -> Known {
        Known { entities: Index::new(&inputs.entity_names), inputs }
    }

    pub fn layout(&self) -> &Layout {
        &self.inputs.layout
    }

    pub fn unicode(&self) -> Version {
        self.inputs.versions.unicode
    }
}

/// Derive every page that the commit at `revision` queued, and the pages whose links the save moves. The queue then
/// holds nothing of this save. `moved` is the page that the commit moved, and `is_deleted` says that it went to the bin.
pub fn write(
    tx: &Connection, known: Known, revision: i64, moved: Option<Paths>, is_deleted: bool,
) -> Result<(), Refusal> {
    let Known { mut inputs, mut entities } = known;
    settled(tx, &inputs)?;
    if names::settle(tx, &mut inputs)? {
        entities = Index::new(&inputs.entity_names);
    }
    let inputs = &*inputs;
    let mut written = queued(tx, revision, moved)?;
    // No page stands at the old path any more, so there is nothing to derive.
    written.retain(|path| moved.is_none_or(|(from, _)| path != from));
    // Python tells the owner which folder is protected. It decides there for every kind of page that a save makes.
    for path in &written {
        if inputs.place(tx, path)?.tier == READONLY {
            return Err(Reason::PageUnported.into());
        }
    }
    let texts = written.iter().map(|path| text(tx, path)?.ok_or(Reason::StoreError.into()));
    let texts = texts.collect::<Result<Vec<_>, Refusal>>()?;
    let sources = written.iter().zip(&texts).map(|(path, text)| source(tx, path, text, inputs));
    let sources = sources.collect::<Result<Vec<_>, Refusal>>()?;
    let pages = sources.iter().map(|source| Derivation::new(source, inputs)).collect::<Result<Vec<_>, _>>()?;
    let follows = "SELECT 1 FROM graph_meta links LEFT JOIN graph_meta graph ON graph.key = 'generation' \
                   WHERE links.key = 'unit_links_generation' AND links.value = COALESCE(graph.value, '0')";
    let is_current = exists(tx, follows, [])?;

    let mut tokens = Tokenizer::default();
    let mut moves = Vec::with_capacity(pages.len());
    let mut derived = Vec::with_capacity(pages.len());
    if let Some((from, _)) = moved {
        // The rows of a path that is gone go first (`derive_paths`), so that the new one finds its numbers and names free.
        let before = Named::of(tx, from)?;
        for table in [&parts::UNITS, &parts::NODES, &parts::EDGES] {
            parts::remove(tx, table, from)?;
        }
        remove(tx, from)?;
        tx.execute("DELETE FROM store_unit_referrer_reviews WHERE source_path = ?1", [from])?;
        ungraphed(tx, from)?;
        moves.push(Move { path: from, before, after: Named::of(tx, from)? });
    }
    for page in &pages {
        let path = page.path();
        let before = Named::of(tx, path)?;
        remove(tx, path)?;
        let rows = page.own(&mut tokens)?;
        own(tx, path, &rows)?;
        moves.push(Move { path, before, after: Named::of(tx, path)? });
        derived.push(rows);
    }
    let catalogue = Catalogue::over(tx, inputs, entities)?;
    for (page, derived) in pages.iter().zip(&mut derived) {
        derived.extend(graph(tx, page, &catalogue)?);
    }
    let mut others = dependents(tx, &moves, inputs)?;
    let covered = written.iter().chain(&others).cloned();
    others.extend(names::step(tx, &written, covered, &catalogue.entities, inputs)?);
    if moved.is_some() {
        for path in others.iter().chain(&written) {
            moved::relations_kept(tx, path)?;
        }
    }
    for path in others {
        let text = text(tx, &path)?.ok_or(Reason::StoreError)?;
        let source = source(tx, &path, &text, inputs)?;
        graph(tx, &Derivation::new(&source, inputs)?, &catalogue)?;
    }
    if is_current {
        tx.execute(
            "INSERT OR REPLACE INTO graph_meta(key, value) \
             SELECT 'unit_links_generation', value FROM graph_meta WHERE key = 'generation'",
            [],
        )?;
    }
    let naming = lineage::naming(tx)?;
    if let Some(moved) = moved {
        moved::rekey(tx, moved)?;
    }
    let mut classed = BTreeSet::new();
    for (page, derived) in pages.iter().zip(&derived) {
        // Its side file says it too, which stands only after the commit (`trash_metadata.trashed_from`).
        let deleted_from = moved.filter(|(_, to)| is_deleted && *to == page.path()).map(|(from, _)| from);
        lineage::write(tx, page.path(), &page.lineage(derived, &catalogue, deleted_from)?, &mut classed)?;
    }
    lineage::finish(tx, &classed)?;
    lineage::keep_naming(tx, &naming)?;
    for page in &pages {
        tx.execute("DELETE FROM sensitivity_owed WHERE key = ?1", [page.path()])?;
    }
    if let Some((from, _)) = moved {
        children(tx, from, None, inputs)?;
        moved::unscoped(tx, from)?;
        tx.execute("DELETE FROM store_derivation_queue WHERE path = ?1", [from])?;
    }
    for page in &pages {
        scopes(tx, page, &catalogue, inputs)?;
        tx.execute("DELETE FROM store_derivation_queue WHERE path = ?1", [page.path()])?;
    }
    // Whatever presumed a place, in the plan or here, holds this commit back.
    if inputs.unplaced.is_empty() { Ok(()) } else { Err(Refusal::Unplaced) }
}

/// Refuse a store whose derived rows have another form than this engine's, or that Python still brings to its own.
fn settled(tx: &Connection, inputs: &Inputs) -> Result<(), Refusal> {
    let value = |sql: &str| tx.query_row(sql, [], |row| row.get::<_, String>(0)).optional();
    let journal = "SELECT 1 WHERE (SELECT count(*) FROM sqlite_master WHERE name LIKE 'catalogue\\_change%' ESCAPE '\\') \
                   = 2 + 3 * (SELECT count(*) FROM sqlite_master WHERE type = 'table' \
                   AND name IN ('pages', 'unit_revisions', 'fts_content'))";
    let stamp = |key: &str| value(&format!("SELECT value FROM graph_meta WHERE key = '{key}'"));
    let is_settled = value("SELECT value FROM meta WHERE key = 'schema_version'")?.as_deref() == Some(CATALOGUE_SCHEMA)
        && exists(tx, journal, [])?
        && stamp("core_registry_version")? == Some(inputs.relations.core_version.to_string())
        && stamp("extension_registry_hash")?.as_ref() == Some(&inputs.relations.extension_hash)
        && stamp("traversal_profile_hash")?.is_some()
        && standing::behind(tx, inputs)?.is_none();
    if is_settled { Ok(()) } else { Err(Reason::StoreSchema.into()) }
}

/// The pages that the commit queued, in the order in which Python derives them. The mark of a move is this commit's own,
/// because it takes no page that waited (`moved::derived`).
fn queued(tx: &Connection, revision: i64, moved: Option<Paths>) -> Result<Vec<String>, Refusal> {
    let mut rows = tx.prepare_cached(
        "SELECT path, (relationship_move AND path IS NOT ?2) OR path IN (SELECT path FROM graph_dependency_pass) \
         FROM store_derivation_queue WHERE revision = ?1 ORDER BY rowid",
    )?;
    let rows = rows.query_map(rusqlite::params![revision, moved.map(|(_, to)| to)], |row| Ok((row.get(0)?, row.get(1)?)))?;
    rows.map(|row| match row? {
        (path, false) => Ok(path),
        // Python is still at the pages that an earlier change of this one moves.
        (_, true) => Err(Refusal::Dependents),
    })
    .collect()
}

/// A page's stored bytes and the time of its file.
fn text(tx: &Connection, path: &str) -> Result<Option<(Vec<u8>, i64)>, Refusal> {
    let held = "SELECT body, mtime_ns FROM store_pages WHERE path = ?1";
    let read = |row: &rusqlite::Row| Ok((row.get_ref(0)?.as_bytes()?.to_vec(), row.get(1)?));
    Ok(tx.prepare_cached(held)?.query_row([path], read).optional()?)
}

fn source<'a>(
    tx: &Connection, path: &'a str, (body, mtime_ns): &'a (Vec<u8>, i64), inputs: &'a Inputs,
) -> Result<Source<'a>, Refusal> {
    Ok(Source::read(path, inputs.place(tx, path)?, body, *mtime_ns, inputs)?)
}

/// `lexstore.delete_page_rows` and the rows of the page in the smaller tables, all but its units (`parts`).
fn remove(tx: &Connection, path: &str) -> Result<(), Refusal> {
    let run = |sql: &str, value: &dyn ToSql| tx.prepare_cached(sql)?.execute([value]);
    let id = tx.prepare_cached("SELECT rowid FROM pages WHERE path = ?1")?.query_row([path], |row| row.get(0)).optional()?;
    if let Some::<i64>(id) = id {
        for table in ["unit_row_keys", "unit_categories"] {
            run(&format!("DELETE FROM {table} WHERE parent_path = ?1"), &path)?;
        }
        run("DELETE FROM wikilink_keys WHERE path = ?1", &path)?;
        for table in PAGE_TEXTS {
            run(&format!("DELETE FROM {table} WHERE rowid = ?1"), &id)?;
        }
        run("DELETE FROM pages WHERE rowid = ?1", &id)?;
    }
    run("DELETE FROM unit_revisions WHERE parent_path = ?1", &path)?;
    for table in
        ["store_unit_block_conflicts", "store_unit_block_names", "page_admission", "identities", "prior_paths", "inbound_sources"]
    {
        run(&format!("DELETE FROM {table} WHERE path = ?1"), &path)?;
    }
    run("DELETE FROM inbound_links WHERE source_path = ?1", &path)?;
    Ok(())
}

/// Write the rows that the page's own bytes give. A full-text row follows the row whose number it takes.
fn own(tx: &Connection, path: &str, rows: &[Row]) -> Result<(), Refusal> {
    let mut page = None;
    let mut units: Vec<parts::Part> = Vec::new();
    for row in rows {
        match row.table {
            "pages" => page = Some(insert(tx, row, None)?),
            "semantic_units" => units.push((row, None)),
            UNIT_TEXTS => units.last_mut().ok_or(Reason::StoreError)?.1 = Some(row),
            table if PAGE_TEXTS.contains(&table) => drop(insert(tx, row, page)?),
            _ => drop(insert(tx, row, None)?),
        }
    }
    parts::write(tx, &parts::UNITS, path, &units)
}

pub(super) fn bound(cell: &Cell) -> ValueRef<'_> {
    match cell {
        Cell::Null => ValueRef::Null,
        Cell::Int(value) => ValueRef::Integer(*value),
        Cell::Real(value) => ValueRef::Real(*value),
        Cell::Text(value) => ValueRef::Text(value.as_bytes()),
    }
}

/// What a write into the table does with another row of the same key.
pub(super) fn conflict(table: &str) -> &'static str {
    match table {
        "graph_nodes" | "graph_parent_refs" | "graph_edges" | "page_scope_set" => "OR REPLACE ",
        "prior_paths" | "scope_set" => "OR IGNORE ",
        _ => "",
    }
}

/// Insert one row, at the number `at` if there is one, and give its number. A full-text row has the number in place of its
/// key.
pub(super) fn insert(tx: &Connection, row: &Row, at: Option<i64>) -> Result<i64, Refusal> {
    let is_keyed = at.is_none() || !(row.table == UNIT_TEXTS || PAGE_TEXTS.contains(&row.table));
    let cells = row.cells.iter().filter(|(name, _)| is_keyed || !TEXT_KEYS.contains(name));
    let cells = cells.map(|(name, cell)| (*name, bound(cell)));
    let cells = at.map(|number| ("rowid", ValueRef::Integer(number))).into_iter().chain(cells);
    let (names, values): (Vec<_>, Vec<_>) = cells.unzip();
    let marks = vec!["?"; names.len()].join(", ");
    let (table, names) = (row.table, names.join(", "));
    let sql = format!("INSERT {}INTO {table}({names}) VALUES ({marks})", conflict(table));
    tx.prepare_cached(&sql)?.execute(params_from_iter(values))?;
    Ok(tx.last_insert_rowid())
}

/// Replace the page's graph rows and give the ones that its own text states. The graph counts a page without any too.
fn graph(tx: &Connection, page: &Derivation, catalogue: &Catalogue) -> Result<Vec<Row>, Refusal> {
    let path = page.path();
    let rows = page.graph(catalogue)?;
    review(tx, path, &rows)?;
    ungraphed(tx, path)?;
    let stored = page.stored_edges(catalogue)?;
    let (mut nodes, mut edges): (Vec<parts::Part>, Vec<parts::Part>) = Default::default();
    for row in rows.iter().chain(&stored) {
        match row.table {
            "graph_nodes" => nodes.push((row, None)),
            "graph_edges" => edges.push((row, None)),
            _ => drop(insert(tx, row, None)?),
        }
    }
    parts::write(tx, &parts::NODES, path, &nodes)?;
    parts::write(tx, &parts::EDGES, path, &edges)?;
    Ok(rows)
}

/// Take the page's graph rows away, all but its nodes and edges (`parts`), which moves the graph's generation. The new ones
/// belong to the same step.
fn ungraphed(tx: &Connection, path: &str) -> Result<(), Refusal> {
    for (table, column) in [
        ("graph_parent_refs", "path"),
        ("graph_dependencies", "source_path"),
        ("graph_dependency_coverage", "source_path"),
        ("graph_unit_links", "source_path"),
        ("graph_unit_categories", "path"),
    ] {
        tx.prepare_cached(&format!("DELETE FROM {table} WHERE {column} = ?1"))?.execute([path])?;
    }
    tx.prepare_cached(
        "INSERT INTO graph_meta(key, value) VALUES ('generation', '1') \
         ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)",
    )?
    .execute([])?;
    Ok(())
}

/// `referrer_review.replace_source`: a link that no longer reaches its unit keeps the page and the name where it did,
/// for as long as the text holds it. It reads the page's old graph rows, so it runs before they go.
fn review(tx: &Connection, path: &str, rows: &[Row]) -> Result<(), Refusal> {
    /// The link as written, its kind, and the page and the name that it reached.
    type Review = (String, String, String, String);
    let links = rows.iter().filter(|row| row.table == "graph_unit_links");
    let links = links.filter(|row| row.text("resolution") == Some("missing"));
    let missing: BTreeSet<&str> = links.filter_map(|row| row.text("raw_target")).collect();
    let read = |sql: &str| -> Result<Vec<Review>, Refusal> {
        let mut rows = tx.prepare_cached(sql)?;
        let rows = rows.query_map([path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)))?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    };
    let held = read("SELECT raw_target, kind, target_path, fragment FROM store_unit_referrer_reviews WHERE source_path = ?1")?;
    if missing.is_empty() && held.is_empty() {
        return Ok(());
    }
    let mut next = read(
        "SELECT raw_target, 'detached', target_path, fragment FROM graph_unit_links \
         WHERE source_path = ?1 AND resolution = 'unit' AND target_path IS NOT NULL GROUP BY raw_target",
    )?;
    next.retain(|(raw, ..)| missing.contains(raw.as_str()));
    for (raw, _, target, fragment) in &held {
        if missing.contains(raw.as_str()) && next.iter().all(|(known, ..)| known != raw) {
            next.push((raw.clone(), "detached".to_owned(), target.clone(), fragment.clone()));
        }
    }
    if next.iter().collect::<BTreeSet<_>>() == held.iter().collect() {
        return Ok(());
    }
    tx.execute("DELETE FROM store_unit_referrer_reviews WHERE source_path = ?1", [path])?;
    let new = "INSERT INTO store_unit_referrer_reviews(source_path, raw_target, kind, target_path, fragment) \
               VALUES (?1, ?2, ?3, ?4, ?5)";
    for (raw, kind, target, fragment) in &next {
        tx.prepare_cached(new)?.execute([path, raw, kind, target, fragment])?;
    }
    Ok(())
}

/// How links find a page.
#[derive(PartialEq)]
struct Named {
    is_listed: bool,
    title: String,
    left: BTreeSet<String>,
}

impl Named {
    fn of(tx: &Connection, path: &str) -> Result<Named, Refusal> {
        let title = title(tx, path)?;
        let mut left = tx.prepare_cached("SELECT prior_path FROM prior_paths WHERE path = ?1")?;
        let left = left.query_map([path], |row| row.get(0))?.collect::<rusqlite::Result<_>>()?;
        Ok(Named { is_listed: title.is_some(), title: title_key(&title.unwrap_or_default()), left })
    }
}

fn title(tx: &Connection, path: &str) -> Result<Option<String>, Refusal> {
    let mut title = tx.prepare_cached("SELECT COALESCE(title, '') FROM pages WHERE path = ?1 AND in_vault = 1")?;
    Ok(title.query_row([path], |row| row.get(0)).optional()?)
}

/// A page of the save as its links found it and find it.
struct Move<'a> {
    path: &'a str,
    before: Named,
    after: Named,
}

/// `_Derivation._dependents`: the pages outside the save whose links land elsewhere after it, in Python's order.
fn dependents(tx: &Connection, moves: &[Move], inputs: &Inputs) -> Result<BTreeSet<String>, Refusal> {
    let mut found = BTreeSet::new();
    for Move { path, before, after } in moves {
        // A page that links find by the same names moves only the links to its units.
        let is_moved = !before.is_listed || before != after;
        let mut keys = BTreeSet::new();
        for name in before.left.iter().chain(&after.left).map(String::as_str).chain([*path]) {
            keys.extend(path_keys(name, inputs));
            if name != *path {
                keys.extend(title(tx, name)?.map(|title| title_key(&title)));
            }
        }
        keys.extend([&before.title, &after.title].map(String::clone));
        let folded: Vec<String> = keys.iter().map(|key| casefold(key)).collect();
        keys.extend(folded);
        let fragment = if is_moved { "" } else { " AND instr(raw_target, '#') > 0" };
        let linking = format!("SELECT DISTINCT source_path FROM graph_dependencies WHERE lookup_key = ?1{fragment}");
        for key in keys.iter().filter(|key| !key.is_empty()) {
            sources(tx, &linking, key, moves, &mut found)?;
        }
        // `relationships.relanding_sources`: the pages whose units have a relationship to a unit of this one, or to it.
        let whole = "UNION ALL SELECT source_unit_id FROM store_relationships \
                     WHERE target_page_path = ?1 AND retired_revision IS NULL";
        let related = format!(
            "WITH links(source) AS (SELECT r.source_unit_id FROM store_unit_ids t CROSS JOIN store_relationships r \
             ON r.target_unit_id = t.id WHERE t.parent_path = ?1 AND r.retired_revision IS NULL {}) \
             SELECT DISTINCT s.parent_path FROM links JOIN store_unit_ids s ON s.id = links.source",
            if is_moved { whole } else { "" }
        );
        sources(tx, &related, path, moves, &mut found)?;
    }
    Ok(found)
}

/// Add the stored pages that `sql` gives for `value`, without the ones that the save writes.
fn sources(tx: &Connection, sql: &str, value: &str, moves: &[Move], found: &mut BTreeSet<String>) -> Result<(), Refusal> {
    let mut rows = tx.prepare_cached(sql)?;
    let mut rows = rows.query([value])?;
    while let Some(row) = rows.next()? {
        let path: String = row.get(0)?;
        if moves.iter().any(|known| known.path == path) || found.contains(&path) {
            continue;
        }
        if exists(tx, "SELECT 1 FROM store_pages WHERE path = ?1", [&path])? {
            found.insert(path);
        }
        if found.len() > DEPENDENTS {
            return Err(Refusal::Dependents);
        }
    }
    Ok(())
}

/// `scope_sets.replace_row`: the page's scopes, and in the queue the pages that take theirs from it.
fn scopes(tx: &Connection, page: &Derivation, catalogue: &Catalogue, inputs: &Inputs) -> Result<(), Refusal> {
    let path = page.path();
    children(tx, path, Some(page.source_hash()), inputs)?;
    tx.execute("DELETE FROM page_scope_set WHERE path = ?1", [path])?;
    for row in page.scopes(catalogue)? {
        insert(tx, &row, None)?;
    }
    Ok(())
}

/// `scope_sets._queue_children`: `sha256` is that of the page's text, and None once no page stands there.
fn children(tx: &Connection, path: &str, sha256: Option<&str>, inputs: &Inputs) -> Result<(), Refusal> {
    tx.execute(
        "INSERT OR IGNORE INTO scope_set_queue(path) SELECT path FROM page_scope_set \
         WHERE inherit_path = ?1 AND inherit_sha256 IS NOT ?2",
        rusqlite::params![path, sha256],
    )?;
    let was_plain = "SELECT 1 FROM page_scope_set WHERE path = ?1 AND state = 'resolved' AND inherit_path IS NULL";
    let is_mixed = format!(
        "SELECT 1 FROM page_admission WHERE path = ?1 AND simple = 0 AND facts_version = {}",
        inputs.versions.admission_facts
    );
    // The frames of a video that had no scopes to give have no row that names it.
    let video = path.strip_suffix(".md").filter(|video| !matches!(video.rsplit('/').next(), None | Some("")));
    if let Some(video) = video {
        if !exists(tx, was_plain, [path])? && !exists(tx, &is_mixed, [path])? {
            // `/` sorts right before `0`, so the range is what the folder holds.
            tx.execute(
                "INSERT OR IGNORE INTO scope_set_queue(path) SELECT p.path FROM store_pages p \
                 WHERE p.path >= ?1 AND p.path < ?2 \
                 AND NOT EXISTS (SELECT 1 FROM page_scope_set s WHERE s.path = p.path)",
                [format!("{video}.frames/"), format!("{video}.frames0")],
            )?;
        }
    }
    Ok(())
}
