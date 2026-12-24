//! What a map draws of the pages and edges that were counted: the pages that most edges reach, the edges between them,
//! and the meaning of each relation that is drawn.

use std::collections::{BTreeMap, HashMap, HashSet};

use crate::json::J;
use crate::protocol::Reason;

use super::edges::Edge;
use super::pages::Counted;
use super::{Asked, Cut, Frame};

/// How many edges from other pages reach each page, by path.
pub fn degrees<'a>(counted: &'a Counted, edges: &'a [Edge]) -> HashMap<&'a str, usize> {
    let mut degrees: HashMap<&str, usize> = counted.pages.keys().map(|path| (path.as_str(), 0)).collect();
    for edge in edges {
        *degrees.entry(&edge.to).or_default() += 1;
    }
    degrees
}

/// The pages to draw: those that most edges reach first, and among equals those whose node has the lower key.
pub fn chosen<'a>(counted: &'a Counted, degrees: &HashMap<&str, usize>, most: usize) -> Vec<&'a str> {
    let mut order: Vec<_> =
        counted.pages.iter().map(|(path, page)| (std::cmp::Reverse(degrees[path.as_str()]), &page.key, path)).collect();
    order.sort();
    order.into_iter().take(most).map(|(_, _, path)| path.as_str()).collect()
}

/// The edges that are drawn, with what they say.
pub struct Drawing {
    pub edges: Vec<J>,
    pub vocabulary: Vec<J>,
    /// Another edge between drawn pages had no room.
    more: bool,
}

/// Draws the edges with both ends in `chosen`, in the order in which they were counted.
pub fn draw(
    counted: &Counted,
    edges: &[Edge],
    chosen: &[&str],
    most: usize,
    frame: &Frame,
) -> Result<Drawing, Reason> {
    let shown: HashSet<&str> = chosen.iter().copied().collect();
    let mut drawing = Drawing { edges: Vec::new(), vocabulary: Vec::new(), more: false };
    let mut vocabulary = BTreeMap::new();
    let relations = frame.relations.as_ref().ok_or(Reason::RegistrySkew)?;
    for edge in edges.iter().filter(|edge| shown.contains(edge.from.as_str()) && shown.contains(edge.to.as_str())) {
        if drawing.edges.len() == most {
            drawing.more = true;
            break;
        }
        let relation = relations.get(&edge.relation).ok_or(Reason::RegistrySkew)?;
        let instance = if relation.core { &frame.instances.core } else { &frame.instances.public };
        let identity = [("instance", J::str(instance)), ("definition_key", J::str(&edge.relation))];
        drawing.edges.push(J::obj([
            ("edge_key", J::str(&edge.key)),
            ("src_key", J::str(&counted.pages[&edge.from].key)),
            ("dst_key", J::str(&counted.pages[&edge.to].key)),
            ("relation_type", J::str(&edge.relation)),
            ("source_path", J::str(&edge.author)),
            ("relation_identity", J::obj(identity.clone())),
        ]));
        vocabulary.entry((instance, &edge.relation)).or_insert_with(|| {
            J::obj(identity.into_iter().chain([
                ("description", J::str(&relation.description)),
                ("family", J::str(&relation.family)),
                ("direction", J::str(&relation.direction)),
                ("presentation_role", relation.presentation_role.as_ref().map_or(J::Null, J::str)),
            ]))
        });
    }
    drawing.vocabulary = vocabulary.into_values().collect();
    Ok(drawing)
}

/// What the picture leaves out of what was counted. The counts still hold it.
pub fn cuts(pages: usize, edges: usize, asked: Asked, drawing: &Drawing) -> Vec<Cut> {
    let mut cuts = Vec::new();
    if pages > asked.nodes {
        cuts.push(Cut { stage: "output_nodes", reason: "drawing_limit", limit: Some(asked.nodes as i64) });
    }
    if edges > drawing.edges.len() {
        cuts.push(match drawing.more {
            true => Cut { stage: "output_edges", reason: "drawing_limit", limit: Some(asked.edges as i64) },
            false => Cut { stage: "output_edges", reason: "endpoints_not_drawn", limit: None },
        });
    }
    cuts
}

#[cfg(test)]
mod tests {
    use super::super::pages::Counts;
    use super::*;

    /// The order of the paths is not that of the keys everywhere, and a rank that followed the paths would draw other
    /// pages at the cut.
    #[test]
    fn equal_pages_rank_by_the_key_of_their_node() {
        let page = |path: &str, key: &str| (path.to_owned(), Counts { key: key.to_owned(), revision: 1, closed: None });
        let counted = Counted { pages: [page("a", "3"), page("b", "1"), page("c", "2")].into(), cut: None };
        let edge = |from: &str, to: &str| Edge {
            key: String::new(),
            from: from.to_owned(),
            to: to.to_owned(),
            author: String::new(),
            relation: String::new(),
        };
        assert_eq!(chosen(&counted, &degrees(&counted, &[]), 9), ["b", "c", "a"]);
        let edges = [edge("b", "a"), edge("c", "a"), edge("a", "c")];
        assert_eq!(chosen(&counted, &degrees(&counted, &edges), 2), ["a", "c"]);
    }
}
