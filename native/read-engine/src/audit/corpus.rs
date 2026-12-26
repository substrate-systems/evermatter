//! The pages of the vault as `audit._parse_all` reads them, and the names that a link can mean.
//!
//! Python walks the vault twice: the managed root for the pages (`find_corpus.walk_md`), and the whole vault for the names
//! (`vault.walk_vault_md`). This reads both at once. The stored pages come first, by path, and then the files that the
//! store does not own, in the order in which their folders list them.

use std::cell::{OnceCell, RefCell};
use std::collections::{HashMap, HashSet};
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use serde::Deserialize;

use crate::fold;
use crate::held::Root;
use crate::loose;
use crate::protocol::Reason;
use crate::read::{self, Reader};
use crate::review::page::{Loader, Patterns, Text, Walk};
use crate::search;
use crate::shown;
use crate::skill;
use crate::store::{Control, Window};
use crate::yaml::Y;

use super::header::{self, Header};
use super::{dump, Common};

/// Which pages the corpus takes beside the names that the walk takes.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// `extraction_parts._PART_PREFIX`: the start of the name of a page that holds a part of a Source's text.
    part_prefix: String,
    /// The front matter keys by which another page decides whether this one may be read, or another registry what it says.
    withheld: Vec<String>,
    /// The end of the name of a folder whose pages a container holds (`document_containers`).
    payload: String,
    /// The key of the folder that this vault was moved out of, whose pages keep their old tiers. Empty without one.
    former: String,
    /// `vault.SCHEMA_OVERLAY_DIRNAME`: the folder of the managed root whose files the store holds although they are no
    /// pages.
    overlay: String,
}

/// One page that Python parses (`find.ParsedPage`).
#[derive(Clone, Debug)]
pub struct Page {
    pub path: String,
    /// The front matter as a mapping, empty for a page that has none.
    pub front: Y,
    pub body: String,
    pub title: String,
    /// Zero for a file that the store does not hold.
    pub revision: i64,
}

impl Page {
    /// `audit._page_signal_version`.
    pub fn signal_version(&self) -> String {
        dump::short(&format!("{}\n{}", dump::dump(&self.front), self.body))
    }
}

/// The title in the front matter of a file that a link can name.
#[derive(Debug, PartialEq)]
pub enum Title {
    None,
    Key(String),
    /// The front matter is one that this port does not read. This is the text.
    Unsure(String),
}

/// One file that the walk of the whole vault takes.
#[derive(Debug)]
pub struct Name {
    pub path: String,
    pub title: Title,
    /// The title that a reader sees, for a file that is no page of the managed root. A page has its own.
    pub shown: Title,
}

#[derive(Default)]
pub struct Held {
    pages: Vec<Page>,
    pub names: Vec<Name>,
    /// The place in `pages` of the page at a path.
    places: HashMap<String, usize>,
    /// The pages in whose text a carriage return stands alone, which Python reads in two ways.
    odd: HashSet<String>,
    /// Whether a page stood aside because it holds a further part of a Source's text.
    parted: bool,
    /// The header, as it is written, of each page that the store does not hold.
    headers: HashMap<String, Option<String>>,
}

pub struct Corpus<'a> {
    pub reader: &'a Reader<'a>,
    pub loader: &'a Loader<'a>,
    pub control: &'a Control,
    /// The files beside the store that the checks opened.
    pub window: &'a Window,
    /// What a check reads the graph by, for a call that sent it.
    pub search: Option<&'a search::State>,
    /// Pages that the reply counts or names outside its findings. Each gets a record.
    pub counted: RefCell<Vec<String>>,
    /// Whether the call names one category, which Python can answer from other pages than a call of several.
    pub alone: bool,
    /// Whether the call reads captured material alone, as Python parses for `source_pointer_drift` by itself.
    pub captured: bool,
    common: &'a Common,
    asks: Asks,
    root: Root,
    patterns: Patterns,
    pub held: OnceCell<Held>,
    listed: RefCell<HashMap<String, Vec<String>>>,
}

/// What the checks of a call ask of the corpus beside its pages.
#[derive(Clone, Copy)]
pub struct Asks {
    /// What a link can name, for which the walk leaves the managed root.
    pub names: bool,
    /// The pages whose header has a fault that Python's lenient reader passes over. Without this they send the call
    /// back, because some checks read a header by the strict one.
    pub faults: bool,
}

/// Which of the two walks takes an entry.
#[derive(Clone, Copy, PartialEq)]
pub struct Taken {
    pub page: bool,
    pub name: bool,
}

impl Taken {
    fn any(self) -> bool {
        self.page || self.name
    }
}

/// What stands at a path of the disk.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Entry {
    Nothing,
    File,
    Folder,
}

impl<'a> Corpus<'a> {
    pub fn new(
        loader: &'a Loader<'a>, common: &'a Common, window: &'a Window, search: Option<&'a search::State>, asks: Asks,
    ) -> Result<Corpus<'a>, Reason> {
        let (reader, control) = (loader.reader, loader.control);
        let root = Root::open(Path::new(&reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
        let patterns = common.walk.patterns()?;
        Ok(Corpus {
            reader,
            loader,
            control,
            window,
            search,
            counted: RefCell::default(),
            alone: false,
            captured: false,
            common,
            asks,
            root,
            patterns,
            held: OnceCell::new(),
            listed: RefCell::default(),
        })
    }

    /// The pages of the managed root, replaced Sources too, without those that hold a further part of a Source's text.
    pub fn pages(&self) -> Result<&[Page], Reason> {
        Ok(&self.held()?.pages)
    }

    /// Whether `pages` leaves out one that holds a further part of a Source's text.
    pub fn parted(&self) -> Result<bool, Reason> {
        Ok(self.held()?.parted)
    }

    /// Every Markdown file of the vault that a link can name, for a call whose checks ask for them.
    pub fn names(&self) -> Result<&[Name], Reason> {
        if !self.asks.names {
            return Err(Reason::NotPorted);
        }
        Ok(&self.held()?.names)
    }

    pub fn page(&self, path: &str) -> Result<Option<&Page>, Reason> {
        let held = self.held()?;
        Ok(held.places.get(path).map(|at| &held.pages[*at]))
    }

    /// Whether a check of this call read the pages.
    pub fn walked(&self) -> Option<&[Page]> {
        self.held.get().map(|held| held.pages.as_slice())
    }

    /// The text of a page that the store does not hold, as this pass read it. None for a stored page.
    pub fn beside_text(&self, page: &Page) -> Result<Option<Text>, Reason> {
        let front = self.held()?.headers.get(&page.path);
        Ok(front.map(|front| Text { front: front.clone(), body: page.body.clone(), revision: page.revision }))
    }

    /// Whether Python reads the text of this page alike with and without its own line ends.
    pub fn single_ends(&self, path: &str) -> Result<bool, Reason> {
        Ok(!self.held()?.odd.contains(path))
    }

    pub fn live(&self) -> Result<(), Reason> {
        self.control.stop_reason().map_or(Ok(()), Err)
    }

    /// `kbdir.managed_relative`.
    pub fn below<'p>(&self, path: &'p str) -> &'p str {
        path.strip_prefix(self.prefix()).unwrap_or(path)
    }

    pub fn prefix(&self) -> &str {
        &self.reader.state.vault.managed_prefix
    }

    fn held(&self) -> Result<&Held, Reason> {
        if let Some(held) = self.held.get() {
            return Ok(held);
        }
        let mut held = Held::default();
        self.stored(&mut held)?;
        self.beside(&mut held)?;
        Ok(self.held.get_or_init(|| held))
    }

    /// The pages of the store, by path (`vault_store.read.corpus_member`).
    fn stored(&self, held: &mut Held) -> Result<(), Reason> {
        let failed = || self.reader.fail(Reason::StoreError);
        let mut rows = self
            .reader
            .conn
            .prepare("SELECT path, revision, body FROM store_pages ORDER BY path")
            .map_err(failed())?;
        let mut rows = rows.query([]).map_err(failed())?;
        while let Some(row) = rows.next().map_err(failed())? {
            self.live()?;
            let path: String = row.get(0).map_err(failed())?;
            let taken = self.stored_member(&path)?;
            if taken.any() {
                self.add(held, path, row.get(1).map_err(failed())?, Some(row.get(2).map_err(failed())?), taken)?;
            }
        }
        Ok(())
    }

    /// Whether each walk would reach the file of a stored page, judged by its path alone.
    fn stored_member(&self, path: &str) -> Result<Taken, Reason> {
        let below = self.managed(path);
        let mut taken = Taken { page: below.is_some(), name: self.asks.names && !self.staged(path) };
        let mut names = path.split('/').peekable();
        let mut skip = self.prefix().matches('/').count();
        while let Some(name) = names.next() {
            taken.name &= !self.skipped_scan(name);
            if names.peek().is_none() {
                if !markdown(name) {
                    return Ok(Taken { page: false, name: false });
                }
            } else if skip > 0 {
                skip -= 1;
            } else {
                taken.page &= self.entered(name);
            }
        }
        if taken.any() && self.reserved(path)? {
            return Ok(Taken { page: false, name: false });
        }
        Ok(taken)
    }

    /// The path below the managed root (`kbdir.managed_split`): in a vault without a managed folder each entry of the
    /// root but its hidden ones and the staging folder is below it.
    pub fn managed<'p>(&self, path: &'p str) -> Option<&'p str> {
        let below = path.strip_prefix(self.prefix())?;
        let top = below.split('/').next().unwrap_or_default();
        let outside = self.prefix().is_empty() && (top.starts_with('.') || top == self.common.walk.staging);
        (!below.is_empty() && !outside).then_some(below)
    }

    /// Whether a walk of the managed root enters a folder of this name.
    fn entered(&self, name: &str) -> bool {
        let walk: &Walk = &self.common.walk;
        !walk.skipped.iter().any(|skipped| skipped == name)
            && !walk.skipped_prefixes.iter().any(|prefix| name.starts_with(prefix.as_str()))
    }

    /// Whether a scan of the vault leaves out what has this name (`vault.in_excluded_scan_dir`). The reserved registry
    /// blocks the other names that this function knows.
    fn skipped_scan(&self, name: &str) -> bool {
        self.reader.state.scan_skip.names.iter().any(|skipped| skipped == name)
            || self.reader.state.scan_skip.prefixes.iter().any(|prefix| name.starts_with(prefix.as_str()))
    }

    /// `vault.in_import_stage`.
    fn staged(&self, path: &str) -> bool {
        let mut parts = path.split('/');
        parts.next() == Some(self.common.walk.staging.as_str()) && parts.next().is_some_and(read::canonical_uuid)
    }

    /// `vault.in_append_only_tree`.
    pub fn append_only(&self, path: &str) -> Result<bool, Reason> {
        fold::casefold(path).ok_or(Reason::NameUnresolved)?;
        Ok(!self.reader.state.loose_rule().authored(path))
    }

    /// The derived rows are those of this parser and of every saved page.
    pub fn derived(&self) -> Result<(), Reason> {
        self.reader.parser_current()?;
        let waits = self.reader.conn.prepare_cached("SELECT 1 FROM store_derivation_queue LIMIT 1");
        match waits.and_then(|mut waits| waits.exists([])).map_err(self.reader.fail(Reason::DerivationBehind))? {
            true => Err(Reason::DerivationBehind),
            false => Ok(()),
        }
    }

    /// Whether a row of a collection left this path (`aliases.retired_spellings`).
    pub fn retired(&self, key: &str) -> Result<bool, Reason> {
        let joined = format!("{}{key}", self.prefix());
        self.reader
            .conn
            .prepare_cached("SELECT 1 FROM items WHERE view_path IN (?1, ?2, ?1 || '.md', ?2 || '.md') LIMIT 1")
            .and_then(|mut rows| rows.exists([key, &joined]))
            .map_err(self.reader.fail(Reason::StoreError))
    }

    /// The live pages that left a path, as the link writes it or below the managed root (`vault._prior_path_claimants`).
    pub fn left(&self, key: &str) -> Result<Vec<String>, Reason> {
        for key in [key.to_owned(), format!("{}{key}", self.prefix())] {
            let mut live = self.claims("prior_path", &key)?;
            let names = self.names()?;
            live.retain(|path| names.iter().any(|name| name.path == *path));
            if !live.is_empty() {
                return Ok(live);
            }
        }
        Ok(Vec::new())
    }

    /// The pages that say they once had this path without its ending (`prior_path`) or this file name (`prior_stem`).
    pub fn claims(&self, column: &str, key: &str) -> Result<Vec<String>, Reason> {
        // A store that an older build set up has no such table yet, and Python then finds no claim.
        if !self.reader.has_table("prior_paths")? {
            return Ok(Vec::new());
        }
        let rule = match column {
            "prior_path" => "prior_path IN (?1, ?1 || '.md') AND NOT (prior_path = ?1 AND substr(?1, -3) = '.md')",
            _ => "prior_stem = ?1",
        };
        self.reader
            .conn
            .prepare_cached(&format!("SELECT DISTINCT path FROM prior_paths WHERE {rule} ORDER BY path"))
            .and_then(|mut rows| rows.query_map([key], |row| row.get(0))?.collect())
            .map_err(self.reader.fail(Reason::StoreError))
    }

    /// Whether one of these pages has an identity (`PriorClaims.has_identity`).
    pub fn identified(&self, paths: &[&str]) -> Result<bool, Reason> {
        for path in paths {
            let valid = self
                .reader
                .conn
                .prepare_cached("SELECT 1 FROM identities WHERE path = ? AND status = 'valid'")
                .and_then(|mut row| row.exists([path]))
                .map_err(self.reader.fail(Reason::StoreError))?;
            if valid {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// `reserved_paths.classify_logical(path).blocked`.
    pub fn reserved(&self, path: &str) -> Result<bool, Reason> {
        // The managed folder itself is none.
        if !path.is_empty() && self.prefix().strip_suffix('/') == Some(path) {
            return Ok(false);
        }
        self.common.walk.blocked(self.below(path), &self.patterns)
    }

    /// Whether the store owns a Markdown file at this path (`ownership.classify`).
    pub fn owned(&self, path: &str) -> Result<bool, Reason> {
        let Some(below) = self.managed(path) else { return Ok(false) };
        if below.split('/').any(|part| part.starts_with('.')) {
            return Ok(false);
        }
        read::layered(path, self.reader.state).map(|layered| !layered).ok_or(Reason::NameUnresolved)
    }

    /// The files that the store does not own, by one walk of the disk (`find_corpus.walk_tree`): a folder is entered where
    /// it stands in the listing.
    fn beside(&self, held: &mut Held) -> Result<(), Reason> {
        let list = |folder: &str| -> Result<std::fs::ReadDir, Reason> {
            self.root.list(if folder.is_empty() { "." } else { folder }).map_err(|_| Reason::VaultLayout)
        };
        let mut open = vec![(String::new(), Taken { page: self.prefix().is_empty(), name: self.asks.names }, list("")?)];
        while let Some((folder, inside, entries)) = open.last_mut() {
            self.live()?;
            let Some(entry) = entries.next() else {
                open.pop();
                continue;
            };
            let entry = entry.map_err(|_| Reason::VaultLayout)?;
            let name = entry.file_name().into_string().map_err(|_| Reason::NameUnresolved)?;
            let path = format!("{folder}{name}");
            // The managed folder starts the walk of the pages.
            let anchor = format!("{path}/") == self.prefix();
            let managed = self.managed(&path).is_some();
            let as_page = Taken { page: inside.page && managed, name: inside.name };
            let as_folder = Taken {
                page: anchor || (inside.page && managed && self.entered(&name)),
                name: inside.name && !self.skipped_scan(&name) && !self.staged(&path),
            };
            let page = markdown(&name) && as_page.any();
            if page && self.owned(&path)? {
                continue;
            }
            if !page && !as_folder.any() {
                continue;
            }
            let found = match entry.metadata() {
                Ok(found) => found,
                Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
                Err(_) => return Err(Reason::VaultLayout),
            };
            if found.is_dir() && as_folder.any() {
                if anchor || !self.reserved(&path)? {
                    let entries = list(&path)?;
                    open.push((format!("{path}/"), as_folder, entries));
                }
            } else if page && found.is_file() && found.nlink() == 1 && !self.reserved(&path)? {
                self.add(held, path, 0, None, as_page)?;
            }
        }
        Ok(())
    }

    /// Reads one page for the walks that take it. `bytes` is None for a file.
    pub fn add(&self, held: &mut Held, path: String, revision: i64, bytes: Option<Vec<u8>>, mut taken: Taken) -> Result<(), Reason> {
        if self.captured && taken.page && !self.append_only(&path)? {
            taken.page = false;
            if !taken.any() {
                return Ok(());
            }
        }
        if taken.page {
            self.place(&path)?;
        }
        // Python reads the front matter once with every carriage return as a line end and once without.
        // The title of any other name is that of its whole text.
        let shown = |bytes: &[u8]| {
            loose::title_of_bytes(&path, bytes, &|| !self.control.late()).map(|title| match title {
                loose::Title::None => Title::None,
                loose::Title::Key(key) => Title::Key(key),
                loose::Title::Unread => Title::Unsure(String::from_utf8_lossy(bytes).into_owned()),
            })
        };
        let mut other = Title::None;
        let (text, odd) = match bytes {
            Some(bytes) => {
                if !taken.page || self.part(&path) {
                    other = shown(&bytes)?;
                }
                let odd = lone_return(&bytes);
                (Text::of(bytes, revision), odd)
            }
            None => {
                let text = self.loader.file(&path)?;
                if text.is_some() && (!taken.page || self.part(&path)) {
                    other = shown(&self.bytes(&path)?)?;
                }
                let odd = text.as_ref().is_some_and(|text| text.front.is_some()) && lone_return(&self.bytes(&path)?);
                (text, odd)
            }
        };
        let Some(text) = text else {
            // A file that is no text keeps its name.
            if taken.name {
                held.names.push(Name { path, title: Title::None, shown: Title::None });
            }
            return Ok(());
        };
        let front = match &text.front {
            None => Ok(Header::default()),
            Some(front) => header::read(front, &|| self.control.stop_reason().is_none()),
        };
        self.live()?;
        if taken.name {
            let title = match (&front, odd) {
                // A header with a fault gives Python other titles in other readers.
                (Ok(Header { front, problem: None, .. }), false) => match front.get("title") {
                    Some(Y::Str(title)) if !read::py_strip(title).is_empty() => {
                        fold::title_key(title).map_or_else(|| Title::Unsure(whole(&text)), Title::Key)
                    }
                    _ => Title::None,
                },
                _ => Title::Unsure(whole(&text)),
            };
            held.names.push(Name { path: path.clone(), title, shown: other });
        }
        if taken.page {
            let Header { front, problem, .. } = front?;
            if problem.is_some() && !self.asks.faults {
                return Err(Reason::PageUnported);
            }
            if self.common.corpus.withheld.iter().any(|key| front.get(key).is_some()) {
                return Err(Reason::PageUnported);
            }
            // A page that holds a further part of a Source's text is no page of its own.
            if front.get("part_of").is_some() && self.part(&path) {
                held.parted = true;
                return Ok(());
            }
            let title = self.title(&path, &front, &text.body)?;
            if odd {
                held.odd.insert(path.clone());
            }
            if revision == 0 {
                held.headers.insert(path.clone(), text.front);
            }
            held.places.insert(path.clone(), held.pages.len());
            held.pages.push(Page { path, front, body: text.body, title, revision });
        }
        Ok(())
    }

    /// Refuses a page whose place alone makes Python ask further whether it may be read (`egress.content_permits`).
    fn place(&self, path: &str) -> Result<(), Reason> {
        let rules = &self.common.corpus;
        for part in path.split('/') {
            let key = fold::label_key(part).ok_or(Reason::NameUnresolved)?;
            let encoded = part.as_bytes().windows(3).any(|at| at[0] == b'%' && at[1..].iter().all(u8::is_ascii_hexdigit));
            if encoded || key.starts_with(&self.reader.state.sources.protected_prefix) || key.ends_with(&rules.payload) {
                return Err(Reason::NameUnresolved);
            }
        }
        let top = path.split('/').next().unwrap_or_default();
        if !rules.former.is_empty() && fold::name_key(top).as_ref() == Some(&rules.former) {
            return Err(Reason::VaultLayout);
        }
        Ok(())
    }

    /// The bytes of a file of the vault.
    pub fn bytes(&self, path: &str) -> Result<Vec<u8>, Reason> {
        let mut bytes = Vec::new();
        let file = self.root.file(path, libc::O_NONBLOCK).map_err(|_| Reason::PageUnported)?;
        io::BufReader::new(file).read_to_end(&mut bytes).map_err(|_| Reason::PageUnported)?;
        Ok(bytes)
    }

    /// `extraction_parts.source_page_for`: whether the path is that of a part.
    fn part(&self, path: &str) -> bool {
        let sources = &self.reader.state.sources;
        let mut names = path.rsplit('/');
        let (leaf, folder) = (names.next().unwrap_or_default(), names.next().unwrap_or_default());
        let Some(stem) = folder.strip_suffix(sources.parts.as_str()) else { return false };
        leaf.starts_with(&self.common.corpus.part_prefix)
            && leaf.ends_with(".md")
            && (crate::silence::marked(stem, &sources.protected_prefix) || stem.starts_with('.'))
    }

    /// `vault.resolve_display_title` of the page less the comments that say where its text came from.
    fn title(&self, path: &str, front: &Y, body: &str) -> Result<String, Reason> {
        let declared = match front.get("title") {
            None | Some(Y::Null) => String::new(),
            Some(value) => written(value).ok_or(Reason::PageUnported)?,
        };
        let declared = read::py_strip(&declared);
        if !declared.is_empty() {
            return match shown::origins(declared).is_empty() {
                true => Ok(declared.to_owned()),
                false => Err(Reason::PageUnported),
            };
        }
        let name = match skill::is_file(path) {
            false => None,
            // A skill in the captured text is none.
            true if !self.reader.state.loose_rule().authored(path) => return Err(Reason::PageUnported),
            true => skill::name(front)?,
        };
        if name.is_none() && !shown::origins(body).is_empty() {
            return Err(Reason::PageUnported);
        }
        read::display_title(path, name.as_deref(), None, body)
    }

    /// `reserved_paths.ordinary_file_exists`: whether a link to this path of the vault names a file that is no page.
    pub fn attached(&self, path: &str) -> Result<bool, Reason> {
        let path = parts(path).join("/");
        if path.is_empty() || path.contains('\0') || self.reserved(&path)? {
            return Ok(false);
        }
        // Python opens some of these files by the NFKC form of the name.
        if fold::nfkc(&path).as_ref() != Some(&path) {
            return Err(Reason::NameUnresolved);
        }
        Ok(self.entry(&path)? == Entry::File)
    }

    /// What stands at a path of the disk. A link, a mount or a second hard link on the way hands the call back.
    pub fn entry(&self, path: &str) -> Result<Entry, Reason> {
        match self.root.look(path) {
            Ok(found) if found.is_dir() => Ok(Entry::Folder),
            Ok(found) if found.is_file() && found.nlink() == 1 => Ok(Entry::File),
            Ok(_) => Err(Reason::VaultLayout),
            Err(error) => match error.raw_os_error() {
                Some(libc::ENOENT | libc::ENOTDIR | libc::ENAMETOOLONG) => Ok(Entry::Nothing),
                _ => Err(Reason::VaultLayout),
            },
        }
    }

    /// `audit._has_non_markdown_collision` for one of its two places: whether a file beside the page that the link means
    /// has the page's name and another ending.
    pub fn collides(&self, path: &str) -> Result<bool, Reason> {
        let named = parts(path);
        let Some((name, folder)) = named.split_last() else { return Ok(false) };
        let folder = folder.join("/");
        if folder.contains('\0') || (!folder.is_empty() && self.reserved(&folder)?) {
            return Ok(false);
        }
        if !self.listed.borrow().contains_key(&folder) {
            let found = self.siblings(&folder)?;
            self.listed.borrow_mut().insert(folder.clone(), found);
        }
        let listed = self.listed.borrow();
        for sibling in &listed[&folder] {
            let (stem, suffix) = split_suffix(sibling);
            if stem != *name || suffix.eq_ignore_ascii_case(".md") {
                continue;
            }
            let path = if folder.is_empty() { sibling.clone() } else { format!("{folder}/{sibling}") };
            if self.reserved(&path)? {
                continue;
            }
            if self.common.corpus.overlay == self.below(&path).split('/').next().unwrap_or_default() {
                // The store holds each file of this folder, and a file that it does not hold is only a stray.
                return if self.reader.stored(&path)? { Ok(true) } else { Err(Reason::NameUnresolved) };
            }
            if self.entry(&path)? != Entry::File {
                continue;
            }
            // Python lists nothing in a folder with an entry that it cannot open.
            self.openable(&folder, &listed[&folder])?;
            return Ok(true);
        }
        Ok(false)
    }

    fn siblings(&self, folder: &str) -> Result<Vec<String>, Reason> {
        let mut names = Vec::new();
        if self.common.corpus.overlay == self.below(folder).split('/').next().unwrap_or_default() {
            // One that was just saved may have no file yet.
            let below = format!("{folder}/");
            let failed = || self.reader.fail(Reason::StoreError);
            let mut held = self
                .reader
                .conn
                .prepare_cached("SELECT path FROM store_pages WHERE path >= ?1 AND path < ?1 || char(1114111)")
                .map_err(failed())?;
            let held = held.query_map([&below], |row| row.get::<_, String>(0)).and_then(Iterator::collect::<Result<Vec<_>, _>>);
            let held = held.map_err(failed())?;
            names.extend(held.iter().filter_map(|path| path.strip_prefix(&below)).filter(|name| !name.contains('/')).map(str::to_owned));
        }
        if !folder.is_empty() && self.entry(folder)? != Entry::Folder {
            return Ok(names);
        }
        let entries = self.root.list(if folder.is_empty() { "." } else { folder }).map_err(|_| Reason::VaultLayout)?;
        for entry in entries {
            let entry = entry.map_err(|_| Reason::VaultLayout)?;
            names.push(entry.file_name().into_string().map_err(|_| Reason::NameUnresolved)?);
        }
        Ok(names)
    }

    /// The names in a folder of the disk, none for one that is not there.
    pub fn names_in(&self, folder: &str) -> Result<Vec<String>, Reason> {
        match self.entry(folder)? {
            Entry::Folder => {}
            Entry::Nothing => return Ok(Vec::new()),
            Entry::File => return Err(Reason::VaultLayout),
        }
        let entries = self.root.list(folder).map_err(|_| Reason::VaultLayout)?;
        let name = |entry: std::io::Result<std::fs::DirEntry>| {
            entry.map_err(|_| Reason::VaultLayout)?.file_name().into_string().map_err(|_| Reason::NameUnresolved)
        };
        entries.map(name).collect()
    }

    /// The size of a file of the disk.
    pub fn size(&self, path: &str) -> Result<u64, Reason> {
        self.root.look(path).map(|found| found.len()).map_err(|_| Reason::VaultLayout)
    }

    fn openable(&self, folder: &str, names: &[String]) -> Result<(), Reason> {
        for name in names {
            self.live()?;
            let path = if folder.is_empty() { name.clone() } else { format!("{folder}/{name}") };
            let flags = match self.root.look(&path) {
                Ok(found) if found.is_symlink() => continue,
                Ok(found) if found.is_dir() => libc::O_DIRECTORY,
                Ok(found) if found.is_file() => libc::O_NONBLOCK,
                _ => return Err(Reason::VaultLayout),
            };
            self.root.file(&path, flags).map_err(|_| Reason::VaultLayout)?;
        }
        Ok(())
    }
}

/// The text of a page that `loose::may_hold` looks for a title in.
fn whole(text: &Text) -> String {
    format!("---\n{}\n---\n", text.front.as_deref().unwrap_or_default())
}

/// Whether a carriage return stands alone.
fn lone_return(bytes: &[u8]) -> bool {
    bytes.iter().enumerate().any(|(at, byte)| *byte == b'\r' && bytes.get(at + 1) != Some(&b'\n'))
}

/// `vault.is_markdown_name`, and no conflict copy.
fn markdown(name: &str) -> bool {
    let end = name.len().saturating_sub(3);
    end > 0 && name.get(end..).is_some_and(|end| end.eq_ignore_ascii_case(".md")) && !name.contains(".sync-conflict-")
}

/// `str()` of a front matter value, for those whose text this port knows.
pub fn written(value: &Y) -> Option<String> {
    match value {
        Y::Null => Some("None".to_owned()),
        Y::Bool(value) => Some(if *value { "True" } else { "False" }.to_owned()),
        Y::Int(value) => Some(value.to_string()),
        Y::Float(value) => Some(crate::json::float_repr(*value)),
        Y::Str(text) => Some(text.clone()),
        Y::Time(text) => Some(spaced(text)),
        Y::Seq(_) | Y::Map(_) => None,
    }
}

/// `isoformat(" ")` of a time that `yaml` keeps as pydantic writes it.
pub fn spaced(time: &str) -> String {
    let time = time.replacen('T', " ", 1);
    time.strip_suffix('Z').map(|bare| format!("{bare}+00:00")).unwrap_or(time)
}

/// The names of a path as `pathlib` keeps them.
fn parts(path: &str) -> Vec<&str> {
    path.split('/').filter(|part| !part.is_empty() && *part != ".").collect()
}

/// `PurePath.stem` and `PurePath.suffix` of one name.
pub fn split_suffix(name: &str) -> (&str, &str) {
    match name.rfind('.') {
        Some(at) if at > 0 && at + 1 < name.len() => name.split_at(at),
        _ => (name, ""),
    }
}

/// The last name of a path (`PurePath.name`).
pub fn leaf(path: &str) -> &str {
    parts(path).last().copied().unwrap_or_default()
}

/// Whether a file whose title this port does not read may have the title that `key` keys.
pub fn may_hold(key: &str, path: &str, text: &str) -> bool {
    loose::may_hold(key, path, text)
}
