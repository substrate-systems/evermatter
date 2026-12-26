//! The pages that the index pages count.
//!
//! The rows of the sources are worked out here, as Python does it from the same rows of the store. Those of notes and
//! entities stay Python's: it says whether they are right, and what the store had in their folders when it looked.

use std::collections::{BTreeMap, BTreeSet};

use rusqlite::Connection;
use serde::Deserialize;

use super::{ACTIVITY, SOURCES};
use crate::derive::inputs::is_markdown;
use crate::edge::text::shared::value_of;
use crate::note::page::stored;
use crate::note::require;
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

/// The pages of each folder of sources, those in the folders below it among them (`indexes._count_sources`). `on_disk`
/// names the folders that count although no page is in them.
pub fn sources(
    store: &Connection,
    folder: &str,
    on_disk: &BTreeSet<String>,
    loose_files: &BTreeSet<String>,
) -> Result<BTreeMap<String, u64>, Refusal> {
    let area = format!("{folder}/");
    let mut direct = folders(store, folder)?;
    for path in loose_files.iter().filter(|path| path.starts_with(&area)) {
        let (folder, leaf) = path.split_at(path.rfind('/').map_or(0, |at| at + 1));
        *direct.entry(folder.to_owned()).or_default() += u64::from(leaf.ends_with(".md") && leaf != LISTING);
    }
    let mut counts: BTreeMap<String, u64> = on_disk.iter().map(|name| (name.clone(), 0)).collect();
    for (folder, pages) in &direct {
        let mut parts = folder[area.len()..].split_terminator('/');
        // Python counts a folder that is named like a page as one, and some folders with a dot are none to it.
        require(!parts.clone().any(|part| part.starts_with('.') || part.ends_with(".md")), PageUnported)?;
        let Some(name) = parts.next().filter(|name| !name.starts_with('_')) else { continue };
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
        let loose = names(&["Sources/Maps/f.md", "Sources/Maps/f.txt", "Drawings/g.md"]);
        let found = sources(&store, "Sources", &names(&["Empty", "Letters"]), &loose).unwrap();
        let expected = [("Empty", 0), ("Letters", 2), ("Maps", 1)].map(|(name, pages)| (name.to_owned(), pages));
        assert_eq!(found, BTreeMap::from(expected));
    }

    #[test]
    fn a_folder_that_python_reads_otherwise_is_given_back() {
        for odd in ["Sources/Letters.md/a.md", "Sources/.hidden/a.md"] {
            assert!(sources(&store(&[odd]), "Sources", &names(&[]), &names(&[])).is_err(), "{odd}");
        }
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
