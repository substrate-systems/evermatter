//! What the graph joins to the page of an item (`epistemic_graph.graph_context` one step from it, then
//! `review_context._graph_section`).
//!
//! An edge between units, and one whose relation the shipped vocabulary leaves open, means what the units of its page
//! say (`search::graph::Proposed`). A replaced Source is no neighbour and hides each edge that it is an end of.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use crate::derive::edges::{MARKDOWN_RELATION, SEMANTIC_RELATION};
use crate::derive::pyjson::{dumps, UNICODE_COMPACT_SORTED};
use crate::fold;
use crate::json::J;
use crate::links;
use crate::protocol::Reason;
use crate::review::evolution::Chains;
use crate::search::graph::{Edge, Proposed, Written};
use crate::search::{self, units};
use crate::sha256;
use crate::shown;
use crate::units::{shadowed, vault_ref};

/// What a node that stands for a page starts with. A unit's node has one of the two others (`_candidate_key`).
const FILE: &str = "file:";
const SECTION: &str = "block";
const LINE: &str = "unit";
/// `graph_nodes.kind` of a page, and of a node that no row stands for.
const PAGE: &str = "file";
const NOTHING: &str = "unresolved";
/// `epistemic_graph._VIEW_ROW_LIMIT`: the most rows that Python looks at.
const ROWS: usize = 100_000;

/// The `graph` part of `state.review_context`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    relations: HashMap<String, Relation>,
    /// The place of an edge whose relation has none.
    unplaced: usize,
    /// How a relation can be registered so that its edges are followed.
    statuses: Vec<String>,
    /// Whether the profile follows an edge from either end.
    both_ways: bool,
    most_nodes: usize,
    most_edges: usize,
    /// How many edges Python looks at for each node and edge that it may show.
    inspected: usize,
    /// The kind of a unit of one line, which has no heading.
    compact_kind: String,
    generation: Generation,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Relation {
    label: String,
    place: usize,
    followed: bool,
    scoped: bool,
    /// Where an edge of this relation may come from. Empty for everywhere.
    origins: Vec<String>,
}

/// What a unit's rows are stamped with, beside its page and the parser (`semantic_index.parent_generation`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Generation {
    schema: String,
    language_registry_hash: String,
    relation_registry_hash: String,
}

/// The section, and what the sections after it take from it.
pub struct Section {
    pub shown: J,
    /// The pages among the nodes that it shows, in their order.
    pub pages: Vec<String>,
    pub cuts: Vec<String>,
}

#[derive(Clone)]
struct Node {
    key: String,
    kind: String,
    path: String,
    anchor: J,
    title: J,
    lines: [J; 2],
}

struct Row {
    key: String,
    ends: [String; 2],
    /// Without a relation where no registry has it.
    relation: String,
    raw: J,
    status: String,
    origin: String,
    source: String,
    anchor: J,
    metadata: String,
}

/// What the metadata of a row says beside its meaning.
#[derive(Default, Deserialize)]
struct Told {
    occurrence_key: Option<String>,
    #[serde(default)]
    target_fragment: Value,
    target_resolution: Option<String>,
    #[serde(default)]
    alias_anchor: Value,
    parent_generation: Option<String>,
    parent_source_hash: Option<String>,
    parser_version: Option<i64>,
}

struct View<'a> {
    chains: &'a Chains<'a>,
    refer: &'a dyn Fn(&str) -> Result<String, Reason>,
    rules: &'a Rules,
    search: &'a search::State,
    proposed: Proposed<'a>,
    nodes: HashMap<String, Option<Node>>,
    stamps: HashMap<String, (String, String)>,
}

/// The section for the page at `path`, with these bounds.
pub fn section(
    chains: &Chains, rules: &Rules, search: &search::State, path: &str, bounds: (usize, usize), refer: &dyn Fn(&str) -> Result<String, Reason>,
) -> Result<Section, Reason> {
    let (asked, edges_asked) = bounds;
    if asked == 0 {
        return Ok(told(Vec::new(), Vec::new(), [0; 4], Vec::new(), Vec::new()));
    }
    let reader = chains.loader.reader;
    if !search.graph.enabled || !rules.both_ways {
        return Err(Reason::RegistrySkew);
    }
    let most_nodes = asked.max(1).min(rules.most_nodes);
    let most_edges = edges_asked.min(rules.most_edges);
    let budget = ((most_nodes + most_edges) * rules.inspected).max(1);
    let today = search.day()?;
    let proposed = Proposed { reader, config: &search.graph, units: search.units(), today, pages: HashMap::new() };
    let mut view = View { chains, refer, rules, search, proposed, nodes: HashMap::new(), stamps: HashMap::new() };

    let mut seen: BTreeSet<String> = BTreeSet::new();
    for key in view.seeds(path)? {
        if view.node(&key)?.is_some() {
            seen.insert(key);
        }
    }
    // A page that the graph has not read yet has no node of its own.
    if !seen.contains(&format!("{FILE}{path}")) {
        return Err(Reason::GraphBehind);
    }
    let (mut rows, overflow) = view.touching(&seen, budget)?;
    let place = |row: &Row| rules.relations.get(&row.relation).map_or(rules.unplaced, |relation| relation.place);
    rows.sort_by(|one, next| (place(one), &one.key).cmp(&(place(next), &next.key)));

    let mut edges: Vec<Row> = Vec::new();
    let mut missing: BTreeMap<String, Node> = BTreeMap::new();
    let (mut nodes_cut, mut edges_cut) = (false, false);
    for row in rows {
        chains.control.stop_reason().map_or(Ok(()), Err)?;
        if !view.followed(&row)? {
            continue;
        }
        let mut ends = Vec::new();
        for key in &row.ends {
            if !seen.contains(key) {
                ends.push(match view.node(key)? {
                    Some(node) => node,
                    None => view.absent(key)?,
                });
            }
        }
        if edges.len() >= most_edges {
            edges_cut = true;
            break;
        }
        edges.push(row);
        for node in ends {
            if seen.contains(&node.key) {
                continue;
            }
            if seen.len() >= most_nodes {
                nodes_cut = true;
                continue;
            }
            seen.insert(node.key.clone());
            if node.kind == NOTHING {
                missing.insert(node.key.clone(), node);
            }
        }
    }
    let mut nodes = Vec::new();
    for key in &seen {
        nodes.extend(view.node(key)?);
    }
    nodes.extend(missing.into_values());
    let mut cuts = Vec::new();
    if nodes.len() > most_nodes {
        cuts.push(format!("nodes capped at {most_nodes} ({} more not shown)", nodes.len() - most_nodes));
        nodes.truncate(most_nodes);
    } else if nodes_cut {
        cuts.push(format!("nodes capped at {most_nodes}"));
    }
    if edges_cut {
        cuts.push(format!("edges capped at {most_edges}"));
    }
    if overflow {
        cuts.push(format!("edge inspection capped at {budget} records"));
    }

    let held: BTreeSet<&str> = nodes.iter().map(|node| node.key.as_str()).collect();
    edges.retain(|edge| edge.ends.iter().all(|key| held.contains(key.as_str())));
    let counts = [nodes.len().min(asked), edges.len().min(edges_asked), nodes.len().saturating_sub(asked), edges.len().saturating_sub(edges_asked)];
    let pages = nodes.iter().filter(|node| node.kind == PAGE).map(|node| node.path.clone()).collect();
    let mut shown_nodes = Vec::new();
    for node in nodes.iter().take(asked) {
        chains.shows(&node.path, super::revision(reader, &node.path)?);
        let [first, last] = &node.lines;
        shown_nodes.push(J::obj([
            ("node_key", J::str(&node.key)),
            ("kind", J::str(&node.kind)),
            ("path", J::str(&node.path)),
            ("anchor", node.anchor.clone()),
            ("title", node.title.clone()),
            ("line_start", first.clone()),
            ("line_end", last.clone()),
            ("ref", J::Str(refer(&node.path)?)),
        ]));
    }
    let mut shown_edges = Vec::new();
    for edge in edges.iter().take(edges_asked) {
        chains.shows(&edge.source, super::revision(reader, &edge.source)?);
        let label = rules.relations.get(&edge.relation).ok_or(Reason::RegistrySkew)?.label.as_str();
        shown_edges.push(J::obj([
            ("edge_key", J::str(&edge.key)),
            ("src_key", J::str(&edge.ends[0])),
            ("dst_key", J::str(&edge.ends[1])),
            ("relation_type", J::str(&edge.relation)),
            ("relation_label", J::str(label)),
            ("raw_relation", edge.raw.clone()),
            ("origin", J::str(&edge.origin)),
            ("source_path", J::str(&edge.source)),
            ("source_anchor", edge.anchor.clone()),
            ("source_ref", J::Str(refer(&edge.source)?)),
        ]));
    }
    Ok(told(shown_nodes, shown_edges, counts, cuts, pages))
}

fn told(nodes: Vec<J>, edges: Vec<J>, counts: [usize; 4], cuts: Vec<String>, pages: Vec<String>) -> Section {
    let [shown_nodes, shown_edges, more_nodes, more_edges] = counts.map(|count| J::Int(count as i64));
    let shown = J::obj([
        ("available", J::Bool(true)),
        ("reason", J::Null),
        ("nodes", J::Arr(nodes)),
        ("edges", J::Arr(edges)),
        ("shown_nodes", shown_nodes),
        ("shown_edges", shown_edges),
        ("truncated_nodes", more_nodes),
        ("truncated_edges", more_edges),
        ("truncation", J::Arr(cuts.iter().map(J::str).collect())),
    ]);
    Section { shown, pages, cuts }
}

impl View<'_> {
    /// The keys of the nodes that lie on the page.
    fn seeds(&self, path: &str) -> Result<Vec<String>, Reason> {
        let reader = self.chains.loader.reader;
        let mut nodes = reader
            .conn
            .prepare_cached("SELECT node_key FROM graph_nodes WHERE path = ? ORDER BY node_key")
            .map_err(reader.fail(Reason::StoreError))?;
        let keys = nodes.query_map([path], |row| row.get(0)).and_then(Iterator::collect);
        keys.map_err(reader.fail(Reason::StoreError))
    }

    /// `GraphView.node`: the node as its page's units give it now. None where no row has the key, and for a unit that the
    /// page does not have by the vault's vocabulary.
    fn node(&mut self, key: &str) -> Result<Option<Node>, Reason> {
        if let Some(known) = self.nodes.get(key) {
            return Ok(known.clone());
        }
        let node = self.read(key)?;
        self.nodes.insert(key.to_owned(), node.clone());
        Ok(node)
    }

    fn read(&mut self, key: &str) -> Result<Option<Node>, Reason> {
        type Columns = (String, String, Option<String>, Option<String>, Option<i64>, Option<i64>, Option<String>);
        let reader = self.chains.loader.reader;
        let row: Option<Columns> = reader
            .conn
            .prepare_cached("SELECT kind, path, anchor, title, line_start, line_end, CASE WHEN kind = ?2 THEN NULL ELSE metadata END FROM graph_nodes WHERE node_key = ?1")
            .and_then(|mut node| {
                let columns = |row: &rusqlite::Row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?, row.get(6)?));
                node.query_row([key, PAGE], columns).optional()
            })
            .map_err(reader.fail(Reason::PageUnported))?;
        let Some((mut kind, path, anchor, title, first, last, metadata)) = row else { return Ok(None) };
        if self.chains.loader.silence.covers(&path) {
            return Ok(None);
        }
        if kind == self.search.graph.candidate {
            let told: Told = serde_json::from_str(&metadata.ok_or(Reason::PageUnported)?).map_err(|_| Reason::PageUnported)?;
            let occurrence = told.occurrence_key.clone().ok_or(Reason::PageUnported)?;
            self.fresh(&path, &told)?;
            let page = self.units(&path)?;
            let Some(unit) = page.unit(&occurrence) else { return Ok(None) };
            kind = unit.kind.clone().unwrap_or_else(|| self.rules.compact_kind.clone());
        } else if kind != PAGE {
            return Err(Reason::PageUnported);
        }
        // Python takes the words that say where a text came from out of a title.
        if title.as_deref().is_some_and(|title| !shown::origins(title).is_empty()) {
            return Err(Reason::PageUnported);
        }
        let text = |value: Option<String>| value.map_or(J::Null, J::Str);
        let lines = [first, last].map(|line| line.map_or(J::Null, J::Int));
        Ok(Some(Node { key: key.to_owned(), kind, path, anchor: text(anchor), title: text(title), lines }))
    }

    /// The units of a page. A page whose units the store does not have whole goes back.
    fn units(&mut self, path: &str) -> Result<&units::Page, Reason> {
        if !self.proposed.pages.contains_key(path) {
            let page = units::of_page(self.proposed.reader, self.proposed.units, path)?;
            self.proposed.pages.insert(path.to_owned(), page);
        }
        self.proposed.pages[path].as_ref().ok_or(Reason::UnitsBehind)
    }

    /// Refuses a row of a unit that was made from another text of its page, or by another parser or vocabulary: Python
    /// drops such a row, and it makes a new one soon (`semantic_index.validate_parent_snapshot`).
    fn fresh(&mut self, path: &str, told: &Told) -> Result<(), Reason> {
        let reader = self.chains.loader.reader;
        if !self.stamps.contains_key(path) {
            let held: Option<String> = reader
                .conn
                .prepare_cached("SELECT sha256 FROM store_pages WHERE path = ?")
                .and_then(|mut page| page.query_row([path], |row| row.get(0)).optional())
                .map_err(reader.fail(Reason::StoreError))?;
            let held = held.ok_or(Reason::GraphBehind)?;
            let identity = match search::identity(reader, path)? {
                Some(_) => links::stored(&(self.refer)(path)?),
                None => format!("path:{path}"),
            };
            let facts = &self.rules.generation;
            let payload = J::obj([
                ("schema", J::str(&facts.schema)),
                ("identity", J::Str(identity)),
                ("language_registry_hash", J::str(&facts.language_registry_hash)),
                ("parent_source_hash", J::str(&held)),
                ("parser_version", J::Int(reader.parser_version())),
                ("relation_registry_hash", J::str(&facts.relation_registry_hash)),
            ]);
            let made = sha256::hex_digest(dumps(&payload, UNICODE_COMPACT_SORTED).as_bytes());
            self.stamps.insert(path.to_owned(), (held, made));
        }
        let (held, made) = &self.stamps[path];
        let current = told.parent_source_hash.as_ref() == Some(held)
            && told.parent_generation.as_ref() == Some(made)
            && told.parser_version == Some(reader.parser_version());
        if current { Ok(()) } else { Err(Reason::GraphBehind) }
    }

    /// The live edges at these nodes, up to `most`, by their keys, and whether there are more
    /// (`GraphView.neighbor_edges`).
    fn touching(&mut self, ends: &BTreeSet<String>, most: usize) -> Result<(Vec<Row>, bool), Reason> {
        let chains = self.chains;
        let reader = chains.loader.reader;
        let failed = reader.fail(Reason::StoreError);
        let keys = J::Arr(ends.iter().map(J::str).collect());
        let mut statement = reader
            .conn
            .prepare_cached(
                "WITH ends AS (SELECT value FROM json_each(?1)) \
                 SELECT edge_key, src_key, dst_key, relation_type, raw_relation, registry_status, origin, source_path, source_anchor, metadata \
                 FROM graph_edges WHERE src_key IN ends OR dst_key IN ends ORDER BY edge_key LIMIT ?2",
            )
            .map_err(&failed)?;
        let text = |value: Option<String>| value.map_or(J::Null, J::Str);
        let mut rows = statement
            .query(rusqlite::params![dumps(&keys, UNICODE_COMPACT_SORTED), ROWS as i64 + 1])
            .map_err(&failed)?;
        let mut live = Vec::new();
        let mut looked = 0;
        while let Some(row) = rows.next().map_err(&failed)? {
            let read = |row: &rusqlite::Row| -> rusqlite::Result<Row> {
                Ok(Row {
                    key: row.get(0)?,
                    ends: [row.get(1)?, row.get(2)?],
                    relation: row.get::<_, Option<String>>(3)?.unwrap_or_default(),
                    raw: text(row.get(4)?),
                    status: row.get::<_, Option<String>>(5)?.unwrap_or_default(),
                    origin: row.get(6)?,
                    source: row.get(7)?,
                    anchor: text(row.get(8)?),
                    metadata: row.get::<_, Option<String>>(9)?.unwrap_or_else(|| "{}".to_owned()),
                })
            };
            let row = read(row).map_err(reader.fail(Reason::PageUnported))?;
            chains.control.stop_reason().map_or(Ok(()), Err)?;
            if looked == ROWS {
                return Ok((live, true));
            }
            looked += 1;
            if let Some(row) = self.edge(row)? {
                if live.len() == most {
                    return Ok((live, true));
                }
                live.push(row);
            }
        }
        Ok((live, false))
    }

    /// `GraphView.edge`: the edge in the meaning of the page that wrote it, or None for one that is no fact there.
    fn edge(&mut self, mut row: Row) -> Result<Option<Row>, Reason> {
        let silence = &self.chains.loader.silence;
        if silence.covers(&row.source) {
            return Ok(None);
        }
        for key in &row.ends {
            if self.page_at(key)?.is_some_and(|path| silence.covers(&path)) {
                return Ok(None);
            }
        }
        let told: Told = serde_json::from_str(&row.metadata).map_err(|_| Reason::PageUnported)?;
        if row.status == self.search.graph.candidate {
            // Only text names a relation.
            let J::Str(raw) = &row.raw else { return Err(Reason::PageUnported) };
            let mut edge = Edge {
                source_path: row.source.clone(),
                rowid: 0,
                seed_key: String::new(),
                other: String::new(),
                relation: String::new(),
                status: String::new(),
                origin: row.origin.clone(),
                history: false,
                written: Some(Written { raw: raw.clone(), metadata: row.metadata.clone() }),
            };
            if !self.proposed.read(&mut edge)? {
                return Ok(None);
            }
            row.relation = edge.relation;
            if told.occurrence_key.as_ref().is_some_and(|key| !key.is_empty()) {
                self.fresh(&row.source, &told)?;
            }
        }
        // Python moves the end of a link into a page to the unit that it names there.
        let within = !matches!(&told.target_fragment, Value::Null) && told.target_fragment.as_str() != Some("");
        if within && told.target_resolution.as_deref() != Some(NOTHING) {
            if !told.alias_anchor.is_null() {
                return Err(Reason::PageUnported);
            }
            let fragment = told.target_fragment.as_str().ok_or(Reason::PageUnported)?;
            row.ends[1] = self.landed(&row.ends[1], fragment)?;
        }
        Ok(Some(row))
    }

    /// `GraphView._page_at`.
    fn page_at(&self, key: &str) -> Result<Option<String>, Reason> {
        if let Some(path) = key.strip_prefix(FILE) {
            return Ok(Some(path.to_owned()));
        }
        let reader = self.chains.loader.reader;
        reader
            .conn
            .prepare_cached("SELECT path FROM graph_nodes WHERE node_key = ?")
            .and_then(|mut node| node.query_row([key], |row| row.get(0)).optional())
            .map_err(reader.fail(Reason::StoreError))
    }

    /// `GraphView._land`: the unit that the link's fragment names on its page, else the page.
    fn landed(&mut self, end: &str, fragment: &str) -> Result<String, Reason> {
        let Some(path) = self.page_at(end)? else { return Err(Reason::PageUnported) };
        let name = fragment.strip_prefix('#').unwrap_or(fragment);
        // A mark that Obsidian puts on a block, and the address of a unit without a name, go by rules that are not here.
        if name.starts_with('^') || name.starts_with("unit-") {
            return Err(Reason::PageUnported);
        }
        let reader = self.chains.loader.reader;
        let page = self.units(&path)?;
        let mut named = page.units.iter().filter(|unit| unit.anchor.as_deref() == Some(name));
        if let (Some(unit), None) = (named.next(), named.next()) {
            // A page without a reference of its own names its units by its path.
            let parent = page.parent_ref.clone().unwrap_or_else(|| vault_ref(&path));
            let address = format!("{parent}#{}", links::quoted(name));
            // A unit that left its page keeps the name that it had there.
            if shadowed(reader, &path, &[address])?.is_empty() {
                let kind = if unit.form == units::Form::Rich { SECTION } else { LINE };
                return Ok(format!("{kind}:{}", &sha256::hex_digest(format!("{path}\n{}", unit.key).as_bytes())[..16]));
            }
        }
        Ok(format!("{FILE}{path}"))
    }

    /// Whether the profile follows the edge, and recall may name each page of it.
    fn followed(&self, row: &Row) -> Result<bool, Reason> {
        let pages = self.chains.pages;
        if !pages.recalled(&row.source)? {
            return Ok(false);
        }
        for key in &row.ends {
            let Some(path) = self.page_at(key)? else { continue };
            let known = !key.starts_with(FILE) || self.stands(key)?;
            if known {
                if !pages.recalled(&path)? {
                    return Ok(false);
                }
            } else if pages.in_layer(&path)? {
                // A link to a row or to the folder of a collection.
                return Err(Reason::PageUnported);
            }
        }
        // A relation that no registry has is counted, and the context does not show the count.
        let Some(relation) = self.rules.relations.get(&row.relation) else { return Ok(false) };
        if row.status == self.search.graph.candidate {
            if relation.scoped {
                return Err(Reason::PageUnported);
            }
            // One line grammar writes what the other does, and the registry knows only that.
            let origin = if row.origin == MARKDOWN_RELATION { SEMANTIC_RELATION } else { &row.origin };
            if !relation.origins.is_empty() && !relation.origins.iter().any(|held| held == origin) {
                return Ok(false);
            }
        } else if !self.rules.statuses.contains(&row.status) {
            return Ok(false);
        }
        Ok(relation.followed)
    }

    fn stands(&self, key: &str) -> Result<bool, Reason> {
        let reader = self.chains.loader.reader;
        reader
            .conn
            .prepare_cached("SELECT EXISTS(SELECT 1 FROM graph_nodes WHERE node_key = ?)")
            .and_then(|mut node| node.query_row([key], |row| row.get(0)))
            .map_err(reader.fail(Reason::StoreError))
    }

    /// `_placeholder_node`: what stands for a page that a link names and nobody has written.
    fn absent(&self, key: &str) -> Result<Node, Reason> {
        let path = key.strip_prefix(FILE).filter(|path| !path.is_empty()).ok_or(Reason::PageUnported)?;
        if self.stands(key)? {
            return Err(Reason::PageUnported);
        }
        let title = stem(path).ok_or(Reason::PageUnported)?.replace(['-', '_'], " ");
        let title = title.trim_matches(fold::is_space);
        Ok(Node {
            key: key.to_owned(),
            kind: NOTHING.to_owned(),
            path: path.to_owned(),
            anchor: J::Null,
            title: J::str(if title.is_empty() { path } else { title }),
            lines: [J::Null, J::Null],
        })
    }
}

/// `Path(path).stem`. None for a path whose last part Python reads in its own way.
fn stem(path: &str) -> Option<&str> {
    let name = path.rsplit('/').next().filter(|name| !matches!(*name, "" | "." | ".."))?;
    // Newer Pythons take a point at the end for no suffix, and all of them one at the start.
    match name.rfind('.') {
        None | Some(0) => Some(name),
        Some(at) if at + 1 == name.len() || name[..at].bytes().all(|byte| byte == b'.') => None,
        Some(at) => Some(&name[..at]),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_page_that_nobody_wrote_goes_by_the_end_of_its_path() {
        assert_eq!(stem("Shelf/oak-bench.md"), Some("oak-bench"));
        assert_eq!(stem("Shelf/oak.bench.md"), Some("oak.bench"));
        assert_eq!(stem(".md"), Some(".md"));
        assert_eq!(stem("bench"), Some("bench"));
        for odd in ["Shelf/", "Shelf/..", "bench.", "..md"] {
            assert_eq!(stem(odd), None, "{odd}");
        }
    }
}
