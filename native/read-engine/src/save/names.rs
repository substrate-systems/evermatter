//! The names of the vault's Entities after a save, and the walks to the pages that a changed name leads elsewhere
//! (`vault_store.name_mention_pass`).
//!
//! A walk belongs to one name. It goes over the pages whose graph rows hold the name, and then over the pages whose
//! prose may hold it. A save takes the first step of each walk of its Entities. What the step leaves stays in the two
//! tables, and the store thread goes on from there.

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::sync::Arc;

use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{Map, Value};

use super::canonical::exists;
use super::Refusal;
use crate::derive::edges::NAME_MENTION;
use crate::derive::inputs::{EntityTypes, Inputs};
use crate::derive::mentions::{candidate_query, identity_key, keys_in_prose, Index};
use crate::derive::pyjson::{dumps, DEFAULT};
use crate::derive::unicode::{casefold, lower, nfc, strip};
use crate::derive::{Derivation, Source};
use crate::json::J;
use crate::protocol::Reason;

/// `NAME_MENTION_BATCH` and `NAME_MENTION_CHECKS`: the probes of an index and the pages that derive again in one step,
/// and the pages whose prose it reads.
const BATCH: usize = 20;
const CHECKS: usize = 100;
/// The phases of a walk: the pages whose rows hold the name, then the pages whose prose may hold it.
const RECORDED: i64 = 0;
const CANDIDATES: i64 = 1;
/// What a position in the index of candidates begins with, before the number of a row.
const INDEXED: &str = "index:";

/// The spellings of each changed name, by the page of the Entity and by the name's key.
type Changed = BTreeMap<String, BTreeMap<String, BTreeSet<String>>>;

struct Walk {
    key: String,
    /// The Entities whose change started it.
    paths: BTreeSet<String>,
    phase: i64,
    after: String,
    retry_at: Option<String>,
    spellings: BTreeSet<String>,
}

/// Keep the fields of an Entity's page as they were before the save, for `settle`, which takes the table away.
pub fn keep(tx: &Connection, path: &str, before: Option<&str>) -> Result<(), Refusal> {
    tx.execute_batch("CREATE TEMP TABLE IF NOT EXISTS changed_entities(path TEXT PRIMARY KEY, before TEXT)")?;
    tx.execute("INSERT INTO temp.changed_entities(path, before) VALUES (?1, ?2)", [Some(path), before])?;
    Ok(())
}

/// Give `inputs` the names that the save leaves, and start a walk for each name that it changes (`retain`). Whether a page
/// was kept.
pub fn settle(tx: &Connection, inputs: &mut Arc<Inputs>) -> Result<bool, Refusal> {
    if !exists(tx, "SELECT 1 FROM sqlite_temp_master WHERE name = 'changed_entities'", [])? {
        return Ok(false);
    }
    let kept: Vec<(String, Option<String>, Option<String>)> = tx
        .prepare(
            "SELECT path, before, (SELECT frontmatter_json FROM main.store_pages held WHERE held.path = kept.path) \
             FROM temp.changed_entities kept ORDER BY path",
        )?
        .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?
        .collect::<rusqlite::Result<_>>()?;
    tx.execute_batch("DROP TABLE temp.changed_entities")?;
    // A state that others read too stays as it is.
    let inputs = Arc::get_mut(inputs).ok_or(Reason::PageUnported)?;
    let types = inputs.entity_types.as_ref().ok_or(Reason::PageUnported)?;
    let (mut changed, mut names) = (Changed::new(), Vec::new());
    for (path, before, after) in kept {
        let before = named(types, &path, before.as_deref())?;
        if inputs.entity_names.get(&path).is_some_and(|stated| !stated.iter().eq(&before))
            || inputs.entity_names.contains_key(&path) == before.is_empty()
        {
            return Err(Refusal::Conflict);
        }
        let after = named(types, &path, after.as_deref())?;
        let keys: BTreeSet<_> = before.symmetric_difference(&after).map(|name| identity_key(name)).collect();
        let of = |key: &String| before.union(&after).filter(|name| identity_key(name) == *key).cloned().collect();
        if !keys.is_empty() {
            changed.insert(path.clone(), keys.into_iter().map(|key| (key.clone(), of(&key))).collect());
        }
        names.push((path, after));
    }
    for (path, after) in names {
        if after.is_empty() {
            inputs.entity_names.remove(&path);
        } else {
            inputs.entity_names.insert(path, after.into_iter().collect());
        }
    }
    // Without the table Python has still to derive every page with the names of now.
    if !changed.is_empty() && is_present(tx)? {
        restart(tx, &changed)?;
    }
    Ok(true)
}

/// The spellings that name the Entity at `path` (`registry_from_facts`, `index_spellings`). None for a page that names
/// none.
fn named(types: &EntityTypes, path: &str, fields: Option<&str>) -> Result<BTreeSet<String>, Refusal> {
    let fields: Map<String, Value> = match fields {
        Some(fields) if !fields.is_empty() => serde_json::from_str(fields).map_err(|_| Reason::StoreError)?,
        _ => return Ok(BTreeSet::new()),
    };
    let field = |name: &str| fields.get(name).filter(|value| !value.is_null());
    if field(&types.scope_field).is_some() {
        return Err(Reason::PageUnported.into()); // the page may belong to another instance than the vault's own
    }
    let place = path.strip_prefix(types.prefix.as_str()).and_then(|path| path.split_once('/'));
    let Some((_, file)) = place.filter(|(folder, file)| types.folders.contains(*folder) && !file.contains('/')) else {
        return Ok(BTreeSet::new());
    };
    let is_kept_out = field(&types.skip.0).and_then(Value::as_str) == Some(&types.skip.1);
    let (kind, status, entity) = (text(field("type"))?, text(field("status"))?, text(field("entity_type"))?);
    if is_kept_out
        || casefold(file) == "index.md"
        || !types.hubs.contains(&casefold(strip(&kind)))
        || casefold(&status) != "active"
        || !(types.tokens.contains(&token(&entity)) || types.names.contains(&casefold(strip(&entity))))
    {
        return Ok(BTreeSet::new());
    }
    let title = text(field("title"))?;
    let title = if title.is_empty() { file.rsplit_once('.').map_or(file, |(stem, _)| stem).to_owned() } else { title };
    let aliases: Vec<&str> = match field("aliases") {
        Some(Value::String(alias)) => vec![alias],
        Some(Value::Array(aliases)) => aliases.iter().filter_map(Value::as_str).collect(),
        _ => Vec::new(),
    };
    let spelled = |name: &str| {
        let key = identity_key(name);
        if key.contains(' ') || key.is_empty() { key } else { nfc(strip(name)) }
    };
    let names = std::iter::once(strip(&title)).chain(aliases).map(spelled);
    Ok(names.filter(|name| !name.is_empty()).collect())
}

/// `str(value or "")`.
fn text(value: Option<&Value>) -> Result<String, Refusal> {
    Ok(match value {
        None | Some(Value::Null | Value::Bool(false)) => String::new(),
        Some(Value::Bool(true)) => "True".to_owned(),
        Some(Value::String(text)) => text.clone(),
        Some(Value::Number(number)) if number.as_i64() == Some(0) => String::new(),
        Some(Value::Number(number)) if !number.is_f64() => number.to_string(),
        Some(Value::Array(items)) if items.is_empty() => String::new(),
        Some(Value::Object(fields)) if fields.is_empty() => String::new(),
        _ => return Err(Reason::PageUnported.into()),
    })
}

/// `normalize_entity_token`.
fn token(written: &str) -> String {
    let lowered = lower(strip(written));
    let words = lowered.split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit()));
    words.filter(|word| !word.is_empty()).collect::<Vec<_>>().join("-")
}

fn is_present(tx: &Connection) -> Result<bool, Refusal> {
    exists(tx, "SELECT 1 FROM sqlite_master WHERE name = 'graph_name_mention_pass'", [])
}

/// The walks that `chosen` picks, in the order of their names. Refuses one that failed: Python keeps count of that.
fn walks(tx: &Connection, chosen: &str, given: &J) -> Result<Vec<Walk>, Refusal> {
    let sql = format!(
        "SELECT name_key, phase, after, retry_at, spellings, attempts > 0 OR failed_phase IS NOT NULL, \
         (SELECT json_group_array(path) FROM graph_name_mention_pass_entities entity WHERE entity.name_key = walk.name_key) \
         FROM graph_name_mention_pass walk WHERE name_key IN ({chosen}) ORDER BY name_key"
    );
    let mut found = tx.prepare(&sql)?;
    let mut rows = found.query([dumps(given, DEFAULT)])?;
    let mut walks = Vec::new();
    let read = |text: String| serde_json::from_str(&text).map_err(|_| Reason::StoreError);
    while let Some(row) = rows.next()? {
        if row.get(5)? {
            return Err(Reason::PageUnported.into());
        }
        walks.push(Walk {
            key: row.get(0)?,
            phase: row.get(1)?,
            after: row.get(2)?,
            retry_at: row.get(3)?,
            spellings: read(row.get(4)?)?,
            paths: read(row.get(6)?)?,
        });
    }
    Ok(walks)
}

/// Walk again each changed name. It keeps the spellings and the Entities of its walk, whichever Entity started that.
fn restart(tx: &Connection, changed: &Changed) -> Result<(), Refusal> {
    let keys: BTreeSet<&String> = changed.values().flat_map(BTreeMap::keys).collect();
    let keys = J::Arr(keys.into_iter().map(J::str).collect());
    let held = walks(tx, "SELECT value FROM json_each(?1)", &keys)?;
    let mut fresh: BTreeMap<String, Walk> = held.into_iter().map(|walk| (walk.key.clone(), walk)).collect();
    for (path, keys) in changed {
        for (key, spellings) in keys {
            let walk = fresh.entry(key.clone()).or_insert_with(|| Walk {
                key: key.clone(),
                paths: BTreeSet::new(),
                phase: RECORDED,
                after: String::new(),
                retry_at: None,
                spellings: BTreeSet::new(),
            });
            (walk.phase, walk.after, walk.retry_at) = (RECORDED, String::new(), None);
            walk.paths.insert(path.clone());
            walk.spellings.extend(spellings.iter().cloned());
        }
    }
    fresh.values().try_for_each(|walk| store(tx, walk))
}

/// Keep a walk that goes on.
fn store(tx: &Connection, walk: &Walk) -> Result<(), Refusal> {
    let spellings = dumps(&J::Arr(walk.spellings.iter().map(J::str).collect()), DEFAULT);
    tx.execute(
        "INSERT OR REPLACE INTO graph_name_mention_pass(name_key, phase, after, attempts, retry_at, spellings, \
         failed_phase, failed_after) VALUES (?1, ?2, ?3, 0, ?4, ?5, NULL, NULL)",
        params![walk.key, walk.phase, walk.after, walk.retry_at, spellings],
    )?;
    let entity = "INSERT OR IGNORE INTO graph_name_mention_pass_entities(path, name_key) VALUES (?1, ?2)";
    for path in &walk.paths {
        tx.prepare_cached(entity)?.execute([path, &walk.key])?;
    }
    Ok(())
}

/// What one step may still do, and how many walks wait for their turn in it.
struct Budget {
    lookups: usize,
    pages: usize,
    checks: usize,
    owed: usize,
}

impl Budget {
    /// An even part of what is `left`, so that a long walk holds no other one back.
    fn share(&self, left: usize) -> usize {
        (left / self.owed.max(1)).max(1)
    }
}

/// The first step of the walks that the pages `written` started (`_name_mention_dependents`, `advance`): the pages that
/// derive again. A page in `covered` derives in any case. The rows of the save's own pages have to be there.
pub fn step(
    tx: &Connection,
    written: &[String],
    covered: impl Iterator<Item = String>,
    entities: &Index,
    inputs: &Inputs,
) -> Result<BTreeSet<String>, Refusal> {
    let mut found = BTreeSet::new();
    if !is_present(tx)? {
        return Ok(found);
    }
    let of_paths = "SELECT name_key FROM graph_name_mention_pass_entities WHERE path IN (SELECT value FROM json_each(?1))";
    let mut walks = walks(tx, of_paths, &J::Arr(written.iter().map(J::str).collect()))?;
    if walks.is_empty() {
        return Ok(found);
    }
    if !exists(tx, "SELECT 1 FROM sqlite_master WHERE name = 'name_mention_fts'", [])? {
        return Err(Reason::StoreSchema.into());
    }
    // The names before the save and after it: a page whose prose holds either has other rows now.
    let probe = entities.of_walks(walks.iter().map(|walk| (&walk.key, &walk.spellings)));
    let mut seen: HashSet<String> = covered.collect();
    let mut budget = Budget { lookups: BATCH, pages: BATCH, checks: CHECKS, owed: walks.len() };
    let mut is_stopped = false;
    for walk in walks.iter_mut().filter(|walk| walk.phase == RECORDED) {
        if budget.lookups == 0 || budget.pages == 0 {
            is_stopped = true;
            break;
        }
        budget.lookups -= 1;
        let mut room = budget.share(budget.pages);
        let size = room + seen.len() + 1;
        let rows = recorded(tx, walk, size)?;
        let (count, mut is_complete) = (rows.len(), true);
        for path in rows {
            if !seen.contains(&path) {
                if room == 0 {
                    is_complete = false;
                    break;
                }
                (room, budget.pages) = (room - 1, budget.pages - 1);
                seen.insert(path.clone());
                found.insert(path.clone());
            }
            walk.after = path;
        }
        walk.retry_at = None;
        if is_complete && count < size {
            // It takes its turn over the candidates in this step too.
            (walk.phase, walk.after) = (CANDIDATES, String::new());
        } else {
            budget.owed -= 1;
        }
    }
    let mut held: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut ended = HashSet::new();
    for walk in walks.iter_mut().filter(|walk| walk.phase == CANDIDATES && !is_stopped) {
        if budget.lookups == 0 || budget.checks == 0 || budget.pages == 0 {
            break;
        }
        budget.lookups -= 1;
        let (mut checks, mut room) = (budget.share(budget.checks), budget.share(budget.pages));
        let size = checks + 1;
        let rows = candidates(tx, walk, size)?;
        budget.owed -= 1;
        let (count, mut is_complete) = (rows.len(), true);
        for (number, path) in rows {
            if !seen.contains(&path) {
                if checks == 0 || room == 0 {
                    is_complete = false;
                    break;
                }
                (checks, budget.checks) = (checks - 1, budget.checks - 1);
                if !held.contains_key(&path) {
                    held.insert(path.clone(), named_in(tx, &path, &probe, inputs)?);
                }
                if held[&path].contains(&walk.key) {
                    (room, budget.pages) = (room - 1, budget.pages - 1);
                    seen.insert(path.clone());
                    found.insert(path);
                }
            }
            walk.after = format!("{INDEXED}{number:020}");
        }
        walk.retry_at = None;
        if is_complete && count < size {
            ended.insert(walk.key.clone());
        }
    }
    for walk in &walks {
        if ended.contains(&walk.key) {
            for table in ["graph_name_mention_pass", "graph_name_mention_pass_entities"] {
                tx.prepare_cached(&format!("DELETE FROM {table} WHERE name_key = ?1"))?.execute([&walk.key])?;
            }
        } else {
            store(tx, walk)?;
        }
    }
    Ok(found)
}

/// The next pages whose graph rows hold the walk's name.
fn recorded(tx: &Connection, walk: &Walk, size: usize) -> Result<Vec<String>, Refusal> {
    let mut rows = tx.prepare_cached(
        "SELECT DISTINCT source_path FROM graph_dependencies WHERE lookup_key = ?1 AND source_path > ?2 \
         ORDER BY source_path LIMIT ?3",
    )?;
    let rows = rows.query_map(params![format!("{NAME_MENTION}:{}", walk.key), walk.after, size as i64], |row| row.get(0))?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

/// The next pages whose prose may hold the walk's name (`StoreCandidates.seek`), by the numbers of their rows.
fn candidates(tx: &Connection, walk: &Walk, size: usize) -> Result<Vec<(i64, String)>, Refusal> {
    let after: i64 = match walk.after.strip_prefix(INDEXED) {
        Some(number) => number.parse().map_err(|_| Reason::StoreError)?,
        None => 0,
    };
    let mut rows = tx.prepare_cached(
        "SELECT names.rowid, p.path FROM name_mention_fts AS names CROSS JOIN pages p ON p.rowid = names.rowid \
         WHERE name_mention_fts MATCH ?1 AND names.rowid > ?2 AND p.in_kb = 1 ORDER BY names.rowid LIMIT ?3",
    )?;
    let rows = rows.query_map(params![candidate_query(&walk.key), after, size as i64], |row| Ok((row.get(0)?, row.get(1)?)))?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

/// The names of `probe` that the page's prose holds.
fn named_in(tx: &Connection, path: &str, probe: &Index, inputs: &Inputs) -> Result<BTreeSet<String>, Refusal> {
    let held = "SELECT body, mtime_ns FROM store_pages WHERE path = ?1";
    let read = |row: &rusqlite::Row| Ok((row.get_ref(0)?.as_bytes()?.to_vec(), row.get(1)?));
    // Python reads a page that the store does not hold from its file.
    let page: Option<(Vec<u8>, i64)> = tx.prepare_cached(held)?.query_row([path], read).optional()?;
    let (body, mtime_ns) = page.ok_or(Reason::PageUnported)?;
    let source = Source::read(path, inputs.place(tx, path)?, &body, mtime_ns, inputs)?;
    Ok(keys_in_prose(&Derivation::new(&source, inputs)?, probe).ok_or(Reason::PageUnported)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn types() -> EntityTypes {
        let set = |words: &[&str]| words.iter().map(|word| (*word).to_owned()).collect();
        EntityTypes {
            prefix: "Entities/".into(),
            folders: set(&["Boats"]),
            hubs: set(&["hub"]),
            tokens: set(&["boat", "small-boat"]),
            names: set(&["boats"]),
            skip: ("mentions".into(), "none".into()),
            scope_field: "vocabulary".into(),
        }
    }

    fn names(path: &str, fields: &str) -> Vec<String> {
        named(&types(), path, Some(fields)).unwrap().into_iter().collect()
    }

    #[test]
    fn only_an_active_page_in_the_folder_of_a_type_names_an_entity() {
        let page = r#"{"type": "Hub ", "status": "Active", "entity_type": "Small  boat", "title": " Kelp  Skiff "}"#;
        assert_eq!(names("Entities/Boats/Kelp skiff.md", page), ["kelp skiff"]);
        for path in ["Entities/Boats/Old/Kelp skiff.md", "Entities/Boats/Index.md", "Entities/Kelp skiff.md", "Notes/Boats/Kelp skiff.md"] {
            assert!(names(path, page).is_empty(), "{path}");
        }
        for (held, other) in [("Hub ", "note"), ("Active", "archived"), ("Small  boat", "raft"), (r#""title""#, r#""mentions": "none", "title""#)] {
            assert!(names("Entities/Boats/Kelp skiff.md", &page.replace(held, other)).is_empty(), "{other}");
        }
    }

    #[test]
    fn a_name_is_the_text_of_its_value() {
        let page = |fields: &str| format!(r#"{{"type": "hub", "status": "active", "entity_type": "boat"{fields}}}"#);
        let of = |fields: &str| names("Entities/Boats/Skiff.md", &page(fields));
        assert_eq!(of(""), ["Skiff"]);
        assert_eq!(of(r#", "title": 42, "aliases": "Reed""#), ["42", "Reed"]);
        assert_eq!(of(r#", "title": 0, "aliases": ["Reed", 7, " ", "Reed  Boat"]"#), ["Reed", "Skiff", "reed boat"]);
        // Python writes these in a form of its own, or reads the page by another vocabulary.
        for fields in [r#", "title": 1.5"#, r#", "title": ["Reed"]"#, r#", "vocabulary": "private""#] {
            assert!(named(&types(), "Entities/Boats/Skiff.md", Some(&page(fields))).is_err(), "{fields}");
        }
    }

    fn store_of(walks: &str) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(&format!(
                "CREATE TABLE graph_name_mention_pass(name_key TEXT PRIMARY KEY, phase INTEGER, after TEXT, \
                 attempts INTEGER, retry_at TEXT, spellings TEXT, failed_phase INTEGER, failed_after TEXT);\
                 CREATE TABLE graph_name_mention_pass_entities(path TEXT, name_key TEXT, PRIMARY KEY(path, name_key));\
                 INSERT INTO graph_name_mention_pass_entities VALUES ('Entities/Boats/Raft.md', 'reed');{walks}"
            ))
            .unwrap();
        store
    }

    fn reed() -> Changed {
        let spellings = BTreeMap::from([("reed".to_owned(), BTreeSet::from(["REED".to_owned()]))]);
        BTreeMap::from([("Entities/Boats/Skiff.md".to_owned(), spellings)])
    }

    #[test]
    fn a_changed_name_starts_its_walk_again_and_keeps_what_another_entity_began() {
        let store = store_of("INSERT INTO graph_name_mention_pass VALUES ('reed', 1, 'index:7', 0, 'later', '[\"Reed\"]', NULL, NULL);");
        restart(&store, &reed()).unwrap();
        let row = store.query_row("SELECT phase, after, retry_at, spellings FROM graph_name_mention_pass", [], |row| {
            Ok((row.get::<_, i64>(0)?, row.get::<_, String>(1)?, row.get::<_, Option<String>>(2)?, row.get::<_, String>(3)?))
        });
        assert_eq!(row.unwrap(), (0, String::new(), None, r#"["REED", "Reed"]"#.to_owned()));
        let entities = store.query_row("SELECT count(*) FROM graph_name_mention_pass_entities", [], |row| row.get::<_, i64>(0));
        assert_eq!(entities.unwrap(), 2);
    }

    #[test]
    fn a_walk_that_failed_is_pythons() {
        let store = store_of("INSERT INTO graph_name_mention_pass VALUES ('reed', 0, '', 1, NULL, '[\"Reed\"]', 0, 'Kelp.md');");
        assert_eq!(restart(&store, &reed()), Err(Reason::PageUnported.into()));
    }
}
