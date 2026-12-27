//! Where a page's text is code (`markdown_regions.code_spans`), and its comments outside code (`scan_markdown`).
//!
//! Python asks markdown-it for the fenced and indented blocks and the inline code. The block rules below are its own,
//! rule by rule. Of the inline rules only those that can hide a backtick matter: where a link, a tag or a reference
//! may hold one, the place is `unsure`, and a caller that needs to know refuses the page.

use std::collections::BTreeMap;
use std::sync::OnceLock;

use regex::Regex;

use crate::fold;
use crate::protocol::Reason;

pub type Span = (usize, usize);

/// `commonmark`'s `maxNesting`.
const DEEPEST: i64 = 20;
/// So many open brackets inside each other may reach that depth in a line.
const BRACKETS: usize = 8;

/// The code of a text, in order, and the places where this port cannot tell.
#[derive(Debug, Default, PartialEq)]
pub struct Code {
    pub spans: Vec<Span>,
    pub unsure: Vec<Span>,
}

impl Code {
    pub fn of(text: &str) -> Result<Code, Reason> {
        // `_may_have_code`.
        if !["`", "~", "\t", "    "].iter().any(|marker| text.contains(marker)) {
            return Ok(Code::default());
        }
        if text.chars().any(|c| c.is_control() && !matches!(c, '\n' | '\t')) {
            return Err(Reason::PageUnported);
        }
        let mut blocks = Blocks::new(text);
        let last = blocks.last;
        blocks.tokenize(0, last)?;
        let mut code = blocks.code;
        code.spans.sort_unstable();
        Ok(code)
    }

    /// The code that holds `at`.
    pub fn around(&self, at: usize) -> Result<Option<Span>, Reason> {
        let holds = |span: &&Span| span.0 <= at && at < span.1;
        if self.unsure.iter().any(|span| holds(&span)) {
            return Err(Reason::PageUnported);
        }
        let next = self.spans.partition_point(|span| span.0 <= at);
        Ok(self.spans[..next].last().filter(holds).copied())
    }
}

/// `scan_markdown`'s comments: each opener outside code and not escaped, to its first end or to the end of the text.
pub fn comments(text: &str) -> Result<Vec<Span>, Reason> {
    let mut found = Vec::new();
    if !text.contains("<!--") {
        return Ok(found);
    }
    let code = Code::of(text)?;
    let mut from = 0;
    while let Some(at) = text[from..].find("<!--").map(|at| from + at) {
        from = at + 1;
        let slashes = text[..at].bytes().rev().take_while(|byte| *byte == b'\\').count();
        if slashes % 2 == 1 || code.around(at)?.is_some() {
            continue;
        }
        let end = text[at + 4..].find("-->").map_or(text.len(), |end| at + 4 + end + 3);
        found.push((at, end));
        from = end;
    }
    Ok(found)
}

/// markdown-it's `StateBlock`: for each line its start, its end, the characters and the columns before its text, and
/// the columns that a container took from a tab. One empty line follows the last.
struct Blocks<'a> {
    text: &'a str,
    src: &'a [u8],
    /// The lines as they stand in the text, which no container moves.
    lines: Vec<Span>,
    start: Vec<usize>,
    end: Vec<usize>,
    shift: Vec<usize>,
    columns: Vec<i64>,
    taken: Vec<i64>,
    last: usize,
    line: usize,
    indent: i64,
    list_indent: i64,
    level: i64,
    in_paragraph: bool,
    code: Code,
}

impl<'a> Blocks<'a> {
    fn new(text: &'a str) -> Blocks<'a> {
        let src = text.as_bytes();
        let mut lines = Vec::new();
        let mut at = 0;
        loop {
            let end = text[at..].find('\n').map(|end| at + end);
            lines.push((at, end.unwrap_or(src.len())));
            match end {
                Some(end) => at = end + 1,
                None => break,
            }
        }
        let mut blocks = Blocks {
            text, src, lines, start: Vec::new(), end: Vec::new(), shift: Vec::new(), columns: Vec::new(), taken: Vec::new(),
            last: 0, line: 0, indent: 0, list_indent: -1, level: 0, in_paragraph: false, code: Code::default(),
        };
        for (at, (start, end)) in blocks.lines.clone().into_iter().enumerate() {
            let shift = src[start..end].iter().take_while(|byte| space(**byte)).count();
            // The Python port makes no line of white space, or of nothing, that no line end follows.
            if at + 1 == blocks.lines.len() && start + shift == end {
                break;
            }
            let columns = src[start..start + shift].iter().fold(0, |column, byte| match byte {
                b'\t' => column + 4 - column % 4,
                _ => column + 1,
            });
            blocks.push(start, end, shift, columns);
        }
        blocks.last = blocks.start.len();
        blocks.push(src.len(), src.len(), 0, 0);
        blocks
    }

    fn push(&mut self, start: usize, end: usize, shift: usize, columns: i64) {
        self.start.push(start);
        self.end.push(end);
        self.shift.push(shift);
        self.columns.push(columns);
        self.taken.push(0);
    }

    fn at(&self, line: usize) -> usize {
        self.start[line] + self.shift[line]
    }

    fn byte(&self, at: usize) -> u8 {
        self.src.get(at).copied().unwrap_or_default()
    }

    fn empty(&self, line: usize) -> bool {
        self.at(line) >= self.end[line]
    }

    fn indented(&self, line: usize) -> bool {
        self.columns[line] - self.indent >= 4
    }

    fn skip(&self, mut at: usize, taken: impl Fn(u8) -> bool) -> usize {
        while self.src.get(at).is_some_and(|byte| taken(*byte)) {
            at += 1;
        }
        at
    }

    /// `_block_span`.
    fn block(&self, first: usize, after: usize) -> Span {
        (self.lines[first].0, self.lines.get(after).map_or(self.src.len(), |line| line.0))
    }

    /// `ParserBlock.tokenize`.
    fn tokenize(&mut self, from: usize, to: usize) -> Result<(), Reason> {
        let mut line = from;
        while line < to {
            while line < self.last && self.empty(line) {
                line += 1;
            }
            self.line = line;
            if line >= to || self.columns[line] < self.indent {
                break;
            }
            if self.level >= DEEPEST {
                self.line = to;
                break;
            }
            self.any(line, to)?;
            line = self.line;
            if line < to && self.empty(line) {
                line += 1;
                self.line = line;
            }
        }
        Ok(())
    }

    fn any(&mut self, line: usize, to: usize) -> Result<(), Reason> {
        if self.indented(line) {
            self.indented_code(line, to);
            return Ok(());
        }
        if let Some(fence) = self.fence(line) {
            self.fenced_code(line, to, fence);
        } else if self.quote(line) {
            self.quoted(line, to)?;
        } else if self.rule(line) {
            self.line = line + 1;
        } else if self.marker(line).is_some() {
            self.list(line, to)?;
        } else if self.defines(line) {
            // What a definition takes from the paragraph is not ported.
            return Err(Reason::PageUnported);
        } else if let Some((html, _)) = self.html(line) {
            self.markup(line, to, html);
        } else if let Some(text) = self.heading(line) {
            self.line = line + 1;
            self.inline(&[(0, text, self.end[line])], line)?;
        } else {
            self.paragraph(line, to)?;
        }
        Ok(())
    }

    fn indented_code(&mut self, line: usize, to: usize) {
        let mut last = line + 1;
        let mut next = last;
        while next < to && (self.empty(next) || self.indented(next)) {
            next += 1;
            if !self.empty(next - 1) {
                last = next;
            }
        }
        self.line = last;
        self.code.spans.push(self.block(line, last));
    }

    /// The marker of a fence that opens on this line, and its length.
    fn fence(&self, line: usize) -> Option<(u8, usize)> {
        let (at, end) = (self.at(line), self.end[line]);
        if self.indented(line) || at + 3 > end {
            return None;
        }
        let marker = self.byte(at);
        let after = self.skip(at, |byte| byte == marker);
        let named = marker == b'~' || (marker == b'`' && !self.src[after..end].contains(&b'`'));
        (named && after - at >= 3).then_some((marker, after - at))
    }

    fn fenced_code(&mut self, line: usize, to: usize, (marker, length): (u8, usize)) {
        let mut next = line;
        let mut closed = false;
        loop {
            next += 1;
            if next >= to {
                break;
            }
            let (at, end) = (self.at(next), self.end[next]);
            if at < end && self.columns[next] < self.indent {
                break;
            }
            if at >= self.src.len() {
                break;
            }
            if self.byte(at) != marker || self.indented(next) {
                continue;
            }
            let after = self.skip(at, |byte| byte == marker);
            if after - at >= length && self.skip(after, space) >= end {
                closed = true;
                break;
            }
        }
        self.line = next + usize::from(closed);
        self.code.spans.push(self.block(line, self.line));
    }

    fn quote(&self, line: usize) -> bool {
        !self.indented(line) && self.byte(self.at(line)) == b'>'
    }

    fn rule(&self, line: usize) -> bool {
        let (at, end) = (self.at(line), self.end[line]);
        let marker = self.byte(at);
        !self.indented(line)
            && matches!(marker, b'*' | b'-' | b'_')
            && self.src[at..end].iter().all(|byte| *byte == marker || space(*byte))
            && self.src[at..end].iter().filter(|byte| **byte == marker).count() >= 3
    }

    /// Where the marker of a list item on this line ends, and the number of an ordered one.
    fn item(&self, line: usize) -> Option<(usize, Option<u64>)> {
        let (start, end) = (self.at(line), self.end[line]);
        let spaced = |after: usize| after >= end || space(self.byte(after));
        let digits = self.src[start..end].iter().take_while(|byte| byte.is_ascii_digit()).count();
        if digits > 0 {
            let after = start + digits;
            let marked = digits <= 9 && after < end && matches!(self.byte(after), b'.' | b')') && spaced(after + 1);
            return marked.then(|| (after + 1, self.text[start..after].parse().ok()));
        }
        (matches!(self.byte(start), b'*' | b'-' | b'+') && spaced(start + 1)).then_some((start + 1, None))
    }

    /// The marker of the list that starts on this line.
    fn marker(&self, line: usize) -> Option<(usize, Option<u64>)> {
        let columns = self.columns[line];
        if self.indented(line) || (self.list_indent >= 0 && columns - self.list_indent >= 4 && columns < self.indent) {
            return None;
        }
        self.item(line)
    }

    /// Whether a list that starts on this line ends the block before it.
    fn list_ends(&self, line: usize) -> bool {
        let Some((after, number)) = self.marker(line) else { return false };
        let in_paragraph = self.in_paragraph && self.columns[line] >= self.indent;
        !in_paragraph || (number.is_none_or(|number| number == 1) && self.skip(after, space) < self.end[line])
    }

    fn list(&mut self, line: usize, to: usize) -> Result<(), Reason> {
        let Some((mut after, ordered)) = self.marker(line) else { return Ok(()) };
        let ordered = ordered.is_some();
        let kind = self.byte(after - 1);
        let outer = std::mem::replace(&mut self.in_paragraph, false);
        self.level += 1;
        let mut next = line;
        while next < to {
            let end = self.end[next];
            let initial = self.columns[next] + (after - self.at(next)) as i64;
            let mut offset = initial;
            let mut content = after;
            while content < end && space(self.byte(content)) {
                offset += if self.byte(content) == b'\t' { 4 - (offset + self.taken[next]) % 4 } else { 1 };
                content += 1;
            }
            let gap = if content >= end || offset - initial > 4 { 1 } else { offset - initial };
            let held = (self.shift[next], self.columns[next], self.list_indent, self.indent);
            self.list_indent = self.indent;
            self.indent = initial + gap;
            self.shift[next] = content - self.start[next];
            self.columns[next] = offset;
            self.level += 1;
            if content >= end && self.empty(next + 1) {
                self.line = (self.line + 2).min(to);
            } else {
                self.tokenize(next, to)?;
            }
            self.level -= 1;
            (self.shift[next], self.columns[next], self.list_indent, self.indent) = held;
            next = self.line;
            if next >= to || self.columns[next] < self.indent || self.indented(next) {
                break;
            }
            if self.fence(next).is_some() || self.quote(next) || self.rule(next) {
                break;
            }
            match self.item(next) {
                Some((end, number)) if number.is_some() == ordered && self.byte(end - 1) == kind => after = end,
                _ => break,
            }
        }
        self.level -= 1;
        self.line = next;
        self.in_paragraph = outer;
        Ok(())
    }

    /// Whether the line may start a link reference definition: a label and a colon.
    fn defines(&self, line: usize) -> bool {
        let at = self.at(line);
        if self.byte(at) != b'[' {
            return false;
        }
        let mut slashed = false;
        for (place, byte) in self.src.iter().enumerate().skip(at + 1) {
            match byte {
                _ if slashed => slashed = false,
                b'\\' => slashed = true,
                b'[' => return false,
                b']' => return self.byte(place + 1) == b':',
                _ => {}
            }
        }
        false
    }

    /// The kind of HTML block that starts on this line, and whether it may end a paragraph.
    fn html(&self, line: usize) -> Option<(&'static Html, bool)> {
        if self.indented(line) || self.byte(self.at(line)) != b'<' {
            return None;
        }
        let text = fold::caseless(&self.text[self.at(line)..self.end[line]]);
        html_kinds().iter().find(|kind| kind.open.is_match(&text)).map(|kind| (kind, kind.ends_paragraph))
    }

    fn markup(&mut self, line: usize, to: usize, kind: &Html) {
        let ends = |line: usize| {
            let text = &self.text[self.at(line)..self.end[line].max(self.at(line))];
            kind.close.as_ref().map_or(text.is_empty(), |close| close.is_match(&fold::caseless(text)))
        };
        let mut next = line + 1;
        if !ends(line) {
            while next < to && self.columns[next] >= self.indent {
                if ends(next) {
                    next += usize::from(!self.empty(next));
                    break;
                }
                next += 1;
            }
        }
        self.line = next;
    }

    /// Where the text of a heading with number signs starts.
    fn heading(&self, line: usize) -> Option<usize> {
        let at = self.at(line);
        let after = self.skip(at, |byte| byte == b'#');
        let heads = !self.indented(line) && (1..=6).contains(&(after - at));
        (heads && (after >= self.end[line] || space(self.byte(after)))).then_some(after)
    }

    /// Whether another block starts on this line, though no empty line ended the one before.
    fn interrupts(&self, line: usize) -> bool {
        self.fence(line).is_some()
            || self.quote(line)
            || self.rule(line)
            || self.list_ends(line)
            || self.html(line).is_some_and(|(_, ends)| ends)
            || self.heading(line).is_some()
    }

    /// `lheading`, then `paragraph`.
    fn paragraph(&mut self, line: usize, to: usize) -> Result<(), Reason> {
        let outer = std::mem::replace(&mut self.in_paragraph, true);
        let mut next = line + 1;
        let mut underlined = false;
        while next < to && !self.empty(next) {
            if self.columns[next] - self.indent <= 3 {
                let at = self.at(next);
                let marker = self.byte(at);
                if self.columns[next] >= self.indent && matches!(marker, b'-' | b'=') {
                    let after = self.skip(self.skip(at, |byte| byte == marker), space);
                    if after >= self.end[next] {
                        underlined = true;
                        break;
                    }
                }
                if self.columns[next] >= 0 && self.interrupts(next) {
                    break;
                }
            }
            next += 1;
        }
        if !underlined {
            next = line + 1;
            while next < self.last && !self.empty(next) {
                let lazy = self.columns[next] - self.indent > 3 || self.columns[next] < 0;
                if !lazy && self.interrupts(next) {
                    break;
                }
                next += 1;
            }
        }
        self.in_paragraph = outer;
        self.line = next + usize::from(underlined);
        let lines: Vec<_> = (line..next).map(|line| self.cut(line)).collect();
        self.inline(&lines, line)
    }

    /// A line without the columns of its container (`getLines`): the spaces that a cut tab leaves, and what follows.
    fn cut(&self, line: usize) -> (usize, usize, usize) {
        let (start, end) = (self.start[line], self.end[line]);
        let (mut at, mut column) = (start, 0);
        while at < end && column < self.indent {
            match self.byte(at) {
                b'\t' => column += 4 - (column + self.taken[line]) % 4,
                b' ' => column += 1,
                _ if at - start < self.shift[line] => column += 1,
                _ => break,
            }
            at += 1;
        }
        ((column - self.indent).max(0) as usize, at, end)
    }

    fn quoted(&mut self, line: usize, to: usize) -> Result<(), Reason> {
        let last = self.last;
        let mut held = Vec::new();
        let mut hold = |blocks: &Blocks, line: usize| {
            held.push((blocks.start[line], blocks.shift[line], blocks.columns[line], blocks.taken[line]));
        };
        hold(self, line);
        let mut blank = self.unquote(line);
        let mut next = line + 1;
        while next < to {
            if self.empty(next) {
                break;
            }
            if self.byte(self.at(next)) == b'>' && self.columns[next] >= self.indent {
                hold(self, next);
                blank = self.unquote(next);
                next += 1;
                continue;
            }
            if blank {
                break;
            }
            // The rules look at the block before as a quote, which is no paragraph.
            let outer = std::mem::replace(&mut self.in_paragraph, false);
            let ends = self.interrupts(next);
            self.in_paragraph = outer;
            if ends {
                self.last = next;
                if self.indent != 0 {
                    hold(self, next);
                    self.columns[next] -= self.indent;
                }
                break;
            }
            hold(self, next);
            self.columns[next] = -1;
            next += 1;
        }
        let indent = std::mem::replace(&mut self.indent, 0);
        let outer = std::mem::replace(&mut self.in_paragraph, false);
        self.level += 1;
        self.tokenize(line, next)?;
        self.level -= 1;
        self.in_paragraph = outer;
        self.last = last;
        for (at, (start, shift, columns, taken)) in held.into_iter().enumerate() {
            (self.start[line + at], self.shift[line + at]) = (start, shift);
            (self.columns[line + at], self.taken[line + at]) = (columns, taken);
        }
        self.indent = indent;
        Ok(())
    }

    /// Moves the line's start past its quote mark. Whether nothing follows the mark.
    fn unquote(&mut self, line: usize) -> bool {
        let mut at = self.at(line) + 1;
        let mut offset = self.columns[line] + 1;
        let mut initial = offset;
        let mut wide = 0;
        let spaced = space(self.byte(at));
        if self.byte(at) == b' ' || (spaced && (self.taken[line] + offset) % 4 == 3) {
            at += 1;
            initial += 1;
            offset += 1;
        } else if spaced {
            wide = 1;
        }
        self.start[line] = at;
        while at < self.end[line] && space(self.byte(at)) {
            offset += if self.byte(at) == b'\t' { 4 - (offset + self.taken[line] + wide) % 4 } else { 1 };
            at += 1;
        }
        self.taken[line] = self.columns[line] + 1 + i64::from(spaced);
        self.columns[line] = offset - initial;
        self.shift[line] = at - self.start[line];
        at >= self.end[line]
    }

    /// The code in the text of one block, whose lines start at `first`.
    fn inline(&mut self, lines: &[(usize, usize, usize)], first: usize) -> Result<(), Reason> {
        if !lines.iter().any(|(_, start, end)| self.src[*start..(*end).max(*start)].contains(&b'`')) {
            return Ok(());
        }
        // Each byte of the block's text and its place on the page.
        let (mut text, mut places) = (String::new(), Vec::new());
        for (at, (spaces, start, end)) in lines.iter().enumerate() {
            if at > 0 {
                text.push('\n');
                places.push(start.saturating_sub(1));
            }
            text.extend(std::iter::repeat_n(' ', *spaces));
            places.extend(std::iter::repeat_n(*start, *spaces));
            text.push_str(&self.text[*start..*end]);
            places.extend(*start..*end);
        }
        let head = text.len() - text.trim_start_matches(fold::is_space).len();
        let tail = text.trim_end_matches(fold::is_space).len();
        // Python lays the lines beside the page's own, and one that its strip takes away moves the others.
        if text[..head].contains('\n') || text[tail..].contains('\n') {
            return Err(Reason::PageUnported);
        }
        let (text, places) = (&text[head..tail], &places[head..tail]);
        let (spans, unsure) = inline_code(text);
        let pieces = text.split('\n').collect::<Vec<_>>();
        for (start, end) in spans {
            // `content_offsets` finds each line's text in the line, and gives up on one that it finds twice.
            for at in [start, end - 1] {
                let line = text[..at].matches('\n').count();
                let (from, to) = self.lines[first + line];
                let (whole, piece) = (&self.text[from..to], pieces[line]);
                if whole.find(piece).is_none() || whole.find(piece) != rfind_overlapping(whole, piece) {
                    return Err(Reason::PageUnported);
                }
            }
            self.code.spans.push((places[start], places[end - 1] + 1));
        }
        if let Some(at) = unsure {
            self.code.unsure.push((places[at], places[places.len() - 1] + 1));
        }
        Ok(())
    }
}

fn rfind_overlapping(whole: &str, piece: &str) -> Option<usize> {
    (0..=whole.len().checked_sub(piece.len())?).rev().find(|at| whole.as_bytes()[*at..].starts_with(piece.as_bytes()))
}

fn space(byte: u8) -> bool {
    matches!(byte, b' ' | b'\t')
}

/// The inline code of a block's text, and the place from which a tag, a link or a comment may hold a backtick.
fn inline_code(text: &str) -> (Vec<Span>, Option<usize>) {
    let src = text.as_bytes();
    let run = |at: usize| src[at..].iter().take_while(|byte| **byte == b'`').count();
    let ticked = |from: usize, to: usize| from < to && src[from..to].contains(&b'`');
    let last = |byte: u8| src.iter().rposition(|other| *other == byte).unwrap_or(0);
    let (last_angle, last_round) = (last(b'>'), last(b')'));
    let mut spans: Vec<Span> = Vec::new();
    let (mut at, mut open) = (0, 0usize);
    // What markdown-it remembers of its searches: after one that found no end, a run is code only when the place it has
    // for a run of that length lies behind. A later search can move that place back, so the memory decides.
    let mut places: BTreeMap<usize, usize> = BTreeMap::new();
    let mut searched = false;
    // The first bracket outside code.
    let mut bracketed = None;
    while at < src.len() {
        match src[at] {
            b'\\' => at += 1,
            b'`' => {
                let length = run(at);
                if searched && places.get(&length).is_none_or(|place| *place <= at) {
                    at += length;
                    continue;
                }
                let mut close = at + length;
                let mut ended = false;
                while let Some(next) = src[close..].iter().position(|byte| *byte == b'`') {
                    close += next;
                    let found = run(close);
                    close += found;
                    if found == length {
                        ended = true;
                        break;
                    }
                    places.insert(found, close - found);
                }
                if ended {
                    spans.push((at, close));
                    at = close;
                    continue;
                }
                // A bracket makes markdown-it search ahead, and then again with the memory of the first time.
                if let Some(bracket) = bracketed {
                    spans.retain(|span| span.1 <= bracket);
                    return (spans, Some(bracket));
                }
                searched = true;
                at += length;
                continue;
            }
            b'<' => {
                if let Some(end) = plain_comment(&text[at..]) {
                    at += end;
                    continue;
                }
                if ticked(at, last_angle) {
                    return (spans, Some(at));
                }
            }
            b'[' => {
                bracketed = bracketed.or(Some(at));
                open += 1;
                if (searched || open >= BRACKETS) && ticked(at, src.len()) {
                    return (spans, Some(at));
                }
            }
            b']' => {
                open = open.saturating_sub(1);
                if src.get(at + 1) == Some(&b'(') {
                    let close = src[at..].iter().position(|byte| *byte == b')').map_or(at, |close| at + close);
                    let plain = !src[(at + 2).min(close)..close].iter().any(|byte| b"\"'(<\\".contains(byte));
                    if ticked(at, if plain { close } else { last_round }) {
                        return (spans, Some(at));
                    }
                }
            }
            _ => {}
        }
        at += 1;
    }
    (spans, None)
}

/// The length of a comment at the start of the text, when it has no other double hyphen, which markdown-it's pattern may
/// read in another way.
fn plain_comment(text: &str) -> Option<usize> {
    let inner = text.strip_prefix("<!--")?;
    let end = inner.find("--")?;
    (inner[end..].starts_with("-->") && !inner.starts_with(['>', '-'])).then_some(4 + end + 3)
}

/// `HTML_SEQUENCES`: what opens a block of HTML, what ends it (an empty line where nothing is named), and whether it may
/// end a paragraph.
struct Html {
    open: Regex,
    close: Option<Regex>,
    ends_paragraph: bool,
}

/// `common/html_blocks.py`.
const BLOCK_TAGS: &str = "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|\
dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h1|h2|h3|h4|h5|h6|head|header|hr|html|iframe|\
legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|\
thead|title|tr|track|ul";

fn html_kinds() -> &'static [Html] {
    static KINDS: OnceLock<Vec<Html>> = OnceLock::new();
    KINDS.get_or_init(|| {
        let value = "(?:[^\"'=<>`\\x00-\\x20]+|'[^']*'|\"[^\"]*\")";
        let attribute = format!("(?:\\s+[a-zA-Z_:][a-zA-Z0-9:._-]*(?:\\s*=\\s*{value})?)");
        let tag = format!("^(?:<[A-Za-z][A-Za-z0-9\\-]*{attribute}*\\s*/?>|</[A-Za-z][A-Za-z0-9\\-]*\\s*>)\\s*$");
        let raw = "script|pre|style|textarea";
        [
            (format!("(?i)^<(?:{raw})(?:\\s|>|$)"), Some(format!("(?i)</(?:{raw})>")), true),
            ("^<!--".to_owned(), Some("-->".to_owned()), true),
            ("^<\\?".to_owned(), Some("\\?>".to_owned()), true),
            ("^<![A-Z]".to_owned(), Some(">".to_owned()), true),
            ("^<!\\[CDATA\\[".to_owned(), Some("\\]\\]>".to_owned()), true),
            (format!("(?i)^</?(?:{BLOCK_TAGS})(?:\\s|/?>|$)"), None, true),
            (tag, None, false),
        ]
        .into_iter()
        .map(|(open, close, ends_paragraph)| {
            let compiled = |pattern: String| Regex::new(&pattern).expect("a fixed pattern compiles");
            Html { open: compiled(open), close: close.map(compiled), ends_paragraph }
        })
        .collect()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn code(text: &str) -> Vec<&str> {
        let code = Code::of(text).unwrap();
        assert_eq!(code.unsure, [], "{text:?}");
        code.spans.iter().map(|(start, end)| &text[*start..*end]).collect()
    }

    /// A tag that is shown as code would be reported, or one after a code block would be lost.
    #[test]
    fn code_is_found_where_commonmark_finds_it() {
        assert_eq!(code("a\n\n```\nb\n```\nc `d` e"), ["```\nb\n```\n", "`d`"]);
        assert_eq!(code("a\n    b\n\n    c\n\n\n    d\n\ne"), ["    c\n\n\n    d\n"]);
        assert_eq!(code("- a\n\n    b\n\n      c\n- ``d ` e``"), ["      c\n", "``d ` e``"]);
        assert_eq!(code("- a\n\n  ~~~\n  b\nc"), ["  ~~~\n  b\n"]);
        assert_eq!(code("> ```\n> a\nb `c`"), ["> ```\n> a\n", "`c`"]);
        assert_eq!(code("<!-- a -->`b`\n\n<div>\n`c`\n\n`d`"), ["`d`"]);
        assert_eq!(code("a <!-- ` --> `b` \\`c`"), ["`b`"]);
        assert_eq!(code("`a\n\nb`\tc"), [""; 0]);
    }

    /// Where a link or a tag may hold the backtick, a guess could report a tag in code.
    #[test]
    fn a_place_that_cannot_be_settled_is_said() {
        for text in ["<a b=\"`\"> `c`", "[a](b`c) `d`", "[a](b \"`) \") `d`", "a <!-- b -- ` --> `c`"] {
            assert!(!Code::of(text).unwrap().unsure.is_empty(), "{text}");
        }
        assert_eq!(Code::of("[a]: b\n\n`c`"), Err(Reason::PageUnported));
    }

    #[test]
    fn a_comment_swallows_the_openers_in_it() {
        let found = |text: &str| comments(text).unwrap().iter().map(|(a, b)| text[*a..*b].to_owned()).collect::<Vec<_>>();
        assert_eq!(found("<!-- a <!-- b --> c --> \\<!-- d --> <!--> e --> <!-- f"), ["<!-- a <!-- b -->", "<!--> e -->", "<!-- f"]);
        assert_eq!(found("`<!-- a -->` <!-- b -->"), ["<!-- b -->"]);
    }
}
