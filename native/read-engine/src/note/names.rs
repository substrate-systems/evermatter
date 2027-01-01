//! Which page a caller's word names (`page_names.resolve_page`), and which wait for their derived rows.

use rusqlite::{params, Connection, OptionalExtension};

use super::{back, require};
use crate::derive::inputs::{is_markdown, Inputs};
use crate::derive::page::{identity, MEMORY, STORED_MEMORY};
use crate::derive::parse::{lenient_fields, line_feeds, strict_fields};
use crate::derive::resolve::Names;
use crate::derive::scopes::UNKNOWN_CLASS;
use crate::derive::unicode::strip;
use crate::protocol::Reason::{DerivationBehind, NameUnresolved, PageUnported};
use crate::read::{canonical_uuid, head_range, id_head, is_short_id, page_id, HEAD_CHARS};
use crate::save::Refusal;

use super::page::stored;
use super::rules::Rules;

pub struct Resolver<'a> {
    store: &'a Connection,
    inputs: &'a Inputs,
    names: Names<'a>,
}

impl<'a> Resolver<'a> {
    pub fn over(store: &'a Connection, inputs: &'a Inputs, rules: &Rules) -> Result<Resolver<'a>, Refusal> {
        let mut names = Names::over(store)?;
        for (path, (title, _)) in &rules.loose {
            names.add(path, title.as_deref().unwrap_or_default(), &inputs.layout);
        }
        Ok(Resolver { store, inputs, names })
    }

    pub fn names(&self) -> &Names<'a> {
        &self.names
    }

    /// Lets a word name a page that this save makes.
    pub fn add(&mut self, path: &str, title: &str) {
        self.names.add(path, title, &self.inputs.layout);
    }

    /// The path of the one page that `written` names. A word that Python reads in a wider search gives the call back.
    pub fn page(&self, written: &str) -> Result<String, Refusal> {
        let name = strip(written);
        if let Some((path, _)) = referred(self.store, name)? {
            return Ok(path);
        }
        require(is_plain(name), NameUnresolved)?;
        for path in [name.to_owned(), self.inputs.layout.join(name)] {
            for path in [path.clone(), format!("{}.md", path.strip_suffix(".md").unwrap_or(&path))] {
                require(!self.inputs.loose_files.contains(&path), NameUnresolved)?;
                if stored(self.store, &path)?.is_some() {
                    return Ok(path);
                }
            }
        }
        if is_short_id(name) {
            let (path, _) = short(self.store, name)?;
            // An id also says which text the caller read, and Python tells pages apart by it.
            let page = stored(self.store, &path)?.ok_or_else(|| back(NameUnresolved))?;
            let id = self.settled_id(&path)?;
            require(page_id(id.as_deref(), &path, &page.base.sha256) == name, NameUnresolved)?;
            return Ok(path);
        }
        require(!name.contains('/'), NameUnresolved)?;
        let titled = self.names.titled(name)?;
        let mut found = if titled.is_empty() { self.names.stemmed(name)? } else { titled };
        require(found.len() == 1 && !self.inputs.loose_files.contains(&found[0]), NameUnresolved)?;
        Ok(found.remove(0))
    }

    fn settled_id(&self, path: &str) -> Result<Option<String>, Refusal> {
        id_at(self.store, path)
    }
}

/// The id of the page at `path`.
pub fn id_at(store: &Connection, path: &str) -> Result<Option<String>, Refusal> {
    let id = store.query_row("SELECT exomem_id FROM identities WHERE path = ?", [path], |row| row.get(0));
    Ok(id.optional()?.flatten())
}

/// The path and the id of the page that a memory reference names. None for a text that is none.
pub fn referred(store: &Connection, name: &str) -> Result<Option<(String, String)>, Refusal> {
    let Some(id) = [MEMORY, STORED_MEMORY].iter().find_map(|scheme| name.strip_prefix(scheme)) else { return Ok(None) };
    require(canonical_uuid(id), NameUnresolved)?;
    owner(store, id, |held| held == id).map(Some)
}

/// The path and the id of the page that the short id `name` names, whichever text of the page it was given for.
pub fn short(store: &Connection, name: &str) -> Result<(String, String), Refusal> {
    let head = &name[..HEAD_CHARS];
    owner(store, &head_range(head).0, |held| id_head(Some(held), "") == head)
}

/// The one page whose id starts with `leading` and passes `is_it`, among the rows and the claims of waiting pages, with
/// that id.
fn owner(store: &Connection, leading: &str, is_it: impl Fn(&str) -> bool) -> Result<(String, String), Refusal> {
    let mut rows = store.prepare(
        "SELECT path, exomem_id FROM identities \
         WHERE status = 'valid' AND exomem_id >= ?1 AND exomem_id < ?1 || 'g' \
         UNION SELECT path, claim FROM store_derivation_queue \
         WHERE operation = 'derive' AND claim >= ?1 AND claim < ?1 || 'g'",
    )?;
    let mut rows = rows.query([leading])?;
    let mut found = Vec::new();
    while let Some(row) = rows.next()? {
        let id: String = row.get(1)?;
        if is_it(&id) {
            found.push((row.get(0)?, id));
        }
    }
    require(found.len() == 1, NameUnresolved)?;
    Ok(found.remove(0))
}

/// Whether Python takes the word for a path, an id or a title, with no other meaning in it.
pub(crate) fn is_plain(name: &str) -> bool {
    let has_mark = name.contains(['\\', '#', '|']) || name.contains("://") || name.contains("[[");
    let is_odd = name.split('/').any(|part| matches!(part, "" | "." | "..")) || name.chars().any(char::is_control);
    // A file of another kind outside the store goes before a title.
    let ending = name.rsplit_once('.').map_or("", |(_, ending)| ending);
    let is_file = (1..=5).contains(&ending.len()) && ending.bytes().all(|b| b.is_ascii_alphanumeric());
    !(has_mark || is_odd || is_file && !is_markdown(name) && !is_short_id(name))
}

/// The most waiting pages that a save reads before it leaves the call to Python.
const MAX_WAITING: usize = 8;

/// The pages whose rows show an older text. A save adds only lines of its own to the log.
pub fn waiting(store: &Connection, rules: &Rules) -> Result<Vec<String>, Refusal> {
    let mut waiting = store.prepare("SELECT path FROM store_derivation_queue ORDER BY path")?;
    let waiting = waiting.query_map([], |row| row.get(0))?.collect::<Result<Vec<String>, _>>()?;
    Ok(waiting.into_iter().filter(|path| is_markdown(path) && *path != rules.log).collect())
}

/// The most pages with an unreadable header that a save reads before it leaves the call to Python.
const MAX_UNCLEAR: usize = 64;

/// The pages whose header has no strict reading, up to one more than `MAX_UNCLEAR`. Nothing else marks them but the
/// unknown class. A page whose class alone is unknown says so in `label`, and the rows of Records, which can have the
/// class too, have keys that start with a slash, as no page has. The file of a row that Records refused has the class too
/// (`sensitivity_lineage._kept_by_collections`), but it is no page of the store: `Rules::has_torn_file` speaks of it.
fn unclear(store: &Connection) -> Result<Vec<String>, Refusal> {
    let unclear = "SELECT i.key FROM sensitivity_support s JOIN sensitivity_items i USING (item_id) \
                   WHERE s.class = ?1 AND s.basis = 'own' AND i.retired = 0 AND i.label IS NULL \
                   AND i.key NOT GLOB '/*' \
                   AND NOT EXISTS(SELECT 1 FROM projection_state p WHERE p.path = i.key AND p.kind = 'held') LIMIT ?2";
    let mut unclear = store.prepare(unclear)?;
    let unclear = unclear.query_map(params![UNKNOWN_CLASS, MAX_UNCLEAR as i64 + 1], |row| row.get(0))?;
    Ok(unclear.collect::<Result<_, _>>()?)
}

/// Whether the page may have an id that Python's strict reading does not find, as when its header names a key twice.
/// Python then takes the id that its lenient reading finds (`semantic_contract._page_header`), a census that the core does
/// not make.
fn is_torn(text: &str) -> Result<bool, Refusal> {
    let text = line_feeds(text);
    Ok(strict_fields(&text)?.is_none() && identity(&lenient_fields(&text)?)?.present)
}

/// Refuses while a waiting page could change what a name means or how two pages relate: the rows still show its old
/// text. A page whose title stands and that relates to nothing by itself changes neither. Refuses also while a page is
/// torn, one in the trash too: Python then decides which page has the id.
pub fn settled(store: &Connection, inputs: &Inputs, rules: &Rules) -> Result<(), Refusal> {
    let waiting = waiting(store, rules)?;
    require(waiting.len() <= MAX_WAITING, DerivationBehind)?;
    for path in waiting {
        let known = "SELECT title FROM pages WHERE path = ?";
        let title: Option<Option<String>> = store.query_row(known, params![path], |row| row.get(0)).optional()?;
        let (Some(page), Some(title)) = (stored(store, &path)?, title) else { return Err(back(DerivationBehind)) };
        require(!is_torn(&page.text)?, PageUnported)?;
        let is_same = super::page::with(store, &path, page.text, inputs, |page| {
            Ok(Some(&page.title) == title.as_ref() && !super::page::relates(page))
        });
        require(is_same?, DerivationBehind)?;
    }
    require(!rules.has_torn_file, PageUnported)?;
    let unclear = unclear(store)?;
    require(unclear.len() <= MAX_UNCLEAR, PageUnported)?;
    for path in unclear {
        let page = stored(store, &path)?.ok_or_else(|| back(DerivationBehind))?;
        require(!is_torn(&page.text)?, PageUnported)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a vault in which no note is ever saved here, because a row of its Records, the file of a refused row or a
    /// page with a class that the vault does not have counts as a page whose header nobody can read.
    #[test]
    fn only_a_page_without_a_strict_header_is_unclear() {
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(
                "CREATE TABLE sensitivity_items(item_id INTEGER PRIMARY KEY, key TEXT, retired INTEGER, label TEXT);
                 CREATE TABLE sensitivity_support(item_id, class, basis);
                 CREATE TABLE projection_state(path TEXT PRIMARY KEY, kind TEXT);
                 INSERT INTO projection_state VALUES ('Records/held/8.md', 'held'), ('Records/9.md', 'item');
                 INSERT INTO sensitivity_items VALUES (1, '/row/7', 0, NULL), (2, '/history/7', 0, NULL),
                     (3, 'Notes/Labelled.md', 0, '\"tidal\"'), (4, 'Notes/Torn.md', 0, NULL),
                     (5, 'Notes/Gone.md', 1, NULL), (6, 'Notes/Cites.md', 0, NULL), (7, 'Notes/Health.md', 0, NULL),
                     (8, 'Records/held/8.md', 0, NULL), (9, 'Records/9.md', 0, NULL);
                 INSERT INTO sensitivity_support
                     SELECT item_id, '?unknown', 'own' FROM sensitivity_items WHERE item_id NOT IN (6, 7);
                 INSERT INTO sensitivity_support VALUES (6, '?unknown', 'cited'), (7, 'health', 'own');",
            )
            .unwrap();
        assert_eq!(unclear(&store).unwrap(), ["Notes/Torn.md", "Records/9.md"]);
    }
}
