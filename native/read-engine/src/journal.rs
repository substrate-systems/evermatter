//! Where the journal of the lexical index stands: which write to its pages is the latest one.
//!
//! Every write to a page's row moves it, so what was read from those rows holds while it stands still. The commit number
//! of the store (`store_meta.commit_seq`) is no such mark: only a write to a collection moves it.

use std::collections::BTreeSet;

use rusqlite::{Connection, OptionalExtension};

/// The tables whose writes the journal names (`lexstore._JOURNALED_PATHS`), as far as a store has them.
const JOURNALED: [&str; 3] = ["pages", "unit_revisions", "fts_content"];

/// Where the change journal stands (`lexstore._JournalPosition`). A change of the schema could drop a trigger, and the
/// journal would then miss a write, so a position holds only under its own schema.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Position {
    schema: i64,
    seq: i64,
    stamp: Vec<u8>,
}

impl Position {
    /// None when the journal cannot vouch for a later write.
    pub fn read(conn: &Connection) -> rusqlite::Result<Option<Position>> {
        let held = |kind: &str, name: &str| -> rusqlite::Result<bool> {
            conn.prepare_cached("SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE type = ? AND name = ?)")?
                .query_row([kind, name], |row| row.get(0))
        };
        if !held("table", "catalogue_changes")? {
            return Ok(None);
        }
        for table in JOURNALED {
            if held("table", table)? {
                for event in ["insert", "update", "delete"] {
                    if !held("trigger", &format!("catalogue_change_{table}_{event}"))? {
                        return Ok(None);
                    }
                }
            }
        }
        let schema = conn.query_row("PRAGMA schema_version", [], |row| row.get(0))?;
        conn.prepare_cached("SELECT seq, stamp FROM catalogue_changes ORDER BY seq DESC LIMIT 1")?
            .query_row([], |row| Ok(Position { schema, seq: row.get(0)?, stamp: row.get(1)? }))
            .optional()
    }

    /// Whether `self` is a later state of the same index than `held`.
    pub fn follows(&self, held: &Position) -> bool {
        self.schema == held.schema && self.seq > held.seq
    }

    /// The paths that were written between `self` and `now`, None when the journal no longer tells
    /// (`lexstore._changed_paths`) and when they are more than `most`.
    pub fn changed(&self, now: &Position, conn: &Connection, most: usize) -> rusqlite::Result<Option<BTreeSet<String>>> {
        if self == now {
            return Ok(Some(BTreeSet::new()));
        }
        if self.schema != now.schema || self.seq >= now.seq {
            return Ok(None);
        }
        let stamp: Option<Vec<u8>> = conn
            .prepare_cached("SELECT stamp FROM catalogue_changes WHERE seq = ?")?
            .query_row([self.seq], |row| row.get(0))
            .optional()?;
        if stamp.as_ref() != Some(&self.stamp) {
            return Ok(None);
        }
        let mut statement = conn.prepare_cached("SELECT DISTINCT path FROM catalogue_changes WHERE seq > ? LIMIT ?")?;
        let rows = statement.query_map([self.seq, most as i64 + 1], |row| row.get(0))?;
        let paths: BTreeSet<String> = rows.collect::<rusqlite::Result<_>>()?;
        Ok((paths.len() <= most).then_some(paths))
    }
}
