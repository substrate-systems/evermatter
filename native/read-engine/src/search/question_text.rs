//! Text used by a search question. The catalogue's tokenizer reads NFKC and full case folding,
//! while literal matching reads Python's lower case and whitespace.

use unicode_normalization::UnicodeNormalization;
use unicode_properties::{GeneralCategoryGroup, UnicodeGeneralCategory};

pub use crate::derive::unicode::casefold;
use crate::{fold, protocol::Reason};

/// Still shared by workers that run with different Unicode releases. New assignments and the two
/// reclassified characters can change a word edge or the context of a capital sigma.
pub fn check(text: &str) -> Result<(), Reason> {
    if text.chars().any(|c| !fold::settled(c) || matches!(c, '\u{1171e}' | '\u{295}')) {
        return Err(Reason::QuestionUnicodeVersion);
    }
    Ok(())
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
