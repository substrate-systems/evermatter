//! `yaml.safe_dump` as PyYAML's Python emitter writes it: block style, sorted keys, two spaces, width 80.
//!
//! `pages.structure_json` and `pages.ranking_json` hold this text, so a line break or a quote that differs is an
//! unequal row. The names below follow `yaml/emitter.py`.

use super::value::V;
use super::{Derived, Refusal};
use crate::yaml::{self, Y};

const WIDTH: usize = 80;
pub(crate) const INDENT: usize = 2;

/// `yaml.safe_dump(value, sort_keys=True)`: ASCII alone.
pub fn safe_dump(value: &V) -> Derived<String> {
    dump(value, false)
}

/// `yaml.safe_dump(value, sort_keys=True, allow_unicode=True)`.
pub fn safe_dump_unicode(value: &V) -> Derived<String> {
    dump(value, true)
}

fn dump(value: &V, unicode: bool) -> Derived<String> {
    let V::Map(_) = value else { return Err(Refusal("yaml document that is no mapping")) };
    let mut emitter = Emitter { out: String::new(), column: 0, whitespace: true, indention: true, unicode };
    emitter.node(value, None, false)?;
    emitter.write_indent(0);
    Ok(emitter.out)
}

pub(crate) struct Emitter {
    pub(crate) out: String,
    pub(crate) column: usize,
    pub(crate) whitespace: bool,
    pub(crate) indention: bool,
    /// `allow_unicode`.
    pub(crate) unicode: bool,
}

pub(crate) struct Analysis {
    pub(crate) multiline: bool,
    plain: bool,
    single_quoted: bool,
}

fn is_break(c: char) -> bool {
    matches!(c, '\n' | '\u{85}' | '\u{2028}' | '\u{2029}')
}

fn ends_token(c: Option<&char>) -> bool {
    c.is_none_or(|&c| matches!(c, '\0' | ' ' | '\t' | '\r') || is_break(c))
}

/// Whether a character needs no quotes and no escape where `allow_unicode` is on.
fn is_printable(c: char) -> bool {
    matches!(c, '\u{85}' | '\u{a0}'..='\u{d7ff}' | '\u{e000}'..='\u{fffd}' | '\u{10000}'..='\u{10fffe}') && c != '\u{feff}'
}

/// `analyze_scalar` for the block context. Without `allow_unicode` each character outside ASCII is special.
pub(crate) fn analyze(text: &[char], unicode: bool) -> Analysis {
    let (mut indicators, mut multiline, mut special) = (false, false, false);
    let (mut break_space, mut space_break) = (false, false);
    let (mut previous_space, mut previous_break) = (false, false);
    indicators |= text.starts_with(&['-', '-', '-']) || text.starts_with(&['.', '.', '.']);
    for (at, &c) in text.iter().enumerate() {
        let followed = ends_token(text.get(at + 1));
        indicators |= if at == 0 {
            "#,[]{}&*!|>'\"%@`".contains(c) || (matches!(c, '?' | ':' | '-') && followed)
        } else {
            (c == ':' && followed) || (c == '#' && ends_token(text.get(at - 1)))
        };
        multiline |= is_break(c);
        special |= !(c == '\n' || (' '..='~').contains(&c) || (unicode && is_printable(c)));
        break_space |= c == ' ' && previous_break;
        space_break |= is_break(c) && previous_space;
        previous_space = c == ' ';
        previous_break = is_break(c);
    }
    let edge = |c: Option<&char>| c.is_some_and(|&c| c == ' ' || is_break(c));
    let edges = edge(text.first()) || edge(text.last());
    let quoted_only = space_break || special;
    Analysis {
        multiline,
        plain: !(edges || break_space || quoted_only || multiline || indicators),
        single_quoted: !(break_space || quoted_only),
    }
}

/// The text and the tag length of a scalar node, and whether PyYAML's resolvers read that text back as its own type.
pub(crate) fn scalar(value: &V) -> Derived<(String, usize, bool)> {
    Ok(match value {
        V::Null => ("null".into(), "!!null".len(), true),
        V::Bool(value) => (if *value { "true" } else { "false" }.into(), "!!bool".len(), true),
        V::Int(value) => (value.to_string(), "!!int".len(), true),
        V::Float(value) if value.is_nan() => (".nan".into(), "!!float".len(), true),
        V::Float(value) if value.is_infinite() => {
            (if *value > 0.0 { ".inf" } else { "-.inf" }.into(), "!!float".len(), true)
        }
        V::Float(value) => {
            let text = crate::json::float_repr(*value);
            let text = if text.contains('.') { text } else { text.replacen('e', ".0e", 1) };
            (text, "!!float".len(), true)
        }
        V::Str(text) => {
            (text.clone(), "!!str".len(), matches!(yaml::resolve(text), Ok(Y::Str(_))))
        }
        V::Date(day) => (day.iso(), "!!timestamp".len(), true),
        V::DateTime(moment) => (moment.iso(' '), "!!timestamp".len(), true),
        V::Seq(_) | V::Map(_) => return Err(Refusal("yaml collection key")),
    })
}

/// `represent_mapping`: sorted when Python can compare the keys, in their own order when it cannot.
fn ordered(entries: &[(V, V)]) -> Derived<Vec<&(V, V)>> {
    let mut entries: Vec<&(V, V)> = entries.iter().collect();
    if entries.iter().all(|(key, _)| matches!(key, V::Str(_))) {
        entries.sort_by(|a, b| a.0.as_str().cmp(&b.0.as_str()));
    } else if entries.iter().all(|(key, _)| matches!(key, V::Date(_))) {
        entries.sort_by_key(|(key, _)| if let V::Date(day) = key { Some(*day) } else { None });
    } else if entries.len() > 1 {
        return Err(Refusal("yaml mapping with keys that are no text"));
    }
    Ok(entries)
}

impl Emitter {
    /// `indent` is None at the document's root; `value_of_key` is the emitter's mapping context.
    pub(crate) fn node(&mut self, value: &V, indent: Option<usize>, value_of_key: bool) -> Derived<()> {
        match value {
            V::Seq(items) if items.is_empty() => self.indicator("[]", true),
            V::Map(entries) if entries.is_empty() => self.indicator("{}", true),
            V::Seq(items) => {
                let indentless = value_of_key && !self.indention;
                let inner = match indent {
                    Some(indent) if indentless => indent,
                    Some(indent) => indent + INDENT,
                    None => 0,
                };
                for item in items {
                    self.write_indent(inner);
                    self.nested_indicator("-");
                    self.node(item, Some(inner), false)?;
                }
            }
            V::Map(entries) => {
                let inner = indent.map_or(0, |indent| indent + INDENT);
                for (key, value) in ordered(entries)? {
                    self.write_indent(inner);
                    let (text, tag, implicit) = scalar(key)?;
                    let chars: Vec<char> = text.chars().collect();
                    let analysis = analyze(&chars, self.unicode);
                    if chars.is_empty() || analysis.multiline || chars.len() + tag >= 128 {
                        return Err(Refusal("yaml key that is not simple"));
                    }
                    self.scalar(&chars, &analysis, implicit, inner + INDENT, false);
                    self.indicator(":", false);
                    self.node(value, Some(inner), true)?;
                }
            }
            _ => {
                let (text, _, implicit) = scalar(value)?;
                let chars: Vec<char> = text.chars().collect();
                let analysis = analyze(&chars, self.unicode);
                self.scalar(&chars, &analysis, implicit, indent.map_or(INDENT, |indent| indent + INDENT), true);
            }
        }
        Ok(())
    }

    /// `split` is off in a simple key: its text never wraps.
    pub(crate) fn scalar(&mut self, text: &[char], analysis: &Analysis, implicit: bool, indent: usize, split: bool) {
        if implicit && analysis.plain && !text.is_empty() {
            self.plain(text, indent, split);
        } else if analysis.single_quoted && (split || !analysis.multiline) {
            self.single_quoted(text, indent, split);
        } else {
            self.double_quoted(text, indent, split);
        }
    }

    fn write(&mut self, text: &[char]) {
        self.out.extend(text);
        self.column += text.len();
    }

    pub(crate) fn indicator(&mut self, indicator: &str, need_whitespace: bool) {
        if need_whitespace && !self.whitespace {
            self.out.push(' ');
            self.column += 1;
        }
        self.out.push_str(indicator);
        self.column += indicator.len();
        self.whitespace = false;
        self.indention = false;
    }

    /// The dash of a sequence, after which a nested block may start on the same line.
    pub(crate) fn nested_indicator(&mut self, indicator: &str) {
        let indention = self.indention;
        self.indicator(indicator, true);
        self.indention = indention;
    }

    fn line_break(&mut self, text: char) {
        self.out.push(text);
        self.whitespace = true;
        self.indention = true;
        self.column = 0;
    }

    pub(crate) fn write_indent(&mut self, indent: usize) {
        if !self.indention || self.column > indent || (self.column == indent && !self.whitespace) {
            self.line_break('\n');
        }
        if self.column < indent {
            self.whitespace = true;
            self.out.extend(std::iter::repeat_n(' ', indent - self.column));
            self.column = indent;
        }
    }

    fn plain(&mut self, text: &[char], indent: usize, split: bool) {
        if !self.whitespace {
            self.write(&[' ']);
        }
        self.whitespace = false;
        self.indention = false;
        let (mut spaces, mut start) = (false, 0);
        for end in 0..=text.len() {
            let c = text.get(end).copied();
            if spaces {
                if c != Some(' ') {
                    if start + 1 == end && self.column > WIDTH && split {
                        self.write_indent(indent);
                        self.whitespace = false;
                        self.indention = false;
                    } else {
                        self.write(&text[start..end]);
                    }
                    start = end;
                }
            } else if c.is_none_or(|c| c == ' ') {
                self.write(&text[start..end]);
                start = end;
            }
            spaces = c == Some(' ');
        }
    }

    fn single_quoted(&mut self, text: &[char], indent: usize, split: bool) {
        self.indicator("'", true);
        let (mut spaces, mut breaks, mut start) = (false, false, 0);
        for end in 0..=text.len() {
            let c = text.get(end).copied();
            if spaces {
                if c != Some(' ') {
                    if start + 1 == end && self.column > WIDTH && split && start != 0 && end != text.len() {
                        self.write_indent(indent);
                    } else {
                        self.write(&text[start..end]);
                    }
                    start = end;
                }
            } else if breaks {
                if !c.is_some_and(is_break) {
                    if text[start] == '\n' {
                        self.line_break('\n');
                    }
                    for &c in &text[start..end] {
                        self.line_break(c);
                    }
                    self.write_indent(indent);
                    start = end;
                }
            } else if c.is_none_or(|c| c == ' ' || c == '\'' || is_break(c)) && start < end {
                self.write(&text[start..end]);
                start = end;
            }
            if c == Some('\'') {
                self.write(&['\'', '\'']);
                start = end + 1;
            }
            if let Some(c) = c {
                spaces = c == ' ';
                breaks = is_break(c);
            }
        }
        self.indicator("'", false);
    }

    fn double_quoted(&mut self, text: &[char], indent: usize, split: bool) {
        self.indicator("\"", true);
        let mut start = 0;
        for end in 0..=text.len() {
            let c = text.get(end).copied();
            // PyYAML writes no astral character and no line end but `\n` here as it is.
            let is_plain = |c: char| {
                (' '..='~').contains(&c) || (self.unicode && c < '\u{10000}' && is_printable(c) && !is_break(c))
            };
            if c.is_none_or(|c| c == '"' || c == '\\' || !is_plain(c)) {
                if start < end {
                    self.write(&text[start..end]);
                    start = end;
                }
                if let Some(c) = c {
                    let escaped: Vec<char> = escape(c).chars().collect();
                    self.write(&escaped);
                    start = end + 1;
                }
            }
            if 0 < end
                && end + 1 < text.len()
                && (c == Some(' ') || start >= end)
                && (self.column + end).saturating_sub(start) > WIDTH
                && split
            {
                if start < end {
                    self.write(&text[start..end]);
                    start = end;
                }
                self.write(&['\\']);
                self.write_indent(indent);
                self.whitespace = false;
                self.indention = false;
                if text[start] == ' ' {
                    self.write(&['\\']);
                }
            }
        }
        self.indicator("\"", false);
    }
}

fn escape(c: char) -> String {
    let short = match c {
        '\0' => '0',
        '\x07' => 'a',
        '\x08' => 'b',
        '\t' => 't',
        '\n' => 'n',
        '\x0b' => 'v',
        '\x0c' => 'f',
        '\r' => 'r',
        '\x1b' => 'e',
        '"' => '"',
        '\\' => '\\',
        '\u{85}' => 'N',
        '\u{a0}' => '_',
        '\u{2028}' => 'L',
        '\u{2029}' => 'P',
        _ => {
            let code = c as u32;
            return match code {
                0..=0xff => format!("\\x{code:02X}"),
                0x100..=0xffff => format!("\\u{code:04X}"),
                _ => format!("\\U{code:08X}"),
            };
        }
    };
    format!("\\{short}")
}
