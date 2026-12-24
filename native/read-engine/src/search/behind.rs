//! The pages whose rows the store could not make, so that these still say what an earlier version of the page said. The
//! store keeps the bytes and tries again later (`vault_store.derivation`).
//!
//! Python holds no search back for them (`derivation.holds_back`) and says beside the hits that a saved page may be
//! missing. It ranks by the rows as they stand, as this engine does, but reads a hit, a linked page and an entity from the
//! bytes. So a search in which one of these pages has such a part goes to Python, and every other one is answered here.

use std::cell::OnceCell;
use std::collections::{BTreeSet, HashSet};

use rusqlite::OptionalExtension;

use crate::fold;
use crate::loose::{self, Title};
use crate::protocol::Reason;
use crate::read::Reader;

use super::links::name_of;
use super::query::space;

#[derive(Default)]
pub struct Behind {
    paths: BTreeSet<String>,
    /// Read when the first link asks. None when a name of one of the pages is one that this build cannot read.
    names: OnceCell<Option<Names>>,
}

/// The names by which a link can mean one of the pages, from its bytes and from its rows.
#[derive(Default)]
struct Names {
    stems: HashSet<String>,
    titles: HashSet<String>,
}

impl Behind {
    pub fn read(reader: &Reader) -> Result<Behind, Reason> {
        let paths: BTreeSet<String> = reader
            .conn
            .prepare_cached("SELECT path FROM store_derivation_queue")
            .and_then(|mut statement| statement.query_map([], |row| row.get(0))?.collect())
            .map_err(reader.fail(Reason::DerivationBehind))?;
        // Which page holds an id is asked of the claims that these pages record.
        if !paths.is_empty() {
            reader.backlog_readable()?;
        }
        Ok(Behind { paths, names: OnceCell::new() })
    }

    pub fn is_empty(&self) -> bool {
        self.paths.is_empty()
    }

    pub fn paths(&self) -> impl Iterator<Item = &str> {
        self.paths.iter().map(String::as_str)
    }

    /// Whether the text of the page at `path` can come from one of these pages: it is one, or one lies in a folder that is
    /// named after it, as the parts and the frames of its file do.
    pub fn touches(&self, path: &str) -> bool {
        let whole = path.strip_suffix(".md").unwrap_or(path);
        self.paths.contains(path)
            || self.paths().any(|held| {
                let Some((folder, _)) = held.rsplit_once('/') else { return false };
                let (above, name) = folder.split_at(folder.rfind('/').map_or(0, |at| at + 1));
                let name = name.strip_prefix('.').unwrap_or(name);
                whole.strip_prefix(above).is_some_and(|stem| !stem.contains('/') && name.starts_with(stem))
            })
    }

    /// Whether one of these pages lies below `folder`, which ends with a slash.
    pub fn below(&self, folder: &str) -> bool {
        self.paths().any(|path| path.starts_with(folder))
    }

    /// Whether a link to `key`, a path, a file name or a title, can mean one of these pages.
    pub fn named(&self, reader: &Reader, key: &str) -> Result<bool, Reason> {
        if self.is_empty() {
            return Ok(false);
        }
        let names = match self.names.get() {
            Some(names) => names,
            None => {
                let read = self.names(reader)?;
                self.names.get_or_init(|| read)
            }
        };
        let leaf = key.rsplit('/').next().unwrap_or(key);
        // The last step of a link drops one more ending than the others (`Links::resolve`).
        let name = name_of(key.trim_matches(space));
        let (Some(names), Some(stem), Some(name), Some(title)) = (names, fold::name_key(leaf), name, fold::title_key(key)) else {
            return Ok(true);
        };
        Ok([stem, name].iter().any(|name| names.stems.contains(name)) || names.titles.contains(&title))
    }

    fn names(&self, reader: &Reader) -> Result<Option<Names>, Reason> {
        let mut names = Names::default();
        for path in &self.paths {
            let Some(stem) = name_of(path) else { return Ok(None) };
            names.stems.insert(stem);
            let row: Option<Option<String>> = reader
                .conn
                .prepare_cached("SELECT title_key FROM wikilink_keys WHERE path = ?")
                .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
                .map_err(reader.fail(Reason::StoreError))?;
            names.titles.extend(row.flatten());
            // A page that was deleted has no bytes.
            let body: Option<Vec<u8>> = reader
                .conn
                .prepare_cached("SELECT body FROM store_pages WHERE path = ?")
                .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
                .map_err(reader.fail(Reason::StoreError))?;
            let live = || !reader.control.late();
            match body.map_or(Ok(Title::None), |body| loose::title_of_bytes(path, &body, &live))? {
                Title::Key(title) => names.titles.extend([title]),
                Title::None => {}
                Title::Unread => return Ok(None),
            }
        }
        Ok(Some(names))
    }
}

#[cfg(test)]
mod tests {
    use super::Behind;

    /// A hit whose part or frame is behind would show what that page said before.
    #[test]
    fn a_page_is_touched_by_itself_and_by_what_is_filed_beside_it() {
        let behind = |path: &str| Behind { paths: [path.to_owned()].into(), ..Behind::default() };
        let beside = ["Base/a/.Ferry.parts/part-2.md", "Base/a/Ferry.parts/part-2.md", "Base/a/Ferry.frames/s.jpg.md"];
        for held in ["Base/a/Ferry.md"].into_iter().chain(beside) {
            assert!(behind(held).touches("Base/a/Ferry.md"), "{held}");
        }
        for held in ["Base/a/Quay.md", "Base/b/.Ferry.parts/part-2.md", "Base/a/Quay.parts/Ferry.md", "Ferry.md", "Base/a/b/Quay.md"] {
            assert!(!behind(held).touches("Base/a/Ferry.md"), "{held}");
        }
        assert!(behind("Base/a/Ferry.md").below("Base/a/"));
        assert!(!behind("Base/ab/Ferry.md").below("Base/a/"));
    }
}
