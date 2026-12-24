//! `yaml.safe_dump(value, sort_keys=True, allow_unicode=True)`, whose text a version of a page is a hash over.
//!
//! The steps and their names are PyYAML's own (`yaml/emitter.py`). A text that it would write in a way that is not
//! followed here refuses.

use crate::json::float_repr;
use crate::protocol::Reason;
use crate::yaml::{self, Y};

const BEST_WIDTH: usize = 80;
const BEST_INDENT: usize = 2;
/// A key from this length on stands on a line of its own. `!!str` counts too.
const LONGEST_KEY: usize = 128 - 5;

pub fn safe_dump(value: &Y) -> Result<String, Reason> {
    let mut emitter = Emitter { out: String::new(), column: 0, whitespace: true, indention: true, indent: None };
    emitter.node(value, false)?;
    emitter.write_indent();
    Ok(emitter.out)
}

struct Emitter {
    out: String,
    column: usize,
    whitespace: bool,
    indention: bool,
    indent: Option<usize>,
}

enum Style {
    Plain,
    Single,
    Double,
}

fn is_break(c: char) -> bool {
    matches!(c, '\n' | '\u{85}' | '\u{2028}' | '\u{2029}')
}

fn is_blank(c: char) -> bool {
    is_break(c) || matches!(c, '\0' | ' ' | '\t' | '\r')
}

impl Emitter {
    fn node(&mut self, value: &Y, in_map: bool) -> Result<(), Reason> {
        match value {
            Y::Null => self.scalar("null", &Style::Plain, true),
            Y::Bool(value) => self.scalar(if *value { "true" } else { "false" }, &Style::Plain, true),
            Y::Int(value) => self.scalar(&value.to_string(), &Style::Plain, true),
            Y::Float(value) => self.scalar(&float(*value), &Style::Plain, true),
            Y::Time(at) => self.scalar(&super::python_time(at), &Style::Plain, true),
            Y::Str(text) => self.scalar(text, &style(text, false), true),
            Y::Seq(items) if items.is_empty() => self.empty("[", "]"),
            Y::Map(entries) if entries.is_empty() => self.empty("{", "}"),
            Y::Seq(items) => {
                let outer = self.increase_indent(false, in_map && !self.indention);
                for item in items {
                    self.write_indent();
                    self.write_indicator("-", true, false, true);
                    self.node(item, false)?;
                }
                self.indent = outer;
            }
            Y::Map(entries) => {
                let outer = self.increase_indent(false, false);
                let mut entries: Vec<&(String, Y)> = entries.iter().collect();
                entries.sort_by(|left, right| left.0.cmp(&right.0));
                for (key, value) in entries {
                    if key.is_empty() || key.contains(is_break) || key.chars().count() >= LONGEST_KEY {
                        return Err(Reason::PageUnported);
                    }
                    self.write_indent();
                    self.scalar(key, &style(key, true), false);
                    self.write_indicator(":", false, false, false);
                    self.node(value, true)?;
                }
                self.indent = outer;
            }
        }
        Ok(())
    }

    fn increase_indent(&mut self, flow: bool, indentless: bool) -> Option<usize> {
        let outer = self.indent;
        self.indent = match outer {
            None => Some(if flow { BEST_INDENT } else { 0 }),
            Some(indent) if indentless => Some(indent),
            Some(indent) => Some(indent + BEST_INDENT),
        };
        outer
    }

    fn empty(&mut self, open: &str, close: &str) {
        self.write_indicator(open, true, true, false);
        self.write_indicator(close, false, false, false);
    }

    fn scalar(&mut self, text: &str, style: &Style, split: bool) {
        let outer = self.increase_indent(true, false);
        let characters: Vec<char> = text.chars().collect();
        match style {
            Style::Plain => self.write_plain(&characters, split),
            Style::Single => self.write_single_quoted(&characters, split),
            Style::Double => self.write_double_quoted(&characters, split),
        }
        self.indent = outer;
    }

    fn write(&mut self, characters: &[char]) {
        self.column += characters.len();
        self.out.extend(characters);
    }

    fn write_indicator(&mut self, indicator: &str, need_whitespace: bool, whitespace: bool, indention: bool) {
        if !self.whitespace && need_whitespace {
            self.write(&[' ']);
        }
        self.whitespace = whitespace;
        self.indention = self.indention && indention;
        self.column += indicator.len();
        self.out.push_str(indicator);
    }

    fn write_indent(&mut self) {
        let indent = self.indent.unwrap_or(0);
        if !self.indention || self.column > indent || (self.column == indent && !self.whitespace) {
            self.write_line_break('\n');
        }
        if self.column < indent {
            self.whitespace = true;
            self.write(&vec![' '; indent - self.column]);
        }
    }

    fn write_line_break(&mut self, with: char) {
        self.whitespace = true;
        self.indention = true;
        self.column = 0;
        self.out.push(with);
    }

    /// A plain text never holds a line break: `style` quotes one that does.
    fn write_plain(&mut self, text: &[char], split: bool) {
        if text.is_empty() {
            return;
        }
        if !self.whitespace {
            self.write(&[' ']);
        }
        self.whitespace = false;
        self.indention = false;
        let (mut start, mut spaces) = (0, false);
        for end in 0..=text.len() {
            let ch = text.get(end).copied();
            if spaces {
                if ch != Some(' ') {
                    if start + 1 == end && self.column > BEST_WIDTH && split {
                        self.write_indent();
                        self.whitespace = false;
                        self.indention = false;
                    } else {
                        self.write(&text[start..end]);
                    }
                    start = end;
                }
            } else if ch.is_none_or(|ch| ch == ' ') {
                self.write(&text[start..end]);
                start = end;
            }
            spaces = ch == Some(' ');
        }
    }

    fn write_single_quoted(&mut self, text: &[char], split: bool) {
        self.write_indicator("'", true, false, false);
        let (mut start, mut spaces, mut breaks) = (0, false, false);
        for end in 0..=text.len() {
            let ch = text.get(end).copied();
            if spaces {
                if ch != Some(' ') {
                    if start + 1 == end && self.column > BEST_WIDTH && split && start != 0 && end != text.len() {
                        self.write_indent();
                    } else {
                        self.write(&text[start..end]);
                    }
                    start = end;
                }
            } else if breaks {
                if !ch.is_some_and(is_break) {
                    if text[start] == '\n' {
                        self.write_line_break('\n');
                    }
                    for with in &text[start..end] {
                        self.write_line_break(*with);
                    }
                    self.write_indent();
                    start = end;
                }
            } else if ch.is_none_or(|ch| ch == ' ' || ch == '\'' || is_break(ch)) && start < end {
                self.write(&text[start..end]);
                start = end;
            }
            if ch == Some('\'') {
                self.write(&['\'', '\'']);
                start = end + 1;
            }
            if let Some(ch) = ch {
                spaces = ch == ' ';
                breaks = is_break(ch);
            }
        }
        self.write_indicator("'", false, false, false);
    }

    fn write_double_quoted(&mut self, text: &[char], split: bool) {
        self.write_indicator("\"", true, false, false);
        let mut start = 0;
        for end in 0..=text.len() {
            let ch = text.get(end).copied();
            if ch.is_none_or(escaped) {
                if start < end {
                    self.write(&text[start..end]);
                    start = end;
                }
                if let Some(ch) = ch {
                    self.write(&escape(ch).chars().collect::<Vec<_>>());
                    start = end + 1;
                }
            }
            let inside = 0 < end && end + 1 < text.len();
            if inside && (ch == Some(' ') || start >= end) && split {
                // The distance is negative after an escape, which counts one character past itself.
                if self.column + end > BEST_WIDTH + start {
                    if start < end {
                        self.write(&text[start..end]);
                        start = end;
                    }
                    self.write(&['\\']);
                    self.write_indent();
                    self.whitespace = false;
                    self.indention = false;
                    if text[start] == ' ' {
                        self.write(&['\\']);
                    }
                }
            }
        }
        self.write_indicator("\"", false, false, false);
    }
}

fn escaped(c: char) -> bool {
    matches!(c, '"' | '\\' | '\u{85}' | '\u{2028}' | '\u{2029}' | '\u{feff}')
        || !matches!(c, ' '..='~' | '\u{a0}'..='\u{d7ff}' | '\u{e000}'..='\u{fffd}')
}

fn escape(c: char) -> String {
    let short = match c {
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
            return match c as u32 {
                code @ 0..=0xff => format!("\\x{code:02X}"),
                code @ 0x100..=0xffff => format!("\\u{code:04X}"),
                code => format!("\\U{code:08X}"),
            }
        }
    };
    format!("\\{short}")
}

/// `SafeRepresenter.represent_float`.
fn float(value: f64) -> String {
    let text = match float_repr(value).as_str() {
        "nan" => ".nan".to_owned(),
        "inf" => ".inf".to_owned(),
        "-inf" => "-.inf".to_owned(),
        text => text.to_owned(),
    };
    if !text.contains('.') && text.contains('e') { text.replacen('e', ".0e", 1) } else { text }
}

/// `Emitter.analyze_scalar` and `choose_scalar_style` for a text outside any flow collection.
fn style(text: &str, key: bool) -> Style {
    let characters: Vec<char> = text.chars().collect();
    let (Some(first), Some(last)) = (characters.first(), characters.last()) else { return Style::Single };
    let blank_after = |at: usize| characters.get(at + 1).is_none_or(|c| is_blank(*c));
    let mut indicators = text.starts_with("---")
        || text.starts_with("...")
        || "#,[]{}&*!|>'\"%@`".contains(*first)
        || (matches!(first, '?' | ':' | '-') && blank_after(0));
    let (mut multiline, mut special, mut break_space, mut space_break) = (false, false, false, false);
    for (at, &c) in characters.iter().enumerate() {
        let before = at.checked_sub(1).map(|before| characters[before]);
        indicators |= at > 0 && ((c == ':' && blank_after(at)) || (c == '#' && before.is_some_and(is_blank)));
        multiline |= is_break(c);
        // `allow_unicode` takes every character that prints, but the last of all.
        special |= !matches!(c, '\n' | ' '..='~' | '\u{85}' | '\u{a0}'..='\u{d7ff}' | '\u{e000}'..='\u{fffd}' | '\u{10000}'..='\u{10fffe}')
            || c == '\u{feff}';
        break_space |= c == ' ' && before.is_some_and(is_break);
        space_break |= is_break(c) && before == Some(' ');
    }
    let edged = |c: char| c == ' ' || is_break(c);
    let plain = !(indicators || multiline || special || break_space || space_break || edged(*first) || edged(*last));
    // A text that reads as another type, or as none, is quoted.
    if plain && matches!(yaml::resolve(text), Ok(Y::Str(_))) {
        return Style::Plain;
    }
    if break_space || space_break || special || (key && multiline) { Style::Double } else { Style::Single }
}
