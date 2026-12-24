//! Pages whose conclusions can contradict each other (`audit._check_corpus_contradictions`): first the pairs that an
//! author joined by a relation that opposes them, then the pairs whose vectors lie close, but not as close as copies.

mod asserted;
mod queue;
mod sweep;

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::path::Path;
use std::sync::Arc;

use serde::Deserialize;

use crate::fold;
use crate::protocol::{Reason, Request};
use crate::read;
use crate::resident::Resident;
use crate::search::{self, pages::Pages};
use crate::store::{Control, Window, STORE_FILE};
use crate::yaml::Y;

use super::corpus::{Corpus, Page};
use super::finding::Outcome;

use sweep::Vectors;

pub const CATEGORY: &str = "corpus_contradictions";

/// The `contradictions` part of `state.audit`, as `read_engine_audit_contradictions_state` builds it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// `sensing.enabled()`: Python then adds labels from its ledger and queues work, which is a write.
    sensing: bool,
    /// The access file, as one that may bar a page when it makes any page read-only.
    access: read::Access,
    /// The page types that rank as compiled material, folded.
    compiled: HashSet<String>,
    /// The names of the pages that only lead to others.
    hubs: Vec<String>,
    statuses: Statuses,
    opposing: asserted::Opposing,
    /// None where Python sweeps nothing.
    sweep: Option<sweep::Rules>,
    /// `audit._asserted_fix()`, whose call is spelled for the caller's surface.
    asserted_fix: String,
    /// The path of the finding about the pairs that are not shown.
    vault: String,
}

/// Whether a page of a status still holds what it concluded (`Classification.recurrence_evidence`); None where no
/// registry can say.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Statuses {
    known: HashMap<String, Option<bool>>,
    unregistered: Option<bool>,
}

/// The pages that can contradict each other, by path.
pub struct Eligible<'a> {
    pages: BTreeMap<&'a str, &'a Page>,
}

impl<'a> Eligible<'a> {
    fn page(&self, path: &str) -> Option<&'a Page> {
        self.pages.get(path).copied()
    }
}

/// What the check reads beside the corpus. `vectors` is None where no vector exists.
pub struct Lanes<'a> {
    pub search: &'a search::State,
    pub pages: &'a Pages<'a>,
    pub vectors: Option<Vectors<'a>>,
}

pub fn check(corpus: &Corpus, state: &State, lanes: &Lanes) -> Result<Outcome, Reason> {
    let authored = asserted::pairs(corpus.reader, lanes, &state.opposing)?;
    let sweep = state.sweep.as_ref().zip(lanes.vectors.as_ref());
    if authored.is_empty() && sweep.is_none() {
        return Ok(Outcome::default());
    }
    let mut eligible = Eligible { pages: BTreeMap::new() };
    for page in corpus.pages()? {
        if state.admits(page, &corpus.reader.state.vault)? {
            eligible.pages.insert(&page.path, page);
        }
    }
    let authored: BTreeSet<(String, String)> =
        authored.into_iter().filter(|(one, other)| eligible.page(one).is_some() && eligible.page(other).is_some()).collect();
    let mut findings = queue::asserted(&authored, &eligible, &state.asserted_fix)?;
    if let Some((rules, vectors)) = sweep.filter(|_| eligible.pages.len() > 1) {
        let near = sweep::pairs(vectors, rules, &eligible, &authored, corpus.control)?;
        findings.extend(queue::proximity(near, rules, &eligible, &corpus.reader.state.vault.managed_prefix, &state.vault)?);
    }
    Ok(Outcome { findings, ..Outcome::default() })
}

impl State {
    /// The decisions that read no store. `today` is the day of the audit, by which the use of a page is counted.
    pub fn admit(&self, today: &str, search: &search::State) -> Result<(), Reason> {
        if self.sensing {
            return Err(Reason::Surface);
        }
        // The day turned while the worker made the frame.
        if today != search.today {
            return Err(Reason::BadFrame);
        }
        self.inert()
    }

    /// The access file still bars no write.
    pub fn inert(&self) -> Result<(), Reason> {
        self.access.inert()
    }

    /// Opens the vectors. They come before the store, whose log then names every page that changed after them.
    pub fn open(&self, window: &mut Window, search: &search::State) -> Result<(), Reason> {
        if self.sweep.is_some() {
            let name = Path::new(&search.vectors.as_ref().ok_or(Reason::VectorLane)?.sidecar.file);
            if !window.granted(name) {
                return Err(Reason::VectorLane);
            }
            window.read(name)?;
        }
        Ok(())
    }

    /// The rows of the vectors, or None where Python sweeps nothing: no sweep, or a sidecar without a row.
    pub fn vectors<'a>(
        &self, request: &Request, window: &'a Window, search: &search::State, resident: &Arc<Resident>, control: &Control,
    ) -> Result<Option<Vectors<'a>>, Reason> {
        if self.sweep.is_none() {
            return Ok(None);
        }
        let sidecar = &search.vectors.as_ref().ok_or(Reason::VectorLane)?.sidecar;
        let name = Path::new(&sidecar.file);
        let conn = window.opened(name)?;
        let fail = |_| control.refusal(Reason::StoreError);
        if !conn.query_row("SELECT EXISTS(SELECT 1 FROM chunks)", [], |row| row.get::<_, bool>(0)).map_err(fail)? {
            return Ok(None);
        }
        let width = sidecar.width(conn)?;
        let withheld = sidecar.withheld(window.opened(Path::new(STORE_FILE))?, conn, control)?;
        Ok(Some(Vectors { conn, matrix: resident.pages(conn, &request.store, name, width, control)?, withheld }))
    }

    /// `audit._is_active_compiled_rw`. A read-only folder of the vault's own refuses the call before (`access`).
    fn admits(&self, page: &Page, vault: &read::Vault) -> Result<bool, Reason> {
        let folded = |text: &str| fold::casefold(text).ok_or(Reason::PageUnported);
        let kind = match page.front.get("type") {
            None | Some(Y::Null | Y::Bool(_) | Y::Seq(_) | Y::Map(_)) => return Ok(false),
            Some(Y::Str(kind)) => folded(kind.trim_matches(fold::is_space))?,
            Some(_) => return Err(Reason::PageUnported),
        };
        let name = page.path.rsplit('/').next().unwrap_or(&page.path);
        if !self.compiled.contains(&kind) || self.hubs.iter().any(|hub| hub == name) || !self.holds(&page.front)? {
            return Ok(false);
        }
        let below = page.path.strip_prefix(&vault.managed_prefix).unwrap_or(&page.path);
        let top = below.split('/').next().unwrap_or(below);
        let area = folded(top)?;
        for kept in &vault.append_only {
            if folded(kept)? == area {
                return Ok(false);
            }
        }
        Ok(true)
    }

    /// `lifecycle_statuses.Basis.classify`: a page without a status in words is a live one.
    fn holds(&self, front: &Y) -> Result<bool, Reason> {
        let Some(Y::Str(status)) = front.get("status") else { return Ok(true) };
        let status = status.trim_matches(fold::is_space);
        if status.is_empty() {
            return Ok(true);
        }
        let folded = fold::casefold(status).ok_or(Reason::PageUnported)?;
        let parts = folded.split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit()));
        let token = parts.filter(|part| !part.is_empty()).collect::<Vec<_>>().join("-");
        let known = self.statuses.known.get(&token).unwrap_or(&self.statuses.unregistered);
        known.ok_or(Reason::RegistrySkew)
    }
}
