//! The stored rows of one collection: one JSON document for each row, or the ready native layout (`native_layout`,
//! `native_projections`) and the values of a row in it (`native_rows.decode_row`).

use rusqlite::types::ValueRef;
use rusqlite::{Connection, OptionalExtension, Row};
use serde::Deserialize;

use crate::cells::{self, Codec, Fault, Memo, MASK_BITS};
use crate::json::J;
use crate::operand::OPERAND;
use crate::sha256;

/// A stored layout descriptor. A key that this build does not know makes it another layout.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Descriptor {
    version: i64,
    fields: Vec<String>,
    codecs: Vec<Codec>,
    identity: String,
    escape: String,
    metadata: String,
    extent: String,
}

/// What a published query relation says about the payload it holds.
#[derive(Deserialize)]
struct Plan {
    version: i64,
    file_role: String,
    payload_generation: i64,
}

/// How a collection keeps the values of its rows (`collections.encoding`).
pub enum Stored {
    /// `json-v1`: the row's canonical document.
    Document,
    /// `typed-v2`: a cell for each field.
    Native(Layout),
}

/// The terms of each key of a projection's index, as the store wrote them: SQLite finds a value by the index only where
/// a statement spells the terms alike. None for a definition that is not a projection's.
pub fn index_terms(made: &str, keys: usize) -> Option<Vec<Vec<&str>>> {
    let list = made.split_once(" ON ")?.1.split_once('(')?.1.strip_suffix(')')?;
    let mut parts = Vec::new();
    let (mut depth, mut text, mut from) = (0, false, 0);
    for (at, byte) in list.bytes().enumerate() {
        match byte {
            b'\'' => text = !text,
            _ if text => {}
            b'(' => depth += 1,
            b')' => depth -= 1,
            b',' if depth == 0 => {
                parts.push(list[from..at].trim());
                from = at + 1;
            }
            _ => {}
        }
    }
    parts.push(list[from..].trim());
    // Each key has as many terms, and the row's own key ends the list.
    let (own, terms) = parts.split_last()?;
    let each = terms.len().checked_div(keys)?;
    if *own != "item_key ASC" || each * keys != terms.len() || !(3..=4).contains(&each) {
        return None;
    }
    fn plain(term: &str) -> Option<&str> {
        term.strip_suffix(" ASC").or_else(|| term.strip_suffix(" DESC"))
    }
    terms.chunks(each).map(|key| key.iter().copied().map(plain).collect()).collect()
}

/// The fields that a scan reads of one row.
pub struct Cells<'a> {
    layout: Option<&'a Layout>,
    document: Option<J>,
    first: usize,
    budget: usize,
}

impl Stored {
    /// The way that a collection with this `encoding` keeps its values, or none that this build reads.
    pub fn open(conn: &Connection, collection_id: &str, encoding: &str) -> rusqlite::Result<Option<Stored>> {
        match encoding {
            "json-v1" => Ok(Some(Stored::Document)),
            "typed-v2" => Ok(Layout::ready(conn, collection_id)?.map(Stored::Native)),
            _ => Ok(None),
        }
    }

    /// The join that puts the stored values beside the current rows of `items i`.
    pub fn join(&self) -> String {
        match self {
            Stored::Document => "items i".to_owned(),
            Stored::Native(layout) => format!("items i LEFT JOIN {} q ON q.row_id=i.row_id", layout.table),
        }
    }

    /// Whether the stored values are of the row's own version.
    pub fn current(&self) -> &'static str {
        match self {
            Stored::Document => "i.encoding='json-v1'",
            Stored::Native(_) => "i.row_version=q.row_version",
        }
    }

    /// The columns that `cells` reads for `names`.
    pub fn columns(&self, names: &[&str]) -> String {
        match self {
            _ if names.is_empty() => "NULL".to_owned(),
            Stored::Document => DOCUMENT.to_owned(),
            Stored::Native(layout) => {
                names.iter().map(|name| layout.field_columns(name)).collect::<Vec<_>>().join(",")
            }
        }
    }

    /// The values of `names` in a row, whose `columns` start at `first`.
    pub fn cells(&self, row: &Row, first: usize, names: &[&str], budget: usize) -> Result<Cells<'_>, Fault> {
        let (layout, document) = match self {
            Stored::Native(layout) => (Some(layout), None),
            Stored::Document if names.is_empty() => (None, None),
            Stored::Document => (None, Some(document(row, first, budget)?)),
        };
        Ok(Cells { layout, document, first, budget })
    }

    /// The columns that `row` reads.
    pub fn row_columns(&self) -> String {
        match self {
            Stored::Document => DOCUMENT.to_owned(),
            Stored::Native(layout) => layout.row_columns(),
        }
    }

    /// Every value of a row, whose `row_columns` start at `first`.
    pub fn row(&self, conn: &Connection, memo: &Memo, row: &Row, first: usize, max_bytes: usize) -> Result<J, Fault> {
        match self {
            Stored::Document => document(row, first, max_bytes),
            Stored::Native(layout) => layout.row(conn, memo, row, first, max_bytes).map(J::Obj),
        }
    }
}

/// What a statement over many rows reads of one field in the table that `Stored::table` names, as `q`.
pub struct Cell {
    pub value: String,
    /// The test that a row lacks the field.
    pub absent: String,
    /// The sort key of a date or an instant, by the store's own function (`operand::register`).
    pub key: Option<String>,
}

impl Stored {
    /// The table that holds the current rows cell by cell, with its alias. None where rows are documents.
    pub fn table(&self) -> Option<String> {
        match self {
            Stored::Document => None,
            Stored::Native(layout) => Some(format!("{} q", layout.table)),
        }
    }

    /// The table that holds the current rows, and the name of its index at this place in the projection
    /// (`ProjectionPlan.index_names`). None where rows are documents.
    pub fn index(&self, at: i64) -> Option<(&str, String)> {
        match self {
            Stored::Document => None,
            Stored::Native(layout) => Some((&layout.table, format!("{}_i{at}", layout.table))),
        }
    }

    /// The cell of a field, or none where the layout has none for it.
    pub fn cell(&self, name: &str) -> Option<Cell> {
        let Stored::Native(layout) = self else {
            return None;
        };
        let at = layout.fields.binary_search_by(|field| field.as_str().cmp(name)).ok()?;
        let family = match layout.codecs[at] {
            Codec::Date => Some(("date-delta-v1", "date")),
            Codec::Instant => Some(("instant-delta-v1", "datetime")),
            _ => None,
        };
        let (value, id, generation) = (format!("q.v{at}"), &layout.collection_id, layout.generation);
        let key = family.map(|(codec, family)| {
            format!("{OPERAND}('{codec}','{id}',{generation},{at},'{family}','[]','store',{value},q.values_bytes,'key')")
        });
        Some(Cell { absent: format!("((q.m{} & {}) != 0)", at / MASK_BITS, 1_i64 << (at % MASK_BITS)), value, key })
    }
}

impl Cells<'_> {
    /// The value of the field that `names` holds at `at`, null where the row lacks it.
    pub fn value(&self, conn: &Connection, memo: &Memo, row: &Row, at: usize, name: &str) -> Result<J, Fault> {
        match (self.layout, &self.document) {
            (Some(layout), _) => layout.field(conn, memo, row, self.first + 3 * at, name, self.budget),
            (None, Some(document)) => Ok(document.get(name).cloned().unwrap_or(J::Null)),
            (None, None) => Err(Fault::Cell("a field that the scan did not select")),
        }
    }
}

const DOCUMENT: &str = "i.values_json";

fn document(row: &Row, at: usize, max_bytes: usize) -> Result<J, Fault> {
    match row.get_ref(at)? {
        ValueRef::Text(text) => match cells::canonical_json(text, max_bytes)? {
            values @ J::Obj(_) => Ok(values),
            _ => Err(Fault::Cell("a row's document is not an object")),
        },
        _ => Err(Fault::Cell("a row's document is not text")),
    }
}

pub struct Layout {
    collection_id: String,
    generation: i64,
    /// The table that holds the current rows, `cq_<collection>_<generation>`.
    table: String,
    fields: Vec<String>,
    codecs: Vec<Codec>,
}

impl Layout {
    /// The layout that the store publishes for a collection of typed-v2 rows, or none for any other state.
    pub fn ready(conn: &Connection, collection_id: &str) -> rusqlite::Result<Option<Layout>> {
        let found = conn
            .query_row(
                "SELECT p.generation,p.plan_json,p.plan_hash,t.generation,t.layout_json,t.layout_hash \
                 FROM query_projection_mappings p JOIN typed_encoding_mappings t \
                 ON t.collection_id=p.collection_id AND t.state='ready' \
                 WHERE p.collection_id=? AND p.state='ready'",
                [collection_id],
                |row| {
                    Ok((
                        (row.get::<_, i64>(0)?, row.get::<_, String>(1)?, row.get::<_, String>(2)?),
                        (row.get::<_, i64>(3)?, row.get::<_, String>(4)?, row.get::<_, String>(5)?),
                    ))
                },
            )
            .optional()?;
        let Some(((generation, plan, plan_hash), (payload, layout, layout_hash))) = found else {
            return Ok(None);
        };
        let whole = |text: &str, hash: &str| sha256::hex_digest(text.as_bytes()) == hash;
        let read = || -> Option<Layout> {
            let plan: Plan = whole(&plan, &plan_hash).then(|| serde_json::from_str(&plan).ok())??;
            let found: Descriptor =
                whole(&layout, &layout_hash).then(|| serde_json::from_str(&layout).ok())??;
            let known = plan.version == 2
                && plan.file_role == "store"
                && plan.payload_generation == payload
                && found.version == 2
                && found.identity == "uuid16"
                && found.escape == "json-escape-v1"
                && found.metadata == "append-only-v1"
                && found.extent == "canonical-values-bytes-v1"
                && found.fields.len() == found.codecs.len()
                && found.fields.windows(2).all(|pair| pair[0] < pair[1]);
            known.then(|| Layout {
                table: format!("cq_{}_{generation}", collection_id.replace('-', "")),
                collection_id: collection_id.to_owned(),
                generation: payload,
                fields: found.fields,
                codecs: found.codecs,
            })
        };
        Ok(read())
    }

    pub fn collection_id(&self) -> &str {
        &self.collection_id
    }

    /// The generation of the stored payloads, which names the formats of their cells too.
    pub fn generation(&self) -> i64 {
        self.generation
    }

    /// The table that holds the current rows.
    pub fn table(&self) -> &str {
        &self.table
    }

    /// The table that keeps every version of a row.
    pub fn versions(&self) -> String {
        format!("tv_{}_{}", self.collection_id.replace('-', ""), self.generation)
    }

    pub fn fields(&self) -> &[String] {
        &self.fields
    }

    pub fn codecs(&self) -> &[Codec] {
        &self.codecs
    }

    pub fn masks(&self) -> usize {
        self.fields.len().div_ceil(MASK_BITS)
    }

    /// A whole row's columns: its extent, its masks, a cell for each field and the residual.
    fn row_columns(&self) -> String {
        let masks = (0..self.masks()).map(|at| format!("q.m{at}"));
        let cells = (0..self.fields.len()).map(|at| format!("q.v{at}"));
        let mut columns = vec!["q.values_bytes".to_owned()];
        columns.extend(masks.chain(cells));
        columns.push("q.r".to_owned());
        columns.join(",")
    }

    /// The columns of one field: its mask, its cell and the residual, where a field declared later is kept.
    fn field_columns(&self, name: &str) -> String {
        match self.fields.binary_search_by(|field| field.as_str().cmp(name)) {
            Ok(at) => format!("q.m{},q.v{at},NULL", at / MASK_BITS),
            Err(_) => "NULL,NULL,q.r".to_owned(),
        }
    }

    /// The value that a row holds in one field, read from the three `field_columns` that start at `first`.
    fn field(
        &self, conn: &Connection, memo: &Memo, row: &Row, first: usize, name: &str, budget: usize,
    ) -> Result<J, Fault> {
        let Ok(at) = self.fields.binary_search_by(|field| field.as_str().cmp(name)) else {
            return Ok(match self.residual(row.get_ref(first + 2)?, budget)? {
                Some(residual) => residual.get(name).cloned().unwrap_or(J::Null),
                None => J::Null,
            });
        };
        let mask = self.mask(row.get_ref(first)?, at / MASK_BITS)?;
        let value = self.cell(conn, memo, row.get_ref(first + 1)?, mask, at, budget)?;
        Ok(value.unwrap_or(J::Null))
    }

    fn mask(&self, cell: ValueRef<'_>, ordinal: usize) -> Result<i64, Fault> {
        let width = MASK_BITS.min(self.fields.len() - ordinal * MASK_BITS);
        match cell {
            ValueRef::Integer(mask) if mask >= 0 && (width == MASK_BITS || mask < 1 << width) => Ok(mask),
            _ => Err(Fault::Cell("invalid native missing mask")),
        }
    }

    /// A cell's value, or none for a field that the row lacks.
    fn cell(
        &self, conn: &Connection, memo: &Memo, cell: ValueRef<'_>, mask: i64, at: usize, budget: usize,
    ) -> Result<Option<J>, Fault> {
        if mask & (1 << (at % MASK_BITS)) != 0 {
            return match cell {
                ValueRef::Null => Ok(None),
                _ => Err(Fault::Cell("missing native field has a payload")),
            };
        }
        let field = (self.collection_id.as_str(), self.generation, at as i64);
        memo.field(conn, field, |metadata| cells::decode(self.codecs[at], cell, metadata, budget))
            .map(Some)
    }

    fn residual(&self, cell: ValueRef<'_>, budget: usize) -> Result<Option<J>, Fault> {
        match cell {
            ValueRef::Null => Ok(None),
            ValueRef::Text(text) => match cells::canonical_json(text, budget)? {
                J::Obj(entries)
                    if entries.iter().all(|(name, _)| self.fields.binary_search(name).is_err()) =>
                {
                    Ok(Some(J::Obj(entries)))
                }
                _ => Err(Fault::Cell("native residual duplicates declared fields")),
            },
            _ => Err(Fault::Cell("native residual must be JSON text")),
        }
    }

    /// Every value of a row, read from the `row_columns` that start at `first`. The measured extent must match,
    /// so a damaged row is never a shorter one.
    fn row(
        &self, conn: &Connection, memo: &Memo, row: &Row, first: usize, max_bytes: usize,
    ) -> Result<Vec<(String, J)>, Fault> {
        let extent = match row.get_ref(first)? {
            ValueRef::Integer(extent) => usize::try_from(extent).ok().filter(|extent| (2..=max_bytes).contains(extent)),
            _ => None,
        };
        let mut remaining = extent.ok_or(Fault::Cell("native row extent"))? - 2;
        let mut values = Vec::new();
        let mut add = |name: &str, value: J, remaining: usize| {
            let separator = usize::from(!values.is_empty());
            let entry = J::Obj(vec![(name.to_owned(), value)]);
            let size = entry.canonical().len() - 2 + separator;
            let J::Obj(mut entry) = entry else { unreachable!() };
            values.append(&mut entry);
            remaining
                .checked_sub(size)
                .ok_or(Fault::Cell("native row does not match its measured values extent"))
        };
        let masks = (0..self.masks())
            .map(|at| self.mask(row.get_ref(first + 1 + at)?, at))
            .collect::<Result<Vec<_>, _>>()?;
        for (at, name) in self.fields.iter().enumerate() {
            let cell = row.get_ref(first + 1 + masks.len() + at)?;
            if let Some(value) = self.cell(conn, memo, cell, masks[at / MASK_BITS], at, remaining)? {
                remaining = add(name, value, remaining)?;
            }
        }
        let residual = row.get_ref(first + 1 + masks.len() + self.fields.len())?;
        if let Some(J::Obj(entries)) = self.residual(residual, remaining + 2)? {
            for (name, value) in entries {
                remaining = add(&name, value, remaining)?;
            }
        }
        if remaining != 0 {
            return Err(Fault::Cell("native row does not match its measured values extent"));
        }
        Ok(values)
    }
}
