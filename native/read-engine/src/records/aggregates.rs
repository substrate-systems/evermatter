//! `query_records` with an aggregate: one value over the rows that the filters select. Python's path is
//! `query_engine.sqlite.execute_legacy` -> `query_data._aggregate`. `profile` stays with Python.

use serde::Deserialize;

use super::{
    bounded_json, records_of, reply_of, units_of, whole, with_id, Collection, Kind, Place, Query, Refused, Shown, Spec,
};
use crate::filters::{self, Filter, Totalled};
use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Record};

#[path = "aggregate_numbers.rs"]
mod numbers;

/// `state.records.aggregate`: what a reply with an aggregate depends on beside the store.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Reduction {
    /// `query_data.PROFILE_MAX_DISTINCT`.
    max_distinct: usize,
    /// Whether this Python's `sum` carries the low part that a float addition loses, as it does since 3.12.
    compensated: bool,
}

/// `numeric_aggregate`, over the numbers in the order of the collection's rows.
fn reduce(function: &str, numbers: &[f64], compensated: bool) -> f64 {
    let first_that = |better: fn(&f64, &f64) -> bool| {
        numbers.iter().copied().reduce(|best, next| if better(&next, &best) { next } else { best }).unwrap_or(0.0)
    };
    match function {
        "min" => return first_that(|next, best| next < best),
        "max" => return first_that(|next, best| next > best),
        _ => {}
    }
    let (mut total, mut lost) = (0.0_f64, 0.0_f64);
    for number in numbers {
        let sum = total + number;
        lost += if total.abs() >= number.abs() { (total - sum) + number } else { (number - sum) + total };
        total = sum;
    }
    if compensated && lost.is_finite() {
        total += lost;
    }
    if function == "avg" { total / numbers.len() as f64 } else { total }
}

/// `json.dumps(value, ensure_ascii=False)`; the spaces matter when a string can be a distinct key too.
fn dump(value: &J, sorted: bool, out: &mut String) {
    match value {
        J::Arr(items) => {
            out.push('[');
            for (index, item) in items.iter().enumerate() {
                if index > 0 {
                    out.push_str(", ");
                }
                dump(item, sorted, out);
            }
            out.push(']');
        }
        J::Obj(entries) => {
            let mut entries: Vec<_> = entries.iter().collect();
            if sorted {
                entries.sort_unstable_by(|left, right| left.0.cmp(&right.0));
            }
            out.push('{');
            for (index, (key, value)) in entries.into_iter().enumerate() {
                if index > 0 {
                    out.push_str(", ");
                }
                J::str(key.as_str()).write_compact(out, false);
                out.push_str(": ");
                dump(value, sorted, out);
            }
            out.push('}');
        }
        _ => value.write_compact(out, false),
    }
}

fn dumped(value: &J, sorted: bool) -> String {
    let mut out = String::new();
    dump(value, sorted, &mut out);
    out
}

/// `repeated`: the call as Python repeats it. `refused`: the refusal that is due when Python knows no such function.
/// `date_column`: the one that the call names, which a `latest` answer orders by.
pub(super) fn serve(
    query: &Query, collection: &Collection, reduction: &Reduction, (aggregate, date_column): (&str, Option<&str>),
    filters: &[Filter], repeated: J, refused: Option<&Refused>,
) -> Result<(J, Vec<Record>), Reason> {
    let strip = |text: &str| text.trim_matches(fold::is_space).to_owned();
    let asked = strip(aggregate);
    let (function, column) = match asked.split_once(':') {
        Some((function, column)) => (strip(function), Some(strip(column))),
        None => (asked, None),
    };
    // Values that are listed or counted apart, by what a row shows for a link.
    let listed = matches!(function.as_str(), "distinct" | "group");
    // The whole-read selector sees containers unchanged only without link projection or child presentation.
    let has_links = collection.fields.iter().any(|(_, spec)| spec.links());
    let plain_containers = collection.tables.is_empty() && !has_links;
    let spec = match (function.as_str(), &column) {
        ("count", None) => None,
        ("min" | "max" | "sum" | "avg", Some(name)) => {
            Some(collection.field(name).filter(|spec| spec.selects()).ok_or(Reason::ArgsUnported)?)
        }
        ("distinct" | "group", Some(name)) => {
            let spec = collection.field(name).filter(|spec| spec.orders() || plain_containers)
                .ok_or(Reason::ArgsUnported)?;
            // The public descriptor does not release a path through a compound field.
            if name.contains('.') {
                return Err(Reason::ArgsUnported);
            }
            // As for a filter on a link: another caller reads no value for one with no page.
            if spec.kind == Kind::Link && !query.state.link_text {
                return Err(Reason::ArgsUnported);
            }
            Some(spec)
        }
        // Child rows are projected by `query.row`. Link projection in the whole read needs additional proof.
        ("latest", Some(name)) if collection.tables.is_empty() || (!has_links && collection.tables.iter()
            .all(|table| table.columns.iter().all(|(_, spec)| !spec.links()))) =>
        {
            Some(collection.field(name).filter(|spec| spec.selects()).ok_or(Reason::ArgsUnported)?)
        }
        ("latest" | "profile", _) => return Err(Reason::ArgsUnported),
        (_, column) => {
            let refused = refused.ok_or(Reason::ArgsUnported)?;
            if column.as_ref().is_some_and(|name| !collection.field(name).is_some_and(Spec::selects)) {
                return Err(Reason::ArgsUnported);
            }
            // Python knows the function only after it chose the rows.
            query.scan(collection, filters, None, true, false, |_, _, _| Ok(()))?;
            return Ok((refused.reply(), Vec::new()));
        }
    };
    // `latest` is by the date column where there is one, whichever column it names.
    let column = match date_column {
        _ if function != "latest" => column.as_deref(),
        Some(named) => Some(named),
        None if collection.field("date").is_some() => {
            if !collection.field("date").is_some_and(Spec::selects) {
                return Err(Reason::ArgsUnported);
            }
            let leading = query.select(collection, &[], None, false, 0..0, query.state.limits.inference_rows)?;
            let fields: Vec<&str> = std::iter::once("date").chain(collection.linked()).collect();
            let inferred = query.held(collection, &fields, &leading.leading)?[0].is_some();
            if inferred { Some("date") } else { column.as_deref() }
        }
        None => column.as_deref(),
    };
    if function == "latest" {
        // Python reads the columns from the leading rows, and its note names the links in them.
        let links: Vec<&str> = collection.linked().collect();
        if !links.is_empty() {
            let first = query.select(collection, &[], None, false, 0..0, query.state.limits.inference_rows)?;
            query.held(collection, &links, &first.leading)?;
        }
    }
    // Python can add a note when a listed value is the text of a link with no page, in any row.
    let mut selected: Vec<(Place<String>, i64, J)> = Vec::new();
    let mut matched = 0;
    query.scan(collection, filters, column, true, listed, |row_id, (file, key, added, row), value| {
        if let Some(value) = value {
            matched += 1;
            if spec.is_some() {
                let value = match value {
                    J::Arr(items) if items.is_empty() => J::Null,
                    value => value,
                };
                selected.push(((file.to_owned(), key.to_owned(), added, row), row_id, value));
            }
        }
        Ok(())
    })?;
    // Float sums, first occurrences and ties depend on the order.
    selected.sort_unstable_by(|left, right| left.0.cmp(&right.0));
    let values = selected.iter().map(|(_, _, value)| value);
    let count = |count: usize| J::Int(count as i64);
    // As for a row: a reply holds no whole number outside `i64`, and Python does.
    let sent = |value: &J| if bounded_json(value) { Ok(value.clone()) } else { Err(Reason::PageUnported) };
    // The one row that a `latest` answer returns, outside the page.
    let mut latest: Option<Shown> = None;
    let answer = match (function.as_str(), column) {
        ("distinct", Some(_)) => {
            let mut seen = std::collections::HashSet::new();
            let mut shown = Vec::new();
            for value in values {
                let key = match value {
                    J::Arr(_) | J::Obj(_) => dumped(value, true),
                    _ => filters::python_str(value).map_err(|_| Reason::ArgsUnported)?,
                };
                if seen.insert(key) && shown.len() < reduction.max_distinct {
                    shown.push(sent(value)?);
                }
            }
            let truncated = J::Bool(seen.len() > shown.len());
            J::obj([("distinct", J::Arr(shown)), ("n", count(seen.len())), ("truncated", truncated)])
        }
        ("group", Some(_)) => {
            // Equality sorts the object keys. Presentation keeps the last value and orders by its own key order.
            let mut groups = std::collections::HashMap::<String, (&J, usize)>::new();
            for value in values {
                let entry = groups.entry(value.canonical()).or_insert((value, 0));
                *entry = (value, entry.1 + 1);
            }
            let mut ordered: Vec<_> = groups.values().copied().collect();
            ordered.sort_by_cached_key(|(value, _)| dumped(value, false));
            let shown = ordered
                .iter()
                .take(reduction.max_distinct)
                .map(|&(value, rows)| Ok(J::obj([("value", sent(value)?), ("count", count(rows))])))
                .collect::<Result<Vec<J>, Reason>>()?;
            let truncated = J::Bool(groups.len() > shown.len());
            J::obj([("groups", J::Arr(shown)), ("n", count(groups.len())), ("truncated", truncated)])
        }
        ("latest", Some(by)) => {
            // `query_compat.latest_aggregate`: the first row, in input order, whose value prints greatest.
            let mut best: Option<(String, i64)> = None;
            for (_, row_id, value) in &selected {
                let printed = match value {
                    J::Null => continue,
                    J::Str(text) => text.clone(),
                    J::Int(number) => number.to_string(),
                    _ => return Err(Reason::ArgsUnported),
                };
                if best.as_ref().is_none_or(|(kept, _)| printed > *kept) {
                    best = Some((printed, *row_id));
                }
            }
            if let Some((_, row_id)) = best {
                let shown = query.row(&mut query.whole_row(collection)?, collection, None, row_id)?;
                if !bounded_json(&J::Obj(shown.row.clone())) {
                    return Err(Reason::PageUnported);
                }
                query.proved(std::slice::from_ref(&shown))?;
                latest = Some(shown);
            }
            latest_of(by, latest.as_ref().map(|shown| shown.row.clone()))
        }
        (name, Some(column)) => {
            let mut totalled = Totalled::default();
            for value in values {
                numbers::add(&mut totalled, value, matches!(name, "min" | "max"))?;
            }
            let Totalled { numbers, left_out, in_part } = totalled;
            let value = if numbers.is_empty() { None } else { Some(reduce(name, &numbers, reduction.compensated)) };
            if value.is_some_and(|value| !value.is_finite()) {
                return Err(Reason::ArgsUnported);
            }
            let note = match value {
                None => Some(format!("no numeric values in {}", numbers::quoted(column)?)),
                Some(_) if left_out + in_part > 0 => Some(format!(
                    "not every value in {} is a plain number: {left_out} left out, {in_part} read only \
                     in part, as 5 from '<5', 45 from '45 min' or 1.234 from '1,234'", numbers::quoted(column)?
                )),
                Some(_) => None,
            };
            let answer = [(name, value.map_or(J::Null, J::Float)), ("n", count(numbers.len()))];
            J::obj(answer.into_iter().chain(note.map(|note| ("note", J::Str(note)))))
        }
        (_, None) => J::obj([("count", count(matched))]),
    };
    if listed {
        if !bounded_json(&answer) {
            return Err(Reason::PageUnported);
        }
        query.proved_values(std::iter::once(&answer))?;
    }

    let unit = spec.and_then(|spec: &Spec| spec.unit.as_deref()).filter(|_| {
        matches!(function.as_str(), "min" | "max" | "sum" | "avg")
    });
    // A `latest` answer names the units by the fields of its row (`record_governance._measured_names`).
    let units = match &latest {
        Some(shown) => units_of(
            shown.row.iter().filter_map(|(name, _)| Some((name.as_str(), collection.field(name)?.unit.as_deref()?))),
            &query.state.units,
        ),
        None => units_of(unit.map(|key| (function.as_str(), key)), &query.state.units),
    };
    let rendered = if query.state.flat {
        None
    } else {
        Some(("rendered", J::Str(whole::rendered(collection, &repeated, &[], Vec::new(), answer.clone())?)))
    };
    // Its row gets an id and its last change after the text is made, as the rows of a page do.
    let answer = match &latest {
        Some(shown) => {
            let mut row = with_id(shown);
            query.mark(collection, shown, &mut row)?;
            latest_of(column.unwrap_or_default(), Some(row))
        }
        None => answer,
    };
    let (rows, sources) = (Vec::new(), Vec::new());
    let reply = reply_of(collection, &collection.snapshot, rows, sources, matched, J::Null, answer, repeated);
    let reply = J::obj(reply.into_iter().chain(units).chain(rendered));
    // Python cuts or refuses an answer near its cap, which it measures on another rendering.
    if reply.canonical().len() > query.state.limits.response_bytes / 4 {
        return Err(Reason::PageUnported);
    }
    Ok((reply, records_of(collection, latest.as_slice())))
}

fn latest_of(by: &str, row: Option<Vec<(String, J)>>) -> J {
    J::obj([("latest_by", J::str(by)), ("row", row.map_or(J::Null, J::Obj))])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_sum_keeps_the_low_part_only_where_python_does() {
        let tenths = [0.1; 10];
        assert_eq!(reduce("sum", &tenths, true), 1.0);
        assert_eq!(reduce("sum", &tenths, false), 0.9999999999999999);
        assert_eq!(reduce("avg", &[1e16, 1.0, -1e16], true), 1.0 / 3.0);
        assert_eq!(reduce("sum", &[1e16, 1.0, -1e16], false), 0.0);
    }

    #[test]
    fn the_first_of_equal_numbers_is_the_least_and_the_greatest() {
        assert!(reduce("min", &[0.0, -0.0], true).is_sign_positive());
        assert!(reduce("max", &[-0.0, 0.0], true).is_sign_negative());
    }
}
