//! The units of a page: the stored occurrences that the vault's vocabulary makes units of
//! (`semantic_units.interpret_structural_summary`). A unit stands on its own here and names its page.

use std::collections::{HashMap, HashSet};

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use crate::protocol::Reason;
use crate::read::Reader;
use crate::search::query::space;
use crate::search::words;

/// What the worker's registries say about units (`read_engine_search_state._units`).
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Vocabulary {
    /// The form of the stored occurrences (`semantic_units.STRUCTURAL_FORMAT`).
    format: i64,
    /// The kind of unit that each heading opens, by the heading's folded text.
    headings: HashMap<String, String>,
    /// Headings that open one only on pages of some projects or types.
    scoped: HashSet<String>,
    /// Headings up to this level never open a unit.
    title_level: i64,
    precisions: HashMap<String, Precision>,
    /// The precision of a date that names none.
    precision: String,
}

/// How much of a date is known (`date_precision.Precision`).
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
struct Precision {
    grain: String,
    bound: String,
    /// The date rows that accept it.
    applies_to: HashSet<String>,
}

type Day = (u32, u32, u32);

impl Vocabulary {
    /// The kind of the unit that a heading opens, if it opens one.
    fn kind(&self, title: &str) -> Result<Option<&String>, Reason> {
        let key = match label(title) {
            Ok(key) => key,
            Err(_) if self.outside(title) => return Ok(None),
            Err(reason) => return Err(reason),
        };
        if self.scoped.contains(&key) {
            return Err(Reason::PageUnported);
        }
        Ok(self.headings.get(&key))
    }

    /// Whether a heading keeps, however it folds, a letter of a script that none of the registry's own headings uses.
    fn outside(&self, title: &str) -> bool {
        let kept = title.chars().any(|c| c.is_alphabetic() && !words::portable(c.encode_utf8(&mut [0; 4])));
        kept && words::foreign(title) && self.headings.keys().chain(&self.scoped).all(|known| words::portable(known))
    }

    /// Whether a date row takes this precision (`date_precision.accepts`).
    pub fn accepts(&self, row: &str, precision: Option<&str>) -> bool {
        precision.is_none_or(|key| self.precisions.get(key).is_some_and(|known| known.applies_to.contains(row)))
    }

    /// The dates of a unit's own rows, each followed by its precision (`date_precision.stated`).
    pub fn dates(&self, rows: &HashMap<String, Value>) -> Vec<(String, String)> {
        let row = |name: &str| rows.get(name).and_then(Value::as_str).map(|text| text.trim_matches(space));
        let mut dates = Vec::new();
        for name in ["as_of", "until"] {
            let Some(date) = row(name).filter(|date| crate::search::calendar_day(date).is_some()) else { continue };
            let precise = format!("{name}_precision");
            let written = row(&precise).filter(|key| self.accepts(name, Some(key)));
            dates.push((name.to_owned(), date.to_owned()));
            dates.push((precise.clone(), written.unwrap_or(&self.precision).to_owned()));
        }
        dates
    }

    /// `date_precision.is_history` of a unit's own rows.
    pub fn ended(&self, rows: &HashMap<String, Value>, today: Day) -> bool {
        let row = |name: &str| rows.get(name).and_then(Value::as_str).map(|text| text.trim_matches(space));
        let Some((year, month, day)) = row("until").and_then(crate::search::calendar_day) else { return false };
        let written = row("until_precision").and_then(|key| self.precisions.get(key));
        let precision = written.filter(|precision| precision.applies_to.contains("until"));
        let Some(precision) = precision.or_else(|| self.precisions.get(&self.precision)) else { return false };
        match (precision.bound.as_str(), precision.grain.as_str()) {
            ("upper", _) => (year, month, day) <= today,
            (_, "year") => (year, 1, 1) <= today,
            (_, "month") => (year, month, 1) <= today,
            _ => (year, month, day) < today,
        }
    }
}

/// `semantic_language_registry.normalize_label`. A label that folds here otherwise than in the worker refuses.
pub fn label(written: &str) -> Result<String, Reason> {
    let label = written.trim_matches(space).trim_end_matches(':').trim_matches(space);
    if !words::portable(label) {
        return Err(Reason::PageUnported);
    }
    let folded: String = words::folded(label);
    let parts: Vec<&str> =
        folded.split(|c: char| space(c) || c == '_' || c == '-').filter(|part| !part.is_empty()).collect();
    Ok(parts.join("_"))
}

/// The occurrences that a page's parser stored.
#[derive(Deserialize)]
struct Stored {
    structure: Structure,
    parent_ref: Option<String>,
    parent_source_hash: Option<String>,
    parser_version: Option<i64>,
    structural_complete: Option<bool>,
}

#[derive(Deserialize)]
struct Structure {
    format: i64,
    rich: Vec<Section>,
    compact: Vec<Line>,
}

/// A heading and its text.
#[derive(Deserialize)]
struct Section {
    key: String,
    title: String,
    level: i64,
    line: i64,
    end_line: i64,
    start_offset: i64,
    metadata: HashMap<String, Value>,
    #[serde(default)]
    relations: Vec<Relation>,
    substantive_body: bool,
    identity: Option<Identity>,
}

/// An observation in one line.
#[derive(Deserialize)]
struct Line {
    key: String,
    category_raw: String,
    category_key: String,
    /// Set when it has more than one: each as written, with its key.
    categories: Option<Vec<(String, String)>>,
    anchor: Option<String>,
    line: i64,
    start_offset: i64,
    identity: Option<Identity>,
}

/// A relation that a unit names in its own rows.
#[derive(Debug, Deserialize)]
pub struct Relation {
    pub kind: String,
    pub target: String,
    pub has_colon: bool,
}

#[derive(Deserialize)]
struct Identity {
    signature: String,
    /// The unit's fingerprint as the first, the second, ... of the page's units that say the same.
    fingerprints: Vec<String>,
}

/// How a unit is written: `compact` sorts first, as its name does in Python.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Form {
    Compact,
    Rich,
}

/// One unit.
pub struct Unit {
    /// The key of its occurrence on the page.
    pub key: String,
    pub form: Form,
    /// The kind that its heading opens. None for an observation in one line.
    pub kind: Option<String>,
    /// Its heading, as written.
    pub title: String,
    /// The name that its author gave it.
    pub anchor: Option<String>,
    pub rows: HashMap<String, Value>,
    pub relations: Vec<Relation>,
    /// The categories of an observation in one line, each as written and with its key.
    pub categories: Vec<(String, String)>,
    /// What makes its address on the page (`semantic_units._bind_identities`): its fingerprint among the units that
    /// say the same.
    pub fingerprint: String,
    start: i64,
}

/// A page's units, in the order in which it writes them.
pub struct Page {
    pub parent_ref: Option<String>,
    /// The hash of the text that was read.
    pub source: Option<String>,
    pub units: Vec<Unit>,
}

impl Page {
    pub fn unit(&self, key: &str) -> Option<&Unit> {
        self.units.iter().find(|unit| unit.key == key)
    }
}

/// The units of the page at `path`, or None when the store holds no whole reading of it by this parser.
pub fn of_page(reader: &Reader, vocabulary: &Vocabulary, path: &str) -> Result<Option<Page>, Reason> {
    let text: Option<Option<String>> = reader
        .conn
        .prepare_cached("SELECT structure_json FROM pages WHERE path = ?")
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::PageUnported))?;
    let Some(text) = text.flatten() else { return Ok(None) };
    of_text(&text, vocabulary, reader.parser_version())
}

/// The same from a page's stored occurrences.
pub fn of_text(text: &str, vocabulary: &Vocabulary, parser_version: i64) -> Result<Option<Page>, Reason> {
    let stored: Stored = serde_json::from_str(text).map_err(|_| Reason::PageUnported)?;
    if stored.structural_complete != Some(true)
        || stored.parser_version != Some(parser_version)
        || stored.structure.format != vocabulary.format
    {
        return Ok(None);
    }
    let units = emitted(stored.structure, vocabulary)?;
    Ok(Some(Page { parent_ref: stored.parent_ref, source: stored.parent_source_hash, units }))
}

fn emitted(structure: Structure, vocabulary: &Vocabulary) -> Result<Vec<Unit>, Reason> {
    let mut units: Vec<(Unit, Identity)> = Vec::new();
    let mut ranges = Vec::new();
    let mut within = 0;
    for section in structure.rich {
        // A section inside a unit is part of it, whatever its own heading says.
        if section.line <= within || section.level <= vocabulary.title_level {
            continue;
        }
        let Some(kind) = vocabulary.kind(&section.title)? else { continue };
        within = section.end_line;
        if section.substantive_body {
            ranges.push((section.line, section.end_line));
            let anchor = match section.metadata.get("id") {
                None | Some(Value::Null) => None,
                Some(Value::String(id)) => Some(id.clone()).filter(|id| !id.is_empty()),
                Some(_) => return Err(Reason::PageUnported),
            };
            let unit = Unit {
                key: section.key,
                form: Form::Rich,
                kind: Some(kind.clone()),
                title: section.title,
                anchor,
                rows: section.metadata,
                relations: section.relations,
                categories: Vec::new(),
                fingerprint: String::new(),
                start: section.start_offset,
            };
            units.push((unit, section.identity.ok_or(Reason::PageUnported)?));
        }
    }
    for line in structure.compact {
        if !ranges.iter().any(|(first, last)| (*first..=*last).contains(&line.line)) {
            let unit = Unit {
                key: line.key,
                form: Form::Compact,
                kind: None,
                title: String::new(),
                anchor: line.anchor.filter(|anchor| !anchor.is_empty()),
                rows: HashMap::new(),
                relations: Vec::new(),
                categories: line.categories.unwrap_or_else(|| vec![(line.category_raw, line.category_key)]),
                fingerprint: String::new(),
                start: line.start_offset,
            };
            units.push((unit, line.identity.ok_or(Reason::PageUnported)?));
        }
    }
    units.sort_by_key(|(unit, _)| (unit.start, unit.form));
    let mut same: HashMap<String, usize> = HashMap::new();
    let mut bound = Vec::with_capacity(units.len());
    for (mut unit, identity) in units {
        let earlier = match unit.anchor {
            Some(_) => 0,
            None => {
                let count = same.entry(identity.signature).or_default();
                *count += 1;
                *count - 1
            }
        };
        unit.fingerprint = identity.fingerprints.into_iter().nth(earlier).ok_or(Reason::PageUnported)?;
        bound.push(unit);
    }
    Ok(bound)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn vocabulary() -> Vocabulary {
        let precision = |grain: &str, bound: &str| json!({"grain": grain, "bound": bound, "applies_to": ["as_of", "until"]});
        serde_json::from_value(json!({
            "format": 1, "title_level": 1, "headings": {"decision": "decision", "open_question": "question"},
            "scoped": ["ritual"], "precision": "day",
            "precisions": {"day": precision("day", "exact"), "year": precision("year", "exact"), "by": precision("day", "upper")},
        }))
        .unwrap()
    }

    /// A hit that shows a bound as an exact day, or a text that is no day, tells the reader more than the page does.
    #[test]
    fn a_date_is_shown_with_the_precision_that_the_unit_states() {
        let dates = |rows: Value| {
            let rows: HashMap<String, Value> = serde_json::from_value(rows).unwrap();
            vocabulary().dates(&rows).into_iter().map(|(row, value)| format!("{row}={value}")).collect::<Vec<_>>()
        };
        assert_eq!(
            dates(json!({"until": " 2024-03-01 ", "until_precision": "by", "as_of": "2021-01-01"})),
            ["as_of=2021-01-01", "as_of_precision=day", "until=2024-03-01", "until_precision=by"],
        );
        assert_eq!(dates(json!({"as_of": "2021-01-01", "as_of_precision": "nonsense"})), ["as_of=2021-01-01", "as_of_precision=day"]);
        assert!(dates(json!({"as_of": "soon", "until": 7, "until_precision": "by"})).is_empty());
    }

    /// A line inside a unit belongs to it, and a heading that the vocabulary does not know opens nothing: an edge from
    /// such a line would count twice or for a unit that nobody can read.
    #[test]
    fn a_unit_covers_the_lines_and_sections_below_it() {
        let section = |key: &str, title: &str, level: i64, line: i64, end: i64, body: bool| {
            json!({"key": key, "title": title, "level": level, "line": line, "end_line": end, "metadata": {},
                   "start_offset": line * 10, "substantive_body": body,
                   "identity": {"signature": "same", "fingerprints": [format!("{key} 1"), format!("{key} 2")]}})
        };
        let line = |key: &str, line: i64| {
            json!({"key": key, "category_raw": "Fact", "category_key": "fact", "line": line,
                   "start_offset": line * 10, "identity": {"signature": "same", "fingerprints": [format!("{key} 1"), format!("{key} 2"), format!("{key} 3")]}})
        };
        let structure: Structure = serde_json::from_value(json!({
            "format": 1,
            "rich": [
                section("title", "Decision", 1, 1, 90, true), section("notes", "Notes", 2, 2, 9, true),
                section("first", " Open  Question: ", 2, 10, 30, true), section("inner", "Decision", 3, 12, 14, true),
                section("empty", "decision", 2, 31, 40, false),
            ],
            "compact": [line("a", 5), line("b", 13), line("c", 33)],
        }))
        .unwrap();
        let units = emitted(structure, &vocabulary()).ok().unwrap();
        // Three units that say the same: each is told apart by its place among them.
        let read: Vec<_> = units.iter().map(|unit| (unit.key.as_str(), unit.fingerprint.as_str())).collect();
        assert_eq!(read, [("a", "a 1"), ("first", "first 2"), ("c", "c 3")]);
        assert_eq!(vocabulary().kind("Ritual"), Err(Reason::PageUnported));
        // No vault with one heading in another script would be served.
        assert_eq!(vocabulary().kind("\u{420}\u{435}\u{448}\u{435}\u{43d}\u{438}\u{435}"), Ok(None));
    }

    /// A unit that ends today still holds, and one that ends "in this year" is over.
    #[test]
    fn a_date_ends_a_unit_as_far_as_it_is_known() {
        let ended = |until: &str, precision: &str| {
            let rows = HashMap::from([("until".to_owned(), json!(until)), ("until_precision".to_owned(), json!(precision))]);
            vocabulary().ended(&rows, (2026, 6, 15))
        };
        let cases = [("2026-06-15", "", false), ("2026-06-14", "", true), ("2026-12-31", "year", true), ("2026-06-15", "by", true), ("2026-6-1", "", false), ("2027-12-31", "year", false)];
        for (until, precision, over) in cases {
            assert_eq!(ended(until, precision), over, "{until} {precision}");
        }
    }
}
