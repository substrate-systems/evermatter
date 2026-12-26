//! The cell's exact chunk scan (`EmbeddingIndex._disk_score`). SQLite lends one vector at a time.
//! Only the scores and names of one block and the current winners survive a step of the cursor.

use std::sync::Arc;

use rusqlite::Connection;

use crate::protocol::Reason;
use crate::resident::matrix::{self, Row, Token};
use crate::store::Control;

use super::ties::NEAR;

pub fn nearest(
    conn: &Connection,
    query: &[f32],
    block_rows: usize,
    most: usize,
    control: &Control,
    mut admitted: impl FnMut(&str) -> Result<bool, Reason>,
) -> Result<Vec<Row>, Reason> {
    let fail = |_| control.refusal(Reason::StoreError);
    if Token::read(conn).map_err(fail)?.generation() <= 0 {
        return Err(Reason::VectorsBehind);
    }
    let mut statement = conn
        .prepare_cached(
            "SELECT file_path, chunk_idx, CASE WHEN length(vector) = ?1 THEN vector END FROM chunks ORDER BY rowid",
        )
        .map_err(fail)?;
    let mut cursor = statement.query([std::mem::size_of_val(query) as i64]).map_err(fail)?;
    let best = |one: &Row, other: &Row| {
        other.score.total_cmp(&one.score).then_with(|| (&one.path, one.chunk).cmp(&(&other.path, other.chunk)))
    };
    let mut winners: Vec<Row> = Vec::new();
    let mut block = Vec::new();
    let mut any = false;
    let mut cutoff = None;
    loop {
        if let Some(reason) = control.stop_reason() {
            return Err(reason);
        }
        let mut read = 0;
        while read < block_rows {
            let Some(row) = cursor.next().map_err(fail)? else { break };
            let bytes = row.get_ref(2).map_err(fail)?.as_blob().map_err(|_| Reason::VectorLane)?;
            let chunk: i64 = row.get(1).map_err(fail)?;
            if chunk < 0 {
                return Err(Reason::VectorLane);
            }
            let score = matrix::checked_product(bytes, query)?;
            if cutoff.is_none_or(|last| score >= last) {
                block.push(Row {
                    path: Arc::from(row.get::<_, String>(0).map_err(fail)?),
                    chunk,
                    score,
                });
            }
            read += 1;
        }
        if read == 0 {
            break;
        }
        any = true;
        block.sort_unstable_by(best);
        // As in the worker, apply the page cut before truncating. Look up only rows that can still win.
        let mut taken = 0;
        for row in block.drain(..) {
            if admitted(&row.path)? {
                winners.push(row);
                taken += 1;
                if taken > most {
                    break;
                }
            }
        }
        // A broad filter can ask for as many rows as the vault holds. Even with single-row blocks, avoid
        // sorting that entire prefix again for every new contender.
        if winners.len() > most && (cutoff.is_none() || winners.len() / 2 > most) {
            winners.sort_unstable_by(best);
            winners.truncate(most + 1);
            cutoff = Some(winners[most].score);
        }
    }
    if !any {
        return Err(Reason::VectorsBehind);
    }
    winners.sort_unstable_by(best);
    // A row outside the retained prefix may tie the last winner. Python's partition can choose either.
    if winners.len() > most && (most == 0 || winners[most - 1].score - winners[most].score <= NEAR) {
        return Err(Reason::VectorLane);
    }
    winners.truncate(most);
    Ok(winners)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, Instant};

    fn sample() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE meta(key, value);
             INSERT INTO meta VALUES('generation', 1);
             CREATE TABLE chunks(file_path, chunk_idx, vector);",
        )
        .unwrap();
        for (page, x) in [("hidden", 1.0_f32), ("a", 0.1), ("b", 0.7), ("c", 0.6), ("d", 0.8), ("e", 0.5)] {
            let bytes = [x.to_le_bytes(), (1.0 - x * x).sqrt().to_le_bytes()].concat();
            conn.execute("INSERT INTO chunks VALUES(?, 0, ?)", (page, bytes)).unwrap();
        }
        conn
    }

    fn two(conn: &Connection, rows: usize) -> Result<Vec<Row>, Reason> {
        let control = Control::until(Instant::now() + Duration::from_secs(5));
        nearest(conn, &[1., 0.], rows, 2, &control, |path| Ok(path != "hidden"))
    }

    #[test]
    fn only_admitted_rows_compete_across_blocks() {
        let conn = sample();
        for size in 1..=7 {
            let hits = two(&conn, size).unwrap();
            assert_eq!(hits.iter().map(|r| r.path.as_ref()).collect::<Vec<_>>(), ["d", "b"]);
        }
    }

    #[test]
    fn bad_last_row_cannot_leave_a_plausible_prefix() {
        let conn = sample();
        for bad in [vec![0; 7], vec![0; 8], vec![255; 8], vec![0; 9]] {
            conn.execute("UPDATE chunks SET vector = ? WHERE file_path = 'e'", [bad]).unwrap();
            assert!(matches!(two(&conn, 2), Err(Reason::VectorLane)));
        }
    }

    #[test]
    fn a_tie_across_the_cut_or_an_unpublished_scan_goes_back() {
        let conn = sample();
        conn.execute(
            "UPDATE chunks SET vector = (SELECT vector FROM chunks WHERE file_path = 'b') WHERE file_path = 'e'",
            [],
        )
        .unwrap();
        assert!(matches!(two(&conn, 1), Err(Reason::VectorLane)));
        conn.execute("DELETE FROM meta", []).unwrap();
        assert!(matches!(two(&conn, 1), Err(Reason::VectorsBehind)));
    }
}
