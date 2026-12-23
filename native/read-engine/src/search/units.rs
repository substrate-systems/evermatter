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
#[derive(Debug, Deserialize)]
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
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Precision {
    grain: String,
    bound: String,
    /// The date rows that accept it.
    applies_to: HashSet<String>,
}

type Day = (u32, u32, u32);

impl Vocabulary {
    /// The kind of the unit that a heading opens, if it opens one. A heading that folds here otherwise than in the
    /// worker refuses.
    fn kind(&self, title: &str) -> Result<Option<&String>, Reason> {
        let label = title.trim_matches(space).trim_end_matches(':').trim_matches(space);
        if !words::portable(label) {
            return Err(Reason::PageUnported);
        }
        let folded: String = words::folded(label);
        let parts: Vec<&str> =
            folded.split(|c: char| space(c) || c == '_' || c == '-').filter(|part| !part.is_empty()).collect();
        let key = parts.join("_");
        if self.scoped.contains(&key) {
            return Err(Reason::PageUnported);
        }
        Ok(self.headings.get(&key))
    }

    /// `date_precision.is_history` of a unit's own rows.
    fn ended(&self, rows: &HashMap<String, Value>, today: Day) -> bool {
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

/// The occurrences that a page's parser stored.
#[derive(Deserialize)]
struct Stored {
    structure: Structure,
    parent_ref: Option<String>,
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
    metadata: HashMap<String, Value>,
    substantive_body: bool,
    identity: Option<Identity>,
}

/// An observation in one line.
#[derive(Deserialize)]
struct Line {
    key: String,
    line: i64,
    identity: Option<Identity>,
}

#[derive(Deserialize)]
struct Identity {
    #[serde(rename = "signature")]
    _signature: String,
}

/// One unit.
pub struct Unit {
    /// Its end date has passed.
    pub ended: bool,
}

/// A page's units by the key of their occurrence.
pub struct Page {
    pub parent_ref: Option<String>,
    pub units: HashMap<String, Unit>,
}

/// The units of the page at `path`, or None when the store holds no whole reading of it by this parser.
pub fn of_page(reader: &Reader, vocabulary: &Vocabulary, today: Day, path: &str) -> Result<Option<Page>, Reason> {
    let text: Option<Option<String>> = reader
        .conn
        .prepare_cached("SELECT structure_json FROM pages WHERE path = ?")
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::PageUnported))?;
    let Some(text) = text.flatten() else { return Ok(None) };
    let stored: Stored = serde_json::from_str(&text).map_err(|_| Reason::PageUnported)?;
    if stored.structural_complete != Some(true)
        || stored.parser_version != Some(reader.parser_version())
        || stored.structure.format != vocabulary.format
    {
        return Ok(None);
    }
    let units = emitted(&stored.structure, vocabulary, today)?;
    Ok(Some(Page { parent_ref: stored.parent_ref, units }))
}

fn emitted(structure: &Structure, vocabulary: &Vocabulary, today: Day) -> Result<HashMap<String, Unit>, Reason> {
    let mut units = HashMap::new();
    let mut ranges = Vec::new();
    let mut within = 0;
    for section in &structure.rich {
        // A section inside a unit is part of it, whatever its own heading says.
        if section.line <= within || section.level <= vocabulary.title_level || vocabulary.kind(&section.title)?.is_none() {
            continue;
        }
        within = section.end_line;
        if section.substantive_body {
            section.identity.as_ref().ok_or(Reason::PageUnported)?;
            ranges.push((section.line, section.end_line));
            units.insert(section.key.clone(), Unit { ended: vocabulary.ended(&section.metadata, today) });
        }
    }
    for line in &structure.compact {
        if !ranges.iter().any(|(first, last)| (*first..=*last).contains(&line.line)) {
            line.identity.as_ref().ok_or(Reason::PageUnported)?;
            units.insert(line.key.clone(), Unit { ended: false });
        }
    }
    Ok(units)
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

    /// A line inside a unit belongs to it, and a heading that the vocabulary does not know opens nothing: an edge from
    /// such a line would count twice or for a unit that nobody can read.
    #[test]
    fn a_unit_covers_the_lines_and_sections_below_it() {
        let section = |key: &str, title: &str, level: i64, line: i64, end: i64, body: bool| {
            json!({"key": key, "title": title, "level": level, "line": line, "end_line": end, "metadata": {},
                   "substantive_body": body, "identity": {"signature": key}})
        };
        let line = |key: &str, line: i64| json!({"key": key, "line": line, "identity": {"signature": key}});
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
        let mut keys: Vec<String> = emitted(&structure, &vocabulary(), (2026, 1, 1)).ok().unwrap().into_keys().collect();
        keys.sort();
        assert_eq!(keys, ["a", "c", "first"]);
        assert_eq!(vocabulary().kind("Ritual"), Err(Reason::PageUnported));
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
