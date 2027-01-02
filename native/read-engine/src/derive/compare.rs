//! `evermatter-read derive`: derive every page of a store with this engine and count the rows that differ from the
//! ones Python wrote.
//!
//! The store is opened read-only and nothing is written. The report names tables, columns and refusal reasons, and
//! never a page's text, title or path; `--show` prints those too, for a vault made for tests.
//!
//! The rows of a page that the engine refuses are not compared. So the caller states how many such pages there may be
//! (`--refused-at-most`, none unless it says so), and more of them are a failure.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs;
use std::path::PathBuf;
use std::time::Instant;

use rusqlite::types::ValueRef;
use rusqlite::{Connection, OpenFlags};

use super::edges::NAME_MENTION;
use super::graph::path_keys;
use super::inputs::Inputs;
use super::land::Catalogue;
use super::resolve::title_key;
use super::rows::{Cell, Row};
use super::tokens::Tokenizer;
use super::{derive, standing, Refusal};

/// A stored table: how to read one page's rows of it, and the columns that name a row.
struct Table {
    name: &'static str,
    select: &'static str,
    key: &'static [&'static str],
    /// Rows that no stored page accounts for.
    orphans: &'static str,
}

const TABLES: [Table; 30] = [
    Table {
        name: "pages",
        select: "SELECT * FROM pages WHERE path = ?1",
        key: &["path"],
        orphans: "SELECT count(*) FROM pages WHERE path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "wikilink_keys",
        select: "SELECT * FROM wikilink_keys WHERE path = ?1",
        key: &["path"],
        orphans: "SELECT count(*) FROM wikilink_keys WHERE path NOT IN (SELECT path FROM pages)",
    },
    Table {
        name: "fts",
        select: "SELECT p.path, f.stemmed FROM pages p JOIN fts f ON f.rowid = p.rowid WHERE p.path = ?1",
        key: &["path"],
        orphans: "SELECT count(*) FROM fts WHERE rowid NOT IN (SELECT rowid FROM pages)",
    },
    Table {
        name: "name_mention_fts",
        select: "SELECT p.path, f.terms FROM pages p JOIN name_mention_fts f ON f.rowid = p.rowid WHERE p.path = ?1",
        key: &["path"],
        orphans: "SELECT count(*) FROM name_mention_fts WHERE rowid NOT IN (SELECT rowid FROM pages)",
    },
    Table {
        name: "title_fts",
        select: "SELECT p.path, f.stemmed FROM pages p JOIN title_fts f ON f.rowid = p.rowid WHERE p.path = ?1",
        key: &["path"],
        orphans: "SELECT count(*) FROM title_fts WHERE rowid NOT IN (SELECT rowid FROM pages)",
    },
    Table {
        name: "tri",
        select: "SELECT p.path, f.title_lower, f.body_lower FROM pages p JOIN tri f ON f.rowid = p.rowid \
                 WHERE p.path = ?1",
        key: &["path"],
        orphans: "SELECT count(*) FROM tri WHERE rowid NOT IN (SELECT rowid FROM pages)",
    },
    Table {
        name: "semantic_units",
        select: "SELECT * FROM semantic_units WHERE parent_path = ?1",
        key: &["unit_ref"],
        orphans: "SELECT count(*) FROM semantic_units WHERE parent_path NOT IN (SELECT path FROM pages)",
    },
    Table {
        name: "unit_fts",
        select: "SELECT u.parent_path, u.unit_ref, f.stemmed FROM semantic_units u JOIN unit_fts f \
                 ON f.rowid = u.rowid WHERE u.parent_path = ?1",
        key: &["unit_ref"],
        orphans: "SELECT count(*) FROM unit_fts WHERE rowid NOT IN (SELECT rowid FROM semantic_units)",
    },
    Table {
        name: "unit_row_keys",
        select: "SELECT * FROM unit_row_keys WHERE parent_path = ?1",
        key: &["occurrence_key", "row_key"],
        orphans: "SELECT count(*) FROM unit_row_keys WHERE parent_path NOT IN (SELECT path FROM pages)",
    },
    Table {
        name: "unit_categories",
        select: "SELECT * FROM unit_categories WHERE parent_path = ?1",
        key: &["occurrence_key", "position"],
        orphans: "SELECT count(*) FROM unit_categories WHERE parent_path NOT IN (SELECT path FROM pages)",
    },
    Table {
        name: "store_unit_block_names",
        select: "SELECT * FROM store_unit_block_names WHERE path = ?1",
        key: &["name", "occurrence_key"],
        orphans: "SELECT count(*) FROM store_unit_block_names WHERE path NOT IN (SELECT path FROM pages)",
    },
    Table {
        name: "store_unit_block_conflicts",
        select: "SELECT * FROM store_unit_block_conflicts WHERE path = ?1",
        key: &["name"],
        orphans: "SELECT count(*) FROM store_unit_block_conflicts WHERE path NOT IN (SELECT path FROM pages)",
    },
    Table {
        name: "identities",
        select: "SELECT * FROM identities WHERE path = ?1",
        key: &["path"],
        orphans: "SELECT count(*) FROM identities WHERE path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "prior_paths",
        select: "SELECT * FROM prior_paths WHERE path = ?1",
        key: &["prior_path"],
        orphans: "SELECT count(*) FROM prior_paths WHERE path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "page_admission",
        select: "SELECT * FROM page_admission WHERE path = ?1",
        key: &["path"],
        orphans: "SELECT count(*) FROM page_admission WHERE path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "inbound_sources",
        select: "SELECT * FROM inbound_sources WHERE path = ?1",
        key: &["path"],
        orphans: "SELECT count(*) FROM inbound_sources WHERE path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "inbound_links",
        select: "SELECT * FROM inbound_links WHERE source_path = ?1",
        key: &["seq"],
        orphans: "SELECT count(*) FROM inbound_links WHERE source_path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "graph_nodes",
        select: "SELECT * FROM graph_nodes WHERE path = ?1",
        key: &["node_key"],
        orphans: "SELECT count(*) FROM graph_nodes WHERE path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "graph_parent_refs",
        select: "SELECT * FROM graph_parent_refs WHERE path = ?1",
        key: &["parent_ref"],
        orphans: "SELECT count(*) FROM graph_parent_refs WHERE path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "graph_edges",
        select: "SELECT * FROM graph_edges WHERE source_path = ?1",
        key: &["edge_key"],
        orphans: "SELECT count(*) FROM graph_edges WHERE source_path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "graph_dependencies",
        select: "SELECT * FROM graph_dependencies WHERE source_path = ?1",
        key: &["lookup_key", "raw_target"],
        orphans: "SELECT count(*) FROM graph_dependencies WHERE source_path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "graph_dependency_coverage",
        select: "SELECT * FROM graph_dependency_coverage WHERE source_path = ?1",
        key: &["source_path"],
        orphans: "SELECT count(*) FROM graph_dependency_coverage WHERE source_path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "graph_unit_links",
        select: "SELECT * FROM graph_unit_links WHERE source_path = ?1",
        key: &["occurrence"],
        orphans: "SELECT count(*) FROM graph_unit_links WHERE source_path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "graph_unit_categories",
        select: "SELECT * FROM graph_unit_categories WHERE path = ?1",
        key: &["node_key", "position"],
        orphans: "SELECT count(*) FROM graph_unit_categories WHERE path NOT IN (SELECT path FROM store_pages)",
    },
    Table {
        name: "page_scope_set",
        select: "SELECT * FROM page_scope_set WHERE path = ?1",
        key: &["path"],
        orphans: "SELECT count(*) FROM page_scope_set WHERE path NOT IN (SELECT path FROM store_pages)",
    },
    // A set that no page is in any longer stays until Python prunes, so a set without a page is no difference.
    Table {
        name: "scope_set",
        select: "SELECT s.* FROM page_scope_set p JOIN scope_set s USING (scope_set_id) WHERE p.path = ?1",
        key: &["scope_set_id"],
        orphans: "SELECT 0",
    },
    // The lineage tables hold rows of Records and files too, which are no page's. The item of a page that was removed
    // is marked as retired, and stays until a later pass has told the pages that cite it (`sensitivity_lineage._remove`).
    // No text gives its rows any longer.
    Table {
        name: "sensitivity_items",
        select: "SELECT key, content, label FROM sensitivity_items WHERE key = ?1 AND retired = 0",
        key: &["key"],
        orphans: "SELECT count(*) FROM sensitivity_items WHERE key NOT IN (SELECT path FROM store_pages) \
                  AND retired = 0 AND key NOT LIKE '/%'",
    },
    // A name that the page had before is the history of the store.
    Table {
        name: "sensitivity_names",
        select: "SELECT i.key AS item, n.lookup_key, n.prior FROM sensitivity_items i \
                 JOIN sensitivity_names n USING (item_id) WHERE i.key = ?1 AND n.prior = 0",
        key: &["lookup_key"],
        orphans: "SELECT count(*) FROM sensitivity_names WHERE item_id NOT IN (SELECT item_id FROM sensitivity_items)",
    },
    Table {
        name: "sensitivity_claims",
        select: "SELECT i.key AS stater, c.lookup_key, c.reverse, c.target FROM sensitivity_items i \
                 JOIN sensitivity_claims c ON c.stater = i.item_id WHERE i.key = ?1",
        key: &["lookup_key", "reverse"],
        orphans: "SELECT count(*) FROM sensitivity_claims WHERE stater NOT IN (SELECT item_id FROM sensitivity_items)",
    },
    // The classes that an item takes from others are the sum over every item of the store.
    Table {
        name: "sensitivity_support",
        select: "SELECT i.key AS item, s.class, s.basis FROM sensitivity_items i \
                 JOIN sensitivity_support s USING (item_id) WHERE i.key = ?1 AND s.basis = 'own'",
        key: &["class"],
        orphans: "SELECT count(*) FROM sensitivity_support WHERE item_id NOT IN (SELECT item_id FROM sensitivity_items)",
    },
];

/// Every path that rows may be of, as the tables above ask for it. A collection's own page is no row of `store_pages`, and
/// Python derives its rows from the manifest. They are not compared here, and they are no rows without a page.
const PAGES: &str = "(SELECT path FROM store_pages)";
const PAGES_AND_COLLECTIONS: &str = "(SELECT path FROM store_pages UNION ALL SELECT manifest_path FROM collections)";

/// The column of `pages` that is counted apart and is no difference. The projector restamps the stored page after it
/// has written the file, so the time a page row holds is the one its commit gave it, which nothing in the store still
/// says.
/// Python orders the pages with the same payload or address by it. In a store made from files the two are equal.
const TIME: (&str, &str) = ("pages", "mtime_ns");

#[derive(Default)]
struct Count {
    stored: u64,
    derived: u64,
    unequal: u64,
    /// Rows with another time than the stored page (`TIME`).
    restamped: u64,
    /// How many rows differ in which way: the names of the columns that differ, `missing`, `extra`, or that an older
    /// release wrote no such table.
    causes: BTreeMap<String, u64>,
}

impl Count {
    fn unequal(&mut self, cause: &str, rows: u64) {
        if rows > 0 {
            self.unequal += rows;
            *self.causes.entry(cause.to_owned()).or_default() += rows;
        }
    }
}

struct Options {
    store: PathBuf,
    inputs: PathBuf,
    refused_at_most: u64,
    show: bool,
}

fn options(arguments: &[String]) -> Result<Options, String> {
    let (mut store, mut inputs, mut refused_at_most, mut show) = (None, None, 0, false);
    let mut arguments = arguments.iter();
    while let Some(argument) = arguments.next() {
        match argument.as_str() {
            "--store" => store = arguments.next().map(PathBuf::from),
            "--inputs" => inputs = arguments.next().map(PathBuf::from),
            "--refused-at-most" => {
                let number = arguments.next().and_then(|number| number.parse().ok());
                refused_at_most = number.ok_or("--refused-at-most takes a number")?;
            }
            "--show" => show = true,
            other => return Err(format!("unknown argument {other}")),
        }
    }
    let (store, inputs) = (store.ok_or("--store is required")?, inputs.ok_or("--inputs is required")?);
    Ok(Options { store, inputs, refused_at_most, show })
}

/// Whether every row that was compared is equal, and no more pages than stated were left out.
pub fn run(arguments: &[String]) -> Result<bool, String> {
    let options = options(arguments)?;
    let text = fs::read_to_string(&options.inputs).map_err(|error| format!("the inputs do not read: {error}"))?;
    let inputs = Inputs::read(&text)?;
    let store = Connection::open_with_flags(&options.store, OpenFlags::SQLITE_OPEN_READ_ONLY)
        .and_then(|store| store.execute_batch("BEGIN").map(|()| store))
        .map_err(|error| format!("the store does not open: {error}"))?;
    let unread = |error| format!("the store does not read: {error}");
    match standing::behind(&store, &inputs).map_err(unread)? {
        Some(Refusal(reason)) => Err(format!("a save of this store is Python's: {reason}")),
        None => compare(&store, &inputs, &options).map_err(unread),
    }
}

fn compare(store: &Connection, inputs: &Inputs, options: &Options) -> rusqlite::Result<bool> {
    let show = options.show;
    let mut counts: BTreeMap<&str, Count> = TABLES.iter().map(|table| (table.name, Count::default())).collect();
    let mut refused: BTreeMap<Refusal, u64> = BTreeMap::new();
    let mut unlisted: BTreeMap<&str, u64> = BTreeMap::new();
    let mut unplaced = 0;
    let mut times = Vec::new();
    let mut tokens = Tokenizer::default();
    let catalogue = Catalogue::load(store, inputs)?;
    let mut names = store.prepare("SELECT name FROM sqlite_master WHERE type = 'table'")?;
    let names = names.query_map([], |row| row.get(0))?.collect::<rusqlite::Result<BTreeSet<String>>>()?;
    let mut pages = store.prepare("SELECT path, body, mtime_ns FROM store_pages ORDER BY path")?;
    let mut pages = pages.query([])?;
    let (mut links, mut missed) = (0, 0);
    let mut keys = HashMap::new();
    let mut total = 0;
    while let Some(page) = pages.next()? {
        let path: String = page.get(0)?;
        let body = page.get_ref(1)?.as_bytes()?;
        total += 1;
        let Ok(Some(place)) = inputs.stated(store, &path) else {
            unplaced += 1;
            continue;
        };
        let began = Instant::now();
        let derived = derive(&path, place, body, page.get(2)?, inputs, &catalogue, &mut tokens);
        let took = began.elapsed();
        let derived = match derived {
            Ok(rows) => rows,
            Err(refusal) => {
                *refused.entry(refusal).or_default() += 1;
                if show {
                    println!("refused {path}: {}", refusal.0);
                }
                continue;
            }
        };
        times.push(took);
        let (found, unfound) = moved_links(store, &derived, &catalogue, inputs, &mut keys)?;
        links += found;
        missed += unfound.len() as u64;
        for link in unfound.iter().filter(|_| show) {
            println!("{path}\n  no key of {link}");
        }
        for name in not_listed(&derived) {
            *unlisted.entry(name).or_default() += 1;
        }
        for table in &TABLES {
            let count = counts.entry(table.name).or_default();
            let mine: Vec<&Row> = derived.iter().filter(|row| row.table == table.name).collect();
            if !names.contains(table.name) {
                count.derived += mine.len() as u64;
                count.unequal("no such table", mine.len() as u64);
                continue;
            }
            let theirs = stored(store, table, &path)?;
            for difference in differences(table, &mine, &theirs, count) {
                if show {
                    println!("{path}\n  {difference}");
                }
            }
        }
    }
    for table in TABLES.iter().filter(|table| names.contains(table.name)) {
        let asked = if names.contains("collections") {
            table.orphans.replace(PAGES, PAGES_AND_COLLECTIONS)
        } else {
            table.orphans.to_owned()
        };
        let orphans = store.query_row(&asked, [], |row| row.get::<_, i64>(0))? as u64;
        counts.entry(table.name).or_default().unequal("without a page", orphans);
    }
    report(total, unplaced, &refused, &counts, &mut times);
    let refused: u64 = refused.values().sum();
    println!("refused {refused}, and at most {} may be", options.refused_at_most);
    for (name, rows) in &unlisted {
        println!("{name} is no table of this comparison: derived {rows}");
    }
    println!("links to a page {links}, not found when that page moves {missed}");
    let is_whole = unplaced == 0 && refused <= options.refused_at_most && unlisted.is_empty();
    Ok(is_whole && missed == 0 && counts.values().all(|count| count.unequal == 0))
}

/// The table of each derived row that no entry of `TABLES` compares.
fn not_listed(derived: &[Row]) -> impl Iterator<Item = &'static str> + '_ {
    let is_listed = |name: &str| TABLES.iter().any(|table| table.name == name);
    derived.iter().map(|row| row.table).filter(move |name| !is_listed(name))
}

/// How many pairs of a link and a page it can lead to the derived rows of one page hold, and the pairs that a save of
/// the second page would not find by its keys. Such a link keeps its old edge after that page has moved.
fn moved_links(
    store: &Connection,
    derived: &[Row],
    catalogue: &Catalogue,
    inputs: &Inputs,
    keys: &mut HashMap<String, BTreeSet<String>>,
) -> rusqlite::Result<(u64, Vec<String>)> {
    let mut targets: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
    for row in derived.iter().filter(|row| row.table == "graph_dependencies") {
        let (Some(key), Some(target)) = (row.text("lookup_key"), row.text("raw_target")) else { continue };
        // A name in the prose is found by the names of the Entity, not by its path.
        if !key.starts_with(&format!("{NAME_MENTION}:")) {
            targets.entry(target).or_default().push(key);
        }
    }
    let (mut count, mut missed) = (0, Vec::new());
    for (target, written) in targets {
        let Ok(reached) = catalogue.names.reached(target, &inputs.layout) else {
            missed.push(format!("{target:?}, which the store did not answer"));
            continue;
        };
        for page in &reached {
            if !keys.contains_key(page) {
                keys.insert(page.to_owned(), page_keys(store, page, inputs)?);
            }
            count += 1;
            if !written.iter().any(|key| keys[page].contains(*key)) {
                missed.push(format!("{target:?} finds {page:?}"));
            }
        }
    }
    Ok((count, missed))
}

/// The lookup keys of the page's paths, old and new, and of its title.
fn page_keys(store: &Connection, page: &str, inputs: &Inputs) -> rusqlite::Result<BTreeSet<String>> {
    let mut names = store.prepare("SELECT ?1 UNION ALL SELECT prior_path FROM prior_paths WHERE path = ?1")?;
    let names = names.query_map([page], |row| row.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
    let mut keys: BTreeSet<String> = names.iter().flat_map(|name| path_keys(name, inputs)).collect();
    let title: String =
        store.query_row("SELECT COALESCE((SELECT title FROM pages WHERE path = ?1), '')", [page], |row| row.get(0))?;
    keys.insert(title_key(&title));
    Ok(keys)
}

fn stored(store: &Connection, table: &Table, path: &str) -> rusqlite::Result<Vec<Vec<(String, Cell)>>> {
    let mut statement = store.prepare(table.select)?;
    let columns: Vec<String> = statement.column_names().into_iter().map(str::to_owned).collect();
    let rows = statement.query_map([path], |row| {
        columns
            .iter()
            .enumerate()
            .map(|(at, column)| {
                let cell = match row.get_ref(at)? {
                    ValueRef::Null => Cell::Null,
                    ValueRef::Integer(value) => Cell::Int(value),
                    ValueRef::Real(value) => Cell::Real(value),
                    ValueRef::Text(value) => Cell::Text(String::from_utf8_lossy(value).into_owned()),
                    ValueRef::Blob(value) => Cell::Text(format!("blob {value:02x?}")),
                };
                Ok((column.clone(), cell))
            })
            .collect()
    })?;
    rows.collect()
}

fn cell<'a, K: AsRef<str>>(row: &'a [(K, Cell)], column: &str) -> &'a Cell {
    row.iter().find(|(name, _)| name.as_ref() == column).map_or(&Cell::Null, |(_, cell)| cell)
}

fn differences(table: &Table, mine: &[&Row], theirs: &[Vec<(String, Cell)>], count: &mut Count) -> Vec<String> {
    count.derived += mine.len() as u64;
    count.stored += theirs.len() as u64;
    let mut out = Vec::new();
    let mut left: Vec<&Row> = mine.to_vec();
    for stored in theirs {
        let same = |row: &&Row| table.key.iter().all(|key| cell(&row.cells, key) == cell(stored, key));
        let Some(at) = left.iter().position(same) else {
            count.unequal("missing", 1);
            out.push(format!("{}: missing {stored:?}", table.name));
            continue;
        };
        let row = left.swap_remove(at);
        let mut names: Vec<&str> = stored.iter().map(|(name, _)| name.as_str()).collect();
        names.extend(row.cells.iter().map(|(name, _)| *name).filter(|name| !stored.iter().any(|(known, _)| known == name)));
        let mut differ: Vec<&str> =
            names.into_iter().filter(|name| cell(&row.cells, name) != cell(stored, name)).collect();
        if table.name == TIME.0 {
            let before = differ.len();
            differ.retain(|name| *name != TIME.1);
            count.restamped += (before - differ.len()) as u64;
        }
        count.unequal(&differ.join("+"), u64::from(!differ.is_empty()));
        for name in differ {
            let (python, rust) = (cell(stored, name), cell(&row.cells, name));
            out.push(format!("{}.{name}\n    python {}\n    rust   {}", table.name, part(python, rust), part(rust, python)));
        }
    }
    for row in left {
        count.unequal("extra", 1);
        out.push(format!("{}: extra {:?}", table.name, row.cells));
    }
    out
}

/// A cell from a little before the place where it leaves the other.
fn part(cell: &Cell, other: &Cell) -> String {
    let (Cell::Text(text), Cell::Text(other)) = (cell, other) else { return format!("{cell:?}") };
    let same = text.chars().zip(other.chars()).take_while(|(a, b)| a == b).count();
    let shown: String = text.chars().skip(same.saturating_sub(60)).take(200).collect();
    format!("at {same}: {shown:?}")
}

fn report(
    total: u64,
    unplaced: u64,
    refused: &BTreeMap<Refusal, u64>,
    counts: &BTreeMap<&str, Count>,
    times: &mut [std::time::Duration],
) {
    println!("pages {total}: derived {}, refused {}, without a place {unplaced}", times.len(), refused.values().sum::<u64>());
    for (refusal, pages) in refused {
        println!("  refused {pages}: {}", refusal.0);
    }
    for table in &TABLES {
        let count = &counts[table.name];
        let causes: Vec<String> = count.causes.iter().map(|(cause, rows)| format!("{cause} {rows}")).collect();
        println!(
            "{:<26} stored {:>7}  derived {:>7}  unequal {:>6}  {}",
            table.name,
            count.stored,
            count.derived,
            count.unequal,
            causes.join(", ")
        );
    }
    println!("page rows with another time than the stored page {}", counts[TIME.0].restamped);
    times.sort_unstable();
    let at = |share: usize| times.get((times.len() * share).div_ceil(100).saturating_sub(1)).copied().unwrap_or_default();
    println!("derive time per page: p50 {:?}, p95 {:?}, longest {:?}", at(50), at(95), at(100));
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a table that the engine learns to write while this comparison says nothing of its rows.
    #[test]
    fn a_row_of_a_table_that_is_not_listed_is_named() {
        let row = |table| Row { table, cells: Vec::new() };
        let derived = [row("pages"), row("tide_tables"), row("graph_edges"), row("tide_tables")];
        assert_eq!(not_listed(&derived).collect::<Vec<_>>(), ["tide_tables", "tide_tables"]);
    }
}
