//! Semantic units of a text: rich blocks, compact observations and note relations (`semantic_units`,
//! `semantic_blocks`, `markdown_relations`).
//!
//! A unit here names no page. It carries its place in the text it was read from, its own hash and its identity
//! facts, and stage two puts it beside whichever holder it is stored under.

use std::collections::{HashMap, HashSet};

use super::pyjson::{dumps, UNICODE_COMPACT_SORTED};
use super::regions::obsidian_block_names;
use super::text::{lines, Fence, Line};
use super::unicode::{casefold, is_digit, is_letter, is_space, lower, nfkc, strip};
use super::unicode_tables::DIGITS;
use super::{temporal::Date, work, Derived, Halt, Refusal};
use crate::json::J;
use crate::sha256::hex_digest;

const STRUCTURAL_FORMAT: i64 = 1;
const IDENTITY_SCHEMA: &str = "exomem.semantic-unit.identity.v1";

/// The metadata keys that a unit's row reports, in the order Python lists them.
pub const GOVERNED_KEYS: [&str; 16] = [
    "verdict",
    "check_by",
    "as_of",
    "until",
    "as_of_precision",
    "until_precision",
    "credence",
    "credence_holder",
    "credence_basis",
    "asserted_by",
    "modality",
    "occurred_at",
    "quantity_value",
    "quantity_unit",
    "quantity_error",
    "inference_mode",
];
const RESERVED_KEYS: [&str; 5] = ["category", "id", "tags", "context", "relations"];

/// Where a unit stands in its text: 1-based lines and code-point offsets.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Span {
    pub line: usize,
    pub end_line: usize,
    pub start: usize,
    pub end: usize,
}

/// One authored `relations:` entry of a rich block.
#[derive(Clone, Debug, PartialEq)]
pub struct RelationEntry {
    pub raw_kind: String,
    pub kind: String,
    pub target: String,
    pub raw: String,
    pub line: usize,
    pub has_colon: bool,
}

/// An ordered `dict[str, str]`.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Metadata(pub Vec<(String, String)>);

impl Metadata {
    pub fn get(&self, key: &str) -> Option<&str> {
        self.0.iter().find(|(name, _)| name == key).map(|(_, value)| value.as_str())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Form {
    Compact,
    Rich,
}

impl Form {
    pub fn name(self) -> &'static str {
        match self {
            Form::Compact => "compact",
            Form::Rich => "rich",
        }
    }
}

/// The hashes that tell one occurrence from another with the same words.
#[derive(Clone, Debug, PartialEq)]
pub struct Identity {
    pub signature: String,
    pub fingerprints: Vec<String>,
}

/// One unit, whatever holds it.
#[derive(Clone, Debug, PartialEq)]
pub struct Unit {
    pub form: Form,
    pub span: Span,
    pub source_hash: String,
    pub key: String,
    pub identity: Identity,
    pub kind: String,
    /// Each category as written and as a key; the first is the primary one.
    pub categories: Vec<(String, String)>,
    pub content: String,
    pub tags: Vec<String>,
    pub context: Option<String>,
    pub anchor: Option<String>,
    pub title: Option<String>,
    pub level: Option<usize>,
    pub metadata: Metadata,
    pub relations: Vec<RelationEntry>,
    pub block_names: Vec<String>,
}

/// One heading of a text with its section, whether or not a registry makes it a unit.
#[derive(Clone, Debug, PartialEq)]
pub struct Heading {
    pub title: String,
    pub level: usize,
    pub span: Span,
    pub ancestor_line: Option<usize>,
    pub metadata: Metadata,
    pub relations: Vec<RelationEntry>,
    pub substantive_body: bool,
    pub body: String,
    pub block_names: Vec<String>,
    pub source_hash: String,
    pub key: String,
}

/// One relation bullet outside the rich blocks.
#[derive(Clone, Debug, PartialEq)]
pub struct NoteRelation {
    pub raw_kind: Option<String>,
    pub kind: String,
    pub target: String,
    pub raw: String,
    pub line: usize,
    pub canonical: bool,
    pub has_colon: bool,
}

impl NoteRelation {
    /// Whether the line relates its page to anything (`epistemic_graph._note_relations`).
    pub fn is_read(&self) -> bool {
        let is_kind = self.raw_kind.as_ref().is_some_and(|raw| !self.canonical || *raw == self.kind);
        is_kind && !self.target.is_empty()
    }
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Units {
    pub headings: Vec<Heading>,
    /// The structural units, rich and compact, in source order.
    pub units: Vec<Unit>,
    pub notes: Vec<NoteRelation>,
    pub canonical_section_present: bool,
    pub canonical_bullet_count: usize,
}

/// Raises as Python does when a block name in a unit's body has no place. `most` is how many categories a unit may have.
pub fn scan(text: &str, compact_kind: &str, most: usize) -> Result<Units, Halt> {
    let lines = lines(text);
    let headings = headings(text, &lines)?;
    let mut units: Vec<Unit> = headings
        .iter()
        .filter(|heading| heading.level > 1 && heading.substantive_body)
        .map(|heading| rich_unit(heading, most))
        .collect();
    units.extend(compact_units(&lines, compact_kind, most));
    units.sort_by_key(|unit| (unit.span.start, unit.form));
    identify(&mut units)?;
    let mut found = Units { headings, units, ..Units::default() };
    note_relations(&lines, &mut found);
    Ok(found)
}

/// `semantic_units.occurrence_key`.
pub fn occurrence_key(form: Form, span: Span, source_hash: &str) -> String {
    let payload = format!(r#"[{STRUCTURAL_FORMAT},"{}",{},{},"{source_hash}"]"#, form.name(), span.start, span.end);
    format!("occurrence:{}", hex_digest(payload.as_bytes()))
}

/// Runs of separators as one `_`, none at an end: `re.sub(separators, "_", text).strip("_")`.
fn joined(text: &str, separator: impl Fn(char) -> bool) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        if !separator(c) {
            out.push(c);
        } else if !out.is_empty() && !out.ends_with('_') {
            out.push('_');
        }
    }
    if out.ends_with('_') {
        out.pop();
    }
    out
}

/// `semantic_blocks.normalize_label`: the keys of block metadata and relation kinds.
pub fn block_label(label: &str) -> String {
    joined(strip(lower(strip(label)).trim_end_matches(':')), |c| is_space(c) || c == '-' || c == '_')
}

/// `semantic_language_registry.normalize_label`: the spelling a vocabulary registry looks a label up by.
pub fn registry_label(label: &str) -> String {
    joined(&casefold(&nfkc(strip(strip(label).trim_end_matches(':')))), |c| is_space(c) || c == '-' || c == '_')
}

/// Every character of a text for which `str.isdigit` holds.
pub fn is_py_digit(c: char) -> bool {
    is_digit(c) || DIGITS.binary_search(&(c as u32)).is_ok()
}

/// Unicode Zs.
fn is_blank(c: char) -> bool {
    is_space(c) && !c.is_control() && !matches!(c, '\u{2028}' | '\u{2029}')
}

/// `canonicalize_category`; None where Python raises.
pub fn category_key(raw: &str) -> Option<String> {
    let category = strip(raw);
    let valid = category.chars().next().is_some_and(is_letter)
        && category.chars().count() <= 64
        && category.chars().all(|c| is_letter(c) || is_py_digit(c) || c == '_' || c == '-' || is_blank(c));
    valid.then(|| joined(&casefold(&nfkc(category)), |c| is_space(c) || c == '-' || c == '_'))
}

/// `parse_categories`; None where Python raises. `most` is how many categories a unit may have.
pub fn categories(raw: &str, most: usize) -> Option<Vec<(String, String)>> {
    let mut pairs: Vec<(String, String)> = Vec::new();
    for element in raw.split(',') {
        let element = strip(element);
        let key = category_key(element)?;
        if pairs.len() == most || pairs.iter().any(|(_, known)| *known == key) {
            return None;
        }
        pairs.push((element.to_owned(), key));
    }
    Some(pairs)
}

pub fn is_valid_tag(tag: &str) -> bool {
    tag.chars().next().is_some_and(|c| is_letter(c) || is_py_digit(c))
        && tag.chars().count() <= 64
        && tag.chars().all(|c| is_letter(c) || is_py_digit(c) || matches!(c, '_' | '-' | '/'))
        && !tag.ends_with('/')
        && !tag.contains("//")
}

/// `^(#{1,6})\s+(.*?)\s*#*\s*$`: the level and the title.
pub fn heading_line(line: &str) -> Option<(usize, &str)> {
    let level = line.bytes().take_while(|&b| b == b'#').count();
    let rest = &line[level..];
    if !(1..=6).contains(&level) || !rest.starts_with(is_space) {
        return None;
    }
    let rest = rest.trim_matches(is_space).trim_end_matches('#');
    Some((level, strip(rest)))
}

/// `^\s*[-*+]\s+` and the text after it.
fn bullet(line: &str) -> Option<&str> {
    let rest = line.trim_start_matches(is_space).strip_prefix(['-', '*', '+'])?;
    rest.starts_with(is_space).then(|| rest.trim_start_matches(is_space))
}

/// `^\s*[-*+]\s+([A-Za-z0-9 _-]+):\s*(.*)$`: the key as written and the value.
fn metadata_row(line: &str) -> Option<(&str, &str)> {
    let rest = bullet(line)?;
    let end = rest.find(|c: char| !(c.is_ascii_alphanumeric() || matches!(c, ' ' | '_' | '-')))?;
    if !rest[end..].starts_with(':') {
        return None;
    }
    if end == 0 {
        // The pattern can still give the key one of the blanks before the colon.
        let marked = line.trim_start_matches(is_space);
        let blanks = &marked[1..marked.len() - rest.len()];
        if blanks.chars().count() < 2 || !blanks.ends_with(' ') {
            return None;
        }
    }
    Some((&rest[..end], strip(&rest[end + 1..])))
}

fn is_reserved(key: &str) -> bool {
    RESERVED_KEYS.contains(&key) || GOVERNED_KEYS.contains(&key)
}

fn headings(text: &str, lines: &[Line]) -> Result<Vec<Heading>, Halt> {
    let mut found: Vec<(usize, usize, &str, Option<usize>, usize)> = Vec::new();
    let mut open: Vec<usize> = Vec::new();
    let mut fence = Fence::default();
    for (at, line) in lines.iter().enumerate() {
        let number = at + 1;
        if fence.covers(line.body) {
            continue;
        }
        let Some((level, title)) = heading_line(line.body) else { continue };
        while let Some(&last) = open.last() {
            if found[last].1 < level {
                break;
            }
            found[last].4 = number - 1;
            open.pop();
        }
        open.push(found.len());
        let ancestor = open.len().checked_sub(2).map(|at| found[open[at]].0);
        found.push((number, level, title, ancestor, lines.len()));
    }
    let mut out = Vec::with_capacity(found.len());
    for (line, level, title, ancestor_line, end_line) in found {
        let (metadata, values, body) = split_metadata(&lines[line..end_line], line + 1);
        let mut body = body.join("\n");
        let mut block_names = Vec::new();
        if metadata.get("id").is_some_and(|id| !id.is_empty()) && body.contains('^') {
            (block_names, body) = obsidian_block_names(&body)?;
        }
        let body = strip(&body).to_owned();
        let span = Span { line, end_line, start: lines[line - 1].start, end: lines[end_line - 1].text_end() };
        let source_hash = hex_digest(&text.as_bytes()[lines[line - 1].byte..lines[end_line - 1].text_end_byte()]);
        out.push(Heading {
            title: title.to_owned(),
            level,
            key: occurrence_key(Form::Rich, span, &source_hash),
            span,
            source_hash,
            ancestor_line,
            relations: relation_entries(&values),
            substantive_body: has_substance(&body) || metadata.0.iter().any(|(key, _)| !is_reserved(key)),
            body,
            metadata,
            block_names,
        });
    }
    Ok(out)
}

/// `semantic_blocks.body_offset`: the text of a section below its heading and its rows, as written.
pub fn body_of(section: &str) -> &str {
    let lines = lines(section);
    let (_, _, body) = split_metadata(lines.get(1..).unwrap_or(&[]), 2);
    lines.get(lines.len() - body.len()).map_or("", |line| &section[line.byte..])
}

/// Where the line with this number starts.
pub fn line_start(text: &str, number: usize) -> Option<usize> {
    lines(text).get(number.checked_sub(1)?).map(|line| line.byte)
}

/// `working_set._unit_words`: the first paragraph of the unit whose `relations:` row stands at byte `at`, and the unit's
/// id, or nothing when no such row stands there.
pub fn words_beside_a_link(text: &str, at: usize) -> Result<Option<(String, String)>, Halt> {
    let from = text[..at].rfind('\n').map_or(0, |end| end + 1);
    let row = text[from..].split('\n').next().unwrap_or_default();
    if !metadata_row(row).is_some_and(|(key, _)| block_label(key) == "relations") {
        return Ok(None);
    }
    let lines = lines(text);
    let Some(number) = lines.iter().position(|line| line.byte == from).map(|at| at + 1) else { return Ok(None) };
    let holds = |heading: &Heading| heading.relations.iter().any(|entry| entry.line == number);
    let Some(unit) = headings(text, &lines)?.into_iter().find(holds) else { return Ok(None) };
    let mut words: Vec<&str> = Vec::new();
    for line in self::lines(&unit.body) {
        if strip(line.body).is_empty() || heading_line(line.body).is_some() {
            break;
        }
        words.extend(line.body.split(is_space).filter(|word| !word.is_empty()));
    }
    Ok(Some((words.join(" "), unit.metadata.get("id").unwrap_or_default().to_owned())))
}

/// `_split_metadata`: the metadata rows at the head of a section, its `relations` values, and the rest.
fn split_metadata<'a>(lines: &[Line<'a>], first: usize) -> (Metadata, Vec<(String, usize)>, Vec<&'a str>) {
    let mut metadata = Metadata::default();
    let mut places: HashMap<String, usize> = HashMap::new();
    let mut values = Vec::new();
    work::add(lines.iter().map(|line| line.body.len() + 1).sum());
    let mut at = 0;
    while at < lines.len() {
        let line = lines[at].body;
        if !strip(line).is_empty() {
            let Some((key, value)) = metadata_row(line) else { break };
            let key = block_label(key);
            if key == "relations" {
                values.push((value.to_owned(), first + at));
            }
            // A later row gives the key its value and leaves it in its place.
            let place = *places.entry(key.clone()).or_insert(metadata.0.len());
            match metadata.0.get_mut(place) {
                Some(entry) => entry.1 = value.to_owned(),
                None => metadata.0.push((key, value.to_owned())),
            }
        }
        at += 1;
    }
    (metadata, values, lines[at..].iter().map(|line| line.body).collect())
}

fn relation_entries(values: &[(String, usize)]) -> Vec<RelationEntry> {
    let mut out = Vec::new();
    for (value, line) in values {
        let mut entries = split_entries(value);
        if entries.is_empty() {
            entries.push(String::new());
        }
        for raw in entries {
            let (raw_kind, target, has_colon) = match raw.split_once(':') {
                Some((kind, target)) => (kind, target, true),
                None => (raw.as_str(), "", false),
            };
            out.push(RelationEntry {
                raw_kind: strip(raw_kind).to_owned(),
                kind: block_label(raw_kind),
                target: strip(target).to_owned(),
                line: *line,
                has_colon,
                raw: raw.clone(),
            });
        }
    }
    out
}

/// `_split_relation_entries`: at each comma outside a wikilink.
fn split_entries(value: &str) -> Vec<String> {
    let mut entries = Vec::new();
    let (mut depth, mut start, mut at) = (0usize, 0, 0);
    while at < value.len() {
        let rest = &value[at..];
        if rest.starts_with("[[") {
            depth += 1;
            at += 2;
        } else if rest.starts_with("]]") && depth > 0 {
            depth -= 1;
            at += 2;
        } else {
            if rest.starts_with(',') && depth == 0 {
                entries.push(&value[start..at]);
                start = at + 1;
            }
            at += rest.chars().next().map_or(1, char::len_utf8);
        }
    }
    entries.push(&value[start..]);
    entries.into_iter().map(strip).filter(|entry| !entry.is_empty()).map(str::to_owned).collect()
}

fn has_substance(body: &str) -> bool {
    let mut fence = Fence::default();
    for line in lines(body) {
        let line = line.body;
        let inside = fence.is_open();
        if fence.covers(line) {
            if inside && fence.is_open() && !strip(line).is_empty() {
                return true;
            }
            continue;
        }
        let reserved = metadata_row(line).is_some_and(|(key, _)| is_reserved(&block_label(key)));
        if !strip(line).is_empty() && heading_line(line).is_none() && !reserved {
            return true;
        }
    }
    false
}

fn rich_unit(heading: &Heading, most: usize) -> Unit {
    let written = heading.metadata.get("category").and_then(|raw| categories(raw, most));
    let named = || vec![(heading.title.clone(), registry_label(&heading.title))];
    Unit {
        form: Form::Rich,
        span: heading.span,
        source_hash: heading.source_hash.clone(),
        key: heading.key.clone(),
        identity: Identity { signature: String::new(), fingerprints: Vec::new() },
        kind: registry_label(&heading.title),
        categories: written.unwrap_or_else(named),
        content: heading.body.clone(),
        tags: heading.metadata.get("tags").map(rich_tags).unwrap_or_default(),
        context: heading.metadata.get("context").filter(|text| {
            !text.is_empty() && !text.contains(['\r', '\n', '\x0b', '\x0c'])
        }).map(str::to_owned),
        anchor: heading.metadata.get("id").map(str::to_owned),
        title: Some(heading.title.clone()),
        level: Some(heading.level),
        metadata: heading.metadata.clone(),
        relations: heading
            .relations
            .iter()
            .filter(|entry| entry.has_colon && !entry.target.is_empty())
            .cloned()
            .collect(),
        block_names: heading.block_names.clone(),
    }
}

fn rich_tags(raw: &str) -> Vec<String> {
    let mut tags: Vec<String> = Vec::new();
    let mut known = HashSet::new();
    for entry in raw.split(',') {
        let tag = casefold(&nfkc(strip(entry)));
        if !is_valid_tag(&tag) {
            return Vec::new();
        }
        if known.insert(tag.clone()) {
            tags.push(tag);
        }
    }
    tags
}

/// `calendar_date`: exactly one ISO day.
pub fn calendar_date(raw: Option<&str>) -> Option<Date> {
    Date::parse(strip(raw?))
}

/// `^ {0,3}[-*+][ \t]+\[([^\]\r\n]*)\](.*)$`: the label and the text after it.
pub fn compact_line(line: &str) -> Option<(&str, &str)> {
    let indent = line.bytes().take_while(|&b| b == b' ').count();
    if indent > 3 {
        return None;
    }
    let rest = line[indent..].strip_prefix(['-', '*', '+'])?;
    let blanks = rest.bytes().take_while(|b| matches!(b, b' ' | b'\t')).count();
    let rest = rest[blanks..].strip_prefix('[')?;
    let end = rest.find(']')?;
    (blanks > 0).then(|| (&rest[..end], &rest[end + 1..]))
}

/// A task box is no category.
pub fn is_task_mark(label: &str) -> bool {
    matches!(label, "" | "x" | "X" | "-")
}

fn compact_units(lines: &[Line], compact_kind: &str, most: usize) -> Vec<Unit> {
    let mut out = Vec::new();
    let mut fence = Fence::default();
    for (at, line) in lines.iter().enumerate() {
        if fence.covers(line.body) {
            continue;
        }
        let Some((label, tail)) = compact_line(line.text()) else { continue };
        let label = strip(label);
        if is_task_mark(label) || tail.chars().next().is_some_and(|c| !is_space(c)) {
            continue;
        }
        let Some(categories) = categories(label, most) else { continue };
        let (content, tags, context, anchor) = suffixes(strip(tail));
        if content.is_empty() {
            continue;
        }
        let span = Span { line: at + 1, end_line: at + 1, start: line.start, end: line.text_end() };
        let source_hash = hex_digest(line.text().as_bytes());
        out.push(Unit {
            form: Form::Compact,
            span,
            key: occurrence_key(Form::Compact, span, &source_hash),
            source_hash,
            identity: Identity { signature: String::new(), fingerprints: Vec::new() },
            kind: compact_kind.to_owned(),
            categories,
            content,
            tags,
            context,
            anchor,
            title: None,
            level: None,
            metadata: Metadata::default(),
            relations: Vec::new(),
            block_names: Vec::new(),
        });
    }
    out
}

/// `_parse_suffixes`: the anchor, the context and the tags at the end of an observation.
pub fn suffixes(value: &str) -> (String, Vec<String>, Option<String>, Option<String>) {
    let mut rest = value;
    let mut anchor = None;
    if let Some(at) = rest.rfind('^') {
        let name = &rest[at + 1..];
        let alone = at == 0 || rest[..at].ends_with([' ', '\t']);
        if alone && is_anchor(name) {
            anchor = Some(name.to_owned());
            rest = rest[..at].trim_end_matches(is_space);
        }
    }
    let mut context = None;
    if let Some((before, inside)) = take_context(rest) {
        context = Some(inside.to_owned());
        rest = before;
    }
    let mut tags = Vec::new();
    rest = rest.trim_end_matches(is_space);
    while let Some(at) = rest.rfind('#') {
        let tag = &rest[at + 1..];
        let alone = at == 0 || rest[..at].ends_with([' ', '\t']);
        if !alone || tag.contains(is_space) || !is_valid_tag(tag) {
            break;
        }
        tags.push(tag.to_owned());
        rest = rest[..at].trim_end_matches(is_space);
    }
    tags.reverse();
    (strip(rest).to_owned(), tags, context, anchor)
}

/// `[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?`
pub fn is_anchor(name: &str) -> bool {
    (1..=64).contains(&name.len())
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        && !name.starts_with('-')
        && !name.ends_with('-')
}

fn is_escaped(text: &str, at: usize) -> bool {
    text[..at].bytes().rev().take_while(|&b| b == b'\\').count() % 2 == 1
}

fn take_context(value: &str) -> Option<(&str, &str)> {
    let text = value.trim_end_matches(is_space);
    if !text.ends_with(')') || is_escaped(text, text.len() - 1) {
        return None;
    }
    let mut depth = 0i32;
    for (at, c) in text.char_indices().rev() {
        if !matches!(c, '(' | ')') || is_escaped(text, at) {
            continue;
        }
        depth += if c == ')' { 1 } else { -1 };
        if depth == 0 {
            let before = &text[..at];
            return before
                .ends_with(is_space)
                .then(|| (before.trim_end_matches(is_space), strip(&text[at + 1..text.len() - 1])));
        }
    }
    None
}

fn authored(text: &str) -> J {
    J::str(strip(&text.replace("\r\n", "\n").replace('\r', "\n")))
}

/// `_semantic_unit_signature`: what makes two occurrences the same unit, wherever they stand.
fn signature(unit: &Unit) -> J {
    let (raw, key) = &unit.categories[0];
    let named = unit.form == Form::Rich && unit.metadata.get("category").is_none();
    let mut entries = vec![
        ("form", J::str(unit.form.name())),
        ("kind", J::str(&unit.kind)),
        ("category_raw_nfkc", J::Str(if named { key.clone() } else { nfkc(strip(raw)) })),
        ("category_key", J::str(key.as_str())),
        ("content", authored(&unit.content)),
        ("tags", J::Arr(unit.tags.iter().map(J::str).collect())),
        ("context", unit.context.as_deref().map_or(J::Null, authored)),
        (
            "metadata",
            J::Obj(
                unit.metadata.0.iter().filter(|(key, _)| key != "id").map(|(k, v)| (k.clone(), authored(v))).collect(),
            ),
        ),
        (
            "relations",
            J::Arr(
                unit.relations
                    .iter()
                    .map(|entry| {
                        J::obj([
                            ("kind", J::str(entry.kind.as_str())),
                            ("target", authored(&entry.target)),
                            ("raw", authored(&entry.raw)),
                        ])
                    })
                    .collect(),
            ),
        ),
    ];
    if unit.categories.len() > 1 {
        entries.push(("categories", J::Arr(unit.categories.iter().map(|(_, key)| J::str(key.as_str())).collect())));
    }
    J::Obj(entries.into_iter().map(|(key, value)| (key.to_owned(), value)).collect())
}

/// The most fingerprints that the units of one page may hold together. Each twin of a unit without an anchor holds
/// its own and those of all twins before it, so the stored form grows with the square of their number: a page of
/// equal observations could fill the memory.
const MAX_FINGERPRINTS: usize = 250_000;

/// `_identity_facts`: a unit without an anchor is told from its earlier twins by its number.
fn identify(units: &mut [Unit]) -> Derived<()> {
    // How many units had this signature, and the fingerprints of their numbers so far.
    let mut seen: HashMap<String, (usize, Vec<String>)> = HashMap::new();
    let mut held = 0;
    for unit in units {
        let facts = signature(unit);
        work::add(unit.content.len());
        let hash = hex_digest(dumps(&facts, UNICODE_COMPACT_SORTED).as_bytes());
        let (count, numbered) = seen.entry(hash.clone()).or_default();
        *count += 1;
        let fingerprint = |binding: [(&str, J); 2]| {
            let mut payload = vec![
                ("schema".to_owned(), J::str(IDENTITY_SCHEMA)),
                ("signature".to_owned(), facts.clone()),
            ];
            payload.extend(binding.map(|(key, value)| (key.to_owned(), value)));
            hex_digest(dumps(&J::Obj(payload), UNICODE_COMPACT_SORTED).as_bytes())
        };
        let fingerprints = match unit.anchor.as_deref().filter(|anchor| !anchor.is_empty()) {
            Some(anchor) => vec![fingerprint([("binding", J::str("anchor")), ("anchor", J::str(anchor))])],
            None => {
                held += *count;
                if held > MAX_FINGERPRINTS {
                    return Err(Refusal("a unit that is repeated too often"));
                }
                for number in numbered.len() + 1..=*count {
                    let number = J::Int(number as i64);
                    numbered.push(fingerprint([("binding", J::str("anonymous")), ("occurrence", number)]));
                }
                work::add(numbered.len());
                numbered.clone()
            }
        };
        unit.identity = Identity { signature: hash, fingerprints };
    }
    Ok(())
}

/// `[a-z]` under IGNORECASE, which also admits four letters whose case mapping reaches ASCII.
fn is_kind_letter(c: char, any_case: bool) -> bool {
    c.is_ascii_lowercase() || (any_case && (c.is_ascii_uppercase() || matches!(c, 'İ' | 'ı' | 'ſ' | 'K')))
}

/// A relation bullet: its kind as written, whether a colon follows, and the target text.
fn relation_bullet(line: &str, canonical: bool) -> Option<(&str, bool, &str)> {
    let rest = bullet(line)?;
    let part = |c: char| is_kind_letter(c, !canonical) || c.is_ascii_digit() || matches!(c, '_' | '.' | '-');
    let end = rest.find(|c| !part(c))?;
    let (kind, rest) = rest.split_at(end);
    if !kind.starts_with(|c| is_kind_letter(c, !canonical)) || !(2..=81).contains(&kind.chars().count()) {
        return None;
    }
    let link = rest.find("[[")?;
    let (gap, link) = rest.split_at(link);
    let blank = |text: &str| !text.is_empty() && text.bytes().all(|b| matches!(b, b' ' | b'\t'));
    let colon = if canonical {
        blank(gap).then_some(false)?
    } else {
        match gap.split_once(':') {
            Some((before, after)) => (before.chars().all(is_space) && blank(after)).then_some(true)?,
            None => (gap.chars().all(is_space) && gap.ends_with([' ', '\t'])).then_some(false)?,
        }
    };
    let inner = &link[2..];
    let end = inner.find(']')?;
    let (target, tail) = (&inner[..end], inner[end..].strip_prefix("]]")?);
    if target.is_empty() || (canonical && (target.contains('[') || !strip(tail).is_empty())) {
        return None;
    }
    Some((kind, colon, strip(target.split('|').next().unwrap_or(target))))
}

fn note_relations(lines: &[Line], found: &mut Units) {
    let mut in_fence = false;
    let mut section: Option<usize> = None;
    for (at, line) in lines.iter().enumerate() {
        let line = line.body;
        let head = line.trim_start_matches(is_space);
        if head.starts_with("```") || head.starts_with("~~~") {
            in_fence = !in_fence;
            continue;
        }
        if in_fence {
            continue;
        }
        if let Some((level, title)) = heading_line(line) {
            if joined(&lower(strip(title)), |c| is_space(c) || c == '-' || c == '_') == "relations" {
                section = Some(level);
                found.canonical_section_present = true;
            } else if section.is_some_and(|known| level <= known) {
                section = None;
            }
            continue;
        }
        let canonical = section.is_some();
        let listed = canonical && bullet(line).is_some();
        found.canonical_bullet_count += listed as usize;
        let matched = relation_bullet(line, canonical);
        if matched.is_none() && !listed {
            continue;
        }
        let (raw_kind, has_colon, target) = matched.map_or((None, false, ""), |(k, c, t)| (Some(k), c, t));
        found.notes.push(NoteRelation {
            raw_kind: raw_kind.map(str::to_owned),
            kind: raw_kind.map(|kind| lower(kind).replace('-', "_")).unwrap_or_default(),
            target: target.to_owned(),
            raw: strip(line).to_owned(),
            line: at + 1,
            canonical,
            has_colon,
        });
    }
}

/// `structural_summary`: the stored form of every occurrence, for `pages.structure_json`.
pub fn summary(found: &Units) -> J {
    let int = |value: usize| J::Int(value as i64);
    let text = |value: &str| J::str(value);
    let texts = |values: &[String]| J::Arr(values.iter().map(J::str).collect());
    let identity = |identity: &Identity| {
        J::obj([
            ("signature", text(&identity.signature)),
            ("fingerprints", texts(&identity.fingerprints)),
        ])
    };
    let units: HashMap<&str, &Unit> = found.units.iter().rev().map(|unit| (unit.key.as_str(), unit)).collect();
    let rich = found.headings.iter().map(|heading| {
        let unit = units.get(heading.key.as_str());
        let mut entries = vec![
            ("key", text(&heading.key)),
            ("title", text(&heading.title)),
            ("level", int(heading.level)),
            ("line", int(heading.span.line)),
            ("end_line", int(heading.span.end_line)),
            ("ancestor_line", heading.ancestor_line.map_or(J::Null, int)),
            ("metadata", J::Obj(heading.metadata.0.iter().map(|(k, v)| (k.clone(), text(v))).collect())),
            ("substantive_body", J::Bool(heading.substantive_body)),
            (
                "relations",
                J::Arr(
                    heading
                        .relations
                        .iter()
                        .map(|entry| {
                            J::obj([
                                ("raw_kind", text(&entry.raw_kind)),
                                ("kind", text(&entry.kind)),
                                ("target", text(&entry.target)),
                                ("raw", text(&entry.raw)),
                                ("line", int(entry.line)),
                                ("has_colon", J::Bool(entry.has_colon)),
                            ])
                        })
                        .collect(),
                ),
            ),
            ("source_hash", text(&heading.source_hash)),
            ("start_offset", int(heading.span.start)),
            ("end_offset", int(heading.span.end)),
            ("identity", unit.map_or(J::Null, |unit| identity(&unit.identity))),
        ];
        if !heading.block_names.is_empty() {
            entries.push(("block_names", texts(&heading.block_names)));
        }
        J::Obj(entries.into_iter().map(|(key, value)| (key.to_owned(), value)).collect())
    });
    let compact = found.units.iter().filter(|unit| unit.form == Form::Compact).map(|unit| {
        let mut entries = vec![
            ("key", text(&unit.key)),
            ("category_raw", text(&unit.categories[0].0)),
            ("category_key", text(&unit.categories[0].1)),
            ("anchor", unit.anchor.as_deref().map_or(J::Null, J::str)),
            ("line", int(unit.span.line)),
            ("end_line", int(unit.span.end_line)),
            ("source_hash", text(&unit.source_hash)),
            ("start_offset", int(unit.span.start)),
            ("end_offset", int(unit.span.end)),
            ("identity", identity(&unit.identity)),
        ];
        if unit.categories.len() > 1 {
            let pairs = unit.categories.iter().map(|(raw, key)| J::Arr(vec![text(raw), text(key)])).collect();
            entries.push(("categories", J::Arr(pairs)));
        }
        J::Obj(entries.into_iter().map(|(key, value)| (key.to_owned(), value)).collect())
    });
    let notes = found.notes.iter().map(|note| {
        J::obj([
            ("raw_kind", note.raw_kind.as_deref().map_or(J::Null, J::str)),
            ("kind", text(&note.kind)),
            ("target", text(&note.target)),
            ("raw", text(&note.raw)),
            ("line", int(note.line)),
            ("canonical", J::Bool(note.canonical)),
            ("has_colon", J::Bool(note.has_colon)),
        ])
    });
    J::obj([
        ("format", J::Int(STRUCTURAL_FORMAT)),
        ("rich", J::Arr(rich.collect())),
        ("compact", J::Arr(compact.collect())),
        ("notes", J::Arr(notes.collect())),
        ("canonical_section_present", J::Bool(found.canonical_section_present)),
        ("canonical_bullet_count", int(found.canonical_bullet_count)),
    ])
}
