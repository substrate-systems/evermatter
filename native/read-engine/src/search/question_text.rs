//! Text used by a search question. The catalogue's tokenizer reads NFKC and full case folding,
//! while literal matching reads Python's lower case and whitespace.

use unicode_normalization::UnicodeNormalization;
use unicode_properties::{GeneralCategoryGroup, UnicodeGeneralCategory};

use crate::{fold, protocol::Reason};

/// Still shared by workers that run with different Unicode releases. New assignments and the two
/// reclassified characters can change a word edge or the context of a capital sigma.
pub fn check(text: &str) -> Result<(), Reason> {
    if text.chars().any(|c| !fold::settled(c) || matches!(c, '\u{1171e}' | '\u{295}')) {
        return Err(Reason::QuestionUnicodeVersion);
    }
    Ok(())
}

pub fn casefold(text: &str) -> String {
    if text.is_ascii() {
        return text.to_ascii_lowercase();
    }
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        // Cherokee folds towards its uppercase block, unlike the other scripts.
        if matches!(c, '\u{13a0}'..='\u{13ff}' | '\u{ab70}'..='\u{abbf}') {
            out.extend(c.to_uppercase());
            continue;
        }
        match FOLD_EXCEPTIONS.binary_search_by_key(&c, |(key, _)| *key) {
            Ok(at) => out.push_str(FOLD_EXCEPTIONS[at].1),
            Err(_) => out.extend(c.to_lowercase()),
        }
    }
    out
}

pub fn nfkc_fold(text: &str) -> String {
    casefold(&text.nfkc().collect::<String>())
}

/// Only a whole spaced word whose letters are all in one of these scripts calls a foreign Snowball
/// stemmer. Digits and marks do not vote, and a switch between scripts can leave the word unchanged.
pub fn needs_stemmer(word: &str) -> bool {
    let script = |c: char| match c as u32 {
        0x0400..=0x052f | 0x1c80..=0x1c8f | 0x2de0..=0x2dff | 0xa640..=0xa69f | 0x1e030..=0x1e08f => 1,
        0x0370..=0x03ff | 0x1f00..=0x1fff => 2,
        0x0530..=0x058f | 0xfb13..=0xfb17 => 3,
        _ => 0,
    };
    let mut letters = word.chars().filter(|c| c.general_category_group() == GeneralCategoryGroup::Letter);
    let first = letters.next().map_or(0, script);
    first != 0 && letters.all(|c| script(c) == first)
}

// Full, non-Turkic case fold entries that differ from str.lower() on a single scalar.
// Generated in code point order with chr(i).casefold() != chr(i).lower() under Unicode 15.0,
// omitting Cherokee, whose fold is given above.
// The exhaustive Python comparison in native/test_search_parity.py checks the resulting fold.
const FOLD_EXCEPTIONS: &[(char, &str)] = &[
    ('\u{b5}', "\u{3bc}"),
    ('\u{df}', "\u{73}\u{73}"),
    ('\u{149}', "\u{2bc}\u{6e}"),
    ('\u{17f}', "\u{73}"),
    ('\u{1f0}', "\u{6a}\u{30c}"),
    ('\u{345}', "\u{3b9}"),
    ('\u{390}', "\u{3b9}\u{308}\u{301}"),
    ('\u{3b0}', "\u{3c5}\u{308}\u{301}"),
    ('\u{3c2}', "\u{3c3}"),
    ('\u{3d0}', "\u{3b2}"),
    ('\u{3d1}', "\u{3b8}"),
    ('\u{3d5}', "\u{3c6}"),
    ('\u{3d6}', "\u{3c0}"),
    ('\u{3f0}', "\u{3ba}"),
    ('\u{3f1}', "\u{3c1}"),
    ('\u{3f5}', "\u{3b5}"),
    ('\u{587}', "\u{565}\u{582}"),
    ('\u{1c80}', "\u{432}"),
    ('\u{1c81}', "\u{434}"),
    ('\u{1c82}', "\u{43e}"),
    ('\u{1c83}', "\u{441}"),
    ('\u{1c84}', "\u{442}"),
    ('\u{1c85}', "\u{442}"),
    ('\u{1c86}', "\u{44a}"),
    ('\u{1c87}', "\u{463}"),
    ('\u{1c88}', "\u{a64b}"),
    ('\u{1e96}', "\u{68}\u{331}"),
    ('\u{1e97}', "\u{74}\u{308}"),
    ('\u{1e98}', "\u{77}\u{30a}"),
    ('\u{1e99}', "\u{79}\u{30a}"),
    ('\u{1e9a}', "\u{61}\u{2be}"),
    ('\u{1e9b}', "\u{1e61}"),
    ('\u{1e9e}', "\u{73}\u{73}"),
    ('\u{1f50}', "\u{3c5}\u{313}"),
    ('\u{1f52}', "\u{3c5}\u{313}\u{300}"),
    ('\u{1f54}', "\u{3c5}\u{313}\u{301}"),
    ('\u{1f56}', "\u{3c5}\u{313}\u{342}"),
    ('\u{1f80}', "\u{1f00}\u{3b9}"),
    ('\u{1f81}', "\u{1f01}\u{3b9}"),
    ('\u{1f82}', "\u{1f02}\u{3b9}"),
    ('\u{1f83}', "\u{1f03}\u{3b9}"),
    ('\u{1f84}', "\u{1f04}\u{3b9}"),
    ('\u{1f85}', "\u{1f05}\u{3b9}"),
    ('\u{1f86}', "\u{1f06}\u{3b9}"),
    ('\u{1f87}', "\u{1f07}\u{3b9}"),
    ('\u{1f88}', "\u{1f00}\u{3b9}"),
    ('\u{1f89}', "\u{1f01}\u{3b9}"),
    ('\u{1f8a}', "\u{1f02}\u{3b9}"),
    ('\u{1f8b}', "\u{1f03}\u{3b9}"),
    ('\u{1f8c}', "\u{1f04}\u{3b9}"),
    ('\u{1f8d}', "\u{1f05}\u{3b9}"),
    ('\u{1f8e}', "\u{1f06}\u{3b9}"),
    ('\u{1f8f}', "\u{1f07}\u{3b9}"),
    ('\u{1f90}', "\u{1f20}\u{3b9}"),
    ('\u{1f91}', "\u{1f21}\u{3b9}"),
    ('\u{1f92}', "\u{1f22}\u{3b9}"),
    ('\u{1f93}', "\u{1f23}\u{3b9}"),
    ('\u{1f94}', "\u{1f24}\u{3b9}"),
    ('\u{1f95}', "\u{1f25}\u{3b9}"),
    ('\u{1f96}', "\u{1f26}\u{3b9}"),
    ('\u{1f97}', "\u{1f27}\u{3b9}"),
    ('\u{1f98}', "\u{1f20}\u{3b9}"),
    ('\u{1f99}', "\u{1f21}\u{3b9}"),
    ('\u{1f9a}', "\u{1f22}\u{3b9}"),
    ('\u{1f9b}', "\u{1f23}\u{3b9}"),
    ('\u{1f9c}', "\u{1f24}\u{3b9}"),
    ('\u{1f9d}', "\u{1f25}\u{3b9}"),
    ('\u{1f9e}', "\u{1f26}\u{3b9}"),
    ('\u{1f9f}', "\u{1f27}\u{3b9}"),
    ('\u{1fa0}', "\u{1f60}\u{3b9}"),
    ('\u{1fa1}', "\u{1f61}\u{3b9}"),
    ('\u{1fa2}', "\u{1f62}\u{3b9}"),
    ('\u{1fa3}', "\u{1f63}\u{3b9}"),
    ('\u{1fa4}', "\u{1f64}\u{3b9}"),
    ('\u{1fa5}', "\u{1f65}\u{3b9}"),
    ('\u{1fa6}', "\u{1f66}\u{3b9}"),
    ('\u{1fa7}', "\u{1f67}\u{3b9}"),
    ('\u{1fa8}', "\u{1f60}\u{3b9}"),
    ('\u{1fa9}', "\u{1f61}\u{3b9}"),
    ('\u{1faa}', "\u{1f62}\u{3b9}"),
    ('\u{1fab}', "\u{1f63}\u{3b9}"),
    ('\u{1fac}', "\u{1f64}\u{3b9}"),
    ('\u{1fad}', "\u{1f65}\u{3b9}"),
    ('\u{1fae}', "\u{1f66}\u{3b9}"),
    ('\u{1faf}', "\u{1f67}\u{3b9}"),
    ('\u{1fb2}', "\u{1f70}\u{3b9}"),
    ('\u{1fb3}', "\u{3b1}\u{3b9}"),
    ('\u{1fb4}', "\u{3ac}\u{3b9}"),
    ('\u{1fb6}', "\u{3b1}\u{342}"),
    ('\u{1fb7}', "\u{3b1}\u{342}\u{3b9}"),
    ('\u{1fbc}', "\u{3b1}\u{3b9}"),
    ('\u{1fbe}', "\u{3b9}"),
    ('\u{1fc2}', "\u{1f74}\u{3b9}"),
    ('\u{1fc3}', "\u{3b7}\u{3b9}"),
    ('\u{1fc4}', "\u{3ae}\u{3b9}"),
    ('\u{1fc6}', "\u{3b7}\u{342}"),
    ('\u{1fc7}', "\u{3b7}\u{342}\u{3b9}"),
    ('\u{1fcc}', "\u{3b7}\u{3b9}"),
    ('\u{1fd2}', "\u{3b9}\u{308}\u{300}"),
    ('\u{1fd3}', "\u{3b9}\u{308}\u{301}"),
    ('\u{1fd6}', "\u{3b9}\u{342}"),
    ('\u{1fd7}', "\u{3b9}\u{308}\u{342}"),
    ('\u{1fe2}', "\u{3c5}\u{308}\u{300}"),
    ('\u{1fe3}', "\u{3c5}\u{308}\u{301}"),
    ('\u{1fe4}', "\u{3c1}\u{313}"),
    ('\u{1fe6}', "\u{3c5}\u{342}"),
    ('\u{1fe7}', "\u{3c5}\u{308}\u{342}"),
    ('\u{1ff2}', "\u{1f7c}\u{3b9}"),
    ('\u{1ff3}', "\u{3c9}\u{3b9}"),
    ('\u{1ff4}', "\u{3ce}\u{3b9}"),
    ('\u{1ff6}', "\u{3c9}\u{342}"),
    ('\u{1ff7}', "\u{3c9}\u{342}\u{3b9}"),
    ('\u{1ffc}', "\u{3c9}\u{3b9}"),
    ('\u{fb00}', "\u{66}\u{66}"),
    ('\u{fb01}', "\u{66}\u{69}"),
    ('\u{fb02}', "\u{66}\u{6c}"),
    ('\u{fb03}', "\u{66}\u{66}\u{69}"),
    ('\u{fb04}', "\u{66}\u{66}\u{6c}"),
    ('\u{fb05}', "\u{73}\u{74}"),
    ('\u{fb06}', "\u{73}\u{74}"),
    ('\u{fb13}', "\u{574}\u{576}"),
    ('\u{fb14}', "\u{574}\u{565}"),
    ('\u{fb15}', "\u{574}\u{56b}"),
    ('\u{fb16}', "\u{57e}\u{576}"),
    ('\u{fb17}', "\u{574}\u{56d}"),
];

/// Check a stream made by the worker's own tokenizer without bringing that
/// interpreter or its packages into a running engine.
pub fn prove(path: &std::path::Path) -> Result<bool, String> {
    use std::fs::File;
    use std::io::{BufRead, BufReader};

    use super::{query, words};

    #[derive(serde::Deserialize)]
    struct Vector {
        text: String,
        lower: String,
        fold: String,
        normal: String,
        runs: Vec<String>,
        needles: Vec<String>,
        units: Option<Vec<(Vec<String>, bool)>>,
    }

    let lines = BufReader::new(File::open(path).map_err(|error| error.to_string())?).lines();
    let (mut checked, mut version, mut stemmer) = (0, 0, 0);
    for line in lines {
        let Vector { text, lower, fold, normal, runs, needles, units } =
            serde_json::from_str(&line.map_err(|error| error.to_string())?).map_err(|error| error.to_string())?;
        if check(&text).is_err() {
            version += 1;
            continue;
        }
        let ours = text.to_lowercase();
        let folded = nfkc_fold(&words::separated(&text));
        let chars: Vec<char> = folded.chars().collect();
        let split: Vec<String> = words::runs(&chars).iter().map(|&(a, b)| chars[a..b].iter().collect()).collect();
        let tokenised = words::question_units(&text, true);
        let same_units = match (tokenised, units) {
            (Ok(ours), Some(theirs)) => ours.into_iter().map(|unit| (unit.stems, unit.run)).eq(theirs),
            (Err(Reason::QuestionUnicodeVersion), _) if check(&folded).is_err() => {
                version += 1;
                continue;
            }
            (Err(Reason::QuestionStemmer), None) => {
                stemmer += 1;
                true
            }
            _ => false,
        };
        for (same, field) in [
            (ours == lower, "lower"),
            (casefold(&text) == fold, "casefold"),
            (folded == normal, "normal"),
            (split == runs, "runs"),
            (query::needles(ours.trim_matches(query::space)) == needles, "needles"),
            (same_units, "units"),
        ] {
            if !same {
                eprintln!("{field} differs for {text:?} (normal {folded:?}, runs {split:?})");
                return Ok(false);
            }
        }
        checked += 1;
    }
    println!("checked={checked} unicode_version={version} stemmer={stemmer}");
    Ok(true)
}
