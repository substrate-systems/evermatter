//! The findings that the review queue has too: the Sources that no live page compiles
//! (`audit._check_unprocessed_sources`), and the conclusions that are old and seldom used (`audit._check_stale_review`).
//!
//! The checks stand in `review/`. This gives them the pages of the audit's own pass, and gives their findings the words
//! that only an audit shows.

use std::collections::BTreeSet;
use std::rc::Rc;

use serde::Deserialize;
use serde_json::Value;

use crate::calendar;
use crate::protocol::Reason;
use crate::read;
use crate::review::backlog::{self, Backlog};
use crate::review::queue;
use crate::review::stale::{self, Stale};
use crate::search;

use super::corpus::Corpus;
use super::finding::{Finding, Outcome};
use super::links::receipts;

const WAITS: &str = "unprocessed_source";
const CUSTODY: &str = "custody_source";
const STALE: &str = "stale_review";
const SEVERITIES: [&str; 2] = ["info", "warn"];

/// What the worker sends, as it sends it for the two modes of the queue (`read_engine_queue_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    access: read::Access,
    pages: backlog::PageRules,
    /// None for a call that does not ask for the check.
    #[serde(default)]
    backlog: Option<backlog::Rules>,
    /// None too where Python's number for a page is none that a frame carries.
    #[serde(default)]
    stale: Option<stale::Rules>,
    /// `memory_refs.REF_PREFIX`.
    reference: String,
}

pub fn serves(category: &str) -> bool {
    [WAITS, CUSTODY, STALE].contains(&category)
}

/// A check stands behind the rows that a search reads, as the review of its findings does. A frame of another call sends
/// no such rows.
pub fn searches(wanted: &BTreeSet<String>) -> bool {
    wanted.iter().any(|name| serves(name))
}

/// The decisions that read no store.
pub fn admit(state: &super::State, has_search: bool) -> Result<(), Reason> {
    match &state.reviewed {
        Some(reviewed) if has_search => reviewed.access.inert(),
        _ => Err(Reason::ArgsUnported),
    }
}

/// The access file still bars no page.
pub fn inert(state: &super::State) -> Result<(), Reason> {
    state.reviewed.as_ref().ok_or(Reason::BadFrame)?.access.inert()
}

pub fn check(corpus: &Corpus, state: &super::State, wanted: &BTreeSet<String>) -> Result<Vec<(&'static str, Outcome)>, Reason> {
    let today = calendar::iso_date(&state.common.today).ok_or(Reason::BadFrame)?;
    let state = state.reviewed.as_ref().ok_or(Reason::BadFrame)?;
    state.access.inert()?;
    let mut found = Vec::new();
    search::whole(corpus.reader, corpus.search.ok_or(Reason::BadFrame)?)?;
    // One pass finds both kinds of Source.
    if let Some(name) = [WAITS, CUSTODY].into_iter().find(|name| wanted.contains(*name)) {
        let rules = state.backlog.as_ref().ok_or(Reason::RegistrySkew)?;
        let search = corpus.search.ok_or(Reason::BadFrame)?;
        let pages = search.pages(corpus.reader);
        let (loader, page_rules, held) = (corpus.loader, &state.pages, walked(corpus)?);
        let backlog = Backlog { loader, pages: &pages, corpus: &held, page_rules, rules, today };
        let (findings, beside) = backlog.findings(|category| wanted.contains(category))?;
        found.push((name, told(corpus, state, findings, beside)?));
    }
    if wanted.contains(STALE) {
        let rules = state.stale.as_ref().ok_or(Reason::RegistrySkew)?;
        let (loader, page_rules, held) = (corpus.loader, &state.pages, walked(corpus)?);
        let (findings, beside) = Stale { loader, corpus: &held, page_rules, rules, today }.findings()?;
        found.push((STALE, told(corpus, state, findings, beside)?));
    }
    Ok(found)
}

/// The pages of the audit's pass in the form that a review walks.
fn walked(corpus: &Corpus) -> Result<backlog::Corpus, Reason> {
    let mut held = backlog::Corpus { pages: Vec::new(), parts: Vec::new(), at: Default::default() };
    for page in corpus.pages()? {
        corpus.live()?;
        // The review takes the stem of a page by this ending alone.
        if !page.path.ends_with(".md") {
            return Err(Reason::NameUnresolved);
        }
        let Ok(Value::Object(front)) = serde_json::to_value(page.front.to_json()) else { return Err(Reason::PageUnported) };
        held.at.insert(page.path.clone(), held.pages.len());
        let text = corpus.beside_text(page)?.map(Rc::new);
        held.pages.push(backlog::Page { path: page.path.clone(), front, text });
    }
    Ok(held)
}

fn told(corpus: &Corpus, state: &State, findings: Vec<queue::Finding>, beside: BTreeSet<String>) -> Result<Outcome, Reason> {
    corpus.counted.borrow_mut().extend(beside);
    let findings = findings.into_iter().map(|finding| worded(corpus, state, finding)).collect::<Result<Vec<_>, _>>()?;
    Ok(Outcome::from(findings))
}

fn worded(corpus: &Corpus, state: &State, finding: queue::Finding) -> Result<Finding, Reason> {
    let known = |names: &[&'static str], name: &str| names.iter().copied().find(|known| *known == name).ok_or(Reason::RegistrySkew);
    let category = known(&[WAITS, CUSTODY, STALE], &finding.category)?;
    let proposed_fix = match category {
        WAITS => "Promote a pending derivative to a live status through a governed edit once its claims are reviewed, or call \
             `propose_compilation(sources=[this])` for a draft note skeleton and compile via `note` (the back-ref updates \
             automatically). Otherwise mark archived or delete."
            .to_owned(),
        CUSTODY => custody_fix(&reference(corpus, state, &finding.path)?),
        _ => "Surfaced for REVIEW only \u{2014} not auto-decayed or down-ranked; `find` ordering is unchanged. Confirm still true \
             (keep), `replace` (supersede) if newer understanding replaces it, or archive into a `_archive/` subfolder."
            .to_owned(),
    };
    Ok(Finding {
        category,
        severity: known(&SEVERITIES, &finding.severity)?,
        path: finding.path,
        detail: finding.detail,
        proposed_fix: Some(proposed_fix),
        paths: finding.paths,
        meta: Some(crate::json::J::Obj(finding.meta)),
        decided_by: Vec::new(),
    })
}

/// The page's reference, or its path where its own front matter has no single id.
fn reference(corpus: &Corpus, state: &State, path: &str) -> Result<String, Reason> {
    let page = corpus.page(path)?.ok_or(Reason::PageUnported)?;
    let id = receipts::page_id(&page.front, &corpus.reader.state.names.identity_keys)?;
    Ok(id.map_or_else(|| path.to_owned(), |id| format!("{}{id}", state.reference)))
}

fn custody_fix(reference: &str) -> String {
    format!(
        "A live note that cites this Source takes it off this list; the Source keeps its custody_only mark. To have it wait \
         for compilation instead, call save_source again with no files, the Source's own title, options.custody_only: false \
         and options.correction = {{\"supersedes\": \"{reference}\", \"expected_hash\": <the page's content hash from \
         read_page>, \"reason\": \"<why it needs a note>\"}}; a text Source passes its text as content again."
    )
}
