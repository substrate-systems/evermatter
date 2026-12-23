//! The graph edges of the relationships that the store records between units, apart from their text
//! (`_Derivation._relationship_edge_batches`).

use super::edges::{self, Edge, SEMANTIC_RELATION};
use super::interpret::recognised;
use super::land::{unit_key, Catalogue, Links};
use super::page::Page;
use super::rows::Row;
use super::rows_lexical::optional;
use super::units::Unit;
use super::Derived;
use crate::json::J;

/// A relationship that stands, from a unit of one page to a unit or a page.
pub struct Relationship {
    pub id: String,
    pub relation: String,
    /// The anchor of the unit that it goes from.
    pub source: String,
    pub target_path: String,
    /// The page's stored reference, and the unit's anchor on it.
    pub target_ref: Option<String>,
    pub target: Option<String>,
}

pub fn edges(page: &Page, catalogue: &Catalogue) -> Derived<Vec<Row>> {
    let is_graphed = page.place.graphed && page.place.admitted;
    let found = page.reading.semantics.as_ref().filter(|_| is_graphed);
    let (Some(found), Some(stored_ref)) = (found, page.stored_parent_ref()) else { return Ok(Vec::new()) };
    let units = recognised(&found.units, &page.inputs.headings);
    // A name that two units have is no unit's.
    let named = |anchor: &str| -> Option<&Unit> {
        let mut named = units.iter().filter(|unit| unit.anchor.as_deref() == Some(anchor));
        named.next().filter(|_| named.next().is_none()).copied()
    };
    let links = Links::new(page, catalogue);
    let layout = &page.inputs.layout;
    let mut rows = Vec::new();
    for related in catalogue.relationships(page.path, &stored_ref)? {
        let Some(unit) = named(&related.source) else { continue };
        let target_page = layout.file_key(&related.target_path);
        let target = match &related.target {
            None => target_page.clone(),
            Some(anchor) => match links.unit_at(&layout.page_path(&related.target_path), anchor)? {
                Some(key) => key,
                None => continue,
            },
        };
        let fragment_resolution = related.target.as_ref().map_or(J::Null, |_| J::str("unit"));
        let edge = Edge {
            target_page,
            anchor: unit.anchor.clone(),
            metadata: vec![
                ("occurrence_key".to_owned(), J::str(&unit.key)),
                ("stored_relationship".to_owned(), J::str(&related.id)),
                ("bound_target_path".to_owned(), J::Str(related.target_path)),
                ("bound_target_parent".to_owned(), optional(related.target_ref)),
                ("bound_source_parent".to_owned(), optional(page.parent_ref())),
                ("target_fragment".to_owned(), optional(related.target)),
                ("target_kind".to_owned(), J::Null),
                ("fragment_resolution".to_owned(), fragment_resolution),
            ],
            ..Edge::new(&unit_key(page.path, unit), &target, &related.relation, SEMANTIC_RELATION)
        };
        rows.push(edges::stored(edge, &related.id, page, &unit.source_hash));
    }
    Ok(rows)
}
