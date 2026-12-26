//! The live compiled pages that neither relate nor link to another page (`audit._check_relation_debt`).

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::{body_links, without_code};
use crate::search;
use crate::yaml::Y;

use super::super::corpus::{Corpus, Page};
use super::super::dates;
use super::super::finding::{Finding, Outcome};
use super::{relations, Source};

pub const CATEGORY: &str = "relation_debt";

const DETAIL: &str = "Active compiled page has no outbound Markdown connections; its semantic neighbours are not visible \
    as durable graph edges.";
const FIX: &str = "Review `connect_memory(operation='suggest-relations')` or `suggest-links`; accept only meaningful \
    edges, writing note-level relations under `## Relations`. Nothing is auto-written.";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    sources: Vec<Source>,
    /// Which pages take an edit, and which of them are live.
    standing: dates::State,
    /// The page types that a relation can start from (`note_types.governed_endpoint`).
    endpoints: Vec<String>,
    /// The ends of the names, and the tags, of the pages that are broad by intent.
    suffixes: Vec<String>,
    tags: Vec<String>,
}

pub fn check(corpus: &Corpus, config: &Config) -> Result<Outcome, Reason> {
    config.inert()?;
    let registry = super::held(&config.sources, corpus)?;
    let search = corpus.search.ok_or(Reason::BadFrame)?;
    search::whole(corpus.reader, search)?;
    let graph = &search.graph;
    let known = |kind: &str| graph.relations.contains_key(kind) || graph.aliases.contains_key(kind);
    let mut findings = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        if !config.eligible(corpus, page)? {
            continue;
        }
        let written = relations::written(corpus, search, page, &known)?;
        // A row of a relation that stands elsewhere is no more than its link, and so is one of a kind that nothing defines.
        let relates = written.notes.iter().any(|note| note.canonical && known(&note.kind))
            || written.units.iter().any(|(_, relations)| !relations.is_empty());
        if relates || body_links(&without_code(&page.body)).next().is_some() {
            continue;
        }
        findings.push(Finding {
            category: CATEGORY,
            severity: "info",
            path: page.path.clone(),
            detail: DETAIL.to_owned(),
            proposed_fix: Some(FIX.to_owned()),
            paths: Vec::new(),
            meta: Some(J::obj([
                ("signal_version", J::Str(page.signal_version())),
                ("typed_relations", J::Int(0)),
                ("body_wikilinks", J::Int(0)),
            ])),
            decided_by: registry.clone(),
        });
    }
    findings.sort_by(|left, right| left.path.cmp(&right.path));
    Ok(Outcome::from(findings))
}

impl Config {
    /// The access file still bars no write.
    pub fn inert(&self) -> Result<(), Reason> {
        dates::inert(&self.standing)
    }

    /// `audit.relation_debt_eligible`.
    fn eligible(&self, corpus: &Corpus, page: &Page) -> Result<bool, Reason> {
        if !dates::typed(page.front.get("type"), &self.endpoints)? || !dates::standing(page, &self.standing, corpus.prefix())? {
            return Ok(false);
        }
        let name = page.path.rsplit('/').next().unwrap_or_default();
        let stem = name.strip_suffix(".md").unwrap_or(name).to_lowercase();
        // A text in the place of the list is no tag, and a tag counts in this spelling alone.
        let tags: &[Y] = match page.front.get("tags") {
            Some(Y::Seq(tags)) => tags,
            _ => &[],
        };
        let broad = |tag: &Y| matches!(tag, Y::Str(tag) if self.tags.contains(&tag.to_lowercase()));
        Ok(!self.suffixes.iter().any(|suffix| stem.ends_with(suffix.as_str())) && !tags.iter().any(broad))
    }
}
