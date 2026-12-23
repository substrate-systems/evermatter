//! An excerpt's wikilinks shown by title (`page_names._name_hit`, `vault.render_title_links`).
//!
//! A link keeps its stored text unless its target names one page whose title, written back as a link, names
//! that same page. The lookups read the catalogue's `wikilink_keys`, the rows the worker's resolver holds.

use std::collections::{BTreeSet, HashMap};

use rusqlite::OptionalExtension;

use crate::protocol::Reason;
use crate::read::Reader;
use crate::silence::Silence;

use super::query::space;
use super::words;

/// `vault._LINK_TITLE_REFUSED`: `obsidian_links.PAGE_TEXT_DELIMITERS` and `/`.
const TITLE_REFUSED: [char; 8] = ['#', '|', '[', ']', '`', '\r', '\n', '/'];

pub struct Links<'a> {
    reader: &'a Reader<'a>,
    pub silence: &'a Silence,
    shown: HashMap<String, Option<String>>,
    /// The pages whose title a link shows. The reply names them, so the door decides their release too.
    pub named: BTreeSet<String>,
}

struct Page {
    path: String,
    title: Option<String>,
}

/// What the page part of a link names.
enum Found {
    One(Page),
    Nothing,
    /// Python may name one of these pages, by a step that is not ported.
    Unsure(Vec<String>),
}

impl<'a> Links<'a> {
    pub fn new(reader: &'a Reader<'a>, silence: &'a Silence) -> Links<'a> {
        Links { reader, silence, shown: HashMap::new(), named: BTreeSet::new() }
    }

    pub fn render(&mut self, excerpt: &str) -> Result<String, Reason> {
        if !excerpt.contains("[[") {
            return Ok(excerpt.to_owned());
        }
        let text = without_cut_link(excerpt);
        // A code span, a fence and a carrier blank their links: those shapes are not ported.
        if text.contains('`') || text.contains("~~~") || text.contains("<!--") {
            return Err(Reason::PageUnported);
        }
        let mut out = String::new();
        let mut rest = text.as_str();
        while let Some(open) = rest.find("[[") {
            let Some((target, tail, length)) = link(&rest[open..]) else {
                out.push_str(&rest[..=open]);
                rest = &rest[open + 1..];
                continue;
            };
            out.push_str(&rest[..open]);
            match self.title(target.trim_matches(space))? {
                Some(title) => out.push_str(&format!("[[{title}{tail}]]")),
                None => out.push_str(&rest[open..open + length]),
            }
            rest = &rest[open + length..];
        }
        out.push_str(rest);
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
        if let Some(Page { path, title: Some(title) }) = self.page(page)? {
            let title = title.trim_matches(space).to_owned();
            if title.contains("<!--") {
                return Err(Reason::PageUnported);
            }
            // The title of a replaced Source can hold what its successor leaves out.
            if !title.is_empty() && !title.contains(TITLE_REFUSED) && !self.silence.covers(&path) {
                let back = self.page(&title)?;
                shown = back.filter(|back| back.path == path).map(|_| format!("{title}{anchor}"));
                if shown.is_some() {
                    self.named.insert(path);
                }
            }
        }
        self.shown.insert(target.to_owned(), shown.clone());
        Ok(shown)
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
    fn resolve(&self, page: &str) -> Result<Found, Reason> {
        let page = page.trim_end_matches(space);
        let key = page.strip_suffix(".md").unwrap_or(page).trim_matches(space).trim_matches('/');
        if key.is_empty() {
            return Ok(Found::Nothing);
        }
        if !words::portable(key) || key.starts_with("[[") {
            return Err(Reason::PageUnported);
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
        stages.push(("title_key", title_key(key)));
        for (column, key) in stages {
            let mut found = self.pages(column, &key)?;
            if moved {
                claimed.extend(found.into_iter().map(|page| page.path));
                continue;
            }
            if found.len() > 1 {
                return Ok(Found::Nothing);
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
        // Obsidian's own rule comes last: one file whose name differs only in case. SQLite folds ASCII only.
        let leaf = key.rsplit('/').next().unwrap_or(key);
        let near = if leaf.is_ascii() {
            self.paths("SELECT path FROM wikilink_keys WHERE lower(stem_key) = ?", &[&leaf.to_lowercase()])?
        } else {
            self.alike(leaf)?
        };
        Ok(if near.is_empty() && !slashed { Found::Nothing } else { Found::Unsure(near) })
    }

    /// The pages whose name is `leaf` but for case and compatible characters, which is wider than Python's rule.
    fn alike(&self, leaf: &str) -> Result<Vec<String>, Reason> {
        let leaf = words::folded(leaf);
        let read = |row: &rusqlite::Row| Ok((row.get(0)?, row.get(1)?));
        let every: Vec<(String, String)> = self
            .reader
            .conn
            .prepare_cached("SELECT path, stem_key FROM wikilink_keys WHERE stem_key IS NOT NULL")
            .and_then(|mut statement| statement.query_map([], read)?.collect())
            .map_err(self.reader.fail(Reason::StoreError))?;
        Ok(every.into_iter().filter(|(_, stem)| words::folded(stem) == leaf).map(|(path, _)| path).collect())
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
        let title = |path: String| {
            let title = self
                .reader
                .conn
                .prepare_cached("SELECT title FROM pages WHERE path = ?")
                .and_then(|mut statement| statement.query_row([&path], |row| row.get(0)).optional())
                .map_err(self.reader.fail(Reason::StoreError))?;
            Ok(Page { path, title: title.flatten() })
        };
        paths.into_iter().map(title).collect()
    }
}

/// `vault.title_key` of text whose lower case the port reads.
fn title_key(title: &str) -> String {
    use unicode_normalization::UnicodeNormalization;
    title.nfc().collect::<String>().trim_matches(space).to_lowercase()
}

/// `_WIKILINK_PATTERN` at the start of `text`: the target, the alias with its bar, and the whole length.
fn link(text: &str) -> Option<(&str, &str, usize)> {
    let inner = text.strip_prefix("[[")?;
    let end = inner.find([']', '|', '\n'])?;
    if end == 0 {
        return None;
    }
    let after = &inner[end..];
    let alias = if after.starts_with('|') { after.find([']', '\n'])? } else { 0 };
    after[alias..].starts_with("]]").then(|| (&inner[..end], &after[..alias], 2 + end + alias + 2))
}

/// The page part of a front matter value that names a page, as a link or as the bare name.
pub fn page_part(value: &str) -> &str {
    let target = link(value.trim_matches(space)).map_or(value, |(target, ..)| target);
    target.split('#').next().unwrap_or(target)
}

/// `page_names._without_cut_link`: no link that the excerpt ended inside.
fn without_cut_link(text: &str) -> String {
    match text.rfind("[[") {
        Some(start) if !text[start..].contains("]]") => {
            format!("{}\u{2026}", text[..start].trim_end_matches(space))
        }
        _ => text.to_owned(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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
