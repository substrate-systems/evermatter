//! The saved views that items name as evidence, each run once (`plan_progress._observe`).
//!
//! A view that Python could call invalid, or whose answer it could cut to fit, stays with Python: the reply says which
//! of the two happened, and this port does not settle that.

use std::collections::HashMap;

use serde_json::{json, Map, Value};

use super::{Binding, Limits, Missing, Records, Review, PLANNING, RECORDS};
use crate::filters::{Filter, Op};
use crate::json::J;
use crate::protocol::Reason;
use crate::records::{aggregates, filters_of, header_value, Collection, Kind, Query, Spec};
use crate::yaml::Y;

/// What a view gives to the review: no row and no aggregate.
#[derive(Clone)]
pub(super) struct Observed {
    pub collection_id: String,
    pub snapshot: String,
    pub matched: usize,
    pub returned: usize,
    pub truncated: bool,
}

impl Observed {
    pub fn shown(&self) -> J {
        J::obj([
            ("collection_id", J::str(self.collection_id.as_str())),
            ("snapshot", J::str(self.snapshot.as_str())),
            ("matched", J::Int(self.matched as i64)),
            ("returned", J::Int(self.returned as i64)),
            ("truncated", J::Bool(self.truncated)),
        ])
    }
}

type Outcome = Result<Observed, Missing>;

/// The views that the review ran, by the reference and the name that the items gave.
pub(super) struct Views<'a> {
    review: &'a Review<'a>,
    outcomes: HashMap<(String, String), Outcome>,
    pub executed: usize,
    /// An item names a view that the review had no run left for.
    pub truncated: bool,
}

impl<'a> Views<'a> {
    pub fn new(review: &'a Review<'a>) -> Views<'a> {
        Views { review, outcomes: HashMap::new(), executed: 0, truncated: false }
    }

    pub fn observe(&mut self, binding: &Binding, records: &mut Records) -> Result<Outcome, Reason> {
        let key = (binding.collection.clone(), binding.view.clone());
        if let Some(outcome) = self.outcomes.get(&key) {
            return Ok(outcome.clone());
        }
        if self.executed == self.review.admitted.state.limits.executions {
            self.truncated = true;
            return Ok(Err(Missing::Budget));
        }
        self.executed += 1;
        let outcome = self.review.run(binding, records)?;
        self.outcomes.insert(key, outcome.clone());
        Ok(outcome)
    }
}

/// The query of a saved view (`structured_collections._normalize_saved_view`).
struct View {
    filters: Vec<Value>,
    columns: Option<Vec<String>>,
    sort_by: Option<String>,
    descending: bool,
    aggregate: Option<String>,
    date_from: Option<String>,
    date_to: Option<String>,
    date_column: Option<String>,
    limit: Option<usize>,
}

fn text(value: &Y) -> Option<String> {
    if let Y::Str(text) = value { Some(text.clone()) } else { None }
}

/// A value of the header as JSON. None for one that JSON has no form for, such as a date.
fn plain(value: &Y) -> Option<Value> {
    Some(match value {
        Y::Null => Value::Null,
        Y::Bool(value) => json!(value),
        Y::Int(value) => json!(value),
        Y::Float(value) => Value::Number(serde_json::Number::from_f64(*value)?),
        Y::Str(value) => json!(value),
        Y::Seq(items) => Value::Array(items.iter().map(plain).collect::<Option<_>>()?),
        _ => return None,
    })
}

impl View {
    /// None for a definition that this port does not know to be valid.
    fn read(definition: &Y) -> Option<View> {
        let Y::Map(members) = definition else { return None };
        if members.is_empty() || !members.iter().all(|(name, _)| matches!(name.as_str(), "query" | "sort")) {
            return None;
        }
        let none = Vec::new();
        let asked = match definition.get("query") {
            Some(Y::Map(asked)) => asked,
            Some(_) => return None,
            None => &none,
        };
        let mut view = View {
            filters: Vec::new(),
            columns: None,
            sort_by: None,
            descending: false,
            aggregate: None,
            date_from: None,
            date_to: None,
            date_column: None,
            limit: None,
        };
        let mut sorted = false;
        for (name, value) in asked {
            match name.as_str() {
                "filters" => view.filters = filters(value)?,
                "columns" => {
                    let Y::Seq(names) = value else { return None };
                    let names: Vec<String> = names.iter().map(text).collect::<Option<_>>()?;
                    if names.is_empty() || (1..names.len()).any(|at| names[..at].contains(&names[at])) {
                        return None;
                    }
                    view.columns = Some(names);
                }
                "sort_by" => (view.sort_by, sorted) = (Some(text(value)?), true),
                "descending" => {
                    let Y::Bool(descending) = value else { return None };
                    (view.descending, sorted) = (*descending, true);
                }
                "aggregate" => view.aggregate = Some(text(value)?),
                "date_from" => view.date_from = Some(bound(value)?),
                "date_to" => view.date_to = Some(bound(value)?),
                "date_column" => view.date_column = Some(text(value)?),
                "limit" => {
                    let Some(Value::Number(limit)) = plain(value) else { return None };
                    view.limit = Some(limit.as_u64().filter(|limit| (1..=1000).contains(limit))? as usize);
                }
                // A row for each entry of a child table.
                _ => return None,
            }
        }
        if let Some(sort) = definition.get("sort") {
            let Y::Seq(sort) = sort else { return None };
            let [Y::Str(name), Y::Str(direction)] = sort.as_slice() else { return None };
            if sorted {
                return None;
            }
            view.sort_by = Some(name.clone());
            view.descending = match direction.as_str() {
                "asc" => false,
                "desc" => true,
                _ => return None,
            };
        }
        Some(view)
    }
}

fn bound(value: &Y) -> Option<String> {
    text(value).filter(|text| (1..=128).contains(&text.len()))
}

/// `structured_collections._normalize_saved_view_filters`: a list, or a value for each column.
fn filters(value: &Y) -> Option<Vec<Value>> {
    match value {
        Y::Map(columns) => {
            let mut columns: Vec<_> = columns.iter().collect();
            columns.sort_by(|left, right| left.0.cmp(&right.0));
            columns.into_iter().map(|(column, value)| Some(json!({"column": column, "op": "eq", "value": plain(value)?}))).collect()
        }
        Y::Seq(predicates) => predicates
            .iter()
            .map(|predicate| {
                let Y::Map(members) = predicate else { return None };
                let mut filter = Map::new();
                for (name, value) in members {
                    if !matches!(name.as_str(), "column" | "op" | "value") {
                        return None;
                    }
                    filter.insert(name.clone(), plain(value)?);
                }
                let op = filter.entry("op").or_insert_with(|| json!("eq"));
                let valued = !matches!(op.as_str()?, "exists" | "missing");
                (!valued || filter.contains_key("value")).then_some(Value::Object(filter))
            })
            .collect(),
        _ => None,
    }
}

/// Whether a filter names only values that its field declares (`_validate_saved_view_literals`).
fn is_declared(collection: &Collection, filter: &Value) -> bool {
    let choices = filter["column"].as_str().and_then(|name| collection.field(name)).and_then(|spec| spec.choices.as_ref());
    let Some(choices) = choices else { return true };
    let known = |value: &Value| value.is_string() && choices.contains(value);
    match (filter["op"].as_str(), &filter["value"]) {
        (Some("eq" | "ne"), value) => known(value),
        (Some("in" | "nin"), Value::Array(values)) => values.iter().all(known),
        (Some("in" | "nin"), value) => known(value),
        _ => true,
    }
}

impl Review<'_> {
    /// Run one view, or name why there is none to run.
    fn run(&self, binding: &Binding, records: &mut Records) -> Result<Outcome, Reason> {
        match self.listed.iter().find(|found| found.id == binding.id) {
            None => return Ok(Err(Missing::Collection)),
            Some(found) if found.type_name == PLANNING => return Ok(Err(Missing::Profile)),
            Some(_) => {}
        }
        let query = self.query(RECORDS);
        let collection = self.collection(&query, &binding.id)?;
        records.add(&collection.path, &collection.id, collection.revision);
        let manifest: String = query
            .conn
            .query_row(
                "SELECT m.manifest_text FROM collections c JOIN collection_manifests m USING(collection_id,manifest_version) \
                 WHERE c.collection_id=?",
                [&collection.id],
                |row| row.get(0),
            )
            .map_err(|error| query.failed(error))?;
        let views = header_value(&manifest, "views", query.control);
        let views = views.ok_or_else(|| query.control.refusal(Reason::CollectionShape))?;
        let definition = match &views {
            None => None,
            Some(Y::Map(views)) => views.iter().find(|(name, _)| *name == binding.view).map(|(_, definition)| definition),
            Some(_) => return Err(Reason::CollectionShape),
        };
        let Some(definition) = definition else { return Ok(Err(Missing::View)) };
        let view = View::read(definition).ok_or(Reason::ArgsUnported)?;
        observed(&query, &collection, &view, &self.admitted.state.limits).map(Ok)
    }
}

/// `record_formats.query_collection` with a view, as far as the review shows it.
fn observed(query: &Query, collection: &Collection, view: &View, limits: &Limits) -> Result<Observed, Reason> {
    if !view.filters.iter().all(|filter| is_declared(collection, filter)) {
        return Err(Reason::ArgsUnported);
    }
    let bytes = limits.view_bytes;
    let (mut filters, written) = filters_of(collection, &view.filters, bytes).ok_or(Reason::ArgsUnported)?;
    let selects = |name: &Option<String>| name.as_ref().is_none_or(|name| collection.field(name).is_some_and(Spec::selects));
    let columns = view.columns.as_deref();
    let known = columns.is_none_or(|columns| columns.iter().all(|name| collection.field(name).is_some()));
    if !selects(&view.sort_by) || !selects(&view.date_column) || !known {
        return Err(Reason::ArgsUnported);
    }
    for (op, bound) in [(Op::Gte, &view.date_from), (Op::Lte, &view.date_to)] {
        let Some(bound) = bound else { continue };
        let column = match &view.date_column {
            Some(column) => column,
            None => query.dated(collection)?,
        };
        let as_string = collection.field(column).is_some_and(|spec| spec.kind == Kind::String);
        let bound = Filter::new(column.to_owned(), op, &J::str(bound.as_str()), as_string);
        filters.push(bound.map_err(|_| Reason::ArgsUnported)?);
    }
    let seen = |matched, returned| Observed {
        collection_id: collection.id.clone(),
        snapshot: collection.snapshot.clone(),
        matched,
        returned,
        truncated: returned < matched,
    };

    if let Some(aggregate) = &view.aggregate {
        let reduction = query.state.aggregate.as_ref().ok_or(Reason::BadFrame)?;
        let (reply, _) = aggregates::serve(query, collection, reduction, aggregate, &filters, J::Null)?;
        let Some(J::Int(matched)) = reply.get("total_matched") else { return Err(Reason::PageUnported) };
        // An aggregate returns no row, and nothing of it is left out.
        return Ok(Observed { truncated: false, ..seen(*matched as usize, 0) });
    }

    // Python names the columns of a whole row by the first rows, and withholds a page with a row that has another.
    let lead = if columns.is_none() { query.state.limits.inference_rows } else { 0 };
    let limit = view.limit.unwrap_or(limits.view_rows).min(query.state.limits.max_rows);
    let found = query.select(collection, &filters, view.sort_by.as_deref(), view.descending, 0..limit, lead)?;
    if lead > 0 && found.leading.len() == lead {
        // Python can leave a link out while it does not know the pages yet, and then no row names the column.
        if collection.fields.iter().any(|(_, spec)| spec.links()) {
            return Err(Reason::ProjectedLinks);
        }
        let fields: Vec<&str> = collection.fields.iter().map(|(name, _)| name.as_str()).collect();
        let leading = query.held(collection, &fields, &found.leading)?;
        let paged = query.held(collection, &fields, &found.page)?;
        if leading.iter().zip(&paged).any(|(leading, paged)| leading.is_none() && paged.is_some()) {
            return Err(Reason::PageUnported);
        }
    }
    // The members around the rows, with the view's own query.
    let asked = 1024 + written.canonical().len() + columns.unwrap_or_default().iter().map(|name| 2 * name.len() + 8).sum::<usize>();
    // The token names the query and, with it, the definition of the view.
    if found.matched > found.page.len() && 2 * asked > limits.token_bytes {
        return Err(Reason::PageUnported);
    }
    let mut size = asked;
    let mut statement = query.whole_row(collection)?;
    for row_id in &found.page {
        if query.control.late() {
            return Err(Reason::Deadline);
        }
        let shown = query.row(&mut statement, collection, columns, *row_id)?;
        let row = J::Obj(shown.row.clone()).canonical();
        // Python measures the rows once with a space after each mark. A source takes its path and a hash.
        size += row.len() + row.bytes().filter(|byte| matches!(byte, b',' | b':')).count() + 2;
        size += J::str(shown.source.0.as_str()).canonical().len() + 72;
        // Python then leaves rows out until the page fits.
        if size > bytes {
            return Err(Reason::PageUnported);
        }
    }
    // A link that names nothing adds a note beside the rows, and the review shows neither.
    Ok(seen(found.matched, found.page.len()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::yaml::{self, Mode};

    fn read(text: &str) -> Option<View> {
        View::read(&yaml::parse_while(text, Mode::Frontmatter, &|| true).ok()?)
    }

    #[test]
    fn a_view_is_read_with_its_sort_in_either_place() {
        let view = read("query:\n  filters: {tone: warm, kind: oak}\n  limit: 3\nsort: [name, desc]").expect("a valid view");
        assert_eq!(view.filters, [json!({"column": "kind", "op": "eq", "value": "oak"}), json!({"column": "tone", "op": "eq", "value": "warm"})]);
        assert_eq!((view.sort_by.as_deref(), view.descending, view.limit), (Some("name"), true, Some(3)));
        let view = read("query:\n  sort_by: name\n  filters:\n    - {column: tone, value: warm}\n    - {column: kind, op: missing}").expect("a valid view");
        assert_eq!(view.filters, [json!({"column": "tone", "op": "eq", "value": "warm"}), json!({"column": "kind", "op": "missing"})]);
        assert!(!view.descending);
    }

    #[test]
    fn a_view_that_python_calls_invalid_or_reads_by_another_grammar_is_not_read() {
        for text in [
            "sql: SELECT 1", "query: {version: 1}", "query: {expand_children: true}", "query: {limit: 0}", "query: {limit: 1001}",
            "query: {limit: true}", "query: {columns: []}", "query: {columns: [a, a]}", "query: {sort_by: a}\nsort: [a, asc]",
            "sort: [a, up]", "query: {filters: [{column: a}]}", "query: {filters: {a: 2026-01-02}}", "query: {date_from: 2026-01-02}",
            "query: {}\nsource_snapshot: x",
        ] {
            assert!(read(text).is_none(), "{text}");
        }
    }
}
