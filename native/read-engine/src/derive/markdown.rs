//! CommonMark blocks and the inline spans that derivation reads, as `markdown-it-py` finds them.
//!
//! A port of its block rules and of the inline rules that can start or hide a span. Emphasis, entities and line
//! breaks only advance the position, so they stay plain characters here. Positions are code points.

use std::collections::{HashMap, HashSet};

use super::unicode::{self, is_space};
use super::work;

const MAX_NESTING: usize = 20;

pub type Span = (usize, usize);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    TableOpen,
    TableClose,
    HeadOpen,
    HeadClose,
    BodyOpen,
    BodyClose,
    RowOpen,
    RowClose,
    CellOpen,
    CellClose,
    Inline,
    CodeBlock,
    Fence,
    QuoteOpen,
    QuoteClose,
    Rule,
    ListOpen,
    ListClose,
    ItemOpen,
    ItemClose,
    Definition,
    Html,
    HeadingOpen,
    HeadingClose,
    ParagraphOpen,
    ParagraphClose,
}

#[derive(Clone, Debug)]
pub struct Token {
    pub kind: Kind,
    pub level: usize,
    /// The first line and the line after the last.
    pub map: Option<(usize, usize)>,
    pub content: Vec<char>,
    /// A heading's depth.
    pub depth: usize,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Parent {
    Root,
    Table,
    Quote,
    List,
    Reference,
    Paragraph,
}

#[derive(Clone, Copy)]
enum Rule {
    Table,
    Code,
    Fence,
    Quote,
    Break,
    List,
    Reference,
    Html,
    Heading,
    Underlined,
    Paragraph,
}

const RULES: [Rule; 11] = [
    Rule::Table,
    Rule::Code,
    Rule::Fence,
    Rule::Quote,
    Rule::Break,
    Rule::List,
    Rule::Reference,
    Rule::Html,
    Rule::Heading,
    Rule::Underlined,
    Rule::Paragraph,
];
const END_LIST: [Rule; 3] = [Rule::Fence, Rule::Quote, Rule::Break];
const END_QUOTE: [Rule; 6] = [Rule::Fence, Rule::Quote, Rule::Break, Rule::List, Rule::Html, Rule::Heading];
const END_PARAGRAPH: [Rule; 7] =
    [Rule::Table, Rule::Fence, Rule::Quote, Rule::Break, Rule::List, Rule::Html, Rule::Heading];

fn blank(c: char) -> bool {
    matches!(c, ' ' | '\t')
}

fn strip(text: &[char]) -> &[char] {
    let start = text.iter().position(|&c| !is_space(c)).unwrap_or(text.len());
    let end = text.iter().rposition(|&c| !is_space(c)).map_or(start, |at| at + 1);
    &text[start..end]
}

pub struct Blocks {
    pub tokens: Vec<Token>,
    pub references: References,
}

/// Where each link definition leads, by its normalized label.
pub type References = HashMap<String, Target>;

/// Where a link leads, with its escapes and character references read.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Target {
    pub href: String,
    /// Whether it holds a named character reference that this engine does not know.
    pub is_odd: bool,
}

impl Target {
    /// `normalizeLink` and `validateLink`: an unsafe target leads nowhere.
    fn of(raw: &[char], href: String) -> Target {
        let mut is_odd = false;
        for at in raw.iter().enumerate().filter(|(_, &c)| c == '&').map(|(at, _)| at) {
            let name: String = raw[at + 1..].iter().take(32).take_while(|c| c.is_ascii_alphanumeric()).collect();
            let is_named = name.len() > 1 && name.starts_with(|c: char| c.is_ascii_alphabetic());
            is_odd |= is_named && raw.get(at + 1 + name.len()) == Some(&';') && entity(&name).is_none();
        }
        Target { href, is_odd }
    }
}

/// The block tokens of a text; `tables` adds the table rule, which plain CommonMark lacks.
pub fn blocks(text: &[char], tables: bool) -> Blocks {
    let mut source = Vec::with_capacity(text.len());
    for (at, &c) in text.iter().enumerate() {
        match c {
            '\r' if text.get(at + 1) == Some(&'\n') => {}
            '\r' => source.push('\n'),
            '\0' => source.push('\u{fffd}'),
            c => source.push(c),
        }
    }
    let mut state = Blockstate::new(source, tables);
    if !state.src.is_empty() {
        state.tokenize(0, state.line_max);
    }
    Blocks { tokens: state.tokens, references: state.references }
}

struct Blockstate {
    src: Vec<char>,
    tables: bool,
    tokens: Vec<Token>,
    references: References,
    begin: Vec<usize>,
    end: Vec<usize>,
    shift: Vec<usize>,
    indent: Vec<i64>,
    quoted: Vec<i64>,
    block_indent: i64,
    line: usize,
    line_max: usize,
    list_indent: i64,
    parent: Parent,
    level: usize,
}

impl Blockstate {
    fn new(src: Vec<char>, tables: bool) -> Self {
        let (mut begin, mut end, mut shift, mut indent) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
        let (mut found, mut start, mut spaces, mut offset) = (false, 0, 0, 0i64);
        for (at, &c) in src.iter().enumerate() {
            if !found {
                if blank(c) {
                    spaces += 1;
                    offset += if c == '\t' { 4 - offset % 4 } else { 1 };
                    continue;
                }
                found = true;
            }
            if c == '\n' || at + 1 == src.len() {
                let stop = if c == '\n' { at } else { at + 1 };
                begin.push(start);
                end.push(stop);
                shift.push(spaces);
                indent.push(offset);
                (found, spaces, offset, start) = (false, 0, 0, stop + 1);
            }
        }
        let line_max = begin.len();
        begin.push(src.len());
        end.push(src.len());
        shift.push(0);
        indent.push(0);
        Blockstate {
            quoted: vec![0; begin.len()],
            src,
            tables,
            tokens: Vec::new(),
            references: References::new(),
            begin,
            end,
            shift,
            indent,
            block_indent: 0,
            line: 0,
            line_max,
            list_indent: -1,
            parent: Parent::Root,
            level: 0,
        }
    }

    fn first(&self, line: usize) -> usize {
        self.begin[line] + self.shift[line]
    }

    fn text(&self, line: usize) -> &[char] {
        let first = self.first(line).min(self.end[line]);
        work::add(self.end[line] - first);
        &self.src[first..self.end[line]]
    }

    fn is_empty(&self, line: usize) -> bool {
        self.first(line) >= self.end[line]
    }

    fn is_code(&self, line: usize) -> bool {
        self.indent[line] - self.block_indent >= 4
    }

    fn push(&mut self, kind: Kind, nesting: i32, map: Option<(usize, usize)>) -> usize {
        if nesting < 0 {
            self.level -= 1;
        }
        self.tokens.push(Token { kind, level: self.level, map, content: Vec::new(), depth: 0 });
        if nesting > 0 {
            self.level += 1;
        }
        self.tokens.len() - 1
    }

    fn inline(&mut self, content: Vec<char>, map: (usize, usize)) {
        let at = self.push(Kind::Inline, 0, Some(map));
        self.tokens[at].content = content;
    }

    fn lines(&self, begin: usize, end: usize, indent: i64) -> Vec<char> {
        let mut out = Vec::new();
        for line in begin..end {
            let (start, mut first, mut width) = (self.begin[line], self.begin[line], 0i64);
            let last = if line + 1 < end { self.end[line] + 1 } else { self.end[line] };
            while first < last && width < indent {
                match self.src[first] {
                    '\t' => width += 4 - (width + self.quoted[line]).rem_euclid(4),
                    ' ' => width += 1,
                    _ if first - start < self.shift[line] => width += 1,
                    _ => break,
                }
                first += 1;
            }
            out.extend((indent..width).map(|_| ' '));
            out.extend_from_slice(&self.src[first.min(last)..last]);
        }
        work::add(out.len());
        out
    }

    fn tokenize(&mut self, start: usize, end: usize) {
        let mut line = start;
        while line < end {
            while line < self.line_max && self.is_empty(line) {
                line += 1;
            }
            self.line = line;
            if line >= end || self.indent[line] < self.block_indent {
                break;
            }
            if self.level >= MAX_NESTING {
                self.line = end;
                break;
            }
            for rule in RULES {
                if self.apply(rule, line, end, false) {
                    break;
                }
            }
            line = self.line;
            if line < end && self.is_empty(line) {
                line += 1;
                self.line = line;
            }
        }
    }

    fn ends(&mut self, rules: &[Rule], line: usize, end: usize) -> bool {
        rules.iter().any(|&rule| self.apply(rule, line, end, true))
    }

    fn apply(&mut self, rule: Rule, line: usize, end: usize, silent: bool) -> bool {
        work::add(1);
        match rule {
            Rule::Table => self.tables && self.table(line, end, silent),
            Rule::Code => self.code(line, end),
            Rule::Fence => self.fence(line, end, silent),
            Rule::Quote => self.quote(line, end, silent),
            Rule::Break => self.thematic(line, silent),
            Rule::List => self.list(line, end, silent),
            Rule::Reference => self.reference(line),
            Rule::Html => self.html(line, end, silent),
            Rule::Heading => self.heading(line, silent),
            Rule::Underlined => self.underlined(line, end),
            Rule::Paragraph => self.paragraph(line),
        }
    }

    fn cells(line: &[char]) -> Vec<Vec<char>> {
        let (mut out, mut current, mut escaped, mut last) = (Vec::new(), Vec::new(), false, 0);
        for (at, &c) in line.iter().enumerate() {
            if c == '|' {
                if escaped {
                    current.extend_from_slice(&line[last..at - 1]);
                    last = at;
                } else {
                    current.extend_from_slice(&line[last..at]);
                    out.push(std::mem::take(&mut current));
                    last = at + 1;
                }
            }
            escaped = c == '\\';
        }
        current.extend_from_slice(&line[last..]);
        out.push(current);
        if out.first().is_some_and(Vec::is_empty) {
            out.remove(0);
        }
        if out.last().is_some_and(Vec::is_empty) {
            out.pop();
        }
        out
    }

    fn table(&mut self, start: usize, end: usize, silent: bool) -> bool {
        if start + 2 > end || self.indent[start + 1] < self.block_indent || self.is_code(start + 1) {
            return false;
        }
        let rule = self.text(start + 1);
        let mark = |c: char| matches!(c, '|' | '-' | ':');
        match rule {
            [first, second, rest @ ..] => {
                if !mark(*first)
                    || !(mark(*second) || blank(*second))
                    || (*first == '-' && blank(*second))
                    || !rest.iter().all(|&c| mark(c) || blank(c))
                {
                    return false;
                }
            }
            _ => return false,
        }
        let parts: Vec<&[char]> = rule.split(|&c| c == '|').map(strip).collect();
        let mut columns = 0;
        for (at, part) in parts.iter().enumerate() {
            if part.is_empty() {
                if at == 0 || at + 1 == parts.len() {
                    continue;
                }
                return false;
            }
            let inner = part.strip_prefix(&[':']).unwrap_or(part);
            let inner = inner.strip_suffix(&[':']).unwrap_or(inner);
            if inner.is_empty() || inner.iter().any(|&c| c != '-') {
                return false;
            }
            columns += 1;
        }
        let head = strip(self.text(start)).to_vec();
        if !head.contains(&'|') || self.is_code(start) {
            return false;
        }
        let head = Self::cells(&head);
        if head.is_empty() || head.len() != columns {
            return false;
        }
        if silent {
            return true;
        }
        let parent = std::mem::replace(&mut self.parent, Parent::Table);
        let table = self.push(Kind::TableOpen, 1, None);
        self.push(Kind::HeadOpen, 1, Some((start, start + 1)));
        self.row(&head, columns, start);
        self.push(Kind::HeadClose, -1, None);
        let (mut line, mut body, mut missing) = (start + 2, None, 0);
        while line < end {
            if self.indent[line] < self.block_indent || self.ends(&END_QUOTE, line, end) {
                break;
            }
            let text = strip(self.text(line)).to_vec();
            if text.is_empty() || self.is_code(line) {
                break;
            }
            let cells = Self::cells(&text);
            missing += columns as i64 - cells.len() as i64;
            if missing > 0x10000 {
                break;
            }
            if body.is_none() {
                body = Some(self.push(Kind::BodyOpen, 1, None));
            }
            self.row(&cells, columns, line);
            line += 1;
        }
        if let Some(body) = body {
            self.push(Kind::BodyClose, -1, None);
            self.tokens[body].map = Some((start + 2, line));
        }
        self.push(Kind::TableClose, -1, None);
        self.tokens[table].map = Some((start, line));
        self.parent = parent;
        self.line = line;
        true
    }

    fn row(&mut self, cells: &[Vec<char>], columns: usize, line: usize) {
        self.push(Kind::RowOpen, 1, Some((line, line + 1)));
        for at in 0..columns {
            self.push(Kind::CellOpen, 1, None);
            let content = cells.get(at).map_or(Vec::new(), |cell| strip(cell).to_vec());
            self.inline(content, (line, line + 1));
            self.push(Kind::CellClose, -1, None);
        }
        self.push(Kind::RowClose, -1, None);
    }

    fn code(&mut self, start: usize, end: usize) -> bool {
        if !self.is_code(start) {
            return false;
        }
        let (mut line, mut last) = (start + 1, start + 1);
        while line < end {
            if self.is_empty(line) {
                line += 1;
            } else if self.is_code(line) {
                line += 1;
                last = line;
            } else {
                break;
            }
        }
        self.line = last;
        self.push(Kind::CodeBlock, 0, Some((start, last)));
        true
    }

    fn fence(&mut self, start: usize, end: usize, silent: bool) -> bool {
        let text = self.text(start);
        if self.is_code(start) || text.len() < 3 {
            return false;
        }
        let marker = text[0];
        let length = text.iter().take_while(|&&c| c == marker).count();
        if !matches!(marker, '~' | '`') || length < 3 || (marker == '`' && text[length..].contains(&marker)) {
            return false;
        }
        if silent {
            return true;
        }
        let (mut line, mut closed) = (start, false);
        loop {
            line += 1;
            if line >= end {
                break;
            }
            let first = self.first(line);
            if first < self.end[line] && self.indent[line] < self.block_indent {
                break;
            }
            // Python indexes the source here, so an empty line reads the character after it.
            match self.src.get(first) {
                None => break,
                Some(&c) if c != marker => continue,
                Some(_) => {}
            }
            if self.is_code(line) {
                continue;
            }
            let run = work::over(self.src[first..].iter().take_while(|&&c| c == marker).count());
            if run < length {
                continue;
            }
            let rest = first + run;
            let after = rest + self.src[rest..].iter().take_while(|&&c| blank(c)).count();
            if after < self.end[line] {
                continue;
            }
            closed = true;
            break;
        }
        self.line = line + usize::from(closed);
        self.push(Kind::Fence, 0, Some((start, self.line)));
        true
    }

    /// Read a quote marker at `pos` and rebind the line to the text after it. True when nothing follows.
    fn unquote(&mut self, line: usize, mut pos: usize) -> bool {
        let mut initial = self.indent[line] + 1;
        let mut offset = initial;
        let (mut adjust, mut spaced) = (0, 0);
        match self.src.get(pos) {
            Some(' ') => {
                (pos, initial, offset, spaced) = (pos + 1, initial + 1, offset + 1, 1);
            }
            Some('\t') => {
                spaced = 1;
                if (self.quoted[line] + offset).rem_euclid(4) == 3 {
                    (pos, initial, offset) = (pos + 1, initial + 1, offset + 1);
                } else {
                    adjust = 1;
                }
            }
            _ => {}
        }
        self.begin[line] = pos;
        while pos < self.end[line] {
            match self.src[pos] {
                '\t' => offset += 4 - (offset + self.quoted[line] + adjust).rem_euclid(4),
                ' ' => offset += 1,
                _ => break,
            }
            pos += 1;
        }
        self.quoted[line] = self.indent[line] + 1 + spaced;
        self.indent[line] = offset - initial;
        self.shift[line] = pos - self.begin[line];
        pos >= self.end[line]
    }

    fn quote(&mut self, start: usize, end: usize, silent: bool) -> bool {
        if self.is_code(start) || self.src.get(self.first(start)) != Some(&'>') {
            return false;
        }
        if silent {
            return true;
        }
        let line_max = self.line_max;
        let keep = |state: &Self, line: usize| {
            (state.begin[line], state.shift[line], state.indent[line], state.quoted[line])
        };
        let mut old = vec![keep(self, start)];
        let mut empty = self.unquote(start, self.first(start) + 1);
        let parent = std::mem::replace(&mut self.parent, Parent::Quote);
        let mut line = start + 1;
        while line < end {
            let outdented = self.indent[line] < self.block_indent;
            let pos = self.first(line);
            if pos >= self.end[line] {
                break;
            }
            if self.src[pos] == '>' && !outdented {
                old.push(keep(self, line));
                empty = self.unquote(line, pos + 1);
                line += 1;
                continue;
            }
            if empty {
                break;
            }
            if self.ends(&END_QUOTE, line, end) {
                self.line_max = line;
                if self.block_indent != 0 {
                    old.push(keep(self, line));
                    self.indent[line] -= self.block_indent;
                }
                break;
            }
            old.push(keep(self, line));
            self.indent[line] = -1;
            line += 1;
        }
        let indent = std::mem::replace(&mut self.block_indent, 0);
        let open = self.push(Kind::QuoteOpen, 1, None);
        self.tokenize(start, line);
        self.push(Kind::QuoteClose, -1, None);
        self.line_max = line_max;
        self.parent = parent;
        self.tokens[open].map = Some((start, self.line));
        for (at, (begin, shift, indent, quoted)) in old.into_iter().enumerate() {
            (self.begin[start + at], self.shift[start + at]) = (begin, shift);
            (self.indent[start + at], self.quoted[start + at]) = (indent, quoted);
        }
        self.block_indent = indent;
        true
    }

    fn thematic(&mut self, start: usize, silent: bool) -> bool {
        if self.is_code(start) {
            return false;
        }
        let Some(&marker) = self.src.get(self.first(start)) else { return false };
        let text = self.text(start);
        if !matches!(marker, '*' | '-' | '_')
            || !text.iter().all(|&c| c == marker || blank(c))
            || text.iter().filter(|&&c| c == marker).count() < 3
        {
            return false;
        }
        if !silent {
            self.line = start + 1;
            self.push(Kind::Rule, 0, Some((start, start + 1)));
        }
        true
    }

    /// The position after a bullet marker and the marker.
    fn bullet(&self, line: usize) -> Option<usize> {
        let first = self.first(line);
        let marked = matches!(self.src.get(first), Some('*' | '-' | '+'));
        let after = first + 1;
        (marked && (after >= self.end[line] || blank(self.src[after]))).then_some(after)
    }

    fn ordered(&self, line: usize) -> Option<usize> {
        let text = self.text(line);
        let digits = text.iter().take_while(|c| c.is_ascii_digit()).count();
        let marked = (1..=9).contains(&digits) && matches!(text.get(digits), Some(')' | '.'));
        (marked && text.get(digits + 1).is_none_or(|&c| blank(c))).then(|| self.first(line) + digits + 1)
    }

    fn list(&mut self, start: usize, end: usize, silent: bool) -> bool {
        if self.is_code(start)
            || (self.list_indent >= 0
                && self.indent[start] - self.list_indent >= 4
                && self.indent[start] < self.block_indent)
        {
            return false;
        }
        let ends_paragraph =
            silent && self.parent == Parent::Paragraph && self.indent[start] >= self.block_indent;
        let ordered = self.ordered(start);
        let is_ordered = ordered.is_some();
        let Some(mut after) = ordered.or_else(|| self.bullet(start)) else { return false };
        if ends_paragraph {
            let number = &self.src[self.first(start)..after - 1];
            let is_one = number.last() == Some(&'1') && number[..number.len() - 1].iter().all(|&c| c == '0');
            let blanks = self.src[after..].iter().take_while(|&&c| blank(c)).count();
            if (is_ordered && !is_one) || after + blanks >= self.end[start] {
                return false;
            }
        }
        if silent {
            return true;
        }
        let marker = self.src[after - 1];
        let list = self.push(Kind::ListOpen, 1, None);
        let parent = std::mem::replace(&mut self.parent, Parent::List);
        let (first, mut line) = (start, start);
        while line < end {
            let (mut pos, stop) = (after, self.end[line]);
            let initial = self.indent[line] + (after - self.first(line)) as i64;
            let mut offset = initial;
            while pos < stop {
                match self.src[pos] {
                    '\t' => offset += 4 - (offset + self.quoted[line]).rem_euclid(4),
                    ' ' => offset += 1,
                    _ => break,
                }
                pos += 1;
            }
            let spaces = if pos >= stop || offset - initial > 4 { 1 } else { offset - initial };
            let item = self.push(Kind::ItemOpen, 1, None);
            let old = (self.shift[line], self.indent[line], self.list_indent);
            self.list_indent = std::mem::replace(&mut self.block_indent, initial + spaces);
            self.shift[line] = pos - self.begin[line];
            self.indent[line] = offset;
            if pos >= stop && self.is_empty(line + 1) {
                self.line = (self.line + 2).min(end);
            } else {
                self.tokenize(line, end);
            }
            self.block_indent = self.list_indent;
            (self.shift[line], self.indent[line], self.list_indent) = old;
            self.push(Kind::ItemClose, -1, None);
            self.tokens[item].map = Some((line, self.line));
            line = self.line;
            if line >= end
                || self.indent[line] < self.block_indent
                || self.is_code(line)
                || self.ends(&END_LIST, line, end)
            {
                break;
            }
            match if is_ordered { self.ordered(line) } else { self.bullet(line) } {
                Some(next) if self.src[next - 1] == marker => after = next,
                _ => break,
            }
        }
        self.push(Kind::ListClose, -1, None);
        self.tokens[list].map = Some((first, line));
        self.line = line;
        self.parent = parent;
        true
    }

    fn next_line(&mut self, line: usize) -> Option<Vec<char>> {
        let end = self.line_max;
        if line >= end || self.is_empty(line) {
            return None;
        }
        if !self.is_code(line) && self.indent[line] >= 0 {
            let parent = std::mem::replace(&mut self.parent, Parent::Reference);
            let ends = self.ends(&END_PARAGRAPH, line, end);
            self.parent = parent;
            if ends {
                return None;
            }
        }
        let next = &self.src[self.first(line)..(self.end[line] + 1).min(self.src.len())];
        work::add(next.len());
        Some(next.to_vec())
    }

    fn reference(&mut self, start: usize) -> bool {
        if self.is_code(start) || self.src.get(self.first(start)) != Some(&'[') {
            return false;
        }
        let mut text = self.src[self.first(start)..(self.end[start] + 1).min(self.src.len())].to_vec();
        work::add(text.len());
        let mut line = start + 1;
        macro_rules! more {
            () => {
                match self.next_line(line) {
                    Some(next) => {
                        text.extend(next);
                        line += 1;
                        true
                    }
                    None => false,
                }
            };
        }
        let (mut pos, mut label) = (1, None);
        while pos < text.len() {
            match text[pos] {
                '[' => return false,
                ']' => {
                    label = Some(pos);
                    break;
                }
                '\n' => {
                    more!();
                }
                '\\' => {
                    pos += 1;
                    if text.get(pos) == Some(&'\n') {
                        more!();
                    }
                }
                _ => {}
            }
            pos += 1;
        }
        let Some(label) = label.filter(|&at| text.get(at + 1) == Some(&':')) else { return false };
        macro_rules! skip_blank {
            () => {
                while pos < text.len() {
                    match text[pos] {
                        '\n' => {
                            more!();
                        }
                        c if blank(c) => {}
                        _ => break,
                    }
                    pos += 1;
                }
            };
        }
        pos = label + 2;
        skip_blank!();
        let Some((stop, target)) = destination(&text, pos, text.len()) else { return false };
        if !is_safe(&target.href) {
            return false;
        }
        let (after, after_line) = (stop, line);
        pos = stop;
        skip_blank!();
        let gap = pos != stop;
        let mut title = link_title(&text, pos, text.len(), None);
        while let Title::Open(marker, some) = title {
            let length = text.len();
            if !more!() {
                break;
            }
            pos = length;
            title = link_title(&text, pos, text.len(), Some((marker, some)));
        }
        let mut titled = false;
        match title {
            Title::Closed(end, some) if pos < text.len() && gap => (pos, titled) = (end, some),
            _ => (pos, line) = (after, after_line),
        }
        let blanks = |text: &[char], pos: usize| pos + text[pos.min(text.len())..].iter().take_while(|&&c| blank(c)).count();
        pos = blanks(&text, pos);
        if titled && text.get(pos).is_some_and(|&c| c != '\n') {
            line = after_line;
            pos = blanks(&text, after);
        }
        if text.get(pos).is_some_and(|&c| c != '\n') {
            return false;
        }
        let label = normal_reference(&text[1..label]);
        if label.is_empty() {
            return false;
        }
        self.line = line;
        self.push(Kind::Definition, 0, Some((start, line)));
        self.references.entry(label).or_insert(target);
        true
    }

    fn html(&mut self, start: usize, end: usize, silent: bool) -> bool {
        if self.is_code(start) || self.src.get(self.first(start)) != Some(&'<') {
            return false;
        }
        let Some(kind) = html_kind(self.text(start)) else { return false };
        if silent {
            return kind != HtmlKind::Other;
        }
        let mut line = start + 1;
        if !kind.is_closed_by(self.text(start)) {
            while line < end && self.indent[line] >= self.block_indent {
                let text = self.text(line);
                if kind.is_closed_by(text) {
                    line += usize::from(!text.is_empty());
                    break;
                }
                line += 1;
            }
        }
        self.line = line;
        self.push(Kind::Html, 0, Some((start, line)));
        true
    }

    fn heading(&mut self, start: usize, silent: bool) -> bool {
        let text = self.text(start);
        let depth = text.iter().take_while(|&&c| c == '#').count();
        if self.is_code(start) || !(1..=6).contains(&depth) || text.get(depth).is_some_and(|&c| !blank(c)) {
            return false;
        }
        if silent {
            return true;
        }
        let rest = &text[depth..];
        let rest = &rest[..rest.iter().rposition(|&c| !blank(c)).map_or(0, |at| at + 1)];
        let marks = rest.iter().rev().take_while(|&&c| c == '#').count();
        let cut = rest.len() - marks;
        let content = strip(if cut > 0 && blank(rest[cut - 1]) { &rest[..cut] } else { rest }).to_vec();
        self.line = start + 1;
        let open = self.push(Kind::HeadingOpen, 1, Some((start, start + 1)));
        self.tokens[open].depth = depth;
        self.inline(content, (start, start + 1));
        self.push(Kind::HeadingClose, -1, None);
        true
    }

    fn underlined(&mut self, start: usize, end: usize) -> bool {
        if self.is_code(start) {
            return false;
        }
        let parent = std::mem::replace(&mut self.parent, Parent::Paragraph);
        let (mut line, mut depth) = (start + 1, None);
        while line < end && !self.is_empty(line) {
            if self.indent[line] - self.block_indent <= 3 {
                if self.indent[line] >= self.block_indent {
                    let text = self.text(line);
                    let marker = text[0];
                    let rest = &text[text.iter().take_while(|&&c| c == marker).count()..];
                    if matches!(marker, '-' | '=') && rest.iter().all(|&c| blank(c)) {
                        depth = Some(if marker == '=' { 1 } else { 2 });
                        break;
                    }
                }
                if self.indent[line] >= 0 && self.ends(&END_PARAGRAPH, line, end) {
                    break;
                }
            }
            line += 1;
        }
        let Some(depth) = depth else {
            // The rule leaves the parent changed when it fails; the paragraph rule that follows sets the same one,
            // and gives back what it found.
            return false;
        };
        let content = strip(&self.lines(start, line, self.block_indent)).to_vec();
        self.line = line + 1;
        let open = self.push(Kind::HeadingOpen, 1, Some((start, line + 1)));
        self.tokens[open].depth = depth;
        self.inline(content, (start, line));
        self.push(Kind::HeadingClose, -1, None);
        self.parent = parent;
        true
    }

    fn paragraph(&mut self, start: usize) -> bool {
        let end = self.line_max;
        let parent = std::mem::replace(&mut self.parent, Parent::Paragraph);
        let mut line = start + 1;
        while line < end && !self.is_empty(line) {
            if self.indent[line] - self.block_indent <= 3
                && self.indent[line] >= 0
                && self.ends(&END_PARAGRAPH, line, end)
            {
                break;
            }
            line += 1;
        }
        let content = strip(&self.lines(start, line, self.block_indent)).to_vec();
        self.line = line;
        self.push(Kind::ParagraphOpen, 1, Some((start, line)));
        self.inline(content, (start, line));
        self.push(Kind::ParagraphClose, -1, None);
        self.parent = parent;
        true
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum HtmlKind {
    Raw,
    Comment,
    Processing,
    Declaration,
    Data,
    Block,
    Other,
}

impl HtmlKind {
    fn is_closed_by(self, line: &[char]) -> bool {
        let has = |mark: &str| {
            let mark: Vec<char> = mark.chars().collect();
            line.windows(mark.len()).any(|part| part == mark)
        };
        match self {
            HtmlKind::Raw => (0..line.len()).any(|at| {
                line[at..].starts_with(&['<', '/'])
                    && RAW.iter().any(|name| {
                        word(&line[at + 2..], name) && line.get(at + 2 + name.len()) == Some(&'>')
                    })
            }),
            HtmlKind::Comment => has("-->"),
            HtmlKind::Processing => has("?>"),
            HtmlKind::Declaration => has(">"),
            HtmlKind::Data => has("]]>"),
            HtmlKind::Block | HtmlKind::Other => line.is_empty(),
        }
    }
}

const RAW: [&str; 4] = ["script", "pre", "style", "textarea"];
/// `markdown_it.common.html_blocks.block_names`.
const BLOCK_NAMES: [&str; 62] = [
    "address", "article", "aside", "base", "basefont", "blockquote", "body", "caption", "center", "col",
    "colgroup", "dd", "details", "dialog", "dir", "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer",
    "form", "frame", "frameset", "h1", "h2", "h3", "h4", "h5", "h6", "head", "header", "hr", "html", "iframe",
    "legend", "li", "link", "main", "menu", "menuitem", "nav", "noframes", "ol", "optgroup", "option", "p", "param",
    "search", "section", "summary", "table", "tbody", "td", "tfoot", "th", "thead", "title", "tr", "track", "ul",
];

/// Whether `name` stands here in any case. Python's IGNORECASE also matches three letters outside ASCII.
fn word(text: &[char], name: &str) -> bool {
    name.len() <= text.len()
        && name.chars().zip(text).all(|(want, &c)| match c {
            'İ' | 'ı' => want == 'i',
            'ſ' => want == 's',
            'K' => want == 'k',
            c => c.to_ascii_lowercase() == want,
        })
}

fn html_kind(line: &[char]) -> Option<HtmlKind> {
    let starts = |mark: &str| line.len() >= mark.len() && mark.chars().zip(line).all(|(a, &b)| a == b);
    let ends = |at: usize| line.get(at).is_none_or(|&c| is_space(c) || c == '>');
    if RAW.iter().any(|name| word(&line[1..], name) && ends(1 + name.len())) {
        return Some(HtmlKind::Raw);
    }
    if starts("<!--") {
        return Some(HtmlKind::Comment);
    }
    if starts("<?") {
        return Some(HtmlKind::Processing);
    }
    if starts("<!") && line.get(2).is_some_and(char::is_ascii_uppercase) {
        return Some(HtmlKind::Declaration);
    }
    if starts("<![CDATA[") {
        return Some(HtmlKind::Data);
    }
    let name = 1 + usize::from(line.get(1) == Some(&'/'));
    let closed = |at: usize| ends(at) || line[at..].starts_with(&['/', '>']);
    if BLOCK_NAMES.iter().any(|block| word(&line[name..], block) && closed(name + block.len())) {
        return Some(HtmlKind::Block);
    }
    let end = Tags::default().open(line, 0).or_else(|| close_tag(line))?;
    line[end..].iter().all(|&c| is_space(c)).then_some(HtmlKind::Other)
}

fn spaces(text: &[char], at: usize) -> usize {
    at + work::over(text[at.min(text.len())..].iter().take_while(|&&c| is_space(c)).count())
}

fn tag_name(text: &[char], at: usize) -> Option<usize> {
    text.get(at)?.is_ascii_alphabetic().then(|| {
        at + text[at..].iter().take_while(|c| c.is_ascii_alphanumeric() || **c == '-').count()
    })
}

fn close_tag(text: &[char]) -> Option<usize> {
    if text.get(1) != Some(&'/') {
        return None;
    }
    let end = spaces(text, tag_name(text, 2)?);
    (text.get(end) == Some(&'>')).then_some(end + 1)
}

/// The searches for a tag's end in one text. A page may open many tags that never close, so what one search has
/// ruled out stays ruled out for the next one.
#[derive(Default)]
struct Tags {
    /// From where on a closing mark no longer occurs.
    absent: HashMap<&'static [char], usize>,
    /// The places after a name or a value where no tag ends.
    attributes: HashSet<usize>,
    /// The places inside a comment from where no closing mark can be reached.
    comments: Vec<bool>,
}

impl Tags {
    fn find(&mut self, text: &[char], from: usize, mark: &'static [char]) -> Option<usize> {
        if self.absent.get(mark).is_some_and(|&absent| from >= absent) {
            return None;
        }
        let found = (from..text.len()).find(|&at| text[at..].starts_with(mark));
        work::add(found.unwrap_or(text.len()).saturating_sub(from));
        if found.is_none() {
            self.absent.insert(mark, from);
        }
        found
    }

    /// The end of the opening tag that starts at `start`.
    fn open(&mut self, text: &[char], start: usize) -> Option<usize> {
        let mut at = tag_name(text, start + 1)?;
        let mut seen = Vec::new();
        let end = loop {
            if self.attributes.contains(&at) {
                break None;
            }
            seen.push(at);
            let next = spaces(text, at);
            let name = |c: &char| c.is_ascii_alphabetic() || matches!(c, '_' | ':');
            if next == at || !text.get(next).is_some_and(name) {
                let end = if text.get(next) == Some(&'/') { next + 1 } else { next };
                break (text.get(end) == Some(&'>')).then_some(end + 1);
            }
            at = next
                + text[next..]
                    .iter()
                    .take_while(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | ':' | '.' | '-'))
                    .count();
            let equals = spaces(text, at);
            if text.get(equals) != Some(&'=') {
                continue;
            }
            let value = spaces(text, equals + 1);
            let end = match text.get(value) {
                Some('"') => self.find(text, value + 1, &['"']).map(|end| end + 1),
                Some('\'') => self.find(text, value + 1, &['\'']).map(|end| end + 1),
                _ => {
                    let plain = |c: &&char| !matches!(c, '"' | '\'' | '=' | '<' | '>' | '`' | '\0'..=' ');
                    let length = text[value.min(text.len())..].iter().take_while(plain).count();
                    (length > 0).then_some(value + length)
                }
            };
            match end {
                Some(end) => at = end,
                None => break None,
            }
        };
        work::add(end.unwrap_or(at) - start);
        if end.is_none() {
            self.attributes.extend(seen);
        }
        end
    }

    /// The end of the inline HTML that starts at `start` (`HTML_TAG_RE`).
    fn html(&mut self, text: &[char], start: usize) -> Option<usize> {
        let rest = &text[start..];
        if let Some(end) = self.open(text, start).or_else(|| close_tag(rest).map(|end| start + end)) {
            return Some(end);
        }
        let starts = |mark: &str| rest.len() >= mark.len() && mark.chars().zip(rest).all(|(a, &b)| a == b);
        if starts("<!-->") {
            return Some(start + 5);
        }
        if starts("<!--->") {
            return Some(start + 6);
        }
        if starts("<!--") {
            // `(?:[^-]|-[^-]|--[^>])*-->`: the pairs are read from the left, so `--` may take a third character that
            // starts the real closing mark.
            return self.comment(text, start + 4);
        }
        if starts("<?") {
            return self.find(text, start + 2, &['?', '>']).map(|at| at + 2);
        }
        if starts("<!") && rest.get(2).is_some_and(char::is_ascii_alphabetic) {
            return self.find(text, start + 3, &['>']).map(|at| at + 1);
        }
        if starts("<![CDATA[") {
            return self.find(text, start + 9, &[']', ']', '>']).map(|at| at + 3);
        }
        None
    }

    /// The greedy end of a comment whose text starts at `start`: every split into the pattern's pieces, longest first.
    fn comment(&mut self, text: &[char], start: usize) -> Option<usize> {
        fn step(text: &[char], at: usize, piece: usize) -> Option<usize> {
            let c = |offset: usize| text.get(at + offset).copied();
            match piece {
                0 => (c(0)? != '-').then_some(at + 1),
                1 => (c(0)? == '-' && c(1)? != '-').then_some(at + 2),
                _ => (c(0)? == '-' && c(1)? == '-' && c(2)? != '>').then_some(at + 3),
            }
        }
        self.comments.resize(text.len() + 1, false);
        let mut stack = vec![(start, 0usize)];
        while let Some(&(at, piece)) = stack.last() {
            if piece < 3 {
                if let Some(top) = stack.last_mut() {
                    top.1 += 1;
                }
                if let Some(next) = step(text, at, piece).filter(|&next| !self.comments[next]) {
                    stack.push((next, 0));
                }
                continue;
            }
            work::add(1);
            if text[at..].starts_with(&['-', '-', '>']) {
                return Some(at + 3);
            }
            self.comments[at] = true;
            stack.pop();
        }
        None
    }
}

/// The escaped and entity-coded characters of a link target, as far as its scheme depends on them.
fn unescaped(text: &[char]) -> String {
    let mut out = String::new();
    let mut at = 0;
    while at < text.len() {
        let c = text[at];
        if c == '\\' && text.get(at + 1).is_some_and(char::is_ascii_punctuation) {
            out.push(text[at + 1]);
            at += 2;
            continue;
        }
        if c == '&' {
            if let Some(length) = text[at..].iter().take(34).position(|&c| c == ';') {
                let name: String = text[at + 1..at + length].iter().collect();
                if let Some(value) = entity(&name) {
                    out.push(value);
                    at += length + 1;
                    continue;
                }
            }
        }
        out.push(c);
        at += 1;
    }
    out
}

/// A character reference that can stand in a scheme. Any other named one gives a character outside ASCII or a
/// mark that no scheme holds, so it stays as written.
fn entity(name: &str) -> Option<char> {
    if let Some(number) = name.strip_prefix('#') {
        let code = match number.strip_prefix(['x', 'X']) {
            Some(hex) if (1..=8).contains(&hex.len()) => u32::from_str_radix(hex, 16).ok()?,
            None if (1..=8).contains(&number.len()) && number.bytes().all(|b| b.is_ascii_digit()) => {
                number.parse().ok()?
            }
            _ => return None,
        };
        // A code that `isValidEntityCode` refuses stays as written.
        return char::from_u32(code).filter(|&c| !c.is_control() || matches!(c, '\t' | '\n' | '\x0c' | '\r'));
    }
    match name {
        "colon" => Some(':'),
        "Tab" => Some('\t'),
        "NewLine" => Some('\n'),
        "nbsp" | "NonBreakingSpace" => Some('\u{a0}'),
        "sol" => Some('/'),
        "semi" => Some(';'),
        "amp" | "AMP" => Some('&'),
        "quot" | "QUOT" => Some('"'),
        "apos" => Some('\''),
        "lt" | "LT" => Some('<'),
        "gt" | "GT" => Some('>'),
        _ => None,
    }
}

/// `validateLink` of a target: no scheme that runs or reads.
fn is_safe(href: &str) -> bool {
    let href = unicode::strip(href).to_ascii_lowercase();
    if let Some(data) = href.strip_prefix("data:") {
        return ["gif", "png", "jpeg", "webp"]
            .iter()
            .any(|kind| data.strip_prefix("image/").and_then(|rest| rest.strip_prefix(kind)).is_some_and(|rest| rest.starts_with(';')));
    }
    !["vbscript:", "javascript:", "file:"].iter().any(|scheme| href.starts_with(scheme))
}

/// `parseLinkDestination`: the end and the target.
fn destination(text: &[char], start: usize, max: usize) -> Option<(usize, Target)> {
    let target = |raw: &[char]| Target::of(raw, unescaped(raw));
    let mut pos = start;
    if text.get(pos) == Some(&'<') {
        pos += 1;
        while pos < max {
            match text[pos] {
                '\n' | '<' => return None,
                '>' => return Some((pos + 1, target(&text[start + 1..pos]))),
                '\\' if pos + 1 < max => pos += 2,
                _ => pos += 1,
            }
        }
        return None;
    }
    let mut level = 0;
    while pos < max {
        match text[pos] {
            '\0'..=' ' | '\x7f' => break,
            '\\' if pos + 1 < max => {
                if text[pos + 1] == ' ' {
                    break;
                }
                pos += 2;
                continue;
            }
            '(' => {
                level += 1;
                if level > 32 {
                    return None;
                }
            }
            ')' => {
                if level == 0 {
                    break;
                }
                level -= 1;
            }
            _ => {}
        }
        pos += 1;
    }
    work::add(pos - start);
    (start != pos && level == 0).then(|| (pos, target(&text[start..pos.min(text.len())])))
}

enum Title {
    None,
    /// The end, and whether the title has any text.
    Closed(usize, bool),
    /// The closing mark that is still wanted, and whether there is text so far.
    Open(char, bool),
}

fn link_title(text: &[char], start: usize, max: usize, open: Option<(char, bool)>) -> Title {
    let mut pos = start;
    let (marker, mut some) = match open {
        Some(open) => open,
        None => {
            if pos >= max {
                return Title::None;
            }
            pos += 1;
            match text[start] {
                '"' => ('"', false),
                '\'' => ('\'', false),
                '(' => (')', false),
                _ => return Title::None,
            }
        }
    };
    let first = pos;
    while pos < max {
        work::add(1);
        match text[pos] {
            c if c == marker => return Title::Closed(pos + 1, some || pos > first),
            '(' if marker == ')' => return Title::None,
            '\\' if pos + 1 < max => pos += 1,
            _ => {}
        }
        pos += 1;
    }
    some |= pos > first;
    Title::Open(marker, some)
}

/// `normalizeReference`: one spelling of a label in any case.
fn normal_reference(label: &[char]) -> String {
    let label: String = label.iter().collect();
    let label = unicode::split_space(&label).collect::<Vec<_>>().join(" ");
    unicode::lower(&label).to_uppercase()
}

/// What a scan of inline text records. A span is in the coordinates of the scanned text, with the images that
/// enclose it already added.
#[derive(Default)]
pub struct Inline {
    pub code: Vec<Span>,
    pub links: Vec<Span>,
    pub tags: Vec<Span>,
    /// Where the links lead; an image is none.
    pub targets: Vec<Target>,
}

/// Scan one inline text. `all` also records links, images, autolinks and HTML, not only code.
pub fn inline(text: &[char], references: &References, all: bool) -> Inline {
    let mut found = Inline::default();
    scan(text, 0, references, all, &mut found);
    found
}

fn scan(text: &[char], base: usize, references: &References, all: bool, found: &mut Inline) {
    work::add(text.len());
    let has = |mark: char| text.contains(&mark);
    let candidate = has('[') && (!references.is_empty() || text.windows(2).any(|pair| pair == [']', '(']));
    if !(has('`') || (all && (has('<') || candidate))) {
        return;
    }
    let mut state = Inlinestate {
        src: text,
        base,
        references,
        all,
        pos: 0,
        max: text.len(),
        level: 0,
        cache: HashMap::new(),
        backticks: HashMap::new(),
        scanned: false,
        closers: Tags::default(),
        labels: HashMap::new(),
        linked: HashSet::new(),
    };
    state.tokenize(found);
}

struct Inlinestate<'a> {
    src: &'a [char],
    base: usize,
    references: &'a References,
    all: bool,
    pos: usize,
    max: usize,
    level: usize,
    cache: HashMap<usize, usize>,
    backticks: HashMap<usize, usize>,
    scanned: bool,
    closers: Tags,
    /// Where the label of each bracket ends, None where nothing closes it.
    labels: HashMap<usize, Option<usize>>,
    /// The brackets with a link before the end of their label, which are no links themselves.
    linked: HashSet<usize>,
}

impl Inlinestate<'_> {
    fn tokenize(&mut self, found: &mut Inline) {
        let end = self.max;
        while self.pos < end {
            if !(self.level < MAX_NESTING && self.step(Some(found))) {
                self.pos += 1;
            }
        }
    }

    fn skip(&mut self) {
        work::add(1);
        let pos = self.pos;
        if let Some(&next) = self.cache.get(&pos) {
            self.pos = next;
            return;
        }
        let mut ok = false;
        if self.level < MAX_NESTING {
            self.level += 1;
            ok = self.step(None);
            self.level -= 1;
        } else {
            self.pos = self.max;
        }
        if !ok {
            self.pos += 1;
        }
        self.cache.insert(pos, self.pos);
    }

    /// Apply the rule for the character here; false when none matches.
    fn step(&mut self, found: Option<&mut Inline>) -> bool {
        work::add(1);
        match self.src[self.pos] {
            '\n' => {
                self.pos += 1;
                self.pos += self.src[self.pos..self.max].iter().take_while(|&&c| blank(c)).count();
                true
            }
            '\\' => self.escape(),
            '`' => self.code(found),
            '[' => self.link(found),
            '!' => self.image(found),
            '<' => self.angle(found),
            _ => false,
        }
    }

    fn escape(&mut self) -> bool {
        let at = self.pos + 1;
        if at >= self.max {
            return false;
        }
        self.pos = at + 1;
        if self.src[at] == '\n' {
            self.pos += self.src[self.pos..self.max].iter().take_while(|&&c| blank(c)).count();
        }
        true
    }

    fn code(&mut self, found: Option<&mut Inline>) -> bool {
        let start = self.pos;
        let run = |at: usize| self.src[at..self.max].iter().take_while(|&&c| c == '`').count();
        let length = run(start);
        if self.scanned && self.backticks.get(&length).copied().unwrap_or(0) <= start {
            self.pos += length;
            return true;
        }
        let mut end = start + length;
        // The search for a closing run reads the whole text, also past the part that is being parsed.
        while let Some(at) = self.src[end.min(self.src.len())..].iter().position(|&c| c == '`') {
            let open = end + at;
            work::add(at + 1);
            end = open + 1;
            while end < self.max && self.src[end] == '`' {
                end += 1;
            }
            if end - open == length {
                self.pos = end;
                if let Some(found) = found {
                    found.code.push((self.base + start, self.base + end));
                }
                return true;
            }
            self.backticks.insert(end - open, open);
        }
        self.scanned = true;
        self.pos += length;
        true
    }

    /// `parseLinkLabel`: where the label that opens at `start` ends.
    ///
    /// The walk steps from each place to the one that `skip` keeps for it, so a walk from a bracket inside takes the
    /// same steps. One walk therefore answers for every bracket that it passes.
    fn label(&mut self, start: usize, no_links_inside: bool) -> Option<usize> {
        if no_links_inside && self.linked.contains(&start) {
            return None;
        }
        if let Some(&end) = self.labels.get(&start) {
            return end.filter(|&end| end < self.max);
        }
        let old = self.pos;
        self.pos = start + 1;
        // The open brackets, and how many of them, from the first on, have a link inside.
        let (mut open, mut linked) = (vec![start], 0);
        while self.pos < self.max {
            work::add(1);
            let marker = self.src[self.pos];
            if marker == ']' {
                if let Some(bracket) = open.pop() {
                    self.labels.insert(bracket, Some(self.pos));
                    if open.len() < linked {
                        self.linked.insert(bracket);
                        linked = open.len();
                    }
                }
                if open.is_empty() {
                    break;
                }
            }
            let before = self.pos;
            self.skip();
            if marker == '[' {
                if before + 1 == self.pos {
                    open.push(before);
                } else if no_links_inside {
                    self.linked.extend(open);
                    self.pos = old;
                    return None;
                } else {
                    linked = open.len();
                }
            }
        }
        self.pos = old;
        self.labels.extend(open.into_iter().map(|bracket| (bracket, None)));
        self.labels[&start]
    }

    fn gap(&self, at: usize) -> usize {
        at + work::over(self.src[at.min(self.max)..self.max].iter().take_while(|&&c| blank(c) || c == '\n').count())
    }

    /// The end of `(target "title")` after a label, from its opening parenthesis. `Err` where the whole rule fails.
    fn target(&self, open: usize, image: bool) -> Result<Option<(usize, Option<Target>)>, ()> {
        let mut pos = self.gap(open + 1);
        if pos >= self.max {
            return Err(());
        }
        let found = destination(self.src, pos, self.max);
        let is_found = found.is_some();
        let target = found.filter(|(_, target)| is_safe(&target.href)).map(|(end, target)| {
            pos = end;
            target
        });
        if is_found || image {
            let start = pos;
            pos = self.gap(pos);
            if let Title::Closed(end, _) = link_title(self.src, pos, self.max, None) {
                if pos < self.max && start != pos {
                    pos = self.gap(end);
                }
            }
        }
        Ok((pos < self.max && self.src[pos] == ')').then_some((pos + 1, target)))
    }

    /// The end of a link by reference, whose label ends at `label_end`.
    fn by_reference(&mut self, label: (usize, usize), after: usize) -> Option<(usize, Option<Target>)> {
        if self.references.is_empty() {
            return None;
        }
        let (mut end, mut name) = (label.1 + 1, label);
        // `after` is past the text that failed to be a target, where Python goes on looking for `[`.
        if after < self.max && self.src[after] == '[' {
            if let Some(stop) = self.label(after, false) {
                end = stop + 1;
                if stop > after + 1 {
                    name = (after + 1, stop);
                }
            }
        }
        // No definition has a label with a bracket in it that no backslash stands before.
        let mut at = name.0;
        while at < name.1 {
            match self.src[at] {
                '[' => return None,
                '\\' => at += 2,
                _ => at += 1,
            }
        }
        work::add(name.1 - name.0);
        let name = normal_reference(&self.src[name.0..name.1]);
        self.references.get(&name).map(|target| (end, Some(target.clone())))
    }

    fn link(&mut self, found: Option<&mut Inline>) -> bool {
        let (start, max) = (self.pos, self.max);
        let Some(label_end) = self.label(start, true) else { return false };
        let after = label_end + 1;
        let mut end = None;
        let mut look = after;
        if after < max && self.src[after] == '(' {
            match self.target(after, false) {
                Err(()) => return false,
                Ok(Some(stop)) => end = Some(stop),
                Ok(None) => look = self.failed_target(after) + 1,
            }
        }
        let Some((end, target)) = end.or_else(|| self.by_reference((start + 1, label_end), look)) else { return false };
        if let Some(found) = found {
            (self.pos, self.max) = (start + 1, label_end);
            self.level += 1;
            self.tokenize(found);
            self.level -= 1;
            if self.all {
                found.links.push((self.base + start, self.base + end));
                found.targets.extend(target);
            }
        }
        (self.pos, self.max) = (end, max);
        true
    }

    /// Where Python's position stands when a link target does not close.
    fn failed_target(&self, open: usize) -> usize {
        let mut pos = self.gap(open + 1);
        if let Some((end, target)) = destination(self.src, pos, self.max) {
            if is_safe(&target.href) {
                pos = end;
            }
            let start = pos;
            pos = self.gap(pos);
            if let Title::Closed(end, _) = link_title(self.src, pos, self.max, None) {
                if pos < self.max && start != pos {
                    pos = self.gap(end);
                }
            }
        }
        pos
    }

    fn image(&mut self, found: Option<&mut Inline>) -> bool {
        let (start, max) = (self.pos, self.max);
        if start + 1 < max && self.src[start + 1] != '[' {
            return false;
        }
        let Some(label_end) = self.label(start + 1, false) else { return false };
        let after = label_end + 1;
        let end = if after < max && self.src[after] == '(' {
            self.target(after, true).ok().flatten()
        } else {
            self.by_reference((start + 2, label_end), after)
        };
        let Some((end, _)) = end else { return false };
        if let Some(found) = found {
            scan(&self.src[start + 2..label_end], self.base + start + 2, self.references, self.all, found);
            if self.all {
                found.links.push((self.base + start, self.base + end));
            }
        }
        (self.pos, self.max) = (end, max);
        true
    }

    fn angle(&mut self, found: Option<&mut Inline>) -> bool {
        let start = self.pos;
        let inside = self.src[start + 1..self.max].iter().position(|&c| matches!(c, '<' | '>'));
        work::add(inside.unwrap_or(self.max - start));
        if let Some(length) = inside.filter(|&length| self.src[start + 1 + length] == '>') {
            if is_address(&self.src[start + 1..start + 1 + length]) {
                self.pos = start + length + 2;
                if let Some(found) = found.filter(|_| self.all) {
                    found.links.push((self.base + start, self.base + self.pos));
                }
                return true;
            }
        }
        if start + 2 >= self.max || !matches!(self.src[start + 1], '!' | '?' | '/' | 'a'..='z' | 'A'..='Z') {
            return false;
        }
        // The pattern reads the whole text, also past the part that is being parsed.
        let Some(end) = self.closers.html(self.src, start) else { return false };
        self.pos = end;
        if let Some(found) = found.filter(|_| self.all) {
            found.tags.push((self.base + start, self.base + self.pos));
        }
        true
    }
}

/// The text between `<` and `>` of an autolink: a safe address with a scheme, or an e-mail address.
fn is_address(url: &[char]) -> bool {
    let scheme = url.iter().take_while(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '.' | '-')).count();
    if (2..=32).contains(&scheme) && url[0].is_ascii_alphabetic() && url.get(scheme) == Some(&':') {
        let rest = &url[scheme + 1..];
        // `$` also matches before a final newline, which the class itself refuses.
        let rest = rest.strip_suffix(&['\n']).unwrap_or(rest);
        if !rest.iter().any(|&c| c <= ' ' || matches!(c, '<' | '>')) {
            return is_safe(&url.iter().collect::<String>());
        }
    }
    let url = url.strip_suffix(&['\n']).unwrap_or(url);
    let Some(at) = url.iter().position(|&c| c == '@') else { return false };
    let name = |c: &char| {
        c.is_ascii_alphanumeric()
            || matches!(c, '.' | '!' | '#' | '$' | '%' | '&' | '\'' | '*' | '+' | '/' | '=' | '?' | '^' | '_' | '`')
            || matches!(c, '{' | '|' | '}' | '~' | '-')
    };
    let label = |part: &[char]| {
        (1..=63).contains(&part.len())
            && part.iter().all(|c| c.is_ascii_alphanumeric() || *c == '-')
            && part[0] != '-'
            && part[part.len() - 1] != '-'
    };
    at > 0 && url[..at].iter().all(name) && url[at + 1..].split(|&c| c == '.').all(label)
}
