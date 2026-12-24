//! The relations that the pages write, against the registry of the relations (`memory_schema.validate_relation_registry`).

use std::collections::{HashMap, HashSet};

use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::connect::authored;
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::search::{self, units};

use super::super::corpus::{Corpus, Page};
use super::super::finding::{Finding, Outcome};
use super::{quoted, Source};

pub const CATEGORY: &str = "relation_registry";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    sources: Vec<Source>,
    /// What the registry itself has wrong.
    findings: Vec<Known>,
    fix: String,
    /// Every key and every other spelling of one.
    labels: HashSet<String>,
    relations: HashMap<String, Relation>,
    /// The kind that a relation of a whole page has as its source.
    page: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Known {
    severity: String,
    path: String,
    detail: String,
    /// The registry's own record of it, as compact JSON.
    meta: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Relation {
    deprecated: bool,
    /// The registry lets a page write it in a unit or in a list of relations.
    written: bool,
    /// The kinds of its source, where the registry names them.
    source_kinds: HashSet<String>,
    /// It is for some projects or some types of page only.
    scoped: bool,
}

/// What the parser stored of a page's relations.
#[derive(Deserialize)]
struct Stored {
    structure: Structure,
}

#[derive(Deserialize)]
struct Structure {
    rich: Vec<Section>,
    notes: Vec<Note>,
}

#[derive(Deserialize)]
struct Section {
    key: String,
    relations: Vec<Named>,
}

/// A relation in the rows of a unit.
#[derive(Deserialize)]
struct Named {
    target: String,
    raw: String,
    line: i64,
    has_colon: bool,
}

/// A relation in a list of the page.
#[derive(Deserialize)]
struct Note {
    kind: String,
    raw_kind: Option<String>,
    target: Option<String>,
    raw: String,
    line: i64,
    canonical: bool,
    has_colon: bool,
}

/// One relation as the page writes it: where, how, and the kind of its source.
struct Observed {
    anchor: String,
    raw: String,
    source: String,
}

pub fn check(corpus: &Corpus, config: &Config) -> Result<Outcome, Reason> {
    let registry = super::held(&config.sources, corpus)?;
    let search = corpus.search.ok_or(Reason::BadFrame)?;
    search::whole(corpus.reader, search)?;
    let mut findings = Vec::new();
    let finding = |severity, path: String, detail, meta| Finding {
        category: CATEGORY,
        severity,
        path,
        detail,
        proposed_fix: Some(config.fix.clone()),
        paths: Vec::new(),
        meta: Some(meta),
        decided_by: registry.clone(),
    };
    for known in &config.findings {
        let severity = match known.severity.as_str() {
            "error" => "error",
            "warning" => "warning",
            _ => return Err(Reason::RegistrySkew),
        };
        let meta = J::from_compact(&known.meta).ok_or(Reason::BadFrame)?;
        findings.push(finding(severity, known.path.clone(), known.detail.clone(), meta));
    }
    let mut pages: Vec<&Page> = corpus.pages()?.iter().collect();
    // Python reads the parts of a Source's text here.
    if corpus.parted()? {
        return Err(Reason::PageUnported);
    }
    pages.sort_by(|left, right| left.path.cmp(&right.path));
    let mut meanings: HashMap<String, Option<String>> = HashMap::new();
    for page in pages {
        corpus.live()?;
        if corpus.loader.silence.covers(&page.path) {
            continue;
        }
        let mut seen = HashSet::new();
        for Observed { anchor, raw, source } in observed(corpus, config, search, page)? {
            if !seen.insert((anchor.clone(), raw.clone())) {
                continue;
            }
            if !meanings.contains_key(&raw) {
                meanings.insert(raw.clone(), search.graph.meaning(&raw)?);
            }
            let status = match &meanings[&raw] {
                None => "unregistered",
                Some(key) => {
                    let known = config.relations.get(key).ok_or(Reason::RegistrySkew)?;
                    if known.scoped {
                        return Err(Reason::PageUnported);
                    }
                    let outside = !known.source_kinds.is_empty() && !known.source_kinds.contains(&source);
                    match (outside || !known.written, known.deprecated) {
                        (true, _) => "scope_violation",
                        (_, true) => "deprecated",
                        _ => continue,
                    }
                }
            };
            let severity = if status == "scope_violation" { "error" } else { "warning" };
            let detail = format!("observed relation {} is {status}", quoted(&raw)?);
            let meta = J::obj([
                ("code", J::str(status)),
                ("path", J::str(page.path.as_str())),
                ("span", J::str(anchor)),
                ("severity", J::str(severity)),
                ("detail", J::str(detail.as_str())),
            ]);
            findings.push(finding(severity, page.path.clone(), detail, meta));
        }
    }
    Ok(Outcome::from(findings))
}

/// The relations of a page in Python's order (`memory_schema._scan_relation_observations`).
fn observed(corpus: &Corpus, config: &Config, search: &search::State, page: &Page) -> Result<Vec<Observed>, Reason> {
    let stored: Option<String> = corpus
        .reader
        .conn
        .prepare_cached("SELECT structure_json FROM pages WHERE path = ?")
        .and_then(|mut found| found.query_row([&page.path], |row| row.get::<_, Option<String>>(0)).optional())
        .map_err(corpus.reader.fail(Reason::PageUnported))?
        .flatten();
    let read = match &stored {
        Some(text) => units::of_text(text, search.units(), corpus.reader.parser_version())?.map(|read| (read, text)),
        None => None,
    };
    let Some((read, text)) = read else {
        // A relation names a page in brackets, or stands in a row with that name.
        let folded = fold::label_key(&page.body).ok_or(Reason::PageUnported)?;
        return if page.body.contains("[[") || folded.contains("relation") { Err(Reason::PageUnported) } else { Ok(Vec::new()) };
    };
    let Stored { structure } = serde_json::from_str(text).map_err(|_| Reason::PageUnported)?;
    let mut sections: HashMap<String, Vec<Named>> =
        structure.rich.into_iter().map(|section| (section.key, section.relations)).collect();
    let mut found = Vec::new();
    for unit in &read.units {
        let Some(kind) = &unit.kind else { continue };
        for relation in sections.remove(&unit.key).unwrap_or_default() {
            if !relation.has_colon || relation.target.is_empty() {
                continue;
            }
            let raw = relation.raw.split(':').next().unwrap_or_default();
            found.push(Observed {
                anchor: unit.anchor.clone().unwrap_or_else(|| format!("line-{}", relation.line)),
                raw: read::py_strip(raw).to_owned(),
                source: kind.clone(),
            });
        }
    }
    for note in structure.notes {
        // `markdown_relations.interpret_markdown_relations`.
        let formed = note.raw_kind.as_ref().is_some_and(|raw| !note.canonical || *raw == note.kind);
        let kept = config.labels.contains(&note.kind) || note.canonical || note.has_colon;
        if formed && kept && note.target.is_some_and(|target| !target.is_empty()) {
            found.push(Observed {
                anchor: format!("line-{}", note.line),
                raw: authored(&note.raw).unwrap_or(&note.kind).to_owned(),
                source: config.page.clone(),
            });
        }
    }
    Ok(found)
}
