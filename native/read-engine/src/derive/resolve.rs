//! Which page a wikilink names (`vault._normalize_wikilink`), over the names of all pages.
//!
//! The names are an input that grows with the vault: a page that comes, goes or takes another title can change where
//! a link in any other page leads. The store holds them by index, so each look-up sees what its transaction sees.

use std::cell::{OnceCell, RefCell};
use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::{Arc, Mutex, PoisonError};

use rusqlite::{params, Connection, OptionalExtension, Statement};

use super::inputs::{is_markdown, Layout};
use super::unicode::{casefold, lower, nfc, nfkc, strip};
use super::{Derived, Refusal};

type Groups = HashMap<String, Vec<String>>;

/// One question about names that the store answers by an index: its first column, in order.
struct Lookup<'s>(RefCell<Statement<'s>>);

impl<'s> Lookup<'s> {
    fn new(store: &'s Connection, query: &str) -> rusqlite::Result<Lookup<'s>> {
        Ok(Lookup(RefCell::new(store.prepare(query)?)))
    }

    fn paths(&self, key: &str) -> Derived<Vec<String>> {
        let mut query = self.0.borrow_mut();
        let found = query.query_map([key], |row| row.get(0)).and_then(Iterator::collect);
        found.map_err(unanswered)
    }

    fn holds(&self, key: &str) -> Derived<bool> {
        self.0.borrow_mut().exists([key]).map_err(unanswered)
    }
}

fn unanswered(_: rusqlite::Error) -> Refusal {
    Refusal("the store does not answer for a name")
}

/// Every name that leads to a page, as Python's resolver holds them.
pub struct Names<'s> {
    store: &'s Connection,
    /// The pages by their key, the path without `.md`; by file name without `.md`, as written; by title.
    paths: Lookup<'s>,
    stems: Lookup<'s>,
    titles: Lookup<'s>,
    page: Lookup<'s>,
    /// The pages that left a path, by that path's key and by its file name.
    left: Lookup<'s>,
    left_stems: Lookup<'s>,
    /// Whether a page has a valid identity.
    identified: Lookup<'s>,
    /// The names of files that have no row.
    loose: Loose,
    listing: OnceCell<Arc<Listing>>,
    /// The first folders that hold a page, folded.
    folders: OnceCell<HashSet<String>>,
    /// The former paths of rows that a collection keeps without files.
    retired: OnceCell<HashSet<String>>,
}

#[derive(Default)]
struct Loose {
    paths: Groups,
    stems: Groups,
    titles: Groups,
    basenames: Groups,
    /// The folded first folders.
    folders: HashSet<String>,
}

/// The pages that an editor lists, by the folded name of their file. No index of the store has that form, so the
/// engine keeps the last listing and brings it forward by the catalogue's journal of the pages that changed.
#[derive(Clone, Default)]
struct Listing {
    /// The journal's last row, whose stamp is random: only a store with the same past holds it.
    mark: Option<(i64, Vec<u8>)>,
    basenames: Groups,
}

static LISTED: Mutex<Option<Arc<Listing>>> = Mutex::new(None);

impl Listing {
    fn of(store: &Connection) -> rusqlite::Result<Arc<Listing>> {
        let last = "SELECT seq, stamp FROM catalogue_changes ORDER BY seq DESC LIMIT 1";
        // A catalogue without a journal keeps no listing.
        let mark = store.query_row(last, [], |row| Ok((row.get(0)?, row.get(1)?))).ok();
        let held = LISTED.lock().unwrap_or_else(PoisonError::into_inner).take();
        let listing = match held.filter(|held| held.mark.is_some() && mark.is_some()) {
            Some(held) if held.mark == mark => held,
            Some(held) => match Listing::followed(Arc::unwrap_or_clone(held), store, mark.clone())? {
                Some(listing) => Arc::new(listing),
                None => Arc::new(Listing::read(store, mark)?),
            },
            None => Arc::new(Listing::read(store, mark)?),
        };
        // A mark of a transaction that is then rolled back is in no journal, so nobody goes on from it.
        *LISTED.lock().unwrap_or_else(PoisonError::into_inner) = Some(listing.clone());
        Ok(listing)
    }

    fn read(store: &Connection, mark: Option<(i64, Vec<u8>)>) -> rusqlite::Result<Listing> {
        let mut listing = Listing { mark, basenames: Groups::default() };
        let mut pages = store.prepare("SELECT path FROM pages WHERE in_vault = 1")?;
        let mut pages = pages.query([])?;
        while let Some(page) = pages.next()? {
            listing.add(page.get_ref(0)?.as_str()?);
        }
        Ok(listing)
    }

    /// The listing after the changes that the journal names. None when it no longer holds them all.
    fn followed(
        mut self, store: &Connection, mark: Option<(i64, Vec<u8>)>,
    ) -> rusqlite::Result<Option<Listing>> {
        let Some((seq, stamp)) = &self.mark else { return Ok(None) };
        let known = "SELECT 1 FROM catalogue_changes WHERE seq = ?1 AND stamp = ?2";
        if store.query_row(known, params![seq, stamp], |_| Ok(())).optional()?.is_none() {
            return Ok(None);
        }
        let mut changed = store.prepare(
            "SELECT DISTINCT c.path, EXISTS (SELECT 1 FROM pages p WHERE p.path = c.path AND p.in_vault = 1) \
             FROM catalogue_changes c WHERE c.seq > ?1",
        )?;
        let mut changed = changed.query([seq])?;
        while let Some(row) = changed.next()? {
            let path = row.get_ref(0)?.as_str()?;
            if let Some(group) = self.basenames.get_mut(&basename(path)) {
                group.retain(|known| known != path);
            }
            if row.get(1)? {
                self.add(path);
            }
        }
        Ok(Some(Listing { mark, basenames: self.basenames }))
    }

    fn add(&mut self, path: &str) {
        if is_listed(path) {
            self.basenames.entry(basename(path)).or_default().push(path.to_owned());
        }
    }
}

/// Whether an editor lists the file.
fn is_listed(path: &str) -> bool {
    is_markdown(path) && !path.split('/').any(|part| part.starts_with('.'))
}

/// `obsidian_links.link_form`: the shortest end of `path` that names none of `others`.
fn shortest<'a>(path: &str, others: impl Iterator<Item = &'a String>) -> String {
    let folded = |path: &str| format!("/{}", name_key(without_suffix(path)));
    let (own, named) = (folded(path), format!("/{}", basename(path)));
    let others = others.filter(|other| *other != path).map(|other| folded(other));
    let rivals: Vec<String> = others.filter(|other| other.ends_with(&named)).collect();
    // Without its last `.md`, a name that still ends so would name another file.
    let stem = without_suffix(path);
    let text = format!("/{}", if is_markdown(stem) { path } else { stem });
    let ends = |text: &str| text.rmatch_indices('/').map(|(at, _)| at).collect::<Vec<_>>();
    let mut tails = ends(&text).into_iter().zip(ends(&own));
    let unique = tails.find(|&(_, at)| !rivals.iter().any(|rival| rival.ends_with(&own[at..])));
    text[unique.map_or(0, |(at, _)| at) + 1..].to_owned()
}

/// The text of a link to the page at `path`, which a save is about to add (`indexes._landing_resolver`). `others`
/// are the files besides the pages with rows that Python counts. None while a page of the same name still waits for its
/// rows: it can be on its way in or out.
pub fn landing(store: &Connection, path: &str, others: &[String]) -> Derived<Option<String>> {
    let key = basename(path);
    let mut waiting = store.prepare("SELECT path FROM store_derivation_queue").map_err(unanswered)?;
    let waiting: Vec<String> =
        waiting.query_map([], |row| row.get(0)).and_then(Iterator::collect).map_err(unanswered)?;
    if waiting.iter().any(|page| page != path && basename(page) == key) {
        return Ok(None);
    }
    let listing = Listing::of(store).map_err(unanswered)?;
    Ok(Some(shortest(path, group(&listing.basenames, &key).iter().chain(others))))
}

fn basename(path: &str) -> String {
    name_key(last(without_suffix(path)))
}

/// Where a link leads: to a page, or to the best spelling of what no single page answers to.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Destination {
    /// A page's key, or the name as far as it can be spelled.
    pub key: String,
    pub is_page: bool,
}

/// What the names of all pages make of a target.
pub enum Found {
    /// The pages of the first step that finds any, in order, and that step as Python names it. Several of them leave
    /// the target open.
    Pages(&'static str, Vec<String>),
    /// No page answers. The best spelling of the name; empty for a target that names nothing.
    Nothing(String),
}

/// `wikilink_page_key(split_wikilink_target(...)[0])`.
fn page_key(target: &str) -> &str {
    let target = strip(target);
    let target = target.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).map_or(target, strip);
    let target = strip(target.split('|').next().unwrap_or(target));
    let page = target.split('#').next().unwrap_or(target).trim_end_matches(super::unicode::is_space);
    strip(page.strip_suffix(".md").unwrap_or(page)).trim_matches('/')
}

fn path_key(path: &str) -> &str {
    path.strip_suffix(".md").unwrap_or(path)
}

/// `vault.title_key`.
pub fn title_key(title: &str) -> String {
    lower(strip(&nfc(title)))
}

/// `held_fs.vault_name_key`.
pub fn name_key(name: &str) -> String {
    casefold(&nfc(name))
}

fn last(path: &str) -> &str {
    path.rsplit('/').next().unwrap_or(path)
}

/// `obsidian_links.without_suffix`.
pub fn without_suffix(path: &str) -> &str {
    if is_markdown(path) {
        &path[..path.len() - 3]
    } else {
        path
    }
}

fn add(groups: &mut Groups, key: &str, path: &str) {
    let group = groups.entry(key.to_owned()).or_default();
    if !group.iter().any(|known| known == path) {
        group.push(path.to_owned());
    }
}

fn group<'n>(groups: &'n Groups, key: &str) -> &'n [String] {
    groups.get(key).map_or(&[], Vec::as_slice)
}

/// The first page at or after a path. The `+` keeps an index that starts with `in_vault` out of it: each look-up would
/// read and sort every page.
const NEXT_PAGE: &str = "SELECT path FROM pages WHERE path >= ?1 AND +in_vault = 1 ORDER BY path LIMIT 1";

/// The first folder of a path that the vault manages.
fn folder<'p>(path: &'p str, layout: &Layout) -> Option<&'p str> {
    Some(layout.split(path)?.split_once('/')?.0)
}

impl<'s> Names<'s> {
    pub fn over(store: &'s Connection) -> rusqlite::Result<Names<'s>> {
        let keyed = |column: &str| {
            let of = "SELECT k.path FROM wikilink_keys k CROSS JOIN pages p ON p.path = k.path AND p.in_vault = 1";
            Lookup::new(store, &format!("{of} WHERE k.{column} = ?1 ORDER BY k.path"))
        };
        Ok(Names {
            store,
            paths: keyed("path_key")?,
            stems: keyed("stem_key")?,
            titles: keyed("title_key")?,
            page: Lookup::new(store, "SELECT 1 FROM pages WHERE path = ?1 AND in_vault = 1")?,
            left: Lookup::new(
                store,
                "SELECT DISTINCT path FROM prior_paths \
                 WHERE prior_path = ?1 || '.md' OR prior_path = ?1 AND substr(?1, -3) <> '.md'",
            )?,
            left_stems: Lookup::new(store, "SELECT DISTINCT path FROM prior_paths WHERE prior_stem = ?1")?,
            identified: Lookup::new(store, "SELECT 1 FROM identities WHERE path = ?1 AND status = 'valid'")?,
            loose: Loose::default(),
            listing: OnceCell::new(),
            folders: OnceCell::new(),
            retired: OnceCell::new(),
        })
    }

    /// Name a file that has no row.
    pub fn add(&mut self, path: &str, title: &str, layout: &Layout) {
        let (key, loose) = (path_key(path), &mut self.loose);
        add(&mut loose.paths, key, path);
        add(&mut loose.stems, last(key), path);
        if !strip(title).is_empty() {
            add(&mut loose.titles, &title_key(title), path);
        }
        if is_listed(path) {
            add(&mut loose.basenames, &basename(path), path);
        }
        loose.folders.extend(folder(path, layout).map(|folder| casefold(&nfkc(folder))));
    }

    fn named(&self, lookup: &Lookup, loose: &Groups, key: &str) -> Derived<Vec<String>> {
        let mut found = lookup.paths(key)?;
        for path in group(loose, key) {
            if !found.contains(path) {
                found.push(path.clone());
            }
        }
        Ok(found)
    }

    fn pathed(&self, key: &str) -> Derived<Vec<String>> {
        self.named(&self.paths, &self.loose.paths, key)
    }

    /// The pages with this title.
    pub fn titled(&self, title: &str) -> Derived<Vec<String>> {
        self.named(&self.titles, &self.loose.titles, &title_key(title))
    }

    /// The pages whose file has this name, without `.md`.
    pub fn stemmed(&self, stem: &str) -> Derived<Vec<String>> {
        self.named(&self.stems, &self.loose.stems, stem)
    }

    /// The pages of `lookup` that are still there.
    fn live(&self, lookup: &Lookup, key: &str) -> Derived<Vec<String>> {
        let mut found = Vec::new();
        for path in lookup.paths(key)? {
            if self.page.holds(&path)? || group(&self.loose.paths, path_key(&path)).contains(&path) {
                found.push(path);
            }
        }
        Ok(found)
    }

    /// The files with this folded name that an editor lists.
    fn based(&self, key: &str) -> Derived<impl Iterator<Item = &String>> {
        if self.listing.get().is_none() {
            let _ = self.listing.set(Listing::of(self.store).map_err(unanswered)?);
        }
        let pages = self.listing.get().map_or(&[][..], |listing| group(&listing.basenames, key));
        Ok(pages.iter().chain(group(&self.loose.basenames, key)))
    }

    fn is_retired(&self, path: &str) -> Derived<bool> {
        if self.retired.get().is_none() {
            let read = || {
                let has_rows = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'item_rows'";
                if self.store.query_row(has_rows, [], |_| Ok(())).optional()?.is_none() {
                    return Ok(HashSet::new());
                }
                let mut rows = self.store.prepare("SELECT view_path FROM item_rows WHERE view_path IS NOT NULL")?;
                let rows = rows.query_map([], |row| row.get(0))?;
                rows.collect()
            };
            let _ = self.retired.set(read().map_err(unanswered)?);
        }
        Ok(self.retired.get().is_some_and(|retired| retired.contains(path)))
    }

    /// Whether a page stands in a first folder of this name, in any case.
    fn has_folder(&self, name: &str, layout: &Layout) -> Derived<bool> {
        let wanted = casefold(&nfkc(name));
        if self.loose.folders.contains(&wanted) {
            return Ok(true);
        }
        if self.folders.get().is_none() {
            let _ = self.folders.set(self.first_folders(layout).map_err(unanswered)?);
        }
        Ok(self.folders.get().is_some_and(|folders| folders.contains(&wanted)))
    }

    /// The first folders of the vault's pages, folded. It goes from folder to folder and does not read every page.
    fn first_folders(&self, layout: &Layout) -> rusqlite::Result<HashSet<String>> {
        let mut next = self.store.prepare(NEXT_PAGE)?;
        let prefix = layout.join("");
        let (mut from, mut found) = (prefix.clone(), HashSet::new());
        while let Some(path) = next.query_row([&from], |row| row.get::<_, String>(0)).optional()? {
            let Some(rest) = path.strip_prefix(&prefix) else { break };
            found.extend(folder(&path, layout).map(|folder| casefold(&nfkc(folder))));
            // `0` follows `/`, so this is past all that the folder holds.
            from = rest.split_once('/').map_or_else(|| format!("{path}\u{1}"), |(name, _)| format!("{prefix}{name}0"));
        }
        Ok(found)
    }

    /// `normalize_wikilink(target, strict=False)` of a target without a fragment. The key is empty for a target that
    /// names nothing.
    pub fn resolve(&self, target: &str, layout: &Layout) -> Derived<Destination> {
        let (key, is_page) = match self.find(target, layout)? {
            Found::Pages(_, paths) => match paths.as_slice() {
                [path] => (path_key(path).to_owned(), true),
                _ => (page_key(target).to_owned(), false),
            },
            Found::Nothing(key) => (key, false),
        };
        Ok(Destination { key, is_page })
    }

    /// The one page that this name of a successor means (`_resolve_reference_wikilink_from_context` for a caller that
    /// names no retired path). It is a rule of its own: a file name and a title count alike, and a name with a folder
    /// is never taken for a whole path, but for a title and then for the end of a path.
    pub fn successor(&self, target: &str) -> Derived<Option<String>> {
        let cleaned = page_key(target);
        if cleaned.is_empty() {
            return Ok(None);
        }
        let mut found = self.titled(cleaned)?;
        if !cleaned.contains('/') {
            for path in self.stemmed(cleaned)? {
                if !found.contains(&path) {
                    found.push(path);
                }
            }
        }
        if found.is_empty() {
            found = self.listed(cleaned)?;
        }
        Ok(if found.len() == 1 { found.pop() } else { None })
    }

    /// The steps of `normalize_wikilink`, in order.
    pub fn find(&self, target: &str, layout: &Layout) -> Derived<Found> {
        let cleaned = page_key(target);
        fn found(step: &'static str, mut paths: Vec<String>) -> Derived<Found> {
            paths.sort_unstable();
            Ok(Found::Pages(step, paths))
        }
        let unresolved = |key: String| Ok(Found::Nothing(key));
        if cleaned.is_empty() {
            return unresolved(String::new());
        }
        let is_path = cleaned.contains('/');
        let managed = layout.join(cleaned);
        let keys = [cleaned, managed.as_str()];
        for key in keys {
            let held = self.pathed(key)?;
            if held.is_empty() {
                continue;
            }
            // A page without an identity does not keep a path from the page that left it.
            let mut is_kept = false;
            for path in &held {
                is_kept |= self.identified.holds(path)?;
            }
            if !is_kept {
                let mut claimed = self.live(&self.left, key)?;
                claimed.retain(|path| !held.contains(path));
                if !claimed.is_empty() {
                    return found("prior path", claimed);
                }
            }
            return found("path", held);
        }
        if !is_path {
            let filed = self.stemmed(cleaned)?;
            if !filed.is_empty() {
                return found("stem", filed);
            }
            let titled = self.titled(cleaned)?;
            if !titled.is_empty() {
                return found("title", titled);
            }
            let claimed = self.live(&self.left_stems, cleaned)?;
            if !claimed.is_empty() {
                return found("prior stem", claimed);
            }
        } else {
            for key in keys {
                let claimed = self.live(&self.left, key)?;
                if !claimed.is_empty() {
                    return found("prior path", claimed);
                }
            }
            for key in keys {
                if self.is_retired(&format!("{key}.md"))? {
                    return Err(Refusal("a link to a file that a collection has taken in"));
                }
            }
            let titled = self.titled(cleaned)?;
            if !titled.is_empty() {
                return found("title", titled);
            }
        }
        if let [path] = self.listed(cleaned)?.as_slice() {
            return found("obsidian rule", vec![path.clone()]);
        }
        let head = cleaned.split('/').next().unwrap_or(cleaned);
        if is_path && head.contains('\\') {
            return Err(Refusal("a backslash in a link's folder"));
        }
        if layout.split(cleaned).is_some() || !is_path || layout.is_curated(head) {
            return unresolved(cleaned.to_owned());
        }
        let is_folder = !head.is_empty() && self.has_folder(head, layout)?;
        unresolved(if is_folder { managed } else { cleaned.to_owned() })
    }

    /// `obsidian_links.IndexResolver.resolve`: the page at the path that the text writes, else every page whose path
    /// ends with the text at a folder boundary, in any case.
    fn listed(&self, cleaned: &str) -> Derived<Vec<String>> {
        let text = without_suffix(strip(cleaned));
        if text.is_empty() {
            return Ok(Vec::new());
        }
        let key = name_key(text);
        let paths: Vec<&String> = self.based(&name_key(last(text)))?.collect();
        let named = |path: &str| name_key(without_suffix(path));
        let exact: Vec<String> = paths.iter().filter(|path| named(path) == key).map(|path| (*path).clone()).collect();
        if !exact.is_empty() {
            return Ok(exact);
        }
        let is_tail = |path: &str| path.strip_suffix(&key).is_some_and(|rest| rest.ends_with('/'));
        Ok(paths.into_iter().filter(|path| is_tail(&named(path))).cloned().collect())
    }

    /// `WikilinkResolver.short_link`: the shortest end of the path that names only the page at `path` among the pages
    /// and `others`, the files that an editor lists besides them. None for a page that the editor does not list.
    pub fn short(&self, path: &str, others: &[String]) -> Derived<Option<String>> {
        let pages: Vec<&String> = self.based(&basename(path))?.collect();
        let is_held = pages.iter().any(|page| *page == path);
        Ok(is_held.then(|| shortest(path, pages.into_iter().chain(others))))
    }

    /// `_link_candidates`: whether any page answers to the target by path, file name, title or the end of its path.
    pub fn is_known(&self, target: &str, layout: &Layout) -> Derived<bool> {
        let cleaned = page_key(target);
        Ok(!self.stages(cleaned, layout)?.is_empty() || !self.listed(cleaned)?.is_empty())
    }

    /// `wikilink_candidate_paths`: every page that the target names for some reader.
    pub fn candidates(&self, target: &str, layout: &Layout) -> Derived<BTreeSet<String>> {
        let cleaned = page_key(target);
        let mut found = self.stages(cleaned, layout)?;
        if !cleaned.is_empty() {
            for key in [cleaned, &layout.join(cleaned)] {
                found.extend(self.live(&self.left, key)?);
            }
            if !cleaned.contains('/') {
                found.extend(self.live(&self.left_stems, cleaned)?);
            }
        }
        Ok(found)
    }

    /// Every page whose coming, going or renaming can change where the target leads.
    pub fn reached(&self, target: &str, layout: &Layout) -> Derived<BTreeSet<String>> {
        let mut found = self.candidates(target, layout)?;
        found.extend(self.listed(page_key(target))?);
        Ok(found)
    }

    fn stages(&self, cleaned: &str, layout: &Layout) -> Derived<BTreeSet<String>> {
        let mut found = BTreeSet::new();
        if !cleaned.is_empty() {
            for key in [cleaned, &layout.join(cleaned)] {
                found.extend(self.pathed(key)?);
            }
            if !cleaned.contains('/') {
                found.extend(self.stemmed(cleaned)?);
            }
            found.extend(self.titled(cleaned)?);
        }
        Ok(found)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A successor that leads elsewhere than Python's makes a replaced page connect a note, or leaves the note alone.
    #[test]
    fn a_successor_is_found_as_a_title_or_file_name_and_then_by_the_end_of_its_path() {
        let store = Connection::open_in_memory().expect("a store");
        let tables = "CREATE TABLE pages(path, in_vault); CREATE TABLE identities(path, status);
             CREATE TABLE wikilink_keys(path, path_key, stem_key, title_key);
             CREATE TABLE prior_paths(path, prior_path, prior_stem);";
        store.execute_batch(tables).expect("the tables");
        let layout = r#"{"prefix": "Knowledge Base/", "outside": [], "curated": []}"#;
        let layout: Layout = serde_json::from_str(layout).expect("a layout");
        let mut names = Names::over(&store).expect("the names");
        let mut leads = |added: &[(&str, &str)], target: &str| {
            added.iter().for_each(|(path, title)| names.add(path, title, &layout));
            names.successor(target).expect("an answer")
        };
        let (deep, flat) = ("Knowledge Base/Notes/Insights/Awl care.md", "Knowledge Base/Insights/Awl care.md");
        let (shelf, rasp, file) = ("Knowledge Base/Shelf.md", "Knowledge Base/Rasp.md", "Knowledge Base/File.md");

        assert_eq!(leads(&[(deep, "Awl care")], "Insights/Awl care").as_deref(), Some(deep));
        assert_eq!(leads(&[], "[[insights/awl care.md|the awl]]").as_deref(), Some(deep));
        assert_eq!(leads(&[], "Awl care").as_deref(), Some(deep));
        assert_eq!(leads(&[], "Tools/Awl care"), None);
        assert_eq!(leads(&[], ""), None);
        // The path is that of one page, and yet the end of two.
        assert_eq!(leads(&[(flat, "Flat awl")], "Insights/Awl care"), None);
        // A title with a slash comes before the end of a path.
        assert_eq!(leads(&[(shelf, "Insights/Awl care")], "Insights/Awl care").as_deref(), Some(shelf));
        // One page has the name as its title, and another as its file name.
        assert_eq!(leads(&[(rasp, "File"), (file, "Rasps")], "File"), None);
        assert_eq!(leads(&[], "Rasps").as_deref(), Some(file));
    }

    /// Catches a first folder that the walk from folder to folder skips, so that a link into it leads elsewhere than
    /// Python's: some characters of a name sort before the slash that ends another one.
    #[test]
    fn a_folder_that_holds_a_page_is_found_whatever_sorts_beside_it() {
        let ends = ["", " ", "!", "-", ".", "0", "1", "a", "A", "\u{e9}", "e\u{301}", "\u{1}", "\u{1f6a2}", ".md"];
        let mut seed = 7_u64;
        let mut drawn = |most: usize| {
            seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
            (seed >> 33) as usize % most
        };
        let mut found = [0, 0];
        for prefix in ["Knowledge Base/", ""] {
            let layout = format!(r#"{{"prefix": "{prefix}", "outside": [], "curated": []}}"#);
            let layout: Layout = serde_json::from_str(&layout).expect("a layout");
            for _ in 0..200 {
                let store = Connection::open_in_memory().expect("a store");
                store.execute_batch(PAGES).expect("the tables");
                let mut paths = Vec::new();
                for _ in 0..drawn(9) {
                    let name = format!("{}{}", ["Pier", "pier", "Quay"][drawn(3)], ends[drawn(ends.len())]);
                    let managed = ["", prefix][drawn(2)];
                    let path = format!("{managed}{name}{}", ["/Oar.md", "/Deep/Oar.md", ".md"][drawn(3)]);
                    let in_vault = drawn(4) > 0;
                    let page = "INSERT OR IGNORE INTO pages(path, in_vault) VALUES (?1, ?2)";
                    if store.execute(page, params![path, in_vault]).expect("a page") > 0 && in_vault {
                        paths.push(path);
                    }
                }
                let names = Names::over(&store).expect("the names");
                for end in ends {
                    let wanted = casefold(&nfkc(&format!("PIER{end}")));
                    let mut held = paths.iter().filter_map(|path| folder(path, &layout));
                    let is_there = held.any(|name| casefold(&nfkc(name)) == wanted);
                    found[usize::from(is_there)] += 1;
                    let said = names.has_folder(&format!("PIER{end}"), &layout).expect("an answer");
                    assert_eq!(said, is_there, "{end:?} in {paths:?}");
                }
            }
        }
        assert!(found[0] > 100 && found[1] > 100, "{found:?}");
    }

    /// The tables and the indexes that the store has beside a page's path.
    const PAGES: &str = "CREATE TABLE pages(path TEXT PRIMARY KEY, updated TEXT, in_vault INTEGER, mtime_ns INTEGER);
         CREATE INDEX pages_vault ON pages(in_vault, mtime_ns);
         CREATE INDEX pages_browse ON pages(in_vault, updated, path);
         CREATE TABLE identities(path, status); CREATE TABLE wikilink_keys(path, path_key, stem_key, title_key);
         CREATE TABLE prior_paths(path, prior_path, prior_stem);";

    /// Catches a look-up that reads or sorts every page of the vault, which each save would do for each folder.
    #[test]
    fn the_next_page_is_found_by_its_path() {
        let store = Connection::open_in_memory().expect("a store");
        store.execute_batch(PAGES).expect("the tables");
        let mut plan = store.prepare(&format!("EXPLAIN QUERY PLAN {NEXT_PAGE}")).expect("a plan");
        let plan = plan.query_map([""], |row| row.get(3)).expect("a plan").collect::<Result<Vec<String>, _>>();
        assert_eq!(plan.expect("a plan"), ["SEARCH pages USING INDEX sqlite_autoindex_pages_1 (path>?)"]);
    }
}
