//! `yaml.safe_dump(front, sort_keys=True, allow_unicode=True)`, as PyYAML's emitter writes it (yaml/emitter.py,
//! yaml/representer.py). A review decision holds only while the digest of this text stays, so every byte counts.

use crate::json;
use crate::sha256;
use crate::yaml::{self, Y};

const WIDTH: usize = 80;
const INDENT: usize = 2;
/// A key as long as this or longer is written after a mark of its own. Its tag `!!str` counts too.
const SIMPLE: usize = 128 - 5;
const BREAKS: [char; 4] = ['\n', '\u{85}', '\u{2028}', '\u{2029}'];

pub fn dump(front: &Y) -> String {
    let mut emitter = Emitter { out: String::new(), column: 0, whitespace: true, indention: true, indent: None };
    emitter.node(front, false);
    emitter.write_indent();
    emitter.out
}

struct Emitter {
    out: String,
    /// In characters, as Python counts them.
    column: usize,
    /// The last thing written is whitespace, and the line holds nothing else yet.
    whitespace: bool,
    indention: bool,
    indent: Option<usize>,
}

#[derive(Clone, Copy, PartialEq)]
enum Style {
    Plain,
    Single,
    Double,
}

fn breaks(character: char) -> bool {
    BREAKS.contains(&character)
}

fn blank(character: Option<char>) -> bool {
    character.is_none_or(|character| breaks(character) || matches!(character, '\0' | ' ' | '\t' | '\r'))
}

/// What `analyze_scalar` says of a text that is not empty.
struct Analysis {
    multiline: bool,
    plain: bool,
    single: bool,
}

fn analyze(text: &[char]) -> Analysis {
    let at = |index: usize| text.get(index).copied();
    let start = |mark: char| text.len() >= 3 && text[..3].iter().all(|character| *character == mark);
    let mut indicators = start('-') || start('.');
    let (mut multiline, mut special, mut break_space, mut space_break) = (false, false, false, false);
    for (index, &character) in text.iter().enumerate() {
        let followed = blank(at(index + 1));
        indicators |= if index == 0 {
            "#,[]{}&*!|>'\"%@`".contains(character) || ("?:-".contains(character) && followed)
        } else {
            (character == ':' && followed) || (character == '#' && blank(at(index - 1)))
        };
        let shown = matches!(character, '\n' | ' '..='~' | '\u{85}' | '\u{a0}'..='\u{d7ff}' | '\u{e000}'..='\u{fffd}'
            | '\u{10000}'..='\u{10fffe}');
        special |= !shown || character == '\u{feff}';
        multiline |= breaks(character);
        if index > 0 {
            break_space |= character == ' ' && breaks(text[index - 1]);
            space_break |= breaks(character) && text[index - 1] == ' ';
        }
    }
    let edge = |character: Option<&char>| character.is_some_and(|character| *character == ' ' || breaks(*character));
    let edged = edge(text.first()) || edge(text.last());
    Analysis {
        multiline,
        plain: !(edged || break_space || space_break || special || multiline || indicators),
        single: !(break_space || space_break || special),
    }
}

impl Emitter {
    fn node(&mut self, value: &Y, mapping: bool) {
        match value {
            Y::Map(entries) if entries.is_empty() => self.empty("{", "}"),
            Y::Seq(items) if items.is_empty() => self.empty("[", "]"),
            Y::Map(entries) => {
                let held = self.deeper(false);
                let mut entries: Vec<&(String, Y)> = entries.iter().collect();
                entries.sort_by(|one, other| one.0.cmp(&other.0));
                for (name, value) in entries {
                    self.write_indent();
                    let length = name.chars().count();
                    if !name.is_empty() && length < SIMPLE && !name.contains(BREAKS) {
                        self.text(name, true);
                        self.indicator(":", false, false, false);
                    } else {
                        self.indicator("?", true, false, true);
                        self.text(name, false);
                        self.write_indent();
                        self.indicator(":", true, false, true);
                    }
                    self.node(value, true);
                }
                self.indent = held;
            }
            Y::Seq(items) => {
                // Under a key the items stand at the key's own column.
                let held = self.deeper(mapping && !self.indention);
                for item in items {
                    self.write_indent();
                    self.indicator("-", true, false, true);
                    self.node(item, false);
                }
                self.indent = held;
            }
            Y::Str(text) => self.text(text, false),
            Y::Null => self.plain("null"),
            Y::Bool(value) => self.plain(if *value { "true" } else { "false" }),
            Y::Int(value) => self.plain(&value.to_string()),
            Y::Float(value) => self.plain(&float(*value)),
            Y::Time(stamp) => self.plain(&time(stamp)),
        }
    }

    fn empty(&mut self, open: &str, close: &str) {
        self.indicator(open, true, true, false);
        self.indicator(close, false, false, false);
    }

    /// `increase_indent`: the level that holds again after the collection.
    fn deeper(&mut self, indentless: bool) -> Option<usize> {
        let held = self.indent;
        self.indent = match held {
            None => Some(0),
            Some(indent) if indentless => Some(indent),
            Some(indent) => Some(indent + INDENT),
        };
        held
    }

    fn text(&mut self, text: &str, key: bool) {
        let held = self.indent;
        self.indent = Some(held.map_or(INDENT, |indent| indent + INDENT));
        let characters: Vec<char> = text.chars().collect();
        match style(text, &characters, key) {
            Style::Plain => self.words(&characters, !key),
            Style::Single => self.single(&characters, !key),
            Style::Double => self.double(&characters, !key),
        }
        self.indent = held;
    }

    /// A value whose text no line break and no quote concerns.
    fn plain(&mut self, text: &str) {
        let characters: Vec<char> = text.chars().collect();
        let held = self.indent;
        self.indent = Some(held.map_or(INDENT, |indent| indent + INDENT));
        self.words(&characters, true);
        self.indent = held;
    }

    fn put(&mut self, text: &[char]) {
        self.column += text.len();
        self.out.extend(text);
    }

    fn indicator(&mut self, mark: &str, spaced: bool, whitespace: bool, indention: bool) {
        if spaced && !self.whitespace {
            self.out.push(' ');
            self.column += 1;
        }
        self.out.push_str(mark);
        self.column += mark.len();
        self.whitespace = whitespace;
        self.indention &= indention;
    }

    fn write_indent(&mut self) {
        let indent = self.indent.unwrap_or(0);
        if !self.indention || self.column > indent || (self.column == indent && !self.whitespace) {
            self.line_break('\n');
        }
        if self.column < indent {
            self.whitespace = true;
            self.out.extend(std::iter::repeat_n(' ', indent - self.column));
            self.column = indent;
        }
    }

    fn line_break(&mut self, character: char) {
        self.whitespace = true;
        self.indention = true;
        self.column = 0;
        self.out.push(character);
    }

    /// `write_plain`, for a text without a line break.
    fn words(&mut self, text: &[char], split: bool) {
        if text.is_empty() {
            return;
        }
        if !self.whitespace {
            self.put(&[' ']);
        }
        self.whitespace = false;
        self.indention = false;
        let mut start = 0;
        while start < text.len() {
            let space = text[start] == ' ';
            let end = start + text[start..].iter().take_while(|character| (**character == ' ') == space).count();
            if space && start + 1 == end && self.column > WIDTH && split {
                self.write_indent();
                self.whitespace = false;
                self.indention = false;
            } else {
                self.put(&text[start..end]);
            }
            start = end;
        }
    }

    fn single(&mut self, text: &[char], split: bool) {
        self.indicator("'", true, false, false);
        let mut start = 0;
        while start < text.len() {
            let kind = |character: char| (character == ' ', breaks(character), character == '\'');
            let first = kind(text[start]);
            let end = start + text[start..].iter().take_while(|character| kind(**character) == first).count();
            let run = &text[start..end];
            match first {
                (true, _, _) if start + 1 == end && self.column > WIDTH && split && start != 0 && end != text.len() => {
                    self.write_indent();
                }
                (_, true, _) => {
                    if run[0] == '\n' {
                        self.line_break('\n');
                    }
                    run.iter().for_each(|character| self.line_break(*character));
                    self.write_indent();
                }
                (_, _, true) => run.iter().for_each(|_| self.put(&['\'', '\''])),
                _ => self.put(run),
            }
            start = end;
        }
        self.indicator("'", false, false, false);
    }

    /// `write_double_quoted`, by its own indices: where a line folds hangs on them.
    fn double(&mut self, text: &[char], split: bool) {
        self.indicator("\"", true, false, false);
        let (mut start, mut end) = (0, 0);
        while end <= text.len() {
            let character = text.get(end).copied();
            let direct = character.is_some_and(|character| {
                matches!(character, ' '..='~' | '\u{a0}'..='\u{d7ff}' | '\u{e000}'..='\u{fffd}')
                    && !matches!(character, '"' | '\\' | '\u{2028}' | '\u{2029}' | '\u{feff}')
            });
            if !direct {
                if start < end {
                    self.put(&text[start..end]);
                    start = end;
                }
                if let Some(character) = character {
                    let written: Vec<char> = escaped(character).chars().collect();
                    self.put(&written);
                    start = end + 1;
                }
            }
            let inside = 0 < end && end + 1 < text.len();
            if inside && (character == Some(' ') || start >= end) && self.column + end > WIDTH + start && split {
                if start < end {
                    self.put(&text[start..end]);
                    start = end;
                }
                self.put(&['\\']);
                self.write_indent();
                self.whitespace = false;
                self.indention = false;
                if text[start] == ' ' {
                    self.put(&['\\']);
                }
            }
            end += 1;
        }
        self.indicator("\"", false, false, false);
    }
}

fn style(text: &str, characters: &[char], key: bool) -> Style {
    if characters.is_empty() {
        return Style::Single;
    }
    let analysis = analyze(characters);
    // A text that reads back as another type is quoted, and so is one that this reader takes for no text at all.
    if analysis.plain && matches!(yaml::resolve(text), Ok(Y::Str(_))) {
        Style::Plain
    } else if analysis.single && !(key && analysis.multiline) {
        Style::Single
    } else {
        Style::Double
    }
}

fn escaped(character: char) -> String {
    let short = match character {
        '\0' => '0',
        '\u{7}' => 'a',
        '\u{8}' => 'b',
        '\t' => 't',
        '\n' => 'n',
        '\u{b}' => 'v',
        '\u{c}' => 'f',
        '\r' => 'r',
        '\u{1b}' => 'e',
        '"' => '"',
        '\\' => '\\',
        '\u{85}' => 'N',
        '\u{a0}' => '_',
        '\u{2028}' => 'L',
        '\u{2029}' => 'P',
        _ => {
            return match character as u32 {
                code @ ..=0xff => format!("\\x{code:02X}"),
                code @ ..=0xffff => format!("\\u{code:04X}"),
                code => format!("\\U{code:08X}"),
            };
        }
    };
    format!("\\{short}")
}

/// The first half of the digest of a text, by which the audit names a version.
pub fn short(text: &str) -> String {
    let mut digest = sha256::hex_digest(text.as_bytes());
    digest.truncate(16);
    digest
}

/// `str()` of a date or a time. The reader writes the offset of UTC as a letter, as a reply does.
pub fn time(stamp: &str) -> String {
    let stamp = stamp.replacen('T', " ", 1);
    match stamp.strip_suffix('Z') {
        Some(bare) => format!("{bare}+00:00"),
        None => stamp,
    }
}

/// `SafeRepresenter.represent_float`.
fn float(value: f64) -> String {
    if value.is_nan() {
        return ".nan".to_owned();
    }
    if value.is_infinite() {
        return if value > 0.0 { ".inf" } else { "-.inf" }.to_owned();
    }
    let text = json::float_repr(value);
    if text.contains('.') { text } else { text.replacen('e', ".0e", 1) }
}
