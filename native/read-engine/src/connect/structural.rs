//! The candidates that the graph gives (`epistemic_graph._shared_source_candidates` and `_structural_candidates`), and the
//! relations between two pages that settle a plain one (`_specific_pairs`).
//!
//! An edge of a unit, and one of a relation that is not a shipped one, is stored as its author wrote it. What it means is
//! decided here when it is read, as `GraphView.edge` does it, from the units of the page that wrote it.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::rc::Rc;

use rusqlite::{params_from_iter, types, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::recall::methods::{self, Methods};
use crate::search::pages::Pages;
use crate::search::query::space;
use crate::search::units::{self, Unit};
use crate::search::words;
use crate::sha256;

use super::candidates::Candidate;

pub const SHARED_SOURCES: &str = "shared_sources";
pub const LIFT: &str = "unit_relation_lift";
pub const SHARED_QUESTION: &str = "shared_open_question";
pub const SHARED_TARGET: &str = "shared_resolution_target";

/// What the makers look for (`read_engine_relation_suggest_state._graph`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// What a reference begins with.
    scheme: String,
    /// The kind of a stored unit, and the status of an edge whose meaning is decided when it is read.
    unit: String,
    candidate: String,
    /// The origin of a relation in a page's own list, and of one that a unit names.
    of_page: String,
    of_unit: String,
    /// The field in which a page names its Sources, and the relation that it states.
    pub field: String,
    pub sources: String,
    /// Every spelling of that relation, and of those that answer or settle their target.
    pub source_labels: Vec<String>,
    settling_labels: Vec<String>,
    /// Each way to write a relation, and each relation by its key.
    spellings: HashMap<String, Spelling>,
    meanings: HashMap<String, Meaning>,
    questions: Questions,
    /// How many rows `_shared_source_candidates` takes.
    shared: usize,
    /// `_STRUCTURAL_ROW_LIMIT`, `_STRUCTURAL_CANDIDATE_LIMIT` and `_STRUCTURAL_EVIDENCE_MATCHES`.
    rows: usize,
    candidates: usize,
    matches: usize,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Spelling {
    means: String,
    /// The spelling is a key itself, or a key or an alias.
    key: bool,
    listed: bool,
    pub label: String,
    /// It says only that two pages are connected.
    pub bare: bool,
    /// A unit's relation in this spelling can become one of its page.
    lifts: bool,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Meaning {
    parent: Option<String>,
    family: String,
    specific: bool,
    lifts: bool,
    settles: bool,
    /// The relation holds only between some pages or units, which is not ported.
    scoped: bool,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Questions {
    /// The labels that find the rows, of a unit's categories and of its kind.
    category_labels: Vec<String>,
    kind_labels: Vec<String>,
    /// The kinds that are questions, and the categories that make one of any unit.
    kinds: HashSet<String>,
    units: Methods,
}

impl Config {
    /// What a relation means that a page wrote (`RelationRegistry.resolve`), with the spelling that the registry reads.
    fn read(&self, raw: &str) -> Result<Option<(String, &Spelling)>, Reason> {
        if !words::portable(raw) {
            return Err(Reason::PageUnported);
        }
        let label = normalized(raw);
        Ok(self.spellings.get(&label).map(|spelling| (label, spelling)))
    }

    pub fn spelling(&self, label: &str) -> Result<&Spelling, Reason> {
        self.spellings.get(label).ok_or(Reason::RegistrySkew)
    }

    /// The relation of a page to its Sources, or one that extends it.
    fn states_sources(&self, key: &str) -> bool {
        key == self.sources || self.meaning(key).and_then(|meaning| meaning.parent.as_ref()) == Some(&self.sources)
    }

    fn meaning(&self, key: &str) -> Option<&Meaning> {
        self.meanings.get(key)
    }
}

/// `relation_registry.normalize_relation`, of a text that lowers here as in Python.
fn normalized(raw: &str) -> String {
    let lower = raw.trim_matches(space).to_lowercase();
    let (mut label, mut gap) = (String::new(), false);
    for c in lower.trim_end_matches(':').chars() {
        let separates = space(c) || c == '-';
        if !separates {
            label.push(c);
        } else if !gap {
            label.push('_');
        }
        gap = separates;
    }
    label
}

/// An edge as the store holds it.
struct Row {
    src: String,
    dst: String,
    /// The page that the edge leads to.
    dst_page: Option<String>,
    relation: Option<String>,
    raw: String,
    status: String,
    source: String,
    anchor: Option<String>,
    metadata: Option<String>,
    origin: String,
}

const COLUMNS: &str = "e.src_key, e.dst_key, e.dst_page_key, e.relation_type, e.raw_relation, e.registry_status, \
                       e.source_path, e.source_anchor, e.metadata, e.origin";

/// What `GraphView.edge` reads of an edge that means what its page says.
#[derive(Default, Deserialize)]
struct Metadata {
    occurrence_key: Option<String>,
    #[serde(default)]
    canonical: Value,
    #[serde(default)]
    has_colon: Value,
    #[serde(default)]
    stored_relationship: Value,
    bound_target_path: Option<String>,
    bound_target_parent: Option<String>,
    bound_source_parent: Option<String>,
    #[serde(default)]
    target_fragment: Value,
    target_resolution: Option<String>,
}

/// The relations of pages themselves, read once (`_authored_relations`).
#[derive(Default)]
pub struct Authored {
    /// By the page that wrote it: the node that a relation leads to, what it means and where it was written.
    served: HashMap<String, HashSet<(Option<String>, String, String)>>,
    /// The page, the node and the relation as written, of each line in a page's own list of relations.
    written: HashSet<(String, String, String)>,
}

impl Authored {
    /// Whether the page has a line in its list of relations that names this node by this spelling.
    pub fn writes(&self, page: &str, node: &str, spelling: &str) -> bool {
        self.written.contains(&(page.to_owned(), node.to_owned(), spelling.to_owned()))
    }

    /// Whether a line in the page's list of relations names this node as its Source.
    pub fn names_source(&self, page: &str, node: &str, config: &Config) -> bool {
        self.served.get(page).into_iter().flatten().any(|(to, means, origin)| {
            to.as_deref() == Some(node) && *origin == config.of_page && config.states_sources(means)
        })
    }

    /// Whether a relation of the page leads to this node and means this.
    pub fn means(&self, page: &str, node: Option<&str>, relation: &str) -> bool {
        self.served.get(page).into_iter().flatten().any(|(to, means, _)| to.as_deref() == node && means == relation)
    }
}

/// What one maker found for a page.
#[derive(Default)]
pub struct Made {
    /// Each candidate, with the relation as the first unit wrote it where units state it.
    pub found: Vec<(Candidate, Option<String>)>,
    /// Every page that a row led to, also where `found` leaves it out.
    pub reached: Vec<String>,
    /// A limit left something out.
    pub cut: bool,
}

/// What the pages say about each other themselves, and the relation that says no more than that.
struct Known<'k> {
    authored: &'k Authored,
    generic: &'k str,
}

impl Known<'_> {
    fn relates(&self, from: &str, other: &str) -> bool {
        self.authored.means(from, Some(&format!("file:{other}")), self.generic)
    }
}

/// An edge that Python serves.
struct Edge {
    row: Row,
    /// The key of its relation. None for one that the registry does not have.
    means: Option<String>,
    /// Where the unit that wrote it stands in its page.
    unit: Option<String>,
    /// It leads to a part of the page, which Python looks up again.
    part: bool,
}

/// A page with what the references of its units are made of.
pub(crate) struct Held {
    page: units::Page,
    reference: String,
    taken: HashSet<String>,
    sha256: String,
    revision: i64,
}

/// Python's truth of a stored value.
fn holds(value: &Value) -> bool {
    match value {
        Value::Null | Value::Bool(false) => false,
        Value::String(text) => !text.is_empty(),
        Value::Number(number) => number.as_f64() != Some(0.0),
        _ => true,
    }
}

fn marks(count: usize) -> String {
    vec!["?"; count].join(",")
}

/// The page of a node key that stands for a page.
fn page_of(key: &str) -> Option<&str> {
    key.strip_prefix("file:")
}

/// The part of the graph that one call reads (`GraphView`).
pub struct View<'a> {
    pub reader: &'a Reader<'a>,
    pub pages: &'a Pages<'a>,
    pub config: &'a Config,
    vocabulary: &'a units::Vocabulary,
    pub(crate) held: HashMap<String, Option<Rc<Held>>>,
}

impl<'a> View<'a> {
    pub fn new(reader: &'a Reader<'a>, pages: &'a Pages<'a>, config: &'a Config, vocabulary: &'a units::Vocabulary) -> View<'a> {
        View { reader, pages, config, vocabulary, held: HashMap::new() }
    }

    fn on_time(&self) -> Result<(), Reason> {
        if self.reader.control.late() { Err(self.reader.control.refusal(Reason::Deadline)) } else { Ok(()) }
    }

    /// `GraphView.parent`: the units of a page that recall may return.
    fn parent(&mut self, path: &str) -> Result<Option<Rc<Held>>, Reason> {
        if let Some(known) = self.held.get(path) {
            return Ok(known.clone());
        }
        self.on_time()?;
        let read = if self.pages.recalled(path)? { units::of_page(self.reader, self.vocabulary, path)? } else { None };
        let held = match read {
            None => None,
            Some(page) => {
                let (sha256, revision): (String, i64) = self
                    .reader
                    .conn
                    .prepare_cached("SELECT sha256, revision FROM store_pages WHERE path = ?")
                    .and_then(|mut statement| {
                        statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))).optional()
                    })
                    .map_err(self.reader.fail(Reason::StoreError))?
                    .ok_or(Reason::PageUnported)?;
                let reference = methods::reference(page.parent_ref.as_deref(), path)?;
                let taken = methods::taken(self.reader.conn, &page, &reference, path)
                    .map_err(self.reader.fail(Reason::StoreError))?;
                Some(Rc::new(Held { page, reference, taken, sha256, revision }))
            }
        };
        self.held.insert(path.to_owned(), held.clone());
        Ok(held)
    }

    /// The reference of a unit (`semantic_units.source_bound_units`). Two units of one name have none in Python.
    fn reference(&self, held: &Held, unit: &Unit) -> Result<String, Reason> {
        let own = match &unit.anchor {
            Some(anchor) if held.taken.contains(anchor) => return Err(Reason::PageUnported),
            Some(anchor) => methods::quoted(anchor, ""),
            None if held.page.source.as_deref() != Some(&held.sha256) => return Err(Reason::UnitsBehind),
            None => {
                let bound = format!("{}\0{}\0{}", unit.fingerprint, held.sha256, held.revision);
                format!("unit-{}", sha256::hex_digest(bound.as_bytes()))
            }
        };
        Ok(format!("{}{}{own}", self.config.scheme, held.reference))
    }

    fn reference_of(&mut self, path: &str, key: Option<&str>) -> Result<String, Reason> {
        let held = self.parent(path)?.ok_or(Reason::PageUnported)?;
        let unit = key.and_then(|key| held.page.unit(key)).ok_or(Reason::PageUnported)?;
        self.reference(&held, unit)
    }

    fn rows(&self, filter: &str, values: Vec<String>) -> Result<Vec<Row>, Reason> {
        self.on_time()?;
        let sql = format!("SELECT {COLUMNS} FROM graph_edges e WHERE {filter}");
        let values = values.into_iter().map(types::Value::Text);
        let read = |row: &rusqlite::Row| {
            Ok(Row {
                src: row.get(0)?,
                dst: row.get(1)?,
                dst_page: row.get(2)?,
                relation: row.get(3)?,
                raw: row.get::<_, Option<String>>(4)?.unwrap_or_default(),
                status: row.get::<_, Option<String>>(5)?.unwrap_or_default(),
                source: row.get::<_, Option<String>>(6)?.unwrap_or_default(),
                anchor: row.get(7)?,
                metadata: row.get(8)?,
                origin: row.get(9)?,
            })
        };
        self.reader
            .conn
            .prepare(&sql)
            .and_then(|mut statement| statement.query_map(params_from_iter(values), read)?.collect())
            .map_err(self.reader.fail(Reason::StoreError))
    }

    /// The page that a node belongs to (`_path_for_node_key`), None for a node that the graph does not hold.
    fn node_page(&self, key: &str) -> Result<Option<String>, Reason> {
        let found: Option<Option<String>> = self
            .reader
            .conn
            .prepare_cached("SELECT path FROM graph_nodes WHERE node_key = ?")
            .and_then(|mut statement| statement.query_row([key], |row| row.get(0)).optional())
            .map_err(self.reader.fail(Reason::StoreError))?;
        Ok(found.flatten().or_else(|| page_of(key).map(str::to_owned)))
    }

    /// Whether none of the pages of an edge is a replaced Source.
    fn speaks(&self, row: &Row) -> Result<bool, Reason> {
        if !self.pages.speaks(&row.source)? {
            return Ok(false);
        }
        for key in [&row.src, &row.dst] {
            let page = match page_of(key) {
                Some(page) => Some(page.to_owned()),
                None => self.node_page(key)?,
            };
            if let Some(page) = page {
                if !self.pages.speaks(&page)? {
                    return Ok(false);
                }
            }
        }
        Ok(true)
    }

    /// The edge as Python serves it (`GraphView.edge`), or None for one that it leaves out.
    fn edge(&mut self, row: Row) -> Result<Option<Edge>, Reason> {
        self.on_time()?;
        if !self.speaks(&row)? {
            return Ok(None);
        }
        let written: Metadata = match row.metadata.as_deref().filter(|text| !text.is_empty()) {
            None => Metadata::default(),
            Some(text) => serde_json::from_str(text).map_err(|_| Reason::PageUnported)?,
        };
        let part = holds(&written.target_fragment) && written.target_resolution.as_deref() != Some("unresolved");
        let unit = written.occurrence_key.clone().filter(|key| !key.is_empty());
        if row.status != self.config.candidate {
            let means = row.relation.clone();
            return Ok(Some(Edge { row, means, unit, part }));
        }
        let Some(source) = self.parent(&row.source)? else { return Ok(None) };
        let stored = holds(&written.stored_relationship);
        if stored {
            let bound = written.bound_target_path.as_deref().ok_or(Reason::PageUnported)?;
            let Some(target) = self.parent(bound)? else { return Ok(None) };
            // The unit that a stored relationship names in another page is not ported.
            if holds(&written.target_fragment) {
                return Err(Reason::PageUnported);
            }
            let rest = |reference: &str| reference.split_once("://").map_or(reference, |(_, rest)| rest).to_owned();
            let own = |held: &Held| held.reference.trim_end_matches('#').to_owned();
            if written.bound_source_parent.as_deref().map(rest) != Some(own(&source))
                || written.bound_target_parent.as_deref().is_some_and(|bound| rest(bound) != own(&target))
            {
                return Ok(None);
            }
        }
        if unit.as_deref().is_some_and(|key| source.page.unit(key).is_none()) {
            return Ok(None);
        }
        let exact = self.config.spellings.get(&row.raw);
        let spelled = holds(&written.canonical) || holds(&written.has_colon);
        if (stored && !exact.is_some_and(|known| known.key))
            || (unit.is_none() && !spelled && !exact.is_some_and(|known| known.listed))
        {
            return Ok(None);
        }
        let means = self.config.read(&row.raw)?.map(|(_, spelling)| spelling.means.clone());
        Ok(Some(Edge { row, means, unit, part }))
    }

    /// The relations that units name, of the pages, labels and targets that are given (`_unit_relation_rows`).
    fn of_units(&mut self, sources: Option<&[String]>, labels: Option<&[String]>, targets: Option<&BTreeSet<String>>) -> Result<Vec<Edge>, Reason> {
        let mut filter = "e.origin = ? AND e.registry_status = ? AND e.src_key <> ('file:' || e.source_path)".to_owned();
        let mut values = vec![self.config.of_unit.clone(), self.config.candidate.clone()];
        if let Some(sources) = sources {
            filter += &format!(" AND e.source_path IN ({})", marks(sources.len()));
            values.extend(sources.iter().cloned());
        }
        if let Some(labels) = labels {
            filter += &format!(" AND e.raw_relation IN ({})", marks(labels.len()));
            values.extend(labels.iter().cloned());
        }
        if let Some(targets) = targets {
            filter += &format!(" AND e.dst_page_key IN ({})", marks(targets.len()));
            values.extend(targets.iter().cloned());
        }
        let mut found = Vec::new();
        for row in self.rows(&(filter + " ORDER BY e.rowid"), values)? {
            found.extend(self.edge(row)?.filter(|edge| edge.means.is_some()));
        }
        Ok(found)
    }

    /// `_authored_relations`: what the pages `from` relate as pages, not as the units on them.
    pub fn authored(&mut self, from: &[String]) -> Result<Authored, Reason> {
        let mut authored = Authored::default();
        let filter = format!("e.source_path IN ({}) AND e.src_key = ('file:' || e.source_path)", marks(from.len()));
        for row in self.rows(&filter, from.to_vec())? {
            if row.origin == self.config.of_page {
                authored.written.extend(row.dst_page.clone().map(|to| (row.source.clone(), to, row.raw.clone())));
            }
            if let Some(Edge { row, means: Some(means), .. }) = self.edge(row)? {
                authored.served.entry(row.source).or_default().insert((row.dst_page, means, row.origin));
            }
        }
        Ok(authored)
    }

    fn settles(&self, edge: &Edge) -> bool {
        edge.means.as_deref().and_then(|key| self.config.meaning(key)).is_some_and(|meaning| meaning.settles)
    }

    /// `_shared_source_candidates`.
    pub fn shared_sources(&mut self, from: &str) -> Result<Vec<Candidate>, Reason> {
        let config = self.config;
        let own = format!("file:{from}");
        let labels = format!("e.registry_status = ? AND e.raw_relation IN ({})", marks(config.source_labels.len()));
        let labelled = || [&config.candidate].into_iter().chain(&config.source_labels).cloned();
        let mut mine = BTreeSet::new();
        for row in self.rows("e.src_key = ? AND e.relation_type = ?", vec![own.clone(), config.sources.clone()])? {
            mine.insert(row.dst);
        }
        for row in self.rows(&format!("e.src_key = ? AND {labels}"), [own.clone()].into_iter().chain(labelled()).collect())? {
            mine.extend(self.stating_sources(row)?.map(|(_, dst)| dst));
        }
        let mut shared = BTreeSet::new();
        for key in mine {
            // A replaced Source joins no two pages.
            if self.pages.speaks(page_of(&key).unwrap_or(&key))? {
                shared.insert(key);
            }
        }
        if shared.is_empty() {
            return Ok(Vec::new());
        }
        let others = format!("e.dst_key IN ({}) AND e.src_key LIKE 'file:%' AND e.src_key != ? ORDER BY e.src_key", marks(shared.len()));
        let named = || shared.iter().cloned().chain([own.clone()]);
        let mut plain = Vec::new();
        for row in self.rows(&format!("e.relation_type = ? AND {others}"), [config.sources.clone()].into_iter().chain(named()).collect())? {
            if self.pages.speaks(page_of(&row.src).unwrap_or(&row.src))? {
                plain.push((row.src, row.dst));
            }
        }
        let mut rows = first_rows(plain, config.shared)?;
        let mut stated = Vec::new();
        for row in self.rows(&format!("{labels} AND {others}"), labelled().chain(named()).collect())? {
            // Rows of one page more than the limit show whether the cut falls between two of one page.
            if stated.len() > config.shared && stated.last().is_some_and(|(src, _): &(String, String)| *src != row.src) {
                break;
            }
            stated.extend(self.stating_sources(row)?);
        }
        rows.extend(first_rows(stated, config.shared)?);
        rows.sort();
        rows.truncate(config.shared);
        rows.into_iter()
            .map(|(other, source)| {
                let page = |key: &str| page_of(key).map(str::to_owned).ok_or(Reason::PageUnported);
                let source = page(&source)?;
                Ok(Candidate {
                    from: from.to_owned(),
                    to: page(&other)?,
                    relation: None,
                    method: SHARED_SOURCES,
                    evidence: J::obj([("shared_source", J::str(&source))]),
                    named: vec![source],
                })
            })
            .collect()
    }

    /// The two ends of an edge that states the relation to a Source, or one that extends it.
    fn stating_sources(&mut self, row: Row) -> Result<Option<(String, String)>, Reason> {
        let Some(edge) = self.edge(row)? else { return Ok(None) };
        let states = edge.means.as_deref().is_some_and(|key| self.config.states_sources(key));
        match (states, edge.part) {
            (false, _) => Ok(None),
            (true, true) => Err(Reason::PageUnported),
            (true, false) => Ok(Some((edge.row.src, edge.row.dst))),
        }
    }

    /// The three makers of `structural` for many pages, whose units are read once. A page that relates itself to the other by
    /// `generic` shares nothing with it that a reader does not know.
    pub fn structural_of_many(&mut self, from: &[String], authored: &Authored, generic: &str) -> Result<Vec<(String, Made)>, Reason> {
        let known = Known { authored, generic };
        let units = self.of_units(Some(from), None, None)?;
        let mut of: BTreeMap<&str, Vec<&Edge>> = BTreeMap::new();
        for edge in &units {
            of.entry(&edge.row.source).or_default().push(edge);
        }
        let mut made = Vec::new();
        for (page, units) in of {
            made.push((page.to_owned(), self.lifted(page, &units, authored)?));
        }
        made.extend(self.shared_questions(from, Some(&known))?);
        let mine: Vec<&Edge> = units.iter().filter(|edge| self.settles(edge)).collect();
        made.extend(self.shared_targets(&mine, Some(&known))?);
        Ok(made)
    }

    /// `_structural_candidates`: what the page's units say about other pages, and what they share with units there.
    pub fn structural(&mut self, from: &str) -> Result<Vec<Candidate>, Reason> {
        let own = [from.to_owned()];
        let mut made = Vec::new();
        let units = self.of_units(Some(&own), None, None)?;
        if !units.is_empty() {
            let authored = self.authored(&own)?;
            made.push(self.lifted(from, &units.iter().collect::<Vec<_>>(), &authored)?);
        }
        made.extend(self.shared_questions(&own, None)?.into_iter().map(|(_, made)| made));
        let units = self.of_units(Some(&own), Some(&self.config.settling_labels), None)?;
        let mine: Vec<&Edge> = units.iter().filter(|edge| self.settles(edge)).collect();
        made.extend(self.shared_targets(&mine, None)?.into_iter().map(|(_, made)| made));
        let mut found: Vec<Candidate> = made.into_iter().flat_map(|made| made.found).map(|(candidate, _)| candidate).collect();
        let mut seen = HashSet::new();
        found.retain(|candidate| seen.insert((candidate.to.clone(), candidate.relation.clone())));
        Ok(found)
    }

    /// `_unit_relation_lift_candidates`: the relations that the author gave a unit, and not the page.
    /// `units` are the relations of the units on the page `from`, in the order of their rows.
    fn lifted(&mut self, from: &str, units: &[&Edge], authored: &Authored) -> Result<Made, Reason> {
        let config = self.config;
        let own = format!("file:{from}");
        let mut rows = Vec::new();
        for &edge in units {
            let means = edge.means.clone().unwrap_or_default();
            let Some((label, spelling)) = config.read(&edge.row.raw)? else { continue };
            let meaning = config.meaning(&means).ok_or(Reason::RegistrySkew)?;
            let to = edge.row.dst_page.clone().ok_or(Reason::PageUnported)?;
            if to == own || authored.means(from, Some(&to), &means) {
                continue;
            }
            // Whether a relation holds between these pages is asked only where it could become a candidate.
            if meaning.scoped && meaning.lifts {
                return Err(Reason::PageUnported);
            }
            rows.push((to, edge, means, label, spelling.lifts));
        }
        if rows.len() > config.rows && rows.iter().any(|row| !row.4) {
            // Python leaves out a relation that is retired before it cuts, and one that no bullet can hold after it.
            return Err(Reason::PageUnported);
        }
        rows.sort_by(|one, next| {
            let place = |row: &(String, &Edge, String, String, bool)| {
                (row.0.clone(), row.1.row.raw.clone(), written(row.1.row.anchor.as_deref()))
            };
            place(one).cmp(&place(next))
        });
        let mut made = Made { cut: rows.len() > config.rows, ..Made::default() };
        rows.truncate(config.rows);
        // The family, how the first unit spells the relation, and then each unit.
        type Lifted = (String, String, Vec<[String; 2]>, Vec<(Option<String>, String)>);
        let mut grouped: BTreeMap<(String, String), Lifted> = BTreeMap::new();
        for (to, edge, means, label, lifts) in rows {
            let meaning = config.meaning(&means).ok_or(Reason::RegistrySkew)?;
            let to = page_of(&to).ok_or(Reason::PageUnported)?;
            if !lifts || !meaning.lifts || label.is_empty() || to == from {
                continue;
            }
            let reference = self.reference_of(from, edge.unit.as_deref())?;
            made.reached.push(to.to_owned());
            let first = || (meaning.family.clone(), edge.row.raw.clone(), Vec::new(), Vec::new());
            let entry = grouped.entry((to.to_owned(), label.clone())).or_insert_with(first);
            entry.2.push([label, means]);
            entry.3.push((edge.row.anchor.clone(), reference));
        }
        made.cut |= grouped.len() > config.candidates;
        for ((to, label), (family, raw, spelled, places)) in grouped.into_iter().take(config.candidates) {
            let mut units: Vec<_> = spelled.into_iter().zip(places).collect();
            units.sort_by_key(|(_, (anchor, reference))| (anchor.clone().unwrap_or_default(), reference.clone()));
            let count = units.len();
            let shown = units.into_iter().take(config.matches).map(|([raw, means], (anchor, reference))| {
                J::obj([
                    ("unit_ref", J::Str(reference)),
                    ("anchor", text(anchor.as_deref())),
                    ("raw_relation", J::Str(raw)),
                    ("relation_type", J::Str(means)),
                ])
            });
            let evidence = J::obj([
                ("source_path", J::str(from)),
                ("relation_family", J::Str(family)),
                ("authoring_units", J::Int(count as i64)),
                ("units", J::Arr(shown.collect())),
            ]);
            let candidate = Candidate { from: from.to_owned(), to, relation: Some(label), method: LIFT, evidence, named: Vec::new() };
            made.found.push((candidate, Some(raw)));
        }
        Ok(made)
    }

    /// The units that are questions, of these pages or with one of these texts (`_question_units`).
    pub fn questions(&mut self, pages: Option<&[String]>, asked: Option<&BTreeSet<String>>) -> Result<Vec<Question>, Reason> {
        let Questions { category_labels, kind_labels, .. } = &self.config.questions;
        let has = self.reader.has_table("graph_unit_categories")?;
        let categories = marks(category_labels.len());
        // The normal form of a question is SQL in Python too, so that both sides fold it alike.
        let norm = "trim(rtrim(lower(trim(text)), '?'))";
        let mut sql = format!(
            "SELECT path, anchor, metadata, {norm} FROM graph_nodes WHERE kind = ? AND (unit_category IN ({categories}) OR \
             unit_kind IN ({})", marks(kind_labels.len()),
        );
        let mut values: Vec<String> = [&self.config.unit].into_iter().chain(category_labels).chain(kind_labels).cloned().collect();
        if has {
            sql += &format!(" OR node_key IN (SELECT c.node_key FROM graph_unit_categories c WHERE c.category_key IN ({categories}))");
            values.extend(category_labels.iter().cloned());
        }
        sql += ")";
        if let Some(pages) = pages {
            sql += &format!(" AND path IN ({})", marks(pages.len()));
            values.extend(pages.iter().cloned());
        }
        if let Some(asked) = asked {
            sql += &format!(" AND {norm} IN ({})", marks(asked.len()));
            values.extend(asked.iter().cloned());
        }
        sql += " ORDER BY path, node_key";
        type Columns = (String, Option<String>, String, String);
        let rows: Vec<Columns> = self
            .reader
            .conn
            .prepare(&sql)
            .and_then(|mut statement| {
                let read = |row: &rusqlite::Row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?));
                statement.query_map(params_from_iter(values), read)?.collect()
            })
            .map_err(self.reader.fail(Reason::PageUnported))?;
        let mut found = Vec::new();
        for (path, anchor, metadata, text) in rows {
            let Some(held) = self.parent(&path)? else { continue };
            let written: Metadata = serde_json::from_str(&metadata).map_err(|_| Reason::PageUnported)?;
            let key = written.occurrence_key.ok_or(Reason::PageUnported)?;
            let Some(unit) = held.page.unit(&key) else { continue };
            let questions = &self.config.questions;
            if unit.kind.as_ref().is_some_and(|kind| questions.kinds.contains(kind)) || questions.units.method(unit)? {
                found.push(Question { path, text, key, anchor });
            }
        }
        Ok(found)
    }

    /// `_shared_open_question_candidates`.
    fn shared_questions(&mut self, from: &[String], known: Option<&Known>) -> Result<Vec<(String, Made)>, Reason> {
        let mut mine = self.questions(Some(from), None)?;
        mine.retain(|question| !question.text.is_empty());
        if mine.is_empty() {
            return Ok(Vec::new());
        }
        let theirs = self.questions(None, Some(&mine.iter().map(|question| question.text.clone()).collect()))?;
        let mut matches: BTreeMap<String, Vec<Match>> = BTreeMap::new();
        for own in &mine {
            self.on_time()?;
            for other in theirs.iter().filter(|other| other.path != own.path && other.text == own.text) {
                if known.is_some_and(|known| known.relates(&own.path, &other.path)) {
                    continue;
                }
                let reference = self.reference_of(&own.path, Some(&own.key))?;
                let named = self.reference_of(&other.path, Some(&other.key))?;
                let shown = J::obj([
                    ("question", J::str(&own.text)),
                    ("unit_ref", J::str(&reference)),
                    ("anchor", text(own.anchor.as_deref())),
                    ("other_unit_ref", J::str(&named)),
                    ("other_anchor", text(other.anchor.as_deref())),
                ]);
                // The rows of one page are cut in the order of the other unit, and those of a batch in the order of its own.
                let cut = if known.is_some() { &reference } else { &named }.clone();
                matches.entry(own.path.clone()).or_default().push(Match {
                    other: other.path.clone(), shared: own.text.clone(), cut, order: own.text.clone(), named, reference,
                    shown, target: None,
                });
            }
        }
        Ok(self.each(SHARED_QUESTION, "shared_questions", matches))
    }

    /// `_shared_resolution_target_candidates`: two pages whose units answer or settle the same thing.
    /// `mine` are the relations that settle something, of the pages that are asked for.
    fn shared_targets(&mut self, mine: &[&Edge], known: Option<&Known>) -> Result<Vec<(String, Made)>, Reason> {
        if mine.is_empty() {
            return Ok(Vec::new());
        }
        let targets: Option<BTreeSet<String>> = mine.iter().map(|edge| edge.row.dst_page.clone()).collect();
        let mut theirs = self.of_units(None, Some(&self.config.settling_labels), Some(&targets.ok_or(Reason::PageUnported)?))?;
        theirs.retain(|edge| self.settles(edge));
        let mut matches: BTreeMap<String, Vec<Match>> = BTreeMap::new();
        for own in mine {
            self.on_time()?;
            let from = &own.row.source;
            for other in theirs.iter().filter(|other| other.row.source != *from && other.row.dst_page == own.row.dst_page) {
                if known.is_some_and(|known| known.relates(from, &other.row.source)) {
                    continue;
                }
                // Which unit of its page a relation leads to is looked up again in Python.
                if own.part || other.part {
                    return Err(Reason::PageUnported);
                }
                if other.row.dst != own.row.dst {
                    continue;
                }
                let target = self.node_page(&own.row.dst)?.ok_or(Reason::PageUnported)?;
                let reference = self.reference_of(from, own.unit.as_deref())?;
                let named = self.reference_of(&other.row.source, other.unit.as_deref())?;
                let shown = J::obj([
                    ("target", J::str(&target)),
                    ("relation", J::str(&own.row.raw)),
                    ("anchor", text(own.row.anchor.as_deref())),
                    ("unit_ref", J::str(&reference)),
                    ("other_relation", J::str(&other.row.raw)),
                    ("other_anchor", text(other.row.anchor.as_deref())),
                    ("other_unit_ref", J::str(&named)),
                ]);
                matches.entry(from.clone()).or_default().push(Match {
                    other: other.row.source.clone(), shared: own.row.dst.clone(), cut: written(other.row.anchor.as_deref()),
                    order: target.clone(), named, reference, shown, target: Some(target),
                });
            }
        }
        Ok(self.each(SHARED_TARGET, "shared_targets", matches))
    }

    fn each(&self, method: &'static str, counted: &'static str, matches: BTreeMap<String, Vec<Match>>) -> Vec<(String, Made)> {
        matches
            .into_iter()
            .map(|(from, matches)| {
                let made = self.of_matches(&from, method, counted, matches);
                (from, made)
            })
            .collect()
    }

    /// One candidate for each other page, with how much the two share and the first of it.
    fn of_matches(&self, from: &str, method: &'static str, counted: &'static str, mut matches: Vec<Match>) -> Made {
        matches.sort_by(|one, next| (&one.other, &one.shared, &one.cut).cmp(&(&next.other, &next.shared, &next.cut)));
        let mut made = Made { cut: matches.len() > self.config.rows, ..Made::default() };
        matches.truncate(self.config.rows);
        let mut grouped: BTreeMap<String, Vec<Match>> = BTreeMap::new();
        for held in matches {
            grouped.entry(held.other.clone()).or_default().push(held);
        }
        made.cut |= grouped.len() > self.config.candidates;
        made.reached = grouped.keys().cloned().collect();
        let candidate = |(to, mut held): (String, Vec<Match>)| {
            let count = held.len();
            held.sort_by(|one, next| (&one.order, &one.named, &one.reference).cmp(&(&next.order, &next.named, &next.reference)));
            let named: BTreeSet<String> = held.iter().filter_map(|held| held.target.clone()).collect();
            held.truncate(self.config.matches);
            let shown = held.into_iter().map(|held| held.shown).collect();
            let evidence = J::obj([(counted, J::Int(count as i64)), ("matches", J::Arr(shown))]);
            (Candidate { from: from.to_owned(), to, relation: None, method, evidence, named: named.into_iter().collect() }, None)
        };
        made.found = grouped.into_iter().take(self.config.candidates).map(candidate).collect();
        made
    }

    /// The pages that a relation with a meaning of its own joins to `page`, in either direction (`_specific_pairs`).
    pub fn joined(&mut self, page: &str) -> Result<HashSet<String>, Reason> {
        let own = format!("file:{page}");
        let filter = "e.origin = ? AND e.src_key = ('file:' || e.source_path) AND (e.source_path = ? OR e.dst_page_key = ?)";
        let mut joined = HashSet::new();
        for row in self.rows(filter, vec![self.config.of_page.clone(), page.to_owned(), own.clone()])? {
            let Some(Edge { row, means: Some(means), .. }) = self.edge(row)? else { continue };
            if !self.config.meaning(&means).is_some_and(|meaning| meaning.specific) {
                continue;
            }
            let to = row.dst_page.ok_or(Reason::PageUnported)?;
            let to = page_of(&to).unwrap_or(&to);
            joined.insert(if row.source == page { to.to_owned() } else { row.source });
        }
        Ok(joined)
    }
}

/// A unit that asks something.
pub struct Question {
    path: String,
    /// The question as Python compares it.
    text: String,
    key: String,
    anchor: Option<String>,
}

/// A thing that a unit of the page shares with one of another page.
struct Match {
    other: String,
    /// The order of the rows before the cut: what the two share, then the other unit's reference for a question, and its
    /// name for an answer.
    shared: String,
    cut: String,
    /// What stands before the other unit's reference in the order of the evidence.
    order: String,
    named: String,
    reference: String,
    shown: J,
    /// The page that both units lead to.
    target: Option<String>,
}

fn text(value: Option<&str>) -> J {
    value.map_or(J::Null, J::str)
}

/// How Python sorts a text that may be missing: `str(value or "")`.
fn written(value: Option<&str>) -> String {
    value.unwrap_or_default().to_owned()
}

/// The first `most` rows in the order of the pages that wrote them. Which rows of one page come first is the plan of the
/// database, so a cut between two of them refuses.
fn first_rows(mut rows: Vec<(String, String)>, most: usize) -> Result<Vec<(String, String)>, Reason> {
    if let (Some(last), Some(next)) = (rows.get(most.saturating_sub(1)), rows.get(most)) {
        let tied = rows.iter().filter(|row| row.0 == last.0);
        if last.0 == next.0 && tied.clone().any(|row| row != last) {
            return Err(Reason::PageUnported);
        }
    }
    rows.truncate(most);
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A cut among the rows of one page would show the ones that this database gives first, and not Python's.
    #[test]
    fn a_cut_never_falls_between_two_sources_of_one_page() {
        let rows = |all: &[(&str, &str)]| all.iter().map(|(src, dst)| ((*src).to_owned(), (*dst).to_owned())).collect::<Vec<_>>();
        let held = rows(&[("a", "x"), ("a", "y"), ("b", "x")]);
        assert_eq!(first_rows(held.clone(), 2), Ok(held[..2].to_vec()));
        assert_eq!(first_rows(held.clone(), 3), Ok(held.clone()));
        assert_eq!(first_rows(held, 1), Err(Reason::PageUnported));
        assert_eq!(first_rows(rows(&[("a", "x"), ("a", "x")]), 1), Ok(rows(&[("a", "x")])));
    }

    #[test]
    fn a_relation_is_spelled_as_the_registry_reads_it() {
        for (raw, label) in [(" Answers: ", "answers"), ("ties - to", "ties_to"), ("core.answers", "core.answers"), ("a_-b", "a__b")] {
            assert_eq!(normalized(raw), label);
        }
    }
}
