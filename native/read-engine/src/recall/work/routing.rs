//! The one Records collection whose claims a turn's words cover most (`collection_claims.route_turn`).
//!
//! A turn has words and no facets, so a wrong route is context for one answer: nothing is filed from it.

use std::cmp::Reverse;
use std::collections::{BTreeSet, HashSet};
use std::sync::{Arc, Mutex};

use rusqlite::OptionalExtension;
use serde::Deserialize;
use unicode_properties::{GeneralCategory, GeneralCategoryGroup as Group, UnicodeGeneralCategory};

use crate::protocol::Reason;
use crate::recall::Recall;
use crate::records::{header_text, header_value, PENDING_CREATE};
use crate::search::query::space;
use crate::search::words;
use crate::store::Control;
use crate::yaml::Y;

/// `collection_claims.MIN_CLAIM_COVERAGE`.
const LEAST_MATCHED: usize = 2;

/// The words that the comparison treats apart (`read_engine_recall_work.claim_words`).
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
    collection: String,
    title: String,
    claims: BTreeSet<String>,
}

impl Vocabulary {
    /// The collection with what its manifest claims, None for one that claims nothing
    /// (`working_set._routing_targets_or_none`).
    fn target<'c>(&self, collection: &str, title: &str, claims: impl Iterator<Item = &'c str>) -> Option<Target> {
        let mut declared = self.terms(claims);
        declared.retain(|claim| !self.broad.contains(claim));
        // The worker folds them once more when it routes.
        let claims = self.terms(declared.iter().map(String::as_str));
        let title = words::folded(title).trim_matches(space).to_owned();
        (!declared.is_empty()).then(|| Target { collection: collection.to_owned(), title, claims })
    }

    /// `route_turn` for `turn`, the words of a turn. The worker hands it no row keys of the collections.
    fn route<'t>(&self, turn: &[String], targets: &'t [Target]) -> Option<&'t Target> {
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

    /// `normalize_terms`, which folds a value twice: once as a whole, and once more to part its words.
    fn terms<'v>(&self, values: impl Iterator<Item = &'v str>) -> BTreeSet<String> {
        let mut found = BTreeSet::new();
        let fold = |value: &str| {
            let once = words::folded(value);
            if once.is_ascii() { once } else { words::folded(&words::separated(&once)) }
        };
        for word in values.flat_map(|value| parts(&fold(value))) {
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

/// What each Records collection claims, held by the digest of its manifest: a turn reads the manifests that changed.
#[derive(Default)]
pub struct Claims {
    known: Vec<(String, String)>,
    targets: Vec<Target>,
}

impl Claims {
    /// What the collections of the store claim now. None of them is missing from the catalogue that the recall reads.
    pub fn of(recall: &Recall) -> Result<Arc<Claims>, Reason> {
        let Recall { reader, world, .. } = recall;
        // Only the store's own collections have a manifest here.
        if recall.filed {
            return Err(Reason::CollectionShape);
        }
        if !reader.has_table("collections")? {
            return Ok(Arc::default());
        }
        let pending: bool = reader
            .conn
            .prepare_cached(&format!("SELECT EXISTS({PENDING_CREATE})"))
            .and_then(|mut statement| statement.query_row([], |row| row.get(0)))
            .map_err(reader.fail(Reason::StoreError))?;
        if pending {
            return Err(Reason::CollectionPending);
        }
        let claims = Claims::held(recall, recall.frame.leads.claims())?;
        if claims.known.iter().any(|(path, _)| !world.carriers.contains_key(path)) {
            return Err(Reason::EntryMissing);
        }
        Ok(claims)
    }

    /// The collection whose claims these words cover, by its manifest's path.
    pub fn route(&self, vocabulary: &Vocabulary, said: &[String]) -> Option<&str> {
        vocabulary.route(said, &self.targets).map(|target| target.collection.as_str())
    }

    fn held(recall: &Recall, vocabulary: &Vocabulary) -> Result<Arc<Claims>, Reason> {
        static HELD: Mutex<Option<(Vocabulary, Arc<Claims>)>> = Mutex::new(None);
        let Recall { reader, .. } = recall;
        let current: Vec<(String, String)> = reader
            .conn
            .prepare_cached(
                "SELECT c.manifest_path, m.manifest_hash FROM collections c JOIN collection_manifests m \
                 ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version \
                 WHERE c.type_name = 'records' ORDER BY c.manifest_path",
            )
            .and_then(|mut statement| {
                let rows = statement.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?;
                rows.collect()
            })
            .map_err(reader.fail(Reason::StoreError))?;
        let mut held = HELD.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let before =
            held.as_ref().filter(|(by, _)| by == vocabulary).map(|(_, claims)| claims.clone()).unwrap_or_default();
        if before.known == current {
            return Ok(before);
        }
        let mut targets = Vec::new();
        for known in &current {
            if before.known.contains(known) {
                targets.extend(before.targets.iter().find(|target| target.collection == known.0).cloned());
                continue;
            }
            let text = manifest(recall, &known.0)?.ok_or(Reason::StoreError)?;
            let title = header_text(&text, "title", recall.control)
                .ok_or_else(|| recall.control.refusal(Reason::CollectionShape))?;
            let claims = claims(&text, recall.control, || published(recall, &known.0))?;
            targets.extend(vocabulary.target(&known.0, &title, claims.iter().map(String::as_str)));
        }
        let claims = Arc::new(Claims { known: current, targets });
        *held = Some((vocabulary.clone(), claims.clone()));
        Ok(claims)
    }
}

/// `views.manifest_view` writes the same claims in block form. The file reader checks its digest, but a
/// published digest can still belong to the previous version while the store is replacing the file.
fn published(recall: &Recall, path: &str) -> Result<String, Reason> {
    let Recall { reader, pages, .. } = recall;
    let current: bool = reader
        .conn
        .prepare_cached(
            "SELECT EXISTS(SELECT 1 FROM collections c JOIN projection_state p \
             ON p.collection_id = c.collection_id AND p.path = c.manifest_path \
             WHERE c.manifest_path = ? AND p.kind = 'manifest' AND p.state = 'current' \
             AND p.published_row_version = c.manifest_version AND p.published_sha256 IS NOT NULL)",
        )
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)))
        .map_err(reader.fail(Reason::StoreError))?;
    if !current {
        return Err(Reason::CollectionShape);
    }
    pages.manifest_text(path)
}

/// The words in the lists of a manifest's `claims`. The rules of `match` hold for a page, not for a turn.
fn claims(
    manifest: &str, control: &Control, view: impl FnOnce() -> Result<String, Reason>,
) -> Result<Vec<String>, Reason> {
    let read = |text: &str| header_value(text, "claims", control);
    let declared = match read(manifest) {
        Some(value) => value,
        None => {
            if let Some(reason) = control.stop_reason() {
                return Err(reason);
            }
            read(&view()?).ok_or_else(|| control.refusal(Reason::CollectionShape))?
        }
    };
    let lists = match declared {
        None | Some(Y::Null) => return Ok(Vec::new()),
        Some(Y::Map(lists)) => lists,
        Some(_) => return Err(Reason::CollectionShape),
    };
    let mut words = Vec::new();
    for (_, list) in lists.into_iter().filter(|(name, _)| name != "match") {
        let Y::Seq(list) = list else { return Err(Reason::CollectionShape) };
        for word in list {
            let Y::Str(word) = word else { return Err(Reason::CollectionShape) };
            words.push(word);
        }
    }
    Ok(words)
}

pub fn manifest(recall: &Recall, path: &str) -> Result<Option<String>, Reason> {
    let Recall { reader, .. } = recall;
    reader
        .conn
        .prepare_cached(
            "SELECT m.manifest_text FROM collections c JOIN collection_manifests m \
             ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version \
             WHERE c.manifest_path = ?",
        )
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::StoreError))
}

#[cfg(test)]
mod tests {
    use std::time::{Duration, Instant};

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

    /// A claim that is lost sends the turn to no collection, and the packet does not say that it is missing.
    #[test]
    fn a_manifest_claims_the_words_of_its_lists() {
        let manifest =
            "---\ntitle: Tide log\nclaims:\n  terms: [tide, moon phase]\n  tags:\n    - harbour\n  match:\n    \
                        type: [note]\ncapture: null\n---\n\n# Tide log\n";
        let live = Control::until(Instant::now() + Duration::from_secs(60));
        let words = ["tide", "moon phase", "harbour"].map(str::to_owned).to_vec();
        let claims = |text: &str, control: &Control| super::claims(text, control, || panic!("no view needed"));
        assert_eq!(claims(manifest, &live), Ok(words));
        assert_eq!(claims("---\ntitle: Bare\n---\n", &live), Ok(Vec::new()));
        assert_eq!(claims("---\nclaims: tide\n---\n", &live), Err(Reason::CollectionShape));
        assert_eq!(claims(manifest, &Control::until(Instant::now())), Err(Reason::Deadline));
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
