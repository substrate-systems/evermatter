//! Lines, fences and wikilinks of a text, with the places Python counts: code points, not bytes.

use super::work;

/// One line of `str.splitlines`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Line<'a> {
    /// The line with no ending at all, as `splitlines()` gives it.
    pub body: &'a str,
    /// The line without `\r\n`, `\n` or `\r`; one of the rarer endings stays in it.
    text: &'a str,
    /// The code-point offset of the line's start.
    pub start: usize,
    /// The byte offset of the line's start.
    pub byte: usize,
}

impl<'a> Line<'a> {
    pub fn text(&self) -> &'a str {
        self.text
    }

    pub fn text_end(&self) -> usize {
        self.start + self.text.chars().count()
    }

    pub fn text_end_byte(&self) -> usize {
        self.byte + self.text.len()
    }
}

/// Where `str.splitlines` ends a line.
pub fn is_line_end(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r' | '\x0b' | '\x0c' | '\x1c' | '\x1d' | '\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}'
    )
}

pub fn lines(text: &str) -> Vec<Line<'_>> {
    let mut out = Vec::new();
    let (mut start, mut byte, mut at) = (0, 0, 0);
    let mut characters = text.char_indices().peekable();
    while let Some((offset, c)) = characters.next() {
        at += 1;
        if !is_line_end(c) {
            continue;
        }
        let mut next = offset + c.len_utf8();
        if c == '\r' && characters.peek().is_some_and(|&(_, c)| c == '\n') {
            characters.next();
            at += 1;
            next += 1;
        }
        let body = &text[byte..offset];
        let text = if matches!(c, '\n' | '\r') { body } else { &text[byte..next] };
        out.push(Line { body, text, start, byte });
        (start, byte) = (at, next);
    }
    if byte < text.len() {
        out.push(Line { body: &text[byte..], text: &text[byte..], start, byte });
    }
    out
}

/// A line's own fence: its character, its length and the text after it.
fn marker(line: &str) -> Option<(u8, usize, &str)> {
    let indent = line.bytes().take_while(|&b| b == b' ').count();
    let rest = &line[indent..];
    let first = *rest.as_bytes().first()?;
    let length = rest.bytes().take_while(|&b| b == first).count();
    (indent <= 3 && matches!(first, b'`' | b'~') && length >= 3).then(|| (first, length, &rest[length..]))
}

/// The fence that a walk over the lines stands in.
#[derive(Default)]
pub struct Fence {
    open: Option<(u8, usize)>,
}

impl Fence {
    pub fn is_open(&self) -> bool {
        self.open.is_some()
    }

    /// Take the next line; true when it opens, closes or stands inside a fence.
    pub fn covers(&mut self, line: &str) -> bool {
        let found = marker(line);
        match self.open {
            Some((character, length)) => {
                let closes = |&(c, n, info): &(u8, usize, &str)| {
                    c == character && n >= length && super::unicode::strip(info).is_empty()
                };
                if found.as_ref().is_some_and(closes) {
                    self.open = None;
                }
                true
            }
            None => {
                self.open = found.map(|(character, length, _)| (character, length));
                self.open.is_some()
            }
        }
    }
}

/// One `[[target|label]]`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Link {
    pub span: (usize, usize),
    /// The text before the bar, stripped.
    pub target: String,
    /// All that stands between the brackets, stripped.
    pub written: String,
}

/// `_WIKILINK_PATTERN.finditer`.
///
/// Every `[[` up to the next `]` or line end stops there. When no pair of brackets stands at that place, none of them
/// is a link, so the walk goes on behind it and reads no text twice.
pub fn wikilinks(text: &[char]) -> Vec<Link> {
    let (mut out, mut at, mut stop) = (Vec::new(), 0, 0);
    while at + 1 < text.len() {
        if text[at] != '[' || text[at + 1] != '[' {
            at += 1;
            continue;
        }
        let start = at + 2;
        if stop < start {
            stop = start + work::over(text[start..].iter().take_while(|&&c| !matches!(c, ']' | '\n')).count());
        }
        if !text[stop..].starts_with(&[']', ']']) {
            at = stop;
            continue;
        }
        if matches!(text[start], ']' | '|') {
            at = start;
            continue;
        }
        let bar = start + text[start..stop].iter().take_while(|&&c| c != '|').count();
        let read = |to: usize| super::unicode::strip(&text[start..to].iter().collect::<String>()).to_owned();
        out.push(Link { span: (at, stop + 2), target: read(bar), written: read(stop) });
        at = stop + 2;
    }
    out
}

/// `_mask_code_spans`: fenced and inline code as spaces, with every other character in its place.
pub fn mask_code(text: &[char]) -> Vec<char> {
    work::add(text.len());
    let mut out = text.to_vec();
    let blank = |out: &mut [char], start: usize, end: usize| {
        for c in &mut out[start..end] {
            if *c != '\n' {
                *c = ' ';
            }
        }
    };
    let line_end = |at: usize| at + text[at..].iter().take_while(|&&c| c != '\n').count();
    // The fence at a line's start: its character, its length and the place after it.
    let fence = |line: usize| {
        let first = line + text[line..].iter().take(4).take_while(|&&c| c == ' ').count();
        let c = *text.get(first).filter(|&&c| first - line <= 3 && matches!(c, '`' | '~'))?;
        let length = text[first..].iter().take_while(|&&other| other == c).count();
        (length >= 3).then_some((c, length, first + length))
    };
    let mut line = 0;
    while line < text.len() {
        let Some((c, length, _)) = fence(line) else {
            line = line_end(line) + 1;
            continue;
        };
        let mut close = line_end(line) + 1;
        let end = loop {
            if close >= text.len() {
                break text.len();
            }
            if let Some((_, _, after)) = fence(close).filter(|&(other, run, _)| other == c && run >= length) {
                // The pattern's `\s*$` runs over blank lines up to the last line end before more text.
                let blanks = text[after..].iter().take_while(|&&c| super::unicode::is_space(c)).count();
                if after + blanks == text.len() {
                    break text.len();
                }
                if let Some(at) = text[after..after + blanks].iter().rposition(|&c| c == '\n') {
                    break after + at;
                }
            }
            close = line_end(close) + 1;
        };
        blank(&mut out, line, end);
        line = line_end(end) + 1;
    }
    let mut at = 0;
    while at < out.len() {
        if out[at] != '`' {
            at += 1;
            continue;
        }
        let run = |at: usize| out[at..].iter().take_while(|&&c| c == '`').count();
        let opener = run(at);
        let content = at + opener;
        let stop = content + out[content..].iter().take_while(|&&c| !matches!(c, '`' | '\n')).count();
        let closer = opener.min(run(stop));
        if closer == 0 {
            at = content;
            continue;
        }
        blank(&mut out, content - closer, stop + closer);
        at = stop + closer;
    }
    out
}

/// `find_body_wikilinks`: the wikilinks outside code. Code inside a link reads as spaces, in what is written there too.
pub fn masked_links(text: &[char]) -> Vec<Link> {
    if !text.windows(2).any(|pair| pair == ['[', '[']) {
        return Vec::new();
    }
    wikilinks(&mask_code(text))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A dependency on a name that Python never looks up, because the label of the link holds code.
    #[test]
    fn code_inside_a_link_reads_as_spaces() {
        let text: Vec<char> = "`[[no]]` [[ A b|the `x` c ]]".chars().collect();
        let links = masked_links(&text);
        assert_eq!(links.len(), 1);
        assert_eq!((links[0].target.as_str(), links[0].written.as_str()), ("A b", "A b|the     c"));
    }
}
