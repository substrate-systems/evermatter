//! The pages that the queue counts, and the first of them, whose candidates it looks at.

use std::collections::HashMap;

use serde_json::{Map, Value};

use crate::calendar::Day;
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::review::activation::{self, Coverage, Measure};
use crate::review::backlog::{text, Corpus, Page};
use crate::review::decisions;
use crate::review::page::Loader;
use crate::review::queue::{Asked, Checked};
use crate::search::pages::{dated, Pages};
use crate::search::rank::registry_token;

use super::Admitted;

/// A page whose candidates the queue looks at, as its row in the graph has it.
#[derive(Debug, Clone)]
pub struct Source {
    pub path: String,
    pub title: String,
    pub sha256: String,
    /// The version of the page's own text, which each signal on the page carries.
    pub version: String,
    /// The page has an identity, valid or not.
    pub identified: bool,
}

/// The nine counters, and the four that the queue adds.
pub struct Counted {
    held: Coverage,
    pub eligible: i64,
}

impl Counted {
    /// `unavailable` pages have no definitions here. `shown` are the pages and the items of the reply.
    pub fn shown(&self, unavailable: i64, scanned: i64, shown: [i64; 2], complete: bool) -> J {
        let J::Obj(mut counters) = self.held.shown() else { return J::Null };
        if let Some((_, last)) = counters.last_mut() {
            *last = J::Int(unavailable);
        }
        for (name, value) in [
            ("relation_pages_scanned", J::Int(scanned)),
            ("relation_candidate_pages_found", J::Int(shown[0])),
            ("relation_candidates_found", J::Int(shown[1])),
            ("relation_scan_complete", J::Bool(complete)),
        ] {
            counters.push((name.to_owned(), value));
        }
        J::Obj(counters)
    }
}

pub struct Found {
    pub coverage: Counted,
    /// How many eligible pages choose registries that are not there. They are counted and never measured.
    pub unavailable: i64,
    /// Every eligible page.
    pub eligible: Vec<String>,
    /// The first sources, the most urgent one first.
    pub first: Vec<Source>,
}

/// The rows of all pages, of which `most` become sources. One page is held at a time: the memory grows with the paths of
/// the eligible pages alone, and the time with the text of all of them.
pub fn read(admitted: &Admitted, loader: &Loader, pages: &Pages, most: usize) -> Result<Found, Reason> {
    let (part, reader) = (&admitted.part, loader.reader);
    let corpus = Corpus { pages: Vec::new(), parts: Vec::new(), at: HashMap::new() };
    let asked = Asked { state: String::new(), limit: 0, named: None };
    let checked = Checked {
        loader, pages, search: &admitted.search, corpus: &corpus, page_rules: &part.pages, rules: &part.rules,
        today: Day::from_ordinal(1).ok_or(Reason::BadFrame)?, asked: &asked,
    };
    let failed = reader.fail(Reason::StoreError);
    let mut rows = reader
        .conn
        .prepare(
            "SELECT path, title, source_hash, activation_signal_version, exomem_id IS NOT NULL, page_type, tags_json \
             FROM graph_nodes WHERE kind = 'file' ORDER BY path",
        )
        .map_err(&failed)?;
    let mut rows = rows.query([]).map_err(&failed)?;
    let mut coverage = Coverage::default();
    let (mut eligible, mut unavailable) = (Vec::new(), 0);
    let mut first: Vec<(u8, Source)> = Vec::new();
    while let Some(row) = rows.next().map_err(&failed)? {
        loader.control.stop_reason().map_or(Ok(()), Err)?;
        type Columns = (String, Option<String>, String, Option<String>, bool, Option<String>, String);
        let read = |row: &rusqlite::Row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?, row.get(6)?));
        let (path, title, sha256, version, identified, page_type, tags): Columns = read(row).map_err(&failed)?;
        if !path.starts_with(&reader.state.vault.managed_prefix) || loader.silence.covers(&path) {
            continue;
        }
        let tags: Value = serde_json::from_str(&tags).map_err(|_| Reason::PageUnported)?;
        let front = [("type", page_type.map_or(Value::Null, Value::String)), ("tags", tags)];
        let mut page = Page { path, front: front.into_iter().map(|(key, value)| (key.to_owned(), value)).collect(), text: None };
        // `structurally_eligible`: every rule but the status, which this page does not name yet.
        if !activation::eligible(&checked, &page)? {
            continue;
        }
        // Python answers `warming` where such a page has no whole reading, whatever its status is.
        if !pages.recalled(&page.path)? {
            return Err(Reason::PageUnported);
        }
        let header = reader.stored_frontmatter(&page.path)?.ok_or(Reason::PageUnported)?;
        let missing = lacks_definitions(&header, &part.public);
        if let Some(status) = header.get("status") {
            // The store keeps an unquoted day as text, and Python reads such a status as none.
            if status.as_str().is_some_and(dated) {
                return Err(Reason::PageUnported);
            }
            page.front.insert("status".to_owned(), status.clone());
        }
        let live = if missing { canonical(admitted, &page)? } else { part.pages.class_of(&page)? } == part.rules.live;
        if !live || missing {
            activation::structure(&checked, &page)?;
        }
        if !live {
            continue;
        }
        coverage.eligible += 1;
        eligible.push(page.path.clone());
        if missing {
            unavailable += 1;
            continue;
        }
        let text = text(loader, &page)?;
        let measure = activation::measure(&checked, &page, &decisions::front_of(text.front.as_deref())?, &text.body)?;
        let urgency = count(&mut coverage, &measure);
        let title = title.filter(|title| !title.is_empty()).unwrap_or_else(|| stem(&page.path).to_owned());
        first.push((urgency, Source { path: page.path, title, sha256, version: version.unwrap_or_default(), identified }));
        // The rows come by path, so a stable sort by urgency gives `heapq.nsmallest` its order.
        if first.len() > 2 * most {
            first.sort_by_key(|(urgency, _)| *urgency);
            first.truncate(most);
        }
    }
    first.sort_by_key(|(urgency, _)| *urgency);
    first.truncate(most);
    let coverage = Counted { eligible: coverage.eligible, held: coverage };
    Ok(Found { coverage, unavailable, eligible, first: first.into_iter().map(|(_, source)| source).collect() })
}

/// Counts what a page has, and tells how urgent it is, from 0.
fn count(coverage: &mut Coverage, measure: &Measure) -> u8 {
    let (typed, asserts, supported) = (measure.typed > 0, measure.assertions > 0, measure.provenance > 0);
    coverage.connected += i64::from(measure.connected);
    coverage.typed += i64::from(typed);
    coverage.generic += i64::from(measure.connected && !typed);
    coverage.disconnected += i64::from(!measure.connected);
    coverage.candidates += i64::from(asserts);
    coverage.provenance += i64::from(asserts && supported);
    coverage.unregistered += measure.unregistered.len() as i64;
    match () {
        () if !measure.unregistered.is_empty() => 0,
        () if asserts && !supported => 1,
        () if measure.connected && !typed => 2,
        () if !measure.connected => 3,
        () => 4,
    }
}

/// Whether the page chooses an instance of the registries. The vault has none beside the public one (`search::open`).
pub fn lacks_definitions(header: &Map<String, Value>, public: &str) -> bool {
    header.get("registry_scope").is_some_and(|scope| !scope.is_null() && scope.as_str() != Some(public))
}

/// `lifecycle_statuses.Basis.classify` for a page whose own registries are not there: the shipped one alone decides, and
/// Python answers a status that it does not have with an error.
fn canonical<'a>(admitted: &'a Admitted, page: &Page) -> Result<&'a str, Reason> {
    let status = page.front.get("status").and_then(Value::as_str).filter(|status| !status.trim_matches(fold::is_space).is_empty());
    match status {
        None => Ok(&admitted.part.rules.live),
        Some(status) => admitted.part.canonical.get(&registry_token(status)?).map(String::as_str).ok_or(Reason::PageUnported),
    }
}

/// `Path.stem`.
fn stem(path: &str) -> &str {
    let name = path.rsplit('/').next().unwrap_or(path);
    name.rfind('.').filter(|at| *at > 0).map_or(name, |at| &name[..at])
}
