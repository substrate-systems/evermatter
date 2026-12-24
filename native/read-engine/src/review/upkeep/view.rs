//! The worker's sidecar as one reader sees it (`dreamer_store.read_view_or_refusal`): the open rows, the deliveries, the
//! integrity rows and the health, all of one moment, because the window reads the file inside one transaction.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::time::Duration;

use rusqlite::{Connection, OpenFlags, Row as Columns};
use serde::de::IgnoredAny;
use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;
use crate::store::Control;

/// The sidecar's name among the request's files, and the schema that this release reads (`dreamer_store`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Sidecar {
    pub file: PathBuf,
    schema: String,
}

/// An open row of `candidates`. Its JSON columns are read when the row is served.
#[derive(Debug, Clone)]
pub struct Row {
    pub id: String,
    pub family: String,
    pub kind: String,
    pub subject_path: String,
    pub subject_ref: String,
    pub proposal_key: String,
    pub reference: String,
    pub fingerprint: String,
    pub evidence: String,
    pub route: String,
    pub measures: String,
    pub reason_code: String,
    /// `settled_at or refreshed_at or 0.0`.
    pub time: f64,
}

#[derive(Debug)]
pub struct View {
    /// By id, as the sidecar orders them.
    pub rows: Vec<Row>,
    /// How often each id was delivered with each fingerprint.
    pub delivered: HashMap<(String, String), i64>,
    /// The category, the paths and the fold key of each integrity row, in the sidecar's order.
    pub integrity: Vec<(String, Vec<String>, String)>,
    /// Whether each family has read all that it needs, in the order of the health record.
    pub complete: Vec<(String, bool)>,
}

impl Sidecar {
    /// Python gives up at once on a file that another connection holds. The window's own connection would wait until the
    /// deadline, so one that waits for nothing looks first.
    pub fn free(&self, folder: &Path) -> Result<(), Reason> {
        let look = || -> rusqlite::Result<i64> {
            let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX;
            let probe = Connection::open_with_flags(folder.join(&self.file), flags)?;
            probe.busy_timeout(Duration::ZERO)?;
            probe.query_row("SELECT count(*) FROM sqlite_schema", [], |row| row.get(0))
        };
        look().map(|_| ()).map_err(|_| Reason::IndexMissing)
    }

    pub fn view(&self, conn: &Connection, control: &Control) -> Result<View, Reason> {
        let failed = |_| control.refusal(Reason::IndexMissing);
        let meta: HashMap<String, Option<String>> =
            rows(conn, "SELECT key, value FROM meta WHERE key IN ('schema', 'generation', 'health')", |row| {
                Ok((row.get(0)?, row.get(1)?))
            })
            .map_err(failed)?
            .into_iter()
            .collect();
        let held = |key: &str| meta.get(key).and_then(Option::as_deref).unwrap_or_default();
        if held("schema") != self.schema {
            return Err(Reason::RowsOutdated);
        }
        if !held("generation").bytes().all(|digit| digit.is_ascii_digit()) {
            return Err(Reason::IndexMissing);
        }
        let complete = complete(held("health"))?;
        let candidates = rows(
            conn,
            "SELECT id, family, kind, subject_path, subject_ref, proposal_key, ref, fingerprint, evidence_json, \
             route_json, measures_json, reason_code, settled_at, refreshed_at \
             FROM candidates WHERE state = 'open' ORDER BY id",
            row,
        )
        .map_err(failed)?;
        // Python reads the time of each delivery as a number, and finds the file unreadable where one is none.
        let odd: bool = conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM deliveries WHERE typeof(delivered_at) NOT IN ('real', 'integer'))",
                [],
                |row| row.get(0),
            )
            .map_err(failed)?;
        if odd {
            return Err(Reason::IndexMissing);
        }
        let delivered = rows(conn, "SELECT id, fingerprint, count(*) FROM deliveries GROUP BY id, fingerprint", |row| {
            Ok(((row.get(0)?, row.get(1)?), row.get(2)?))
        })
        .map_err(failed)?;
        let integrity: Vec<(String, String, String)> = rows(
            conn,
            "SELECT category, path_set, fold_key FROM integrity ORDER BY category, path_set, fold_key",
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .map_err(failed)?;
        let integrity = integrity.into_iter().map(|(category, paths, key)| Ok((category, listed(&paths)?, key)));
        Ok(View {
            rows: candidates,
            delivered: delivered.into_iter().collect(),
            integrity: integrity.collect::<Result<_, _>>()?,
            complete,
        })
    }
}

fn rows<T>(
    conn: &Connection, sql: &str, read: impl Fn(&Columns) -> rusqlite::Result<T>,
) -> rusqlite::Result<Vec<T>> {
    conn.prepare_cached(sql)?.query_map([], |row| read(row))?.collect()
}

fn row(row: &Columns) -> rusqlite::Result<Row> {
    let clock = |at: usize| Ok::<_, rusqlite::Error>(row.get::<_, Option<f64>>(at)?.filter(|time| *time != 0.0));
    Ok(Row {
        id: row.get(0)?,
        family: row.get(1)?,
        kind: row.get(2)?,
        subject_path: row.get(3)?,
        subject_ref: row.get(4)?,
        proposal_key: row.get(5)?,
        reference: row.get(6)?,
        fingerprint: row.get(7)?,
        evidence: row.get(8)?,
        route: row.get(9)?,
        measures: row.get(10)?,
        reason_code: row.get(11)?,
        time: clock(12)?.or(clock(13)?).unwrap_or(0.0),
    })
}

/// `_sanitize_health` for the two parts that the list reads. A record without a finished pass goes to Python, which says
/// what the worker waits for, and so does one that this port cannot read.
fn complete(health: &str) -> Result<Vec<(String, bool)>, Reason> {
    let health = Some(health).filter(|text| !text.is_empty()).map_or(Ok(J::Null), json)?;
    if !matches!(health.get("last_tick_at"), Some(J::Int(_) | J::Float(_))) {
        return Err(Reason::IndexMissing);
    }
    let Some(J::Obj(flags)) = health.get("evidence_complete") else { return Ok(Vec::new()) };
    // `$` in Python's pattern also matches before a line end that closes the text.
    let code = |name: &str| {
        let name = name.strip_suffix('\n').unwrap_or(name);
        (1..=64).contains(&name.len()) && name.bytes().all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c))
    };
    Ok(flags.iter().filter(|(name, _)| code(name)).map(|(name, flag)| (name.clone(), truthy(flag))).collect())
}

fn listed(paths: &str) -> Result<Vec<String>, Reason> {
    if paths.is_empty() {
        return Ok(Vec::new());
    }
    let J::Arr(paths) = json(paths)? else { return Err(Reason::PageUnported) };
    let text = |path: J| if let J::Str(path) = path { Ok(path) } else { Err(Reason::PageUnported) };
    paths.into_iter().map(text).collect()
}

/// A JSON column as `_row_dict` reads it, with its keys in their own order. One that is no JSON gives nothing. One that
/// Python reads and this port cannot give back unchanged refuses.
pub fn json(text: &str) -> Result<J, Reason> {
    if text.is_empty() {
        return Ok(J::Null);
    }
    if let Some(value) = J::from_compact(text) {
        return if plain(&value) { Ok(value) } else { Err(Reason::PageUnported) };
    }
    // Python also reads words for numbers that are none, and deeper texts than this parser does.
    let more = ["NaN", "Infinity"].iter().any(|word| text.contains(word));
    let deep = text.bytes().filter(|byte| b"[{".contains(byte)).count() > 100;
    if more || deep || serde_json::from_str::<IgnoredAny>(text).is_ok() { Err(Reason::PageUnported) } else { Ok(J::Null) }
}

/// No object has a key twice, of which Python keeps the last, and no number is longer than a reply can hold.
fn plain(value: &J) -> bool {
    match value {
        J::Big(_) => false,
        J::Arr(items) => items.iter().all(plain),
        J::Obj(entries) => {
            let mut keys = HashSet::new();
            entries.iter().all(|(key, value)| keys.insert(key) && plain(value))
        }
        _ => true,
    }
}

/// `bool(value)`.
pub fn truthy(value: &J) -> bool {
    match value {
        J::Null => false,
        J::Bool(value) => *value,
        J::Int(value) => *value != 0,
        J::Float(value) => *value != 0.0,
        J::Str(text) => !text.is_empty(),
        J::Arr(items) => !items.is_empty(),
        J::Obj(entries) => !entries.is_empty(),
        J::Big(_) => true,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A column that Python reads is never taken for a broken one: its row would vanish from the reply.
    #[test]
    fn a_broken_column_gives_nothing_and_an_odd_one_refuses() {
        for broken in ["{", "[1,]", "{\"a\":1}x", "'a'", "\u{feff}{}", "{\"a\" 1}", "nul"] {
            assert_eq!(json(broken), Ok(J::Null), "{broken}");
        }
        let long = "9".repeat(30);
        let deep = format!("{}{}", "[".repeat(300), "]".repeat(300));
        for odd in ["{ }", "[NaN]", "[-Infinity]", "[1e999]", "[1.50]", "{\"a\":1,\"a\":2}", "[\"\\u0041\"]", &long, &deep] {
            assert_eq!(json(odd), Err(Reason::PageUnported), "{odd}");
        }
        let kept = J::Obj(vec![("b".to_owned(), J::Int(1)), ("a".to_owned(), J::Arr(vec![J::Float(1.5), J::Null]))]);
        assert_eq!(json("{\"b\":1,\"a\":[1.5,null]}"), Ok(kept));
        assert_eq!(json(""), Ok(J::Null));
    }

    #[test]
    fn the_health_keeps_its_order_and_only_its_codes() {
        let read = |text: &str| complete(text);
        let flags = |text: &str| read(&format!("{{\"evidence_complete\":{text},\"last_tick_at\":5.0}}")).unwrap();
        let named = |name: &str, flag: bool| (name.to_owned(), flag);
        assert_eq!(flags("{\"zinc\":true,\"a b\":true,\"\":1,\"ash\":0,\"b\\n\":\"x\"}"), [named("zinc", true), named("ash", false), named("b\n", true)]);
        assert_eq!(flags("[1]"), []);
        for none in ["", "{", "[]", "{}", "{\"last_tick_at\":null}", "{\"last_tick_at\":true}", "{\"last_tick_at\":\"5\"}"] {
            assert_eq!(read(none), Err(Reason::IndexMissing), "{none}");
        }
    }
}
