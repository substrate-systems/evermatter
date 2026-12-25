//! A unit as a reader names it: its address, which recall and search give it alike, and the hit that a list of units
//! shows (`find_types.SemanticUnitHit`).

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::rc::Rc;

use rusqlite::{OptionalExtension, Row};
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::Reader;
use crate::sha256;

use super::excerpt::collapse;
use super::listing::{Asked, Key, Vocabulary};
use super::pages::Pages;
use super::query::space;
use super::units::{self, Page, Unit};
use super::words;

/// The bytes that the store holds of the page at `path`: their digest, and the revision that wrote them.
pub struct Image<'a> {
    pub path: &'a str,
    pub hash: &'a str,
    pub revision: i64,
}

/// Where a reader finds a unit.
pub struct Address {
    /// The page's own reference with the anchor behind it.
    pub reference: String,
    pub anchor: String,
}

/// The address of a unit of `page`, whose own reference is `parent`. None when the address belongs to a unit that held
/// it before.
pub fn address(
    reader: &Reader,
    page: &Page,
    unit: &Unit,
    parent: &str,
    image: &Image,
) -> Result<Option<Address>, Reason> {
    let Image { path, hash, revision } = image;
    if page.units.iter().filter(|other| unit.anchor.is_some() && other.anchor == unit.anchor).count() > 1 {
        // Two units with one name have no address each.
        return Err(Reason::PageUnported);
    }
    let anchor = match &unit.anchor {
        Some(anchor) => anchor.clone(),
        None => {
            let bound = format!("{}\0{hash}\0{revision}", unit.fingerprint);
            format!("unit-{}", sha256::hex_digest(bound.as_bytes()))
        }
    };
    let reference = format!("{parent}#{}", quoted(&anchor));
    if unit.anchor.is_some() && shadowed(reader, path, parent, &anchor, &reference)? {
        return Ok(None);
    }
    Ok(Some(Address { reference, anchor }))
}

/// Whether an address belongs to a unit that held it before (`unit_anchors.shadowed_refs`).
fn shadowed(reader: &Reader, path: &str, parent: &str, anchor: &str, reference: &str) -> Result<bool, Reason> {
    let held: Option<(String, Option<String>, String)> = {
        reader
            .conn
            .prepare_cached(
                "SELECT u.parent_path, u.parent_ref, u.anchor FROM store_unit_aliases a \
                 JOIN store_unit_ids u ON u.id = a.unit_id WHERE a.old_ref IN (?, ?)",
            )
            .and_then(|mut statement| {
                statement
                    .query_row(spellings(reference), |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))
                    .optional()
            })
            .map_err(reader.fail(Reason::StoreError))?
    };
    Ok(held.is_some_and(|(held, by, name)| {
        held != path || by.is_some_and(|by| rest(&by) != rest(parent)) || name != anchor
    }))
}

/// `urllib.parse.quote` with no safe character.
fn quoted(anchor: &str) -> String {
    let mut out = String::new();
    for byte in anchor.bytes() {
        if byte.is_ascii_alphanumeric() || b"_.-~".contains(&byte) {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

/// A reference without its scheme (`context_refs.stored`).
fn rest(reference: &str) -> &str {
    reference.split_once("://").map_or(reference, |(_, rest)| rest)
}

/// Both spellings of a reference.
fn spellings(reference: &str) -> [String; 2] {
    ["exomem", "evermatter"].map(|scheme| format!("{scheme}://{}", rest(reference)))
}

/// A unit that a list asks for, as its page writes it.
pub(super) struct Found {
    pub key: Key,
    /// The place of the unit on its page.
    at: usize,
    reference: String,
    kind: String,
    /// The main one first.
    categories: Vec<String>,
    content: String,
    page: Rc<Parent>,
}

/// A line end of `str.splitlines` other than "\n" and "\r", which the store's text never holds.
fn splits(c: char) -> bool {
    matches!(c, '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}')
}

/// A page and the bytes that the store holds of it.
struct Parent {
    page: Page,
    hash: String,
    revision: i64,
    /// The units in text that says where the page came from, which no search shows.
    carried: HashSet<String>,
}

/// The units of one list, read from one snapshot of the store.
pub(super) struct Units<'a> {
    pub reader: &'a Reader<'a>,
    pub pages: &'a Pages<'a>,
    pub units: &'a units::Vocabulary,
    pub vocabulary: &'a Vocabulary,
    pub asked: &'a Asked,
    parents: RefCell<HashMap<String, Rc<Parent>>>,
}

impl<'a> Units<'a> {
    pub fn new(
        reader: &'a Reader<'a>,
        pages: &'a Pages<'a>,
        units: &'a units::Vocabulary,
        vocabulary: &'a Vocabulary,
        asked: &'a Asked,
    ) -> Units<'a> {
        Units { reader, pages, units, vocabulary, asked, parents: RefCell::default() }
    }

    /// How many units the store proposes on the pages that recall may return.
    pub fn count(&self, scope: &str) -> Result<i64, Reason> {
        let lost = |error| self.reader.fail(Reason::StoreError)(error);
        let (sql, values) = self.asked.labels.count(scope);
        let mut statement = self.reader.conn.prepare(&sql).map_err(lost)?;
        let mut rows = statement.query(rusqlite::params_from_iter(values)).map_err(lost)?;
        let mut count = 0;
        while let Some(row) = rows.next().map_err(lost)? {
            let (path, units): (String, i64) = (row.get(0).map_err(lost)?, row.get(1).map_err(lost)?);
            if self.pages.recalled(&path)? {
                count += units;
            }
        }
        Ok(count)
    }

    /// The units after `after`, in the list's order, and whether the list ends with them (`find._find_semantic_units`).
    /// Python reads a prefix of the matching units and doubles it until enough of them can be shown.
    pub fn read(&self, scope: &str, after: Option<&Key>) -> Result<(Vec<Found>, bool), Reason> {
        let lost = |error| self.reader.fail(Reason::StoreError)(error);
        let wanted = self.asked.size + 1;
        let (sql, values) = self.asked.labels.rows(scope, after);
        let mut statement = self.reader.conn.prepare(&sql).map_err(lost)?;
        let mut rows = statement.query(rusqlite::params_from_iter(values)).map_err(lost)?;
        let (mut found, mut matched, mut prefix) = (Vec::new(), 0, wanted.max(LEAST));
        // Python keeps one hit for each unit reference (`records` in find.py), and two copies of a page under one id
        // give their units the same reference. Python then keeps the later one; the engine leaves such a list to it.
        let mut references = HashSet::new();
        loop {
            while matched < prefix {
                let Some(row) = rows.next().map_err(lost)? else { return Ok((found, true)) };
                let Some(unit) = self.matching(row)? else { continue };
                if !references.insert(unit.reference.clone()) {
                    return Err(Reason::PageUnported);
                }
                matched += 1;
                if self.shown(&unit)? {
                    found.push(unit);
                }
            }
            if found.len() >= wanted {
                return Ok((found, false));
            }
            prefix *= 2;
        }
    }

    /// The unit that a row proposes, when its page means by its labels what the list asks for.
    fn matching(&self, row: &Row) -> Result<Option<Found>, Reason> {
        type Columns = (String, String, i64, Option<String>, String, String, String);
        let read = || -> rusqlite::Result<Columns> {
            Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?, row.get(6)?))
        };
        let (occurrence, path, order, updated, category, content, hash) =
            read().map_err(self.reader.fail(Reason::StoreError))?;
        if !self.pages.recalled(&path)? {
            return Ok(None);
        }
        let parent = self.parent(&path)?;
        if parent.hash != hash {
            return Err(Reason::DerivationBehind);
        }
        let Some(at) = parent.page.units.iter().position(|unit| unit.key == occurrence) else { return Ok(None) };
        let unit = &parent.page.units[at];
        let kind = unit.kind.as_ref().unwrap_or(&self.vocabulary.compact_kind);
        let mut categories = vec![self.category(category, unit, kind)?];
        for further in self.further(&path, &occurrence)? {
            categories.push(self.known(&further)?.cloned().unwrap_or(further));
        }
        let Asked { categories: asked, kinds, .. } = self.asked;
        let holds = asked.as_ref().is_none_or(|asked| categories.iter().any(|category| asked.contains(category)))
            && kinds.as_ref().is_none_or(|kinds| kinds.contains(kind));
        if !holds {
            return Ok(None);
        }
        let Some(address) = self.address(&path, &parent, unit)? else { return Ok(None) };
        let updated = updated.filter(|updated| !updated.is_empty()).unwrap_or_else(|| self.vocabulary.undated.clone());
        let key = Key { tier: None, demoted: 0, updated, parent_path: path, source_order: order };
        let kind = kind.clone();
        Ok(Some(Found { key, at, reference: address.reference, kind, categories, content, page: parent }))
    }

    /// What the registry makes of a label, or None when it does not know it.
    fn known(&self, label: &str) -> Result<Option<&String>, Reason> {
        // Its meaning depends on the page's projects and type.
        if self.vocabulary.scoped.contains(label) {
            return Err(Reason::PageUnported);
        }
        Ok(self.vocabulary.categories.get(label))
    }

    /// `semantic_units._selected_category`: a heading outside the vocabulary goes by the kind of unit that it opens.
    fn category(&self, label: String, unit: &Unit, kind: &str) -> Result<String, Reason> {
        let implied = unit.kind.is_some() && !unit.rows.contains_key("category");
        Ok(match self.known(&label)? {
            Some(known) => known.clone(),
            None if implied => kind.to_owned(),
            None => label,
        })
    }

    /// The labels of a unit's categories after the main one.
    fn further(&self, path: &str, occurrence: &str) -> Result<Vec<String>, Reason> {
        self.reader
            .conn
            .prepare_cached(
                "SELECT category_key FROM unit_categories WHERE parent_path = ? AND occurrence_key = ? ORDER BY position",
            )
            .and_then(|mut statement| statement.query_map([path, occurrence], |row| row.get(0))?.collect())
            .map_err(self.reader.fail(Reason::RowsOutdated))
    }

    fn address(&self, path: &str, parent: &Parent, unit: &Unit) -> Result<Option<Address>, Reason> {
        // Python names a page without a reference of its own by its path.
        let own = parent.page.parent_ref.as_deref().filter(|own| own.starts_with(&self.reader.state.names.ref_prefix));
        let image = Image { path, hash: &parent.hash, revision: parent.revision };
        address(self.reader, &parent.page, unit, own.ok_or(Reason::PageUnported)?, &image)
    }

    fn parent(&self, path: &str) -> Result<Rc<Parent>, Reason> {
        if let Some(known) = self.parents.borrow().get(path) {
            return Ok(Rc::clone(known));
        }
        self.pages.lacks_refused_keys(path)?;
        // A read of such a page gives the facts of the page that it was restored from.
        if self.reader.superseded(path)? {
            return Err(Reason::PageUnported);
        }
        let page = units::of_page(self.reader, self.units, path)?.ok_or(Reason::RowsOutdated)?;
        let (hash, revision, body): (String, i64, Vec<u8>) = self
            .reader
            .conn
            .prepare_cached("SELECT sha256, revision, body FROM store_pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?))))
            .map_err(self.reader.fail(Reason::PageUnported))?;
        // Python finds a unit again by its line, counted by "\n" alone (`semantic_units.materialize_structural_unit`),
        // while the parser ends a line where `str.splitlines` does: on such a page it drops every unit hit.
        if !std::str::from_utf8(&body).is_ok_and(|body| !body.contains(splits)) {
            return Err(Reason::PageUnported);
        }
        let parent = Rc::new(Parent { page, hash, revision, carried: self.carried(path)? });
        self.parents.borrow_mut().insert(path.to_owned(), Rc::clone(&parent));
        Ok(parent)
    }

    /// The units that overlap the text of the page that says where it came from (`semantic_index.prose_carrier_spans`).
    fn carried(&self, path: &str) -> Result<HashSet<String>, Reason> {
        let measured: Option<i64> = self
            .reader
            .conn
            .prepare_cached("SELECT json_extract(structure_json, '$.prose_carriers.format') FROM pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)))
            .map_err(self.reader.fail(Reason::PageUnported))?;
        if measured != Some(1) {
            return Err(Reason::PageUnported);
        }
        self.reader
            .conn
            .prepare_cached(
                "WITH page AS (SELECT structure_json AS held FROM pages WHERE path = ?), \
                 unit AS (SELECT value FROM page, json_each(held, '$.structure.rich') \
                 UNION ALL SELECT value FROM page, json_each(held, '$.structure.compact')) \
                 SELECT unit.value ->> 'key' FROM unit, page, json_each(page.held, '$.prose_carriers.owned') span \
                 WHERE span.value ->> 0 < unit.value ->> 'end_offset' \
                 AND unit.value ->> 'start_offset' < span.value ->> 1",
            )
            .and_then(|mut statement| statement.query_map([path], |row| row.get(0))?.collect())
            .map_err(self.reader.fail(Reason::PageUnported))
    }

    /// Whether a list shows a unit that it holds.
    fn shown(&self, unit: &Found) -> Result<bool, Reason> {
        Ok(self.pages.admissible(&unit.key.parent_path)? && !unit.page.carried.contains(&unit.unit().key))
    }

    /// `SemanticUnitHit.as_compact_dict` without the reference of the page, and the record that the door releases it by.
    pub fn hit(&self, unit: &Found) -> Result<(J, Record), Reason> {
        let path = &unit.key.parent_path;
        let page = self.pages.page(path)?;
        let text = |text: Option<&String>| text.map_or(J::Null, J::str);
        let mut hit = vec![
            ("result_type", J::str("semantic_unit")),
            ("unit_ref", J::str(&unit.reference)),
            ("category", J::str(&unit.categories[0])),
        ];
        if unit.categories.len() > 1 {
            hit.push(("categories", J::Arr(unit.categories.iter().map(J::str).collect())));
        }
        hit.extend([
            ("kind", J::str(&unit.kind)),
            ("excerpt", J::Str(excerpt(&unit.content, self.vocabulary.excerpt))),
            ("source_anchor", text(unit.unit().anchor.as_ref())),
            ("parent_path", J::str(path)),
            ("parent_title", J::str(&page.title)),
            ("parent_type", text(page.page_type.as_ref())),
            ("parent_status", text(self.pages.facts(path)?.status.as_ref())),
            ("parent_updated", J::str(&page.updated)),
        ]);
        if let Some(verdict) = self.verdict(unit.unit())? {
            hit.push(("verdict", J::str(verdict)));
        }
        let hit = J::obj(hit);
        let record = Record {
            path: path.clone(),
            unit: unit.reference.clone(),
            revision: unit.page.revision,
            fragment: serde_json::to_string(&hit).map_err(|_| Reason::StoreError)?,
            whole: false,
        };
        Ok((hit, record))
    }

    /// `SemanticLanguageRegistry.resolve_label` of the unit's own verdict. One that no registry has is none.
    fn verdict(&self, unit: &Unit) -> Result<Option<&String>, Reason> {
        let written = match unit.rows.get("verdict") {
            None => return Ok(None),
            Some(Value::String(written)) => written.trim_matches(space),
            Some(_) => return Err(Reason::PageUnported),
        };
        if !words::portable(written) {
            return Err(Reason::PageUnported);
        }
        Ok(self.vocabulary.verdicts.get(&words::folded(written)))
    }
}

impl Found {
    fn unit(&self) -> &Unit {
        &self.page.page.units[self.at]
    }
}

/// The least units that Python reads for one page of a list.
const LEAST: usize = 8;

/// `find._unit_excerpt`.
fn excerpt(content: &str, most: usize) -> String {
    let whole = collapse(content.chars());
    if whole.chars().count() <= most {
        return whole;
    }
    let cut: String = whole.chars().take(most.saturating_sub(1)).collect();
    format!("{}\u{2026}", cut.trim_end_matches(space))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a cut that counts bytes, that leaves a space before its mark, or that marks a text shown whole.
    #[test]
    fn an_excerpt_is_cut_as_python_cuts_it() {
        assert_eq!(excerpt(" one\n two ", 7), "one two");
        assert_eq!(excerpt("one two", 6), "one t\u{2026}");
        assert_eq!(excerpt("one two", 5), "one\u{2026}");
        assert_eq!(excerpt("\u{e9}\u{e9}\u{e9}", 3), "\u{e9}\u{e9}\u{e9}");
    }

    /// Catches an address that no longer opens the unit: Python writes every byte outside the plain set as an escape.
    #[test]
    fn an_anchor_is_escaped_as_python_does() {
        assert_eq!(quoted("who is-it_a.b~c/d é"), "who%20is-it_a.b~c%2Fd%20%C3%A9");
    }
}
