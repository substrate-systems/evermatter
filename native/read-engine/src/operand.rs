//! `exomem_native_operand_v1` and `exomem_title_fold_v1` (`native_operands.py`, `title_fold.py`): the SQL
//! functions behind the expression indexes that Python writes over native rows. An index is only readable
//! through the function that wrote its keys, so each result here is the value that Python's function returns,
//! and each cell that Python refuses is an error.

use rusqlite::functions::{Context, FunctionFlags};
use rusqlite::types::{Value, ValueRef};
use rusqlite::{Connection, Error, Result};
use serde_json::Value as Json;

use crate::calendar;
use crate::cells::{self, Codec, Fault, Memo, Metadata};
use crate::fold::{title_fold_v1, Unicode};
use crate::json::J;

pub const OPERAND: &str = "exomem_native_operand_v1";
pub const TITLE_FOLD: &str = "exomem_title_fold_v1";
const ARGUMENTS: i32 = 10;

// The comparison domains of the persisted operand (`scalars.MISSING_TAG` and its siblings).
const MISSING: i64 = 0;
const NULL: i64 = 1;
const BOOLEAN: i64 = 2;
const NUMBER: i64 = 3;
pub const STRING: i64 = 4;
const DATE: i64 = 5;
const INSTANT: i64 = 6;
const LINK: i64 = 7;

type Parts = (i64, i64, Value);

fn refused<T>(what: &'static str) -> std::result::Result<T, Fault> {
    Err(Fault::Cell(what))
}

/// `native_operands.scalar_operand` for a decoded value; none is a missing one.
fn scalar(value: Option<&J>, family: &str) -> std::result::Result<Parts, Fault> {
    let Some(value) = value else {
        return Ok((MISSING, 0, Value::Text(String::new())));
    };
    let kind = match (family, value) {
        (_, J::Null) => return Ok((NULL, 0, Value::Text(String::new()))),
        ("enum", J::Bool(_)) => "boolean",
        ("enum", J::Int(_) | J::Big(_) | J::Float(_)) => "number",
        ("enum", J::Str(_)) => "string",
        _ => family,
    };
    let parts = match (kind, value) {
        ("integer" | "number", J::Int(whole)) => (NUMBER, 1, Value::Integer(*whole)),
        ("integer" | "number", J::Big(_)) | ("number", J::Float(_)) => {
            match (cells::overflow_key(value), value) {
                (Some(key), _) => (NUMBER, i64::from(key[0]), Value::Blob(key)),
                (None, J::Float(float)) => (NUMBER, 1, Value::Real(*float)),
                (None, _) => return refused("whole number"),
            }
        }
        ("boolean", J::Bool(flag)) => (BOOLEAN, 0, Value::Integer(i64::from(*flag))),
        ("string", J::Str(text)) => (STRING, 0, Value::Text(text.clone())),
        ("link", J::Str(text)) => (LINK, 0, Value::Text(text.clone())),
        ("date", J::Str(text)) => match calendar::iso_date(text) {
            Some(day) => (DATE, 0, Value::Integer(day.ordinal())),
            None => return refused("date"),
        },
        ("datetime", J::Str(text)) => match calendar::instant(text) {
            Some(coordinate) => (INSTANT, 0, Value::Integer(coordinate)),
            None => return refused("instant"),
        },
        _ => return refused("value does not match its operand family"),
    };
    Ok(parts)
}

/// `selected_values.read_scalar_path`: the scalar at a relative path. A step that finds no such member is a
/// missing value, and a path that ends at a container is an error.
fn select<'a>(mut value: &'a J, path: &[Json]) -> std::result::Result<Option<&'a J>, Fault> {
    for step in path {
        let found = match (value, step) {
            (J::Obj(_), Json::String(name)) => value.get(name),
            (J::Arr(items), Json::Number(index)) => index
                .as_u64()
                .and_then(|index| items.get(usize::try_from(index).ok()?)),
            _ => None,
        };
        let Some(found) = found else {
            return Ok(None);
        };
        value = found;
    }
    match value {
        J::Arr(_) | J::Obj(_) => refused("the path ends at a container"),
        _ => Ok(Some(value)),
    }
}

/// `native_operands.cell_operand`.
fn cell_operand(
    codec: Codec,
    cell: ValueRef<'_>,
    metadata: &Metadata,
    family: &str,
    path: &[Json],
    extent: usize,
) -> std::result::Result<Parts, Fault> {
    if !path.is_empty() {
        let payload = match (cells::escaped(cell), codec, cell) {
            (Some(payload), ..) => payload,
            (None, Codec::Json, ValueRef::Text(payload)) => payload,
            _ => return scalar(None, family),
        };
        let value = cells::canonical_json(payload, extent)?;
        return scalar(select(&value, path)?, family);
    }
    if cells::escaped(cell).is_none() {
        match (codec, family) {
            (Codec::Number, "number") => {
                let value = cells::number(cell, extent)?;
                return scalar(Some(&value), family);
            }
            (Codec::Date, "date") => {
                let ordinal = cells::date_ordinal(cell, metadata, extent)?;
                return Ok((DATE, 0, Value::Integer(ordinal)));
            }
            (Codec::Instant, "datetime") => {
                let coordinate = cells::instant_coordinate(cell, metadata, extent)?;
                return Ok((INSTANT, 0, Value::Integer(coordinate)));
            }
            _ => {}
        }
    }
    let value = cells::decode(codec, cell, metadata, extent)?;
    scalar(Some(&value), family)
}

/// The constant that an index's own DDL passes at `index`.
fn declared<'a>(context: &'a Context<'_>, index: usize) -> Result<&'a str> {
    Ok(context.get_raw(index).as_str()?)
}

fn unusable(what: &'static str) -> Error {
    Error::UserFunctionError(what.into())
}

fn operand(context: &Context<'_>, memo: &Memo, fold: Option<Unicode>) -> Result<Value> {
    let codec =
        Codec::named(declared(context, 0)?).ok_or_else(|| unusable("unknown native codec"))?;
    let field = (declared(context, 1)?, context.get(2)?, context.get(3)?);
    let path: Vec<Json> = serde_json::from_str(declared(context, 5)?)
        .map_err(|_| unusable("native operand requires a declared relative path"))?;
    // The engine opens the store file itself. A derived file's rows keep their metadata in that file.
    if declared(context, 6)? != "store" {
        return Err(unusable("unknown native operand file role"));
    }
    let extent: i64 = context.get(8)?;
    let extent = usize::try_from(extent)
        .ok()
        .filter(|extent| *extent >= 2)
        .ok_or_else(|| unusable("native operand requires the measured values extent"))?;
    // SAFETY: the connection handle is the one running this statement on this thread, and it outlives the call.
    let connection = unsafe { context.get_connection()? };
    let parts = memo.field(&connection, field, |metadata| {
        cell_operand(
            codec,
            context.get_raw(7),
            metadata,
            declared(context, 4)?,
            &path,
            extent,
        )
        .map_err(|fault| match fault {
            Fault::Sql(error) => error,
            Fault::Cell(what) => unusable(what),
        })
    });
    let (tag, band, key) = parts?;
    match (declared(context, 9)?, key, fold) {
        ("tag", ..) => Ok(Value::Integer(tag)),
        ("band", ..) => Ok(Value::Integer(band)),
        ("key", Value::Text(text), Some(version)) if tag == STRING => title_fold_v1(&text, version)
            .map(Value::Text)
            .ok_or_else(|| unusable("the title fold differs between Unicode versions here")),
        ("key", key, _) => Ok(key),
        _ => Err(unusable("unknown native operand component")),
    }
}

/// Register what the indexes of `table` over current rows are kept by, a folded one by its recorded version. A table
/// without such an index needs nothing.
pub fn register_for(connection: &Connection, table: &str) -> Result<()> {
    let folded: Option<bool> = connection.query_row(
        "SELECT max(instr(sql, ?1) > 0) FROM sqlite_schema \
         WHERE type = 'index' AND tbl_name = ?3 AND (instr(sql, ?1) > 0 OR instr(sql, ?2) > 0)",
        [TITLE_FOLD, OPERAND, table],
        |row| row.get(0),
    )?;
    let unicode: Option<String> = match folded {
        None => return Ok(()),
        Some(false) => None,
        Some(true) => connection.query_row(
            "SELECT max(tree.atom) FROM query_projection_mappings plan, json_tree(plan.plan_json) tree \
             WHERE tree.key = 'unicode' AND tree.path LIKE '$.indexes[%].keys[%]' \
             AND ? LIKE '%' || replace(plan.collection_id, '-', '') || '~_' || plan.generation ESCAPE '~'",
            [table],
            |row| row.get(0),
        )?,
    };
    register(connection, unicode.as_deref().and_then(Unicode::named))
}

/// Register both functions on a connection to the store file. `unicode` is the version that a folded index
/// records; without one, a statement that needs the fold fails rather than folds by another version.
pub fn register(connection: &Connection, unicode: Option<Unicode>) -> Result<()> {
    let flags = FunctionFlags::SQLITE_UTF8 | FunctionFlags::SQLITE_DETERMINISTIC;
    let memo = Memo::default();
    connection.create_scalar_function(OPERAND, ARGUMENTS, flags, move |context| {
        operand(context, &memo, None)
    })?;
    if let Some(version) = unicode {
        let memo = Memo::default();
        connection.create_scalar_function(TITLE_FOLD, ARGUMENTS, flags, move |context| {
            operand(context, &memo, Some(version))
        })?;
    }
    Ok(())
}
