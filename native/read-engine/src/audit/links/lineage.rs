//! Which page replaced which, and which page rests on which: broken and forked chains of supersession, compiled pages
//! without a source, and sources that rest on one another (`audit._check_supersession_integrity`,
//! `audit._check_missing_sources`, `audit._check_derivation_double_counting`).

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};

use crate::audit::corpus::{self, Corpus, Entry, Page};
use crate::audit::finding::{Finding, Outcome};
use crate::calendar::{self, Day};
use crate::fold;
use crate::json::J;
use crate::loose::key_of;
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::recall;
use crate::search::rank::registry_token;
use crate::sha256;
use crate::yaml::Y;

use super::citations::{text_of, truthy};
use super::orphans::front_targets;
use super::resolver::{Named, Resolver};
use super::{selects, Rules};

/// The two fields that link the versions of a page, in the order of `audit._SUPERSESSION_POINTERS`.
const NEWER: &str = "superseded_by";
const OLDER: &str = "supersedes";

/// `epistemic_graph.linked_page`: the managed page that a link reaches. `met` gets the pages of a name that several have.
fn linked(corpus: &Corpus, resolver: &Resolver, target: &str, met: &mut Vec<String>) -> Result<Option<String>, Reason> {
    if target.is_empty() || target.ends_with('/') {
        return Ok(None);
    }
    let path = match resolver.target(target)? {
        Named::Nothing => return Ok(None),
        Named::Several(pages) => {
            met.extend(pages);
            return Ok(None);
        }
        Named::One(path) => path,
    };
    let mut path = key_of(&path).to_owned();
    if path.contains('/') && !path.starts_with(corpus.prefix()) {
        path.insert_str(0, corpus.prefix());
    }
    if !ends_in_md(&path) {
        path.push_str(".md");
    }
    Ok(if corpus.managed(&path).is_some() { Some(path) } else { None })
}

fn ends_in_md(path: &str) -> bool {
    path.len() >= 3 && path.as_bytes()[path.len() - 3..].eq_ignore_ascii_case(b".md")
}

fn unread(corpus: &Corpus, page: &Page) -> Result<(), Reason> {
    if corpus.single_ends(&page.path)? { Ok(()) } else { Err(Reason::PageUnported) }
}

/// Whether the owner may write the page (`access.access_tier`). A vault with a read-only list goes back to Python.
fn writable(corpus: &Corpus, rules: &Rules, page: &Page) -> Result<bool, Reason> {
    if !rules.writable {
        return Err(Reason::Governance);
    }
    Ok(!corpus.append_only(&page.path)?)
}

// --- Supersession ----------------------------------------------------------------------------

pub fn supersession(corpus: &Corpus, rules: &Rules) -> Result<Outcome, Reason> {
    Chains { corpus, rules, resolver: Resolver::of_vault(corpus)?, known: known(corpus)? }.check()
}

/// Each page of the managed root by its path, with and without its ending.
fn known<'c>(corpus: &'c Corpus) -> Result<HashSet<&'c str>, Reason> {
    let pages = corpus.pages()?.iter();
    Ok(pages.flat_map(|page| [page.path.as_str(), key_of(&page.path)]).collect())
}

struct Chains<'a> {
    corpus: &'a Corpus<'a>,
    rules: &'a Rules,
    resolver: Resolver<'a>,
    known: HashSet<&'a str>,
}

impl Chains<'_> {
    fn check(&self) -> Result<Outcome, Reason> {
        let mut findings = Vec::new();
        let mut scope: HashMap<&str, &Page> = HashMap::new();
        // The older page and the newer one.
        let mut edges: Vec<(String, String)> = Vec::new();
        for page in self.corpus.pages()? {
            self.corpus.live()?;
            if matches!(corpus::leaf(&page.path), "index.md" | "log.md") || !writable(self.corpus, self.rules, page)? {
                continue;
            }
            scope.insert(&page.path, page);
            for pointer in [NEWER, OLDER] {
                for raw in pointed(&page.front, pointer)? {
                    unread(self.corpus, page)?;
                    let target = page_part(&raw);
                    let mut met = Vec::new();
                    match self.resolve(target, &mut met)? {
                        None => findings.push(dangling(page, pointer, target, met)?),
                        Some(named) if named == page.path => {}
                        Some(named) if pointer == NEWER => edges.push((page.path.clone(), named)),
                        Some(named) => edges.push((named, page.path.clone())),
                    }
                }
            }
        }
        findings.extend(self.forked(&scope, &edges)?);
        findings.sort_by(|left, right| (&left.path, partition(left)).cmp(&(&right.path, partition(right))));
        Ok(Outcome { findings, ..Outcome::default() })
    }

    fn resolve(&self, target: &str, met: &mut Vec<String>) -> Result<Option<String>, Reason> {
        if target.is_empty() {
            return Ok(None);
        }
        let prefix = self.corpus.prefix();
        let prefixed = if target.starts_with(prefix) { target.to_owned() } else { format!("{prefix}{target}") };
        if prefix.is_empty() && target.starts_with('.') {
            // A vault without a managed folder does not manage a dot name, and Python joins such a path in its own way.
            return Err(Reason::NameUnresolved);
        }
        let candidates = [target.to_owned(), format!("{target}.md"), prefixed.clone(), format!("{prefixed}.md")];
        let named = |path: &String| if path.ends_with(".md") { path.clone() } else { format!("{path}.md") };
        if let Some(path) = candidates.iter().find(|path| self.known.contains(path.as_str())) {
            return Ok(Some(named(path)));
        }
        if let Some(path) = linked(self.corpus, &self.resolver, target, met)? {
            return Ok(Some(path));
        }
        // Python then believes the disk, where a folder is an answer too.
        if target.starts_with('/') {
            return Err(Reason::NameUnresolved);
        }
        for path in &candidates {
            if self.corpus.entry(path)? != Entry::Nothing {
                return Ok(Some(named(path)));
            }
        }
        Ok(None)
    }

    /// `audit._multi_headed_chain_findings`: each chain that ends in several pages.
    fn forked(&self, scope: &HashMap<&str, &Page>, edges: &[(String, String)]) -> Result<Vec<Finding>, Reason> {
        let mut near: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
        for (older, newer) in edges {
            near.entry(older).or_default().push(newer);
            near.entry(newer).or_default().push(older);
        }
        let superseded: HashSet<&str> = edges.iter().map(|(older, _)| older.as_str()).collect();
        let (mut seen, mut findings) = (HashSet::new(), Vec::new());
        for start in near.keys() {
            let (mut open, mut joined) = (vec![*start], BTreeSet::new());
            while let Some(page) = open.pop() {
                if seen.insert(page) {
                    joined.insert(page.to_owned());
                    open.extend(&near[page]);
                }
            }
            let (replaced, members): (Vec<String>, Vec<String>) =
                joined.into_iter().partition(|page| self.corpus.loader.silence.covers(page));
            let heads: Vec<&str> = members.iter().map(String::as_str).filter(|page| !superseded.contains(page)).collect();
            if heads.len() < 2 {
                continue;
            }
            let page = scope.get(members[0].as_str());
            if let Some(page) = page {
                unread(self.corpus, page)?;
            }
            let texts = |paths: &[&str]| J::Arr(paths.iter().map(|path| J::str(*path)).collect());
            findings.push(Finding {
                category: "supersession_integrity",
                severity: "warn",
                path: members[0].clone(),
                detail: format!(
                    "This supersession chain has {} current heads ({}). A chain is meant to have exactly one current answer, \
                     so every reader and every consumer of it is silently picking between them.",
                    heads.len(),
                    heads.join(", ")
                ),
                proposed_fix: Some(
                    "Surfaced for REVIEW only — nothing is merged, re-pointed, or archived. Decide which head is current and \
                     supersede or archive the other, or split the chain if the two are genuinely about different things."
                        .to_owned(),
                ),
                meta: Some(J::obj([
                    ("signal_version", J::Str(page.map_or_else(String::new, |page| page.signal_version()))),
                    ("review_partition", J::Str(short(&format!("multi_head\0{}", heads.join("\0"))))),
                    ("defect", J::str("multi_headed_chain")),
                    ("heads", texts(&heads)),
                    ("members", texts(&members.iter().map(String::as_str).collect::<Vec<_>>())),
                    ("due_since", J::Str(page.map_or(Ok(START.to_owned()), |page| since(page))?)),
                ])),
                paths: members,
                decided_by: replaced,
            });
        }
        Ok(findings)
    }
}

fn partition(finding: &Finding) -> String {
    match finding.meta.as_ref().and_then(|meta| meta.get("review_partition")) {
        Some(J::Str(partition)) => partition.clone(),
        _ => String::new(),
    }
}

/// `ParsedPage.superseded_by` and `ParsedPage.supersedes`.
fn pointed(front: &Y, pointer: &str) -> Result<Vec<String>, Reason> {
    match front.get(pointer).filter(|value| truthy(value)) {
        None => Ok(Vec::new()),
        Some(Y::Seq(values)) => values.iter().map(text_of).collect(),
        Some(value) => Ok(vec![text_of(value)?]),
    }
}

/// `audit._supersession_link_target`.
fn page_part(raw: &str) -> &str {
    let text = py_strip(raw);
    // One bracket pair can be both ends of a short text, and Python then cuts all of it.
    let text = match text.starts_with("[[") && text.ends_with("]]") {
        true => text.get(2..text.len() - 2).unwrap_or_default(),
        false => text,
    };
    py_strip(text.split(['|', '#']).next().unwrap_or_default())
}

/// `vault.content_hash(text)[:16]`.
fn short(text: &str) -> String {
    let mut digest = sha256::hex_digest(text.as_bytes());
    digest.truncate(16);
    digest
}

/// `dt.date.min`.
const START: &str = "0001-01-01";

/// The day of the last change that the page names, or of its making.
fn since(page: &Page) -> Result<String, Reason> {
    let written = ["updated", "created"].iter().filter_map(|key| page.front.get(key)).find(|value| truthy(value));
    let text = match written {
        Some(Y::Str(text) | Y::Time(text)) => py_strip(text),
        _ => return Ok(START.to_owned()),
    };
    if let Some(day) = calendar::iso_date(text) {
        return Ok(day.iso());
    }
    let instant = calendar::instant(text).or_else(|| calendar::instant(&format!("{text}Z")));
    match instant.and_then(|instant| Day::from_ordinal(instant.div_euclid(86_400_000_000) + 1)) {
        Some(day) => Ok(day.iso()),
        // Every form that Python reads starts with a year.
        None if !text.starts_with(|first: char| first.is_ascii_digit()) => Ok(START.to_owned()),
        None => Err(Reason::PageUnported),
    }
}

fn dangling(page: &Page, pointer: &str, target: &str, met: Vec<String>) -> Result<Finding, Reason> {
    let mut named = String::new();
    recall::spell(&J::str(target), &mut named).map_err(|_| Reason::PageUnported)?;
    Ok(Finding {
        category: "supersession_integrity",
        severity: "warn",
        path: page.path.clone(),
        detail: format!(
            "`{pointer}:` names {named}, which does not resolve to a page. The supersession chain is broken here, so a reader \
             cannot tell a page that was never superseded from one whose forward link rotted."
        ),
        proposed_fix: Some(
            "Surfaced for REVIEW only — no pointer is repaired, re-pointed, or removed. Fix the target path, restore the \
             missing page, or drop the pointer if the supersession never happened."
                .to_owned(),
        ),
        paths: Vec::new(),
        meta: Some(J::obj([
            ("signal_version", J::Str(page.signal_version())),
            ("review_partition", J::Str(short(&format!("dangling\0{pointer}\0{target}")))),
            ("defect", J::str("dangling_pointer")),
            ("pointer", J::str(pointer)),
            ("target", J::str(target)),
            ("due_since", J::Str(since(page)?)),
        ])),
        decided_by: met,
    })
}

// --- Pages without a source ------------------------------------------------------------------

/// Whether a page is a current one that should name its sources: the gate that the last two checks share.
fn owes(corpus: &Corpus, rules: &Rules, page: &Page) -> Result<bool, Reason> {
    let name = corpus::leaf(&page.path);
    if !selects(&rules.types.sources_required, &page.front)? || matches!(name, "index.md" | "log.md") {
        return Ok(false);
    }
    // A status that the shipped set lacks is one of the vault's own, which this port does not read.
    if let Some(Y::Str(status)) = page.front.get("status").filter(|status| **status != Y::Null) {
        if !py_strip(status).is_empty() {
            let status = registry_token(status)?;
            if !rules.statuses.contains(&status) {
                return Err(Reason::PageUnported);
            }
            if !rules.live.contains(&status) {
                return Ok(false);
            }
        }
    }
    let lower = |text: &str| fold::lower(text).ok_or(Reason::PageUnported);
    let stem = lower(corpus::split_suffix(name).0)?;
    if !writable(corpus, rules, page)? || rules.broad_endings.iter().any(|ending| stem.ends_with(ending.as_str())) {
        return Ok(false);
    }
    if let Some(Y::Seq(tags)) = page.front.get("tags") {
        for tag in tags {
            if rules.broad_tags.contains(&lower(&text_of(tag)?)?) {
                return Ok(false);
            }
        }
    }
    unread(corpus, page)?;
    Ok(true)
}

pub fn unsourced(corpus: &Corpus, rules: &Rules) -> Result<Outcome, Reason> {
    let mut findings = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        if page.front.get("sources").is_some_and(truthy) || !owes(corpus, rules, page)? {
            continue;
        }
        findings.push(Finding {
            category: "missing_sources",
            severity: "info",
            path: page.path.clone(),
            detail: "Active compiled page cites no `sources:`; the raw material it was drawn from is not recoverable from the \
                     page itself, and any originating source still counts as unprocessed."
                .to_owned(),
            proposed_fix: Some(
                "If this came from live work with nothing captured, it is an honest empty list — dismiss it. Otherwise cite the \
                 `Sources/` page, which also appends this note to that source's `ingested_into:`. Nothing is auto-written or \
                 inferred."
                    .to_owned(),
            ),
            paths: Vec::new(),
            meta: Some(J::obj([("signal_version", J::Str(page.signal_version()))])),
            decided_by: Vec::new(),
        });
    }
    findings.sort_by(|left, right| left.path.cmp(&right.path));
    Ok(Outcome { findings, ..Outcome::default() })
}

// --- Derivation ------------------------------------------------------------------------------

struct Walked {
    /// Every page that the start rests on.
    ancestors: BTreeSet<String>,
    /// The way from the start back to itself.
    cycle: Option<Vec<String>>,
    capped: bool,
}

struct Chain<'a> {
    corpus: &'a Corpus<'a>,
    rules: &'a Rules,
    /// The keys of the sources of each page, in the order that it names them.
    direct: BTreeMap<String, Vec<String>>,
    /// The first link that named a key.
    raw: HashMap<String, String>,
    pages: HashMap<String, &'a Page>,
    left: usize,
    walked: HashMap<String, std::rc::Rc<Walked>>,
}

pub fn derivation(corpus: &Corpus, rules: &Rules) -> Result<Outcome, Reason> {
    let mut chain = Chain {
        corpus,
        rules,
        direct: BTreeMap::new(),
        raw: HashMap::new(),
        pages: HashMap::new(),
        left: rules.most_edges,
        walked: HashMap::new(),
    };
    chain.read()?;
    let mut capped = false;
    let mut findings = chain.circles(&mut capped)?;
    findings.extend(chain.collapses(&mut capped)?);
    if capped {
        let (depth, edges) = (rules.deepest, rules.most_edges);
        findings.push(Finding {
            category: "derivation_double_counting",
            severity: "info",
            path: corpus.prefix().to_owned(),
            detail: format!(
                "derivation-chain traversal capped by depth (depth<={depth}, edges<={edges}); some ancestor chains may extend \
                 further than reported here."
            ),
            proposed_fix: Some(
                "Re-run scoped to the densest chains, or raise EVERMATTER_DERIVATION_MAX_DEPTH / \
                 EVERMATTER_DERIVATION_MAX_EDGES."
                    .to_owned(),
            ),
            paths: Vec::new(),
            meta: Some(J::obj([
                ("kind", J::str("truncated")),
                ("max_depth", J::Int(depth as i64)),
                ("max_edges", J::Int(edges as i64)),
                ("reasons", J::Arr(vec![J::str("depth")])),
            ])),
            decided_by: Vec::new(),
        });
    }
    let kind = |finding: &Finding| match finding.meta.as_ref().and_then(|meta| meta.get("kind")) {
        Some(J::Str(kind)) => kind.clone(),
        _ => String::new(),
    };
    findings.sort_by(|left, right| (&left.path, kind(left)).cmp(&(&right.path, kind(right))));
    Ok(Outcome { findings, ..Outcome::default() })
}

/// `usage.canon`.
pub fn canon(corpus: &Corpus, path: &str) -> Result<String, Reason> {
    let path = py_strip(path).replace('\\', "/");
    let path = if ends_in_md(&path) { &path[..path.len() - 3] } else { &path };
    fold::lower(corpus.below(path)).ok_or(Reason::PageUnported)
}

impl<'a> Chain<'a> {
    /// `audit._derivation_direct_sources`.
    fn read(&mut self) -> Result<(), Reason> {
        let pages = self.corpus.pages()?;
        for page in pages {
            self.pages.insert(canon(self.corpus, &page.path)?, page);
        }
        let mut resolver = None;
        for page in pages {
            self.corpus.live()?;
            let (mut links, mut targets) = (Vec::new(), Vec::new());
            if let Some(sources) = page.front.get("sources") {
                front_targets(sources, &mut links);
            }
            for link in links {
                let mut key = canon(self.corpus, &link)?;
                if !key.is_empty() && !self.pages.contains_key(&key) {
                    if resolver.is_none() {
                        resolver = Some(Resolver::of_vault(self.corpus)?);
                    }
                    let resolver = resolver.as_ref().ok_or(Reason::StoreError)?;
                    // `_page_target` ends the name at an anchor.
                    let target = page_part(&link);
                    let named = if link.ends_with('/') { None } else { linked(self.corpus, resolver, target, &mut Vec::new())? };
                    if let Some(named) = named {
                        key = canon(self.corpus, &named)?;
                    }
                }
                if key.is_empty() || targets.contains(&key) {
                    continue;
                }
                self.raw.entry(key.clone()).or_insert(link);
                targets.push(key);
            }
            self.direct.insert(canon(self.corpus, &page.path)?, targets);
        }
        Ok(())
    }

    /// The path that a finding shows for a key.
    fn shown(&self, key: &str) -> String {
        if let Some(page) = self.pages.get(key) {
            return page.path.clone();
        }
        let Some(raw) = self.raw.get(key).filter(|raw| !raw.is_empty()) else { return key.to_owned() };
        let cleaned = py_strip(raw).trim_matches('/');
        if cleaned.is_empty() {
            return raw.clone();
        }
        let prefix = self.corpus.prefix();
        let managed = if cleaned.starts_with(prefix) { cleaned.to_owned() } else { format!("{prefix}{cleaned}") };
        if ends_in_md(&managed) { managed } else { format!("{managed}.md") }
    }

    /// `audit._bounded_ancestor_walk`. Which walk meets the end of the shared edges depends on the order of a set in
    /// Python, so a vault that reaches it goes back.
    fn walk(&mut self, start: &str) -> Result<std::rc::Rc<Walked>, Reason> {
        if let Some(walked) = self.walked.get(start) {
            return Ok(walked.clone());
        }
        self.corpus.live()?;
        let mut walked = Walked { ancestors: BTreeSet::new(), cycle: None, capped: false };
        let mut parent: HashMap<&str, &str> = HashMap::new();
        let mut seen: HashSet<&str> = HashSet::from([start]);
        let mut open: VecDeque<(&str, usize)> = VecDeque::from([(start, 0)]);
        while let Some((node, depth)) = open.pop_front() {
            let targets = self.direct.get(node).map_or(&[][..], Vec::as_slice);
            if depth >= self.rules.deepest {
                walked.capped |= !targets.is_empty();
                continue;
            }
            for target in targets {
                self.left = self.left.checked_sub(1).ok_or(Reason::NotPorted)?;
                walked.ancestors.insert(target.clone());
                if target == start {
                    if walked.cycle.is_none() {
                        let (mut way, mut at) = (vec![start.to_owned(), node.to_owned()], node);
                        while at != start {
                            at = parent[at];
                            way.push(at.to_owned());
                        }
                        way.reverse();
                        walked.cycle = Some(way);
                    }
                } else if seen.insert(target) {
                    parent.insert(target, node);
                    open.push_back((target, depth + 1));
                }
            }
        }
        let walked = std::rc::Rc::new(walked);
        self.walked.insert(start.to_owned(), walked.clone());
        Ok(walked)
    }

    /// The pages that are there of these keys, for the records.
    fn held<'k>(&self, keys: impl IntoIterator<Item = &'k String>) -> Vec<String> {
        keys.into_iter().filter_map(|key| self.pages.get(key)).map(|page| page.path.clone()).collect()
    }

    fn circles(&mut self, capped: &mut bool) -> Result<Vec<Finding>, Reason> {
        let (mut findings, mut told) = (Vec::new(), HashSet::new());
        let keys: Vec<String> =
            self.direct.iter().filter(|(_, sources)| !sources.is_empty()).map(|(key, _)| key.clone()).collect();
        for key in keys {
            let walked = self.walk(&key)?;
            *capped |= walked.capped;
            let Some(cycle) = &walked.cycle else { continue };
            if !told.insert(cycle.iter().cloned().collect::<BTreeSet<_>>()) {
                continue;
            }
            let way: Vec<String> = cycle.iter().map(|key| self.shown(key)).collect();
            let page = self.pages[&key];
            unread(self.corpus, page)?;
            findings.push(Finding {
                category: "derivation_double_counting",
                severity: "warn",
                path: page.path.clone(),
                detail: format!("Circular derivation: {} — this `sources:` chain supports itself.", way.join(" -> ")),
                proposed_fix: Some(
                    "Review the `sources:` chain for a mistaken back-reference and remove or correct one entry to break the \
                     cycle. Nothing is auto-written."
                        .to_owned(),
                ),
                paths: Vec::new(),
                meta: Some(J::obj([
                    ("kind", J::str("cycle")),
                    ("cycle", J::Arr(way.into_iter().map(J::Str).collect())),
                    ("signal_version", J::Str(page.signal_version())),
                ])),
                decided_by: self.held(cycle),
            });
        }
        Ok(findings)
    }

    fn collapses(&mut self, capped: &mut bool) -> Result<Vec<Finding>, Reason> {
        let mut findings = Vec::new();
        let silence = &self.corpus.loader.silence;
        for page in self.corpus.pages()? {
            self.corpus.live()?;
            if !owes(self.corpus, self.rules, page)? {
                continue;
            }
            let key = canon(self.corpus, &page.path)?;
            let mut directs = self.direct.get(&key).cloned().unwrap_or_default();
            directs.retain(|source| !silence.covers(&self.shown(source)));
            if directs.len() < 2 {
                continue;
            }
            let (mut closures, mut cut) = (Vec::new(), false);
            for source in &directs {
                let walked = self.walk(source)?;
                cut |= walked.capped;
                let mut closure = walked.ancestors.clone();
                closure.insert(source.clone());
                closures.push(closure);
            }
            *capped |= cut;
            // Each page that two or more of the sources rest on, with those sources. A page does not rest on itself here.
            let mut roots: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
            for (source, closure) in directs.iter().zip(&closures) {
                for root in closure {
                    roots.entry(root.clone()).or_default().insert(source.clone());
                }
            }
            roots.retain(|root, via| via.len() > 1 && *root != key && !silence.covers(&self.shown(root)));
            for root in self.nearest(&roots)? {
                let via = &roots[&root];
                let ancestor = self.shown(&root);
                let decided: BTreeSet<&String> = directs
                    .iter()
                    .zip(&closures)
                    .filter(|(source, _)| via.contains(*source))
                    .flat_map(|(_, closure)| closure)
                    .collect();
                findings.push(Finding {
                    category: "derivation_double_counting",
                    severity: "info",
                    path: page.path.clone(),
                    detail: format!(
                        "{} of this page's cited sources trace back to a shared ancestor ({ancestor}); citing them as \
                         independent support double-counts that ancestor.",
                        via.len()
                    ),
                    proposed_fix: Some(
                        "Review whether these citations are genuinely independent evidence or restate the same underlying \
                         source; if not, cite the shared ancestor once. Nothing is auto-written."
                            .to_owned(),
                    ),
                    paths: Vec::new(),
                    meta: Some(J::obj([
                        ("kind", J::str("support_collapse")),
                        ("shared_ancestor", J::Str(ancestor)),
                        ("via_sources", J::Arr(via.iter().map(|key| J::Str(self.shown(key))).collect())),
                        ("signal_version", J::Str(page.signal_version())),
                        ("truncated_reasons", J::Arr(if cut { vec![J::str("depth")] } else { Vec::new() })),
                    ])),
                    decided_by: self.held(decided),
                });
            }
        }
        Ok(findings)
    }

    /// `audit._nearest_shared_roots`: the shared pages that no other shared page rests on, or the first of all.
    fn nearest(&mut self, roots: &BTreeMap<String, BTreeSet<String>>) -> Result<Vec<String>, Reason> {
        if roots.len() < 2 {
            return Ok(roots.keys().cloned().collect());
        }
        let mut far = HashSet::new();
        for near in roots.keys() {
            let walked = self.walk(near)?;
            far.extend(roots.keys().filter(|root| *root != near && walked.ancestors.contains(*root)).cloned());
        }
        let mut nearest: Vec<String> = roots.keys().filter(|root| !far.contains(*root)).cloned().collect();
        if nearest.is_empty() {
            nearest.extend(roots.keys().next().cloned());
        }
        Ok(nearest)
    }
}
