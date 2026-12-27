//! A trial whose units tell of a method to keep, of what several sources say together, or of a result that has come
//! while another unit still waits for it (`artifact_role_state.build` and `inspect`).
//!
//! Python describes every page, and then composes the review of each trial again with the reader's rights. The owner reads
//! every page, and one window shows both passes the same pages, so one pass gives both here.

mod review;

use std::borrow::Cow;
use std::collections::{BTreeSet, HashMap, HashSet};

use serde::Deserialize;

use crate::derive::unicode::{casefold, require_assigned, strip, Version};
use crate::derive::units::scan;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::Access;
use crate::shown;
use crate::units::{self, status_class, Units, Vocabulary};
use crate::yaml::Y;

use super::super::corpus::{leaf, split_suffix, written, Corpus, Page};
use super::super::dates::{stored, truthy};
use super::super::finding::{Finding, Outcome};
use super::subjects::{parent, reference};
use review::{hash, represented, Candidate, Family, Links, Patterns, Unit};

pub const PROMOTION: &str = "artifact_role_promotion";
pub const TRANSIENT: &str = "transient_state_review";
const FAMILIES: [Family; 2] = [Family::Promotion, Family::Transient];

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    unicode: Version,
    /// The access file, by a frame that refuses when it makes any page read-only.
    access: Access,
    append_only: BTreeSet<String>,
    /// The folded names of the pages that list others, the ends of the names of broad pages, and the tags of one.
    left_out: BTreeSet<String>,
    broad_endings: Vec<String>,
    broad_tags: BTreeSet<String>,
    statuses: Option<HashMap<String, String>>,
    /// The types of a page that records a trial, of a captured source, and of a compiled note.
    trials: BTreeSet<String>,
    captured: BTreeSet<String>,
    compiled: BTreeSet<String>,
    /// The type of a page that can hold a synthesis, as its author writes it.
    synthesis_home: String,
    /// None while a registry of the vault has a fault.
    units: Option<Vocabulary>,
    most_units: usize,
    /// The characters of a unit and its context.
    most_text: usize,
    /// The links of a page, and the pages that lead to a trial.
    most_edges: usize,
    most_evidence: usize,
    most_candidates: usize,
    undated: String,
    lexicon: review::Lexicon,
}

/// The access file still bars no write.
pub fn inert(rules: &Rules) -> Result<(), Reason> {
    rules.access.inert()
}

/// One unit as other units reach it.
struct Edge {
    /// The name that its author gave it.
    name: Option<String>,
    /// No other unit has its reference.
    is_valid: bool,
    /// The targets that it names, and those that it replaces.
    links: Vec<String>,
    replaces: Vec<String>,
}

/// What a link asks of a page, and what the review reads of it (`artifact_role_state.describe`).
struct Described<'a> {
    page: &'a Page,
    parent: String,
    kind: Option<Cow<'a, str>>,
    is_trial: bool,
    is_captured: bool,
    is_eligible: bool,
    /// Within the bounds. A page beyond them has no unit here.
    is_whole: bool,
    /// The units, and their links at the same places.
    units: Vec<Unit>,
    edges: Vec<Edge>,
}

/// `[[...]]` in the content of a unit (`vault.iter_wikilinks` with `artifact_role_state._WIKILINK`).
fn wikilinks(text: &str) -> Vec<&str> {
    let mut found = Vec::new();
    let mut at = 0;
    while let Some(open) = text[at..].find("[[").map(|open| at + open) {
        let Some(stop) = text[open + 2..].find(']').map(|stop| open + 2 + stop) else { break };
        at = stop;
        if stop > open + 2 && text[stop..].starts_with("]]") {
            found.push(&text[open + 2..stop]);
            at = stop + 2;
        }
    }
    found
}

/// The name and the anchor of a target, and whether the target names its own page.
fn target(raw: &str) -> (&str, &str, bool) {
    let clean = strip(raw);
    let clean = clean.strip_prefix("[[").unwrap_or(clean);
    let clean = clean.strip_suffix("]]").unwrap_or(clean);
    let clean = clean.split('|').next().unwrap_or_default();
    let (name, anchor) = clean.split_once('#').unwrap_or((clean, ""));
    (name.strip_suffix(".md").unwrap_or(name).trim_matches('/'), anchor, name.is_empty())
}

struct Graph<'a> {
    rules: &'a Rules,
    pages: Vec<Described<'a>>,
    names: HashMap<String, Vec<usize>>,
}

/// The review of the links of one page (`artifact_role_state._resolved`).
#[derive(Default)]
struct Resolved {
    links: Links,
    superseded: HashSet<String>,
}

impl<'a> Graph<'a> {
    /// The pages that a name can mean.
    fn named(&self, name: &str) -> Result<&[usize], Reason> {
        if let Some(found) = self.names.get(name) {
            return Ok(found);
        }
        require_assigned(self.rules.unicode, name).map_err(|_| Reason::NameUnresolved)?;
        Ok(self.names.get(&casefold(name)).map_or(&[], Vec::as_slice))
    }

    /// `artifact_role_state._target`: the page and the unit that a target names, if they are one.
    fn target(&self, raw: &str, source: usize) -> Result<Option<(usize, Option<&str>)>, Reason> {
        let (name, anchor, is_own) = target(raw);
        let named = if is_own { &[source][..] } else { self.named(name)? };
        let [at] = *named else { return Ok(None) };
        if anchor.is_empty() {
            return Ok(Some((at, None)));
        }
        let page = &self.pages[at];
        let bare = anchor.strip_prefix('^').unwrap_or(anchor);
        let mut units = page.units.iter().zip(&page.edges).filter(|(unit, edge)| {
            unit.reference.rsplit('#').next() == Some(anchor) || edge.name.as_deref() == Some(bare)
        });
        let Some((unit, edge)) = units.next().filter(|_| units.next().is_none()) else { return Ok(None) };
        Ok(edge.is_valid.then_some((at, Some(unit.reference.as_str()))))
    }

    /// The pages that the units of a page name or could name (`artifact_role_state._edges`).
    fn reached(&self, at: usize) -> Result<BTreeSet<usize>, Reason> {
        let mut reached = BTreeSet::new();
        for raw in self.pages[at].edges.iter().flat_map(|edge| &edge.links) {
            let (name, _, is_own) = target(raw);
            match is_own {
                true => reached.extend(self.target(raw, at)?.map(|(page, _)| page)),
                false => reached.extend(self.named(name)?),
            }
        }
        Ok(reached)
    }

    fn resolved(&self, at: usize) -> Result<Resolved, Reason> {
        let page = &self.pages[at];
        let mut resolved = Resolved::default();
        for (unit, edge) in page.units.iter().zip(&page.edges) {
            let (mut exact, mut sources) = (BTreeSet::new(), BTreeSet::new());
            for raw in &edge.links {
                let Some((page, unit)) = self.target(raw, at)? else { continue };
                exact.extend(unit.map(str::to_owned));
                if self.pages[page].is_captured {
                    sources.insert(self.pages[page].page.path.clone());
                }
            }
            // Of units with one name the last one counts.
            resolved.links.exact.insert(unit.reference.clone(), exact);
            resolved.links.sources.insert(unit.reference.clone(), sources);
            for raw in edge.replaces.iter().filter(|_| edge.is_valid) {
                resolved.superseded.extend(self.target(raw, at)?.and_then(|(_, unit)| unit).map(str::to_owned));
            }
        }
        Ok(resolved)
    }

    /// `artifact_role_state._eligible` with the status of the page.
    fn eligible(&self, at: usize) -> Result<bool, Reason> {
        let page = &self.pages[at];
        if !page.is_eligible {
            return Ok(false);
        }
        match page.page.front.get("status") {
            status @ (None | Some(Y::Null | Y::Str(_))) => {
                Ok(status_class(self.rules.statuses.as_ref(), status)?.is_none_or(|class| class == "live"))
            }
            // Python looks its text up.
            Some(_) => Err(Reason::PageUnported),
        }
    }

    /// `artifact_role_state._covers`, less what the caller asked of the page: whether the page already holds what the
    /// candidate tells of. `resolved` holds the links of the page.
    fn covers(&self, patterns: &Patterns, page: &Described, resolved: &Resolved, found: &Candidate, origin: &Described) -> bool {
        let is_synthesis = found.role == review::SYNTHESIS;
        if is_synthesis && page.kind.as_deref() != Some(self.rules.synthesis_home.as_str()) {
            return false;
        }
        let is_known = found.units.iter().all(|unit| {
            origin.units.iter().zip(&origin.edges).any(|(other, edge)| edge.is_valid && other.reference == unit.reference)
        });
        let text = represented(&found.units[0].content);
        let evidence = &found.evidence[..found.evidence.len().min(self.rules.most_evidence)];
        let holds = |unit: &&Unit| {
            (if is_synthesis { patterns.is_synthesis(unit) } else { patterns.is_procedure(unit) })
                && represented(&unit.content) == text
                && evidence.iter().all(|reference| resolved.links.exact[&unit.reference].contains(reference))
        };
        // The first unit that holds it speaks for the page.
        let Some(unit) = page.units.iter().find(holds).filter(|_| is_known) else { return false };
        let sources = &resolved.links.sources[&unit.reference];
        !is_synthesis || found.sources.iter().all(|source| sources.contains(source))
    }
}

/// Whether the plain text of a page certainly has no unit, for a page whose units nothing stored.
fn has_no_unit(page: &Page, vocabulary: &Vocabulary) -> Result<bool, Reason> {
    if !shown::origins(&page.body).is_empty() {
        return Ok(false);
    }
    let found = scan(&page.body, &vocabulary.compact_kind, vocabulary.max_categories).map_err(|_| Reason::PageUnported)?;
    for heading in found.headings.iter().filter(|heading| heading.level as i64 > vocabulary.title_level) {
        if vocabulary.kind(&heading.title)?.is_some() {
            return Ok(false);
        }
    }
    Ok(found.units.iter().all(|unit| unit.form == crate::derive::units::Form::Rich))
}

impl Rules {
    /// `activation.structurally_placed` of a page of the store.
    fn placed(&self, corpus: &Corpus, page: &Page) -> bool {
        let top = corpus.below(&page.path).split('/').next().unwrap_or_default();
        let name = leaf(&page.path);
        let stem = split_suffix(name).0.to_lowercase();
        if self.left_out.contains(&casefold(name))
            || self.append_only.contains(&casefold(top))
            || self.broad_endings.iter().any(|ending| stem.ends_with(ending.as_str()))
        {
            return false;
        }
        let Some(Y::Seq(tags)) = page.front.get("tags") else { return true };
        // The text of a collection starts with its bracket, so it is no tag of these.
        !tags.iter().filter_map(written).any(|tag| {
            self.broad_tags.contains(casefold(strip(&tag.to_lowercase())).trim_start_matches('#'))
        })
    }

    fn describe<'a>(&self, corpus: &Corpus<'a>, page: &'a Page, vocabulary: &Vocabulary) -> Result<Described<'a>, Reason> {
        // Python takes the one for the other.
        if page.path.contains('\\') || !corpus.single_ends(&page.path)? {
            return Err(Reason::PageUnported);
        }
        let kind = page.front.get("type").filter(|kind| truthy(kind));
        let kind = match kind {
            Some(Y::Str(kind)) => Some(Cow::Borrowed(kind.as_str())),
            // The text of a list names no type.
            other => other.and_then(written).map(Cow::Owned),
        };
        let key = kind.as_deref().map(|kind| casefold(strip(kind)));
        let is = |types: &BTreeSet<String>| key.as_ref().is_some_and(|key| types.contains(key));
        let mut described = Described {
            page,
            parent: parent(corpus, page)?,
            is_trial: is(&self.trials),
            is_captured: is(&self.captured),
            is_eligible: is(&self.compiled) && self.placed(corpus, page),
            is_whole: true,
            units: Vec::new(),
            edges: Vec::new(),
            kind,
        };
        let image = stored(corpus, &page.path)?;
        let read = match &image {
            Some(sha256) => {
                let parent = described.parent.clone();
                let source =
                    units::Source { path: &page.path, sha256, revision: page.revision, body: &page.body, parent };
                match Units::read(corpus.reader, vocabulary, source) {
                    // A page that waits for its index, or one that the index leaves out.
                    Err(Reason::DerivationBehind) => None,
                    read => Some(read?),
                }
            }
            None => None,
        };
        match read {
            Some(read) => self.fill(&mut described, &read, vocabulary)?,
            None if has_no_unit(page, vocabulary)? => {}
            None => return Err(Reason::DerivationBehind),
        }
        Ok(described)
    }

    /// Takes the units of the page, or none when they are beyond the bounds.
    fn fill(&self, described: &mut Described, read: &Units, vocabulary: &Vocabulary) -> Result<(), Reason> {
        let length = |shown: &units::Shown| {
            shown.content.chars().count() + shown.context.as_deref().map_or(0, |context| context.chars().count())
        };
        if read.units.len() > self.most_units || read.units.iter().any(|unit| length(unit) > self.most_text) {
            described.is_whole = false;
            return Ok(());
        }
        let mut count = 0;
        for shown in &read.units {
            let unit = &shown.unit;
            let mut links: Vec<String> = Vec::new();
            let mut known = HashSet::new();
            for link in unit.relations.iter().map(|relation| relation.target.as_str()).chain(wikilinks(&shown.content)) {
                if known.insert(link) {
                    links.push(link.to_owned());
                }
            }
            count += links.len();
            if count > self.most_edges {
                described.is_whole = false;
                described.units.clear();
                described.edges.clear();
                return Ok(());
            }
            let own = reference(shown, read, &described.parent);
            let replaces = unit.relations.iter().filter(|relation| vocabulary.replaces.labels.contains(&relation.kind));
            described.edges.push(Edge {
                name: unit.anchor.clone(),
                is_valid: own.is_some(),
                links,
                replaces: replaces.map(|relation| relation.target.clone()).collect(),
            });
            described.units.push(Unit {
                // `unit_identity`: units that share a name have it alone.
                reference: own.or_else(|| unit.anchor.clone()).ok_or(Reason::PageUnported)?,
                content: shown.content.clone(),
                context: shown.context.clone(),
                title: unit.heading.as_ref().map(|(title, _)| title.clone()),
                verdict: shown.governed("verdict", vocabulary)?,
                kind: unit.kind.clone(),
                categories: shown.categories.clone(),
                is_procedure: vocabulary.has(&unit.kind, "procedure"),
                is_outcome: vocabulary.has(&unit.kind, "outcome"),
            });
        }
        // Two addresses that are one text name no unit.
        let mut shared: HashMap<&str, usize> = HashMap::new();
        described.units.iter().for_each(|unit| *shared.entry(&unit.reference).or_default() += 1);
        for (unit, edge) in described.units.iter().zip(&mut described.edges) {
            edge.is_valid &= shared[unit.reference.as_str()] == 1;
        }
        Ok(())
    }
}

fn finding(rules: &Rules, page: &Page, family: Family, partition: &str, found: &Candidate) -> Finding {
    let list = |texts: &[String]| J::Arr(texts.iter().map(J::str).collect());
    let sources = list(&found.sources);
    let hints: &[&str] = match family {
        Family::Promotion => &["review_destination", "extract_and_link"],
        Family::Transient => &["review_current_wording"],
    };
    let meta = J::obj([
        ("role", J::str(&found.role)),
        ("reason", J::str(found.reason)),
        ("evidence_refs", list(&found.evidence[..found.evidence.len().min(rules.most_evidence)])),
        ("signal_version", J::Str(hash(&J::Arr(vec![J::str(&found.material), sources])))),
        ("review_partition", J::str(partition)),
        ("due_since", J::str(&rules.undated)),
        ("action_hints", J::Arr(hints.iter().copied().map(J::str).collect())),
    ]);
    let detail = match family {
        Family::Promotion => "Review a reusable artifact home.",
        Family::Transient => "Review current pending wording alongside the observed result.",
    };
    Finding {
        category: family.name(),
        severity: "info",
        path: page.path.clone(),
        detail: detail.to_owned(),
        proposed_fix: Some("Read the evidence units and use governed edits under existing authority.".to_owned()),
        paths: Vec::new(),
        meta: Some(meta),
        decided_by: Vec::new(),
    }
}

/// How much of the trials a family saw, the worst last.
const COVERAGE: [&str; 3] = ["complete", "capped", "unknown"];
const CAPPED: usize = 1;
const UNKNOWN: usize = 2;

pub fn check(corpus: &Corpus, rules: &Rules, wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    inert(rules)?;
    let vocabulary = rules.units.as_ref().ok_or(Reason::RegistrySkew)?;
    let patterns = Patterns::new(&rules.lexicon, rules.unicode)?;
    let mut graph = Graph { rules, pages: Vec::new(), names: HashMap::new() };
    for page in corpus.pages()? {
        corpus.live()?;
        let described = rules.describe(corpus, page, vocabulary)?;
        require_assigned(rules.unicode, &page.title).map_err(|_| Reason::NameUnresolved)?;
        let bare = |path: &str| path.strip_suffix(".md").unwrap_or(path).to_owned();
        let stem = split_suffix(leaf(&page.path)).0.to_owned();
        let names = [bare(&page.path), bare(corpus.below(&page.path)), stem, casefold(&page.title), described.parent.clone()];
        for name in BTreeSet::from(names) {
            graph.names.entry(name).or_default().push(graph.pages.len());
        }
        graph.pages.push(described);
    }
    let trials: Vec<usize> = (0..graph.pages.len()).filter(|at| graph.pages[*at].is_trial).collect();
    // The pages that lead to each trial, and all that decided what the review says of one.
    let mut leading: HashMap<usize, Vec<usize>> = trials.iter().map(|at| (*at, Vec::new())).collect();
    let mut deciding: BTreeSet<usize> = trials.iter().copied().collect();
    for at in 0..graph.pages.len() {
        corpus.live()?;
        let reached = graph.reached(at)?;
        let mut leads = false;
        for trial in &reached {
            if let Some(leading) = leading.get_mut(trial) {
                leading.push(at);
                leads = true;
            }
        }
        if leads || graph.pages[at].is_trial {
            deciding.insert(at);
            deciding.extend(reached);
        }
    }
    corpus.counted.borrow_mut().extend(deciding.iter().map(|at| graph.pages[*at].page.path.clone()));

    let mut worst = [0; FAMILIES.len()];
    let mut findings = Vec::new();
    for at in trials {
        corpus.live()?;
        let origin = &graph.pages[at];
        let mut raise = |family: Family, to: usize| worst[family as usize] = to.max(worst[family as usize]);
        if !origin.is_whole {
            FAMILIES.into_iter().for_each(|family| raise(family, CAPPED));
            continue;
        }
        let leading = &leading[&at];
        if leading.len() > rules.most_edges {
            FAMILIES.into_iter().for_each(|family| raise(family, UNKNOWN));
            continue;
        }
        let Resolved { links, mut superseded } = graph.resolved(at)?;
        let mut covering = Vec::new();
        for destination in leading.iter().copied() {
            if graph.pages[destination].is_whole && graph.eligible(destination)? {
                let resolved = graph.resolved(destination)?;
                superseded.extend(resolved.superseded.iter().cloned());
                if !graph.pages[destination].is_trial {
                    covering.push((destination, resolved));
                }
            }
        }
        // Python's first pass reviews a page of any status, and a fault there is as good as one in the second.
        let is_single = match origin.page.front.get("n") {
            None | Some(Y::Null | Y::Int(1) | Y::Bool(true)) => Some(true),
            Some(Y::Str(count)) => Some(count == "1"),
            Some(Y::Float(count)) => Some(*count == 1.0),
            Some(Y::Seq(_) | Y::Map(_)) if origin.is_eligible => return Err(Reason::PageUnported),
            Some(Y::Seq(_) | Y::Map(_)) => None,
            Some(_) => Some(false),
        };
        if origin.is_eligible {
            patterns.sorts(&origin.units)?;
        }
        if !graph.eligible(at)? {
            continue;
        }
        let identity = match crate::read::identity(&origin.page.front, &corpus.reader.state.names.identity_keys)? {
            crate::read::Identity::Valid(id) => id.to_string(),
            crate::read::Identity::Missing => origin.page.path.clone(),
        };
        let mut counts = [0; FAMILIES.len()];
        for ((family, partition), found) in patterns.detect(&identity, &origin.units, &links, &superseded, is_single)? {
            let is_covered = family == Family::Promotion
                && covering.iter().any(|(page, resolved)| graph.covers(&patterns, &graph.pages[*page], resolved, &found, origin));
            if is_covered {
                continue;
            }
            counts[family as usize] += 1;
            if counts[family as usize] > rules.most_candidates {
                raise(family, CAPPED);
            } else if wanted.contains(family.name()) {
                findings.push(finding(rules, origin.page, family, &partition, &found));
            }
        }
    }
    let told = |family: &Family| (family.name(), J::str(COVERAGE[worst[*family as usize]]));
    let coverage = FAMILIES.iter().filter(|family| wanted.contains(family.name())).map(told).collect();
    Ok(Outcome { findings, coverage, metadata: Vec::new() })
}
