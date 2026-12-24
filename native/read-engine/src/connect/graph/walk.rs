//! The neighbourhood of a page or of units in the graph (`epistemic_graph.graph_context`): level by level from the first
//! nodes, each level in the order of the profile, within the smallest of the caller's, the profile's and the fixed
//! bounds.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::rc::Rc;

use crate::json::J;
use crate::protocol::Reason;
use crate::read;

use super::plan::{traversable, Direction, Plan, UNREGISTERED};
use super::units::{From, Start};
use super::view::{Edge, Node, Seen, View};
use super::Asked;

/// The kind of a node that stands for a page that the graph does not have.
const UNRESOLVED: &str = "unresolved";
/// How many relations a warning names that no registry has.
const EXAMPLES: usize = 5;

/// What the graph says of the page.
#[derive(Default)]
pub struct Found {
    pub seeds: Vec<J>,
    pub nodes: Vec<J>,
    pub edges: Vec<J>,
    pub truncation: Vec<String>,
    pub warnings: Vec<J>,
    /// The profile, the registry and the profile's families. None without a seed.
    pub meaning: Option<(J, J, J)>,
    /// The edges left out by the profile, by the scope of their relation, and without a definition.
    pub excluded: [i64; 3],
    /// The pages of the seeds, in the order of the seeds.
    pub seed_pages: Vec<String>,
    /// What the reply says of the address of a unit.
    pub status: Option<&'static str>,
    pub filter: Option<&'static str>,
    /// Each page that the reply names or counts, with what it shows of the page.
    pub pages: BTreeMap<String, Vec<J>>,
}

pub fn walk(view: &View, from: &From, asked: &Asked) -> Result<Found, Reason> {
    let (state, control) = (view.state, view.reader.control);
    let profile = state.traversal.profiles.get(&asked.profile).ok_or(Reason::ArgsUnported)?;
    let least = |asked: i64, floor: i64, bounds: [i64; 2]| bounds.into_iter().fold(asked.max(floor), i64::min) as usize;
    let depth = least(asked.depth, 0, [profile.bounds.0, state.bounds.0]);
    let most_nodes = least(asked.nodes, 1, [profile.bounds.1, state.bounds.1]);
    let most_edges = least(asked.edges, 0, [profile.bounds.2, state.bounds.2]);
    let plan = (!asked.relations.is_empty()).then(|| Plan::of(&state.relations, &asked.relations)).transpose()?;

    let mut found = Found::default();
    let Start { seeds, full, status, filter, drift, pages } = Start::read(view, from, most_nodes)?;
    (found.status, found.filter) = (status, filter);
    found.pages.extend(pages.into_iter().map(|page| (page, Vec::new())));
    if seeds.is_empty() {
        found.warnings.extend(drift.map(|code| {
            J::obj([
                ("code", J::str("semantic_unit_index_drift")),
                ("count", J::Int(1)),
                ("reasons", J::Obj(vec![(code.to_owned(), J::Int(1))])),
            ])
        }));
        return Ok(found);
    }
    if full {
        found.truncation.push(format!("seed nodes capped at {most_nodes}"));
    }
    for (_, node) in &seeds {
        if !found.seed_pages.contains(&node.path) {
            found.seed_pages.push(node.path.clone());
        }
    }
    let budget = ((most_nodes + most_edges) * state.inspections).max(1);
    let mut seen: Seen = seeds.iter().map(|(key, _)| key.clone()).collect();
    let mut frontier: BTreeSet<String> = seen.iter().cloned().collect();
    // The edges in the order in which the walk took them.
    let (mut kept, mut edges): (HashSet<String>, Vec<J>) = Default::default();
    let mut places: BTreeMap<String, J> = BTreeMap::new();
    let mut unknown: Vec<(J, J, J)> = Vec::new();
    let mut inspected = 0;
    let (mut nodes_full, mut edges_full, mut overflow) = (false, false, false);
    for _ in 0..depth {
        if frontier.is_empty() {
            break;
        }
        control.stop_reason().map_or(Ok(()), Err)?;
        let (rows, more) = view.edges(&frontier, budget.saturating_sub(inspected))?;
        inspected += rows.len();
        overflow |= more;
        let mut rows: Vec<(usize, Edge)> = rows
            .into_iter()
            .map(|edge| {
                let relation = edge.relation.as_deref().unwrap_or_default();
                (profile.place(relation, state.relations.definition(relation)), edge)
            })
            .collect();
        rows.sort_by(|(place, edge), (other, next)| (place, &edge.key).cmp(&(other, &next.key)));
        let mut next = BTreeSet::new();
        for (_, edge) in rows {
            control.stop_reason().map_or(Ok(()), Err)?;
            if !view.pages.recalled(&edge.source)? || !view.recalled(&edge.from)? || !view.recalled(&edge.to)? {
                continue;
            }
            // The reply counts an edge that it does not show.
            for page in [Some(edge.source.clone()), view.page_at(&edge.from)?, view.page_at(&edge.to)?].into_iter().flatten() {
                found.pages.entry(page).or_default();
            }
            if edge.status == UNREGISTERED {
                let named = edge.raw();
                if !unknown.contains(&named) {
                    unknown.push(named);
                }
                continue;
            }
            if !traversable(&edge.status) {
                found.excluded[1] += 1;
                continue;
            }
            let relation = edge.relation.clone().unwrap_or_default();
            let definition = state.relations.definition(&relation).filter(|definition| {
                let wanted = plan.as_ref().is_none_or(|plan| plan.matches(&relation, definition.parent.as_deref()));
                wanted && profile.allows(&relation, definition)
            });
            let Some(definition) = definition else {
                found.excluded[0] += 1;
                continue;
            };
            if (profile.direction == Direction::Outgoing && !frontier.contains(&edge.from))
                || (profile.direction == Direction::Incoming && !frontier.contains(&edge.to))
            {
                continue;
            }
            let mut ends: HashMap<String, Option<Rc<Node>>> = HashMap::new();
            for key in [&edge.from, &edge.to].into_iter().filter(|key| !seen.contains(*key)) {
                ends.insert(key.clone(), view.node(key)?);
            }
            if !asked.families.is_empty() && !ends.values().all(|end| of_family(end.as_deref(), &asked.families)) {
                continue;
            }
            let order = [edge.from.clone(), edge.to.clone()];
            if !kept.contains(&edge.key) {
                if edges.len() >= most_edges {
                    edges_full = true;
                    break;
                }
                kept.insert(edge.key.clone());
                let mut more = vec![("relation_label".to_owned(), J::str(&definition.label))];
                more.extend(plan.iter().flat_map(|plan| plan.diagnostics(&relation, edge.parent.as_deref())));
                let source = edge.source.clone();
                let shown = edge.shown(more);
                found.pages.entry(source).or_default().push(shown.clone());
                edges.push(shown);
            }
            for key in order {
                let Some(end) = ends.get(&key).filter(|_| !seen.contains(&key)) else { continue };
                let kind = end.as_ref().map_or(UNRESOLVED, |node| node.kind.as_str());
                if !asked.kinds.is_empty() && !asked.kinds.contains(kind) {
                    continue;
                }
                if seen.len() >= most_nodes {
                    nodes_full = true;
                    continue;
                }
                seen.insert(key.clone());
                if end.is_none() {
                    places.insert(key.clone(), placeholder(&key)?);
                } else {
                    next.insert(key);
                }
            }
        }
        if edges_full || overflow {
            break;
        }
        frontier = next;
    }

    let mut show = |node: &Node| {
        found.pages.entry(node.path.clone()).or_default().push(node.shown.clone());
        node.shown.clone()
    };
    found.seeds = seeds.iter().map(|(_, node)| show(node)).collect();
    for key in seen.iter().collect::<BTreeSet<_>>() {
        if let Some(node) = view.node(key)? {
            found.nodes.push(show(&node));
        }
    }
    found.nodes.extend(places.into_values());
    found.edges = edges;
    let shown = found.nodes.len();
    if shown > most_nodes {
        found.truncation.push(format!("nodes capped at {most_nodes} ({} more not shown)", shown - most_nodes));
        found.nodes.truncate(most_nodes);
    } else if nodes_full {
        found.truncation.push(format!("nodes capped at {most_nodes}"));
    }
    if edges_full {
        found.truncation.push(format!("edges capped at {most_edges}"));
    }
    if overflow {
        found.truncation.push(format!("edge inspection capped at {budget} records"));
    }
    if !unknown.is_empty() {
        let example = |(raw, path, anchor): &(J, J, J)| {
            J::obj([("raw_relation", raw.clone()), ("source_path", path.clone()), ("source_anchor", anchor.clone())])
        };
        found.warnings.push(J::obj([
            ("code", J::str("unregistered_relations")),
            ("count", J::Int(unknown.len() as i64)),
            ("examples", J::Arr(unknown.iter().take(EXAMPLES).map(example).collect())),
        ]));
        found.excluded[2] = unknown.len() as i64;
    }
    if found.excluded[1] > 0 {
        found.warnings.push(J::obj([("code", J::str("scope_violations")), ("count", J::Int(found.excluded[1]))]));
    }
    let mut registry = vec![
        ("core_version", J::Int(state.relations.core_version)),
        ("extension_hash", J::str(&state.relations.extension_hash)),
        ("profile_hash", J::str(&state.traversal.hash)),
        ("entity_type_fingerprint", J::str(&state.entities.fingerprint)),
    ];
    registry.extend(plan.iter().flat_map(Plan::shown));
    found.meaning = Some((
        J::from_compact(&profile.shown).ok_or(Reason::BadFrame)?,
        J::obj(registry),
        J::Arr(profile.families.iter().map(J::str).collect()),
    ));
    Ok(found)
}

/// `GraphView.family_matches`, where the vault has one registry of types.
fn of_family(node: Option<&Node>, families: &HashSet<String>) -> bool {
    let family = node.and_then(|node| node.metadata.iter().find(|(name, _)| name == "entity_family"));
    matches!(family, Some((_, J::Str(family))) if families.contains(family))
}

/// `epistemic_graph._placeholder_node`.
fn placeholder(key: &str) -> Result<J, Reason> {
    let path = key.strip_prefix("file:").unwrap_or(key);
    // `Path` reads a name of these shapes in ways of its own.
    let leaf = path.rsplit('/').next().unwrap_or(path);
    if leaf.is_empty() || leaf.trim_matches('.').is_empty() || leaf.ends_with('.') {
        return Err(Reason::PageUnported);
    }
    let stem = leaf.rfind('.').filter(|at| *at > 0).map_or(leaf, |at| &leaf[..at]).replace(['-', '_'], " ");
    let title = read::py_strip(&stem);
    Ok(J::obj([
        ("node_key", J::str(key)),
        ("kind", J::str(UNRESOLVED)),
        ("path", J::str(path)),
        ("anchor", J::Null),
        ("title", J::str(if title.is_empty() { path } else { title })),
        ("text", J::str("")),
        ("source_hash", J::str("")),
        ("line_start", J::Null),
        ("line_end", J::Null),
        ("metadata", J::obj([("placeholder", J::Bool(true)), ("resolution", J::str(UNRESOLVED))])),
    ]))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a title that keeps the ending, or that loses the name of a file whose name is only an ending.
    #[test]
    fn a_page_that_is_not_there_shows_its_file_name() {
        let title = |key: &str| placeholder(key).ok().and_then(|node| node.get("title").cloned());
        for (key, shown) in [
            ("file:Notes/Bay-tree_in pot.md", "Bay tree in pot"), ("file:a.md.md", "a.md"), ("file:.md", ".md"),
            ("file:Notes/-.md", "Notes/-.md"), ("Plane", "Plane"),
        ] {
            assert_eq!(title(key), Some(J::str(shown)), "{key}");
        }
        for key in ["file:", "file:Notes/", "file:..", "file:a."] {
            assert_eq!(title(key), None, "{key}");
        }
    }
}
