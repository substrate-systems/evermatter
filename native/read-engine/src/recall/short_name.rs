//! The short names that a caller which asks for its focus alone may use (`working_set_index.derived_short_name` and
//! `working_set_resolve.audience_view`).
//!
//! The index gives an anchor called "Name (what it is)" the alias "name" only while no other anchor has that name. For
//! such a request the worker looks again at what the index holds now, and gives the alias back.

use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

use regex::Regex;

use crate::search::query::space;

use super::anchors::{Anchor, Anchors};
use super::tokens::{name, singular, tokens};
use super::turn::{letter, Language};

/// `working_set_index.RARE_TERM_MAX_ANCHORS`: how many anchors may share a word of such a name. The vault's conventions
/// do not change it here.
pub(super) const MOST_SHARING: i64 = 3;
const MOST_WORDS: usize = 3;
const LONGEST_WORD: usize = 48;
const LEAST_LETTERS: usize = 2;
const LEAST_CHARACTERS: usize = 3;

/// The name before what the title says of it, in brackets or behind a dash.
fn of(title: &str, stopword: impl Fn(&str) -> bool) -> Option<String> {
    static QUALIFIED: LazyLock<[Regex; 2]> = LazyLock::new(|| {
        [
            r"^(.+?)[\s\x1c-\x1f]*\([^()]*\)[\s\x1c-\x1f]*$",
            r"^(.+?)[\s\x1c-\x1f]+[-\x{2013}\x{2014}][\s\x1c-\x1f]+[^\s\x1c-\x1f].*$",
        ]
        .map(|pattern| Regex::new(pattern).expect("a pattern"))
    });
    let title = title.trim_matches(space);
    let lead = QUALIFIED.iter().find_map(|pattern| pattern.captures(title))?.get(1)?.as_str().trim_matches(space);
    if lead.contains('.') || lead.starts_with('_') {
        return None;
    }
    let words = tokens(&name(lead));
    let telling = |word: &String| {
        word.chars().count() <= LONGEST_WORD && word.chars().filter(|c| letter(*c)).count() >= LEAST_LETTERS
    };
    let names = (1..=MOST_WORDS).contains(&words.len())
        && words.iter().all(telling)
        && !words.iter().all(|word| stopword(word));
    let short = words.join(" ");
    (names && short.chars().count() >= LEAST_CHARACTERS).then_some(short)
}

/// The short names among `said` that one anchor alone can have and does not have yet, by the anchor's place.
pub fn restored(anchors: &Anchors, said: &HashSet<String>, language: &Language) -> HashMap<usize, String> {
    let mut owners: HashMap<String, Vec<usize>> = HashMap::new();
    for (at, row) in anchors.rows.iter().enumerate() {
        let short = of(&row.title, |word| language.stopword(word)).map(|short| name(&short));
        if let Some(short) = short.filter(|short| said.contains(short)) {
            owners.entry(short).or_default().push(at);
        }
    }
    let rare = |word: &String| anchors.term_counts.get(&singular(word)).copied().unwrap_or(0) <= MOST_SHARING;
    let mut restored = HashMap::new();
    for (short, owners) in owners {
        let [at] = owners[..] else { continue };
        let named = |row: &Anchor| [&row.title].into_iter().chain(&row.aliases).any(|written| name(written) == short);
        let taken = anchors.rows.iter().enumerate().any(|(other, row)| other != at && named(row));
        if !taken && !anchors.rows[at].aliases.contains(&short) && tokens(&short).iter().all(rare) {
            restored.insert(at, short);
        }
    }
    restored
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A name that the worker does not take from a title would let a turn reach an anchor that it does not name.
    #[test]
    fn a_title_gives_the_name_before_its_qualifier() {
        let of = |title: &str| of(title, |word| ["the", "and"].contains(&word));
        for (title, short) in [
            ("Kelp barge (the old one)", Some("kelp barge")),
            ("  Kelp   Barge \u{2014} north pier - east ", Some("kelp barge")),
            ("Kelp-barge (old)", Some("kelp-barge")),
            ("Kelp barge", None),
            ("Kelp barge -north", None),
            ("Kelp (old) barge", None),
            ("barge.md (old)", None),
            ("_barge (old)", None),
            ("The kelp barge crew (old)", None),
            ("The and (old)", None),
            ("Q3 kelp (old)", None),
            ("2026 (old)", None),
            ("(old)", None),
        ] {
            assert_eq!(of(title).as_deref(), short, "{title}");
        }
    }
}
