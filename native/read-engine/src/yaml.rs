//! The part of YAML that the engine reads exactly as Python does. Python loads a page's frontmatter
//! with PyYAML's safe loader (`vault.yaml_safe_load`, vault.py:9227): libyaml parses, and PyYAML's
//! YAML 1.1 resolvers and SafeConstructor type each plain scalar. This module ports those resolvers and
//! constructors (yaml/resolver.py, yaml/constructor.py) for a block-structured subset, and answers
//! `Outside` for anything past it: tabs, flow collections over several lines, tags, merges, directives,
//! duplicate keys, and the block-scalar forms it does not port. The engine then refuses the page; it
//! never guesses what PyYAML would have built.

use std::collections::{HashMap, HashSet};

use crate::json::J;

/// One loaded value. `Time` is a YAML timestamp or date, kept apart from a string because Python
/// holds it as a `datetime` or `date`: a title or an identity that is one is not a string.
#[derive(Clone, Debug, PartialEq)]
pub enum Y {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(String),
    Time(String),
    Seq(Vec<Y>),
    Map(Vec<(String, Y)>),
}

impl Y {
    pub fn get(&self, key: &str) -> Option<&Y> {
        match self {
            Y::Map(entries) => entries
                .iter()
                .find(|(name, _)| name == key)
                .map(|(_, value)| value),
            _ => None,
        }
    }

    /// The value as the MCP reply writes it (pydantic's JSON mode): a timestamp as its ISO text.
    pub fn to_json(&self) -> J {
        match self {
            Y::Null => J::Null,
            Y::Bool(value) => J::Bool(*value),
            Y::Int(value) => J::Int(*value),
            Y::Float(value) => J::Float(*value),
            Y::Str(value) | Y::Time(value) => J::Str(value.clone()),
            Y::Seq(items) => J::Arr(items.iter().map(Y::to_json).collect()),
            Y::Map(entries) => J::Obj(
                entries
                    .iter()
                    .map(|(key, value)| (key.clone(), value.to_json()))
                    .collect(),
            ),
        }
    }
}

/// `Frontmatter` reads a page's header and refuses anchors and aliases. `Pack` reads a shipped
/// vocabulary pack, which shares lists by anchor (`&page_frontmatter`) and alias.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Frontmatter,
    Pack,
}

/// Why a text is outside the subset. The engine refuses; the message is for tests and logs.
#[derive(Debug, PartialEq, Eq)]
pub struct Outside(pub &'static str);

type Parsed<T> = Result<T, Outside>;

/// The answer of `parse_while` when its caller has no time left.
pub const STOPPED: Outside = Outside("stopped");

#[cfg(test)]
thread_local! {
    static READ: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

/// Count `characters` as read, so that a test sees what a header costs without a clock. Nothing outside a test.
#[inline(always)]
fn read(_characters: usize) {
    #[cfg(test)]
    READ.with(|read| read.set(read.get() + _characters));
}

/// The deepest nesting of collections this port reads. Each level costs the thread stack, whose end stops the whole
/// process. Python reads some deeper texts, so a deeper one is refused, not decided.
const MAX_DEPTH: usize = 64;

/// The depth of a collection inside one at `depth`.
fn below(depth: usize) -> Parsed<usize> {
    if depth < MAX_DEPTH {
        Ok(depth + 1)
    } else {
        Err(Outside("collections nest too deep"))
    }
}

#[derive(Clone, Copy)]
struct Line<'a> {
    indent: usize,
    /// The line after its indentation; empty for a blank line.
    text: &'a str,
}

struct Parser<'a> {
    lines: Vec<Line<'a>>,
    pos: usize,
    mode: Mode,
    /// How many open collections hold the line at `pos`.
    depth: usize,
    anchors: HashMap<String, Y>,
    /// Whether the caller still has time, asked before each entry.
    live: &'a dyn Fn() -> bool,
}

/// What no header may hold here, beside its line feeds: a tab, what ends a line for libyaml, and the characters that
/// libyaml refuses, for which Python says that the page has no header.
fn refused(c: char) -> bool {
    (c.is_control() && c != '\n') || matches!(c, '\u{2028}' | '\u{2029}' | '\u{feff}' | '\u{fffe}' | '\u{ffff}')
}

/// The lines of a header for a reader of single keys, which knows a key by its place at the first column. None where it
/// could miss one: another character ends a line, a tab stands beside a key, or the first line that is neither blank
/// nor a comment is indented, a document mark or a directive, below which each key can be indented, or opens a flow
/// mapping.
pub fn lines(header: &str) -> Option<std::str::Lines<'_>> {
    let mut texts = header.lines().map(|line| (line, line.trim_start_matches(' ')));
    let first = texts.find(|(_, text)| !text.is_empty() && !text.starts_with('#'));
    // A header without any key, as of a page that has none, hides none.
    let sure = first.is_none_or(|(first, _)| !first.starts_with([' ', '-', '.', '%', '{']));
    (sure && !header.contains(refused)).then(|| header.lines())
}

/// Load `text` as one block mapping.
pub fn parse(text: &str, mode: Mode) -> Parsed<Y> {
    parse_while(text, mode, &|| true)
}

/// The same, while `live` holds: the caller's deadline ends the reading between two entries, with `STOPPED`.
pub fn parse_while(text: &str, mode: Mode, live: &dyn Fn() -> bool) -> Parsed<Y> {
    let mut lines = Vec::new();
    for raw in text.split('\n') {
        if raw.contains(refused) {
            return Err(Outside("tab, unusual line end or a character that is no text"));
        }
        if raw.starts_with("---") || raw.starts_with("...") || raw.starts_with('%') {
            return Err(Outside("document marker or directive"));
        }
        let body = raw.trim_start_matches(' ');
        lines.push(Line {
            indent: raw.len() - body.len(),
            text: if body.is_empty() { "" } else { body },
        });
    }
    let mut parser = Parser {
        lines,
        pos: 0,
        mode,
        depth: 0,
        anchors: HashMap::new(),
        live,
    };
    parser.skip();
    match parser.current() {
        Some(line) if line.indent == 0 => {}
        _ => return Err(Outside("no mapping at the first column")),
    }
    let value = parser.block(0)?;
    parser.skip();
    if parser.pos != parser.lines.len() {
        return Err(Outside("text after the mapping"));
    }
    match value {
        Y::Map(_) => Ok(value),
        _ => Err(Outside("not a mapping")),
    }
}

fn is_seq_item(text: &str) -> bool {
    text == "-" || text.starts_with("- ")
}

fn comment_or_empty(rest: &str) -> bool {
    let trimmed = rest.trim_start_matches(' ');
    trimmed.is_empty() || (trimmed.len() < rest.len() && trimmed.starts_with('#'))
}

impl<'a> Parser<'a> {
    fn current(&self) -> Option<Line<'a>> {
        self.lines.get(self.pos).copied()
    }

    /// Step past blank and comment lines, which carry nothing outside a block scalar.
    fn skip(&mut self) {
        while let Some(line) = self.current() {
            if !line.text.is_empty() && !line.text.starts_with('#') {
                break;
            }
            self.pos += 1;
        }
    }

    fn go_on(&self) -> Parsed<()> {
        if (self.live)() { Ok(()) } else { Err(STOPPED) }
    }

    fn block(&mut self, indent: usize) -> Parsed<Y> {
        match self.current() {
            Some(line) if is_seq_item(line.text) => self.seq(indent),
            Some(_) => self.map(indent),
            None => Err(Outside("missing block")),
        }
    }

    fn map(&mut self, indent: usize) -> Parsed<Y> {
        let inside = below(self.depth)?;
        let outer = std::mem::replace(&mut self.depth, inside);
        let mut entries: Vec<(String, Y)> = Vec::new();
        let mut keys = HashSet::new();
        loop {
            self.go_on()?;
            self.skip();
            let Some(line) = self.current() else { break };
            if line.indent < indent {
                break;
            }
            if line.indent > indent || is_seq_item(line.text) {
                return Err(Outside("unexpected indentation"));
            }
            self.pos += 1;
            let (key, rest) = split_key(line.text)?;
            if !keys.insert(key.clone()) {
                // PyYAML keeps the last of two equal keys; a page that repeats one is refused instead.
                return Err(Outside("duplicate key"));
            }
            let value = self.value(indent, rest, true)?;
            entries.push((key, value));
        }
        self.depth = outer;
        Ok(Y::Map(entries))
    }

    fn seq(&mut self, indent: usize) -> Parsed<Y> {
        let inside = below(self.depth)?;
        let outer = std::mem::replace(&mut self.depth, inside);
        let mut items = Vec::new();
        loop {
            self.go_on()?;
            self.skip();
            let Some(line) = self.current() else { break };
            if line.indent != indent || !is_seq_item(line.text) {
                if line.indent > indent {
                    return Err(Outside("unexpected indentation"));
                }
                break;
            }
            let after = &line.text[1..];
            let body = after.trim_start_matches(' ');
            if body.is_empty() || body.starts_with('#') {
                self.pos += 1;
                items.push(self.value(indent, "", false)?);
                continue;
            }
            if body.starts_with('|') || body.starts_with('>') {
                return Err(Outside("block scalar in a sequence"));
            }
            if is_seq_item(body) || opens_map_entry(body)? {
                // A compact nested collection (`- key: value`): its column is where `body` starts.
                let inner = indent + 1 + (after.len() - body.len());
                self.lines[self.pos] = Line {
                    indent: inner,
                    text: body,
                };
                items.push(self.block(inner)?);
            } else {
                self.pos += 1;
                items.push(self.value(indent, body, false)?);
            }
        }
        self.depth = outer;
        Ok(Y::Seq(items))
    }

    /// The value after `key:` or `- `, which starts in `rest` or on the lines below.
    fn value(&mut self, parent: usize, rest: &'a str, in_map: bool) -> Parsed<Y> {
        let rest = rest.trim_start_matches(' ');
        if rest.is_empty() || rest.starts_with('#') {
            self.skip();
            return match self.current() {
                Some(line) if line.indent > parent => self.block(line.indent),
                // A mapping's value may be a sequence at the mapping's own column.
                Some(line) if in_map && line.indent == parent && is_seq_item(line.text) => {
                    self.seq(parent)
                }
                _ => Ok(Y::Null),
            };
        }
        if let Some(anchored) = rest.strip_prefix('&') {
            if self.mode != Mode::Pack {
                return Err(Outside("anchor"));
            }
            let (name, after) = anchored.split_once(' ').unwrap_or((anchored, ""));
            if after.trim_start_matches(' ').starts_with('&') {
                return Err(Outside("two anchors on one value"));
            }
            let value = self.value(parent, after, in_map)?;
            self.anchors.insert(name.to_owned(), value.clone());
            return Ok(value);
        }
        if let Some(alias) = rest.strip_prefix('*') {
            if self.mode != Mode::Pack {
                return Err(Outside("alias"));
            }
            let (name, after) = alias.split_once(' ').unwrap_or((alias, ""));
            if !comment_or_empty(after) && !after.is_empty() {
                return Err(Outside("text after an alias"));
            }
            let value = self.anchors.get(name).cloned().ok_or(Outside("unknown alias"))?;
            return self.end_of_value(parent, value);
        }
        if rest.starts_with('|') || rest.starts_with('>') {
            if !in_map {
                return Err(Outside("block scalar in a sequence"));
            }
            return self.block_scalar(parent, rest);
        }
        let value = if rest.starts_with('[') || rest.starts_with('{') {
            let mut cursor = Cursor { text: rest, at: 0, depth: self.depth };
            let value = cursor.flow()?;
            let after = &rest[cursor.at..];
            if !after.is_empty() && !comment_or_empty(after) {
                return Err(Outside("text after a flow collection"));
            }
            value
        } else if rest.starts_with('\'') || rest.starts_with('"') {
            Y::Str(self.quoted_value(rest)?)
        } else {
            resolve(&self.plain_value(parent, rest)?)?
        };
        self.end_of_value(parent, value)
    }

    /// A quoted scalar, over as many lines as it takes to its closing quote, whatever their indentation.
    fn quoted_value(&mut self, rest: &str) -> Parsed<String> {
        let (text, after) = match quoted(rest) {
            Err(OPEN) => {
                // Only the lines up to the closing quote: a header can hold many such values.
                let quote = rest.chars().next().unwrap_or_default();
                let below = &self.lines[self.pos..];
                let last = below.iter().position(|line| closes(line.text, quote)).ok_or(OPEN)?;
                let lines = below[..=last].iter().map(|line| line.text);
                let joined = std::iter::once(rest).chain(lines).collect::<Vec<_>>().join("\n");
                read(joined.len());
                self.pos += last + 1;
                let (text, after) = quoted(&joined)?;
                (text, after.to_owned())
            }
            found => found.map(|(text, after)| (text, after.to_owned()))?,
        };
        if !after.is_empty() && !comment_or_empty(&after) {
            return Err(Outside("text after a quoted scalar"));
        }
        Ok(text)
    }

    /// A plain scalar and the deeper lines that continue it. A comment ends it.
    fn plain_value(&mut self, parent: usize, rest: &str) -> Parsed<String> {
        let mut text = plain(rest)?.to_owned();
        let mut ended = rest.contains(" #");
        while !ended {
            let blank = self.lines[self.pos..].iter().take_while(|line| line.text.is_empty()).count();
            let next = self.lines.get(self.pos + blank);
            let Some(line) = next.filter(|line| line.indent > parent && !line.text.starts_with('#')) else { break };
            text.push_str(&fold(blank));
            text.push_str(uncommented(line.text)?);
            ended = line.text.contains(" #");
            self.pos += blank + 1;
        }
        Ok(text)
    }

    /// A scalar or flow value ends its line: a deeper line after it would continue it.
    fn end_of_value(&mut self, parent: usize, value: Y) -> Parsed<Y> {
        self.skip();
        match self.current() {
            Some(line) if line.indent > parent => Err(Outside("multi-line scalar")),
            _ => Ok(value),
        }
    }

    /// `|`, `|-`, `>` or `>-` with every content line at one indentation and no blank line.
    fn block_scalar(&mut self, parent: usize, header: &str) -> Parsed<Y> {
        let (indicator, after) = header.split_once(' ').unwrap_or((header, ""));
        if !after.is_empty() && !comment_or_empty(after) {
            return Err(Outside("text after a block scalar header"));
        }
        let (folded, keep_break) = match indicator {
            "|" => (false, true),
            "|-" => (false, false),
            ">" => (true, true),
            ">-" => (true, false),
            _ => return Err(Outside("block scalar header")),
        };
        let mut content: Vec<&str> = Vec::new();
        let mut column = None;
        while let Some(line) = self.current() {
            if line.text.is_empty() {
                return Err(Outside("blank line in a block scalar"));
            }
            if line.indent <= parent {
                break;
            }
            if *column.get_or_insert(line.indent) != line.indent {
                return Err(Outside("uneven block scalar indentation"));
            }
            content.push(line.text);
            self.pos += 1;
        }
        // At the end of the text the last line has no line break, which the clip form would keep.
        if content.is_empty() || self.pos >= self.lines.len() {
            return Err(Outside("empty or final block scalar"));
        }
        let mut text = content.join(if folded { " " } else { "\n" });
        if keep_break {
            text.push('\n');
        }
        Ok(Y::Str(text))
    }
}

/// Whether `text` (a sequence item's body) is a mapping entry: a key and then `:` with a space or the end.
fn opens_map_entry(text: &str) -> Parsed<bool> {
    if text.starts_with('\'') || text.starts_with('"') {
        return match quoted(text) {
            // A key ends on its line.
            Err(OPEN) => Ok(false),
            found => found.map(|(_, after)| after == ":" || after.starts_with(": ")),
        };
    }
    if text.starts_with(['[', '{', '&', '*']) {
        return Ok(false);
    }
    Ok(text.contains(": ") || text.ends_with(':'))
}

const INDICATORS: &[char] = &[
    '-', '?', ':', ',', '[', ']', '{', '}', '#', '&', '*', '!', '|', '>', '\'', '"', '%', '@', '`',
];

/// The colon of a key stands this many characters after the key's first one at most (scanner.c,
/// yaml_simple_key_is_valid). Without one there, the whole text is an error for libyaml.
const MOST_KEY: usize = 1024;

/// `written` is all that stands before a key's colon: its quotes, its escapes and the spaces after it count too.
fn reaches_colon(written: &str) -> Parsed<()> {
    // Most keys are short in bytes, which are never fewer than the characters.
    if written.len() > MOST_KEY && written.chars().count() > MOST_KEY {
        return Err(Outside("key too far from its colon"));
    }
    Ok(())
}

/// A block mapping key and the text after its colon. A key must load as a string.
pub fn split_key(text: &str) -> Parsed<(String, &str)> {
    if text.starts_with('\'') || text.starts_with('"') {
        let (key, after) = quoted(text)?;
        reaches_colon(&text[..text.len() - after.len()])?;
        let rest = after.strip_prefix(':').ok_or(Outside("quoted key without a colon"))?;
        if !rest.is_empty() && !rest.starts_with(' ') {
            return Err(Outside("quoted key without a colon"));
        }
        return Ok((key, rest));
    }
    // At the start of a line libyaml drops the mark or refuses the text, and the older loader keeps it.
    if text.starts_with('\u{feff}') {
        return Err(Outside("byte-order mark before a key"));
    }
    if text.starts_with(INDICATORS) {
        return Err(Outside("key starts with an indicator"));
    }
    let colon = text
        .char_indices()
        .find(|&(at, c)| c == ':' && text[at + 1..].chars().next().is_none_or(|next| next == ' '))
        .map(|(at, _)| at)
        .ok_or(Outside("line is not a mapping entry"))?;
    reaches_colon(&text[..colon])?;
    let key = text[..colon].trim_end_matches(' ');
    if key.is_empty() || key.contains(" #") || key.contains(['[', ']', '{', '}', ',']) {
        return Err(Outside("key shape"));
    }
    match resolve(key)? {
        Y::Str(key) => Ok((key, &text[colon + 1..])),
        _ => Err(Outside("key that does not load as a string")),
    }
}

/// What a flow scalar holds for the break between two of its lines: a line break for each blank line between
/// them, else a space.
fn fold(blank: usize) -> String {
    if blank == 0 { " ".to_owned() } else { "\n".repeat(blank) }
}

/// One line of a plain scalar in block context, without its trailing comment.
fn uncommented(text: &str) -> Parsed<&str> {
    let value = text[..text.find(" #").unwrap_or(text.len())].trim_end_matches(' ');
    if value.contains(": ") || value.ends_with(':') {
        return Err(Outside("plain scalar shape"));
    }
    Ok(value)
}

/// The first line of a plain scalar in block context, without its trailing comment.
fn plain(text: &str) -> Parsed<&str> {
    let value = uncommented(text)?;
    let mut chars = value.chars();
    let first = chars.next().ok_or(Outside("empty plain scalar"))?;
    let second = chars.next();
    let starts_indicator = INDICATORS.contains(&first)
        && !(first == '-' && second.is_some_and(|next| next != ' '));
    if starts_indicator {
        return Err(Outside("plain scalar shape"));
    }
    Ok(value)
}

const OPEN: Outside = Outside("quoted scalar without its closing quote");

/// Whether a quoted scalar that is open at the start of `line` ends on it.
fn closes(line: &str, quote: char) -> bool {
    let mut chars = line.chars().peekable();
    while let Some(c) = chars.next() {
        read(1);
        let pair = if quote == '"' { c == '\\' } else { c == quote && chars.peek() == Some(&quote) };
        if pair {
            chars.next();
        } else if c == quote {
            return true;
        }
    }
    false
}

/// A quoted scalar at the start of `text`, and the text after its closing quote. The lines of a longer one come
/// without their indentation.
fn quoted(text: &str) -> Parsed<(String, &str)> {
    let mut chars = text.char_indices().peekable();
    let (_, quote) = chars.next().ok_or(Outside("empty"))?;
    let mut out = String::new();
    // The length of `out` without the spaces that a line break would drop. An escaped space is none of them.
    let mut written = 0;
    while let Some((at, c)) = chars.next() {
        read(1);
        let blank = |chars: &mut Characters| std::iter::from_fn(|| chars.next_if(|(_, next)| *next == '\n')).count();
        match c {
            ' ' => {
                out.push(c);
                continue;
            }
            '\n' => {
                out.truncate(written);
                out.push_str(&fold(blank(&mut chars)));
            }
            _ if c == quote => {
                if quote == '"' || chars.next_if(|(_, next)| *next == quote).is_none() {
                    return Ok((out, &text[at + 1..]));
                }
                out.push(c);
            }
            // An escaped line break is dropped, with the indentation after it.
            '\\' if quote == '"' && chars.next_if(|(_, next)| *next == '\n').is_some() => {
                out.push_str(&"\n".repeat(blank(&mut chars)));
            }
            '\\' if quote == '"' => out.push(escaped(&mut chars)?),
            _ => out.push(c),
        }
        written = out.len();
    }
    Err(OPEN)
}

type Characters<'a> = std::iter::Peekable<std::str::CharIndices<'a>>;

/// The character that an escape of a double-quoted scalar writes (scanner.c, yaml_parser_scan_flow_scalar).
fn escaped(chars: &mut Characters) -> Parsed<char> {
    let (_, escape) = chars.next().ok_or(OPEN)?;
    let width = match escape {
        '0' => return Ok('\0'),
        'a' => return Ok('\x07'),
        'b' => return Ok('\x08'),
        't' => return Ok('\t'),
        'n' => return Ok('\n'),
        'v' => return Ok('\x0b'),
        'f' => return Ok('\x0c'),
        'r' => return Ok('\r'),
        'e' => return Ok('\x1b'),
        ' ' | '"' | '\\' => return Ok(escape),
        'N' => return Ok('\u{85}'),
        '_' => return Ok('\u{a0}'),
        'L' => return Ok('\u{2028}'),
        'P' => return Ok('\u{2029}'),
        'x' => 2,
        'u' => 4,
        'U' => 8,
        _ => return Err(Outside("escape")),
    };
    let mut code = 0u32;
    for _ in 0..width {
        let (_, digit) = chars.next().ok_or(Outside("short escape"))?;
        code = code * 16 + digit.to_digit(16).ok_or(Outside("escape digit"))?;
    }
    char::from_u32(code).ok_or(Outside("escape outside Unicode"))
}

/// A flow collection on one line: `[a, b]` or `{k: v}`, nested, without trailing commas.
struct Cursor<'a> {
    text: &'a str,
    at: usize,
    /// How many open collections hold the text at `at`.
    depth: usize,
}

impl<'a> Cursor<'a> {
    fn spaces(&mut self) {
        while self.text[self.at..].starts_with(' ') {
            self.at += 1;
        }
    }

    fn peek(&self) -> Option<char> {
        self.text[self.at..].chars().next()
    }

    fn flow(&mut self) -> Parsed<Y> {
        self.spaces();
        match self.peek() {
            Some('[') => {
                self.at += 1;
                let mut items = Vec::new();
                self.items(']', |cursor| {
                    items.push(cursor.flow()?);
                    Ok(())
                })?;
                Ok(Y::Seq(items))
            }
            Some('{') => {
                self.at += 1;
                let mut entries: Vec<(String, Y)> = Vec::new();
                let mut keys = HashSet::new();
                self.items('}', |cursor| {
                    cursor.spaces();
                    let from = cursor.at;
                    let key = match cursor.scalar()? {
                        Y::Str(key) => key,
                        _ => return Err(Outside("key that does not load as a string")),
                    };
                    if !cursor.text[cursor.at..].starts_with(": ") {
                        return Err(Outside("flow entry without a value"));
                    }
                    reaches_colon(&cursor.text[from..cursor.at])?;
                    cursor.at += 1;
                    let value = cursor.flow()?;
                    if !keys.insert(key.clone()) {
                        return Err(Outside("duplicate key"));
                    }
                    entries.push((key, value));
                    Ok(())
                })?;
                Ok(Y::Map(entries))
            }
            Some(_) => self.scalar(),
            None => Err(Outside("flow collection spans lines")),
        }
    }

    fn items(&mut self, close: char, mut item: impl FnMut(&mut Self) -> Parsed<()>) -> Parsed<()> {
        self.spaces();
        if self.peek() == Some(close) {
            self.at += 1;
            return Ok(());
        }
        let inside = below(self.depth)?;
        let outer = std::mem::replace(&mut self.depth, inside);
        loop {
            item(self)?;
            self.spaces();
            match self.peek() {
                Some(',') => {
                    self.at += 1;
                    self.spaces();
                    if self.peek() == Some(close) {
                        return Err(Outside("trailing comma"));
                    }
                }
                Some(c) if c == close => {
                    self.at += 1;
                    self.depth = outer;
                    return Ok(());
                }
                _ => return Err(Outside("flow collection shape")),
            }
        }
    }

    fn scalar(&mut self) -> Parsed<Y> {
        self.spaces();
        let rest = &self.text[self.at..];
        if rest.starts_with(['\'', '"']) {
            let (text, after) = quoted(rest)?;
            self.at = self.text.len() - after.len();
            return Ok(Y::Str(text));
        }
        // A colon or a comment inside a flow scalar reads differently in libyaml; neither is ported, so a
        // scalar ends at either and the caller refuses what follows unless it is a key's `: `.
        let end = rest.find([',', '[', ']', '{', '}', ':', '#']).unwrap_or(rest.len());
        let value = rest[..end].trim_end_matches(' ');
        let mut chars = value.chars();
        let first = chars.next().ok_or(Outside("flow scalar shape"))?;
        if INDICATORS.contains(&first) && !(first == '-' && chars.next().is_some_and(|c| c != ' ')) {
            return Err(Outside("flow scalar shape"));
        }
        self.at += value.len();
        resolve(value)
    }
}

// --- PyYAML's implicit resolvers (yaml/resolver.py) and safe constructors (yaml/constructor.py) ---

/// The type PyYAML gives a plain scalar, constructed as SafeConstructor does.
pub fn resolve(text: &str) -> Parsed<Y> {
    // resolver.py: bool, float, int, merge, null, timestamp, value; the first that matches wins.
    if matches!(
        text,
        "yes" | "Yes" | "YES" | "true" | "True" | "TRUE" | "on" | "On" | "ON"
    ) {
        return Ok(Y::Bool(true));
    }
    if matches!(
        text,
        "no" | "No" | "NO" | "false" | "False" | "FALSE" | "off" | "Off" | "OFF"
    ) {
        return Ok(Y::Bool(false));
    }
    if is_float(text) {
        return construct_float(text);
    }
    if is_int(text) {
        return construct_int(text);
    }
    if text == "<<" || text == "=" {
        return Err(Outside("merge or value key"));
    }
    if matches!(text, "~" | "null" | "Null" | "NULL" | "") {
        return Ok(Y::Null);
    }
    if let Some(stamp) = timestamp(text) {
        return stamp.map(Y::Time);
    }
    Ok(Y::Str(text.to_owned()))
}

struct Scan<'a> {
    bytes: &'a [u8],
    at: usize,
}

impl Scan<'_> {
    fn new(text: &str) -> Scan<'_> {
        Scan {
            bytes: text.as_bytes(),
            at: 0,
        }
    }
    fn eat(&mut self, wanted: impl Fn(u8) -> bool) -> bool {
        if self.bytes.get(self.at).copied().is_some_and(wanted) {
            self.at += 1;
            true
        } else {
            false
        }
    }
    fn many(&mut self, wanted: impl Fn(u8) -> bool + Copy) -> usize {
        let start = self.at;
        while self.eat(wanted) {}
        self.at - start
    }
    fn sign(&mut self) {
        self.eat(|b| b == b'-' || b == b'+');
    }
    fn done(&self) -> bool {
        self.at == self.bytes.len()
    }
    fn rest(&self) -> &[u8] {
        &self.bytes[self.at..]
    }
    /// `(?::[0-5]?[0-9])+`, greedy: no backtracking changes the outcome for this group.
    fn sexagesimal(&mut self) -> bool {
        let mut groups = 0;
        while self.rest().first() == Some(&b':') {
            let digits = self.rest()[1..]
                .iter()
                .take(2)
                .take_while(|b| b.is_ascii_digit())
                .count();
            let take = if digits == 2 && self.rest()[1] <= b'5' { 2 } else { digits.min(1) };
            if take == 0 {
                return false;
            }
            self.at += 1 + take;
            groups += 1;
        }
        groups > 0
    }
}

fn digit(b: u8) -> bool {
    b.is_ascii_digit()
}
fn digit_or_underscore(b: u8) -> bool {
    b.is_ascii_digit() || b == b'_'
}

fn exponent(scan: &mut Scan) -> bool {
    if scan.eat(|b| b == b'e' || b == b'E') {
        return scan.eat(|b| b == b'-' || b == b'+') && scan.many(digit) > 0;
    }
    true
}

/// resolver.py float: `[-+]?[0-9][0-9_]*\.[0-9_]*([eE][-+][0-9]+)?`, `\.[0-9][0-9_]*([eE][-+][0-9]+)?`,
/// `[-+]?[0-9][0-9_]*(:[0-5]?[0-9])+\.[0-9_]*`, `[-+]?\.(inf|Inf|INF)`, `\.(nan|NaN|NAN)`.
fn is_float(text: &str) -> bool {
    let unsigned = text.strip_prefix(['-', '+']).unwrap_or(text);
    if matches!(unsigned, ".inf" | ".Inf" | ".INF") || matches!(text, ".nan" | ".NaN" | ".NAN") {
        return true;
    }
    let decimal = {
        let mut scan = Scan::new(text);
        scan.sign();
        scan.eat(digit)
            && {
                scan.many(digit_or_underscore);
                scan.eat(|b| b == b'.')
            }
            && {
                scan.many(digit_or_underscore);
                exponent(&mut scan)
            }
            && scan.done()
    };
    let fraction = {
        let mut scan = Scan::new(text);
        scan.eat(|b| b == b'.')
            && scan.eat(digit)
            && {
                scan.many(digit_or_underscore);
                exponent(&mut scan)
            }
            && scan.done()
    };
    let base60 = {
        let mut scan = Scan::new(text);
        scan.sign();
        scan.eat(digit)
            && {
                scan.many(digit_or_underscore);
                scan.sexagesimal()
            }
            && scan.eat(|b| b == b'.')
            && {
                scan.many(digit_or_underscore);
                scan.done()
            }
    };
    decimal || fraction || base60
}

/// resolver.py int: `[-+]?0b[0-1_]+`, `[-+]?0[0-7_]+`, `[-+]?(0|[1-9][0-9_]*)`, `[-+]?0x[0-9a-fA-F_]+`,
/// `[-+]?[1-9][0-9_]*(:[0-5]?[0-9])+`.
fn is_int(text: &str) -> bool {
    let unsigned = text.strip_prefix(['-', '+']).unwrap_or(text);
    let all = |body: &str, wanted: fn(u8) -> bool| !body.is_empty() && body.bytes().all(wanted);
    if let Some(body) = unsigned.strip_prefix("0b") {
        if all(body, |b| b == b'0' || b == b'1' || b == b'_') {
            return true;
        }
    }
    if let Some(body) = unsigned.strip_prefix("0x") {
        if all(body, |b| b.is_ascii_hexdigit() || b == b'_') {
            return true;
        }
    }
    if let Some(body) = unsigned.strip_prefix('0') {
        if body.is_empty() || all(body, |b| (b'0'..=b'7').contains(&b) || b == b'_') {
            return true;
        }
    }
    let mut scan = Scan::new(unsigned);
    if !scan.eat(|b| (b'1'..=b'9').contains(&b)) {
        return false;
    }
    scan.many(digit_or_underscore);
    scan.done() || (scan.sexagesimal() && scan.done())
}

fn construct_int(text: &str) -> Parsed<Y> {
    // constructor.py construct_yaml_int.
    let value = text.replace('_', "");
    let (negative, value) = match value.as_bytes().first() {
        Some(b'-') => (true, &value[1..]),
        Some(b'+') => (false, &value[1..]),
        _ => (false, &value[..]),
    };
    let magnitude: i128 = if value == "0" {
        0
    } else if let Some(digits) = value.strip_prefix("0b") {
        i128::from_str_radix(digits, 2).map_err(|_| Outside("integer"))?
    } else if let Some(digits) = value.strip_prefix("0x") {
        i128::from_str_radix(digits, 16).map_err(|_| Outside("integer"))?
    } else if value.starts_with('0') {
        i128::from_str_radix(value, 8).map_err(|_| Outside("integer"))?
    } else if value.contains(':') {
        let mut total: i128 = 0;
        let mut base: i128 = 1;
        for part in value.split(':').rev() {
            let part: i128 = part.parse().map_err(|_| Outside("integer"))?;
            total = total
                .checked_add(part.checked_mul(base).ok_or(Outside("integer size"))?)
                .ok_or(Outside("integer size"))?;
            base = base.checked_mul(60).ok_or(Outside("integer size"))?;
        }
        total
    } else {
        value.parse().map_err(|_| Outside("integer"))?
    };
    let signed = if negative { -magnitude } else { magnitude };
    // Python's int has no bound; the engine's JSON integer is an i64, so a larger one is refused.
    i64::try_from(signed)
        .map(Y::Int)
        .map_err(|_| Outside("integer size"))
}

fn construct_float(text: &str) -> Parsed<Y> {
    // constructor.py construct_yaml_float.
    let value = text.replace('_', "").to_lowercase();
    let (sign, value) = match value.as_bytes().first() {
        Some(b'-') => (-1.0, &value[1..]),
        Some(b'+') => (1.0, &value[1..]),
        _ => (1.0, &value[..]),
    };
    let magnitude = if value == ".inf" {
        f64::INFINITY
    } else if value == ".nan" {
        return Ok(Y::Float(f64::NAN));
    } else if value.contains(':') {
        let mut total = 0.0f64;
        let mut base = 1.0f64;
        for part in value.split(':').rev() {
            let part: f64 = part.parse().map_err(|_| Outside("float"))?;
            total += part * base;
            base *= 60.0;
        }
        total
    } else {
        value.parse::<f64>().map_err(|_| Outside("float"))?
    };
    Ok(Y::Float(sign * magnitude))
}

/// resolver.py timestamp, and its construction (constructor.py construct_yaml_timestamp) rendered as
/// pydantic writes a `date` or `datetime`. None when the text is no timestamp; `Some(Err)` when it is
/// one that Python cannot construct (month 13, an offset of a day), which raises there.
fn timestamp(text: &str) -> Option<Parsed<String>> {
    let mut scan = Scan::new(text);
    let number = |scan: &mut Scan, least: usize, most: usize| -> Option<u32> {
        let start = scan.at;
        while scan.at - start < most && scan.eat(digit) {}
        (scan.at - start >= least)
            .then(|| text[start..scan.at].parse().ok())
            .flatten()
    };
    let year = number(&mut scan, 4, 4)?;
    let month_start = scan.at + 1;
    scan.eat(|b| b == b'-').then_some(())?;
    let month = number(&mut scan, 1, 2)?;
    let month_width = scan.at - month_start;
    scan.eat(|b| b == b'-').then_some(())?;
    let day_start = scan.at;
    let day = number(&mut scan, 1, 2)?;
    let day_width = scan.at - day_start;
    if scan.done() {
        if month_width != 2 || day_width != 2 {
            return None;
        }
        return Some(date(year, month, day).map(|_| format!("{year:04}-{month:02}-{day:02}")));
    }
    if !(scan.eat(|b| b == b'T' || b == b't') || scan.many(|b| b == b' ') > 0) {
        return None;
    }
    let hour = number(&mut scan, 1, 2)?;
    scan.eat(|b| b == b':').then_some(())?;
    let minute = number(&mut scan, 2, 2)?;
    scan.eat(|b| b == b':').then_some(())?;
    let second = number(&mut scan, 2, 2)?;
    let mut micros = 0u32;
    if scan.eat(|b| b == b'.') {
        let start = scan.at;
        scan.many(digit);
        let fraction = &text[start..scan.at];
        let six: String = fraction.chars().chain(std::iter::repeat('0')).take(6).collect();
        micros = six.parse().ok()?;
    }
    scan.many(|b| b == b' ');
    let offset = if scan.done() {
        if text.ends_with(' ') {
            return None;
        }
        None
    } else if scan.eat(|b| b == b'Z') {
        Some(0i32)
    } else {
        let negative = scan.rest().first() == Some(&b'-');
        if !scan.eat(|b| b == b'-' || b == b'+') {
            return None;
        }
        let hours = number(&mut scan, 1, 2)? as i32;
        let minutes = if scan.eat(|b| b == b':') {
            number(&mut scan, 2, 2)? as i32
        } else {
            0
        };
        let total = hours * 60 + minutes;
        Some(if negative { -total } else { total })
    };
    if !scan.done() {
        return None;
    }
    let valid = date(year, month, day).is_ok() && hour <= 23 && minute <= 59 && second <= 59;
    // datetime.timezone takes an offset strictly inside a day.
    if !valid || offset.is_some_and(|minutes| minutes.abs() >= 24 * 60) {
        return Some(Err(Outside("timestamp Python cannot construct")));
    }
    let mut out = format!("{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}");
    if micros != 0 {
        out.push_str(&format!(".{micros:06}"));
    }
    match offset {
        None => {}
        // `timezone(timedelta(0))` is `timezone.utc`, which pydantic writes as `Z`.
        Some(0) => out.push('Z'),
        Some(minutes) => {
            let sign = if minutes < 0 { '-' } else { '+' };
            let minutes = minutes.abs();
            out.push_str(&format!("{sign}{:02}:{:02}", minutes / 60, minutes % 60));
        }
    }
    Some(Ok(out))
}

fn date(year: u32, month: u32, day: u32) -> Parsed<()> {
    let days = match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if crate::calendar::leap(year.into()) => 29,
        2 => 28,
        _ => return Err(Outside("date")),
    };
    if year == 0 || day == 0 || day > days {
        return Err(Outside("date"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn load(text: &str) -> Y {
        parse(text, Mode::Frontmatter).unwrap()
    }

    /// Python reads the first text of each shape, and says of the second that it has no header.
    #[test]
    fn a_key_stands_at_most_1024_characters_before_its_colon() {
        let long = |length: usize| "k".repeat(length);
        let shapes: [&dyn Fn(usize) -> String; 9] = [
            &|most| format!("{}: 1\ntitle: oak\n", long(most)),
            &|most| format!("title: oak\n{}:\n  a: 1\n", long(most)),
            &|most| format!("a{}: 1\n", " ".repeat(most - 1)),
            &|most| format!("{}: 1\n", "\u{e9}".repeat(most)),
            &|most| format!("\"{}\": 1\n", long(most - 2)),
            &|most| format!("\"\\t{}\": 1\n", long(most - 4)),
            &|most| format!("list:\n  - {}: 1\n    b: 2\n", long(most)),
            &|most| format!("a: {{b: 1, {}: 2}}\n", long(most)),
            &|most| format!("a: [{{ '{}': 2}}]\n", long(most - 2)),
        ];
        for (at, shape) in shapes.iter().enumerate() {
            assert!(parse(&shape(MOST_KEY), Mode::Frontmatter).is_ok(), "shape {at}");
            let refused = parse(&shape(MOST_KEY + 1), Mode::Frontmatter);
            assert_eq!(refused, Err(Outside("key too far from its colon")), "shape {at}");
        }
        // A value of any length is no key.
        for text in [format!("a: {}\n", long(3000)), format!("list:\n- {}\nb: [{}]\n", long(3000), long(3000))] {
            assert!(parse(&text, Mode::Frontmatter).is_ok());
        }
    }

    /// Python gives such a page no header, so a title that is read from it is not the page's title.
    #[test]
    fn a_character_that_libyaml_refuses_is_refused() {
        for c in ['\0', '\u{7}', '\u{b}', '\u{1b}', '\u{7f}', '\u{80}', '\u{9f}', '\u{feff}', '\u{fffe}', '\u{ffff}'] {
            let text = format!("title: Tide{c}log\n");
            assert!(parse(&text, Mode::Frontmatter).is_err() && lines(&text).is_none(), "{c:?}");
        }
        assert_eq!(load("title: Tide\u{a0}\u{fffd}\u{1f30a}log\n"), load("title: \"Tide\u{a0}\u{fffd}\u{1f30a}log\"\n"));
    }

    #[test]
    fn plain_scalars_take_the_types_pyyaml_gives_them() {
        let cases = [
            ("0x1F", Y::Int(31)),
            ("0o17", Y::Str("0o17".into())),
            ("017", Y::Int(15)),
            ("1_000", Y::Int(1000)),
            ("1:30", Y::Int(90)),
            ("-1:30", Y::Int(-90)),
            ("1:30.5", Y::Float(90.5)),
            ("1e3", Y::Str("1e3".into())),
            ("1.5e+3", Y::Float(1500.0)),
            (".5", Y::Float(0.5)),
            ("3.", Y::Float(3.0)),
            ("-2.50", Y::Float(-2.5)),
            ("yes", Y::Bool(true)),
            ("No", Y::Bool(false)),
            ("~", Y::Null),
            ("08", Y::Str("08".into())),
            ("2026-01-02", Y::Time("2026-01-02".into())),
            ("2026-1-2", Y::Str("2026-1-2".into())),
            ("2026-12-21T16:16:46Z", Y::Time("2026-12-21T16:16:46Z".into())),
            (
                "2026-12-21 16:16:46.5+02:00",
                Y::Time("2026-12-21T16:16:46.500000+02:00".into()),
            ),
            ("2026-12-21t10:00:00+3", Y::Time("2026-12-21T10:00:00+03:00".into())),
            ("2026-12-21T10:00:00.000Z", Y::Time("2026-12-21T10:00:00Z".into())),
            ("2026-12-21T10:00:00+00:00", Y::Time("2026-12-21T10:00:00Z".into())),
            ("2026-12-21 10:00:00", Y::Time("2026-12-21T10:00:00".into())),
        ];
        for (text, expected) in cases {
            assert_eq!(resolve(text).unwrap(), expected, "{text}");
        }
        for refused in ["12345678901234567890", "2026-02-30", "2026-12-21T24:00:00", "<<", "0b_"] {
            assert!(resolve(refused).is_err(), "{refused}");
        }
    }

    #[test]
    fn a_block_mapping_reads_nested_collections_and_block_scalars() {
        let value = load(
            "title: Odd\nkeyed: {a: 1, b: [x, y]}\nblocky:\n  - x\n  - y: 1\n    z: [2]\nlist:\n- a\n- 'it''s'\n\
             lit: |\n  first\n  second\nfold: >-\n  one\n  two\nempty:\nplainstr: hello world # comment\ndq: \"t\\tx \\u00e9\"\nend: 1",
        );
        let json = serde_json::to_value(value.to_json()).unwrap();
        assert_eq!(
            json,
            serde_json::json!({
                "title": "Odd", "keyed": {"a": 1, "b": ["x", "y"]}, "blocky": ["x", {"y": 1, "z": [2]}],
                "list": ["a", "it's"], "lit": "first\nsecond\n", "fold": "one two", "empty": null,
                "plainstr": "hello world", "dq": "t\tx \u{e9}", "end": 1,
            })
        );
    }

    /// Catches a value that joins the whole rest of the header, whose cost then grows with the square of its length.
    #[test]
    fn a_header_of_many_long_values_costs_no_more_than_its_length() {
        let reads = |entry: fn(usize) -> String, count: usize| {
            let header: String = (0..count).map(entry).collect();
            READ.with(|read| read.set(0));
            let loaded = parse(&header, Mode::Frontmatter);
            (loaded.is_ok(), READ.with(std::cell::Cell::get), header.len())
        };
        let entries: [fn(usize) -> String; 3] = [
            |n| format!("k{n}: \"one\n  two\"\n"),
            |n| format!("k{n}: 'one\n\n  it''s'\n"),
            |n| format!("{}- \"one\n  two\"\n", if n == 0 { "key:\n" } else { "" }),
        ];
        for entry in entries {
            let (_, few, _) = reads(entry, 200);
            let (loaded, many, length) = reads(entry, 2000);
            assert!(loaded && many < 11 * few && many < 4 * length, "{few} and {many} of {length}: {}", entry(0));
        }
        // An open one is searched once, and ends the reading.
        let (loaded, read, length) = reads(|n| if n == 0 { "k: \"open\n".into() } else { "  more\n".into() }, 2000);
        assert!(!loaded && read < 2 * length, "{read} of {length}");
    }

    /// Catches a header that is read to its end after the request's deadline.
    #[test]
    fn a_reading_stops_between_two_entries_when_its_caller_has_no_time_left() {
        for text in ["a: 1\nb: 2\nc: 3\n", "key:\n- 1\n- 2\n- 3\n"] {
            let asked = std::cell::Cell::new(0);
            let live = || asked.replace(asked.get() + 1) < 2;
            assert_eq!(parse_while(text, Mode::Frontmatter, &live), Err(STOPPED), "{text}");
            assert_eq!(asked.get(), 3);
        }
    }

    /// The answers are those of PyYAML's CSafeLoader. Catches a wrapped value that loses or joins a word.
    #[test]
    fn a_scalar_over_several_lines_folds_as_libyaml_folds_it() {
        let cases = [
            ("a: one  \n    two \n\n\n  three # said\nb: 1", "one two\n\nthree"),
            ("a: one\n  - two\n  \"three\nb: 1", "one - two \"three"),
            ("a: one\n\nb: 1", "one"),
            ("a: one\n  # said\nb: 1", "one"),
            ("a: \"one \\\n  \\ two\\\n  three\"\nb: 1", "one  twothree"),
            ("a: \"one  \n\n  two \\u00e9\n  \"\nb: 1", "one\ntwo \u{e9} "),
            ("a: \"one\\\n\n  two\"\nb: 1", "one\ntwo"),
            ("a: \"one\\ \n  two\"\nb: 1", "one  two"),
            ("a: 'one  \n  it''s\n\n\n  two' # said\nb: 1", "one it's\n\ntwo"),
            ("a: 'one\\\n  two'\nb: 1", "one\\ two"),
            ("a: \"one\ntwo\"\nb: 1", "one two"),
            ("a: \"one\n  # two\"\nb: 1", "one # two"),
            ("a: \"\n  one\"\nb: 1", " one"),
        ];
        for (text, expected) in cases {
            let page = load(text);
            assert_eq!((page.get("a"), page.get("b")), (Some(&Y::Str(expected.into())), Some(&Y::Int(1))), "{text:?}");
        }
        let items = load(
            "items:\n- \"one\n  two: x\"\n- three\n  four\n- x: y\n  z: five\n    six\nb: 2026-01-02\n  10:00:00",
        );
        assert_eq!(
            serde_json::to_value(items.to_json()).unwrap(),
            serde_json::json!({
                "items": ["one two: x", "three four", {"x": "y", "z": "five six"}], "b": "2026-01-02T10:00:00",
            }),
        );
    }

    #[test]
    fn text_outside_the_subset_is_refused_rather_than_guessed() {
        for text in [
            "a: 1\na: 2",
            "a: &x 1",
            "a: !!str 1",
            "a: b: c",
            "a: one\n  two: x",
            "a: one\n  two:",
            "a: one # said\n  two",
            "a: one\n  # said\n  two",
            "a: one\ntwo",
            "a: one\u{2028}  two",
            "a: \"one\n  two\" x",
            "a: \"one\n  two\"\n  x",
            "\"a\n  b\": 1",
            "a: \"open",
            "a: \"open\nb: 1",
            "a: [1, 2,]",
            "a: |+\n  x\nb: 1",
            "a: |\n  x\n\n  y\nb: 1",
            "a: |\n  x",
            "\tz: 1",
            "\u{feff}a: 1",
            "a: 1\n\u{feff}b: 2",
            "1: x",
            "yes: x",
            "- a",
        ] {
            assert!(parse(text, Mode::Frontmatter).is_err(), "{text:?}");
        }
    }

    /// Catches a header whose nesting ends the thread's stack, which stops the engine for every caller.
    #[test]
    fn a_text_that_nests_too_deep_is_refused() {
        let nested = |shape: &str, depth: usize| match shape {
            "sequences" => format!("a: {}{}", "[".repeat(depth), "]".repeat(depth)),
            "open sequences" => format!("a: {}", "[".repeat(depth)),
            "mappings" => format!("a: {}1{}", "{a: ".repeat(depth), "}".repeat(depth)),
            "blocks" => (0..depth).map(|at| format!("{}key:\n", " ".repeat(at))).collect::<String>(),
            "items" => format!("key:\n{}x", "- ".repeat(depth)),
            _ => format!("key:\n{}b: [[1]]", "- ".repeat(depth)),
        };
        for shape in ["sequences", "open sequences", "mappings", "blocks", "items", "items over a flow"] {
            for mode in [Mode::Frontmatter, Mode::Pack] {
                let refused = parse(&nested(shape, 10_000), mode);
                assert_eq!(refused, Err(Outside("collections nest too deep")), "{shape}");
            }
            if shape != "open sequences" {
                assert!(parse(&nested(shape, 40), Mode::Frontmatter).is_ok(), "{shape}");
            }
        }
        let wide = format!("a: [{}]\nb:\n{}", "[1], ".repeat(500) + "[1]", "- [1]\n".repeat(500));
        assert!(parse(wide.trim_end(), Mode::Frontmatter).is_ok(), "a wide text is not a deep one");
        assert!(parse(&format!("a: {}1", "&x ".repeat(10_000)), Mode::Pack).is_err());
    }

    #[test]
    fn the_shipped_note_type_pack_loads_with_its_anchors() {
        let pack = include_str!("../../../src/evermatter/vocabulary/packs/core/note-types.yaml");
        let value = parse(pack, Mode::Pack).unwrap();
        let entries = value.get("entries").unwrap();
        let role = |key: &str| entries.get(key).and_then(|e| e.get("attributes")).and_then(|a| a.get("role")).cloned();
        assert_eq!(role("insight"), Some(Y::Str("compiled".into())));
        assert_eq!(role("evidence"), Some(Y::Str("evidence".into())));
        assert_eq!(
            entries.get("failure").and_then(|e| e.get("attributes")).and_then(|a| a.get("required_frontmatter")),
            entries.get("insight").and_then(|e| e.get("attributes")).and_then(|a| a.get("required_frontmatter")),
        );
    }

    #[test]
    fn the_lines_of_a_header_are_given_only_where_each_key_shows() {
        for header in ["", "# none", "title: Quay\nbody: |\n  - text\n", "\n# first\ntitle: Quay"] {
            assert!(lines(header).is_some(), "{header:?}");
        }
        for header in [
            "  title: Quay",
            "# first\n  title: Quay",
            "--- # a mark\n  title: Quay",
            "...\n  title: Quay",
            "%YAML 1.1\n--- # a mark\n  title: Quay",
            "{title: Quay}",
            "title: Quay\t# the name",
            "title: Quay # the name\u{85}status: past",
        ] {
            assert!(lines(header).is_none(), "{header:?}");
        }
    }
}
