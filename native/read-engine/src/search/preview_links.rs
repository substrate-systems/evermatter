//! Leaves half a link out at the cuts of a search preview. `preview_links.py` says what counts as a link, and
//! `tests/fixtures/preview_links.json` holds the cases that both read.

use std::sync::LazyLock;

use regex::bytes::Regex;

use super::query::space;
use super::words::{letter_or_number, mark};
use crate::shown::{blank_inline_code, links_in};

/// How far from a cut a link is looked for, in characters. A cut in a longer link stays as it is.
pub const REACH: usize = 2048;
/// How many brackets are read back to the start of a label, and how many `](` are tried for its end.
const BRACKETS: usize = 16;
const ENDS: usize = 4;

/// An address, after a character that cannot belong to its scheme.
static ADDRESS: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(concat!(
        r"(?:^|[^A-Za-z0-9+.\-])((?:[A-Za-z][A-Za-z0-9+.\-]*://|(?i:mailto:|file:/))",
        r#"(?:[^\s"'<>\[\]()]|\([^\s"'<>\[\]()]*\))+)"#,
    ))
    .expect("a constant pattern")
});
static GAP: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\n *\n").expect("a constant pattern"));

/// Where a link stands, and the label that a reader sees of it; empty when it has none.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
struct Link {
    start: usize,
    label: usize,
    label_end: usize,
    end: usize,
}

/// A cut without the half links at its ends.
pub struct Trimmed<'t> {
    text: &'t [char],
    start: usize,
    shown: Vec<bool>,
    /// Whether each end cut a link.
    pub left: bool,
    pub right: bool,
}

/// `trim`, up to the match: None when neither end cuts a link, and when the links leave no other word to show.
pub fn trim(text: &[char], start: usize, end: usize) -> Option<Trimmed<'_>> {
    let left = half(text, start, start, end);
    let right = half(text, end, start, end);
    if left.is_empty() && right.is_empty() {
        return None;
    }
    let mut trimmed =
        Trimmed { text, start, shown: vec![true; end - start], left: !left.is_empty(), right: !right.is_empty() };
    for (first, last) in left.into_iter().chain(right) {
        trimmed.mark(first, last, false);
    }
    let kept = text[start..end].iter().zip(&trimmed.shown).any(|(c, shown)| *shown && letter_or_number(*c));
    kept.then_some(trimmed)
}

impl Trimmed<'_> {
    fn mark(&mut self, first: usize, last: usize, shown: bool) {
        let end = self.start + self.shown.len();
        let (first, last) = (first.max(self.start), last.min(end));
        if first < last {
            self.shown[first - self.start..last - self.start].fill(shown);
        }
    }

    /// What stays, with the match at `focus`: an ellipsis stands wherever text went.
    pub fn text(mut self, focus: Option<(usize, usize)>) -> Option<String> {
        if let Some((first, last)) = focus {
            let first = first.max(self.start);
            let last = last.min(self.start + self.shown.len());
            if first < last && self.shown[first - self.start..last - self.start].contains(&false) {
                // A match can stand on its own as words. Restoring syntax could put half a link back.
                if !self.text[first..last].iter().all(|c| letter_or_number(*c) || space(*c) || mark(*c)) {
                    return None;
                }
                self.mark(first, last, true);
            }
        }
        let mut pieces: Vec<String> = Vec::new();
        let mut at = 0;
        for run in self.shown.chunk_by(|a, b| a == b) {
            let piece = &self.text[self.start + at..self.start + at + run.len()];
            at += run.len();
            if run[0] && !piece.iter().all(|c| space(*c)) {
                pieces.push(piece.iter().collect());
            }
        }
        Some(pieces.join("\u{2026}"))
    }
}

/// The cheap question before a link is read: can `cut` fall into one?
pub fn near(text: &[char], cut: usize) -> bool {
    let (low, high) = (cut.saturating_sub(REACH), text.len().min(cut + REACH));
    if cut <= low || high <= cut {
        return false;
    }
    let target = text[low..high].windows(2).any(|pair| pair == [']', '(']);
    if target && text[low..=cut].contains(&'[') && text[cut..high].contains(&')') {
        return true;
    }
    let opening = text[low..high.min(cut + 2)].windows(2).rposition(|pair| pair == ['[', '[']);
    let closing = text[cut - 1..high].windows(2).position(|pair| pair == [']', ']']);
    if let (Some(opening), Some(closing)) = (opening, closing) {
        if !text[low + opening..cut - 1 + closing].contains(&'\n') {
            return true;
        }
    }
    let (first, last) = word(text, cut, low, high);
    first < cut && cut < last && text[first..last].contains(&':')
}

/// The run of characters around `cut` that no white space breaks.
fn word(text: &[char], cut: usize, low: usize, high: usize) -> (usize, usize) {
    let first = text[low..cut].iter().rposition(|c| space(*c)).map_or(low, |at| low + at + 1);
    let last = text[cut..high].iter().position(|c| space(*c)).map_or(high, |at| cut + at);
    (first, last)
}

/// What the links that `cut` falls into lose: all but the label, and the word that the cut breaks in it.
fn half(text: &[char], cut: usize, start: usize, end: usize) -> Vec<(usize, usize)> {
    let links = across(text, cut);
    let Some(inner) = links.iter().max() else { return Vec::new() };
    let mut spans: Vec<_> =
        links.iter().flat_map(|link| [(link.start, link.label), (link.label_end, link.end)]).collect();
    if inner.label < cut && cut < inner.label_end {
        let (first, last) = word(text, cut, inner.label, inner.label_end);
        let rest =
            if cut == end { start.max(inner.label)..first } else { last..end.min(inner.label_end) };
        // Without another word of the label the broken one stays, as in any text. An address does not.
        let more = text.get(rest).is_some_and(|rest| rest.iter().any(|c| !space(*c)));
        if first < cut && cut < last && (more || ADDRESS.is_match(text[first..last].iter().collect::<String>().as_bytes())) {
            spans.push((first, last));
        }
    }
    spans
}

/// The links that `cut` falls into: one, and one in its label, such as a picture.
fn across(text: &[char], cut: usize) -> Vec<Link> {
    if !near(text, cut) {
        return Vec::new();
    }
    let (low, high) = (cut.saturating_sub(REACH), text.len().min(cut + REACH));
    // One byte for each character: one that is not ASCII is a space or no mark of a link.
    let byte = |c: &char| match *c {
        '\n' => b'\n',
        c if space(c) => b' ',
        c => u8::try_from(c).ok().filter(u8::is_ascii).unwrap_or(b'_'),
    };
    let mut region: Vec<u8> = text[low..high].iter().map(byte).collect();
    if region.contains(&b'`') {
        // Code pairs from the start of its line.
        let line = text[..low].iter().rposition(|c| *c == '\n').map_or(0, |at| at + 1);
        let open = text[line..low].iter().filter(|c| **c == '`').count() % 2 == 1;
        let close = region.iter().position(|byte| matches!(byte, b'`' | b'\n'));
        if let Some(close) = close.filter(|at| open && region[*at] == b'`') {
            region[..=close].fill(b' ');
        }
        blank_inline_code(&mut region);
    }
    let mut links = bracketed(&region, cut - low);
    if links.is_empty() {
        links.extend(address(&region, cut - low, high < text.len()));
    }
    match links.first() {
        Some(link) if !fenced(text, low + link.start, low + link.end) => {}
        _ => return Vec::new(),
    }
    let placed = |link: Link| Link {
        start: low + link.start,
        label: low + link.label,
        label_end: low + link.label_end,
        end: low + link.end,
    };
    links.into_iter().map(placed).collect()
}

/// Whether `text[start..end]` touches a code block, by the rules of `shown::without_code`.
fn fenced(text: &[char], start: usize, end: usize) -> bool {
    if !text[..end].contains(&'`') && !text[..end].contains(&'~') {
        return false;
    }
    let (mut open, mut next) = (None, 0);
    for line in text.split(|c| *c == '\n') {
        let at = next;
        next += line.len() + 1;
        if at > end {
            break;
        }
        let indent = line.iter().take_while(|c| **c == ' ').count();
        let Some(mark) = line.get(indent).copied().filter(|c| indent <= 3 && matches!(c, '`' | '~')) else { continue };
        let run = line[indent..].iter().take_while(|c| **c == mark).count();
        if run < 3 {
            continue;
        }
        if at > start {
            return true;
        }
        match open {
            None => open = Some((mark, run)),
            Some((opened, length)) if mark == opened && run >= length => {
                if line[indent + run..].iter().all(|c| space(*c)) {
                    open = None;
                }
            }
            _ => {}
        }
    }
    open.is_some()
}

fn bracketed(text: &[u8], cut: usize) -> Vec<Link> {
    let mut links: Vec<Link> = wikilink(text, cut).into_iter().collect();
    let text = without_escapes(text);
    let (mut first, mut last) = links.first().map_or((cut, cut), |link| (link.start, link.end));
    while let Some(link) = markdown(&text, first, last) {
        if last > link.label_end {
            links.clear();
        }
        links.insert(0, link);
        (first, last) = (link.start, link.end);
        if text[first] != b'!' {
            break; // Only a picture stands in the label of another link.
        }
    }
    links
}

/// The wikilink around `cut`. None holds a `]` or a line end, so it is read from the last one on.
fn wikilink(text: &[u8], cut: usize) -> Option<Link> {
    let at = cut - usize::from(text[cut - 1..].starts_with(b"]]"));
    let first = text[..at].iter().rposition(|byte| matches!(byte, b']' | b'\n')).map_or(0, |at| at + 1);
    let last = at + text[at..].windows(2).position(|pair| pair == b"]]")? + 2;
    let links = links_in(&text[first..last]).into_iter().map(|(start, end)| {
        let (start, end) = (first + start, first + end);
        let bar = text[start..end].iter().position(|byte| *byte == b'|');
        Link {
            start: start - image(text, start),
            label: bar.map_or(end - 2, |bar| start + bar + 1),
            label_end: end - 2,
            end,
        }
    });
    links.into_iter().find(|link| link.start < cut && cut < link.end)
}

/// The nearest Markdown link around `text[first..last]`, which stands in its target or its label.
fn markdown(text: &[u8], first: usize, last: usize) -> Option<Link> {
    let mut around = None;
    if let Some(at) = text[..text.len().min(first + 1)].windows(2).rposition(|pair| pair == b"](") {
        around = ending(text, at).filter(|link| link.end > last);
    }
    let mut at = last;
    for _ in 0..ENDS {
        at += text[at..].windows(2).position(|pair| pair == b"](").unwrap_or(text.len() - at);
        if at == text.len() {
            break;
        }
        match ending(text, at) {
            Some(link) if link.start < first => return around.max(Some(link)),
            // A link of its own, which no label can hold.
            Some(link) if text[link.start] != b'!' => break,
            Some(picture) => at = picture.end,
            None => at += 2,
        }
    }
    around
}

/// The Markdown link whose label ends at the `](` of `label_end`.
fn ending(text: &[u8], label_end: usize) -> Option<Link> {
    let opening = opening(text, label_end)?;
    let end = target_end(text, label_end + 2)?;
    if opens_wikilink(&text[opening..]) || GAP.is_match(&text[opening..label_end]) {
        return None;
    }
    Some(Link { start: opening - image(text, opening), label: opening + 1, label_end, end })
}

/// The `[` that is open at `at`; None when the brackets before it do not pair.
fn opening(text: &[u8], mut at: usize) -> Option<usize> {
    let mut depth = 0;
    for _ in 0..BRACKETS {
        at = text[..at].iter().rposition(|byte| matches!(byte, b'[' | b']'))?;
        if text[at] == b']' {
            depth += 1;
        } else if depth == 0 {
            return Some(at);
        } else {
            depth -= 1;
        }
    }
    None
}

/// Where a target that is open at `at` ends. It may hold one level of its own parentheses.
fn target_end(text: &[u8], at: usize) -> Option<usize> {
    let mut nested = false;
    for (end, byte) in text.iter().enumerate().skip(at) {
        match byte {
            b'\n' => return None,
            b'(' if nested => return None,
            b'(' => nested = true,
            b')' if nested => nested = false,
            b')' => return Some(end + 1),
            _ => {}
        }
    }
    None
}

/// The text with each escaped mark as two letters. A backslash does not stop a wikilink.
fn without_escapes(text: &[u8]) -> Vec<u8> {
    let mut plain = text.to_vec();
    let mut at = 0;
    while at + 1 < plain.len() {
        let mark = plain[at] == b'\\' && matches!(plain[at + 1], b'\\' | b'!' | b'[' | b']' | b'(' | b')');
        if mark && !opens_wikilink(&plain[at + 1..]) {
            plain[at..at + 2].fill(b'x');
            at += 1;
        }
        at += 1;
    }
    plain
}

fn opens_wikilink(text: &[u8]) -> bool {
    let Some(target) = text.strip_prefix(b"[[") else { return false };
    let stop = target.iter().position(|byte| matches!(byte, b']' | b'\n')).unwrap_or(0);
    stop > 0 && target[0] != b'|' && target[stop..].starts_with(b"]]")
}

/// 1 when a link that opens here is a picture, else 0.
fn image(text: &[u8], opening: usize) -> usize {
    usize::from(text[..opening].ends_with(b"!"))
}

/// The address around `cut`; `more` text follows the end of `text`.
fn address(text: &[u8], cut: usize, more: bool) -> Option<Link> {
    let first = text[..cut].iter().rposition(u8::is_ascii_whitespace).map_or(0, |at| at + 1);
    let last = text[cut..].iter().position(u8::is_ascii_whitespace).map_or(text.len(), |at| cut + at);
    let word = &text[first..last];
    if !word.contains(&b':') {
        return None;
    }
    ADDRESS.captures_iter(word).filter_map(|found| found.get(1)).find_map(|found| {
        let (mut start, mut end) = (first + found.start(), first + found.end());
        if more && end == text.len() {
            return None; // Its end is out of reach.
        }
        if text[..start].ends_with(b"<") && text[end..].starts_with(b">") {
            (start, end) = (start - 1, end + 1);
        } else {
            let stop = |byte: &u8| matches!(byte, b'.' | b',' | b';' | b':' | b'!' | b'?');
            end = start + found.as_bytes().iter().rposition(|byte| !stop(byte)).map_or(0, |at| at + 1);
        }
        (start < cut && cut < end).then_some(Link { start, label: end, label_end: end, end })
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(serde::Deserialize)]
    struct Case {
        text: String,
        links: Vec<(String, String)>,
    }

    /// The same table as `tests/test_search_excerpt_links.py`: what each text holds, asked at every cut.
    #[test]
    fn every_cut_of_the_shared_cases_falls_into_the_same_links() {
        let cases: Vec<Case> =
            serde_json::from_str(include_str!("../../../../tests/fixtures/preview_links.json")).unwrap();
        for case in cases {
            let text: Vec<char> = case.text.chars().collect();
            let mut found: Vec<(String, String)> = Vec::new();
            for cut in 1..text.len() {
                for link in across(&text, cut) {
                    assert!(link.start < cut && cut < link.end);
                    let part = |first: usize, last: usize| text[first..last].iter().collect::<String>();
                    let named = (part(link.start, link.end), part(link.label, link.label_end));
                    if !found.contains(&named) {
                        found.push(named);
                    }
                }
            }
            assert_eq!(found, case.links, "{}", case.text);
        }
    }

    /// `links_in` is the reader that puts titles into links, so a preview and that reader name the same ones.
    #[test]
    fn a_long_run_of_openers_is_read_once() {
        let text: Vec<char> = "[[".repeat(REACH).chars().chain(" ]".chars()).collect();
        assert!(across(&text, REACH).is_empty());
        let text = "[[|".repeat(3) + "a]]";
        assert!(links_in(text.as_bytes()).is_empty());
        assert_eq!(links_in(b"[[|[[a]] [[]] [[b|c]] [[d\n]]"), [(3, 8), (14, 21)]);
    }
}
