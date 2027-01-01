//! An excerpt's wikilinks shown by title (`page_names._name_hit`, `vault.render_title_links`).
//!
//! A link keeps its stored text unless its target names one page whose title, written back as a link, names
//! that same page. The lookups read the catalogue's `wikilink_keys`, the rows the worker's resolver holds.

use std::borrow::Cow;
use std::cell::OnceCell;
use std::collections::{BTreeSet, HashMap, HashSet};

use rusqlite::OptionalExtension;

use crate::fold;
use crate::loose::{self, key_of, stem_of, Files};
use crate::protocol::Reason;
use crate::read::Reader;
use crate::shown::{links_outside_code, without_suffix};
use crate::silence::Silence;

use super::behind::Behind;
use super::passage::Passages;
use super::query::space;
use super::words;

/// `vault._LINK_TITLE_REFUSED`: `obsidian_links.PAGE_TEXT_DELIMITERS` and `/`.
const TITLE_REFUSED: [char; 8] = ['#', '|', '[', ']', '`', '\r', '\n', '/'];

pub struct Links<'a> {
    pub reader: &'a Reader<'a>,
    pub silence: &'a Silence,
    behind: &'a Behind,
    passages: &'a Passages,
    shown: HashMap<String, Option<String>>,
    /// The pages whose title a link shows. The reply names them, so the door decides their release too.
    pub named: BTreeSet<String>,
    wide: OnceCell<Vec<(String, Option<String>)>>,
    /// Whether a link can name a file that the store does not own (`with_files`).
    beyond_the_store: bool,
    loose: OnceCell<Loose>,
}

/// The Markdown files that the store does not own, which Python's resolver holds beside the pages of the store.
struct Loose {
    files: Files,
    /// The pages of the store. A vault without a managed root lists their files too.
    stored: HashSet<String>,
    /// Each file whose title this port cannot read, with its text.
    untitled: Vec<(String, Option<String>)>,
}

impl Loose {
    /// The files that a step of the lookup finds by `key`, or may find.
    fn at(&self, column: &str, key: &str) -> Vec<String> {
        let mut found: Vec<&str> = match column {
            "path_key" => self.files.paths().filter(|path| key_of(path) == key).collect(),
            "stem_key" => self.files.paths().filter(|path| stem_of(path) == key).collect(),
            _ => {
                let may = |path: &str, text: &Option<String>| text.as_ref().is_none_or(|text| loose::may_hold(key, path, text));
                let untitled = self.untitled.iter().filter(|(path, text)| may(path, text)).map(|(path, _)| path.as_str());
                self.files.titles().filter(|(title, _)| *title == key).map(|(_, path)| path).chain(untitled).collect()
            }
        };
        found.retain(|path| !self.stored.contains(*path));
        found.into_iter().map(str::to_owned).collect()
    }

    /// The files whose folded name is `leaf`, or may be.
    fn alike(&self, leaf: &str) -> Vec<String> {
        let named = |path: &&str| name_of(path).map_or(!leaf.is_ascii(), |name| name == leaf);
        self.files.paths().filter(named).filter(|path| !self.stored.contains(*path)).map(str::to_owned).collect()
    }
}

pub struct Page {
    pub path: String,
    pub title: Option<String>,
}

/// What the page part of a link names.
pub enum Found {
    One(Page),
    Nothing,
    /// Python may name one of these pages, by a step that is not ported, or one of these files.
    Unsure(Vec<String>),
}

impl<'a> Links<'a> {
    pub fn new(
        reader: &'a Reader<'a>,
        silence: &'a Silence,
        behind: &'a Behind,
        passages: &'a Passages,
    ) -> Links<'a> {
        let (shown, named, wide, loose) = (HashMap::new(), BTreeSet::new(), OnceCell::new(), OnceCell::new());
        Links { reader, silence, behind, passages, shown, named, wide, beyond_the_store: false, loose }
    }

    /// The same lookup as the worker's resolver of the whole vault: a name that a file outside of the store has, or
    /// may have, is `Unsure`, for only Python reads such a file.
    pub fn with_files(self) -> Links<'a> {
        Links { beyond_the_store: true, ..self }
    }

    /// The files outside of the store, where this lookup counts them.
    fn loose(&self) -> Result<Option<&Loose>, Reason> {
        if !self.beyond_the_store || self.loose.get().is_some() {
            return Ok(self.loose.get());
        }
        let control = self.reader.control;
        let files = Files::list(&self.reader.state.loose_rule(), control.deadline())?;
        let untitled = files.unread(&|| !control.late())?.into_iter().map(|(path, text)| (path.to_owned(), text)).collect();
        let stored = self.paths("SELECT path FROM wikilink_keys", &[])?.into_iter().collect();
        Ok(Some(self.loose.get_or_init(|| Loose { files, stored, untitled })))
    }

    /// `keeps_cuts`: the query's previews were already cut around their links (`Query::whole_links`), so a half link
    /// that is still there was kept on purpose, for the words in it.
    pub fn render(&mut self, excerpt: &str, keeps_cuts: bool) -> Result<String, Reason> {
        if !excerpt.contains("[[") {
            return Ok(excerpt.to_owned());
        }
        let text = if keeps_cuts { Cow::Borrowed(excerpt) } else { without_cut_link(excerpt) };
        // Origin comments still need the worker's own rules.
        if self.passages.attributed(&text) {
            return Err(Reason::PageUnported);
        }
        let mut out = String::new();
        let mut cursor = 0;
        for (start, end) in links_outside_code(&text) {
            // The mask says where the link is. Its target and alias come from the original text.
            let inner = &text[start + 2..end - 2];
            let (target, tail) = inner.split_at(inner.find('|').unwrap_or(inner.len()));
            if let Some(title) = self.title(target.trim_matches(space))? {
                out.push_str(&text[cursor..start]);
                out.push_str("[[");
                out.push_str(&title);
                out.push_str(tail);
                out.push_str("]]");
                cursor = end;
            }
        }
        if cursor == 0 {
            return Ok(text.into_owned());
        }
        out.push_str(&text[cursor..]);
        Ok(out)
    }

    /// The text a link to `target` shows, or None when the link stays as stored.
    fn title(&mut self, target: &str) -> Result<Option<String>, Reason> {
        if let Some(known) = self.shown.get(target) {
            return Ok(known.clone());
        }
        let (page, anchor) = match target.split_once('#') {
            Some((page, anchor)) => (page, format!("#{anchor}")),
            None => (target, String::new()),
        };
        let mut shown = None;
        let page = self.page(page)?;
        // REST shows every link as it is written, so each needs a page that the door can decide on.
        if self.reader.state.surface.kind == "rest" && page.as_ref().is_none_or(|page| page.title.is_none()) {
            return Err(Reason::SearchRestLinksUnported);
        }
        if let Some(Page { path, title: Some(title) }) = page {
            self.named.insert(path.clone());
            let title = title.trim_matches(space).to_owned();
            if title.contains("<!--") {
                return Err(Reason::PageUnported);
            }
            // The title of a replaced Source can hold what its successor leaves out.
            if !title.is_empty() && !title.contains(TITLE_REFUSED) && !self.silence.covers(&path) {
                let back = self.page(&title)?;
                if back.is_some_and(|back| back.path == path) && !self.shared(&title, &path)? {
                    shown = Some(format!("{title}{anchor}"));
                }
            }
        }
        self.shown.insert(target.to_owned(), shown.clone());
        Ok(shown)
    }

    /// Whether another page has the title too, so that a reader who asks for it finds several. A waiting page of that
    /// name has already refused, when the title was resolved.
    fn shared(&self, title: &str, path: &str) -> Result<bool, Reason> {
        let key = fold::title_key(title).ok_or(Reason::PageUnported)?;
        if self.loose()?.is_some_and(|loose| loose.at("title_key", &key).iter().any(|other| other != path)) {
            return Err(Reason::PageUnported);
        }
        Ok(self.pages("title_key", &key)?.iter().any(|other| other.path != path))
    }

    fn page(&self, page: &str) -> Result<Option<Page>, Reason> {
        match self.resolve(page)? {
            Found::One(page) => Ok(Some(page)),
            Found::Nothing => Ok(None),
            Found::Unsure(_) => Err(Reason::PageUnported),
        }
    }

    /// The path of the page that a link names. A link that Python may read in another way refuses only when a
    /// page that it may name `matters`.
    pub fn target(
        &self,
        page: &str,
        matters: impl Fn(&str) -> Result<bool, Reason>,
    ) -> Result<Option<String>, Reason> {
        match self.resolve(page)? {
            Found::One(page) => Ok(Some(page.path)),
            Found::Nothing => Ok(None),
            Found::Unsure(pages) => {
                for page in pages {
                    if matters(&page)? {
                        return Err(Reason::PageUnported);
                    }
                }
                Ok(None)
            }
        }
    }

    /// `vault._normalize_wikilink`: the one page that a link's page part names, by path, stem, then title.
    pub fn resolve(&self, page: &str) -> Result<Found, Reason> {
        let page = page.trim_end_matches(space);
        let key = page.strip_suffix(".md").unwrap_or(page).trim_matches(space).trim_matches('/');
        if key.is_empty() {
            return Ok(Found::Nothing);
        }
        if !words::portable(key) || key.starts_with("[[") {
            return Err(Reason::PageUnported);
        }
        if self.behind.named(self.reader, key)? {
            return Err(Reason::DerivationBehind);
        }
        let prefix = &self.reader.state.vault.managed_prefix;
        let joined = format!("{prefix}{key}");
        let slashed = key.contains('/');
        // A page that was moved keeps its former path and stem as claims, which come in between these steps.
        let mut claimed = self.left(key, &joined)?;
        let moved = !claimed.is_empty();
        let mut stages = vec![("path_key", key.to_owned())];
        if !prefix.is_empty() {
            stages.push(("path_key", joined));
        }
        if !slashed {
            stages.push(("stem_key", key.to_owned()));
        }
        stages.push(("title_key", fold::title_key(key).ok_or(Reason::PageUnported)?));
        let loose = self.loose()?;
        for (column, key) in stages {
            let mut found = self.pages(column, &key)?;
            let files = loose.map_or_else(Vec::new, |loose| loose.at(column, &key));
            if moved {
                claimed.extend(found.into_iter().map(|page| page.path).chain(files));
                continue;
            }
            if found.len() > 1 {
                return Ok(Found::Nothing);
            }
            if !files.is_empty() {
                return Ok(Found::Unsure(found.into_iter().map(|page| page.path).chain(files).collect()));
            }
            if let Some(page) = found.pop() {
                // Python asks before the title whether a collection had this path.
                let sure = !slashed || column != "title_key";
                return Ok(if sure { Found::One(page) } else { Found::Unsure(vec![page.path]) });
            }
        }
        if moved {
            return Ok(Found::Unsure(claimed));
        }
        // Obsidian's own rule comes last, however the case of a name is written. It takes one more `.md` for the ending.
        let name = without_suffix(key.trim_matches(space));
        let leaf = fold::name_key(name.rsplit('/').next().unwrap_or(name)).ok_or(Reason::PageUnported)?;
        let mut near = self.alike(&leaf)?;
        let stored = near.len();
        near.extend(loose.map_or_else(Vec::new, |loose| loose.alike(&leaf)));
        if near.is_empty() {
            return Ok(if slashed { Found::Unsure(near) } else { Found::Nothing });
        }
        // Python asks before this rule whether a row of a collection had this path.
        if slashed && self.retired(key)? {
            return Ok(Found::Unsure(near));
        }
        let named = ending(&near, name).map(|named| named.into_iter().cloned().collect::<Vec<_>>());
        Ok(match named.as_deref() {
            Some(named) if !named.iter().any(|path| near[stored..].contains(path)) => match named {
                [path] => Found::One(self.titled(path.clone())?),
                _ => Found::Nothing,
            },
            _ => Found::Unsure(near),
        })
    }

    /// Whether a row of a collection left this path, by which a link still names it (`aliases.retired_spellings`).
    fn retired(&self, key: &str) -> Result<bool, Reason> {
        let joined = format!("{}{key}", self.reader.state.vault.managed_prefix);
        self.reader
            .conn
            .prepare_cached("SELECT 1 FROM items WHERE view_path IN (?1, ?2, ?1 || '.md', ?2 || '.md') LIMIT 1")
            .and_then(|mut statement| statement.exists([key, &joined]))
            .map_err(self.reader.fail(Reason::StoreError))
    }

    /// The pages whose folded name is `leaf` (`held_fs.vault_name_key`), and those whose name this build cannot fold, which
    /// only a leaf that is not ASCII may name. The key of a file that ends in `.MD` still holds its ending.
    fn alike(&self, leaf: &str) -> Result<Vec<String>, Reason> {
        let mut near = match leaf.is_ascii() {
            true => self.paths(
                "SELECT k.path FROM wikilink_keys k JOIN pages p ON p.path = k.path \
                 WHERE lower(k.stem_key) IN (?1, ?1 || '.md') AND p.in_vault = 1",
                &[leaf],
            )?,
            false => Vec::new(),
        };
        near.retain(|path| name_of(path).as_deref() == Some(leaf));
        let named = |name: &Option<String>| name.as_ref().map_or(!leaf.is_ascii(), |name| *name == leaf);
        near.extend(self.wide()?.iter().filter(|(_, name)| named(name)).map(|(path, _)| path.clone()));
        Ok(near)
    }

    /// The pages whose name is not ASCII, each with its folded name. SQLite folds ASCII only, and `Stra\u{df}e` folds to it.
    fn wide(&self) -> Result<&[(String, Option<String>)], Reason> {
        if let Some(held) = self.wide.get() {
            return Ok(held);
        }
        let read = |row: &rusqlite::Row| {
            let path: String = row.get(0)?;
            let name = name_of(&path);
            Ok((path, name))
        };
        let held = self
            .reader
            .conn
            .prepare_cached(
                "SELECT k.path FROM wikilink_keys k JOIN pages p ON p.path = k.path \
                 WHERE k.stem_key GLOB '*[^' || char(1) || '-' || char(127) || ']*' AND p.in_vault = 1",
            )
            .and_then(|mut statement| statement.query_map([], read)?.collect())
            .map_err(self.reader.fail(Reason::StoreError))?;
        Ok(self.wide.get_or_init(|| held))
    }

    /// The pages that once had this path or stem.
    fn left(&self, key: &str, joined: &str) -> Result<Vec<String>, Reason> {
        self.paths(
            "SELECT path FROM prior_paths WHERE prior_stem = ?1 \
             OR prior_path IN (?1, ?2, ?1 || '.md', ?2 || '.md')",
            &[key, joined],
        )
    }

    fn paths(&self, sql: &str, values: &[&str]) -> Result<Vec<String>, Reason> {
        self.reader
            .conn
            .prepare_cached(sql)
            .and_then(|mut statement| {
                statement.query_map(rusqlite::params_from_iter(values), |row| row.get(0))?.collect()
            })
            .map_err(self.reader.fail(Reason::StoreError))
    }

    fn pages(&self, column: &str, key: &str) -> Result<Vec<Page>, Reason> {
        let paths =
            self.paths(&format!("SELECT path FROM wikilink_keys WHERE {column} = ? ORDER BY path LIMIT 2"), &[key])?;
        paths.into_iter().map(|path| self.titled(path)).collect()
    }

    fn titled(&self, path: String) -> Result<Page, Reason> {
        let title = self
            .reader
            .conn
            .prepare_cached("SELECT title FROM pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([&path], |row| row.get(0)).optional())
            .map_err(self.reader.fail(Reason::StoreError))?;
        Ok(Page { path, title: title.flatten() })
    }
}

/// The folded name of the file at `path` without its ending (`obsidian_links.basename_key`).
pub fn name_of(path: &str) -> Option<String> {
    let whole = without_suffix(path);
    fold::name_key(whole.rsplit('/').next().unwrap_or(whole))
}

/// The file at the path `key`, or else each file whose path ends with it (`obsidian_links.IndexResolver.resolve`). None
/// where this build may fold a name otherwise, and for a file that ends in `.MD`, whose path Python writes in two ways.
fn ending<'p>(near: &'p [String], key: &str) -> Option<Vec<&'p String>> {
    let wanted = fold::name_key(key).filter(|wanted| !wanted.ends_with(".md"))?;
    let (mut whole, mut tails) = (Vec::new(), Vec::new());
    // Obsidian lists no file below a folder whose name starts with a dot.
    for path in near.iter().filter(|path| !path.split('/').any(|part| part.starts_with('.'))) {
        let place = fold::name_key(path.strip_suffix(".md")?)?;
        match place.strip_suffix(wanted.as_str()) {
            Some("") => whole.push(path),
            Some(above) if above.ends_with('/') => tails.push(path),
            _ => {}
        }
    }
    Some(if whole.is_empty() { tails } else { whole })
}

/// `_WIKILINK_PATTERN` at the start of `text`: the target, the alias with its bar, and the whole length.
pub fn link(text: &str) -> Option<(&str, &str, usize)> {
    let inner = text.strip_prefix("[[")?;
    let end = inner.find([']', '|', '\n'])?;
    if end == 0 {
        return None;
    }
    let after = &inner[end..];
    let alias = if after.starts_with('|') { after.find([']', '\n'])? } else { 0 };
    after[alias..].starts_with("]]").then(|| (&inner[..end], &after[..alias], 2 + end + alias + 2))
}

/// Whether every link of `text` stands in it from its start to its end.
pub fn whole(text: &str) -> bool {
    let mut rest = text;
    while let Some(open) = rest.find("[[") {
        let Some((_, _, length)) = link(&rest[open..]) else { return false };
        if rest[..open].contains("]]") {
            return false;
        }
        rest = &rest[open + length..];
    }
    !rest.contains("]]")
}

/// The page part of a front matter value that names a page, as a link or as the bare name.
pub fn page_part(value: &str) -> &str {
    let target = link(value.trim_matches(space)).map_or(value, |(target, ..)| target);
    target.split('#').next().unwrap_or(target)
}

/// `page_names._without_cut_link`: no link that the excerpt ended inside.
fn without_cut_link(text: &str) -> Cow<'_, str> {
    match text.rfind("[[") {
        Some(start) if !text[start..].contains("]]") => {
            Cow::Owned(format!("{}\u{2026}", text[..start].trim_end_matches(space)))
        }
        _ => Cow::Borrowed(text),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn title_rendering_leaves_code_as_written() {
        #[derive(serde::Deserialize)]
        struct Case {
            text: String,
            rendered: Option<String>,
        }

        let cases: Vec<Case> =
            serde_json::from_str(include_str!("../../../../tests/fixtures/preview_links.json")).unwrap();
        let conn = rusqlite::Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE prior_paths (path, prior_stem, prior_path);
             CREATE TABLE pages (path, title, in_vault);
             CREATE TABLE wikilink_keys (path, path_key, stem_key, title_key);
             INSERT INTO pages VALUES ('nelvori.md', 'Velnora', 1);
             INSERT INTO wikilink_keys VALUES ('nelvori.md', 'nelvori', 'nelvori', 'velnora');",
        )
        .unwrap();
        let state = crate::read::tests::state();
        let control = crate::store::Control::until(std::time::Instant::now() + std::time::Duration::from_secs(60));
        let reader = Reader { conn: &conn, control: &control, state: &state };
        let silence = Silence::default();
        let behind = Behind::default();
        let passages = serde_json::from_value(serde_json::json!({
            "heading": "", "readings": ["", ""], "low_confidence": "", "boundaries": ["", ""],
            "legacy_artifact": "", "legacy_notes": "", "confidence": "", "origin": "exomem-origin",
            "chunk_words": 0, "locate_words": 0, "context": 0, "most": 0,
        }))
        .unwrap();
        let mut links = Links::new(&reader, &silence, &behind, &passages);
        let mut failures = Vec::new();
        let mut checked = 0;
        for case in cases {
            let Some(expected) = case.rendered else { continue };
            checked += 1;
            let shown = links.render(&case.text, false);
            if shown.as_ref() != Ok(&expected) {
                failures.push(format!("{:?}: expected {expected:?}, got {shown:?}", case.text));
            }
        }
        assert!(failures.is_empty(), "{} of {checked} failed:\n{}", failures.len(), failures.join("\n"));
        // Half a link that a preview kept for the words in it goes only for a query whose previews kept every cut.
        let kept = "old [[ note then pevran is due";
        assert_eq!(links.render(kept, true).as_deref(), Ok(kept));
        assert_eq!(links.render(kept, false).as_deref(), Ok("old\u{2026}"));
    }

    /// A link that ends the path of one file names it. Two such files, or a part of a folder's name, name none.
    #[test]
    fn a_link_names_the_file_whose_path_ends_with_it() {
        let files = ["Base/Records/Rope Stock/_collection.md", "Base/Records/Tide Log/_collection.md", "Rope/_Collection.md"];
        let files = files.map(str::to_owned);
        let named = |key: &str| ending(&files, key).map(|paths| paths.into_iter().map(String::as_str).collect::<Vec<_>>());
        assert_eq!(named("rope stock/_collection"), Some(vec![files[0].as_str()]));
        assert_eq!(named("Rope/_collection"), Some(vec![files[2].as_str()]));
        assert_eq!(named("Stock/_collection"), Some(vec![]));
        assert_eq!(named("_collection").map(|paths| paths.len()), Some(3));
        assert_eq!(named("Stock/a.md"), None);
        assert_eq!(ending(&["Base/.trash/Rope/_collection.md".to_owned()], "Rope/_collection"), Some(vec![]));
    }

    /// A name loses one ending, in whatever letters it is written, and no second one.
    #[test]
    fn a_file_is_named_without_its_ending() {
        let named = |path: &str| name_of(path).unwrap();
        assert_eq!(["Rope/Kettle.md", "Kettle.MD", "Rope/Kettle.md.Md", "Kettle"].map(named), ["kettle", "kettle", "kettle.md", "kettle"]);
        assert_eq!(ending(&["Rope/Kettle.MD".to_owned()], "rope/kettle"), None);
    }

    /// A leaf or a folder in another case, or decomposed, names its file as in the worker.
    #[test]
    fn a_link_names_a_file_whose_name_folds_to_it() {
        let files = ["Base/Stra\u{df}e/Ge\u{cc}bu\u{308}hr.md".to_owned(), "Base/\u{130}sk/Geb\u{dc}hr.md".to_owned()];
        let named = |key: &str| ending(&files, key).map(|paths| paths.into_iter().map(String::as_str).collect::<Vec<_>>());
        assert_eq!(named("STRASSE/GE\u{ec}BU\u{308}HR"), Some(vec![files[0].as_str()]));
        assert_eq!(named("i\u{307}sk/geb\u{fc}hr"), Some(vec![files[1].as_str()]));
        assert_eq!(named("isk/geb\u{fc}hr"), Some(vec![]));
        assert_eq!(named("\u{13a0}/geb\u{fc}hr"), None);
    }

    /// A link grammar that differs from the worker's shows half a stored path, or rewrites plain text.
    #[test]
    fn a_link_is_read_as_the_worker_reads_it() {
        assert_eq!(link("[[A b#c|d]] e"), Some(("A b#c", "|d", 11)));
        assert_eq!(link("[[A]] e"), Some(("A", "", 5)));
        assert_eq!(link("[[A|]]"), Some(("A", "|", 6)));
        assert_eq!(link("[[]]"), None);
        assert_eq!(link("[[A]"), None);
        assert_eq!(link("[[A\nb]]"), None);
        assert_eq!([" [[A b#c|d]]", "[[A]]", "A b"].map(page_part), ["A b", "A", "A b"]);
        assert_eq!(without_cut_link("see [[Insights/Har"), "see\u{2026}");
        assert_eq!(without_cut_link("see [[A]]"), "see [[A]]");
    }
}
