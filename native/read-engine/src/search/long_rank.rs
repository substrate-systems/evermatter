//! FTS5 computes a contribution for each phrase independently, but finding the
//! instances of a many-phrase MATCH can compare every position with every phrase.
//! Single-phrase MATCHes keep SQLite's tokenisation, IDF and length adjustment.
//! Replaying the contributions in question order also keeps its floating-point
//! additions, including repeated phrases and the ties they can create.

use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap};

use rusqlite::{params_from_iter, types::Value, Connection, OptionalExtension};

use crate::protocol::Reason;
use crate::store::Control;

use super::lexical::quoted;

pub fn ranked(
    conn: &Connection,
    control: &Control,
    stems: &[String],
    sql: &str,
    values: Vec<Value>,
    depth: usize,
) -> Result<Vec<String>, Reason> {
    if depth == 0 {
        return Ok(Vec::new());
    }
    let fail = |_| control.refusal(Reason::StoreError);
    let mut scores: Vec<_> = contributions(conn, control, stems, sql, values)?.into_iter().collect();
    let cutoff = if scores.len() > depth {
        let (_, (_, score), _) = scores.select_nth_unstable_by(depth - 1, |a, b| b.1.total_cmp(&a.1));
        *score
    } else {
        0.0
    };
    let mut path = conn.prepare_cached("SELECT path FROM pages WHERE rowid = ?").map_err(fail)?;
    let mut best = BinaryHeap::new();
    for (rowid, score) in scores {
        control.stop_reason().map_or(Ok(()), Err)?;
        if score < cutoff {
            continue;
        }
        let Some(path) = path.query_row([rowid], |row| row.get::<_, String>(0)).optional().map_err(fail)? else {
            // A missing catalogue row must not displace a reply row at the cutoff.
            return Err(Reason::CatalogueBehind);
        };
        // Contributions are nonnegative, so the ordered bits keep the numerical order.
        best.push((Reverse(score.to_bits()), path));
        if best.len() > depth {
            best.pop();
        }
    }
    Ok(best.into_sorted_vec().into_iter().map(|(_, path)| path).collect())
}

fn contributions(
    conn: &Connection,
    control: &Control,
    stems: &[String],
    sql: &str,
    mut values: Vec<Value>,
) -> Result<HashMap<i64, f64>, Reason> {
    let fail = |_| control.refusal(Reason::StoreError);
    let mut statement = conn.prepare_cached(sql).map_err(fail)?;
    let mut remaining = HashMap::new();
    for stem in stems {
        *remaining.entry(stem).or_insert(0usize) += 1;
    }
    let mut repeated: HashMap<&String, Vec<(i64, f64)>> = HashMap::new();
    let mut scores = HashMap::<i64, f64>::new();
    for stem in stems {
        control.stop_reason().map_or(Ok(()), Err)?;
        let remaining = remaining.get_mut(stem).expect("counted before ranking");
        *remaining -= 1;
        if let Some(hits) = repeated.get(stem) {
            for &(rowid, score) in hits {
                // Check the clock even while replaying hits without a SQLite cursor.
                if control.late() {
                    return Err(Reason::Deadline);
                }
                *scores.get_mut(&rowid).expect("scored on the first occurrence") += score;
            }
            if *remaining == 0 {
                repeated.remove(stem);
            }
            continue;
        }
        values[0] = Value::Text(quoted(stem));
        let mut rows = statement.query(params_from_iter(&values)).map_err(fail)?;
        let mut hits = Vec::new();
        while let Some(row) = rows.next().map_err(fail)? {
            control.stop_reason().map_or(Ok(()), Err)?;
            let (rowid, score): (i64, f64) = (row.get(0).map_err(fail)?, row.get(1).map_err(fail)?);
            *scores.entry(rowid).or_default() += -score;
            if *remaining != 0 {
                hits.push((rowid, -score));
            }
        }
        if *remaining != 0 {
            repeated.insert(stem, hits);
        }
    }

    Ok(scores)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::search::words;

    const SQL: &str = "SELECT rowid, bm25(fts) FROM fts WHERE fts MATCH ?";

    #[test]
    fn contributions_equal_sqlite_including_repeated_phrases_and_rounding() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE VIRTUAL TABLE fts USING fts5(body);
             INSERT INTO fts VALUES ('velk velk velk silm'), ('silm morlen'),
                                    ('velk'), ('velk silm silm morlen'), ('morlen');",
        ).unwrap();
        let stems: Vec<String> = words::question_units(&"velk silm velk morlen absent ".repeat(80), true)
            .unwrap().into_iter().flat_map(|unit| unit.stems).collect();
        let match_all = stems.iter().map(|stem| quoted(stem)).collect::<Vec<_>>().join(" OR ");
        let mut stmt = conn.prepare(SQL).unwrap();
        let oracle: HashMap<i64, f64> = stmt.query_map([match_all], |row| {
            Ok((row.get(0)?, -row.get::<_, f64>(1)?))
        }).unwrap().collect::<rusqlite::Result<_>>().unwrap();
        let values = || vec![Value::Null];
        let ours = contributions(&conn, &Control::after(10_000), &stems, SQL, values()).unwrap();
        assert_eq!(ours, oracle);
        for looks in [0, 3, 10, 21] {
            assert_eq!(contributions(&conn, &Control::after(looks), &stems, SQL, values()), Err(Reason::Deadline));
        }
    }
}
