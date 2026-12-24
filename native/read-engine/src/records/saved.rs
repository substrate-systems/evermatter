//! The saved views of a collection: what a manifest declares below `views`, brought into the one form that Python
//! runs, repeats in a reply and writes on a view's page (`structured_collections._normalize_saved_view`).
//!
//! Only a view that stores a flat query over declared fields is read. A view in SQL, a typed one, one that opens child
//! rows and one that names a system field stay with Python, and so does every view that Python calls invalid: a
//! `None` here is always a refusal and never an answer.

use std::collections::{BTreeMap, BTreeSet};

use serde_json::Value;

use super::{
    from_value, header_value, identify, reply_of, source, units_of, Args, Collection, Envelope, Kept, Kind, Query, Schema,
    Selection, RECORD_ID,
};
use crate::filters::Op;
use crate::json::J;
use crate::page::{self, BASE64, TOKEN_CHUNK};
use crate::protocol::{Reason, Record};
use crate::sha256;
use crate::yaml::Y;

/// Past these the port refuses. None is above the limit of Python's own.
const MOST_VIEWS: usize = 32;
const MOST_NAME_BYTES: usize = 128;
const MOST_FILTERS: usize = 128;
const MOST_ROWS: i64 = 1_000;

/// A value of a header as JSON, or none where it holds a time, which Python keeps as an object of its own.
pub(crate) fn plain(value: &Y) -> Option<J> {
    Some(match value {
        Y::Time(_) => return None,
        Y::Float(value) if !value.is_finite() => return None,
        Y::Seq(items) => J::Arr(items.iter().map(plain).collect::<Option<_>>()?),
        Y::Map(entries) => {
            J::Obj(entries.iter().map(|(key, value)| Some((key.clone(), plain(value)?))).collect::<Option<_>>()?)
        }
        value => value.to_json(),
    })
}

/// One saved view as a query runs it (`structured_collections.resolve_saved_view`).
pub(super) struct View {
    /// `name`, `definition` and `identity`, as the reply names the view.
    shown: J,
    /// The query that the view stores, in Python's normal form.
    query: J,
    /// The arguments that stand for the view.
    pub args: Args,
}

impl View {
    /// The view that the caller names, letter for letter. Python words the error for a name that no view has, for a
    /// view that is invalid, and for an argument beside the view.
    pub(super) fn named(query: &Query, collection: &Collection, name: &str, args: &Args) -> Result<View, Reason> {
        let alone = args.filters.is_none()
            && args.columns.is_none()
            && args.limit.is_none()
            && args.descending.is_none()
            && [&args.sort_by, &args.date_from, &args.date_to, &args.date_column, &args.detail, &args.aggregate]
                .iter()
                .all(|given| given.is_none());
        if !alone {
            return Err(Reason::ArgsUnported);
        }
        let (manifest, schema): (String, String) = query
            .conn
            .query_row(
                "SELECT m.manifest_text,m.schema_json FROM collections c JOIN collection_manifests m \
                 ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version WHERE c.collection_id=?",
                [&collection.id],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .map_err(|error| query.failed(error))?;
        let views = header_value(&manifest, "views", query.control)
            .ok_or_else(|| query.control.refusal(Reason::CollectionShape))?;
        let schema: Schema = serde_json::from_str(&schema).map_err(|_| Reason::CollectionShape)?;
        let resolve = || {
            let views = views?;
            let Y::Map(entries) = &views else { return None };
            let definition = normal(&one(name, views.get(name)?, &schema)?, &schema)?;
            if entries.len() > MOST_VIEWS {
                return None;
            }
            let stored = definition.get("query")?.clone();
            // An aggregate answers by a part of the frame that only a call with one carries.
            if stored.get("aggregate").is_some() {
                return None;
            }
            let bound = J::obj([
                ("collection_id", J::str(collection.id.as_str())),
                ("manifest_path", J::str(collection.path.as_str())),
                ("manifest_hash", J::str(collection.manifest_hash.as_str())),
                ("name", J::str(name)),
                ("definition", definition.clone()),
            ]);
            let identity = J::Str(sha256::hex_digest(bound.canonical().as_bytes()));
            let shown = J::obj([("name", J::str(name)), ("definition", definition), ("identity", identity)]);
            Some(View { shown, args: arguments(&stored, args.continuation.clone())?, query: stored })
        };
        resolve().ok_or(Reason::ArgsUnported)
    }

    /// The whole query, as the reply repeats it.
    fn repeated(&self) -> Vec<(&'static str, J)> {
        let given = |name| self.query.get(name).cloned().unwrap_or(J::Null);
        vec![
            ("filters", given("filters")),
            ("columns", given("columns")),
            ("sort_by", given("sort_by")),
            ("descending", J::Bool(self.args.descending == Some(true))),
            ("aggregate", J::Null),
            ("date_from", given("date_from")),
            ("date_to", given("date_to")),
            ("date_column", given("date_column")),
            ("expand_children", J::Bool(false)),
            ("expand_child", J::Null),
        ]
    }

    /// `record_formats._encode_continuation`: the token repeats the query, its limit and the view.
    fn token(&self, collection: &Collection, limit: usize, offset: usize) -> Option<String> {
        /// `record_formats._MAX_TOKEN_PAYLOAD_BYTES`. Python refuses to write a longer one.
        const MOST_BYTES: usize = 4 * 1024;
        let mut query = self.repeated();
        query.push(("limit", J::Int(limit as i64)));
        query.push(("view", self.shown.clone()));
        let payload = J::obj([
            ("collection_id", J::str(collection.id.as_str())),
            ("snapshot", J::str(collection.snapshot.as_str())),
            ("query", J::obj(query)),
            ("offset", J::Int(offset as i64)),
        ])
        .canonical();
        if payload.len() > MOST_BYTES {
            return None;
        }
        let encoded = page::base64(payload.as_bytes());
        let chunks: Vec<&str> = encoded
            .as_bytes()
            .chunks(TOKEN_CHUNK)
            .map(|chunk| std::str::from_utf8(chunk).expect("base64 is ASCII"))
            .collect();
        let signed = [b"exomem.record-continuation.v1\0", payload.as_bytes()].concat();
        Some(format!("v1.{}.{}", chunks.join("~"), sha256::hex_digest(&signed)))
    }

    fn limit(&self, query: &Query) -> usize {
        self.args.limit.map_or(query.state.limits.default_rows, |limit| limit as usize)
    }

    /// The offset of a continuation, or none for a token that this view on this snapshot did not mint.
    pub(super) fn offset(&self, query: &Query, token: &str, collection: &Collection) -> Option<usize> {
        let encoded = token.strip_prefix("v1.")?.split('.').next()?;
        let (mut payload, mut bits, mut held) = (Vec::new(), 0u32, 0);
        for byte in encoded.bytes().filter(|byte| *byte != b'~') {
            bits = bits << 6 | BASE64.iter().position(|known| *known == byte)? as u32;
            held += 6;
            if held >= 8 {
                held -= 8;
                payload.push((bits >> held) as u8);
                bits &= (1 << held) - 1;
            }
        }
        let J::Int(offset) = *J::from_canonical(std::str::from_utf8(&payload).ok()?)?.get("offset")? else {
            return None;
        };
        let offset = usize::try_from(offset).ok()?;
        (self.token(collection, self.limit(query), offset)? == token).then_some(offset)
    }

    /// The reply around the rows of the page (`record_governance.project_query_result`).
    pub(super) fn serve(
        &self, query: &Query, collection: &Collection, envelope: &Envelope, columns: Option<&[String]>,
        found: &Selection, offset: usize,
    ) -> Result<(J, Vec<Record>), Reason> {
        let mut parts = Vec::new();
        let mut whole_row = query.whole_row(collection)?;
        for row_id in &found.page {
            if query.control.late() {
                return Err(Reason::Deadline);
            }
            parts.push(query.row(&mut whole_row, collection, columns, *row_id)?);
        }
        query.proved(&parts)?;
        let mut records = vec![Record {
            path: collection.path.clone(),
            unit: collection.id.clone(),
            revision: collection.revision,
            fragment: String::new(),
            whole: false,
        }];
        // Python lists the sources in the order that the collection keeps its rows in, however the view sorts them.
        let (mut rows, mut sources) = (Vec::new(), BTreeMap::new());
        for part in &parts {
            let mut row = part.row.clone();
            if let Some((_, J::Str(key))) = row.iter().find(|(name, _)| name == RECORD_ID) {
                records.push(Record {
                    path: part.source.0.clone(),
                    unit: key.clone(),
                    revision: part.row_version,
                    fragment: String::new(),
                    whole: false,
                });
            }
            identify(&mut row);
            query.mark(collection, part, &mut row)?;
            rows.push(J::Obj(row));
            let version = match collection.kept {
                Kept::Summary => continue,
                Kept::Files => part.source.1.as_str(),
                Kept::Log { .. } => collection.snapshot.as_str(),
            };
            sources.insert(part.source.0.as_str(), version);
        }
        let sources = sources.into_iter().map(|(path, version)| source(path, version)).collect();
        let next = offset + rows.len();
        let continuation = match next < found.matched {
            true => J::Str(self.token(collection, self.limit(query), next).ok_or(Reason::PageUnported)?),
            false => J::Null,
        };
        let units = envelope
            .measured
            .iter()
            .filter_map(|name| Some((*name, collection.field(name)?.unit.as_deref()?)));
        let units = units_of(units, envelope.symbols);
        let repeated = J::obj(self.repeated());
        let reply = reply_of(collection, &collection.snapshot, rows, sources, found.matched, continuation, J::Null, repeated);
        let reply = reply.into_iter().chain(units);
        let reply = J::obj(reply.map(|(name, value)| (name, if name == "view" { self.shown.clone() } else { value })));
        // Python cuts a page at a cap of its own, twice this one, which it measures on a rendering with the same rows.
        if reply.canonical().len() > query.state.limits.page_bytes {
            return Err(Reason::PageUnported);
        }
        Ok((reply, records))
    }
}

/// The arguments of a flat query that selects what the view does. It names its detail, so that no column is left out as
/// from a browse.
fn arguments(stored: &J, continuation: Option<String>) -> Option<Args> {
    let text = |name| match stored.get(name) {
        Some(J::Str(text)) => Some(text.clone()),
        _ => None,
    };
    let columns = match stored.get("columns") {
        Some(J::Arr(names)) => {
            Some(names.iter().map(|name| if let J::Str(name) = name { Some(name.clone()) } else { None }).collect::<Option<_>>()?)
        }
        _ => None,
    };
    let J::Arr(filters) = stored.get("filters")? else { return None };
    Some(Args {
        action: "query".into(),
        filters: Some(filters.iter().map(|filter| serde_json::from_str(&filter.canonical()).ok()).collect::<Option<_>>()?),
        columns,
        sort_by: text("sort_by"),
        descending: Some(stored.get("descending") == Some(&J::Bool(true))),
        date_from: text("date_from"),
        date_to: text("date_to"),
        date_column: text("date_column"),
        limit: if let Some(J::Int(limit)) = stored.get("limit") { Some(*limit) } else { None },
        continuation,
        detail: Some("full".into()),
        ..Args::default()
    })
}

/// Every view of a manifest by its name, in the manifest's order. None when one of them is outside the port: a view
/// that Python leaves out moves the pages of the others.
pub(crate) fn all(views: &Y, schema: &str) -> Option<Vec<(String, J)>> {
    let Y::Map(views) = views else { return None };
    let schema: Schema = serde_json::from_str(schema).ok()?;
    if views.len() > MOST_VIEWS {
        return None;
    }
    // Two names that differ in case alone are two views in Python, and too alike to choose between here.
    let folded: BTreeSet<String> = views.iter().map(|(name, _)| name.to_lowercase()).collect();
    if folded.len() != views.len() {
        return None;
    }
    views.iter().map(|(name, view)| Some((name.clone(), one(name, view, &schema)?))).collect()
}

fn one(name: &str, view: &Y, schema: &Schema) -> Option<J> {
    if name.is_empty() || name.len() > MOST_NAME_BYTES {
        return None;
    }
    normal(&plain(view)?, schema)
}

/// `_normalize_saved_view`. Run on its own result it gives the form that a reply repeats: a `sort` beside the query
/// then takes the place of the `sort_by` and `descending` that it stands for.
pub(super) fn normal(view: &J, schema: &Schema) -> Option<J> {
    let J::Obj(members) = view else { return None };
    if members.is_empty() || !members.iter().all(|(name, _)| matches!(name.as_str(), "query" | "sort" | "source_snapshot")) {
        return None;
    }
    let nothing = J::Obj(Vec::new());
    let given = view.get("query").unwrap_or(&nothing);
    let J::Obj(clauses) = given else { return None };
    const CLAUSES: [&str; 10] = [
        "filters", "columns", "sort_by", "descending", "aggregate", "date_from", "date_to", "date_column",
        "expand_children", "limit",
    ];
    // A typed query and one that names a child table have other clauses.
    if !clauses.iter().all(|(name, _)| CLAUSES.contains(&name.as_str())) {
        return None;
    }
    let declared = |name: &str| schema.fields.contains_key(name);
    let field = |value: &J| matches!(value, J::Str(name) if declared(name));

    let mut query = vec![("filters", J::Arr(Vec::new()))];
    match given.get("expand_children") {
        None => {}
        Some(J::Bool(false)) => query.push(("expand_children", J::Bool(false))),
        Some(_) => return None,
    }
    if let Some(filters) = given.get("filters") {
        query[0].1 = J::Arr(filters_of(filters, schema)?);
    }
    if let Some(columns) = given.get("columns") {
        let J::Arr(names) = columns else { return None };
        let distinct: BTreeSet<&str> =
            names.iter().filter_map(|name| if let J::Str(name) = name { Some(name.as_str()) } else { None }).collect();
        if names.is_empty() || !names.iter().all(field) || distinct.len() != names.len() {
            return None;
        }
        query.push(("columns", columns.clone()));
    }
    for name in ["sort_by", "date_column"] {
        if let Some(column) = given.get(name) {
            query.push((name, Some(column).filter(|column| field(column))?.clone()));
        }
    }
    for name in ["date_from", "date_to"] {
        if let Some(bound) = given.get(name) {
            let J::Str(text) = bound else { return None };
            if text.is_empty() || text.len() > MOST_NAME_BYTES {
                return None;
            }
            query.push((name, bound.clone()));
        }
    }
    if let Some(descending) = given.get("descending") {
        let J::Bool(_) = descending else { return None };
        query.push(("descending", descending.clone()));
    }
    if let Some(aggregate) = given.get("aggregate") {
        let J::Str(text) = aggregate else { return None };
        let known = text == "count" || text == "profile" || text.split_once(':').is_some_and(|(function, column)| {
            matches!(function, "min" | "max" | "sum" | "avg" | "latest" | "distinct" | "group") && declared(column)
        });
        if !known {
            return None;
        }
        query.push(("aggregate", aggregate.clone()));
    }
    if let Some(limit) = given.get("limit") {
        let J::Int(1..=MOST_ROWS) = limit else { return None };
        query.push(("limit", limit.clone()));
    }
    if let Some(sort) = view.get("sort") {
        let J::Arr(sort) = sort else { return None };
        let [column, J::Str(direction)] = sort.as_slice() else { return None };
        let twice = given.get("sort_by").is_some() || given.get("descending").is_some();
        if !field(column) || !matches!(direction.as_str(), "asc" | "desc") || twice {
            return None;
        }
        query.push(("sort_by", column.clone()));
        query.push(("descending", J::Bool(direction == "desc")));
    }
    let mut normal = vec![("query", J::obj(query))];
    if let Some(snapshot) = view.get("source_snapshot") {
        let J::Str(text) = snapshot else { return None };
        if text.len() != 64 || !text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f')) {
            return None;
        }
        normal.push(("source_snapshot", snapshot.clone()));
    }
    Some(J::obj(normal))
}

/// `_normalize_saved_view_filters` with `_validate_saved_view_literals`: a literal outside a field's choices makes the
/// view one that Python calls invalid.
fn filters_of(filters: &J, schema: &Schema) -> Option<Vec<J>> {
    let equal = |column: &str, value: &J| {
        J::obj([("column", J::str(column)), ("op", J::str("eq")), ("value", value.clone())])
    };
    let written: Vec<J> = match filters {
        J::Arr(filters) => filters.clone(),
        J::Obj(columns) => {
            let mut columns: Vec<&(String, J)> = columns.iter().collect();
            columns.sort_by(|left, right| left.0.cmp(&right.0));
            columns.into_iter().map(|(column, value)| equal(column, value)).collect()
        }
        _ => return None,
    };
    if written.len() > MOST_FILTERS {
        return None;
    }
    written
        .iter()
        .map(|filter| {
            let J::Obj(members) = filter else { return None };
            if !members.iter().all(|(name, _)| matches!(name.as_str(), "column" | "op" | "value")) {
                return None;
            }
            let J::Str(column) = filter.get("column")? else { return None };
            let spec = schema.fields.get(column)?;
            let name = match filter.get("op") {
                None => "eq",
                Some(J::Str(name)) => name.as_str(),
                Some(_) => return None,
            };
            let op: Op = serde_json::from_value(Value::from(name)).ok()?;
            let value = filter.get("value");
            if value.is_none() && !matches!(op, Op::Exists | Op::Missing) {
                return None;
            }
            // Python compares a literal with the choices as its own values, where 1, 1.0 and true are one.
            let listed = matches!(op, Op::Eq | Op::Ne | Op::In | Op::Nin);
            if let (true, Some(choices), Some(value)) = (listed, spec.choices.as_ref().filter(|all| !all.is_empty()), value) {
                let choices: Vec<J> = choices.iter().map(from_value).collect::<Option<_>>()?;
                let literals = match (op, value) {
                    (Op::In | Op::Nin, J::Arr(items)) => items.as_slice(),
                    _ => std::slice::from_ref(value),
                };
                if !literals.iter().all(|literal| choices.contains(literal)) {
                    return None;
                }
            }
            if spec.kind == Kind::Object {
                return None;
            }
            let mut normal = vec![("column", J::str(column.as_str())), ("op", J::str(name))];
            normal.extend(value.map(|value| ("value", value.clone())));
            Some(J::obj(normal))
        })
        .collect()
}
