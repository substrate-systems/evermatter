//! `query_records` with no argument: the vault's records collections, with their counts. Python's path is
//! `record_governance.inventory_collections`. It also sweeps the vault's files and compares notes with rows; the
//! door hands those parts over, and a part that it does not hand over is named in the reply.

use std::collections::BTreeMap;
use std::path::Path;

use rusqlite::Connection;
use serde::Deserialize;

use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Record};
use crate::read;
use crate::records::{Lacks, State, PENDING_CREATE};
use crate::store::{Window, STORE_FILE};
use crate::yaml::{self, Mode, Y};

/// The parts of the list that the store does not hold (`read_engine_client.records_frame_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Files {
    /// The reply's last members as compact JSON text, which keeps the order of their keys.
    members: String,
    /// The notes that wait for a row, by manifest path: null for a collection that Python counts none of. Null as a
    /// whole when the door did not count them.
    unreflected: Option<BTreeMap<String, Option<i64>>>,
}

/// `structured_collections._MAX_DISCOVERY_CANDIDATES`. Python refuses to list more.
const MAX_COLLECTIONS: usize = 512;

struct Row {
    id: String,
    path: String,
    source: String,
    revision: i64,
    natural_key: J,
    automatic: bool,
    manifest: Y,
}

fn rows(conn: &Connection) -> rusqlite::Result<Vec<Option<Row>>> {
    // `automatic_collection.AUTOMATIC_COLLECTION_IDS`
    let mut statement = conn.prepare(
        "SELECT c.collection_id,c.manifest_path,c.generation,json_extract(m.schema_json,'$.natural_key'),\
         m.manifest_text,CASE WHEN json_valid(t.receipt_json) THEN json_extract(t.receipt_json,'$.automatic')=1 END,\
         c.source_path FROM collections c JOIN collection_manifests m \
         ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
         JOIN txns t ON t.txn_id=c.created_txn WHERE c.type_name='records' ORDER BY c.manifest_path",
    )?;
    let rows = statement.query_map([], |row| {
        let manifest = read::split_frontmatter(row.get_ref(4)?.as_str()?)
            .and_then(|(header, _)| yaml::parse(header, Mode::Frontmatter).ok());
        let natural_key = J::from_canonical(row.get_ref(3)?.as_str()?);
        Ok(manifest.zip(natural_key).map(|(manifest, natural_key)| {
            let text = |at| row.get::<_, String>(at);
            Ok(Row {
                id: text(0)?,
                path: text(1)?,
                source: text(6)?,
                revision: row.get(2)?,
                natural_key,
                automatic: row.get::<_, Option<bool>>(5)?.unwrap_or(false),
                manifest,
            })
        }))
    })?;
    rows.map(|row| row?.transpose()).collect()
}

pub(crate) fn serve(state: &State, window: &mut Window) -> Result<(J, Vec<Record>), Reason> {
    let files = state.list.as_ref().ok_or(Reason::FileMode)?;
    let control = window.control();
    let conn = window.read(Path::new(STORE_FILE))?;
    let failed = |_: rusqlite::Error| control.stop_reason().unwrap_or(Reason::StoreError);
    if conn
        .query_row(&format!("SELECT EXISTS({PENDING_CREATE})"), [], |row| row.get(0))
        .map_err(failed)?
    {
        return Err(Reason::StoreClosed);
    }
    let tombstones = state.tombstones.as_deref().ok_or(Reason::Governance)?;
    let rows: Vec<Row> = rows(conn)
        .map_err(failed)?
        .into_iter()
        .collect::<Option<_>>()
        .ok_or(Reason::CollectionShape)?;
    if rows.len() > MAX_COLLECTIONS {
        return Err(Reason::ArgsUnported);
    }
    if !rows.iter().all(|row| state.admitted.contains(&row.id)) {
        return Err(Reason::StoreClosed);
    }

    let count = |table: &str, id: &str| {
        conn.query_row(&format!("SELECT COUNT(*) FROM {table} WHERE collection_id=?"), [id], |row| row.get(0))
            .map(J::Int)
            .map_err(failed)
    };
    let mut records = Vec::new();
    let mut listed = Vec::new();
    let (mut uncounted, mut uncompared) = (Vec::new(), 0);
    for row in rows {
        let member = |path: &[&str]| {
            path.iter()
                .try_fold(&row.manifest, |value, name| value.get(name))
                .and_then(|value| if let Y::Str(text) = value { Some(J::str(text.as_str())) } else { None })
                .ok_or(Reason::CollectionShape)
        };
        let title = member(&["title"])?;
        let folder = row.path.rsplit_once('/').map_or("", |(folder, _)| folder);
        if !links::untouched(tombstones, &row.id, &[folder, &row.source]) {
            return Err(Reason::Governance);
        }
        let (committed, held) = if control.answer_now() {
            uncounted.push(title.clone());
            (J::Null, J::Null)
        } else {
            (count("items", &row.id)?, count("held_candidates", &row.id)?)
        };
        // A held row can have a path of its own, which the check above did not see.
        if !tombstones.is_empty() && held != J::Int(0) {
            return Err(Reason::Governance);
        }
        let compared = row.manifest.get("claims").is_some_and(|claims| claims.get("match").is_some());
        let unreflected = match &files.unreflected {
            Some(counts) => *counts.get(&row.path).ok_or(Reason::DerivationBehind)?,
            None => None,
        };
        uncompared += usize::from(compared && files.unreflected.is_none());
        records.push(Record {
            path: row.path.clone(),
            unit: row.id.clone(),
            revision: row.revision,
            fragment: String::new(),
            whole: false,
        });
        listed.push(J::obj([
            ("collection_id", J::str(row.id.as_str())),
            ("title", title),
            ("manifest_path", J::str(row.path.as_str())),
            ("semantic_profile", member(&["semantic_profile"])?),
            ("lifecycle", member(&["lifecycle"])?),
            ("storage_strategy", member(&["storage", "strategy"])?),
            ("natural_key", row.natural_key),
            ("created_automatically", J::Bool(row.automatic)),
            ("committed", committed),
            ("held", held),
            ("unreflected", unreflected.map_or(J::Null, J::Int)),
        ]));
    }

    let mut lacks = Lacks::new(state.pending_saves);
    if !uncounted.is_empty() {
        lacks.add(
            format!(
                "The time for this call ended before the rows of {} collections were counted, so their counts are null.",
                uncounted.len()
            ),
            ("uncounted", J::Arr(uncounted)),
        );
    }
    if uncompared > 0 {
        lacks.add(
            format!(
                "The notes that wait for a row were not counted for {uncompared} collections, so that count is null."
            ),
            ("uncompared", J::Int(uncompared as i64)),
        );
    }
    let Some(J::Obj(members)) = J::from_compact(&files.members) else {
        return Err(Reason::BadFrame);
    };
    let head = [("kind", J::str("records_inventory")), ("report_only", J::Bool(true)), ("collections", J::Arr(listed))];
    let J::Obj(mut reply) = J::obj(lacks.member().into_iter().chain(head)) else {
        unreachable!("an object is built as one")
    };
    reply.extend(members);
    Ok((J::Obj(reply), records))
}
