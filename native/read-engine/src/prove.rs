//! `evermatter-read prove-operands FILE`: proof that this binary's operand functions are Python's.
//!
//! Python wrote each expression index of a store with its own functions. `PRAGMA integrity_check` on such a
//! table computes every key again, here through the engine's functions, and names each row whose index entry
//! differs. A file may also hold Python's own answers in a table `operand_answers`. Those are compared by type
//! and by bit, which index order cannot do for `1` and `1.0`, and they include the calls that Python refuses.
//!
//! Run it on a copy of a store file, never on a file that a worker has open.

use std::path::Path;

use rusqlite::types::Value;
use rusqlite::{params_from_iter, Connection, OpenFlags, Result};

use crate::fold::Unicode;
use crate::operand;

#[derive(Default)]
struct Proof {
    tables: usize,
    indexes: usize,
    rows: i64,
    answers: usize,
    refusals: usize,
    differences: Vec<String>,
}

/// Print the counts, and report whether nothing differs.
pub fn run(file: &Path) -> std::result::Result<bool, String> {
    let proof = prove(file).map_err(|error| error.to_string())?;
    println!(
        "tables {}, indexes {}, rows {}, integrity and answer differences {}, answers {} of which refusals {}",
        proof.tables,
        proof.indexes,
        proof.rows,
        proof.differences.len(),
        proof.answers,
        proof.refusals
    );
    for difference in proof.differences.iter().take(20) {
        println!("  {difference}");
    }
    Ok(proof.differences.is_empty())
}

fn prove(file: &Path) -> Result<Proof> {
    let connection = Connection::open_with_flags(file, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let mut proof = Proof::default();
    indexes(&connection, &mut proof)?;
    let answered: bool = connection.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name = 'operand_answers')",
        [],
        |row| row.get(0),
    )?;
    if answered {
        answers(&connection, &mut proof)?;
    }
    Ok(proof)
}

/// Check every table that has an index over one of the functions, a folded one by its recorded version.
fn indexes(connection: &Connection, proof: &mut Proof) -> Result<()> {
    let tables: Vec<(String, u32, bool)> = connection
        .prepare(
            "SELECT tbl_name, count(*), max(instr(sql, ?1) > 0) FROM sqlite_schema \
             WHERE type = 'index' AND (instr(sql, ?1) > 0 OR instr(sql, ?2) > 0) GROUP BY tbl_name",
        )?
        .query_map([operand::TITLE_FOLD, operand::OPERAND], |row| {
            Ok((row.get(0)?, row.get(1)?, row.get(2)?))
        })?
        .collect::<Result<_>>()?;
    for (table, count, folded) in tables {
        let unicode: Option<String> = if folded {
            connection.query_row(
                "SELECT max(tree.atom) FROM query_projection_mappings plan, json_tree(plan.plan_json) tree \
                 WHERE tree.key = 'unicode' AND tree.path LIKE '$.indexes[%].keys[%]' \
                 AND ? LIKE '%' || replace(plan.collection_id, '-', '') || '~_' || plan.generation ESCAPE '~'",
                [&table],
                |row| row.get(0),
            )?
        } else {
            None
        };
        operand::register(connection, unicode.as_deref().and_then(Unicode::named))?;
        proof.tables += 1;
        proof.indexes += count as usize;
        let quoted = format!("\"{}\"", table.replace('"', "\"\""));
        proof.rows +=
            connection.query_row(&format!("SELECT count(*) FROM {quoted}"), [], |row| {
                row.get::<_, i64>(0)
            })?;
        let mut check = connection.prepare(&format!("PRAGMA integrity_check({quoted})"))?;
        let mut messages = check.query([])?;
        while let Some(row) = messages.next()? {
            let message: String = row.get(0)?;
            if message != "ok" {
                proof.differences.push(message);
            }
        }
    }
    Ok(())
}

/// Compare each answer that Python left. Its row holds the ten arguments from `codec` on, whether Python
/// refused and what it returned. A row with a `unicode` version is an answer of the title fold.
fn answers(connection: &Connection, proof: &mut Proof) -> Result<()> {
    let versions: Vec<Option<String>> = connection
        .prepare("SELECT DISTINCT unicode FROM operand_answers")?
        .query_map([], |row| row.get(0))?
        .collect::<Result<_>>()?;
    for version in versions {
        let function = if version.is_some() {
            operand::TITLE_FOLD
        } else {
            operand::OPERAND
        };
        operand::register(connection, version.as_deref().and_then(Unicode::named))?;
        let mut call = connection.prepare(&format!("SELECT {function}(?,?,?,?,?,?,?,?,?,?)"))?;
        let mut rows = connection.prepare("SELECT * FROM operand_answers WHERE unicode IS ?")?;
        let mut rows = rows.query([&version])?;
        while let Some(row) = rows.next()? {
            let first = row.as_ref().column_index("codec")?;
            let arguments = (first..first + 10)
                .map(|at| row.get(at))
                .collect::<Result<Vec<Value>>>()?;
            let found: Result<Value> =
                call.query_row(params_from_iter(arguments), |row| row.get(0));
            let refused: bool = row.get("refused")?;
            let expected: Value = row.get("answer")?;
            let same = match &found {
                Err(_) => refused,
                Ok(found) => !refused && identical(found, &expected),
            };
            proof.answers += 1;
            proof.refusals += usize::from(refused);
            if !same {
                proof.differences.push(format!(
                    "answer {}: {found:?}, Python {}",
                    row.get::<_, i64>("id")?,
                    if refused {
                        "refuses".to_owned()
                    } else {
                        format!("{expected:?}")
                    }
                ));
            }
        }
    }
    Ok(())
}

fn identical(left: &Value, right: &Value) -> bool {
    match (left, right) {
        (Value::Real(left), Value::Real(right)) => left.to_bits() == right.to_bits(),
        _ => left == right,
    }
}
