//! One pass over the pages below the managed root, which says of each whether its name follows its title
//! (`name_drift.scan` over `audit._parse_all`).

use std::collections::{HashMap, HashSet};
use std::ffi::CString;
use std::fs::{self, File};
use std::io::{self, Read};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::fs::MetadataExt;
use std::path::PathBuf;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{Map, Value};

use super::names::{leaf, Kind, Loose, Planned, Rules, Taken};
use crate::derive::inputs::is_markdown;
use crate::derive::parse::{first_heading, line_feeds, split};
use crate::derive::unicode::{casefold, strip};
use crate::fold::label_key;
use crate::loose::title_of_bytes;
use crate::protocol::Reason::{self, Deadline, PageUnported, StoreError, VaultLayout};
use crate::read::plain_text;
use crate::sha256::hex_digest;
use crate::store::Control;
use crate::yaml::{self, Mode, Y};

/// The mark of a copy that a synchroniser made of a file in conflict (`find_corpus.is_sync_conflict_copy`).
const CONFLICT: &str = ".sync-conflict-";
/// The field of a page that holds a part of another one's text. Python leaves such a page out by its path.
const PART: &str = "part_of";

/// Which files belong to the pages that the scan reads, and which to the titles that a link reaches.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Corpus {
    /// The managed root below the vault root: empty, or with a slash at its end. A read states it for its page too.
    #[serde(skip)]
    pub managed: String,
    /// The folders that no scan of the managed root enters, by name and by the start of the name.
    excluded: HashSet<String>,
    batches: Vec<String>,
    /// The folders that hold no title that a link reaches, by name.
    untitled: HashSet<String>,
    /// The folder at the vault root in which an import waits.
    staged: String,
    /// The roots of the collection layers.
    #[serde(skip)]
    pub layers: Vec<String>,
}

/// A refusal to rename a page, as Python remembers it for this caller (`name_drift.record_refused`).
#[derive(Debug, Deserialize)]
pub struct Refused {
    code: Option<Value>,
    hash: Option<Value>,
    referrers: Option<Value>,
}

pub type Remembered = HashMap<String, Refused>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum State {
    Drifted,
    Untitled,
    Refused,
}

/// A page whose name does not follow its title.
#[derive(Debug, PartialEq, Eq)]
pub struct Page {
    pub path: String,
    pub revision: i64,
    pub state: State,
    pub title: String,
    /// The file name that a rename gives it, for a page that drifts.
    pub planned: String,
    /// Why Python did not rename it, for a refused page.
    pub code: String,
}

/// A page that a rename names by its title.
struct Named {
    path: String,
    revision: i64,
    kind: Kind,
    title: Option<String>,
}

/// What a page's bytes say of its name.
enum Text {
    /// No page: Python leaves out bytes that are no text.
    Unread,
    /// The page's name comes from no title.
    Other,
    Titled(Kind, Option<String>),
}

pub struct Scan<'a> {
    pub root: PathBuf,
    pub corpus: &'a Corpus,
    pub rules: &'a Rules,
    pub remembered: &'a Remembered,
    pub control: &'a Control,
}

impl Scan<'_> {
    /// The pages that drift, that no title names and whose rename was refused, in the order of their paths.
    pub fn pages(&self, store: &Connection) -> Result<Vec<Page>, Reason> {
        // Python reads the hash of every page. A refusal looks at these alone.
        let mut hashes: HashMap<&str, Option<String>> = HashMap::new();
        for (path, refused) in self.remembered {
            hashes.insert(path, None);
            hashes.extend(refused.referrers().into_iter().flat_map(Map::keys).map(|path| (path.as_str(), None)));
        }
        let named = self.stored(store, &mut hashes)?;
        let loose = self.loose(&mut hashes)?;
        let mut taken = Taken::over(store, self.rules, loose)?;
        let mut found = Vec::new();
        for page in named {
            self.go_on()?;
            let Named { path, revision, kind, title } = page;
            let planned = taken.plan(&path, kind, title.as_deref())?;
            let (state, planned, code) = match planned {
                Planned::InStep => continue,
                Planned::Untitled => (State::Untitled, String::new(), String::new()),
                Planned::Moved(target) => match self.remembered.get(&path).filter(|held| held.holds(&path, &hashes)) {
                    None => (State::Drifted, leaf(&target).to_owned(), String::new()),
                    Some(held) => {
                        taken.release(&target);
                        let Some(Value::String(code)) = &held.code else { return Err(PageUnported) };
                        (State::Refused, String::new(), code.clone())
                    }
                },
            };
            found.push(Page { path, revision, state, title: title.unwrap_or_default(), planned, code });
        }
        Ok(found)
    }

    fn go_on(&self) -> Result<(), Reason> {
        self.control.stop_reason().map_or(Ok(()), Err)
    }

    /// The stored pages that a rename names, by path.
    fn stored(&self, store: &Connection, hashes: &mut HashMap<&str, Option<String>>) -> Result<Vec<Named>, Reason> {
        let fail = |_| self.control.stop_reason().unwrap_or(StoreError);
        let mut pages = store
            .prepare(
                "SELECT s.path, s.body, s.revision, p.in_kb FROM store_pages s LEFT JOIN pages p ON p.path = s.path \
                 ORDER BY s.path",
            )
            .map_err(fail)?;
        let mut pages = pages.query([]).map_err(fail)?;
        let mut found = Vec::new();
        while let Some(row) = pages.next().map_err(fail)? {
            self.go_on()?;
            let path = row.get_ref(0).map_err(fail)?.as_str().map_err(|_| StoreError)?;
            let is_member: Option<bool> = row.get(3).map_err(fail)?;
            if is_member == Some(false) || !self.corpus.holds(path) {
                continue;
            }
            let bytes = row.get_ref(1).map_err(fail)?.as_bytes().map_err(|_| StoreError)?;
            let text = self.read(path, bytes, hashes)?;
            // A page without a row may be one of the reserved files, which only Python tells.
            if is_member.is_none() && (matches!(text, Text::Titled(..)) || hashes.contains_key(path)) {
                return Err(PageUnported);
            }
            if let Text::Titled(kind, title) = text {
                found.push(Named { path: path.to_owned(), revision: row.get(2).map_err(fail)?, kind, title });
            }
        }
        Ok(found)
    }

    /// What the page says, with its hash if a refusal asks for it.
    fn read(&self, path: &str, bytes: &[u8], hashes: &mut HashMap<&str, Option<String>>) -> Result<Text, Reason> {
        let text = self.text(path, bytes)?;
        if let Some(hash) = hashes.get_mut(path).filter(|_| !matches!(text, Text::Unread)) {
            if String::from_utf8_lossy(bytes).contains(PART) {
                return Err(PageUnported);
            }
            *hash = Some(hex_digest(bytes));
        }
        Ok(text)
    }

    /// The type and the title that the page's own bytes give (`find_corpus.parse_page`, `vault.authored_title`).
    fn text(&self, path: &str, bytes: &[u8]) -> Result<Text, Reason> {
        let Ok(text) = std::str::from_utf8(bytes) else { return Ok(Text::Unread) };
        let text = line_feeds(text);
        let parts = split(&text);
        let Some(header) = parts.header.filter(|header| !header.is_empty()) else { return Ok(Text::Other) };
        let fields = match yaml::parse_while(header, Mode::Frontmatter, &|| !self.control.late()) {
            Ok(fields) if plain_text(header) => fields,
            Err(yaml::STOPPED) => return Err(Deadline),
            _ if self.names_no_type(header) => return Ok(Text::Other),
            _ => return Err(PageUnported),
        };
        let typed = match fields.get("type") {
            Some(Y::Str(typed)) => typed,
            _ => return Ok(Text::Other),
        };
        let Some(kind) = self.rules.renamed(path, typed) else { return Ok(Text::Other) };
        if fields.get(PART).is_some() {
            return Err(PageUnported);
        }
        let title = match fields.get("title") {
            None | Some(Y::Null) => None,
            Some(Y::Str(title)) => Some(strip(title)).filter(|title| !title.is_empty()),
            // Python writes a date or a number as text in a way of its own.
            Some(_) => return Err(PageUnported),
        };
        Ok(Text::Titled(kind, title.map(str::to_owned).or_else(|| first_heading(parts.body))))
    }

    /// Whether a header that this port cannot read has certainly no type that names its page by the title. YAML keeps
    /// the letters of a word as written, unless an escape writes one of them.
    fn names_no_type(&self, header: &str) -> bool {
        let folded = casefold(header);
        !header.contains('\\') && !self.rules.types.renaming().any(|key| folded.contains(key))
    }

    /// The titles of the files that the store does not own. One that a rename would name by its title is a page that
    /// this port leaves to Python.
    fn loose(&self, hashes: &mut HashMap<&str, Option<String>>) -> Result<Loose, Reason> {
        let disk = Disk::open(self.root.clone())?;
        let mut loose = Loose::default();
        for file in self.corpus.files(&self.root, self.control)? {
            self.go_on()?;
            let bytes = disk.read(&file.path)?;
            if file.is_page && matches!(self.read(&file.path, &bytes, hashes)?, Text::Titled(..)) {
                return Err(PageUnported);
            }
            if file.is_titled {
                let title = title_of_bytes(&file.path, &bytes, &|| !self.control.late())?;
                loose.add(&file.path, title, || String::from_utf8_lossy(&bytes).into_owned());
            }
        }
        Ok(loose)
    }
}

impl Refused {
    fn referrers(&self) -> Option<&Map<String, Value>> {
        self.referrers.as_ref().and_then(Value::as_object)
    }

    /// `name_drift._held`: whether the page and each page that links to it have the bytes of the refusal.
    fn holds(&self, path: &str, hashes: &HashMap<&str, Option<String>>) -> bool {
        let now = |path: &str| hashes.get(path).and_then(Option::as_deref);
        let was = |held: &Value, path: &str| if held.is_null() { now(path).is_none() } else { held.as_str() == now(path) && held.is_string() };
        let Some(Value::String(hash)) = &self.hash else { return false };
        let Some(referrers) = self.referrers() else { return false };
        !hash.is_empty() && now(path) == Some(hash) && referrers.iter().all(|(path, held)| was(held, path))
    }
}

/// A Markdown file that the store does not own.
struct Outside {
    path: String,
    /// Whether a scan of the managed root reads it.
    is_page: bool,
    /// Whether a link may reach it by its title.
    is_titled: bool,
}

/// A folder that the walk enters, and what its Markdown files are.
struct Folder {
    path: String,
    /// Whether it is the managed root or lies below it.
    is_inside: bool,
    /// Whether the store owns none of its files.
    is_loose: bool,
    is_paged: bool,
    is_titled: bool,
}

impl Corpus {
    /// `find_corpus.kb_walk_member` by the path alone, but for the reserved files.
    fn holds(&self, path: &str) -> bool {
        let Some(below) = path.strip_prefix(&self.managed) else { return false };
        let (folders, name) = below.rsplit_once('/').unwrap_or(("", below));
        is_page_name(name) && !folders.split('/').any(|folder| self.leaves_out(folder))
    }

    fn leaves_out(&self, folder: &str) -> bool {
        self.excluded.contains(folder) || self.batches.iter().any(|start| folder.starts_with(start.as_str()))
    }

    /// The Markdown files that the store does not own: outside the managed root, in a collection layer, or with a dot
    /// at the start of a part of the path. Below the managed root a link on the way stops the walk.
    fn files(&self, root: &std::path::Path, control: &Control) -> Result<Vec<Outside>, Reason> {
        let is_nested = !self.managed.is_empty();
        let top = Folder {
            path: String::new(), is_inside: !is_nested, is_loose: is_nested, is_paged: !is_nested, is_titled: true,
        };
        let (mut folders, mut found) = (vec![top], Vec::new());
        while let Some(folder) = folders.pop() {
            for entry in fs::read_dir(root.join(&folder.path)).map_err(|_| VaultLayout)? {
                if let Some(reason) = control.stop_reason() {
                    return Err(reason);
                }
                let entry = entry.map_err(|_| VaultLayout)?;
                let name = entry.file_name();
                let name = name.to_str().ok_or(VaultLayout)?;
                let is_top = folder.path.is_empty();
                // Of a vault without a folder for all, these lie outside the managed root, and there no title counts.
                if is_top && !is_nested && (name.starts_with('.') || name == self.staged) {
                    continue;
                }
                let path = if is_top { name.to_owned() } else { format!("{}/{name}", folder.path) };
                let kind = entry.file_type().map_err(|_| VaultLayout)?;
                if kind.is_symlink() && folder.is_inside {
                    return Err(VaultLayout);
                }
                let has_dot = name.starts_with('.');
                if kind.is_dir() {
                    let is_managed = is_top && self.managed.strip_suffix('/') == Some(name);
                    let next = Folder {
                        is_inside: folder.is_inside || is_managed,
                        is_loose: !is_managed && (folder.is_loose || has_dot || self.is_layer(&path)),
                        is_paged: (folder.is_paged || is_managed) && !self.leaves_out(name),
                        is_titled: folder.is_titled && !self.untitled.contains(name),
                        path,
                    };
                    if next.is_paged || next.is_titled {
                        folders.push(next);
                    }
                } else if kind.is_file() && is_markdown(name) && (folder.is_loose || has_dot || name.contains(CONFLICT)) {
                    let is_page = folder.is_paged && is_page_name(name);
                    if is_page || folder.is_titled {
                        found.push(Outside { path, is_page, is_titled: folder.is_titled });
                    }
                }
            }
        }
        Ok(found)
    }

    /// Whether a folder is the root of a collection layer, or may be one.
    fn is_layer(&self, folder: &str) -> bool {
        let folder = label_key(folder);
        folder.is_none() || self.layers.iter().any(|layer| label_key(layer) == folder)
    }
}

/// `find_corpus.walk_name_admits` of a file.
fn is_page_name(name: &str) -> bool {
    name.len() > ".md".len() && is_markdown(name) && !name.contains(CONFLICT)
}

/// The vault's folder, held open. A file is opened from it one folder at a time, so that no link and no mount leads out
/// of the vault.
struct Disk {
    root: File,
    device: u64,
}

impl Disk {
    fn open(root: PathBuf) -> Result<Disk, Reason> {
        let root = File::open(root).map_err(|_| VaultLayout)?;
        let device = root.metadata().map_err(|_| VaultLayout)?.dev();
        Ok(Disk { root, device })
    }

    /// The bytes of a plain file with no other name, on the file system of the vault.
    fn read(&self, path: &str) -> Result<Vec<u8>, Reason> {
        self.bytes(path).ok().flatten().ok_or(VaultLayout)
    }

    fn bytes(&self, path: &str) -> io::Result<Option<Vec<u8>>> {
        let (folders, name) = path.rsplit_once('/').unwrap_or(("", path));
        let mut at = self.root.try_clone()?;
        for folder in folders.split('/').filter(|folder| !folder.is_empty()) {
            at = open_at(&at, folder, libc::O_DIRECTORY)?;
            if at.metadata()?.dev() != self.device {
                return Ok(None);
            }
        }
        let mut file = open_at(&at, name, libc::O_NONBLOCK)?;
        let found = file.metadata()?;
        if !found.is_file() || found.nlink() != 1 || found.dev() != self.device {
            return Ok(None);
        }
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes)?;
        Ok(Some(bytes))
    }
}

/// The entry `name` of an open folder. A link is an error.
fn open_at(folder: &File, name: &str, kind: libc::c_int) -> io::Result<File> {
    let name = CString::new(name)?;
    let flags = libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_CLOEXEC | kind;
    // SAFETY: `folder` is open for the whole call, and `name` ends in a zero byte.
    let opened = unsafe { libc::openat(folder.as_raw_fd(), name.as_ptr(), flags) };
    if opened < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: the call just made this descriptor, and nothing else owns it.
    Ok(unsafe { File::from_raw_fd(opened) })
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;
    use crate::drift::names::tests::rules;

    fn corpus(managed: &str) -> Corpus {
        let stated: Corpus = serde_json::from_value(json!({
            "excluded": ["_trash", "_Schema"], "batches": [".batch-"], "untitled": ["_trash", "_Schema", ".git"],
            "staged": "_Imports",
        }))
        .unwrap();
        Corpus { managed: managed.to_owned(), layers: vec![format!("{managed}Records")], ..stated }
    }

    fn header(corpus: &Corpus, text: &str) -> Result<Option<Option<String>>, Reason> {
        let (rules, remembered) = (rules("title", true), Remembered::new());
        let control = Control::until(std::time::Instant::now() + std::time::Duration::from_secs(60));
        let scan = Scan { root: PathBuf::new(), corpus, rules: &rules, remembered: &remembered, control: &control };
        scan.text("Tools/a.md", text.as_bytes()).map(|text| match text {
            Text::Titled(_, title) => Some(title),
            Text::Other | Text::Unread => None,
        })
    }

    #[test]
    fn a_page_belongs_to_the_scan_by_its_path() {
        for (path, is_page) in [
            ("Base/Tools/a.md", true), ("Base/a.MD", true), ("Base/_archive/a.md", true), ("Base/Tools/a.md.md", true),
            ("Tools/a.md", false), ("Base/_trash/a.md", false), ("Base/x/_Schema/a.md", false), ("Base/.md", false),
            ("Base/.batch-7/a.md", false), ("Base/a.sync-conflict-7.md", false), ("Base/a.txt", false),
        ] {
            assert_eq!(corpus("Base/").holds(path), is_page, "{path}");
        }
        assert!(corpus("").holds("a.md"));
    }

    /// Catches a header that the engine reads otherwise than Python, and one that it gives back although no rename
    /// could name its page.
    #[test]
    fn a_header_gives_the_title_or_goes_back() {
        let corpus = corpus("");
        let titled = |title: &str| Ok(Some(Some(title.to_owned())));
        for (text, expected) in [
            ("---\ntype: note\ntitle:  Hand plane \n---\n\n# Saw", titled("Hand plane")),
            ("---\ntype: note\ntitle: ' '\n---\n\nx\n#  Saw \n# Two", titled("Saw")),
            ("\u{feff}---\r\ntype: note\r\n---\r\n\r\n# Saw\r\n", titled("Saw")),
            ("---\ntype: note\n---", Ok(Some(None))),
            ("---\ntype: chart\n---\n# Saw", Ok(None)),
            ("---\ntype: [note]\n---\n# Saw", Ok(None)),
            ("---\n---\n# Saw", Ok(None)),
            ("---\ntype: note\n# Saw", Ok(None)),
            ("", Ok(None)),
            ("---\ntype: note\ntitle: 2026-07-08\n---\n", Err(PageUnported)),
            ("---\ntype: note\npart_of: Saw\n---\n", Err(PageUnported)),
            ("---\ntype: &a note\ntitle: Saw\n---\n", Err(PageUnported)),
            ("---\ntype: note\ntype: chart\n---\n", Err(PageUnported)),
            ("---\ntype: chart\ntags:\n\t- x\n---\n", Ok(None)),
            ("---\ntype: \"\\x6eote\"\ntags: &a x\n---\n", Err(PageUnported)),
        ] {
            assert_eq!(header(&corpus, text), expected, "{text:?}");
        }
    }

    /// Catches a file that is read through a link, and a second name of a file.
    #[test]
    fn a_file_is_read_from_the_vaults_own_folder_only() {
        let root = std::env::temp_dir().join(format!("evermatter-drift-{}", std::process::id()));
        fs::create_dir_all(root.join("vault/Tools/.kept")).unwrap();
        fs::create_dir_all(root.join("vault/.git")).unwrap();
        fs::create_dir_all(root.join("vault/Records")).unwrap();
        fs::create_dir_all(root.join("other")).unwrap();
        for path in ["vault/Tools/.kept/a.md", "vault/Tools/a.md", "vault/.git/a.md", "vault/Records/a.md", "other/a.md"] {
            fs::write(root.join(path), path).unwrap();
        }
        let vault = root.join("vault");
        let control = Control::until(std::time::Instant::now() + std::time::Duration::from_secs(60));
        let files = || {
            let mut found: Vec<_> = corpus("").files(&vault, &control)?.into_iter().map(|file| file.path).collect();
            found.sort();
            Ok(found)
        };
        assert_eq!(files(), Ok(vec!["Records/a.md".to_owned(), "Tools/.kept/a.md".to_owned()]));
        let disk = Disk::open(vault.clone()).unwrap();
        assert_eq!(disk.read("Tools/.kept/a.md").as_deref(), Ok(&b"vault/Tools/.kept/a.md"[..]));
        std::os::unix::fs::symlink(root.join("other"), vault.join("Tools/linked")).unwrap();
        std::os::unix::fs::symlink(root.join("other/a.md"), vault.join("Tools/.b.md")).unwrap();
        fs::hard_link(root.join("other/a.md"), vault.join("Tools/.c.md")).unwrap();
        for path in ["Tools/linked/a.md", "Tools/.b.md", "Tools/.c.md", "Tools", "Tools/none.md"] {
            assert_eq!(disk.read(path), Err(VaultLayout), "{path}");
        }
        assert_eq!(files(), Err(VaultLayout), "a link below the managed root");
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_refusal_holds_while_nothing_changed() {
        let hashes = HashMap::from([("a.md", Some("1".to_owned())), ("b.md", Some("2".to_owned())), ("c.md", None)]);
        for (refused, holds) in [
            (json!({"hash": "1", "referrers": {}}), true),
            (json!({"hash": "1", "referrers": {"b.md": "2"}}), true),
            (json!({"hash": "1", "referrers": {"b.md": "3"}}), false),
            (json!({"hash": "1", "referrers": {"c.md": "3"}}), false),
            (json!({"hash": "1", "referrers": {"c.md": null}}), true),
            (json!({"hash": "2", "referrers": {}}), false),
            (json!({"hash": "1"}), false),
            (json!({"referrers": {}}), false),
        ] {
            let read: Refused = serde_json::from_value(refused.clone()).unwrap();
            assert_eq!(read.holds("a.md", &hashes), holds, "{refused}");
        }
    }
}
