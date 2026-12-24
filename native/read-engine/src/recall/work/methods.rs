//! The units that say how something is done, ranked by their words (`working_set.search_method_units`).
//!
//! The worker counts words over every unit of the pages that a task may lead to and ranks the methods among them. The
//! units of a page are read again when the page is written.

use std::cell::Cell;
use std::collections::{HashMap, HashSet};
use std::sync::Arc;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use crate::protocol::Reason;
use crate::search::{query::space, words};
use crate::store::Control;
use crate::search::units::{self, Form, Unit, Vocabulary, label};

use super::okapi::{Corpus, Key};

/// A unit: its page, and its row, which gives the page's own order.
type Place = (Arc<str>, i64);

impl Key for Place {
    fn size(&self) -> usize {
        0
    }
}

/// What makes a method. Units that other registries made say nothing here.
#[derive(Clone, PartialEq)]
pub struct Rules {
    pub vocabulary: Vocabulary,
    pub methods: Methods,
}

/// The longest name of a category (`semantic_units._is_valid_category`).
const LONGEST_LABEL: usize = 64;

/// Which units say how something is done (`working_set.method_unit_categories`), by the labels of the category
/// registry.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Methods {
    /// The categories of a method.
    categories: HashSet<String>,
    /// Every label that the registry knows.
    known: HashSet<String>,
    /// Those that stand for the category of a method.
    labels: HashSet<String>,
    /// Those that do so only on pages of some projects or types.
    scoped: HashSet<String>,
    /// A unit has no more categories than this.
    most: usize,
    /// The parser whose reading of a page counts.
    parser_version: i64,
}

impl Methods {
    /// Whether the vault has a category for them at all.
    pub fn wanted(&self) -> bool {
        !self.categories.is_empty()
    }

    fn named(&self, key: &str) -> Result<bool, Reason> {
        if self.scoped.contains(key) { Err(Reason::PageUnported) } else { Ok(self.labels.contains(key)) }
    }

    fn any<'k>(&self, keys: impl IntoIterator<Item = &'k String>) -> Result<bool, Reason> {
        let mut found = false;
        for key in keys {
            found |= self.named(key)?;
        }
        Ok(found)
    }

    /// Whether a unit is a method (`semantic_units._rich_category` and `_selected_category`).
    pub(crate) fn method(&self, unit: &Unit) -> Result<bool, Reason> {
        if unit.form == Form::Compact {
            return self.any(unit.categories.iter().map(|(_, key)| key));
        }
        let written = unit.rows.get("category").filter(|row| !row.is_null());
        if let Some(row) = written {
            if let Some(keys) = self.listed(row.as_str().ok_or(Reason::PageUnported)?)? {
                return self.any(&keys);
            }
        }
        let key = label(&unit.title)?;
        // Only a heading without the row stands for its kind.
        let kind = unit.kind.as_ref().filter(|_| written.is_none() && !self.known.contains(&key));
        Ok(self.named(&key)? || kind.is_some_and(|kind| self.categories.contains(kind)))
    }

    /// The keys of a list of categories, None for a text that is none (`semantic_units.parse_categories`).
    fn listed(&self, row: &str) -> Result<Option<Vec<String>>, Reason> {
        use unicode_properties::{GeneralCategory as Of, GeneralCategoryGroup as Group, UnicodeGeneralCategory};
        if !words::portable(row) {
            return Err(Reason::PageUnported);
        }
        let mut keys = Vec::new();
        for element in row.split(',').map(|element| element.trim_matches(space)) {
            let letter = |c: char| c.general_category_group() == Group::Letter;
            if !element.starts_with(letter) || element.chars().count() > LONGEST_LABEL {
                return Ok(None);
            }
            for c in element.chars() {
                match c.general_category() {
                    Of::DecimalNumber | Of::SpaceSeparator => {}
                    // Python calls some of these digits.
                    Of::OtherNumber => return Err(Reason::PageUnported),
                    _ if letter(c) || c == '_' || c == '-' => {}
                    _ => return Ok(None),
                }
            }
            let key = label(element)?;
            if keys.contains(&key) {
                return Ok(None);
            }
            keys.push(key);
        }
        Ok((keys.len() <= self.most).then_some(keys))
    }
}

struct Page {
    path: Arc<str>,
    /// The page's reference without its scheme, and the `#` that parts it from a unit's name: equal scores stand in
    /// the order of the units' references.
    reference: Box<str>,
    /// The rows of its units, and whether each is a method: None where the port cannot tell.
    units: Vec<(i64, Option<bool>)>,
}

/// The units of the pages that have some, by the page's path.
#[derive(Default)]
pub struct Units {
    corpus: Corpus<Place>,
    pages: HashMap<Arc<str>, Page>,
}

/// A page as the store has it now.
pub struct Read {
    reference: String,
    units: Vec<(i64, Option<bool>, String)>,
}

impl Units {
    pub fn len(&self) -> usize {
        self.corpus.len()
    }

    pub fn frequency(&self, stem: &str) -> usize {
        self.corpus.frequency(stem)
    }

    pub fn bytes(&self) -> u64 {
        const ENTRY: usize = 24;
        let of = |page: &Page| page.path.len() + 2 * page.reference.len() + 16 * page.units.len() + 8 * ENTRY;
        self.corpus.bytes() + self.pages.values().map(of).sum::<usize>() as u64
    }

    /// The pages of the `most` best methods that hold one of `asked`, best first. A page stands once for each method.
    pub fn best(&self, asked: &[String], most: usize) -> Result<Vec<Arc<str>>, Reason> {
        let method = |(path, row): &Place| {
            let units = &self.pages[path].units;
            units.binary_search_by_key(row, |unit| unit.0).map_or(Some(false), |at| units[at].1)
        };
        let doubled = Cell::new(false);
        let alike = |one: &Place, other: &Place| {
            let order = self.pages[&one.0].reference.cmp(&self.pages[&other.0].reference);
            if order.is_eq() && one.0 != other.0 {
                doubled.set(true);
            }
            order.then(one.1.cmp(&other.1))
        };
        let best = self.corpus.best(asked, most, |place| method(place) != Some(false), alike);
        // A unit that may be a method counts only where it would take a place.
        if best.iter().any(|(place, _)| method(place).is_none()) {
            return Err(Reason::PageUnported);
        }
        // Of two pages with one reference, the worker's order depends on how the units of both are named.
        if doubled.get() {
            return Err(Reason::PageUnported);
        }
        Ok(best.into_iter().map(|((path, _), _)| path).collect())
    }

    /// Hold a page's units in the place of what it had. False when there is no room.
    #[must_use]
    pub fn hold(&mut self, path: &str, read: Option<Read>) -> bool {
        self.drop(path);
        let Some(Read { reference, units }) = read.filter(|read| !read.units.is_empty()) else { return true };
        let path: Arc<str> = path.into();
        let reference: Box<str> = reference.into();
        let held = units.iter().map(|(row, method, _)| (*row, *method)).collect();
        self.pages.insert(path.clone(), Page { path: path.clone(), reference, units: held });
        units.into_iter().all(|(row, _, text)| self.corpus.hold((path.clone(), row), &text))
    }

    pub fn drop(&mut self, path: &str) {
        let Some(page) = self.pages.remove(path) else { return };
        for (row, _) in &page.units {
            self.corpus.drop(&(page.path.clone(), *row));
        }
    }
}

/// The units of the page at `path` that have a reference (`lexstore._SelectedUnits.contributions`), None for a page
/// without any row of a unit.
pub fn read(conn: &Connection, rules: &Rules, path: &str, control: &Control) -> Result<Option<Read>, Reason> {
    let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
    let sql = "SELECT u.rowid, u.unit_ref, unit_fts.stemmed FROM semantic_units u \
               JOIN unit_fts ON unit_fts.rowid = u.rowid WHERE u.parent_path = ? AND u.in_kb = 1 ORDER BY u.rowid";
    let mut statement = conn.prepare_cached(sql).map_err(fail)?;
    let rows = statement.query_map([path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?))).map_err(fail)?;
    let rows: Vec<(i64, String, String)> = rows.collect::<rusqlite::Result<_>>().map_err(fail)?;
    if rows.is_empty() {
        return Ok(None);
    }
    let sql = "SELECT p.structure_json, s.sha256, EXISTS (SELECT 1 FROM collections c WHERE c.manifest_path = p.path) \
               FROM pages p LEFT JOIN store_pages s ON s.path = p.path WHERE p.path = ?";
    let (text, stored, manifest): (Option<String>, Option<String>, bool) = conn
        .prepare_cached(sql)
        .and_then(|mut found| found.query_row([path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?))))
        .map_err(fail)?;
    let text = text.ok_or(Reason::ProjectionBehind)?;
    let page = units::of_text(&text, &rules.vocabulary, rules.methods.parser_version)?.ok_or(Reason::ProjectionBehind)?;
    let source = page.source.as_ref().ok_or(Reason::PageUnported)?;
    // The worker names a unit only from a reading of the text that the store holds now.
    if stored.as_ref().map_or(!manifest, |stored| stored != source) {
        return Err(Reason::UnitsBehind);
    }
    let reference = reference(page.parent_ref.as_deref(), path)?;
    let taken = taken(conn, &page, &reference, path).map_err(fail)?;
    let mut named = HashMap::new();
    for unit in &page.units {
        if unit.anchor.as_ref().is_none_or(|anchor| !taken.contains(anchor)) {
            let method = match rules.methods.method(unit) {
                Err(Reason::PageUnported) => None,
                method => Some(method?),
            };
            named.insert(unit.key.as_str(), method);
        }
    }
    let units = rows.into_iter().filter_map(|(row, key, text)| named.remove(key.as_str()).map(|method| (row, method, text)));
    Ok(Some(Read { units: units.collect(), reference }))
}

/// The names that lead to no unit of this page: two units have one, or it still belongs to a unit that the page's
/// address had before (`unit_anchors.shadowed_refs`).
pub(crate) fn taken(conn: &Connection, page: &units::Page, reference: &str, path: &str) -> rusqlite::Result<HashSet<String>> {
    let mut met = HashSet::new();
    let mut taken = HashSet::new();
    for anchor in page.units.iter().filter_map(|unit| unit.anchor.as_ref()) {
        if !met.insert(anchor) {
            taken.insert(anchor.clone());
        }
    }
    let aliases = "SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE name = 'store_unit_aliases')";
    if met.is_empty() || !conn.prepare_cached(aliases)?.query_row([], |row| row.get(0))? {
        return Ok(taken);
    }
    let mut owner = conn.prepare_cached(
        "SELECT u.parent_path, u.anchor, u.parent_ref FROM store_unit_aliases a JOIN store_unit_ids u ON u.id = a.unit_id \
         WHERE a.old_ref = ?",
    )?;
    for anchor in met {
        let of_unit = format!("{reference}{}", quoted(anchor, ""));
        let owned: Option<(String, String, Option<String>)> = owner
            .query_row([format!("{STORED}{of_unit}")], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))
            .optional()?;
        let Some((parent, name, by)) = owned else { continue };
        let by = by.map_or_else(|| vault(&parent), |by| rest(&by).to_owned());
        if parent != path || format!("{by}#{}", quoted(&name, "")) != of_unit {
            taken.insert(anchor.clone());
        }
    }
    Ok(taken)
}

/// The scheme of a reference that the store keeps (`context_refs.STORED_SCHEME`).
const STORED: &str = "exomem://";

fn rest(reference: &str) -> &str {
    reference.split_once("://").map_or(reference, |(_, rest)| rest)
}

/// What the references of a page's units begin with (`semantic_units._effective_parent_ref`).
pub(crate) fn reference(own: Option<&str>, path: &str) -> Result<String, Reason> {
    let Some(own) = own else { return Ok(format!("{}#", vault(path))) };
    let own = rest(own);
    // Python writes an id in one way, whatever way the page has it.
    let id = own.strip_prefix("memory/").ok_or(Reason::PageUnported)?;
    let written = |(at, c): (usize, char)| match at {
        8 | 13 | 18 | 23 => c == '-',
        _ => c.is_ascii_digit() || ('a'..='f').contains(&c),
    };
    (id.len() == 36 && id.char_indices().all(written)).then(|| format!("{own}#")).ok_or(Reason::PageUnported)
}

/// The reference of a page without an id (`context_refs.vault_ref`), without its scheme.
fn vault(path: &str) -> String {
    let path = path.replace('\\', "/");
    format!("vault/{}", quoted(path.trim_matches(crate::search::query::space).trim_start_matches('/'), "/"))
}

/// `urllib.parse.quote`.
pub(crate) fn quoted(text: &str, safe: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for byte in text.bytes() {
        let c = char::from(byte);
        if c.is_ascii_alphanumeric() || "_.-~".contains(c) || (byte.is_ascii() && safe.contains(c)) {
            out.push(c);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn page(reference: &str, units: &[(i64, bool, &str)]) -> Option<Read> {
        let units = units.iter().map(|(row, method, text)| (*row, Some(*method), (*text).to_owned())).collect();
        Some(Read { reference: reference.to_owned(), units })
    }

    /// A unit that is no method would take a method's place, and equal methods would stand by their paths, not by
    /// their references.
    #[test]
    fn methods_rank_among_all_units_and_equal_ones_by_reference() {
        let mut units = Units::default();
        assert!(units.hold("a.md", page("memory/2#", &[(4, true, "splice rope"), (5, false, "splice splice")])));
        assert!(units.hold("b.md", page("memory/1#", &[(9, true, "splice rope")])));
        assert!(units.hold("c.md", page("memory/3#", &[(1, true, "anchor chain"), (2, false, "sail")])));
        let best = |units: &Units, most| {
            let found = units.best(&["splice".to_owned()], most).unwrap();
            found.iter().map(|path| path.to_string()).collect::<Vec<_>>()
        };
        assert_eq!(best(&units, 5), ["b.md", "a.md"]);
        assert_eq!(best(&units, 1), ["b.md"]);
        assert_eq!((units.len(), units.frequency("splice")), (5, 3));
        // A page that was written again leaves nothing of its old units behind.
        assert!(units.hold("b.md", page("memory/1#", &[(9, true, "anchor")])));
        assert_eq!(best(&units, 5), ["a.md"]);
        // Two pages with one id have no order that this port knows, once they score alike.
        assert!(units.hold("d.md", page("memory/1#", &[(11, true, "keel")])));
        assert_eq!(best(&units, 5), ["a.md"]);
        assert!(units.hold("e.md", page("memory/2#", &[(12, true, "splice rope")])));
        assert_eq!(units.best(&["splice".to_owned()], 5), Err(Reason::PageUnported));
        units.drop("e.md");
        assert_eq!(best(&units, 5), ["a.md"]);
    }

    /// One heading in letters that the port cannot read would take the engine from every recall of its vault, or be
    /// left out of the methods unseen.
    #[test]
    fn a_unit_that_may_be_a_method_stops_only_the_recall_that_it_may_lead() {
        let mut units = Units::default();
        assert!(units.hold("a.md", page("memory/1#", &[(1, true, "splice rope")])));
        let unsure = Read { reference: "memory/2#".to_owned(), units: vec![(2, None, "splice rope keel sail".to_owned())] };
        assert!(units.hold("b.md", Some(unsure)));
        assert!(units.hold("c.md", page("memory/3#", &[(3, true, "anchor chain"), (4, true, "sail"), (5, true, "keel")])));
        let asked = ["splice".to_owned()];
        assert_eq!(units.best(&asked, 1).unwrap(), ["a.md".into()]);
        assert_eq!(units.best(&asked, 2), Err(Reason::PageUnported));
    }

    /// Equal methods on pages without an id would stand otherwise than in the worker when their paths were quoted
    /// otherwise.
    #[test]
    fn a_page_without_an_id_goes_by_its_quoted_path() {
        assert_eq!(
            reference(None, "/Knowledge Base/Tähe-1_a~b.md").unwrap(),
            "vault/Knowledge%20Base/T%C3%A4he-1_a~b.md#"
        );
        let id = "0f8fad5b-d9cb-469f-a165-70867728950e";
        assert_eq!(reference(Some(&format!("exomem://memory/{id}")), "a.md").unwrap(), format!("memory/{id}#"));
        assert!(reference(Some("exomem://memory/0F8FAD5B-D9CB-469F-A165-70867728950E"), "a.md").is_err());
    }
}
