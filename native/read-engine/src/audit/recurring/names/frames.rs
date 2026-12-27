//! The frames of plain text that name something: a field of the body, a name with its type, and a name beside a relation
//! (`entity_recurrence._scan_body`, `anchor_frames` and the patterns of `cue_grammar` and `frame_grammar`).
//!
//! Python matches each line and clause as a whole by a pattern whose name is lazy. The patterns are written out here: a
//! part of one always ends at white space or at a sign, so each has few places to end, and the first that fits is the one
//! that Python takes. Every word comes from the state.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::sync::LazyLock;

use regex::Regex;
use serde::Deserialize;

use crate::derive::pyjson::{dumps, UNICODE_COMPACT_SORTED};
use crate::derive::text::{lines, mask_code, masked_links, Link};
use crate::derive::unicode::{casefold, is_alnum, is_letter, is_mark, is_space, nfkc, split_space, strip};
use crate::json::J;
use crate::protocol::Reason;
use crate::sha256;

use super::super::super::corpus::{leaf, split_suffix};

/// Characters of the text that a frame shows.
const EXCERPT: usize = 240;
/// The bytes and the words of a name.
const SPAN: std::ops::Range<usize> = 2..129;
const WORDS: std::ops::RangeInclusive<usize> = 1..=8;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Grammar {
    pub version: String,
    /// The digest of the four tables.
    pub digest: String,
    /// Each word or sign of a frame, with the name of what it says.
    #[serde(rename = "body-field")]
    fields: HashMap<String, String>,
    #[serde(rename = "relation")]
    relations: HashMap<String, String>,
    #[serde(rename = "typed-copula")]
    copulas: HashMap<String, String>,
    #[serde(rename = "typed-label")]
    labels: HashMap<String, String>,
    /// Words that alone make no name.
    stopwords: HashSet<String>,
    pronouns: HashSet<String>,
    /// The patterns of a day and of a time, which are no names.
    days: Vec<String>,
}

/// `entity_recurrence._digest`.
pub fn digest(value: &J) -> String {
    sha256::hex_digest(dumps(value, UNICODE_COMPACT_SORTED).as_bytes())
}

/// `entity_candidates.identity_key`, of a text whose letters this engine knows.
pub fn key(text: &str) -> String {
    split_space(&casefold(&nfkc(text))).collect::<Vec<_>>().join(" ")
}

fn spaced(text: &str) -> String {
    split_space(text).collect::<Vec<_>>().join(" ")
}

/// `entity_recurrence._excerpt_text`.
fn excerpt(text: &str) -> String {
    spaced(text).chars().take(EXCERPT).collect()
}

/// One frame of a page (`entity_recurrence.EvidenceContext`), without the page and its origin.
#[derive(Clone, Debug)]
pub struct Frame {
    pub identity: String,
    pub display: String,
    pub kind: &'static str,
    pub predicate: String,
    pub cue: String,
    /// The page of the entity that the frame names beside the name.
    pub anchor: Option<String>,
    pub types: Vec<String>,
    pub families: Vec<String>,
    pub skeleton: String,
    pub facet: String,
    pub context: String,
    pub excerpt: String,
}

/// The text of a page as a reader sees it (`entity_recurrence._markdown_text`).
fn visible(text: &str) -> String {
    static LINK: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\[\[([^\[\]\n]+)\]\]").expect("the pattern of a link"));
    static LABEL: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\[([^\]\n]+)\]\([^)\n]+\)").expect("the pattern of a link"));
    let masked: String = mask_code(&text.chars().collect::<Vec<_>>()).into_iter().collect();
    let shown = LINK.replace_all(&masked, |link: &regex::Captures| {
        let shown = link[1].split_once('|').map(|(_, shown)| strip(shown).to_owned());
        shown.filter(|shown| !shown.is_empty()).unwrap_or_else(|| " ".to_owned())
    });
    nfkc(&LABEL.replace_all(&shown, "$1"))
}

/// A line less the mark of a list or of a quote.
fn unmarked(line: &str) -> &str {
    let line = line.trim_start_matches(is_space);
    if let Some(rest) = line.strip_prefix(['-', '*', '+']).filter(|rest| rest.starts_with(is_space)) {
        return strip(rest);
    }
    strip(line.strip_prefix('>').unwrap_or(line))
}

fn clauses(line: &str) -> impl Iterator<Item = &str> {
    line.split(['.', ',', ';', '!', '?']).filter(|part| !part.is_empty())
}

/// Each line and clause of a body that shows a text and has a link in it, with that text
/// (`entity_recurrence._excerpt_link_targets`).
pub fn linked(body: &str) -> Vec<(String, &str)> {
    let mut found = Vec::new();
    for line in lines(body) {
        let line = line.body;
        for part in [line].into_iter().chain(clauses(line)).filter(|part| part.contains("[[")) {
            found.push((spaced(unmarked(&visible(part))), part));
        }
    }
    found
}

/// `find_body_wikilinks` with `entity_recurrence.parse_link`: the target of each link, and the ending of its last name
/// when that is not the one of a page.
pub fn targets(text: &str) -> Vec<(String, bool)> {
    let links = masked_links(&text.chars().collect::<Vec<_>>());
    let read = |link: Link| {
        let target = link.target;
        let named = strip(target.split('#').next().unwrap_or_default());
        if target.ends_with('/') || named.is_empty() {
            return None;
        }
        let suffix = split_suffix(leaf(named)).1;
        let is_file = !suffix.is_empty() && !suffix.eq_ignore_ascii_case(".md");
        let page = strip(named.strip_suffix(".md").unwrap_or(named)).trim_matches('/');
        (!page.is_empty()).then(|| (page.to_owned(), is_file))
    };
    links.into_iter().filter_map(read).collect()
}

/// A text with its case folded, and the letter of the text that each byte of it comes from
/// (`entity_recurrence._casefold_view`).
struct View {
    original: String,
    folded: String,
    owners: Vec<(usize, usize)>,
}

impl View {
    fn new(text: &str) -> View {
        let original = nfkc(text);
        let (mut folded, mut owners) = (String::new(), Vec::new());
        for (at, c) in original.char_indices() {
            folded.push_str(&casefold(c.encode_utf8(&mut [0; 4])));
            owners.resize(folded.len(), (at, at + c.len_utf8()));
        }
        View { original, folded, owners }
    }

    /// The letters that a part of the folded text comes from.
    fn of(&self, (start, end): (usize, usize)) -> &str {
        if end <= start { "" } else { &self.original[self.owners[start].0..self.owners[end - 1].1] }
    }

    /// The places where a run of white space starts behind some text, each with the place behind the run.
    fn gaps(&self) -> impl Iterator<Item = (usize, usize)> + '_ {
        let mut at = 0;
        std::iter::from_fn(move || loop {
            let start = at + self.folded[at..].find(is_space)?;
            at = self.behind(start);
            if start > 0 {
                return Some((start, at));
            }
        })
    }

    /// The place behind the white space at `at`.
    fn behind(&self, at: usize) -> usize {
        self.folded.len() - self.folded[at..].trim_start_matches(is_space).len()
    }

    /// The place behind `word` and the white space after it, when both stand at `at`.
    fn word(&self, at: usize, word: &str) -> Option<usize> {
        let rest = self.folded[at..].strip_prefix(word)?;
        rest.starts_with(is_space).then(|| self.behind(at + word.len()))
    }
}

/// Longest first, and then by letter, as Python's patterns try the words (`entity_recurrence._alternation`).
fn ordered<'t>(words: impl Iterator<Item = &'t String>) -> Vec<&'t str> {
    let mut words: Vec<&str> = words.map(String::as_str).collect();
    words.sort_by_key(|word| (std::cmp::Reverse(word.chars().count()), *word));
    words
}

/// What the frames of one call are read by.
pub struct Reader<'r> {
    grammar: &'r Grammar,
    fields: Vec<&'r str>,
    relations: Vec<&'r str>,
    /// Each noun that tells of a type, with the types and their families.
    cues: &'r BTreeMap<String, Vec<(String, String)>>,
    nouns: Vec<&'r str>,
    articles: &'r [String],
    speakers: &'r [String],
    /// The names that one entity alone has, with its page.
    anchors: HashMap<&'r str, &'r str>,
    days: Vec<Regex>,
}

/// The frames of a page, one for each name and facet. A later one takes the place of an earlier one.
type Found = BTreeMap<(String, String), Frame>;

/// What a frame says of the name in it.
struct Said<'s> {
    kind: &'static str,
    predicate: &'s str,
    cue: &'s str,
    anchor: Option<&'s str>,
    types: &'s [(String, String)],
    skeleton: String,
}

impl<'r> Reader<'r> {
    pub fn new(
        grammar: &'r Grammar, cues: &'r BTreeMap<String, Vec<(String, String)>>, articles: &'r [String], speakers: &'r [String],
        anchors: HashMap<&'r str, &'r str>,
    ) -> Result<Reader<'r>, Reason> {
        let days = grammar.days.iter().map(|day| Regex::new(&format!(r"\A(?:{day})\z")).map_err(|_| Reason::RegistrySkew));
        // Each pattern asks for a sign or white space behind such a word.
        let is_word = |word: &str| !word.is_empty() && !word.starts_with(is_space) && !word.ends_with(is_space);
        let tables = [&grammar.fields, &grammar.relations, &grammar.copulas, &grammar.labels];
        if !tables.iter().flat_map(|table| table.keys()).chain(cues.keys()).all(|word| is_word(word)) {
            return Err(Reason::RegistrySkew);
        }
        Ok(Reader {
            fields: ordered(grammar.fields.keys()),
            relations: ordered(grammar.relations.keys()),
            nouns: ordered(cues.keys()),
            days: days.collect::<Result<_, _>>()?,
            grammar,
            cues,
            articles,
            speakers,
            anchors,
        })
    }

    /// The frames of a body, less those of a name that is the page's own.
    pub fn read(&self, body: &str, own: &BTreeSet<String>) -> Vec<Frame> {
        let mut found = Found::new();
        for line in lines(&visible(body)) {
            let line = unmarked(line.body);
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let view = View::new(line);
            if let Some((label, values)) = self.field(&view) {
                for value in view.of(values).split(',') {
                    let value = strip(strip(value).trim_end_matches(['.', ';', ':', '!', '?']));
                    let skeleton = format!("{label}: <identity>");
                    let predicate = &self.grammar.fields[label];
                    self.add(&mut found, value, line, Said { kind: "body-field", predicate, cue: label, anchor: None, types: &[], skeleton });
                }
                continue;
            }
            for clause in clauses(line).map(strip).filter(|clause| !clause.is_empty()) {
                self.clause(&mut found, clause);
            }
        }
        found.into_values().filter(|frame| !frame.identity.is_empty() && !own.contains(&frame.identity)).collect()
    }

    /// The label of a field of the body, and the place of its values.
    fn field(&self, view: &View) -> Option<(&'r str, (usize, usize))> {
        let whole = view.folded.as_str();
        self.fields.iter().find_map(|label| {
            let rest = whole.strip_prefix(label)?.trim_start_matches(is_space).strip_prefix(':')?;
            let values = rest.trim_start_matches(is_space);
            let first = values.chars().next()?.len_utf8();
            let start = whole.len() - values.len();
            // The values leave out one sign at their end, and the white space before it.
            let bare = values.strip_suffix(['.', ';', '!', '?']).unwrap_or(values);
            let length = bare.trim_end_matches(is_space).len().max(first);
            Some((*label, (start, start + length)))
        })
    }

    fn clause(&self, found: &mut Found, clause: &str) {
        let view = View::new(clause);
        let end = view.folded.len();
        if let Some((name, copula, cue)) = self.copula(&view) {
            let types = &self.cues[cue];
            let skeleton = format!("<identity> {copula} {cue}");
            let predicate = &self.grammar.copulas[copula];
            self.add(found, view.of((0, name)), clause, Said { kind: "typed-copula", predicate, cue, anchor: None, types, skeleton });
        }
        if let Some((cue, sign, start)) = self.label(&view) {
            let types = &self.cues[cue];
            let skeleton = format!("{cue} {sign} <identity>");
            let predicate = &self.grammar.labels[sign];
            self.add(found, view.of((start, end)), clause, Said { kind: "typed-label", predicate, cue, anchor: None, types, skeleton });
        }
        if let Some((subject, relation, start)) = self.subject(&view) {
            let anchor = self.anchors.get(subject).copied();
            let cue = anchor.unwrap_or(subject);
            let skeleton = format!("{cue} {relation} <identity>");
            let predicate = &self.grammar.relations[relation];
            self.add(found, view.of((start, end)), clause, Said { kind: "subject-relation", predicate, cue, anchor, types: &[], skeleton });
        }
        if let Some((name, relation, anchor)) = self.object(&view) {
            let skeleton = format!("<identity> {relation} {anchor}");
            let predicate = &self.grammar.relations[relation];
            let said = Said { kind: "identity-relation", predicate, cue: anchor, anchor: Some(anchor), types: &[], skeleton };
            self.add(found, view.of((0, name)), clause, said);
        }
    }

    /// A name, a word that joins it to its type, and the noun of the type, which ends the clause.
    fn copula(&self, view: &View) -> Option<(usize, &'r str, &'r str)> {
        let noun = |at: usize| self.cues.get_key_value(&view.folded[at..]).map(|(noun, _)| noun.as_str());
        view.gaps().find_map(|(name, next)| {
            self.grammar.copulas.keys().find_map(|copula| {
                let at = view.word(next, copula)?;
                let behind = self.articles.iter().find_map(|article| view.word(at, article).and_then(noun));
                Some((name, copula.as_str(), behind.or_else(|| noun(at))?))
            })
        })
    }

    /// The noun of a type, a sign, and the place of the name.
    fn label(&self, view: &View) -> Option<(&'r str, &'r str, usize)> {
        let whole = view.folded.as_str();
        self.nouns.iter().find_map(|noun| {
            let rest = whole.strip_prefix(noun)?.trim_start_matches(is_space);
            let (sign, rest) = self.grammar.labels.keys().find_map(|sign| Some((sign.as_str(), rest.strip_prefix(sign.as_str())?)))?;
            let name = rest.trim_start_matches(is_space);
            (!name.is_empty()).then_some((*noun, sign, whole.len() - name.len()))
        })
    }

    /// The relation at a place, and the place behind the white space after it.
    fn relation(&self, view: &View, at: usize) -> Option<(&'r str, usize)> {
        self.relations.iter().find_map(|relation| Some((*relation, view.word(at, relation)?)))
    }

    /// Who does something with the name: the writer, or an entity that has a name of its own.
    fn subject(&self, view: &View) -> Option<(&'r str, &'r str, usize)> {
        let after = |name: &'r str, next: usize| {
            self.relation(view, next).filter(|(_, at)| *at < view.folded.len()).map(|(relation, at)| (name, relation, at))
        };
        let speaker = |name: &'r String| view.word(0, name).and_then(|next| after(name, next));
        if let Some(found) = self.speakers.iter().find_map(speaker) {
            return Some(found);
        }
        // The longest name comes first.
        let named = |(end, next): (usize, usize)| {
            self.anchors.get_key_value(&view.folded[..end]).and_then(|(name, _)| after(name, next))
        };
        view.gaps().filter_map(named).last()
    }

    /// The place where a name ends, what it does, and the page of the entity that ends the clause.
    fn object(&self, view: &View) -> Option<(usize, &'r str, &'r str)> {
        view.gaps().find_map(|(name, next)| {
            self.relations.iter().find_map(|relation| {
                let at = view.word(next, relation)?;
                Some((name, *relation, *self.anchors.get(&view.folded[at..])?))
            })
        })
    }

    fn add(&self, found: &mut Found, name: &str, text: &str, said: Said) {
        let Some(display) = self.span(name) else { return };
        let identity = key(&display);
        let parts = [&self.grammar.version, said.kind, said.predicate, said.cue, &said.skeleton];
        let facet = digest(&J::Arr(parts.into_iter().map(J::str).collect()));
        let families: BTreeSet<&String> = said.types.iter().map(|(_, family)| family).collect();
        found.insert((identity.clone(), facet.clone()), Frame {
            context: digest(&J::Arr(vec![J::str(&identity), J::str(&facet)])),
            identity,
            display,
            kind: said.kind,
            predicate: said.predicate.to_owned(),
            cue: said.cue.to_owned(),
            anchor: said.anchor.map(str::to_owned),
            types: said.types.iter().map(|(kind, _)| kind.clone()).collect(),
            families: families.into_iter().cloned().collect(),
            skeleton: said.skeleton,
            facet,
            excerpt: excerpt(text),
        });
    }

    /// `entity_recurrence._valid_span`: the name as a page shows it, or None for what cannot be one.
    fn span(&self, text: &str) -> Option<String> {
        let whole = nfkc(text);
        let name = strip(&whole);
        let is_part = |c: char| is_alnum(c) || is_mark(c);
        let is_join = |c: char| matches!(c, ' ' | '-' | '\'' | '\u{2019}' | '&');
        if !SPAN.contains(&name.len()) || !name.chars().all(|c| is_part(c) || is_join(c)) {
            return None;
        }
        if name.starts_with(is_join) || name.ends_with(is_join) {
            return None;
        }
        // Two signs beside each other leave an empty word.
        let words: Vec<&str> = name.split(is_join).collect();
        if words.iter().any(|word| word.is_empty()) || !WORDS.contains(&words.len()) {
            return None;
        }
        if !name.chars().any(|c| is_letter(c) || is_mark(c)) {
            return None;
        }
        let folded: Vec<String> = words.into_iter().map(key).collect();
        let only = |known: &HashSet<String>| folded.iter().all(|word| known.contains(word));
        let folded = key(name);
        let is_none = only(&self.grammar.pronouns)
            || only(&self.grammar.stopwords)
            || self.cues.contains_key(&folded)
            || self.days.iter().any(|day| day.is_match(&folded));
        (!is_none).then(|| name.to_owned())
    }
}
