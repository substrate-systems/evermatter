//! A unit as a reader names it: its address, which recall and search give it alike, and the hit that a list of units
//! shows (`find_types.SemanticUnitHit`).

use std::borrow::Cow;
use std::cell::{OnceCell, RefCell};
use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::{Arc, Mutex};

use rusqlite::functions::FunctionFlags;
use rusqlite::types::Value as Sql;
use rusqlite::{OptionalExtension, Row};
use serde::Deserialize;
use serde_json::Value;

use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::{self, Reader};
use crate::sha256;

use super::excerpt::collapse;
use super::filters::Filters;
use super::listing::{Asked, Key, Vocabulary};
use super::pages::{self, Pages, UnitDisplay};
use super::query::space;
use super::ties::NEAR;
use super::unit_rank::Vectors;
use super::units::{self, Page, Unit};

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
    let address = named(page, unit, parent, image)?;
    if unit.anchor.is_some()
        && shadowed(
            reader,
            image.path,
            parent,
            &address.anchor,
            &address.reference,
        )?
    {
        return Ok(None);
    }
    Ok(Some(address))
}

fn named(page: &Page, unit: &Unit, parent: &str, image: &Image) -> Result<Address, Reason> {
    let Image { hash, revision, .. } = image;
    if unit.anchor.is_some() && doubled(page, unit) {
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
    Ok(Address { reference, anchor })
}

/// Whether another unit of `page` has the name of `unit`. Then neither has an address (`semantic_units._bind_identities`).
fn doubled(page: &Page, unit: &Unit) -> bool {
    page.units.iter().filter(|other| other.anchor == unit.anchor).count() > 1
}

/// Whether an address belongs to a unit that held it before (`unit_anchors.shadowed_refs`).
fn shadowed(
    reader: &Reader,
    path: &str,
    parent: &str,
    anchor: &str,
    reference: &str,
) -> Result<bool, Reason> {
    let held: Option<Alias> = {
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
    Ok(held.is_some_and(|held| moved(&held, path, parent, anchor)))
}

/// The units that had an address under the reference `parent` before, by the name in that address.
pub(super) fn aliased(reader: &Reader, parent: &str) -> Result<HashMap<String, Alias>, Reason> {
    let lost = |error| reader.fail(Reason::StoreError)(error);
    let mut aliases = HashMap::new();
    let mut statement = reader
        .conn
        .prepare_cached(
            "SELECT a.old_ref, u.parent_path, u.parent_ref, u.anchor FROM store_unit_aliases a \
             JOIN store_unit_ids u ON u.id = a.unit_id WHERE a.old_ref > ?1 || '#' AND a.old_ref < ?1 || '$'",
        )
        .map_err(lost)?;
    // An address can stand there in both spellings. The first one counts, as in `shadowed`.
    let mut spelled = spellings(parent);
    spelled.sort_unstable();
    for own in spelled {
        let mut rows = statement.query([&own]).map_err(lost)?;
        while let Some(row) = rows.next().map_err(lost)? {
            let mut name: String = row.get(0).map_err(lost)?;
            let held = || -> rusqlite::Result<Alias> { Ok((row.get(1)?, row.get(2)?, row.get(3)?)) };
            aliases.entry(name.split_off(own.len() + 1)).or_insert(held().map_err(lost)?);
        }
    }
    Ok(aliases)
}

/// The page, its reference and the name of the unit that an address belongs to.
pub(super) type Alias = (String, Option<String>, String);

pub(super) fn moved((held, by, name): &Alias, path: &str, parent: &str, anchor: &str) -> bool {
    held != path || by.as_ref().is_some_and(|by| rest(by) != rest(parent)) || name != anchor
}

/// `urllib.parse.quote` with no safe character.
pub(super) fn quoted(anchor: &str) -> String {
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
    pub reference: String,
    pub kind: String,
    /// The main one first. The page of a unit can decide what one of them means, and then only a hit asks.
    pub categories: Result<Vec<String>, Reason>,
    pub content: String,
    page: Rc<Parent>,
}

/// A line end of `str.splitlines` other than "\n" and "\r", which the store's text never holds.
fn splits(c: char) -> bool {
    matches!(c, '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}')
}

/// A page and the bytes that the store holds of it.
struct Parent {
    page: Arc<Page>,
    hash: String,
    revision: i64,
    /// The units in text that says where the page came from, which no search shows.
    carried: HashSet<String>,
    ranking: Result<Option<String>, Reason>,
    status: Result<Option<String>, Reason>,
    /// Whether Python shows the units of this page as its rows hold them. Only a hit asks.
    shows: Result<(), Reason>,
    /// Whether the page has an id of its own that no other page holds, or none and goes by its path.
    named_once: bool,
    display: OnceCell<UnitDisplay>,
}

/// The kind of a unit and its categories. A category whose meaning depends on the page is none.
type Meant<'u> = (&'u str, Vec<Result<String, Reason>>);

type ParsedPage = Result<Option<Arc<Page>>, Reason>;

/// The SQL alias lookup and the list matcher use the same parsed occurrences. SQLite owns a
/// weak reference so the pooled connection drops no page data later than the request.
struct Structures {
    vocabulary: units::Vocabulary,
    parser: i64,
    pages: Mutex<HashMap<String, ParsedPage>>,
}

impl Structures {
    fn get(&self, path: &str, structure: Option<&str>) -> ParsedPage {
        let mut pages = self.pages.lock().expect("list structure cache");
        if let Some(known) = pages.get(path) {
            return known.clone();
        }
        let page = structure
            .map_or(Ok(None), |text| {
                units::of_text(text, &self.vocabulary, self.parser)
            })
            .map(|page| page.map(Arc::new));
        pages.insert(path.to_owned(), page.clone());
        page
    }
}

pub(super) struct Schema {
    pub aliases: bool,
    pub categories: bool,
    canonicity: bool,
    manifests: bool,
}

impl Schema {
    pub fn read(reader: &Reader) -> Result<Self, Reason> {
        reader.conn.query_row(
            "SELECT count(*) FILTER (WHERE name IN ('store_unit_aliases', 'store_unit_ids')) = 2,
                    count(*) FILTER (WHERE name = 'unit_categories') = 1,
                    count(*) FILTER (WHERE name = 'store_canonicity') = 1,
                    count(*) FILTER (WHERE name IN ('collections', 'collection_manifests', 'projection_state')) = 3
             FROM sqlite_schema WHERE type = 'table'",
            [],
            |row| Ok(Schema { aliases: row.get(0)?, categories: row.get(1)?, canonicity: row.get(2)?, manifests: row.get(3)? }),
        ).map_err(reader.fail(Reason::StoreError))
    }
}

/// The units of one list, read from one snapshot of the store.
pub(super) struct Units<'a> {
    pub reader: &'a Reader<'a>,
    pub pages: &'a Pages<'a>,
    pub units: &'a units::Vocabulary,
    pub vocabulary: &'a Vocabulary,
    pub asked: &'a Asked,
    pub schema: Schema,
    parents: RefCell<HashMap<String, Rc<Parent>>>,
}

impl<'a> Units<'a> {
    pub fn new(
        reader: &'a Reader<'a>,
        pages: &'a Pages<'a>,
        units: &'a units::Vocabulary,
        vocabulary: &'a Vocabulary,
        asked: &'a Asked,
    ) -> Result<Units<'a>, Reason> {
        let schema = Schema::read(reader)?;
        Ok(Units {
            reader,
            pages,
            units,
            vocabulary,
            asked,
            schema,
            parents: RefCell::default(),
        })
    }

    /// How many units the store proposes on the pages that recall may return.
    pub fn count(&self, scope: &str) -> Result<i64, Reason> {
        let lost = |error| self.reader.fail(Reason::StoreError)(error);
        let (counts, values) = self.asked.labels.count(scope);
        let (manifest, join) = if self.schema.manifests {
            (
                "m.manifest_version, m.manifest_hash, pr.published_sha256",
                "LEFT JOIN collections c ON c.manifest_path = counted.parent_path
                 LEFT JOIN collection_manifests m ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version
                 LEFT JOIN projection_state pr ON pr.path = c.manifest_path AND pr.kind = 'manifest'",
            )
        } else {
            ("NULL, NULL, NULL", "")
        };
        let sql = format!(
            "WITH counted(parent_path, units) AS ({counts})
             SELECT counted.parent_path, counted.units, coalesce(p.in_vault = 1, 0), {manifest}
             FROM counted LEFT JOIN pages p ON p.path = counted.parent_path {join}"
        );
        let mut statement = self.reader.conn.prepare(&sql).map_err(lost)?;
        let mut rows = statement.query(rusqlite::params_from_iter(values)).map_err(lost)?;
        let mut count = 0;
        while let Some(row) = rows.next().map_err(lost)? {
            let path: String = row.get(0).map_err(lost)?;
            let units: i64 = row.get(1).map_err(lost)?;
            let held = row.get(2).map_err(lost)?;
            let manifest =
                || -> rusqlite::Result<_> { Ok((row.get(3)?, row.get(4)?, row.get(5)?)) };
            if self.pages.recalled_for_list(&path, held, || {
                manifest().map_err(self.reader.fail(Reason::PageUnported))
            })? {
                count += units;
            }
        }
        Ok(count)
    }

    /// Whether the store holds more than `most` units that bear a label of the list.
    pub fn exceed(&self, scope: &str, most: i64) -> Result<bool, Reason> {
        let (sql, values) = self.asked.labels.bearing(scope, most.saturating_add(1));
        let found: i64 = self
            .reader
            .conn
            .query_row(&sql, rusqlite::params_from_iter(values), |row| row.get(0))
            .map_err(self.reader.fail(Reason::StoreError))?;
        Ok(found > most)
    }

    /// The units after `after`, in the list's order, and whether the list ends with them (`find._find_semantic_units`).
    /// Python reads a prefix of the matching units and doubles it until enough of them can be shown.
    pub fn read(&self, scope: &str, after: Option<&Key>) -> Result<(Vec<Found>, bool), Reason> {
        let wanted = self.asked.size + 1;
        let (ordered, values) = self.asked.labels.rows(scope, after);
        let (mut found, mut matched, mut prefix) = (Vec::new(), 0, wanted.max(LEAST));
        let ended = self.each(&ordered, values, |unit, _| {
            matched += 1;
            if self.shown(&unit) {
                found.push(unit);
            }
            if matched < prefix {
                return true;
            }
            prefix *= 2;
            found.len() < wanted
        })?;
        Ok((found, ended))
    }

    /// Every unit of the list, for one that Python reads whole.
    pub fn whole(&self, scope: &str) -> Result<Vec<Found>, Reason> {
        let (ordered, values) = self.asked.labels.rows(scope, None);
        let mut found = Vec::new();
        self.each(&ordered, values, |unit, _| {
            if self.shown(&unit) {
                found.push(unit);
            }
            true
        })?;
        // Python orders the copies of one unit by the key of the last, wherever the page's filters leave the other.
        if found.iter().any(|unit| !unit.page.named_once) {
            return Err(Reason::PageUnported);
        }
        Ok(found)
    }

    /// The best `window` units for `terms` by the word index alone, each with its score, and whether more match
    /// (`lexstore._semantic_unit_query` with words). Of these the units on a page that passes `filters`.
    pub fn best(&self, scope: &str, terms: String, window: usize, filters: &Filters) -> Result<(Vec<(Found, f64)>, bool), Reason> {
        let ordered = format!(
            "SELECT u.rowid, -bm25(unit_fts) AS score FROM unit_fts CROSS JOIN semantic_units u ON u.rowid = unit_fts.rowid \
             WHERE unit_fts MATCH ? AND u.{scope} = 1 ORDER BY bm25(unit_fts), u.parent_path, u.source_order LIMIT -1 OFFSET 0"
        );
        let (mut found, mut matched) = (Vec::new(), 0);
        let ended = self.each(&ordered, vec![Sql::Text(terms)], |unit, score| {
            matched += 1;
            if matched <= window && self.shown(&unit) {
                found.push((unit, score.unwrap_or_default()));
            }
            matched <= window
        })?;
        self.pass(&mut found, filters)?;
        Ok((found, !ended))
    }

    /// Keeps the units on a page that passes `filters`: Python bounds a window before it reads what the pages state.
    fn pass<S>(&self, found: &mut Vec<(Found, S)>, filters: &Filters) -> Result<(), Reason> {
        let mut passing = HashMap::new();
        if filters.any() {
            for (unit, _) in &*found {
                let path = &unit.key.parent_path;
                if !passing.contains_key(path) {
                    passing.insert(path.clone(), filters.parent(self.reader, path, false)?);
                }
            }
        }
        found.retain(|(unit, _)| passing.get(&unit.key.parent_path) != Some(&false));
        Ok(())
    }

    /// The `window` units whose vectors stand nearest to the query, each with its score, and whether more have a vector
    /// (`find._vector_unit_candidates` for all units). Of these the units on a page that passes `filters`.
    pub fn nearest(
        &self,
        scope: &str,
        vectors: &Vectors,
        window: usize,
        filters: &Filters,
    ) -> Result<(Vec<(Found, f32)>, bool), Reason> {
        let (mut near, mut references) = (Vec::new(), HashSet::new());
        for batch in vectors.nearest().chunks(window + 1) {
            let mut rows = Vec::with_capacity(batch.len());
            for (score, at) in batch {
                rows.extend(self.stored(scope, vectors, *at)?.map(|row| (row, *score)));
            }
            let ordered = "SELECT value ->> 0 AS rowid, value ->> 1 AS score FROM json_each(?) ORDER BY key LIMIT -1 OFFSET 0";
            self.each(ordered, vec![Sql::Text(serde_json::json!(rows).to_string())], |unit, score| {
                near.push((unit, score.unwrap_or_default() as f32));
                true
            })?;
            if near.len() > window {
                break;
            }
        }
        // Two pages under one id give their units one address each, of which Python ranks the nearer one.
        if near.iter().any(|(unit, _)| !references.insert(unit.reference.clone())) {
            return Err(Reason::PageUnported);
        }
        let more = near.len() > window;
        // Which of two alike is the last of the window is not known.
        if more && near[window - 1].1 - near[window].1 <= NEAR {
            return Err(Reason::VectorLane);
        }
        near.truncate(window);
        near.retain(|(unit, _)| self.shown(unit));
        self.pass(&mut near, filters)?;
        Ok((near, more))
    }

    /// The store's row of the unit whose vector has this place, or None for a unit outside `scope`.
    fn stored(&self, scope: &str, vectors: &Vectors, at: usize) -> Result<Option<i64>, Reason> {
        let (path, name) = vectors.named(at);
        if !self.pages.recalled(path)? {
            return Ok(None);
        }
        let found: Option<(i64, bool, String, String)> = self
            .reader
            .conn
            .prepare_cached(&format!(
                "SELECT rowid, {scope} = 1, parent_generation, parent_source_hash FROM semantic_units \
                 WHERE parent_path = ? AND unit_ref = ?"
            ))
            .and_then(|mut statement| {
                statement
                    .query_row([path, &*name.key], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)))
                    .optional()
            })
            .map_err(self.reader.fail(Reason::StoreError))?;
        let (row, within, generation, hash) = found.ok_or(Reason::VectorsBehind)?;
        if !within {
            return Ok(None);
        }
        vectors.current(&name.text, &generation, &hash).map(|()| Some(row))
    }

    /// The words of a unit, as Python cut them.
    pub fn stems(&self, unit: &Found) -> Result<String, Reason> {
        self.reader
            .conn
            .prepare_cached(
                "SELECT f.stemmed FROM semantic_units u CROSS JOIN unit_fts f ON f.rowid = u.rowid \
                 WHERE u.parent_path = ? AND u.unit_ref = ?",
            )
            .and_then(|mut statement| statement.query_row([&unit.key.parent_path, &unit.unit().key], |row| row.get(0)))
            .map_err(self.reader.fail(Reason::RowsOutdated))
    }

    /// The units in these rows, in the same order, each one that Python shows.
    pub fn at(&self, rows: &[i64]) -> Result<Vec<Found>, Reason> {
        let ordered = "SELECT value AS rowid, NULL AS score FROM json_each(?) ORDER BY key LIMIT -1 OFFSET 0";
        let mut found = Vec::with_capacity(rows.len());
        self.each(ordered, vec![Sql::Text(Value::from(rows).to_string())], |unit, _| {
            found.push(unit);
            true
        })?;
        if found.len() != rows.len() {
            return Err(Reason::RowsOutdated);
        }
        found.iter().try_for_each(Found::shows)?;
        Ok(found)
    }

    /// Hands `take` each unit that the rows of `ordered` propose and that is what the caller asks for, until it says
    /// that it has enough. Whether the rows ended first.
    fn each(&self, ordered: &str, values: Vec<Sql>, mut take: impl FnMut(Found, Option<f64>) -> bool) -> Result<bool, Reason> {
        let lost = |error| self.reader.fail(Reason::StoreError)(error);
        let conn = self.reader.conn;
        let structures = Arc::new(Structures {
            vocabulary: self.units.clone(),
            parser: self.reader.parser_version(),
            pages: Mutex::default(),
        });
        if self.schema.aliases {
            let structures = Arc::downgrade(&structures);
            conn.create_scalar_function(
                "evermatter_list_anchor",
                3,
                FunctionFlags::SQLITE_UTF8 | FunctionFlags::SQLITE_DETERMINISTIC,
                move |args| {
                    let path = args.get_raw(0).as_str()?;
                    let text = args.get_raw(1).as_str_or_null().ok().flatten();
                    let occurrence = args.get_raw(2).as_str()?;
                    let page = structures
                        .upgrade()
                        .and_then(|cache| cache.get(path, text).ok().flatten());
                    let suffix = page.as_ref().and_then(|page| {
                        let parent = page.parent_ref.as_ref()?;
                        let anchor = page.unit(occurrence)?.anchor.as_ref()?;
                        Some(format!("{}#{}", rest(parent), quoted(anchor)))
                    });
                    Ok(suffix)
                },
            )
            .map_err(lost)?;
        }
        let sql = page_sql(ordered, &self.schema);
        let mut statement = conn.prepare(&sql).map_err(lost)?;
        let mut rows = statement.query(rusqlite::params_from_iter(values)).map_err(lost)?;
        // Python keeps one hit for each unit reference (`records` in find.py), and two copies of a page under one id
        // give their units the same reference. Python then keeps the later one; the engine leaves such a list to it.
        let mut references = HashSet::new();
        while let Some(row) = rows.next().map_err(lost)? {
            self.reader.control.stop_reason().map_or(Ok(()), Err)?;
            let Some(unit) = self.matching(row, &structures)? else {
                continue;
            };
            if !references.insert(unit.reference.clone()) {
                return Err(Reason::PageUnported);
            }
            if !take(unit, row.get("score").map_err(lost)?) {
                return Ok(false);
            }
        }
        Ok(true)
    }

    /// The unit that a row proposes, when its page means by its labels what the list asks for.
    fn matching(&self, row: &Row, structures: &Structures) -> Result<Option<Found>, Reason> {
        type Columns = (String, String, i64, Option<String>, String, String, String);
        let read = || -> rusqlite::Result<Columns> {
            Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?, row.get(6)?))
        };
        let (occurrence, path, order, updated, category, content, hash) =
            read().map_err(self.reader.fail(Reason::StoreError))?;
        // The count of a list has asked this of every page that the rows propose.
        if !self.pages.recalled(&path)? {
            return Ok(None);
        }
        let parent = self.parent(&path, row, structures)?;
        if parent.hash != hash {
            return Err(Reason::DerivationBehind);
        }
        let Some(at) = parent.page.units.iter().position(|unit| unit.key == occurrence) else { return Ok(None) };
        let unit = &parent.page.units[at];
        let further = row.get("categories").map_err(self.reader.fail(Reason::RowsOutdated))?;
        let (kind, categories) = self.meant(unit, category, further)?;
        if !self.holds(kind, &categories)? {
            return Ok(None);
        }
        let Some(address) = self.address(&path, &parent, unit, row)? else {
            return Ok(None);
        };
        let updated = updated
            .filter(|updated| !updated.is_empty())
            .unwrap_or_else(|| self.vocabulary.undated.clone());
        let key = Key {
            tier: None,
            demoted: 0,
            updated,
            parent_path: path,
            source_order: order,
        };
        let kind = kind.to_owned();
        let categories = categories.into_iter().collect();
        Ok(Some(Found { key, at, reference: address.reference, kind, categories, content, page: parent }))
    }

    /// The kind of a unit and its categories, the main one first, from its own row's `category` and the JSON list of its
    /// `further` ones.
    pub fn meant<'u>(&'u self, unit: &'u Unit, category: String, further: Option<String>) -> Result<Meant<'u>, Reason> {
        let kind = unit.kind.as_deref().unwrap_or(&self.vocabulary.compact_kind);
        let further: Vec<String> =
            further.and_then(|further| serde_json::from_str(&further).ok()).ok_or(Reason::RowsOutdated)?;
        let further = further.into_iter().map(|label| Ok(self.known(&label)?.cloned().unwrap_or(label)));
        let categories = std::iter::once(self.category(category, unit, kind)).chain(further).collect();
        Ok((kind, categories))
    }

    /// Whether the list asks for a unit of this kind and these categories. One whose meaning depends on the page decides
    /// only where no other category does.
    pub fn holds(&self, kind: &str, categories: &[Result<String, Reason>]) -> Result<bool, Reason> {
        let Asked { categories: asked, kinds, .. } = self.asked;
        if kinds.as_ref().is_some_and(|kinds| !kinds.contains(kind)) {
            return Ok(false);
        }
        let Some(asked) = asked else { return Ok(true) };
        if categories.iter().flatten().any(|category| asked.contains(category)) {
            return Ok(true);
        }
        categories.iter().find_map(|category| category.as_ref().err()).map_or(Ok(false), |&reason| Err(reason))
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

    fn address(
        &self,
        path: &str,
        parent: &Parent,
        unit: &Unit,
        row: &Row,
    ) -> Result<Option<Address>, Reason> {
        if unit.anchor.is_some() && doubled(&parent.page, unit) {
            return Ok(None);
        }
        let own = &*self.own(path, &parent.page)?;
        let image = Image {
            path,
            hash: &parent.hash,
            revision: parent.revision,
        };
        let address = named(&parent.page, unit, own, &image)?;
        if unit.anchor.is_some() {
            if !self.schema.aliases {
                return Err(Reason::StoreError);
            }
            // The rows look up the addresses of a page's own reference alone.
            if parent.page.parent_ref.is_none() && shadowed(self.reader, path, own, &address.anchor, &address.reference)? {
                return Ok(None);
            }
            let alias: Option<String> = row
                .get("alias")
                .map_err(self.reader.fail(Reason::StoreError))?;
            if let Some(alias) = alias {
                let held = serde_json::from_str(&alias).map_err(|_| Reason::StoreError)?;
                if moved(&held, path, own, &address.anchor) {
                    return Ok(None);
                }
            }
        }
        Ok(Some(address))
    }

    /// The reference that a page's units carry. Python names a page without an id by its path.
    pub fn own<'p>(&self, path: &str, page: &'p Page) -> Result<Cow<'p, str>, Reason> {
        match page.parent_ref.as_deref() {
            Some(own) if own.starts_with(&self.reader.state.names.ref_prefix) => Ok(Cow::Borrowed(own)),
            Some(own) => {
                let emitted = crate::links::emitted(own);
                if emitted.strip_prefix(&self.reader.state.names.ref_prefix).is_some_and(read::canonical_uuid) {
                    Ok(Cow::Owned(emitted))
                } else {
                    Err(Reason::PageUnported)
                }
            }
            None => Ok(Cow::Owned(crate::units::vault_ref(path))),
        }
    }

    /// Whether Python shows the units of the page in `row` as its rows hold them.
    fn shows(&self, row: &Row) -> Result<(), Reason> {
        let lost = self.reader.fail(Reason::PageUnported);
        let keys: String = row.get("header_keys").map_err(&lost)?;
        let mut keys: Vec<String> = serde_json::from_str(&keys).map_err(|_| Reason::PageUnported)?;
        // These declarations shape page and passage hits. A compact unit shows its own indexed
        // text and the parent's ranking facts, so it never opens the artifact or its passages.
        keys.retain(|key| !matches!(key.as_str(), "artifact_path" | "declared_passages"));
        let frontmatter: Option<String> = row.get("frontmatter_json").map_err(&lost)?;
        self.pages
            .list_frontmatter(&keys, frontmatter.as_deref().unwrap_or_default())?;
        // A read of such a page gives the facts of the page that it was restored from.
        if row.get::<_, bool>("superseded").map_err(&lost)? {
            return Err(Reason::PageUnported);
        }
        // Python finds a unit again by its line, counted by "\n" alone (`semantic_units.materialize_structural_unit`),
        // while the parser ends a line where `str.splitlines` does: on such a page it drops every unit hit.
        let body = row
            .get_ref("body")
            .map_err(&lost)?
            .as_blob()
            .map_err(|_| Reason::PageUnported)?;
        let body = std::str::from_utf8(body).map_err(|_| Reason::PageUnported)?;
        if body.contains(splits) {
            // Frontmatter never enters the unit parser. Only use the splitter on the LF
            // grammar it shares with Python, so the two cannot see different closing fences.
            let (_, markdown) = read::split_frontmatter(body.strip_prefix('\u{feff}').unwrap_or(body))
                .filter(|_| !body.contains('\r'))
                .ok_or(Reason::PageUnported)?;
            if markdown.contains(splits) {
                return Err(Reason::PageUnported);
            }
        }
        Ok(())
    }

    fn parent(&self, path: &str, row: &Row, structures: &Structures) -> Result<Rc<Parent>, Reason> {
        if let Some(known) = self.parents.borrow().get(path) {
            return Ok(Rc::clone(known));
        }
        let lost = self.reader.fail(Reason::PageUnported);
        let structure = row
            .get_ref("structure_json")
            .map_err(&lost)?
            .as_str_or_null()
            .map_err(|_| Reason::PageUnported)?;
        let page = structures
            .get(path, structure)?
            .ok_or(Reason::RowsOutdated)?;
        let structure = structure.ok_or(Reason::RowsOutdated)?;
        let nameless = page.parent_ref.is_none();
        let (hash, revision) = (
            row.get("sha256").map_err(&lost)?,
            row.get("revision").map_err(&lost)?,
        );
        let status = match row.get::<_, bool>("facts_known").map_err(&lost) {
            Ok(true) => row.get("status").map_err(&lost),
            _ => Err(Reason::PageUnported),
        };
        let parent = Rc::new(Parent {
            page,
            hash,
            revision,
            carried: carried(structure)?,
            ranking: row
                .get("ranking_json")
                .map_err(self.reader.fail(Reason::StoreError)),
            status,
            shows: self.shows(row),
            named_once: row
                .get(if nameless { "nameless" } else { "named_once" })
                .map_err(self.reader.fail(Reason::StoreError))?,
            display: OnceCell::new(),
        });
        self.parents.borrow_mut().insert(path.to_owned(), Rc::clone(&parent));
        Ok(parent)
    }

    /// Whether a list shows a unit that it holds.
    fn shown(&self, unit: &Found) -> bool {
        !self.pages.navigation(&unit.key.parent_path)
            && !unit.page.carried.contains(&unit.unit().key)
    }

    /// `SemanticUnitHit.as_compact_dict` without the reference of the page, and the record that the door releases it by.
    pub fn hit(&self, unit: &Found) -> Result<(J, Record), Reason> {
        let path = &unit.key.parent_path;
        let parent = &unit.page;
        let page = match parent.display.get() {
            Some(page) => page,
            None => {
                parent.shows?;
                // The door cannot tell which page a unit belongs to when another page holds the same id.
                if !parent.named_once {
                    return Err(Reason::PageUnported);
                }
                let ranking = parent
                    .ranking
                    .as_ref()
                    .map_err(|&reason| reason)?
                    .as_deref()
                    .ok_or(Reason::PageUnported)?;
                let fields = pages::unit_display(ranking, parent.status.clone()?)?;
                parent.display.get_or_init(|| fields)
            }
        };
        let text = |text: Option<&String>| text.map_or(J::Null, J::str);
        let categories = unit.categories.as_ref().map_err(|&reason| reason)?;
        let mut hit = vec![
            ("result_type", J::str("semantic_unit")),
            ("unit_ref", J::str(&unit.reference)),
            ("category", J::str(&categories[0])),
        ];
        if categories.len() > 1 {
            hit.push(("categories", J::Arr(categories.iter().map(J::str).collect())));
        }
        hit.extend([
            ("kind", J::str(&unit.kind)),
            ("excerpt", J::Str(excerpt(&unit.content, self.vocabulary.excerpt))),
            ("source_anchor", text(unit.unit().anchor.as_ref())),
            ("parent_path", J::str(path)),
            ("parent_title", J::str(&page.title)),
            ("parent_type", text(page.page_type.as_ref())),
            ("parent_status", text(page.status.as_ref())),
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
        // A verdict compares whole labels. The lexical stemmer's supported scripts do not bound it.
        let key = fold::label_key(written).ok_or(Reason::PageUnported)?;
        Ok(self.vocabulary.verdicts.get(&key))
    }
}

/// The further categories of the unit `u`, as a JSON list in their order.
pub(super) fn further(schema: &Schema) -> &'static str {
    if schema.categories {
        "(
            SELECT json_group_array(category_key ORDER BY position) FROM unit_categories c
            WHERE c.parent_path = u.parent_path AND c.occurrence_key = u.unit_ref
        )"
    } else {
        "NULL"
    }
}

/// Keep the expensive projections outside the sort. SQLite steps this outer query in candidate order;
/// returning the first full prefix in `read` leaves the rest of the projections unevaluated.
fn page_sql(ordered: &str, schema: &Schema) -> String {
    let alias = if schema.aliases {
        "(
            SELECT json_array(held.parent_path, held.parent_ref, held.anchor)
            FROM store_unit_aliases a JOIN store_unit_ids held ON held.id = a.unit_id
            WHERE a.old_ref IN (
                SELECT scheme || evermatter_list_anchor(u.parent_path, p.structure_json, u.unit_ref)
                FROM (SELECT 'exomem://' AS scheme UNION ALL SELECT 'evermatter://')
            )
            ORDER BY a.old_ref LIMIT 1
        )"
    } else {
        "NULL"
    };
    let further = further(schema);
    let superseded = if schema.canonicity {
        "EXISTS(SELECT 1 FROM store_canonicity WHERE path = u.parent_path AND superseded_revision IS NOT NULL)"
    } else {
        "0"
    };
    format!(
        "SELECT u.unit_ref, u.parent_path, u.source_order, u.updated, u.category, u.content, u.parent_source_hash,
                candidates.score AS score,
                {further} AS categories, {alias} AS alias, {superseded} AS superseded,
                EXISTS(SELECT 1 FROM identities i WHERE i.path = u.parent_path AND i.status = 'valid' AND
                       (SELECT count(*) FROM identities o WHERE o.status = 'valid' AND o.exomem_id = i.exomem_id) = 1)
                    AS named_once,
                EXISTS(SELECT 1 FROM identities i WHERE i.path = u.parent_path AND i.status = 'missing' AND i.exomem_id IS NULL)
                    AS nameless,
                p.structure_json, p.ranking_json, s.sha256, s.revision, s.body, s.frontmatter_json,
                CASE WHEN s.frontmatter_json IS NULL THEN '[]'
                     WHEN json_valid(s.frontmatter_json, 2) THEN
                        CASE WHEN json_type(s.frontmatter_json) = 'object'
                             THEN (SELECT json_group_array(key) FROM json_each(s.frontmatter_json)) END
                END AS header_keys,
                CASE WHEN json_valid(p.ranking_json, 2) AND json_valid(p.eligibility_view_json, 2)
                     THEN typeof(json_extract(p.ranking_json, '$.letter_script')) IN ('text', 'null')
                END AS facts_known,
                CASE WHEN json_valid(p.eligibility_view_json, 2) THEN
                    CASE WHEN json_extract(p.eligibility_view_json, '$.view.status[0]') = 'scalar'
                              AND json_type(p.eligibility_view_json, '$.view.status[1]') = 'text'
                         THEN json_extract(p.eligibility_view_json, '$.view.status[1]') END
                END AS status
         FROM ({ordered}) candidates
         CROSS JOIN semantic_units u ON u.rowid = candidates.rowid
         LEFT JOIN pages p ON p.path = u.parent_path
         LEFT JOIN store_pages s ON s.path = u.parent_path"
    )
}

/// The units overlapping the text that says where the page came from (`semantic_index.prose_carrier_spans`).
pub(super) fn carried(structure: &str) -> Result<HashSet<String>, Reason> {
    #[derive(Deserialize)]
    struct Coverage {
        format: i64,
        owned: Vec<[i64; 2]>,
    }
    #[derive(Deserialize)]
    struct Covered {
        prose_carriers: Coverage,
    }
    #[derive(Deserialize)]
    struct Occurrence {
        key: String,
        start_offset: i64,
        end_offset: i64,
    }
    #[derive(Deserialize)]
    struct Structure {
        rich: Vec<Occurrence>,
        compact: Vec<Occurrence>,
    }
    #[derive(Deserialize)]
    struct Stored {
        prose_carriers: Coverage,
        structure: Structure,
    }

    // Few pages have such text, so the units are read only for one that does.
    let covered: Covered = serde_json::from_str(structure).map_err(|_| Reason::PageUnported)?;
    if covered.prose_carriers.format != 1 {
        return Err(Reason::PageUnported);
    }
    if covered.prose_carriers.owned.is_empty() {
        return Ok(HashSet::new());
    }
    let stored: Stored = serde_json::from_str(structure).map_err(|_| Reason::PageUnported)?;
    Ok(stored
        .structure
        .rich
        .into_iter()
        .chain(stored.structure.compact)
        .filter(|unit| {
            stored
                .prose_carriers
                .owned
                .iter()
                .any(|&[start, end]| start < unit.end_offset && unit.start_offset < end)
        })
        .map(|unit| unit.key)
        .collect())
}

impl Found {
    pub fn unit(&self) -> &Unit {
        &self.page.page.units[self.at]
    }

    /// Refuses a unit that Python would drop from its hits, or show otherwise than its rows say.
    pub fn shows(&self) -> Result<(), Reason> {
        self.page.shows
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
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Arc;
    use std::time::{Duration, Instant};

    use rusqlite::trace::{TraceEvent, TraceEventCodes};
    use serde_json::json;

    use crate::search::listing::Labels;
    use crate::{read, store::Control};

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

    #[test]
    fn a_list_reads_the_same_number_of_statements_at_two_page_sizes() {
        let mut conn = rusqlite::Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE pages(path TEXT PRIMARY KEY, in_vault, structure_json, ranking_json, eligibility_view_json);
             CREATE TABLE store_pages(path TEXT PRIMARY KEY, sha256, revision, body, frontmatter_json);
             CREATE TABLE store_unit_ids(id TEXT PRIMARY KEY, parent_path, parent_ref, anchor);
             CREATE TABLE store_unit_aliases(old_ref TEXT PRIMARY KEY, unit_id);
             CREATE TABLE semantic_units(unit_ref, parent_path, source_order, updated, category, kind, content,
                                         parent_source_hash, form, in_kb, in_vault);
             CREATE TABLE unit_categories(parent_path, occurrence_key, position, category_key);
             CREATE TABLE identities(path TEXT PRIMARY KEY, status, exomem_id);
             CREATE TABLE store_canonicity(path TEXT PRIMARY KEY, superseded_revision);",
        ).unwrap();
        for n in 0..40 {
            let path = format!("Notes/Log {n:02}.md");
            let parent = format!("evermatter://memory/log-{n:02}");
            let structure = json!({
                "structure": {"format": 1, "rich": [], "compact": [{
                    "key": "line", "category_raw": "finding", "category_key": "finding", "line": 2,
                    "start_offset": 0, "end_offset": 18, "anchor": "quay café",
                    "identity": {"signature": "", "fingerprints": ["line"]}
                }]},
                "parser_version": 17, "structural_complete": true, "parent_ref": parent,
                "prose_carriers": {"format": 1, "owned": if n >= 32 { vec![[0, 18]] } else { vec![] }},
            });
            let ranking = json!({
                "title": format!("Log {n:02}"), "updated": "2026-01-01", "title_norm": "", "body_norm": "",
                "stem_set": [], "outbound_targets": [], "superseded_by": [],
            });
            conn.execute(
                "INSERT INTO pages VALUES (?, 1, ?, ?, '{}')",
                [&path, &structure.to_string(), &ranking.to_string()],
            )
            .unwrap();
            conn.execute(
                "INSERT INTO store_pages VALUES (?, 'hash', 1, X'0A', '{}')",
                [&path],
            )
            .unwrap();
            conn.execute(
                "INSERT INTO semantic_units VALUES ('line', ?, 0, '2026-01-01', 'finding', 'observation',
                                                    'At the quay', 'hash', 'compact', 1, 1)",
                [&path],
            ).unwrap();
            conn.execute("INSERT INTO identities VALUES (?, 'valid', ?)", [&path, &parent]).unwrap();
            conn.execute(
                "INSERT INTO unit_categories VALUES (?, 'line', 1, 'tide')",
                [&path],
            )
            .unwrap();
        }
        conn.execute_batch(
            "INSERT INTO store_unit_ids VALUES ('own', 'Notes/Log 30.md', 'evermatter://memory/log-30', 'quay café');
             INSERT INTO store_unit_aliases VALUES ('evermatter://memory/log-30#quay%20caf%C3%A9', 'own'),
                                                  ('exomem://memory/log-31#quay%20caf%C3%A9', 'own');",
        ).unwrap();
        let statements = Arc::new(AtomicUsize::new(0));
        let traced = statements.clone();
        conn.trace_v2(
            TraceEventCodes::SQLITE_TRACE_STMT,
            Some(move |_: TraceEvent<'_>| {
                traced.fetch_add(1, Ordering::Relaxed);
            }),
        )
        .unwrap();

        let mut state = read::tests::state();
        state.vault.managed = ".".into();
        state.sources.corrections = ".missing-corrections-for-list-test".into();
        let control = Control::until(Instant::now() + Duration::from_secs(30));
        let reader = Reader {
            conn: &conn,
            control: &control,
            state: &state,
        };
        let config = serde_json::from_value(json!({
            "navigation": [], "sources": "sources", "append_only": [], "skill_file": "SKILL.md",
            "skill_type": "skill", "card_suffixes": [], "manifest": "Collection.md",
            "profiles": [], "refuse_keys": ["media_type"], "stopped": "incomplete",
        }))
        .unwrap();
        let passages = serde_json::from_value(json!({
            "heading": "", "readings": ["", ""], "low_confidence": "", "boundaries": ["", ""],
            "legacy_artifact": "", "legacy_notes": "", "confidence": "", "origin": "",
            "chunk_words": 1, "locate_words": 1, "context": 1, "most": 1,
        }))
        .unwrap();
        let vocabulary = serde_json::from_value(json!({
            "page_cap": 100, "undated": "0000-00-00", "short_total": 3, "limit_pass": "rebuild",
            "excerpt": 320, "compact_kind": "observation", "invalid": false, "scoped": [],
            "categories": {}, "kinds": {}, "category_labels": {}, "heading_labels": {},
            "verdicts": {}, "most_values": 64, "most_chars": 64,
            "widened_whole": 1000, "ties": {"kinds": [], "ranked": "", "too_long": "", "most_categories": 64},
        }))
        .unwrap();
        let units = serde_json::from_value(json!({
            "format": 1, "headings": {}, "scoped": [], "title_level": 1, "precisions": {}, "precision": "day",
        })).unwrap();

        let page = |size| {
            let pages = Pages::new(&reader, &config, &passages);
            let asked = Asked {
                limit: size as i64,
                size,
                categories: Some(["tide".to_owned()].into()),
                labels: Labels { categories: Some((vec!["tide".to_owned()], vec![])), ..Labels::default() },
                ..Asked::default()
            };
            statements.store(0, Ordering::Relaxed);
            let list = Units::new(&reader, &pages, &units, &vocabulary, &asked).unwrap();
            assert_eq!(list.count("in_kb"), Ok(40));
            let (found, exhausted) = list.read("in_kb", None).unwrap();
            assert!(!exhausted);
            assert_eq!(
                found[0].reference,
                "evermatter://memory/log-30#quay%20caf%C3%A9"
            );
            assert!(found.len() > size);
            assert_eq!(list.parents.borrow().len(), if size == 1 { 17 } else { 33 });
            for hit in &found[..size] {
                assert!(list.hit(hit).is_ok());
            }
            statements.load(Ordering::Relaxed)
        };
        assert_eq!([page(1), page(15)], [3, 3]);
    }
}
