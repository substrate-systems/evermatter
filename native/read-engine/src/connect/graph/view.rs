//! The stored graph as the owner's walk reads it (`epistemic_graph.GraphView`): each node and each edge in the meaning
//! that its own page gives it, and nothing of a replaced page.

use std::cell::RefCell;
use std::collections::{BTreeSet, HashMap, HashSet};
use std::rc::Rc;

use rusqlite::{OptionalExtension, Row};
use serde_json::Value;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::search;
use crate::search::pages::{dated, Pages};

use super::plan::{Place, Resolution};
use super::units::{text, Parent, Texts};
use super::State;

pub type Fields = Vec<(String, J)>;

pub struct View<'a> {
    pub reader: &'a Reader<'a>,
    pub pages: &'a Pages<'a>,
    search: &'a search::State,
    pub state: &'a State,
    texts: &'a Texts,
    parents: RefCell<HashMap<String, Option<Rc<Parent<'a>>>>>,
    nodes: RefCell<HashMap<String, Option<Rc<Node>>>>,
}

/// A node as a reply shows it.
pub struct Node {
    pub kind: String,
    pub path: String,
    pub metadata: Fields,
    pub shown: J,
}

/// An edge in the meaning of the page that wrote it.
pub struct Edge {
    pub key: String,
    pub from: String,
    pub to: String,
    pub relation: Option<String>,
    raw: String,
    pub parent: Option<String>,
    pub status: String,
    version: i64,
    hash: String,
    origin: String,
    pub source: String,
    anchor: Option<String>,
    metadata: Fields,
    /// The kind of thing that wrote it, which a reply shows of an edge whose meaning was decided when it was read.
    kind: Option<J>,
}

impl Edge {
    pub fn raw(&self) -> (J, J, J) {
        (J::str(&self.raw), J::str(&self.source), optional(&self.anchor))
    }

    pub fn shown(self, more: Fields) -> J {
        let mut fields: Fields = [
            ("edge_key", J::Str(self.key)),
            ("src_key", J::Str(self.from)),
            ("dst_key", J::Str(self.to)),
            ("relation_type", optional(&self.relation)),
            ("raw_relation", J::Str(self.raw)),
            ("parent_relation", optional(&self.parent)),
            ("registry_status", J::Str(self.status)),
            ("registry_version", J::Int(self.version)),
            ("registry_hash", J::Str(self.hash)),
            ("origin", J::Str(self.origin)),
            ("source_path", J::Str(self.source)),
            ("source_anchor", optional(&self.anchor)),
            ("metadata", J::Obj(self.metadata)),
        ]
        .into_iter()
        .map(|(name, value)| (name.to_owned(), value))
        .collect();
        fields.extend(self.kind.map(|kind| ("resolver_source_kind".to_owned(), kind)));
        fields.extend(more);
        J::Obj(fields)
    }
}

fn optional(text: &Option<String>) -> J {
    text.as_ref().map_or(J::Null, J::str)
}

fn get<'f>(fields: &'f Fields, name: &str) -> Option<&'f J> {
    fields.iter().find(|(key, _)| key == name).map(|(_, value)| value)
}

/// Python's `dict[name] = value`: a key that is there keeps its place.
fn set(fields: &mut Fields, name: &str, value: J) {
    match fields.iter_mut().find(|(key, _)| key == name) {
        Some(held) => held.1 = value,
        None => fields.push((name.to_owned(), value)),
    }
}

/// Whether Python takes a stored value for true.
fn holds(value: Option<&J>) -> bool {
    !matches!(value, None | Some(J::Null | J::Bool(false) | J::Int(0)))
        && !matches!(value, Some(J::Str(text)) if text.is_empty())
}

/// A stored text, or none for null and for a key that is not there.
fn word(value: Option<&J>) -> Result<Option<&str>, Reason> {
    match value {
        None | Some(J::Null) => Ok(None),
        Some(J::Str(text)) => Ok(Some(text)),
        Some(_) => Err(Reason::PageUnported),
    }
}

const NODES: &str = "SELECT node_key, kind, path, anchor, title, text, source_hash, line_start, line_end, \
                     json_remove(metadata, '$.structural') FROM graph_nodes";

impl<'a> View<'a> {
    pub fn new(
        reader: &'a Reader<'a>, pages: &'a Pages<'a>, search: &'a search::State, state: &'a State, texts: &'a Texts,
    ) -> View<'a> {
        View { reader, pages, search, state, texts, parents: RefCell::default(), nodes: RefCell::default() }
    }

    /// The page with its units, or none for one that recall leaves out.
    pub fn parent(&self, path: &str) -> Result<Option<Rc<Parent<'a>>>, Reason> {
        if let Some(known) = self.parents.borrow().get(path) {
            return Ok(known.clone());
        }
        self.reader.control.stop_reason().map_or(Ok(()), Err)?;
        let parent = if self.pages.recalled(path)? {
            let vocabulary = self.state.units.as_ref().ok_or(Reason::RegistrySkew)?;
            let read = Parent::read(self.reader, self.pages, self.texts, vocabulary, &self.state.generation, path)?;
            Some(Rc::new(read))
        } else {
            None
        };
        self.parents.borrow_mut().insert(path.to_owned(), parent.clone());
        Ok(parent)
    }

    /// A stored object without a comment that says where a text came from, which a reply leaves out by rules that the
    /// port does not have.
    fn fields(&self, stored: &str) -> Result<Fields, Reason> {
        self.plain(stored)?;
        match serde_json::from_str(stored) {
            Ok(J::Obj(fields)) => Ok(fields),
            _ => Err(Reason::PageUnported),
        }
    }

    fn plain(&self, text: &str) -> Result<(), Reason> {
        if self.pages.passages.attributed(text) { Err(Reason::PageUnported) } else { Ok(()) }
    }

    /// The nodes of a page, as the walk starts from them (`_seed_nodes`).
    pub fn seeds(&self, path: &str) -> Result<Vec<(String, Rc<Node>)>, Reason> {
        let lost = self.reader.fail(Reason::GraphBehind);
        let mut rows = self.reader.conn.prepare_cached(&format!("{NODES} WHERE path = ? ORDER BY node_key")).map_err(&lost)?;
        let rows: Vec<Stored> = rows.query_map([path], Stored::of).and_then(Iterator::collect).map_err(&lost)?;
        let mut seeds = Vec::new();
        for row in rows {
            let key = row.key.clone();
            if let Some(node) = self.serve(row)?.map(Rc::new) {
                self.nodes.borrow_mut().insert(key.clone(), Some(node.clone()));
                seeds.push((key, node));
            }
        }
        seeds.sort_by(|(key, node), (other, next)| (&node.kind, key).cmp(&(&next.kind, other)));
        Ok(seeds)
    }

    /// Gives each unit of a page or of all pages, with a text in it, in the order of its page and its key, until `take`
    /// has enough (`_planned_unit_rows`).
    pub fn units(
        &self, page: Option<&str>, text: Option<&str>, take: &mut dyn FnMut(String, Rc<Node>) -> bool,
    ) -> Result<(), Reason> {
        let lost = self.reader.fail(Reason::GraphBehind);
        let mut statement = self
            .reader
            .conn
            .prepare_cached(&format!(
                "{NODES} WHERE kind = ?1 AND (?2 IS NULL OR path = ?2) AND (?3 IS NULL OR title LIKE ?3 OR text LIKE ?3) \
                 ORDER BY path, node_key"
            ))
            .map_err(&lost)?;
        let like = text.map(|text| format!("%{text}%"));
        let mut rows = statement.query(rusqlite::params![self.state.candidate.kind, page, like]).map_err(&lost)?;
        while let Some(row) = rows.next().map_err(&lost)? {
            self.reader.control.stop_reason().map_or(Ok(()), Err)?;
            let row = Stored::of(row).map_err(&lost)?;
            let key = row.key.clone();
            let Some(node) = self.serve(row)?.map(Rc::new) else { continue };
            self.nodes.borrow_mut().insert(key.clone(), Some(node.clone()));
            if !take(key, node) {
                break;
            }
        }
        Ok(())
    }

    pub fn has(&self, table: &str) -> Result<bool, Reason> {
        self.reader.has_table(table)
    }

    pub fn any(&self, sql: &str, value: &str) -> Result<bool, Reason> {
        let any = self.reader.conn.prepare_cached(sql).and_then(|mut rows| rows.exists([value]));
        any.map_err(self.reader.fail(Reason::StoreError))
    }

    pub fn paths(&self, sql: &str, value: &str) -> Result<Vec<String>, Reason> {
        let paths = self.reader.conn.prepare_cached(sql).and_then(|mut rows| rows.query_map([value], |row| row.get(0))?.collect());
        paths.map_err(self.reader.fail(Reason::GraphBehind))
    }

    /// The node with this key, or none when the graph has none. A node that the graph has but does not serve refuses:
    /// Python then shows a place that no page has.
    pub fn node(&self, key: &str) -> Result<Option<Rc<Node>>, Reason> {
        if let Some(known) = self.nodes.borrow().get(key) {
            return Ok(known.clone());
        }
        let row = self
            .reader
            .conn
            .prepare_cached(&format!("{NODES} WHERE node_key = ?"))
            .and_then(|mut rows| rows.query_row([key], Stored::of).optional())
            .map_err(self.reader.fail(Reason::GraphBehind))?;
        let node = match row {
            None => None,
            Some(row) => Some(Rc::new(self.serve(row)?.ok_or(Reason::PageUnported)?)),
        };
        self.nodes.borrow_mut().insert(key.to_owned(), node.clone());
        Ok(node)
    }

    /// The page of a node, or none when the graph has no such node (`GraphView._page_at`).
    pub fn page_at(&self, key: &str) -> Result<Option<String>, Reason> {
        match key.strip_prefix("file:") {
            Some(path) => Ok(Some(path.to_owned())),
            None => self
                .reader
                .conn
                .prepare_cached("SELECT path FROM graph_nodes WHERE node_key = ?")
                .and_then(|mut rows| rows.query_row([key], |row| row.get(0)).optional())
                .map_err(self.reader.fail(Reason::GraphBehind)),
        }
    }

    /// `GraphView.serve`.
    fn serve(&self, row: Stored) -> Result<Option<Node>, Reason> {
        if !self.pages.speaks(&row.path)? {
            return Ok(None);
        }
        for text in [&row.title, &Some(row.text.clone())].into_iter().flatten() {
            self.plain(text)?;
        }
        let stored = self.fields(&row.metadata)?;
        let (kind, metadata) = if row.kind == self.state.candidate.kind {
            let Some(parent) = self.parent(&row.path)? else { return Ok(None) };
            let Some(unit) = word(get(&stored, "occurrence_key"))?.and_then(|key| parent.unit(key)) else {
                return Ok(None);
            };
            if !parent.stamped(self.reader, &stored) || row.source_hash != parent.sha256 {
                return Err(Reason::UnitsBehind);
            }
            (text(unit, "kind").to_owned(), unit_metadata(&stored, unit)?)
        } else if row.kind == "file" {
            // A page that the store does not hold as this one has no version to check the node against.
            if self.pages.recalled(&row.path)? && self.pages.version(&row.path)? != row.source_hash {
                return Err(Reason::GraphBehind);
            }
            (row.kind, self.entity(&row.path, stored)?)
        } else {
            return Err(Reason::PageUnported);
        };
        let line = |line: Option<i64>| line.map_or(J::Null, J::Int);
        let shown = J::obj([
            ("node_key", J::Str(row.key)),
            ("kind", J::str(&kind)),
            ("path", J::str(&row.path)),
            ("anchor", optional(&row.anchor)),
            ("title", optional(&row.title)),
            ("text", J::Str(row.text)),
            ("source_hash", J::Str(row.source_hash)),
            ("line_start", line(row.line_start)),
            ("line_end", line(row.line_end)),
            ("metadata", J::Obj(metadata.clone())),
        ]);
        Ok(Some(Node { kind, path: row.path, metadata, shown }))
    }

    /// The metadata of a page's node, with its entity type where the page is the hub of an entity.
    fn entity(&self, path: &str, mut metadata: Fields) -> Result<Fields, Reason> {
        let entities = &self.state.entities;
        let Some(written) = word(get(&metadata, "page_type"))? else { return Ok(metadata) };
        let key = fold::casefold(written.trim_matches(fold::is_space)).ok_or(Reason::PageUnported)?;
        if !entities.hubs.contains(&key) || !self.pages.recalled(path)? {
            return Ok(metadata);
        }
        let front = self.reader.stored_frontmatter(path)?.ok_or(Reason::PageUnported)?;
        let named = match front.get("entity_type") {
            Some(Value::String(named)) if dated(named) => return Err(Reason::PageUnported),
            Some(Value::String(named)) if !named.is_empty() => named.as_str(),
            None | Some(Value::Null | Value::String(_)) => word(get(&metadata, "scope"))?.unwrap_or_default(),
            Some(_) => return Err(Reason::PageUnported),
        };
        if let Some((id, family)) = entities.resolve(named)? {
            let (id, family) = (J::str(id), J::str(family));
            set(&mut metadata, "entity_type", id);
            set(&mut metadata, "entity_family", family);
        }
        Ok(metadata)
    }

    /// The edges that touch the nodes, in the order of their keys, up to `limit`, and whether that left any out
    /// (`GraphView.neighbor_edges`). A row that is no edge in its page's own meaning takes no place.
    pub fn edges(&self, keys: &BTreeSet<String>, limit: usize) -> Result<(Vec<Edge>, bool), Reason> {
        let lost = self.reader.fail(Reason::GraphBehind);
        let asked = serde_json::to_string(keys).map_err(|_| Reason::StoreError)?;
        let mut statement = self
            .reader
            .conn
            .prepare_cached(
                "SELECT edge_key, src_key, dst_key, relation_type, raw_relation, parent_relation, registry_status, \
                 registry_version, registry_hash, origin, source_path, source_anchor, metadata FROM graph_edges \
                 WHERE rowid IN (SELECT rowid FROM graph_edges WHERE src_key IN (SELECT value FROM json_each(?1)) \
                 UNION SELECT rowid FROM graph_edges WHERE dst_key IN (SELECT value FROM json_each(?1))) \
                 ORDER BY edge_key",
            )
            .map_err(&lost)?;
        let mut rows = statement.query([&asked]).map_err(&lost)?;
        let (mut found, mut read) = (Vec::new(), 0);
        while let Some(row) = rows.next().map_err(&lost)? {
            read += 1;
            if read > self.state.rows {
                return Err(Reason::PageUnported);
            }
            let (edge, metadata) = Edge::of(row).map_err(&lost)?;
            let Some(edge) = self.edge(edge, &metadata)? else { continue };
            if found.len() == limit {
                return Ok((found, true));
            }
            found.push(edge);
        }
        Ok((found, false))
    }

    /// `GraphView.edge`.
    fn edge(&self, mut edge: Edge, metadata: &str) -> Result<Option<Edge>, Reason> {
        for page in [Some(edge.source.clone()), self.page_at(&edge.from)?, self.page_at(&edge.to)?].into_iter().flatten() {
            if !self.pages.speaks(&page)? {
                return Ok(None);
            }
        }
        edge.metadata = self.fields(metadata)?;
        // A link that a reader of the vault made by hand hangs on bindings that the port does not check.
        if holds(get(&edge.metadata, "stored_relationship")) || get(&edge.metadata, "alias_anchor").is_some() {
            return Err(Reason::PageUnported);
        }
        if edge.status == self.state.candidate.status && !self.interpret(&mut edge)? {
            return Ok(None);
        }
        if let Some(definition) = edge.relation.as_deref().and_then(|key| self.state.relations.definition(key)) {
            set(&mut edge.metadata, "relation_family", J::str(&definition.family));
        }
        let fragment = word(get(&edge.metadata, "target_fragment"))?.filter(|fragment| !fragment.is_empty());
        if let Some(fragment) = fragment.map(str::to_owned) {
            if get(&edge.metadata, "target_resolution") != Some(&J::str("unresolved")) {
                self.land(&mut edge, &fragment)?;
            }
        }
        Ok(Some(edge))
    }

    /// Gives an edge the meaning that its page's definitions give it, or says that it is no edge there.
    fn interpret(&self, edge: &mut Edge) -> Result<bool, Reason> {
        let relations = &self.state.relations;
        let Some(parent) = self.parent(&edge.source)? else { return Ok(false) };
        let occurrence = word(get(&edge.metadata, "occurrence_key"))?.filter(|key| !key.is_empty());
        let unit = occurrence.and_then(|key| parent.unit(key));
        if occurrence.is_some() && unit.is_none() {
            return Ok(false);
        }
        let written = holds(get(&edge.metadata, "canonical")) || holds(get(&edge.metadata, "has_colon"));
        if unit.is_none() && !written && !relations.names(&edge.raw) {
            return Ok(false);
        }
        let source_kind = match unit {
            Some(unit) if edge.origin == "semantic_relation" => Some(text(unit, "kind").to_owned()),
            Some(_) => None,
            None => Some("file".to_owned()),
        };
        let page_type = || match self.reader.stored_frontmatter(&edge.source)?.ok_or(Reason::PageUnported)?.get("type") {
            None | Some(Value::Null) => Ok(None),
            Some(Value::String(kind)) if !dated(kind) => Ok(Some(kind.clone()).filter(|kind| !kind.is_empty())),
            Some(_) => Err(Reason::PageUnported),
        };
        let place = Place {
            page_type: &page_type,
            source_kind: source_kind.as_deref(),
            target_kind: word(get(&edge.metadata, "target_kind"))?,
            origin: if edge.origin == "markdown_relation" { "semantic_relation" } else { &edge.origin },
        };
        let Resolution { key, definition, status } = relations.resolve(&edge.raw, &place)?;
        if unit.is_some() && !parent.stamped(self.reader, &edge.metadata) {
            return Err(Reason::UnitsBehind);
        }
        let mut metadata = std::mem::take(&mut edge.metadata);
        set(&mut metadata, "replacement", definition.map_or(J::Null, |held| optional(&held.replaced_by)));
        // Of an edge outside its definition's scope Python says more here, and no reply shows such an edge.
        set(&mut metadata, "registry_findings", J::Arr(Vec::new()));
        let core = definition.is_some_and(|held| held.core);
        set(&mut metadata, "registry_instance", J::str(if core { "core" } else { "public" }));
        if let Some(unit) = unit {
            set(&mut metadata, "record_type", J::str("semantic_unit"));
            for name in ["unit_ref", "form", "kind", "category"] {
                set(&mut metadata, name, unit.get(name).cloned().unwrap_or(J::Null));
            }
            if text(unit, "form") == "rich" {
                set(&mut metadata, "block_kind", J::str(text(unit, "kind")));
            }
            self.dates(unit, &mut metadata)?;
        }
        edge.metadata = metadata;
        edge.relation = key.map(str::to_owned);
        edge.parent = definition.and_then(|held| held.parent.clone());
        edge.status = status.to_owned();
        edge.version = relations.core_version;
        edge.hash = relations.extension_hash.clone();
        edge.kind = Some(source_kind.map_or(J::Null, J::Str));
        Ok(true)
    }

    /// The dates of a unit, which its relations take (`date_precision.record`).
    fn dates(&self, unit: &J, metadata: &mut Fields) -> Result<(), Reason> {
        let vocabulary = self.state.units.as_ref().ok_or(Reason::RegistrySkew)?;
        let mut rows: HashMap<String, Value> = HashMap::new();
        for row in ["as_of", "until"] {
            let Some(day) = word(unit.get(row))? else { continue };
            let precision = format!("{row}_precision");
            let stated = word(unit.get(&precision))?.unwrap_or(&vocabulary.precision);
            set(metadata, row, J::str(day));
            set(metadata, &precision, J::str(stated));
            rows.extend([(row.to_owned(), Value::from(day)), (precision, Value::from(stated))]);
        }
        if self.search.units().ended(&rows, self.search.day()?) {
            set(metadata, "history", J::Bool(true));
        }
        Ok(())
    }

    /// Leads an edge with a fragment to the unit that the target page's own reading names (`GraphView._land`).
    fn land(&self, edge: &mut Edge, fragment: &str) -> Result<(), Reason> {
        let path = self.page_at(&edge.to)?;
        let mut outcome = word(get(&edge.metadata, "fragment_resolution"))?.unwrap_or_default().to_owned();
        let target = match &path {
            Some(path) => self.parent(path)?.map(|parent| (path, parent)),
            None => None,
        };
        if let Some(path) = &path {
            edge.to = format!("file:{path}");
        }
        match target {
            Some((path, parent)) => match parent.fragment(path, fragment) {
                Ok(key) => {
                    edge.to = key;
                    outcome = "unit".to_owned();
                }
                Err(status) if status == "ambiguous" || outcome == "unit" => outcome = status.to_owned(),
                Err(_) => {}
            },
            None if outcome == "unit" => outcome = "unavailable".to_owned(),
            None => {}
        }
        set(&mut edge.metadata, "fragment_resolution", J::Str(outcome));
        Ok(())
    }

    /// Whether a reply may name the place at the end of an edge that no page of the graph has
    /// (`_placeholder_path_allowed`).
    pub fn open(&self, key: &str) -> Result<bool, Reason> {
        match self.page_at(key)? {
            Some(path) => Ok(!self.pages.in_layer(&path)?),
            None => Ok(true),
        }
    }

    /// Whether the graph has a node here that recall may return, or a place that no page has (`_edge_recall_allowed`).
    pub fn recalled(&self, key: &str) -> Result<bool, Reason> {
        let held: Option<String> = self
            .reader
            .conn
            .prepare_cached("SELECT path FROM graph_nodes WHERE node_key = ?")
            .and_then(|mut rows| rows.query_row([key], |row| row.get(0)).optional())
            .map_err(self.reader.fail(Reason::GraphBehind))?;
        match held {
            Some(path) => self.pages.recalled(&path),
            None => self.open(key),
        }
    }
}

/// `epistemic_graph._served_unit_metadata`.
fn unit_metadata(stored: &Fields, unit: &J) -> Result<Fields, Reason> {
    let of = |name: &str| get(stored, name).cloned().unwrap_or(J::Null);
    let rich = get(stored, "form") == Some(&J::str("rich"));
    let mut fields = Vec::new();
    if rich {
        match get(stored, "authored") {
            Some(J::Obj(rows)) => fields.extend(rows.iter().cloned()),
            None | Some(J::Null) => {}
            Some(_) => return Err(Reason::PageUnported),
        }
    }
    let mut add = |name: &str, value: J| set(&mut fields, name, value);
    add("origin", J::str(if rich { "semantic_block" } else { "compact_observation" }));
    if rich {
        add("level", of("level"));
    }
    add("record_type", J::str("semantic_unit"));
    add("unit_ref", unit.get("unit_ref").cloned().unwrap_or(J::Null));
    for name in ["form", "category_raw", "category_key"] {
        add(name, of(name));
    }
    add("category", J::str(text(unit, "category")));
    if let Some(categories) = unit.get("categories") {
        add("categories", categories.clone());
    }
    add("kind", J::str(text(unit, "kind")));
    add("tags", get(stored, "tags").filter(|tags| holds(Some(tags))).cloned().unwrap_or(J::Arr(Vec::new())));
    for name in ["context", "parent_generation", "parent_source_hash", "parser_version"] {
        add(name, of(name));
    }
    Ok(fields)
}

/// A row of the graph's nodes.
struct Stored {
    key: String,
    kind: String,
    path: String,
    anchor: Option<String>,
    title: Option<String>,
    text: String,
    source_hash: String,
    line_start: Option<i64>,
    line_end: Option<i64>,
    metadata: String,
}

impl Stored {
    fn of(row: &Row) -> rusqlite::Result<Stored> {
        Ok(Stored {
            key: row.get(0)?,
            kind: row.get(1)?,
            path: row.get(2)?,
            anchor: row.get(3)?,
            title: row.get(4)?,
            text: row.get(5)?,
            source_hash: row.get(6)?,
            line_start: row.get(7)?,
            line_end: row.get(8)?,
            metadata: row.get(9)?,
        })
    }
}

impl Edge {
    /// A row of the graph's edges, and its metadata as stored.
    fn of(row: &Row) -> rusqlite::Result<(Edge, String)> {
        let edge = Edge {
            key: row.get(0)?,
            from: row.get(1)?,
            to: row.get(2)?,
            relation: row.get(3)?,
            raw: row.get(4)?,
            parent: row.get(5)?,
            status: row.get(6)?,
            version: row.get(7)?,
            hash: row.get(8)?,
            origin: row.get(9)?,
            source: row.get(10)?,
            anchor: row.get(11)?,
            metadata: Vec::new(),
            kind: None,
        };
        Ok((edge, row.get(12)?))
    }
}

/// The nodes that a walk has met.
pub type Seen = HashSet<String>;
