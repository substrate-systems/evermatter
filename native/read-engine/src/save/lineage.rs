//! What a page of a save brings to the sensitivity of the store's items, as `sensitivity_lineage._derive_page` writes it.
//!
//! A class spreads along every claim that rests on an item, over the whole store, so the classes that a page states go
//! on to each item that rests on it in the same commit. A class that a page no longer states stays with it and with its
//! citers until Python's store thread has looked whether something else still gives it. A save that would take a class
//! from a page that it newly cites is Python's.

use std::collections::{BTreeMap, BTreeSet};

use rusqlite::{params, Connection, OptionalExtension};

use super::canonical::exists;
use super::Refusal;
use crate::derive::lineage::TEXT_KEY;
use crate::derive::rows::{Cell, Row};
use crate::protocol::Reason;

/// `citer`, `target`, `stater` and the lookup key of a claim that holds between two items.
type Edge = (i64, i64, i64, String);

/// What the key of a row of a collection starts with, and that of a kept version of one (`ROW_KEY`, `HISTORY_KEY`). Any
/// other key is a page's or a file's.
const ROW_KEYS: [&str; 2] = ["/row/", "/history/"];

/// `_owe_linked_files`: owe each file that a page without graph rows began or ceased to name by the lookup key. The
/// triggers on `graph_dependencies` do it for every other page. The keys of files start with `BINARY_KEY`.
const OWE_FILES: &str = "INSERT INTO sensitivity_owed(key) SELECT i.key FROM sensitivity_names n \
                         JOIN sensitivity_items i ON i.item_id = n.item_id WHERE n.lookup_key = ?1 \
                         AND i.key >= '/binary/' AND i.key < '/binary0' ON CONFLICT(key) DO NOTHING";

/// `vault_store.sensitivity_lineage.NAME_RULE`, the rule by which `derive::lineage` gives the names and claims of a page.
const NAME_RULE: i64 = 3;

/// `_name_progress`: how far the names of the store's items follow `NAME_RULE`. Without its four triggers the store
/// proves nothing, because an older release could have written rows and left the value. The save of a store that says
/// nothing is Python's: these rows would delete what a newer rule states there, and nothing could put it back.
pub fn naming(tx: &Connection) -> Result<String, Refusal> {
    let proof = "SELECT value FROM store_meta WHERE key = 'sensitivity_name_rule' AND json_extract(value, '$[0]') = ?1 \
                 AND (SELECT count(*) FROM sqlite_master WHERE type = 'trigger' AND name IN ('sensitivity_name_rule_item', \
                 'sensitivity_name_rule_retired', 'sensitivity_name_rule_removal', 'sensitivity_name_rule_gone')) = 4";
    tx.query_row(proof, [NAME_RULE], |row| row.get(0)).optional()?.ok_or(Refusal::NameRule)
}

/// Write back what the rows of this save deleted by a trigger. Otherwise Python would name every item again after each
/// save, and until then hold back each answer that a class restricts.
pub fn keep_naming(tx: &Connection, naming: &str) -> Result<(), Refusal> {
    let keep = "INSERT OR REPLACE INTO store_meta(key, value) VALUES ('sensitivity_name_rule', ?1)";
    tx.execute(keep, [naming])?;
    Ok(())
}

/// `rows` are the page's own (`derive::lineage`). `changed` takes each item that gets a class here, for `finish`.
pub fn write(tx: &Connection, path: &str, rows: &[Row], changed: &mut BTreeSet<i64>) -> Result<(), Refusal> {
    let of = |table: &'static str| rows.iter().filter(move |row| row.table == table);
    let item = item(tx, path)?;
    names(tx, item, of("sensitivity_names").filter_map(|row| row.text("lookup_key")).collect())?;
    let claims = of("sensitivity_claims").map(|row| {
        let key = row.text("lookup_key").unwrap_or_default();
        ((key, row.cell("reverse") == Some(&Cell::Int(1))), row.text("target").unwrap_or_default())
    });
    self::claims(tx, item, &claims.collect())?;
    set_own(tx, item, &of("sensitivity_support").filter_map(|row| row.text("class")).collect(), changed)?;
    let stated = of("sensitivity_items").next().ok_or(Reason::StoreError)?;
    tx.execute(
        "UPDATE sensitivity_items SET content = ?1, label = ?2 WHERE item_id = ?3",
        params![stated.text("content"), stated.text("label"), item],
    )?;
    Ok(())
}

/// `_set_own`: the classes that the page itself states, and what each item that rests on it takes of them.
fn set_own(tx: &Connection, item: i64, own: &BTreeSet<&str>, changed: &mut BTreeSet<i64>) -> Result<(), Refusal> {
    let mut held = tx.prepare("SELECT class FROM sensitivity_support WHERE item_id = ?1 AND basis = 'own'")?;
    let held = held.query_map([item], |row| row.get(0))?.collect::<rusqlite::Result<BTreeSet<String>>>()?;
    for class in held.iter().filter(|class| !own.contains(class.as_str())) {
        // Another citation can still give the class. Until that is known the page keeps it.
        for sql in [
            "INSERT OR IGNORE INTO sensitivity_support(item_id, class, basis) VALUES (?1, ?2, 'cited')",
            "DELETE FROM sensitivity_support WHERE item_id = ?1 AND class = ?2 AND basis = 'own'",
            "INSERT OR IGNORE INTO sensitivity_work(kind, item_id, class) VALUES ('recheck', ?1, ?2)",
        ] {
            tx.prepare(sql)?.execute(params![item, class])?;
        }
    }
    for class in own.iter().filter(|class| !held.contains(**class)) {
        let is_new = !exists(tx, "SELECT 1 FROM sensitivity_support WHERE item_id = ?1 AND class = ?2", params![item, class])?;
        let new = "INSERT INTO sensitivity_support(item_id, class, basis) VALUES (?1, ?2, 'own')";
        tx.prepare_cached(new)?.execute(params![item, class])?;
        if is_new {
            changed.insert(item);
            spread(tx, item, class, changed)?;
        }
    }
    Ok(())
}

/// `_spread` from one item that now has the class. The walk stops at an item that has it already, because its citers have
/// it too.
fn spread(tx: &Connection, item: i64, class: &str, changed: &mut BTreeSet<i64>) -> Result<(), Refusal> {
    let mut gained = tx.prepare_cached(
        "WITH RECURSIVE up(id) AS (SELECT ?1 UNION SELECT e.citer FROM sensitivity_edges e JOIN up ON e.target = up.id \
         WHERE NOT EXISTS (SELECT 1 FROM sensitivity_support s WHERE s.item_id = e.citer AND s.class = ?2)) \
         INSERT OR IGNORE INTO sensitivity_support(item_id, class, basis) SELECT id, ?2, 'cited' FROM up \
         WHERE NOT EXISTS (SELECT 1 FROM sensitivity_support s WHERE s.item_id = up.id AND s.class = ?2) RETURNING item_id",
    )?;
    for citer in gained.query_map(params![item, class], |row| row.get(0))? {
        changed.insert(citer?);
    }
    Ok(())
}

/// `_finish`, for the items that a save gave a class: their generation, the places of their pages in the queue of the
/// scope pass, which then counts `vault_store_scope_rows`, and the stamps by which a kept answer is known, each once.
pub fn finish(tx: &Connection, changed: &BTreeSet<i64>) -> Result<(), Refusal> {
    let mut stamps = BTreeSet::new();
    for item in changed {
        tx.prepare_cached("UPDATE sensitivity_items SET generation = generation + 1 WHERE item_id = ?1")?.execute([item])?;
        let queue = "INSERT OR IGNORE INTO scope_set_queue(path) SELECT i.key FROM sensitivity_items i \
                     JOIN store_pages p ON p.path = i.key WHERE i.item_id = ?1";
        tx.prepare_cached(queue)?.execute([item])?;
        let key: String = tx.prepare_cached("SELECT key FROM sensitivity_items WHERE item_id = ?1")?.query_row([item], |row| row.get(0))?;
        let Some(row) = ROW_KEYS.iter().find_map(|prefix| key.strip_prefix(prefix)) else {
            stamps.insert("sensitivity_pages_stamp".to_owned());
            continue;
        };
        let mut held = tx.prepare_cached("SELECT DISTINCT collection_id FROM item_rows WHERE row_id = ?1")?;
        for collection in held.query_map([row], |row| row.get::<_, String>(0))? {
            stamps.insert(format!("sensitivity_rows_stamp:{}", collection?));
        }
    }
    for stamp in stamps {
        tx.prepare_cached(
            "INSERT INTO store_meta(key, value) VALUES (?1, '1') \
             ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)",
        )?
        .execute([stamp])?;
    }
    Ok(())
}

fn item(tx: &Connection, path: &str) -> Result<i64, Refusal> {
    let held = "SELECT item_id, retired FROM sensitivity_items WHERE key = ?1";
    match tx.query_row(held, [path], |row| Ok((row.get(0)?, row.get(1)?))).optional()? {
        Some((item, false)) => Ok(item),
        // Its rows keep what a page that is gone had there.
        Some((_, true)) => Err(Refusal::ClassScope),
        None => {
            let new = "INSERT INTO sensitivity_items(key) VALUES (?1) RETURNING item_id";
            Ok(tx.query_row(new, [path], |row| row.get(0))?)
        }
    }
}

/// `_set_names`. A name that the item had stays its name, so that an old claim still names it.
fn names(tx: &Connection, item: i64, names: BTreeSet<&str>) -> Result<(), Refusal> {
    let mut held = tx.prepare_cached("SELECT lookup_key, prior FROM sensitivity_names WHERE item_id = ?1")?;
    let held = held.query_map([item], |row| Ok((row.get(0)?, row.get(1)?)))?;
    let held = held.collect::<rusqlite::Result<BTreeMap<String, bool>>>()?;
    for (key, is_prior) in &held {
        if *is_prior == names.contains(key.as_str()) {
            let set = "UPDATE sensitivity_names SET prior = ?1 WHERE item_id = ?2 AND lookup_key = ?3";
            tx.prepare_cached(set)?.execute(params![!is_prior, item, key])?;
        }
    }
    let new: Vec<&str> = names.into_iter().filter(|key| !held.contains_key(*key)).collect();
    for key in &new {
        tx.prepare_cached("INSERT INTO sensitivity_names(lookup_key, item_id) VALUES (?1, ?2)")?.execute(params![key, item])?;
    }
    let mut edges = Vec::new();
    for key in &new {
        takes_no_retired_class(tx, item, key, true)?;
        // A claim that another item made before now names this one as well.
        let mut claims = tx.prepare_cached("SELECT stater, reverse FROM sensitivity_claims WHERE lookup_key = ?1")?;
        let mut claims = claims.query([key])?;
        while let Some(claim) = claims.next()? {
            let (stater, is_reverse) = (claim.get(0)?, claim.get(1)?);
            let (citer, target) = if is_reverse { (item, stater) } else { (stater, item) };
            edges.push((citer, target, stater, (*key).to_owned()));
        }
    }
    cite(tx, edges)
}

/// `_set_claims`, over each lookup key with the side that claims, and the target as its author wrote it.
fn claims(tx: &Connection, item: i64, claims: &BTreeMap<(&str, bool), &str>) -> Result<(), Refusal> {
    let mut held = tx.prepare_cached("SELECT lookup_key, reverse FROM sensitivity_claims WHERE stater = ?1")?;
    let held = held.query_map([item], |row| Ok((row.get(0)?, row.get(1)?)))?;
    let held = held.collect::<rusqlite::Result<BTreeSet<(String, bool)>>>()?;
    let is_held = |key: &str, is_reverse: bool| held.contains(&(key.to_owned(), is_reverse));
    let gone = || held.iter().filter(|(key, is_reverse)| !claims.contains_key(&(key.as_str(), *is_reverse)));
    let new = || claims.iter().filter(|((key, is_reverse), _)| !is_held(key, *is_reverse));
    let changed = gone().map(|(key, _)| key.as_str()).chain(new().map(|((key, _), _)| *key));
    for name in changed.filter_map(|key| key.strip_prefix(TEXT_KEY)).filter(|name| !name.is_empty()) {
        tx.prepare_cached(OWE_FILES)?.execute([name])?;
    }
    for (key, is_reverse) in gone() {
        let gone = "DELETE FROM sensitivity_claims WHERE stater = ?1 AND lookup_key = ?2 AND reverse = ?3";
        tx.prepare_cached(gone)?.execute(params![item, key, is_reverse])?;
        // The citer may have held a class only by this claim, which Python's next pass checks.
        let end = if *is_reverse { "target" } else { "citer" };
        let edges = format!("sensitivity_edges WHERE stater = ?1 AND lookup_key = ?2 AND {end} = ?1");
        let checked = format!(
            "INSERT OR IGNORE INTO sensitivity_work(kind, item_id, class) SELECT 'recheck', e.citer, s.class \
             FROM (SELECT citer, target FROM {edges}) e JOIN sensitivity_support s ON s.item_id = e.target"
        );
        tx.prepare_cached(&checked)?.execute(params![item, key])?;
        tx.prepare_cached(&format!("DELETE FROM {edges}"))?.execute(params![item, key])?;
        if !is_reverse {
            let retired = "INSERT OR IGNORE INTO sensitivity_work(kind, item_id, class) \
                           SELECT DISTINCT 'recheck', ?1, class FROM sensitivity_retired WHERE lookup_key = ?2 AND reverse = 0";
            tx.prepare_cached(retired)?.execute(params![item, key])?;
        }
    }
    let mut edges = Vec::new();
    for ((key, is_reverse), target) in new() {
        let new = "INSERT INTO sensitivity_claims(stater, lookup_key, reverse, target) VALUES (?1, ?2, ?3, ?4)";
        tx.prepare_cached(new)?.execute(params![item, key, is_reverse, target])?;
        let mut named = tx.prepare_cached("SELECT item_id FROM sensitivity_names WHERE lookup_key = ?1")?;
        for other in named.query_map([key], |row| row.get(0))? {
            let (citer, target) = if *is_reverse { (other?, item) } else { (item, other?) };
            edges.push((citer, target, item, (*key).to_owned()));
        }
        if !is_reverse {
            takes_no_retired_class(tx, item, key, false)?;
        }
    }
    cite(tx, edges)
}

/// `_cite`, for targets whose classes the citer holds already.
fn cite(tx: &Connection, mut edges: Vec<Edge>) -> Result<(), Refusal> {
    edges.retain(|(citer, target, ..)| citer != target);
    edges.sort_unstable();
    edges.dedup();
    let edge = "INSERT OR IGNORE INTO sensitivity_edges(citer, target, stater, lookup_key) VALUES (?1, ?2, ?3, ?4)";
    let gains = "SELECT 1 FROM sensitivity_support s WHERE s.item_id = ?1 AND NOT EXISTS \
                 (SELECT 1 FROM sensitivity_support h WHERE h.item_id = ?2 AND h.class = s.class)";
    for (citer, target, stater, key) in &edges {
        tx.prepare_cached(edge)?.execute(params![citer, target, stater, key])?;
        if tx.prepare_cached(gains)?.exists([target, citer])? {
            return Err(Refusal::ClassScope);
        }
    }
    Ok(())
}

/// Refuse a name, or a claim on one, that still carries the class of an item that is gone.
fn takes_no_retired_class(tx: &Connection, item: i64, key: &str, is_reverse: bool) -> Result<(), Refusal> {
    let gains = "SELECT 1 FROM sensitivity_retired r WHERE r.lookup_key = ?1 AND r.reverse = ?2 AND NOT EXISTS \
                 (SELECT 1 FROM sensitivity_support s WHERE s.item_id = ?3 AND s.class = r.class)";
    if exists(tx, gains, params![key, is_reverse, item])? { Err(Refusal::ClassScope) } else { Ok(()) }
}

#[cfg(test)]
mod tests {
    use super::*;

    const PAGE: &str = "Notes/Bill.md";

    /// A store in which the item 1 is the page of the save, 2 a page that rests on it, 3 one that rests on 2, 4 a row of a
    /// collection that rests on 3, and 5 a page that nothing ties to them.
    fn store(before: &str) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(&format!(
                "CREATE TABLE sensitivity_items(item_id INTEGER PRIMARY KEY, key TEXT, generation INTEGER DEFAULT 0);
                 CREATE TABLE sensitivity_support(item_id, class, basis, PRIMARY KEY(item_id, class, basis));
                 CREATE TABLE sensitivity_edges(citer, target, stater, lookup_key);
                 CREATE TABLE sensitivity_work(kind, item_id, class, PRIMARY KEY(kind, item_id, class));
                 CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT);
                 CREATE TABLE scope_set_queue(path TEXT PRIMARY KEY);
                 CREATE TABLE store_pages(path TEXT PRIMARY KEY);
                 CREATE TABLE store_derivation_queue(path TEXT PRIMARY KEY);
                 CREATE TABLE item_rows(row_id, collection_id);
                 INSERT INTO sensitivity_items(key) VALUES ('{PAGE}'), ('Notes/Story.md'), ('Notes/Tale.md'), ('/row/r9'), ('Notes/Rope.md');
                 INSERT INTO store_pages VALUES ('{PAGE}'), ('Notes/Story.md'), ('Notes/Tale.md'), ('Notes/Rope.md');
                 INSERT INTO item_rows VALUES ('r9', 'ropes');
                 INSERT INTO sensitivity_edges VALUES (2, 1, 2, 'bill'), (3, 2, 3, 'story'), (4, 3, 4, 'tale'); {before}"
            ))
            .unwrap();
        store
    }

    /// A value that a newer rule wrote, or an older release could have left, says nothing of the names that a save writes.
    #[test]
    fn the_names_of_a_store_follow_this_rule_or_the_save_is_pythons() {
        let triggers = |names: &[&str]| -> String {
            let made = names.iter().map(|name| {
                let name = format!("sensitivity_name_rule_{name}");
                format!("CREATE TRIGGER {name} AFTER DELETE ON store_derivation_queue BEGIN SELECT 1; END;")
            });
            made.collect()
        };
        let all = triggers(&["item", "retired", "removal", "gone"]);
        let named = |triggers: &str, value: &str| {
            naming(&store(&format!("{triggers} INSERT INTO store_meta VALUES ('sensitivity_name_rule', '{value}')")))
        };
        assert_eq!(named(&all, "[3, 3, null]"), Ok("[3, 3, null]".to_owned()));
        assert_eq!(named(&all, "[3, 0, 17]"), Ok("[3, 0, 17]".to_owned()));
        for value in ["[2, 3, null]", "[4, 0, null]"] {
            assert_eq!(named(&all, value), Err(Refusal::NameRule), "{value}");
        }
        assert_eq!(named(&triggers(&["item", "retired", "removal"]), "[3, 3, null]"), Err(Refusal::NameRule));
        assert_eq!(naming(&store(&all)), Err(Refusal::NameRule));
    }

    /// Python gives a file its classes again once the text that names it says so, or no longer does. A file that nobody
    /// owes keeps the class of a page in the bin, or shows what a page there protects.
    #[test]
    fn a_page_without_graph_rows_owes_the_files_that_its_text_begins_or_ceases_to_name() {
        let store = store(
            "CREATE TABLE sensitivity_claims(stater, lookup_key, reverse, target);
             CREATE TABLE sensitivity_names(lookup_key, item_id, prior DEFAULT 0);
             CREATE TABLE sensitivity_retired(lookup_key, reverse, class);
             CREATE TABLE sensitivity_owed(key TEXT PRIMARY KEY);
             INSERT INTO sensitivity_items(item_id, key) VALUES (6, '/binary/map.png'), (7, '/binary/sail.png'), (8, '/binary/key.png');
             INSERT INTO sensitivity_names(lookup_key, item_id) VALUES ('map', 6), ('sail', 7), ('key', 8), ('sail', 5);
             INSERT INTO sensitivity_claims VALUES (1, char(0) || 'text:', 0, ''), (1, char(0) || 'text:map', 0, ''),
                 (1, char(0) || 'text:key', 0, '')",
        );
        let texts = ["", "sail", "key"].map(|name| format!("{TEXT_KEY}{name}"));
        claims(&store, 1, &texts.iter().map(|key| ((key.as_str(), false), "")).collect()).unwrap();
        let owed = "SELECT group_concat(key, ' ' ORDER BY key) FROM sensitivity_owed";
        let owed: String = store.query_row(owed, [], |row| row.get(0)).unwrap();
        assert_eq!(owed, "/binary/map.png /binary/sail.png");
    }

    /// The page is outside the graph, whose triggers tell Python of a file for every other page. Unless the save tells of
    /// it, the file stays open to a caller who may not read the page.
    #[test]
    fn a_file_that_a_page_outside_the_graph_names_waits_for_its_classes() {
        let store = store(
            "CREATE TABLE sensitivity_claims(stater, lookup_key, reverse, target);
             CREATE TABLE sensitivity_names(lookup_key, item_id, prior DEFAULT 0);
             CREATE TABLE sensitivity_retired(lookup_key, reverse, class);
             CREATE TABLE sensitivity_owed(key TEXT PRIMARY KEY);
             INSERT INTO sensitivity_items(item_id, key) VALUES (6, '/binary/Files/quay.png'), (7, '/binary/Files/pier.png');
             INSERT INTO sensitivity_names(lookup_key, item_id) VALUES ('quay.png', 6), ('story', 2), ('pier.png', 7)",
        );
        let named = ["", "quay.png", "story"].map(|name| format!("{TEXT_KEY}{name}"));
        for _again in 0..2 {
            claims(&store, 1, &named.iter().map(|key| ((key.as_str(), false), "")).collect()).unwrap();
        }
        let one = |sql: &str| store.query_row(sql, [], |row| row.get::<_, String>(0)).unwrap();
        assert_eq!(one("SELECT group_concat(key) FROM sensitivity_owed"), "/binary/Files/quay.png");
        assert_eq!(one("SELECT count(*) || '' FROM sensitivity_edges"), "3", "none but the edges of the store itself");
    }

    /// The rows of `sql` after a save that states `own`, in one text.
    fn after(before: &str, own: &[&str], sql: &[&str]) -> Vec<String> {
        let store = store(before);
        let mut changed = BTreeSet::new();
        set_own(&store, 1, &own.iter().copied().collect(), &mut changed).unwrap();
        finish(&store, &changed).unwrap();
        let one = |sql: &&str| store.query_row(sql, [], |row| row.get::<_, Option<String>>(0)).unwrap().unwrap_or_default();
        sql.iter().map(one).collect()
    }

    const SUPPORT: &str = "SELECT group_concat(item_id || class || basis, ' ' ORDER BY item_id, class, basis) FROM sensitivity_support";
    const GENERATIONS: &str = "SELECT group_concat(generation, ' ' ORDER BY item_id) FROM sensitivity_items";
    const QUEUE: &str = "SELECT group_concat(path, ' ' ORDER BY path) FROM scope_set_queue";
    const STAMPS: &str = "SELECT group_concat(key || '=' || value, ' ' ORDER BY key) FROM store_meta";
    const WORK: &str = "SELECT group_concat(kind || item_id || class, ' ' ORDER BY class) FROM sensitivity_work";

    /// A class without its generation, its queued page or its stamp leaves a kept answer that shows the page.
    #[test]
    fn a_class_reaches_all_that_rests_on_the_page_in_the_same_save() {
        let all = [SUPPORT, GENERATIONS, QUEUE, STAMPS, WORK];
        let found = after("INSERT INTO store_meta VALUES ('sensitivity_pages_stamp', '9')", &["tide", "deck"], &all);
        assert_eq!(found, [
            "1deckown 1tideown 2deckcited 2tidecited 3deckcited 3tidecited 4deckcited 4tidecited",
            "1 1 1 1 0",
            "Notes/Bill.md Notes/Story.md Notes/Tale.md",
            "sensitivity_pages_stamp=10 sensitivity_rows_stamp:ropes=1",
            "",
        ]);
    }

    #[test]
    fn the_walk_stops_where_the_class_is_and_moves_nothing_there() {
        let held = "INSERT INTO sensitivity_support VALUES (2, 'tide', 'own'), (3, 'tide', 'cited'), (4, 'tide', 'cited')";
        assert_eq!(after(held, &["tide"], &[GENERATIONS, QUEUE, STAMPS]), ["1 0 0 0 0", PAGE, "sensitivity_pages_stamp=1"]);
        // The page had the class by a citation, so everything that rests on it has it already.
        let cited = "INSERT INTO sensitivity_support VALUES (1, 'tide', 'cited')";
        assert_eq!(after(cited, &["tide"], &[SUPPORT, GENERATIONS, STAMPS]), ["1tidecited 1tideown", "0 0 0 0 0", ""]);
    }

    /// Python's store thread takes the class away, once nothing else gives it. Until then nobody sees more.
    #[test]
    fn a_class_that_the_page_no_longer_states_stays_until_it_is_looked_at() {
        let held = "INSERT INTO sensitivity_support VALUES (1, 'tide', 'own'), (2, 'tide', 'cited')";
        assert_eq!(after(held, &[], &[SUPPORT, GENERATIONS, WORK]), ["1tidecited 2tidecited", "0 0 0 0 0", "recheck1tide"]);
    }

    #[test]
    fn two_pages_that_rest_on_each_other_end_the_walk() {
        let round = "INSERT INTO sensitivity_edges VALUES (1, 3, 1, 'tale')";
        assert_eq!(after(round, &["tide"], &[GENERATIONS]), ["1 1 1 1 0"]);
    }
}
