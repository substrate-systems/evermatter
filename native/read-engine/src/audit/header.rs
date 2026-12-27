//! A page's header as Python's two parses read it: the lenient one that gives a page its fields, and the strict one
//! that names what is wrong with it (`vault.parse_frontmatter`).
//!
//! `yaml.rs` refuses a header that Python cannot parse, and also many that Python can. Three faults are certain from
//! the text alone. Every other header that `yaml.rs` refuses goes back to Python.

use crate::json;
use crate::protocol::Reason;
use crate::yaml::{self, Y};

#[derive(Debug, PartialEq)]
pub struct Header {
    /// The fields, or an empty mapping for a header that does not parse.
    pub front: Y,
    /// Whether the lenient parse gave a mapping.
    pub valid: bool,
    /// Why the strict parse refuses the header, in Python's words.
    pub problem: Option<String>,
}

impl Default for Header {
    /// The header of a page that has none.
    fn default() -> Header {
        Header { front: Y::Map(Vec::new()), valid: true, problem: None }
    }
}

/// Read a header without its fences, with one kind of line end.
pub fn read(text: &str, live: &dyn Fn() -> bool) -> Result<Header, Reason> {
    // Both loaders refuse such a character wherever it stands, before they read a key.
    if text.chars().any(|c| (c.is_control() && !matches!(c, '\n' | '\t' | '\r' | '\u{85}')) || matches!(c, '\u{fffe}' | '\u{ffff}')) {
        return Err(Reason::PageUnported);
    }
    let lines: Vec<&str> = text.split('\n').collect();
    if lines.iter().all(|line| blank(line)) && !text.contains(['\t', '\u{85}', '\u{2028}', '\u{2029}', '\u{feff}']) {
        return Ok(Header::default());
    }
    match parse(text, live)? {
        Some(front) => Ok(Header { front, valid: true, problem: None }),
        None => faulty(&lines, live),
    }
}

/// The mapping, or none for a text that `yaml.rs` does not read.
fn parse(text: &str, live: &dyn Fn() -> bool) -> Result<Option<Y>, Reason> {
    match yaml::parse_while(text, live) {
        Ok(front) => Ok(Some(front)),
        Err(yaml::STOPPED) => Err(Reason::Deadline),
        Err(_) => Ok(None),
    }
}

/// A header whose fault this port names. Each entry at the first column is read alone: what stands before a fault must
/// be whole, or Python would stop at another one.
fn faulty(lines: &[&str], live: &dyn Fn() -> bool) -> Result<Header, Reason> {
    let starts: Vec<usize> = (0..lines.len()).filter(|&at| starts_entry(lines[at])).collect();
    // What stands above the first entry must be blank or a comment, or it belongs to none.
    let first = *starts.first().ok_or(Reason::PageUnported)?;
    if !lines[..first].iter().all(|line| blank(line)) {
        return Err(Reason::PageUnported);
    }
    let mut entries: Vec<(String, Y)> = Vec::new();
    let mut repeated = None;
    for (at, &start) in starts.iter().enumerate() {
        let end = starts.get(at + 1).copied().unwrap_or(lines.len());
        let Some(Y::Map(entry)) = parse(&lines[start..end].join("\n"), live)? else {
            let line = broken(lines, at == 0, start, end).ok_or(Reason::PageUnported)?;
            return Ok(Header {
                front: Y::Map(Vec::new()),
                valid: false,
                problem: Some(format!("frontmatter is not valid safe YAML at line {}", line + 2)),
            });
        };
        for (key, value) in entry {
            match entries.iter_mut().find(|(held, _)| *held == key) {
                // Python's mapping keeps the place of the first and the value of the last.
                Some((_, held)) => {
                    *held = value;
                    repeated.get_or_insert(start);
                }
                None => entries.push((key, value)),
            }
        }
    }
    // Each entry alone can be read, and all of them together only fail by a key that comes twice.
    let line = repeated.ok_or(Reason::PageUnported)?;
    Ok(Header {
        front: Y::Map(entries),
        valid: true,
        problem: Some(format!("frontmatter contains a duplicate key at line {}", line + 2)),
    })
}

/// A line that holds nothing, or a comment alone.
fn blank(line: &str) -> bool {
    let text = line.trim_start_matches(' ');
    text.is_empty() || text.starts_with('#')
}

fn starts_entry(line: &str) -> bool {
    !line.is_empty() && !line.starts_with([' ', '#']) && line != "-" && !line.starts_with("- ")
}

/// The line, from 0, at which both loaders stop in the entry from `start` to `end`: a plain value with a second colon,
/// or a line of words without one.
fn broken(lines: &[&str], first: bool, start: usize, end: usize) -> Option<usize> {
    let line = lines[start];
    if lines[start..].iter().any(|line| line.contains(['\t', '\r', '\u{85}', '\u{2028}', '\u{2029}', '\u{feff}'])) {
        return None;
    }
    let plain = |text: &str| text.starts_with(|c: char| c.is_ascii_alphanumeric());
    let words = &line[..line.find(" #").unwrap_or(line.len())];
    if !plain(line) || line.len() > 1000 {
        return None;
    }
    if words.contains(": ") || words.ends_with(':') {
        let (_, value) = yaml::split_key(line).ok()?;
        let value = value.trim_start_matches(' ');
        let value = &value[..value.find(" #").unwrap_or(value.len())];
        return (plain(value) && (value.contains(": ") || value.trim_end_matches(' ').ends_with(':'))).then_some(start);
    }
    // Python looks for the colon up to the next line that holds something.
    (!first && words.len() == line.len() && start + 1 == end && end < lines.len()).then_some(end)
}

/// Python's `str()` of a scalar.
pub fn text_of(value: &Y) -> Result<String, Reason> {
    match value {
        Y::Str(text) => Ok(text.clone()),
        Y::Int(number) => Ok(number.to_string()),
        Y::Float(number) => Ok(json::float_repr(*number)),
        Y::Bool(true) => Ok("True".to_owned()),
        Y::Bool(false) => Ok("False".to_owned()),
        // A date alone is written as it is read, and a time of day is not.
        Y::Time(date) if date.len() == 10 => Ok(date.clone()),
        _ => Err(Reason::PageUnported),
    }
}

/// Python's truth of a value.
pub fn holds(value: Option<&Y>) -> bool {
    match value {
        None | Some(Y::Null | Y::Bool(false) | Y::Int(0)) => false,
        Some(Y::Float(number)) => *number != 0.0,
        Some(Y::Str(text)) => !text.is_empty(),
        Some(Y::Seq(items)) => !items.is_empty(),
        Some(Y::Map(entries)) => !entries.is_empty(),
        Some(Y::Bool(true) | Y::Int(_) | Y::Time(_)) => true,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seen(text: &str) -> Option<(String, bool, Option<String>)> {
        let header = read(text, &|| true).ok()?;
        let mut front = String::new();
        header.front.to_json().write_compact(&mut front, false);
        Some((front, header.valid, header.problem))
    }

    /// The expected fields, validity and words are those of `vault.parse_frontmatter`.
    #[test]
    fn a_fault_is_named_as_python_names_it() {
        let twice = |line: usize| Some(format!("frontmatter contains a duplicate key at line {line}"));
        let broken = |line: usize| Some(format!("frontmatter is not valid safe YAML at line {line}"));
        for (text, front, valid, problem) in [
            ("", "{}", true, None),
            ("# only a note\n", "{}", true, None),
            ("a: 1\nb: 2\na: 3", r#"{"a":3,"b":2}"#, true, twice(4)),
            ("tags:\n\n- x\n\ntags: [y]", r#"{"tags":["y"]}"#, true, twice(6)),
            ("title: Saw: a guide\nb: 1", "{}", false, broken(2)),
            ("a: 1\ntitle: note:", "{}", false, broken(3)),
            ("a: 1\nwords\n\n# c\nb: 1", "{}", false, None),
            ("a: 1\nwords\nb: 1", "{}", false, broken(4)),
        ] {
            match (valid, &problem) {
                (false, None) => assert_eq!(seen(text), None, "{text:?}"),
                _ => assert_eq!(seen(text), Some((front.to_owned(), valid, problem)), "{text:?}"),
            }
        }
    }

    /// Python gives other words, or another line, or reads the header after all.
    #[test]
    fn every_other_fault_goes_back() {
        for text in ["a: &x 1\nb: *x", "a: 'open", "a: 1\n\tb: 2", "words", "a: \u{7}", "a: 1\n  b: 2", "a: {x: 1, x: 2}", "a: [1\nb: 2: 3", "- a"] {
            assert_eq!(seen(text), None, "{text:?}");
        }
    }
}
