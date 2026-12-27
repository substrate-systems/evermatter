//! The change of the page's text: one value comes into one list of one entry, or goes from the lists that hold it
//! (`_with_value`, `_without_value`). Every other byte stays, and the text is read again to prove that nothing else that it
//! says changed (`_require_only_the_lists_changed`).

use std::ops::Range;

use super::nodes::{Kind as Form, Node};
use super::registry::Registry;
use super::target::Target;
use crate::note::{back, require};
use crate::protocol::Reason::PageUnported;
use crate::save::Refusal;
use crate::yaml::{self, Y};

/// No line of a list in brackets gets near the width at which `_flow` would fold it.
const MAX_FLOW: usize = 1 << 15;

/// The one change that a bind or an unbind makes. A plan holds it in place of a text, and the commit makes the text from the
/// bytes that it finds.
#[derive(Clone)]
pub struct Edit {
    pub target: Target,
    /// The projects whose lists change.
    pub projects: Vec<String>,
    /// Whether the value comes in. It goes otherwise.
    pub is_put: bool,
}

/// The place of the value in the page, without the target's own path, which only a reply may show.
impl std::fmt::Debug for Edit {
    fn fmt(&self, to: &mut std::fmt::Formatter) -> std::fmt::Result {
        write!(to, "Edit({}, {:?}, {})", self.target.kind.field(), self.projects, self.is_put)
    }
}

impl PartialEq for Edit {
    fn eq(&self, other: &Edit) -> bool {
        (self.target.kind, &self.target.value, &self.projects, self.is_put)
            == (other.target.kind, &other.target.value, &other.projects, other.is_put)
    }
}

impl Eq for Edit {}

impl Edit {
    /// The page's text after the change.
    pub fn made(&self, text: &str) -> Result<String, Refusal> {
        let before = Registry::read(text)?;
        let mut edited = text.to_owned();
        for project in &self.projects {
            let read = Registry::read(&edited)?;
            edited = if self.is_put {
                with_value(&edited, &read, project, &self.target)?
            } else {
                without_value(&edited, &read, project, &self.target)?
            };
        }
        self.require_only_the_lists_changed(&before, &Registry::read(&edited)?)?;
        Ok(edited)
    }

    fn require_only_the_lists_changed(&self, before: &Registry, after: &Registry) -> Result<(), Refusal> {
        let (kind, value) = (self.target.kind, &self.target.value);
        require(!self.projects.is_empty() && before.equals_but(after, &self.projects, kind.field()), PageUnported)?;
        for project in &self.projects {
            let mut expected = before.listed(project, kind)?;
            let is_listed = expected.contains(value);
            require(is_listed != self.is_put, PageUnported)?;
            if self.is_put {
                expected.push(value.clone());
            } else {
                expected.retain(|listed| listed != value);
            }
            require(after.has(project) && after.listed(project, kind)? == expected, PageUnported)?;
        }
        Ok(())
    }
}

/// `text` with `put` in place of `at`.
fn spliced(text: &str, at: Range<usize>, put: &str) -> String {
    [&text[..at.start], put, &text[at.end..]].concat()
}

fn line_start(text: &str, at: usize) -> usize {
    text[..at].rfind('\n').map_or(0, |end| end + 1)
}

/// The place after the line end of the line that holds `at`, or the end of the text for a last line without one.
fn line_end(text: &str, at: usize) -> usize {
    text[at..].find('\n').map_or(text.len(), |end| at + end + 1)
}

/// A new line behind the line that holds `after`.
fn with_line(text: &str, after: usize, line: &str) -> String {
    let at = line_end(text, after);
    let lead = if text[..at].ends_with('\n') { "" } else { newline(text) };
    spliced(text, at..at, &format!("{lead}{line}"))
}

fn newline(text: &str) -> &'static str {
    if text.contains("\r\n") { "\r\n" } else { "\n" }
}

fn leaf_end(node: &Node) -> Result<usize, Refusal> {
    node.leaf_end().ok_or_else(|| back(PageUnported))
}

/// The items of a block list that has some.
fn block_items(node: &Node) -> Option<&[Node]> {
    match &node.kind {
        Form::List { items, is_flow: false } if !items.is_empty() => Some(items),
        _ => None,
    }
}

fn with_value(text: &str, read: &Registry, project: &str, target: &Target) -> Result<String, Refusal> {
    let (field, value, newline) = (target.kind.field(), &target.value, newline(text));
    let entry = read.entry(project)?;
    let Some((_, node)) = entry.pair(field) else {
        // The first key of the entry stands where the mapping begins.
        let indent = &text[line_start(text, entry.at.start)..entry.at.start];
        let line = format!("{indent}{field}:{newline}{indent}  - {value}{newline}");
        return Ok(with_line(text, leaf_end(entry)?, &line));
    };
    if let Some(items) = block_items(node) {
        let line = &text[line_start(text, items[0].at.start)..];
        let indent = &line[..line.len() - line.trim_start_matches(' ').len()];
        return Ok(with_line(text, leaf_end(node)?, &format!("{indent}- {value}{newline}")));
    }
    // A list in brackets, a single value or an empty field: the whole value is written again as a list in brackets.
    let mut items = read.written(project, target.kind);
    items.push(value);
    let gap = if node.at.is_empty() { " " } else { "" };
    Ok(spliced(text, node.at.clone(), &format!("{gap}{}", flow(&items)?)))
}

fn without_value(text: &str, read: &Registry, project: &str, target: &Target) -> Result<String, Refusal> {
    let Some((key, node)) = read.entry(project)?.pair(target.kind.field()) else { return Ok(text.to_owned()) };
    let key_line = line_start(text, key.at.start);
    if let Some(items) = block_items(node) {
        let mut doomed = Vec::new();
        for item in items {
            if item.text().map_or(Ok(false), |written| target.matches(written))? {
                doomed.push(item);
            }
        }
        if doomed.len() == items.len() {
            return Ok(spliced(text, key_line..line_end(text, leaf_end(node)?), ""));
        }
        let mut text = text.to_owned();
        for item in doomed.into_iter().rev() {
            text = spliced(&text, line_start(&text, item.at.start)..line_end(&text, item.at.end), "");
        }
        return Ok(text);
    }
    let written = read.written(project, target.kind);
    let mut kept = Vec::new();
    for item in &written {
        if !target.matches(item)? {
            kept.push(*item);
        }
    }
    if kept.len() == written.len() {
        return Ok(text.to_owned());
    }
    if kept.is_empty() {
        return Ok(spliced(text, key_line..line_end(text, node.at.end.max(key.at.end)), ""));
    }
    Ok(spliced(text, node.at.clone(), &flow(&kept)?))
}

/// `_flow`: `yaml.safe_dump` of a list in one line. Each text here is of printable ASCII, so it is either plain or in single
/// quotes.
fn flow(items: &[&str]) -> Result<String, Refusal> {
    let mut written = Vec::new();
    for item in items {
        require(item.bytes().all(|b| matches!(b, b' '..=b'~')), PageUnported)?;
        let is_text = matches!(yaml::resolve(item), Ok(Y::Str(_)));
        written.push(if is_text && is_plain(item) { (*item).to_owned() } else { format!("'{}'", item.replace('\'', "''")) });
    }
    let line = format!("[{}]", written.join(", "));
    require(line.len() < MAX_FLOW, PageUnported)?;
    Ok(line)
}

/// `Emitter.analyze_scalar` of an ASCII text between brackets (`allow_flow_plain`).
fn is_plain(text: &str) -> bool {
    let bytes = text.as_bytes();
    let is_gap = |at: usize| bytes.get(at).is_none_or(|b| *b == b' ');
    let is_mark = |(at, byte): (usize, &u8)| match byte {
        b',' | b'?' | b'[' | b']' | b'{' | b'}' | b':' => true,
        b'#' => at == 0 || is_gap(at - 1),
        b'&' | b'*' | b'!' | b'|' | b'>' | b'\'' | b'"' | b'%' | b'@' | b'`' => at == 0,
        b'-' => at == 0 && is_gap(1),
        _ => false,
    };
    !(text.is_empty() || text.starts_with(' ') || text.ends_with(' '))
        && !text.starts_with("---")
        && !text.starts_with("...")
        && !bytes.iter().enumerate().any(is_mark)
}
