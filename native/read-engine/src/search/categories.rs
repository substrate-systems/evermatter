//! The near categories of a short category search, the list of the categories in use (`category_counts.py`) and the
//! categories that ties add to the asked ones (`category_ties.py`). Pure functions: the caller reads the store.
//!
//! No search calls this yet, so outside the tests the code is dead.
#![cfg_attr(not(test), allow(dead_code))]

use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde::Deserialize;

use crate::json::J;
use crate::recall::pyjson;

use super::paging::{short_digest, DIGEST_CHARS};

/// `read_engine_search_state._near`: the bounds of `category_counts.py`, the registry's keys and the accepted ties.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Rules {
    /// The most near categories one reply names.
    max_near: usize,
    /// How many of the vault's most used categories join the candidates.
    most_used: usize,
    /// The most candidates one request counts.
    pub pool_cap: usize,
    /// How long Python counts for one request. What it says of a count that took longer depends on its clock.
    pub count_seconds: f64,
    /// The shortest whole underscore-separated part that makes two keys close.
    shared_part_chars: usize,
    /// The longest shorter key that one edit makes close; a longer pair is close within two.
    one_edit_chars: usize,
    /// The most categories that a search widened by ties covers (`category_ties.MAX_CATEGORIES`).
    max_categories: usize,
    /// Every key of the category registry.
    pub registered: HashSet<String>,
    /// The kinds of ties by key. A vault adds none.
    tie_kinds: HashMap<String, TieKind>,
    /// The active accepted ties, or None when the worker could not read them.
    ties: Option<Vec<Tie>>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct TieKind {
    /// What opens a reason, before the asked category.
    label: String,
    /// Whether an asked category reaches the narrower ones, and theirs in turn. Else a tie reaches its other end alone.
    narrows: bool,
}

/// `category_ties._Tie`, its ends as the category registry resolves them.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Tie {
    key: String,
    kind: String,
    from: String,
    to: String,
}

/// The first-line sentence of a reply whose near categories include one that a tie adds.
const WIDEN_LINE: &str = "To include the tied categories, search again with widen_categories.";

/// `category_counts.edit_distance`: Levenshtein distance in code points.
pub(super) fn edit_distance(left: &str, right: &str) -> usize {
    let right: Vec<char> = right.chars().collect();
    let mut row: Vec<usize> = (0..=right.len()).collect();
    for (at, char) in left.chars().enumerate() {
        let mut diagonal = std::mem::replace(&mut row[0], at + 1);
        for (column, other) in right.iter().enumerate() {
            let above = row[column + 1];
            row[column + 1] = (above + 1).min(row[column] + 1).min(diagonal + usize::from(char != *other));
            diagonal = above;
        }
    }
    row[right.len()]
}

/// `category_counts.close`: whether two resolved keys share a whole part or are a few edits apart.
pub(super) fn close(rules: &Rules, left: &str, right: &str) -> bool {
    let long = |part: &&str| part.chars().count() >= rules.shared_part_chars;
    if left.split('_').filter(long).any(|part| right.split('_').any(|other| other == part)) {
        return true;
    }
    let shorter = left.chars().count().min(right.chars().count());
    let allowed = if shorter <= rules.one_edit_chars { 1 } else { 2 };
    edit_distance(left, right) <= allowed
}

/// Why a category is a candidate, in reply order (`TIE`, `SPELLING`, `USE`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) enum Source {
    /// An accepted tie adds it to an asked category, for this reason ("related to goal").
    Tie(String),
    /// It is close to this asked category.
    Spelling(String),
    /// It is one of the vault's most used.
    Use,
}

impl Source {
    fn rank(&self) -> u8 {
        match self {
            Source::Tie(_) => 0,
            Source::Spelling(_) => 1,
            Source::Use => 2,
        }
    }

    /// `category_counts._why`.
    fn why(&self) -> String {
        match self {
            Source::Tie(reason) if !reason.is_empty() => reason.clone(),
            Source::Spelling(near) => format!("spelled like {near}"),
            _ => "often used".to_owned(),
        }
    }
}

/// `category_counts.Candidate`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Candidate {
    pub key: String,
    pub source: Source,
}

/// `category_counts.candidates`: the pool of a short search for the resolved keys `asked`, at most `pool_cap`.
/// `in_use` is each category's count in the vault; `ties` is each category that a tie adds, with its reason.
/// The caller passes each key of `ties` once, in the order the ties reach them, because Python takes a dict.
pub(super) fn candidates(
    rules: &Rules,
    asked: &[String],
    in_use: &BTreeMap<String, i64>,
    ties: &[(String, String)],
) -> Vec<Candidate> {
    let mut taken: HashSet<&str> = asked.iter().map(String::as_str).collect();
    let mut chosen: Vec<Candidate> = Vec::new();
    let mut offer = |key, source| {
        if taken.insert(key) {
            chosen.push(Candidate { key: key.to_owned(), source });
        }
    };
    for (key, reason) in ties {
        offer(key.as_str(), Source::Tie(reason.clone()));
    }
    for key in in_use.keys() {
        if let Some(near) = asked.iter().find(|category| close(rules, key, category)) {
            offer(key, Source::Spelling(near.clone()));
        }
    }
    // The map's keys ascend and the sort is stable, so equal counts stay in key order.
    let mut used: Vec<(&String, i64)> = in_use.iter().map(|(key, count)| (key, *count)).collect();
    used.sort_by_key(|(_, count)| Reverse(*count));
    for (key, _) in used.into_iter().take(rules.most_used) {
        offer(key, Source::Use);
    }
    let used = |key: &str| in_use.get(key).copied().unwrap_or(0);
    chosen.sort_by(|left, right| {
        let order = |item: &Candidate| (item.source.rank(), Reverse(used(&item.key)));
        order(left).cmp(&order(right)).then_with(|| left.key.cmp(&right.key))
    });
    chosen.truncate(rules.pool_cap);
    chosen
}

/// One near category of a reply. `count` is None when it was not counted.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Near {
    pub category: String,
    pub count: Option<i64>,
    pub why: String,
}

/// `category_counts.near`: the counted candidates, then the ones that were not counted, at most `max_near`. A
/// candidate that the request counts zero times is left out.
pub(super) fn near(rules: &Rules, pool: &[Candidate], counts: &BTreeMap<String, i64>) -> Vec<Near> {
    let mut counted: Vec<(&Candidate, Option<i64>)> = Vec::new();
    let mut uncounted = Vec::new();
    for candidate in pool {
        match counts.get(&candidate.key) {
            Some(count) if *count > 0 => counted.push((candidate, Some(*count))),
            Some(_) => {}
            None => uncounted.push((candidate, None)),
        }
    }
    counted.sort_by(|(left, left_count), (right, right_count)| {
        (left.source.rank(), Reverse(left_count), &left.key).cmp(&(right.source.rank(), Reverse(right_count), &right.key))
    });
    counted
        .into_iter()
        .chain(uncounted)
        .take(rules.max_near)
        .map(|(candidate, count)| Near { category: candidate.key.clone(), count, why: candidate.source.why() })
        .collect()
}

/// `category_counts.near_line`: the first-line clause that names the near categories and says which have no count.
/// With `tied` one of them is a category that a tie adds.
pub(super) fn near_line(asked: &[String], entries: &[Near], tied: bool) -> String {
    let named: Vec<String> = entries
        .iter()
        .map(|entry| match entry.count {
            None => entry.category.clone(),
            Some(count) => format!("{} ({count})", entry.category),
        })
        .collect();
    let mut line = format!("Categories in use near {}: {}.", asked.join(" or "), named.join(", "));
    if entries.iter().all(|entry| entry.count.is_none()) {
        line.push_str(" They were not counted in this search.");
    } else if entries.iter().any(|entry| entry.count.is_none()) {
        line.push_str(" The ones without a number were not counted in this search.");
    }
    if tied {
        line.push(' ');
        line.push_str(WIDEN_LINE);
    }
    line
}

/// `category_counts.list_pool`: the most used categories, which a list counts, and how many in use lie beyond them.
pub(super) fn list_pool(rules: &Rules, in_use: &BTreeMap<String, i64>) -> (Vec<String>, usize) {
    let mut keys: Vec<&String> = in_use.keys().collect();
    keys.sort_by_key(|key| Reverse(in_use[*key]));
    let beyond = keys.len().saturating_sub(rules.pool_cap);
    (keys.into_iter().take(rules.pool_cap).cloned().collect(), beyond)
}

/// `category_counts.list_entries`: the categories that the request counts at least once, the most used first.
pub(super) fn list_entries(counts: &BTreeMap<String, i64>) -> Vec<(String, i64)> {
    let mut entries: Vec<(String, i64)> =
        counts.iter().filter(|(_, count)| **count > 0).map(|(key, count)| (key.clone(), *count)).collect();
    entries.sort_by_key(|(_, count)| Reverse(*count));
    entries
}

/// `category_counts.list_line`: the first line of a list of categories. `entries` is each counted category with its
/// count, `beyond` how many less used ones were not counted, `not_counted` how many the time did not reach.
pub(super) fn list_line(rules: &Rules, entries: &[(String, i64)], beyond: usize, not_counted: usize) -> String {
    let was = |count: usize| if count == 1 { "was" } else { "were" };
    let noun = |count: usize| if count == 1 { "category" } else { "categories" };
    let mut line = if !entries.is_empty() {
        let shown: Vec<String> =
            entries.iter().take(rules.max_near).map(|(category, count)| format!("{category} ({count})")).collect();
        let more = if entries.len() > rules.max_near { ", and more" } else { "" };
        format!("Found {} {} in use: {}{more}.", entries.len(), noun(entries.len()), shown.join(", "))
    } else if not_counted == 0 {
        "No categories are in use in this scope.".to_owned()
    } else {
        "The time ran out before any category in use was counted.".to_owned()
    };
    if not_counted > 0 && !entries.is_empty() {
        line.push_str(&format!(" The time ran out before {not_counted} more {} counted.", was(not_counted)));
    }
    if beyond > 0 {
        line.push_str(&format!(
            " {beyond} {} less used in the vault {} not counted; name them in categories to count them.",
            noun(beyond),
            was(beyond)
        ));
    }
    line
}

/// `category_ties.expand_categories`: the categories that accepted ties add to the resolved keys `asked`, each once with its
/// reason, by depth then key. None when the ties are not known.
pub(super) fn expand(rules: &Rules, asked: &[String]) -> Option<Vec<(String, String)>> {
    let mut ties: Vec<&Tie> = rules.ties.as_ref()?.iter().collect();
    ties.sort_by_key(|tie| &tie.key);
    let mut kinds: BTreeMap<&str, Vec<&Tie>> = BTreeMap::new();
    for tie in ties {
        kinds.entry(&tie.kind).or_default().push(tie);
    }
    // The first reach of each category: its depth, the place of the asked one, the kind and the tie.
    let mut reached: BTreeMap<&str, (usize, usize, &str, &str)> = BTreeMap::new();
    let mut offer = |category, rank| {
        if !asked.iter().any(|key| key == category) {
            let held = reached.entry(category).or_insert(rank);
            *held = rank.min(*held);
        }
    };
    for (kind, ties) in &kinds {
        let narrows = rules.tie_kinds.get(*kind)?.narrows;
        for (position, start) in asked.iter().map(String::as_str).enumerate() {
            if !narrows {
                for tie in ties.iter().filter(|tie| tie.from == start || tie.to == start) {
                    let other = if tie.from == start { &tie.to } else { &tie.from };
                    offer(other.as_str(), (1, position, *kind, tie.key.as_str()));
                }
                continue;
            }
            let (mut seen, mut frontier, mut depth) = (BTreeSet::from([start]), vec![start], 0);
            while !frontier.is_empty() {
                depth += 1;
                let mut following = Vec::new();
                for node in frontier {
                    for tie in ties.iter().filter(|tie| tie.to == node) {
                        if seen.insert(&tie.from) {
                            following.push(tie.from.as_str());
                            offer(&tie.from, (depth, position, *kind, &tie.key));
                        }
                    }
                }
                frontier = following;
            }
        }
    }
    let mut ordered: Vec<_> = reached.into_iter().collect();
    ordered.sort_by_key(|(category, (depth, ..))| (*depth, *category));
    ordered.truncate(rules.max_categories.saturating_sub(asked.len()));
    let reason = |(_, position, kind, _): (usize, usize, &str, &str)| {
        format!("{} {}", rules.tie_kinds[kind].label, asked[position])
    };
    Some(ordered.into_iter().map(|(category, rank)| (category.to_owned(), reason(rank))).collect())
}

/// `category_ties.Expansion.digest`: the asked categories, the added ones, and each added one's reason. How many
/// categories were cut off is not part of it. No search is widened yet, so outside the tests the code is dead.
#[cfg_attr(not(test), allow(dead_code))]
pub(super) fn expansion_digest(asked: &[String], added: &[String], reasons: &BTreeMap<String, String>) -> String {
    let texts = |texts: &[String]| J::Arr(texts.iter().map(J::str).collect());
    let reasons = reasons.iter().map(|(key, reason)| J::Arr(vec![J::str(key), J::str(reason)])).collect();
    let text = pyjson::sorted_as_written(&J::Arr(vec![texts(asked), texts(added), J::Arr(reasons)]))
        .expect("an expansion holds only text");
    short_digest(&text, DIGEST_CHARS)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn owned(texts: &[&str]) -> Vec<String> {
        texts.iter().map(|&text| text.to_owned()).collect()
    }

    fn counts(entries: &[(&str, i64)]) -> BTreeMap<String, i64> {
        entries.iter().map(|&(key, count)| (key.to_owned(), count)).collect()
    }

    /// The bounds as `category_counts.py` has them, and these ties, each as its key, kind and ends.
    fn rules(ties: &[(&str, &str, &str, &str)]) -> Rules {
        let ties: Vec<_> = ties
            .iter()
            .map(|(key, kind, from, to)| serde_json::json!({"key": key, "kind": kind, "from": from, "to": to}))
            .collect();
        serde_json::from_value(serde_json::json!({
            "max_near": 5, "most_used": 16, "pool_cap": 64, "count_seconds": 1.5, "shared_part_chars": 3,
            "one_edit_chars": 5, "max_categories": 64, "registered": [], "ties": ties,
            "tie_kinds": {"kind_of": {"label": "a kind of", "narrows": true}, "related": {"label": "related to", "narrows": false}},
        }))
        .unwrap()
    }

    fn candidate(key: &str, source: Source) -> Candidate {
        Candidate { key: key.to_owned(), source }
    }

    fn entry(category: &str, count: Option<i64>, why: &str) -> Near {
        Near { category: category.to_owned(), count, why: why.to_owned() }
    }

    #[test]
    fn the_edit_distance_counts_code_points() {
        for (left, right, distance) in [
            ("", "", 0),
            ("", "abc", 3),
            ("kitten", "sitting", 3),
            ("finding", "findings", 1),
            ("ab", "ba", 2),
            ("café", "cafe", 1),
            ("港口", "港", 1),
        ] {
            assert_eq!(edit_distance(left, right), distance, "{left} {right}");
            assert_eq!(edit_distance(right, left), distance, "{right} {left}");
        }
    }

    #[test]
    fn close_keys_share_a_whole_part_or_are_few_edits_apart() {
        for (left, right, expected) in [
            ("menu_direction", "direction", true),
            ("menu_direction", "directions_old", false),
            // A shared part counts from three characters, in code points.
            ("to_do_list_one", "abc_do_wxyzuv", false),
            ("one_abcdefgh", "one_zyxwvuts", true),
            ("né_abcdefgh", "né_zyxwvuts", false),
            // One edit up to five characters in the shorter key, two beyond.
            ("goal", "goals", true),
            ("goal", "gaols", false),
            ("goals", "goalies", false),
            ("vision", "visitor", true),
            ("vision", "visitors", false),
            ("", "a", true),
            ("éééé", "éé", false),
        ] {
            assert_eq!(close(&rules(&[]), left, right), expected, "{left} {right}");
            assert_eq!(close(&rules(&[]), right, left), expected, "{right} {left}");
        }
    }

    #[test]
    fn candidates_come_by_source_then_use_then_key_and_never_hold_an_asked_one() {
        let in_use = counts(&[("finding", 9), ("findings", 2), ("fending", 2), ("vision", 1), ("rope", 4), ("quay", 4)]);
        let ties = [
            ("sighting".to_owned(), "a kind of finding".to_owned()),
            ("vision".to_owned(), "related to finding".to_owned()),
            ("finding".to_owned(), "a kind of finding".to_owned()),
        ];
        let spelled = || Source::Spelling("finding".to_owned());
        assert_eq!(
            candidates(&rules(&[]), &owned(&["finding", "findingz"]), &in_use, &ties),
            [
                candidate("vision", Source::Tie("related to finding".to_owned())),
                candidate("sighting", Source::Tie("a kind of finding".to_owned())),
                candidate("fending", spelled()),
                candidate("findings", spelled()),
                candidate("quay", Source::Use),
                candidate("rope", Source::Use),
            ]
        );
    }

    #[test]
    fn the_most_used_places_and_the_pool_are_bounded() {
        // Twenty equally used keys, far from the asked one: the first sixteen by key join, and an asked key keeps
        // its place among them.
        let mut in_use: BTreeMap<String, i64> = (0..20).map(|at| (format!("{at:02}{at:02}{at:02}{at:02}"), 3)).collect();
        in_use.insert("harbor".to_owned(), 5);
        let pool = candidates(&rules(&[]), &owned(&["harbor"]), &in_use, &[]);
        assert_eq!(pool.len(), 15);
        assert_eq!(pool.last().unwrap().key, "14141414");

        let in_use: BTreeMap<String, i64> = (0..80).map(|at| (format!("harbor_{at:02}"), at)).collect();
        let pool = candidates(&rules(&[]), &owned(&["harbor"]), &in_use, &[]);
        assert_eq!((pool.len(), pool[0].key.as_str(), pool[63].key.as_str()), (64, "harbor_79", "harbor_16"));
    }

    #[test]
    fn near_categories_are_the_counted_ones_first_and_at_most_five() {
        let pool = [
            candidate("vision", Source::Tie("related to goal".to_owned())),
            candidate("goals", Source::Spelling("goal".to_owned())),
            candidate("goad", Source::Spelling("goal".to_owned())),
            candidate("rope", Source::Use),
            candidate("quay", Source::Use),
            candidate("tide", Source::Use),
            candidate("mast", Source::Use),
        ];
        assert_eq!(
            near(&rules(&[]), &pool, &counts(&[("goals", 1), ("goad", 4), ("rope", 0), ("tide", 2), ("mast", 2)])),
            [
                entry("goad", Some(4), "spelled like goal"),
                entry("goals", Some(1), "spelled like goal"),
                entry("mast", Some(2), "often used"),
                entry("tide", Some(2), "often used"),
                entry("vision", None, "related to goal"),
            ]
        );
        assert_eq!(near(&rules(&[]), &pool, &counts(&[])).len(), 5);
        assert_eq!(near(&rules(&[]), &[candidate("sail", Source::Tie(String::new()))], &counts(&[]))[0].why, "often used");
    }

    #[test]
    fn the_near_line_says_which_categories_have_no_count() {
        let (counted, uncounted) = (entry("goals", Some(2), ""), entry("rope", None, ""));
        for (asked, entries, tied, line) in [
            (&["goal"][..], vec![counted.clone()], false, "Categories in use near goal: goals (2)."),
            (
                &["goal", "aim"],
                vec![counted.clone(), uncounted.clone()],
                false,
                "Categories in use near goal or aim: goals (2), rope. The ones without a number were not counted in \
                 this search.",
            ),
            (
                &["goal"],
                vec![uncounted],
                true,
                "Categories in use near goal: rope. They were not counted in this search. To include the tied \
                 categories, search again with widen_categories.",
            ),
            (
                &["goal"],
                vec![counted],
                true,
                "Categories in use near goal: goals (2). To include the tied categories, search again with \
                 widen_categories.",
            ),
        ] {
            assert_eq!(near_line(&owned(asked), &entries, tied), line);
        }
    }

    #[test]
    fn the_list_line_names_five_categories_and_says_what_was_not_counted() {
        let listed = |count: i64| (0..count).map(|at| (format!("c{at}"), 9 - at)).collect::<Vec<_>>();
        for (entries, beyond, not_counted, line) in [
            (0, 0, 0, "No categories are in use in this scope."),
            (0, 0, 3, "The time ran out before any category in use was counted."),
            (1, 0, 0, "Found 1 category in use: c0 (9)."),
            (5, 0, 1, "Found 5 categories in use: c0 (9), c1 (8), c2 (7), c3 (6), c4 (5). The time ran out before 1 more \
             was counted."),
            (6, 1, 2, "Found 6 categories in use: c0 (9), c1 (8), c2 (7), c3 (6), c4 (5), and more. The time ran out \
             before 2 more were counted. 1 category less used in the vault was not counted; name them in categories to \
             count them."),
            (0, 2, 0, "No categories are in use in this scope. 2 categories less used in the vault were not counted; \
             name them in categories to count them."),
        ] {
            assert_eq!(list_line(&rules(&[]), &listed(entries), beyond, not_counted), line);
        }
    }

    /// Catches a list that cuts its pool by key, that loses count of the rest, or that names a category it counts zero times.
    #[test]
    fn a_list_counts_the_most_used_and_names_the_ones_it_found() {
        let mut in_use: BTreeMap<String, i64> = (0..66).map(|at| (format!("k{at:02}"), 1)).collect();
        in_use.insert("zeal".to_owned(), 2);
        let (pool, beyond) = list_pool(&rules(&[]), &in_use);
        assert_eq!((pool.len(), pool[0].as_str(), pool[63].as_str(), beyond), (64, "zeal", "k62", 3));
        assert_eq!(list_pool(&rules(&[]), &counts(&[("goal", 1)])), (owned(&["goal"]), 0));
        let entries = list_entries(&counts(&[("aim", 2), ("goal", 9), ("none", 0), ("act", 2)]));
        assert_eq!(entries, [("goal".to_owned(), 9), ("act".to_owned(), 2), ("aim".to_owned(), 2)]);
    }

    fn expanded(rules: &Rules, asked: &[&str]) -> Vec<(String, String)> {
        expand(rules, &owned(asked)).unwrap()
    }

    fn reasons(added: &[(&str, &str)]) -> Vec<(String, String)> {
        added.iter().map(|&(key, reason)| (key.to_owned(), reason.to_owned())).collect()
    }

    /// Catches a walk towards the broader category, one that a cycle holds, one that a related tie carries further, and a
    /// category that two ties reach under the later one's reason. Python's `_walk` gives the same for each.
    #[test]
    fn ties_add_the_narrower_and_the_related_categories_by_their_first_reach() {
        let ties = rules(&[
            ("t1", "kind_of", "direction", "path"), ("t2", "kind_of", "menu", "direction"), ("t3", "kind_of", "submenu", "menu"),
            ("t4", "kind_of", "direction", "submenu"), ("t5", "related", "direction", "vision"), ("t6", "related", "dream", "vision"),
            ("t7", "related", "menu", "direction"), ("t8", "kind_of", "submenu", "goal"),
        ]);
        assert_eq!(expanded(&ties, &["direction"]), reasons(&[
            ("menu", "a kind of direction"), ("vision", "related to direction"), ("submenu", "a kind of direction"),
        ]));
        // One step from the second asked category comes before two from the first.
        assert_eq!(expanded(&ties, &["direction", "goal"])[1], ("submenu".to_owned(), "a kind of goal".to_owned()));
        assert_eq!(expanded(&ties, &["vision"]), reasons(&[("direction", "related to vision"), ("dream", "related to vision")]));
        assert_eq!(expanded(&ties, &["rope"]), []);
        assert_eq!(expand(&Rules { ties: None, ..rules(&[]) }, &owned(&["direction"])), None);
    }

    /// Catches a cut that counts the asked categories out, or that keeps the deeper categories.
    #[test]
    fn a_search_covers_a_bounded_number_of_categories() {
        let held: Vec<(String, String)> = (0..70).map(|at| (format!("t{at}"), format!("k{at:02}"))).collect();
        let mut ties: Vec<(&str, &str, &str, &str)> =
            held.iter().map(|(tie, key)| (tie.as_str(), "kind_of", key.as_str(), "finding")).collect();
        ties.push(("a", "kind_of", "a", "k00"));
        let added = expanded(&rules(&ties), &["finding", "fact"]);
        assert_eq!((added.len(), added[0].0.as_str(), added[61].0.as_str()), (62, "k00", "k61"));
    }

    /// The frozen values of `tests/test_search_token_vectors.py`, from the ties that give each expansion.
    #[test]
    fn an_expansion_of_ties_has_the_frozen_digest() {
        for (asked, ties, digest) in [
            (&["finding"][..], &[][..], "2cea6f8c38c55b35"),
            (&["finding"], &[("a", "kind_of", "sighting", "finding")], "3d86387d96094d9c"),
            (&["goal"], &[("a", "related", "goal", "vision")], "5dfd2da741854fac"),
            (&["café", "港口"], &[("a", "kind_of", "naïve", "café")], "c3cf137da81cae0c"),
        ] {
            let added = expanded(&rules(ties), asked);
            let keys: Vec<String> = added.iter().map(|(key, _)| key.clone()).collect();
            assert_eq!(expansion_digest(&owned(asked), &keys, &added.into_iter().collect()), digest);
        }
    }

    /// The frozen values of `tests/test_search_token_vectors.py`.
    #[test]
    fn a_tie_expansion_digest_is_frozen() {
        for (asked, added, digest) in [
            (&["finding"][..], &[][..], "2cea6f8c38c55b35"),
            (&["finding"], &[("sighting", "a kind of finding")], "3d86387d96094d9c"),
            (&["goal"], &[("vision", "related to goal")], "5dfd2da741854fac"),
            (&["café", "港口"], &[("naïve", "a kind of café")], "c3cf137da81cae0c"),
            (
                &["direction", "level_2"],
                &[("menu_direction", "a kind of direction"), ("level_3", "a kind of level_2")],
                "d27591df19446d1b",
            ),
        ] {
            let keys: Vec<&str> = added.iter().map(|&(key, _)| key).collect();
            let reasons = added.iter().map(|&(key, reason)| (key.to_owned(), reason.to_owned())).collect();
            assert_eq!(expansion_digest(&owned(asked), &owned(&keys), &reasons), digest);
        }
    }
}
