//! The rows of which a page has many, written over the ones that stand.
//!
//! A page that gains one entry changes a few cells in the row of every other entry: its key, its lines and the page's
//! hash. Such a row keeps its number, its full text and most of its indexes, and only the cells that differ are written.

use std::collections::{BTreeMap, HashSet};

use rusqlite::types::{Value, ValueRef};
use rusqlite::{params_from_iter, Connection, OptionalExtension};

use super::derived::{bound, conflict, insert, UNIT_TEXTS};
use super::Refusal;
use crate::derive::rows::Row;

/// How many numbers stay free below a page that grew at its top, for the entries to come.
const ROOM: i64 = 1 << 12;

/// A table with a row for each part of a page. Readers take the parts of a page in the order of their numbers
/// (`lexstore.contributions`, `epistemic_graph.neighbors_for`), so the numbers follow the page.
pub(super) struct Parts {
    table: &'static str,
    /// The column with the page's path.
    page: &'static str,
    key: &'static str,
    /// The full-text table whose rows take the numbers of these.
    texts: Option<&'static str>,
}

pub(super) const UNITS: Parts =
    Parts { table: "semantic_units", page: "parent_path", key: "unit_ref", texts: Some(UNIT_TEXTS) };
pub(super) const NODES: Parts = Parts { table: "graph_nodes", page: "path", key: "node_key", texts: None };
pub(super) const EDGES: Parts = Parts { table: "graph_edges", page: "source_path", key: "edge_key", texts: None };

/// A new row, with its full text where the table has one.
pub(super) type Part<'a> = (&'a Row, Option<&'a Row>);

/// Leave the page with exactly `rows`, which come in the order of the page. What a reader finds is what taking every row
/// away and inserting all of them leaves, and that is what happens where these rows cannot be told apart or the table may
/// hold more than they give.
pub(super) fn write(tx: &Connection, parts: &Parts, path: &str, rows: &[Part]) -> Result<(), Refusal> {
    let columns = columns(tx, parts.table)?;
    let cells: Option<Vec<_>> = rows.iter().map(|(row, _)| ordered(row, &columns)).collect();
    let keys: HashSet<&str> = rows.iter().filter_map(|(row, _)| row.text(parts.key)).collect();
    let key = columns.iter().position(|(name, _)| name == parts.key);
    let (Some(cells), Some(key), true) = (cells, key, keys.len() == rows.len()) else {
        return in_full(tx, parts, path, rows, None);
    };
    let standing = Standing::read(tx, parts, path, &columns)?;
    let Some(&first) = standing.numbers.first().filter(|_| !rows.is_empty()) else {
        return in_full(tx, parts, path, rows, None);
    };

    // A log grows at its top, other pages at their end. A wrong pairing costs time and never a cell.
    let grown = rows.len() as i64 - standing.numbers.len() as i64;
    let (from_start, from_end) = (standing.paired(&cells, 0), standing.paired(&cells, grown));
    let (shift, pairs) =
        if cost(&from_end, &cells) < cost(&from_start, &cells) { (grown, from_end) } else { (0, from_start) };
    let above = shift.max(0);
    if above > 0 && first - above <= highest(tx, parts, first)? {
        let behind = highest(tx, parts, i64::MAX)? + 1;
        return in_full(tx, parts, path, rows, Some(behind + ROOM));
    }

    // A row whose key another of the new rows takes makes way first, and comes back at its number.
    let mut stays = vec![false; standing.numbers.len()];
    for pair in pairs.iter().flatten() {
        let is_taken = matches!(&standing.cells[pair.at][key], Value::Text(held) if keys.contains(held.as_str()));
        stays[pair.at] = !(is_taken && pair.differing.contains(&key));
    }
    let away = format!("DELETE FROM {} WHERE rowid = ?1", parts.table);
    for (number, _) in standing.numbers.iter().zip(&stays).filter(|(_, stays)| !**stays) {
        tx.prepare_cached(&away)?.execute([number])?;
    }
    let mut texts: BTreeMap<i64, Option<&Row>> = standing.numbers.iter().map(|number| (*number, None)).collect();
    for (at, ((row, text), pair)) in rows.iter().zip(&pairs).enumerate() {
        let number = match pair {
            Some(pair) if stays[pair.at] => {
                let number = standing.numbers[pair.at];
                update(tx, parts, &columns, &cells[at], &pair.differing, number)?;
                number
            }
            Some(pair) => insert(tx, row, Some(standing.numbers[pair.at]))?,
            None if (at as i64) < above => insert(tx, row, Some(first - above + at as i64))?,
            None => insert(tx, row, None)?,
        };
        texts.insert(number, *text);
    }
    match parts.texts {
        Some(table) => retext(tx, table, &texts),
        None => Ok(()),
    }
}

/// Take all of the page's rows away.
pub(super) fn remove(tx: &Connection, parts: &Parts, path: &str) -> Result<(), Refusal> {
    let Parts { table, page, .. } = parts;
    if let Some(texts) = parts.texts {
        let sql = format!("DELETE FROM {texts} WHERE rowid IN (SELECT rowid FROM {table} WHERE {page} = ?1)");
        tx.prepare_cached(&sql)?.execute([path])?;
    }
    tx.prepare_cached(&format!("DELETE FROM {table} WHERE {page} = ?1"))?.execute([path])?;
    Ok(())
}

/// Write every row anew, behind all others, the first one at the number `at` if there is one.
fn in_full(tx: &Connection, parts: &Parts, path: &str, rows: &[Part], mut at: Option<i64>) -> Result<(), Refusal> {
    remove(tx, parts, path)?;
    for (row, text) in rows {
        let number = insert(tx, row, at.take())?;
        if let Some(text) = text {
            insert(tx, text, Some(number))?;
        }
    }
    Ok(())
}

/// The table's columns, and which of them have a default.
fn columns(tx: &Connection, table: &str) -> Result<Vec<(String, bool)>, Refusal> {
    let mut columns = tx.prepare_cached("SELECT name, dflt_value IS NOT NULL FROM pragma_table_info(?1)")?;
    let columns = columns.query_map([table], |row| Ok((row.get(0)?, row.get(1)?)))?;
    Ok(columns.collect::<rusqlite::Result<_>>()?)
}

/// The row's cells in the order of the columns. None where an insertion would leave more than these cells: a default, or
/// an error for a column that the table lacks.
fn ordered<'a>(row: &'a Row, columns: &[(String, bool)]) -> Option<Vec<ValueRef<'a>>> {
    if !row.cells.iter().all(|(name, _)| columns.iter().any(|(known, _)| known == name)) {
        return None;
    }
    let cells = columns.iter().map(|(name, has_default)| match row.cell(name) {
        Some(cell) => Some(bound(cell)),
        None => (!has_default).then_some(ValueRef::Null),
    });
    cells.collect()
}

/// The highest number below `limit` that a row of the table or of its full text has, or 0.
fn highest(tx: &Connection, parts: &Parts, limit: i64) -> Result<i64, Refusal> {
    let mut highest = 0;
    for table in [Some(parts.table), parts.texts].into_iter().flatten() {
        let below = format!("SELECT rowid FROM {table} WHERE rowid < ?1 ORDER BY rowid DESC LIMIT 1");
        let below = tx.prepare_cached(&below)?.query_row([limit], |row| row.get::<_, i64>(0)).optional()?;
        highest = highest.max(below.unwrap_or_default());
    }
    Ok(highest)
}

/// The page's rows as they stand, in the order of their numbers.
struct Standing {
    numbers: Vec<i64>,
    cells: Vec<Vec<Value>>,
}

/// A row that stands at the place `at` for a new one, and the columns in which the two differ.
struct Pair {
    at: usize,
    differing: Vec<usize>,
}

impl Standing {
    fn read(tx: &Connection, parts: &Parts, path: &str, columns: &[(String, bool)]) -> Result<Standing, Refusal> {
        let names: Vec<&str> = columns.iter().map(|(name, _)| name.as_str()).collect();
        let (names, Parts { table, page, .. }) = (names.join(", "), parts);
        let sql = format!("SELECT rowid, {names} FROM {table} WHERE {page} = ?1 ORDER BY rowid");
        let mut statement = tx.prepare_cached(&sql)?;
        let mut rows = statement.query([path])?;
        let mut standing = Standing { numbers: Vec::new(), cells: Vec::new() };
        while let Some(row) = rows.next()? {
            standing.numbers.push(row.get(0)?);
            let mut cells = Vec::with_capacity(columns.len());
            for at in 1..=columns.len() {
                // No cell of a new row is a blob, so text that is not UTF-8 counts as different.
                cells.push(Value::try_from(row.get_ref(at)?).unwrap_or(Value::Blob(Vec::new())));
            }
            standing.cells.push(cells);
        }
        Ok(standing)
    }

    /// For each new row, the one that stands `shift` places before it.
    fn paired(&self, rows: &[Vec<ValueRef>], shift: i64) -> Vec<Option<Pair>> {
        let pair = |(at, cells): (usize, &Vec<ValueRef>)| {
            let at = usize::try_from(at as i64 - shift).ok()?;
            let held = self.cells.get(at)?;
            let differing = (0..cells.len()).filter(|&column| ValueRef::from(&held[column]) != cells[column]).collect();
            Some(Pair { at, differing })
        };
        rows.iter().enumerate().map(pair).collect()
    }
}

/// How much the pairs leave to write, in bytes: a cell with a text costs more than one with a line, for its full text is
/// written again with it. Either pairing has as many pairs.
fn cost(pairs: &[Option<Pair>], cells: &[Vec<ValueRef>]) -> usize {
    let size = |cell: &ValueRef| match cell {
        ValueRef::Text(held) | ValueRef::Blob(held) => size_of::<i64>() + held.len(),
        _ => size_of::<i64>(),
    };
    let left = |(pair, cells): (&Option<Pair>, &Vec<ValueRef>)| {
        pair.iter().flat_map(|pair| &pair.differing).map(|&column| size(&cells[column])).sum::<usize>()
    };
    pairs.iter().zip(cells).map(left).sum()
}

/// Write the differing cells of the row at `number`. SQLite touches only the indexes of the columns that are named.
fn update(
    tx: &Connection, parts: &Parts, columns: &[(String, bool)], cells: &[ValueRef], differing: &[usize], number: i64,
) -> Result<(), Refusal> {
    if differing.is_empty() {
        return Ok(());
    }
    let named: Vec<String> = differing.iter().map(|&column| format!("{} = ?", columns[column].0)).collect();
    let (table, named) = (parts.table, named.join(", "));
    let sql = format!("UPDATE {}{table} SET {named} WHERE rowid = ?", conflict(table));
    let values = differing.iter().map(|&column| cells[column]).chain([ValueRef::Integer(number)]);
    tx.prepare_cached(&sql)?.execute(params_from_iter(values))?;
    Ok(())
}

/// Give each number its full text, or none. The numbers go up, because FTS5 writes out what it gathered at a step back.
fn retext(tx: &Connection, table: &str, texts: &BTreeMap<i64, Option<&Row>>) -> Result<(), Refusal> {
    let held = format!("SELECT stemmed FROM {table} WHERE rowid = ?1");
    let away = format!("DELETE FROM {table} WHERE rowid = ?1");
    for (number, text) in texts {
        let wanted = text.and_then(|text| text.cell("stemmed")).map(bound);
        let is_same = |row: &rusqlite::Row| -> rusqlite::Result<bool> { Ok(wanted == Some(row.get_ref(0)?)) };
        match tx.prepare_cached(&held)?.query_row([number], is_same).optional()? {
            Some(true) => continue,
            Some(false) => drop(tx.prepare_cached(&away)?.execute([number])?),
            None => {}
        }
        if let Some(text) = text {
            insert(tx, text, Some(*number))?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const LOG: &str = "Notes/log.md";

    fn store() -> Connection {
        let store = Connection::open_in_memory().unwrap();
        let tables = "CREATE TABLE semantic_units(unit_ref TEXT NOT NULL, parent_path TEXT NOT NULL, content TEXT NOT NULL,
                                                  line INTEGER NOT NULL, context TEXT, UNIQUE(parent_path, unit_ref));
                      CREATE VIRTUAL TABLE unit_fts USING fts5(stemmed);
                      CREATE TABLE graph_edges(edge_key TEXT PRIMARY KEY, source_path TEXT NOT NULL, line INTEGER);";
        store.execute_batch(tables).unwrap();
        store
    }

    /// Save the page with these units, given by key and content, and check what stands then. How many rows changed.
    fn save(store: &Connection, path: &str, units: &[(String, String)]) -> u64 {
        let row = |(line, (key, content)): (usize, &(String, String))| {
            let (key, content) = (key.as_str(), content.as_str());
            let (page, line) = (path.into(), line.into());
            let cells = [("unit_ref", key.into()), ("parent_path", page), ("content", content.into()), ("line", line)];
            let text = Row::new("unit_fts", [("unit_ref", key.into()), ("stemmed", content.into())]);
            (Row::new("semantic_units", cells), text)
        };
        let rows: Vec<_> = units.iter().enumerate().map(row).collect();
        let parts: Vec<Part> = rows.iter().map(|(row, text)| (row, Some(text))).collect();
        let before = store.total_changes();
        store.execute_batch("BEGIN").unwrap();
        write(store, &UNITS, path, &parts).unwrap();
        store.execute_batch("COMMIT").unwrap();
        let changed = store.total_changes() - before;

        let held = "SELECT u.unit_ref, u.content, u.line, f.stemmed FROM semantic_units u LEFT JOIN unit_fts f \
                    ON f.rowid = u.rowid WHERE u.parent_path = ?1 ORDER BY u.rowid";
        let mut held = store.prepare(held).unwrap();
        let held = held.query_map([path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))).unwrap();
        let held: Vec<(String, String, i64, String)> = held.map(Result::unwrap).collect();
        let wanted = (0i64..).zip(units).map(|(line, (key, content))| (key.clone(), content.clone(), line, content.clone()));
        assert_eq!(held, wanted.collect::<Vec<_>>());
        let strays = "SELECT count(*) FROM unit_fts WHERE rowid NOT IN (SELECT rowid FROM semantic_units)";
        assert_eq!(store.query_row(strays, [], |row| row.get::<_, i64>(0)).unwrap(), 0);
        // FTS5 compares its index with the texts that it holds.
        store.execute("INSERT INTO unit_fts(unit_fts) VALUES ('integrity-check')", []).unwrap();
        changed
    }

    fn numbers(store: &Connection) -> Vec<i64> {
        let mut numbers = store.prepare("SELECT rowid FROM semantic_units WHERE parent_path = ?1 ORDER BY rowid").unwrap();
        numbers.query_map([LOG], |row| row.get(0)).unwrap().map(Result::unwrap).collect()
    }

    /// The units of a page of which each key holds the page's hash, as the engine's keys do.
    fn hashed(save: usize, contents: &[usize]) -> Vec<(String, String)> {
        let unit = |(at, content): (usize, &usize)| (format!("{save}:{at}"), format!("entry {content} of the pier"));
        contents.iter().enumerate().map(unit).collect()
    }

    /// The full text of an entry costs more than all else of it, and a log has hundreds that no save touches.
    #[test]
    fn an_entry_at_the_top_leaves_every_other_one_its_number_and_its_full_text() {
        let store = store();
        save(&store, "Notes/before.md", &hashed(0, &[1, 2]));
        let mut log: Vec<usize> = (0..200).collect();
        save(&store, LOG, &hashed(1, &log));
        save(&store, "Notes/behind.md", &hashed(0, &[3]));
        log.insert(0, 200);
        let in_full = save(&store, LOG, &hashed(2, &log));
        assert!(in_full > 4 * 200, "{in_full}");
        for entry in 201..210 {
            let stood = numbers(&store);
            log.insert(0, entry);
            let changed = save(&store, LOG, &hashed(entry, &log));
            assert!(changed < 2 * 200, "{changed}");
            assert_eq!(numbers(&store)[1..], stood);
        }
        // The same text once more, as where only the links of a page changed.
        assert_eq!(save(&store, LOG, &hashed(209, &log)), 0);
    }

    #[test]
    fn an_edit_and_an_entry_at_the_end_change_only_their_own_texts() {
        let store = store();
        let mut page: Vec<usize> = (0..200).collect();
        save(&store, LOG, &hashed(0, &page));
        save(&store, "Notes/behind.md", &hashed(0, &[3]));
        page[90] = 500;
        page.push(501);
        let stood = numbers(&store);
        let changed = save(&store, LOG, &hashed(1, &page));
        assert!(changed < 2 * 200, "{changed}");
        assert_eq!(numbers(&store)[..200], stood);
    }

    /// The key of a link names no place, so a link that moves takes a key that another row still has.
    #[test]
    fn rows_come_out_in_the_order_of_the_page_whatever_changed() {
        let mut seed = 7u32;
        let mut draw = |below: usize| {
            seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12_345);
            (seed >> 16) as usize % below
        };
        for is_hashed in [true, false] {
            let store = store();
            let mut page: Vec<usize> = Vec::new();
            for turn in 0..400 {
                match (draw(8), page.len()) {
                    (0 | 1, _) | (_, 0) => page.insert(0, turn),
                    (2, _) => page.push(turn),
                    (3, held) => page.insert(draw(held + 1), turn),
                    (4, held) => page[draw(held)] = turn,
                    (5, held) => drop(page.remove(draw(held))),
                    (6, held) => {
                        let linked = page.remove(draw(held));
                        page.insert(0, linked);
                    }
                    // A log that rotates: a new entry, and fewer of the old ones.
                    (_, held) => {
                        page.truncate(held.div_ceil(2));
                        page.insert(0, turn);
                    }
                }
                if draw(4) == 0 {
                    save(&store, "Notes/other.md", &hashed(turn, &[turn, turn + 1, turn + 2]));
                }
                let plain = |content: &usize| (format!("link {content}"), format!("entry {content} of the pier"));
                save(&store, LOG, &if is_hashed { hashed(turn, &page) } else { page.iter().map(plain).collect() });
            }
        }
    }

    /// An update would leave the old value where an insertion gives the default.
    #[test]
    fn a_column_that_this_engine_does_not_give_comes_back_to_its_default() {
        let store = store();
        store.execute_batch("ALTER TABLE semantic_units ADD COLUMN later INTEGER NOT NULL DEFAULT 3").unwrap();
        save(&store, LOG, &hashed(0, &[1, 2]));
        store.execute("UPDATE semantic_units SET later = 4", []).unwrap();
        save(&store, LOG, &hashed(1, &[1, 2]));
        let kept = "SELECT count(*) FROM semantic_units WHERE later = 3";
        assert_eq!(store.query_row(kept, [], |row| row.get::<_, i64>(0)).unwrap(), 2);
    }

    #[test]
    fn of_two_edges_with_one_key_the_later_one_stands() {
        let store = store();
        let edge = |key: &str, line: i64| {
            Row::new("graph_edges", [("edge_key", key.into()), ("source_path", LOG.into()), ("line", line.into())])
        };
        let saved = |edges: &[Row]| {
            write(&store, &EDGES, LOG, &edges.iter().map(|edge| (edge, None)).collect::<Vec<_>>()).unwrap();
            let mut held = store.prepare("SELECT edge_key, line FROM graph_edges ORDER BY rowid").unwrap();
            let held = held.query_map([], |row| Ok((row.get(0)?, row.get(1)?))).unwrap();
            held.map(Result::unwrap).collect::<Vec<(String, i64)>>()
        };
        let wanted = |edges: &[(&str, i64)]| edges.iter().map(|(key, line)| ((*key).to_owned(), *line)).collect::<Vec<_>>();
        assert_eq!(saved(&[edge("a", 1), edge("b", 2), edge("c", 3)]), wanted(&[("a", 1), ("b", 2), ("c", 3)]));
        assert_eq!(saved(&[edge("b", 1), edge("a", 2), edge("b", 3)]), wanted(&[("a", 2), ("b", 3)]));
        assert_eq!(saved(&[]), wanted(&[]));
    }
}
