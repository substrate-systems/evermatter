//! The one Records collection whose claims a turn's words cover most (`collection_claims.route_turn`).
//!
//! A turn has words and no facets, so a wrong route is context for one answer: nothing is filed from it.

use std::cmp::Reverse;
use std::collections::{BTreeSet, HashSet};

use serde::Deserialize;
use unicode_properties::{GeneralCategory, GeneralCategoryGroup as Group, UnicodeGeneralCategory};

use crate::search::query::space;
use crate::search::words;

/// `collection_claims.MIN_CLAIM_COVERAGE`.
const LEAST_MATCHED: usize = 2;

/// The words that the comparison treats apart (`read_engine_recall_work._claim_words`).
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Vocabulary {
    /// The function words and the words of navigation, which say nothing of a subject.
    stopwords: HashSet<String>,
    /// The words whose last letters look like a plural's and are not.
    whole: HashSet<String>,
    /// The claims that say nothing of one collection.
    broad: HashSet<String>,
}

/// A collection that a turn may be routed to.
#[derive(Clone, Debug)]
pub struct Target {
    pub collection: String,
    title: String,
    claims: BTreeSet<String>,
}

impl Vocabulary {
    /// The collection with what its manifest claims, None for one that claims nothing
    /// (`working_set._routing_targets_or_none`).
    pub fn target<'c>(&self, collection: &str, title: &str, claims: impl Iterator<Item = &'c str>) -> Option<Target> {
        let mut declared = self.terms(claims);
        declared.retain(|claim| !self.broad.contains(claim));
        // The worker folds them once more when it routes.
        let claims = self.terms(declared.iter().map(String::as_str));
        let title = words::folded(title).trim_matches(space).to_owned();
        (!declared.is_empty()).then(|| Target { collection: collection.to_owned(), title, claims })
    }

    /// `route_turn` for `turn`, the words of a turn. The worker hands it no row keys of the collections.
    pub fn route<'t>(&self, turn: &[String], targets: &'t [Target]) -> Option<&'t Target> {
        let turn = self.terms(turn.iter().map(String::as_str));
        let mut ranked: Vec<(usize, &Target)> =
            targets.iter().map(|target| (turn.intersection(&target.claims).count(), target)).collect();
        ranked.sort_by_key(|(matched, target)| (Reverse(*matched), target.collection.as_str()));
        let (matched, best) = *ranked.first()?;
        if matched < LEAST_MATCHED || ranked.get(1).is_some_and(|(second, _)| *second == matched) {
            return None;
        }
        // A word that most of the collections claim does not tell this one from the others.
        let few = (targets.len() / 2).max(1);
        let tells = |word: &&String| targets.iter().filter(|target| target.claims.contains(*word)).count() <= few;
        (turn.contains(&best.title) || turn.intersection(&best.claims).any(|word| tells(&word))).then_some(best)
    }

    /// `normalize_terms`.
    fn terms<'v>(&self, values: impl Iterator<Item = &'v str>) -> BTreeSet<String> {
        let mut found = BTreeSet::new();
        for word in values.flat_map(|value| parts(&words::folded(value))) {
            if self.tells(&word) {
                found.insert(self.singular(word));
            }
        }
        found.retain(|word| self.tells(word));
        found
    }

    /// `_is_term`: long enough to be a word, and neither a function word nor a number.
    fn tells(&self, word: &str) -> bool {
        let long = match word.chars().count() {
            0 | 1 => false,
            2 => word.chars().all(words::unspaced),
            _ => true,
        };
        long && !self.stopwords.contains(word)
            && !word.chars().all(|c| c.general_category() == GeneralCategory::DecimalNumber)
    }

    /// `vocabulary_fold._plural`, for a word that holds no separator.
    fn singular(&self, word: String) -> String {
        let length = word.chars().count();
        let letters = word.chars().all(|c| c.general_category_group() == Group::Letter);
        if length < 4 || !letters || self.whole.contains(&word) {
            return word;
        }
        let ends = |word: &str, ends: &[&str]| ends.iter().any(|end| word.ends_with(end));
        if let Some(stem) = word.strip_suffix("ies").filter(|_| length > 4) {
            return format!("{stem}y");
        }
        if let Some(stem) = word.strip_suffix("es") {
            if ends(stem, &["ss", "us", "sh", "x", "zz"]) {
                return stem.to_owned();
            }
            if let Some(before) = stem.strip_suffix("ch") {
                // `matches` loses two letters and `caches` one: a single vowel stands before the `ch` of the second.
                let mut before = before.chars().rev();
                let mut vowel = || before.next().is_some_and(|c| "aeiouy".contains(c));
                return if vowel() && !vowel() { format!("{stem}e") } else { stem.to_owned() };
            }
        }
        match word.strip_suffix('s') {
            Some(stem) if !ends(&word, &["ss", "us", "is"]) => stem.to_owned(),
            _ => word,
        }
    }
}

/// `text_scripts.comparison_words` of folded text, but for a run of a script that writes no space between words: it
/// stays whole here, and no turn that the engine reads holds one.
fn parts(text: &str) -> Vec<String> {
    let mut found = vec![String::new()];
    let mut run = false;
    for c in text.chars() {
        let group = c.general_category_group();
        let begun = found.last().is_some_and(|word| !word.is_empty());
        match c {
            // A selector of an emoji's or a digit's picture is no part of a word.
            '\u{fe00}'..='\u{fe0f}' => {}
            _ if group == Group::Mark && begun && c.general_category() != GeneralCategory::EnclosingMark => {
                found.last_mut().expect("a word has begun").push(c)
            }
            _ if matches!(group, Group::Letter | Group::Number) => {
                if begun && run != words::unspaced(c) {
                    found.push(String::new());
                }
                run = words::unspaced(c);
                found.last_mut().expect("a word stands last").push(c);
            }
            _ if begun => found.push(String::new()),
            _ => {}
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::recall::tokens::tokens_of;

    /// Turns with the collections that they are routed among and the worker's route
    /// (`native/test_recall_work_parity.py` keeps the file current). The first line holds the vocabulary.
    #[derive(Deserialize)]
    struct Case {
        turn: String,
        targets: Vec<(String, String, Vec<String>)>,
        route: Option<String>,
    }

    /// A collection that is routed otherwise takes the first lead from the page that the turn asks for.
    #[test]
    fn a_turn_reaches_the_collection_that_the_worker_routes_it_to() {
        let mut lines = include_str!("routing_vectors.txt").lines();
        let vocabulary: Vocabulary = serde_json::from_str(lines.next().unwrap()).unwrap();
        for line in lines {
            let case: Case = serde_json::from_str(line).unwrap();
            let targets: Vec<Target> = case
                .targets
                .iter()
                .filter_map(|(path, title, claims)| vocabulary.target(path, title, claims.iter().map(String::as_str)))
                .collect();
            let route = vocabulary.route(&tokens_of(&case.turn).unwrap(), &targets);
            assert_eq!(route.map(|target| target.collection.as_str()), case.route.as_deref(), "{line}");
        }
    }
}
