//! The page that a link names (`vault._normalize_wikilink`), over one set of pages.

use std::cell::{OnceCell, RefCell};
use std::collections::{BTreeSet, HashMap};

use crate::audit::corpus::{self, Corpus, Title};
use crate::fold;
use crate::loose::{key_of, stem_of};
use crate::protocol::Reason;
use crate::shown::{self, without_suffix};

/// What a link names.
#[derive(Clone, Debug, PartialEq)]
pub enum Named {
    Nothing,
    One(String),
    /// Several pages have the name, so the link names none of them.
    Several(Vec<String>),
}

impl Named {
    fn of(paths: BTreeSet<String>) -> Named {
        let mut paths: Vec<String> = paths.into_iter().collect();
        match paths.len() {
            0 => Named::Nothing,
            1 => Named::One(paths.remove(0)),
            _ => Named::Several(paths),
        }
    }
}

type Listed<'a> = HashMap<String, Vec<&'a str>>;

pub struct Resolver<'a> {
    corpus: &'a Corpus<'a>,
    keys: HashMap<&'a str, Vec<&'a str>>,
    stems: HashMap<&'a str, Vec<&'a str>>,
    pub(in crate::audit) titles: Listed<'a>,
    /// The pages whose title this port does not read, each with a text that has it.
    pub(in crate::audit) unsure: Vec<(&'a str, &'a str)>,
    /// The pages by the last name of their path as Obsidian compares it.
    leaves: OnceCell<Listed<'a>>,
    met: RefCell<HashMap<String, Named>>,
}

impl<'a> Resolver<'a> {
    pub(in crate::audit) fn new(corpus: &'a Corpus<'a>) -> Resolver<'a> {
        Resolver {
            corpus,
            keys: HashMap::new(),
            stems: HashMap::new(),
            titles: HashMap::new(),
            unsure: Vec::new(),
            leaves: OnceCell::new(),
            met: RefCell::default(),
        }
    }

    /// The pages of the managed root alone (`WikilinkResolver.from_entries`).
    pub fn of_pages(corpus: &'a Corpus<'a>) -> Result<Resolver<'a>, Reason> {
        let mut resolver = Resolver::new(corpus);
        for page in corpus.pages()? {
            corpus.live()?;
            resolver.enter(&page.path, &page.title);
        }
        Ok(resolver)
    }

    /// Every page of the vault, as a writer's links read them (`find.writer_resolver_snapshot`).
    pub fn of_vault(corpus: &'a Corpus<'a>) -> Result<Resolver<'a>, Reason> {
        let mut resolver = Resolver::new(corpus);
        let titles: HashMap<&str, &str> =
            corpus.pages()?.iter().map(|page| (page.path.as_str(), page.title.as_str())).collect();
        for name in corpus.names()? {
            corpus.live()?;
            match (titles.get(name.path.as_str()), &name.shown) {
                (Some(title), _) => resolver.enter(&name.path, title),
                (None, shown) => {
                    resolver.file(&name.path);
                    match shown {
                        Title::None => {}
                        Title::Key(key) => resolver.titles.entry(key.clone()).or_default().push(&name.path),
                        Title::Unsure(text) => resolver.unsure.push((&name.path, text)),
                    }
                }
            }
        }
        Ok(resolver)
    }

    pub(in crate::audit) fn file(&mut self, path: &'a str) {
        self.keys.entry(key_of(path)).or_default().push(path);
        self.stems.entry(stem_of(path)).or_default().push(path);
    }

    pub(in crate::audit) fn enter(&mut self, path: &'a str, title: &'a str) {
        self.file(path);
        match fold::title_key(title) {
            None => self.unsure.push((path, title)),
            Some(key) if key.is_empty() => {}
            Some(key) => self.titles.entry(key).or_default().push(path),
        }
    }

    /// The page that a target names: a link's text, with or without its brackets, its label and its anchor.
    pub fn target(&self, target: &str) -> Result<Named, Reason> {
        self.key(&shown::page_key(target).0)
    }

    /// The page that a page key names.
    pub fn key(&self, key: &str) -> Result<Named, Reason> {
        if key.is_empty() {
            return Ok(Named::Nothing);
        }
        if let Some(named) = self.met.borrow().get(key) {
            return Ok(named.clone());
        }
        self.corpus.live()?;
        let named = self.found(key)?;
        self.met.borrow_mut().insert(key.to_owned(), named.clone());
        Ok(named)
    }

    fn found(&self, key: &str) -> Result<Named, Reason> {
        let owned = |paths: &[&str]| paths.iter().map(|path| (*path).to_owned()).collect::<BTreeSet<String>>();
        let managed = format!("{}{key}", self.corpus.prefix());
        // The rows of moved pages are those of the last derivation.
        self.corpus.derived()?;
        for place in [key, managed.as_str()] {
            let Some(held) = self.keys.get(place) else { continue };
            // A page with an identity keeps its path. One without gives way to a page that left the path.
            let mut left = self.claiming("prior_path", place)?;
            left.retain(|path| !held.contains(&path.as_str()));
            if !left.is_empty() && !self.corpus.identified(held)? {
                return Ok(Named::of(left));
            }
            return Ok(Named::of(owned(held)));
        }
        let slashed = key.contains('/');
        if slashed {
            for place in [key, managed.as_str()] {
                let left = self.claiming("prior_path", place)?;
                if !left.is_empty() {
                    return Ok(Named::of(left));
                }
            }
            // Python reads the collection to say whether its row still holds the name.
            if self.corpus.retired(key)? {
                return Err(Reason::PageUnported);
            }
        } else if let Some(filed) = self.stems.get(key) {
            return Ok(Named::of(owned(filed)));
        }
        let title = fold::title_key(key).ok_or(Reason::NameUnresolved)?;
        if self.unsure.iter().any(|(path, text)| corpus::may_hold(&title, path, text)) {
            return Err(Reason::PageUnported);
        }
        if let Some(titled) = self.titles.get(&title) {
            return Ok(Named::of(owned(titled)));
        }
        if !slashed {
            let left = self.claiming("prior_stem", key)?;
            if !left.is_empty() {
                return Ok(Named::of(left));
            }
        }
        // Obsidian's rule names one file or none.
        Ok(match Named::of(self.near(key)?) {
            Named::Several(_) => Named::Nothing,
            named => named,
        })
    }

    /// The pages of this set that once had this path or this file name (`vault._live_claimants`).
    fn claiming(&self, column: &str, key: &str) -> Result<BTreeSet<String>, Reason> {
        let mut paths = self.corpus.claims(column, key)?;
        paths.retain(|path| self.keys.get(key_of(path)).is_some_and(|held| held.contains(&path.as_str())));
        Ok(paths.into_iter().collect())
    }

    /// `obsidian_links.IndexResolver.resolve`: the file at this path, else each file whose path ends with it, however
    /// their case is written.
    fn near(&self, key: &str) -> Result<BTreeSet<String>, Reason> {
        let fold = |text: &str| fold::name_key(text).ok_or(Reason::NameUnresolved);
        let wanted = fold(without_suffix(key))?;
        if wanted.is_empty() {
            return Ok(BTreeSet::new());
        }
        if self.leaves.get().is_none() {
            let mut leaves = Listed::new();
            for path in self.keys.values().flatten() {
                // Obsidian lists no file below a folder whose name starts with a dot.
                if !path.split('/').any(|part| part.starts_with('.')) {
                    leaves.entry(fold(corpus::leaf(without_suffix(path)))?).or_default().push(path);
                }
            }
            let _ = self.leaves.set(leaves);
        }
        let leaf = wanted.rsplit('/').next().unwrap_or_default();
        let (mut exact, mut tails) = (BTreeSet::new(), BTreeSet::new());
        for path in self.leaves.get().and_then(|leaves| leaves.get(leaf)).into_iter().flatten() {
            let place = fold(without_suffix(path))?;
            if place == wanted {
                exact.insert((*path).to_owned());
            } else if place.strip_suffix(wanted.as_str()).is_some_and(|rest| rest.ends_with('/')) {
                tails.insert((*path).to_owned());
            }
        }
        Ok(if exact.is_empty() { tails } else { exact })
    }
}

/// The path that Python writes for a page that a link names: its key with one `.md`, less all after a `#`.
pub fn spelled(path: &str) -> String {
    format!("{}.md", key_of(path).split('#').next().unwrap_or_default())
}
