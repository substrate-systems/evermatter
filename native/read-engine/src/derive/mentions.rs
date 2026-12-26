//! Entities that a page names in prose without a link (`name_mentions.find_mentions`, `_name_mention_rows`).
//!
//! The names of all Entities are an input that grows with the vault.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use super::edges::{self, Edge};
use super::graph::{lookup_keys, unit_anchor, Dependencies};
use super::interpret::recognised;
use super::land::{unit_key, Links};
use super::markdown::Span;
pub use super::names::identity_key;
use super::names::{core, dash_words, term, trims, visible_words};
use super::parse::Semantics;
use super::unicode::{is_space, nfc, strip};
use super::units::Unit;
use super::{Derivation, Derived};
use crate::json::J;

#[derive(Default)]
struct Node {
    children: HashMap<String, usize>,
    key: Option<String>,
}

/// What the Entities answer to: a tree of the words of each name.
pub struct Index {
    owners: HashMap<String, Vec<String>>,
    nodes: Vec<Node>,
    /// The written forms of a name of one word, which tell it from the ordinary word.
    forms: HashMap<String, HashSet<String>>,
    /// The first word of each name without the marks at its ends.
    cores: HashSet<String>,
}

/// One mention by the only Entity of its name.
pub(crate) struct Mention<'n> {
    pub(crate) path: &'n str,
    pub(crate) span: Span,
}

/// A name found at a word: the name's key, its span and how many words it takes.
struct Match<'n> {
    key: &'n str,
    span: Span,
    words: usize,
}

impl Index {
    /// `index_spellings`.
    pub fn new(names: &BTreeMap<String, Vec<String>>) -> Index {
        let mut index =
            Index { owners: HashMap::new(), nodes: vec![Node::default()], forms: HashMap::new(), cores: HashSet::new() };
        for (path, spellings) in names {
            for spelling in spellings {
                let key = identity_key(spelling);
                if key.is_empty() {
                    continue;
                }
                if !key.contains(' ') {
                    index.forms.entry(key.clone()).or_default().insert(nfc(strip(spelling)));
                }
                let owners = index.owners.entry(key).or_default();
                if owners.last() != Some(path) {
                    owners.push(path.clone());
                }
            }
        }
        for key in index.owners.keys() {
            let mut at = 0;
            for word in key.split(' ') {
                at = match index.nodes[at].children.get(word) {
                    Some(&next) => next,
                    None => {
                        index.nodes.push(Node::default());
                        let next = index.nodes.len() - 1;
                        index.nodes[at].children.insert(word.to_owned(), next);
                        next
                    }
                };
            }
            index.nodes[at].key = Some(key.clone());
        }
        let first = |word: &String| core(&word.chars().collect::<Vec<_>>()).iter().collect();
        index.cores = index.nodes[0].children.keys().map(first).collect();
        index
    }

    fn follow(&self, from: usize, words: &str) -> Option<usize> {
        words.split(' ').try_fold(from, |at, word| self.nodes[at].children.get(word).copied())
    }

    /// `walk_index`: only the names `walks`, each with the spellings given and those that it has here.
    pub fn of_walks<'w>(&self, walks: impl Iterator<Item = (&'w String, &'w BTreeSet<String>)>) -> Index {
        let spellings = |(key, held): (&String, &BTreeSet<String>)| {
            let mut names: BTreeSet<String> = held.clone();
            if !key.contains(' ') {
                names.extend(self.forms.get(key).into_iter().flatten().cloned());
            } else if self.owners.contains_key(key) {
                names.insert(key.clone());
            }
            (key.clone(), names.into_iter().collect())
        };
        Index::new(&walks.map(spellings).collect())
    }

    /// Every name that stands in the text, also one inside another.
    fn matches(&self, text: &[char], mask: &[Span]) -> Vec<Match<'_>> {
        let words = visible_words(text, mask);
        let mut matches = self.spans(text, &words);
        let separated = dash_words(text, &words);
        if separated != words {
            matches.extend(self.spans(text, &separated));
        }
        matches
    }

    pub(crate) fn find(&self, text: &[char], mask: &[Span]) -> Vec<Mention<'_>> {
        let mut matches = self.matches(text, mask);
        matches.sort_by_key(|found| (found.span.0, std::cmp::Reverse(found.span.1)));
        let mut through = 0;
        let mut mentions = Vec::new();
        for Match { key, span, .. } in matches {
            if span.0 < through {
                continue;
            }
            // A name of two Entities takes its words and tells of neither.
            through = span.1;
            if let [path] = self.owners[key].as_slice() {
                mentions.push(Mention { path, span });
            }
        }
        mentions
    }

    fn spans(&self, text: &[char], words: &[Span]) -> Vec<Match<'_>> {
        let (mut out, mut position) = (Vec::new(), 0);
        while let Some(&(start, end)) = words.get(position) {
            let first = &text[start..end];
            let is_ruled_out = first.iter().all(char::is_ascii) && {
                let core: String = core(first).iter().map(char::to_ascii_lowercase).collect();
                !self.cores.contains(&core)
            };
            match if is_ruled_out { None } else { self.longest(text, &words[position..]) } {
                Some(found) => {
                    position += found.words;
                    out.push(found);
                }
                None => position += 1,
            }
        }
        out
    }

    /// `_longest_match`.
    fn longest(&self, text: &[char], words: &[Span]) -> Option<Match<'_>> {
        let (start, end) = words[0];
        let first = &text[start..end];
        let leads = trims(first.iter());
        let mut best = self.single(first, start, &leads);
        let has_more = |at: &usize| !self.nodes[*at].children.is_empty();
        let mut prefixes: Vec<(usize, usize)> = leads
            .iter()
            .filter_map(|&lead| Some((lead, self.follow(0, &key(&first[lead..])).filter(has_more)?)))
            .collect();
        for (at, pair) in words.windows(2).enumerate() {
            let (gap, word) = (&text[pair[0].1..pair[1].0], &text[pair[1].0..pair[1].1]);
            let is_gap = !gap.is_empty() && gap.iter().all(|&c| is_space(c) && !matches!(c, '\n' | '\r'));
            if prefixes.is_empty() || !is_gap {
                break;
            }
            let tails: Vec<(usize, String)> =
                trims(word.iter().rev()).into_iter().map(|trail| (trail, key(&word[..word.len() - trail]))).collect();
            let found = prefixes.iter().find_map(|&(lead, node)| {
                tails.iter().find_map(|(trail, tail)| {
                    let key = self.nodes[self.follow(node, tail)?].key.as_deref()?;
                    Some(Match { key, span: (start + lead, pair[1].1 - trail), words: at + 2 })
                })
            });
            best = found.or(best);
            let whole = &tails[0].1;
            prefixes = prefixes
                .into_iter()
                .filter_map(|(lead, node)| Some((lead, self.follow(node, whole).filter(has_more)?)))
                .collect();
        }
        best
    }

    /// `_single_word`.
    fn single(&self, word: &[char], start: usize, leads: &[usize]) -> Option<Match<'_>> {
        if self.forms.is_empty() {
            return None;
        }
        let trails = trims(word.iter().rev());
        leads.iter().find_map(|&lead| {
            trails.iter().filter(|&&trail| lead + trail < word.len()).find_map(|&trail| {
                let end = word.len() - trail;
                let shown: String = word[lead..end].iter().collect();
                let (key, forms) = self.forms.get_key_value(&identity_key(&shown))?;
                forms.contains(&nfc(&shown)).then(|| Match { key, span: (start + lead, start + end), words: 1 })
            })
        })
    }
}

fn key(word: &[char]) -> String {
    identity_key(&word.iter().collect::<String>())
}

/// `name_mentions.keys_in_prose`. None for a page whose text this engine does not read as Python does.
pub fn keys_in_prose(page: &Derivation, index: &Index) -> Option<BTreeSet<String>> {
    let found = page.page.as_ref()?.reading.semantics.as_ref()?;
    let keys = |mask: &[Span]| index.matches(&found.letters, mask).into_iter().map(|found| found.key.to_owned()).collect();
    Some(found.prose.as_ref().map_or_else(BTreeSet::new, |prose| keys(&prose.mask)))
}

/// `name_mentions.candidate_query`.
pub fn candidate_query(key: &str) -> String {
    key.split(' ').map(term).collect::<Vec<_>>().join(" ")
}

/// `posixpath.normpath(posixpath.join(posixpath.dirname(path), target))`.
fn beside(path: &str, target: &str) -> String {
    let folder = path.rsplit_once('/').map_or("", |(folder, _)| folder);
    let joined = if target.starts_with('/') || folder.is_empty() { target.to_owned() } else { format!("{folder}/{target}") };
    let is_absolute = joined.starts_with('/');
    let mut parts: Vec<&str> = Vec::new();
    for part in joined.split('/').filter(|part| !matches!(*part, "" | ".")) {
        if part == ".." && parts.last().is_some_and(|last| *last != "..") {
            parts.pop();
        } else if part != ".." || !is_absolute {
            parts.push(part);
        }
    }
    let slashes = joined.len() - joined.trim_start_matches('/').len();
    let root = if slashes == 2 { "//" } else if is_absolute { "/" } else { "" };
    let out = format!("{root}{}", parts.join("/"));
    if out.is_empty() {
        ".".to_owned()
    } else {
        out
    }
}

/// The first mention of each Entity that the page does not link, as an edge from where it stands, and the names that
/// this answer depends on.
pub fn add(links: &Links, found: &Semantics, edges: &mut Vec<Edge>, dependencies: &mut Dependencies) -> Derived<()> {
    let (page, catalogue) = (links.page, links.catalogue);
    let Some(prose) = &found.prose else { return Ok(()) };
    if catalogue.entities.owners.is_empty() {
        return Ok(());
    }
    let mentions = catalogue.entities.find(&found.letters, &prose.mask);
    if mentions.is_empty() {
        return Ok(());
    }
    let layout = &page.inputs.layout;
    let own = layout.file_key(page.path);
    let mut linked = HashSet::from([own.clone()]);
    let mut declared: BTreeSet<&str> = BTreeSet::new();
    for edge in edges.iter() {
        match edge.origin {
            edges::MARKDOWN_RELATION | edges::SEMANTIC_RELATION => {
                linked.insert(edge.target_page.clone());
            }
            edges::FRONTMATTER => {
                let other = if edge.source == own { &edge.target } else { &edge.source };
                linked.insert(other.clone());
                let written = edge.metadata.iter().find_map(|(name, value)| match value {
                    J::Str(text) if name == "raw_target" && !text.is_empty() => Some(text.as_str()),
                    _ => None,
                });
                declared.insert(written.unwrap_or_else(|| other.strip_prefix("file:").unwrap_or(other)));
            }
            _ => {}
        }
    }
    for target in declared.iter().copied().chain(prose.wikilinks.iter().map(String::as_str)) {
        linked.extend(catalogue.names.candidates(target, layout)?.iter().map(|path| layout.file_key(path)));
    }
    let files = prose.files.as_ref().map_err(|refusal| *refusal)?;
    linked.extend(files.iter().map(|file| layout.file_key(&beside(page.path, file))));

    let mut units: Vec<&Unit> = recognised(&found.units, &page.inputs.headings);
    units.sort_by_key(|unit| unit.span.start);
    let mut first: Vec<(String, String, String, Option<String>, usize)> = Vec::new();
    let mut seen = HashSet::new();
    // The mentions stand in the order of the text, so its line ends are counted once.
    let (mut line, mut counted) = (1, 0);
    let mut counts: HashMap<(String, String), i64> = HashMap::new();
    let mut names = BTreeSet::new();
    for target in &declared {
        names.extend(lookup_keys(target, page.inputs).into_iter().map(|key| (key, (*target).to_owned())));
    }
    for Mention { path, span: (start, end) } in mentions {
        let target = layout.file_key(path);
        if linked.contains(&target) {
            continue;
        }
        let at = units.partition_point(|unit| unit.span.start <= start);
        let unit = at.checked_sub(1).map(|at| units[at]).filter(|unit| end <= unit.span.end);
        let source = unit.map_or_else(|| own.clone(), |unit| unit_key(page.path, unit));
        let written: String = found.letters[start..end].iter().collect();
        if seen.insert(target.clone()) {
            line += found.letters[counted..start].iter().filter(|&&c| c == '\n').count();
            counted = start;
            first.push((target.clone(), written.clone(), source.clone(), unit.and_then(unit_anchor), line));
        }
        *counts.entry((source, target)).or_default() += 1;
        names.insert((format!("{}:{}", edges::NAME_MENTION, identity_key(&written)), written));
    }
    for (target, name, source, anchor, line) in first {
        edges.push(Edge {
            anchor,
            metadata: vec![
                ("name".to_owned(), J::Str(name)),
                ("count".to_owned(), J::Int(counts[&(source.clone(), target.clone())])),
                ("line".to_owned(), J::Int(line as i64)),
            ],
            ..Edge::new(&source, &target, &page.inputs.relations.mention, edges::NAME_MENTION)
        });
    }
    let known: HashSet<(String, String)> = dependencies.iter().map(|(name, _)| name.clone()).collect();
    dependencies.extend(names.into_iter().filter(|name| !known.contains(name)).map(|name| (name, false)));
    Ok(())
}
