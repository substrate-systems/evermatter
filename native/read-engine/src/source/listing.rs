//! The pages that the index pages count.
//!
//! The rows of the sources are worked out here, as Python does it from the same rows of the store. Those of notes and
//! entities stay Python's: it says whether they are right, and what the store had in their folders when it looked.

use std::collections::{BTreeMap, BTreeSet};

use regex::Regex;
use rusqlite::Connection;
use serde::Deserialize;

use super::{ACTIVITY, SOURCES};
use crate::derive::inputs::is_markdown;
use crate::edge::text::shared::value_of;
use crate::note::page::stored;
use crate::note::{back, require};
use crate::protocol::Reason::PageUnported;
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// The page that lists a folder, which no count counts.
const LISTING: &str = "index.md";

/// How many pages Python found in the folders that index pages count (`save_state_sources.census`).
#[derive(Deserialize)]
pub struct Census {
    areas: Vec<String>,
    /// The pages directly in each folder below the areas.
    folders: BTreeMap<String, u64>,
}

impl Census {
    /// Whether the store still has as many, so that a count of them is what Python would count.
    pub fn stands(&self, store: &Connection) -> Result<bool, Refusal> {
        let mut found = BTreeMap::new();
        for area in &self.areas {
            found.append(&mut folders(store, area)?);
        }
        Ok(found == self.folders)
    }
}

/// Whether the rows of notes and entities are as Python would write them, and what it found that by
/// (`save_state_sources.counted`).
#[derive(Deserialize)]
pub struct Listed {
    is_in_step: bool,
    census: Census,
    /// The digests of the areas' own index pages. None for one that the store does not have.
    pages: BTreeMap<String, Option<String>>,
    /// The digest of the vault's index without what a save of a source writes in it.
    index: Option<String>,
}

impl Listed {
    /// Whether they still are, in this store and in the vault's index `index`.
    pub fn stands(&self, store: &Connection, index: &str) -> Result<bool, Refusal> {
        if !self.is_in_step || self.index != Some(hex_digest(standing(index).as_bytes())) {
            return Ok(false);
        }
        for (path, sha256) in &self.pages {
            if stored(store, path)?.map(|page| page.base.sha256) != *sha256 {
                return Ok(false);
            }
        }
        self.census.stands(store)
    }
}

/// `save_state_sources._standing`: the index without its recent lines and the row of the sources.
fn standing(index: &str) -> String {
    let (head, below) = index.split_once(ACTIVITY).unwrap_or((index, ""));
    let mut text = format!("{head}{}", below.find("\n## ").map_or("", |at| &below[at..]));
    if let Some(value) = value_of(&text, SOURCES) {
        text.replace_range(value.start - "- : ".len() - SOURCES.len()..value.end, "");
    }
    text
}

/// How many pages stand directly in each folder below `area`. A folder is named with its slash, and one that holds only
/// other files or its own index has none (`StoreSnapshot.index_folder_counts`).
fn folders(store: &Connection, area: &str) -> Result<BTreeMap<String, u64>, Refusal> {
    let mut paths = store.prepare("SELECT path FROM store_pages WHERE path > ?1 || '/' AND path < ?1 || '0'")?;
    let mut found: BTreeMap<String, u64> = BTreeMap::new();
    for path in paths.query_map([area], |row| row.get::<_, String>(0))? {
        let path = path?;
        let (folder, leaf) = path.split_at(path.rfind('/').map_or(0, |at| at + 1));
        let page = u64::from(is_markdown(leaf) && leaf != LISTING);
        match found.get_mut(folder) {
            Some(pages) => *pages += page,
            None => drop(found.insert(folder.to_owned(), page)),
        }
    }
    Ok(found)
}

/// Which entries of a folder are scratch of the service and no content (`vault.is_scan_skipped_runtime_name`).
#[derive(Deserialize)]
pub struct Scratch {
    /// How the name of one begins.
    prefixes: Vec<String>,
    /// What a whole name looks like that a probe of the file system gave.
    probe: String,
}

impl Scratch {
    fn holds(&self, name: &str) -> Result<bool, Refusal> {
        let probe = Regex::new(&format!("^(?:{})$", self.probe)).map_err(|_| back(PageUnported))?;
        Ok(self.prefixes.iter().any(|prefix| name.starts_with(prefix)) || probe.is_match(name))
    }
}

/// The pages of each folder of sources, those in the folders below it among them (`indexes._count_sources`). `on_disk`
/// names the folders that count although no page is in them.
pub fn sources(
    store: &Connection,
    folder: &str,
    on_disk: &BTreeSet<String>,
    scratch: &Scratch,
    loose_files: &BTreeSet<String>,
) -> Result<BTreeMap<String, u64>, Refusal> {
    let area = format!("{folder}/");
    let mut direct = folders(store, folder)?;
    let above = |path: &str| -> Vec<String> {
        let ends = path.match_indices('/').map(|(at, _)| at).filter(|at| *at > area.len());
        ends.map(|at| path[..at].to_owned()).collect()
    };
    // Beside its stored pages Python counts the files that the store does not own, and each folder that is named like a page.
    let mut others: BTreeSet<String> = direct.keys().flat_map(|folder| above(folder)).filter(|path| path.ends_with(".md")).collect();
    for path in loose_files.iter().filter(|path| path.starts_with(&area)) {
        // Python does not enter a folder whose path the store would own as a page. No such path is among the loose files.
        let owned = above(path).into_iter().find(|folder| is_markdown(folder) && !loose_files.contains(folder));
        match owned {
            None => drop(others.insert(path.clone())),
            Some(folder) => require(folder.ends_with(".md"), PageUnported)?,
        }
    }
    let mut is_stored = store.prepare("SELECT EXISTS(SELECT 1 FROM store_pages WHERE path = ?1)")?;
    for path in others {
        let (folder, leaf) = path.split_at(path.rfind('/').map_or(0, |at| at + 1));
        if leaf != LISTING && !is_stored.query_row([&path], |row| row.get::<_, bool>(0))? {
            *direct.entry(folder.to_owned()).or_default() += 1;
        }
    }
    let mut counts: BTreeMap<String, u64> = on_disk.iter().map(|name| (name.clone(), 0)).collect();
    for (folder, pages) in &direct {
        let mut parts = folder[area.len()..].split_terminator('/');
        let Some(name) = parts.next().filter(|name| !name.starts_with('_')) else { continue };
        if !counts.contains_key(name) && scratch.holds(name)? {
            continue;
        }
        let pages = if parts.any(|part| part.starts_with('_')) { 0 } else { *pages };
        *counts.entry(name.to_owned()).or_default() += pages;
    }
    Ok(counts)
}

#[cfg(test)]
mod tests {
    use super::*;

    const INDEX: &str = "# Index\n\n## Contents\n\n- Notes: 1\n- Sources: 4\n\n## Recent activity\n\n- a line\n\n## More\n";

    fn store(paths: &[&str]) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        let table = "CREATE TABLE store_pages(path TEXT, body BLOB, revision INTEGER, sha256 TEXT)";
        store.execute_batch(table).unwrap();
        for path in paths {
            let row = "INSERT INTO store_pages VALUES (?1, CAST('text' AS BLOB), 1, 'digest of ' || ?1)";
            store.execute(row, [path]).unwrap();
        }
        store
    }

    fn names(names: &[&str]) -> BTreeSet<String> {
        names.iter().map(|name| (*name).to_owned()).collect()
    }

    /// Each count that is off by one stands in the index until Python next writes it.
    #[test]
    fn a_folder_counts_the_pages_that_python_counts() {
        let store = store(&[
            "Sources/Letters/a.md",
            "Sources/Letters/2026/b.md",
            "Sources/Letters/index.md",
            "Sources/Letters/scan.pdf",
            "Sources/Letters/_drafts/c.md",
            "Sources/_inbox/d.md",
            "Sources/index.md",
            "Sources/loose at the top.md",
            "Sources of the river/e.md",
        ]);
        let loose = names(&["Sources/Maps/f.md", "Drawings/g.md"]);
        assert_eq!(counted(&store, &["Empty", "Letters"], &loose), told(&[("Empty", 0), ("Letters", 2), ("Maps", 1)]));
    }

    /// The pages of each folder of sources, or None where the engine gives the call back.
    fn counted(store: &Connection, on_disk: &[&str], loose: &BTreeSet<String>) -> Option<BTreeMap<String, u64>> {
        let scratch = Scratch { prefixes: vec![".batch-".to_owned()], probe: r"\.probe\-[0-9a-f]{4}(?:-[a-z]+)*".to_owned() };
        sources(store, "Sources", &names(on_disk), &scratch, loose).ok()
    }

    fn told(counts: &[(&str, u64)]) -> Option<BTreeMap<String, u64>> {
        Some(counts.iter().map(|(name, pages)| ((*name).to_owned(), *pages)).collect())
    }

    /// What an interrupted save leaves on the disk counts as Python counts it: only scratch directly below the sources
    /// is none of their folders.
    #[test]
    fn a_leftover_folder_counts_for_the_folder_that_it_stands_in() {
        let store = store(&["Sources/Letters/a.md"]);
        let loose = names(&[
            "Sources/Letters/.half/b.md",
            "Sources/Letters/2026/.half/c.md",
            "Sources/Letters/.batch-1/d.md",
            "Sources/Letters/.half/_old/e.md",
            "Sources/Letters/.half/index.md",
            "Sources/.batch-1/f.md",
            "Sources/.probe-00ff-alias/g.md",
            "Sources/_half/.old/h.md",
            "Sources/.half/i.md",
            "Sources/.probe-00f/j.md",
            "Sources/.k.md",
        ]);
        let expected = told(&[("Letters", 4), (".half", 1), (".probe-00f", 1)]);
        assert_eq!(counted(&store, &["Letters", ".half"], &loose), expected);
    }

    /// Python counts a folder that is named like a page as one more page of the folder around it.
    #[test]
    fn a_folder_that_is_named_like_a_page_counts_as_one() {
        let page = |paths: &[&str], loose: &[&str]| counted(&store(paths), &[], &names(loose));
        for (paths, loose, expected) in [
            (&["Sources/Letters/old.md/a.md"][..], &[][..], 2),
            (&["Sources/Letters/old.md/2026/a.md"], &[], 2),
            (&["Sources/Letters/old.md/scan.pdf"], &[], 1),
            (&["Sources/Letters/old.md", "Sources/Letters/old.md/a.md"], &[], 2),
            (&["Sources/Letters/index.md/a.md"], &[], 1),
            (&["Sources/Letters/_old.md/a.md"], &[], 1),
            (&["Sources/Letters/OLD.MD/a.md"], &[], 1),
            (&["Sources/Letters/a.md"], &["Sources/Letters/.half/b.md", "Sources/Letters/.half/b.md/c.md"], 3),
            // The store would own `old.md`, so Python does not look into the folder of that name.
            (&["Sources/Letters/a.md"], &["Sources/Letters/old.md/.half/b.md"], 1),
        ] {
            assert_eq!(page(paths, loose), told(&[("Letters", expected)]), "{paths:?} and {loose:?}");
        }
        assert_eq!(page(&["Sources/Old.md/a.md"], &[]), told(&[("Old.md", 1)]));
        assert_eq!(page(&["Sources/Letters/a.md"], &["Sources/Letters/OLD.MD/.half/b.md"]), None);
    }

    /// A row of notes that Python would now count otherwise must not be left as it is by a recap.
    #[test]
    fn the_rows_of_notes_stand_until_a_page_comes_or_an_index_changes() {
        let paths = ["Notes/a.md", "Notes/index.md"];
        let listed = |is_in_step| Listed {
            is_in_step,
            census: Census {
                areas: vec!["Notes".to_owned()],
                folders: BTreeMap::from([("Notes/".to_owned(), 1)]),
            },
            pages: BTreeMap::from([("Notes/index.md".to_owned(), Some("digest of Notes/index.md".to_owned()))]),
            index: Some(hex_digest(standing(INDEX).as_bytes())),
        };
        let stands = |paths: &[&str], index: &str| listed(true).stands(&store(paths), index).unwrap();
        assert!(stands(&paths, INDEX));
        assert!(stands(&paths, &INDEX.replace("Sources: 4", "Sources: 5").replace("a line", "another")));
        assert!(!listed(false).stands(&store(&paths), INDEX).unwrap());
        assert!(!stands(&paths, &INDEX.replace("Notes: 1", "Notes: 2")));
        assert!(!stands(&["Notes/a.md", "Notes/b.md", "Notes/index.md"], INDEX));
        assert!(!stands(&["Notes/a.md"], INDEX));
    }
}
