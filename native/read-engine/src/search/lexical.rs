//! The two text lanes over the store's own index: BM25 over stems and the literal scan over trigrams
//! (`lexstore.search_bm25`, `lexstore.search_keyword`). Both rank pages, as the worker does.

use rusqlite::{params_from_iter, types::Value};

use crate::protocol::Reason;
use crate::read::Reader;

use super::filters::Eligible;
use super::query::Query;

/// The shortest needle that a trigram index can match.
const TRIGRAM: usize = 3;
/// `find_candidates`: rows read per page of the literal lane.
pub const ROWS_PER_PAGE: usize = 3;

fn quoted(term: &str) -> String {
    format!("\"{}\"", term.replace('"', "\"\""))
}

fn paths(reader: &Reader, sql: &str, values: Vec<Value>) -> Result<Vec<String>, Reason> {
    reader
        .conn
        .prepare_cached(sql)
        .and_then(|mut statement| {
            let rows = statement.query_map(params_from_iter(values), |row| row.get(0))?;
            rows.collect()
        })
        .map_err(reader.fail(Reason::StoreError))
}

/// Pages in the order `-bm25(fts)`, then path, at most `depth`, and only the eligible ones when a filter names them.
pub fn bm25(reader: &Reader, query: &Query, depth: usize, eligible: Option<&Eligible>) -> Result<Vec<String>, Reason> {
    if query.stems.is_empty() {
        return Ok(Vec::new());
    }
    let terms: Vec<String> = query.stems.iter().map(|stem| quoted(stem)).collect();
    let mut sql = format!(
        "SELECT p.path FROM fts CROSS JOIN pages p ON p.rowid = fts.rowid WHERE fts MATCH ? AND p.{} = 1",
        query.scope()
    );
    let mut values = vec![Value::Text(terms.join(" OR "))];
    if let Some(eligible) = eligible {
        // The plus keeps this test out of the text index, which would run the match again for each row.
        sql.push_str(" AND +fts.rowid IN (SELECT value FROM json_each(?))");
        values.push(Value::Text(eligible.rows.clone()));
    }
    sql.push_str(" ORDER BY bm25(fts), p.path LIMIT ?");
    values.push(Value::Integer(depth as i64));
    paths(reader, &sql, values)
}

/// The first `rows` pages that hold every needle in their title or body, the newest first.
pub fn keyword(reader: &Reader, query: &Query, rows: usize, eligible: Option<&Eligible>) -> Result<Vec<String>, Reason> {
    let long: Vec<String> =
        query.needles.iter().filter(|needle| needle.chars().count() >= TRIGRAM).map(|needle| quoted(needle)).collect();
    let mut sql = "SELECT p.path FROM tri CROSS JOIN pages p ON p.rowid = tri.rowid WHERE ".to_owned();
    let mut values = Vec::new();
    if !long.is_empty() {
        sql.push_str("tri MATCH ? AND ");
        values.push(Value::Text(long.join(" AND ")));
    }
    sql.push_str(&format!("p.{} = 1 AND p.is_nav = 0", query.scope()));
    if let Some(eligible) = eligible {
        sql.push_str(" AND +tri.rowid IN (SELECT value FROM json_each(?))");
        values.push(Value::Text(eligible.rows.clone()));
    }
    for needle in &query.needles {
        sql.push_str(" AND (instr(tri.title_lower, ?) > 0 OR instr(tri.body_lower, ?) > 0)");
        values.extend([Value::Text(needle.clone()), Value::Text(needle.clone())]);
    }
    sql.push_str(" ORDER BY p.updated DESC, p.path DESC LIMIT ?");
    values.push(Value::Integer(rows as i64));
    paths(reader, &sql, values)
}
