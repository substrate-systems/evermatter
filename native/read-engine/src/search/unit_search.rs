//! The positive unit shortcuts in `find._find_semantic_units`. Raw labels propose occurrences.
//! The selected structure of the parent decides whether each occurrence is a unit and which axes it matches.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::Path;
use std::rc::Rc;

use rusqlite::params;
use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::sha256::hex_digest;
use crate::store::{Window, STORE_FILE};

use super::{current, identity, query, referents, units, words, Filters, Moves, Pages, State};

const UNPORTED: Reason = Reason::UnitSearchUnported;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Vocabulary {
    core: bool,
    categories: HashMap<String, Option<String>>,
    kinds: HashMap<String, Option<String>>,
    compact: String,
}

impl Vocabulary {
    fn category<'a>(&'a self, key: &'a str) -> &'a str {
        self.categories.get(key).and_then(Option::as_deref).unwrap_or(key)
    }

    fn kind<'a>(&'a self, key: &'a str) -> &'a str {
        self.kinds.get(key).and_then(Option::as_deref).unwrap_or(key)
    }
}

pub struct Asked {
    text: String,
    needles: Option<Vec<String>>,
    stems: Vec<String>,
    categories: HashSet<String>,
    kinds: HashSet<String>,
    filters: Filters,
    vault: bool,
    full: bool,
    keyword: bool,
    rerank: Option<bool>,
    limit: i64,
}

/// The ASCII part of `canonicalize_category`. Other spellings need Python's category grammar.
fn category_key(written: &str) -> Result<String, Reason> {
    let written = written.trim_matches(query::space);
    if written.len() > 64
        || !written.starts_with(|c: char| c.is_ascii_alphabetic())
        || !written
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b' ' | b'_' | b'-'))
    {
        return Err(UNPORTED);
    }
    units::label(written).map_err(|_| UNPORTED)
}

fn axis(value: Option<&Value>, resolve: impl Fn(&str) -> String, category: bool) -> Result<HashSet<String>, Reason> {
    let Some(value) = value.filter(|v| !v.is_null()) else {
        return Ok(HashSet::new());
    };
    let values = value.as_array().filter(|v| v.len() <= 64).ok_or(UNPORTED)?;
    values
        .iter()
        .map(|value| {
            let written = value
                .as_str()
                .filter(|text| text.is_ascii() && text.len() <= 128)
                .ok_or(UNPORTED)?;
            let key = if category {
                category_key(written)?
            } else {
                units::label(written).map_err(|_| UNPORTED)?
            };
            if key.is_empty() {
                return Err(UNPORTED);
            }
            Ok(resolve(&key))
        })
        .collect()
}

pub fn arguments(args: &Value, state: &State) -> Result<Option<Asked>, Reason> {
    let options = args.get("options").and_then(Value::as_object);
    let at = |name| options.and_then(|options| options.get(name));
    let inactive = |value: Option<&Value>| value.is_none_or(|v| v.is_null() || v.as_array().is_some_and(Vec::is_empty));
    if inactive(at("categories")) && inactive(at("kinds")) {
        return Ok(None);
    }
    let vocabulary = &state.unit_search;
    if !vocabulary.core || state.release_gate.is_some() {
        return Err(UNPORTED);
    }
    let mut asked = Asked {
        text: String::new(),
        needles: None,
        stems: Vec::new(),
        filters: Filters::default(),
        categories: axis(at("categories"), |key| vocabulary.category(key).to_owned(), true)?,
        kinds: axis(at("kinds"), |key| vocabulary.kind(key).to_owned(), false)?,
        vault: false,
        full: false,
        keyword: false,
        rerank: None,
        limit: state.default_limit,
    };
    for (name, value) in args.as_object().ok_or(UNPORTED)? {
        match (name.as_str(), value) {
            ("query", Value::String(text)) => asked.text.clone_from(text),
            ("limit", _) if !value.is_null() => asked.limit = value.as_i64().ok_or(UNPORTED)?,
            ("detail", Value::String(text)) if text == "full" => asked.full = true,
            ("detail", Value::String(text)) if text == "compact" => {}
            ("types" | "tags" | "projects", value) if !value.is_null() => {
                asked.filters.set(name, value).map_err(|_| UNPORTED)?
            }
            (
                "query" | "limit" | "detail" | "types" | "tags" | "projects" | "file_types" | "filters" | "deep"
                | "more" | "people",
                Value::Null,
            ) => {}
            ("filters", Value::Object(filters)) if filters.is_empty() => {}
            ("deep", Value::Bool(false)) => {}
            ("options", _) => {}
            _ => return Err(UNPORTED),
        }
    }
    for (name, value) in options.into_iter().flatten() {
        match (name.as_str(), value) {
            ("categories" | "kinds" | "rerank", Value::Null) => {}
            ("categories" | "kinds", Value::Array(_)) => {}
            ("rerank", Value::Bool(value)) => asked.rerank = Some(*value),
            ("scope", Value::String(scope)) if scope == "vault" => asked.vault = true,
            ("scope", Value::String(scope)) if scope == "kb" => {}
            ("mode", Value::String(mode)) if mode == "keyword" => asked.keyword = true,
            ("mode", Value::String(mode)) if mode == "hybrid" => {}
            ("result_level", Value::String(level)) if level == "auto" || level == "unit" => {}
            _ => return Err(UNPORTED),
        }
    }
    if asked.limit < 1
        || asked.limit > 100
        || !asked.text.is_ascii()
        || asked.text.len() > 512
        || asked.text.contains('\0')
    {
        return Err(UNPORTED);
    }
    if !asked.text.trim_matches(query::space).is_empty() {
        if asked.keyword {
            asked.needles = Some(query::needles(&asked.text.to_ascii_lowercase()));
        } else {
            if state.embeddings {
                return Err(Reason::VectorLane);
            }
            if referents::Cue::of(&asked.text, &state.referents)
                .map_err(|_| UNPORTED)?
                .is_some()
            {
                return Err(UNPORTED);
            }
            asked.stems = words::units(&asked.text, true)
                .map_err(|_| UNPORTED)?
                .into_iter()
                .flat_map(|unit| unit.stems)
                .collect();
        }
    }
    Ok(Some(asked))
}

fn checkpoint(reader: &Reader) -> Result<(), Reason> {
    reader.control.stop_reason().map_or(Ok(()), Err)
}

/// Seed from one axis. Either axis can prove completeness when both are given.
/// Separate indexed arms keep SQLite from materialising every secondary-category match before the cap.
fn seeds(reader: &Reader, state: &State, asked: &Asked) -> Result<BTreeSet<i64>, Reason> {
    let cap = asked.limit.max(8) * 8;
    let kind_labels = |wanted: &HashSet<String>| -> BTreeSet<String> {
        wanted
            .iter()
            .cloned()
            .chain(
                state
                    .unit_search
                    .kinds
                    .keys()
                    .filter(|key| wanted.contains(state.unit_search.kind(key)))
                    .cloned(),
            )
            .collect()
    };
    let read = |rows: &mut BTreeSet<i64>, sql: &str, labels: &BTreeSet<String>| -> Result<(), Reason> {
        let binds = serde_json::to_string(labels).map_err(|_| UNPORTED)?;
        let mut statement = reader.conn.prepare_cached(sql).map_err(reader.fail(UNPORTED))?;
        let mut found = statement
            .query(params![binds, cap + 1])
            .map_err(reader.fail(UNPORTED))?;
        let mut scanned = 0;
        while let Some(row) = found.next().map_err(reader.fail(UNPORTED))? {
            checkpoint(reader)?;
            scanned += 1;
            rows.insert(row.get(0).map_err(reader.fail(UNPORTED))?);
            if scanned > cap || rows.len() as i64 > cap {
                return Err(UNPORTED);
            }
        }
        Ok(())
    };
    let by_kind = "SELECT rowid FROM semantic_units INDEXED BY semantic_units_kind
                   WHERE kind IN (SELECT value FROM json_each(?1)) LIMIT ?2";
    let mut rows = BTreeSet::new();
    if !asked.kinds.is_empty() {
        match read(&mut rows, by_kind, &kind_labels(&asked.kinds)) {
            Ok(()) => return Ok(rows),
            Err(UNPORTED) if !asked.categories.is_empty() => rows.clear(),
            Err(reason) => return Err(reason),
        }
    }
    let labels = asked
        .categories
        .iter()
        .cloned()
        .chain(
            state
                .unit_search
                .categories
                .keys()
                .filter(|key| asked.categories.contains(state.unit_search.category(key)))
                .cloned(),
        )
        .collect();
    read(
        &mut rows,
        "SELECT rowid FROM semantic_units INDEXED BY semantic_units_category
         WHERE category IN (SELECT value FROM json_each(?1)) LIMIT ?2",
        &labels,
    )?;
    read(
        &mut rows,
        "SELECT u.rowid FROM unit_categories c INDEXED BY unit_categories_key
         CROSS JOIN semantic_units u ON u.parent_path = c.parent_path AND u.unit_ref = c.occurrence_key
         WHERE c.category_key IN (SELECT value FROM json_each(?1)) LIMIT ?2",
        &labels,
    )?;
    read(&mut rows, by_kind, &kind_labels(&asked.categories))?;
    Ok(rows)
}

struct Parent {
    page: Rc<super::Page>,
    selected: units::Page,
    stored: super::Stored,
    summary: Value,
    reference: String,
    status: J,
    superseded: bool,
}

impl Parent {
    fn load(reader: &Reader, pages: &Pages, state: &State, path: &str) -> Result<Self, Reason> {
        let page = pages.page(path)?;
        if page.media_type.is_some() || !page.superseded_by.is_empty() || page.title.contains('[') {
            return Err(UNPORTED);
        }
        let stored = pages.stored(path, &page)?;
        if stored.attributed || stored.cut || stored.file.is_some() {
            return Err(UNPORTED);
        }
        let text: String = reader
            .conn
            .prepare_cached("SELECT structure_json FROM pages WHERE path = ? AND length(structure_json) <= 262144")
            .and_then(|mut s| s.query_row([path], |row| row.get(0)))
            .map_err(reader.fail(UNPORTED))?;
        let selected = units::of_text(&text, state.units(), reader.parser_version())?.ok_or(Reason::UnitsBehind)?;
        let summary: Value = serde_json::from_str(&text).map_err(|_| UNPORTED)?;
        let version = pages.version(path)?;
        if selected.source.as_deref() != Some(version.as_str())
            || summary["prose_carriers"]["format"] != 1
            || summary["prose_carriers"]["body_length"].as_u64() != Some(stored.body.chars().count() as u64)
            || !summary["prose_carriers"]["owned"].as_array().is_some_and(Vec::is_empty)
            || !summary["prose_carriers"]["withheld"]
                .as_array()
                .is_some_and(Vec::is_empty)
            // Python counts the lines of a unit in two ways. Where they differ, it gives no unit of the page and says so
            // (`semantic_units.materialize_structural_unit`).
            || stored.body.contains(|c: char| c != '\n' && query::breaks(c))
        {
            return Err(UNPORTED);
        }
        let reference = match identity(reader, path)? {
            Some(id) => format!("{}{id}", reader.state.names.ref_prefix),
            None => crate::units::vault_ref(path),
        };
        if selected.parent_ref.as_ref().is_some_and(|held| held != &reference) {
            return Err(Reason::UnitsBehind);
        }
        let facts = pages.facts(path)?;
        let status = facts.status.as_deref().map_or(J::Null, J::str);
        let superseded = state.policy.superseded(&facts)?;
        Ok(Self {
            page,
            selected,
            stored,
            summary,
            reference,
            status,
            superseded,
        })
    }
}

#[derive(Deserialize)]
struct Occurrence {
    start_offset: usize,
    end_offset: usize,
    line: usize,
    end_line: usize,
    source_hash: String,
}

struct Candidate {
    parent: Rc<Parent>,
    path: String,
    reference: String,
    kind: String,
    categories: Vec<String>,
    raw: String,
    key: String,
    content: String,
    tags: J,
    context: J,
    anchor: J,
    form: &'static str,
    occurrence: Occurrence,
    score: Option<(usize, f64)>,
}

struct Row {
    path: String,
    occurrence: String,
    in_scope: bool,
    raw: String,
    key: String,
    content: String,
    tags: String,
    context: Option<String>,
    hash: String,
    generation: String,
}

impl Row {
    fn read(row: &rusqlite::Row<'_>, vault: bool) -> rusqlite::Result<Self> {
        Ok(Self {
            path: row.get(0)?,
            occurrence: row.get(1)?,
            in_scope: row.get(if vault { 3 } else { 2 })?,
            raw: row.get(4)?,
            key: row.get(5)?,
            content: row.get(6)?,
            tags: row.get(7)?,
            context: row.get(8)?,
            hash: row.get(9)?,
            generation: row.get(10)?,
        })
    }

    fn literal(&self, needles: &[String]) -> bool {
        // The metadata query uses SQLite lower() before the worker checks the selected unit.
        let lower = self.content.to_ascii_lowercase();
        needles.iter().all(|needle| lower.contains(needle))
    }
}

fn candidate(
    reader: &Reader,
    vocabulary: &Vocabulary,
    asked: &Asked,
    parent: Rc<Parent>,
    row: Row,
) -> Result<Option<Candidate>, Reason> {
    let Row {
        path,
        occurrence,
        raw,
        key,
        content,
        tags,
        context,
        hash,
        generation,
        ..
    } = row;
    let Some(unit) = parent.selected.unit(&occurrence) else {
        return Ok(None);
    };
    let kind = unit.kind.as_deref().unwrap_or(&vocabulary.compact);
    if !asked.kinds.is_empty() && !asked.kinds.contains(kind) {
        return Ok(None);
    }
    if parent.selected.source.as_deref() != Some(hash.as_str()) || parent.summary["parent_generation"] != generation {
        return Err(Reason::UnitsBehind);
    }
    let rich = unit.form == units::Form::Rich;
    let form = if rich { "rich" } else { "compact" };
    let mut found = None;
    for row in parent.summary["structure"][form].as_array().ok_or(UNPORTED)? {
        checkpoint(reader)?;
        if row["key"] == occurrence {
            found = Some(row);
            break;
        }
    }
    let row = found.ok_or(UNPORTED)?;
    let labels: Vec<&str> = match (rich, unit.rows.get("category")) {
        (true, Some(Value::String(written))) => {
            let mut labels = Vec::new();
            let mut keys = HashSet::new();
            for label in written.split(',').map(|label| label.trim_matches(query::space)) {
                let key = category_key(label)?;
                if labels.len() == 8 || !keys.insert(key) {
                    return Err(UNPORTED);
                }
                labels.push(label);
            }
            if labels.first() != Some(&raw.as_str()) || category_key(&raw)? != key {
                return Err(UNPORTED);
            }
            labels
        }
        (true, None) => vec![&raw],
        (true, _) => return Err(UNPORTED),
        (false, _) => unit.categories.iter().map(|(label, _)| label.as_str()).collect(),
    };
    let mut categories = Vec::new();
    for label in labels {
        let folded = units::label(label).map_err(|_| UNPORTED)?;
        let category = if rich
            && categories.is_empty()
            && !unit.rows.contains_key("category")
            && !vocabulary.categories.contains_key(&folded)
        {
            kind
        } else {
            vocabulary.category(&folded)
        };
        categories.push(category.to_owned());
    }
    if categories.is_empty()
        || !asked.categories.is_empty() && !categories.iter().any(|key| asked.categories.contains(key))
    {
        return Ok(None);
    }
    // The terminal filter may need to resolve identities inside quoted text. Let the worker do that for these units.
    if !unit.relations.is_empty()
        || unit
            .rows
            .keys()
            .any(|key| !matches!(key.as_str(), "id" | "category" | "tags" | "context"))
        || !content.is_ascii()
        || content.contains(['[', '<'])
        || content.contains("://")
        || context
            .as_ref()
            .is_some_and(|v| v.contains(['[', '<']) || v.contains("://"))
    {
        return Err(UNPORTED);
    }
    let occurrence = Occurrence::deserialize(row).map_err(|_| UNPORTED)?;
    let fragment = if let Some(anchor) = &unit.anchor {
        let mut count = 0;
        for other in &parent.selected.units {
            checkpoint(reader)?;
            count += usize::from(other.anchor.as_ref() == Some(anchor));
        }
        if count != 1 {
            return Err(UNPORTED);
        }
        crate::links::quoted(anchor)
    } else {
        crate::units::source_bound(&unit.fingerprint, &hash, parent.stored.revision)
    };
    let reference = format!("{}#{fragment}", parent.reference);
    if unit.anchor.is_some() && !crate::units::shadowed(reader, &path, std::slice::from_ref(&reference))?.is_empty() {
        return Err(UNPORTED);
    }
    Ok(Some(Candidate {
        path,
        reference,
        kind: kind.to_owned(),
        categories,
        raw,
        key,
        content,
        tags: J::from_compact(&tags).ok_or(UNPORTED)?,
        context: context.map_or(J::Null, J::str),
        anchor: unit.anchor.as_ref().map_or(J::Null, J::str),
        parent,
        form,
        occurrence,
        score: None,
    }))
}

impl Candidate {
    fn span(&self) -> Result<J, Reason> {
        let Occurrence {
            start_offset,
            end_offset,
            line,
            end_line,
            source_hash,
        } = &self.occurrence;
        let body = &self.parent.stored.body;
        // Python offsets count code points. Convert both boundaries before checking the canonical slice.
        let byte = |at| {
            body.char_indices()
                .map(|(byte, _)| byte)
                .chain([body.len()])
                .nth(at)
                .ok_or(UNPORTED)
        };
        let (start, end) = (byte(*start_offset)?, byte(*end_offset)?);
        if start >= end || hex_digest(&body.as_bytes()[start..end]) != *source_hash {
            return Err(Reason::UnitsBehind);
        }
        let position = |at| {
            let prefix: &str = &body[..at];
            let line = prefix.bytes().filter(|c| *c == b'\n').count() + 1;
            let column = prefix.rsplit('\n').next().unwrap_or("").chars().count() + 1;
            (line, column)
        };
        let ((first, column), (last, end_column)) = (position(start), position(end));
        if first != *line || last != *end_line {
            return Err(Reason::UnitsBehind);
        }
        Ok(J::obj([
            ("start_line", J::Int(first as i64)),
            ("start_column", J::Int(column as i64)),
            ("end_line", J::Int(last as i64)),
            ("end_column", J::Int(end_column as i64)),
            ("start_offset", J::Int(*start_offset as i64)),
            ("end_offset", J::Int(*end_offset as i64)),
        ]))
    }

    fn signals(&self) -> J {
        J::obj(
            self.score
                .map(|(rank, score)| [("bm25_rank", J::Int(rank as i64)), ("bm25_score", J::Float(score))])
                .into_iter()
                .flatten(),
        )
    }

    fn hit(&self, full: bool) -> Result<J, Reason> {
        let span = self.span()?;
        let excerpt = self
            .content
            .split(query::space)
            .filter(|word| !word.is_empty())
            .collect::<Vec<_>>()
            .join(" ");
        let excerpt = if excerpt.chars().count() > 320 {
            let prefix: String = excerpt.chars().take(319).collect();
            format!("{}…", prefix.trim_end_matches(query::space))
        } else {
            excerpt
        };
        let page = &self.parent.page;
        let mut hit = vec![
            ("result_type", J::str("semantic_unit")),
            ("unit_ref", J::str(&self.reference)),
        ];
        if full {
            hit.extend([
                ("form", J::str(self.form)),
                ("category_raw", J::str(&self.raw)),
                ("category_key", J::str(&self.key)),
            ]);
        }
        hit.push(("category", J::str(&self.categories[0])));
        if self.categories.len() > 1 {
            hit.push(("categories", J::Arr(self.categories.iter().map(J::str).collect())));
        }
        hit.push(("kind", J::str(&self.kind)));
        if full {
            hit.push(("content", J::str(&self.content)));
        }
        hit.push(("excerpt", J::str(excerpt)));
        if full {
            hit.extend([
                ("tags", self.tags.clone()),
                ("context", self.context.clone()),
                ("relations", J::Arr(vec![])),
            ]);
        }
        hit.push(("source_anchor", self.anchor.clone()));
        if full {
            hit.extend([
                ("source_span", span),
                ("source_hash", J::str(&self.occurrence.source_hash)),
            ]);
        }
        hit.extend([
            ("parent_path", J::str(&self.path)),
            ("parent_title", J::str(&page.title)),
            ("parent_type", page.page_type.as_deref().map_or(J::Null, J::str)),
            ("parent_status", self.parent.status.clone()),
            ("parent_updated", J::str(&page.updated)),
        ]);
        if full && self.score.is_some() {
            hit.push(("signals", self.signals()));
        }
        Ok(J::obj(hit))
    }
}

/// The exact-filter word lane uses BM25Okapi over the eligible units, including those with no query token.
fn rank(reader: &Reader, state: &State, asked: &Asked, mut rows: Vec<Candidate>) -> Result<Vec<Candidate>, Reason> {
    let order = |a: &Candidate, b: &Candidate| {
        a.path
            .cmp(&b.path)
            .then(a.occurrence.start_offset.cmp(&b.occurrence.start_offset))
            .then(a.form.cmp(b.form))
    };
    if asked.text.trim_matches(query::space).is_empty() || asked.keyword {
        rows.sort_by(|a, b| {
            let demotion = asked
                .needles
                .is_some()
                .then(|| a.parent.superseded.cmp(&b.parent.superseded));
            demotion
                .unwrap_or(std::cmp::Ordering::Equal)
                .then(b.parent.page.updated.cmp(&a.parent.page.updated))
                .then(b.path.cmp(&a.path))
                .then(order(a, b))
        });
        return Ok(rows);
    }
    // The metadata seed orders records newest-first, so equal-frequency terms enter the IDF sum in that order.
    rows.sort_by(|a, b| {
        b.parent
            .page
            .updated
            .cmp(&a.parent.page.updated)
            .then(b.path.cmp(&a.path))
            .then(order(a, b))
    });
    let (mut lengths, mut frequencies, mut vocabulary) = (Vec::new(), HashMap::new(), Vec::new());
    let mut corpus = Vec::new();
    for row in &rows {
        checkpoint(reader)?;
        let tokens: Vec<_> = words::units(&row.content, false)
            .map_err(|_| UNPORTED)?
            .into_iter()
            .flat_map(|unit| unit.stems)
            .collect();
        lengths.push(tokens.len());
        let mut local = HashMap::new();
        for token in tokens {
            let count = local.entry(token.clone()).or_insert(0);
            if *count == 0 {
                let frequency = frequencies.entry(token.clone()).or_insert(0);
                if *frequency == 0 {
                    vocabulary.push(token);
                }
                *frequency += 1;
            }
            *count += 1;
        }
        corpus.push(local);
    }
    if vocabulary.is_empty() || asked.stems.is_empty() {
        return Ok(Vec::new());
    }
    let size = rows.len() as f64;
    let average = lengths.iter().sum::<usize>() as f64 / size;
    let mut idf = HashMap::new();
    let mut sum = 0.0;
    for token in &vocabulary {
        let count = frequencies[token] as f64;
        let term = (size - count + 0.5).ln() - (count + 0.5).ln();
        sum += term;
        idf.insert(token, term);
    }
    let floor = 0.25 * (sum / vocabulary.len() as f64);
    let mut scored = Vec::new();
    for ((row, local), length) in rows.into_iter().zip(corpus).zip(lengths) {
        checkpoint(reader)?;
        let mut matched = false;
        let mut score = 0.0;
        for token in &asked.stems {
            let Some(&count) = local.get(token) else {
                continue;
            };
            matched = true;
            let term = idf[token];
            let weight = if term < 0.0 { floor } else { term };
            let count = f64::from(count);
            score += weight * (count * 2.5 / (count + 1.5 * (0.25 + 0.75 * length as f64 / average)));
        }
        if matched {
            scored.push((row, score));
        }
    }
    scored.sort_by(|(a, x), (b, y)| y.partial_cmp(x).unwrap_or(std::cmp::Ordering::Equal).then(order(a, b)));
    // Numerical near-ties of different scores cannot prove Python's order.
    if scored
        .windows(2)
        .any(|pair| pair[0].1 != pair[1].1 && (pair[0].1 - pair[1].1).abs() < 1e-12)
    {
        return Err(UNPORTED);
    }
    let mut preferred = Vec::new();
    for (at, (mut row, score)) in scored.into_iter().enumerate() {
        checkpoint(reader)?;
        let rounded = format!("{score:.6}").parse().map_err(|_| UNPORTED)?;
        row.score = Some((at + 1, rounded));
        let penalty = state.ranking.superseded_penalty;
        let tuned = if !row.parent.superseded {
            score
        } else if score >= 0.0 {
            score * penalty
        } else {
            score / penalty
        };
        preferred.push((row, tuned));
    }
    preferred.sort_by(|(a, x), (b, y)| {
        y.partial_cmp(x)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.parent.superseded.cmp(&b.parent.superseded))
            .then(order(a, b))
    });
    Ok(preferred.into_iter().map(|(row, _)| row).collect())
}

pub fn serve(
    request: &Request,
    state: &read::State,
    search: &State,
    asked: &Asked,
    window: &mut Window,
) -> Result<Reply, Reason> {
    let control = window.control();
    read::recall_settled(window, state, &control)?;
    let revision = window.revision;
    let conn = window.read(Path::new(STORE_FILE))?;
    let reader = Reader {
        conn,
        control: &control,
        state,
    };
    current(&reader, search)?;
    let pages = search.pages(&reader);
    let behind: bool = conn
        .query_row("SELECT EXISTS(SELECT 1 FROM store_derivation_queue)", [], |row| {
            row.get(0)
        })
        .map_err(reader.fail(Reason::DerivationBehind))?;
    if behind {
        return Err(Reason::DerivationBehind);
    }
    let mut parents = HashMap::<String, Rc<Parent>>::new();
    let mut selected = Vec::new();
    let mut references = HashSet::new();
    let mut matched = false;
    let probe = if asked.filters.of_projects() && !asked.text.trim_matches(query::space).is_empty() {
        Some(query::needles(&asked.text.to_ascii_lowercase()))
    } else {
        None
    };
    let mut unfiled = BTreeSet::new();
    let mut lookup = conn
        .prepare_cached(
            "SELECT parent_path, unit_ref, in_kb, in_vault, category_raw, category_key,
                         content, tags_json, context, parent_source_hash, parent_generation
                         FROM semantic_units WHERE rowid = ?",
        )
        .map_err(reader.fail(UNPORTED))?;
    for rowid in seeds(&reader, search, asked)? {
        checkpoint(&reader)?;
        let row = lookup
            .query_row([rowid], |r| Row::read(r, asked.vault))
            .map_err(reader.fail(UNPORTED))?;
        let path = &row.path;
        if !row.in_scope
            || asked.needles.as_ref().is_some_and(|needles| !row.literal(needles))
            || !pages.admissible(path)?
        {
            continue;
        }
        let parent = match parents.get(path) {
            Some(parent) => Rc::clone(parent),
            None => {
                let parent = Rc::new(Parent::load(&reader, &pages, search, path)?);
                parents.insert(path.clone(), Rc::clone(&parent));
                parent
            }
        };
        if let Some(row) = candidate(&reader, &search.unit_search, asked, parent, row)? {
            matched = true;
            if let Some(needles) = &probe {
                let content = row.content.to_ascii_lowercase();
                if needles.iter().all(|needle| content.contains(needle))
                    && asked.filters.parent(&reader, &row.path, true)?
                {
                    unfiled.insert((row.path.clone(), row.reference.clone(), row.parent.stored.revision));
                }
            }
            if asked.filters.parent(&reader, &row.path, false)? {
                if !references.insert(row.reference.clone()) {
                    return Err(UNPORTED);
                }
                selected.push(row);
            }
        }
    }
    let ranked = rank(&reader, search, asked, selected)?;
    let mut hits = Vec::new();
    let mut records = Vec::new();
    let mut top = Vec::new();
    for row in ranked.into_iter().take(asked.limit as usize) {
        checkpoint(&reader)?;
        let hit = row.hit(asked.full)?;
        top.push(J::obj([
            ("path", J::Null),
            ("type", J::Null),
            ("signals", row.signals()),
        ]));
        records.push(Record {
            path: row.path,
            unit: row.reference,
            revision: row.parent.stored.revision,
            fragment: serde_json::to_string(&hit).map_err(|_| UNPORTED)?,
            whole: false,
        });
        hits.push(hit);
    }
    let count = hits.len();
    let summary = match count {
        0 => "Found no matches.".to_owned(),
        1 => "Found 1 match.".to_owned(),
        _ => format!("Found {count} matches."),
    };
    let mut reply = vec![("user_summary", J::str(summary)), ("hits", J::Arr(hits))];
    let mut notice = String::new();
    if matched && !asked.keyword && !asked.text.trim_matches(query::space).is_empty() {
        notice.push_str("One search method failed, so these results may miss related pages.");
    }
    let unfiled_count = unfiled.len().min(asked.limit as usize);
    if unfiled_count > 0 {
        if !notice.is_empty() {
            notice.push(' ');
        }
        let floor = if asked.keyword && unfiled_count < asked.limit as usize {
            ""
        } else {
            "At least "
        };
        let matches = if unfiled_count == 1 {
            "match belongs"
        } else {
            "matches belong"
        };
        notice.push_str(&format!(
            "{floor}{unfiled_count} more {matches} to no project; search without the project filter to see them."
        ));
        for (path, unit, revision) in unfiled {
            checkpoint(&reader)?;
            records.push(Record {
                path,
                unit,
                revision,
                fragment: String::new(),
                whole: false,
            });
        }
    }
    if !notice.is_empty() {
        reply.push(("notice", J::str(notice)));
    }
    if count == 0 {
        reply.push(("next_action", Moves::step(&search.moves.miss)?));
    }
    let logged = J::obj([
        ("kind", J::str("query_log")),
        ("query", J::str(&asked.text)),
        ("mode", J::str(if asked.keyword { "keyword" } else { "hybrid" })),
        ("scope", J::str(if asked.vault { "vault" } else { "kb" })),
        ("filters", asked.filters.logged()),
        ("limit", J::Int(asked.limit)),
        ("rerank", asked.rerank.map_or(J::Null, J::Bool)),
        ("prefer_compiled", J::Bool(true)),
        ("prefer_used", J::Bool(false)),
        ("graph", J::Bool(true)),
        ("n_results", J::Int(count as i64)),
        ("top_k", J::Arr(top)),
    ]);
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply: J::obj(reply),
        records,
        intents: vec![logged],
        revision,
        timings: Timings::default(),
    })
}
