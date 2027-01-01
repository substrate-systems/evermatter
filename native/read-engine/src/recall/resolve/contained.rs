//! `working_set_resolve._contained_names` for scripts written without spaces.

use std::collections::{HashMap, HashSet};

use super::{script, Lexicon, Reason};
use crate::recall::short_name::MOST_SHARING;

pub(super) struct Runs(Vec<(usize, String)>);

impl Runs {
    pub(super) fn of(rows: &[Lexicon]) -> Self {
        // A name wholly in one script can occur only within a run of that class, even in a mixed token.
        let names = rows.iter().enumerate().flat_map(|(at, row)| row.names.iter().map(move |name| (at, name)));
        Self(names.filter(|(_, name)| name.chars().nth(1).is_some() && script(name).is_some())
            .map(|(at, name)| (at, name.clone())).collect())
    }

    pub(super) fn contained(&self, tokens: &[String], counts: &HashMap<String, i64>) -> Result<HashSet<usize>, Reason> {
        let mut found = Vec::new();
        for group in self.0.chunk_by(|a, b| a.0 == b.0) {
            let mut best = None;
            let mut longest = 0;
            let mut tied = false;
            for (at, name) in group {
                if !tokens.iter().any(|token| token != name && token.contains(name)) {
                    continue;
                }
                let length = name.chars().count();
                if length >= longest {
                    tied = length == longest;
                    longest = length;
                    best = Some((*at, name));
                }
            }
            // Python takes the first longest name in a set. Its order is private to the worker.
            if tied {
                return Err(Reason::NotPorted);
            }
            if let Some((at, name)) = best {
                for (pos, token) in tokens.iter().enumerate().filter(|(_, token)| *token != name) {
                    for start in occurrences(token, name) {
                        found.push((pos, start, std::cmp::Reverse(start + name.len()), at, name));
                    }
                }
            }
        }

        // At equal starts the widest span comes first. Even a common name consumes shorter names,
        // but two anchors sharing the very same span must both survive.
        found.sort_unstable();
        let mut widest = None;
        let mut rare = HashSet::new();
        for (pos, start, std::cmp::Reverse(end), at, name) in found {
            if let Some((other, low, high)) = widest {
                if other == pos && high >= end && (low < start || high > end) {
                    continue;
                }
            }
            widest = Some((pos, start, end));
            if counts.get(name).is_some_and(|count| *count <= MOST_SHARING) {
                rare.insert(at);
            }
        }
        Ok(rare)
    }
}

/// A second occurrence can begin before the first ends.
fn occurrences<'a>(token: &'a str, name: &'a str) -> impl Iterator<Item = usize> + 'a {
    token.char_indices().map(|(at, _)| at).filter(move |&at| token[at..].starts_with(name))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_strictly_wider_occurrence_consumes_a_name_even_when_common() {
        let runs = Runs(vec![(0, "雲雲".into()), (1, "雲雲".into()), (2, "帆雲雲".into())]);
        let counts = HashMap::from([("雲雲".into(), 2), ("帆雲雲".into(), MOST_SHARING + 1)]);
        let read = |word: &str| runs.contained(&[word.into()], &counts).unwrap();
        assert!(read("帆雲雲亭").is_empty());
        assert_eq!(read("帆雲雲雲"), HashSet::from([0, 1]));
        assert_eq!(read("帆雲雲"), HashSet::from([0, 1]));
        assert!(read("雲雲").is_empty());
    }

    #[test]
    fn the_longest_alias_counts_by_character_and_a_tie_goes_back() {
        let runs = Runs(vec![(0, "𠀀𠀀𠀀𠀀".into()), (0, "雲雲雲雲雲".into()), (0, "帆帆帆帆".into())]);
        let counts = HashMap::from([("𠀀𠀀𠀀𠀀".into(), 1)]);
        let read = |word: &str| runs.contained(&[word.into()], &counts);
        assert!(read("𠀀𠀀𠀀𠀀雲雲雲雲雲").unwrap().is_empty());
        assert_eq!(read("𠀀𠀀𠀀𠀀帆帆帆帆"), Err(Reason::NotPorted));
    }
}
