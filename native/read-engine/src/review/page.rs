//! The pages that a review reads: one by its path, or each page that Python's walk of the vault finds.

use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::sync::{Arc, Mutex};

use regex::RegexSet;
use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::fold;
use crate::held::Root;
use crate::protocol::{Reason, Record};
use crate::read::{self, Reader};
use crate::silence::Silence;
use crate::store::Control;

/// Which entries a walk of the vault takes (`find_corpus.walk_md`), and which names the reserved registry holds.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Walk {
    /// `EXCLUDED_DIR_NAMES` and `EXCLUDED_DIR_PREFIXES`.
    pub skipped: Vec<String>,
    pub skipped_prefixes: Vec<String>,
    /// `kbdir.IMPORT_STAGE_DIRNAME`, which a vault without a managed folder leaves out at its top.
    pub staging: String,
    /// The key of the managed folder's name. Python reads a path below it again from there.
    wrapper: String,
    /// The registry's paths, trees and patterns, each for a path below the managed folder.
    exact: Vec<String>,
    trees: Vec<String>,
    alone: Vec<String>,
    heads: Vec<String>,
    leaves: Vec<String>,
    components: Vec<String>,
}

/// The compiled patterns of the registry, in the order alone, heads, leaves, components.
pub type Patterns = Arc<[RegexSet; 4]>;

impl Walk {
    /// The release fixes the patterns, so they are compiled once.
    pub fn patterns(&self) -> Result<Patterns, Reason> {
        type Known = (Vec<String>, Patterns);
        static KNOWN: Mutex<Option<Known>> = Mutex::new(None);
        let sent = [&self.alone, &self.heads, &self.leaves, &self.components];
        let key: Vec<String> = sent.iter().flat_map(|group| group.iter().cloned().chain([String::new()])).collect();
        let mut known = KNOWN.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        if let Some((held, patterns)) = known.as_ref() {
            if *held == key {
                return Ok(patterns.clone());
            }
        }
        // `fullmatch`.
        let set = |group: &Vec<String>| {
            RegexSet::new(group.iter().map(|pattern| format!("\\A(?:{pattern})\\z"))).map_err(|_| Reason::BadFrame)
        };
        let patterns = Arc::new([set(sent[0])?, set(sent[1])?, set(sent[2])?, set(sent[3])?]);
        *known = Some((key, patterns.clone()));
        Ok(patterns)
    }

    /// `reserved_paths.classify_logical(below).blocked`.
    pub fn blocked(&self, below: &str, patterns: &Patterns) -> Result<bool, Reason> {
        let refused = |path: &str| {
            path.trim_matches(fold::is_space) != path
                || path.contains(':')
                || path.split('/').any(|part| part.is_empty() || part.ends_with(['.', ' ']))
        };
        let normal = fold::nfkc(below).ok_or(Reason::NameUnresolved)?;
        let parts = |path: &str| path.matches('/').count();
        if below.contains('\\') || normal.contains('\\') || parts(below) != parts(&normal) {
            return Err(Reason::NameUnresolved);
        }
        if refused(&normal) {
            // Python looks again at a name that only its folded form breaks.
            return if normal == below { Ok(true) } else { Err(Reason::NameUnresolved) };
        }
        let key = fold::label_key(below).ok_or(Reason::NameUnresolved)?;
        let parts: Vec<&str> = key.split('/').collect();
        if parts[0] == self.wrapper {
            return Err(Reason::NameUnresolved);
        }
        let under = |tree: &String| key.strip_prefix(tree.as_str()).is_some_and(|rest| rest.is_empty() || rest.starts_with('/'));
        let [alone, heads, leaves, components] = &**patterns;
        Ok(self.exact.contains(&key)
            || self.trees.iter().any(under)
            || (parts.len() == 1 && alone.is_match(parts[0]))
            || heads.is_match(parts[0])
            || leaves.is_match(parts[parts.len() - 1])
            || parts.iter().any(|part| components.is_match(part)))
    }
}

/// A page's front matter as it stands, and its body, as `find._parse_page` splits them.
#[derive(Debug, PartialEq)]
pub struct Text {
    pub front: Option<String>,
    pub body: String,
    pub revision: i64,
}

impl Text {
    /// None for bytes that are no UTF-8, which Python leaves out.
    pub fn of(bytes: Vec<u8>, revision: i64) -> Option<Text> {
        let mut text = String::from_utf8(bytes).ok()?;
        if text.contains('\r') {
            text = text.replace("\r\n", "\n").replace('\r', "\n");
        }
        let (front, body) = match split(&text) {
            Some((front, body)) => (Some(front.to_owned()), body.to_owned()),
            None => (None, text),
        };
        Some(Text { front, body, revision })
    }
}

/// `vault._FM_PATTERN`: the shortest header that a line starting with the closing fence and then ending closes.
fn split(text: &str) -> Option<(&str, &str)> {
    let after = text.strip_prefix('\u{feff}').unwrap_or(text).strip_prefix("---\n")?;
    let mut from = 0;
    loop {
        let at = from + after[from..].find("---")?;
        let rest = &after[at + 3..];
        if (at == 0 || after[..at].ends_with('\n')) && (rest.is_empty() || rest.starts_with('\n')) {
            let rest = rest.strip_prefix('\n').unwrap_or(rest);
            let front = after[..at].strip_suffix('\n').unwrap_or(&after[..at]);
            return Some((front, rest.strip_prefix('\n').unwrap_or(rest)));
        }
        from = at + 1;
    }
}

/// The record of a page that a reply names.
pub fn record(path: &str, revision: i64) -> Record {
    Record { path: path.to_owned(), unit: path.to_owned(), revision, fragment: String::new(), whole: false }
}

/// The pages of one request, less those that a replaced Source silences.
pub struct Loader<'a> {
    pub reader: &'a Reader<'a>,
    pub silence: Silence,
    pub control: &'a Control,
}

impl<'a> Loader<'a> {
    pub fn new(reader: &'a Reader<'a>, control: &'a Control) -> Result<Loader<'a>, Reason> {
        Ok(Loader { reader, silence: Silence::read(reader)?, control })
    }

    /// The stored page at `path`, whose name the store owns. None where the store has no such page.
    pub fn stored(&self, path: &str) -> Result<Option<Text>, Reason> {
        self.row(path)?.map(|(body, revision)| Text::of(body, revision).ok_or(Reason::PageUnported)).transpose()
    }

    /// The whole text of a stored page with one kind of line end, and its revision.
    pub fn whole(&self, path: &str) -> Result<Option<(String, i64)>, Reason> {
        let Some((body, revision)) = self.row(path)? else { return Ok(None) };
        let text = String::from_utf8(body).map_err(|_| Reason::PageUnported)?;
        Ok(Some((text.replace("\r\n", "\n").replace('\r', "\n"), revision)))
    }

    pub(crate) fn row(&self, path: &str) -> Result<Option<(Vec<u8>, i64)>, Reason> {
        self.reader
            .conn
            .prepare_cached("SELECT body, revision FROM store_pages WHERE path = ?")
            .and_then(|mut page| page.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))).optional())
            .map_err(self.reader.fail(Reason::StoreError))
    }

    /// The page that the caller names by the exact path that the store has. A replaced Source refuses: Python reads the
    /// page that speaks for it.
    pub fn named(&self, path: &str) -> Result<Text, Reason> {
        if !read::served_path(path, self.reader.state) {
            return Err(Reason::NameUnresolved);
        }
        read::no_symlinks(self.reader.state, path)?;
        let text = self.stored(path)?.ok_or(Reason::NameUnresolved)?;
        self.spoken(path, &text)?;
        Ok(text)
    }

    /// Refuses a page that a successor speaks for.
    pub fn spoken(&self, path: &str, text: &Text) -> Result<(), Reason> {
        if self.silence.covers(path) {
            return Err(Reason::Replaced);
        }
        self.silence.admit(text.front.as_deref().unwrap_or_default(), &self.reader.state.names.identity_keys)
    }

    /// Whether a successor speaks for the page (`Silence.covers_page`).
    pub fn silent(&self, path: &str, text: &Text) -> Result<bool, Reason> {
        match self.spoken(path, text) {
            Err(Reason::Replaced) => Ok(true),
            settled => settled.map(|()| false),
        }
    }

    /// Each page that Python's walk reads and whose text has `mark`, by path. The walk lists the files: a stored page
    /// whose file is not there yet is no page of it, and one whose file differs is read from the store.
    pub fn walk(&self, rules: &Walk, mark: &str) -> Result<BTreeMap<String, Text>, Reason> {
        let vault = &self.reader.state.vault;
        let stored = self.marked(mark)?;
        let patterns = rules.patterns()?;
        let mut pages = BTreeMap::new();
        let mut folders = vec![String::new()];
        while let Some(folder) = folders.pop() {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            let at = Path::new(&vault.managed).join(&folder);
            for entry in fs::read_dir(&at).map_err(|_| Reason::VaultLayout)? {
                let entry = entry.map_err(|_| Reason::VaultLayout)?;
                let named = entry.file_name().into_string();
                let name = match named {
                    Ok(name) => name,
                    Err(_) => return Err(Reason::NameUnresolved),
                };
                if folder.is_empty() && vault.managed_prefix.is_empty() && (name.starts_with('.') || name == rules.staging) {
                    continue;
                }
                let markdown = name.len() > 3 && name.to_ascii_lowercase().ends_with(".md") && !name.contains(".sync-conflict-");
                let enters = !rules.skipped.contains(&name) && !rules.skipped_prefixes.iter().any(|prefix| name.starts_with(prefix));
                if !markdown && !enters {
                    continue;
                }
                let found = match entry.metadata() {
                    Ok(found) => found,
                    Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
                    Err(_) => return Err(Reason::VaultLayout),
                };
                let page = markdown && found.is_file() && found.nlink() == 1;
                if !page && !(found.is_dir() && enters) {
                    continue;
                }
                let below = format!("{folder}{name}");
                if rules.blocked(&below, &patterns)? {
                    continue;
                }
                if !page {
                    folders.push(format!("{below}/"));
                    continue;
                }
                if !name.ends_with(".md") {
                    return Err(Reason::NameUnresolved);
                }
                let path = format!("{}{below}", vault.managed_prefix);
                let text = if self.owned(&below, &path)? {
                    // A page without the mark gives nothing, and one that the store does not have is no page.
                    match stored.get(&path) {
                        Some(()) => self.found(&path)?,
                        None => None,
                    }
                } else {
                    self.file(&path)?.filter(|text| text.body.contains(mark))
                };
                if let Some(text) = text {
                    if !self.silent(&path, &text)? {
                        pages.insert(path, text);
                    }
                }
            }
        }
        Ok(pages)
    }

    fn found(&self, path: &str) -> Result<Option<Text>, Reason> {
        match self.stored(path) {
            // The walk leaves out a page that is no text.
            Err(Reason::PageUnported) => Ok(None),
            read => read,
        }
    }

    /// `vault_store.ownership.classify` for a Markdown file that the walk takes: a page of the store, unless a part of
    /// its path starts with a dot or a collection layer holds it.
    pub fn owned(&self, below: &str, path: &str) -> Result<bool, Reason> {
        let layered = read::layered(path, self.reader.state).ok_or(Reason::NameUnresolved)?;
        Ok(!layered && !below.split('/').any(|part| part.starts_with('.')))
    }

    /// A page that the store does not own, as its file holds it. Python opens no file on another mount than the vault's.
    pub fn file(&self, path: &str) -> Result<Option<Text>, Reason> {
        // Python leaves out a file that it cannot read, which the next moment may change.
        let changed = |_| Reason::PageUnported;
        let opened = |error: io::Error| match error.raw_os_error() {
            Some(libc::EXDEV) => Reason::VaultLayout,
            _ => Reason::PageUnported,
        };
        let root = Root::open(Path::new(&self.reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
        let mut file = root.file(path, libc::O_NONBLOCK).map_err(opened)?;
        let state = |file: &File| {
            let meta = file.metadata().map_err(changed)?;
            if !meta.is_file() || meta.nlink() != 1 {
                return Err(Reason::PageUnported);
            }
            Ok((meta.size(), meta.mtime(), meta.mtime_nsec(), meta.ctime(), meta.ctime_nsec()))
        };
        let before = state(&file)?;
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes).map_err(changed)?;
        if state(&file)? != before {
            return Err(Reason::PageUnported);
        }
        Ok(Text::of(bytes, 0))
    }

    /// The stored pages whose bytes have `mark`.
    pub(super) fn marked(&self, mark: &str) -> Result<BTreeMap<String, ()>, Reason> {
        let failed = self.reader.fail(Reason::StoreError);
        let mut pages = self
            .reader
            .conn
            .prepare_cached("SELECT path FROM store_pages WHERE instr(body, CAST(?1 AS BLOB)) > 0")
            .map_err(&failed)?;
        let rows = pages.query_map([mark], |row| Ok((row.get(0)?, ()))).and_then(Iterator::collect);
        rows.map_err(&failed)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn walk() -> Walk {
        let texts = |all: &[&str]| all.iter().map(|text| (*text).to_owned()).collect();
        Walk {
            skipped: texts(&["_trash"]),
            skipped_prefixes: texts(&[".batch-"]),
            staging: "_Imports".to_owned(),
            wrapper: "shelf".to_owned(),
            exact: texts(&["_schema/layout.yaml"]),
            trees: texts(&["_originals", "_sources/custody"]),
            alone: texts(&["^\\.temp-[0-9]{2}$"]),
            heads: texts(&["^\\.reset-[0-9]{2}$"]),
            leaves: texts(&[".+\\.md\\.rows"]),
            components: texts(&["^\\.probe\\-[0-9]{2}(?:-[a-z]+)*"]),
        }
    }

    /// A reserved file that is read would show what no walk shows.
    #[test]
    fn the_registry_and_the_path_rules_block_a_name() {
        let walk = walk();
        let patterns = walk.patterns().unwrap();
        let blocked = |path: &str| walk.blocked(path, &patterns);
        for path in ["_Originals/a.md", "_sources/custody", ".temp-01", ".reset-01/a.md", "a/.probe-01-x/b.md", "a:b.md", "a./b.md", "a /b", " a.md"] {
            assert_eq!(blocked(path), Ok(true), "{path}");
        }
        for path in ["a.md", "_sources/a.md", "a/.temp-01/b.md", "a/.reset-01/a.md", "a/_originals/b.md", "Cafe\u{301}/a.md"] {
            assert_eq!(blocked(path), Ok(false), "{path}");
        }
        for path in ["Shelf/a.md", "a\\b.md", "a\u{ff0f}b.md", "a\u{ff1a}b.md"] {
            assert_eq!(blocked(path), Err(Reason::NameUnresolved), "{path}");
        }
    }

    #[test]
    fn a_page_is_split_as_python_splits_it() {
        let text = |text: &str| Text::of(text.as_bytes().to_vec(), 1).map(|text| (text.front, text.body)).unwrap();
        let split = |front: &str, body: &str| (Some(front.to_owned()), body.to_owned());
        assert_eq!(text("---\r\na: 1\r\n---\r\n\r\nb\rc\r\n"), split("a: 1", "b\nc\n"));
        assert_eq!(text("---\n---\nb"), split("", "b"));
        assert_eq!(text("\u{feff}---\na: ---\n---\n\n\nb"), split("a: ---", "\nb"));
        assert_eq!(text("---\na: 1\n---"), split("a: 1", ""));
        assert_eq!(text("---\na: 1\n--- \nb"), (None, "---\na: 1\n--- \nb".to_owned()));
        assert_eq!(Text::of(vec![0xff], 1), None);
    }
}
