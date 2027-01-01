//! What a turn says, before anything is looked up (`working_set_resolve.analyze_turn`).

use std::collections::{BTreeSet, HashSet};
use std::sync::{Arc, LazyLock, Mutex};

use regex::Regex;
use serde::Deserialize;
use serde_json::Value;
use unicode_normalization::UnicodeNormalization;
use unicode_properties::{GeneralCategoryGroup as Group, UnicodeGeneralCategory};

use crate::fold;
use crate::protocol::Reason;
use crate::search::query::space;
use crate::search::words;

use super::anaphora::Grammar;
use super::tokens::{normalize, singular, stems_among, tokens, tokens_of, run, unpossessed, References};

mod embedded;

type Words = HashSet<String>;

/// `working_set_resolve.MAX_NGRAM`.
const LONGEST_PHRASE: usize = 4;
/// `working_set_resolve.MIN_EVIDENCE_CUE_CHARS`.
const SHORTEST_CUE: usize = 3;
/// `working_set_resolve.RARE_TERM_MIN_CHARS`.
const SHORTEST_RARE: usize = 3;
/// `working_set_resolve._CLAUSE_BREAK`: the punctuation that ends a clause. A dash that stands alone does so too.
const CLAUSE_ENDS: &str =
    ".,:;!?()[]\n\r\u{2026}\u{2013}\u{2014}\u{3001}\u{3002}\u{ff01}\u{ff0c}\u{ff0e}\u{ff1a}\u{ff1b}\u{ff1f}";
/// `working_set_resolve._SENTENCE_END`: where the capital that starts a sentence is no sign of a name.
const SENTENCE_ENDS: &str = ".!?;\n\r\u{2026}";

/// `read_engine_recall_state._language`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Sent {
    /// The vault's phrases that refer without naming, longest first, and the words that only fill a turn.
    phrases: Vec<String>,
    filler: Words,
    particles: Vec<String>,
    stopwords: Words,
    /// Endings that make a dotted name before a slash a host.
    hosts: String,
    /// The folders around the pages.
    roots: Vec<String>,
    follow_up_markers: Words,
    grammar: Grammar,
    deadline: Value,
}

/// The language that a turn is read by.
pub struct Language {
    pub deadline: Regex,
    sent: Sent,
    references: References,
    /// The words of the vault's own cues.
    cues: Words,
}

/// The language of this frame, kept while the worker sends the same one.
pub fn language(sent: &str) -> Result<Arc<Language>, Reason> {
    static KNOWN: Mutex<Option<(String, Arc<Language>)>> = Mutex::new(None);
    let mut known = KNOWN.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some((_, language)) = known.as_ref().filter(|(held, _)| held == sent) {
        return Ok(language.clone());
    }
    let mut read: Sent = serde_json::from_str(sent).map_err(|_| Reason::RecallLanguageUnavailable)?;
    let deadline = deadline(read.deadline.as_str().ok_or(Reason::RecallDeadlineUnported)?)?;
    read.grammar.prepare();
    let words = read.phrases.iter().flat_map(|phrase| phrase.split(space)).filter(|word| !word.is_empty());
    let language = Arc::new(Language {
        deadline,
        references: References::new(&read.hosts, &read.roots)?,
        cues: words.chain(read.filler.iter().map(String::as_str)).map(str::to_owned).collect(),
        sent: read,
    });
    *known = Some((sent.to_owned(), language.clone()));
    Ok(language)
}

/// The Python deadline cue accepts case-insensitive, word-initial ASCII phrases. The word suffix, optional
/// whitespace-led word and trailing separators use Python's character classes. This shape makes each
/// boundary a word start and lets the final separator consume a final newline, so Python's dollar anchor
/// and Rust's end-of-text anchor agree on whether there is a match.
pub(super) fn deadline(pattern: &str) -> Result<Regex, Reason> {
    static SHAPE: LazyLock<Regex> = LazyLock::new(|| {
        let phrase = r"\x5cb[A-Za-z]+(?: [A-Za-z]+)*(?:\x5cw\*)?";
        Regex::new(&format!(
            r"\A\(\?:{phrase}(?:\|{phrase})*\)\(\?:\x5cs\+[A-Za-z]+\)\?\[\x5cs:,-\]\*\$\z"
        ))
        .expect("a fixed pattern shape")
    });
    if !SHAPE.is_match(pattern) {
        return Err(Reason::RecallDeadlineUnported);
    }
    // Folding a Unicode character class would let some combining marks count as letters.
    let pattern = pattern.replace(r"\b", r"(?-i:\b)").replace(r"\w", r"(?-i:\w)");
    Regex::new(&format!("(?i){}", fold::python_pattern(&pattern))).map_err(|_| Reason::RecallDeadlineUnported)
}

/// `TurnAnalysis`. Embedded words have no positions in the token sequence.
#[derive(Debug, Default)]
pub struct Turn {
    pub text: String,
    pub tokens: Vec<String>,
    pub phrases: Vec<String>,
    pub embedded: BTreeSet<String>,
    pub referential: bool,
    pub acronyms: Words,
    /// The words that the turn writes with a capital inside a sentence, and those that it does anywhere.
    pub capitalised: Words,
    pub capitalised_anywhere: Words,
    pub cased: bool,
    /// The places between tokens where a clause ends.
    pub clauses: BTreeSet<usize>,
    pub points_back: bool,
    pub content: Vec<String>,
    /// What the turn brings along of what it points at ("" for nothing).
    pub local: &'static str,
}

impl Language {
    pub fn stopword(&self, word: &str) -> bool {
        self.sent.stopwords.contains(word)
    }

    pub fn filler(&self, word: &str) -> bool {
        self.sent.filler.contains(word)
    }

    /// `content_words`: the words of a text without those that say nothing.
    pub fn content(&self, text: &str) -> Result<String, Reason> {
        let words: Vec<String> = tokens(&normalize(text)?).into_iter().filter(|word| !self.stopword(word)).collect();
        Ok(words.join(" "))
    }

    /// `content_stems`, as a set.
    pub fn content_stems(&self, text: &str) -> Result<HashSet<String>, Reason> {
        let said = words::units(&self.content(text)?, true).map_err(|_| Reason::NotPorted)?;
        Ok(said.into_iter().flat_map(|unit| unit.stems).collect())
    }

    /// Those of the `content_stems` of a saved text that `wanted` knows (`tokens::stems_among`).
    pub fn stems_among(&self, text: &str, wanted: impl Fn(&str) -> bool) -> Result<HashSet<String>, Reason> {
        stems_among(text, |word| self.stopword(word), wanted)
    }

    /// `subject_text`: a turn without the paths and addresses that it cites.
    pub fn subject(&self, turn: &str) -> String {
        self.references.removed(turn)
    }

    pub fn analyse(&self, written: &str) -> Result<Turn, Reason> {
        let subject = self.subject(written);
        let text = normalize(&subject)?;
        let words = tokens(&text);
        let plain: Vec<String> = words.iter().map(|word| self.unpossessed(word).to_owned()).collect();
        let mut phrases: Vec<String> = Vec::new();
        let mut seen: Words = Words::new();
        for sequence in [&words, &plain] {
            for size in 2..=LONGEST_PHRASE {
                for phrase in sequence.windows(size).map(|window| window.join(" ")) {
                    if seen.insert(phrase.clone()) {
                        phrases.push(phrase);
                    }
                }
            }
        }
        let written_words = if subject == written { words.clone() } else { tokens_of(written)? };
        // A run made solely of cues and filler may point back to the session (`_spell_out_cues`).
        let holds = |word: &String| self.sent.phrases.iter().any(|cue| cue != word && word.contains(cue.as_str()));
        if written_words.iter().any(|word| run(word) && holds(word)) {
            return Err(Reason::NotPorted);
        }
        let spoken = spaced(&written_words);
        let (surface, local) = self.sent.grammar.surface(written)?;
        let points_back =
            self.sent.grammar.points_back(&surface, self.refers(&spaced(&surface)), &self.sent.follow_up_markers);
        let content = self.sent.grammar.content_words(&surface, &self.cues);
        let raw: String = subject.nfkc().collect();
        let cased = cased(&raw);
        Ok(Turn {
            referential: self.refers(&spoken) && self.only_refers(spoken),
            acronyms: self.acronyms(&raw, |word| self.filler(word)),
            capitalised: if cased { self.capitalised(&raw, false)? } else { Words::new() },
            capitalised_anywhere: if cased { self.capitalised(&raw, true)? } else { Words::new() },
            cased,
            clauses: breaks(clauses(&text), &words),
            points_back,
            content,
            local,
            text,
            embedded: self.sent.embedded(&words),
            tokens: words,
            phrases,
        })
    }

    /// `_depossessive_token`.
    pub fn unpossessed<'w>(&self, word: &'w str) -> &'w str {
        let owner = unpossessed(word);
        if self.stopword(owner) { word } else { owner }
    }

    /// `_fold_lexical_term`: the form in which a word is compared, None for a function word.
    pub fn term(&self, word: &str) -> Option<String> {
        let owner = unpossessed(word);
        (!self.stopword(owner)).then(|| singular(owner))
    }

    /// `may_carry`: whether a turn that points at something says no more of it than its title and what to do.
    pub fn licenses(&self, turn: &Turn, title: &str) -> Result<bool, Reason> {
        Ok(self.sent.grammar.licensed(&turn.content, &tokens_of(title)?))
    }

    fn refers(&self, spoken: &str) -> bool {
        self.sent.phrases.iter().any(|phrase| spoken.contains(&format!(" {phrase} ")))
    }

    /// Whether nothing but the vault's cues and function words is in the turn (`_referential_residue`).
    fn only_refers(&self, mut spoken: String) -> bool {
        for phrase in &self.sent.phrases {
            let phrase = format!(" {phrase} ");
            while spoken.contains(&phrase) {
                spoken = spoken.replace(&phrase, " ");
            }
        }
        spoken.split(space).all(|word| word.is_empty() || self.stopword(word) || self.filler(word))
    }

    /// `_acronyms_of`: words of two capitals, in a turn that is not written in capitals throughout.
    fn acronyms(&self, raw: &str, filler: impl Fn(&str) -> bool) -> Words {
        let mut found = Words::new();
        if !raw.chars().any(char::is_lowercase) {
            return found;
        }
        let letters = raw.as_bytes();
        let alphanumeric = |at: usize| letters.get(at).is_some_and(u8::is_ascii_alphanumeric);
        let mut at = 0;
        while at + 1 < letters.len() {
            let pair = letters[at].is_ascii_uppercase() && letters[at + 1].is_ascii_uppercase();
            let joined = at > 0 && (alphanumeric(at - 1) || letters[at - 1] == b'.');
            let dotted = letters.get(at + 2) == Some(&b'.') && letters.get(at + 3).is_some_and(u8::is_ascii_alphabetic);
            if !pair || joined || alphanumeric(at + 2) || dotted {
                at += 1;
                continue;
            }
            let word = raw[at..at + 2].to_ascii_lowercase();
            if !self.stopword(&word) && !filler(&word) {
                found.insert(word);
            }
            at += 2;
        }
        found
    }

    pub fn title_acronyms(&self, title: &str) -> Words {
        self.acronyms(&title.nfkc().collect::<String>(), |_| false)
    }

    /// `_capitalised_terms` of a turn that uses both cases.
    fn capitalised(&self, raw: &str, anywhere: bool) -> Result<Words, Reason> {
        let mut found = Words::new();
        for sentence in raw.split(|c| SENTENCE_ENDS.contains(c)) {
            for (position, word) in raw_words(sentence).into_iter().enumerate() {
                if (position == 0 && !anywhere) || !word.starts_with(char::is_uppercase) {
                    continue;
                }
                found.extend(tokens_of(word)?.iter().filter_map(|token| self.term(token)));
            }
        }
        Ok(found)
    }

    /// `_clears_rare_term_length`: whether a rare word says enough to name something.
    pub fn telling(term: &str, acronyms: &Words) -> bool {
        term.chars().any(letter)
            && (term.chars().count() >= SHORTEST_RARE
                || !term.is_ascii()
                || !term.chars().all(letter)
                || acronyms.contains(term))
    }
}

/// `_is_evidence_cue`: whether the turn holds the words of `cue` in a row.
pub fn cued(cue: &str, words: &[String]) -> Result<bool, Reason> {
    if cue.chars().count() < SHORTEST_CUE {
        return Ok(false);
    }
    let cue = tokens_of(cue)?;
    Ok(!cue.is_empty() && words.windows(cue.len()).any(|window| window == cue))
}

/// Python's `str.isalpha` of one character.
pub fn letter(c: char) -> bool {
    c.general_category_group() == Group::Letter
}

/// `_is_cased`: whether the word can be written with a capital.
pub fn cased_word(word: &str) -> bool {
    word.chars().any(|c| c.to_uppercase().ne(c.to_lowercase()))
}

/// Whether a name holds what ends a clause in a turn.
pub fn breaking(name: &str) -> bool {
    clauses(name).len() > 1
}

fn spaced(words: &[String]) -> String {
    format!(" {} ", words.join(" "))
}

/// `_RAW_WORD`: the words of a turn as written.
fn raw_words(text: &str) -> Vec<&str> {
    let starts = |c: char| matches!(c.general_category_group(), Group::Letter | Group::Number);
    let mut found = Vec::new();
    let mut at = 0;
    while let Some(start) = text[at..].find(starts) {
        let rest = &text[at + start..];
        let end = rest.find(|c| !(starts(c) || matches!(c, '_' | '\'' | '\u{2019}' | '-'))).unwrap_or(rest.len());
        found.push(&rest[..end]);
        at += start + end;
    }
    found
}

/// `_casing_signal`: whether the turn writes words in both cases, so that a capital says something.
fn cased(raw: &str) -> bool {
    let (mut upper, mut lower) = (false, false);
    for first in raw_words(raw).into_iter().filter_map(|word| word.chars().next()) {
        if cased_word(first.encode_utf8(&mut [0; 4])) {
            if first.is_uppercase() { upper = true } else { lower = true }
        }
    }
    upper && lower
}

/// `_CLAUSE_BREAK.split`: punctuation ends a clause, and so does a dash that stands alone.
fn clauses(text: &str) -> Vec<&str> {
    let mut found = Vec::new();
    let mut start = 0;
    let mut at = 0;
    while let Some(c) = text[at..].chars().next() {
        let next = at + c.len_utf8();
        let dash = if at == 0 && c == '-' { Some(0) } else { space(c).then_some(next) };
        let after = dash.map(|dash| dash + text[dash..].bytes().take_while(|c| *c == b'-').count());
        let alone = after.filter(|&after| {
            after > dash.unwrap_or(after) && text[after..].chars().next().is_none_or(space)
        });
        if CLAUSE_ENDS.contains(c) {
            found.push(&text[start..at]);
            start = next;
        } else if let Some(after) = alone {
            found.push(&text[start..at]);
            start = after;
        }
        at = start.max(next);
    }
    found.push(&text[start..]);
    found
}

/// `_run_breaks`: the places between tokens where one part of the turn ends. None when the parts read otherwise than
/// the whole.
fn breaks(parts: Vec<&str>, words: &[String]) -> BTreeSet<usize> {
    let mut found = BTreeSet::new();
    let mut seen: Vec<String> = Vec::new();
    for part in parts {
        found.insert(seen.len());
        seen.extend(tokens(part));
    }
    if seen != words {
        return BTreeSet::new();
    }
    found.retain(|&at| at > 0 && at < words.len());
    found
}
