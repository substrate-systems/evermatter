//! The tables of an empty collection, in the layout that its rows are kept in from the first one on
//! (`index_migrations.prepare_manifest`, `typed_storage.migrate_batch` with `typed-v2`).
//!
//! `sqlite_schema` keeps the text of each statement, so the statements are written as Python's own reach it
//! (`native_tables.py`, `native_projections.create_ddl`, `typed_storage._version_triggers`). Python makes a first table of
//! the current rows and drops it in the same transaction, so the one that stays has the generation 2.

use rusqlite::{params, Connection};

use crate::cells::MASK_BITS;
use crate::json::J;
use crate::note::require;
use crate::protocol::Reason::ArgsUnported;
use crate::records::Kind;
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// The generation of the layout and of the versions, and the one of the current rows.
const PAYLOAD: i64 = 1;
const CURRENT: i64 = 2;

/// `query_projection_mappings.plan_json` of a collection without an index.
pub fn plan() -> String {
    J::obj([
        ("fields", J::Obj(Vec::new())), ("file_role", J::str("store")), ("indexes", J::Arr(Vec::new())),
        ("paths", J::Obj(Vec::new())), ("payload_generation", J::Int(PAYLOAD)), ("version", J::Int(2)),
    ])
    .canonical()
}

/// The name of the codec that keeps a field (`native_layout.Codec`).
fn codec(kind: Kind) -> &'static str {
    match kind {
        Kind::String | Kind::Link => "text-v1",
        Kind::Integer | Kind::Number => "number-key-v1",
        Kind::Boolean => "boolean-v1",
        Kind::Date => "date-delta-v1",
        Kind::Datetime => "instant-delta-v1",
        Kind::Enum => "enum-json-id-v1",
        Kind::Array | Kind::Object => "json-v1",
    }
}

/// Make the tables of the collection `id` and publish them. `basis` names the state that a page of a query goes on from.
pub fn create(tx: &Connection, id: &str, fields: &[(&str, Kind)], basis: &str) -> Result<(), Refusal> {
    require(!fields.is_empty(), ArgsUnported)?;
    let mut fields = fields.to_vec();
    fields.sort_unstable_by_key(|(name, _)| *name);
    let codecs = fields.iter().map(|(_, kind)| J::str(codec(*kind))).collect();
    let unread = J::Obj(
        fields.iter().map(|(name, _)| ((*name).to_owned(), J::Arr(vec![J::Arr(vec![J::str(*name)]), J::Int(0)]))).collect(),
    );
    tx.execute(
        "INSERT INTO query_cursor_state(collection_id,basis_id,membership_revision,fields_json) VALUES(?,?,0,?)",
        params![id, basis, unread.canonical()],
    )?;
    let layout = J::obj([
        ("codecs", J::Arr(codecs)),
        ("escape", J::str("json-escape-v1")),
        ("extent", J::str("canonical-values-bytes-v1")),
        ("fields", J::Arr(fields.iter().map(|(name, _)| J::str(*name)).collect())),
        ("identity", J::str("uuid16")),
        ("metadata", J::str("append-only-v1")),
        ("version", J::Int(2)),
    ])
    .canonical();
    tx.execute(
        "INSERT INTO typed_encoding_mappings(collection_id,generation,state,layout_json,layout_hash,last_row_id) \
         VALUES(?,?,'ready',?,?,0)",
        params![id, PAYLOAD, layout, hex_digest(layout.as_bytes())],
    )?;
    let plan = plan();
    tx.execute(
        "INSERT INTO query_projection_mappings(collection_id,generation,state,plan_json,plan_hash,last_row_id) \
         VALUES(?,?,'ready',?,?,0)",
        params![id, CURRENT, plan, hex_digest(plan.as_bytes())],
    )?;
    for statement in statements(id, fields.len()) {
        tx.execute_batch(&statement)?;
    }
    Ok(())
}

/// The statements for a collection of `count` fields, in Python's order.
fn statements(id: &str, count: usize) -> Vec<String> {
    let plain = id.replace('-', "");
    let (versions, current) = (format!("tv_{plain}_{PAYLOAD}"), format!("cq_{plain}_{CURRENT}"));
    let mut columns = vec!["values_bytes INTEGER NOT NULL".to_owned()];
    // Each mask holds which of its fields are absent.
    let masks = count.div_ceil(MASK_BITS);
    columns.extend((0..masks).map(|at| format!("m{at} INTEGER NOT NULL")));
    columns.extend((0..count).map(|at| format!("v{at} ANY")));
    columns.push("r TEXT".to_owned());
    let mut checks = vec!["CHECK (values_bytes >= 2)".to_owned()];
    checks.extend((0..masks).map(|at| {
        let width = MASK_BITS.min(count - at * MASK_BITS);
        format!("CHECK (m{at} BETWEEN 0 AND {})", (1_u64 << width) - 1)
    }));
    checks.extend((0..count).map(|at| {
        format!("CHECK ((m{} & {}) = 0 OR v{at} IS NULL)", at / MASK_BITS, 1_u64 << (at % MASK_BITS))
    }));
    checks.push("CHECK (r IS NULL OR json_valid(r) = 1 AND json_type(r) = 'object')".to_owned());

    let table = |name: &str, first: &[&str], key: &str, last: &[&str], options: &str| {
        let own = |lines: &[&str]| lines.iter().map(|line| (*line).to_owned()).collect::<Vec<_>>();
        let lines = [own(first), columns.clone(), own(&[key]), checks.clone(), own(last)].concat();
        format!("CREATE TABLE {name} (\n\t{}\n)\n{options}\n\n", lines.join(", \n\t"))
    };
    let kept = format!("append-only: {versions} rows cannot be changed");
    let same = "row_id=NEW.row_id AND row_version=NEW.row_version";
    let payload = format!("EXISTS (SELECT 1 FROM {versions} WHERE {same})");
    vec![
        table(
            &versions, &["row_id INTEGER NOT NULL", "row_version INTEGER NOT NULL", "body TEXT NOT NULL"],
            "PRIMARY KEY (row_id, row_version)",
            &["FOREIGN KEY(row_id, row_version) REFERENCES version_identity (row_id, row_version) \
               DEFERRABLE INITIALLY DEFERRED"],
            " WITHOUT ROWID,\n STRICT",
        ),
        format!(
            "CREATE TRIGGER {versions}_append_only_insert BEFORE INSERT ON {versions}
        WHEN {payload}
        BEGIN SELECT RAISE(ABORT, '{kept}'); END"
        ),
        format!(
            "CREATE TRIGGER {versions}_append_only_update BEFORE UPDATE ON {versions}
        BEGIN SELECT RAISE(ABORT, '{kept}'); END"
        ),
        format!(
            "CREATE TRIGGER {versions}_append_only_delete BEFORE DELETE ON {versions}
        BEGIN SELECT RAISE(ABORT, '{kept}'); END"
        ),
        format!(
            "CREATE TRIGGER {versions}_typed_rows_only BEFORE INSERT ON {versions}
        WHEN NOT EXISTS (SELECT 1 FROM item_rows i JOIN typed_encoding_mappings m ON m.collection_id=i.collection_id
                         WHERE i.row_id=NEW.row_id AND i.collection_id='{id}'
                         AND i.encoding='typed-v2' AND m.generation={PAYLOAD} AND m.state='ready')
        BEGIN SELECT RAISE(ABORT, 'typed versions belong to the ready typed generation of their collection'); END"
        ),
        format!(
            "CREATE TRIGGER {versions}_new_identity_only BEFORE INSERT ON {versions}
        WHEN EXISTS (SELECT 1 FROM version_identity WHERE {same})
        BEGIN SELECT RAISE(ABORT, 'a typed payload cannot attach to an existing version identity'); END"
        ),
        table(
            &current, &["row_id INTEGER NOT NULL", "item_key BLOB NOT NULL", "row_version INTEGER NOT NULL"],
            "PRIMARY KEY (row_id)",
            &["CHECK (length(item_key) = 16)", "FOREIGN KEY(row_id) REFERENCES item_rows (row_id)", "UNIQUE (item_key)"],
            " STRICT",
        ),
        format!(
            "CREATE TRIGGER {versions}_identity BEFORE INSERT ON version_identity
        WHEN EXISTS (SELECT 1 FROM item_rows WHERE row_id=NEW.row_id AND collection_id='{id}')
          AND ((NEW.encoding='typed-v2' AND NEW.payload_generation={PAYLOAD} AND NOT {payload}) OR \
({payload} AND (NEW.encoding<>'typed-v2' OR NEW.payload_generation IS NOT {PAYLOAD})))
        BEGIN SELECT RAISE(ABORT, 'version_identity requires its unique generation-bound typed payload'); END"
        ),
    ]
}
