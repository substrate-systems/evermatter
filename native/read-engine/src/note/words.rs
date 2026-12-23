//! The words that a page and a collection's declaration are compared by (`collection_claims`, `structure_promotion`,
//! `vocabulary_fold`). They only compare: nothing that is stored takes this form.

use std::collections::BTreeSet;

use serde::Deserialize;

use crate::derive::tokens::{is_unspaced, normalized};
use crate::derive::unicode::{casefold, is_alnum, is_letter, is_mark, is_space, nfkc, require_assigned, strip, Version};
use crate::derive::units::is_py_digit;
use crate::derive::work;
use crate::derive::{Derived, Refusal};

/// The word lists of the comparison, which Python keeps.
#[derive(Deserialize)]
pub struct Words {
    /// Words that name no subject.
    glue: BTreeSet<String>,
    /// Words that end as a plural does and are none.
    singular: BTreeSet<String>,
    /// The worker's version, which the state holds beside the rules. Without it only ASCII compares.
    #[serde(skip)]
    pub unicode: Option<Version>,
}

impl Words {
    /// `collection_claims.normalize_terms`.
    pub fn terms<'a>(&self, texts: impl IntoIterator<Item = &'a str>) -> Derived<BTreeSet<String>> {
        let mut terms = BTreeSet::new();
        for text in texts {
            self.require_assigned(text)?;
            for word in words(&casefold(&plain(text))).iter().filter(|word| self.is_term(word)) {
                let folded = self.fold(word);
                if self.is_term(&folded) {
                    terms.insert(folded);
                }
            }
        }
        Ok(terms)
    }

    /// `collection_claims.fold_value`: one whole value as a key.
    pub fn value(&self, text: &str) -> Derived<String> {
        self.require_assigned(text)?;
        Ok(self.fold(&plain(text)))
    }

    /// `vocabulary_fold.fold_term`: what the forms of one tag have in common.
    pub fn key(&self, text: &str) -> Derived<String> {
        self.require_assigned(text)?;
        Ok(self.fold(text))
    }

    fn require_assigned(&self, text: &str) -> Derived<()> {
        match self.unicode {
            Some(version) => require_assigned(version, text),
            None if text.is_ascii() => Ok(()),
            None => Err(Refusal("words without the worker's Unicode version")),
        }
    }

    /// `structure_promotion._is_term`.
    fn is_term(&self, word: &str) -> bool {
        let length = word.chars().count();
        (length > 2 || (length == 2 && word.chars().all(is_unspaced)))
            && !self.glue.contains(word)
            && !word.chars().all(is_py_digit)
    }

    /// `vocabulary_fold.fold_term`.
    fn fold(&self, text: &str) -> String {
        let text = casefold(&nfkc(text));
        let parts = text.split(|c: char| is_space(c) || c == '_' || c == '-').filter(|part| !part.is_empty());
        let mut parts: Vec<&str> = parts.collect();
        let Some(last) = parts.pop() else { return String::new() };
        let last = self.without_plural(last);
        parts.push(&last);
        parts.join("-")
    }

    /// `vocabulary_fold._plural`.
    fn without_plural(&self, word: &str) -> String {
        const VOWELS: &str = "aeiouy";
        let length = word.chars().count();
        if length < 4 || !word.chars().all(is_letter) || self.singular.contains(word) {
            return word.to_owned();
        }
        if let Some(stem) = word.strip_suffix("ies").filter(|_| length > 4) {
            return format!("{stem}y");
        }
        if let Some(stem) = word.strip_suffix("es") {
            if ["ss", "us", "sh", "x", "zz"].iter().any(|end| stem.ends_with(end)) {
                return stem.to_owned();
            }
            if let Some(stem_before) = stem.strip_suffix("ch") {
                let mut before = stem_before.chars().rev();
                let mut is_vowel = || before.next().is_some_and(|c| VOWELS.contains(c));
                let has_one_vowel = is_vowel() && !is_vowel();
                return if has_one_vowel { format!("{stem}e") } else { stem.to_owned() };
            }
        }
        match word.strip_suffix('s') {
            Some(stem) if !["ss", "us", "is"].iter().any(|end| word.ends_with(end)) => stem.to_owned(),
            _ => word.to_owned(),
        }
    }
}

/// `collection_claims.normalize_text`.
fn plain(text: &str) -> String {
    casefold(strip(&nfkc(text)))
}

/// `text_scripts.comparison_words`.
fn words(text: &str) -> Vec<String> {
    if text.is_ascii() {
        let words = text.split(|c: char| !c.is_ascii_alphanumeric()).filter(|word| !word.is_empty());
        return words.map(str::to_ascii_lowercase).collect();
    }
    let text = casefold(&normalized(text));
    text.split(|c| !is_alnum(c) && !is_mark(c)).flat_map(split).collect()
}

/// Whether a character is written in a script that puts no space between words, and in which of the two ways: Japanese
/// writes its particles and endings in hiragana.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Script {
    Spaced,
    Unspaced,
    Hiragana,
}

impl Script {
    fn of(c: char) -> Script {
        match c {
            '\u{3040}'..='\u{309f}' => Script::Hiragana,
            _ if is_unspaced(c) => Script::Unspaced,
            _ => Script::Spaced,
        }
    }
}

/// `text_scripts.vocabulary_words` of one run of letters, numbers and marks: a word for each script in it. Hiragana
/// counts only where the run has nothing else. A mark belongs to the character that it follows.
fn split(run: &str) -> Vec<String> {
    let mut parts: Vec<(Script, String)> = Vec::new();
    for c in run.chars() {
        match parts.last_mut() {
            Some((_, part)) if is_mark(c) => part.push(c),
            None if is_mark(c) => {}
            Some((script, part)) if *script == Script::of(c) => part.push(c),
            _ => parts.push((Script::of(c), c.to_string())),
        }
    }
    let has_only_hiragana = parts.iter().all(|(script, _)| *script == Script::Hiragana);
    let kept = parts.into_iter().filter(|(script, _)| *script != Script::Hiragana || has_only_hiragana);
    kept.map(|(_, part)| part).collect()
}

/// `collection_claims._matched_in`: the claimed words among the observed ones, and the claims of an unspaced script
/// that stand inside a longer word.
pub fn matched<'a>(observed: &BTreeSet<String>, claims: &'a BTreeSet<String>) -> BTreeSet<&'a str> {
    let is_joined = |word: &&String| word.chars().all(is_unspaced);
    let lengths: BTreeSet<usize> = claims.iter().filter(is_joined).map(|claim| claim.chars().count()).collect();
    let known = claims.iter().filter(|claim| observed.contains(*claim));
    let mut found: BTreeSet<&str> = known.map(String::as_str).collect();
    for word in observed.iter().filter(is_joined) {
        let places: Vec<usize> = word.char_indices().map(|(at, _)| at).chain([word.len()]).collect();
        for length in &lengths {
            let parts = places.windows(length + 1).map(|part| &word[part[0]..part[*length]]);
            work::add(parts.len());
            found.extend(parts.filter_map(|part| claims.get(part).map(String::as_str)));
        }
    }
    found
}
