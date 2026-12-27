//! The values of a small dataset as text (`source_inspection.render_values`), and what a hit shows of one record.
//!
//! The index of the values holds a record only when Python read the same bytes, so their size, their depth and the
//! number of their rows are known to be in bounds. Only JSON is read here.

use std::collections::{BTreeSet, HashSet};

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;

use super::excerpt;
use super::query::Query;

/// How values become text (`read_engine_search_state._values`).
#[derive(Debug, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Shape {
    /// The names under which an object holds its records, in the order in which they are tried.
    rows: Vec<String>,
    most_bytes: usize,
    value_chars: usize,
    window_chars: usize,
}

/// One record: the path of each value and its text.
pub type Record = Vec<(String, String)>;

/// The records, and whether the bound cut the last ones off. None for a document that Python can read in another way:
/// a number that has no exact place here, a key held twice, or text that is no JSON for one of the two.
pub fn records(bytes: &[u8], shape: &Shape) -> Option<(Vec<Record>, bool)> {
    let document: J = serde_json::from_slice(bytes).ok()?;
    let rows = match &document {
        J::Arr(rows) => rows.iter().collect(),
        J::Obj(entries) => {
            let entries = distinct(entries)?;
            let named = |name: &String| {
                entries.iter().find_map(|(key, held)| match held {
                    J::Arr(rows) if key == name => Some(rows.iter().collect::<Vec<_>>()),
                    _ => None,
                })
            };
            shape.rows.iter().find_map(named).unwrap_or_else(|| vec![&document])
        }
        _ => return None,
    };
    let (mut records, mut used) = (Vec::new(), 0);
    for row in rows {
        let mut fields = Vec::new();
        let path = if matches!(row, J::Obj(_)) { "" } else { "value" };
        values(row, path, shape, &mut fields)?;
        let whole = fields.len();
        let fits = |(path, text): &(String, String)| {
            used += path.len() + text.len() + 3;
            used <= shape.most_bytes
        };
        let record: Record = fields.into_iter().take_while(fits).collect();
        let cut = record.len() < whole;
        if !record.is_empty() {
            records.push(record);
        }
        if cut {
            return Some((records, true));
        }
    }
    Some((records, false))
}

/// Each value under `value` that says something, by its dotted path.
fn values(value: &J, path: &str, shape: &Shape, fields: &mut Record) -> Option<()> {
    let below = |key: &str| if path.is_empty() { key.to_owned() } else { format!("{path}.{key}") };
    let text = match value {
        J::Null => return Some(()),
        J::Obj(entries) => {
            return distinct(entries)?.iter().try_for_each(|(key, held)| values(held, &below(key), shape, fields));
        }
        J::Arr(items) => {
            let mut items = items.iter().enumerate();
            return items.try_for_each(|(at, held)| values(held, &below(&at.to_string()), shape, fields));
        }
        J::Bool(held) => held.to_string(),
        J::Int(held) => held.to_string(),
        // Python writes others with an exponent, and a whole number that is too large here arrives as one of them.
        J::Float(held) if *held == 0.0 && held.is_sign_positive() || (1e-4..1e16).contains(&held.abs()) => {
            value.canonical()
        }
        J::Float(_) | J::Big(_) => return None,
        J::Str(held) => excerpt::collapse(held.chars()),
    };
    if !text.is_empty() {
        let shown = match text.char_indices().nth(shape.value_chars) {
            Some((end, _)) => format!("{}\u{2026}", &text[..end]),
            None => text,
        };
        fields.push((path.to_owned(), shown));
    }
    Some(())
}

/// Of two values under one key, Python keeps the last.
fn distinct(entries: &[(String, J)]) -> Option<&[(String, J)]> {
    let mut seen = HashSet::new();
    entries.iter().all(|(key, _)| seen.insert(key)).then_some(entries)
}

/// The excerpt and the text of a hit that shows this record from its first `matching` value on (`_hit`).
pub fn shown(
    record: &Record,
    matching: &[usize],
    shape: &Shape,
    query: &Query,
) -> Result<(String, String), Reason> {
    let lines: Vec<String> = record.iter().map(|(path, text)| format!("{path}: {text}")).collect();
    let first = *matching.first().ok_or(Reason::DatasetValues)?;
    let excerpt = excerpt::collapsed(&lines[first..].join("\n"), query).map_err(|_| Reason::PageUnported)?;
    Ok((excerpt, window(&lines, matching, shape.window_chars)))
}

/// The matching lines and the ones after them, as many whole lines as fit (`_window`).
fn window(lines: &[String], matching: &[usize], budget: usize) -> String {
    let size = |at: usize| lines[at].chars().count();
    let first = matching[0];
    let mut used = size(first).min(budget);
    let mut kept = BTreeSet::from([first]);
    let mut keep = |kept: &mut BTreeSet<usize>, at: usize| {
        let fits = used + size(at) < budget;
        if fits {
            used += size(at) + 1;
            kept.insert(at);
        }
        fits
    };
    for at in &matching[1..] {
        keep(&mut kept, *at);
    }
    for distance in 1.. {
        let mut added = false;
        for at in kept.clone() {
            let next = at + distance;
            added |= next < lines.len() && !kept.contains(&next) && keep(&mut kept, next);
        }
        if !added {
            break;
        }
    }
    loop {
        let mut text: String = lines[first].chars().take(budget).collect();
        let mut previous = first;
        for at in kept.iter().skip(1) {
            text.push_str(if *at > previous + 1 { "\n\u{2026}\n" } else { "\n" });
            text.push_str(&lines[*at]);
            previous = *at;
        }
        // The marks of a gap take room too.
        if kept.len() == 1 || text.chars().count() <= budget {
            return text;
        }
        kept.pop_last();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shape() -> Shape {
        Shape { rows: vec!["data".to_owned(), "rows".to_owned()], most_bytes: 60, value_chars: 8, window_chars: 20 }
    }

    fn lines(text: &str) -> Option<(Vec<Vec<String>>, bool)> {
        let line = |(path, text): &(String, String)| format!("{path}={text}");
        let (records, cut) = records(text.as_bytes(), &shape())?;
        Some((records.iter().map(|record| record.iter().map(line).collect()).collect(), cut))
    }

    /// A value that reads in another way than in Python would show the owner a record that is not in the file.
    #[test]
    fn values_read_as_python_writes_them() {
        let one = |text: &str| lines(text).map(|(records, _)| records.concat());
        assert_eq!(
            one(r#"{"b": [1.0, true, null, "", {"c": " two\n words "}], "a": 0.1, "d": []}"#).unwrap(),
            ["b.0=1.0", "b.1=true", "b.4.c=two word\u{2026}", "a=0.1"]
        );
        assert_eq!(one(r#"{"rows": [{}, 7, [8]], "data": "x"}"#).unwrap(), ["value=7", "value.0=8"]);
        for unlike in ["1e16", "0.00001", "-0", "99999999999999999999", "NaN", r#"{"a": 1, "a": 2}"#, r#""\ud800""#] {
            assert_eq!(one(&format!(r#"[{{"a": {unlike}}}]"#)), None, "{unlike}");
        }
        // Two shortest spellings are equally near to it. Python writes the even one, Rust the other.
        let wide = Shape { value_chars: 40, ..shape() };
        let (records, _) = records(b"[692861481143426.25]", &wide).unwrap();
        assert_eq!(records[0][0].1, "692861481143426.2");
    }

    /// A dataset that is cut without a word about it reads as a whole one.
    #[test]
    fn the_bound_cuts_between_two_values() {
        let text = r#"[{"name": "aaaaaa"}, {"name": "bbbbbb", "port": "cccccc"}, {"name": "dddddd"}, {"n": "e", "name": "ff"}, {"n": 1}]"#;
        let (records, cut) = lines(text).unwrap();
        assert_eq!((records.len(), &records[3], cut), (4, &vec!["n=e".to_owned()], true));
    }

    /// The text of a hit is held to its size, its gaps with it.
    #[test]
    fn a_window_shows_the_matching_lines_first() {
        let lines: Vec<String> = ["a: 1", "b: 2", "c: 3", "d: 4", "e: 5"].map(str::to_owned).into();
        assert_eq!(window(&lines, &[1], 20), "b: 2\nc: 3\nd: 4\ne: 5");
        assert_eq!(window(&lines, &[0, 4], 18), "a: 1\nb: 2\n\u{2026}\ne: 5");
        // With one more line the mark no longer fits, and the last line goes.
        assert_eq!(window(&lines, &[0, 4], 20), "a: 1\nb: 2\nc: 3");
        assert_eq!(window(&lines, &[0, 3], 10), "a: 1");
        assert_eq!(window(&lines, &[2], 3), "c: ");
    }
}
