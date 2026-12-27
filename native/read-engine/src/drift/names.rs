//! The file name that a rename by title gives a page now (`relocate.planned_path` without a destination project).

use std::collections::{BTreeSet, HashMap, HashSet};

use rusqlite::Connection;
use serde::Deserialize;
use unicode_properties::{GeneralCategoryGroup, UnicodeGeneralCategory};

use crate::derive::page::stem;
use crate::derive::resolve::{name_key, title_key, Names};
use crate::derive::unicode::{casefold, is_space, lower, nfkc, require_assigned, strip, Version};
use crate::loose::{may_hold, Title};
use crate::note::naming::{beside, named, Naming};
use crate::protocol::Reason::{self, NameUnresolved, StoreError};
use crate::save;
use crate::source::slug;

/// The types of a page, by what a rename makes of them (`note_types`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Types {
    /// Those whose file name the writer builds from the title (`titled_name`).
    titled: BTreeSet<String>,
    /// Those of them whose name starts with a date.
    dated: BTreeSet<String>,
    /// The captured Sources, which keep the name of their capture.
    captured: BTreeSet<String>,
}

impl Types {
    /// The types whose pages a rename names by their title.
    pub fn renaming(&self) -> impl Iterator<Item = &str> {
        self.titled.difference(&self.captured).map(String::as_str)
    }
}

/// `vault.derived_filename_style`.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Style {
    Title,
    Slug,
}

/// How the vault names a page by its title, as Python states it.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    pub types: Types,
    /// The names of the generated listings, which no rename moves.
    navigation: BTreeSet<String>,
    style: Style,
    /// The name of a page whose title has no letter that a slug can hold.
    unnamed: String,
    naming: Naming,
    unicode: Version,
    /// The folders whose pages take no name from another page in a vault where a name is one page's.
    skipped: BTreeSet<String>,
}

/// A titled type of a page, by the way it names its file.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Plain,
    Dated,
}

impl Rules {
    /// `renamed_by_title`: whether a rename names the page at `path` by its title, and how. The type is the text of
    /// its header, and one that no registry holds names nothing.
    pub fn renamed(&self, path: &str, typed: &str) -> Option<Kind> {
        let key = casefold(strip(typed));
        let types = &self.types;
        let is_named = types.titled.contains(&key)
            && !types.captured.contains(&key)
            && !self.navigation.contains(&lower(leaf(path)));
        is_named.then(|| if types.dated.contains(&key) { Kind::Dated } else { Kind::Plain })
    }

    /// `relocate.title_stem`: the name that the title gives, behind `prefix`. None for a title that can name no file.
    fn stem(&self, title: &str, prefix: &str) -> Result<Option<String>, Reason> {
        self.readable(title)?;
        let usable = self.naming.corrected(title);
        if usable.is_empty() {
            return Ok(None);
        }
        // The prefix is short and ends in a dash, so a cut of the whole name cuts its title alone.
        let Some((fitted, _)) = self.naming.fitted(&format!("{prefix}{usable}"), 1) else { return Ok(None) };
        if self.style == Style::Title {
            return Ok(Some(fitted));
        }
        let words = slug::of(title, self.naming.max_chars).ok_or(NameUnresolved)?;
        Ok(Some(format!("{prefix}{}", if words.is_empty() { &self.unnamed } else { &words })))
    }

    /// Python leaves the letters that nobody sees out of a name, which `Naming` does not.
    fn readable(&self, title: &str) -> Result<(), Reason> {
        require_assigned(self.unicode, title).map_err(|_| NameUnresolved)?;
        let is_seen = |c: char| is_space(c) || c.general_category_group() != GeneralCategoryGroup::Other;
        if nfkc(title).chars().all(is_seen) { Ok(()) } else { Err(NameUnresolved) }
    }
}

/// `layout.date_prefix`: the date that starts a name, with its dash. Empty where the digits are no date.
fn date_prefix(stem: &str) -> &str {
    let bytes = stem.as_bytes();
    let number = |from: usize, to: usize| -> Option<u32> {
        let digits = bytes.get(from..to).filter(|digits| digits.iter().all(u8::is_ascii_digit))?;
        (bytes.get(to) == Some(&b'-')).then(|| digits.iter().fold(0, |sum, digit| sum * 10 + u32::from(digit - b'0')))
    };
    let (Some(year @ 1..), Some(month @ 1..=12)) = (number(0, 4), number(5, 7)) else { return "" };
    let is_leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = match month {
        2 => 28 + u32::from(is_leap),
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    };
    match number(8, 10) {
        Some(day) if (1..=days).contains(&day) => &stem[..11],
        _ => &stem[..8],
    }
}

/// The titles of the Markdown files that the store has no row of.
#[derive(Default)]
pub struct Loose {
    pub titles: HashSet<String>,
    /// The files whose title this port cannot read, with their text.
    pub unread: Vec<(String, String)>,
}

impl Loose {
    pub fn add(&mut self, path: &str, title: Title, text: impl FnOnce() -> String) {
        match title {
            Title::Key(key) => drop(self.titles.insert(key)),
            Title::Unread => self.unread.push((path.to_owned(), text())),
            Title::None => {}
        }
    }

    /// Whether a file has this title, or may have it.
    fn may_have(&self, title: &str) -> bool {
        let key = title_key(title);
        self.titles.contains(&key) || self.unread.iter().any(|(path, text)| may_hold(&key, path, text))
    }
}

/// What a page's title makes of its file name.
#[derive(Debug, PartialEq, Eq)]
pub enum Planned {
    /// The title can name no file.
    Untitled,
    InStep,
    /// The path that a rename gives the page.
    Moved(String),
}

/// `relocate.Names`: what a rename may not take, for one scan over an unchanged vault.
pub struct Taken<'a> {
    store: &'a Connection,
    rules: &'a Rules,
    names: Names<'a>,
    loose: Loose,
    /// The names in each folder that a page was named in.
    folders: HashMap<String, BTreeSet<String>>,
    /// The paths given to earlier pages, and their file names, by key.
    claimed: HashSet<String>,
    /// A count, for a vault may give one file name to the pages of two folders.
    claimed_names: HashMap<String, usize>,
}

impl<'a> Taken<'a> {
    pub fn over(store: &'a Connection, rules: &'a Rules, loose: Loose) -> Result<Taken<'a>, Reason> {
        let names = Names::over(store).map_err(|_| StoreError)?;
        let (folders, claimed, claimed_names) = Default::default();
        Ok(Taken { store, rules, names, loose, folders, claimed, claimed_names })
    }

    fn claim(&mut self, path: &str) {
        if self.claimed.insert(name_key(path)) {
            *self.claimed_names.entry(name_key(leaf(path))).or_default() += 1;
        }
    }

    /// Takes back the name of a page that stays where it is.
    pub fn release(&mut self, path: &str) {
        if self.claimed.remove(&name_key(path)) {
            if let Some(count) = self.claimed_names.get_mut(&name_key(leaf(path))) {
                *count -= 1;
            }
        }
    }

    /// The path that a rename gives the page now. A path that it gives is taken for every later page.
    pub fn plan(&mut self, path: &str, kind: Kind, title: Option<&str>) -> Result<Planned, Reason> {
        require_assigned(self.rules.unicode, path).map_err(|_| NameUnresolved)?;
        let current = stem(path);
        let prefix = if kind == Kind::Dated { date_prefix(current) } else { "" };
        let Some(title) = title else { return Ok(Planned::Untitled) };
        let Some(planned) = self.rules.stem(title, prefix)? else { return Ok(Planned::Untitled) };
        let suffix = &leaf(path)[current.len()..];
        // Python spells the folder of a page at the root of the vault `.`, and compares that spelling too.
        let parent = path.rsplit_once('/').map_or(".", |(parent, _)| parent);
        if name_key(&format!("{parent}/{planned}{suffix}")) == name_key(path) {
            return Ok(Planned::InStep);
        }
        let name = self.free(path, parent, &planned, suffix)?;
        let target = if parent == "." { name } else { format!("{parent}/{name}") };
        if name_key(&target) == name_key(path) {
            return Ok(Planned::InStep);
        }
        self.claim(&target);
        Ok(Planned::Moved(target))
    }

    /// `vault.unique_vault_path` and `vault.unique_path`: the first name with a number that nothing else holds. The
    /// page's own name is free for it.
    fn free(&mut self, path: &str, parent: &str, planned: &str, suffix: &str) -> Result<String, Reason> {
        if !self.folders.contains_key(parent) {
            let names = if parent == "." { at_the_root(self.store) } else { beside(self.store, parent).map_err(reason) };
            self.folders.insert(parent.to_owned(), names?);
        }
        let folder = &self.folders[parent];
        let own = free_key(leaf(path));
        for number in 1.. {
            let (stem, _) = self.rules.naming.fitted(planned, number).ok_or(NameUnresolved)?;
            // A conflict copy is no page, and Python then lists the folder on disk.
            if stem.contains(".sync-conflict-") {
                return Err(NameUnresolved);
            }
            let name = format!("{stem}{suffix}");
            let key = free_key(&name);
            let mut is_held = key != own && folder.contains(&key);
            if self.rules.naming.is_vault_wide {
                is_held = is_held
                    || self.claimed_names.get(&name_key(&name)).is_some_and(|count| *count > 0)
                    || named(self.store, &stem).map_err(reason)?.iter().any(|held| held != path && self.owns(held));
            } else {
                is_held = is_held || self.claimed.contains(&name_key(&format!("{parent}/{name}")));
            }
            if !is_held && !self.is_titled(path, &stem)? {
                return Ok(name);
            }
        }
        unreachable!("the numbers have no end")
    }

    /// `TitleCheck.held`: whether another live page has this title.
    fn is_titled(&self, path: &str, title: &str) -> Result<bool, Reason> {
        if self.rules.style != Style::Title {
            return Ok(false);
        }
        let titled = self.names.titled(title).map_err(|_| StoreError)?;
        if titled.iter().any(|held| held != path && (!self.rules.naming.is_vault_wide || self.owns(held))) {
            return Ok(true);
        }
        // The walk may find a file that Python leaves out.
        if self.loose.may_have(title) { Err(NameUnresolved) } else { Ok(false) }
    }

    /// `title_occupancy.owned_pages` of a stored page in a vault without a folder for all.
    fn owns(&self, path: &str) -> bool {
        !path.split('/').any(|part| part.starts_with('.') || self.rules.skipped.contains(part))
    }
}

pub fn leaf(path: &str) -> &str {
    path.rsplit('/').next().unwrap_or(path)
}

/// `vault.free_name_key`.
fn free_key(name: &str) -> String {
    casefold(&nfkc(name))
}

/// The names at the root of the vault. Python finds no name there that a moved page left.
fn at_the_root(store: &Connection) -> Result<BTreeSet<String>, Reason> {
    let mut paths = store.prepare("SELECT path FROM store_path_keys").map_err(|_| StoreError)?;
    let mut paths = paths.query([]).map_err(|_| StoreError)?;
    let mut found = BTreeSet::new();
    while let Some(row) = paths.next().map_err(|_| StoreError)? {
        let path = row.get_ref(0).ok().and_then(|path| path.as_str().ok()).ok_or(StoreError)?;
        found.insert(free_key(path.split('/').next().unwrap_or(path)));
    }
    Ok(found)
}

fn reason(refusal: save::Refusal) -> Reason {
    match refusal {
        save::Refusal::Engine(reason) => reason,
        _ => StoreError,
    }
}

#[cfg(test)]
pub(super) mod tests {
    use serde_json::json;

    use super::*;

    pub fn rules(style: &str, is_vault_wide: bool) -> Rules {
        serde_json::from_value(json!({
            "types": {"titled": ["note", "log", "find"], "dated": ["log"], "captured": ["find"]},
            "navigation": ["index.md", "log.md"], "style": style, "unnamed": "untitled", "unicode": "15.1.0",
            "skipped": ["_archive"],
            "naming": {"reserved": "\"*/:<>?\\|", "link_marks": "#[]^", "devices": ["con", "nul"], "max_chars": 100,
                       "max_bytes": 200, "breadth": [], "is_vault_wide": is_vault_wide},
        }))
        .unwrap()
    }

    /// Pages by their path and title, as the store lists them.
    fn store(pages: &[(&str, &str)]) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(
                "CREATE TABLE store_path_keys (path TEXT, path_key TEXT, name_key TEXT);
                 CREATE TABLE prior_paths (prior_path TEXT, path TEXT, prior_stem TEXT);
                 CREATE TABLE identities (path TEXT, exomem_id TEXT, status TEXT);
                 CREATE TABLE pages (path TEXT, in_vault INTEGER);
                 CREATE TABLE wikilink_keys (path TEXT, path_key TEXT, stem_key TEXT, title_key TEXT);",
            )
            .unwrap();
        for (path, title) in pages {
            let keys = [path, name_key(path).as_str(), name_key(stem(path)).as_str()].map(str::to_owned);
            store.execute("INSERT INTO store_path_keys VALUES (?, ?, ?)", keys).unwrap();
            store.execute("INSERT INTO pages VALUES (?, 1)", [path]).unwrap();
            let keys = [path.to_string(), path.replace(".md", ""), stem(path).to_owned(), title_key(title)];
            store.execute("INSERT INTO wikilink_keys VALUES (?, ?, ?, ?)", keys).unwrap();
        }
        store
    }

    fn planned(rules: &Rules, pages: &[(&str, &str)], of: &[usize]) -> Vec<Planned> {
        let store = store(pages);
        let mut taken = Taken::over(&store, rules, Loose::default()).unwrap();
        of.iter().map(|&at| taken.plan(pages[at].0, Kind::Plain, Some(pages[at].1)).unwrap()).collect()
    }

    fn moved(path: &str) -> Planned {
        Planned::Moved(path.to_owned())
    }

    /// Catches a page of a captured Source or a listing that a rename moves, and a type that is told by its bytes.
    #[test]
    fn a_type_names_its_page_by_the_title_or_not() {
        let rules = rules("title", true);
        assert_eq!(rules.renamed("Tools/plane.md", " Note "), Some(Kind::Plain));
        assert_eq!(rules.renamed("Tools/plane.md", "LOG"), Some(Kind::Dated));
        for (path, typed) in [("Tools/plane.md", "find"), ("Tools/plane.md", "chart"), ("Tools/Index.MD", "note")] {
            assert_eq!(rules.renamed(path, typed), None, "{path} {typed}");
        }
    }

    #[test]
    fn a_date_prefix_is_a_day_or_a_month_that_exists() {
        for (stem, prefix) in [
            ("2026-07-08-kiln", "2026-07-08-"), ("2026-07-kiln", "2026-07-"), ("2024-02-29-kiln", "2024-02-29-"),
            ("2026-02-29-kiln", "2026-02-"), ("2026-13-kiln", ""), ("0000-01-kiln", ""), ("2026-07", ""),
            ("2026-07-08", "2026-07-"), ("kiln-2026-07-", ""),
        ] {
            assert_eq!(date_prefix(stem), prefix, "{stem}");
        }
    }

    /// Catches a name that two pages get, a page that loses the number it holds, and a number that is free but not given.
    #[test]
    fn a_name_that_another_page_holds_takes_a_number() {
        let twins = [("Tools/a.md", "Plane"), ("Tools/b.md", "Plane")];
        // Each title is another live page's, so no page can have it plain.
        assert_eq!(planned(&rules("title", true), &twins, &[0, 1]), [moved("Tools/Plane (2).md"), moved("Tools/Plane (3).md")]);
        assert_eq!(planned(&rules("title", false), &twins, &[1, 0]), [moved("Tools/Plane-2.md"), moved("Tools/Plane-3.md")]);
        let numbered = [("Tools/Plane.md", "Plane"), ("Tools/Plane (2).md", "Plane"), ("Tools/PLANE (4).md", "Plane")];
        assert_eq!(planned(&rules("title", true), &numbered, &[0, 1, 2]), [Planned::InStep, Planned::InStep, moved("Tools/Plane (3).md")]);
        let alone = [("Tools/Plane-2.md", "Plane")];
        assert_eq!(planned(&rules("title", false), &alone, &[0]), [moved("Tools/Plane.md")]);
    }

    /// Catches a name in another folder that counts in the wrong layout, and one in a folder that no scan reads.
    #[test]
    fn a_name_in_another_folder_counts_where_a_name_is_one_pages() {
        let pages = [("Tools/a.md", "Plane"), ("Books/Plane.md", "Other"), ("_archive/Saw.md", "Saw"), ("Tools/c.md", "Saw")];
        assert_eq!(planned(&rules("title", true), &pages, &[0, 3]), [moved("Tools/Plane (2).md"), moved("Tools/Saw.md")]);
        assert_eq!(planned(&rules("title", false), &pages, &[0, 3]), [moved("Tools/Plane.md"), moved("Tools/Saw-2.md")]);
    }

    #[test]
    fn a_released_name_is_free_again() {
        let pages = [("Books/a.md", "Saw: one"), ("Tools/b.md", "Saw | one")];
        for (rules, next) in [(rules("title", true), "Tools/Saw one (2).md"), (rules("title", false), "Tools/Saw one.md")] {
            let store = store(&pages);
            let mut taken = Taken::over(&store, &rules, Loose::default()).unwrap();
            let plan = |taken: &mut Taken, at: usize| taken.plan(pages[at].0, Kind::Plain, Some(pages[at].1)).unwrap();
            assert_eq!(plan(&mut taken, 0), moved("Books/Saw one.md"));
            assert_eq!(plan(&mut taken, 1), moved(next));
            taken.release(next);
            taken.release("Books/Saw one.md");
            assert_eq!(plan(&mut taken, 1), moved("Tools/Saw one.md"));
        }
    }

    /// Catches a cut that forgets the date, one inside a letter, and a slug where the vault wants the title.
    #[test]
    fn a_name_fits_its_file_system() {
        let rules = rules("title", true);
        let long = "é".repeat(120);
        let store = store(&[]);
        let mut taken = Taken::over(&store, &rules, Loose::default()).unwrap();
        let Planned::Moved(path) = taken.plan("Logs/2026-07-x.md", Kind::Dated, Some(&long)).unwrap() else { panic!() };
        assert_eq!(path, format!("Logs/2026-07-{}.md", "é".repeat(94)));
        for title in ["???", "nul", "…:", " . "] {
            assert_eq!(taken.plan("Logs/x.md", Kind::Plain, Some(title)), Ok(Planned::Untitled), "{title}");
        }
        assert_eq!(taken.plan("Logs/x.md", Kind::Plain, Some("a\u{200b}b")), Err(NameUnresolved));
        assert_eq!(taken.plan("Logs/x.md", Kind::Plain, None), Ok(Planned::Untitled));
    }

    #[test]
    fn a_slug_names_a_page_in_a_vault_of_slugs() {
        let pages = [("Tools/a.md", "Hand plane"), ("Tools/b.md", "Hand Plane!"), ("Books/c.md", "Hand plane")];
        let found = planned(&rules("slug", false), &pages, &[0, 1, 2]);
        assert_eq!(found, [moved("Tools/hand-plane.md"), moved("Tools/hand-plane-2.md"), moved("Books/hand-plane.md")]);
    }

    /// Catches a name that a file outside the store may have as its title and that the engine gives away.
    #[test]
    fn a_title_of_a_loose_file_refuses() {
        let (rules, store) = (rules("title", true), store(&[]));
        let mut loose = Loose::default();
        loose.add("Attic/x.md", Title::Key("hand plane".into()), String::new);
        loose.add("Attic/y.md", Title::Unread, || "title: &t Jointer".into());
        let mut taken = Taken::over(&store, &rules, loose).unwrap();
        for title in ["Hand Plane", "Jointer"] {
            assert_eq!(taken.plan("Tools/a.md", Kind::Plain, Some(title)), Err(NameUnresolved), "{title}");
        }
        assert_eq!(taken.plan("Tools/a.md", Kind::Plain, Some("Chisel")), Ok(moved("Tools/Chisel.md")));
    }
}
