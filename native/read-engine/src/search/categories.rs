//! The near categories of a short category search, the first line of a list of categories (`category_counts.py`) and
//! the digest of a tie expansion (`category_ties.Expansion.digest`). Pure functions: the caller reads the store.
//!
//! No search calls this yet, so outside the tests the code is dead.
#![cfg_attr(not(test), allow(dead_code))]

use std::cmp::Reverse;
use std::collections::{BTreeMap, HashSet};

use crate::json::J;
use crate::recall::pyjson;

use super::paging::{short_digest, DIGEST_CHARS};

/// The most near categories one reply names.
const MAX_NEAR: usize = 5;
/// How many of the vault's most used categories join the candidates.
const MOST_USED: usize = 16;
/// The most candidates one request counts (`structured_filters.MAX_LIST_VALUES`).
const POOL_CAP: usize = 64;
/// The shortest whole underscore-separated part that makes two keys close.
const SHARED_PART_CHARS: usize = 3;
/// The longest shorter key that one edit makes close; a longer pair is close within two.
const ONE_EDIT_CHARS: usize = 5;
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
pub(super) fn close(left: &str, right: &str) -> bool {
    let long = |part: &&str| part.chars().count() >= SHARED_PART_CHARS;
    if left.split('_').filter(long).any(|part| right.split('_').any(|other| other == part)) {
        return true;
    }
    let shorter = left.chars().count().min(right.chars().count());
    let allowed = if shorter <= ONE_EDIT_CHARS { 1 } else { 2 };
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

/// `category_counts.candidates`: the pool of a short search for the resolved keys `asked`, at most `POOL_CAP`.
/// `in_use` is each category's count in the vault; `ties` is each category that a tie adds, with its reason.
/// The caller passes each key of `ties` once, in the order the ties reach them, because Python takes a dict.
pub(super) fn candidates(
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
        if let Some(near) = asked.iter().find(|category| close(key, category)) {
            offer(key, Source::Spelling(near.clone()));
        }
    }
    // The map's keys ascend and the sort is stable, so equal counts stay in key order.
    let mut used: Vec<(&String, i64)> = in_use.iter().map(|(key, count)| (key, *count)).collect();
    used.sort_by_key(|(_, count)| Reverse(*count));
    for (key, _) in used.into_iter().take(MOST_USED) {
        offer(key, Source::Use);
    }
    let used = |key: &str| in_use.get(key).copied().unwrap_or(0);
    chosen.sort_by(|left, right| {
        let order = |item: &Candidate| (item.source.rank(), Reverse(used(&item.key)));
        order(left).cmp(&order(right)).then_with(|| left.key.cmp(&right.key))
    });
    chosen.truncate(POOL_CAP);
    chosen
}

/// One near category of a reply. `count` is None when it was not counted.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Near {
    pub category: String,
    pub count: Option<i64>,
    pub why: String,
}

/// `category_counts.near`: the counted candidates, then the ones that were not counted, at most `MAX_NEAR`. A
/// candidate that the request counts zero times is left out.
pub(super) fn near(pool: &[Candidate], counts: &BTreeMap<String, i64>) -> Vec<Near> {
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
        .take(MAX_NEAR)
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

/// `category_counts.list_line`: the first line of a list of categories. `entries` is each counted category with its
/// count, `beyond` how many less used ones were not counted, `not_counted` how many the time did not reach.
pub(super) fn list_line(entries: &[(String, i64)], beyond: usize, not_counted: usize) -> String {
    let was = |count: usize| if count == 1 { "was" } else { "were" };
    let noun = |count: usize| if count == 1 { "category" } else { "categories" };
    let mut line = if !entries.is_empty() {
        let shown: Vec<String> =
            entries.iter().take(MAX_NEAR).map(|(category, count)| format!("{category} ({count})")).collect();
        let more = if entries.len() > MAX_NEAR { ", and more" } else { "" };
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

/// `category_ties.Expansion.digest`: the asked categories, the added ones, and each added one's reason. How many
/// categories were cut off is not part of it.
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
            assert_eq!(close(left, right), expected, "{left} {right}");
            assert_eq!(close(right, left), expected, "{right} {left}");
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
            candidates(&owned(&["finding", "findingz"]), &in_use, &ties),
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
        let pool = candidates(&owned(&["harbor"]), &in_use, &[]);
        assert_eq!(pool.len(), MOST_USED - 1);
        assert_eq!(pool.last().unwrap().key, "14141414");

        let in_use: BTreeMap<String, i64> = (0..80).map(|at| (format!("harbor_{at:02}"), at)).collect();
        let pool = candidates(&owned(&["harbor"]), &in_use, &[]);
        assert_eq!((pool.len(), pool[0].key.as_str(), pool[63].key.as_str()), (POOL_CAP, "harbor_79", "harbor_16"));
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
            near(&pool, &counts(&[("goals", 1), ("goad", 4), ("rope", 0), ("tide", 2), ("mast", 2)])),
            [
                entry("goad", Some(4), "spelled like goal"),
                entry("goals", Some(1), "spelled like goal"),
                entry("mast", Some(2), "often used"),
                entry("tide", Some(2), "often used"),
                entry("vision", None, "related to goal"),
            ]
        );
        assert_eq!(near(&pool, &counts(&[])).len(), MAX_NEAR);
        assert_eq!(near(&[candidate("sail", Source::Tie(String::new()))], &counts(&[]))[0].why, "often used");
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
            assert_eq!(list_line(&listed(entries), beyond, not_counted), line);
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
