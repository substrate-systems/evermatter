//! Origin comments: attribution that a page carries in its body and that is not its prose (`provenance`).

use super::markdown::Span;
use super::regions::{code_spans, is_outside, merged, Unplaced};
use super::unicode::is_space;
use super::work;

const OPENER: [char; 4] = ['<', '!', '-', '-'];
const CLOSER: [char; 3] = ['-', '-', '>'];
const NAME: &str = "exomem-origin";

/// Python's `IGNORECASE`, which also reads the dotted capital and the dotless small letter as an `i`.
fn is_name(text: &[char]) -> bool {
    let letters = NAME.chars().count();
    text.len() >= letters
        && NAME.chars().zip(text).all(|(want, &c)| {
            c.to_ascii_lowercase() == want || (want == 'i' && matches!(c, '\u{130}' | '\u{131}'))
        })
}

fn find(text: &[char], from: usize, mark: &[char]) -> Option<usize> {
    let found = (from..text.len()).find(|&at| text[at..].starts_with(mark));
    work::add(found.unwrap_or(text.len()).saturating_sub(from));
    found
}

/// The closing marks of comments whose starts ascend. Many comments may share one mark, or have none.
struct Closers<'a> {
    text: &'a [char],
    next: Option<usize>,
}

impl Closers<'_> {
    fn after(&mut self, from: usize) -> Option<usize> {
        if self.next.is_none_or(|next| next < from) {
            self.next = Some(find(self.text, from, &CLOSER).unwrap_or(self.text.len()));
        }
        self.next.filter(|&next| next < self.text.len())
    }
}

/// Whether the text can hold an origin comment at all; the plain spelling decides it.
pub fn may_carry(text: &str) -> bool {
    let name = NAME.as_bytes();
    text.contains("<!--") && text.as_bytes().windows(name.len()).any(|part| part.eq_ignore_ascii_case(name))
}

/// Each opening mark that names an origin, with the place after the name.
fn openers(text: &[char]) -> Vec<(usize, usize)> {
    let (mut out, mut from) = (Vec::new(), 0);
    while let Some(start) = find(text, from, &OPENER) {
        from = start + OPENER.len();
        let name = from + text[from..].iter().take_while(|&&c| is_space(c)).count();
        if is_name(&text[name..]) {
            out.push((start, name + NAME.chars().count()));
        }
    }
    out
}

/// `parse_origin(...).spans`: the comments that the page's own attribution takes.
pub fn owned(text: &[char]) -> Result<Vec<Span>, Unplaced> {
    let code = code_spans(text)?;
    let named = |after: usize| {
        text.get(after).is_none_or(|&c| c == ':' || is_space(c)) || text[after..].starts_with(&CLOSER)
    };
    let mut closers = Closers { text, next: None };
    Ok(merged(
        openers(text)
            .into_iter()
            .filter(|&(start, after)| named(after) && is_outside(text, start, &code))
            .map(|(start, _)| {
                let end = closers.after(start + OPENER.len());
                (start, end.map_or(text.len(), |at| at + CLOSER.len()))
            })
            .collect(),
    ))
}

/// `reserved_spans`: every comment that could be attribution, also a broken one.
pub fn reserved(text: &[char]) -> Vec<Span> {
    let code = code_spans(text).unwrap_or_default();
    let mut closers = Closers { text, next: None };
    // The openers in one code span share its end, and most often the closing mark behind it.
    let mut parted: Option<(Span, bool)> = None;
    merged(
        openers(text)
            .into_iter()
            .map(|(start, _)| {
                let closer = closers.after(start + OPENER.len());
                let end = closer.map_or(text.len(), |at| at + CLOSER.len());
                let owner = code.partition_point(|&(begin, _)| begin <= start);
                let code_end = if owner > 0 { code[owner - 1].1 } else { start };
                let cut = start < code_end
                    && code_end < end
                    && (closer.is_none() || {
                        let known = parted.filter(|(span, _)| *span == (code_end, end)).map(|(_, known)| known);
                        let cut = known.unwrap_or_else(|| has_blank_line(&text[code_end - 1..end]));
                        parted = Some(((code_end, end), cut));
                        cut
                    });
                (start, if cut { code_end } else { end })
            })
            .collect(),
    )
}

fn line_end(text: &[char], at: usize) -> usize {
    match text.get(at) {
        Some('\r') if text.get(at + 1) == Some(&'\n') => 2,
        Some('\r' | '\n') => 1,
        _ => 0,
    }
}

fn has_blank_line(text: &[char]) -> bool {
    work::add(text.len());
    (0..text.len()).any(|at| {
        // `\r\n` may match as one line end, or `\r` alone as one and `\n` as the next.
        [line_end(text, at), usize::from(matches!(text[at], '\r' | '\n'))].iter().any(|&width| {
            width > 0 && {
                let next = at + width;
                let blank = text[next..].iter().take_while(|&&c| matches!(c, ' ' | '\t')).count();
                line_end(text, next + blank) > 0
            }
        })
    })
}

/// `_blank_rest`: the length up to and with the line end when only blanks stand before it.
fn blank_rest(mut rest: impl Iterator<Item = char>) -> Option<usize> {
    let mut length = 0;
    loop {
        match rest.next() {
            Some(' ' | '\t') => length += 1,
            None => return Some(length),
            Some('\n') => return Some(length + 1),
            Some('\r') => return Some(length + 1 + usize::from(rest.next() == Some('\n'))),
            Some(_) => return None,
        }
    }
}

/// The start of the line when only blanks stand between it and `at`.
fn blank_start(text: &[char], at: usize) -> Option<usize> {
    let start = at - work::over(text[..at].iter().rev().take_while(|&&c| matches!(c, ' ' | '\t')).count());
    (start == 0 || matches!(text[start - 1], '\n' | '\r')).then_some(start)
}

fn follows_blank_line(text: &[char], start: usize) -> bool {
    let end = if start >= 2 && text[start - 2..start] == ['\r', '\n'] { 2 } else { 1 };
    start > 0 && blank_start(text, start - end).is_some()
}

/// `remove_carriers`: the text without the spans, and without the lines that held nothing else.
pub fn removed(text: &[char], spans: &[Span]) -> Vec<char> {
    // The spans are taken from the back, and what stays behind them is held with its last character first.
    let (mut behind, mut kept) = (Vec::with_capacity(text.len()), text.len());
    let cut_blank = |behind: &mut Vec<char>| {
        let length = blank_rest(behind.iter().rev().copied());
        if let Some(length) = length {
            work::add(length);
            behind.truncate(behind.len() - length);
        }
        length.is_some()
    };
    for &(start, end) in spans.iter().rev() {
        behind.extend(text[end..kept].iter().rev());
        kept = start;
        if let Some(line) = blank_start(text, start).filter(|_| cut_blank(&mut behind)) {
            kept = line;
            if follows_blank_line(text, line) && !behind.is_empty() {
                cut_blank(&mut behind);
            }
        }
    }
    behind.extend(text[..kept].iter().rev());
    behind.reverse();
    behind
}

/// The text with each owned span as blanks, so that every other character keeps its place.
pub fn blanked(text: &[char], spans: &[Span]) -> Vec<char> {
    let mut out = text.to_vec();
    for &(start, end) in spans {
        out[start..end].iter_mut().filter(|c| **c != '\n').for_each(|c| *c = ' ');
    }
    out
}

/// `without_carriers`: the text with each reserved comment emptied and its line ends kept.
pub fn emptied(text: &[char], spans: &[Span]) -> Vec<char> {
    let mut held = spans.iter().peekable();
    let mut out = Vec::with_capacity(text.len());
    for (at, &c) in text.iter().enumerate() {
        while held.peek().is_some_and(|span| span.1 <= at) {
            held.next();
        }
        if !held.peek().is_some_and(|span| span.0 <= at) || matches!(c, '\r' | '\n') {
            out.push(c);
        }
    }
    out
}
