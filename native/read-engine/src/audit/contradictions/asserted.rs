//! The pairs that an author joined by a relation that opposes them (`contradiction_stance.asserted_pairs`).

use std::collections::{BTreeSet, HashSet};

use rusqlite::params_from_iter;
use serde::Deserialize;

use crate::protocol::Reason;
use crate::read::Reader;
use crate::search::graph::Reach;

use super::Lanes;

/// The relations that oppose two pages, as the worker's registry has them.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Opposing {
    /// The relations and their parents by which a row matches whose meaning is fixed.
    relations: Vec<String>,
    parents: Vec<String>,
    /// What a page can have written in a row whose meaning is decided when it is read.
    labels: Vec<String>,
    /// The relations by which such a row then matches.
    meanings: HashSet<String>,
}

/// The rows of `graph_edges` with the pages at both ends. The graph also has rows that have ended, and they count.
const ENDS: &str = "FROM graph_edges e JOIN graph_nodes s ON s.node_key = e.src_key \
                    JOIN graph_nodes d ON d.node_key = e.dst_key";

/// Each pair once, its two paths in order, whichever page wrote the edge.
pub fn pairs(reader: &Reader, lanes: &Lanes, opposing: &Opposing) -> Result<BTreeSet<(String, String)>, Reason> {
    let graph = &lanes.search.graph;
    if !graph.enabled {
        return Ok(BTreeSet::new());
    }
    let mut edges: Vec<(String, String)> = Vec::new();
    for (column, keys) in [("relation_type", &opposing.relations), ("parent_relation", &opposing.parents)] {
        let sql = format!(
            "SELECT DISTINCT s.path, d.path {ENDS} WHERE e.{column} IN ({}) AND e.registry_status IS NOT ? \
             AND e.relation_type IS NOT NULL AND s.path IS NOT NULL AND d.path IS NOT NULL",
            marks(keys.len()),
        );
        edges.extend(rows(reader, &sql, keys.iter().chain([&graph.candidate]))?);
    }
    let sql = format!(
        "SELECT DISTINCT s.path, e.origin {ENDS} WHERE e.registry_status = ? AND s.path IS NOT NULL \
         AND (e.raw_relation IN ({0}) OR e.relation_type IN ({0}) OR e.parent_relation IN ({0}))",
        marks(opposing.labels.len()),
    );
    let labels = &opposing.labels;
    let written = rows(reader, &sql, [&graph.candidate].into_iter().chain(labels).chain(labels).chain(labels))?;
    let mut seeds: BTreeSet<String> = BTreeSet::new();
    for (path, origin) in written {
        // The edges at a page leave out those that the graph derives itself.
        if graph.derived_origins.contains(&origin) {
            return Err(Reason::PageUnported);
        }
        if lanes.pages.recalled(&path)? {
            seeds.insert(path);
        }
    }
    let recalled = |path: &str| lanes.pages.recalled(path);
    let day = lanes.search.day()?;
    let reach = Reach::read(reader, graph, lanes.search.units(), day, seeds.into_iter().collect(), recalled)?;
    for edge in reach.edges(graph) {
        if edge.tie.direction == "outbound" && opposing.meanings.contains(edge.tie.relation) {
            edges.push((edge.tie.seed.to_owned(), edge.tie.other.to_owned()));
        }
    }
    let mut pairs = BTreeSet::new();
    for (one, other) in edges {
        if one != other && lanes.pages.recalled(&one)? && lanes.pages.recalled(&other)? {
            pairs.insert(if one < other { (one, other) } else { (other, one) });
        }
    }
    Ok(pairs)
}

fn marks(count: usize) -> String {
    vec!["?"; count].join(",")
}

fn rows<'a>(reader: &Reader, sql: &str, values: impl Iterator<Item = &'a String>) -> Result<Vec<(String, String)>, Reason> {
    let fail = reader.fail(Reason::StoreError);
    let mut statement = reader.conn.prepare_cached(sql).map_err(&fail)?;
    let read = statement.query_map(params_from_iter(values), |row| {
        Ok((row.get(0)?, row.get::<_, Option<String>>(1)?.unwrap_or_default()))
    });
    read.and_then(Iterator::collect).map_err(&fail)
}
