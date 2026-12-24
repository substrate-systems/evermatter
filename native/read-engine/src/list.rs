//! `query_records` with no argument: the vault's records collections, with their counts. Python's path is
//! `record_governance.inventory_collections`. It also sweeps the vault's files and compares notes with rows; the
//! door hands those parts over, and without one of them Python serves the list.

use std::collections::BTreeMap;
use std::path::Path;

use rusqlite::Connection;
use serde::Deserialize;

use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Record};
use crate::read;
use crate::records::{State, PENDING_CREATE};
use crate::store::{Control, Window, STORE_FILE};
use crate::yaml::{self, Y};

/// The parts of the list that the store does not hold (`read_engine_client.records_frame_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Files {
    /// The reply's last members as compact JSON text, which keeps the order of their keys.
    members: String,
    /// The notes that wait for a row, by manifest path: null for a collection that Python counts none of. Null as a
    /// whole when the door's time ended before it had them.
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

fn rows(conn: &Connection, control: &Control, type_name: &str) -> rusqlite::Result<Vec<Option<Row>>> {
    // `automatic_collection.AUTOMATIC_COLLECTION_IDS`
    let mut statement = conn.prepare(
        "SELECT c.collection_id,c.manifest_path,c.generation,json_extract(m.schema_json,'$.natural_key'),\
         m.manifest_text,CASE WHEN json_valid(t.receipt_json) THEN json_extract(t.receipt_json,'$.automatic')=1 END,\
         c.source_path FROM collections c JOIN collection_manifests m \
         ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
         JOIN txns t ON t.txn_id=c.created_txn WHERE c.type_name=? ORDER BY c.manifest_path",
    )?;
    let rows = statement.query_map([type_name], |row| {
        let manifest = read::split_frontmatter(row.get_ref(4)?.as_str()?)
            .and_then(|(header, _)| yaml::parse_while(header, &|| !control.late()).ok());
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

/// The collections of one type. `first` is what the reply says last where the vault has none, as compact JSON text.
pub(crate) fn serve(
    state: &State, type_name: &str, first: Option<&str>, window: &mut Window,
) -> Result<(J, Vec<Record>), Reason> {
    let files = state.list.as_ref().ok_or(Reason::FileMode)?;
    let counts = files.unreflected.as_ref().ok_or(Reason::Deadline)?;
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
    let rows: Vec<Row> = rows(conn, &control, type_name)
        .map_err(failed)?
        .into_iter()
        .collect::<Option<_>>()
        .ok_or_else(|| control.refusal(Reason::CollectionShape))?;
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
    for row in rows {
        if control.late() {
            return Err(Reason::Deadline);
        }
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
        let (committed, held) = (count("items", &row.id)?, count("held_candidates", &row.id)?);
        // A held row can have a path of its own, which the check above did not see.
        if !tombstones.is_empty() && held != J::Int(0) {
            return Err(Reason::Governance);
        }
        let unreflected = *counts.get(&row.path).ok_or(Reason::DerivationBehind)?;
        records.push(Record {
            path: row.path.clone(),
            unit: row.id.clone(),
            revision: row.revision,
            fragment: String::new(),
            whole: false,
        });
        let mut entry = vec![
            ("collection_id", J::str(row.id.as_str())),
            ("title", title),
            ("manifest_path", J::str(row.path.as_str())),
            ("semantic_profile", member(&["semantic_profile"])?),
            ("lifecycle", member(&["lifecycle"])?),
            ("storage_strategy", member(&["storage", "strategy"])?),
            ("natural_key", row.natural_key),
        ];
        // Python creates no plan by itself, so it says nothing of it there.
        if type_name == "records" {
            entry.push(("created_automatically", J::Bool(row.automatic)));
        }
        entry.extend([
            ("committed", committed),
            ("held", held),
            ("unreflected", unreflected.map_or(J::Null, J::Int)),
        ]);
        listed.push(J::obj(entry));
    }

    let Some(J::Obj(members)) = J::from_compact(&files.members) else {
        return Err(Reason::BadFrame);
    };
    let is_first = listed.is_empty()
        && members.iter().any(|(name, value)| name == "unreadable_manifests" && *value == J::Arr(Vec::new()));
    let head = [("kind", J::Str(format!("{type_name}_inventory"))), ("report_only", J::Bool(true)), ("collections", J::Arr(listed))];
    let J::Obj(mut reply) = J::obj(head) else {
        unreachable!("an object is built as one")
    };
    reply.extend(members);
    if let Some(first) = first.filter(|_| is_first) {
        reply.push(("next_action".to_owned(), J::from_compact(first).ok_or(Reason::BadFrame)?));
    }
    Ok((J::Obj(reply), records))
}

#[cfg(test)]
mod tests {
    use std::time::{Duration, Instant};

    use super::*;

    /// Catches a list that reads every manifest to its end after the deadline.
    #[test]
    fn the_manifests_are_read_only_while_there_is_time() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE collections(collection_id,manifest_path,generation,manifest_version,source_path,created_txn,type_name);\
             CREATE TABLE collection_manifests(collection_id,manifest_version,schema_json,manifest_text);\
             CREATE TABLE txns(txn_id,receipt_json);\
             INSERT INTO collections VALUES('tides','Tides/manifest.md',1,1,'Tides','t1','records');\
             INSERT INTO collection_manifests VALUES('tides',1,'{\"natural_key\":[\"day\"]}','---\ntitle: Tides\n---\n');\
             INSERT INTO txns VALUES('t1','{}');",
        )
        .unwrap();
        let read = |deadline| rows(&conn, &Control::until(deadline), "records").unwrap().iter().flatten().count();
        assert_eq!(read(Instant::now()), 0);
        assert_eq!(read(Instant::now() + Duration::from_secs(60)), 1);
    }
}
