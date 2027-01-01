//! Which pages follow a page that moves, and what each one says afterwards (`vault.find_inbound_wikilinks`,
//! `path_mentions.find_pages`, `move_file.iter_inbound_rewrites`).
//!
//! A save asks over the connection of its plan, takes the places of the names, and also counts them.

use std::collections::BTreeSet;
use std::fs;
use std::path::Path;

use rusqlite::types::Value;
use rusqlite::{params_from_iter, Connection};

use super::Stated;
use crate::derive::inputs::Layout;
use crate::derive::unicode::{casefold, is_alnum, is_space, strip};
use crate::edge::text::relocated::{Mention, Relinked, SelfLink};
use crate::fold;
use crate::note::{back, edited, require};
use crate::protocol::Reason::{self, IndexMissing, PageUnported, VaultLayout};
use crate::save::moved::other_spellings;
use crate::save::Refusal;
use crate::shown;

/// The shortest needle that a trigram index can match.
const TRIGRAM: usize = 3;
/// The characters that open a token, where an address on the web may start.
const OPENERS: [char; 7] = [' ', '\t', '\n', '(', '<', '[', '"'];
/// What ends a value of a header or starts another one where nothing quotes it, and what a quoted one escapes.
const MEANT_IN_YAML: &str = ",:[]{}\"'\\?";
/// The longest word that YAML takes for a value of its own, such as `false`.
const LONGEST_VALUE: usize = 5;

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

/// Where the body starts in a text of plain lines (`vault._FM_PATTERN`): behind a header that ends, else at the front.
fn body_start(text: &str) -> usize {
    const OPEN: &str = "---\n";
    let Some(rest) = text.strip_prefix(OPEN) else { return 0 };
    let ends = |at: usize| rest[at..].is_empty() || rest[at..].starts_with('\n');
    let line = |at: usize| OPEN.len() + (at + 1).min(rest.len());
    if rest.starts_with("---") && ends(3) {
        return line(3);
    }
    rest.match_indices("\n---").map(|(at, fence)| at + fence.len()).find(|at| ends(*at)).map_or(0, line)
}

/// Whether the start of a token is an address with a host (`urlsplit`). A host in brackets or of other letters refuses.
fn is_address(token: &str) -> Result<bool, Reason> {
    let Some((scheme, rest)) = token.split_once(':') else { return Ok(false) };
    let is_scheme = scheme.starts_with(|c: char| c.is_ascii_alphabetic())
        && scheme.chars().all(|c| c.is_ascii_alphanumeric() || "+-.".contains(c));
    let Some(host) = rest.strip_prefix("//").filter(|_| is_scheme) else { return Ok(false) };
    let host = host.split(['/', '?', '#']).next().unwrap_or_default();
    if !host.is_ascii() || host.contains(['[', ']']) { Err(PageUnported) } else { Ok(!host.is_empty()) }
}

/// Whether a part of a link in the header may read otherwise than it stands there (`header_links.LinkQuoting.read`).
fn may_be_escaped(text: &str) -> bool {
    text.contains("''") || text.contains('\\')
}

/// Whether a text that nobody has read yet may hold a link to a page of this name, in any letter case or quoting.
pub fn may_name(text: &str, name: &str) -> bool {
    casefold(text).contains(&casefold(name)) || may_be_escaped(&text[..body_start(text)])
}

/// Whether the words between the brackets of a link in the header read as they stand, in quotes and without them. Python
/// quotes a value anew where they do not (`header_links.LinkQuoting.splice`). Any doubt says no.
fn reads_as_it_stands(link: &str) -> bool {
    let fits = |c: char| if c.is_ascii() { c == ' ' || c.is_ascii_graphic() } else { !is_space(c) && !c.is_control() };
    let is_text = link.contains('/') || link.chars().count() > LONGEST_VALUE;
    is_text && link.starts_with(char::is_alphabetic) && !link.contains(" #")
        && link.chars().all(|c| fits(c) && !MEANT_IN_YAML.contains(c))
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
        let header = body_start(text);
        if !text.contains(last(bare(self.from))) && !may_be_escaped(&text[..header]) {
            return Ok(Vec::new());
        }
        // Python reads no link inside a record of where a text came from.
        require(shown::origins(text).is_empty(), PageUnported)?;
        let mut links = Vec::new();
        for link in edited::live(text) {
            let inner = &text[link.start + 2..link.end - 2];
            let (target, alias) = inner.split_at(inner.find('|').unwrap_or(inner.len()));
            let is_in_header = link.start < header;
            require(!is_in_header || !may_be_escaped(target), PageUnported)?;
            let target = strip(target);
            let (named, anchor) = target.split_at(target.find('#').unwrap_or(target.len()));
            let Some(name) = self.renamed(named.trim_end_matches(is_space)) else { continue };
            let written = format!("{name}{anchor}{alias}");
            if written != inner {
                require(!is_in_header || reads_as_it_stands(&written), PageUnported)?;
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
    // Python asks its resolver which page each of these names, and writes a link in another letter case too.
    require(other_spellings(store, &keys)?.is_empty(), PageUnported)?;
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

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a new name that ends the quotes of a header, or that YAML reads as something other than its text.
    #[test]
    fn only_a_name_that_reads_alike_everywhere_is_written_into_a_header() {
        for link in ["Notes/Quay log", "Quay log", "Notes/2026-03/Quay", "Notes/\u{e4}hre#Units|the units"] {
            assert!(reads_as_it_stands(link), "{link}");
        }
        for link in [
            "", "false", "Quay", "2026/Quay log", "Notes/Anna's quay", "Notes/Quay, old", "Notes/Quay: old", "Notes/Quay #2",
            "Notes/Quay\tlog", "Notes/Quay\u{a0}log", "Notes/Quay\\log", "Notes/Quay [old]", "Notes/Quay \"old\"",
        ] {
            assert!(!reads_as_it_stands(link), "{link}");
        }
    }

    #[test]
    fn a_text_that_nobody_read_may_name_the_page_in_any_case_or_quoting() {
        assert!(may_name("See [[QUAY log]].", "Quay log"));
        assert!(may_name("---\nseen_at: '[[Anna''s quay]]'\n---\n\nText.\n", "Anna's quay"));
        assert!(may_name("---\nseen_at: \"[[Qua\\x79 log]]\"\n---\n\nText.\n", "Quay log"));
        assert!(!may_name("---\nseen_at: \"[[Quay]]\"\n---\n\nIt''s a \\ mark.\n", "Quay log"));
    }
}
