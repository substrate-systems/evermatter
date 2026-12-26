//! Where a field stands in a page's header, and the page with another list in it (`record_formats`:
//! `frontmatter_entry_spans`, `splice_markdown_frontmatter`).
//!
//! Python finds each entry with PyYAML's own composer. This engine looks for the one line that holds the field's name
//! and for a list in the forms that people and Evermatter write, and refuses every other form. What it made is read
//! again, so a line that only looked like the field gives the page back.

use std::ops::Range;

use crate::derive::parse;
use crate::derive::value::V;
use crate::derive::work;
use crate::edge::text::patched::{reads_alike, Value};
use crate::note::{back, require};
use crate::protocol::Reason::PageUnported;
use crate::save::Refusal;

/// The header of one text: where its lines stand, with the last one's end, and what they say.
pub struct Header {
    pub lines: Range<usize>,
    pub fields: Vec<(V, V)>,
}

impl Header {
    /// Refuses a page without a header, and a header that Python's two readers and this engine might read apart.
    pub fn of(text: &str) -> Result<Header, Refusal> {
        let header = parse::split(text).header.ok_or_else(|| back(PageUnported))?;
        let start = header.as_ptr() as usize - text.as_ptr() as usize;
        let end = start + header.len();
        let end = end + ["\r\n", "\n"].iter().find(|own| text[end..].starts_with(**own)).map_or(0, |own| own.len());
        work::add(end);
        // Each carriage return ends a line with a line feed. One alone ends a line for some readers only.
        require(reads_alike(&text.replace("\r\n", "\n")), PageUnported)?;
        let fields = parse::strict_fields(text)?.map(|(fields, _)| fields);
        let Some(V::Map(fields)) = fields else { return Err(back(PageUnported)) };
        require(fields.iter().all(|(name, _)| name.as_str().is_some()), PageUnported)?;
        Ok(Header { lines: start..end, fields })
    }

    pub fn get(&self, field: &str) -> Option<&V> {
        self.fields.iter().find(|(name, _)| name.as_str() == Some(field)).map(|(_, value)| value)
    }
}

/// Where the entry of `field` stands: from its name to the end of its value (`_value_end`), which takes the end of its
/// last line only for a list with a line for each item. None where the header has no such field.
pub fn entry(text: &str, header: &Header, field: &str) -> Result<Option<Range<usize>>, Refusal> {
    let lines = || {
        text[header.lines.clone()].split_inclusive('\n').scan(header.lines.start, |at, line| {
            let start = *at;
            *at += line.len();
            Some((start, line))
        })
    };
    let mut named = lines().enumerate().filter_map(|(number, (at, line))| {
        let (name, value) = named_in(line, field)?;
        Some((number, at, name, value))
    });
    let (found, second) = (named.next(), named.next());
    require(second.is_none(), PageUnported)?;
    let (stated, (number, at, name, value)) = match (header.get(field), found) {
        (None, None) => return Ok(None),
        (Some(stated), Some(found)) => (stated, found),
        _ => return Err(back(PageUnported)),
    };
    let start = at + name + 1;
    let inner = value.trim_start_matches(' ');
    let is_bare = inner.is_empty();
    let end = match stated {
        V::Null if is_bare || is_comment(value) => start,
        V::Seq(items) if is_bare => list_end(lines().skip(number + 1), items)?,
        V::Seq(items) if inner.starts_with('[') => {
            require(items.iter().all(|item| item.as_str().is_some()), PageUnported)?;
            // The list may go on below this line, up to the end of the header.
            let from = start + value.len() - inner.len();
            let end = from + flow_end(&text[from..header.lines.end]).ok_or_else(|| back(PageUnported))?;
            let rest = text[end..header.lines.end].split('\n').next().unwrap_or_default();
            require(is_rest(rest.trim_end_matches('\r')), PageUnported)?;
            end
        }
        _ => return Err(back(PageUnported)),
    };
    Ok(Some(at..end))
}

/// How long the name of `field` is on this line, in quotes or without, and what stands behind it without the line's end.
fn named_in<'t>(line: &'t str, field: &str) -> Option<(usize, &'t str)> {
    let mut spellings = ["", "\"", "'"].into_iter().map(|quote| (field.len() + 2 * quote.len(), quote));
    spellings.find_map(|(length, quote)| {
        let name = line.strip_prefix(quote)?.strip_prefix(field)?.strip_prefix(quote)?;
        let value = name.strip_prefix(':')?.trim_end_matches(['\r', '\n']);
        (value.is_empty() || value.starts_with(' ')).then_some((length, value))
    })
}

/// Whether nothing follows but blanks and a comment.
fn is_rest(rest: &str) -> bool {
    rest.trim_matches(' ').is_empty() || is_comment(rest)
}

fn is_comment(rest: &str) -> bool {
    rest.starts_with(' ') && rest.trim_start_matches(' ').starts_with('#')
}

/// The end of a list whose `items` have a line each. A comment between two of them would go with the old value, and
/// Python refuses that.
fn list_end<'t>(lines: impl Iterator<Item = (usize, &'t str)>, items: &[V]) -> Result<usize, Refusal> {
    let (mut indent, mut end, mut count, mut is_noted) = (None, None, 0, false);
    for (at, line) in lines {
        let own = line.trim_end_matches(['\r', '\n']);
        let inner = own.trim_start_matches(' ');
        if inner.is_empty() {
            continue;
        }
        let deep = own.len() - inner.len();
        let Some(item) = inner.strip_prefix("- ").filter(|_| *indent.get_or_insert(deep) == deep) else { break };
        require(!is_noted, PageUnported)?;
        let item = item.trim_start_matches(' ');
        let length = scalar_end(item).ok_or_else(|| back(PageUnported))?;
        let rest = &item[length..];
        require(is_rest(rest), PageUnported)?;
        is_noted = is_comment(rest);
        end = Some(if is_noted { at + own.len() - rest.len() } else { at + line.len() });
        count += 1;
    }
    // A line that holds more than one item, or an item of more than one line, shows in the number of them.
    require(count == items.len() && items.iter().all(|item| item.as_str().is_some()), PageUnported)?;
    end.ok_or_else(|| back(PageUnported))
}

/// The length of the scalar at the start of an item's line.
fn scalar_end(item: &str) -> Option<usize> {
    match item.chars().next()? {
        quote @ ('"' | '\'') => quoted_end(item, quote),
        '[' | '{' | '|' | '>' | '#' => None,
        _ => Some(item.find(" #").map_or(item, |end| &item[..end]).trim_end_matches(' ').len()),
    }
}

/// The length of the quoted text at the start of `text`.
fn quoted_end(text: &str, quote: char) -> Option<usize> {
    let mut rest = text.char_indices().skip(1).peekable();
    while let Some((at, c)) = rest.next() {
        if c == '\\' && quote == '"' {
            rest.next()?;
        } else if c == quote {
            let is_doubled = quote == '\'' && rest.next_if(|(_, next)| *next == quote).is_some();
            if !is_doubled {
                return Some(at + 1);
            }
        }
    }
    None
}

/// The length of the list in brackets at the start of `text`, over as many lines as it has. None for one with a list or a
/// comment inside.
fn flow_end(text: &str) -> Option<usize> {
    let (mut at, mut is_start) = (1, true);
    loop {
        let c = text[at..].chars().next()?;
        match c {
            '"' | '\'' if is_start => at += quoted_end(&text[at..], c)?,
            ']' => return Some(at + 1),
            '[' | '{' | '}' => return None,
            '#' if text[..at].ends_with([' ', '\n']) => return None,
            _ => at += c.len_utf8(),
        }
        is_start = c == ',' || (is_start && matches!(c, ' ' | '\r' | '\n'));
    }
}

/// The page with `items` as the value of `field`, at its place or below the last line of the header, and with every
/// other byte as it was.
pub fn spliced(text: &str, field: &str, items: &[String]) -> Result<String, Refusal> {
    let header = Header::of(text)?;
    // A header without a line has no end of one that a new line could take.
    require(!header.lines.is_empty(), PageUnported)?;
    let value = Value::Texts(items.to_vec());
    let line = value.line(field).ok_or_else(|| back(PageUnported))?;
    let end_of = |part: &str| ["\r\n", "\n"].into_iter().find(|own| part.ends_with(own)).unwrap_or_default();
    let mut made = text.to_owned();
    match entry(text, &header, field)? {
        Some(place) => {
            let own = end_of(&text[place.clone()]);
            made.replace_range(place, &format!("{line}{own}"));
        }
        None => {
            let own = end_of(&text[header.lines.clone()]);
            require(!own.is_empty(), PageUnported)?;
            made.insert_str(header.lines.end, &format!("{line}{own}"));
        }
    }
    let after = Header::of(&made)?;
    require(after.get(field).and_then(Value::of) == Some(value), PageUnported)?;
    Ok(made)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn set(header: &str, items: &[&str]) -> Option<String> {
        let items: Vec<String> = items.iter().map(|item| (*item).to_owned()).collect();
        let made = spliced(&format!("---\n{header}---\n# Kai\n"), "berth", &items).ok()?;
        Some(made.strip_prefix("---\n")?.strip_suffix("---\n# Kai\n")?.to_owned())
    }

    /// Catches a neighbour, a comment or a blank line that goes with the old value.
    #[test]
    fn only_the_value_changes_in_each_form() {
        for (old, new) in [
            ("a: 1\n", "a: 1\nberth: [x, y]\n"),
            ("a: 1\n# so\n", "a: 1\n# so\nberth: [x, y]\n"),
            ("berth:\na: 1\n", "berth: [x, y]\na: 1\n"),
            ("berth: # so\na: 1\n", "berth: [x, y] # so\na: 1\n"),
            ("berth: []\na: 1\n", "berth: [x, y]\na: 1\n"),
            ("berth:   ['q, ]', \"\\\"]\", it's]  # so\na: 1\n", "berth: [x, y]  # so\na: 1\n"),
            ("berth: [q,\n  'r]',\n  \"s\n  t\"\n  ] # so\na: 1\n", "berth: [x, y] # so\na: 1\n"),
            ("\"berth\": [q]\na: 1\n", "berth: [x, y]\na: 1\n"),
            ("'berth':\n- q\na: 1\n", "berth: [x, y]\na: 1\n"),
            ("berth:\n- q\n- r\na: 1\n", "berth: [x, y]\na: 1\n"),
            ("berth:\n  - q\n\n  - 'r' \n\n# so\na: 1\n", "berth: [x, y]\n\n# so\na: 1\n"),
            ("berth:\n  - q\n  - r # so\na: 1\n", "berth: [x, y] # so\na: 1\n"),
        ] {
            assert_eq!(set(old, &["x", "y"]).as_deref(), Some(new), "{old}");
        }
        assert_eq!(set("berth: [q]\n", &[]).as_deref(), Some("berth: []\n"));
    }

    #[test]
    fn a_form_that_python_reads_and_this_engine_does_not_goes_back() {
        for header in [
            "berth: q\n", "berth: [1]\n", "berth: [[q]]\n", "berth: [q, # so\n  r]\n", "berth: [q,\n# so\n  r]\n", "berth: null\n", "\"berth: [q]\n",
            "berth:\n- q # so\n- r\n", "berth:\n# so\n- q\n", "berth:\n- q\n  r\n", "berth:\n- q: r\n", "berth: &a [q]\n",
            "berth:\n- - q\n", "berth: {q: r}\n", "a: 'b\n\nberth: [q]'\n", "a: 'b\n\nberth: [q]'\nberth: [q]\n",
            "berth: [q]\nberth: [r]\n", "1: a\n", "a: b\tc\n", "a: [\n", "",
        ] {
            assert_eq!(set(header, &["x"]), None, "{header:?}");
        }
        assert!(spliced("# Kai\n", "berth", &[]).is_err());
    }
}
