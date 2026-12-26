//! The words of a page's prose that could spell a name (`name_mentions`).

use std::collections::HashSet;

use blake2::digest::consts::U16;
use blake2::{Blake2s, Digest};

use super::linkify;
use super::markdown::{blocks, Span, Target};
use super::regions::{self, block_names};
use super::text::Link;
use super::unicode::{casefold, is_alnum, is_mark, is_space, nfkc, split_space, strip};
use super::unicode_tables::DASHES;
use super::{Derived, Refusal};
use crate::sha256::hex;

const MAX_EDGE: usize = 4;
const MAX_LITERAL_BYTES: usize = 64;

/// `identity_key`: the spelling that two names share when they are the same name.
pub fn identity_key(text: &str) -> String {
    split_space(&casefold(&nfkc(text))).collect::<Vec<_>>().join(" ")
}

/// What a body's markup leaves to the names in its prose.
pub struct Prose {
    /// What no name mention may touch.
    pub mask: Vec<Span>,
    /// The targets of the wikilinks that stand outside other markup.
    pub wikilinks: Vec<String>,
    /// The files that the Markdown links name, as written.
    pub files: Derived<Vec<String>>,
}

/// `prose_regions(text, excluded)`, with the wikilinks of the text already known. None when a region has no place.
pub fn prose(text: &[char], links: &[Link], excluded: &[Span]) -> Derived<Option<Prose>> {
    let structure = blocks(text, true).tokens;
    let Ok(markup) = regions::markup(text, &structure)? else { return Ok(None) };
    let mut spans = excluded.to_vec();
    spans.extend(markup.prose);
    let mut wikilinks = Vec::new();
    for Link { span: (start, end), target, .. } in links {
        let at = markup.links.partition_point(|(hidden, _)| hidden < end);
        if at == 0 || markup.links[at - 1].1 <= *start {
            spans.push((*start, *end));
            wikilinks.push(target.clone());
        }
    }
    if text.contains(&'^') {
        spans.extend(block_names(text, &structure, &markup.code).into_iter().map(|name| (name.start, name.end)));
    }
    spans.extend(linkify::links(text));
    spans.sort_unstable();
    let mut mask: Vec<Span> = Vec::with_capacity(spans.len());
    for (start, end) in spans {
        match mask.last_mut() {
            Some(last) if start <= last.1 => last.1 = last.1.max(end),
            _ => mask.push((start, end)),
        }
    }
    let files = markup.targets.iter().filter_map(|target| local_file(target).transpose()).collect();
    Ok(Some(Prose { mask, wikilinks, files }))
}

/// `local_links`: the file that a link's target names, or None for an address and for a bare fragment.
fn local_file(target: &Target) -> Derived<Option<String>> {
    if target.is_odd {
        return Err(Refusal("a named character reference in a link target"));
    }
    let href = strip(&target.href);
    let scheme = |c: char| c.is_ascii_alphanumeric() || matches!(c, '+' | '-' | '.');
    let length = href.find(|c| !scheme(c)).unwrap_or(href.len());
    if length > 0 && href[length..].starts_with(':') {
        let is_scheme = href.starts_with(|c: char| c.is_ascii_alphabetic());
        return if is_scheme { Ok(None) } else { Err(Refusal("a link target that begins like an address")) };
    }
    let path = &href[..href.find(['?', '#']).unwrap_or(href.len())];
    let path = match path.strip_prefix("//") {
        Some(rest) if rest.starts_with('/') || rest.is_empty() => rest,
        Some(_) => return Ok(None),
        None => path,
    };
    Ok(Some(unquoted(path)).filter(|path| !path.is_empty()))
}

/// `urllib.parse.unquote`.
pub fn unquoted(text: &str) -> String {
    let (mut out, mut rest) = (Vec::with_capacity(text.len()), text.as_bytes());
    while let [first, tail @ ..] = rest {
        let digit = |at: usize| tail.get(at).and_then(|&b| (b as char).to_digit(16));
        match (first, digit(0), digit(1)) {
            (b'%', Some(high), Some(low)) => {
                out.push((high * 16 + low) as u8);
                rest = &tail[2..];
            }
            _ => {
                out.push(*first);
                rest = tail;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// `urllib.parse.quote(text, safe="")`.
pub fn quoted(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for b in text.bytes() {
        match b {
            b'0'..=b'9' | b'A'..=b'Z' | b'a'..=b'z' | b'_' | b'.' | b'-' | b'~' => out.push(b as char),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// The runs of non-space characters outside `mask` that hold no address.
pub fn visible_words(text: &[char], mask: &[Span]) -> Vec<Span> {
    let (mut out, mut position) = (Vec::new(), 0);
    for &(start, end) in mask.iter().chain([&(text.len(), text.len())]) {
        let mut at = position;
        while at < start {
            if is_space(text[at]) {
                at += 1;
                continue;
            }
            let word = at;
            while at < start && !is_space(text[at]) {
                at += 1;
            }
            if !text[word..at].windows(3).any(|part| part == [':', '/', '/']) {
                out.push((word, at));
            }
        }
        position = end;
    }
    out
}

fn is_dash(c: char) -> bool {
    !c.is_ascii() && DASHES.binary_search(&(c as u32)).is_ok()
}

/// The words again, cut at each dash.
pub fn dash_words(text: &[char], words: &[Span]) -> Vec<Span> {
    let mut out = Vec::new();
    for &(mut start, end) in words {
        for at in start..end {
            if is_dash(text[at]) {
                if at > start {
                    out.push((start, at));
                }
                start = at + 1;
            }
        }
        if end > start {
            out.push((start, end));
        }
    }
    out
}

/// A letter, a digit or a combining mark: what stops a cut at the edge of a word.
fn is_core(c: char) -> bool {
    is_alnum(c) || is_mark(c)
}

/// The word without the marks at its ends.
pub fn core(word: &[char]) -> &[char] {
    let start = word.iter().position(|&c| is_core(c)).unwrap_or(word.len());
    let end = word.iter().rposition(|&c| is_core(c)).map_or(start, |at| at + 1);
    &word[start..end]
}

/// `_trims`: how many leading marks may be left off, near either end of a long run of them.
pub fn trims<'a>(word: impl Iterator<Item = &'a char>) -> Vec<usize> {
    let count = word.take_while(|&&c| !is_core(c)).count();
    let first = MAX_EDGE.min(count) + 1;
    (0..first).chain(first.max(count.saturating_sub(MAX_EDGE))..count + 1).collect()
}

pub(super) fn term(word: &str) -> String {
    if word.len() <= MAX_LITERAL_BYTES {
        return hex(word.as_bytes());
    }
    format!("h{}", hex(&Blake2s::<U16>::digest(word.as_bytes())))
}

/// `candidate_terms`: what `name_mention_fts` holds for a body.
pub fn candidate_terms(text: &[char], mask: &[Span]) -> String {
    let words = visible_words(text, mask);
    let separated = dash_words(text, &words);
    let mut seen: HashSet<&[char]> = HashSet::new();
    let mut terms: Vec<String> = Vec::new();
    for &(start, end) in words.iter().chain(&separated) {
        let word = &text[start..end];
        if !seen.insert(word) {
            continue;
        }
        let trails = trims(word.iter().rev());
        for lead in trims(word.iter()) {
            for &trail in trails.iter().filter(|&&trail| lead + trail < word.len()) {
                let candidate: String = word[lead..word.len() - trail].iter().collect();
                terms.extend(identity_key(&candidate).split(' ').filter(|part| !part.is_empty()).map(term));
            }
        }
    }
    terms.sort_unstable();
    terms.dedup();
    terms.join(" ")
}
