//! What a query asks for: its literal needles, its stems and the words they come from (`find_results.py`,
//! `find_policy.py`).

use std::collections::HashSet;

use crate::protocol::Reason;

use super::filters::Filters;
use super::pagination;
use super::question_text;
use super::words::{self, Unit};

/// `commands._validated_find_limit`.
pub(super) const MOST_HITS: usize = 100;

/// Python's `str.isspace` of one character.
pub fn space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// Where `str.splitlines` ends a line.
pub fn breaks(c: char) -> bool {
    matches!(c, '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}')
}

/// One word of the query: its distinct stems and how many of them a page must hold to hold the word.
struct Word {
    stems: Vec<String>,
    run: bool,
    required: usize,
}

impl Word {
    fn present(&self, page: &HashSet<String>) -> bool {
        self.stems.iter().filter(|stem| page.contains(*stem)).count() >= self.required
    }

    fn content(&self, function: &HashSet<String>) -> bool {
        self.run || !self.stems.iter().all(|stem| function.contains(stem))
    }
}

pub struct Query {
    /// As the caller wrote it.
    pub text: String,
    /// `text.lower().strip()`.
    pub norm: String,
    pub needles: Vec<String>,
    /// The query-side stems, repeats included, as the text index is asked for them.
    pub stems: Vec<String>,
    /// `stem_tokens_present`: per white-space word, its own stem or the units it holds.
    tokens: Vec<Token>,
    pub anchor_stems: HashSet<String>,
    words: Vec<Word>,
    /// The limit that the caller wrote, which the search log keeps.
    pub asked: i64,
    /// The caller ruled out a rerank, which the search log keeps.
    pub never_rerank: bool,
    /// Whether each hit says all that it holds (`detail` "full").
    pub full: bool,
    /// Whether the text lanes also read the notes outside the managed folder (`scope` "vault").
    pub vault: bool,
    /// What the caller asks of the pages besides the words.
    pub filters: Filters,
    /// Whether a preview leaves half a link out at its cuts (`find_results.whole_links_for_caller`). Only
    /// `search::admit` sets it, for the owner that it admitted; without it every preview is the plain cut.
    pub whole_links: bool,
    /// How many page hits to prepare, before the release slice.
    pub shown: usize,
    /// How many hits the search looks for, which sets how deep each lane is read.
    pub pool: usize,
    /// The values lane uses the unclamped retrieval limit.
    pub value_limit: usize,
}

enum Token {
    Stem(String),
    Units(Vec<Unit>),
}

impl Query {
    /// The catalogue's flag on each page that the text lanes and the filters read (`lexstore._browse_scope_column`).
    pub fn scope(&self) -> &'static str {
        if self.vault { "in_vault" } else { "in_kb" }
    }

    /// A query the port reads under the worker’s word and case rules.
    /// `spare` caps the extra candidates the release gate requests (`egress.pool_limit`).
    pub fn parse(text: &str, asked: i64, spare: i64) -> Result<Query, Reason> {
        question_text::check(text)?;
        let norm = text.to_lowercase().trim_matches(space).to_owned();
        if norm.contains('\0') {
            return Err(Reason::QuestionNul);
        }
        let units = |text: &str| words::question_units(text, true);
        let stems = units(text)?.into_iter().flat_map(|unit| unit.stems).collect();
        let mut tokens = Vec::new();
        let mut grouped = Vec::new();
        let mut anchor_stems = HashSet::new();
        for word in norm.split(space).filter(|word| !word.is_empty()) {
            let found = units(word)?;
            if word.is_ascii() {
                anchor_stems.insert(words::stem_word(word));
            } else {
                anchor_stems.extend(found.iter().flat_map(|unit| unit.stems.iter().cloned()));
            }
            tokens.push(if word.is_ascii() || found.is_empty() {
                Token::Stem(words::stem_word(word))
            } else {
                Token::Units(found.clone())
            });
            group(word, found, &mut grouped);
        }
        let most = |hits: i64| hits.clamp(1, MOST_HITS as i64) as usize;
        let retrieval = pagination::retrieval_limit(asked, spare);
        let (shown, pool) = (most(asked), most(retrieval));
        let value_limit = retrieval.clamp(0, MOST_HITS as i64) as usize;
        let needles = needles(&norm);
        // Python emits one AND clause per needle, including duplicates. Keep space
        // below SQLite's default depth of 1000 for the other predicates in its query.
        if needles.len() > 990 {
            return Err(Reason::QuestionLiteralLimit);
        }
        Ok(Query { needles, text: text.to_owned(), norm, stems, tokens, anchor_stems, words: grouped, asked, never_rerank: false, full: false, vault: false, filters: Filters::default(), whole_links: false, shown, pool, value_limit })
    }

    /// A search without words lists the newest pages (`browse`), and no lane ranks them.
    pub fn lists(&self) -> bool {
        self.norm.is_empty()
    }

    pub fn words(&self) -> impl Iterator<Item = &str> {
        self.norm.split(space).filter(|word| !word.is_empty())
    }

    /// `find_policy.query_word_count`: white-space words, each unspaced run inside one counted as a word.
    pub fn word_count(&self) -> usize {
        self.words()
            .map(|word| match words::question_units(word, true) {
                Ok(units) if !word.is_ascii() => {
                    let runs = units.iter().filter(|unit| unit.run).count();
                    runs + usize::from(units.is_empty() || runs != units.len())
                }
                _ => 1,
            })
            .sum()
    }

    /// `literal_tokens_present`.
    pub fn literal_in(&self, title_norm: &str, body_norm: &str) -> bool {
        self.needles.iter().all(|needle| title_norm.contains(needle.as_str()) || body_norm.contains(needle.as_str()))
    }

    /// `stem_tokens_present`: every word of the query is in the page, by stem.
    pub fn stems_in(&self, page: &HashSet<String>) -> bool {
        self.tokens.iter().all(|token| match token {
            Token::Stem(stem) => page.contains(stem),
            Token::Units(units) => units.iter().all(|unit| words::present(unit, page)),
        })
    }

    /// Most words of the query are in the page, and one of them is no function word (`_supported_stems`).
    pub fn supported(&self, page: &HashSet<String>, function: &HashSet<String>) -> bool {
        let present = self.words.iter().filter(|word| word.present(page)).count();
        2 * present > self.words.len() && self.content_held(page, function) > 0
    }

    /// `find_policy.title_in_query`: the whole title stands in the query, word after word, and says more than grammar.
    pub fn names(&self, title: &str, function: &HashSet<String>) -> Result<bool, Reason> {
        let title: Vec<String> = match words::question_units(title, true) {
            Ok(units) => units.into_iter().flat_map(|unit| unit.stems).collect(),
            // A query with a word of such a script was refused before, so this one does not hold the title.
            Err(Reason::QuestionStemmer) => return Ok(false),
            Err(reason) => return Err(reason),
        };
        let tells = title.iter().any(|stem| !function.contains(stem));
        Ok(tells && self.stems.windows(title.len()).any(|words| words == title))
    }

    /// How many words of the query carry more than grammar.
    pub fn content_words(&self, function: &HashSet<String>) -> usize {
        self.words.iter().filter(|word| word.content(function)).count()
    }

    /// The stems by which each of these is looked for inside a value (`dataset_values._groups`): a single letter
    /// says too little, unless it is a number.
    pub fn value_groups(&self, function: &HashSet<String>) -> Vec<Vec<String>> {
        let mut groups: Vec<Vec<String>> = Vec::new();
        for word in self.words.iter().filter(|word| word.content(function)) {
            let telling = |stem: &&String| stem.chars().count() > 1 || stem.chars().all(char::is_numeric);
            let group: Vec<String> = word.stems.iter().filter(telling).cloned().collect();
            if !group.is_empty() && !groups.contains(&group) {
                groups.push(group);
            }
        }
        groups
    }

    /// How many of these the page holds.
    pub fn content_held(&self, page: &HashSet<String>, function: &HashSet<String>) -> usize {
        self.words.iter().filter(|word| word.content(function) && word.present(page)).count()
    }
}

/// `literal_needles`: each quoted phrase whole, then each other word. A phrase opens only where a word starts.
pub(super) fn needles(norm: &str) -> Vec<String> {
    let text: Vec<char> = norm.chars().collect();
    let mut found = Vec::new();
    let mut at = 0;
    while at < text.len() {
        if space(text[at]) {
            at += 1;
            continue;
        }
        let opens = text[at] == '"' && (at == 0 || space(text[at - 1]));
        if let Some((phrase, after)) = opens.then(|| phrase(&text, at)).flatten() {
            found.push(phrase);
            at = after;
            continue;
        }
        let start = at;
        while at < text.len() && !space(text[at]) {
            at += 1;
        }
        found.push(text[start..at].iter().collect());
    }
    found
}

/// `"\s*([^\s"][^"]*)"` from an opening quote: the phrase without its last white space, and where it ends.
fn phrase(text: &[char], open: usize) -> Option<(String, usize)> {
    let start = (open + 1..text.len()).find(|at| !space(text[*at]))?;
    if text[start] == '"' {
        return None;
    }
    let close = (start..text.len()).find(|at| text[*at] == '"')?;
    let phrase: String = text[start..close].iter().collect();
    Some((phrase.trim_end_matches(space).to_owned(), close + 1))
}

/// `query_word_stem_groups` for one white-space word.
fn group(word: &str, units: Vec<Unit>, words: &mut Vec<Word>) {
    let mut add = |stems: Vec<String>, run: bool| {
        let mut seen = HashSet::new();
        let stems: Vec<String> = stems.into_iter().filter(|stem| seen.insert(stem.clone())).collect();
        let required = if run { stems.len() / 2 + 1 } else { stems.len() };
        words.push(Word { stems, run, required });
    };
    let runs: Vec<Vec<String>> = if word.is_ascii() {
        Vec::new()
    } else {
        let kept = units.iter().filter(|unit| unit.run);
        kept.map(|unit| words::content_stems(&unit.stems).into_iter().cloned().collect()).collect()
    };
    let spaced: Vec<String> = units.into_iter().filter(|unit| !unit.run).flat_map(|unit| unit.stems).collect();
    if !spaced.is_empty() {
        add(spaced, false);
    }
    for run in runs {
        add(run, true);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A quote inside a word opens no phrase: the search would then ask for text no page holds.
    #[test]
    fn a_phrase_opens_only_where_a_word_starts() {
        assert_eq!(needles(r#"" harbor tide " 7" key="a b""#), ["harbor tide", "7\"", "key=\"a", "b\""]);
        assert_eq!(needles(r#""" tide "open"#), ["\"\"", "tide", "\"open"]);
        assert_eq!(needles(r#""a"b"#), ["a", "b"]);
    }

    #[test]
    fn a_question_the_worker_cannot_compile_has_a_named_refusal() {
        assert!(Query::parse(&"velqen ".repeat(990), 5, 0).is_ok());
        assert_eq!(Query::parse(&"velqen ".repeat(1_000), 5, 0).err(), Some(Reason::QuestionLiteralLimit));
    }

    /// A page that shares only function words with the question must not count as a match.
    #[test]
    fn a_page_supports_a_query_by_most_words_and_one_content_word() {
        let set = |stems: &[&str]| stems.iter().map(|stem| (*stem).to_owned()).collect::<HashSet<String>>();
        let query = Query::parse("where is the harbor", 15, 0).unwrap();
        let function = set(&["where", "is", "the"]);
        assert!(!query.supported(&set(&["where", "is", "the"]), &function));
        assert!(!query.supported(&set(&["the", "harbor"]), &function));
        assert!(query.supported(&set(&["is", "the", "harbor"]), &function));
    }

    /// Half a title, a title of grammar alone and a page without a title must not count as named.
    #[test]
    fn a_query_names_a_page_by_its_whole_title() {
        let query = Query::parse("who still has the harbor-lamp from winter", 15, 0).unwrap();
        let function = ["who", "has", "the", "from"].map(str::to_owned).into();
        for (title, named) in [("harbor lamp", true), ("lamp harbor", false), ("harbor lamp rota", false),
                               ("who", false), ("", false), ("\u{43f}\u{430}\u{440}\u{43e}\u{43c}", false)] {
            assert_eq!(query.names(title, &function), Ok(named), "{title}");
        }
    }
}


#[cfg(test)]
mod limit_tests {
    use super::*;

    #[test]
    fn the_values_lane_uses_the_pool_before_finds_lower_clamp() {
        for (asked, spare, values) in [(-1, 48, 0), (0, 0, 0), (0, 48, 1)] {
            let query = Query::parse("pintle", asked, spare).unwrap();
            assert_eq!((query.asked, query.shown, query.pool, query.value_limit), (asked, 1, 1, values));
        }
    }
}
