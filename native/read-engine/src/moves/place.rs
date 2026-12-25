//! The two paths of a move (`store_targets.resolve_existing`, `vault.respell_new_path`, `move_file._safe_leaf`).
//!
//! Python may write another spelling of the new path than the caller's: that of a folder that stands there, or one
//! without a character that no file name may hold. The engine takes a path only where Python keeps it as it is.

use std::collections::BTreeSet;
use std::fs;
use std::path::Path;

use rusqlite::{params, Connection};

use super::links::{bare, last};
use super::Stated;
use crate::derive::inputs::Inputs;
use crate::derive::resolve::name_key;
use crate::derive::unicode::{casefold, is_alnum, nfkc, strip};
use crate::note::names::{is_plain, referred};
use crate::note::page::stored;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported, VaultLayout};
use crate::read::present;
use crate::save::Refusal;

/// What no name of a file may hold, or what ends a name in a link.
const MARKS: &str = "<>:\"\\|?*#[]^";
/// The longest name that every file system takes, less what a writer adds to a temporary's.
const MOST_NAME_BYTES: usize = 200;
const MOST_BYTES: usize = 800;
/// `extraction_parts.FOLDER_SUFFIX`.
const PARTS: &str = ".parts";

/// The page that the caller names by its path or by its reference.
pub fn source(store: &Connection, inputs: &Inputs, asked: &str) -> Result<String, Refusal> {
    let name = strip(asked);
    if let Some((path, _)) = referred(store, name)? {
        return Ok(path);
    }
    require(is_whole(inputs, name) && !inputs.loose_files.contains(name), NameUnresolved)?;
    require(stored(store, name)?.is_some(), NameUnresolved)?;
    Ok(name.to_owned())
}

/// Whether the text is the whole path of a Markdown page below the managed folder.
fn is_whole(inputs: &Inputs, path: &str) -> bool {
    is_plain(path) && path.ends_with(".md") && inputs.layout.split(path).is_some()
}

/// The new path, which is the caller's own spelling.
pub fn destination(
    store: &Connection, inputs: &Inputs, stated: &Stated, root: &Path, asked: &str, from: &str,
) -> Result<String, Refusal> {
    let path = strip(asked);
    require(is_whole(inputs, path) && path != from && path.len() <= MOST_BYTES, ArgsUnported)?;
    let folded = nfkc(path);
    require(folded.matches('/').count() == path.matches('/').count(), ArgsUnported)?;
    for (part, folded) in path.split('/').zip(folded.split('/')) {
        require(is_kept(part) && is_kept(folded) && !stated.is_device(folded), ArgsUnported)?;
    }
    folders(store, root, path)?;
    unclaimed(store, path, from)?;
    Ok(path.to_owned())
}

/// Whether every system keeps a file name as it is.
fn is_kept(name: &str) -> bool {
    let has_mark = name.chars().any(|c| c.is_control() || MARKS.contains(c));
    !has_mark && !name.starts_with('.') && !name.ends_with(['.', ' ']) && name.len() <= MOST_NAME_BYTES
}

/// What Python may take for the same folder: its letters and digits alone (`vault.folder_lookalike_key` keeps more).
fn alike(name: &str) -> String {
    let key: String = casefold(&nfkc(name)).chars().filter(|c| is_alnum(*c)).collect();
    if key.is_empty() { name_key(name) } else { key }
}

/// Refuses a folder on the way that has a second spelling in the store or on the disk, and a file beside the new one that
/// has its name, or one that differs by letter case or Unicode form alone. For stored pages the commit looks for the last.
fn folders(store: &Connection, root: &Path, path: &str) -> Result<(), Refusal> {
    let mut above = String::new();
    let parts: Vec<&str> = path.split('/').collect();
    for (at, part) in parts.iter().enumerate() {
        let is_leaf = at + 1 == parts.len();
        let mut names = BTreeSet::new();
        // A folder that is not there yet lists nothing.
        for entry in fs::read_dir(root.join(&above)).into_iter().flatten() {
            let entry = entry.map_err(|_| back(VaultLayout))?;
            let name = entry.file_name().into_string().map_err(|_| back(VaultLayout))?;
            if name == *part && !is_leaf {
                let is_folder = entry.file_type().is_ok_and(|kind| kind.is_dir());
                require(is_folder, PageUnported)?;
            }
            names.insert(name);
        }
        if is_leaf {
            // A file stands there, whether the store has read it or not. No save may take its place.
            require(!names.contains(*part), PageUnported)?;
            // The file that a move leaves is no other one, and neither is one that waits for its removal.
            let mut known = store.prepare("SELECT 1 FROM store_pages WHERE path = ?1")?;
            for name in names.iter().filter(|name| *name != part && name_key(name) == name_key(part)) {
                require(known.exists([format!("{above}{name}")])?, PageUnported)?;
            }
            break;
        }
        let below = "SELECT DISTINCT substr(path, ?3, instr(substr(path, ?3), '/') - 1) FROM store_pages \
                     WHERE path >= ?1 AND path < ?2 AND instr(substr(path, ?3), '/') > 0";
        // Every path sorts before the last character that there is.
        let end = if above.is_empty() { "\u{10ffff}".to_owned() } else { format!("{}0", above.trim_end_matches('/')) };
        let mut below = store.prepare(below)?;
        let start = above.chars().count() as i64 + 1;
        for name in below.query_map(params![above, end, start], |row| row.get(0))? {
            names.insert(name?);
        }
        let own = alike(part);
        require(!names.iter().any(|name| name != part && alike(name) == own), PageUnported)?;
        above = format!("{above}{part}/");
    }
    Ok(())
}

/// Refuses a path that another page has left and still claims (`prior_claims.require_unreserved`).
fn unclaimed(store: &Connection, path: &str, from: &str) -> Result<(), Refusal> {
    let mut claims = store.prepare("SELECT prior_path FROM prior_paths WHERE path <> ?1")?;
    let mut claims = claims.query([from])?;
    let own = name_key(path);
    while let Some(claim) = claims.next()? {
        require(name_key(&claim.get::<_, String>(0)?) != own, PageUnported)?;
    }
    Ok(())
}

/// Refuses a page with which a file, its notes or its further parts move (`move_file.paired_move`,
/// `extraction_parts.folder_for`).
pub fn alone(store: &Connection, stated: &Stated, root: &Path, path: &str) -> Result<(), Refusal> {
    let (folded, page) = (casefold(path), bare(path));
    let is_plain = !stated.originals_apart
        && !folded.contains(&stated.protected)
        && !folded.ends_with(&stated.notes_suffix)
        && !folded.ends_with(".md.md");
    require(is_plain, PageUnported)?;
    let folder = &page[..page.len() - last(page).len()];
    for beside in [
        page.to_owned(), format!("{page}{}", stated.notes_suffix), format!("{path}.md"),
        format!("{page}{PARTS}"), format!("{folder}.{}{PARTS}", last(page)),
    ] {
        let known = "SELECT 1 FROM store_binaries WHERE path = ?1 UNION ALL SELECT 1 FROM store_pages WHERE path = ?1";
        let is_there = store.prepare(known)?.exists([&beside])? || present(&root.join(&beside))?;
        require(!is_there, PageUnported)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a name that Python would write in another way, or refuse.
    #[test]
    fn a_name_that_a_system_changes_goes_back() {
        for kept in ["Quay log.md", "  Quay  log .md", "K\u{f6}der.md", "Ko\u{308}der.md", "v1.2 oars.md"] {
            assert!(is_kept(kept), "{kept}");
        }
        for other in ["", ".quay.md", "Quay.", "Quay ", "Quay: log.md", "Quay#log.md", "Quay\u{7}.md"] {
            assert!(!is_kept(other) || other.is_empty(), "{other:?}");
        }
        assert!(!is_kept(&"o".repeat(MOST_NAME_BYTES + 1)));
        assert!(!is_kept(&nfkc("Quay\u{ff1a} log.md")), "a wide colon becomes a colon");
    }

    #[test]
    fn folders_that_differ_by_case_or_separators_are_alike() {
        for (one, other) in [("Oar Sheds", "oar-sheds"), ("K\u{f6}der", "Ko\u{308}der"), ("Oar_Sheds", "OarSheds")] {
            assert_eq!(alike(one), alike(other));
        }
        assert_ne!(alike("Oars"), alike("Oar"));
        assert_ne!(alike("--"), alike("__"));
    }
}
