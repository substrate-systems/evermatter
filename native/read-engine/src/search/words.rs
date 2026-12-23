//! The tokeniser of the lexical index, query side and index side (`bm25.py`, `text_scripts.py`).
//!
//! ASCII text: lower case, runs of letters and digits, English stem. Other text: symbols become separators, NFKC,
//! case fold, runs of letters, numbers and marks; a run of an unspaced script gives overlapping pairs of characters.
//! A Cyrillic, Greek or Armenian word has a stemmer of its own that is not ported, and a character that Unicode added
//! late or folds in a special way may read differently in the worker, so text with either is `Unported`.

use std::collections::HashSet;

use unicode_normalization::UnicodeNormalization;
use unicode_properties::{GeneralCategoryGroup as Group, UnicodeGeneralCategory};

use super::stem;

/// This text holds a character whose reading the engine does not port.
#[derive(Debug, PartialEq)]
pub struct Unported;

/// The stems that one spaced word, or one run of an unspaced script, gives.
#[derive(Clone, Debug, PartialEq)]
pub struct Unit {
    pub stems: Vec<String>,
    pub run: bool,
}

/// `SCRIPTIO_CONTINUA_BLOCKS`: the blocks of the scripts that write no space between words.
const UNSPACED: [(u32, u32); 28] = [
    (0x0E00, 0x0E7F), (0x0E80, 0x0EFF), (0x1000, 0x109F), (0x1100, 0x11FF), (0x1780, 0x17FF),
    (0x19E0, 0x19FF), (0x2E80, 0x2EFF), (0x2F00, 0x2FDF), (0x3000, 0x303F), (0x3040, 0x309F),
    (0x30A0, 0x30FF), (0x3130, 0x318F), (0x31F0, 0x31FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF),
    (0xA960, 0xA97F), (0xA9E0, 0xA9FF), (0xAA60, 0xAA7F), (0xAC00, 0xD7AF), (0xD7B0, 0xD7FF),
    (0xF900, 0xFAFF), (0xFF65, 0xFF9F), (0xFFA0, 0xFFDC), (0x1AFF0, 0x1AFFF), (0x1B000, 0x1B0FF),
    (0x1B100, 0x1B12F), (0x1B130, 0x1B16F), (0x20000, 0x3FFFF),
];

/// Characters whose reading the worker may not share: a stemmer that is not ported (Greek, Cyrillic, Armenian), a
/// special case fold, or a letter that Unicode added after version 14.
const UNPORTED: [(u32, u32); 31] = [
    (0x0149, 0x0149), (0x01F0, 0x01F0), (0x0345, 0x0345), (0x0370, 0x052F), (0x0530, 0x058F),
    (0x0897, 0x0897), (0x0CF3, 0x0CF3), (0x0ECE, 0x0ECE), (0x13A0, 0x13FF), (0x1B4E, 0x1B4F),
    (0x1B7F, 0x1B7F), (0x1C80, 0x1C8F), (0x1E96, 0x1E9B), (0x1F00, 0x1FFF), (0x2427, 0x2429),
    (0x2DE0, 0x2DFF), (0x2FFC, 0x2FFF), (0x31E4, 0x31E5), (0x31EF, 0x31EF), (0xA640, 0xA69F),
    (0xA7CB, 0xA7DC), (0xAB70, 0xABBF), (0xFB13, 0xFB17), (0x10000, 0x1EFFF), (0x1FB00, 0x1FFFF),
    (0x2B739, 0x2B739), (0x2EBF0, 0x2EE5D), (0x31350, 0x323AF), (0x323B0, 0x3FFFF), (0xE0000, 0xE00FF),
    (0xE01F0, 0x10FFFF),
];

/// The scripts whose stemmers are not ported.
const FOREIGN: [(u32, u32); 6] = [
    (0x0370, 0x052F), (0x0530, 0x058F), (0x1C80, 0x1C88), (0x1F00, 0x1FFF), (0x2DE0, 0x2DFF), (0xA640, 0xA69F),
];

const LATIN: [(u32, u32); 10] = [
    (0x0041, 0x005A), (0x0061, 0x007A), (0x00AA, 0x00AA), (0x00BA, 0x00BA), (0x00C0, 0x02AF),
    (0x1E00, 0x1EFF), (0x2C60, 0x2C7F), (0xA720, 0xA7FF), (0xAB30, 0xAB6F), (0xFB00, 0xFB06),
];

const VARIATION: [(u32, u32); 4] = [(0x180B, 0x180D), (0x180F, 0x180F), (0xFE00, 0xFE0F), (0xE0100, 0xE01EF)];

fn within(ranges: &[(u32, u32)], c: char) -> bool {
    let point = c as u32;
    ranges.iter().any(|(low, high)| (*low..=*high).contains(&point))
}

pub fn unspaced(c: char) -> bool {
    within(&UNSPACED, c)
}

pub fn mark(c: char) -> bool {
    c.general_category_group() == Group::Mark
}

/// `[^\W_]` of the worker's patterns: a letter or a number.
pub fn letter_or_number(c: char) -> bool {
    match c {
        '\0'..='\x7f' => c.is_ascii_alphanumeric(),
        _ => matches!(c.general_category_group(), Group::Letter | Group::Number),
    }
}

/// Whether what the engine cannot read of this word is only its script, whose stemmer is not ported.
pub fn foreign(word: &str) -> bool {
    word.chars().all(|c| within(&FOREIGN, c) || !within(&UNPORTED, c))
}

/// Whether every character of `text` reads the same here as in the worker.
pub fn portable(text: &str) -> bool {
    text.is_ascii() || !text.chars().any(|c| within(&UNPORTED, c))
}

/// The raw-text table: symbols and enclosing marks separate, variation selectors go.
pub fn separated(stretch: &str) -> String {
    use unicode_properties::GeneralCategory::EnclosingMark;
    stretch
        .chars()
        .filter(|c| !within(&VARIATION, *c))
        .map(|c| {
            let symbol = !c.is_ascii() && c.general_category_group() == Group::Symbol;
            if symbol || c.general_category() == EnclosingMark { ' ' } else { c }
        })
        .collect()
}

/// NFKC and the case fold.
pub fn folded(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.nfkc() {
        match c {
            '\u{df}' | '\u{1e9e}' => out.push_str("ss"),
            _ => out.extend(c.to_lowercase()),
        }
    }
    out
}

/// `[^\W_](?:[^\W_]|marks)*` over `text`, as character spans.
fn runs(text: &[char]) -> Vec<(usize, usize)> {
    let mut found = Vec::new();
    let mut at = 0;
    while at < text.len() {
        if !letter_or_number(text[at]) {
            at += 1;
            continue;
        }
        let start = at;
        while at < text.len() && (letter_or_number(text[at]) || (!text[at].is_ascii() && mark(text[at]))) {
            at += 1;
        }
        found.push((start, at));
    }
    found
}

/// The accent-folded form of a Latin word that has marks.
fn latin_fold(word: &str) -> Option<String> {
    if word.is_ascii() {
        return None;
    }
    let letters: Vec<char> =
        word.chars().filter(|c| c.general_category_group() == Group::Letter).collect();
    if letters.is_empty() || !letters.iter().all(|c| within(&LATIN, *c)) {
        return None;
    }
    use unicode_properties::GeneralCategory::NonspacingMark;
    let folded: String =
        word.nfd().filter(|c| c.general_category() != NonspacingMark).nfc().collect();
    (folded != word).then_some(folded)
}

/// A word's stem. A non-ASCII word that reaches this has no stemmer, so it is its own stem.
fn stem_of(word: &str) -> String {
    if word.is_ascii() { stem::english(word) } else { word.to_owned() }
}

fn word_unit(word: &str, query: bool) -> Unit {
    let mut stems = vec![stem_of(word)];
    if let Some(folded) = (!query).then(|| latin_fold(word)).flatten() {
        let variant = stem_of(&folded);
        if variant != stems[0] {
            stems.push(variant);
        }
    }
    Unit { stems, run: false }
}

fn run_unit(run: &[char]) -> Unit {
    let mut characters: Vec<String> = Vec::new();
    for c in run {
        match characters.last_mut() {
            Some(last) if mark(*c) => last.push(*c),
            _ => characters.push(c.to_string()),
        }
    }
    let stems = if characters.len() < 2 {
        vec![run.iter().collect()]
    } else {
        characters.windows(2).map(|pair| pair.concat()).collect()
    };
    Unit { stems, run: true }
}

/// The units of one normalised token that holds a non-ASCII character: it splits where its script starts or stops
/// writing spaces.
fn mixed_units(token: &[char], query: bool, units: &mut Vec<Unit>) {
    let mut at = 0;
    while at < token.len() {
        let start = at;
        let run = unspaced(token[at]) && !mark(token[at]);
        while at < token.len() && (mark(token[at]) || unspaced(token[at]) == run) {
            at += 1;
        }
        let part = &token[start..at];
        units.push(if run { run_unit(part) } else { word_unit(&part.iter().collect::<String>(), query) });
    }
}

/// `token_units`: the stems of `text` by the word or the unspaced run that they came from.
pub fn units(text: &str, query: bool) -> Result<Vec<Unit>, Unported> {
    if !portable(text) {
        return Err(Unported);
    }
    let mut units = Vec::new();
    for stretch in text.split(|c: char| c.is_ascii() && !c.is_ascii_alphanumeric()) {
        if stretch.is_empty() {
        } else if stretch.is_ascii() {
            units.push(Unit { stems: vec![stem::english(&stretch.to_ascii_lowercase())], run: false });
        } else {
            let normal = folded(&separated(stretch));
            if !portable(&normal) {
                return Err(Unported);
            }
            let normal: Vec<char> = normal.chars().collect();
            for (start, end) in runs(&normal) {
                let token = &normal[start..end];
                if token.iter().all(char::is_ascii) {
                    let word: String = token.iter().collect();
                    units.push(Unit { stems: vec![stem::english(&word)], run: false });
                } else {
                    mixed_units(token, query, &mut units);
                }
            }
        }
    }
    Ok(units)
}

/// `word_forms`: the index-side stems of one lower-case word as it stands, joints included.
pub fn forms(word: &str) -> Vec<String> {
    if word.is_ascii() {
        return vec![stem_word(word)];
    }
    let normal = folded(&separated(word));
    normal.split_whitespace().flat_map(|part| word_unit(part, false).stems).collect()
}

/// Whether the worker's normal form writes this character as another.
pub fn compatible(c: char) -> bool {
    !std::iter::once(c).nfkc().eq([c])
}

/// `stem_word` of one lower-case token as it stands, punctuation included.
pub fn stem_word(token: &str) -> String {
    stem_of(token)
}

/// `run_content_stems`: the pairs of an unspaced run that carry its content, not its grammar.
pub fn content_stems(stems: &[String]) -> Vec<&String> {
    let mut seen = HashSet::new();
    let distinct: Vec<&String> = stems.iter().filter(|stem| seen.insert(*stem)).collect();
    let hiragana = |c: char| ('\u{3040}'..='\u{309f}').contains(&c);
    let content: Vec<&String> =
        distinct.iter().copied().filter(|stem| !stem.chars().any(hiragana)).collect();
    // The kanji that turns a counter into a question word asks and does not name.
    let named: Vec<&String> =
        content.iter().copied().filter(|stem| !stem.contains('\u{4f55}')).collect();
    [named, content, distinct].into_iter().find(|kept| !kept.is_empty()).unwrap_or_default()
}

/// `unit_present`: whether a page that holds `stems` holds this unit.
pub fn present(unit: &Unit, stems: &HashSet<String>) -> bool {
    if !unit.run {
        return unit.stems.iter().any(|stem| stems.contains(stem));
    }
    let content = content_stems(&unit.stems);
    2 * content.iter().filter(|stem| stems.contains(**stem)).count() > content.len()
}

/// `first_stem_span`: where the first word of `text` that carries one of `stems` starts, in characters, and its length.
pub fn first_span(text: &[char], stems: &HashSet<String>) -> Result<Option<(usize, usize)>, Unported> {
    for (start, end) in runs(text) {
        let word: String = text[start..end].iter().collect();
        // Such a word has only stems of its own script, and `stems` are of portable text.
        if folded(&word).chars().all(|c| within(&FOREIGN, c)) {
            continue;
        }
        for unit in units(&word, false)? {
            let Some(hit) = unit.stems.iter().find(|stem| stems.contains(*stem)) else { continue };
            if unit.run {
                let normal: Vec<char> = folded(&word).chars().collect();
                let wanted: Vec<char> = hit.chars().collect();
                let offset = normal.windows(wanted.len()).position(|part| part == wanted);
                if let (Some(offset), true) = (offset, normal.len() == end - start) {
                    return Ok(Some((start + offset, wanted.len())));
                }
            }
            return Ok(Some((start, end - start)));
        }
    }
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Index-side and query-side stems of text in several scripts, written by the worker's tokeniser
    /// (`native/test_search_parity.py` keeps the file current). A run cut in the wrong place finds no page.
    #[test]
    fn stems_equal_the_worker() {
        for line in include_str!("word_vectors.txt").lines() {
            let mut fields = line.split('\t');
            let text = fields.next().expect("a text");
            for query in [false, true] {
                let expected = fields.next().expect("its stems");
                let stems: Vec<String> = units(text, query)
                    .expect("a portable text")
                    .into_iter()
                    .flat_map(|unit| unit.stems)
                    .collect();
                assert_eq!(stems.join(" "), expected, "{text} (query: {query})");
            }
        }
    }

    /// A Greek, Cyrillic or Armenian word cut by the wrong stemmer would miss its page, so the text is refused.
    #[test]
    fn a_script_without_a_ported_stemmer_is_refused() {
        for text in ["\u{3bb}\u{3b9}\u{3bc}\u{3ac}\u{3bd}\u{3b9}", "tide \u{43c}\u{43e}\u{440}\u{435}"] {
            assert_eq!(units(text, true), Err(Unported));
        }
    }
}
