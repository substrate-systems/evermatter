//! The files in a skill's folder (`skill_files.list_files`), as the `skill` field lists them. The store says which pages
//! are in the folder and the disk says which other files are, so a page's own file on the disk is never looked at.

use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use serde::Deserialize;

use crate::fold;
use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;
use crate::skill;

/// `skill_files`' limits, and a name that it never shows.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// `BLOCK_FILES`: how many files the field lists.
    listed: usize,
    /// `SCAN_MAX`: how many entries of the folder count.
    scanned: usize,
    /// `SNIFF_BYTES`: how many leading bytes say whether a file is text.
    sniffed: usize,
    /// `reserved_paths.RELATIONS_FILE_SUFFIX`: the end of the name of a page's relations file.
    relations: String,
}

/// A page of the store.
pub struct Stored {
    pub size: i64,
    pub revision: i64,
}

/// The files of the field, and the fields that it adds for them.
#[derive(Debug, Default)]
pub struct Listed {
    pub fields: Vec<(String, J)>,
    /// The vault-relative path of each listed file, and the revision of one that is a page.
    pub files: Vec<(String, Option<i64>)>,
}

/// Whether Python can address a file by this name. The rule is narrower than Python's, whose other names refuse.
pub type Plain<'a> = &'a dyn Fn(&str) -> bool;

/// The first bytes of a stored page.
pub type Head<'a> = &'a dyn Fn(&str, usize) -> Result<Vec<u8>, Reason>;

/// The reason to stop now, if any.
pub type Stop<'a> = &'a dyn Fn() -> Option<Reason>;

struct Walk<'a> {
    vault: &'a Root,
    folder: &'a str,
    stored: &'a BTreeMap<String, Stored>,
    relations: &'a str,
    plain: Plain<'a>,
    stop: Stop<'a>,
    files: BTreeMap<String, i64>,
    folders: BTreeSet<String>,
}

/// `list_directory._listable`, for one part of a path.
fn listable(name: &str) -> bool {
    !name.starts_with('.') && name != "_attachments"
}

impl Walk<'_> {
    /// Take in what is below `at`, a path relative to the skill's folder that is empty for the folder itself. `shown` is
    /// false below a folder that no listing shows. The answer is `reserved_paths._holds_only_page_files`: the folder
    /// holds something, and all of it is files at the paths of pages.
    fn enter(&mut self, at: &str, shown: bool) -> Result<bool, Reason> {
        let here = if at.is_empty() { self.folder.to_owned() } else { format!("{}/{at}", self.folder) };
        let entries = match self.vault.list(&here) {
            Ok(entries) => entries,
            // The file of a page that was just saved may not be there yet, nor its folder.
            Err(error) if at.is_empty() && error.kind() == io::ErrorKind::NotFound => return Ok(false),
            Err(_) => return Err(Reason::VaultLayout),
        };
        let (mut any, mut only_pages) = (false, true);
        for entry in entries {
            (self.stop)().map_or(Ok(()), Err)?;
            let entry = entry.map_err(|_| Reason::VaultLayout)?;
            let name = entry.file_name();
            let name = name.to_str().ok_or(Reason::PageUnported)?;
            // Python opens each entry, and lists no file at all when one is a mount.
            let found = self.vault.file(&format!("{here}/{name}"), libc::O_PATH).and_then(|entry| entry.metadata());
            let found = found.map_err(|_| Reason::VaultLayout)?;
            let lower = name.to_ascii_lowercase();
            if lower.strip_suffix(self.relations).is_some_and(|page| page.len() > 3 && page.ends_with(".md")) {
                continue;
            }
            any = true;
            if name.starts_with('.') {
                only_pages = false;
                continue;
            }
            if !(self.plain)(name) {
                return Err(Reason::PageUnported);
            }
            let path = if at.is_empty() { name.to_owned() } else { format!("{at}/{name}") };
            let page = lower.ends_with(".md");
            if found.is_dir() && !page {
                let shown = shown && listable(name);
                let strays = self.enter(&path, shown)?;
                only_pages &= strays;
                if shown && !strays {
                    self.folders.insert(path);
                }
            } else if found.is_file() && page {
                // The store says whether there is a page here.
            } else if found.is_file() && found.nlink() == 1 && !self.stored.contains_key(&path) {
                only_pages = false;
                if shown {
                    self.files.insert(path, found.size() as i64);
                }
            } else {
                return Err(Reason::PageUnported);
            }
        }
        Ok(any && only_pages)
    }
}

/// The files below the folder of the skill at `page`. `stored` holds the pages of the store below that folder, by their
/// path relative to it.
pub fn list(
    rules: &Rules, root: &Path, page: &str, stored: &BTreeMap<String, Stored>, plain: Plain, head: Head, stop: Stop,
) -> Result<Listed, Reason> {
    let folder = page.rsplit_once('/').map_or("", |(folder, _)| folder);
    let vault = Root::open(root).map_err(|_| Reason::VaultLayout)?;
    let mut walk = Walk {
        vault: &vault, folder, stored, relations: &rules.relations, plain, stop,
        files: BTreeMap::new(), folders: BTreeSet::new(),
    };
    walk.enter("", true)?;
    for (path, page) in stored {
        if !path.split('/').all(plain) {
            return Err(Reason::PageUnported);
        }
        if !path.split('/').all(listable) {
            continue;
        }
        walk.files.insert(path.clone(), page.size);
        walk.folders.extend(path.match_indices('/').map(|(end, _)| path[..end].to_owned()));
    }
    // `list_directory.entry_sort_key`: folders come first and count among the entries that the listing takes.
    let taken = rules.scanned.saturating_sub(walk.folders.len());
    let exact = walk.files.len() <= taken;
    let mut files = Vec::with_capacity(walk.files.len());
    for (path, size) in &walk.files {
        files.push((fold::lower(path).ok_or(Reason::PageUnported)?, path.as_str(), *size));
    }
    files.sort_unstable();
    files.truncate(taken);
    files.retain(|(_, path, _)| *path != skill::FILE);
    // What a folder below holds is not listed when the folder is a skill of its own.
    let nested: Vec<&str> =
        files.iter().filter_map(|(_, path, _)| path.strip_suffix(skill::FILE).filter(|at| at.ends_with('/'))).collect();
    files.retain(|(_, path, _)| !nested.iter().any(|at| path.starts_with(at)));
    let omitted = files.len().saturating_sub(rules.listed);
    files.truncate(rules.listed);
    let mut listed = Listed::default();
    let mut shown = Vec::with_capacity(files.len());
    for (_, path, size) in files {
        let whole = format!("{folder}/{path}");
        let bytes = match stored.contains_key(path) {
            true => head(&whole, rules.sniffed)?,
            false => leading(&vault, &whole, rules.sniffed).map_err(|_| Reason::VaultLayout)?,
        };
        shown.push(J::Obj(vec![
            ("path".to_owned(), J::str(path)),
            if text(&bytes) { ("ref".to_owned(), J::str(&whole)) } else { ("binary".to_owned(), J::Bool(true)) },
            ("size".to_owned(), J::Int(size)),
        ]));
        listed.files.push((whole, stored.get(path).map(|page| page.revision)));
    }
    if !shown.is_empty() {
        listed.fields.push(("files".to_owned(), J::Arr(shown)));
    }
    if omitted > 0 {
        listed.fields.push(("files_omitted".to_owned(), J::Int(omitted as i64)));
        if !exact {
            listed.fields.push(("files_omitted_exact".to_owned(), J::Bool(false)));
        }
    }
    Ok(listed)
}

fn leading(vault: &Root, path: &str, bytes: usize) -> io::Result<Vec<u8>> {
    let mut head = Vec::new();
    vault.file(path, libc::O_NONBLOCK)?.take(bytes as u64).read_to_end(&mut head)?;
    Ok(head)
}

/// `skill_files.is_text_prefix`: the bytes may end inside one character.
fn text(head: &[u8]) -> bool {
    std::str::from_utf8(head).map_or_else(|error| error.error_len().is_none(), |_| true)
}
