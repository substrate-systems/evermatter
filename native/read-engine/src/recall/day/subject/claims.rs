//! The words by which a manifest claims a turn (`record_governance.declared_claims`), before the fold that makes one
//! word of a plural and its singular. The worker sends each word that folds onto a word of the turn, so no fold is
//! ported.

use std::collections::HashSet;

use crate::search::words::{self, foreign, letter_or_number, mark, portable, unspaced};
use crate::yaml::Y;

/// `structured_collections._CLAIM_LISTS`, and `match`, which claims no turn.
const LISTS: [&str; 4] = ["tags", "terms", "entity_types", "evidence_kinds"];
const MATCH: &str = "match";
/// `structured_collections._MAX_CLAIMS_PER_LIST`.
const MOST: usize = 24;

/// The words of a manifest's `claims`. None where Python refuses it, or folds a character that the port does not.
pub fn declared(value: Option<&Y>) -> Option<HashSet<String>> {
    let lists = match value {
        None | Some(Y::Null) => return Some(HashSet::new()),
        Some(Y::Map(lists)) => lists,
        Some(_) => return None,
    };
    let mut found = HashSet::new();
    for (name, list) in lists {
        if name == MATCH {
            continue;
        }
        let Y::Seq(claims) = list else {
            return None;
        };
        if !LISTS.contains(&name.as_str()) || claims.len() > MOST {
            return None;
        }
        for claim in claims {
            let Y::Str(claim) = claim else {
                return None;
            };
            split(claim, &mut found)?;
        }
    }
    Some(found)
}

/// `text_scripts.comparison_words`. A word that no turn holds is left out: a turn with a word in a script without
/// spaces, or with a Greek, a Cyrillic or an Armenian letter, is not ported. Python's fold of plurals takes no such
/// letter out of a word, so it makes none of these a word of a turn.
fn split(claim: &str, found: &mut HashSet<String>) -> Option<()> {
    let text = words::separated(&words::folded(claim));
    if !foreign(claim) || !foreign(&text) || words::folded(&text) != text {
        return None;
    }
    let mut word = String::new();
    for c in text.chars().chain([' ']) {
        let part = letter_or_number(c) && !unspaced(c) || !word.is_empty() && !c.is_ascii() && mark(c);
        if part {
            word.push(c);
        } else if !word.is_empty() {
            let whole = std::mem::take(&mut word);
            if portable(&whole) {
                found.insert(whole);
            }
        }
    }
    Some(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a claim whose words the turn holds and that is missed for its case, its hyphen or its script.
    #[test]
    fn a_claim_is_the_words_that_a_turn_can_hold() {
        let list = |words: &[&str]| Y::Seq(words.iter().map(|word| Y::Str((*word).to_owned())).collect());
        let claims = |lists: Vec<(&str, Y)>| {
            declared(Some(&Y::Map(lists.into_iter().map(|(name, list)| (name.to_owned(), list)).collect())))
        };
        let held = claims(vec![
            ("tags", list(&["Mooring-Fees", "caf\u{e9}\u{2122}"])),
            ("terms", list(&["\u{6f6e}tide", "2nd_quay", "slip\u{20dd}way"])),
            (MATCH, Y::Null),
        ]);
        let mut held: Vec<String> = held.unwrap().into_iter().collect();
        held.sort();
        assert_eq!(held, ["2nd", "caf\u{e9}tm", "fees", "mooring", "quay", "slip", "tide", "way"]);
        assert_eq!(declared(None), Some(HashSet::new()));
        // Catches one word in another script that takes the whole ledger, and so every recall, to Python.
        let mixed = claims(vec![("terms", list(&["\u{43f}\u{440}\u{438}\u{447}\u{430}\u{43b} tide", "\u{3b1}\u{3c1}\u{3c7}\u{3ae}", "k\u{433}"]))]);
        assert_eq!(mixed, Some(HashSet::from(["tide".to_owned()])));
        // Unicode 18 added this mark, which the two sides may cut in another way.
        assert_eq!(claims(vec![("terms", list(&["tide\u{558}"]))]), None);
        assert_eq!(claims(vec![("words", list(&["tide"]))]), None);
        assert_eq!(claims(vec![("tags", Y::Str("tide".to_owned()))]), None);
    }
}
