//! Which collection of Records a saved page belongs to by what the collections declare of their own pages
//! (`collection_claims.route_page`), and what the answer of the save says of it.
//!
//! The values that a collection's rows repeat count as its words too. They are read again only for a collection that
//! a commit has touched since, and only once a page holds a part of what that collection declares. A save reads them
//! before its turn, and its turn asks only whether a commit has touched one of those collections since (`Basis`).

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::{Arc, Mutex, PoisonError};

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use super::page::{self, Side};
use super::rules::Rules;
use super::words::{matched, Words};
use super::{back, require};
use crate::cells::{Fault, Memo};
use crate::derive::inputs::Inputs;
use crate::derive::page::Page;
use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
use crate::derive::unicode::strip;
use crate::derive::units::Unit;
use crate::derive::value::V;
use crate::derive::Derived;
use crate::json::J;
use crate::protocol::Reason::{CollectionShape, Surface};
use crate::rows::Stored;
use crate::save::Refusal;

/// The facet of a page that says what it is, where a value may also say only where the page stands.
const TYPE: &str = "type";
/// The most tags of one row that count.
const MAX_ROW_TAGS: usize = 256;

/// What the collections declare, and how a page is compared with it. Python states all of it.
#[derive(Deserialize)]
pub struct Routing {
    pub words: Words,
    /// Types that say where a page stands and not what it is about.
    layers: BTreeSet<String>,
    /// Words that say nothing of a collection whose rows repeat them.
    hollow: BTreeSet<String>,
    /// How many of a collection's own words a page shares that holds only a part of its declaration.
    min_shared: usize,
    /// How many of the shared words an answer names.
    max_shown: usize,
    /// The collections that declare which pages are theirs.
    targets: Vec<Target>,
    /// The manifest that each collection of the store had when Python stated the targets.
    manifests: BTreeMap<String, String>,
}

#[derive(Deserialize)]
struct Target {
    id: String,
    path: String,
    title: String,
    /// The values that a page of the collection has, by facet.
    declares: BTreeMap<String, BTreeSet<String>>,
    /// The words that the manifest lists.
    claims: Vec<String>,
    natural_key: Vec<String>,
    /// Whether every row can be read. Otherwise no row counts.
    has_whole_rows: bool,
    /// The fields whose repeated values are words of the collection.
    fields: BTreeMap<String, Counted>,
    /// The title and the reference of the page that says how to write such a row.
    method: Option<(String, String)>,
}

/// The pages that rows link, by the collection's path and the page's: under which reference, and where the rows of one
/// finding stand. Python names no row where one stands in a file, which it has looked at.
#[derive(Deserialize)]
pub struct Filed(BTreeMap<String, BTreeMap<String, Vec<(String, Vec<String>)>>>);

impl Filed {
    /// Whether a row that still stands (`due_state._page_exists`) links the page under this reference. Python keeps
    /// such a row over the next save of the page.
    fn holds(&self, store: &Connection, collection: &str, page: &str, reference: &str) -> Result<bool, Refusal> {
        let Some(findings) = self.0.get(collection).and_then(|pages| pages.get(page)) else { return Ok(false) };
        let mut stands = store.prepare(
            "SELECT EXISTS (SELECT 1 FROM collections WHERE manifest_path = ?1 OR source_path = ?1) \
             OR EXISTS (SELECT 1 FROM items WHERE view_path = ?1)",
        )?;
        for (cited, rows) in findings.iter().rev() {
            let mut is_filed = rows.is_empty();
            for row in rows {
                is_filed = is_filed || stands.query_row([row], |found| found.get(0))?;
            }
            if is_filed {
                return Ok(cited == reference);
            }
        }
        Ok(false)
    }
}

#[derive(Deserialize)]
struct Counted {
    /// The most different values of a field that is more than free text.
    most: Option<usize>,
    is_list: bool,
}

/// The collection that a page belongs to.
pub struct Found<'a> {
    target: &'a Target,
    /// Whether the page holds all that the collection declares, and not only a part.
    is_whole: bool,
    /// The first value that the page holds, for each facet.
    held: Vec<String>,
    shared: BTreeSet<String>,
}

/// The collections that one comparison weighed, each at the point where it was read. A collection that is kept in files
/// has no such point.
#[derive(Default)]
pub struct Basis(Vec<(String, Point)>);

impl Basis {
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// Whether no commit has touched one of these collections since.
    pub fn stands(&self, store: &Connection) -> Result<bool, Refusal> {
        let manifests = manifests(store)?;
        for (id, at) in &self.0 {
            if Point::of(store, id, &manifests)?.is_none_or(|(now, _)| now != *at) {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

type Facets = BTreeMap<String, BTreeSet<String>>;

impl Routing {
    /// Whether the store has the collections that Python read this from, if the answer names one at all.
    pub fn fits(&self, store: &Connection) -> Result<bool, Refusal> {
        Ok(manifests(store)? == self.manifests)
    }

    /// What the answer says of the page's collection, if anything, and which rows that rests on.
    pub fn advice(
        &self, store: &Connection, page: &Page, note: &Side, units: &[&Unit], inputs: &Inputs, rules: &Rules,
    ) -> Result<(Option<J>, Basis), Refusal> {
        if rules.is_routing_off {
            return Ok((None, Basis::default()));
        }
        let tags = strings(page.field("tags"))?;
        let unit_tags = units.iter().flat_map(|unit| unit.tags.iter().map(String::as_str));
        let title = page.title_as_written();
        let written = [title.as_str()].into_iter().chain(tags.iter().map(String::as_str)).chain(unit_tags);
        let mut categories = strings(page.field("category"))?;
        for unit in units {
            categories.extend(page::categories(unit, inputs, rules)?.into_iter().map(str::to_owned));
        }
        let stated = [
            (TYPE, strings(page.field(TYPE))?),
            ("category", categories),
            ("project", page.projects()?.into_iter().collect()),
            ("tags", tags.clone()),
        ];
        let (found, basis) = self.find(store, written, stated)?;
        let Some(found) = found else { return Ok((None, basis)) };
        // For a page of the collection that no row cites, Python goes on to ask for the row or to propose it, in the
        // words of the caller's surface.
        let is_filed = || rules.filed.holds(store, &found.target.path, page.path, &note.stored_ref());
        require(!found.is_whole || is_filed()?, Surface)?;
        Ok((Some(self.answer(&found)), basis))
    }

    /// `collection_claims.route_page` of a page with these words and facets.
    pub fn find<'a>(
        &self, store: &Connection, written: impl Iterator<Item = &'a str>,
        stated: impl IntoIterator<Item = (&'a str, Vec<String>)>,
    ) -> Result<(Option<Found<'_>>, Basis), Refusal> {
        self.route(store, &self.words.terms(written)?, &self.facets(stated)?)
    }

    fn facets<'a>(&self, stated: impl IntoIterator<Item = (&'a str, Vec<String>)>) -> Derived<Facets> {
        let mut facets = Facets::new();
        for (key, values) in stated {
            let values = values.iter().map(|value| self.words.value(value));
            let mut values = values.collect::<Derived<BTreeSet<_>>>()?;
            values.remove("");
            facets.insert(key.to_owned(), values);
        }
        Ok(facets)
    }

    fn route(
        &self, store: &Connection, words: &BTreeSet<String>, facets: &Facets,
    ) -> Result<(Option<Found<'_>>, Basis), Refusal> {
        let (mut whole, mut part, mut basis) = (Vec::new(), Vec::new(), Basis::default());
        for target in &self.targets {
            let held = target.held(facets);
            if held.is_empty() {
                continue;
            }
            if held.len() == target.declares.len() {
                whole.push((target, held));
            } else if self.is_silent_on_the_rest(target, facets) {
                let listed = self.words.terms(target.claims.iter().map(String::as_str))?;
                if matched(words, &listed).len() >= self.min_shared {
                    part.push((target, held));
                }
            }
        }
        let is_whole = !whole.is_empty();
        let held_by = if is_whole { whole } else { part };
        // The words decide only between collections of which the page holds as much.
        let most = held_by.iter().map(|(_, held)| held.len()).max().unwrap_or_default();
        let mut best: Vec<Found> = Vec::new();
        for (target, held) in held_by.into_iter().filter(|(_, held)| held.len() == most) {
            let claims = self.claims(store, target, &mut basis)?;
            let shared: BTreeSet<String> = matched(words, &claims).into_iter().map(str::to_owned).collect();
            match best.first().map_or(0, |known| known.shared.len()) {
                known if shared.len() < known => continue,
                known if shared.len() > known => best.clear(),
                _ => {}
            }
            best.push(Found { target, is_whole, held, shared });
        }
        // A tie says nothing.
        Ok((best.pop().filter(|_| best.is_empty()), basis))
    }

    /// `collection_claims.silent_on_the_rest`: a page that states another value has said that it is something else.
    fn is_silent_on_the_rest(&self, target: &Target, facets: &Facets) -> bool {
        target.declares.iter().all(|(key, allowed)| {
            let Some(stated) = facets.get(key) else { return true };
            let says_other = stated.iter().any(|value| key != TYPE || !self.layers.contains(value));
            !says_other || !stated.is_disjoint(allowed)
        })
    }

    /// `record_governance.effective_claims`, as `RoutingCorpus` compares them.
    fn claims(&self, store: &Connection, target: &Target, basis: &mut Basis) -> Result<BTreeSet<String>, Refusal> {
        let mut claims: BTreeSet<String> = target.claims.iter().cloned().collect();
        let stands = Point::of(store, &target.id, &self.manifests)?;
        basis.0.extend(stands.iter().map(|(at, _)| (target.id.clone(), at.clone())));
        if target.has_whole_rows {
            let (at, encoding) = stands.ok_or_else(|| back(CollectionShape))?;
            let repeated = target.repeated(store, &self.words, at, &encoding)?;
            claims.extend(repeated.difference(&self.hollow).cloned());
        }
        Ok(self.words.terms(claims.iter().map(String::as_str))?)
    }

    /// `collection_claims._advisory`, with the method that the save adds.
    pub fn answer(&self, found: &Found) -> J {
        let target = found.target;
        let list = |items: &[String]| J::Arr(items.iter().map(J::str).collect());
        let shown = found.shared.iter().take(self.max_shown).map(J::str).collect();
        let mut answer = vec![
            ("collection", J::str(&target.path)),
            ("title", J::str(&target.title)),
            ("matched_terms", J::Arr(shown)),
        ];
        if found.is_whole {
            answer.push(("matched_predicates", list(&found.held)));
        }
        answer.push(("natural_key", list(&target.natural_key)));
        answer.push(("strength", J::str(if found.is_whole { "strong" } else { "moderate" })));
        if let Some((title, reference)) = &target.method {
            answer.push(("method", J::obj([("title", J::str(title)), ("read_ref", J::str(reference))])));
        }
        J::Obj(answer.into_iter().map(|(key, value)| (key.to_owned(), value)).collect())
    }
}

/// `semantic_writes._frontmatter_strings` of one field.
fn strings(field: Option<&V>) -> Derived<Vec<String>> {
    let values = match field {
        Some(V::Str(value)) => vec![value.clone()],
        Some(V::Seq(items)) => {
            let plain = items.iter().filter(|item| matches!(item, V::Str(_) | V::Int(_) | V::Float(_) | V::Bool(_)));
            plain.map(V::text).collect::<Derived<_>>()?
        }
        _ => Vec::new(),
    };
    Ok(values.into_iter().filter(|value| !strip(value).is_empty()).collect())
}

/// Each collection of the store with its current manifest's digest.
fn manifests(store: &Connection) -> Result<BTreeMap<String, String>, Refusal> {
    let mut rows = store.prepare(
        "SELECT c.collection_id,m.manifest_hash FROM collections c JOIN collection_manifests m \
         ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version",
    )?;
    let found = rows.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?.collect::<rusqlite::Result<_>>()?;
    Ok(found)
}

/// The words that a collection's rows repeated at one point of its history.
struct Held {
    at: Point,
    words: Arc<BTreeSet<String>>,
}

/// The point of a collection's history that a commit to it leaves: its audit chain names every change before it.
#[derive(Clone, PartialEq, Eq)]
struct Point {
    head: Option<String>,
    generation: i64,
    updated: i64,
    manifest: String,
}

impl Point {
    /// Where a collection stands, and how its rows are encoded. None is a collection that is kept in files.
    fn of(
        store: &Connection, id: &str, manifests: &BTreeMap<String, String>,
    ) -> rusqlite::Result<Option<(Point, String)>> {
        let Some(manifest) = manifests.get(id).cloned() else { return Ok(None) };
        let now = "SELECT audit_head,generation,updated_txn,encoding FROM collections WHERE collection_id=?";
        let read = |row: &rusqlite::Row| {
            Ok((Point { head: row.get(0)?, generation: row.get(1)?, updated: row.get(2)?, manifest }, row.get(3)?))
        };
        store.query_row(now, [id], read).optional()
    }
}

/// By the collection's id. The word lists come with the release, so one process sees one version of them.
static HELD: Mutex<BTreeMap<String, Held>> = Mutex::new(BTreeMap::new());

impl Target {
    /// `collection_claims.held_predicates`.
    fn held(&self, facets: &Facets) -> Vec<String> {
        let held = |(key, allowed): (&String, &BTreeSet<String>)| {
            facets.get(key)?.intersection(allowed).next().map(|value| format!("{key}:{value}"))
        };
        self.declares.iter().filter_map(held).collect()
    }

    fn repeated(
        &self, store: &Connection, words: &Words, at: Point, encoding: &str,
    ) -> Result<Arc<BTreeSet<String>>, Refusal> {
        let held = || HELD.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(known) = held().get(&self.id).filter(|known| known.at == at) {
            return Ok(known.words.clone());
        }
        let found = Arc::new(self.count(store, words, encoding)?);
        // Without a head, the point does not name every change before it.
        if at.head.is_some() {
            held().insert(self.id.clone(), Held { at, words: found.clone() });
        }
        Ok(found)
    }

    /// `due_state._observed_claim_counts` over the current rows, and the words of each value that two rows have.
    fn count(&self, store: &Connection, words: &Words, encoding: &str) -> Result<BTreeSet<String>, Refusal> {
        if self.fields.is_empty() {
            return Ok(BTreeSet::new());
        }
        let unread = |fault: Fault| match fault {
            Fault::Sql(error) => Refusal::from(error),
            Fault::Cell(_) => back(CollectionShape),
        };
        let stored = Stored::open(store, &self.id, encoding)?.ok_or_else(|| back(CollectionShape))?;
        // A field with more values than its bound says nothing, so the rest of it is not read.
        let mut counts: Vec<Option<HashMap<String, usize>>> = vec![Some(HashMap::new()); self.fields.len()];
        let mut forms: HashMap<String, String> = HashMap::new();
        let names: Vec<&str> = self.fields.keys().map(String::as_str).collect();
        let select = format!(
            "SELECT {},{} FROM {} WHERE i.collection_id=?",
            stored.current(),
            stored.columns(&names),
            stored.join()
        );
        let (mut statement, memo) = (store.prepare(&select)?, Memo::default());
        let mut rows = statement.query([&self.id])?;
        while let Some(row) = rows.next()?.filter(|_| counts.iter().any(Option::is_some)) {
            require(row.get::<_, Option<bool>>(0)? == Some(true), CollectionShape)?;
            let cells = stored.cells(row, 1, &names, usize::MAX).map_err(unread)?;
            for ((at, (name, field)), known) in self.fields.iter().enumerate().zip(&mut counts) {
                let Some(count) = known else { continue };
                let value = cells.value(store, &memo, row, at, name).map_err(unread)?;
                let mut seen = BTreeSet::new();
                for text in field.texts(&value) {
                    let form = match forms.get(&text) {
                        Some(form) => form.clone(),
                        None => {
                            let form = Vec::from_iter(words.terms([strip(&text)])?).join(" ");
                            forms.insert(text, form.clone());
                            form
                        }
                    };
                    if !form.is_empty() {
                        seen.insert(form);
                    }
                }
                for form in seen {
                    *count.entry(form).or_default() += 1;
                }
                if field.most.is_some_and(|most| count.len() > most) {
                    *known = None;
                }
            }
        }
        let repeated = counts.iter().flatten().flatten().filter(|(_, count)| **count > 1);
        Ok(words.terms(repeated.map(|(form, _)| form.as_str()))?)
    }
}

impl Counted {
    /// The plain values of a cell as Python writes them; a list counts whole or not at all.
    fn texts(&self, value: &J) -> Vec<String> {
        let text = |value: &J| match value {
            J::Str(text) => Some(text.clone()),
            J::Bool(value) => Some(if *value { "True" } else { "False" }.to_owned()),
            J::Int(_) | J::Big(_) | J::Float(_) => Some(dumps(value, UNICODE_COMPACT)),
            _ => None,
        };
        match value {
            J::Arr(items) if self.is_list && items.len() <= MAX_ROW_TAGS => {
                items.iter().map(text).collect::<Option<_>>().unwrap_or_default()
            }
            value if !self.is_list => text(value).into_iter().collect(),
            _ => Vec::new(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A row that a later commit took away would let the engine answer where Python asks the caller for the row.
    #[test]
    fn a_page_is_filed_while_a_row_under_its_reference_stands() {
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(
                "CREATE TABLE collections(manifest_path, source_path); CREATE TABLE items(view_path);
                 INSERT INTO collections VALUES ('Boats/_collection.md', 'Boats/Log.md');
                 INSERT INTO items VALUES ('Boats/Items/eider.md'), ('Boats/Items/heron.md');",
            )
            .unwrap();
        let filed: Filed = serde_json::from_value(serde_json::json!({"Boats/_collection.md": {
            "in_an_item.md": [["ref-1", ["Boats/Items/eider.md"]]],
            "in_a_log.md": [["ref-1", ["Boats/Log.md"]]],
            "in_a_file.md": [["ref-1", []]],
            "twice.md": [["ref-0", ["Boats/Items/heron.md"]], ["ref-1", ["Boats/Items/eider.md"]]],
        }}))
        .unwrap();
        let holds = |page: &str, reference: &str| filed.holds(&store, "Boats/_collection.md", page, reference).unwrap();
        for page in ["in_an_item.md", "in_a_log.md", "in_a_file.md", "twice.md"] {
            assert!(holds(page, "ref-1"), "{page}");
            assert!(!holds(page, "ref-0"), "{page} under an older reference");
        }
        assert!(!holds("unknown.md", "ref-1"));
        assert!(!filed.holds(&store, "Quays/_collection.md", "in_an_item.md", "ref-1").unwrap());

        store.execute("DELETE FROM items WHERE view_path = 'Boats/Items/eider.md'", []).unwrap();
        assert!(!holds("in_an_item.md", "ref-1"), "its row is gone");
        assert!(holds("twice.md", "ref-0") && !holds("twice.md", "ref-1"), "the row under the older reference stands");
    }
}
