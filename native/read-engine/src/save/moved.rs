//! The rows of a page that moves to another path (`vault_store.write._move_page` and what the commit and the derivation
//! do for its two paths). `canonical`, `derived` and `txn` call it at the places where Python's own steps stand.
//!
//! A save that the store does not say enough about is refused here before its first statement on the page.

use std::collections::{BTreeSet, HashMap};
use std::sync::OnceLock;

use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{Map, Value};

use super::bin;
use super::canonical::{exists, in_schema, matches, Image, Stamp, Stored, ORIGIN};
use super::plan::{Plan, Write};
use super::Refusal;
use crate::derive::inputs::Layout;
use crate::derive::page::{identity, stored_ref, IDENTITY_KEYS};
use crate::derive::unicode::casefold;
use crate::derive::value::V;
use crate::model::PageRef;
use crate::protocol::Reason;

/// `write.MEDIA_PAYLOAD_WRITE_REASON`: the audit row of a page that is itself an original, whose rows Python meters.
const ORIGINAL: &str = "preserve original Markdown";
/// `extraction_parts.SOURCE_FIELDS` and `FOLDER_SUFFIX`: a page whose further parts move with it.
const PARTS: [&str; 2] = ["extraction_parts", "next_part"];
const PARTS_FOLDER: &str = ".parts";
/// The pages that every save shares, which stand where they stand.
const SHARED: [&str; 2] = ["log.md", "index.md"];

/// The old and the new path of the page that a save moves.
pub type Paths<'a> = (&'a str, &'a str);

/// The one move of `images`.
pub fn paths(images: &[Image]) -> Option<Paths<'_>> {
    images.iter().find_map(|image| Some((image.from.as_ref()?.as_str(), image.page.as_str())))
}

/// Refuse a move that is not this engine's, or whose two paths are not what the plan read. `before` is what the store
/// holds at the old path.
pub fn check(tx: &Connection, plan: &Plan, write: &Write, before: Option<&Stored>) -> Result<(), Refusal> {
    let (from, to) = (write.held_at(), write.page());
    let moves = plan.writes.iter().filter(|write| matches!(write, Write::Moved { .. })).count();
    // Python writes relations after the moves, in a store that has both paths of a page in its queues.
    if moves != 1 || plan.relations.is_some() || !plan.landings.is_empty() {
        return Err(Reason::NotPorted.into());
    }
    for page in [from, to] {
        if in_schema(page) {
            return Err(Refusal::PolicyChange);
        }
        let name = page.as_str().rsplit('/').next().unwrap_or_default().to_lowercase();
        let is_hidden = page.as_str().split('/').any(|part| part.starts_with('.'));
        if !page.is_markdown() || is_hidden || SHARED.contains(&name.as_str()) {
            return Err(Reason::NotPorted.into());
        }
        if page.as_str().starts_with(&plan.entities) {
            return Err(Reason::PageUnported.into());
        }
    }
    let is_ours = |page: &PageRef| page == from || page == to;
    let others = plan.writes.iter().filter(|other| !matches!(other, Write::Moved { .. }));
    if from == to || others.into_iter().any(|other| is_ours(other.page())) {
        return Err(Refusal::Conflict);
    }
    let before = before.filter(|before| matches(Some(before), write.base())).ok_or(Refusal::Conflict)?;
    let to = [to.as_str()];
    if exists(tx, "SELECT 1 FROM store_pages WHERE path = ?1", to)?
        || exists(tx, "SELECT 1 FROM store_binaries WHERE path = ?1", to)?
    {
        return Err(Refusal::Conflict);
    }
    ordinary(tx, from, before)?;
    bin::check(tx, plan, write)
}

/// Refuse a page that brings more than its own rows.
fn ordinary(tx: &Connection, from: &PageRef, before: &Stored) -> Result<(), Refusal> {
    let header = header(before)?;
    let marked = "SELECT 1 FROM store_audit WHERE path = ?1 AND revision = ?2 AND sha256 = ?3 AND reason = ?4";
    let is_original = exists(tx, marked, params![from.as_str(), before.revision, before.sha256, ORIGINAL])?;
    let folder = format!("{}{PARTS_FOLDER}", from.as_str().strip_suffix(".md").unwrap_or(from.as_str()));
    // `/` sorts right before `0`, so the range is what the folder holds.
    let below = "SELECT 1 FROM store_pages WHERE path >= ?1 AND path < ?2";
    let has_parts = PARTS.iter().any(|field| header.contains_key(*field))
        || exists(tx, below, [format!("{folder}/"), format!("{folder}0")])?;
    let has_custody = exists(tx, "SELECT 1 FROM store_canonicity WHERE path = ?1", [from.as_str()])?;
    if is_original || has_parts || !has_custody { Err(Reason::PageUnported.into()) } else { Ok(()) }
}

fn header(page: &Stored) -> Result<Map<String, Value>, Refusal> {
    match page.fields.as_deref() {
        None | Some("") => Ok(Map::new()),
        Some(fields) => serde_json::from_str(fields).map_err(|_| Reason::StoreError.into()),
    }
}

/// `relationships.page_reference`.
fn reference(header: &Map<String, Value>) -> Result<Option<String>, Refusal> {
    let fields = header.iter().filter(|(name, _)| IDENTITY_KEYS.contains(&name.as_str())).map(|(name, value)| {
        let value = match value {
            Value::Null => V::Null,
            Value::Bool(value) => V::Bool(*value),
            Value::String(text) => V::str(text),
            Value::Number(number) => V::Int(number.as_i64().ok_or(Reason::PageUnported)?),
            Value::Array(_) | Value::Object(_) => return Err(Reason::PageUnported.into()),
        };
        Ok((V::str(name), value))
    });
    let identity = identity(&V::Map(fields.collect::<Result<_, Refusal>>()?)).map_err(|_| Reason::PageUnported)?;
    Ok(stored_ref(&identity))
}

/// Refuse a path whose derived rows are still those of an earlier change.
pub fn derived(tx: &Connection, page: &PageRef) -> Result<(), Refusal> {
    let waits = "SELECT 1 FROM store_derivation_queue WHERE path = ?1";
    if exists(tx, waits, [page.as_str()])? { Err(Refusal::Dependents) } else { Ok(()) }
}

/// Refuse a move of a page to which another page links than those that the plan names (`write.check`, by the rule of
/// `vault._select_inbound_wikilinks`). It runs before the first statement of the save, and names no page.
pub fn linked(tx: &Connection, plan: &Plan, layout: Option<&Layout>) -> Result<(), Refusal> {
    let asked = plan.writes.iter().find_map(|write| match write {
        Write::Moved { from, linked_from: Some(linked_from), .. } => Some((from, linked_from)),
        _ => None,
    });
    let Some((from, linked_from)) = asked else { return Ok(()) };
    let layout = layout.ok_or(Reason::NotPorted)?;
    let failed = "SELECT 1 FROM store_derivation_queue WHERE path = ?1 AND failed_code IS NOT NULL";
    if exists(tx, failed, [from.as_str()])? {
        return Err(Refusal::PathFailed);
    }
    // A page that waits has links that no row shows yet, and Python reads them from its text.
    if exists(tx, "SELECT 1 FROM store_derivation_queue", [])? {
        return Err(Refusal::Dependents);
    }
    let bare = |path: &str| path.strip_suffix(".md").unwrap_or(path).to_owned();
    let target = bare(from.as_str());
    let full = if layout.split(&target).is_some() { target.clone() } else { layout.join(&target) };
    let own = [full.clone(), layout.relative(&full).to_owned()];
    let name = target.rsplit('/').next().unwrap_or_default().to_owned();
    let pages: i64 = tx.query_row("SELECT count(*) FROM inbound_sources WHERE stem = ?1", [&name], |row| row.get(0))?;
    // A link by the name alone leads to the page only while no other page has it.
    let names: BTreeSet<&str> = own.iter().chain((pages == 1).then_some(&name)).map(String::as_str).collect();
    let mut keys = other_spellings(tx, &names)?;
    keys.extend(names.into_iter().map(str::to_owned));
    let mut sources = tx.prepare("SELECT DISTINCT source_path FROM inbound_links WHERE bucket_key = ?1")?;
    for key in keys {
        for source in sources.query_map([key], |row| row.get::<_, String>(0))? {
            let source = source?;
            let is_known = linked_from.iter().any(|page| page.as_str() == source);
            if !is_known && !own.contains(&bare(&source)) {
                return Err(Refusal::Conflict);
            }
        }
    }
    Ok(())
}

/// What else than `names`, the names of one page, stands in the link index and may lead to that page: a path in
/// another letter case (`vault._store_case_keys`), and a name with an apostrophe as a header has it between quotes,
/// which an earlier release stored (`header_links.written_forms`).
pub fn other_spellings(store: &Connection, names: &BTreeSet<&str>) -> Result<BTreeSet<String>, Refusal> {
    let mut found = BTreeSet::new();
    for name in names {
        let quoted = name.replace('\'', "''");
        if quoted != *name && exists(store, "SELECT 1 FROM inbound_links WHERE bucket_key = ?1", [&quoted])? {
            found.insert(quoted);
        }
        if name.contains('/') {
            cased(store, name, &mut found)?;
        }
    }
    Ok(found)
}

/// Add each name in the link index that spells `path` in another letter case (`vault._seek_spellings`). Each step asks
/// for the next name that can still spell it, so their number follows the letters of the path and not the index's size.
fn cased(store: &Connection, path: &str, found: &mut BTreeSet<String>) -> Result<(), Refusal> {
    let choices: Vec<Vec<char>> = path.chars().map(alike).collect();
    let lowest: Vec<char> = choices.iter().map(|alike| alike[0]).collect();
    let mut next = store.prepare_cached(
        "SELECT bucket_key FROM inbound_links WHERE bucket_key >= ?1 ORDER BY bucket_key LIMIT 1",
    )?;
    let mut bound: Option<String> = Some(lowest.iter().collect());
    while let Some(from) = bound.take() {
        let Some(key) = next.query_row([from], |row| row.get::<_, String>(0)).optional()? else { break };
        let letters: Vec<char> = key.chars().collect();
        let shared = letters.iter().zip(&choices).take_while(|(letter, alike)| alike.contains(letter)).count();
        if shared == choices.len() && letters.len() == shared && key != path {
            found.insert(key);
        }
        for at in (0..choices.len().min(shared + 1)).rev() {
            let later = choices[at].iter().find(|choice| letters.get(at).is_none_or(|held| *choice > held));
            if let Some(later) = later {
                bound = Some(letters[..at].iter().chain([later]).chain(&lowest[at + 1..]).collect());
                break;
            }
        }
    }
    Ok(())
}

/// The characters that differ from `letter` in case alone, and `letter`, in the order of the index
/// (`vault._letter_cases`).
fn alike(letter: char) -> Vec<char> {
    static CASES: OnceLock<HashMap<String, Vec<char>>> = OnceLock::new();
    let folded = |letter: char| casefold(letter.encode_utf8(&mut [0; 4]));
    let cases = CASES.get_or_init(|| {
        let mut cases: HashMap<String, BTreeSet<char>> = HashMap::new();
        // Unicode's letters with case all lie in its first two planes.
        for letter in '\0'..'\u{20000}' {
            let key = folded(letter);
            let mut only = key.chars();
            match (only.next(), only.next()) {
                (Some(own), None) if own == letter => {}
                (Some(own), None) => cases.entry(key).or_default().extend([letter, own]),
                _ => {
                    cases.entry(key).or_default().insert(letter);
                }
            }
        }
        cases.into_iter().map(|(folded, letters)| (folded, letters.into_iter().collect())).collect()
    });
    cases.get(&folded(letter)).cloned().unwrap_or_else(|| vec![letter])
}

/// Take the page from its old path and put it at the new one, with its audit rows, its custody and the places of its
/// units and of the relations that name it. `fields` is what the store keeps of the header of new bytes.
pub fn write(
    tx: &Connection, image: &Image, fields: Option<&str>, sha256: &str, stamp: &Stamp, reason: &str,
) -> Result<(), Refusal> {
    let (Some(from), Some(before)) = (&image.from, &image.before) else { return Err(Reason::StoreError.into()) };
    let (from, to) = (from.as_str(), image.page.as_str());
    let bytes = image.body.bytes();
    let (size, mtime_ns): (i64, i64) =
        tx.query_row("SELECT size, mtime_ns FROM store_pages WHERE path = ?1", [from], |row| Ok((row.get(0)?, row.get(1)?)))?;
    let kept = (before.fields.as_deref(), size, mtime_ns);
    let (fields, size, mtime_ns) =
        if bytes == before.body { kept } else { (fields, bytes.len() as i64, stamp.at_ns) };
    tx.execute("DELETE FROM store_pages WHERE path = ?1", [from])?;
    tx.execute(
        "INSERT INTO store_pages(path, body, sha256, size, frontmatter_json, mtime_ns, revision) \
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
        params![to, bytes, sha256, size, fields, mtime_ns, stamp.revision],
    )?;
    // The reference that the page had: a unit of another page that once stood here stays where it is.
    let page_ref = reference(&header(before)?)?;
    tx.execute(
        "UPDATE store_unit_ids SET parent_path = ?1 WHERE parent_path = ?2 AND parent_ref IS ?3",
        params![to, from, page_ref],
    )?;
    tx.execute(
        "UPDATE store_relationships SET target_page_path = ?1 WHERE target_page_path = ?2 \
         AND (target_page_ref IS NULL OR target_page_ref = ?3) AND retired_revision IS NULL",
        params![to, from, page_ref],
    )?;
    for (path, sha256, from_path) in [(from, before.sha256.as_str(), None), (to, sha256, Some(from))] {
        tx.execute(
            "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at, from_path) \
             VALUES (?1, ?2, 'move', ?3, ?4, ?5, ?6, ?7)",
            params![stamp.revision, path, ORIGIN, sha256, reason, stamp.at, from_path],
        )?;
    }
    // As `canonicity.move` does it, the row keeps the hash and the size that it had, also beside new bytes.
    tx.execute("DELETE FROM store_canonicity WHERE path = ?1", [to])?;
    let custody = "UPDATE store_canonicity SET path = ?1, revision = ?2 WHERE path = ?3";
    if tx.execute(custody, params![to, stamp.revision, from])? != 1 {
        return Err(Reason::StoreError.into());
    }
    tx.execute("UPDATE store_canonicity SET derived_from_path = ?1 WHERE derived_from_path = ?2", [to, from])?;
    tx.execute("DELETE FROM store_path_keys WHERE path = ?1", [from])?;
    Ok(())
}

/// Refuse a page that would lose the graph's edges of its stored relations: this engine derives them of a page with an id
/// (`derive::stored`), and Python of any page.
pub fn relations_kept(tx: &Connection, path: &str) -> Result<(), Refusal> {
    let nameless = "SELECT 1 FROM store_unit_ids s JOIN store_relationships r ON r.source_unit_id = s.id \
                    WHERE s.parent_path = ?1 AND s.parent_ref IS NULL AND r.retired_revision IS NULL";
    if exists(tx, nameless, [path])? { Err(Reason::PageUnported.into()) } else { Ok(()) }
}

/// Queue the rename of the file. Whatever waited for the old path has no file there any more.
pub fn project(tx: &Connection, (from, to): Paths, stamp: &Stamp) -> Result<(), Refusal> {
    tx.execute("DELETE FROM store_projection_queue WHERE path = ?1", [from])?;
    tx.execute(
        "INSERT INTO store_projection_queue(path, revision, operation, from_path, queued_at) \
         VALUES (?1, ?2, 'move', ?3, ?4) ON CONFLICT(path) DO UPDATE SET revision = excluded.revision, \
         operation = excluded.operation, from_path = excluded.from_path",
        params![to, stamp.revision, from, stamp.at],
    )?;
    Ok(())
}

/// `relationships.reproject_moved`: the files of the pages whose relations name the moved one say where it stands now.
pub fn reproject(tx: &Connection, (_, to): Paths, stamp: &Stamp) -> Result<(), Refusal> {
    tx.execute(
        "INSERT INTO store_projection_queue(path, revision, operation, queued_at) \
         WITH active AS (SELECT r.source_unit_id FROM store_unit_ids t CROSS JOIN store_relationships r \
         ON r.target_unit_id = t.id WHERE t.parent_path = ?1 AND r.retired_revision IS NULL \
         UNION SELECT source_unit_id FROM store_relationships WHERE target_page_path = ?1 AND retired_revision IS NULL) \
         SELECT DISTINCT u.parent_path, ?2, 'write', ?3 FROM active CROSS JOIN store_unit_ids u \
         ON u.id = active.source_unit_id JOIN store_pages p ON p.path = u.parent_path WHERE u.parent_path <> ?1 \
         ON CONFLICT(path) DO NOTHING",
        params![to, stamp.revision, stamp.at],
    )?;
    Ok(())
}

/// The scope rows of the old path (`scope_sets.replace_row` without bytes), whose children the caller has queued.
pub fn unscoped(tx: &Connection, from: &str) -> Result<(), Refusal> {
    for table in ["page_scope_set", "scope_set_queue"] {
        tx.execute(&format!("DELETE FROM {table} WHERE path = ?1"), [from])?;
    }
    Ok(())
}

/// `sensitivity_lineage._rekey`: the item of the page goes on under its new path, with its classes, its names and all that
/// rests on it. Refuses a store in which Python would take the old item away or begin a new one.
pub fn rekey(tx: &Connection, (from, to): Paths) -> Result<(), Refusal> {
    let held: Option<bool> =
        tx.query_row("SELECT retired FROM sensitivity_items WHERE key = ?1", [from], |row| row.get(0)).optional()?;
    if held != Some(false) || exists(tx, "SELECT 1 FROM sensitivity_items WHERE key = ?1", [to])? {
        return Err(Refusal::ClassScope);
    }
    tx.execute("UPDATE sensitivity_items SET key = ?1 WHERE key = ?2 AND retired = 0", [to, from])?;
    tx.execute("DELETE FROM sensitivity_owed WHERE key = ?1", [from])?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn links(keys: &[&str]) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        store.execute_batch("CREATE TABLE inbound_links(bucket_key TEXT)").unwrap();
        for key in keys {
            store.execute("INSERT INTO inbound_links VALUES (?1)", [key]).unwrap();
        }
        store
    }

    fn found(keys: &[&str], names: &[&str]) -> Vec<String> {
        other_spellings(&links(keys), &names.iter().copied().collect()).unwrap().into_iter().collect()
    }

    /// Catches a link that names the page in another letter case and would be left dangling by its move.
    #[test]
    fn a_link_in_another_letter_case_is_found_among_its_neighbours() {
        let keys = [
            "Notes/Quay", "Notes/Quay log", "Notes/Quay log book", "Notes/quay Log", "notes/QUAY LOG",
            "Notes/Quay lot", "Notes/quay", "quay log", "zebra", "", "Notes/\u{e4}hre", "NOTES/\u{c4}HRE",
            "Notes/a\u{308}hre",
        ];
        assert_eq!(found(&keys, &["Notes/Quay log"]), ["Notes/quay Log", "notes/QUAY LOG"]);
        assert_eq!(found(&keys, &["Notes/\u{c4}hre"]), ["NOTES/\u{c4}HRE", "Notes/\u{e4}hre"]);
        assert!(found(&keys, &["Quay log"]).is_empty(), "a name alone is found by its exact text");
        assert!(found(&keys, &["Notes/Quay lo"]).is_empty());
        assert!(found(&[], &["Notes/Quay log"]).is_empty());
    }

    #[test]
    fn a_name_that_was_stored_with_its_quoting_is_found() {
        let keys = ["Notes/Anna''s quay", "Anna''s quay", "Notes/Annas quay"];
        assert_eq!(found(&keys, &["Notes/Anna's quay", "Anna's quay"]), ["Anna''s quay", "Notes/Anna''s quay"]);
    }

    /// Letters whose case is more than two spellings, or a longer text.
    #[test]
    fn every_letter_knows_its_other_cases() {
        assert_eq!(alike('k'), ['K', 'k', '\u{212a}']);
        assert_eq!(alike('\u{3c3}'), ['\u{3a3}', '\u{3c2}', '\u{3c3}']);
        assert_eq!(alike('\u{df}'), ['\u{df}', '\u{1e9e}']);
        assert_eq!(alike('/'), ['/']);
    }
}
