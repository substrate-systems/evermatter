//! The two text lanes over the store's own index: BM25 over stems and the literal scan over trigrams
//! (`lexstore.search_bm25`, `lexstore.search_keyword`). Both rank pages, as the worker does.

use std::collections::{HashMap, HashSet};

use rusqlite::{params_from_iter, types::Value, Connection, OptionalExtension};

use crate::protocol::Reason;
use crate::read::Reader;
use crate::store::{Control, IN_TIME};

use super::{filters::Eligible, long_rank};
use super::query::Query;

/// The shortest needle that a trigram index can match.
const TRIGRAM: usize = 3;
/// `find_candidates`: rows read per page of the literal lane.
pub const ROWS_PER_PAGE: usize = 3;
/// The most comparisons that `bm25` may make between two looks at the clock. A question of a hundred words stays far below
/// it, on a page of any length that people write.
const MOST_STEPS: u64 = 100_000_000;
/// What it takes to step to the next page of a word, in such comparisons.
const ROW_STEPS: u64 = 16;

pub(super) fn quoted(term: &str) -> String {
    format!("\"{}\"", term.replace('"', "\"\""))
}

/// Refuses a question by which SQLite would rank past the deadline, for nothing stops it within these two steps. On each
/// page it compares every place of a word of the question with all words of the question (`fts5CacheInstArray`), a
/// repeated word once more each time. Before the first page it goes through all the pages of each word
/// (`fts5Bm25GetData`). Only what could pass the bound is counted, so an ordinary question costs next to nothing here.
fn rankable(conn: &Connection, control: &Control, query: &Query) -> Result<(), Reason> {
    let fail = |_error: rusqlite::Error| control.refusal(Reason::StoreError);
    let within = |steps: u64| if steps > MOST_STEPS { Err(Reason::QuestionTooLong) } else { Ok(()) };
    let mut asked: HashMap<&str, u64> = HashMap::new();
    for stem in &query.stems {
        *asked.entry(stem).or_default() += 1;
    }
    let words = query.stems.len() as u64;
    // A page of fewer words is within the bound, even if each of them is the one that the question repeats most.
    let least = MOST_STEPS / (words * asked.values().max().copied().unwrap_or(1)) + 1;
    let bytes = (u64::BITS - least.leading_zeros()).div_ceil(7);
    // The index keeps the number of words of each page, seven bits in a byte.
    let sizes = format!(
        "SELECT s.id, s.sz FROM fts_docsize s CROSS JOIN pages p ON p.rowid = s.id WHERE length(s.sz) >= ? AND p.{} = 1",
        query.scope()
    );
    let mut sizes = conn.prepare_cached(&sizes).map_err(fail)?;
    let mut text = conn.prepare_cached("SELECT stemmed FROM fts WHERE rowid = ?").map_err(fail)?;
    let mut rows = sizes.query([bytes]).map_err(fail)?;
    while let Some(row) = rows.next().map_err(fail)? {
        control.stop_reason().map_or(Ok(()), Err)?;
        let size: Vec<u8> = row.get(1).map_err(fail)?;
        if size.iter().fold(0, |size, byte| (size << 7) | u64::from(byte & 0x7f)) < least {
            continue;
        }
        let page: i64 = row.get(0).map_err(fail)?;
        let stemmed: String = text.query_row([page], |row| row.get(0)).map_err(fail)?;
        within(stemmed.split(' ').filter_map(|stem| asked.get(stem)).sum::<u64>() * words)?;
    }
    let count = |sql: &str, term: &[String]| -> Result<u64, Reason> {
        let mut statement = conn.prepare_cached(sql).map_err(fail)?;
        let rows: i64 = statement.query_row(params_from_iter(term), |row| row.get(0)).map_err(fail)?;
        Ok(rows.unsigned_abs())
    };
    if within(count("SELECT count(*) FROM fts_docsize", &[])? * words * ROW_STEPS).is_err() {
        let mut read = 0;
        for (stem, times) in &asked {
            read += times * count("SELECT count(*) FROM fts WHERE fts MATCH ?", &[quoted(stem)])?;
            within(read * ROW_STEPS)?;
        }
    }
    Ok(())
}

/// Pages in the order `-bm25(fts)`, then path, at most `depth`, and only the eligible ones when a filter names them.
pub fn bm25(reader: &Reader, query: &Query, depth: usize, eligible: Option<&Eligible>) -> Result<Vec<String>, Reason> {
    if query.stems.is_empty() {
        return Ok(Vec::new());
    }
    // A long question can go directly to posting-wise ranking. The combined MATCH
    // remains cheaper for short questions whose phrases fit SQLite's uninterrupted steps.
    if query.stems.len() <= 128 {
        match rankable(reader.conn, reader.control, query) {
            Ok(()) => return ranked(reader.conn, query, depth, eligible).map_err(reader.fail(Reason::StoreError)),
            Err(Reason::QuestionTooLong) => {}
            Err(reason) => return Err(reason),
        }
    }
    let (sql, values) = ranking_query(query, eligible, String::new());
    long_rank::ranked(reader.conn, reader.control, &query.stems, &sql, values, depth)
}

fn ranking_query(query: &Query, eligible: Option<&Eligible>, terms: String) -> (String, Vec<Value>) {
    let mut sql = format!(
        "SELECT fts.rowid, bm25(fts) FROM fts WHERE fts MATCH ? \
         AND +fts.rowid NOT IN (SELECT rowid FROM pages WHERE {} < 1) AND {IN_TIME}(fts.rowid)",
        query.scope()
    );
    let mut values = vec![Value::Text(terms)];
    if let Some(eligible) = eligible {
        // The plus keeps this test out of the text index, which would run the match again for each row.
        sql.push_str(" AND +fts.rowid IN (SELECT value FROM json_each(?))");
        values.push(Value::Text(eligible.rows.clone()));
    }
    (sql, values)
}

fn ranked(conn: &Connection, query: &Query, depth: usize, eligible: Option<&Eligible>) -> rusqlite::Result<Vec<String>> {
    let terms: Vec<String> = query.stems.iter().map(|stem| quoted(stem)).collect();
    let (mut sql, values) = ranking_query(query, eligible, terms.join(" OR "));
    sql.push_str(" ORDER BY bm25(fts)");
    let mut page = conn.prepare_cached("SELECT path FROM pages WHERE rowid = ?")?;
    let best = best_first(conn, &sql, values, depth, |at| page.query_row([at], |row| row.get(0)).optional())?;
    Ok(best.into_iter().map(|(path, _)| path).collect())
}

/// The first `most` pages by score, and pages with one score by path. `sql` gives the rows of the text index with their
/// `bm25`, the best first, and `page` the path of a row, or None for one that does not count.
///
/// The rows of `pages` are wide. Reading one for each hit takes seconds when they are not in memory, so the text index
/// ranks alone, and `page` is asked for the best rows only.
pub fn best_first(
    conn: &Connection,
    sql: &str,
    values: Vec<Value>,
    most: usize,
    mut page: impl FnMut(i64) -> rusqlite::Result<Option<String>>,
) -> rusqlite::Result<Vec<(String, f64)>> {
    let mut statement = conn.prepare_cached(sql)?;
    let mut rows = statement.query(params_from_iter(values))?;
    let (mut best, mut alike, mut last) = (Vec::new(), Vec::new(), None);
    let mut put = |alike: &mut Vec<String>, score: Option<f64>| {
        alike.sort_unstable();
        best.extend(alike.drain(..).zip(score.into_iter().cycle()));
        best.len() >= most
    };
    while let Some(row) = rows.next()? {
        let (at, score): (i64, f64) = (row.get(0)?, row.get(1)?);
        if last != Some(score) {
            if put(&mut alike, last) {
                break;
            }
            last = Some(score);
        }
        alike.extend(page(at)?);
    }
    put(&mut alike, last);
    best.truncate(most);
    Ok(best)
}

/// The first `rows` pages that hold every needle in their title or body, the newest first.
pub fn keyword(reader: &Reader, query: &Query, rows: usize, eligible: Option<&Eligible>) -> Result<Vec<String>, Reason> {
    let mut seen = HashSet::new();
    let needles: Vec<_> = query.needles.iter().filter(|needle| seen.insert(*needle)).collect();
    // The trigrams only restrict the candidates. A bounded expression is enough, since
    // every needle is tested as a literal even when SQLite cannot compile them all into MATCH.
    const INLINE: usize = 16;
    let long: Vec<String> = needles.iter().filter(|needle| needle.chars().count() >= TRIGRAM)
        .take(INLINE).map(|needle| quoted(needle)).collect();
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
    if needles.len() > INLINE {
        sql.push_str(" AND NOT EXISTS (SELECT 1 FROM json_each(?) n \
                     WHERE instr(tri.title_lower, n.value) = 0 AND instr(tri.body_lower, n.value) = 0)");
        values.push(Value::Text(serde_json::to_string(&needles).expect("a list of strings")));
    } else {
        for needle in needles {
            sql.push_str(" AND (instr(tri.title_lower, ?) > 0 OR instr(tri.body_lower, ?) > 0)");
            values.extend([Value::Text(needle.clone()), Value::Text(needle.clone())]);
        }
    }
    sql.push_str(" ORDER BY p.updated DESC, p.path DESC LIMIT ?");
    values.push(Value::Integer(rows as i64));
    let fail = reader.fail(Reason::StoreError);
    let mut statement = reader.conn.prepare_cached(&sql).map_err(&fail)?;
    let mut rows = statement.query(params_from_iter(values)).map_err(&fail)?;
    let mut found = Vec::new();
    while let Some(row) = rows.next().map_err(&fail)? {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        found.push(row.get(0).map_err(&fail)?);
    }
    Ok(found)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::store::{add_clock, during};

    /// An index of pages with these texts, and whether a search of the managed folder reads each.
    fn index<'a>(pages: impl IntoIterator<Item = (&'a str, bool)>) -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE pages(path TEXT PRIMARY KEY, in_kb INTEGER NOT NULL);
             CREATE VIRTUAL TABLE fts USING fts5(stemmed);
             BEGIN;",
        )
        .unwrap();
        for (at, (text, in_kb)) in pages.into_iter().enumerate() {
            conn.execute("INSERT INTO pages(path, in_kb) VALUES (?, ?)", (format!("{at:04}.md"), in_kb)).unwrap();
            conn.execute("INSERT INTO fts(rowid, stemmed) VALUES (?, ?)", (conn.last_insert_rowid(), text)).unwrap();
        }
        conn.execute_batch("COMMIT").unwrap();
        conn
    }

    fn asked(text: &str) -> Query {
        Query::parse(text, 5, 0).unwrap()
    }

    fn check(conn: &Connection, text: &str) -> Result<(), Reason> {
        rankable(conn, &Control::after(1_000), &asked(text))
    }

    /// Someone searches for a pasted text and one page is long. SQLite ranks that page in one step, so the engine would hold
    /// the store long after nobody waits any more. A bound that is too low sends ordinary questions to Python.
    #[test]
    fn only_a_question_that_takes_a_page_too_long_is_refused() {
        let ordinary = "Which notes say what the harbor keeper wrote about the tide and the kelp on the morning when the \
                        storm took the old crane from the harbor wall, who repaired the crane after the tide went out, what \
                        did the repair of the wall and the crane cost the harbor, and where is the list of the people who \
                        helped with it?";
        assert_eq!(asked(ordinary).stems.len(), 62);
        // A page that is made of the question's own words, most of them repeated in it.
        let own = format!("{} ", asked(ordinary).stems.join(" ")).repeat(2_000);
        let long = format!("{} ", asked("harbor tide kelp").stems.join(" ")).repeat(16_000);
        let pasted = "harbor tide ".repeat(200);
        let conn = index([(own.trim(), true), (long.trim(), true)]);
        assert_eq!(check(&conn, ordinary), Ok(()));
        assert_eq!(check(&conn, &pasted), Err(Reason::QuestionTooLong));
        // What the search leaves out is not ranked.
        assert_eq!(check(&index([(long.trim(), false)]), &pasted), Ok(()));
        assert_eq!(check(&index([(&long[..6_000], true)]), &pasted), Ok(()));
        assert_eq!(rankable(&conn, &Control::after(0), &asked(&pasted)), Err(Reason::Deadline));
    }

    /// SQLite reads all the pages of each word of a question before it ranks the first one, a repeated word anew each time.
    #[test]
    fn only_a_question_whose_words_stand_on_too_many_pages_is_refused() {
        let tide = asked("tide").stems.remove(0);
        // Exercise the combined-MATCH cost guard independently of the worker's literal SQL limit.
        let mut question = asked("tide");
        question.stems = vec![tide.clone(); 9_999];
        let pages = |tides: usize| index((0..710).map(|at| (if at < tides { tide.as_str() } else { "kelp" }, true)));
        let check = |count| rankable(&pages(count), &Control::after(1_000), &question);
        assert_eq!(check(710), Err(Reason::QuestionTooLong));
        assert_eq!(check(10), Ok(()));
    }

    /// Pages with one score come in no order from the text index, and a page outside the scope or without a row there would
    /// take the place of one that the caller may see.
    #[test]
    fn the_best_pages_come_by_score_and_then_by_path() {
        let tide = asked("tide").stems.remove(0);
        let (often, once) = (format!("{tide} {tide} {tide} kelp"), format!("{tide} kelp kelp kelp"));
        let conn = index([(&*once, true), (&*often, false), (&*once, true), (&*often, true), (&*once, true), (&*often, true)]);
        add_clock(&conn).unwrap();
        // The last page of the index comes first by name.
        let changes = "UPDATE pages SET path = '0.md' WHERE path = '0004.md'; DELETE FROM pages WHERE path = '0005.md'";
        conn.execute_batch(changes).unwrap();
        let best = |depth| during(Control::after(1_000), || ranked(&conn, &asked("tide"), depth, None).unwrap());
        assert_eq!(best(9), ["0003.md", "0.md", "0000.md", "0002.md"]);
        assert_eq!(best(2), ["0003.md", "0.md"]);
        assert_eq!(best(0), [""; 0]);
    }

    /// Reading the row of each hit takes seconds in a large vault whose rows are not in memory.
    #[test]
    fn only_the_best_rows_are_read() {
        let texts: Vec<String> = (1..=50).map(|kelp| format!("tide{}", " kelp".repeat(kelp))).collect();
        let conn = index(texts.iter().map(|text| (text.as_str(), true)));
        let sql = "SELECT rowid, bm25(fts) FROM fts WHERE fts MATCH ? ORDER BY bm25(fts)";
        let mut read = Vec::new();
        let best = best_first(&conn, sql, vec![Value::Text("tide".to_owned())], 2, |at| {
            read.push(at);
            Ok((at != 1).then(|| at.to_string()))
        });
        assert_eq!(best.unwrap().into_iter().map(|(path, _)| path).collect::<Vec<_>>(), ["2", "3"]);
        assert_eq!(read, [1, 2, 3]);
    }

    /// SQLite looks at the clock after many steps, and ranking a whole page is one, so many long pages pass between two looks.
    #[test]
    fn the_ranking_looks_at_the_clock_for_each_page() {
        let tide = asked("tide").stems.remove(0);
        let conn = index([(tide.as_str(), true); 3]);
        add_clock(&conn).unwrap();
        let ranked = |looks| during(Control::after(looks), || ranked(&conn, &asked("tide"), 5, None).ok());
        assert_eq!(ranked(60).map(|pages| pages.len()), Some(3));
        assert_eq!(ranked(2), None);
    }
}
