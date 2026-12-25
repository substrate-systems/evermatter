//! The side file of a page in the bin, which says where the page came from (`delete_file._trash_metadata_bytes`), as the
//! record that the store keeps of it (`vault_store.write._move_binary`, `_delete_binary`).
//!
//! It exists only as a part of the one move that takes the page into the bin or out of it, so no plan can record any other
//! file. The engine opens no file of the vault. Python has put the bytes in a temporary beside the place, and renames it
//! after the commit (`vault_store.binaries.relocated`).

use rusqlite::{params, Connection, OptionalExtension};

use super::canonical::{exists, format, Stamp, ORIGIN};
use super::moved::Paths;
use super::plan::{Base, Plan, Write};
use super::{lineage, Refusal};
use crate::edge::text::relocated::Relocated;
use crate::json::J;
use crate::model::PageRef;
use crate::protocol::Reason;
use crate::sha256::hex_digest;

/// The fields of the side file, a format that Python's `_trash_metadata_bytes` fixes. A page whose side file has another
/// one went through a change that this engine does not know, and may not come back by it.
const FIELDS: [&str; 10] = [
    ORIGINAL_PATH,
    "trashed_at",
    "deleted_by",
    "inbound_link_count_at_trash",
    "inbound_ignored_at_trash",
    "inbound_remaining_at_trash",
    "force_orphan_used",
    "force_superseded_used",
    "allow_curated_used",
    "frontmatter_snapshot",
];
const ORIGINAL_PATH: &str = "original_path";
/// Past the last step of `sensitivity_lineage._NAME_STEPS`: each item has the names of today's rule.
const NAMED: i64 = 3;

/// Where the bin is, as Python states it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Bin {
    /// The folder of the bin, with its slash (`trash_metadata.TRASH_SUBPATH` below the managed root).
    pub folder: String,
    /// What the name of a side file adds to that of its page (`trash_metadata.METADATA_SUFFIX`).
    pub suffix: String,
}

/// The side file of the page that a `Write::Moved` takes into the bin or out of it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SideFile {
    pub bin: Bin,
    pub page: PageRef,
    /// The whole text of the file. The commit reads it and keeps only its hash and its size.
    pub text: String,
    /// The digest of the relations that carry a class (`ClaimRules.digest`), as the worker's registry has them.
    pub claims: String,
    pub way: Way,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Way {
    /// The page goes to the bin. `temporary` holds the bytes until the worker renames it.
    Placed { temporary: PageRef },
    /// The page comes back. The store has recorded the side file as `base`, and Python's projector removes it.
    /// It names the page's own place, or `home` where the caller chose another one.
    Dropped { base: Base, home: Option<PageRef> },
}

impl SideFile {
    pub fn is_placed(&self) -> bool {
        matches!(self.way, Way::Placed { .. })
    }
}

/// The side file of the plan's move.
pub fn of(plan: &Plan) -> Option<&SideFile> {
    plan.writes.iter().find_map(|write| match write {
        Write::Moved { side, .. } => side.as_ref(),
        _ => None,
    })
}

/// The path that the save newly records.
pub fn placed(plan: &Plan) -> Option<&PageRef> {
    of(plan).filter(|side| side.is_placed()).map(|side| &side.page)
}

/// Refuse a side file that is not that of the page which the same plan moves, or whose place or record is not what the
/// plan says.
pub fn check(tx: &Connection, plan: &Plan, write: &Write) -> Result<(), Refusal> {
    let Write::Moved { from, to, linked_from, text, side: Some(side), .. } = write else { return Ok(()) };
    let is_in = |page: &PageRef| page.as_str().starts_with(&side.bin.folder);
    let (stands, home) = match side.way {
        Way::Placed { .. } => (to, from),
        Way::Dropped { .. } => (from, to),
    };
    let is_stated = side.bin.folder.ends_with('/') && !side.bin.suffix.is_empty() && !side.bin.suffix.contains('/');
    // A page goes to the bin and comes back with its bytes, and Python asks of each delete who links to the page.
    let is_asked = !side.is_placed() || linked_from.is_some();
    if !is_stated || !is_asked || *text != Relocated::default() {
        return Err(Reason::NotPorted.into());
    }
    if !is_in(stands) || is_in(home) || side.page.as_str() != format!("{}{}", stands.as_str(), side.bin.suffix) {
        return Err(Refusal::SideFile);
    }
    let said = match &side.way {
        Way::Dropped { home: Some(said), .. } => said,
        _ => home,
    };
    names(&side.text, said)?;
    if plan.writes.iter().any(|other| [other.page(), other.held_at()].contains(&&side.page)) {
        return Err(Refusal::Conflict);
    }
    unruled(tx, from)?;
    // The page of an original that the store holds as a file (`originals.companion_paths`).
    for page in [from, to] {
        let original = page.as_str().strip_suffix(".md").unwrap_or(page.as_str());
        if exists(tx, "SELECT 1 FROM store_binaries WHERE path = ?1", [original])? {
            return Err(Reason::PageUnported.into());
        }
    }
    // A page beside the side file with its name could be one that says whose file it is, and give it a class.
    let beside = "SELECT 1 FROM store_pages WHERE path > ?1 AND path < ?2";
    if exists(tx, beside, [format!("{}.", stands.as_str()), format!("{}/", stands.as_str())])? {
        return Err(Reason::PageUnported.into());
    }
    match &side.way {
        Way::Placed { temporary } => {
            let folder = |page: &PageRef| page.as_str().rsplit_once('/').map(|(folder, _)| folder.to_owned());
            let is_hidden = temporary.as_str().rsplit('/').next().is_some_and(|name| name.starts_with('.'));
            if folder(temporary) != folder(&side.page) || !is_hidden {
                return Err(Refusal::SideFile);
            }
            for page in [&side.page, temporary] {
                if exists(tx, "SELECT 1 FROM store_pages WHERE path = ?1", [page.as_str()])? || held(tx, page)?.is_some() {
                    return Err(Refusal::Conflict);
                }
            }
        }
        Way::Dropped { base, .. } => {
            let held = held(tx, &side.page)?.ok_or(Refusal::SideFile)?;
            if held != *base {
                return Err(Refusal::Conflict);
            }
            if hex_digest(side.text.as_bytes()) != held.sha256 {
                return Err(Refusal::SideFile);
            }
        }
    }
    Ok(())
}

/// Refuse a text that is no side file of a page from `home`. Python reads it as strictly when the page comes back.
fn names(text: &str, home: &PageRef) -> Result<(), Refusal> {
    let read: J = serde_json::from_str(text).map_err(|_| Refusal::SideFile)?;
    let J::Obj(fields) = &read else { return Err(Refusal::SideFile) };
    if !is_exact(&read) {
        return Err(Refusal::SideFile);
    }
    if fields.iter().any(|(name, _)| !FIELDS.contains(&name.as_str())) {
        return Err(Refusal::StatementRemoved);
    }
    match read.get(ORIGINAL_PATH) {
        Some(J::Str(path)) if path == home.as_str() => Ok(()),
        _ => Err(Refusal::SideFile),
    }
}

/// Whether no object in `value` has a key twice.
fn is_exact(value: &J) -> bool {
    match value {
        J::Arr(items) => items.iter().all(is_exact),
        J::Obj(fields) => {
            let mut names: Vec<&String> = fields.iter().map(|(name, _)| name).collect();
            names.sort_unstable();
            names.windows(2).all(|pair| pair[0] != pair[1]) && fields.iter().all(|(_, value)| is_exact(value))
        }
        _ => true,
    }
}

/// Refuse a page that a scope of the policy names. Python keeps a receipt and a tombstone around its delete and its
/// recovery (`vault_store.governed`), outside the store.
pub fn unruled(tx: &Connection, page: &PageRef) -> Result<(), Refusal> {
    let ruled = "SELECT 1 FROM page_scope_set p LEFT JOIN scope_set s USING (scope_set_id) \
                 WHERE p.path = ?1 AND (p.state != 'resolved' OR s.scope_ids IS NOT '[]')";
    if exists(tx, ruled, [page.as_str()])? { Err(Reason::Governance.into()) } else { Ok(()) }
}

/// The file that is no page as the store has recorded it.
pub(super) fn held(tx: &Connection, page: &PageRef) -> Result<Option<Base>, Refusal> {
    let held = "SELECT revision, sha256 FROM store_binaries WHERE path = ?1";
    let read = |row: &rusqlite::Row| Ok(Base { revision: row.get(0)?, sha256: row.get(1)? });
    Ok(tx.query_row(held, [page.as_str()], read).optional()?)
}

/// `sensitivity_lineage.keep_removed_binaries`, for a file that leaves no class behind. Python keeps the class of a file
/// that has one, and in a store that still derives what its items inherit it keeps the names until it knows. Both are
/// refused, before the first row of the save.
pub fn classless(tx: &Connection, side: &SideFile) -> Result<(), Refusal> {
    let stated = "SELECT (SELECT value FROM store_meta WHERE key = 'sensitivity_lineage_ready') IS '1' \
                  AND (SELECT value FROM store_meta WHERE key = 'sensitivity_claim_rules') IS ?1";
    let waits = "SELECT 1 WHERE EXISTS (SELECT 1 FROM sensitivity_owed) OR EXISTS (SELECT 1 FROM store_derivation_queue) \
                 OR EXISTS (SELECT 1 FROM sensitivity_retired WHERE pending = 1) \
                 OR EXISTS (SELECT 1 FROM sensitivity_removals WHERE inputs IS NOT NULL)";
    let naming = lineage::naming(tx)?.and_then(|naming| serde_json::from_str::<serde_json::Value>(&naming).ok());
    let named = naming.is_some_and(|naming| naming[1] == NAMED);
    let is_stated: bool = tx.query_row(stated, [&side.claims], |row| row.get(0))?;
    if !is_stated || !named || exists(tx, waits, [])? {
        return Err(Refusal::Dependents);
    }
    // No item answers to the name of a temporary, which is drawn at random.
    if side.is_placed() {
        return Ok(());
    }
    let item = "SELECT item_id FROM sensitivity_items WHERE key = ?1 AND retired = 0";
    let item: Option<i64> = tx.query_row(item, [key(&side.page)], |row| row.get(0)).optional()?;
    let item = item.ok_or(Refusal::ClassScope)?;
    // What the item has, what its claims bring, and what the claims of others on its names bring (`_claimed_classes`).
    let classes = "WITH mine(key, reverse) AS (SELECT lookup_key, 0 FROM sensitivity_claims WHERE stater = ?1 AND reverse = 0 \
                   UNION ALL SELECT lookup_key, 1 FROM sensitivity_names WHERE item_id = ?1) \
                   SELECT 1 WHERE EXISTS (SELECT 1 FROM sensitivity_support WHERE item_id = ?1) \
                   OR EXISTS (SELECT 1 FROM mine m JOIN sensitivity_retired r ON r.lookup_key = m.key AND r.reverse = m.reverse) \
                   OR EXISTS (SELECT 1 FROM mine m JOIN sensitivity_names n ON n.lookup_key = m.key \
                   JOIN sensitivity_support s ON s.item_id = n.item_id WHERE m.reverse = 0) \
                   OR EXISTS (SELECT 1 FROM mine m JOIN sensitivity_claims c ON c.lookup_key = m.key AND c.reverse = 1 \
                   JOIN sensitivity_support s ON s.item_id = c.stater WHERE m.reverse = 1)";
    if exists(tx, classes, [item])? { Err(Refusal::ClassScope) } else { Ok(()) }
}

/// The key of a file among the items that can have a class (`sensitivity_lineage.BINARY_KEY`).
fn key(page: &PageRef) -> String {
    format!("/binary/{}", page.as_str())
}

/// Record the side file, or drop its record, with its audit row and its custody. The triggers of the store mark its item
/// for Python's next pass over the classes.
pub fn write(tx: &Connection, side: &SideFile, stamp: &Stamp, reason: &str) -> Result<(), Refusal> {
    let path = side.page.as_str();
    let audit = "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at, from_path) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)";
    match &side.way {
        Way::Placed { temporary } => {
            let (sha256, size) = (hex_digest(side.text.as_bytes()), side.text.len() as i64);
            tx.execute(
                "INSERT INTO store_binaries(path, sha256, size, revision) VALUES (?1, ?2, ?3, ?4)",
                params![path, sha256, size, stamp.revision],
            )?;
            tx.execute(audit, params![stamp.revision, path, "move", ORIGIN, sha256, reason, stamp.at, temporary.as_str()])?;
            tx.execute("DELETE FROM store_canonicity WHERE path = ?1", [path])?;
            tx.execute(
                "INSERT INTO store_canonicity(path, origin, sha256, size, format, derivation, revision) \
                 VALUES (?1, ?2, ?3, ?4, ?5, 'original', ?6)",
                params![path, ORIGIN, sha256, size, format(&side.page), stamp.revision],
            )?;
        }
        Way::Dropped { base, .. } => {
            tx.execute("UPDATE sensitivity_items SET retired = 1 WHERE key = ?1", [key(&side.page)])?;
            tx.execute("DELETE FROM store_binaries WHERE path = ?1", [path])?;
            let gone = params![stamp.revision, path, "delete", ORIGIN, base.sha256, reason, stamp.at, None::<&str>];
            tx.execute(audit, gone)?;
            tx.execute("DELETE FROM store_canonicity WHERE path = ?1", [path])?;
            tx.execute("DELETE FROM store_path_keys WHERE path = ?1", [path])?;
        }
    }
    Ok(())
}

/// Queue what is left to do on disk: the rename of the temporary, or the removal of the file.
pub fn project(tx: &Connection, side: &SideFile, stamp: &Stamp) -> Result<(), Refusal> {
    let (operation, from) = match &side.way {
        Way::Placed { temporary } => ("move", Some(temporary.as_str())),
        Way::Dropped { .. } => ("delete", None),
    };
    tx.execute(
        "INSERT INTO store_projection_queue(path, revision, operation, from_path, queued_at) VALUES (?1, ?2, ?3, ?4, ?5) \
         ON CONFLICT(path) DO UPDATE SET revision = excluded.revision, operation = excluded.operation, \
         from_path = excluded.from_path",
        params![side.page.as_str(), stamp.revision, operation, from, stamp.at],
    )?;
    Ok(())
}

/// Once the rows are derived: refuse a page whose new place a scope of the policy names.
pub fn derived(tx: &Connection, plan: &Plan, (_, to): Paths) -> Result<(), Refusal> {
    if of(plan).is_none() {
        return Ok(());
    }
    unruled(tx, &PageRef::new(to).ok_or(Reason::StoreError)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_side_file_names_the_page_that_moves_and_says_nothing_more_than_a_delete_writes() {
        let home = PageRef::new("Notes/Anvil.md").unwrap();
        let said = |text: &str| names(text, &home);
        assert_eq!(said(r#"{"original_path": "Notes/Anvil.md", "force_orphan_used": false}"#), Ok(()));
        // The header of a page may have any field at all.
        assert_eq!(said(r#"{"original_path": "Notes/Anvil.md", "frontmatter_snapshot": {"x": [1.5, null]}}"#), Ok(()));
        for text in [
            "",
            "[]",
            "{}",
            r#"{"original_path": "Notes/Bellows.md"}"#,
            r#"{"original_path": ["Notes/Anvil.md"]}"#,
            r#"{"original_path": "Notes/Bellows.md", "original_path": "Notes/Anvil.md"}"#,
            r#"{"original_path": "Notes/Anvil.md", "frontmatter_snapshot": {"x": 1, "x": 2}}"#,
        ] {
            assert_eq!(said(text), Err(Refusal::SideFile), "{text}");
        }
        assert_eq!(said(r#"{"original_path": "Notes/Anvil.md", "x": 1}"#), Err(Refusal::StatementRemoved));
    }
}
