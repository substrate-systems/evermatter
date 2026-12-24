//! The pages that an audit reads (`audit._parse_all`).

use std::cell::{OnceCell, RefCell};
use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use serde::Deserialize;

use crate::fold;
use crate::protocol::Reason;
use crate::read::{self, Reader};
use crate::review::page::{Loader, Text, Walk};
use crate::shown;
use crate::skill;
use crate::store::{Control, Window};
use crate::units::python_str;
use crate::yaml::{self, Y};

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
}

pub struct Page {
    pub path: String,
    pub front: Y,
    pub body: String,
    /// No check here reads it.
    #[allow(dead_code)]
    pub title: String,
    pub revision: i64,
}

impl Page {
    /// `audit._page_signal_version`.
    pub fn signal_version(&self) -> String {
        dump::short(&format!("{}\n{}", dump::dump(&self.front), self.body))
    }
}

pub struct Corpus<'a> {
    pub reader: &'a Reader<'a>,
    pub loader: &'a Loader<'a>,
    pub control: &'a Control,
    /// The further files of the request, which `serve` opened before the checks began.
    pub window: &'a Window,
    /// Pages that the reply counts or names outside its findings. Each gets a record.
    pub counted: RefCell<Vec<String>>,
    walk: &'a Walk,
    rules: &'a Rules,
    read: OnceCell<Vec<Page>>,
}

impl<'a> Corpus<'a> {
    pub fn new(
        reader: &'a Reader<'a>, loader: &'a Loader<'a>, window: &'a Window, common: &'a Common,
    ) -> Corpus<'a> {
        Corpus {
            reader,
            loader,
            control: reader.control,
            window,
            counted: RefCell::default(),
            walk: &common.walk,
            rules: &common.corpus,
            read: OnceCell::new(),
        }
    }

    /// Each page of the store by its path, then each page that only the disk has. A replaced Source is among them, and a
    /// page that holds a part of a Source's text is not.
    pub fn pages(&self) -> Result<&[Page], Reason> {
        if let Some(pages) = self.read.get() {
            return Ok(pages);
        }
        let mut pages = Vec::new();
        for (path, text) in self.stored()?.into_iter().chain(self.loose()?) {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            pages.extend(self.page(path, text)?);
        }
        Ok(self.read.get_or_init(|| pages))
    }

    fn stored(&self) -> Result<Vec<(String, Text)>, Reason> {
        let failed = self.reader.fail(Reason::StoreError);
        let patterns = self.walk.patterns()?;
        let prefix = &self.reader.state.vault.managed_prefix;
        let mut statement = self
            .reader
            .conn
            .prepare_cached("SELECT path, body, revision FROM store_pages ORDER BY path")
            .map_err(&failed)?;
        let mut rows = statement.query([]).map_err(&failed)?;
        let mut pages = Vec::new();
        while let Some(row) = rows.next().map_err(&failed)? {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            let path: String = row.get(0).map_err(&failed)?;
            let Some(below) = path.strip_prefix(prefix.as_str()) else { continue };
            let (folders, name) = below.rsplit_once('/').map_or((None, below), |(folders, name)| (Some(folders), name));
            let outside = prefix.is_empty() && self.outside(below.split('/').next().unwrap_or_default());
            let entered = folders.is_none_or(|folders| folders.split('/').all(|folder| self.enters(folder)));
            if outside || !entered || !markdown(name) || self.walk.blocked(below, &patterns)? {
                continue;
            }
            // Python leaves out a page that is no text.
            if let Some(text) = Text::of(row.get(1).map_err(&failed)?, row.get(2).map_err(&failed)?) {
                pages.push((path, text));
            }
        }
        Ok(pages)
    }

    /// The pages that the walk finds on the disk and the store does not own, by path.
    fn loose(&self) -> Result<BTreeMap<String, Text>, Reason> {
        let vault = &self.reader.state.vault;
        let patterns = self.walk.patterns()?;
        let mut pages = BTreeMap::new();
        let mut folders = vec![String::new()];
        while let Some(folder) = folders.pop() {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            for entry in fs::read_dir(Path::new(&vault.managed).join(&folder)).map_err(|_| Reason::VaultLayout)? {
                let entry = entry.map_err(|_| Reason::VaultLayout)?;
                let name = entry.file_name().into_string().map_err(|_| Reason::NameUnresolved)?;
                if folder.is_empty() && vault.managed_prefix.is_empty() && self.outside(&name) {
                    continue;
                }
                let below = format!("{folder}{name}");
                let path = format!("{}{below}", vault.managed_prefix);
                let as_page = markdown(&name) && !self.loader.owned(&below, &path)?;
                let as_folder = self.enters(&name);
                if !as_page && !as_folder {
                    continue;
                }
                let found = match entry.metadata() {
                    Ok(found) => found,
                    Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
                    Err(_) => return Err(Reason::VaultLayout),
                };
                let page = as_page && found.is_file() && found.nlink() == 1;
                if !(page || as_folder && found.is_dir()) || self.walk.blocked(&below, &patterns)? {
                    continue;
                }
                if !page {
                    folders.push(format!("{below}/"));
                } else if let Some(text) = self.loader.file(&path)? {
                    pages.insert(path, text);
                }
            }
        }
        Ok(pages)
    }

    /// `kbdir.outside_managed_root`, of a vault without a managed folder. One that lists further names is not served.
    fn outside(&self, name: &str) -> bool {
        name.starts_with('.') || name == self.walk.staging
    }

    fn enters(&self, folder: &str) -> bool {
        let walk = self.walk;
        !walk.skipped.iter().any(|name| name == folder)
            && !walk.skipped_prefixes.iter().any(|prefix| folder.starts_with(prefix.as_str()))
    }

    /// The page that Python parses from this text, or None for a part of a Source.
    fn page(&self, path: String, text: Text) -> Result<Option<Page>, Reason> {
        self.plain(&path)?;
        let front = self.front(text.front.as_deref())?;
        if self.rules.withheld.iter().any(|key| front.get(key).is_some()) {
            return Err(Reason::PageUnported);
        }
        if front.get("part_of").is_some() && self.part(&path)? {
            return Ok(None);
        }
        let title = title(&path, &front, &text.body)?;
        Ok(Some(Page { path, front, body: text.body, title, revision: text.revision }))
    }

    /// Refuses a page whose place alone makes Python ask further whether it may be read (`egress.content_permits`).
    fn plain(&self, path: &str) -> Result<(), Reason> {
        for part in path.split('/') {
            let key = fold::label_key(part).ok_or(Reason::NameUnresolved)?;
            let encoded = part.as_bytes().windows(3).any(|at| at[0] == b'%' && at[1..].iter().all(u8::is_ascii_hexdigit));
            if encoded || key.starts_with(&self.reader.state.sources.protected_prefix) || key.ends_with(&self.rules.payload) {
                return Err(Reason::NameUnresolved);
            }
        }
        let top = path.split('/').next().unwrap_or_default();
        if !self.rules.former.is_empty() && fold::name_key(top).as_ref() == Some(&self.rules.former) {
            return Err(Reason::VaultLayout);
        }
        Ok(())
    }

    fn front(&self, header: Option<&str>) -> Result<Y, Reason> {
        let header = header.unwrap_or_default();
        // The reader of a mapping refuses a header without one, which Python reads as an empty mapping.
        let bare = |line: &str| line.trim_matches(' ').is_empty() || line.starts_with('#');
        if header.split('\n').all(bare) && header.chars().all(|c| c == '\n' || (' '..='~').contains(&c)) {
            return Ok(Y::Map(Vec::new()));
        }
        let live = || self.control.stop_reason().is_none();
        yaml::parse_while(header, &live).map_err(|error| {
            if error == yaml::STOPPED { self.control.stop_reason().unwrap_or(Reason::Deadline) } else { Reason::PageUnported }
        })
    }

    /// Whether the path is that of a part (`extraction_parts.source_page_for`).
    fn part(&self, path: &str) -> Result<bool, Reason> {
        let mut names = path.rsplit('/');
        let (name, folder) = (names.next().unwrap_or_default(), names.next().unwrap_or_default());
        let Some(stem) = folder.strip_suffix(self.reader.state.sources.parts.as_str()) else { return Ok(false) };
        Ok(name.starts_with(&self.rules.part_prefix) && name.ends_with(".md") && stem.starts_with('.'))
    }
}

/// A Markdown file that is no conflict copy (`find_corpus.walk_name_admits`).
fn markdown(name: &str) -> bool {
    name.len() > 3 && name.to_ascii_lowercase().ends_with(".md") && !name.contains(".sync-conflict-")
}

/// The title that `find_corpus.parse_page` gives. Python takes the marks of an origin out of the words first.
fn title(path: &str, front: &Y, body: &str) -> Result<String, Reason> {
    let marked = |text: &str| !shown::origins(text).is_empty();
    let written = front.get("title").map(python_str).transpose()?.flatten();
    if let Some(title) = written.map(|title| read::py_strip(&title).to_owned()).filter(|title| !title.is_empty()) {
        return if marked(&title) { Err(Reason::PageUnported) } else { Ok(title) };
    }
    let skill = if skill::is_file(path) { skill::name(front)? } else { None };
    if skill.is_none() && marked(body) {
        return Err(Reason::PageUnported);
    }
    read::display_title(path, skill.as_deref(), None, body)
}
