//! `audit._check_collection_candidate`: a subject that dated units of several pages tell of as something that changes,
//! and that no collection of records has yet (`collection_candidate`).

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use regex::Regex;
use serde::Deserialize;

use crate::calendar::Day;
use crate::derive::unicode::{casefold, is_alnum, is_digit, is_space, nfkc, require_assigned, strip, Version};
use crate::json::J;
use crate::links::{self, SCHEMES};
use crate::protocol::Reason;
use crate::read::{self, Identity};
use crate::units::{self, status_class, Shown, Units};

use super::super::corpus::{Corpus, Page};
use super::super::dates::{days::day_of, stored, truthy};
use super::super::fields::{self, quoted};
use super::super::finding::{Finding, Outcome};
use super::super::outcomes::{self, observations, Shelf};
use super::covered;

pub const CATEGORY: &str = "collection_candidate";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    fewest_pages: usize,
    fewest_dates: usize,
    span_days: i64,
    fewest_states: usize,
    fewest_identities: usize,
    /// On how many pages another subject stands beside this one to tell what it is about.
    identity_pages: usize,
    most_terms: usize,
    most_evidence: usize,
    /// A subject on a larger share of the units names none, once there are so many units.
    most_share: f64,
    share_population: usize,
    /// The fewest words that a collection claims to take pages.
    fewest_claims: usize,
    /// Subjects that name no domain, in the form of `canonical`.
    barred: BTreeSet<String>,
    /// The words that tell of a change, and Python's pattern of an amount of money.
    states: Vec<String>,
    money: String,
    /// None where Python falls back to another registry or cannot read it.
    projects: Option<Projects>,
    /// The due date of a finding that has none.
    undated: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Projects {
    sources: Vec<fields::Source>,
    keys: BTreeSet<String>,
}

/// Every text that names a subject, once.
#[derive(Default)]
struct Names {
    places: HashMap<String, u32>,
    texts: Vec<String>,
}

impl Names {
    fn place(&mut self, text: String) -> u32 {
        let next = self.texts.len() as u32;
        *self.places.entry(text).or_insert_with_key(|text| {
            self.texts.push(text.clone());
            next
        })
    }

    fn text(&self, name: u32) -> &str {
        &self.texts[name as usize]
    }
}

/// One dated unit (`collection_candidate._Unit`).
struct Row<'a> {
    day: Day,
    page: &'a str,
    reference: String,
    /// The names as the page writes them, and in the form in which they compare. Each is sorted.
    written: Vec<u32>,
    terms: Vec<u32>,
    text: String,
}

/// One subject that recurs (`collection_candidate.Candidate`).
struct Candidate {
    term: u32,
    identities: Vec<u32>,
    pages: usize,
    is_strong: bool,
}

/// `collection_candidate._canonical_term`.
fn canonical(version: Version, text: &str) -> Result<String, Reason> {
    require_assigned(version, text).map_err(|_| Reason::NameUnresolved)?;
    let folded = casefold(strip(&nfkc(text)));
    let mut out = String::with_capacity(folded.len());
    let mut gap = false;
    for c in folded.chars() {
        let space = is_space(c);
        if !space {
            out.push(c);
        } else if !gap {
            out.push('-');
        }
        gap = space;
    }
    Ok(out)
}

/// Which texts tell of a change of something (`collection_candidate._state_text`).
struct States<'r> {
    version: Version,
    words: &'r [String],
    money: Regex,
}

pub(super) fn is_word(c: char) -> bool {
    c == '_' || is_alnum(c)
}

impl<'r> States<'r> {
    fn new(rules: &'r Rules, version: Version) -> Result<States<'r>, Reason> {
        // `told` writes each class of characters as one of ASCII, so the classes of the pattern are those of ASCII too.
        let pattern = rules.money.replace(r"\b", r"(?-u:\b)").replace(r"\d", "[0-9]").replace(r"\s", " ");
        let bare = pattern.replace(r"(?-u:\b)", "");
        let is_plain = |c: char| !c.is_alphanumeric() || c.is_ascii();
        if bare.contains('\\') || !bare.chars().all(is_plain) || !rules.states.iter().all(|word| !word.is_empty() && word.is_ascii()) {
            return Err(Reason::RegistrySkew);
        }
        let money = Regex::new(&format!("(?i){pattern}")).map_err(|_| Reason::RegistrySkew)?;
        Ok(States { version, words: &rules.states, money })
    }

    fn told(&self, text: &str) -> Result<bool, Reason> {
        require_assigned(self.version, text).map_err(|_| Reason::PageUnported)?;
        Ok(dated(text) || self.money.is_match(&classed(text)) || self.worded(&casefold(text)))
    }

    /// `\bword\b` for one of the words.
    fn worded(&self, text: &str) -> bool {
        self.words.iter().any(|word| {
            text.match_indices(word.as_str()).any(|(at, _)| {
                let starts = word.starts_with(is_word) != text[..at].ends_with(is_word);
                let ends = word.ends_with(is_word) != text[at + word.len()..].starts_with(is_word);
                starts && ends
            })
        })
    }
}

/// `collection_candidate._ISO_DATE.search`: four digits, two and two between hyphens, with no digit on either side. A
/// digit of any script counts.
fn dated(text: &str) -> bool {
    const SHAPE: [bool; 10] = [true, true, true, true, false, true, true, false, true, true];
    let fits = |c: char, digit: bool| if digit { is_digit(c) } else { c == '-' };
    text.match_indices('-').any(|(at, _)| {
        let mut before = text[..at].chars().rev();
        let year = (0..4).all(|_| before.next().is_some_and(is_digit)) && !before.next().is_some_and(is_digit);
        let mut after = text[at..].chars();
        year && SHAPE[4..].iter().all(|digit| after.next().is_some_and(|c| fits(c, *digit)))
            && !after.next().is_some_and(is_digit)
    })
}

/// The text with each character of another script as one of ASCII that Python's pattern takes alike: a digit, a space or
/// a part of a word. The two letters that ignore their case with one of ASCII are that one.
pub(super) fn classed(text: &str) -> String {
    let class = |c: char| match c {
        '\u{17f}' => 's',
        '\u{212a}' => 'k',
        _ if is_space(c) => ' ',
        _ if c.is_ascii() => c,
        _ if is_digit(c) => '0',
        _ if is_word(c) => '_',
        _ => c,
    };
    text.chars().map(class).collect()
}

/// `SemanticUnit.unit_ref` as a plain reading of the page makes it. None for a name that two units of the page have.
pub(super) fn reference(shown: &Shown, read: &Units, parent: &str) -> Option<String> {
    let Some(name) = &shown.unit.anchor else { return Some(format!("{parent}#unit-{}", shown.unit.fingerprint)) };
    let sharing = read.units.iter().filter(|other| other.unit.anchor.as_ref() == Some(name)).count();
    (sharing == 1).then(|| format!("{parent}#{}", links::quoted(name)))
}

/// The reference by which the units of a page name it (`semantic_units._effective_parent_ref`).
pub(super) fn parent(corpus: &Corpus, page: &Page) -> Result<String, Reason> {
    Ok(match read::identity(&page.front, &corpus.reader.state.names.identity_keys)? {
        Identity::Valid(id) => links::emitted(&format!("{}{}{id}", SCHEMES[0], links::PAGE)),
        Identity::Missing => units::vault_ref(&page.path),
    })
}

struct Check<'c, 'a> {
    corpus: &'a Corpus<'a>,
    outcomes: &'c outcomes::State,
    seen: &'c observations::Rules,
    rules: &'c Rules,
    version: Version,
    names: Names,
    /// The compared form of each written name.
    forms: HashMap<u32, Option<u32>>,
}

impl<'a> Check<'_, 'a> {
    /// The units of one page that count, in the page's order.
    fn read(&mut self, page: &'a Page, rows: &mut Vec<Row<'a>>) -> Result<(), Reason> {
        let corpus = self.corpus;
        if !self.seen.areas.iter().any(|area| page.path.starts_with(area.as_str())) {
            return Ok(());
        }
        if status_class(self.seen.statuses.as_ref(), page.front.get("status"))?.is_some_and(|class| class != "live") {
            return Ok(());
        }
        let stated = ["created", "updated"].into_iter().filter_map(|name| page.front.get(name)).find(|day| truthy(day));
        let Some(day) = day_of(stated)? else { return Ok(()) };
        let parent = parent(corpus, page)?;
        if !corpus.single_ends(&page.path)? {
            return Err(Reason::PageUnported);
        }
        let vocabulary = self.seen.units.as_ref().ok_or(Reason::RegistrySkew)?;
        // The units of a page that only the disk has are in its text alone.
        let sha256 = &stored(corpus, &page.path)?.ok_or(Reason::DerivationBehind)?;
        let source =
            units::Source { path: &page.path, sha256, revision: page.revision, body: &page.body, parent: parent.clone() };
        let read = Units::read(corpus.reader, vocabulary, source)?;
        // The page counts also with no unit: another reading of it could have one.
        corpus.counted.borrow_mut().push(page.path.clone());
        let tags = observations::tags(page)?;
        for shown in &read.units {
            let Some(reference) = reference(shown, &read, &parent) else { continue };
            let texts: BTreeSet<&String> = tags.iter().chain(&shown.tags).chain(&shown.categories).collect();
            let mut written = Vec::with_capacity(texts.len());
            let mut terms = Vec::with_capacity(texts.len());
            for text in texts {
                let name = self.names.place(text.clone());
                written.push(name);
                terms.extend(self.form(name)?);
            }
            for names in [&mut written, &mut terms] {
                names.sort_unstable();
                names.dedup();
            }
            if !terms.is_empty() {
                rows.push(Row { day, page: &page.path, reference, written, terms, text: shown.content.clone() });
            }
        }
        Ok(())
    }

    fn form(&mut self, name: u32) -> Result<Option<u32>, Reason> {
        if let Some(form) = self.forms.get(&name) {
            return Ok(*form);
        }
        let form = canonical(self.version, self.names.text(name))?;
        let form = (!form.is_empty()).then(|| self.names.place(form));
        self.forms.insert(name, form);
        Ok(form)
    }

    /// `collection_candidate._excluded`.
    fn excluded(&self, term: &str, projects: &BTreeSet<String>, covered: &BTreeSet<String>) -> Result<bool, Reason> {
        if self.rules.barred.contains(term) || projects.contains(term) || covered.contains(term) {
            return Ok(true);
        }
        let words = self.outcomes.words.terms([term]).map_err(|_| Reason::NameUnresolved)?;
        // No word at all says nothing either.
        Ok(words.is_subset(covered))
    }
}

/// `audit._collection_candidate_finding`.
fn finding(
    names: &Names, rows: &[Row], of: &HashMap<u32, Vec<usize>>, found: &Candidate, rules: &Rules,
) -> Result<Option<Finding>, Reason> {
    let term = names.text(found.term);
    // The finding cites the units that write the subject in the form that it has here.
    let citing = of[&found.term].iter().map(|at| &rows[*at]).filter(|row| row.written.binary_search(&found.term).is_ok());
    let mut paths: BTreeSet<&str> = citing.map(|row| row.page).collect();
    let Some(anchor) = paths.pop_first() else { return Ok(None) };
    let references = || of[&found.term].iter().map(|at| rows[*at].reference.as_str());
    let mut sorted: Vec<&str> = references().collect();
    sorted.sort_unstable();
    let list = |texts: &mut dyn Iterator<Item = &str>| J::Arr(texts.map(J::str).collect());
    let terms = [found.term].into_iter().chain(found.identities.iter().copied()).take(rules.most_terms);
    let terms: Vec<&str> = terms.map(|name| names.text(name)).collect();
    let meta = J::obj([
        ("review_partition", J::str(term)),
        ("domain_terms", list(&mut terms.into_iter())),
        ("evidence_units", list(&mut references().take(rules.most_evidence))),
        ("strength", J::str(if found.is_strong { "strong" } else { "moderate" })),
        ("signal_version", J::Str(outcomes::signal(&list(&mut sorted.into_iter())))),
        ("due_since", J::str(rules.undated.as_str())),
    ]);
    Ok(Some(Finding {
        category: CATEGORY,
        severity: "info",
        path: anchor.to_owned(),
        detail: format!(
            "Recurring state observations for {} span enough pages and dates to review as a structured collection.",
            quoted(term)?,
        ),
        proposed_fix: Some(
            "Review the cited units, draft and validate a collection schema, then create it under the served capture \
             disposition: automatic when silent and within the bounds, after one confirmation when advisory. This audit \
             creates and backfills nothing."
                .to_owned(),
        ),
        paths: paths.into_iter().map(str::to_owned).collect(),
        meta: Some(meta),
        decided_by: Vec::new(),
    }))
}

pub fn check(corpus: &Corpus, outcomes: &outcomes::State, rules: &Rules) -> Result<Outcome, Reason> {
    let seen = outcomes.observations.as_ref().ok_or(Reason::BadFrame)?;
    let version = outcomes.words.unicode.ok_or(Reason::BadFrame)?;
    let projects = rules.projects.as_ref().ok_or(Reason::RegistrySkew)?;
    corpus.counted.borrow_mut().extend(fields::held(&projects.sources, corpus)?);
    let states = States::new(rules, version)?;
    let mut check =
        Check { corpus, outcomes, seen, rules, version, names: Names::default(), forms: HashMap::new() };
    let mut rows = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        check.read(page, &mut rows)?;
    }
    rows.sort_by(|left, right| (left.day, left.page, &left.reference).cmp(&(right.day, right.page, &right.reference)));
    let covered = covered::terms(&Shelf::open(corpus, outcomes)?, outcomes, &seen.claims, rules.fewest_claims)?;
    // Python compares the claims in the form of a subject too.
    let covered = covered.iter().map(|term| canonical(version, term)).collect::<Result<BTreeSet<_>, _>>()?;

    let mut of: HashMap<u32, Vec<usize>> = HashMap::new();
    for (at, row) in rows.iter().enumerate() {
        for term in &row.terms {
            of.entry(*term).or_default().push(at);
        }
    }
    let names = &check.names;
    let mut open: BTreeMap<&str, u32> = BTreeMap::new();
    for (term, units) in &of {
        // `collection_candidate.common_terms`.
        let is_common =
            rows.len() >= rules.share_population && units.len() as f64 / rows.len() as f64 > rules.most_share;
        let text = names.text(*term);
        if !is_common && !check.excluded(text, &projects.keys, &covered)? {
            open.insert(text, *term);
        }
    }
    let is_open: HashSet<u32> = open.values().copied().collect();
    let mut told: HashMap<usize, bool> = HashMap::new();
    let mut found = Vec::new();
    for term in open.values() {
        corpus.live()?;
        let units = &of[term];
        let pages: HashSet<&str> = units.iter().map(|at| rows[*at].page).collect();
        let days: BTreeSet<Day> = units.iter().map(|at| rows[*at].day).collect();
        let span = days.last().zip(days.first()).map_or(0, |(last, first)| last.ordinal() - first.ordinal());
        if pages.len() < rules.fewest_pages || days.len() < rules.fewest_dates || span < rules.span_days {
            continue;
        }
        let mut changes = 0;
        for at in units {
            let is_state = match told.get(at) {
                Some(told) => *told,
                None => *told.entry(*at).or_insert(states.told(&rows[*at].text)?),
            };
            changes += usize::from(is_state);
        }
        if changes < rules.fewest_states {
            continue;
        }
        let mut beside: HashMap<u32, HashSet<&str>> = HashMap::new();
        for row in units.iter().map(|at| &rows[*at]) {
            for other in row.terms.iter().filter(|other| *other != term && is_open.contains(other)) {
                beside.entry(*other).or_default().insert(row.page);
            }
        }
        let mut identities: Vec<(usize, u32)> =
            beside.into_iter().map(|(other, pages)| (pages.len(), other)).filter(|(pages, _)| *pages >= rules.identity_pages).collect();
        if identities.len() < rules.fewest_identities {
            continue;
        }
        identities.sort_by(|(left, one), (right, other)| right.cmp(left).then_with(|| names.text(*one).cmp(names.text(*other))));
        found.push(Candidate {
            term: *term,
            identities: identities.into_iter().map(|(_, other)| other).collect(),
            pages: pages.len(),
            is_strong: pages.len() >= 2 * rules.fewest_pages || changes >= 2 * rules.fewest_states,
        });
    }
    // `collection_candidate.select`: one of the subjects that stand on the same units.
    found.sort_by(|left, right| {
        let order = (!left.is_strong, right.pages).cmp(&(!right.is_strong, left.pages));
        order.then_with(|| names.text(left.term).cmp(names.text(right.term)))
    });
    let mut kept: HashSet<BTreeSet<&str>> = HashSet::new();
    found.retain(|found| kept.insert(of[&found.term].iter().map(|at| rows[*at].reference.as_str()).collect()));
    found.sort_by(|left, right| names.text(left.term).cmp(names.text(right.term)));
    let mut findings = Vec::new();
    for found in &found {
        findings.extend(finding(names, &rows, &of, found, rules)?);
    }
    Ok(Outcome::from(findings))
}
