//! The links of a row: how a new one is stored, and the index that finds a row by what it links to
//! (`record_inputs._canonical_links`, `reference_index.maintain`).
//!
//! A link that is a reference names its page or row already, so it takes the stored scheme and nothing else. A title or
//! a path becomes the reference of the one page that it names (`link_values.LinkValues`), and the reply says what was
//! stored in its place or why it was stored as written.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};

use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use super::Save;
use crate::derive::inputs::{is_markdown, Layout, Unplaced};
use crate::derive::resolve::{Found, Names};
use crate::derive::unicode::{require_assigned, strip, Version};
use crate::edge::text::fields::claim;
use crate::json::J;
use crate::links::{emitted, stored, unschemed, SCHEMES};
use crate::loose::{title_of_bytes, Title};
use crate::model::PageRef;
use crate::note::links::repr;
use crate::note::{back, require};
use crate::protocol::Reason::{CollectionShape, DerivationBehind, NameUnresolved, RegistrySkew};
use crate::read::canonical_uuid;
use crate::records::{Kind, Spec};
use crate::save::Refusal;

/// The namespace of a page's reference and of a row's, each with the word that the index has for it
/// (`reference_index.link_match`).
const PAGE: (&str, &str) = ("memory/", "memory");
const ROWS: [(&str, &str); 2] = [("record/", "record"), ("plan/", "plan")];
/// `reference_index.UNINDEXED`.
const UNINDEXED: &str = "unindexed:";
/// `link_values.UNRESOLVED`.
const UNRESOLVED: &str = "LINK_UNRESOLVED";

/// `context_refs.stored_values`, by which Python tells whether a write changes anything.
pub fn stored_values(value: &J) -> J {
    match value {
        J::Str(text) => J::Str(stored(text)),
        J::Arr(items) => J::Arr(items.iter().map(stored_values).collect()),
        J::Obj(entries) => J::Obj(entries.iter().map(|(name, value)| (name.clone(), stored_values(value))).collect()),
        value => value.clone(),
    }
}

/// The id of the page that a reference names, for a reference that has only one spelling in its scheme.
pub fn page(text: &str) -> Option<&str> {
    unschemed(text)?.strip_prefix(PAGE.0).filter(|id| canonical_uuid(id))
}

/// `reference_index.link_match`: what the index finds a page or a row by.
fn matched(text: &str) -> Option<String> {
    if let Some(id) = page(text) {
        return Some(format!("{}:{id}", PAGE.1));
    }
    let rest = unschemed(text)?;
    let (word, named) = ROWS.iter().find_map(|(space, word)| Some((word, rest.strip_prefix(space)?)))?;
    let (collection, key) = named.split_once('/')?;
    (canonical_uuid(collection) && canonical_uuid(key)).then(|| format!("{word}:{named}"))
}

/// Whether the field is a link or a list of them (`structured_collections._link_spec`). Python resolves no link that is
/// inside an object, and has no index of one.
fn is_link(spec: &Spec) -> bool {
    spec.kind == Kind::Link || (spec.kind == Kind::Array && spec.items.as_deref().is_some_and(is_link))
}

/// Whether the field, or a part of it, names rows of another collection.
fn refers(spec: &Spec) -> bool {
    spec.references.is_some()
        || spec.items.as_deref().is_some_and(refers)
        || spec.properties.iter().flatten().any(|(_, spec)| refers(spec))
}

/// `state.links` of the frame (`save_state_links.py`): what the links and the marks of a row need of the vault.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    layout: Layout,
    /// The page that every save adds a line to.
    log: String,
    /// The pages that a link may name and that have no row, each with its title. Null where nobody looked for them, which
    /// takes a walk of the vault: the row that needs them asks.
    loose: Option<BTreeMap<String, String>>,
    /// Whether a removed page may still be there, which no caller sees.
    has_tombstones: bool,
    /// The most notes of one kind in a reply, and the most pages that a warning names.
    most_notes: usize,
    most_candidates: usize,
    /// The sensitivity classes that a row may be given, and those that it may only keep.
    pub classes: Vec<String>,
    pub kept_classes: Vec<String>,
    /// What the policy does with the classes of a new row, in the order of the reply, or none where that depends on the
    /// classes.
    pub disclosure: Option<Vec<(String, Value)>>,
    /// The roles that a piece of a plan's evidence may have.
    pub roles: Vec<String>,
}

/// What a title or a path names.
#[derive(Clone, PartialEq)]
enum Named {
    /// The reference of its page, as a store keeps it.
    Page(String),
    /// Several pages, in order.
    Several(Vec<String>),
    Nothing,
}

/// The links that one call gives, and what became of each (`link_values.LinkValues`).
pub struct Links {
    pub rules: Rules,
    vault: PathBuf,
    version: Version,
    /// The text for which the state lacks the loose pages.
    unplaced: Unplaced,
    /// What each title or path was found to name.
    asked: Vec<(String, Named)>,
    /// The warning of each field and value that was stored as written.
    warned: Vec<((String, String), String)>,
    /// The field of each such value that names no page.
    without_page: Vec<String>,
    /// The field, the value and the reference that was stored in its place.
    changed: Vec<(String, String, String)>,
}

impl Links {
    pub fn new(rules: Rules, vault: PathBuf, unicode: &str, unplaced: Unplaced) -> Result<Links, Refusal> {
        let version = Version::try_from(unicode.to_owned()).map_err(|_| back(RegistrySkew))?;
        Ok(Links {
            rules, vault, version, unplaced, asked: Vec::new(), warned: Vec::new(), without_page: Vec::new(),
            changed: Vec::new(),
        })
    }

    /// The value of a field as it is stored. `is_given` tells whether the call gives it, even if it gives what the row
    /// holds. A link in the key of a row names no title, as the key would change with it.
    pub fn canonical(
        &mut self, store: &Connection, name: &str, spec: &Spec, value: &J, is_given: bool, is_key: bool,
    ) -> Result<J, Refusal> {
        // A field that names rows of another collection has an index of its own.
        require(!refers(spec), CollectionShape)?;
        if !is_given || !is_link(spec) {
            Ok(value.clone())
        } else if is_key {
            Ok(stored_values(value))
        } else {
            self.spelled(store, name, value)
        }
    }

    fn spelled(&mut self, store: &Connection, name: &str, value: &J) -> Result<J, Refusal> {
        match value {
            J::Str(text) if text.is_empty() || matched(text).is_some() => Ok(J::Str(stored(text))),
            J::Str(text) => self.titled(store, name, text).map(J::Str),
            J::Arr(items) => items.iter().map(|item| self.spelled(store, name, item)).collect::<Result<_, _>>().map(J::Arr),
            value => Ok(value.clone()),
        }
    }

    fn titled(&mut self, store: &Connection, name: &str, text: &str) -> Result<String, Refusal> {
        let named = match self.asked.iter().find(|(asked, _)| asked == text) {
            Some((_, named)) => named.clone(),
            None => {
                let named = self.look(store, text)?;
                self.asked.push((text.to_owned(), named.clone()));
                named
            }
        };
        let (kind, said) = match named {
            Named::Page(reference) => {
                if !self.changed.iter().any(|(field, value, _)| field == name && value == text) {
                    self.changed.push((name.to_owned(), text.to_owned(), reference.clone()));
                }
                return Ok(reference);
            }
            Named::Several(pages) => {
                let pages = pages.iter().take(self.rules.most_candidates).map(String::as_str).collect::<Vec<_>>().join(", ");
                let said = format!(
                    "names several pages you can read ({pages}); it was stored as written. Use a page ref or a path."
                );
                ("LINK_AMBIGUOUS", said)
            }
            Named::Nothing => {
                let said = "names no page you can read that has a stable ref; it was stored as written.";
                (UNRESOLVED, said.to_owned())
            }
        };
        let at = (name.to_owned(), text.to_owned());
        if !self.warned.iter().any(|(warned, _)| *warned == at) {
            self.warned.push((at, format!("{kind}: field {} value {} {said}", repr(name)?, repr(text)?)));
            if kind == UNRESOLVED {
                self.without_page.push(name.to_owned());
            }
        }
        Ok(text.to_owned())
    }

    /// What a text that is no reference names (`_LinkProjector.resolve`). Python answers for a heading, an alias, a page
    /// without an identity, and every text that may mean more than a title or the path of a page.
    fn look(&self, store: &Connection, text: &str) -> Result<Named, Refusal> {
        let raw = strip(text);
        let name = raw.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).map_or(raw, strip);
        let is_odd = |part: &str| part.is_empty() || part.starts_with('.') || strip(part) != part;
        let is_plain = !name.contains(['[', ']', '|', '#', '\\'])
            && !name.contains("://")
            && name.as_bytes().get(1) != Some(&b':')
            && !name.chars().any(char::is_control)
            && !name.split('/').any(is_odd);
        require(is_plain && !self.rules.has_tombstones, CollectionShape)?;
        require_assigned(self.version, name)?;
        let key = name.strip_suffix(".md").unwrap_or(name);
        require(!is_odd(key) && !key.ends_with('/') && !is_markdown(key), CollectionShape)?;
        let layout = &self.rules.layout;
        let paths = [format!("{key}.md"), format!("{}.md", layout.join(key))];

        self.settled(store)?;
        let Some(loose) = &self.rules.loose else {
            self.unplaced.add(text);
            return Err(Refusal::Unplaced);
        };
        let mut names = Names::over(store)?;
        for (path, title) in loose {
            names.add(path, title, layout);
        }
        let found = match names.find(name, layout)? {
            Found::Pages(_, pages) => pages,
            Found::Nothing(_) => Vec::new(),
        };
        require(!found.iter().chain(&paths).any(|path| loose.contains_key(path)), NameUnresolved)?;
        let mut held = None;
        for path in &paths {
            if held.is_none() && is_stored(store, path)? {
                held = Some(path);
            }
        }
        // A file that is no page may be linked by its name. Python keeps that name, and its reply says nothing of it.
        if held.is_none() && Path::new(name).extension().is_some() {
            let files = [name.to_owned(), layout.join(name)];
            require(!files.iter().any(|file| self.vault.join(file).symlink_metadata().is_ok()), NameUnresolved)?;
        }
        // A path names the page that is there, and no title. Python also follows one that its page has left.
        let is_exact = found.iter().eq(held);
        require(if key.contains('/') { is_exact } else { !found.is_empty() || held.is_none() }, NameUnresolved)?;
        match found.as_slice() {
            [] => {
                // A file that nobody listed.
                require(!paths.iter().any(|path| self.vault.join(path).symlink_metadata().is_ok()), NameUnresolved)?;
                Ok(Named::Nothing)
            }
            [path] => {
                let id = identity(store, path)?.ok_or_else(|| back(CollectionShape))?;
                // Python takes the id from the page's file, which another program may have changed or taken away. The
                // file of a collection's page may be behind the store, with the same id.
                let page = PageRef::new(path.clone()).ok_or_else(|| back(CollectionShape))?;
                let file = fs::read(self.vault.join(path)).map_err(|_| back(NameUnresolved))?;
                require(claim(&page, &file).is_ok_and(|held| held == id), NameUnresolved)?;
                Ok(Named::Page(format!("{}{}{id}", SCHEMES[0], PAGE.0)))
            }
            _ => Ok(Named::Several(found)),
        }
    }

    /// Refuses while a page waits for its rows that could take a name or give one up. The page of a collection waits after
    /// each save of a row, and keeps its title.
    fn settled(&self, store: &Connection) -> Result<(), Refusal> {
        let mut waiting = store.prepare(
            "SELECT q.path,s.body,k.title_key,q.claim IS NOT NULL \
             AND EXISTS(SELECT 1 FROM projection_state v WHERE v.path=q.path) \
             AND EXISTS(SELECT 1 FROM pages p WHERE p.path=q.path AND p.in_vault=1) FROM store_derivation_queue q \
             LEFT JOIN store_pages s ON s.path=q.path LEFT JOIN wikilink_keys k ON k.path=q.path",
        )?;
        let mut waiting = waiting.query([])?;
        while let Some(page) = waiting.next()? {
            let (path, body, title): (String, Option<Vec<u8>>, Option<String>) = (page.get(0)?, page.get(1)?, page.get(2)?);
            if !is_markdown(&path) || path == self.rules.log {
                continue;
            }
            let now = title_of_bytes(&path, &body.unwrap_or_default(), &|| true)?;
            require(page.get(3)? && title.is_some_and(|title| now == Title::Key(title)), DerivationBehind)?;
        }
        Ok(())
    }

    /// Whether each title and path still names what it named for the decision.
    pub fn stand(&self, tx: &Connection) -> bool {
        self.asked.iter().all(|(text, named)| self.look(tx, text).is_ok_and(|now| now == *named))
    }

    /// `LinkValues.notes`: what the reply says of the links beside the receipt.
    pub fn notes(&self) -> Vec<(String, J)> {
        let most = self.rules.most_notes;
        let mut notes = Vec::new();
        if !self.warned.is_empty() {
            let mut warnings: Vec<J> = self.warned.iter().take(most).map(|(_, said)| J::str(said)).collect();
            if self.warned.len() > most {
                let more = self.warned.len() - most;
                warnings.push(J::Str(format!("{UNRESOLVED}: {more} more link values were stored as written")));
            }
            notes.push((super::WARNINGS.to_owned(), J::Arr(warnings)));
        }
        if !self.without_page.is_empty() {
            let fields = self.without_page.iter().take(most).map(J::str).collect();
            notes.push(("links_without_page".to_owned(), J::Arr(fields)));
        }
        if !self.changed.is_empty() {
            let shown = self.changed.iter().take(most).map(|(field, value, reference)| {
                J::obj([("field", J::str(field)), ("supplied", J::str(value)), ("stored", J::Str(emitted(reference)))])
            });
            let count = J::Int(self.changed.len() as i64);
            notes.push(("canonical_links".to_owned(), J::obj([("count", count), ("items", J::Arr(shown.collect()))])));
        }
        notes
    }
}

fn is_stored(store: &Connection, path: &str) -> rusqlite::Result<bool> {
    store.query_row("SELECT EXISTS(SELECT 1 FROM store_pages WHERE path=?)", [path], |row| row.get(0))
}

/// The id of the page, where it has one that no other page has or waits for.
fn identity(store: &Connection, path: &str) -> Result<Option<String>, Refusal> {
    let id = "SELECT exomem_id FROM identities WHERE path=? AND status='valid'";
    let id: Option<String> = store.query_row(id, [path], |row| row.get(0)).optional()?.flatten();
    let Some(id) = id.filter(|id| canonical_uuid(id)) else { return Ok(None) };
    let others = "SELECT EXISTS(SELECT 1 FROM identities WHERE exomem_id=?1 AND status='valid' AND path!=?2) \
                  OR EXISTS(SELECT 1 FROM store_derivation_queue WHERE claim=?1)";
    let is_shared: bool = store.query_row(others, [&id, path], |row| row.get(0))?;
    Ok((!is_shared).then_some(id))
}

/// `reference_index.maintain`: the entries of one row, in place of those that it had. A row that the index has not come
/// to yet gets none, and the pass that builds the index adds them.
pub fn maintain(tx: &Connection, save: &Save, row: i64) -> Result<(), Refusal> {
    fn of<'v>(values: &'v [(String, J)], name: &str) -> Option<&'v J> {
        values.iter().find(|(field, _)| field == name).map(|(_, value)| value)
    }
    let id = &save.target.found.id;
    for (name, spec) in &save.target.found.fields {
        // A field that names other rows has no value here, so it may have no entry that would have to go.
        require(!refers(spec) || !holds(tx, row, name)?, CollectionShape)?;
        if !is_link(spec) {
            continue;
        }
        let value = of(&save.values, name);
        tx.execute("DELETE FROM item_references WHERE row_id=? AND field_path=?", params![row, name])?;
        let state = "SELECT target_id='',ready OR built_through>=?3 FROM item_reference_state \
                     WHERE collection_id=?1 AND field_path=?2";
        let state: Option<(bool, bool)> =
            tx.query_row(state, params![id, name, row], |row| Ok((row.get(0)?, row.get(1)?))).optional()?;
        let Some((is_of_links, is_reached)) = state else { continue };
        require(is_of_links, CollectionShape)?;
        let Some(value) = value.filter(|_| is_reached) else { continue };
        let mut insert =
            tx.prepare("INSERT INTO item_references(collection_id,field_path,match,row_id) VALUES(?,?,?,?)")?;
        for entry in entries(value)? {
            insert.execute(params![id, name, entry, row])?;
        }
    }
    Ok(())
}

fn holds(tx: &Connection, row: i64, name: &str) -> rusqlite::Result<bool> {
    let held = "SELECT EXISTS(SELECT 1 FROM item_references WHERE row_id=? AND (field_path=? OR field_path LIKE ?||'.%'))";
    tx.query_row(held, params![row, name, name], |row| row.get(0))
}

/// `reference_index._entries` of a link field: what each distinct reference is found by, and one tally of the texts that
/// are none.
fn entries(value: &J) -> Result<BTreeSet<String>, Refusal> {
    let (mut texts, mut found, mut unindexed) = (BTreeSet::new(), BTreeSet::new(), 0);
    collect(value, &mut texts);
    for text in texts {
        match matched(text) {
            Some(entry) => {
                found.insert(entry);
            }
            // Python reads more spellings of a reference than the one that it writes.
            None => {
                require(unschemed(strip(text)).is_none(), CollectionShape)?;
                unindexed += 1;
            }
        }
    }
    if unindexed > 0 {
        found.insert(format!("{UNINDEXED}{unindexed}"));
    }
    Ok(found)
}

fn collect<'a>(value: &'a J, texts: &mut BTreeSet<&'a str>) {
    match value {
        J::Str(text) if !text.is_empty() => {
            texts.insert(text);
        }
        J::Arr(items) => items.iter().for_each(|item| collect(item, texts)),
        _ => {}
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ID: &str = "0e4a3b56-1f0c-4a55-8c53-0a55d5d1a001";

    fn links() -> Links {
        links_beside(serde_json::json!({}), Unplaced::default())
    }

    fn links_beside(loose: Value, unplaced: Unplaced) -> Links {
        let rules = serde_json::from_value(serde_json::json!({
            "layout": {"prefix": "Knowledge Base/", "outside": [], "curated": []}, "log": "Knowledge Base/log.md",
            "loose": loose, "has_tombstones": false, "most_notes": 2, "most_candidates": 3, "classes": [],
            "kept_classes": [], "disclosure": null, "roles": [],
        }));
        Links::new(rules.unwrap(), PathBuf::new(), "16.0.0", unplaced).ok().unwrap()
    }

    #[test]
    fn a_title_asks_for_the_loose_pages_and_no_reference_does() {
        let store = Connection::open_in_memory().unwrap();
        let empty = "CREATE TABLE store_derivation_queue(path,claim); CREATE TABLE projection_state(path);\
                     CREATE TABLE pages(path,in_vault); CREATE TABLE store_pages(path,body);\
                     CREATE TABLE wikilink_keys(path,title_key);";
        store.execute_batch(empty).unwrap();
        let unplaced = Unplaced::default();
        let mut links = links_beside(Value::Null, unplaced.clone());
        assert!(links.spelled(&store, "home", &J::Str(format!("exomem://memory/{ID}"))).is_ok());
        // What is Python's in any case takes no walk.
        assert!(links.spelled(&store, "home", &J::str("[[Quay#Berths]]")).is_err());
        assert!(unplaced.is_empty());
        let asked = links.spelled(&store, "home", &J::str("[[Quay]]"));
        assert!(matches!(asked, Err(Refusal::Unplaced)));
        assert_eq!(unplaced.list(), ["[[Quay]]"]);
    }

    #[test]
    fn a_reference_takes_the_stored_scheme_and_every_other_text_goes_back() {
        // A store without a table: nothing here may be looked up.
        let store = Connection::open_in_memory().unwrap();
        for scheme in ["exomem", "evermatter", "EverMatter"] {
            for rest in [format!("memory/{ID}"), format!("record/{ID}/{ID}"), format!("plan/{ID}/{ID}")] {
                let value = J::Str(format!("{scheme}://{rest}"));
                assert_eq!(links().spelled(&store, "home", &value).ok(), Some(J::Str(format!("exomem://{rest}"))));
            }
        }
        for other in [
            "[[Quay#Berths]]", "Quay|x", "a//b", "/Quay", "Notes\\Quay", "C:Quay", "../Quay", "[[]]", " ", &format!(" exomem://memory/{ID}"), &format!("exomem://memory/{}", ID.to_uppercase()),
            &format!("exomem://Memory/{ID}"), &format!("exomem://record/{ID}/a%20key"), "exomem://vault/Quay",
        ] {
            assert!(links().spelled(&store, "home", &J::str(other)).is_err(), "{other}");
        }
    }

    #[test]
    fn the_notes_of_a_reply_end_with_a_count_of_the_rest() {
        let mut links = links();
        links.asked = ["Gone", "Lost", "it's"].map(|name| (name.to_owned(), Named::Nothing)).into();
        let store = Connection::open_in_memory().unwrap();
        let value = J::Arr(["it's", "Gone", "Lost", "Gone"].map(J::str).into());
        assert_eq!(links.spelled(&store, "home", &value).ok(), Some(value));
        let notes = J::Obj(links.notes());
        let Some(J::Arr(warnings)) = notes.get("warnings") else { panic!("no warnings") };
        let said = |name| {
            format!("LINK_UNRESOLVED: field 'home' value {name} names no page you can read that has a stable ref; \
                     it was stored as written.")
        };
        assert_eq!(warnings[..2], [J::Str(said("\"it's\"")), J::Str(said("'Gone'"))]);
        assert_eq!(warnings[2], J::str("LINK_UNRESOLVED: 1 more link values were stored as written"));
        assert_eq!(notes.get("links_without_page"), Some(&J::Arr(vec![J::str("home"), J::str("home")])));
    }

    #[test]
    fn the_index_has_one_entry_for_two_spellings_and_one_tally() {
        let texts = [
            &format!("exomem://memory/{ID}"), &format!("evermatter://memory/{ID}"), "[[Quay]]", "[[Quay]]", "Pier", "",
        ];
        let value = J::Arr(texts.iter().map(|text| J::str(*text)).collect());
        let found: Vec<String> = entries(&value).ok().unwrap().into_iter().collect();
        assert_eq!(found, [format!("memory:{ID}"), "unindexed:2".to_owned()]);
        assert!(entries(&J::str(format!("exomem://memory/{ID} "))).is_err());
    }
}
