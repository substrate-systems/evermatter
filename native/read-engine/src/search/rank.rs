//! Ranking: the lanes fused by reciprocal rank, then each page's type and status factor (`fusion.py`,
//! `find_policy.py`). The arithmetic keeps the worker's order of operations, so every score is the same float.
//!
//! The vocabulary, the patterns and the weights come from the worker's registries and configuration by the
//! frame's `state.search`; the engine holds none of them.

use std::cmp::{Ordering, Reverse};
use std::collections::{BinaryHeap, HashMap, HashSet};
use std::rc::Rc;
use std::sync::Mutex;

use regex::{Regex, RegexBuilder};
use serde::Deserialize;

use crate::fold;
use crate::protocol::Reason;

/// `ranking_config.LANE_ORDER`: the weights and the fused sums follow it.
pub const LANES: [&str; 6] = ["vector", "bm25", "keyword", "clip", "graph", "temporal"];
const CLIP: usize = 3;

/// `RankingConfig`, as `find._active_ranking()` returns it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    rrf_k: i64,
    compiled_boost: f64,
    source_penalty: f64,
    pub(super) superseded_penalty: f64,
    candidate_multiplier: usize,
    candidate_floor: usize,
    pub graph_seed_cap: usize,
    temporal_boost: f64,
    /// How a picture must score to count (`chance_band`).
    pub clip_semantic_alpha: f64,
    pub clip_semantic_min_population: usize,
    pub clip_media_restricted_weight: f64,
    lanes: Vec<String>,
    weights_conceptual: Weights,
    weights_exact: Weights,
    weights_relationship: Weights,
    weights_temporal: Weights,
}

/// One weight per lane, in the order of `LANES`.
type Weights = [f64; LANES.len()];

/// What the ranking reads of the vocabularies.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Policy {
    /// `find_policy.TEMPORAL_MARKERS` and `RELATIONSHIP_MARKERS`, matched without case.
    temporal: String,
    relationship: String,
    /// The factor of each note type by its folded key; any other type counts 1.
    type_factors: HashMap<String, f64>,
    /// The status tokens whose class is `superseded`.
    superseded: HashSet<String>,
}

/// What the multiplier pass reads of a page.
pub struct Facts {
    pub page_type: Option<String>,
    pub media: bool,
    pub status: Option<String>,
    /// The script that most of the page's letters are in.
    pub script: Option<String>,
}

fn marker(pattern: &str, text: &str) -> Result<bool, Reason> {
    static COMPILED: Mutex<Vec<(String, Regex)>> = Mutex::new(Vec::new());
    let text = &*fold::caseless(text);
    let mut compiled = COMPILED.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some((_, found)) = compiled.iter().find(|(source, _)| source == pattern) {
        return Ok(found.is_match(text));
    }
    // Case-insensitivity belongs to the marker's letters. A combining mark such as
    // U+0345 can fold to a letter, but it does not thereby become a Python word edge's letter.
    let pattern_without_cased_edges =
        fold::python_pattern(pattern).replace(r"[^\p{L}\p{N}_]", r"(?-i:[^\p{L}\p{N}_])");
    let found = RegexBuilder::new(&pattern_without_cased_edges).case_insensitive(true).build().map_err(|_| Reason::RegistrySkew)?;
    let matched = found.is_match(text);
    // Two patterns per release: another worker's release replaces them.
    if compiled.len() >= 4 {
        compiled.clear();
    }
    compiled.push((pattern.to_owned(), found));
    Ok(matched)
}

impl Policy {
    /// `is_temporal_query`.
    pub fn temporal(&self, text: &str) -> Result<bool, Reason> {
        marker(&self.temporal, text)
    }

    /// `page_type_factor`. A type in another script may fold as Python folds it and not here, so it refuses.
    fn type_factor(&self, facts: &Facts) -> Result<f64, Reason> {
        if facts.media {
            return Ok(1.0);
        }
        let key = facts.page_type.as_deref().unwrap_or_default();
        if !key.is_ascii() {
            return Err(Reason::PageUnported);
        }
        Ok(self.type_factors.get(&key.trim_matches(fold::is_space).to_ascii_lowercase()).copied().unwrap_or(1.0))
    }

    /// `lifecycle_statuses.Basis.classify` against the superseded class.
    pub(super) fn superseded(&self, facts: &Facts) -> Result<bool, Reason> {
        match facts.status.as_deref() {
            Some(status) => Ok(self.superseded.contains(&registry_token(status)?)),
            None => Ok(false),
        }
    }
}

/// `registry.token`: how a registry compares two spellings. Text in another script refuses.
pub fn registry_token(text: &str) -> Result<String, Reason> {
    if !text.is_ascii() {
        return Err(Reason::PageUnported);
    }
    let mut token = String::new();
    for c in text.chars().map(|c| c.to_ascii_lowercase()) {
        if c.is_ascii_alphanumeric() {
            token.push(c);
        } else if !token.is_empty() && !token.ends_with('-') {
            token.push('-');
        }
    }
    token.truncate(token.trim_end_matches('-').len());
    Ok(token)
}

impl Config {
    /// The depth each lane is read to: `candidate_k`, the same as the window without filters.
    pub fn depth(&self, limit: usize) -> usize {
        limit.saturating_mul(self.candidate_multiplier).max(self.candidate_floor)
    }

    /// `intent_weights(classify_intent(query))`, and the weight that pictures have when the caller asks for nothing else.
    pub fn weights(&self, policy: &Policy, query: &str, only_visual: bool) -> Result<Weights, Reason> {
        let mut weights = *(if query.contains('"') || query.contains("[[") {
            &self.weights_exact
        } else if policy.temporal(query)? {
            &self.weights_temporal
        } else if marker(&policy.relationship, query)? {
            &self.weights_relationship
        } else {
            &self.weights_conceptual
        });
        if only_visual {
            weights[CLIP] = self.clip_media_restricted_weight;
        }
        Ok(weights)
    }

    /// Recency as a factor needs today's date and a curve: only the shipped value, off, is ported.
    pub fn ported(&self) -> bool {
        self.temporal_boost == 1.0 && self.lanes == LANES
    }
}

pub type Scored = Vec<(String, f64)>;

fn best_first(one: &(String, f64), other: &(String, f64)) -> Ordering {
    other.1.total_cmp(&one.1).then_with(|| one.0.cmp(&other.0))
}

/// What a page's place in one lane, from 0, adds to its score.
pub fn vote(weight: f64, at: usize, config: &Config) -> f64 {
    weight * (1.0 / (config.rrf_k + at as i64 + 1) as f64)
}

/// What a unit without a vector gets for the lane by meaning, from its place by words, from 0: a missing measurement is
/// no zero (`borrowed` in `find._find_semantic_units`).
pub fn borrowed(weight: f64, at: usize, config: &Config) -> f64 {
    weight / (config.rrf_k + at as i64 + 1) as f64
}

/// The places, from 0, that the words of pages which wait for their vector lend them in the first lane
/// (`find_candidates._word_ranks`).
pub type StandIns = HashMap<String, usize>;

/// `reciprocal_rank_fusion_weighted` over the lanes that hold a page. A page of `stand_ins` that the first lane holds
/// too takes the better of its two places there.
pub fn fuse(lanes: &[&[String]], weights: &[f64], stand_ins: &StandIns, config: &Config) -> Scored {
    let mut fused: HashMap<&str, f64> = HashMap::new();
    for (index, (lane, weight)) in lanes.iter().zip(weights).enumerate() {
        let mut seen = HashSet::new();
        for (at, path) in lane.iter().enumerate() {
            if seen.insert(path.as_str()) {
                let lent = if index == 0 { stand_ins.get(path) } else { None };
                *fused.entry(path).or_insert(0.0) += vote(*weight, lent.map_or(at, |lent| at.min(*lent)), config);
            }
        }
        if index == 0 {
            for (path, at) in stand_ins.iter().filter(|(path, _)| !seen.contains(path.as_str())) {
                *fused.entry(path).or_insert(0.0) += vote(*weight, *at, config);
            }
        }
    }
    let mut ranked: Scored = fused.into_iter().map(|(path, score)| (path.to_owned(), score)).collect();
    ranked.sort_by(best_first);
    ranked
}

/// A page's score with the factors of its type, when `prefer_compiled` asks for it, and of its status.
pub fn weigh(raw: f64, facts: &Facts, config: &Config, policy: &Policy, prefer_compiled: bool) -> Result<f64, Reason> {
    let typed = if prefer_compiled { raw * policy.type_factor(facts)? } else { raw };
    Ok(typed * if policy.superseded(facts)? { config.superseded_penalty } else { 1.0 })
}

/// The least and the most that `weigh` can make of a score, as factors.
pub fn factors(config: &Config, prefer_compiled: bool) -> (f64, f64) {
    let (mut low, mut high) = (config.superseded_penalty.min(1.0), config.superseded_penalty.max(1.0));
    if prefer_compiled {
        low *= config.compiled_boost.min(config.source_penalty).min(1.0);
        high *= config.compiled_boost.max(config.source_penalty).max(1.0);
    }
    (low, high)
}

/// `apply_post_rrf_multipliers`: the first `top` entries are the final order, the rest keep their raw order.
pub fn adjust(
    fused: &Scored,
    config: &Config,
    policy: &Policy,
    prefer_compiled: bool,
    top: usize,
    mut facts_of: impl FnMut(&str) -> Result<Rc<Facts>, Reason>,
) -> Result<Scored, Reason> {
    let (low, high) = factors(config, prefer_compiled);
    let mut best: BinaryHeap<Reverse<Total>> = BinaryHeap::new();
    let mut adjusted: Scored = Vec::new();
    for (at, (path, raw)) in fused.iter().enumerate() {
        if best.len() >= top && best.peek().is_some_and(|least| (raw * low).max(raw * high) < least.0 .0) {
            adjusted.sort_by(best_first);
            adjusted.extend_from_slice(&fused[at..]);
            return Ok(adjusted);
        }
        let facts = facts_of(path)?;
        let score = weigh(*raw, &facts, config, policy, prefer_compiled)?;
        adjusted.push((path.clone(), score));
        if best.len() < top {
            best.push(Reverse(Total(score)));
        } else if best.peek().is_some_and(|least| score > least.0 .0) {
            best.pop();
            best.push(Reverse(Total(score)));
        }
    }
    adjusted.sort_by(best_first);
    Ok(adjusted)
}

/// A score in total order, for the heap.
struct Total(f64);

impl PartialEq for Total {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}
impl Eq for Total {}
impl PartialOrd for Total {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl Ord for Total {
    fn cmp(&self, other: &Self) -> Ordering {
        self.0.total_cmp(&other.0)
    }
}

/// `recency_ranking`: the pool by day, newest first, then by path.
pub fn recency(
    pool: &[&[String]],
    cap: usize,
    mut updated_of: impl FnMut(&str) -> Result<String, Reason>,
) -> Result<Vec<String>, Reason> {
    let mut seen = HashSet::new();
    let mut dated = Vec::new();
    for path in pool.iter().flat_map(|lane| lane.iter()) {
        if seen.insert(path.as_str()) {
            if let Some(day) = day(&updated_of(path)?)? {
                dated.push((Reverse(day), path.clone()));
            }
        }
    }
    dated.sort();
    dated.truncate(cap);
    Ok(dated.into_iter().map(|(_, path)| path).collect())
}

/// The day of a written time. The shapes the worker writes, and its mark for none; any other refuses.
fn day(updated: &str) -> Result<Option<String>, Reason> {
    let shaped = |text: &str, shape: &str| {
        text.len() == shape.len()
            && text.bytes().zip(shape.bytes()).all(|(c, s)| if s == b'0' { c.is_ascii_digit() } else { c == s })
    };
    if updated.is_empty() || updated == "0000-00-00" {
        return Ok(None);
    }
    if !(shaped(updated, "0000-00-00") || shaped(updated, "0000-00-00T00:00:00Z")) {
        return Err(Reason::PageUnported);
    }
    // Python reads a day that no calendar has as no date: a typing error, rare enough to refuse.
    calendar_day(&updated[..10]).map(|_| Some(updated[..10].to_owned())).ok_or(Reason::PageUnported)
}

/// The year, month and day of `YYYY-MM-DD`, or None for text of another shape and for a day that no calendar has.
pub fn calendar_day(text: &str) -> Option<(u32, u32, u32)> {
    let shaped = text.len() == 10
        && text.bytes().enumerate().all(|(at, c)| if matches!(at, 4 | 7) { c == b'-' } else { c.is_ascii_digit() });
    if !shaped {
        return None;
    }
    let part = |range: std::ops::Range<usize>| text[range].parse::<u32>().unwrap_or(0);
    let (year, month, day) = (part(0..4), part(5..7), part(8..10));
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => 28 + u32::from(leap),
        _ => 0,
    };
    (year > 0 && (1..=days).contains(&day)).then_some((year, month, day))
}

#[cfg(test)]
pub mod tests {
    use super::*;

    pub fn config() -> Config {
        let even = [1.0; LANES.len()];
        Config {
            rrf_k: 60,
            compiled_boost: 1.15,
            source_penalty: 0.85,
            superseded_penalty: 0.5,
            candidate_multiplier: 5,
            candidate_floor: 50,
            graph_seed_cap: 20,
            temporal_boost: 1.0,
            clip_semantic_alpha: 0.01,
            clip_semantic_min_population: 50,
            clip_media_restricted_weight: 3.0,
            lanes: LANES.map(str::to_owned).to_vec(),
            weights_conceptual: even,
            weights_exact: even,
            weights_relationship: even,
            weights_temporal: even,
        }
    }

    fn policy() -> Policy {
        Policy {
            temporal: r"\b(recent|20\d\d)\b".to_owned(),
            relationship: r"\blinks?\b".to_owned(),
            type_factors: HashMap::from([("alpha".to_owned(), 1.15), ("beta".to_owned(), 0.85)]),
            superseded: HashSet::from(["set-aside".to_owned()]),
        }
    }

    fn lane(paths: &[&str]) -> Vec<String> {
        paths.iter().map(|path| (*path).to_owned()).collect()
    }

    /// A page that waits for its vector would otherwise stand below every page that has one.
    #[test]
    fn a_place_from_the_words_votes_in_the_first_lane_and_changes_no_other_page() {
        let (near, words) = (lane(&["a", "b", "c"]), lane(&["waits", "c"]));
        let score = |stand_ins: &StandIns, path: &str| {
            let fused = fuse(&[&near, &words], &[2.0, 1.0], stand_ins, &config());
            fused.into_iter().find(|(held, _)| held == path).map(|(_, score)| score)
        };
        let stand_ins = StandIns::from([("waits".to_owned(), 0)]);
        assert_eq!(score(&stand_ins, "waits"), Some(2.0 / 61.0 + 1.0 / 61.0));
        for path in ["a", "b", "c"] {
            assert_eq!(score(&stand_ins, path), score(&StandIns::new(), path));
        }
        // A weak match of the first words must not put a page below its place by words, nor a weak word match take from it.
        let stand_ins = StandIns::from([("a".to_owned(), 2), ("c".to_owned(), 1)]);
        assert_eq!(score(&stand_ins, "c"), Some(2.0 / 62.0 + 1.0 / 62.0));
        assert_eq!(score(&stand_ins, "a"), score(&StandIns::new(), "a"));
    }

    /// A bound that stops too early leaves a boosted page below the pages it beats.
    #[test]
    fn a_bounded_pass_gives_the_order_of_a_whole_one() {
        let paths: Vec<String> = (0..60).map(|at| format!("p{at:02}")).collect();
        let empty = Vec::new();
        let fused = fuse(&[&empty, &paths, &empty, &empty, &empty, &empty], &[1.0; LANES.len()], &StandIns::new(), &config());
        let facts = |path: &str| {
            let at: usize = path[1..].parse().unwrap();
            Ok(Rc::new(Facts {
                page_type: Some(["alpha", "beta", "gamma"][at * 7 % 3].to_owned()),
                media: at % 11 == 0,
                status: (at % 5 == 0).then(|| "Set  aside!".to_owned()),
                script: None,
            }))
        };
        let whole = adjust(&fused, &config(), &policy(), true, 60, facts).unwrap();
        for top in [1, 3, 10, 40] {
            let bounded = adjust(&fused, &config(), &policy(), true, top, facts).unwrap();
            assert_eq!(bounded[..top], whole[..top], "{top}");
        }
    }

    /// Two lanes that agree must beat one lane that ranks a page first, and equal scores go by path.
    #[test]
    fn lanes_vote_by_rank_and_ties_go_by_path() {
        let (text, literal, empty) = (lane(&["b", "a", "c"]), lane(&["c", "a"]), Vec::new());
        let fused = fuse(&[&empty, &text, &literal, &empty, &empty, &empty], &[1.0; LANES.len()], &StandIns::new(), &config());
        let order: Vec<&str> = fused.iter().map(|(path, _)| path.as_str()).collect();
        assert_eq!(order, ["c", "a", "b"]);
        assert_eq!(fused[1].1, 1.0 / 62.0 + 1.0 / 62.0);
    }

    #[test]
    fn a_question_about_time_and_a_quoted_one_take_their_own_weights() {
        assert!(policy().temporal("what is RECENT").unwrap());
        assert!(!policy().temporal("recently").unwrap());
        let recent = recency(&[&lane(&["b", "a", "c", "a"])], 9, |path| {
            Ok(if path == "c" { "0000-00-00" } else { "2026-01-31T10:00:00Z" }.to_owned())
        });
        assert_eq!(recent.unwrap(), ["a", "b"]);
        assert!(day("2026-02-29").is_err());
        assert_eq!(day("2028-02-29").unwrap().as_deref(), Some("2028-02-29"));
        assert!(day("31 January").is_err());
    }
    #[test]
    fn caseless_markers_keep_python_word_edges() {
        let pattern = r"\b(silm|velqen)\b";
        for (text, matched) in [
            ("\u{345}silm", true), ("silm\u{345}", true), ("ſilm", true),
            ("sılm", true), ("²silm", false), ("silmⅣ", false),
            ("silm\u{203f}", true), ("silm_", false),
        ] {
            assert_eq!(marker(pattern, text), Ok(matched), "{text:?}");
        }
    }
}
