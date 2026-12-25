//! Whether both indexes have each collection as its manifest is now (`WorkingSetIndex.follow_the_vault`,
//! `context_catalogue.pages_behind`).
//!
//! The store's freshness key covers no manifest, so an index at the current key can still name a collection by a title
//! or a status that it no longer has, or one that is gone. Python then reads that manifest again. Here the recall is
//! Python's. The key covers no commit to a Planning collection either, and each of its items is an anchor
//! (`WorkingSetIndex.plans_behind`).

use std::collections::HashMap;
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use rusqlite::Connection;

use crate::protocol::Reason;
use crate::read::Reader;

use super::catalogue::COLLECTION;

pub fn unmoved(reader: &Reader, activation: &Connection, catalogue: &Connection) -> Result<(), Reason> {
    let collections = reader.has_table("collections")?;
    let of = |sql: &str| -> Result<HashMap<String, String>, Reason> {
        Ok(if collections { pairs(reader.conn, sql)?.into_iter().collect() } else { HashMap::new() })
    };
    // A manifest that the store holds is told by its hash: its file is written later.
    let stored = of("SELECT c.manifest_path, m.manifest_hash FROM collections c JOIN collection_manifests m \
                     ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version")?;
    // An index from before this was recorded has read none of them.
    let read = pairs(activation, "SELECT key, value FROM index_meta WHERE key = 'plan_heads'")?;
    let read: Result<HashMap<String, String>, _> =
        read.first().map_or(Ok(HashMap::new()), |(_, heads)| serde_json::from_str(heads));
    let planned = of("SELECT manifest_path, COALESCE(audit_head, '') FROM collections WHERE type_name = 'planning'")?;
    if read.ok() != Some(planned) {
        return Err(Reason::IndexBehind);
    }
    let file = |path: &str| signature(&Path::new(&reader.state.vault.root).join(path));
    let anchored =
        format!("SELECT path, source_signature FROM anchors WHERE kind = '{COLLECTION}' AND anchor_id = path");
    for (path, held) in pairs(activation, &anchored)? {
        if held != stored.get(&path).cloned().unwrap_or_else(|| file(&path)) {
            return Err(Reason::IndexBehind);
        }
    }
    let listed = format!("SELECT path, source_signature FROM entries WHERE kind = '{COLLECTION}'");
    for (path, held) in pairs(catalogue, &listed)? {
        // The hash of the manifest, and the signature of its file.
        let (hash, page) = held.rsplit_once('|').unwrap_or(("", &held));
        if !stored.get(&path).map_or_else(|| page == file(&path), |now| now == hash) {
            return Err(Reason::CatalogueBehind);
        }
    }
    Ok(())
}

/// `_source_signature` of a file: when it was written and how long it is, and nothing for one that is gone.
fn signature(file: &Path) -> String {
    fs::metadata(file).map_or_else(
        |_| String::new(),
        |found| {
            let nanoseconds = i128::from(found.mtime()) * 1_000_000_000 + i128::from(found.mtime_nsec());
            format!("{nanoseconds}:{}", found.size())
        },
    )
}

fn pairs(conn: &Connection, sql: &str) -> Result<Vec<(String, String)>, Reason> {
    conn.prepare_cached(sql)
        .and_then(|mut statement| {
            let rows = statement.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?;
            rows.collect()
        })
        .map_err(|_| Reason::StoreError)
}
