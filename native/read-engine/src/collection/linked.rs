//! What an inspection says about other collections and about the saved queries: `references`, `links`, `inbound`,
//! `saved_views` and `sql_views`.

use serde::Deserialize;
use serde_json::Value;

use super::contract::{given, Contract, Spec};
use super::{finding, whole, Collection, Inspection};
use crate::json::J;
use crate::links;
use crate::protocol::Reason;
use crate::read;
use crate::sha256;
use crate::yaml::Y;

/// The mark of a value that no citation finds (`reference_index.UNINDEXED`), and the limits and closed sets of the
/// saved queries.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Forms {
    unindexed: String,
    /// `query_compat.OPS` and its default, and `structured_collections._SAVED_VIEW_AGGREGATES`.
    ops: Vec<String>,
    default_op: String,
    aggregates: Vec<String>,
    /// The field of a plan whose values in a filter are those of the registry, and its values in use.
    planned: String,
    planned_values: Vec<String>,
    /// `sql_views.relation("", "")`, which stands between the names of a view and of its collection.
    relation: String,
    name_characters: usize,
    statement_bytes: usize,
}

/// Every table that a store has once it keeps an index of its references.
const INDEXED: &str = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='item_reference_state'";

/// A collection whose schema holds a reference: id, manifest, source, revision and schema.
type Naming = (String, String, String, i64, String);

pub(super) struct Views {
    pub(super) json: J,
    pub(super) sql: Option<J>,
    /// The findings on the views' data, which come before those that a refused view adds.
    pub(super) stale: Vec<J>,
    pub(super) refused: Vec<J>,
}

/// The declaration that makes a field a link: the field's own, or the one of the items of an array.
fn link(spec: &Spec) -> Option<&Spec> {
    if spec.kind == "link" { Some(spec) } else { spec.items.as_deref().filter(|_| spec.kind == "array").and_then(link) }
}

/// Where the stored schema of a collection names another one (`structured_collections.declared_references`).
fn targets<'v>(schema: &'v Value) -> Option<Vec<(String, &'v Value)>> {
    let kind = |spec: &Value, wanted: &str| spec.get("type").and_then(Value::as_str) == Some(wanted);
    let mut found: Vec<(String, &'v Value)> = Vec::new();
    for (name, spec) in schema.get("fields")?.as_object()? {
        let items = spec.get("items").filter(|_| kind(spec, "array"));
        if kind(spec, "string") || items.is_some_and(|items| kind(items, "string")) {
            found.push((name.clone(), spec));
        } else if let Some(items) = items.filter(|items| kind(items, "object")) {
            let members = items.get("properties").and_then(Value::as_object).into_iter().flatten();
            found.extend(members.filter(|(_, child)| kind(child, "string")).map(|(member, child)| (format!("{name}.{member}"), child)));
        }
    }
    let named = |(path, spec): (String, &'v Value)| spec.get("references").filter(|named| !named.is_null()).map(|named| (path, named));
    Some(found.into_iter().filter_map(named).collect())
}

impl Inspection<'_> {
    /// `reference_report.check_links`, for the fields whose index is built: its entries hold both counts.
    pub(super) fn links(&self, collection: &Collection, contract: &Contract) -> Result<Option<J>, Reason> {
        let forms = &self.state.forms;
        let mut report = Vec::new();
        for (name, carrier) in contract.fields.iter().filter_map(|(name, spec)| link(spec).map(|carrier| (name, carrier))) {
            self.live()?;
            // A scan of the rows answers for an index that is still being built.
            if !self.exists(INDEXED, [])?
                || !self.exists(
                    "SELECT 1 FROM item_reference_state WHERE collection_id=? AND field_path=? AND ready",
                    [&collection.id, name],
                )?
            {
                return Err(Reason::Warming);
            }
            let (entries, tallied, missed): (i64, i64, i64) = self
                .conn
                .query_row(
                    "SELECT COUNT(*),COALESCE(SUM(substr(match,1,length(?3))=?3),0),COALESCE(SUM(CASE WHEN \
                     substr(match,1,length(?3))=?3 THEN CAST(substr(match,length(?3)+1) AS INTEGER) ELSE 0 END),0) \
                     FROM item_references WHERE collection_id=?1 AND field_path=?2",
                    [&collection.id, name, &forms.unindexed],
                    |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
                )
                .map_err(|error| self.failed(error))?;
            let mut entry = vec![("link", J::str(name.as_str()))];
            entry.extend(carrier.relation.as_deref().map(|relation| ("relation", J::str(relation))));
            entry.extend([("state", J::str("ready")), ("indexed", J::Int(entries - tallied)), ("not_indexed", J::Int(missed))]);
            report.push(J::obj(entry));
        }
        Ok((!report.is_empty()).then_some(J::Arr(report)))
    }

    /// The declarations of other collections that name this one (`reference_index.inbound`).
    pub(super) fn inbound(&mut self, collection: &Collection) -> Result<J, Reason> {
        let mut entries = Vec::new();
        if self.exists(INDEXED, [])? {
            for (id, path, source, revision, schema) in self.naming()? {
                self.live()?;
                let tombstones = self.state.tombstones.as_deref().ok_or(Reason::Governance)?;
                let folder = path.rsplit_once('/').map_or("", |(folder, _)| folder);
                if !tombstones.is_empty() && !links::untouched(tombstones, &id, &[folder, &source]) {
                    return Err(Reason::Governance);
                }
                let schema: Value = serde_json::from_str(&schema).map_err(|_| Reason::CollectionShape)?;
                let mut names_it = false;
                for (field, named) in targets(&schema).ok_or(Reason::CollectionShape)? {
                    let named = named.get("collection").and_then(Value::as_str).ok_or(Reason::CollectionShape)?;
                    let named = named.strip_prefix(&self.read.names.ref_prefix).unwrap_or(named);
                    if !read::canonical_uuid(named) {
                        return Err(Reason::CollectionShape);
                    }
                    if named == collection.id {
                        names_it = true;
                        entries.push((id.clone(), field));
                    }
                }
                if names_it {
                    if !self.state.admitted.contains(&id) {
                        return Err(Reason::StoreClosed);
                    }
                    self.decides(&path, &id, revision);
                }
            }
        }
        entries.sort();
        let total = entries.len();
        let mut shown = Vec::new();
        for (id, field) in entries.iter().take(self.state.limits.inbound) {
            let ready = self.exists(
                "SELECT 1 FROM item_reference_state WHERE collection_id=? AND field_path=? AND ready",
                [id, field],
            )?;
            shown.push(J::obj([
                ("collection", J::str(id.as_str())),
                ("field", J::str(field.as_str())),
                ("state", J::str(if ready { "ready" } else { "warming" })),
            ]));
        }
        Ok(J::obj([
            ("declarations", J::Arr(shown)),
            ("truncated", J::Bool(total > self.state.limits.inbound)),
            ("total", whole(total)),
        ]))
    }

    fn naming(&self) -> Result<Vec<Naming>, Reason> {
        self.conn
            .prepare(
                "SELECT c.collection_id,c.manifest_path,c.source_path,c.generation,m.schema_json FROM collections c \
                 JOIN collection_manifests m ON m.collection_id=c.collection_id \
                 AND m.manifest_version=c.manifest_version WHERE instr(m.schema_json,'\"references\"')>0",
            )
            .and_then(|mut statement| {
                statement
                    .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?)))?
                    .collect()
            })
            .map_err(|error| self.failed(error))
    }

    /// The saved queries, each in the form that Python resolves it to. One that Python would report as invalid goes back.
    pub(super) fn saved_views(&self, collection: &Collection, contract: &Contract, snapshot: &str) -> Result<Views, Reason> {
        let mut views = Views { json: J::Null, sql: None, stale: Vec::new(), refused: Vec::new() };
        let (mut shown, mut sql) = (Vec::new(), Vec::<(String, J)>::new());
        // Python shows the first ones of a longer list, and reports on all of them.
        if contract.views.len() > 32 {
            return Err(Reason::CollectionShape);
        }
        for (name, raw) in &contract.views {
            self.live()?;
            if raw.get("sql").is_some() {
                let view = self.sql_view(collection, name, raw).ok_or(Reason::CollectionShape)?;
                // SQL reads a name without its case, so Python reports the second of two alike.
                if sql.iter().any(|(other, _)| other.eq_ignore_ascii_case(name)) {
                    return Err(Reason::CollectionShape);
                }
                sql.push((name.clone(), view));
                continue;
            }
            if name.is_empty() || name.len() > 64 {
                return Err(Reason::CollectionShape);
            }
            if raw.get("query").is_some_and(|query| query.get("version").is_some()) {
                engine_view(raw, contract).ok_or(Reason::CollectionShape)?;
                views.refused.push(finding(
                    "SAVED_VIEW_UNAVAILABLE",
                    "this saved view is a version-1 query; run it on a store-backed collection",
                ));
                continue;
            }
            let (query, bound) = self.view(raw, contract).ok_or(Reason::CollectionShape)?;
            let mut definition = vec![("query", query)];
            if let Some(bound) = bound {
                if bound != snapshot {
                    views.stale.push(finding("STALE_SAVED_VIEW", "saved view source snapshot no longer matches canonical data"));
                }
                definition.push(("source_snapshot", J::Str(bound)));
            }
            let definition = J::obj(definition);
            let identity = J::obj([
                ("collection_id", J::str(collection.id.as_str())),
                ("manifest_path", J::str(collection.path.as_str())),
                ("manifest_hash", J::str(collection.manifest_hash.as_str())),
                ("name", J::str(name.as_str())),
                ("definition", definition.clone()),
            ]);
            shown.push(J::obj([
                ("name", J::str(name.as_str())),
                ("definition", definition),
                ("identity", J::Str(sha256::hex_digest(identity.canonical().as_bytes()))),
            ]));
        }
        views.json = J::Arr(shown);
        views.sql = (!sql.is_empty()).then(|| J::Arr(sql.into_iter().map(|(_, view)| view).collect()));
        Ok(views)
    }

    /// `sql_views.parse` and `sql_views.inspection`, for a reader that nothing is withheld from.
    fn sql_view(&self, collection: &Collection, name: &str, raw: &Y) -> Option<J> {
        let forms = &self.state.forms;
        let named = |name: &str| {
            name.len() <= forms.name_characters
                && name.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
                && name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
        };
        let (Y::Map(members), Y::Str(sql), Y::Str(description), Y::Map(reads)) =
            (raw, raw.get("sql")?, raw.get("description")?, raw.get("reads")?)
        else {
            return None;
        };
        if members.len() != 3 || !named(name) || sql.trim().is_empty() || sql.len() > forms.statement_bytes {
            return None;
        }
        let mut read = Vec::new();
        for (key, columns) in reads {
            let Y::Seq(columns) = columns else { return None };
            let columns = columns.iter().map(|column| match column {
                Y::Str(column) if !column.is_empty() => Some(J::str(column.as_str())),
                _ => None,
            });
            let columns = columns.collect::<Option<Vec<_>>>()?;
            let whole = read::canonical_uuid(key);
            let view = key.split_once(&forms.relation).is_some_and(|(view, host)| named(view) && read::canonical_uuid(host));
            if !whole && !(view && columns.is_empty()) {
                return None;
            }
            read.push((key.clone(), J::Arr(columns)));
        }
        Some(J::obj([
            ("name", J::str(name)),
            ("relation", J::Str(format!("{name}{}{}", forms.relation, collection.id))),
            ("description", J::str(description.as_str())),
            ("sql", J::str(sql.as_str())),
            ("reads", J::Obj(read)),
        ]))
    }

    /// `structured_collections._normalize_saved_view` for a query of the older form: the query, and the snapshot that
    /// the view is bound to. None for one that Python reports as invalid, and for one that this port does not read.
    fn view(&self, raw: &Y, contract: &Contract) -> Option<(J, Option<String>)> {
        let forms = &self.state.forms;
        let Y::Map(members) = raw else { return None };
        if members.is_empty() || members.iter().any(|(name, _)| !matches!(name.as_str(), "query" | "sort" | "source_snapshot")) {
            return None;
        }
        let nothing = Y::Map(Vec::new());
        let query = raw.get("query").unwrap_or(&nothing);
        let Y::Map(asked) = query else { return None };
        let known = ["filters", "columns", "sort_by", "date_column", "date_from", "date_to", "descending", "aggregate", "limit"];
        if asked.iter().any(|(name, _)| !known.contains(&name.as_str())) {
            return None;
        }
        // The fields that the store adds to a row can be named too; this port reads only a declared one.
        let field = |value: &Y| match value {
            Y::Str(name) => contract.field(name).map(|_| J::str(name.as_str())),
            _ => None,
        };
        let mut shown = vec![("filters", J::Arr(match query.get("filters") {
            None => Vec::new(),
            Some(filters) => self.filters(filters, contract)?,
        }))];
        if let Some(columns) = query.get("columns") {
            let Y::Seq(columns) = columns else { return None };
            let columns = columns.iter().map(field).collect::<Option<Vec<_>>>()?;
            if columns.is_empty() || columns.iter().enumerate().any(|(at, column)| columns[..at].contains(column)) {
                return None;
            }
            shown.push(("columns", J::Arr(columns)));
        }
        let mut order = query.get("sort_by").map(|name| field(name).ok_or(())).transpose().ok()?;
        let mut descending = match query.get("descending") {
            None => None,
            Some(Y::Bool(descending)) => Some(*descending),
            Some(_) => return None,
        };
        if let Some(sort) = raw.get("sort") {
            let Y::Seq(sort) = sort else { return None };
            let [by, Y::Str(direction)] = sort.as_slice() else { return None };
            if order.is_some() || descending.is_some() || !matches!(direction.as_str(), "asc" | "desc") {
                return None;
            }
            order = Some(field(by)?);
            descending = Some(direction == "desc");
        }
        shown.extend(order.map(|order| ("sort_by", order)));
        if let Some(column) = query.get("date_column") {
            shown.push(("date_column", field(column)?));
        }
        for name in ["date_from", "date_to"] {
            if let Some(bound) = query.get(name) {
                let Y::Str(bound) = bound else { return None };
                if bound.is_empty() || bound.len() > 128 {
                    return None;
                }
                shown.push((name, J::str(bound.as_str())));
            }
        }
        shown.extend(descending.map(|descending| ("descending", J::Bool(descending))));
        if let Some(aggregate) = query.get("aggregate") {
            let Y::Str(aggregate) = aggregate else { return None };
            let column = |(function, column): (&str, &str)| {
                forms.aggregates.iter().any(|known| known == function) && contract.field(column).is_some()
            };
            if !matches!(aggregate.as_str(), "count" | "profile") && !aggregate.split_once(':').is_some_and(column) {
                return None;
            }
            shown.push(("aggregate", J::str(aggregate.as_str())));
        }
        if let Some(limit) = query.get("limit") {
            let Y::Int(limit @ 1..=1_000) = limit else { return None };
            shown.push(("limit", J::Int(*limit)));
        }
        let bound = match raw.get("source_snapshot") {
            None => None,
            Some(Y::Str(bound)) if bound.len() == 64 && bound.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f')) => {
                Some(bound.clone())
            }
            Some(_) => return None,
        };
        Some((J::obj(shown), bound))
    }

    /// The filters of a view. A filter on a link is decided by the page that it names, so it goes back.
    fn filters(&self, raw: &Y, contract: &Contract) -> Option<Vec<J>> {
        let forms = &self.state.forms;
        let mut filters: Vec<(&str, &str, Option<&Y>)> = Vec::new();
        match raw {
            Y::Map(entries) => {
                filters.extend(entries.iter().map(|(column, value)| (column.as_str(), "eq", Some(value))));
                filters.sort_by_key(|(column, ..)| *column);
            }
            Y::Seq(items) => {
                for item in items {
                    let Y::Map(members) = item else { return None };
                    if members.iter().any(|(name, _)| !matches!(name.as_str(), "column" | "op" | "value")) {
                        return None;
                    }
                    let Y::Str(column) = item.get("column")? else { return None };
                    let op = match item.get("op") {
                        None => forms.default_op.as_str(),
                        Some(Y::Str(op)) => op,
                        Some(_) => return None,
                    };
                    filters.push((column, op, item.get("value")));
                }
            }
            _ => return None,
        }
        if filters.len() > 16 {
            return None;
        }
        let scalar = |value: &Y| !matches!(value, Y::Seq(_) | Y::Map(_) | Y::Time(_));
        let read = |(column, op, value): (&str, &str, Option<&Y>)| {
            let spec = contract.field(column).filter(|spec| link(spec).is_none() && spec.kind != "object" && spec.kind != "array")?;
            if !forms.ops.iter().any(|known| known == op) || (value.is_none() && !matches!(op, "exists" | "missing")) {
                return None;
            }
            let mut shown = vec![("column", J::str(column)), ("op", J::str(op))];
            if let Some(value) = value {
                let values = match value {
                    Y::Seq(values) => values.as_slice(),
                    value => std::slice::from_ref(value),
                };
                // A closed list compares numbers of two types alike in Python, so only its texts are read here.
                let planned = contract.profile != self.state.compared && column == forms.planned;
                let registered = |value: &Y| matches!(value, Y::Str(text) if forms.planned_values.contains(text));
                if planned && !values.iter().all(registered) {
                    return None;
                }
                let listed = |value: &Y| spec.enumerated.is_empty() || (matches!(value, Y::Str(_)) && spec.enumerated.contains(value));
                if values.len() > 64 || !values.iter().all(|value| scalar(value) && listed(value)) {
                    return None;
                }
                shown.push(("value", value.to_json()));
            }
            Some(J::obj(shown))
        };
        filters.into_iter().map(read).collect()
    }
}

/// Whether a view of the query engine's own form is one that Python takes (`_normalize_saved_view_v1`), of those that
/// only select, order and cut the collection's own fields.
fn engine_view(raw: &Y, contract: &Contract) -> Option<()> {
    let (Y::Map(members), Y::Map(query)) = (raw, raw.get("query")?) else { return None };
    if members.len() != 1 || raw.get("query")?.get("version") != Some(&Y::Int(1)) {
        return None;
    }
    let declared = |value: &Y| matches!(value, Y::Str(name) if contract.field(name).is_some());
    let known = query.iter().all(|(name, value)| match (name.as_str(), value) {
        ("version", _) => true,
        ("select", Y::Seq(items)) => items.len() <= 64 && items.iter().all(declared),
        ("order_by", Y::Seq(items)) => {
            items.len() <= 16
                && items.iter().all(|item| match item {
                    Y::Map(members) => {
                        given(item.get("field")).is_some_and(declared)
                            && members.len() <= 3
                            && members.iter().all(|(name, value)| name.len() <= 64 && matches!(value, Y::Str(text) if text.len() <= 256))
                    }
                    _ => false,
                })
        }
        _ => false,
    });
    known.then_some(())
}
