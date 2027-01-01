//! Stage one: what a text says, read into fields, units, links and prose. Nothing here knows which page holds it.

use std::borrow::Cow;
use std::collections::BTreeSet;

use super::carriers;
use super::markdown::Span;
use super::media;
use super::names::{self, Prose};
use super::text::{lines, masked_links, wikilinks, Link};
use super::unicode::{self, strip};
use super::units::{self, Units};
use super::value::{self, Loaded, V};
use super::{unless_raised, Derived, Halt, Refusal};

const CONTEXT_CHARACTERS: usize = 240;

/// The parts of a text at its frontmatter fence.
pub struct Split<'a> {
    pub header: Option<&'a str>,
    pub body: &'a str,
}

/// `_FM_PATTERN` and the one blank line that may follow the header.
pub fn split(text: &str) -> Split<'_> {
    let whole = Split { header: None, body: text };
    let opened = text.strip_prefix('\u{feff}').unwrap_or(text);
    let Some(rest) = opened.strip_prefix("---").and_then(after_line_end) else { return whole };
    let mut line = 0;
    loop {
        if let Some(after) = rest[line..].strip_prefix("---") {
            if let Some(body) = after_line_end(after).or_else(|| after.is_empty().then_some(after)) {
                let header = &rest[..line];
                let header = header.strip_suffix("\r\n").or_else(|| header.strip_suffix('\n')).unwrap_or(header);
                return Split { header: Some(header), body: after_line_end(body).unwrap_or(body) };
            }
        }
        match rest[line..].find('\n') {
            Some(at) => line += at + 1,
            None => return whole,
        }
    }
}

fn after_line_end(text: &str) -> Option<&str> {
    text.strip_prefix("\r\n").or_else(|| text.strip_prefix('\n'))
}

/// `markdown_lf`.
pub fn line_feeds(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n")
}

/// A header's fields, and whether Python's lenient and its strict reading take it.
struct Header {
    fields: V,
    is_valid: bool,
    is_strict: bool,
}

/// A text without a header has no fields, and says so validly.
fn fields_of(header: Option<&str>) -> Derived<Header> {
    header.map_or(Ok(Header { fields: V::Map(Vec::new()), is_valid: true, is_strict: true }), fields)
}

/// Python reads a header that is no mapping as an empty one that is not valid.
fn fields(header: &str) -> Derived<Header> {
    let none = |is_valid| Header { fields: V::Map(Vec::new()), is_valid, is_strict: is_valid };
    Ok(match value::load(header)? {
        Loaded::Value { value: fields @ V::Map(_), unique } => Header { fields, is_valid: true, is_strict: unique },
        Loaded::Value { value, .. } => none(!value.truthy()),
        Loaded::Invalid => none(false),
    })
}

/// The first `# ` line's text, whatever a renderer makes of it.
pub fn first_heading(body: &str) -> Option<String> {
    let title = body.split('\n').find_map(|line| line.strip_prefix("# ").filter(|title| !title.is_empty()))?;
    Some(strip(title).to_owned()).filter(|title| !title.is_empty())
}

/// Where a body carries attribution instead of prose.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Carriers {
    pub owned: Vec<Span>,
    pub reserved: Vec<Span>,
}

/// What the semantic parse reads: absent as a whole where Python's parse raises.
pub struct Semantics {
    pub units: Units,
    pub carriers: Carriers,
    /// The body with its own attribution as blanks, in which every unit has its place.
    pub letters: Vec<char>,
    /// The wikilinks of `letters` outside code.
    pub links: Vec<Link>,
    /// None when a region of the prose has no place in the text.
    pub prose: Option<Prose>,
    /// The words of the prose that could spell a name.
    pub mention_terms: Option<String>,
}

/// One wikilink of the whole text, by line.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LineLink {
    pub line: usize,
    /// The start of its line, for a reader of the page it names.
    pub context: String,
    pub target: String,
    /// Whether YAML may read the target of this link in the header as another text (`header_links.LinkQuoting`).
    pub may_be_escaped: bool,
}

pub struct Reading {
    /// The text as stored, with its own line ends.
    pub stored: String,
    /// Characters of the text, with line feeds only, before its body.
    pub body_start: usize,
    pub fields: V,
    pub is_valid: bool,
    /// Whether a strict reader takes the header: no key twice, and a mapping.
    pub is_strict: bool,
    /// The header read from `stored`, where that may differ: a lone carriage return ends no line of a fence there.
    as_stored: Option<Header>,
    /// The body with line feeds only.
    pub body: String,
    pub body_length: usize,
    pub first_heading: Option<String>,
    /// The body without attribution and without the words that a model was unsure of: what a search reads.
    pub prose: String,
    /// The wikilinks outside code.
    pub links: Vec<Link>,
    /// Every wikilink outside attribution, also in the header and in code.
    pub line_links: Vec<LineLink>,
    pub semantics: Option<Semantics>,
}

/// How a text is read, where the text itself does not say it.
#[derive(Clone, Copy)]
pub struct Grammar<'a> {
    /// Whether an origin comment is attribution, or recorded words like the rest.
    pub attributes: bool,
    /// The kind of a unit that has no heading.
    pub compact_kind: &'a str,
    pub max_categories: usize,
    /// The media whose text a model writes.
    pub read_by_model: &'a BTreeSet<String>,
    pub unicode: unicode::Version,
}

pub fn read(stored: String, grammar: Grammar) -> Derived<Reading> {
    unicode::require_assigned(grammar.unicode, &stored)?;
    let text = line_feeds(&stored);
    let Split { header, body } = split(&text);
    let is_unclosed = header.is_none() && opens_fence(&text);
    let Header { fields, is_valid, is_strict } = fields_of(header)?;
    let as_stored = stored.contains('\r').then(|| fields_of(split(&stored).header)).transpose()?;
    let letters: Vec<char> = body.chars().collect();
    let grammar = Grammar { attributes: grammar.attributes && carriers::may_carry(body), ..grammar };
    let reserved = if grammar.attributes { carriers::reserved(&letters) } else { Vec::new() };
    let without = |letters: &[char], reserved: &[Span]| carriers::removed(letters, reserved).into_iter().collect();
    let authored: String = if reserved.is_empty() { body.to_owned() } else { without(&letters, &reserved) };
    let first_heading = first_heading(&authored);
    let prose = match media::searched(body, &fields)? {
        Cow::Borrowed(_) => authored,
        Cow::Owned(cut) if grammar.attributes => {
            let letters: Vec<char> = cut.chars().collect();
            without(&letters, &carriers::reserved(&letters))
        }
        Cow::Owned(cut) => cut,
    };
    let links = masked_links(&letters);
    let body_length = letters.len();
    Ok(Reading {
        body_start: text.chars().count() - body_length,
        first_heading,
        line_links: line_links(&stored),
        semantics: unless_raised(semantics(body, letters, &fields, &links, reserved, grammar))?,
        links,
        body: body.to_owned(),
        body_length,
        prose,
        fields,
        is_valid: is_valid && !is_unclosed,
        is_strict,
        as_stored,
        stored,
    })
}

impl Reading {
    /// The fields that Python finds in the text as stored. It takes a unit's parent from there, and a page's proof of
    /// its claims, but everything else from the text with line feeds only.
    pub fn stored_fields(&self) -> &V {
        self.as_stored.as_ref().map_or(&self.fields, |header| &header.fields)
    }

    /// Whether both texts give the same fields: `scope_reading` proves a page's claims only then.
    pub fn reads_the_same(&self) -> bool {
        self.is_valid && self.as_stored.as_ref().is_none_or(|header| header.is_valid && header.fields == self.fields)
    }
}

/// `_scan_wikilinks`: a comment that could be attribution links nothing, whichever page holds the text.
fn line_links(stored: &str) -> Vec<LineLink> {
    if !stored.contains("[[") {
        return Vec::new();
    }
    let text = if carriers::may_carry(stored) {
        let letters: Vec<char> = stored.chars().collect();
        Cow::Owned(carriers::emptied(&letters, &carriers::reserved(&letters)).into_iter().collect())
    } else {
        Cow::Borrowed(stored)
    };
    // The offset in bytes at which the header ends.
    let header_end = split(&text).header.map_or(0, |header| header.as_ptr() as usize - text.as_ptr() as usize + header.len());
    let mut out = Vec::new();
    for (at, line) in lines(&text).iter().enumerate().filter(|(_, line)| line.body.contains("[[")) {
        let letters: Vec<char> = line.body.chars().collect();
        let context: String = strip(line.body).chars().take(CONTEXT_CHARACTERS).collect();
        out.extend(wikilinks(&letters).into_iter().map(|link| LineLink {
            line: at + 1,
            context: context.clone(),
            may_be_escaped: line.byte < header_end && (link.target.contains("''") || link.target.contains('\\')),
            target: link.target,
        }));
    }
    out
}

/// `opens_frontmatter_fence`.
fn opens_fence(text: &str) -> bool {
    text.trim_start_matches('\u{feff}').strip_prefix("---").and_then(after_line_end).is_some()
}

fn semantics(
    body: &str,
    letters: Vec<char>,
    fields: &V,
    links: &[Link],
    reserved: Vec<Span>,
    grammar: Grammar,
) -> Result<Semantics, Halt> {
    let owned = if grammar.attributes { carriers::owned(&letters)? } else { Vec::new() };
    let (authored, letters, links) = if owned.is_empty() {
        (Cow::Borrowed(body), letters, links.to_vec())
    } else {
        let blanked = carriers::blanked(&letters, &owned);
        let links = masked_links(&blanked);
        (Cow::Owned(blanked.iter().collect()), blanked, links)
    };
    let units = units::scan(&authored, grammar.compact_kind, grammar.max_categories)?;
    let mut excluded = owned.clone();
    excluded.extend(&reserved);
    excluded.extend(media::machine_text(&authored, fields, grammar.read_by_model));
    let prose = names::prose(&letters, &links, &excluded)?;
    Ok(Semantics {
        units,
        mention_terms: prose.as_ref().map(|prose| names::candidate_terms(&letters, &prose.mask)),
        carriers: Carriers { owned, reserved },
        letters,
        links,
        prose,
    })
}

/// The header of a whole page as `vault.parse_frontmatter` reads it, empty where there is none.
pub fn lenient_fields(text: &str) -> Derived<V> {
    split(text).header.map_or(Ok(V::Map(Vec::new())), |header| Ok(fields(header)?.fields))
}

/// A header read with `strict=True`: None where Python raises.
pub fn strict_fields(text: &str) -> Derived<Option<(V, &str)>> {
    let Split { header: Some(header), body } = split(text) else { return Ok(None) };
    Ok(match value::load(header)? {
        Loaded::Value { value: V::Null, .. } => Some((V::Map(Vec::new()), body)),
        Loaded::Value { value: value @ V::Map(_), unique: true } => Some((value, body)),
        Loaded::Value { value: V::Map(_), .. } | Loaded::Invalid => None,
        // `fm or {}`: another empty value reads as no fields.
        Loaded::Value { value, .. } => (!value.truthy()).then(|| (V::Map(Vec::new()), body)),
    })
}

/// A declared title may hold attribution too.
pub fn declared_title(fields: &V, attributes: bool) -> Derived<Option<String>> {
    let Some(title) = fields.get("title").filter(|title| **title != V::Null) else { return Ok(None) };
    let title = title.text()?;
    if attributes && carriers::may_carry(&title) {
        return Err(Refusal("an origin comment in a title"));
    }
    Ok(Some(strip(&title).to_owned()).filter(|title| !title.is_empty()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read_text(text: &str) -> Reading {
        let read_by_model = BTreeSet::new();
        let unicode = unicode::Version::newest();
        let grammar =
            Grammar { attributes: false, compact_kind: "", max_categories: 8, read_by_model: &read_by_model, unicode };
        read(text.to_owned(), grammar).unwrap()
    }

    /// A page with `.nan` in its header that loses the proof of its scopes, because a NaN equals nothing.
    #[test]
    fn a_header_with_a_nan_reads_the_same_twice() {
        assert!(read_text("---\r\nscore: .nan\r\n---\r\ntext\r\n").reads_the_same());
    }

    /// Unit rows that name a parent which Python does not find in the stored text, so that every reader calls them stale.
    #[test]
    fn a_lone_carriage_return_ends_no_line_of_the_stored_header() {
        let reading = read_text("---\ra: 1\r---\rtext\r");
        assert!(reading.fields.has("a") && !reading.stored_fields().has("a") && !reading.reads_the_same());
        assert!(read_text("---\n\r---\rtext").reads_the_same(), "neither text has a field");
    }
}
