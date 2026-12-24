//! One value over the rows that the filters take (`query_data._aggregate` and the reductions of `query_compat`).

use std::collections::{HashMap, HashSet};

use super::rows::{self, field, undecided, Row, ROWS_PER_CHECK};
use super::{count, State};
use crate::filters;
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::records::reduce;
use crate::store::Window;

/// Python's text for the whole profile, which `profile` answers.
pub(super) const PROFILE: &str = "profile";

pub(super) fn strip(text: &str) -> &str {
    text.trim_matches(fold::is_space)
}

pub(super) fn aggregate(
    matched: &[&Row], asked: &str, date_column: Option<&str>, state: &State, window: &Window,
) -> Result<J, Reason> {
    let asked = strip(asked);
    if asked == "count" {
        return Ok(J::obj([("count", count(matched.len()))]));
    }
    let (function, column) = asked.split_once(':').ok_or(Reason::ArgsUnported)?;
    let (function, column) = (strip(function), strip(column));
    let most = state.limits.max_distinct;
    match function {
        "distinct" => {
            let (mut shown, mut seen) = (Vec::new(), HashSet::new());
            for value in values(matched, column, window) {
                let value = value?;
                // An object with the same members in another order is the same value.
                let key = match value {
                    J::Arr(_) | J::Obj(_) => dumped(value, true),
                    single => rows::text(single)?,
                };
                if seen.insert(key) && shown.len() < most {
                    shown.push(value.clone());
                }
            }
            let truncated = J::Bool(seen.len() > shown.len());
            Ok(J::obj([("distinct", J::Arr(shown)), ("n", count(seen.len())), ("truncated", truncated)]))
        }
        "group" => {
            // A group shows the last of its values and stands where its first one did.
            let mut places: HashMap<String, usize> = HashMap::new();
            let mut groups: Vec<(&J, usize)> = Vec::new();
            for value in values(matched, column, window) {
                let value = value?;
                let place = *places.entry(dumped(value, true)).or_insert(groups.len());
                if place == groups.len() {
                    groups.push((value, 0));
                }
                groups[place] = (value, groups[place].1 + 1);
            }
            groups.sort_by_cached_key(|(value, _)| dumped(value, false));
            let shown: Vec<J> = groups
                .iter()
                .take(most)
                .map(|(value, rows)| J::obj([("value", (*value).clone()), ("count", count(*rows))]))
                .collect();
            let truncated = J::Bool(groups.len() > shown.len());
            Ok(J::obj([("groups", J::Arr(shown)), ("n", count(groups.len())), ("truncated", truncated)]))
        }
        "latest" => latest(matched, date_column.unwrap_or(column), window),
        "min" | "max" | "sum" | "avg" => {
            let mut numbers = Vec::new();
            for value in values(matched, column, window) {
                numbers.extend(filters::number(value?).map_err(undecided)?);
            }
            if numbers.is_empty() {
                let note = format!("no numeric values in {}", rows::repr(&J::str(column))?);
                return Ok(J::obj([(function, J::Null), ("n", J::Int(0)), ("note", J::Str(note))]));
            }
            let value = J::Float(reduce(function, &numbers, state.compensated));
            Ok(J::obj([(function, value), ("n", count(numbers.len()))]))
        }
        _ => Err(Reason::ArgsUnported),
    }
}

fn dumped(value: &J, sorted: bool) -> String {
    let mut out = String::new();
    rows::dumps(value, sorted, &mut out);
    out
}

/// The value of each row in one column, in the order of the file.
pub(super) fn values<'a>(
    matched: &'a [&'a Row], column: &'a str, window: &'a Window,
) -> impl Iterator<Item = Result<&'a J, Reason>> {
    matched.iter().enumerate().map(move |(at, row)| {
        if at % ROWS_PER_CHECK == 0 {
            window.check()?;
        }
        field(&row.fields, column).map_err(undecided)
    })
}

/// `latest_aggregate`: the first row whose text in the column no other passes.
fn latest(matched: &[&Row], column: &str, window: &Window) -> Result<J, Reason> {
    let mut best: Option<(String, &Row)> = None;
    for (row, value) in matched.iter().zip(values(matched, column, window)) {
        let value = value?;
        if *value == J::Null {
            continue;
        }
        let text = rows::text(value)?;
        if best.as_ref().is_none_or(|(held, _)| text > *held) {
            best = Some((text, row));
        }
    }
    let row = best.map_or(Ok(J::Null), |(_, row)| row.shown())?;
    Ok(J::obj([("latest_by", J::str(column)), ("row", row)]))
}
