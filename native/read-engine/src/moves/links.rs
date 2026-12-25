//! Which pages follow a page that moves, and what each one says afterwards (`vault.find_inbound_wikilinks`,
//! `path_mentions.find_pages`, `move_file.iter_inbound_rewrites`).
//!
//! `reclass::inbound` answers the same question for a preview over a reader's snapshot. A save asks it over the
//! connection of its plan, takes the places of the names, and also counts them.

use std::collections::BTreeSet;
use std::fs;
use std::path::Path;

use rusqlite::types::Value;
use rusqlite::{params_from_iter, Connection};

use super::Stated;
use crate::derive::inputs::Layout;
use crate::derive::unicode::{is_alnum, is_space, strip};
use crate::edge::text::relocated::{Mention, Relinked, SelfLink};
use crate::fold;
use crate::note::{back, edited, require};
use crate::protocol::Reason::{IndexMissing, PageUnported, VaultLayout};
use crate::reclass::inbound::{body_start, is_address, OPENERS, TRIGRAM};
use crate::save::Refusal;
use crate::shown;

/// The two ends of a move, as links and prose spell them (`semantic_writes.rewrite_wikilinks_for_move`).
pub struct Ends<'a> {
    layout: &'a Layout,
    pub from: &'a str,
    pub to: &'a str,
}

/// A path without the ending of a page.
pub fn bare(path: &str) -> &str {
    path.strip_suffix(".md").unwrap_or(path)
}

pub fn last(path: &str) -> &str {
    path.rsplit('/').next().unwrap_or(path)
}

/// `obsidian_links.without_suffix`.
fn without_suffix(text: &str) -> &str {
    let at = text.len().saturating_sub(3);
    if text.get(at..).is_some_and(|end| end.eq_ignore_ascii_case(".md")) { &text[..at] } else { text }
}

impl<'a> Ends<'a> {
    pub fn of(layout: &'a Layout, from: &'a str, to: &'a str) -> Ends<'a> {
        Ends { layout, from, to }
    }

    pub fn is_renamed(&self) -> bool {
        last(self.from) != last(self.to)
    }

    /// The new name for what a link names, where it names the page that moves and the name changes.
    fn renamed(&self, named: &str) -> Option<&'a str> {
        let (old, name) = (bare(self.from), without_suffix(named));
        if name == old || name == self.layout.relative(old) {
            let new = bare(self.to);
            return Some(if self.layout.split(named).is_some() { new } else { self.layout.relative(new) });
        }
        (name == last(old) && self.is_renamed()).then(|| last(bare(self.to)))
    }

    /// The links of the text to the page, each with its new name. A link that keeps its bytes is none of them.
    pub fn links(&self, text: &str) -> Result<Vec<SelfLink>, Refusal> {
        if !text.contains(last(bare(self.from))) {
            return Ok(Vec::new());
        }
        // Python reads no link inside a record of where a text came from.
        require(shown::origins(text).is_empty(), PageUnported)?;
        let mut links = Vec::new();
        for link in edited::live(text) {
            let inner = &text[link.start + 2..link.end - 2];
            let (target, alias) = inner.split_at(inner.find('|').unwrap_or(inner.len()));
            let target = strip(target);
            let (named, anchor) = target.split_at(target.find('#').unwrap_or(target.len()));
            let Some(name) = self.renamed(named.trim_end_matches(is_space)) else { continue };
            if format!("{name}{anchor}{alias}") != inner {
                links.push(SelfLink { at: link.start, name: name.to_owned() });
            }
        }
        Ok(links)
    }

    /// The places where the body of the text names the path of the page (`path_mentions._rename`).
    pub fn mentions(&self, text: &str) -> Result<Vec<Mention>, Refusal> {
        let (below, body) = (self.layout.relative(self.from), body_start(text));
        let mut found = Vec::new();
        for (at, _) in text.match_indices(below).filter(|(at, _)| *at >= body) {
            // The whole path ends with the shorter one, and Python looks for the longest first.
            let above = &self.from[..self.from.len() - below.len()];
            let start = match text[..at].strip_suffix(above) {
                Some(rest) if rest.len() >= body => rest.len(),
                _ => at,
            };
            let mut after = text[at + below.len()..].chars();
            let before = text[..start].chars().next_back();
            let joins = |c: Option<char>, marks: &str| match c {
                None => Ok(false),
                Some(c) if !c.is_ascii() && fold::recent(c) => Err(back(PageUnported)),
                Some(c) => Ok(c == '_' || is_alnum(c) || marks.contains(c)),
            };
            let next = after.next();
            let ends = joins(next, "/\\-")? || next == Some('.') && joins(after.next(), "")?;
            if joins(before, "/\\.-")? || ends {
                continue;
            }
            require(shown::origins(text).is_empty(), PageUnported)?;
            let token = text[..start].rfind(|c| OPENERS.contains(&c) || c == '\'').map_or(0, |opener| opener + 1);
            if is_address(&text[token..start])? {
                continue;
            }
            let name = if start < at { self.to } else { self.layout.relative(self.to) };
            found.push(Mention { at: start, name: name.to_owned() });
        }
        Ok(found)
    }

    /// What the move changes in the text of another page.
    pub fn followed(&self, text: &str) -> Result<Relinked, Refusal> {
        let links = self.links(text)?;
        let mut mentions = self.mentions(text)?;
        // Python renames the links first and reads the prose of the text that it made: the path is gone from such a link,
        // but not from the words that the link shows.
        for link in &links {
            let end = text[link.at..].find("]]").map_or(text.len(), |end| link.at + end);
            let shown = text[link.at..end].find('|').map_or(end, |bar| link.at + bar);
            require(!mentions.iter().any(|named| (shown..end).contains(&named.at)), PageUnported)?;
            mentions.retain(|named| !(link.at..shown).contains(&named.at));
        }
        Ok(Relinked { links, mentions })
    }
}

/// Every page whose links the store counts to the page at `from`, as the turn asks again (`save::moved::linked`).
pub fn linking(store: &Connection, ends: &Ends) -> Result<BTreeSet<String>, Refusal> {
    let full = bare(ends.from);
    let (short, base) = (ends.layout.relative(full), last(full));
    let same_name: i64 =
        store.query_row("SELECT count(*) FROM inbound_sources WHERE stem = ?", [base], |row| row.get(0))?;
    let mut keys = BTreeSet::from([full, short]);
    if same_name == 1 {
        keys.insert(base);
    }
    let mut sources = store.prepare("SELECT DISTINCT source_path FROM inbound_links WHERE bucket_key = ?")?;
    let mut found = BTreeSet::new();
    for key in keys {
        for path in sources.query_map([key], |row| row.get::<_, String>(0))? {
            found.insert(path?);
        }
    }
    found.retain(|path| ![full, short].contains(&bare(path)));
    Ok(found)
}

/// The pages that the catalogue finds for the path (`path_mentions.find_pages`), at most two more than `most`.
pub fn naming(store: &Connection, ends: &Ends, stated: &Stated, most: usize) -> Result<BTreeSet<String>, Refusal> {
    require(stated.searchable, IndexMissing)?;
    let query = fold::lower(ends.layout.relative(ends.from)).ok_or_else(|| back(PageUnported))?;
    let words: Vec<&str> = query.split(is_space).filter(|word| !word.is_empty()).collect();
    let is_long = |word: &&&str| word.chars().count() >= TRIGRAM && !word.contains('"');
    let long: Vec<String> = words.iter().filter(is_long).map(|word| format!("\"{word}\"")).collect();
    let mut sql = "SELECT p.path FROM tri CROSS JOIN pages p ON p.rowid = tri.rowid WHERE ".to_owned();
    let mut values = Vec::new();
    if !long.is_empty() {
        sql.push_str("tri MATCH ? AND ");
        values.push(Value::Text(long.join(" AND ")));
    }
    sql.push_str("p.in_kb = 1 AND p.is_nav = 0");
    for word in words {
        sql.push_str(" AND (instr(tri.title_lower, ?) > 0 OR instr(tri.body_lower, ?) > 0)");
        values.extend([Value::Text(word.to_owned()), Value::Text(word.to_owned())]);
    }
    sql.push_str(" LIMIT ?");
    values.push(Value::Integer(most as i64 + 2));
    let mut statement = store.prepare(&sql)?;
    let found = statement.query_map(params_from_iter(values), |row| row.get(0))?;
    let mut found = found.collect::<Result<BTreeSet<String>, _>>()?;
    found.remove(ends.from);
    Ok(found)
}

/// Refuses a page beside which another file has a longer name that starts with the page's: a mention could mean that one.
pub fn no_longer_name(root: &Path, page: &str) -> Result<(), Refusal> {
    let path = root.join(page);
    let (Some(folder), Some(name)) = (path.parent(), path.file_name()) else { return Err(back(VaultLayout)) };
    // A folder without a file yet holds no other name either.
    for entry in fs::read_dir(folder).into_iter().flatten() {
        let other = entry.map_err(|_| back(VaultLayout))?.file_name();
        let is_longer = other != name && other.as_encoded_bytes().starts_with(name.as_encoded_bytes());
        require(!is_longer, PageUnported)?;
    }
    Ok(())
}
