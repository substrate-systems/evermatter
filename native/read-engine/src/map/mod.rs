//! `viewer_map` for the vault's owner: the best connected pages with the edges between them, the meaning of each
//! relation that is drawn, and the counts of the whole graph (`viewer_map.op_viewer_map`).
//!
//! Python stops at its own deadline and then gives a part of the map. What such a part holds depends on the speed of
//! the machine, so a late request refuses here. The caps on the pages and edges that are read depend on numbers alone
//! and give the same part as in Python.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::Path;

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::search;
use crate::store::{Window, STORE_FILE};

mod edges;
mod pages;
mod rank;

/// `state.map` (`read_engine_map_state.map_frame_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Frame {
    /// The moment at which Python took the request.
    observed_at: String,
    /// The files that `relations` was read from, each with its digest, as `state.search` lists them.
    overlays: Value,
    /// Each relation by its key. None when no one set of definitions holds for every page.
    relations: Option<HashMap<String, Relation>>,
    /// No rule, tombstone or collection can withhold a page from the caller (`egress.release_walk_filter`).
    whole: bool,
    limits: Limits,
    defaults: Defaults,
    parts: Parts,
    edges: Edges,
    /// The page types whose pages show an entity's family (`note_types.entity_hub_keys`).
    hubs: HashSet<String>,
    instances: Instances,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    /// How many pages and edges are read before the map is cut.
    pages: usize,
    edges: usize,
    /// How large a page, its stored summary and the work on it may be for its edges to count.
    source_bytes: i64,
    summary_bytes: i64,
    preparation_bytes: i64,
    /// The most that a caller can have drawn.
    max_nodes: i64,
    max_edges: i64,
}

/// What a call asks for that names no number.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Defaults {
    max_nodes: i64,
    max_edges: i64,
}

/// How the further parts of an extraction are filed (`extraction_parts.source_page_for`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Parts {
    folder: String,
    file: String,
    /// What the name of a page starts with that raw protection marks.
    marked: String,
}

/// The names of the graph protocol that decide whether an edge counts.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Edges {
    refused: HashSet<String>,
    candidate_kind: String,
    origins: HashMap<String, String>,
    unit_origin: String,
    page_kind: String,
    line_kind: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Relation {
    core: bool,
    description: String,
    family: String,
    direction: String,
    presentation_role: Option<String>,
    /// The profile of a map follows it.
    shown: bool,
    /// Where it may be used. An empty list allows every place.
    origins: Vec<String>,
    source_kinds: Vec<String>,
    target_kinds: Vec<String>,
    /// It holds only on pages of some projects or types.
    placed: bool,
}

/// The names under which a relation of the shipped registry and one of the vault are told apart.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Instances {
    core: String,
    public: String,
}

/// How much the caller wants drawn, within the limits.
#[derive(Clone, Copy, Debug, PartialEq)]
struct Asked {
    nodes: usize,
    edges: usize,
}

impl Asked {
    fn parse(args: &Value, limits: &Limits, defaults: &Defaults) -> Result<Asked, Reason> {
        let (mut nodes, mut edges) = (defaults.max_nodes, defaults.max_edges);
        for (key, value) in args.as_object().ok_or(Reason::ArgsUnported)? {
            match key.as_str() {
                "max_nodes" => nodes = value.as_i64().ok_or(Reason::ArgsUnported)?,
                "max_edges" => edges = value.as_i64().ok_or(Reason::ArgsUnported)?,
                // A purpose is judged against the policy, page by page.
                "purpose" if value.is_null() => {}
                "purpose" => return Err(Reason::Governance),
                _ => return Err(Reason::ArgsUnported),
            }
        }
        // `clamp` panics where the limits cross.
        let within = |asked: i64, least: i64, most: i64| usize::try_from(asked.max(least).min(most)).unwrap_or(0);
        Ok(Asked { nodes: within(nodes, 1, limits.max_nodes), edges: within(edges, 0, limits.max_edges) })
    }
}

/// A map that the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    search: search::State,
    frame: Frame,
    asked: Asked,
}

/// The decisions that read no store. They run before the window opens.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let sent = request.state.get("map").ok_or(Reason::BadFrame)?;
    let (read, search) = search::open(request, &["mcp", "rest"])?;
    let frame = Frame::deserialize(sent).map_err(|_| Reason::BadFrame)?;
    let asked = Asked::parse(&request.args, &frame.limits, &frame.defaults)?;
    if !frame.whole {
        return Err(Reason::Governance);
    }
    // Without its graph Python says that there is no map.
    if !search.graph.enabled {
        return Err(Reason::Surface);
    }
    let overlays = request.state.get("search").and_then(|search| search.get("overlays"));
    if frame.relations.is_none() || overlays != Some(&frame.overlays) {
        return Err(Reason::RegistrySkew);
    }
    Ok(Admitted { read, search, frame, asked })
}

/// Why the map is not the whole graph.
#[derive(Clone, Debug, PartialEq)]
struct Cut {
    stage: &'static str,
    reason: &'static str,
    limit: Option<i64>,
}

/// The map before it is written (`viewer_map.ViewerMap`).
struct Map {
    snapshot: Vec<(String, String)>,
    nodes: Vec<J>,
    edges: Vec<J>,
    vocabulary: Vec<J>,
    /// How many pages and edges were counted.
    pages: usize,
    counted: usize,
    /// Every page and every edge was counted, so the numbers and the ranking are exact.
    complete: bool,
    cuts: Vec<Cut>,
}

impl Map {
    fn to_json(&self, frame: &Frame) -> J {
        let count = |number: usize| J::Int(number as i64);
        let exact = |number: usize| if self.complete { count(number) } else { J::Null };
        let cut = |cut: &Cut| {
            J::obj([
                ("stage", J::str(cut.stage)),
                ("reason", J::str(cut.reason)),
                ("limit", cut.limit.map_or(J::Null, J::Int)),
            ])
        };
        J::obj([
            ("state", J::str(if self.complete { "complete" } else { "partial" })),
            ("available", J::Bool(true)),
            ("reason", J::Null),
            ("snapshot", J::obj(self.snapshot.iter().map(|(key, value)| (key.as_str(), J::str(value))))),
            ("observed_at", J::str(&frame.observed_at)),
            ("nodes", J::Arr(self.nodes.clone())),
            ("edges", J::Arr(self.edges.clone())),
            ("vocabulary", J::Arr(self.vocabulary.clone())),
            (
                "counts",
                J::obj([
                    ("eligible_nodes", exact(self.pages)),
                    ("eligible_edges", exact(self.counted)),
                    ("observed_nodes", count(self.pages)),
                    ("observed_edges", count(self.counted)),
                    ("drawn_nodes", count(self.nodes.len())),
                    ("drawn_edges", count(self.edges.len())),
                ]),
            ),
            ("ranking_complete", J::Bool(self.complete)),
            ("truncation", J::Arr(self.cuts.iter().map(cut).collect())),
        ])
    }
}

/// What tells two maps of one vault apart (`vault_store.read.snapshot_identity`): the store's revision, then what the
/// graph says of itself. A store has no generation of the graph's own, and no identity of the rules for recall.
fn snapshot(reader: &Reader, revision: i64) -> Result<Vec<(String, String)>, Reason> {
    let mut parts = vec![("generation".to_owned(), revision.to_string())];
    let fail = reader.fail(Reason::StoreError);
    let mut statement = reader
        .conn
        .prepare_cached("SELECT key, value FROM graph_meta WHERE key IN (?, ?)")
        .map_err(&fail)?;
    let rows = statement
        .query_map(["schema_version", "instance"], |row| Ok((row.get(0)?, row.get(1)?)))
        .map_err(&fail)?;
    for row in rows {
        parts.push(row.map_err(&fail)?);
    }
    Ok(parts)
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { read: state, search, frame, asked } = admitted;
    let control = window.control();
    let revision = window.commit_seq;
    window.read(Path::new(STORE_FILE))?;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state };
    search::current(&reader, search)?;
    // The rows of a collection are released one by one, and one can have come since the worker looked.
    let ask = |sql: &str| -> Result<bool, Reason> {
        reader.conn.query_row(sql, [], |row| row.get(0)).map_err(reader.fail(Reason::StoreError))
    };
    if reader.has_table("collections")? && ask("SELECT EXISTS(SELECT 1 FROM collections)")? {
        return Err(Reason::Governance);
    }
    let stored: i64 = reader
        .conn
        .query_row("SELECT revision FROM store_mode WHERE id = 1", [], |row| row.get(0))
        .map_err(reader.fail(Reason::StoreError))?;
    let held = search.pages(&reader);
    let found = pages::read(&reader, &held, frame)?;
    let observed = edges::read(&reader, search, frame, &found)?;
    let closed: BTreeSet<pages::Closed> = found.pages.values().filter_map(|page| page.closed).collect();
    let stops = found.cut.iter().chain(&observed.cut).cloned();
    let mut cuts: Vec<Cut> = stops.chain(closed.into_iter().map(|why| why.cut(&frame.limits))).collect();
    let complete = cuts.is_empty();
    let degrees = rank::degrees(&found, &observed.edges);
    let chosen = rank::chosen(&found, &degrees, asked.nodes);
    let drawing = rank::draw(&found, &observed.edges, &chosen, asked.edges, frame)?;
    cuts.extend(rank::cuts(found.pages.len(), observed.edges.len(), *asked, &drawing));
    let mut nodes = Vec::new();
    let mut records = Vec::new();
    let drawn: HashSet<&str> = chosen.iter().copied().collect();
    for path in chosen {
        // What reaches a page is known only when every edge was counted.
        let incoming = complete.then(|| degrees[path]);
        let (node, record) = pages::draw(&reader, &held, &found.pages[path].key, incoming)?;
        nodes.push(node);
        records.push(record);
    }
    // The door releases each page that the numbers hold, drawn or not.
    let others = found.pages.iter().filter(|(path, _)| !drawn.contains(path.as_str()));
    records.extend(others.map(|(path, page)| pages::counted(path, page)));
    let map = Map {
        snapshot: snapshot(&reader, stored)?,
        nodes,
        edges: drawing.edges,
        vocabulary: drawing.vocabulary,
        pages: found.pages.len(),
        counted: observed.edges.len(),
        complete,
        cuts,
    };
    control.stop_reason().map_or(Ok(()), Err)?;
    // A rule that came while the graph was read can hide a page that the numbers hold.
    read::governance_inert(&state.vault)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply: map.to_json(frame),
        records,
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    })
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    /// A call past the limits is cut to them, and what the port cannot read as a number goes to Python.
    #[test]
    fn a_call_is_held_within_the_limits() {
        let limits = serde_json::from_value(json!({
            "pages": 9, "edges": 9, "source_bytes": 9, "summary_bytes": 9, "preparation_bytes": 9,
            "max_nodes": 20, "max_edges": 40,
        }))
        .unwrap();
        let asked = |args: Value| {
            let asked = Asked::parse(&args, &limits, &Defaults { max_nodes: 7, max_edges: 8 })?;
            Ok((asked.nodes, asked.edges))
        };
        assert_eq!(asked(json!({})), Ok((7, 8)));
        assert_eq!(asked(json!({"purpose": null, "max_nodes": 0, "max_edges": -3})), Ok((1, 0)));
        assert_eq!(asked(json!({"max_nodes": 21, "max_edges": 41})), Ok((20, 40)));
        assert_eq!(asked(json!({"max_nodes": 2.0})), Err(Reason::ArgsUnported));
        assert_eq!(asked(json!({"max_edges": null})), Err(Reason::ArgsUnported));
        assert_eq!(asked(json!({"depth": 2})), Err(Reason::ArgsUnported));
        assert_eq!(asked(json!({"purpose": "audit"})), Err(Reason::Governance));
    }
}
