//! The part of YAML that the engine reads exactly as Python does. Python loads a page's frontmatter
//! with PyYAML's safe loader (`vault.yaml_safe_load`, vault.py:9227): libyaml parses, and PyYAML's
//! YAML 1.1 resolvers and SafeConstructor type each plain scalar. This module ports those resolvers and
//! constructors (yaml/resolver.py, yaml/constructor.py) for a block-structured subset, and answers
//! `Outside` for anything past it: tabs, multi-line plain or quoted scalars, tags, merges, directives,
//! duplicate keys, and the block-scalar forms it does not port. The engine then refuses the page; it
//! never guesses what PyYAML would have built.

use std::collections::HashMap;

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
    anchors: HashMap<String, Y>,
}

/// Load `text` as one block mapping.
pub fn parse(text: &str, mode: Mode) -> Parsed<Y> {
    let mut lines = Vec::new();
    for raw in text.split('\n') {
        if raw.contains('\t') || raw.contains('\r') {
            return Err(Outside("tab or carriage return"));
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
        anchors: HashMap::new(),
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

    fn block(&mut self, indent: usize) -> Parsed<Y> {
        match self.current() {
            Some(line) if is_seq_item(line.text) => self.seq(indent),
            Some(_) => self.map(indent),
            None => Err(Outside("missing block")),
        }
    }

    fn map(&mut self, indent: usize) -> Parsed<Y> {
        let mut entries: Vec<(String, Y)> = Vec::new();
        loop {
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
            if entries.iter().any(|(name, _)| *name == key) {
                // PyYAML keeps the last of two equal keys; a page that repeats one is refused instead.
                return Err(Outside("duplicate key"));
            }
            let value = self.value(indent, rest, true)?;
            entries.push((key, value));
        }
        Ok(Y::Map(entries))
    }

    fn seq(&mut self, indent: usize) -> Parsed<Y> {
        let mut items = Vec::new();
        loop {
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
            let mut cursor = Cursor { text: rest, at: 0 };
            let value = cursor.flow()?;
            let after = &rest[cursor.at..];
            if !after.is_empty() && !comment_or_empty(after) {
                return Err(Outside("text after a flow collection"));
            }
            value
        } else if rest.starts_with('\'') || rest.starts_with('"') {
            let (text, after) = quoted(rest)?;
            if !after.is_empty() && !comment_or_empty(after) {
                return Err(Outside("text after a quoted scalar"));
            }
            Y::Str(text)
        } else {
            resolve(plain(rest)?)?
        };
        self.end_of_value(parent, value)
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
        let (_, after) = quoted(text)?;
        return Ok(after == ":" || after.starts_with(": "));
    }
    if text.starts_with(['[', '{', '&', '*']) {
        return Ok(false);
    }
    Ok(text.contains(": ") || text.ends_with(':'))
}

const INDICATORS: &[char] = &[
    '-', '?', ':', ',', '[', ']', '{', '}', '#', '&', '*', '!', '|', '>', '\'', '"', '%', '@', '`',
];

/// A block mapping key and the text after its colon. A key must load as a string.
pub fn split_key(text: &str) -> Parsed<(String, &str)> {
    if text.starts_with('\'') || text.starts_with('"') {
        let (key, after) = quoted(text)?;
        let rest = after.strip_prefix(':').ok_or(Outside("quoted key without a colon"))?;
        if !rest.is_empty() && !rest.starts_with(' ') {
            return Err(Outside("quoted key without a colon"));
        }
        return Ok((key, rest));
    }
    if text.starts_with(INDICATORS) {
        return Err(Outside("key starts with an indicator"));
    }
    let colon = text
        .char_indices()
        .find(|&(at, c)| c == ':' && text[at + 1..].chars().next().is_none_or(|next| next == ' '))
        .map(|(at, _)| at)
        .ok_or(Outside("line is not a mapping entry"))?;
    let key = text[..colon].trim_end_matches(' ');
    if key.is_empty() || key.contains(" #") || key.contains(['[', ']', '{', '}', ',']) {
        return Err(Outside("key shape"));
    }
    match resolve(key)? {
        Y::Str(key) => Ok((key, &text[colon + 1..])),
        _ => Err(Outside("key that does not load as a string")),
    }
}

/// A plain scalar on one line in block context, without its trailing comment.
fn plain(text: &str) -> Parsed<&str> {
    let end = text.find(" #").unwrap_or(text.len());
    let value = text[..end].trim_end_matches(' ');
    let mut chars = value.chars();
    let first = chars.next().ok_or(Outside("empty plain scalar"))?;
    let second = chars.next();
    let starts_indicator = INDICATORS.contains(&first)
        && !(first == '-' && second.is_some_and(|next| next != ' '));
    if starts_indicator || value.contains(": ") || value.ends_with(':') {
        return Err(Outside("plain scalar shape"));
    }
    Ok(value)
}

/// A single-line quoted scalar at the start of `text`, and the text after its closing quote.
fn quoted(text: &str) -> Parsed<(String, &str)> {
    let mut chars = text.char_indices();
    let (_, quote) = chars.next().ok_or(Outside("empty"))?;
    let mut out = String::new();
    while let Some((at, c)) = chars.next() {
        if quote == '\'' {
            if c == '\'' {
                if text[at + 1..].starts_with('\'') {
                    chars.next();
                    out.push('\'');
                    continue;
                }
                return Ok((out, &text[at + 1..]));
            }
            out.push(c);
            continue;
        }
        match c {
            '"' => return Ok((out, &text[at + 1..])),
            '\\' => {
                let (_, escape) = chars.next().ok_or(Outside("escape at the end of a line"))?;
                // The escapes libyaml reads in a double-quoted scalar (scanner.c, yaml_parser_scan_flow_scalar).
                let simple = match escape {
                    '0' => Some('\0'),
                    'a' => Some('\x07'),
                    'b' => Some('\x08'),
                    't' => Some('\t'),
                    'n' => Some('\n'),
                    'v' => Some('\x0b'),
                    'f' => Some('\x0c'),
                    'r' => Some('\r'),
                    'e' => Some('\x1b'),
                    ' ' => Some(' '),
                    '"' => Some('"'),
                    '\\' => Some('\\'),
                    'N' => Some('\u{85}'),
                    '_' => Some('\u{a0}'),
                    'L' => Some('\u{2028}'),
                    'P' => Some('\u{2029}'),
                    _ => None,
                };
                if let Some(simple) = simple {
                    out.push(simple);
                    continue;
                }
                let width = match escape {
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
                out.push(char::from_u32(code).ok_or(Outside("escape outside Unicode"))?);
            }
            _ => out.push(c),
        }
    }
    Err(Outside("quoted scalar spans lines"))
}

/// A flow collection on one line: `[a, b]` or `{k: v}`, nested, without trailing commas.
struct Cursor<'a> {
    text: &'a str,
    at: usize,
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
                self.items('}', |cursor| {
                    let key = match cursor.scalar()? {
                        Y::Str(key) => key,
                        _ => return Err(Outside("key that does not load as a string")),
                    };
                    if !cursor.text[cursor.at..].starts_with(": ") {
                        return Err(Outside("flow entry without a value"));
                    }
                    cursor.at += 1;
                    let value = cursor.flow()?;
                    if entries.iter().any(|(name, _)| *name == key) {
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
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if leap => 29,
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

    #[test]
    fn text_outside_the_subset_is_refused_rather_than_guessed() {
        for text in [
            "a: 1\na: 2",
            "a: &x 1",
            "a: !!str 1",
            "a: b: c",
            "a: one\n  two",
            "a: \"open",
            "a: [1, 2,]",
            "a: |+\n  x\nb: 1",
            "a: |\n  x\n\n  y\nb: 1",
            "a: |\n  x",
            "\tz: 1",
            "1: x",
            "yes: x",
            "- a",
        ] {
            assert!(parse(text, Mode::Frontmatter).is_err(), "{text:?}");
        }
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
}
