//! Where each node of the registry of projects stands in its text, as PyYAML's composer marks it.
//!
//! The engine's own readers of YAML give values without their places. This one reads only the forms that a person writes in
//! this page: block mappings and lists, plain and quoted scalars on one line, lists and mappings in brackets, comments and
//! empty lines. It refuses every other form. `registry::read` then compares what it found with what libyaml reads in the same
//! text, so a form that the two read apart is refused too.

use std::ops::Range;

use crate::derive::unicode::{class, Class};
use crate::note::{back, require};
use crate::protocol::Reason::PageUnported;
use crate::save::Refusal;

/// PyYAML looks this far ahead for the colon of a key.
const MAX_KEY: usize = 1000;
/// Far below the depth at which Python stops.
const MAX_DEPTH: usize = 32;
/// The characters that begin something else than a plain scalar.
const INDICATORS: &[u8] = b"?:,[]{}#&*!|>'\"%@`";

pub struct Node {
    /// The first byte of the node and the one after its last. The end of a block list or mapping is not kept: PyYAML's is
    /// behind the comments that follow it (`leaf_end`).
    pub at: Range<usize>,
    pub kind: Kind,
}

pub enum Kind {
    Scalar { text: String, is_plain: bool },
    List { items: Vec<Node>, is_flow: bool },
    Map { pairs: Vec<(Node, Node)>, is_flow: bool },
}

impl Node {
    pub fn text(&self) -> Option<&str> {
        match &self.kind {
            Kind::Scalar { text, .. } => Some(text),
            _ => None,
        }
    }

    /// The pair whose key has this text (`_pairs`). No mapping has two of them.
    pub fn pair(&self, name: &str) -> Option<&(Node, Node)> {
        match &self.kind {
            Kind::Map { pairs, .. } => pairs.iter().find(|(key, _)| key.text() == Some(name)),
            _ => None,
        }
    }

    /// `_leaf_end`: the end of the last scalar in the node. None beside an empty list or mapping, for which Python fails.
    pub fn leaf_end(&self) -> Option<usize> {
        let last = |ends: Vec<Option<usize>>| ends.into_iter().collect::<Option<Vec<_>>>()?.into_iter().max();
        match &self.kind {
            Kind::Scalar { .. } => Some(self.at.end),
            Kind::List { items, .. } => last(items.iter().map(Node::leaf_end).collect()),
            Kind::Map { pairs, .. } => {
                last(pairs.iter().flat_map(|(key, value)| [key.leaf_end(), value.leaf_end()]).collect())
            }
        }
    }
}

/// The mapping that is the whole text.
pub fn compose(text: &str) -> Result<Node, Refusal> {
    require(text.chars().all(is_read), PageUnported)?;
    require(!text.replace("\r\n", "\n").contains('\r'), PageUnported)?;
    let mut lines = Vec::new();
    let mut start = 0;
    for line in text.split_inclusive('\n') {
        let end = start + line.trim_end_matches(['\n', '\r']).len();
        let first = start + line.bytes().take_while(|b| *b == b' ').count();
        // A mark of a document counts at the start of any line.
        require(!line.starts_with("---") && !line.starts_with("..."), PageUnported)?;
        if first < end && text.as_bytes()[first] != b'#' {
            lines.push(Line { first, column: first - start, end });
        }
        start += line.len();
    }
    let mut reader = Reader { text, lines, line: 0 };
    let root = reader.mapping(0, 0)?;
    require(reader.line == reader.lines.len(), PageUnported)?;
    Ok(root)
}

/// Whether the reader takes the character at all. A tab, a control and a line end of another system go back, and so does
/// what PyYAML refuses as not printable.
fn is_read(c: char) -> bool {
    match c {
        '\n' | '\r' | ' '..='~' => true,
        '\0'..='\u{9f}' | '\u{2028}' | '\u{2029}' | '\u{feff}' | '\u{fffe}' | '\u{ffff}' => false,
        c => class(c) != Class::Unassigned,
    }
}

/// A line that is neither empty nor only a comment.
struct Line {
    first: usize,
    column: usize,
    end: usize,
}

struct Reader<'a> {
    text: &'a str,
    lines: Vec<Line>,
    /// The line that is read next.
    line: usize,
}

impl Reader<'_> {
    fn bytes(&self) -> &[u8] {
        self.text.as_bytes()
    }

    fn byte(&self, at: usize) -> Option<u8> {
        self.bytes().get(at).copied()
    }

    /// Whether a space, a line end or the end of the text stands here.
    fn is_gap(&self, at: usize) -> bool {
        matches!(self.byte(at), None | Some(b' ' | b'\n' | b'\r'))
    }

    /// Whether the line at `at` is an entry of a block list.
    fn is_item(&self, at: usize) -> bool {
        self.byte(at) == Some(b'-') && self.is_gap(at + 1)
    }

    fn mapping(&mut self, column: usize, depth: usize) -> Result<Node, Refusal> {
        require(depth < MAX_DEPTH, PageUnported)?;
        let mut pairs: Vec<(Node, Node)> = Vec::new();
        let start = self.lines.get(self.line).ok_or_else(|| back(PageUnported))?.first;
        while let Some(&Line { first, column: here, end }) = self.lines.get(self.line) {
            if here < column {
                break;
            }
            require(here == column && !self.is_item(first), PageUnported)?;
            let key = self.scalar(first, end, Place::Key)?;
            let colon = key.at.end;
            require(colon - first < MAX_KEY && self.byte(colon) == Some(b':') && self.is_gap(colon + 1), PageUnported)?;
            require(pairs.iter().all(|(other, _)| other.text() != key.text()), PageUnported)?;
            let value = self.value(colon + 1, end, column, true, depth)?;
            pairs.push((key, value));
        }
        let end = pairs.last().map_or(start, |(_, value)| value.at.end);
        Ok(Node { at: start..end, kind: Kind::Map { pairs, is_flow: false } })
    }

    fn list(&mut self, column: usize, depth: usize) -> Result<Node, Refusal> {
        require(depth < MAX_DEPTH, PageUnported)?;
        let start = self.lines[self.line].first;
        let mut items: Vec<Node> = Vec::new();
        while let Some(&Line { first, column: here, end }) = self.lines.get(self.line) {
            // The key after a list that stands no deeper than its own key.
            if here < column || (here == column && !self.is_item(first)) {
                break;
            }
            require(here == column, PageUnported)?;
            items.push(self.value(first + 1, end, column, false, depth)?);
        }
        let end = items.last().map_or(start, |item| item.at.end);
        Ok(Node { at: start..end, kind: Kind::List { items, is_flow: false } })
    }

    /// The value from `at` on, behind a colon or a dash of the current line, which it leaves behind.
    fn value(&mut self, at: usize, end: usize, column: usize, is_of_key: bool, depth: usize) -> Result<Node, Refusal> {
        let start = self.skip_spaces(at);
        if start >= end || (self.byte(start) == Some(b'#') && start > at) {
            self.line += 1;
            let next = self.lines.get(self.line).map(|line| (line.column, self.is_item(line.first)));
            return match next {
                Some((deeper, is_item)) if deeper > column && is_of_key => {
                    if is_item { self.list(deeper, depth + 1) } else { self.mapping(deeper, depth + 1) }
                }
                Some((deeper, _)) if deeper > column => Err(back(PageUnported)),
                Some((same, true)) if same == column && is_of_key => self.list(same, depth + 1),
                // PyYAML puts an empty value right behind the mark before it.
                _ => Ok(Node { at: at..at, kind: Kind::Scalar { text: String::new(), is_plain: true } }),
            };
        }
        let value = match self.byte(start) {
            Some(b'[' | b'{') => self.flow(start, depth + 1)?,
            _ => self.scalar(start, end, Place::Block)?,
        };
        // Brackets may end on a later line. Nothing but a comment follows them there.
        while self.lines.get(self.line).is_some_and(|line| line.end < value.at.end) {
            self.line += 1;
        }
        let end = self.lines.get(self.line).ok_or_else(|| back(PageUnported))?.end;
        let rest = self.skip_spaces(value.at.end);
        require(rest >= end || (rest > value.at.end && self.byte(rest) == Some(b'#')), PageUnported)?;
        self.line += 1;
        // A deeper line would go on with the scalar.
        require(self.lines.get(self.line).is_none_or(|line| line.column <= column), PageUnported)?;
        Ok(value)
    }

    fn skip_spaces(&self, at: usize) -> usize {
        at + self.bytes()[at..].iter().take_while(|b| **b == b' ').count()
    }

    /// The next byte in brackets that is neither space, line end nor comment.
    fn skip_gap(&self, mut at: usize) -> usize {
        loop {
            match self.byte(at) {
                Some(b' ' | b'\n' | b'\r') => at += 1,
                Some(b'#') if at == 0 || self.is_gap(at - 1) => {
                    at += self.bytes()[at..].iter().take_while(|b| **b != b'\n').count();
                }
                _ => return at,
            }
        }
    }

    /// A list or a mapping in brackets.
    fn flow(&self, start: usize, depth: usize) -> Result<Node, Refusal> {
        require(depth < MAX_DEPTH, PageUnported)?;
        let is_list = self.byte(start) == Some(b'[');
        let close = if is_list { b']' } else { b'}' };
        let (mut items, mut pairs) = (Vec::new(), Vec::new());
        let mut at = self.skip_gap(start + 1);
        while self.byte(at) != Some(close) {
            let one = self.element(at, depth)?;
            let end = if is_list {
                items.push(one);
                items.last().map_or(at, |item: &Node| item.at.end)
            } else {
                let value = self.flow_value(&one, &pairs, depth)?;
                let end = value.at.end;
                pairs.push((one, value));
                end
            };
            at = self.skip_gap(end);
            match self.byte(at) {
                Some(b',') => at = self.skip_gap(at + 1),
                held => require(held == Some(close), PageUnported)?,
            }
        }
        let kind = if is_list { Kind::List { items, is_flow: true } } else { Kind::Map { pairs, is_flow: true } };
        Ok(Node { at: start..at + 1, kind })
    }

    /// The value of `key`, which is no key of the pairs before it.
    fn flow_value(&self, key: &Node, before: &[(Node, Node)], depth: usize) -> Result<Node, Refusal> {
        let colon = key.at.end;
        require(key.text().is_some() && colon - key.at.start < MAX_KEY, PageUnported)?;
        require(self.byte(colon) == Some(b':') && self.is_gap(colon + 1), PageUnported)?;
        require(before.iter().all(|(other, _)| other.text() != key.text()), PageUnported)?;
        self.element(self.skip_gap(colon + 1), depth)
    }

    fn element(&self, at: usize, depth: usize) -> Result<Node, Refusal> {
        match self.byte(at) {
            Some(b'[' | b'{') => self.flow(at, depth + 1),
            _ => {
                let rest = &self.bytes()[at..];
                let end = at + rest.iter().take_while(|b| !matches!(**b, b'\n' | b'\r')).count();
                self.scalar(at, end, Place::Flow)
            }
        }
    }

    /// The scalar from `start` on, in a line that ends at `end`.
    fn scalar(&self, start: usize, end: usize, place: Place) -> Result<Node, Refusal> {
        let line = &self.text[start..end];
        let quote = line.chars().next().filter(|c| matches!(c, '\'' | '"'));
        let (length, text) = match quote {
            Some(quote) => quoted(line, quote)?,
            None => {
                let length = plain(line, place)?;
                (length, line[..length].to_owned())
            }
        };
        Ok(Node { at: start..start + length, kind: Kind::Scalar { text, is_plain: quote.is_none() } })
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Place {
    /// A key of a block mapping, which ends before its colon.
    Key,
    Block,
    /// Between brackets, where a comma and a bracket end a plain scalar. A key ends before its colon there too.
    Flow,
}

/// The length of a quoted scalar with its quotes, and its text. One that goes on in the next line is refused, and so is
/// each escape but those of the quote and of the backslash.
fn quoted(line: &str, quote: char) -> Result<(usize, String), Refusal> {
    let mut text = String::new();
    let mut rest = line.char_indices().skip(1).peekable();
    while let Some((at, c)) = rest.next() {
        match (quote, c) {
            ('\'', '\'') if rest.peek().is_some_and(|(_, next)| *next == '\'') => {
                rest.next();
                text.push('\'');
            }
            ('"', '\\') => match rest.next() {
                Some((_, c @ ('"' | '\\'))) => text.push(c),
                _ => break,
            },
            _ if c == quote => return Ok((at + 1, text)),
            _ => text.push(c),
        }
    }
    Err(back(PageUnported))
}

/// The length of a plain scalar, without the spaces behind it.
fn plain(line: &str, place: Place) -> Result<usize, Refusal> {
    let bytes = line.as_bytes();
    let is_gap = |at: usize| bytes.get(at).is_none_or(|b| *b == b' ');
    let is_start = match bytes.first() {
        Some(b'-') => !is_gap(1),
        first => first.is_some_and(|b| !INDICATORS.contains(b) && *b != b' '),
    };
    require(is_start, PageUnported)?;
    let mut length = bytes.len();
    for (at, byte) in bytes.iter().enumerate() {
        let ends = match byte {
            b':' if is_gap(at + 1) => {
                // Such a colon in a value would make it a key.
                require(place != Place::Block, PageUnported)?;
                true
            }
            b'#' => is_gap(at - 1),
            b',' | b']' | b'}' => place == Place::Flow,
            // Python and libyaml do not read these alike.
            b'[' | b'{' | b'?' => {
                require(place != Place::Flow, PageUnported)?;
                false
            }
            b':' if place == Place::Flow => {
                require(!matches!(bytes[at + 1], b',' | b'[' | b']' | b'{' | b'}'), PageUnported)?;
                false
            }
            _ => false,
        };
        if ends {
            length = at;
            break;
        }
    }
    Ok(line[..length].trim_end_matches(' ').len())
}
