//! `resolve-relation`: what the relation registry has for a label or for loose words, and the labels in the vault that
//! it has no entry for (`relation_vocabulary.resolve_relation`, `memory_schema.indexed_relation_observations`).
//!
//! The worker writes each definition as the text that the reply holds, so the engine orders and picks, and no word of
//! the registry is held here.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde::Deserialize;
use serde_json::Value;

use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::{self, Reader};
use crate::search;
use crate::search::pages::Pages;
use crate::search::units;
use crate::search::words;

use super::{record, Admitted, Given, Noting};

/// The status of a label that the registry has no entry for.
const UNREGISTERED: &str = "unregistered";
/// How many places a label is shown at (`indexed_relation_observations`).
const EXAMPLES: usize = 5;

/// The relation registry as `resolve_relation` reads it. Each `String` of JSON keeps its keys in Python's order.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// The parts of the reply that no argument changes.
    core_vocabulary: String,
    registry: String,
    honest_outcomes: String,
    /// The key that each other spelling stands for.
    aliases: HashMap<String, String>,
    /// What an exact match says of each key, or none where the worker resolves the key to another.
    exact: HashMap<String, Option<String>>,
    /// The vault's own relations, by key.
    extensions: Vec<Extension>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Extension {
    canonical: String,
    definition: String,
    /// The words of each text that may match, by the name of the text, in the order of the evidence.
    words: Vec<(String, BTreeSet<String>)>,
}

pub struct Asked {
    path: Option<String>,
    target: Option<String>,
    requested: Option<String>,
    terms: BTreeSet<String>,
    limit: usize,
    /// Where the page of the vault's relations and the page of the unregistered labels begin.
    extension: usize,
    observation: usize,
}

pub fn asked(given: &Given) -> Result<Asked, Reason> {
    given.only(&["path", "target", "query", "requested_relation", "continuation", "limit"])?;
    let (query, requested) = (given.text("query")?, given.text("requested_relation")?);
    let written = |text: &Option<String>| text.clone().filter(|text| !text.is_empty());
    if written(&query).is_none() && written(&requested).is_none() {
        return Err(Reason::ArgsUnported);
    }
    let mut terms = BTreeSet::new();
    for text in [&query, &requested].into_iter().flatten() {
        terms.extend(comparison_words(text)?);
    }
    let (extension, observation) = match given.text("continuation")? {
        None => (0, 0),
        Some(token) => {
            let (list, offset) = token.split_once(':').ok_or(Reason::ArgsUnported)?;
            // Python's `int` takes other spellings of a number, which no reply gives.
            let plain = (1..=9).contains(&offset.len()) && offset.bytes().all(|digit| digit.is_ascii_digit());
            let offset = offset.parse().ok().filter(|_| plain).ok_or(Reason::ArgsUnported)?;
            match list {
                "extensions" => (offset, 0),
                "observations" => (0, offset),
                _ => return Err(Reason::ArgsUnported),
            }
        }
    };
    Ok(Asked {
        path: given.text("path")?,
        target: given.text("target")?,
        requested: written(&requested).map(|requested| label(&requested)).transpose()?,
        terms,
        limit: given.limit()?,
        extension,
        observation,
    })
}

pub fn serve(reader: &Noting, admitted: &Admitted, config: &Config, asked: &Asked) -> Result<(J, Vec<Record>), Reason> {
    // Python counts the labels in the graph's rows, and says so when it cannot.
    search::whole(reader, &admitted.search)?;
    if !admitted.search.graph.enabled {
        return Err(Reason::GraphBehind);
    }
    let candidates = candidates(config, asked)?;
    let listed = page(&candidates, asked.extension, asked.limit).to_vec();
    let labels = observations(reader, admitted, config)?;
    let mut records = Vec::new();
    let mut pressure = Vec::new();
    for held in page(&labels, asked.observation, asked.limit) {
        let shown = held.shown()?;
        for path in held.places.iter().take(EXAMPLES).map(|(path, _)| path).collect::<BTreeSet<_>>() {
            records.push(record(reader, path, &shown)?);
        }
        pressure.push(shown);
    }
    let text = |value: &Option<String>| value.as_ref().map_or(J::Null, J::str);
    let extensions = extent("extensions", candidates.len(), listed.len(), asked.extension);
    let observed = extent("observations", labels.len(), pressure.len(), asked.observation);
    let reply = J::obj([
        ("core_vocabulary", written(&config.core_vocabulary)?),
        ("exact_matches", J::Arr(exact(config, asked)?)),
        ("candidates", J::Arr(listed)),
        ("extensions", extensions),
        ("unregistered_pressure", J::Arr(pressure)),
        ("observations", observed),
        ("registry", written(&config.registry)?),
        ("honest_outcomes", written(&config.honest_outcomes)?),
        ("selected_relation", J::Null),
        ("proposed_relation", J::Null),
        ("recurrence_available", J::Bool(true)),
        ("context", J::obj([("path", text(&asked.path)), ("target", text(&asked.target))])),
    ]);
    Ok((reply, records))
}

fn written(text: &str) -> Result<J, Reason> {
    J::from_compact(text).ok_or(Reason::RegistrySkew)
}

fn page<T>(items: &[T], offset: usize, limit: usize) -> &[T] {
    let start = offset.min(items.len());
    &items[start..(start + limit).min(items.len())]
}

/// `_page_metadata`.
fn extent(list: &str, total: usize, returned: usize, offset: usize) -> J {
    let next = offset + returned;
    let more = total > next;
    J::obj([
        ("total", J::Int(total as i64)),
        ("returned", J::Int(returned as i64)),
        ("omitted", J::Int((total - returned) as i64)),
        ("truncated", J::Bool(more)),
        ("continuation", if more { J::Str(format!("{list}:{next}")) } else { J::Null }),
    ])
}

/// `_exact_matches`: the entry that the label names, by its key or by another spelling.
fn exact(config: &Config, asked: &Asked) -> Result<Vec<J>, Reason> {
    let Some(requested) = &asked.requested else { return Ok(Vec::new()) };
    let canonical = config.aliases.get(requested).unwrap_or(requested);
    let Some(entry) = config.exact.get(canonical) else { return Ok(Vec::new()) };
    let J::Obj(entry) = written(entry.as_ref().ok_or(Reason::RegistrySkew)?)? else { return Err(Reason::RegistrySkew) };
    let mut shown = vec![
        ("match".to_owned(), J::str(if canonical == requested { "canonical" } else { "alias" })),
        ("requested_relation".to_owned(), J::str(requested)),
    ];
    shown.extend(entry);
    Ok(vec![J::Obj(shown)])
}

/// `_candidate` for each relation of the vault, by `_candidate_sort_key`: the more words match, the earlier, then the
/// more texts, then the key.
fn candidates(config: &Config, asked: &Asked) -> Result<Vec<J>, Reason> {
    let mut ranked = Vec::new();
    for extension in &config.extensions {
        let (mut matched, mut evidence) = (0, Vec::new());
        for (source, held) in &extension.words {
            let terms: Vec<J> = asked.terms.intersection(held).map(J::str).collect();
            if !terms.is_empty() {
                matched += terms.len();
                evidence.push(J::obj([("source", J::str(source)), ("terms", J::Arr(terms))]));
            }
        }
        let J::Obj(mut shown) = written(&extension.definition)? else { return Err(Reason::RegistrySkew) };
        let rank = (std::cmp::Reverse((matched, evidence.len())), &extension.canonical);
        shown.push(("canonical".to_owned(), J::str(&extension.canonical)));
        shown.push(("evidence".to_owned(), J::Arr(evidence)));
        ranked.push((rank, J::Obj(shown)));
    }
    ranked.sort_by(|one, next| one.0.cmp(&next.0));
    Ok(ranked.into_iter().map(|(_, shown)| shown).collect())
}

/// `relation_registry.normalize_relation`.
fn label(written: &str) -> Result<String, Reason> {
    if !words::foreign(written) {
        return Err(Reason::NameUnresolved);
    }
    let lower = read::py_strip(written).to_lowercase();
    let (mut label, mut gap) = (String::new(), false);
    for c in lower.trim_end_matches(':').chars() {
        let separates = fold::is_space(c) || c == '-';
        if !separates {
            label.push(c);
        } else if !gap {
            label.push('_');
        }
        gap = separates;
    }
    Ok(label)
}

/// `_authored_note_relation_label`: the label as a list item of the page writes it. The graph's rows keep its hyphens
/// as underscores.
pub(crate) fn authored(line: &str) -> Option<&str> {
    // What `[a-z]` takes in a pattern of Python that ignores case.
    let letter = |c: char| c.is_ascii_alphabetic() || matches!(c, '\u{130}' | '\u{131}' | '\u{17f}' | '\u{212a}');
    let item = line.trim_start_matches(fold::is_space).strip_prefix(['-', '*', '+'])?;
    let text = item.trim_start_matches(fold::is_space);
    if text.len() == item.len() || !text.starts_with(letter) {
        return None;
    }
    let rest = |c: char| letter(c) || c.is_ascii_digit() || matches!(c, '_' | '.' | '-');
    let ends = text.char_indices().skip(1).take(81).enumerate().find(|(at, (_, c))| *at == 80 || !rest(*c));
    let label = &text[..ends.map_or(text.len(), |(_, (at, _))| at)];
    (label.chars().count() > 1).then_some(label)
}

/// `text_scripts.comparison_words`.
fn comparison_words(text: &str) -> Result<Vec<String>, Reason> {
    let ascii = |c: char| !c.is_ascii_alphanumeric();
    if text.is_ascii() {
        return Ok(text.to_ascii_lowercase().split(ascii).filter(|word| !word.is_empty()).map(str::to_owned).collect());
    }
    if !words::foreign(text) {
        return Err(Reason::NameUnresolved);
    }
    #[derive(Clone, Copy, PartialEq)]
    enum Kind {
        Hiragana,
        Unspaced,
        Spaced,
    }
    let mut found = Vec::new();
    let mut parts: Vec<(Kind, String)> = Vec::new();
    let close = |parts: &mut Vec<(Kind, String)>, found: &mut Vec<String>| {
        let only = parts.iter().all(|(kind, _)| *kind == Kind::Hiragana);
        found.extend(parts.drain(..).filter(|(kind, _)| only || *kind != Kind::Hiragana).map(|(_, part)| part));
    };
    for c in words::folded(&words::separated(text)).chars() {
        if words::mark(c) && !parts.is_empty() {
            parts.last_mut().ok_or(Reason::StoreError)?.1.push(c);
            continue;
        }
        if !words::letter_or_number(c) {
            close(&mut parts, &mut found);
            continue;
        }
        let kind = match c {
            '\u{3040}'..='\u{309f}' => Kind::Hiragana,
            _ if words::unspaced(c) => Kind::Unspaced,
            _ => Kind::Spaced,
        };
        match parts.last_mut() {
            Some((last, part)) if *last == kind => part.push(c),
            _ => parts.push((kind, c.to_string())),
        }
    }
    close(&mut parts, &mut found);
    Ok(found)
}

/// A label of the vault that the registry has no entry for.
struct Unregistered {
    label: String,
    count: i64,
    /// Each page and heading once, in order.
    places: BTreeSet<(String, Option<String>)>,
}

impl Unregistered {
    fn shown(&self) -> Result<J, Reason> {
        // SQL orders a missing heading as an empty one, so of the two on one page either may come first.
        if self.places.iter().any(|(path, anchor)| anchor.is_none() && self.places.contains(&(path.clone(), Some(String::new())))) {
            return Err(Reason::PageUnported);
        }
        let place = |(path, anchor): &(String, Option<String>)| {
            J::obj([("path", J::str(path)), ("anchor", anchor.as_ref().map_or(J::Null, J::str))])
        };
        Ok(J::obj([
            ("raw_relation", J::str(&self.label)),
            ("registry_status", J::str(UNREGISTERED)),
            ("count", J::Int(self.count)),
            ("examples", J::Arr(self.places.iter().take(EXAMPLES).map(place).collect())),
        ]))
    }
}

/// What `GraphView._interpreted` reads of a row whose page decides its meaning.
#[derive(Deserialize)]
struct Metadata {
    #[serde(default)]
    line: Value,
    occurrence_key: Option<String>,
    #[serde(default)]
    canonical: Value,
    #[serde(default)]
    has_colon: Value,
    #[serde(default)]
    stored_relationship: Value,
}

/// Every label that the registry lacks, the most frequent first.
fn observations(reader: &Noting, admitted: &Admitted, config: &Config) -> Result<Vec<Unregistered>, Reason> {
    let pages = admitted.search.pages(reader);
    let graph = &admitted.search.graph;
    let lost = reader.fail(Reason::GraphBehind);
    let mut statement = reader
        .conn
        .prepare_cached(
            "SELECT source_path, source_anchor, raw_relation, registry_status, metadata FROM graph_edges \
             WHERE registry_status IN (?, ?)",
        )
        .map_err(&lost)?;
    let mut rows = statement.query([UNREGISTERED, &graph.candidate]).map_err(&lost)?;
    let mut lacked: HashMap<String, bool> = HashMap::new();
    let mut parents: HashMap<String, Option<units::Page>> = HashMap::new();
    let mut found: BTreeMap<String, Unregistered> = BTreeMap::new();
    while let Some(row) = rows.next().map_err(&lost)? {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        type Row = (String, Option<String>, Option<String>, String, Option<String>);
        let read = || -> rusqlite::Result<Row> { Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?)) };
        let (path, anchor, raw, status, metadata) = read().map_err(&lost)?;
        if !pages.speaks(&path)? {
            continue;
        }
        let raw = raw.unwrap_or_default();
        let metadata: Metadata =
            serde_json::from_str(metadata.as_deref().unwrap_or("{}")).map_err(|_| Reason::PageUnported)?;
        if status != UNREGISTERED {
            if !lacked.contains_key(&raw) {
                lacked.insert(raw.clone(), graph.meaning(&raw)?.is_none());
            }
            if !lacked[&raw] || !authors(reader, admitted, &pages, config, &mut parents, &path, &raw, &metadata)? {
                continue;
            }
        }
        let line = metadata.line.as_str().unwrap_or_default();
        let label = label(authored(line).unwrap_or(&raw))?;
        let held = found.entry(label.clone()).or_insert_with(|| Unregistered { label, count: 0, places: BTreeSet::new() });
        held.count += 1;
        reader.decides(&path);
        held.places.insert((path, anchor));
    }
    let mut found: Vec<Unregistered> = found.into_values().collect();
    // By the label where the counts are equal, as the map has them.
    found.sort_by_key(|held| std::cmp::Reverse(held.count));
    Ok(found)
}

/// Whether Python serves such a row of a label without an entry: its page still writes it as a relation.
#[allow(clippy::too_many_arguments)]
fn authors(
    reader: &Reader,
    admitted: &Admitted,
    pages: &Pages,
    config: &Config,
    parents: &mut HashMap<String, Option<units::Page>>,
    path: &str,
    raw: &str,
    metadata: &Metadata,
) -> Result<bool, Reason> {
    // A stored relationship has an entry, or Python drops it.
    if holds(&metadata.stored_relationship) {
        return Ok(false);
    }
    if !parents.contains_key(path) {
        let page = if pages.recalled(path)? { units::of_page(reader, admitted.search.units(), path)? } else { None };
        parents.insert(path.to_owned(), page);
    }
    let Some(page) = &parents[path] else { return Ok(false) };
    Ok(match metadata.occurrence_key.as_deref().filter(|key| !key.is_empty()) {
        Some(key) => page.unit(key).is_some(),
        // An old row without a colon is a relation only when the registry has its label as written.
        None => {
            holds(&metadata.canonical)
                || holds(&metadata.has_colon)
                || config.exact.contains_key(raw)
                || config.aliases.contains_key(raw)
        }
    })
}

/// Python's truth of a stored value.
fn holds(value: &Value) -> bool {
    match value {
        Value::Null | Value::Bool(false) => false,
        Value::String(text) => !text.is_empty(),
        Value::Number(number) => number.as_f64() != Some(0.0),
        Value::Array(items) => !items.is_empty(),
        Value::Object(fields) => !fields.is_empty(),
        Value::Bool(true) => true,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a label cut otherwise than Python's pattern cuts it, whose count then splits or joins.
    #[test]
    fn a_label_is_read_from_the_line_that_writes_it() {
        assert_eq!(authored("- applies-----to [[X]]"), Some("applies-----to"));
        assert_eq!(authored("  *\tKeeps.up_2: x"), Some("Keeps.up_2"));
        assert_eq!(authored("-applies [[X]]"), None);
        assert_eq!(authored("- a [[X]]"), None);
        assert_eq!(authored("- 7up"), None);
        assert_eq!(authored(&format!("- {}", "a".repeat(100))), Some("a".repeat(81).as_str()));
        assert_eq!(authored(&format!("- {}", "a".repeat(81))), Some("a".repeat(81).as_str()));
        assert_eq!(label(" Applies --\u{a0}to:: ").as_deref(), Ok("applies_to"));
        assert_eq!(label("applies :").as_deref(), Ok("applies_"));
    }

    /// Catches a script whose words come out whole, or whose grammar counts as words.
    #[test]
    fn words_split_where_the_script_changes() {
        let words = |text: &str| comparison_words(text).unwrap();
        assert_eq!(words("Applies_to 7-UP"), ["applies", "to", "7", "up"]);
        assert_eq!(words("エアコンの故障 Zorblex™"), ["エアコン", "故障", "zorblex"]);
        assert_eq!(words("ねこ é"), ["ねこ", "é"]);
        assert_eq!(words("Порт STRAßE"), ["порт", "strasse"]);
    }
}
