//! The YAML text of a pack (`yaml_text.py`): the gate that Python runs before and after it loads one.
//!
//! `yaml::parse_while` reads a part of YAML without an anchor, an alias, a tag or a merge key, on which Python's two
//! parsers agree. What it does not read refuses here, whether Python takes it or not. Each other bound of the gate is
//! ported, because a pack that Python refuses must never pass.

use unicode_properties::{GeneralCategory, UnicodeGeneralCategory};

use super::UNPORTED;
use crate::derive::value::V;
use crate::derive::yaml_dump::{analyze, scalar, Emitter, INDENT};
use crate::derive::{Derived, Refusal};
use crate::fold;
use crate::protocol::Reason;
use crate::read;
use crate::store::Control;
use crate::yaml::{self, Mode, Y};

const MAX_LINK_OPENINGS_PER_LINE: usize = 10;
const MAX_LINK_OPENINGS_PER_PART: usize = 200;
pub const MAX_LINK_OPENINGS_PER_PACK: usize = 200;
const MAX_LINK_LINE: usize = 8000;
const MAX_BACKTICK_RUN: usize = 32;
const MAX_FLOW_DEPTH: usize = 32;
const MAX_BLOCK_INDENT: usize = 64;
const MAX_NUMBER_CHARS: usize = 64;
/// The most YAML values of a whole file, of a header, and of one string that the page writer reads as YAML.
const MAX_DOCUMENT_VALUES: usize = 8000;
const MAX_HEADER_VALUES: usize = 3000;
const MAX_STRING_VALUES: usize = 500;

/// Go on where the rule holds. Python words an error where it does not.
pub fn holds(rule: bool) -> Result<(), Reason> {
    if rule {
        Ok(())
    } else {
        Err(UNPORTED)
    }
}

/// The places of `[[` that Python's `str.count` finds.
pub fn openings(text: &str) -> usize {
    text.matches("[[").count()
}

/// `yaml_text.load`: a whole file of YAML, which is a mapping.
pub fn load(text: &str, control: &Control) -> Result<Y, Reason> {
    let loaded = gated(text, MAX_DOCUMENT_VALUES, control)?;
    writable(&loaded)?;
    Ok(loaded)
}

/// `yaml_text.frontmatter` for the text of a pack: the header, its text, and the body.
pub fn frontmatter<'t>(text: &'t str, control: &Control) -> Result<(Y, &'t str, &'t str), Reason> {
    // Python reads other line ends than a line feed, and an empty header, in ways of its own.
    holds(read::plain_text(text))?;
    let (header, body) = read::split_frontmatter(text).ok_or(UNPORTED)?;
    let front = gated(header, MAX_HEADER_VALUES, control)?;
    if let Y::Map(entries) = &front {
        holds(entries.iter().all(|(key, _)| field_key(key)))?;
    }
    writable(&front)?;
    Ok((front, header, body))
}

/// `yaml_text.refuse_expansion`, the load and `yaml_text.require_tree`.
fn gated(text: &str, limit: usize, control: &Control) -> Result<Y, Reason> {
    holds(shallow(text) && short_numbers(text) && read::plain_text(text) && !text.split('\n').any(asks_in_flow))?;
    let live = || !control.late();
    let loaded = yaml::parse_while(text, Mode::Frontmatter, &live).map_err(|_| control.refusal(UNPORTED))?;
    let (values, depth) = size(&loaded);
    holds(values <= limit && depth <= MAX_FLOW_DEPTH && finite(&loaded))?;
    Ok(loaded)
}

/// Whether a question mark may stand in a flow collection of the line, which one of Python's parsers ends a value at.
fn asks_in_flow(line: &str) -> bool {
    line.find(['[', '{']).is_some_and(|at| line[at..].contains('?'))
}

/// `yaml_text.require_writable`, `require_decoded_shape` and `refuse_expanding_strings` for each loaded text.
fn writable(loaded: &Y) -> Result<(), Reason> {
    let mut texts = Vec::new();
    strings(loaded, true, &mut texts);
    let mut links = 0;
    for text in texts {
        holds(text.chars().all(visible) && !expands(text))?;
        links += shape(text)?;
    }
    holds(links <= MAX_LINK_OPENINGS_PER_PART)
}

/// How many YAML values a loaded value was written with, a key among them, and how deep its collections nest.
fn size(value: &Y) -> (usize, usize) {
    let of = |(values, depth): (usize, usize), child: &Y, keys: usize| {
        let (more, deeper) = size(child);
        (values + keys + more, depth.max(deeper + 1))
    };
    match value {
        Y::Seq(items) => items.iter().fold((1, 1), |total, item| of(total, item, 0)),
        Y::Map(entries) => entries.iter().fold((1, 1), |total, (_, child)| of(total, child, 1)),
        _ => (1, 0),
    }
}

fn finite(value: &Y) -> bool {
    match value {
        Y::Float(number) => number.is_finite(),
        Y::Seq(items) => items.iter().all(finite),
        Y::Map(entries) => entries.iter().all(|(_, child)| finite(child)),
        _ => true,
    }
}

/// `yaml_text.strings`: each text of a loaded value, and each key of a mapping when `keys`.
pub fn strings<'a>(value: &'a Y, keys: bool, found: &mut Vec<&'a str>) {
    match value {
        Y::Str(text) => found.push(text),
        Y::Seq(items) => items.iter().for_each(|item| strings(item, keys, found)),
        Y::Map(entries) => {
            for (key, child) in entries {
                if keys {
                    found.push(key);
                }
                strings(child, keys, found);
            }
        }
        _ => {}
    }
}

/// `yaml_text.require_plain_text`.
pub fn require_plain_text(text: &str) -> Result<(), Reason> {
    let hidden = |c: char| {
        matches!(c, '\u{feff}' | '\u{e0000}'..='\u{e007f}' | '\u{61c}' | '\u{200e}' | '\u{200f}'
            | '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
    };
    holds(!text.contains(hidden) && shape(text)? <= MAX_LINK_OPENINGS_PER_PART)
}

/// `yaml_text._shape`: how many links the text opens. A shape that costs a reader too much refuses.
fn shape(text: &str) -> Result<usize, Reason> {
    let mut found = 0;
    for line in text.split('\n') {
        let count = openings(line);
        holds(count <= MAX_LINK_OPENINGS_PER_LINE && (count == 0 || line.chars().count() <= MAX_LINK_LINE))?;
        found += count;
    }
    holds(!text.contains(&"`".repeat(MAX_BACKTICK_RUN + 1)))?;
    Ok(found)
}

/// `yaml_text.require_shallow`.
fn shallow(text: &str) -> bool {
    let (mut depth, mut deepest, mut indent) = (0usize, 0, 0);
    for character in text.chars() {
        match character {
            '[' | '{' => depth += 1,
            ']' | '}' => depth = depth.saturating_sub(1),
            _ => {}
        }
        deepest = deepest.max(depth);
    }
    // `str.splitlines`. A line of spaces between the two characters of `\r\n` counts for nothing.
    let ends = |c: char| matches!(c, '\n'..='\r' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}');
    for line in text.split(ends).filter(|line| !line.chars().all(fold::is_space)) {
        let mut rest = line.trim_start_matches([' ', '\t']);
        indent = indent.max(line.len() - rest.len());
        let mut chain = 0;
        while rest.starts_with("- ") || rest.starts_with("? ") {
            chain += 1;
            rest = rest[2..].trim_start_matches(' ');
        }
        deepest = deepest.max(chain);
    }
    deepest <= MAX_FLOW_DEPTH && indent <= MAX_BLOCK_INDENT
}

/// Whether the text surely holds no number that is longer than Python takes. A long run of the characters of numbers
/// counts as one, whatever it is.
fn short_numbers(text: &str) -> bool {
    let of_number = |c: char| c.is_ascii_hexdigit() || matches!(c, '_' | '.' | ':' | '+' | '-' | 'x' | 'X');
    text.split(|c| !of_number(c))
        .all(|run| run.len() <= MAX_NUMBER_CHARS || !run.contains(|c: char| c.is_ascii_digit()))
}

/// A character that `yaml_text.require_writable` lets a value hold, and that each Python knows.
fn visible(character: char) -> bool {
    character != '\t'
        && fold::settled(character)
        && match character.general_category() {
            GeneralCategory::Format => false,
            GeneralCategory::Control => fold::is_space(character),
            _ => true,
        }
}

/// Whether the page writer, which reads each text as YAML, might build more from this one than it holds
/// (`yaml_text.refuse_expanding_strings`). A text that is no YAML builds nothing.
fn expands(text: &str) -> bool {
    if !short_numbers(text) || !shallow(text) {
        return true;
    }
    // One plain scalar on one line, in which each mark is a letter like any other.
    let plain = text.starts_with(char::is_alphanumeric)
        && !text.contains(|c| matches!(c, '\n'..='\r' | '\u{85}' | '\u{2028}' | '\u{2029}'))
        && ![": ", " #"].iter().any(|mark| text.contains(mark))
        && !text.ends_with(':');
    if plain {
        return false;
    }
    if text.contains(['&', '*', '!', '%']) || text.contains("<<") {
        return true;
    }
    // Each value but the first follows a mark, and each collection opens with one.
    let mut opened = 0;
    let mut characters = text.chars().peekable();
    while let Some(character) = characters.next() {
        opened += usize::from(match character {
            ':' | '[' | '{' => true,
            '-' | '?' => characters.peek().is_none_or(|next| fold::is_space(*next)),
            _ => false,
        });
    }
    opened > MAX_FLOW_DEPTH || 3 * (opened + text.matches(',').count() + 1) > MAX_STRING_VALUES
}

/// `yaml_text._FIELD_KEY`, and a key that reads back as the same text.
fn field_key(key: &str) -> bool {
    key.len() <= 64
        && key.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
        && key.bytes().all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'.' | b'-'))
        && matches!(yaml::resolve(key), Ok(Y::Str(text)) if text == key)
}

/// `yaml_text.field_path` for a key.
pub fn field_path(parent: &str, field: &str) -> String {
    if parent.is_empty() { field.to_owned() } else { format!("{parent}.{field}") }
}

/// `yaml_text.dump`: a mapping with its keys in their own order.
pub fn dump(value: &V) -> Derived<String> {
    let V::Map(_) = value else { return Err(Refusal("yaml document that is no mapping")) };
    let mut emitter = Emitter { out: String::new(), column: 0, whitespace: true, indention: true, unicode: true };
    node(&mut emitter, value, None, false)?;
    emitter.write_indent(0);
    Ok(emitter.out)
}

/// `Emitter::node`, which sorts the keys of a mapping.
fn node(emitter: &mut Emitter, value: &V, indent: Option<usize>, value_of_key: bool) -> Derived<()> {
    match value {
        V::Seq(items) if !items.is_empty() => {
            let indentless = value_of_key && !emitter.indention;
            let inner = indent.map_or(0, |indent| if indentless { indent } else { indent + INDENT });
            for item in items {
                emitter.write_indent(inner);
                emitter.nested_indicator("-");
                node(emitter, item, Some(inner), false)?;
            }
        }
        V::Map(entries) if !entries.is_empty() => {
            let inner = indent.map_or(0, |indent| indent + INDENT);
            for (key, value) in entries {
                emitter.write_indent(inner);
                let (text, tag, implicit) = scalar(key)?;
                let text: Vec<char> = text.chars().collect();
                let analysis = analyze(&text, true);
                if text.is_empty() || analysis.multiline || text.len() + tag >= 128 {
                    return Err(Refusal("yaml key that is not simple"));
                }
                emitter.scalar(&text, &analysis, implicit, inner + INDENT, false);
                emitter.indicator(":", false);
                node(emitter, value, Some(inner), true)?;
            }
        }
        _ => emitter.node(value, indent, value_of_key)?,
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, Instant};

    fn control() -> Control {
        Control::until(Instant::now() + Duration::from_secs(60))
    }

    fn header(front: &str) -> bool {
        frontmatter(&format!("---\n{front}\n---\n"), &control()).is_ok()
    }

    #[test]
    fn a_header_is_read_from_a_text_of_the_common_shape_alone() {
        for (text, body) in [
            ("---\na: 1\n---\n\nText\n", "Text\n"),
            ("---\na: 1\n---\nText", "Text"),
            ("---\na: 1\n---\n", ""),
            ("---\na: 1\n---", ""),
        ] {
            assert_eq!(frontmatter(text, &control()).unwrap().2, body, "{text:?}");
        }
        for text in [
            "",
            "a: 1\n",
            "---\n---\n",
            "---\n\n---\n",
            "---\na: 1\n",
            "---\r\na: 1\r\n---\r\n",
            "\u{feff}---\na: 1\n---\n",
            "---\na: 1\n---\nText\r\n",
        ] {
            assert_eq!(frontmatter(text, &control()).err(), Some(UNPORTED), "{text:?}");
        }
        assert_eq!(frontmatter("---\na: 1\n---\n", &Control::after(0)).err(), Some(Reason::Deadline));
    }

    #[test]
    fn each_bound_of_the_gate_holds_at_the_bound_and_not_above() {
        let nested = |depth: usize| format!("a: {}{}", "[".repeat(depth), "]".repeat(depth));
        assert!(header(&nested(30)) && !header(&nested(33)));
        // The header itself is the first level.
        let depth = |depth: usize| header(&format!("a: {}1{}", "[".repeat(depth), "]".repeat(depth)));
        assert!(depth(31) && !depth(32));
        let indent = |spaces: usize| header(&format!("list:\n{}b: 1", " ".repeat(spaces)));
        assert!(indent(64) && !indent(65));
        // The mapping, its key and the list are three values.
        let values = |count: usize| header(&format!("a: [{}]", vec!["b"; count].join(",")));
        assert!(values(2997) && !values(2998));
        let whole = |count: usize| load(&format!("a: [{}]\n", vec!["b"; count].join(",")), &control()).is_ok();
        assert!(whole(7997) && !whole(7998));
        let links = |count: usize| require_plain_text(&"[[".repeat(count)).is_ok();
        assert!(links(10) && !links(11));
        let part = |lines: usize| require_plain_text(&format!("{}\n", "[[a]] ".repeat(10)).repeat(lines)).is_ok();
        assert!(part(20) && !part(21));
        let line = |length: usize| require_plain_text(&format!("[[{}", "õ".repeat(length))).is_ok();
        assert!(line(7998) && !line(7999));
        assert!(require_plain_text(&"a".repeat(9000)).is_ok());
        let ticks = |count: usize| require_plain_text(&"`".repeat(count)).is_ok();
        assert!(ticks(32) && !ticks(33));
        let number = |digits: usize| header(&format!("a: 1.{}", "0".repeat(digits)));
        assert!(number(62) && !number(63));
        let key = |length: usize| header(&format!("{}: 1", "k".repeat(length)));
        assert!(key(64) && !key(65));
    }

    #[test]
    fn a_text_that_a_reader_or_a_writer_reads_otherwise_is_refused() {
        for front in [
            "a: 1",
            "a: 'x: y'",
            "a: \"- one\"",
            "a: Hammers & saws!",
            "a: '@books'",
            "a: '[[@books]]'",
            "a: 2026-01-02",
            "a: yes",
            "a: 0x1F",
            "a_b.c-d: 1",
            "a: {b c: 1}",
            "# note\na: 1\n\nb: 2",
        ] {
            assert!(header(front), "{front}");
        }
        // The marks of links that only a loaded value shows.
        let links = format!("a: \"{}\"", "\\x5b".repeat(22));
        for front in [
            "a: &x 1", "a: *x", "a: !!str 1", "<<: {b: 1}", "a: .nan", "a: .inf", "yes: 1", "on: 1", "\"true\": 1", "\"null\": 1",
            "1: 1", "'2026-01-01': 1", "a b: 1", "-a: 1", "õ: 1", "a: \"b\\tc\"", "a: \"\\u200b\"", "a: \"\\a\"", "a: \"\\ufeff\"",
            "a: '&x [1]'", "a: 'z: &x [1]'", "a: '*x'", "a: '!!set {b}'", "a: '<<'", "a: 1\na: 2", "list:\n- 1\n\n- &x 2", "a\n",
            "a: [b", "a: [b?c]", "a: {b: c?}", "list:\n\tb: 1",
            &links,
        ] {
            assert!(!header(front), "{front}");
        }
        for hidden in ['\u{feff}', '\u{e0041}', '\u{61c}', '\u{200e}', '\u{202e}', '\u{2069}'] {
            assert!(require_plain_text(&format!("a{hidden}b")).is_err(), "{hidden:?}");
        }
        let texts = |items: usize| expands(&format!("[{}]", vec!["a"; items].join(",")));
        assert!(!texts(100) && texts(600), "a text of many values");
        assert!(expands(&"list:\n ".repeat(33)), "a text that nests by its lines");
        assert!(expands(&":".repeat(65).replace(':', "1:")) && !expands("a: b, c - d"));
    }
}
