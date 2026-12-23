//! `bm25.tokenize` on the index side, and the script facts of `text_scripts`.

use std::collections::HashMap;

use super::stem::{stem, Language};
use super::unicode::{casefold, class, is_alnum, is_letter, is_mark, nfc, nfd, nfkc, Class};
use super::unicode_tables::{OTHER_SCRIPT, SELECTORS, SPACED, UNSPACED};

fn within<T: Copy>(blocks: &[(u32, u32, T)], c: char) -> Option<T> {
    let at = blocks.partition_point(|&(start, _, _)| start <= c as u32).checked_sub(1)?;
    (c as u32 <= blocks[at].1).then_some(blocks[at].2)
}

/// `text_scripts.is_scriptio_continua`.
pub fn is_unspaced(c: char) -> bool {
    !c.is_ascii() && within(&UNSPACED, c).is_some()
}

/// The raw-text table of `text_scripts.character_tables`, then NFKC.
///
/// A symbol or an enclosing mark becomes a space, so that NFKC cannot turn it into letters that join the word beside
/// it. A variation selector goes away.
pub fn normalized(text: &str) -> String {
    let mapped: String = text
        .chars()
        .filter(|&c| c.is_ascii() || !SELECTORS.iter().any(|&(start, end)| (start..=end).contains(&(c as u32))))
        .map(|c| match class(c) {
            Class::Symbol | Class::EnclosingMark if !c.is_ascii() => ' ',
            _ => c,
        })
        .collect();
    nfkc(&mapped)
}

/// The one script that every letter of a word belongs to, when the tokenizer has a rule for that script.
fn uniform_script(word: &str) -> Option<&'static str> {
    let mut script = None;
    for c in word.chars().filter(|&c| is_letter(c)) {
        let found = within(&SPACED, c)?;
        if script.is_some_and(|known| known != found) {
            return None;
        }
        script = Some(found);
    }
    script
}

/// `text_scripts.main_script` by script name: the most letters, then the lower name; None without a letter.
pub fn dominant_script(text: &str) -> Option<&'static str> {
    let text = nfkc(text);
    let mut counts: HashMap<&'static str, usize> = HashMap::new();
    let script = |c| within(&SPACED, c).or_else(|| within(&UNSPACED, c)).unwrap_or(OTHER_SCRIPT);
    // The ASCII letters share one script.
    let plain = text.bytes().filter(u8::is_ascii_alphabetic).count();
    if plain > 0 {
        counts.insert(script('a'), plain);
    }
    for c in text.chars().filter(|&c| !c.is_ascii() && is_letter(c)) {
        *counts.entry(script(c)).or_default() += 1;
    }
    counts.into_iter().min_by_key(|&(name, count)| (std::cmp::Reverse(count), name)).map(|(name, _)| name)
}

/// A page repeats its words: each is stemmed once.
#[derive(Default)]
pub struct Tokenizer {
    known: HashMap<String, String>,
}

impl Tokenizer {
    /// The text of the `fts` rows.
    pub fn stemmed(&mut self, text: &str) -> String {
        self.stems(text).unwrap_or_default()
    }

    /// The stems of `text` in order, joined by a space, and None for a text without a word: a Greek word that is all
    /// ending has an empty stem, and that one counts.
    pub fn stems(&mut self, text: &str) -> Option<String> {
        let mut out = None;
        // A stretch runs over ASCII letters and digits and every other non-ASCII character.
        for stretch in text.split(|c: char| c.is_ascii() && !c.is_ascii_alphanumeric()).filter(|s| !s.is_empty()) {
            if stretch.is_ascii() {
                self.word(&stretch.to_ascii_lowercase(), &mut out);
                continue;
            }
            let folded = casefold(&normalized(stretch));
            let mut rest = folded.as_str();
            // A token starts with a letter or a number; a mark never starts one.
            while let Some(start) = rest.find(is_alnum) {
                rest = &rest[start..];
                let end = rest.find(|c| !is_alnum(c) && !is_mark(c)).unwrap_or(rest.len());
                self.token(&rest[..end], &mut out);
                rest = &rest[end..];
            }
        }
        out
    }

    fn token(&mut self, token: &str, out: &mut Option<String>) {
        let mut rest = token;
        while let Some(first) = rest.chars().next() {
            let run = is_unspaced(first) && !is_mark(first);
            let end = rest.find(|c| !is_mark(c) && is_unspaced(c) != run).unwrap_or(rest.len());
            let (part, tail) = rest.split_at(end);
            if run {
                bigrams(part, out);
            } else {
                self.word(part, out);
            }
            rest = tail;
        }
    }

    fn word(&mut self, word: &str, out: &mut Option<String>) {
        let surface = self.stem(word).to_owned();
        push(&surface, out);
        // The accent-folded variant of a Latin word.
        if word.is_ascii() || uniform_script(word) != Some("latin") {
            return;
        }
        let folded: String = nfd(word).chars().filter(|&c| class(c) != Class::NonspacingMark).collect();
        let folded = nfc(&folded);
        if folded != word {
            let variant = self.stem(&folded);
            if variant != surface {
                push(variant, out);
            }
        }
    }

    fn stem(&mut self, word: &str) -> &str {
        if !self.known.contains_key(word) {
            let language = if word.is_ascii() {
                Some(Language::English)
            } else {
                match uniform_script(word) {
                    Some("cyrillic") => Some(Language::Russian),
                    Some("greek") => Some(Language::Greek),
                    Some("armenian") => Some(Language::Armenian),
                    _ => None,
                }
            };
            let stemmed = language.map_or_else(|| word.to_owned(), |language| stem(language, word));
            self.known.insert(word.to_owned(), stemmed);
        }
        &self.known[word]
    }
}

fn push(stem: &str, out: &mut Option<String>) {
    match out {
        Some(out) => {
            out.push(' ');
            out.push_str(stem);
        }
        None => *out = Some(stem.to_owned()),
    }
}

/// The overlapping pairs of an unspaced run, each character with the marks after it.
fn bigrams(run: &str, out: &mut Option<String>) {
    let mut starts: Vec<usize> = Vec::new();
    let mut marks = false;
    for (at, c) in run.char_indices() {
        if !is_mark(c) || (at == 0 && !marks) {
            starts.push(at);
        }
        marks = is_mark(c);
    }
    starts.push(run.len());
    if starts.len() < 3 {
        return push(run, out);
    }
    for pair in starts.windows(3) {
        push(&run[pair[0]..pair[2]], out);
    }
}
