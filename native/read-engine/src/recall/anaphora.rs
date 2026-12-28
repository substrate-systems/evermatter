//! What a turn points at outside itself (`working_set_anaphora.py`): whether it leans on what was said before, and
//! whether it brings what it points at along, as a quotation, a list or a thing that it introduces.
//!
//! The rules read English by closed word classes, which the worker sends (`read_engine_recall_state._grammar`).

use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

use regex::Regex;
use serde::Deserialize;
use unicode_properties::{GeneralCategory, GeneralCategoryGroup as Group, UnicodeGeneralCategory};

use crate::protocol::Reason;
use crate::search::query::space;

use super::tokens::{normalize, singular, tokens, tokens_of};

type Words = HashSet<String>;

/// The word classes, each under the name of its constant.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Grammar {
    personal_anaphors: Words,
    demonstratives: Words,
    ordinals: Words,
    ordinal_heads: Words,
    bare_pointers: Words,
    determiners: Words,
    elliptical_openers: Vec<Vec<String>>,
    function_words: Words,
    time_words: Words,
    task_vocabulary: Words,
    time_governors: Words,
    time_adverbs: Words,
    pointers: Words,
    clitic_verbs: HashMap<String, String>,
    negated: HashMap<String, String>,
    copulas: Words,
    clock_numbers: Words,
    introducers: Words,
    novel: Words,
    possession: Words,
    local_subjects: Words,
    neutral_heads: Words,
    auxiliaries: Words,
    prepositions: Words,
    possessives: Words,
    nominal_modifiers: Words,
    discourse: Words,
    wh_words: Words,
    selectors: Words,
    subordinators: Words,
    adjunct_prepositions: Words,
    complement_modifiers: Words,
    weather_heads: Words,
    distance_heads: Words,
    date_clock_heads: Words,
    closing_idioms: Vec<Vec<String>>,
    acknowledgement_words: Words,
    relative_markers: Words,
    coordinators: Words,
    clause_restarts: Words,
    historical_prepositions: Words,
    articles: Words,
    speech_participants: Words,
    negations: Words,
    elliptical_clauses: Vec<[String; 2]>,
    inverted_starts: Words,
    perfect_auxiliaries: Words,
    irregular_participles: Words,
    presentation_starts: Words,
    manner_heads: Words,
    non_request_openers: Words,
    place_complements: Words,
    alternative_separators: Words,
    alternative_coordinators: Words,
    dummy_auxiliaries: Words,
    fronted_time_clauses: Vec<[String; 2]>,
    fronted_adjunct_heads: Words,
    /// `_TASK_FORMS` and `_TIME_FORMS`: words that name a step or a time, in each inflection.
    #[serde(skip)]
    spent: Words,
    /// `_TASK_FORMS` alone.
    #[serde(skip)]
    tasks: Words,
}

fn known(sets: &[&Words], word: &str) -> bool {
    sets.iter().any(|set| set.contains(word))
}

/// `forms`: the word and what it may be an inflection of.
fn forms(word: &str) -> Words {
    let mut out: Words = [word.to_owned(), singular(word)].into();
    let endings: [(&str, &[&str]); 7] = [
        ("ies", &["y"]),
        ("ied", &["y"]),
        ("es", &[""]),
        ("s", &[""]),
        ("ed", &["", "e"]),
        ("ing", &["", "e"]),
        ("er", &["", "e"]),
    ];
    for (ending, replacements) in endings {
        let Some(stem) = word.strip_suffix(ending).filter(|stem| stem.chars().count() > 1) else { continue };
        out.extend(replacements.iter().map(|tail| format!("{stem}{tail}")));
        let mut last = stem.chars().rev();
        let (one, two) = (last.next(), last.next());
        if matches!(ending, "ed" | "ing") && last.next().is_some() && one == two {
            out.extend(one.and_then(|c| stem.strip_suffix(c)).map(str::to_owned));
        }
    }
    out
}

/// `working_set_anaphora._PUNCTUATION`.
const PUNCTUATION: [&str; 15] =
    ["/", "|", ".", "!", "?", ";", ":", "=", ",", "\n", "\r", "\u{2013}", "\u{2014}", "->", "\u{2192}"];

fn punctuation(word: &str) -> bool {
    PUNCTUATION.contains(&word)
}

fn decimal(word: &str) -> bool {
    !word.is_empty() && word.chars().all(|c| c.general_category() == GeneralCategory::DecimalNumber)
}

fn alphanumeric(c: char) -> bool {
    matches!(c.general_category_group(), Group::Letter | Group::Number)
}

impl Grammar {
    pub fn prepare(&mut self) {
        let inflected = |words: &Words| -> Words { words.iter().flat_map(|word| forms(word)).collect() };
        self.tasks = inflected(&self.task_vocabulary);
        self.spent = inflected(&self.time_words).into_iter().chain(self.tasks.iter().cloned()).collect();
    }

    /// `_words`: tokens without their contractions.
    fn words<'t>(&self, tokens: impl IntoIterator<Item = &'t str>) -> Vec<String> {
        let mut words = Vec::new();
        for token in tokens {
            if token == "let's" {
                words.extend(["let".to_owned(), "us".to_owned()]);
                continue;
            }
            match token.split_once('\'').filter(|(head, _)| !head.is_empty()) {
                Some((head, "t")) => {
                    let verb = self.negated.get(head).map_or(head.strip_suffix('n').unwrap_or(head), String::as_str);
                    words.extend([verb.to_owned(), "not".to_owned()]);
                }
                Some((head, tail)) => {
                    words.push(head.to_owned());
                    if let Some(verb) = self.clitic_verbs.get(tail).filter(|_| self.function_words.contains(head)) {
                        words.push(verb.clone());
                    }
                }
                None => words.extend(token.split('-').filter(|part| !part.is_empty()).map(str::to_owned)),
            }
        }
        words
    }

    fn grammatical(&self, word: &str) -> bool {
        known(&[&self.function_words, &self.pointers, &self.clock_numbers], word)
    }

    /// `points_back`: whether the turn needs what was said before it.
    pub fn points_back(&self, tokens: &[String], cue: bool, follow_up_markers: &Words) -> bool {
        let words = self.words(tokens.iter().map(String::as_str));
        if self.closing(&words) || (0..words.len()).any(|at| words[at] == "it" && self.dummy_it(&words, at)) {
            return false;
        }
        if cue || self.elliptical_openers.iter().any(|opener| words.starts_with(opener)) {
            return true;
        }
        let marker = |word: &str| {
            (follow_up_markers.contains(word) && !self.bare_pointers.contains(word))
                || known(&[&self.personal_anaphors, &self.demonstratives], word)
        };
        for (at, word) in words.iter().enumerate().filter(|(_, word)| marker(word)) {
            let following = words.get(at + 1).map_or("", String::as_str);
            let time = !self.time_adverbs.contains(following)
                && forms(following).iter().any(|form| self.time_words.contains(form));
            if !(self.time_governors.contains(word) && time) {
                return true;
            }
        }
        words.windows(2).any(|pair| {
            let (left, right) = (pair[0].as_str(), pair[1].as_str());
            (self.bare_pointers.contains(right)
                && known(&[&self.determiners, &self.demonstratives, &self.ordinals], left))
                || (self.ordinals.contains(left) && self.ordinal_heads.contains(right))
        })
    }

    /// `content_words`: the words that name something, in order. `vocabulary` holds the words of the vault's own cues.
    pub fn content_words(&self, tokens: &[String], vocabulary: &Words) -> Vec<String> {
        let mut words = self.words(tokens.iter().map(String::as_str));
        words.retain(|word| {
            word.chars().any(|c| c.general_category_group() == Group::Letter)
                && !self.grammatical(word)
                && !forms(word)
                    .iter()
                    .any(|form| self.spent.contains(form) || (vocabulary.contains(form) && !self.grammatical(form)))
        });
        words
    }

    /// Whether each of the words names a step or stands in the title, whose words are `title`.
    pub fn licensed(&self, content: &[String], title: &[String]) -> bool {
        let named: Words = self.words(title.iter().map(String::as_str)).iter().flat_map(|word| forms(word)).collect();
        content.iter().all(|word| forms(word).iter().any(|form| self.tasks.contains(form) || named.contains(form)))
    }

    /// `_closing`: a phrase that ends a conversation, with nothing but thanks around it.
    fn closing(&self, words: &[String]) -> bool {
        self.closing_idioms.iter().any(|idiom| {
            (0..(words.len() + 1).saturating_sub(idiom.len())).any(|at| {
                words[at..].starts_with(idiom)
                    && words[..at].iter().chain(&words[at + idiom.len()..]).all(|word| self.acknowledgement_words.contains(word))
            })
        })
    }

    /// `_dummy_time_it`: an "it" that stands for the time, the weather or a distance.
    fn dummy_it(&self, words: &[String], index: usize) -> bool {
        let word = |at: usize| words.get(at).map_or("", String::as_str);
        let mut start = index + 1;
        while start < words.len() && self.dummy_auxiliaries.contains(word(start)) {
            start += 1;
        }
        if self.copulas.contains(word(start)) {
            start += 1;
        } else {
            let before = words[..index].iter().rev().map(String::as_str);
            let mut before = before.skip(usize::from(index > 0 && words[index - 1] == "not"));
            if !before.next().is_some_and(|word| self.copulas.contains(word)) {
                return false;
            }
        }
        while start < words.len() && self.complement_modifiers.contains(word(start)) {
            start += 1;
        }
        let complement = words.get(start..).unwrap_or(&[]);
        let any = |word: &str, sets: &[&Words]| forms(word).iter().any(|form| known(sets, form));
        let fronted = self.fronted_time_clauses.iter().any(|opener| words.starts_with(opener))
            || (words.len() > 1 && words[0] == "how" && any(&words[1], &[&self.weather_heads, &self.distance_heads]));
        let Some(head) = complement.first() else { return fronted };
        if self.adjunct_prepositions.contains(head)
            || (fronted && self.fronted_adjunct_heads.contains(head))
        {
            return fronted;
        }
        let next = complement.get(1).map_or("", String::as_str);
        if known(&[&self.ordinal_heads, &self.ordinals], head) && self.adjunct_prepositions.contains(next) {
            return false;
        }
        if self.ordinals.contains(head) {
            return next == "of" && complement[2..].iter().any(|word| any(word, &[&self.time_words]));
        }
        if self.ordinal_heads.contains(head) && words[index + 1..start].iter().any(|word| word == "the") {
            return false;
        }
        any(head, &[&self.date_clock_heads, &self.weather_heads, &self.distance_heads]) || decimal(head)
    }

    /// `surface_analysis`: the turn's tokens with each quotation and code span as one, and the kind of material that
    /// the turn itself brings ("" for none).
    pub fn surface(&self, text: &str) -> Result<(Vec<String>, &'static str), Reason> {
        let characters: Vec<char> = text.chars().collect();
        let (spans, quoted) = opaque_spans(&characters);
        let read = |from: usize, to: usize| characters[from..to].iter().collect::<String>();
        let mut tokens = Vec::new();
        let mut surface = String::new();
        let mut start = 0;
        for (left, right, token) in spans {
            let part = read(start, left);
            tokens.extend(tokens_of(&part)?);
            tokens.push(token.to_owned());
            surface.push_str(&part);
            surface.push(' ');
            surface.extend(characters[left..right].iter().filter(|c| **c == '\n'));
            start = right;
        }
        let rest = read(start, characters.len());
        tokens.extend(tokens_of(&rest)?);
        surface.push_str(&rest);
        if quoted {
            return Ok((tokens, "quotation"));
        }
        Ok((tokens, Scanner::new(self, &normalize(&surface)?).local_material()))
    }
}

/// Python's `str.splitlines` with the ends kept, over characters.
pub fn lines(text: &[char]) -> Vec<(usize, usize)> {
    let mut found = Vec::new();
    let mut start = 0;
    let mut at = 0;
    while at < text.len() {
        let ends = matches!(text[at], '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}');
        at += if text[at] == '\r' && text.get(at + 1) == Some(&'\n') { 2 } else { 1 };
        if ends {
            found.push((start, at));
            start = at;
        }
    }
    if start < text.len() {
        found.push((start, text.len()));
    }
    found
}

fn expanded(line: &[char]) -> Vec<char> {
    let mut out = Vec::with_capacity(line.len());
    let mut column = 0;
    for &c in line {
        match c {
            '\t' => {
                let width = 4 - column % 4;
                out.extend(std::iter::repeat_n(' ', width));
                column += width;
            }
            '\n' | '\r' => {
                out.push(c);
                column = 0;
            }
            _ => {
                out.push(c);
                column += 1;
            }
        }
    }
    out
}

fn blank(line: &[char]) -> bool {
    line.iter().all(|c| space(*c))
}

/// ` {0,3}`: the spaces that may stand before the mark of a block.
fn indent(line: &[char]) -> usize {
    line.iter().take(3).take_while(|c| **c == ' ').count()
}

/// `_BLOCKQUOTE`: the length of the mark that opens a quoted line.
fn quote_mark(line: &[char]) -> Option<usize> {
    let at = indent(line);
    (line.get(at) == Some(&'>')).then(|| at + 1 + usize::from(line.get(at + 1) == Some(&' ')))
}

/// `_LIST_MARKER`: the length of the mark that opens a list item, with the spaces after it.
fn list_mark(line: &[char]) -> Option<usize> {
    let mut at = indent(line);
    if matches!(line.get(at), Some('-' | '*' | '+')) {
        at += 1;
    } else {
        let digits = line[at..].iter().take_while(|c| c.general_category() == GeneralCategory::DecimalNumber).count();
        at += digits;
        if !(1..=9).contains(&digits) || !matches!(line.get(at), Some('.' | ')')) {
            return None;
        }
        at += 1;
    }
    let spaces = line[at..].iter().take_while(|c| **c == ' ').count();
    at += spaces;
    let ends = at == line.len() || (at + 1 == line.len() && line[at] == '\n');
    ((1..=4).contains(&spaces) && (ends || !space(line[at]))).then_some(at)
}

/// `_BLOCK_START`: whether the line starts a block of its own.
fn starts_block(line: &[char]) -> bool {
    static START: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            r"^ {0,3}(?:>|[-*+](?:[\s\x1c-\x1f]|$)|\d{1,9}[.)](?:[\s\x1c-\x1f]|$)|`{3,}|~{3,}|#{1,6}(?:[\s\x1c-\x1f]|$)|<[/!?a-zA-Z]|(?:[-*_][\s\x1c-\x1f]*){3,}$|=+[\s\x1c-\x1f]*$)",
        )
        .expect("a constant pattern")
    });
    START.is_match(&line.iter().collect::<String>())
}

/// `_FENCE`: the mark, its length and the text after it, of a line that is a code fence.
fn fence(line: &[char]) -> Option<(char, usize, &[char])> {
    let at = indent(line);
    let mark = *line.get(at).filter(|c| matches!(c, '`' | '~'))?;
    let length = line[at..].iter().take_while(|c| **c == mark).count();
    let end = line.iter().rposition(|c| !matches!(c, '\n' | '\r')).map_or(0, |last| last + 1);
    let rest = line.get(at + length..end)?;
    (length >= 3 && !rest.iter().any(|c| matches!(c, '\n' | '\r'))).then_some((mark, length, rest))
}

/// `_continue_containers`: the line inside the quotes and lists that it continues, and how many those are.
fn contained<'l>(mut line: &'l [char], containers: &[usize]) -> (&'l [char], usize) {
    for (index, &width) in containers.iter().enumerate() {
        if width > 0 {
            if line.len() >= width && line[..width].iter().all(|c| *c == ' ') {
                line = &line[width..];
            } else if !blank(line) {
                return (line, index);
            }
        } else {
            match quote_mark(line) {
                Some(length) => line = &line[length..],
                None => return (line, index),
            }
        }
    }
    (line, containers.len())
}

const CODE: &str = "`code`";

/// `_opaque_spans`: the quotations and code spans, and whether one is a quotation.
fn opaque_spans(text: &[char]) -> (Vec<(usize, usize, &'static str)>, bool) {
    let lines: Vec<(usize, usize, Vec<char>)> =
        lines(text).into_iter().map(|(start, end)| (start, end, expanded(&text[start..end]))).collect();
    let starts: HashMap<usize, usize> = lines.iter().enumerate().map(|(at, line)| (line.0, at)).collect();
    let mut spans = Vec::new();
    let mut quoted = false;
    let mut containers: Vec<usize> = Vec::new();
    let mut paragraph = false;
    let mut unclosed: Vec<char> = Vec::new();
    let mut index = 0;
    while index < text.len() {
        if let Some(&number) = starts.get(&index) {
            let (mut line, continued) = contained(&lines[number].2, &containers);
            if !(paragraph && !blank(line) && !starts_block(line)) {
                containers.truncate(continued);
            }
            loop {
                if let Some(length) = quote_mark(line) {
                    containers.push(0);
                    line = &line[length..];
                } else if let Some(length) = list_mark(line) {
                    containers.push(length);
                    line = &line[length..];
                } else {
                    break;
                }
            }
            paragraph = !blank(line) && !starts_block(line);
            let opened = fence(line).filter(|(mark, _, rest)| *mark != '`' || !rest.contains(&'`'));
            if let Some((mark, length, _)) = opened {
                let mut end = text.len();
                for (start, line_end, body) in &lines[number + 1..] {
                    let (body, continued) = contained(body, &containers);
                    if continued < containers.len() {
                        end = *start;
                        break;
                    }
                    if fence(body).is_some_and(|(by, closing, rest)| by == mark && closing >= length && blank(rest)) {
                        end = *line_end;
                        break;
                    }
                }
                spans.push((index, end, CODE));
                index = end;
                continue;
            }
        }
        let c = text[index];
        if c == '`' {
            let length = text[index..].iter().take_while(|c| **c == '`').count();
            match closing_run(text, index + length, length) {
                Some(end) => {
                    spans.push((index, end, CODE));
                    index = end;
                }
                None => index += length,
            }
            continue;
        }
        let closer = match c {
            '"' | '\'' => Some(c),
            '\u{201c}' => Some('\u{201d}'),
            '\u{2018}' => Some('\u{2019}'),
            '\u{ab}' => Some('\u{bb}'),
            _ => None,
        };
        let apostrophe = c == '\'' && index > 0 && alphanumeric(text[index - 1]);
        if let Some(closer) = closer.filter(|_| !apostrophe && !unclosed.contains(&c)) {
            let inside_word = |at: usize| {
                matches!(c, '\'' | '\u{2018}')
                    && at + 1 < text.len()
                    && alphanumeric(text[at - 1])
                    && alphanumeric(text[at + 1])
            };
            match (index + 1..text.len()).find(|&at| text[at] == closer && !inside_word(at)) {
                Some(end) => {
                    spans.push((index, end + 1, "`quote`"));
                    quoted = true;
                    index = end + 1;
                }
                None => {
                    unclosed.push(c);
                    index += 1;
                }
            }
            continue;
        }
        index += 1;
    }
    (spans, quoted)
}

/// The end of the next run of exactly `length` backticks.
fn closing_run(text: &[char], mut at: usize, length: usize) -> Option<usize> {
    while at < text.len() {
        if text[at] != '`' {
            at += 1;
            continue;
        }
        let run = text[at..].iter().take_while(|c| **c == '`').count();
        at += run;
        if run == length {
            return Some(at);
        }
    }
    None
}

#[derive(Clone, Copy, PartialEq)]
enum Role {
    Subject,
    Predicate,
    Object,
    Adjunct,
    Presentation,
    Copular,
    Acquired,
    Manner,
}

struct Nominal {
    start: usize,
    end: usize,
    role: Role,
    head: String,
    pointer: bool,
    quantified: bool,
    possessive: String,
    relative: bool,
    historical: bool,
    ordinal: bool,
    members: usize,
}

struct Construction {
    end: usize,
    nominals: Vec<Nominal>,
    finite: bool,
    question: bool,
    elliptical: bool,
    request: bool,
    selector: bool,
}

struct Scanner<'g> {
    grammar: &'g Grammar,
    words: Vec<String>,
}

impl<'g> Scanner<'g> {
    fn new(grammar: &'g Grammar, visible: &str) -> Scanner<'g> {
        let characters: Vec<char> = visible.chars().collect();
        let mut words = Vec::new();
        for (start, end) in lines(&characters) {
            let line = &characters[start..end];
            let mut part = String::new();
            let mut rest = line[list_mark(line).unwrap_or(0)..].iter().peekable();
            while let Some(&c) = rest.next() {
                let arrow = c == '-' && rest.next_if(|next| **next == '>').is_some();
                let mark = if arrow { "->".to_owned() } else { c.to_string() };
                if punctuation(&mark) {
                    grammar.spoken(&std::mem::take(&mut part), &mut words);
                    words.push(mark);
                } else {
                    part.push(c);
                }
            }
            grammar.spoken(&part, &mut words);
        }
        Scanner { grammar, words }
    }

    fn word(&self, at: usize) -> &str {
        self.words.get(at).map_or("", String::as_str)
    }

    /// `_nominal`: the thing that is named from `start` on.
    fn nominal(&self, start: usize, role: Role) -> Nominal {
        let g = self.grammar;
        let mut span = Nominal {
            start,
            end: start,
            role,
            head: String::new(),
            pointer: false,
            quantified: false,
            possessive: String::new(),
            relative: false,
            historical: false,
            ordinal: false,
            members: 1,
        };
        let mut governed =
            start > 0 && known(&[&g.determiners, &g.demonstratives, &g.ordinals], &self.words[start - 1]);
        let mut complement = false;
        let mut member = false;
        while span.end < self.words.len() {
            let index = span.end;
            let word = self.words[index].as_str();
            let following = self.word(index + 1);
            let headed = !span.head.is_empty();
            if punctuation(word) || g.auxiliaries.contains(word) {
                break;
            }
            if headed
                && (role != Role::Copular || governed)
                && !complement
                && !following.is_empty()
                && !punctuation(following)
                && (g.relative_markers.contains(word) || g.local_subjects.contains(word))
            {
                span.relative = true;
                while span.end < self.words.len() && !punctuation(&self.words[span.end]) {
                    span.end += 1;
                }
                break;
            }
            if g.subordinators.contains(word)
                && span.end > start
                && !(complement && !headed && g.demonstratives.contains(word))
            {
                break;
            }
            if g.coordinators.contains(word) {
                if word == "but"
                    || (role == Role::Copular && !governed)
                    || known(&[&g.auxiliaries, &g.local_subjects], following)
                    || g.clause_restarts.contains(following)
                    || span.historical
                    || span.pointer
                {
                    break;
                }
                member = headed;
                span.end += 1;
                continue;
            }
            if g.prepositions.contains(word) {
                if word == "of" && (headed || span.quantified || span.ordinal) {
                    complement = true;
                    span.end += 1;
                    continue;
                }
                if headed
                    && g.historical_prepositions.contains(word)
                    && known(&[&g.personal_anaphors, &g.demonstratives], following)
                {
                    span.historical = true;
                    span.end += 2;
                    continue;
                }
                if span.historical && g.adjunct_prepositions.contains(word) {
                    let mut tail = index + 1;
                    while g.complement_modifiers.contains(self.word(tail)) {
                        tail += 1;
                    }
                    if g.time_words.contains(self.word(tail)) {
                        span.end = tail + 1;
                        continue;
                    }
                }
                break;
            }
            if span.historical {
                if known(&[&g.discourse, &g.time_adverbs], word) {
                    span.end += 1;
                    continue;
                }
                break;
            }
            if span.pointer && !complement {
                break;
            }
            let own = !complement && !member;
            if g.possessives.contains(word) || word.ends_with("'s") {
                if headed && own {
                    break;
                }
                if span.possessive.is_empty() {
                    span.possessive = word.to_owned();
                }
                governed = true;
                span.end += 1;
                continue;
            }
            if g.articles.contains(word) || known(&[&g.demonstratives, &g.introducers], word) {
                if headed && own {
                    break;
                }
                span.quantified |= g.introducers.contains(word);
                governed = true;
                if g.demonstratives.contains(word)
                    && !known(&[&g.nominal_modifiers, &g.possessives], following)
                    && (following.is_empty()
                        || punctuation(following)
                        || known(&[&g.auxiliaries, &g.prepositions, &g.local_subjects], following))
                {
                    span.pointer = true;
                }
                span.end += 1;
                continue;
            }
            if known(&[&g.nominal_modifiers, &g.discourse], word) {
                span.quantified |= g.novel.contains(word);
                span.ordinal |= g.ordinals.contains(word);
                span.end += 1;
                continue;
            }
            if known(&[&g.personal_anaphors, &g.local_subjects], word) || g.speech_participants.contains(word) {
                if headed {
                    break;
                }
                span.pointer = true;
                span.end += 1;
                break;
            }
            if g.wh_words.contains(word) || g.negations.contains(word) {
                break;
            }
            if g.bare_pointers.contains(word) && (governed || span.ordinal) && !complement {
                span.pointer = !span.quantified;
                if span.quantified {
                    span.head = word.to_owned();
                }
                span.end += 1;
                break;
            }
            if word == "one" && following == "of" {
                span.quantified = true;
                span.end += 1;
                continue;
            }
            if member {
                span.members += 1;
                member = false;
            }
            if decimal(&span.head) || g.clock_numbers.contains(&span.head) {
                span.quantified = true;
                span.head = word.to_owned();
            } else if !headed || complement {
                span.head = word.to_owned();
            }
            complement = false;
            span.end += 1;
        }
        span
    }

    /// `_construction`: one clause from `start` on.
    fn construction(&self, start: usize) -> Construction {
        let g = self.grammar;
        let length = self.words.len();
        let mut span = Construction {
            end: start,
            nominals: Vec::new(),
            finite: false,
            question: false,
            elliptical: false,
            request: false,
            selector: false,
        };
        let mut index = start;
        while index < length && g.discourse.contains(self.word(index)) {
            index += 1;
        }
        let content = index;
        span.elliptical = g.elliptical_clauses.iter().any(|opener| self.words[index..].starts_with(opener));
        if span.elliptical {
            index += 2;
        } else if g.wh_words.contains(self.word(index)) {
            span.question = true;
            index += 1;
        }
        if g.auxiliaries.contains(self.word(index)) {
            let following = self.word(index + 1);
            let inverted = g.inverted_starts.contains(following)
                || known(
                    &[&g.local_subjects, &g.personal_anaphors, &g.demonstratives, &g.possessives, &g.introducers],
                    following,
                );
            span.question |= inverted;
            if inverted {
                span.finite = true;
                index += 1;
            }
        }
        let mut role = if span.elliptical { Role::Object } else { Role::Subject };
        let mut subject: Option<usize> = None;
        let mut object_seen = false;
        while index < length && !punctuation(&self.words[index]) && !g.coordinators.contains(&self.words[index]) {
            let word = self.words[index].as_str();
            let following = self.word(index + 1);
            if g.discourse.contains(word) || word == "not" {
                index += 1;
                continue;
            }
            if g.prepositions.contains(word) {
                role = if g.local_subjects.contains(following) || following == "it" { Role::Subject } else { Role::Adjunct };
                let infinitive = word == "to"
                    && index + 2 < length
                    && following != "the"
                    && !known(
                        &[
                            &g.introducers,
                            &g.possessives,
                            &g.demonstratives,
                            &g.personal_anaphors,
                            &g.auxiliaries,
                            &g.prepositions,
                            &g.nominal_modifiers,
                        ],
                        following,
                    )
                    && g.demonstratives.contains(self.word(index + 2));
                if infinitive {
                    let mut tail = index + 3;
                    if g.prepositions.contains(self.word(tail)) {
                        tail += 1;
                    }
                    if tail >= length || punctuation(&self.words[tail]) || g.coordinators.contains(&self.words[tail]) {
                        role = Role::Predicate;
                    }
                }
                if role == Role::Subject {
                    subject = None;
                    object_seen = false;
                }
                index += 1;
                continue;
            }
            if g.subordinators.contains(word) {
                role = Role::Subject;
                subject = None;
                object_seen = false;
                index += 1;
                continue;
            }
            let determined =
                word == "the" || known(&[&g.introducers, &g.possessives, &g.demonstratives], word);
            if g.auxiliaries.contains(word) || (role == Role::Predicate && !determined) {
                span.finite = true;
                let has = g.perfect_auxiliaries.contains(word);
                let copula = g.copulas.contains(word);
                let neutral = g.neutral_heads.contains(following);
                let perfect = has
                    && !neutral
                    && (following.ends_with("ed")
                        || following.ends_with("ing")
                        || g.irregular_participles.contains(following));
                let progressive =
                    copula && following.ends_with("ing") && !g.time_words.contains(following) && !neutral;
                role = if perfect || progressive || (g.auxiliaries.contains(word) && !copula && !has) {
                    Role::Predicate
                } else if copula {
                    let place = subject.is_some_and(|at: usize| {
                        g.presentation_starts.contains(&self.words[span.nominals[at].start])
                    });
                    if place { Role::Presentation } else { Role::Copular }
                } else if g.possession.contains(word) {
                    Role::Acquired
                } else {
                    Role::Object
                };
                index += 1;
                continue;
            }
            let mut nominal = self.nominal(index, role);
            if nominal.end == index {
                index += 1;
                continue;
            }
            if object_seen && role == Role::Object && g.manner_heads.contains(&nominal.head) {
                nominal.role = Role::Manner;
            }
            object_seen |= matches!(role, Role::Object | Role::Acquired);
            index = nominal.end;
            span.nominals.push(nominal);
            if role == Role::Subject {
                subject = Some(span.nominals.len() - 1);
                role = Role::Predicate;
            } else if role == Role::Copular {
                role = Role::Object;
            }
        }
        span.end = index;
        span.question |= self.word(index) == "?";
        span.selector = self.words[start..index.min(length)].iter().any(|word| g.selectors.contains(word));
        if let [nominal] = &span.nominals[..] {
            let opener = self.words[nominal.start].as_str();
            span.request = !span.finite
                && nominal.start == content
                && nominal.historical
                && g.introducers.contains(opener)
                && !g.non_request_openers.contains(opener);
        }
        span
    }

    /// `_introduces_local`: whether the clause brings a thing of its own.
    fn introduces(&self, span: &Construction) -> bool {
        let g = self.grammar;
        let subject = span.nominals.iter().find(|nominal| nominal.role == Role::Subject);
        span.nominals.iter().any(|nominal| {
            let headed = !nominal.head.is_empty();
            if nominal.relative && headed {
                return true;
            }
            if nominal.role == Role::Manner {
                return false;
            }
            if nominal.quantified && (headed || !span.question) && !nominal.pointer && !span.request {
                return true;
            }
            let possessed = !nominal.possessive.is_empty();
            if possessed
                && nominal.possessive != "its"
                && nominal.role != Role::Adjunct
                && !span.question
                && !span.elliptical
            {
                return true;
            }
            if headed
                && !nominal.pointer
                && matches!(nominal.role, Role::Acquired | Role::Presentation)
                && !(span.question && possessed)
            {
                return true;
            }
            nominal.role == Role::Copular
                && subject.is_some_and(|subject| !subject.head.is_empty() && !subject.pointer)
                && (decimal(&nominal.head)
                    || known(&[&g.time_words, &g.clock_numbers], &nominal.head)
                    || g.place_complements.contains(&nominal.head))
        })
    }

    fn local_material(&self) -> &'static str {
        let g = self.grammar;
        let mut index = 0;
        let mut previous: Option<Construction> = None;
        let mut separator = "";
        let mut members = 0;
        let mut selected = false;
        while index < self.words.len() {
            if punctuation(&self.words[index]) || g.coordinators.contains(&self.words[index]) {
                separator = &self.words[index];
                index += 1;
                continue;
            }
            let span = self.construction(index);
            if self.introduces(&span) {
                return "introduced";
            }
            let value = !span.question
                && !span.request
                && (span.finite || span.nominals.iter().any(|nominal| !nominal.head.is_empty() && !nominal.pointer));
            let named = |previous: &Construction| {
                let mut subjects = previous.nominals.iter().filter(|nominal| nominal.role == Role::Subject);
                subjects.any(|nominal| !nominal.head.is_empty() || nominal.ordinal)
            };
            if value
                && matches!(separator, ":" | "=" | "->" | "\u{2192}")
                && previous.as_ref().is_some_and(|previous| !previous.question && named(previous))
            {
                return "introduced";
            }
            if span.selector {
                if members >= 2 {
                    return "alternatives";
                }
                selected = matches!(self.word(span.end), ":" | "\u{2014}" | "\u{2013}" | "\n");
                members = 0;
            } else if value {
                let apart = !g.alternative_separators.contains(separator)
                    || (g.alternative_coordinators.contains(separator)
                        && (span.finite || previous.as_ref().is_some_and(|previous| previous.finite)));
                if members > 0 && apart {
                    members = 0;
                    selected = false;
                }
                members += span.nominals.iter().map(|nominal| nominal.members).max().unwrap_or(1);
                if selected && members >= 2 {
                    return "alternatives";
                }
            } else {
                members = 0;
                selected = false;
            }
            index = span.end.max(index + 1);
            previous = Some(span);
        }
        ""
    }
}

impl Grammar {
    /// The words of one stretch between marks, a possessive name kept whole.
    fn spoken(&self, part: &str, words: &mut Vec<String>) {
        for token in tokens(part) {
            match token.strip_suffix("'s") {
                Some(owner) if !self.function_words.contains(owner) => words.push(token),
                _ => words.extend(self.words([token.as_str()])),
            }
        }
    }
}
