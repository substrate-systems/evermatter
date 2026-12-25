//! What the units of one trial say of a method to keep and of a result that has come (`artifact_role_review.detect`).

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use regex::Regex;
use serde::Deserialize;

use crate::calendar::{self, Day};
use crate::derive::pyjson::{dumps, UNICODE_SORTED};
use crate::derive::text::lines;
use crate::derive::unicode::{casefold, is_space, nfkc, require_assigned, split_space, strip, Version};
use crate::json::J;
use crate::protocol::Reason;
use crate::sha256::hex_digest;

use super::super::subjects::{classed, is_word};

/// The words and patterns of the review, as `artifact_role_review` has them.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Lexicon {
    version: i64,
    reusable: Vec<String>,
    success: Vec<String>,
    synthesis: Vec<String>,
    exclusions: BTreeSet<String>,
    /// What a context says of a unit that tells of no present, beside the exclusions.
    ahead: BTreeSet<String>,
    historical: Vec<String>,
    stopwords: BTreeSet<String>,
    pending: String,
    result_label: String,
    result_title: String,
    episode: String,
    /// Python's pattern of a name after a word for an episode.
    episode_label: String,
    label: String,
    /// The categories by which a unit tells of a method, of a result, and of what sources say together.
    procedures: BTreeSet<String>,
    outcomes: BTreeSet<String>,
    syntheses: BTreeSet<String>,
}

pub struct Patterns<'r> {
    pub words: &'r Lexicon,
    pub version: Version,
    pending: Regex,
    result_label: Regex,
    result_title: Regex,
    episode: Regex,
    episode_label: Regex,
    label: Regex,
    date: Regex,
}

/// One unit of a page, as the review reads it.
pub struct Unit {
    /// `unit_identity`.
    pub reference: String,
    pub content: String,
    pub context: Option<String>,
    pub title: Option<String>,
    pub verdict: Option<String>,
    pub kind: String,
    /// The first one is the category of the unit.
    pub categories: Vec<String>,
    /// The kind has the trait of a method, or that of a result.
    pub is_procedure: bool,
    pub is_outcome: bool,
}

/// The links of the page's units, by the reference of the unit that has them.
#[derive(Default)]
pub struct Links {
    /// The units that a unit names, sorted.
    pub exact: HashMap<String, BTreeSet<String>>,
    /// The captured sources that a unit names, sorted.
    pub sources: HashMap<String, BTreeSet<String>>,
}

/// The two families, in Python's order.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Family {
    Promotion,
    Transient,
}

impl Family {
    pub fn name(self) -> &'static str {
        match self {
            Family::Promotion => super::PROMOTION,
            Family::Transient => super::TRANSIENT,
        }
    }
}

pub const METHOD: &str = "reusable_method";
pub const SYNTHESIS: &str = "research_synthesis";

pub struct Candidate<'u> {
    pub role: String,
    pub reason: &'static str,
    /// The references of its units, sorted.
    pub evidence: Vec<String>,
    pub units: Vec<&'u Unit>,
    pub sources: Vec<String>,
    pub material: String,
}

/// `artifact_role_review._hash`.
pub fn hash(value: &J) -> String {
    hex_digest(dumps(value, UNICODE_SORTED).as_bytes())[..24].to_owned()
}

/// `artifact_role_review.normalized`.
fn normalized(text: &str) -> String {
    split_space(&casefold(&nfkc(text))).collect::<Vec<_>>().join(" ")
}

/// `artifact_role_review.represented_text`.
pub fn represented(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n")
}

/// Python's pattern for a text whose characters `classed` made ASCII.
fn pattern(python: &str, whole: bool) -> Result<Regex, Reason> {
    let written = python.replace(r"[\w-]", "[0-9A-Za-z_-]").replace(r"\s", " ").replace(r"\S", "[^ ]").replace(r"\b", r"(?-u:\b)");
    if written.replace(r"(?-u:\b)", "").contains('\\') {
        return Err(Reason::RegistrySkew);
    }
    let written = if whole { format!("^(?:{written})$") } else { written };
    Regex::new(&written).map_err(|_| Reason::RegistrySkew)
}

/// The part of `text` at the place that a pattern found in its classed form, which has the same characters.
fn original(text: &str, classed: &str, found: regex::Match) -> String {
    let before = classed[..found.start()].chars().count();
    text.chars().skip(before).take(found.as_str().chars().count()).collect()
}

fn words(text: &str) -> impl Iterator<Item = &str> {
    text.split(|c| !is_word(c)).filter(|word| !word.is_empty())
}

/// Whether one of the phrases stands in the text with no part of a word on either side.
fn stands(text: &str, phrases: &[String]) -> bool {
    phrases.iter().any(|phrase| {
        text.char_indices().map(|(at, _)| at).any(|at| {
            text[at..].strip_prefix(phrase.as_str()).is_some_and(|rest| !rest.starts_with(is_word))
                && !text[..at].ends_with(is_word)
        })
    })
}

/// The line without what stands between a pair of quotation marks or of backticks.
fn unquoted(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let mut rest = line;
    while let Some(c) = rest.chars().next() {
        let after = &rest[c.len_utf8()..];
        let close = match c {
            '"' | '`' => Some(c),
            '\u{201c}' => Some('\u{201d}'),
            _ => None,
        };
        match close.and_then(|close| after.split_once(close)) {
            Some((_, left)) => rest = left,
            None => {
                out.push(c);
                rest = after;
            }
        }
    }
    out
}

/// `artifact_role_review.clauses`.
fn clauses(content: &str) -> Vec<String> {
    let mut authored = Vec::new();
    let mut fence: Option<&str> = None;
    for line in lines(content) {
        let line = line.body.trim_start_matches(is_space);
        if line.starts_with("```") || line.starts_with("~~~") {
            let marker = &line[..3];
            fence = match fence {
                None => Some(marker),
                Some(open) if open == marker => None,
                open => open,
            };
        } else if fence.is_none() && !line.starts_with('>') {
            authored.push(unquoted(line));
        }
    }
    let authored = authored.join("\n");
    authored.split(['.', '!', '?', '\n']).filter(|clause| !strip(clause).is_empty()).map(normalized).collect()
}

/// A unit with what the review asks of it more than once.
struct Read<'u> {
    unit: &'u Unit,
    clauses: Vec<String>,
    context: String,
    is_procedure: bool,
    is_outcome: bool,
    /// Its context tells of what was or of what may come.
    is_away: bool,
}

impl Read<'_> {
    /// What the version of a candidate rests on, in the order in which Python sorts it.
    fn material(&self) -> ([String; 5], Option<&str>) {
        let unit = self.unit;
        let texts =
            [unit.reference.clone(), represented(&unit.content), self.context.clone(), unit.categories[0].clone(), unit.kind.clone()];
        (texts, unit.verdict.as_deref())
    }
}

impl<'r> Patterns<'r> {
    pub fn new(words: &'r Lexicon, version: Version) -> Result<Patterns<'r>, Reason> {
        Ok(Patterns {
            words,
            version,
            pending: pattern(&words.pending, true)?,
            result_label: pattern(&words.result_label, false)?,
            result_title: pattern(&words.result_title, true)?,
            episode: pattern(&words.episode, false)?,
            episode_label: pattern(&words.episode_label, false)?,
            label: pattern(&words.label, true)?,
            date: Regex::new(r"(?-u:\b)[0-9]{4}-[0-9]{2}-[0-9]{2}(?-u:\b)").map_err(|_| Reason::RegistrySkew)?,
        })
    }

    pub fn is_procedure(&self, unit: &Unit) -> bool {
        unit.is_procedure || unit.categories.iter().any(|category| self.words.procedures.contains(category))
    }

    fn is_outcome(&self, unit: &Unit) -> bool {
        unit.is_outcome || unit.categories.iter().any(|category| self.words.outcomes.contains(category))
    }

    pub fn is_synthesis(&self, unit: &Unit) -> bool {
        unit.categories.iter().any(|category| self.words.syntheses.contains(category))
    }

    fn excluded(&self, text: &str) -> bool {
        words(text).any(|word| self.words.exclusions.contains(word))
    }

    /// `artifact_role_review._cue`.
    fn says(&self, unit: &Read, cues: &[String]) -> bool {
        unit.clauses.iter().any(|clause| !self.excluded(clause) && stands(clause, cues))
    }

    fn read<'u>(&self, unit: &'u Unit) -> Result<Read<'u>, Reason> {
        let texts = [Some(&unit.content), unit.context.as_ref(), unit.title.as_ref()];
        for text in texts.into_iter().flatten() {
            require_assigned(self.version, text).map_err(|_| Reason::PageUnported)?;
        }
        let context = normalized(unit.context.as_deref().unwrap_or_default());
        Ok(Read {
            unit,
            clauses: clauses(&unit.content),
            is_procedure: self.is_procedure(unit),
            is_outcome: self.is_outcome(unit),
            is_away: self.excluded(&context)
                || words(&context).any(|word| self.words.ahead.contains(word))
                || stands(&context, &self.words.historical),
            context,
        })
    }

    /// `artifact_role_review._pending_subject`.
    fn pending(&self, unit: &Read) -> Option<String> {
        if unit.is_away {
            return None;
        }
        unit.clauses.iter().find_map(|clause| {
            let plain = classed(clause);
            let found = self.pending.captures(&plain)?;
            let named = ["no_subject", "await_subject"].into_iter().find_map(|name| found.name(name));
            let subject = named.map(|named| original(clause, &plain, named)).unwrap_or_default();
            let is_named = !split_space(&subject).any(|word| self.words.stopwords.contains(word));
            is_named.then_some(subject)
        })
    }

    /// `artifact_role_review._result_subject`.
    fn result(&self, unit: &Read) -> Option<String> {
        if !unit.is_outcome || unit.is_away || self.pending(unit).is_some() {
            return None;
        }
        let waits = |clause: &String| self.pending.is_match(&classed(strip(clause.rsplit(':').next().unwrap_or_default())));
        if unit.clauses.iter().any(|clause| waits(clause) || self.excluded(clause)) {
            return None;
        }
        let first = unit.clauses.first()?;
        let plain = classed(first);
        if let Some(found) = self.result_label.captures(&plain) {
            return Some(found.name("subject").map(|subject| original(first, &plain, subject)).unwrap_or_default());
        }
        let title = normalized(unit.unit.title.as_deref().unwrap_or_default());
        let plain = classed(&title);
        let found = self.result_title.captures(&plain).and_then(|found| found.get(1));
        Some(found.map(|subject| original(&title, &plain, subject)).unwrap_or_default())
    }

    /// The one day that a context names.
    fn day(&self, unit: &Unit) -> Option<Day> {
        let context = unit.context.as_deref()?;
        let plain = classed(context);
        let mut found = self.date.find_iter(&plain);
        let only = found.next().filter(|_| found.next().is_none())?;
        calendar::iso_date(&original(context, &plain, only))
    }

    /// `artifact_role_review._candidate`, with the key by which Python keeps each once and sorts them.
    fn candidate<'u>(
        &self, identity: &str, family: Family, role: &str, units: Vec<&Read<'u>>, reason: &'static str, sources: Vec<String>,
    ) -> ((Family, String), Candidate<'u>) {
        let mut material: Vec<_> = units.iter().map(|read| read.material()).collect();
        material.sort();
        let evidence: Vec<String> = material.iter().map(|unit| unit.0[0].clone()).collect();
        let material = material.into_iter().map(|(texts, verdict)| {
            J::Arr(texts.into_iter().map(J::Str).chain([verdict.map_or(J::Null, J::str)]).collect())
        });
        let material = hash(&J::Arr(vec![J::Int(self.words.version), J::Arr(material.collect())]));
        let partition = hash(&J::Arr(vec![
            J::str(family.name()), J::str(identity), J::str(role), J::Arr(evidence.iter().map(J::str).collect()),
        ]));
        let units = units.into_iter().map(|read| read.unit).collect();
        ((family, partition), Candidate { role: role.to_owned(), reason, evidence, units, sources, material })
    }

    /// Refuses a trial with two units that Python cannot sort: they share their name and all but a verdict that only one has.
    pub fn sorts(&self, units: &[Unit]) -> Result<(), Reason> {
        let mut verdicts = HashMap::new();
        let mut names = HashSet::new();
        for unit in units.iter().filter(|unit| !names.insert(&unit.reference)) {
            for same in units.iter().filter(|same| same.reference == unit.reference) {
                let (texts, verdict) = self.read(same).map(|read| (read.material().0, same.verdict.is_some()))?;
                if *verdicts.entry(texts).or_insert(verdict) != verdict {
                    return Err(Reason::PageUnported);
                }
            }
        }
        Ok(())
    }

    /// `artifact_role_review.detect` for a trial that is eligible. `is_single` says whether its page tells of one trial;
    /// None for a value that Python cannot look up.
    pub fn detect<'u>(
        &self, identity: &str, units: &'u [Unit], links: &Links, superseded: &HashSet<String>, is_single: Option<bool>,
    ) -> Result<BTreeMap<(Family, String), Candidate<'u>>, Reason> {
        let mut seen = HashSet::new();
        let mut kept = Vec::new();
        for unit in units.iter().filter(|unit| !superseded.contains(&unit.reference)) {
            if seen.insert((&unit.categories, &unit.content, &unit.context)) {
                kept.push(self.read(unit)?);
            }
        }
        let names = |from: &Read, to: &Read| {
            links.exact.get(&from.unit.reference).is_some_and(|named| named.contains(&to.unit.reference))
        };
        let mut found = BTreeMap::new();
        let methods: Vec<&Read> = kept.iter().filter(|unit| unit.is_procedure && self.says(unit, &self.words.reusable)).collect();
        let mut contexts: HashMap<&str, (usize, usize)> = HashMap::new();
        for unit in &kept {
            let (procedures, outcomes) = contexts.entry(&unit.context).or_default();
            *procedures += usize::from(unit.is_procedure);
            *outcomes += usize::from(unit.is_outcome);
        }
        // Of units with one name the last one counts.
        let by_reference: HashMap<&str, &Read> = methods.iter().map(|unit| (unit.unit.reference.as_str(), *unit)).collect();
        let by_context: HashMap<&str, &Read> = methods.iter().map(|unit| (unit.context.as_str(), *unit)).collect();
        for result in kept.iter().filter(|unit| unit.is_outcome && !unit.is_away && self.says(unit, &self.words.success)) {
            let mut joined: BTreeMap<&str, &Read> = BTreeMap::new();
            for named in links.exact.get(&result.unit.reference).into_iter().flatten() {
                joined.extend(by_reference.get_key_value(named.as_str()));
            }
            if !result.context.is_empty() && contexts[result.context.as_str()] == (1, 1) {
                joined.extend(by_context.get(result.context.as_str()).map(|method| (method.unit.reference.as_str(), *method)));
            }
            for method in joined.into_values() {
                let (key, candidate) = self.candidate(
                    identity, Family::Promotion, METHOD, vec![method, result], "reusable_method_with_success", Vec::new(),
                );
                found.insert(key, candidate);
            }
        }
        for unit in &kept {
            let Some(sources) = links.sources.get(&unit.unit.reference).filter(|sources| sources.len() >= 2) else { continue };
            if self.is_synthesis(unit.unit) && self.says(unit, &self.words.synthesis) {
                let sources = sources.iter().cloned().collect();
                let (key, candidate) = self.candidate(
                    identity, Family::Promotion, SYNTHESIS, vec![unit], "attributed_multi_source_synthesis", sources,
                );
                found.insert(key, candidate);
            }
        }
        self.transient(identity, &kept, names, is_single, &mut found)?;
        Ok(found)
    }

    /// A unit that says that a result is due, beside the one that has it.
    fn transient<'u>(
        &self, identity: &str, kept: &[Read<'u>], names: impl Fn(&Read, &Read) -> bool, is_single: Option<bool>,
        found: &mut BTreeMap<(Family, String), Candidate<'u>>,
    ) -> Result<(), Reason> {
        let pending: Vec<(usize, String)> =
            kept.iter().enumerate().filter_map(|(at, unit)| Some((at, self.pending(unit)?))).collect();
        let observed: Vec<(usize, String)> =
            kept.iter().enumerate().filter_map(|(at, unit)| Some((at, self.result(unit)?))).collect();
        if pending.is_empty() || observed.is_empty() {
            return Ok(());
        }
        let is_single = is_single.ok_or(Reason::PageUnported)?;
        let told: Vec<String> =
            kept.iter().map(|unit| format!("{} {}", unit.unit.content, unit.unit.context.as_deref().unwrap_or_default())).collect();
        let told = normalized(&told.join(" "));
        let plain = classed(&told);
        let episodes: HashSet<String> = self.episode.find_iter(&plain).map(|found| original(&told, &plain, found)).collect();
        let supported = self.episode_label.captures_iter(&plain).all(|found| self.label.is_match(&found[1]));
        let is_one = supported && is_single && episodes.len() <= 1;
        let mut subjects: HashMap<&str, BTreeSet<&str>> = HashMap::new();
        for (at, subject) in &observed {
            subjects.entry(&kept[*at].context).or_default().insert(subject);
        }
        let qualified: HashSet<&str> =
            pending.iter().filter(|(_, subject)| !subject.is_empty()).map(|(at, _)| kept[*at].context.as_str()).collect();
        let days: HashMap<usize, Day> = pending
            .iter()
            .chain(&observed)
            .filter_map(|(at, _)| Some((*at, self.day(kept[*at].unit)?)))
            .collect();
        let mut compatible = Vec::new();
        for (old, subject) in &pending {
            let context = kept[*old].context.as_str();
            for (result, observed) in observed.iter().filter(|(result, _)| result != old) {
                let other = kept[*result].context.as_str();
                let explicit = names(&kept[*result], &kept[*old]) || names(&kept[*old], &kept[*result]);
                let same = !context.is_empty() && context == other;
                let fallback = is_one && (context.is_empty() || other.is_empty() || context == other);
                if !(explicit || same || fallback) || (!subject.is_empty() && subject != observed) {
                    continue;
                }
                let days = days.get(old).zip(days.get(result));
                if days.is_some_and(|(old, result)| old > result) {
                    continue;
                }
                if subject.is_empty() {
                    let told: BTreeSet<&&str> = ["", context].into_iter().filter_map(|of| subjects.get(of)).flatten().collect();
                    if told.len() != 1 || qualified.contains("") || qualified.contains(context) {
                        continue;
                    }
                }
                let subject = if subject.is_empty() { observed } else { subject };
                compatible.push((*old, *result, subject, explicit, days.is_some_and(|(old, result)| old < result)));
            }
        }
        let mut pairs: [HashMap<usize, usize>; 2] = Default::default();
        for (old, result, ..) in &compatible {
            *pairs[0].entry(*old).or_default() += 1;
            *pairs[1].entry(*result).or_default() += 1;
        }
        for (old, result, subject, explicit, is_before) in &compatible {
            if !explicit && (pairs[0][old] != 1 || pairs[1][result] != 1) {
                continue;
            }
            let reason = if *explicit && *is_before { "pending_before_authored_result" } else { "current_pending_with_result" };
            // The role of a pair that names no subject.
            let role = if subject.is_empty() { "result" } else { subject };
            let (key, candidate) =
                self.candidate(identity, Family::Transient, role, vec![&kept[*old], &kept[*result]], reason, Vec::new());
            found.insert(key, candidate);
        }
        Ok(())
    }
}
