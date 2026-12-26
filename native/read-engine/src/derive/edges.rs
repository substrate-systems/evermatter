//! Graph edges as `_edge` builds them. An edge belongs to the page that states it, and its ends are keys.

use std::collections::HashSet;

use super::page::Page;
use super::pyjson::{dumps, SORTED, UNICODE_SORTED};
use super::rows::Row;
use super::unicode::{is_space, lower, strip};
use super::Derived;
use crate::json::J;
use crate::sha256::hex_digest;

pub const FRONTMATTER: &str = "frontmatter";
pub const WIKILINK: &str = "wikilink";
pub const MARKDOWN_RELATION: &str = "markdown_relation";
pub const SEMANTIC_RELATION: &str = "semantic_relation";
pub const SEMANTIC_BLOCK: &str = "semantic_block";
pub const SEMANTIC_UNIT: &str = "semantic_unit";
pub const NAME_MENTION: &str = "name_mention";
/// How the key of a stored relationship's edge starts.
pub const STORED: &str = "stored:";
/// The relation of a unit to the page that holds it.
pub const OF_PAGE: &str = "derived_from";
/// The status of an edge whose meaning the page does not settle.
pub const CANDIDATE: &str = "candidate";

/// How much of an edge's meaning the page settles.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Standing {
    /// The shipped registry gives the meaning.
    Settled,
    /// The vocabulary that a reader's page selects gives it.
    Candidate,
}

/// One edge before the registry gives it a meaning.
#[derive(Clone, Debug, PartialEq)]
pub struct Edge {
    pub source: String,
    pub target: String,
    /// The page of the target, which is the target itself where that is a page.
    pub target_page: String,
    /// The relation as written.
    pub relation: String,
    pub origin: &'static str,
    pub anchor: Option<String>,
    pub metadata: Vec<(String, J)>,
    pub evidence: J,
    pub standing: Standing,
    pub project: Option<String>,
    pub source_kind: Option<&'static str>,
    pub target_kind: Option<&'static str>,
}

impl Edge {
    pub fn new(source: &str, target: &str, relation: &str, origin: &'static str) -> Edge {
        Edge {
            source: source.to_owned(),
            target: target.to_owned(),
            target_page: target.to_owned(),
            relation: relation.to_owned(),
            origin,
            anchor: None,
            metadata: Vec::new(),
            evidence: J::Obj(Vec::new()),
            standing: Standing::Settled,
            project: None,
            source_kind: None,
            target_kind: None,
        }
    }

    /// `_edge_key`.
    fn key(&self, path: &str) -> String {
        let anchor = self.anchor.as_deref().unwrap_or_default();
        let payload = [&*self.source, &self.target, &self.relation, self.origin, path, anchor].join("\n");
        format!("edge:{}", &hex_digest(payload.as_bytes())[..16])
    }

    fn row(self, key: String, page: &Page, source_hash: &str, page_type: Option<&str>) -> Row {
        let relations = &page.inputs.relations;
        // A relation line in prose means what a relation in a unit means.
        let resolver_origin = if self.origin == MARKDOWN_RELATION { SEMANTIC_RELATION } else { self.origin };
        let meaning = relations.meaning(&normalized(&self.relation), resolver_origin);
        let text = |value: Option<&String>| value.map_or(J::Null, J::str);
        let raw_target = self.metadata.iter().find(|(name, _)| name == "raw_target").and_then(|(_, value)| match value {
            J::Str(text) => Some(text.clone()),
            _ => None,
        });
        let findings = meaning.map_or(&[][..], |meaning| &meaning.findings).iter().map(|finding| {
            J::Obj(finding.iter().map(|(name, value)| (name.clone(), J::str(value))).collect())
        });
        let mut metadata = self.metadata;
        metadata.push(("source_hash".to_owned(), J::str(source_hash)));
        metadata.push(("replacement".to_owned(), text(meaning.and_then(|meaning| meaning.replacement.as_ref()))));
        metadata.push(("registry_findings".to_owned(), J::Arr(findings.collect())));
        let settled = meaning.filter(|_| self.standing == Standing::Settled);
        let status = match self.standing {
            Standing::Candidate => CANDIDATE,
            Standing::Settled => meaning.map_or("unregistered", |meaning| &meaning.status),
        };
        Row {
            table: "graph_edges",
            cells: vec![
                ("edge_key", key.into()),
                ("src_key", self.source.into()),
                ("dst_key", self.target.into()),
                ("dst_page_key", self.target_page.into()),
                ("relation_type", settled.map(|meaning| meaning.canonical.clone()).into()),
                ("raw_relation", self.relation.into()),
                ("parent_relation", settled.and_then(|meaning| meaning.parent.clone()).into()),
                ("registry_status", status.into()),
                ("registry_version", relations.core_version.into()),
                ("registry_hash", relations.extension_hash.as_str().into()),
                ("origin", self.origin.into()),
                ("source_path", page.path.into()),
                ("source_anchor", self.anchor.into()),
                ("metadata", dumps(&J::Obj(metadata), SORTED).into()),
                ("resolver_project", self.project.into()),
                ("resolver_page_type", page_type.into()),
                ("resolver_source_kind", self.source_kind.filter(|_| self.standing == Standing::Settled).into()),
                ("resolver_target_kind", self.target_kind.into()),
                ("resolver_origin", resolver_origin.into()),
                ("review_evidence", dumps(&self.evidence, UNICODE_SORTED).into()),
                ("raw_target", raw_target.into()),
            ],
        }
    }
}

/// `epistemic_graph.stored_relationship_edge`: the edge of a relationship that the store records apart from the text. The
/// vocabulary of a reader's page gives it its meaning, and the store's id its key.
pub fn stored(edge: Edge, id: &str, page: &Page, unit_hash: &str) -> Row {
    Edge { standing: Standing::Candidate, ..edge }.row(format!("{STORED}{id}"), page, unit_hash, None)
}

/// `relation_registry.normalize_relation`.
pub fn normalized(raw: &str) -> String {
    let lowered = lower(strip(raw));
    let mut out = String::with_capacity(lowered.len());
    let mut in_gap = false;
    for c in lowered.trim_end_matches(':').chars() {
        let is_gap = is_space(c) || c == '-';
        if !is_gap {
            out.push(c);
        } else if !in_gap {
            out.push('_');
        }
        in_gap = is_gap;
    }
    out
}

/// `_dedupe_edges`: only the first edge of each key stays. What a page links is read from these.
pub fn keep_first(edges: &mut Vec<Edge>, path: &str) {
    let mut seen = HashSet::new();
    edges.retain(|edge| seen.insert(edge.key(path)));
}

/// The first edge of each key, in order: the ones that the table keeps.
pub fn rows(edges: Vec<Edge>, page: &Page) -> Derived<Vec<Row>> {
    let page_type = page.text_field("type")?;
    let mut seen = HashSet::new();
    Ok(edges
        .into_iter()
        .filter_map(|edge| {
            let key = edge.key(page.path);
            seen.insert(key.clone()).then(|| edge.row(key, page, &page.source_hash, page_type.as_deref()))
        })
        .collect())
}
