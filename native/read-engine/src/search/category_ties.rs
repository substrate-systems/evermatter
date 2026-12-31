//! Which categories a widened search adds to the asked ones (`category_ties.py`): the vault's accepted ties, each kind
//! followed by its own direction and reach.

use std::collections::{BTreeMap, HashMap, HashSet};

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::pyjson;

use super::paging::{short_digest, DIGEST_CHARS};

/// `read_engine_search_state._category_ties`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Config {
    /// The kinds of ties in the order of their keys, or None when the worker could not read the vault's ties.
    kinds: Option<Vec<Kind>>,
    /// Why a search that ranks by its words adds no category, and why a long list adds none, each a whole sentence.
    pub ranked: String,
    pub too_long: String,
    /// The most categories that a search grows to by the ones that ties add (`category_ties.MAX_CATEGORIES`).
    most_categories: usize,
}

impl Config {
    /// What the ties add to the resolved categories `asked`.
    pub fn expansion(&self, asked: &[String]) -> Result<Expansion, Reason> {
        self.kinds.as_ref().map(|kinds| Expansion::of(asked, kinds, self.most_categories)).ok_or(Reason::NotPorted)
    }
}

/// The accepted ties of one kind.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Kind {
    /// What the reason of an added category starts with.
    label: String,
    /// Whether an asked category adds only its narrower ones, and theirs. Else each end of a tie adds the other.
    directed: bool,
    /// The two resolved categories of each tie, the narrower one first, in the order of the ties' keys.
    ties: Vec<(String, String)>,
}

/// `category_ties.Expansion`.
#[derive(Clone, Debug, Default, PartialEq)]
pub(super) struct Expansion {
    /// The asked categories in the caller's order, each once.
    pub asked: Vec<String>,
    /// The ones that ties add, the nearest first.
    pub added: Vec<String>,
    /// Why each of these is added.
    reasons: BTreeMap<String, String>,
    /// How many more the bound left out, and that bound.
    pub left_out: usize,
    most: usize,
}

impl Expansion {
    /// `category_ties._walk`.
    fn of<'k>(asked: &[String], kinds: &'k [Kind], most: usize) -> Expansion {
        // How each category is first reached: the depth, then the places of the asked category, the kind and the tie.
        let mut reached: HashMap<&'k str, [usize; 4]> = HashMap::new();
        let mut offer = |category: &'k str, rank: [usize; 4]| {
            if !asked.iter().any(|one| one == category) {
                reached.entry(category).and_modify(|held| *held = rank.min(*held)).or_insert(rank);
            }
        };
        for (at, kind) in kinds.iter().enumerate() {
            for (position, start) in asked.iter().enumerate() {
                let start = start.as_str();
                if !kind.directed {
                    for (tie, (one, other)) in kind.ties.iter().enumerate() {
                        if one == start {
                            offer(other.as_str(), [1, position, at, tie]);
                        } else if other == start {
                            offer(one.as_str(), [1, position, at, tie]);
                        }
                    }
                    continue;
                }
                let (mut seen, mut nodes, mut depth) = (HashSet::from([start]), vec![start], 0);
                while !nodes.is_empty() {
                    depth += 1;
                    let mut following = Vec::new();
                    for node in nodes {
                        for (tie, (narrower, broader)) in kind.ties.iter().enumerate() {
                            if broader == node && seen.insert(narrower.as_str()) {
                                following.push(narrower.as_str());
                                offer(narrower.as_str(), [depth, position, at, tie]);
                            }
                        }
                    }
                    nodes = following;
                }
            }
        }
        let mut ordered: Vec<(usize, &str)> = reached.iter().map(|(category, rank)| (rank[0], *category)).collect();
        ordered.sort_unstable();
        let room = most.saturating_sub(asked.len());
        let left_out = ordered.len().saturating_sub(room);
        ordered.truncate(room);
        let reason = |category: &str| {
            let [_, position, kind, _] = reached[category];
            format!("{} {}", kinds[kind].label, asked[position])
        };
        Expansion {
            asked: asked.to_vec(),
            added: ordered.iter().map(|(_, category)| (*category).to_owned()).collect(),
            reasons: ordered.iter().map(|(_, category)| ((*category).to_owned(), reason(category))).collect(),
            left_out,
            most,
        }
    }

    /// 0 for a unit that holds an asked category, else 1.
    pub fn tier(&self, categories: &[String]) -> i64 {
        i64::from(!categories.iter().any(|category| self.asked.contains(category)))
    }

    /// Why a tie adds `category`, or None when none does.
    pub fn why(&self, category: &str) -> Option<&String> {
        self.reasons.get(category)
    }

    /// `Expansion.reason`: why a unit with these categories is in the list, or None when it holds an asked one.
    pub fn reason(&self, categories: &[String]) -> Option<&String> {
        if self.tier(categories) == 0 { None } else { categories.iter().find_map(|category| self.why(category)) }
    }

    /// `Expansion.digest`: what decides the tiers of a list.
    pub fn digest(&self) -> Result<String, Reason> {
        let list = |names: &[String]| J::Arr(names.iter().map(J::str).collect());
        let reasons = self.reasons.iter().map(|(category, reason)| J::Arr(vec![J::str(category), J::str(reason)]));
        let text = pyjson::sorted_as_written(&J::Arr(vec![list(&self.asked), list(&self.added), J::Arr(reasons.collect())]))?;
        Ok(short_digest(&text, DIGEST_CHARS))
    }

    /// What the first line says of the categories that the bound left out (`commands.op_find`).
    pub fn note(&self) -> Option<String> {
        let were = if self.left_out == 1 { "category was" } else { "categories were" };
        (self.left_out > 0).then(|| {
            format!(
                "{} tied {were} left out, because a widened search covers at most {} categories.",
                self.left_out, self.most
            )
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn kind(label: &str, directed: bool, ties: &[(&str, &str)]) -> Kind {
        let ties = ties.iter().map(|(one, other)| ((*one).to_owned(), (*other).to_owned())).collect();
        Kind { label: label.to_owned(), directed, ties }
    }

    fn expansion(asked: &[&str], kinds: &[Kind]) -> Expansion {
        Expansion::of(&asked.iter().map(|one| (*one).to_owned()).collect::<Vec<_>>(), kinds, 64)
    }

    /// A drawn vault seldom ties more categories than a search covers.
    #[test]
    fn the_bound_keeps_the_nearest_categories_and_counts_the_others() {
        let names: Vec<String> = (0..70).map(|at| format!("part_{at:02}")).collect();
        let ties: Vec<(&str, &str)> = names.iter().map(|name| (name.as_str(), "whole")).chain([("far", "part_00")]).collect();
        let kinds = [kind("a kind of", true, &ties)];
        let found = expansion(&["whole"], &kinds);
        assert_eq!((found.added.len(), found.left_out), (63, 8));
        assert_eq!(found.added[..2], ["part_00", "part_01"]);
        assert_eq!(
            found.note().as_deref(),
            Some("8 tied categories were left out, because a widened search covers at most 64 categories.")
        );
        let kinds = [kind("a kind of", true, &ties[..64])];
        let found = expansion(&["whole"], &kinds);
        assert!(found.note().is_some_and(|note| note.starts_with("1 tied category was left out,")));
    }

    #[test]
    fn a_category_keeps_the_nearest_way_to_it() {
        let kinds = [
            kind("a kind of", true, &[("wharf", "quay"), ("quay", "harbour"), ("harbour", "wharf"), ("harbour", "harbour")]),
            kind("related to", false, &[("wharf", "harbour"), ("tide", "quay")]),
        ];
        let found = expansion(&["harbour"], &kinds);
        assert_eq!(found.added, ["quay", "wharf"]);
        assert_eq!(found.why("wharf").map(String::as_str), Some("related to harbour"));
        assert_eq!(found.tier(&["wharf".to_owned(), "harbour".to_owned()]), 0);
        assert_eq!(found.reason(&["wharf".to_owned(), "harbour".to_owned()]), None);
        assert_eq!(found.reason(&["sand".to_owned(), "quay".to_owned()]).map(String::as_str), Some("a kind of harbour"));
    }
}
