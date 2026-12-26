//! What a page of a save brings to the sensitivity of the store's items, as `sensitivity_lineage._derive_page` writes it.
//!
//! A class spreads along every claim that rests on an item, over the whole store. A page brings its own classes while
//! nothing rests on it yet. A save that would give another item a class, or take one that a page states, is Python's.

use std::collections::{BTreeMap, BTreeSet};

use rusqlite::{params, Connection, OptionalExtension};

use super::canonical::exists;
use super::Refusal;
use crate::derive::lineage::TEXT_KEY;
use crate::derive::rows::{Cell, Row};
use crate::protocol::Reason;

/// `citer`, `target`, `stater` and the lookup key of a claim that holds between two items.
type Edge = (i64, i64, i64, String);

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

/// `rows` are the page's own (`derive::lineage`).
pub fn write(tx: &Connection, path: &str, rows: &[Row]) -> Result<(), Refusal> {
    let of = |table: &'static str| rows.iter().filter(move |row| row.table == table);
    let item = item(tx, path)?;
    names(tx, item, of("sensitivity_names").filter_map(|row| row.text("lookup_key")).collect())?;
    let claims = of("sensitivity_claims").map(|row| {
        let key = row.text("lookup_key").unwrap_or_default();
        ((key, row.cell("reverse") == Some(&Cell::Int(1))), row.text("target").unwrap_or_default())
    });
    self::claims(tx, item, &claims.collect())?;
    let mut held = tx.prepare_cached("SELECT class FROM sensitivity_support WHERE item_id = ?1 AND basis = 'own'")?;
    let held = held.query_map([item], |row| row.get(0))?.collect::<rusqlite::Result<BTreeSet<String>>>()?;
    let own: BTreeSet<&str> = of("sensitivity_support").filter_map(|row| row.text("class")).collect();
    if !held.iter().map(String::as_str).eq(own.iter().copied()) {
        if !held.is_empty() {
            return Err(Refusal::ClassScope);
        }
        first_classes(tx, item, path, &own)?;
    }
    let stated = of("sensitivity_items").next().ok_or(Reason::StoreError)?;
    tx.execute(
        "UPDATE sensitivity_items SET content = ?1, label = ?2 WHERE item_id = ?3",
        params![stated.text("content"), stated.text("label"), item],
    )?;
    Ok(())
}

/// `_set_own` for an item that has no class yet, and what `_finish` writes of it: its generation, its place in the queue
/// of the scope pass, which then counts `vault_store_scope_rows`, and the stamp of the pages.
fn first_classes(tx: &Connection, item: i64, path: &str, own: &BTreeSet<&str>) -> Result<(), Refusal> {
    // Python passes the classes on to each item that rests on this one.
    let is_cited = exists(tx, "SELECT 1 FROM sensitivity_edges WHERE target = ?1", [item])?;
    // One batch moves the stamp once, so a save brings the classes of one page.
    let others = "SELECT 1 FROM scope_set_queue q JOIN store_derivation_queue d ON d.path = q.path WHERE q.path != ?1";
    if is_cited || exists(tx, "SELECT 1 FROM sensitivity_support WHERE item_id = ?1", [item])? || exists(tx, others, [path])? {
        return Err(Refusal::ClassScope);
    }
    for class in own {
        let new = "INSERT INTO sensitivity_support(item_id, class, basis) VALUES (?1, ?2, 'own')";
        tx.prepare_cached(new)?.execute(params![item, class])?;
    }
    tx.execute("UPDATE sensitivity_items SET generation = generation + 1 WHERE item_id = ?1", [item])?;
    tx.execute("INSERT OR IGNORE INTO scope_set_queue(path) VALUES (?1)", [path])?;
    let stamp = "INSERT INTO store_meta(key, value) VALUES ('sensitivity_pages_stamp', '1') \
                 ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)";
    tx.execute(stamp, [])?;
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
    for (key, is_reverse) in held.iter().filter(|(key, is_reverse)| !claims.contains_key(&(key.as_str(), *is_reverse))) {
        // The page had no graph rows until now, and Python derives the files again that its text named.
        if key.starts_with(TEXT_KEY) {
            return Err(Reason::PageUnported.into());
        }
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
    let added = claims.iter().filter(|((key, is_reverse), _)| !is_held(key, *is_reverse));
    let mut edges = Vec::new();
    for ((key, is_reverse), target) in added {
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

    /// A store in which the item 1 is the new page and the item 2 another one, and what `before` adds to it.
    fn store(before: &str) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(&format!(
                "CREATE TABLE sensitivity_items(item_id INTEGER PRIMARY KEY, key TEXT, generation INTEGER DEFAULT 0);
                 CREATE TABLE sensitivity_support(item_id, class, basis);
                 CREATE TABLE sensitivity_edges(citer, target, stater, lookup_key);
                 CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT);
                 CREATE TABLE scope_set_queue(path TEXT PRIMARY KEY);
                 CREATE TABLE store_derivation_queue(path TEXT PRIMARY KEY);
                 INSERT INTO sensitivity_items(key) VALUES ('{PAGE}'), ('Notes/Story.md');
                 INSERT INTO store_derivation_queue VALUES ('{PAGE}'), ('Notes/Story.md'); {before}"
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

    /// Python gives the files that the text of such a page named their classes again, once the graph holds the page.
    #[test]
    fn a_page_that_had_no_graph_rows_is_refused_by_name() {
        let held = |key: &str| {
            let store = store(&format!(
                "CREATE TABLE sensitivity_claims(stater, lookup_key, reverse, target);
                 CREATE TABLE sensitivity_work(kind, item_id, class);
                 CREATE TABLE sensitivity_retired(lookup_key, reverse, class);
                 INSERT INTO sensitivity_claims VALUES (1, {key}, 0, 'Story')"
            ));
            claims(&store, 1, &BTreeMap::new())
        };
        assert_eq!(held("char(0) || 'text:story'"), Err(Reason::PageUnported.into()));
        assert_eq!(held("char(0) || 'path:story'"), Ok(()));
    }

    fn classed(store: &Connection) -> Result<(), Refusal> {
        first_classes(store, 1, PAGE, &BTreeSet::from(["tide", "deck-log"]))
    }

    /// A class without its generation, its queued page or its stamp leaves a kept answer that shows the page.
    #[test]
    fn the_first_classes_of_a_page_move_what_a_kept_answer_is_known_by() {
        for (before, stamp) in [("", "1"), ("INSERT INTO store_meta VALUES ('sensitivity_pages_stamp', '9')", "10")] {
            let store = store(before);
            classed(&store).unwrap();
            let one = |sql: &str| store.query_row(sql, [], |row| row.get::<_, String>(0)).unwrap();
            let own = "SELECT group_concat(item_id || class || basis, ' ' ORDER BY class) FROM sensitivity_support";
            assert_eq!(one(own), "1deck-logown 1tideown");
            assert_eq!(one("SELECT group_concat(generation, ' ' ORDER BY item_id) FROM sensitivity_items"), "1 0");
            assert_eq!(one("SELECT group_concat(path) FROM scope_set_queue"), PAGE);
            assert_eq!(one("SELECT value FROM store_meta"), stamp);
        }
    }

    /// Where another page has to take the classes too, or moved the stamp in this save already, Python makes the save.
    #[test]
    fn classes_that_reach_another_page_are_refused_by_name() {
        for before in [
            "INSERT INTO sensitivity_edges VALUES (2, 1, 2, 'bill')",
            "INSERT INTO sensitivity_support VALUES (1, 'tide', 'cited')",
            "INSERT INTO scope_set_queue VALUES ('Notes/Story.md')",
        ] {
            assert_eq!(classed(&store(before)), Err(Refusal::ClassScope), "{before}");
        }
        // A page that waits for the scope pass since an earlier save is no page of this one.
        assert_eq!(classed(&store("INSERT INTO scope_set_queue VALUES ('Notes/Older.md')")), Ok(()));
    }
}
