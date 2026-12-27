//! The derived rows of a save, written in the save's own transaction as Python's derivation writes them
//! (`vault_store.derive._Derivation`). Whoever reads next, in any process, finds what was saved.
//!
//! A step of one page may read what the step before it left of every other page of the save, so each step goes over all
//! pages before the next one begins.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Arc;
use std::time::Instant;

use rusqlite::types::ValueRef;
use rusqlite::{params_from_iter, Connection, OptionalExtension, ToSql};
use serde::Serialize;

use super::canonical::{self, exists};
use super::plan::Plan;
use super::{lineage, names, Refusal};
use crate::derive::graph::path_keys;
use crate::derive::inputs::Inputs;
use crate::derive::land::{Catalogue, Read};
use crate::derive::mentions::Index;
use crate::derive::resolve::title_key;
use crate::derive::rows::{Cell, Row};
use crate::derive::tokens::Tokenizer;
use crate::derive::unicode::{casefold, Version};
use crate::derive::{standing, Ahead, Derivation, Source};
use crate::protocol::Reason;

/// The catalogue whose rows this engine writes, `lexstore.SCHEMA_VERSION` as a text. A test compares the two.
pub const CATALOGUE_SCHEMA: &str = "23";
/// How many pages outside the save, whose links it moves, one save derives again (`derivation.BATCH_PAGES`).
pub const DEPENDENTS: usize = 32;
/// The tier of a folder that its owner protects (`access.TIER_READONLY`).
const READONLY: &str = "readonly";
/// The full-text tables whose rows take the number of the page's row.
const PAGE_TEXTS: [&str; 4] = ["fts", "name_mention_fts", "title_fts", "tri"];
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

    pub fn unicode(&self) -> Version {
        self.inputs.versions.unicode
    }
}

/// What is made of a plan's pages before the turn: what each gives by itself, by path, and the other pages that their
/// links name. The turn takes a page only if the store then holds the very bytes that it was made of.
#[derive(Default)]
pub struct Ready {
    pages: BTreeMap<String, Ahead>,
    linked: HashMap<String, Read>,
}

impl Ready {
    /// A page that cannot be read or made here is left out: the turn finds out why, and refuses the save for it.
    pub fn of(store: &Connection, plan: &Plan, known: &Known) -> Ready {
        let mut tokens = Tokenizer::default();
        let images = canonical::images(store, plan).unwrap_or_default();
        let made = images.iter().filter_map(|image| {
            let path = image.page.as_str();
            let place = known.inputs.place(store, path).ok()?;
            let made = Ahead::make(path, place, image.bytes(), &known.inputs, &mut tokens).ok()?;
            Some((path.to_owned(), made))
        });
        let pages = made.collect::<BTreeMap<_, _>>();
        // The turn makes the graph rows again, because they need the store as it is then. These only read the pages that
        // links name, and so bring the question for the places of those pages before the turn.
        let catalogue = Catalogue::over(store, &known.inputs, Index::new(&BTreeMap::new())).ok();
        let linked = catalogue.map(|catalogue| {
            for (path, made) in &pages {
                // What this finds wrong with a page, the turn finds again and refuses.
                let _ = made.read_linked(path, &known.inputs, &catalogue);
            }
            catalogue.into_read()
        });
        Ready { pages, linked: linked.unwrap_or_default() }
    }
}

/// The parts of a derivation, each with its milliseconds, and the page of the save that took the longest: its own
/// milliseconds, bytes and rows. The reply names them so, and says nothing else of a page.
#[derive(Debug, Default, Serialize)]
#[serde(transparent)]
pub struct Parts(BTreeMap<&'static str, f64>);

impl Parts {
    /// The part `name` ended, and the next one begins.
    fn add(&mut self, name: &'static str, began: &mut Instant) -> f64 {
        let ended = Instant::now();
        let ms = (ended - std::mem::replace(began, ended)).as_secs_f64() * 1000.0;
        *self.0.entry(name).or_default() += ms;
        ms
    }

    fn page(&mut self, ms: f64, bytes: usize, rows: usize) {
        if self.0.get("derive_page_ms").is_none_or(|longest| *longest < ms) {
            self.0.extend([("derive_page_ms", ms), ("derive_page_bytes", bytes as f64), ("derive_page_rows", rows as f64)]);
        }
    }
}

/// Derive every page that the commit at `revision` queued, and the pages whose links the save moves. The queue then
/// holds nothing of this save. The rows stand only if the places that `Inputs::unplaced` lacks are the presumed ones.
pub fn write(
    tx: &Connection, known: Known, mut ready: Ready, revision: i64, parts: &mut Parts,
) -> Result<(), Refusal> {
    let mut at = Instant::now();
    let Known { mut inputs, mut entities } = known;
    settled(tx, &inputs)?;
    if names::settle(tx, &mut inputs)? {
        entities = Index::new(&inputs.entity_names);
    }
    let inputs = &*inputs;
    let written = queued(tx, revision)?;
    parts.add("derive_begin_ms", &mut at);
    // Python tells the owner which folder is protected. It decides there for every kind of page that a save makes.
    for path in &written {
        if inputs.place(tx, path)?.tier == READONLY {
            return Err(Reason::PageUnported.into());
        }
    }
    let texts = written.iter().map(|path| text(tx, path)?.ok_or(Reason::StoreError.into()));
    let texts = texts.collect::<Result<Vec<_>, Refusal>>()?;
    let (mut sources, mut made) = (Vec::with_capacity(written.len()), Vec::with_capacity(written.len()));
    for (path, text) in written.iter().zip(&texts) {
        let (place, (body, mtime_ns)) = (inputs.place(tx, path)?, text);
        let (source, rows) = match ready.pages.remove(path).filter(|ahead| ahead.holds(place, body)) {
            Some(ahead) => ahead.at(path, place, *mtime_ns),
            None => (source(tx, path, text, inputs)?, Vec::new()),
        };
        sources.push(source);
        made.push(rows);
    }
    let pages = sources.iter().map(|source| Derivation::new(source, inputs)).collect::<Result<Vec<_>, _>>()?;
    let follows = "SELECT 1 FROM graph_meta links LEFT JOIN graph_meta graph ON graph.key = 'generation' \
                   WHERE links.key = 'unit_links_generation' AND links.value = COALESCE(graph.value, '0')";
    let is_current = exists(tx, follows, [])?;
    parts.add("derive_read_ms", &mut at);

    let mut tokens = Tokenizer::default();
    let mut moves = Vec::with_capacity(pages.len());
    let mut derived = Vec::with_capacity(pages.len());
    let mut own_ms = Vec::with_capacity(pages.len());
    for (page, made) in pages.iter().zip(made) {
        let path = page.path();
        let before = Named::of(tx, path)?;
        remove(tx, path)?;
        let mut spent = parts.add("derive_remove_ms", &mut at);
        let rows = if made.is_empty() { page.own(&mut tokens)? } else { made };
        #[cfg(debug_assertions)]
        assert_eq!(rows, page.own(&mut Tokenizer::default())?, "the rows of {path} that were made before the turn");
        spent += parts.add("derive_rows_ms", &mut at);
        own(tx, &rows)?;
        moves.push(Move { path, before, after: Named::of(tx, path)? });
        spent += parts.add("derive_insert_ms", &mut at);
        own_ms.push(spent);
        derived.push(rows);
    }
    let catalogue = Catalogue::over(tx, inputs, entities)?.with_read(ready.linked);
    parts.add("derive_catalogue_ms", &mut at);
    for (((page, derived), (body, _)), own_ms) in pages.iter().zip(&mut derived).zip(&texts).zip(own_ms) {
        derived.extend(graph(tx, page, &catalogue)?);
        let spent = own_ms + parts.add("derive_graph_ms", &mut at);
        parts.page(spent, body.len(), derived.len());
    }
    let mut others = dependents(tx, &moves, inputs)?;
    let covered = written.iter().chain(&others).cloned();
    others.extend(names::step(tx, &written, covered, &catalogue.entities, inputs)?);
    for path in others {
        let text = text(tx, &path)?.ok_or(Reason::StoreError)?;
        let source = source(tx, &path, &text, inputs)?;
        graph(tx, &Derivation::new(&source, inputs)?, &catalogue)?;
    }
    parts.add("derive_others_ms", &mut at);
    if is_current {
        tx.execute(
            "INSERT OR REPLACE INTO graph_meta(key, value) \
             SELECT 'unit_links_generation', value FROM graph_meta WHERE key = 'generation'",
            [],
        )?;
    }
    let naming = lineage::naming(tx)?;
    for (page, derived) in pages.iter().zip(&derived) {
        lineage::write(tx, page.path(), &page.lineage(derived, &catalogue)?)?;
    }
    lineage::keep_naming(tx, &naming)?;
    parts.add("derive_lineage_ms", &mut at);
    for page in &pages {
        tx.execute("DELETE FROM sensitivity_owed WHERE key = ?1", [page.path()])?;
    }
    for page in &pages {
        scopes(tx, page, &catalogue, inputs)?;
        tx.execute("DELETE FROM store_derivation_queue WHERE path = ?1", [page.path()])?;
    }
    parts.add("derive_scopes_ms", &mut at);
    Ok(())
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

/// The pages that the commit queued, in the order in which Python derives them.
fn queued(tx: &Connection, revision: i64) -> Result<Vec<String>, Refusal> {
    let mut rows = tx.prepare_cached(
        "SELECT path, relationship_move OR path IN (SELECT path FROM graph_dependency_pass) \
         FROM store_derivation_queue WHERE revision = ?1 ORDER BY rowid",
    )?;
    let rows = rows.query_map([revision], |row| Ok((row.get(0)?, row.get(1)?)))?;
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

/// `lexstore.delete_page_rows`, and the rows of the page in the smaller tables.
fn remove(tx: &Connection, path: &str) -> Result<(), Refusal> {
    let run = |sql: &str, value: &dyn ToSql| tx.prepare_cached(sql)?.execute([value]);
    let id = tx.prepare_cached("SELECT rowid FROM pages WHERE path = ?1")?.query_row([path], |row| row.get(0)).optional()?;
    if let Some::<i64>(id) = id {
        run("DELETE FROM unit_fts WHERE rowid IN (SELECT rowid FROM semantic_units WHERE parent_path = ?1)", &path)?;
        for table in ["semantic_units", "unit_row_keys", "unit_categories"] {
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

/// Insert the rows that the page's own bytes give. A full-text row follows the row whose number it takes.
fn own(tx: &Connection, rows: &[Row]) -> Result<(), Refusal> {
    let (mut page, mut unit) = (None, None);
    for row in rows {
        match row.table {
            "pages" => page = Some(insert(tx, row, None)?),
            "semantic_units" => unit = Some(insert(tx, row, None)?),
            "unit_fts" => drop(insert(tx, row, unit)?),
            table if PAGE_TEXTS.contains(&table) => drop(insert(tx, row, page)?),
            _ => drop(insert(tx, row, None)?),
        }
    }
    Ok(())
}

fn bound(cell: &Cell) -> ValueRef<'_> {
    match cell {
        Cell::Null => ValueRef::Null,
        Cell::Int(value) => ValueRef::Integer(*value),
        Cell::Real(value) => ValueRef::Real(*value),
        Cell::Text(value) => ValueRef::Text(value.as_bytes()),
    }
}

/// Insert one row, at the number `at` in place of its key, and give its number.
fn insert(tx: &Connection, row: &Row, at: Option<i64>) -> Result<i64, Refusal> {
    let conflict = match row.table {
        "graph_nodes" | "graph_parent_refs" | "graph_edges" | "page_scope_set" => "OR REPLACE ",
        "prior_paths" | "scope_set" => "OR IGNORE ",
        _ => "",
    };
    let cells = row.cells.iter().filter(|(name, _)| at.is_none() || !TEXT_KEYS.contains(name));
    let cells = cells.map(|(name, cell)| (*name, bound(cell)));
    let cells = at.map(|number| ("rowid", ValueRef::Integer(number))).into_iter().chain(cells);
    let (names, values): (Vec<_>, Vec<_>) = cells.unzip();
    let marks = vec!["?"; names.len()].join(", ");
    let sql = format!("INSERT {conflict}INTO {}({}) VALUES ({marks})", row.table, names.join(", "));
    tx.prepare_cached(&sql)?.execute(params_from_iter(values))?;
    Ok(tx.last_insert_rowid())
}

/// Replace the page's graph rows and give the ones that its own text states. The graph counts a page without any too.
fn graph(tx: &Connection, page: &Derivation, catalogue: &Catalogue) -> Result<Vec<Row>, Refusal> {
    let path = page.path();
    let rows = page.graph(catalogue)?;
    review(tx, path, &rows)?;
    for (table, column) in [
        ("graph_edges", "source_path"),
        ("graph_nodes", "path"),
        ("graph_parent_refs", "path"),
        ("graph_dependencies", "source_path"),
        ("graph_dependency_coverage", "source_path"),
        ("graph_unit_links", "source_path"),
        ("graph_unit_categories", "path"),
    ] {
        tx.prepare_cached(&format!("DELETE FROM {table} WHERE {column} = ?1"))?.execute([path])?;
    }
    for row in rows.iter().chain(&page.stored_edges(catalogue)?) {
        insert(tx, row, None)?;
    }
    tx.prepare_cached(
        "INSERT INTO graph_meta(key, value) VALUES ('generation', '1') \
         ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)",
    )?
    .execute([])?;
    Ok(rows)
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
    tx.execute(
        "INSERT OR IGNORE INTO scope_set_queue(path) SELECT path FROM page_scope_set \
         WHERE inherit_path = ?1 AND inherit_sha256 IS NOT ?2",
        [path, page.source_hash()],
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
    tx.execute("DELETE FROM page_scope_set WHERE path = ?1", [path])?;
    for row in page.scopes(catalogue)? {
        insert(tx, &row, None)?;
    }
    Ok(())
}
