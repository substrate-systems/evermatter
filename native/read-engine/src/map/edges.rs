//! The edges of a map: each relation or link from one page of the map to another, with the meaning that its author's
//! own registry gives it (`viewer_map.admitted_edge` over `epistemic_graph.GraphView`).
//!
//! The graph keeps what a page wrote under a neutral status, a candidate, where the vocabulary decides its meaning, and
//! that is decided here. An edge can start or end at a unit of a page, and the map shows it at the page. The same pair of
//! pages can have several edges: each has a key of its own in the graph and counts.

use std::collections::HashMap;
use std::rc::Rc;

use rusqlite::{OptionalExtension, Row};
use serde::Deserialize;
use serde_json::Value;

use crate::protocol::Reason;
use crate::read::Reader;
use crate::search::graph::{holds, rest};
use crate::search::units::{self, Form};
use crate::search;

use super::pages::Counted;
use super::{Cut, Frame};

/// One edge that counts.
pub struct Edge {
    pub key: String,
    /// The pages at its ends, and the page that wrote it.
    pub from: String,
    pub to: String,
    pub author: String,
    pub relation: String,
}

/// The edges that count, by author and then by their place in the graph.
pub struct Observed {
    pub edges: Vec<Edge>,
    /// Another edge than those was there when the limit was reached.
    pub cut: Option<Cut>,
}

/// An end of a stored edge.
struct End {
    path: String,
    kind: String,
    /// The page's type, of a page.
    page_type: Option<String>,
    /// The unit's occurrence on its page, of a unit.
    occurrence: Option<String>,
}

struct Stored {
    key: String,
    relation: Option<String>,
    raw: String,
    status: String,
    origin: String,
    metadata: String,
    from: End,
    to: End,
}

/// What `GraphView.edge` reads of an edge's metadata.
#[derive(Default, Deserialize)]
#[serde(default)]
struct Metadata {
    occurrence_key: Option<String>,
    canonical: Value,
    has_colon: Value,
    target_kind: Option<String>,
    target_resolution: Value,
    target_fragment: Value,
    stored_relationship: Value,
    bound_target_path: Option<String>,
    bound_target_parent: Option<String>,
    bound_source_parent: Option<String>,
    alias_anchor: Option<Value>,
    alias_source_path: Option<String>,
}

/// A page as its author's registry reads it (`semantic_index.SelectedParent`): the kind of each of its units.
struct Selected {
    parent_ref: Option<String>,
    units: HashMap<String, String>,
}

struct Reading<'a> {
    reader: &'a Reader<'a>,
    search: &'a search::State,
    frame: &'a Frame,
    relations: &'a HashMap<String, super::Relation>,
    counted: &'a Counted,
    selected: HashMap<String, Rc<Selected>>,
}

pub fn read<'a>(
    reader: &'a Reader<'a>,
    search: &'a search::State,
    frame: &'a Frame,
    counted: &'a Counted,
) -> Result<Observed, Reason> {
    let relations = frame.relations.as_ref().ok_or(Reason::RegistrySkew)?;
    let mut reading = Reading { reader, search, frame, relations, counted, selected: HashMap::new() };
    let mut found = Observed { edges: Vec::new(), cut: None };
    let fail = reader.fail(Reason::GraphBehind);
    // An edge of a page to itself, or to one of its own units, is none between pages.
    let mut statement = reader
        .conn
        .prepare_cached(
            "SELECT e.edge_key, e.relation_type, e.raw_relation, e.registry_status, e.origin, e.metadata, \
             s.path, s.kind, s.page_type, CASE WHEN s.kind <> 'file' THEN json_extract(s.metadata, '$.occurrence_key') END, \
             d.path, d.kind, d.page_type, CASE WHEN d.kind <> 'file' THEN json_extract(d.metadata, '$.occurrence_key') END \
             FROM graph_edges e JOIN graph_nodes s ON s.node_key = e.src_key JOIN graph_nodes d ON d.node_key = e.dst_key \
             WHERE e.source_path = ? AND s.path <> d.path ORDER BY e.rowid",
        )
        .map_err(&fail)?;
    for (author, page) in &counted.pages {
        if page.closed.is_some() {
            continue;
        }
        if let Some(reason) = reader.control.stop_reason() {
            return Err(reason);
        }
        let mut rows = statement.query([author]).map_err(&fail)?;
        while let Some(row) = rows.next().map_err(&fail)? {
            let Some(edge) = reading.admitted(author, stored(row).map_err(&fail)?)? else { continue };
            if found.edges.len() == frame.limits.edges {
                let limit = Some(frame.limits.edges as i64);
                found.cut = Some(Cut { stage: "inspection_edges", reason: "work_limit", limit });
                return Ok(found);
            }
            found.edges.push(edge);
        }
    }
    Ok(found)
}

fn stored(row: &Row) -> rusqlite::Result<Stored> {
    let end = |at: usize| -> rusqlite::Result<End> {
        Ok(End { path: row.get(at)?, kind: row.get(at + 1)?, page_type: row.get(at + 2)?, occurrence: row.get(at + 3)? })
    };
    Ok(Stored {
        key: row.get(0)?,
        relation: row.get(1)?,
        raw: row.get(2)?,
        status: row.get(3)?,
        origin: row.get(4)?,
        metadata: row.get(5)?,
        from: end(6)?,
        to: end(10)?,
    })
}

impl Reading<'_> {
    fn admitted(&mut self, author: &str, edge: Stored) -> Result<Option<Edge>, Reason> {
        // An end can be a page that is replaced, or one past the limit. A target that does not exist has no node.
        let pages = &self.counted.pages;
        let (Some(from), Some(to)) = (pages.get(&edge.from.path), pages.get(&edge.to.path)) else { return Ok(None) };
        // Python counts a page that it cannot interpret as a gap in the map, and it asks the author of every edge.
        let source = self.selected(author)?;
        if from.closed.is_some() || to.closed.is_some() {
            return Ok(None);
        }
        let metadata: Metadata = serde_json::from_str(&edge.metadata).map_err(|_| Reason::PageUnported)?;
        let relation = if edge.status == self.search.graph.candidate {
            match self.meaning(&source, &edge, &metadata)? {
                Some(relation) => relation,
                None => return Ok(None),
            }
        } else if self.frame.edges.refused.contains(&edge.status) {
            return Ok(None);
        } else {
            edge.relation.clone().unwrap_or_default()
        };
        let landed = holds(&metadata.target_fragment) && metadata.target_resolution != "unresolved";
        if landed {
            self.lands(&edge.to.path, &metadata)?;
        }
        if !self.stands(&edge.from)? || (!landed && !self.stands(&edge.to)?) {
            return Ok(None);
        }
        if !self.relations.get(&relation).is_some_and(|known| known.shown) {
            return Ok(None);
        }
        Ok(Some(Edge { key: edge.key, from: edge.from.path, to: edge.to.path, author: author.to_owned(), relation }))
    }

    /// The relation that a candidate means on its author's page, or None when it is no relation there
    /// (`GraphView._interpreted`).
    fn meaning(&mut self, source: &Selected, edge: &Stored, metadata: &Metadata) -> Result<Option<String>, Reason> {
        let bound = holds(&metadata.stored_relationship);
        if bound {
            // The unit that a stored relationship names in another page is not ported.
            if holds(&metadata.target_fragment) {
                return Err(Reason::PageUnported);
            }
            let path = metadata.bound_target_path.as_deref().ok_or(Reason::PageUnported)?;
            match self.counted.pages.get(path) {
                None => return Err(Reason::PageUnported),
                Some(target) if target.closed.is_some() => return Ok(None),
                Some(_) => {}
            }
            let target = self.selected(path)?;
            // A page without a reference of its own goes by its path in Python.
            let own = |page: &Selected| page.parent_ref.as_deref().map(rest).map(str::to_owned).ok_or(Reason::PageUnported);
            let named = |held: &Option<String>| held.as_deref().map(rest).map(str::to_owned);
            if named(&metadata.bound_source_parent) != Some(own(source)?)
                || (metadata.bound_target_parent.is_some() && named(&metadata.bound_target_parent) != Some(own(&target)?))
            {
                return Ok(None);
            }
        }
        let kind = match metadata.occurrence_key.as_deref().filter(|key| !key.is_empty()) {
            None => None,
            Some(key) => match source.units.get(key) {
                None => return Ok(None),
                kind => kind,
            },
        };
        let named = self.relations.contains_key(&edge.raw);
        let spelled = holds(&metadata.canonical) || holds(&metadata.has_colon);
        let known = named || self.search.graph.aliases.contains_key(&edge.raw);
        if (bound && !named) || (kind.is_none() && !spelled && !known) {
            return Ok(None);
        }
        let Some(relation) = self.search.graph.meaning(&edge.raw)? else { return Ok(None) };
        let known = self.relations.get(&relation).ok_or(Reason::RegistrySkew)?;
        if known.placed {
            return Err(Reason::PageUnported);
        }
        let rules = &self.frame.edges;
        let source_kind = match kind {
            None => Some(rules.page_kind.as_str()),
            Some(kind) => Some(kind.as_str()).filter(|_| edge.origin == rules.unit_origin),
        };
        let origin = rules.origins.get(&edge.origin).unwrap_or(&edge.origin);
        let within = |allowed: &[String], actual: Option<&str>| {
            allowed.is_empty() || actual.is_none_or(|actual| allowed.iter().any(|one| one == actual))
        };
        let holds = within(&known.source_kinds, source_kind)
            && within(&known.target_kinds, metadata.target_kind.as_deref())
            && within(&known.origins, Some(origin));
        Ok(holds.then_some(relation))
    }

    /// An edge to a part of a page lands on the unit there or on the page, and either one is shown as the page
    /// (`GraphView._land`). Only a page that Python cannot interpret, or a name that moved from a page that is not on
    /// the map, would change the reply.
    fn lands(&mut self, target: &str, metadata: &Metadata) -> Result<(), Reason> {
        self.selected(target)?;
        if metadata.alias_anchor.is_some() {
            let old = metadata.alias_source_path.as_deref().ok_or(Reason::PageUnported)?;
            if self.counted.pages.get(old).is_none_or(|page| page.closed.is_some()) {
                return Err(Reason::PageUnported);
            }
            self.selected(old)?;
        }
        Ok(())
    }

    /// Whether Python serves the node at this end (`GraphView.serve`): a unit is one only while the vocabulary opens it.
    fn stands(&mut self, end: &End) -> Result<bool, Reason> {
        if end.kind == self.frame.edges.candidate_kind {
            let page = self.selected(&end.path)?;
            return Ok(end.occurrence.as_ref().is_some_and(|key| page.units.contains_key(key)));
        }
        // A page of an entity shows its family, for which Python interprets it.
        if let Some(kind) = &end.page_type {
            let folded = kind.trim().to_lowercase();
            if !kind.is_ascii() || self.frame.hubs.contains(&folded) {
                self.selected(&end.path)?;
            }
        }
        Ok(true)
    }

    /// The page as its own vocabulary reads it. Python goes on without a page that it cannot read, and says so. The
    /// port cannot tell every such page, so it refuses.
    fn selected(&mut self, path: &str) -> Result<Rc<Selected>, Reason> {
        if let Some(known) = self.selected.get(path) {
            return Ok(Rc::clone(known));
        }
        let key = &self.counted.pages.get(path).ok_or(Reason::PageUnported)?.key;
        let (summary, front): (Option<String>, Option<String>) = self
            .reader
            .conn
            .prepare_cached(
                "SELECT json_extract(metadata, '$.structural'), json_extract(metadata, '$.structural.frontmatter_yaml') \
                 FROM graph_nodes WHERE node_key = ?",
            )
            .and_then(|mut statement| statement.query_row([key], |row| Ok((row.get(0)?, row.get(1)?))).optional())
            .map_err(self.reader.fail(Reason::GraphBehind))?
            .ok_or(Reason::GraphBehind)?;
        let (summary, front) = (summary.ok_or(Reason::UnitsBehind)?, front.ok_or(Reason::UnitsBehind)?);
        if !plain(&front, self.frame.limits.preparation_bytes) {
            return Err(Reason::PageUnported);
        }
        let page = units::of_text(&summary, self.search.units(), self.reader.parser_version())?.ok_or(Reason::UnitsBehind)?;
        let line = &self.frame.edges.line_kind;
        let units = page.units.into_iter().map(|unit| {
            let kind = match unit.form {
                Form::Compact => line.clone(),
                Form::Rich => unit.kind.unwrap_or_default(),
            };
            (unit.key, kind)
        });
        let selected = Rc::new(Selected { parent_ref: page.parent_ref, units: units.collect() });
        self.selected.insert(path.to_owned(), Rc::clone(&selected));
        Ok(selected)
    }
}

/// Whether the front matter that decides how a page is read names no vocabulary of its own, and stays far below the
/// bound on what its references unfold to (`runtime_resources._yaml_expanded_cost`). Python wrote the text itself, one
/// value to a line, and it names a repeated value `&id001`.
fn plain(front: &str, bound: i64) -> bool {
    // A line opens at most a mapping with a key and its value, and one more list for each dash. An escape can stand for
    // more bytes than it takes.
    let nodes = (4 * front.lines().count() + front.matches("- ").count()) as i64;
    !front.lines().any(|line| line.starts_with("registry_scope:"))
        && !front.contains("&id")
        && 512 * nodes + 8 * front.len() as i64 <= bound
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A page that selects a private vocabulary, or whose front matter unfolds without end, would be read by the wrong
    /// rules.
    #[test]
    fn front_matter_that_changes_how_a_page_is_read_is_told() {
        assert!(plain("status: active\ntype: insight\n", 8192));
        assert!(plain("project: registry_scope\n", 8192));
        assert!(!plain("registry_scope: guild\n", 8192));
        assert!(!plain("tags: &id001\n- oak\nprojects: *id001\n", 1 << 22));
        assert!(!plain(&"- oak\n".repeat(3), 4096));
        assert!(!plain(&"- ".repeat(40), 1 << 14));
    }
}
