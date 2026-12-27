//! The pages that link to a source, and what its new place does to each (`vault.find_inbound_wikilinks`,
//! `move_file.iter_inbound_rewrites`, `path_mentions`). A page whose own links the governed pointer write would change
//! gives the call back, for the digest of a preview binds the text that this write makes.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

use rusqlite::types::Value;
use rusqlite::{params_from_iter, OptionalExtension};
use serde::Deserialize;

use crate::derive::pyjson;
use crate::derive::unicode::{is_alnum, is_space, strip};
use crate::fold;
use crate::json::J;
use crate::note::edited;
use crate::protocol::Reason::{self, Citations, Deadline, IndexMissing, LinksBehind, PageUnported, StoreError, VaultLayout};
use crate::read::{self, Reader};
use crate::sha256;
use crate::shown;

/// The shortest needle that a trigram index can match.
pub(crate) const TRIGRAM: usize = 3;
/// The file that a capture writes anew, also in a folder of captured pages.
const INDEX: &str = "index.md";
/// The characters that open a token, where an address on the web may start.
pub(crate) const OPENERS: [char; 7] = [' ', '\t', '\n', '(', '<', '[', '"'];

/// What a move needs beside the store.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Moves {
    /// The form under which a mention of the path is told, beside the forms of a link.
    pub mention: String,
    /// Whether the worker's catalogue finds a part of a word.
    searchable: bool,
    /// Whether a file may be kept away from its path.
    originals_apart: bool,
    /// The ending of the page that stands for a kept Markdown file.
    notes_suffix: String,
    /// What a part of the path of protected bytes starts with.
    protected: String,
    /// Whether the owner protects a folder. Python then says which move it refuses, and in what words.
    shuts: bool,
}

#[derive(Clone, Copy)]
pub struct Limits {
    pub pages: usize,
    pub page_bytes: usize,
}

/// The names that a link can give the source (`vault._inbound_target_forms`).
pub struct Names {
    /// The path from the vault's folder, without its ending.
    full: String,
    /// The path from the managed folder.
    stripped: String,
    base: String,
}

/// The links to the source, by the page that holds them: how many, and in which forms.
pub struct Inbound {
    pub count: usize,
    pages: BTreeMap<String, BTreeSet<&'static str>>,
}

/// What a preview tells of the pages that link to the source.
#[derive(Default)]
pub struct Outcome {
    pub rewritten: Vec<String>,
    pub unchanged: BTreeMap<String, Vec<String>>,
    pub refusals: Vec<J>,
    pub digest: Option<String>,
    /// Each page that the preview shows beside those that link.
    pub shown: BTreeSet<String>,
}

impl Names {
    pub fn of(path: &str, managed_prefix: &str) -> Names {
        let full = path.strip_suffix(".md").unwrap_or(path);
        let stripped = full.strip_prefix(managed_prefix).unwrap_or(full);
        let base = full.rsplit('/').next().unwrap_or(full);
        Names { full: full.to_owned(), stripped: stripped.to_owned(), base: base.to_owned() }
    }

    fn hold(&self, name: &str) -> bool {
        name == self.full || name == self.stripped
    }

    /// Whether a link of this text names the source by its path, so that a move changes the link
    /// (`semantic_writes.rewrite_wikilinks_for_move`).
    fn are_linked_in(&self, text: &str) -> Result<bool, Reason> {
        if !text.contains(&self.base) {
            return Ok(false);
        }
        if !shown::origins(text).is_empty() {
            return Err(PageUnported);
        }
        Ok(edited::live(text).into_iter().any(|link| {
            let inner = &text[link.start + 2..link.end - 2];
            let target = strip(inner.split('|').next().unwrap_or_default());
            let path = target.split('#').next().unwrap_or_default().trim_end_matches(is_space);
            self.hold(without_suffix(path))
        }))
    }
}

/// `obsidian_links.without_suffix`.
fn without_suffix(text: &str) -> &str {
    let at = text.len().saturating_sub(3);
    if text.get(at..).is_some_and(|end| end.eq_ignore_ascii_case(".md")) { &text[..at] } else { text }
}

/// The links to the source, without those of its earlier places.
pub fn links(reader: &Reader, names: &Names, limits: Limits) -> Result<Inbound, Reason> {
    let fail = reader.fail(StoreError);
    let same_name: i64 = reader
        .conn
        .query_row("SELECT count(*) FROM inbound_sources WHERE stem = ?", [&names.base], |row| row.get(0))
        .map_err(&fail)?;
    let mut keys = BTreeSet::from([&names.full, &names.stripped]);
    if same_name == 1 {
        keys.insert(&names.base);
    }
    let marks = vec!["?"; keys.len()].join(", ");
    let sql = format!("SELECT source_path, raw_target FROM inbound_links WHERE bucket_key IN ({marks})");
    let mut statement = reader.conn.prepare_cached(&sql).map_err(&fail)?;
    let rows = statement.query_map(params_from_iter(keys), |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)));
    let mut found = Inbound { count: 0, pages: BTreeMap::new() };
    for row in rows.map_err(&fail)? {
        let (path, target) = row.map_err(&fail)?;
        if names.hold(path.strip_suffix(".md").unwrap_or(&path)) {
            continue;
        }
        let is_path = target.split('#').next().is_some_and(|name| name.contains('/'));
        found.count += 1;
        found.pages.entry(path).or_default().insert(if is_path { "path" } else { "basename" });
        if found.pages.len() > limits.pages {
            return Err(Citations);
        }
    }
    Ok(found)
}

impl Inbound {
    pub fn paths(&self) -> impl Iterator<Item = &String> {
        self.pages.keys()
    }

    /// The source stays where it is: only the captured pages are told, for no other could keep an old link.
    pub fn stay(&self, reader: &Reader, limits: Limits) -> Result<Outcome, Reason> {
        let mut outcome = Outcome::default();
        for (page, forms) in &self.pages {
            if is_captured(reader, page)? {
                // Python leaves out a page that it cannot read.
                String::from_utf8(bytes(reader, page, limits)?).map_err(|_| PageUnported)?;
                outcome.keep(page, forms.iter().copied());
            }
        }
        Ok(outcome)
    }
}

impl Outcome {
    fn keep<'f>(&mut self, page: &str, forms: impl Iterator<Item = &'f str>) {
        for form in forms {
            self.unchanged.entry(form.to_owned()).or_default().push(page.to_owned());
        }
    }
}

/// Whether no writer changes the page: it is in a folder of captured text, and no list that a capture writes anew.
fn is_captured(reader: &Reader, page: &str) -> Result<bool, Reason> {
    let vault = &reader.state.vault;
    let mut parts = page.split('/');
    let mut head = fold::casefold(parts.next().unwrap_or_default()).ok_or(PageUnported)?;
    let managed = vault.managed_prefix.trim_end_matches('/');
    if !managed.is_empty() && head == fold::casefold(managed).ok_or(PageUnported)? {
        head = fold::casefold(parts.next().unwrap_or_default()).ok_or(PageUnported)?;
    }
    let is_kept = vault.append_only.iter().any(|folder| folder.eq_ignore_ascii_case(&head));
    Ok(is_kept && page.rsplit('/').next() != Some(INDEX))
}

fn bytes(reader: &Reader, page: &str, limits: Limits) -> Result<Vec<u8>, Reason> {
    if reader.control.late() {
        return Err(Deadline);
    }
    let body: Option<Vec<u8>> = reader
        .conn
        .prepare_cached("SELECT body FROM store_pages WHERE path = ?")
        .and_then(|mut statement| statement.query_row([page], |row| row.get(0)).optional())
        .map_err(reader.fail(StoreError))?;
    // A page beside the store has only its file.
    let body = body.ok_or(LinksBehind)?;
    if body.len() > limits.page_bytes { Err(PageUnported) } else { Ok(body) }
}

impl Moves {
    /// The source gets another place (`reclassify_source._referrer_outcome`). A page is told by what the move does to it:
    /// it is rewritten, or it is captured text that keeps its bytes.
    pub fn go(
        &self,
        reader: &Reader,
        inbound: &Inbound,
        names: &Names,
        [old, new]: [&str; 2],
        text: &str,
        limits: Limits,
    ) -> Result<Outcome, Reason> {
        self.is_alone(reader, old)?;
        if self.shuts || !read::served_path(new, reader.state) {
            return Err(PageUnported);
        }
        let below = old.strip_prefix(&reader.state.vault.managed_prefix).unwrap_or(old);
        let mut pages = self.naming(reader, below, limits)?;
        pages.extend(inbound.pages.keys().cloned());
        pages.remove(old);
        if pages.len() > limits.pages {
            return Err(Citations);
        }
        let mut outcome = Outcome::default();
        let mut are_names_plain = false;
        for page in &pages {
            let linking = String::from_utf8(bytes(reader, page, limits)?).map_err(|_| PageUnported)?;
            // Line ends and marks that Python may read otherwise.
            if !read::plain_text(&linking) {
                return Err(PageUnported);
            }
            let is_linked = names.are_linked_in(&linking)?;
            let is_mentioned = mentions(&linking, [old, below])?;
            if is_mentioned && !are_names_plain {
                no_longer_name(reader, old)?;
                are_names_plain = true;
            }
            if !is_captured(reader, page)? {
                if is_linked || is_mentioned {
                    outcome.rewritten.push(page.clone());
                }
            } else if is_linked {
                return Err(Citations);
            } else {
                outcome.keep(page, is_mentioned.then_some(self.mention.as_str()).into_iter());
                outcome.keep(page, inbound.pages.get(page).into_iter().flatten().copied());
            }
            if is_linked || is_mentioned {
                outcome.shown.insert(page.clone());
            }
        }
        let mut refuse = |code: &str, path: &str, reason: String| {
            outcome.refusals.push(J::obj([
                ("code", J::str(code)),
                ("path", J::str(path)),
                ("reason", J::str(reason)),
            ]));
        };
        if names.are_linked_in(text)? {
            refuse("APPEND_ONLY", old, "the source links itself by its path, and its own bytes cannot change".to_owned());
        }
        // The store alone says whether a page is there. A name in another letter case is another one.
        let is_taken = reader.stored(new)?;
        if is_taken {
            refuse("DEST_EXISTS", new, format!("another page already occupies {new}"));
            outcome.shown.insert(new.to_owned());
        }
        if outcome.refusals.is_empty() {
            outcome.digest = Some(digest(old, new));
        }
        Ok(outcome)
    }

    /// No file moves with the page (`move_file.paired_move` is None). Any sign of one gives the call back.
    fn is_alone(&self, reader: &Reader, page: &str) -> Result<(), Reason> {
        let folded = fold::casefold(page).ok_or(PageUnported)?;
        let name = page.strip_suffix(".md").unwrap_or(page);
        if self.originals_apart
            || folded.contains(&self.protected)
            || folded.ends_with(&self.notes_suffix)
            || folded.ends_with(".md.md")
        {
            return Err(PageUnported);
        }
        let root = Path::new(&reader.state.vault.root);
        for beside in [name.to_owned(), format!("{name}{}", self.notes_suffix), format!("{page}.md")] {
            if reader.stored(&beside)? || read::present(&root.join(&beside))? {
                return Err(PageUnported);
            }
        }
        Ok(())
    }

    /// The pages that the catalogue finds for the path (`path_mentions.find_pages`). Each is read before it counts.
    fn naming(&self, reader: &Reader, below: &str, limits: Limits) -> Result<BTreeSet<String>, Reason> {
        if !self.searchable {
            return Err(IndexMissing);
        }
        let query = fold::lower(below).ok_or(PageUnported)?;
        let words: Vec<&str> = query.split(is_space).filter(|word| !word.is_empty()).collect();
        let long: Vec<String> =
            words.iter().filter(|word| word.chars().count() >= TRIGRAM).map(|word| format!("\"{word}\"")).collect();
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
        // Two more than there may be: the page itself may be one.
        sql.push_str(" LIMIT ?");
        values.push(Value::Integer(limits.pages as i64 + 2));
        let fail = reader.fail(StoreError);
        let mut statement = reader.conn.prepare_cached(&sql).map_err(&fail)?;
        let found = statement.query_map(params_from_iter(values), |row| row.get(0)).and_then(Iterator::collect);
        found.map_err(fail)
    }
}

/// Whether the body of a page names the moved file by one of its two paths, outside an address of the web
/// (`path_mentions._rename`).
fn mentions(text: &str, paths: [&str; 2]) -> Result<bool, Reason> {
    let body = body_start(text);
    for path in paths {
        for (at, _) in text.match_indices(path).filter(|(at, _)| *at >= body) {
            let mut after = text[at + path.len()..].chars();
            let before = text[..at].chars().next_back();
            let joins = |c: Option<char>, marks: &str| match c {
                None => Ok(false),
                Some(c) if !c.is_ascii() && fold::recent(c) => Err(PageUnported),
                Some(c) => Ok(c == '_' || is_alnum(c) || marks.contains(c)),
            };
            let next = after.next();
            let is_part = joins(before, "/\\.-")? || joins(next, "/\\-")? || next == Some('.') && joins(after.next(), "")?;
            if is_part {
                continue;
            }
            if !shown::origins(text).is_empty() {
                return Err(PageUnported);
            }
            let token = text[..at].rfind(|c| OPENERS.contains(&c) || c == '\'').map_or(0, |opener| opener + 1);
            if !is_address(&text[token..at])? {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

/// Where the body starts in a text of plain lines (`vault._FM_PATTERN`): behind a header that ends, else at the front.
pub(crate) fn body_start(text: &str) -> usize {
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
pub(crate) fn is_address(token: &str) -> Result<bool, Reason> {
    let Some((scheme, rest)) = token.split_once(':') else { return Ok(false) };
    let is_scheme = scheme.starts_with(|c: char| c.is_ascii_alphabetic())
        && scheme.chars().all(|c| c.is_ascii_alphanumeric() || "+-.".contains(c));
    let Some(host) = rest.strip_prefix("//").filter(|_| is_scheme) else { return Ok(false) };
    let host = host.split(['/', '?', '#']).next().unwrap_or_default();
    if !host.is_ascii() || host.contains(['[', ']']) { Err(PageUnported) } else { Ok(!host.is_empty()) }
}

/// No file beside the page has a longer name that starts with the page's, which a mention could mean instead.
fn no_longer_name(reader: &Reader, page: &str) -> Result<(), Reason> {
    let path = Path::new(&reader.state.vault.root).join(page);
    let (Some(folder), Some(name)) = (path.parent(), path.file_name()) else { return Err(VaultLayout) };
    for entry in fs::read_dir(folder).map_err(|_| VaultLayout)? {
        if reader.control.late() {
            return Err(Deadline);
        }
        let other = entry.map_err(|_| VaultLayout)?.file_name();
        if other != name && other.as_encoded_bytes().starts_with(name.as_encoded_bytes()) {
            return Err(PageUnported);
        }
    }
    Ok(())
}

/// `pointer_write.preview_digest_from_hashes` for one move that changes no captured page.
fn digest(old: &str, new: &str) -> String {
    let moves = J::Arr(vec![J::Arr(vec![J::str(old), J::str(new)])]);
    let payload = J::obj([("moves", moves), ("writes", J::Arr(Vec::new()))]);
    sha256::hex_digest(pyjson::dumps(&payload, pyjson::SORTED).as_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_link_names_the_source_only_by_its_path() {
        let names = Names::of("Shelf/Sources/Books/planes.md", "Shelf/");
        for (text, expected) in [
            ("[[Sources/Books/planes]]", true), ("[[ Shelf/Sources/Books/planes.MD #Soles|x]]", true),
            ("[[planes]]", false), ("`[[Sources/Books/planes]]`", false), ("[[sources/books/planes]]", false),
            ("[[Sources/Books/planes.md.md]]", false), ("Sources/Books/planes.md", false),
        ] {
            assert_eq!(names.are_linked_in(text), Ok(expected), "{text}");
        }
        let carrier = "<!-- exomem-origin [[Sources/Books/planes]] -->";
        assert_eq!(names.are_linked_in(carrier), Err(PageUnported));
    }

    #[test]
    fn a_mention_is_the_whole_path_in_a_body() {
        let paths = ["Shelf/Books/a.md", "Books/a.md"];
        for (text, expected) in [
            ("See Books/a.md.", Ok(true)), ("`Shelf/Books/a.md`", Ok(true)), ("[x](Books/a.md)", Ok(true)),
            ("xBooks/a.md", Ok(false)), ("Old/Books/a.md", Ok(false)), ("Books/a.md.bak", Ok(false)),
            ("Books/a.md-2", Ok(false)), ("éBooks/a.md", Ok(false)), ("Books/a.md. Then", Ok(true)),
            ("---\nfile: Books/a.md\n---\n", Ok(false)), ("---\n---\nBooks/a.md", Ok(true)),
            ("---\nfile: Books/a.md\n", Ok(true)), ("https://example.org/?at=Books/a.md", Ok(false)),
            ("note:Books/a.md", Ok(true)), ("https://?at=Books/a.md", Ok(true)),
            ("https://[::1]?at=Books/a.md", Ok(true)), ("https://é.example?at=Books/a.md", Err(PageUnported)),
        ] {
            assert_eq!(mentions(text, paths), expected, "{text}");
        }
    }
}
