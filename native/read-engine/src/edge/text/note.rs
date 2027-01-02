//! A new compiled note, and what each page that it cites gains.
//!
//! Python's writer gives the same bytes (`note._render_note`, `vault.append_frontmatter_list_item`).

use super::patched::reads_alike;
use super::recap::{is_unwritable, scalar};
use super::sensitivity::Classes;
use super::{Body, Gain};
use crate::derive::unicode::strip;
use crate::derive::value::V;
use crate::derive::{parse, pyjson};
use crate::json::J;

/// The pages that were written from a source.
const INGESTED: &str = "ingested_into";

/// The items of a list on one line, without its brackets. None for an item with a question mark, which can start a key
/// inside brackets: Python decides how it is written there.
pub(super) fn items(items: &[String]) -> Option<String> {
    let written = |item: &String| if item.contains('?') { None } else { scalar(item) };
    Some(items.iter().map(written).collect::<Option<Vec<_>>>()?.join(", "))
}

/// A field of a page's header with the items of a list on its line (`vault.yaml_flow_list`).
pub(super) fn list(field: &str, listed: &[String]) -> Option<String> {
    Some(format!("{field}: [{}]", items(listed)?))
}

/// A header value that reads as the link to `page` (`header_links.link_value`). None for a name with a character that no
/// header holds, as `scalar` has none for it.
pub(super) fn link_value(page: &str) -> Option<String> {
    let link = format!("[[{page}]]");
    (!link.contains(is_unwritable)).then(|| pyjson::dumps(&J::Str(link), pyjson::UNICODE))
}

/// The words of a new note as its page holds them.
pub struct New<'a> {
    pub note_type: &'a str,
    /// The header field that holds the page's id, and the id.
    pub id: (&'a str, &'a str),
    pub title: &'a str,
    /// The lines of its summary and its topics (`typed`).
    pub top: &'a [String],
    pub classes: Classes<'a>,
    /// The one project of a type that has one.
    pub project: Option<&'a str>,
    /// The field with the domain of a type that files its pages by one, and the value.
    pub filed: Option<(&'a str, &'a str)>,
    pub status: &'a str,
    /// The time to the second, such as `2026-03-10T09:00:21Z`.
    pub made: &'a str,
    /// The lines of the type's own values that follow the dates.
    pub lead: &'a [String],
    /// The text of a link to each page that the note cites.
    pub sources: &'a [String],
    /// The projects of a type that has a list of them.
    pub projects: &'a [String],
    /// The lines of the type's own values that follow the projects.
    pub tail: &'a [String],
    pub tags: &'a [String],
    /// The text of the link to the page whose place the note takes.
    pub supersedes: Option<&'a str>,
    /// With line feeds only.
    pub content: &'a str,
}

impl New<'_> {
    pub fn page(&self) -> Option<Body> {
        let mut lines = vec![
            "---".to_owned(),
            format!("type: {}", self.note_type),
            format!("{}: {}", self.id.0, self.id.1),
            format!("title: {}", scalar(self.title)?),
        ];
        lines.extend_from_slice(self.top);
        lines.extend(self.classes.line()?);
        lines.extend(self.project.map(|project| format!("project: {project}")));
        lines.extend(self.filed.map(|(field, value)| format!("{field}: {value}")));
        lines.push(format!("status: {}", self.status));
        lines.push(format!("created: {}", self.made));
        lines.push(format!("updated: {}", self.made));
        lines.extend_from_slice(self.lead);
        lines.push(if self.sources.is_empty() { "sources: []".to_owned() } else { "sources:".to_owned() });
        for page in self.sources {
            lines.push(format!("  - {}", link_value(page)?));
        }
        if !self.projects.is_empty() {
            lines.push(list("projects", self.projects)?);
        }
        lines.extend_from_slice(self.tail);
        lines.push(list("tags", self.tags)?);
        if let Some(page) = self.supersedes {
            lines.push(format!("supersedes: {}", link_value(page)?));
        }
        lines.extend(["---".to_owned(), String::new(), self.body(), String::new()]);
        Some(Body(lines.join("\n").into_bytes()))
    }

    /// `vault.ensure_canonical_h1`: the content under one heading with the title.
    fn body(&self) -> String {
        let (heading, content) = (format!("# {}", self.title), strip(self.content));
        let (first, rest) = content.split_once('\n').map_or((content, None), |(first, rest)| (first, Some(rest)));
        match rest {
            _ if content.is_empty() => heading,
            Some(rest) if first.starts_with("# ") => format!("{heading}\n{rest}"),
            None if first.starts_with("# ") => heading,
            _ => format!("{heading}\n\n{content}"),
        }
    }
}

/// What the page `stored` gains when the note at `page` cites it: one more item at the end of its list. None for a page
/// without a list, for one that already names the note, for a list in another form, and for a header that PyYAML's own
/// parser may refuse: Python looks for the end of the list with it, and leaves such a page as it is.
pub fn cited(stored: &str, page: &str) -> Option<Gain> {
    if !reads_alike(stored) {
        return None;
    }
    let (before, _) = parse::strict_fields(stored).ok()??;
    let header = parse::split(stored).header?;
    const START: &str = "---\n";
    if stored.contains('\r') || !stored.starts_with(&format!("{START}{header}\n---\n")) {
        return None;
    }
    let link = format!("[[{page}]]");
    let listed: &[V] = match before.get(INGESTED)? {
        V::Null => &[],
        V::Seq(items) if !items.iter().any(|item| item.as_str() == Some(&link)) => items,
        _ => return None,
    };
    let label = format!("{INGESTED}:");
    let from = if header.starts_with(&label) { 0 } else { header.find(&format!("\n{label}"))? + 1 } + label.len();
    let end = header[from..].find('\n').map_or(header.len(), |at| from + at);
    let (value, item) = (&header[from..end], link_value(page)?);
    let (at, text) = match (strip(value), before.get(INGESTED)) {
        ("", Some(V::Null)) => (end, format!("\n  - {item}")),
        ("", _) => below(header, end, &item)?,
        (flow, _) => {
            let inside = flow.strip_prefix('[')?.strip_suffix(']')?;
            let start = from + value.find('[')? + 1;
            if listed.is_empty() { (start, item) } else { (start + inside.trim_end().len(), format!(", {item}")) }
        }
    };
    let gain = Gain { at: START.len() + at, text };
    let made = format!("{}{}{}", &stored[..gain.at], gain.text, &stored[gain.at..]);
    let (after, _) = parse::strict_fields(&made).ok()??;
    let (V::Map(before), V::Map(after)) = (&before, &after) else { return None };
    let is_only_gain = before.len() == after.len()
        && before.iter().zip(after).all(|((key, was), (name, is))| {
            let has_gained = matches!(is, V::Seq(is) if is.split_last().is_some_and(|(last, kept)| {
                last.as_str() == Some(&link) && kept == listed
            }));
            key == name && if key.as_str() == Some(INGESTED) { has_gained } else { was == is }
        });
    is_only_gain.then_some(gain)
}

/// Where one more item goes in the list whose lines follow the byte `end` of the header, and its text.
fn below(header: &str, end: usize, item: &str) -> Option<(usize, String)> {
    let lines = header[end..].strip_prefix('\n')?;
    let first = lines.lines().find(|line| !is_blank(line))?;
    let dash = &first[..first.len() - first.trim_start_matches(' ').len()];
    let mut at = end + 1;
    for line in lines.split_inclusive('\n') {
        // The next field ends the list, and the lines without a value above it stand in the list.
        let is_item = line.starts_with(' ') || dash.is_empty() && line.starts_with("- ");
        if !is_blank(line) && !is_item {
            return Some((at, format!("{dash}- {item}\n")));
        }
        at += line.len();
    }
    // Below an empty last line the item has that line for itself, and the line feed of the item ends the header.
    let is_ended = header.ends_with('\n');
    Some((header.len(), if is_ended { format!("{dash}- {item}\n") } else { format!("\n{dash}- {item}") }))
}

fn is_blank(line: &str) -> bool {
    let line = strip(line);
    line.is_empty() || line.starts_with('#')
}

#[cfg(test)]
mod tests {
    use super::*;

    fn gained(field: &str) -> Option<String> {
        let stored = format!("---\ntype: source\n{field}\n---\n\n# Harbor letters\n");
        let gain = cited(&stored, "Insights/Rope care")?;
        let mut made = stored;
        made.insert_str(gain.at, &gain.text);
        let made = made.strip_prefix("---\ntype: source\n")?.strip_suffix("\n---\n\n# Harbor letters\n")?;
        Some(made.to_owned())
    }

    /// A link stands in quotes, so such a character would go into the header as it is.
    #[test]
    fn a_link_with_a_character_that_no_header_holds_is_not_written() {
        for odd in ['\u{7f}', '\u{85}', '\u{2028}', '\u{feff}', '\u{ffff}'] {
            assert_eq!(link_value(&format!("Sources/Tide{odd}table")), None, "{odd:?}");
        }
        assert_eq!(link_value("Sources/Tide \"low\"").as_deref(), Some(r#""[[Sources/Tide \"low\"]]""#));
    }

    /// Each form in which an owner's page may keep the list. A wrong place would break the header of a captured page.
    #[test]
    fn a_cited_page_gains_one_item_in_the_form_of_its_list() {
        let new = "\"[[Insights/Rope care]]\"";
        for (old, made) in [
            ("ingested_into: []", format!("ingested_into: [{new}]")),
            ("ingested_into: [ '[[A]]' ]", format!("ingested_into: [ '[[A]]', {new} ]")),
            ("ingested_into:", format!("ingested_into:\n  - {new}")),
            ("ingested_into:\ntags: []", format!("ingested_into:\n  - {new}\ntags: []")),
            ("ingested_into:\n- '[[A]]'\ntags: []", format!("ingested_into:\n- '[[A]]'\n- {new}\ntags: []")),
            (
                "ingested_into:\n  - '[[A]]'\n# so\ntags: []",
                format!("ingested_into:\n  - '[[A]]'\n# so\n  - {new}\ntags: []"),
            ),
            ("ingested_into:\n  - '[[A]]'", format!("ingested_into:\n  - '[[A]]'\n  - {new}")),
            ("ingested_into:\n  - '[[A]]'\n", format!("ingested_into:\n  - '[[A]]'\n  - {new}\n")),
            ("ingested_into:\n- '[[A]]'\n\n", format!("ingested_into:\n- '[[A]]'\n\n- {new}\n")),
            ("ingested_into:\n  - '[[A]]'\n# so\n", format!("ingested_into:\n  - '[[A]]'\n# so\n  - {new}\n")),
            ("ingested_into:\n  - '[[A]]'\n# so", format!("ingested_into:\n  - '[[A]]'\n# so\n  - {new}")),
            ("ingested_into:\n", format!("ingested_into:\n  - {new}\n")),
        ] {
            assert_eq!(gained(old), Some(made), "{old}");
        }
        for other in [
            "tags: []",
            "ingested_into: ['[[Insights/Rope care]]']",
            "ingested_into: ~",
            "ingested_into: A",
            "ingested_into: ['[[A]]'] # so",
            "ingested_into: ['[[A]]',]",
            "title: Rope\tstore\ningested_into: []",
            "ingested_into:\t",
        ] {
            assert_eq!(gained(other), None, "{other}");
        }
    }
}
