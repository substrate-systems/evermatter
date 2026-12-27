//! The people whose page says how they relate to the owner, but holds no relation to the owner's page
//! (`owner_relation_review.check`).

use std::collections::{HashMap, HashSet};
use std::path::Path;

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::search;
use crate::search::graph::Reach;
use crate::sha256;
use crate::yaml::Y;

use super::super::corpus::{Corpus, Page};
use super::super::finding::{Finding, Outcome};
use super::{compliance::token, entities::normal, Source};

pub const CATEGORY: &str = "owner_relation_missing";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    sources: Vec<Source>,
    /// The name of the catalogue's file, the version of its tables, and the mark of a whole fold.
    pub catalogue: String,
    schema: i64,
    built: String,
    /// The spellings of the entity types whose pages may carry the owner's mark, and of those that have the field.
    marked: HashSet<String>,
    asked: HashSet<String>,
    /// The page's field that keeps the owner's words.
    field: String,
    /// The folder of the entity pages, below the managed root, and the types of a page that is one.
    folder: String,
    kinds: HashSet<String>,
    /// The class of each spelling of a status, and the class of a page that is current.
    statuses: HashMap<String, String>,
    live: String,
    /// The relations that say how two pages relate.
    specific: HashSet<String>,
    shown_chars: usize,
    due: String,
}

struct Owner {
    path: String,
    title: String,
}

pub fn check(corpus: &Corpus, config: &Config) -> Result<Outcome, Reason> {
    let registry = super::held(&config.sources, corpus)?;
    let whole = |findings| Outcome { findings, coverage: vec![(CATEGORY, J::str("complete"))], metadata: Vec::new() };
    let Some(owner) = owner(corpus, config)? else { return Ok(whole(Vec::new())) };
    corpus.counted.borrow_mut().push(owner.path.clone());
    let search = corpus.search.ok_or(Reason::BadFrame)?;
    let pages = search.pages(corpus.reader);
    let mut asked: Vec<(&Page, String)> = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        if page.path != owner.path {
            if let Some(value) = config.value(page)? {
                if pages.recalled(&page.path)? && config.current(corpus, page)? {
                    asked.push((page, value));
                }
            }
        }
    }
    if asked.is_empty() {
        return Ok(whole(Vec::new()));
    }
    search::whole(corpus.reader, search)?;
    // Python lists every page when recall leaves the owner's page out.
    if !search.graph.enabled || !pages.recalled(&owner.path)? {
        return Err(Reason::GraphBehind);
    }
    let today = search::calendar_day(&search.today).ok_or(Reason::BadFrame)?;
    let seeds = vec![owner.path.clone()];
    let reach =
        Reach::read(corpus.reader, &search.graph, search.units(), today, seeds, |path| pages.recalled(path))?;
    let linked: HashSet<&str> = reach
        .edges(&search.graph)
        .filter(|edge| config.specific.contains(edge.tie.relation))
        .map(|edge| edge.tie.other)
        .collect();
    let mut findings = Vec::new();
    for (page, value) in asked.into_iter().filter(|(page, _)| !linked.contains(page.path.as_str())) {
        let cut = value.chars().count() > config.shown_chars;
        let shown = if cut { value.chars().take(config.shown_chars - 1).chain(['…']).collect() } else { value.clone() };
        let words = value.split(fold::is_space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ");
        let words = fold::casefold(&words).ok_or(Reason::PageUnported)?;
        findings.push(Finding {
            category: CATEGORY,
            severity: "info",
            path: page.path.clone(),
            detail: format!(
                "This page records `{}: {shown}` and holds no relation to the owner's page \"{}\". Write the relation that \
                 the owner's words name on this page, pointing at [[{}]], and propose a new relation type when none fits. \
                 Dismiss the item to keep the page unlinked.",
                config.field,
                owner.title,
                owner.path.strip_suffix(".md").unwrap_or(&owner.path),
            ),
            proposed_fix: None,
            paths: Vec::new(),
            meta: Some(J::obj([
                ("signal_version", J::str(&sha256::hex_digest(words.as_bytes())[..16])),
                ("review_partition", J::str(CATEGORY)),
                ("due_since", J::str(config.due.as_str())),
            ])),
            decided_by: [&owner.path].into_iter().chain(&registry).cloned().collect(),
        });
    }
    Ok(whole(findings))
}

/// `owner_identity.resolve`: the one current page with the mark, or none when no page or several have it. Where the
/// catalogue cannot say, the call goes back.
fn owner(corpus: &Corpus, config: &Config) -> Result<Option<Owner>, Reason> {
    let catalogue = corpus.window.opened(Path::new(&config.catalogue)).map_err(|_| Reason::IndexMissing)?;
    let failed = corpus.reader.fail(Reason::IndexMissing);
    let meta = "SELECT (SELECT value FROM meta WHERE key = 'schema_version'), \
                (SELECT value FROM catalogue_meta WHERE key = 'built'), EXISTS (SELECT 1 FROM pending)";
    let (schema, built, waiting): (Option<i64>, Option<String>, bool) =
        catalogue.query_row(meta, [], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?))).map_err(&failed)?;
    if schema != Some(config.schema) || built.as_deref() != Some(config.built.as_str()) {
        return Err(Reason::IndexMissing);
    }
    let mut query = catalogue
        .prepare_cached("SELECT path, title, entity_type, lifecycle_class FROM entries WHERE self_mark = 1")
        .map_err(&failed)?;
    let mut rows = query.query([]).map_err(&failed)?;
    let mut live = Vec::new();
    while let Some(row) = rows.next().map_err(&failed)? {
        let kind: String = row.get(2).map_err(&failed)?;
        if !config.marked.contains(&normal(&kind)?) {
            continue;
        }
        let class: Option<String> = row.get(3).map_err(&failed)?;
        if class.ok_or(Reason::CatalogueBehind)? == config.live {
            live.push(Owner { path: row.get(0).map_err(&failed)?, title: row.get(1).map_err(&failed)? });
        }
    }
    // A page that waits may carry the mark, or have lost it.
    if live.len() != 1 && waiting {
        return Err(Reason::EntriesBehind);
    }
    Ok(if live.len() == 1 { live.pop() } else { None })
}

impl Config {
    /// The owner's words on a page whose entity type has the field for them.
    fn value(&self, page: &Page) -> Result<Option<String>, Reason> {
        let Some(Y::Str(kind)) = page.front.get("type") else { return Ok(None) };
        if !self.kinds.contains(&fold::casefold(read::py_strip(kind)).ok_or(Reason::PageUnported)?) {
            return Ok(None);
        }
        let text = |name: &str| match page.front.get(name) {
            None | Some(Y::Null | Y::Bool(false) | Y::Int(0)) => Ok(String::new()),
            Some(Y::Str(text)) => Ok(text.clone()),
            Some(_) => Err(Reason::PageUnported),
        };
        if !self.asked.contains(&normal(&text("entity_type")?)?) {
            return Ok(None);
        }
        let value = text(&self.field)?;
        Ok(Some(read::py_strip(&value).to_owned()).filter(|value| !value.is_empty()))
    }

    /// Whether the page is current and its owner may write it (`note_cohesion.is_askable`).
    fn current(&self, corpus: &Corpus, page: &Page) -> Result<bool, Reason> {
        let class = match page.front.get("status") {
            Some(Y::Str(status)) if !read::py_strip(status).is_empty() => self.statuses.get(&token(status)?),
            _ => None,
        };
        // A status that no registry has counts as current.
        if class.is_some_and(|class| *class != self.live) {
            return Ok(false);
        }
        // Which other folders take no edit is a rule that only Python has.
        let folder = format!("{}{}/", corpus.reader.state.vault.managed_prefix, self.folder);
        if page.path.starts_with(&folder) { Ok(true) } else { Err(Reason::PageUnported) }
    }
}
