//! The owner's audit of the vault (`commands.op_audit`), for the categories whose checks stand below.
//!
//! Python is the oracle. The checks read the store in one window, the files of the vault from its root, and the
//! worker's own constants in the frame's `state.audit`. Each group of checks has one file; this one joins their
//! findings in the order in which `audit.audit` runs its stages.

pub(crate) mod contradictions;
pub(crate) mod corpus;
pub(crate) mod dates;
pub(crate) mod dump;
pub(crate) mod fields;
pub(crate) mod finding;
mod header;
mod indexes;
pub(crate) mod links;
mod outcomes;
mod pages;
mod recurring;

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::sync::Arc;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request};
use crate::read::{self, Reader};
use crate::resident::Resident;
use crate::review::page::{self, Loader, Walk};
use crate::review::request::{admit_vault, served, DOORS};
use crate::search;
use crate::silence::Silence;
use crate::store::{Window, STORE_FILE};

use corpus::{Asks, Corpus};
use finding::{Finding, Outcome};

/// The `audit` part of a request's `state`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    pub common: Common,
    /// The part of each group of checks. A frame carries those that its call needs.
    #[serde(default)]
    pub dates: Option<dates::State>,
    #[serde(default)]
    indexes: Option<indexes::State>,
    #[serde(default)]
    contradictions: Option<contradictions::State>,
    #[serde(default)]
    pub links: Option<links::Rules>,
    #[serde(default)]
    fields: Option<fields::State>,
    #[serde(default)]
    outcomes: Option<outcomes::State>,
    #[serde(default)]
    pages: Option<pages::State>,
    #[serde(default)]
    recurring: Option<recurring::State>,
}

/// What every group of checks reads.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Common {
    /// The worker's day, as `op_audit` takes it.
    pub today: String,
    walk: Walk,
    corpus: corpus::Rules,
    /// Whether the call has a time budget, with which Python's report says what it completed.
    budgeted: bool,
    /// `DEFAULT_LEGACY_SAMPLE_LIMIT` and `MAX_LEGACY_SAMPLE_LIMIT`.
    samples: i64,
    most_samples: i64,
    /// `_LEGACY_BACKLOG_CODE`.
    backlog: String,
    /// The categories that `_actionable_finding_sort_key` puts before the others, the last of them behind its peers.
    leading: Vec<String>,
}

/// One stage of `audit.audit`: its categories, and whether its coverage enters the metadata before its own fields.
struct Stage {
    names: &'static [&'static str],
    covered_first: bool,
}

const fn stage(names: &'static [&'static str]) -> Stage {
    Stage { names, covered_first: false }
}

/// The stages in the order in which `audit.audit` runs them.
const STAGES: [Stage; 53] = [
    stage(&["artifact_role_promotion", "transient_state_review"]),
    stage(&["broken_wikilink", "forward_reference"]),
    stage(&["orphan_entity"]),
    stage(&["uncompiled_episode"]),
    stage(&["unresolved_source_citation"]),
    stage(&["index_drift"]),
    stage(&["tag_inconsistency"]),
    stage(&["frontmatter_compliance"]),
    stage(&["entity_type_unregistered"]),
    stage(&["relationship_role_unmapped"]),
    stage(&["unregistered_project_key"]),
    stage(&["project_binding"]),
    stage(&["embedding_drift"]),
    stage(&["graph_drift"]),
    stage(&["reference_identity"]),
    stage(&["relevance_pairs_pending"]),
    stage(&["unfinished_experiments"]),
    stage(&["prediction_window"]),
    stage(&["question_aging"]),
    stage(&["unreflected_outcomes"]),
    stage(&["recurring_outcomes"]),
    stage(&["unreflected_observations"]),
    stage(&["supersession_integrity"]),
    stage(&[contradictions::CATEGORY]),
    stage(&["entity_facet_unaddressed"]),
    stage(&["note_cohesion"]),
    stage(&["ownership_review"]),
    stage(&["name_drift"]),
    stage(&["owner_relation_missing"]),
    stage(&["entity_recurrence"]),
    stage(&["collection_candidate"]),
    stage(&["relation_registry"]),
    stage(&["relation_debt"]),
    stage(&["relationship_orphan"]),
    stage(&["relation_generic_share"]),
    stage(&["missing_sources"]),
    stage(&["derivation_double_counting"]),
    stage(&["governance_receipts"]),
    stage(&["bridge_review"]),
    stage(&["duplicated_sidecar"]),
    stage(&["semantic_recall_isolation"]),
    stage(&["path_variants"]),
    stage(&["outside_name_advice"]),
    stage(&["owner_identity"]),
    Stage { names: &["skill_findings"], covered_first: true },
    stage(&["duplicate_content", "duplicate_source_url"]),
    stage(&["collection_view_corrections"]),
    stage(&["collection_import_gaps"]),
    stage(&[indexes::HELD]),
    stage(&["original_fixity"]),
    stage(&["source_pointer_drift"]),
    stage(&["source_identity_conflict"]),
    stage(&["source_correction_unanswered"]),
];

type Serves = fn(&str) -> bool;
type Check = fn(&Corpus, &State, &BTreeSet<String>) -> Result<Vec<(&'static str, Outcome)>, Reason>;

/// Each group of checks that reads no vector: whether it answers a category, and its answer to those of a
/// call.
const GROUPS: [(Serves, Check); 7] = [
    (dates::serves, dates::check),
    (indexes::serves, indexes::check),
    (links::serves, links::check),
    (fields::serves, fields::check),
    (outcomes::serves, outcomes::check),
    (pages::serves, pages::check),
    (recurring::serves, recurring::check),
];

pub struct Admitted {
    read: read::State,
    state: State,
    /// What the graph and the vectors are read by. None for a call that reads neither.
    search: Option<search::State>,
    wanted: BTreeSet<String>,
    full: bool,
    samples: i64,
}

/// The decisions that read no store: who asks, for which categories, and in which form.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let sent = sent(request)?;
    let args = request.args.as_object().ok_or(Reason::ArgsUnported)?;
    if args.keys().any(|key| !["categories", "detail", "legacy_sample_limit"].contains(&key.as_str())) {
        return Err(Reason::ArgsUnported);
    }
    let wanted = args.get("categories").and_then(Value::as_array).ok_or(Reason::ArgsUnported)?.iter();
    let wanted: BTreeSet<String> =
        wanted.map(|name| name.as_str().map(str::to_owned)).collect::<Option<_>>().ok_or(Reason::ArgsUnported)?;
    if wanted.is_empty() {
        return Err(Reason::ArgsUnported);
    }
    let full = match args.get("detail") {
        None => false,
        Some(Value::String(detail)) if detail == "actionable" => false,
        Some(Value::String(detail)) if detail == "full" => true,
        Some(_) => return Err(Reason::ArgsUnported),
    };
    let samples = match args.get("legacy_sample_limit") {
        None => sent.1.common.samples,
        Some(limit) => limit.as_i64().ok_or(Reason::ArgsUnported)?,
    };
    if !(0..=sent.1.common.most_samples).contains(&samples) {
        return Err(Reason::ArgsUnported);
    }
    let admitted = Admitted { full, samples, ..Admitted::of(request, sent, wanted)? };
    // The day turned while the worker made the frame, and the sweep counts the uses of a page to that day.
    let turned = admitted.search.as_ref().is_some_and(|search| search.today != admitted.state.common.today);
    if turned && admitted.wanted.contains(contradictions::CATEGORY) { Err(Reason::BadFrame) } else { Ok(admitted) }
}

/// Who asks, and what the worker sent for the checks.
pub fn sent(request: &Request) -> Result<(read::State, State), Reason> {
    let read = read::admit_owner(request, &DOORS)?;
    let state = request.state.get("audit").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    admit_vault(&read)?;
    Ok((read, state))
}

impl Admitted {
    /// The decisions on the checks themselves, for the audit's own report and for a review of what they find.
    pub fn of(request: &Request, (read, mut state): (read::State, State), wanted: BTreeSet<String>) -> Result<Admitted, Reason> {
        let served = |name: &String| {
            let grouped = GROUPS.iter().any(|(serves, _)| serves(name)) || name == contradictions::CATEGORY;
            grouped && STAGES.iter().any(|stage| stage.names.contains(&name.as_str()))
        };
        if !wanted.iter().all(served) {
            return Err(Reason::ArgsUnported);
        }
        if pages::searches(&wanted) {
            pages::admit(state.pages.as_mut(), &read.vault, request.state.get("search").is_some())?;
        }
        if wanted.iter().any(|name| outcomes::serves(name) || recurring::rests_on_records(name)) {
            outcomes::admit(request, &state, &wanted)?;
        }
        let swept = wanted.contains(contradictions::CATEGORY);
        let search = match swept || fields::searches(&wanted) || pages::searches(&wanted) {
            true => Some(search::open(request, &DOORS)?.1),
            false => None,
        };
        if swept {
            state.contradictions.as_ref().ok_or(Reason::BadFrame)?.admit()?;
        }
        let samples = state.common.samples;
        Ok(Admitted { read, state, search, wanted, full: false, samples })
    }

    /// The day by which the checks count.
    pub fn today(&self) -> &str {
        &self.state.common.today
    }
}

pub fn serve(
    request: &Request, admitted: &Admitted, window: &mut Window, resident: &Arc<Resident>,
) -> Result<Reply, Reason> {
    run(request, admitted, window, resident, |corpus, mut report| {
        let records = records(corpus, &report.rests(corpus))?;
        report.hear(corpus);
        Ok((report.public(admitted)?, records))
    })
}

/// Runs the checks in one window. `told` makes the answer of what they found while the store is still open.
pub fn run(
    request: &Request, admitted: &Admitted, window: &mut Window, resident: &Arc<Resident>,
    told: impl FnOnce(&Corpus, Report) -> Result<(J, Vec<Record>), Reason>,
) -> Result<Reply, Reason> {
    let (read, state) = (&admitted.read, &admitted.state);
    let control = window.control();
    read::custody_known(window, read, &control)?;
    pages::open(window, read, &admitted.wanted, &control)?;
    let swept = state.contradictions.as_ref().filter(|_| admitted.wanted.contains(contradictions::CATEGORY));
    let swept = swept.zip(admitted.search.as_ref());
    if let Some((rules, search)) = swept {
        rules.open(window, search)?;
    }
    // The catalogue of the owner's marks opens before the store, so that no page is older than its row there.
    let catalogue = state.fields.as_ref().and_then(|fields| fields::catalogue(fields, &admitted.wanted)).map(Path::new);
    for name in links::sidecars(state, &admitted.wanted).into_iter().chain(catalogue) {
        if !window.granted(name) {
            return Err(Reason::IndexMissing);
        }
        window.read(name)?;
    }
    window.read(Path::new(STORE_FILE))?;
    for name in state.indexes.iter().flat_map(|indexes| indexes::files(indexes, &admitted.wanted)) {
        if window.granted(Path::new(name)) {
            window.read(Path::new(name))?;
        }
    }
    let window: &Window = window;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state: read };
    let loader = Loader::new(&reader, &control)?;
    let asks = Asks {
        names: admitted.wanted.iter().any(|name| links::serves(name) || outcomes::links(name) || recurring::links(name)),
        faults: admitted.wanted.iter().all(|name| fields::serves(name)),
    };
    let corpus = Corpus::new(&loader, &state.common, window, admitted.search.as_ref(), asks)?;
    let mut found = BTreeMap::new();
    for (serves, check) in GROUPS {
        if admitted.wanted.iter().any(|name| serves(name)) {
            found.extend(check(&corpus, state, &admitted.wanted)?);
        }
    }
    if let Some((rules, search)) = swept {
        search::whole(&reader, search)?;
        let vectors = rules.vectors(request, window, search, resident, &control)?;
        let pages = search.pages(&reader);
        let lanes = contradictions::Lanes { search, pages: &pages, vectors };
        found.insert(contradictions::CATEGORY, contradictions::check(&corpus, rules, &lanes)?);
    }
    let mut report = Report::default();
    for stage in &STAGES {
        let names: Vec<&'static str> = stage.names.iter().copied().filter(|name| admitted.wanted.contains(*name)).collect();
        if names.is_empty() {
            continue;
        }
        control.stop_reason().map_or(Ok(()), Err)?;
        let outcome = names.iter().find_map(|name| found.remove(name)).ok_or(Reason::ArgsUnported)?;
        report.join(stage, &names, outcome);
    }
    if state.common.budgeted {
        report.budgeted(&admitted.wanted);
    }
    let (reply, records) = told(&corpus, report)?;
    control.stop_reason().map_or(Ok(()), Err)?;
    // A rule that came while the checks read can hide one of their pages, or bar a write to it.
    if let Some(dates) = state.dates.as_ref().filter(|_| admitted.wanted.iter().any(|name| dates::serves(name))) {
        dates::inert(dates)?;
    }
    if let Some(fields) = state.fields.as_ref() {
        fields::inert(fields, &admitted.wanted)?;
    }
    if let Some(pages) = state.pages.as_ref().filter(|_| admitted.wanted.iter().any(|name| pages::serves(name))) {
        pages::inert(pages, &admitted.wanted)?;
    }
    if let Some((rules, _)) = swept {
        rules.inert()?;
    }
    outcomes::stands(state)?;
    recurring::inert(state)?;
    read::governance_inert(&read.vault)?;
    Ok(served(request, reply, records, window.commit_seq))
}

/// One record for each of these pages. A file that is no stored page has no revision.
fn records(corpus: &Corpus, pages: &BTreeSet<String>) -> Result<Vec<Record>, Reason> {
    let mut revision = corpus
        .reader
        .conn
        .prepare_cached("SELECT revision FROM store_pages WHERE path = ?")
        .map_err(corpus.reader.fail(Reason::StoreError))?;
    let mut records = Vec::with_capacity(pages.len());
    for path in pages {
        let stored: Option<i64> =
            revision.query_row([path], |row| row.get(0)).optional().map_err(corpus.reader.fail(Reason::StoreError))?;
        records.push(page::record(path, stored.unwrap_or_default()));
    }
    Ok(records)
}

/// `AuditReport`, as the stages fill it.
#[derive(Default)]
pub struct Report {
    pub findings: Vec<Finding>,
    metadata: Vec<(String, J)>,
    completed: Vec<&'static str>,
}

impl Report {
    /// Every page that a finding names or was decided by, the replaced ones among them.
    pub fn rests(&self, corpus: &Corpus) -> BTreeSet<String> {
        let named = self.findings.iter().flat_map(|finding| {
            [&finding.path].into_iter().chain(&finding.paths).chain(&finding.decided_by)
        });
        // The receipts are named by their place on the machine: they are the owner's evidence, and no page.
        let folder = |path: &&String| path.is_empty() || path.starts_with('/') || path.ends_with('/');
        let counted = corpus.counted.borrow();
        named.chain(counted.iter()).filter(|path| !folder(path)).cloned().collect()
    }

    /// Leaves out what rests on a replaced Source (`_without_replaced_sources`).
    pub fn hear(&mut self, corpus: &Corpus) {
        self.findings.retain_mut(|finding| speaks(finding, &corpus.loader.silence));
    }

    fn coverage(&mut self) -> &mut Vec<(String, J)> {
        let at = self.metadata.iter().position(|(name, _)| name == "coverage").unwrap_or_else(|| {
            self.metadata.push(("coverage".to_owned(), J::Obj(Vec::new())));
            self.metadata.len() - 1
        });
        match &mut self.metadata[at].1 {
            J::Obj(coverage) => coverage,
            _ => unreachable!("the coverage is made here as an object"),
        }
    }

    fn join(&mut self, stage: &Stage, names: &[&'static str], outcome: Outcome) {
        self.findings.extend(outcome.findings);
        let mut own = outcome.metadata;
        let mut add = |report: &mut Report| {
            report.metadata.extend(own.drain(..).map(|(name, value)| (name.to_owned(), value)));
        };
        if !stage.covered_first {
            add(self);
        }
        let mut names = names.to_vec();
        names.sort_unstable();
        for name in names {
            let told = outcome.coverage.iter().find(|(covered, _)| *covered == name).map(|(_, coverage)| coverage);
            let status = told.map(|told| told.get("status").unwrap_or(told));
            if status.is_none_or(|status| *status == J::str("complete")) {
                self.completed.push(name);
            }
        }
        if !outcome.coverage.is_empty() {
            self.coverage().extend(outcome.coverage.into_iter().map(|(name, value)| (name.to_owned(), value)));
        }
        add(self);
    }

    /// What `audit.audit` adds to the coverage of a call with a time budget that nothing cut.
    fn budgeted(&mut self, wanted: &BTreeSet<String>) {
        let whole = wanted.iter().all(|name| self.completed.contains(&name.as_str()));
        let completed = J::Arr(self.completed.iter().copied().map(J::str).collect());
        let wanted = J::Arr(wanted.iter().map(J::str).collect());
        self.coverage().extend([
            ("corpus_complete".to_owned(), J::Bool(true)),
            ("completed_categories".to_owned(), completed),
            ("requested_categories".to_owned(), wanted),
            ("complete".to_owned(), J::Bool(whole)),
        ]);
    }

    /// `AuditReport.as_public_dict`.
    fn public(self, admitted: &Admitted) -> Result<J, Reason> {
        let common = &admitted.state.common;
        let coverage = self.metadata.iter().find(|(name, _)| name == "coverage").map(|(_, coverage)| coverage.clone());
        let complete = coverage.as_ref().and_then(|coverage| coverage.get("complete")) != Some(&J::Bool(false));
        let mut summary: Vec<(String, J)> = Vec::new();
        for finding in &self.findings {
            match summary.iter_mut().find(|(name, _)| name == finding.category) {
                Some((_, J::Int(count))) => *count += 1,
                _ => summary.push((finding.category.to_owned(), J::Int(1))),
            }
        }
        // No check here gives a finding of the legacy backlog, whose samples Python groups.
        let backlog = |finding: &Finding| {
            finding.told("code") == Some(&J::str(common.backlog.as_str()))
                && finding.told("grandfathered") == Some(&J::Bool(true))
        };
        if self.findings.iter().any(backlog) {
            return Err(Reason::PageUnported);
        }
        let _ = admitted.samples;
        let partial = if complete { &[][..] } else { &["observation_complete", "legacy_backlog_complete"] };
        let mut presentation = vec![("grouped_legacy_backlog", J::Bool(false))];
        if !admitted.full {
            presentation.push(("actionable_count", J::Int(self.findings.len() as i64)));
        }
        presentation.push(("upstream_findings_complete", J::Bool(complete)));
        presentation.extend(partial.iter().map(|name| (*name, J::Bool(false))));
        presentation.push(("upstream_omitted_count", J::Int(0)));
        let presentation = ("presentation", J::obj(presentation));

        let mut findings = self.findings;
        if !admitted.full {
            findings.sort_by_cached_key(|finding| common.order(finding));
        }
        let findings = ("findings", J::Arr(findings.iter().map(Finding::to_json).collect()));
        let summary = ("summary", J::Obj(summary));
        let mut told = Vec::new();
        if !self.metadata.is_empty() {
            told.push(("metadata", J::Obj(self.metadata)));
        }
        told.extend(coverage.map(|coverage| ("meta", J::obj([("coverage", coverage)]))));
        Ok(J::obj(if admitted.full {
            let mut fields = vec![findings, summary];
            fields.extend(told);
            fields.extend([("detail", J::str("full")), presentation]);
            fields
        } else {
            let mut fields = vec![("detail", J::str("actionable")), findings, summary, presentation];
            fields.extend(told);
            fields
        }))
    }
}

/// Python's truth of a value.
pub(crate) fn holds(value: &J) -> bool {
    match value {
        J::Null => false,
        J::Bool(value) => *value,
        J::Int(value) => *value != 0,
        J::Big(_) => true,
        J::Float(value) => *value != 0.0,
        J::Str(text) => !text.is_empty(),
        J::Arr(items) => !items.is_empty(),
        J::Obj(entries) => !entries.is_empty(),
    }
}

impl Common {
    /// `_actionable_finding_sort_key`.
    fn order(&self, finding: &Finding) -> (u8, u8, &'static str, String, String, String) {
        let current = match finding.told("activation") {
            None | Some(J::Null) => true,
            Some(J::Str(activation)) => activation == "current",
            Some(_) => false,
        };
        let grandfathered = finding.told("grandfathered") == Some(&J::Bool(true));
        let leads = self.leading.iter().position(|name| name == finding.category);
        let priority = match leads {
            _ if current && !grandfathered && finding.severity == "error" => 0,
            Some(_) => 1,
            None => 2,
        };
        let behind = leads.is_some_and(|at| at + 1 == self.leading.len());
        let code = match finding.told("code") {
            Some(J::Str(code)) => code.clone(),
            _ => String::new(),
        };
        let key = finding.told("finding_key").filter(|key| holds(key)).map_or_else(|| "{}".to_owned(), J::canonical);
        (priority, behind.into(), finding.category, code, finding.path.clone(), key)
    }
}

/// `_without_replaced_sources` for one finding: whether it stays, less the replaced pages that it lists.
fn speaks(finding: &mut Finding, replaced: &Silence) -> bool {
    let before = finding.paths.len();
    let covered = replaced.covers(&finding.path);
    finding.paths.retain(|path| !replaced.covers(path));
    if covered || (finding.paths.len() != before && finding.paths.len() < 2) {
        return false;
    }
    let mut left_out = Vec::new();
    if let Some(meta) = finding.meta.take() {
        match without(meta, replaced, &mut left_out) {
            Some(meta) => finding.meta = Some(meta),
            None => return false,
        }
    }
    !left_out.iter().any(|path| finding.detail.contains(path.as_str()))
}

/// `_meta_without`: the value less the list entries that name a replaced page. None for a value that rests on one.
fn without(value: J, replaced: &Silence, left_out: &mut Vec<String>) -> Option<J> {
    match value {
        J::Str(text) if text.ends_with(".md") && replaced.covers(&text) => {
            left_out.push(text);
            None
        }
        J::Obj(fields) => {
            // Each field is read, for a page that one names must not stay in the words of the finding.
            let fields: Vec<_> =
                fields.into_iter().map(|(name, item)| without(item, replaced, left_out).map(|item| (name, item))).collect();
            fields.into_iter().collect::<Option<_>>().map(J::Obj)
        }
        J::Arr(items) => {
            let none = items.is_empty();
            let kept: Vec<J> = items.into_iter().filter_map(|item| without(item, replaced, left_out)).collect();
            (none || !kept.is_empty()).then_some(J::Arr(kept))
        }
        other => Some(other),
    }
}
