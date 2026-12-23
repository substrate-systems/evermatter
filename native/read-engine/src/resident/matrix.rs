//! The rows of a vector sidecar in memory, and the search over them.
//!
//! A row is kept at half precision, which halves what the largest table of the engine costs. The scan ranks by
//! those halves and returns every row that can still be among the best; the caller scores these from the sidecar's
//! own bytes (`exact`), so no rounded score leaves this module.
//!
//! Python ranks chunks by page, and a chunk names no unit, so a row's key is its page and its chunk number.

use std::collections::HashMap;
use std::ops::Range;
use std::sync::Arc;

use rusqlite::Connection;

use crate::protocol::Reason;
use crate::store::Control;

/// How far a half-precision score can lie from the exact one: 11 significant bits over two unit vectors, plus the
/// rounding of the sums.
pub const ROUNDING: f32 = 5.0e-4;
/// How far a stored row's squared length may lie from 1 before the bound above no longer holds.
const UNIT: f32 = 1.0e-3;
/// A commit that changed more pages than this is read by a new load, not by the request that finds it.
const FOLLOWED: usize = 256;
/// The scan divides over this many threads at most, so that a search leaves cores to the worker.
const THREADS: usize = 4;

/// The state of a sidecar (`sidecar_store.read_meta_token`): every change of its rows moves the generation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Token {
    epoch: i64,
    generation: i64,
    instance: i64,
}

impl Token {
    pub fn read(conn: &Connection) -> rusqlite::Result<Token> {
        let value = |key: &str| {
            conn.prepare_cached("SELECT CAST(value AS INTEGER) FROM meta WHERE key = ?")?
                .query_row([key], |row| row.get::<_, Option<i64>>(0))
                .or_else(|error| if error == rusqlite::Error::QueryReturnedNoRows { Ok(None) } else { Err(error) })
                .map(Option::unwrap_or_default)
        };
        Ok(Token { epoch: value("epoch")?, generation: value("generation")?, instance: value("instance")? })
    }

    pub fn generation(&self) -> i64 {
        self.generation
    }

    /// Whether `self` is a later state of the same sidecar.
    pub fn follows(&self, held: &Token) -> bool {
        self.epoch == held.epoch
            && self.instance == held.instance
            && held.generation > 0
            && self.generation > held.generation
    }
}

/// The rows of one page.
struct Block {
    chunks: Box<[i64]>,
    values: Box<[u16]>,
}

pub struct Matrix {
    pub token: Token,
    width: usize,
    pages: Vec<(Arc<str>, Arc<Block>)>,
    /// The number of rows before each page, and of all rows at the end.
    starts: Vec<usize>,
}

/// A row that can be among the best, with its page and chunk number.
#[derive(Clone, Debug, PartialEq)]
pub struct Row {
    pub path: Arc<str>,
    pub chunk: i64,
    pub score: f32,
}

impl Matrix {
    /// What a load holds, with room for the rows that a commit adds meanwhile.
    pub fn size(conn: &Connection, width: usize) -> rusqlite::Result<usize> {
        let rows: i64 = conn.query_row("SELECT count(*) FROM chunks", [], |row| row.get(0))?;
        Ok((rows + rows / 16 + 1024) as usize * (width * 2 + 8))
    }

    /// Read every row, in the order of the file. This takes seconds, so it runs on no request's thread.
    pub fn load(conn: &Connection, width: usize, most: usize, control: &Control) -> Result<Matrix, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        if !halves() || !width.is_multiple_of(LANES) {
            return Err(Reason::VectorLane);
        }
        let token = Token::read(conn).map_err(fail)?;
        // A generation of zero moves for no write, so nothing would show that these rows are old.
        if token.generation <= 0 {
            return Err(Reason::VectorLane);
        }
        let mut pages: HashMap<Arc<str>, Block> = HashMap::new();
        let (mut current, mut chunks, mut values) = (String::new(), Vec::new(), Vec::new());
        let mut held = 0;
        let mut statement = conn.prepare("SELECT file_path, chunk_idx, vector FROM chunks").map_err(fail)?;
        let mut rows = statement.query([]).map_err(fail)?;
        while let Some(row) = rows.next().map_err(fail)? {
            let path = row.get_ref(0).ok().and_then(|path| path.as_str().ok()).ok_or(Reason::StoreError)?;
            if path != current {
                keep(&mut pages, &current, &mut chunks, &mut values);
                path.clone_into(&mut current);
            }
            chunks.push(row.get(1).map_err(fail)?);
            let blob = row.get_ref(2).ok().and_then(|blob| blob.as_blob().ok()).ok_or(Reason::StoreError)?;
            halve(blob, width, &mut values)?;
            held += width * 2 + 8;
            if held > most {
                return Err(Reason::MemoryGrant);
            }
        }
        keep(&mut pages, &current, &mut chunks, &mut values);
        let mut pages: Vec<_> = pages.into_iter().map(|(path, block)| (path, Arc::new(block))).collect();
        pages.sort_by(|one, other| one.0.cmp(&other.0));
        Ok(Matrix::of(token, width, pages))
    }

    fn of(token: Token, width: usize, pages: Vec<(Arc<str>, Arc<Block>)>) -> Matrix {
        let mut starts = Vec::with_capacity(pages.len() + 1);
        let mut rows = 0;
        for (_, block) in &pages {
            starts.push(rows);
            rows += block.chunks.len();
        }
        starts.push(rows);
        Matrix { token, width, pages, starts }
    }

    /// Each page with the places of its rows, by its path.
    pub fn spans(&self) -> impl Iterator<Item = (&str, Range<usize>)> {
        self.pages.iter().zip(&self.starts).map(|((path, block), start)| (&**path, *start..start + block.chunks.len()))
    }

    /// The places of one page's rows, none for a page without rows.
    pub fn span(&self, path: &str) -> Range<usize> {
        match self.pages.binary_search_by(|(known, _)| (**known).cmp(path)) {
            Ok(at) => self.starts[at]..self.starts[at] + self.pages[at].1.chunks.len(),
            Err(_) => 0..0,
        }
    }

    pub fn width(&self) -> usize {
        self.width
    }

    pub fn rows(&self) -> usize {
        self.starts.last().copied().unwrap_or(0)
    }

    pub fn bytes(&self) -> usize {
        self.rows() * (self.width * 2 + 8)
    }

    /// The matrix at the sidecar's present state, from the pages that its log names since this one. None when the
    /// log does not say, or when it names too many.
    pub fn follow(&self, conn: &Connection, now: Token, control: &Control) -> Result<Option<Matrix>, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        if !now.follows(&self.token) {
            return Ok(None);
        }
        let mark = |key: &str| {
            conn.query_row("SELECT CAST(value AS INTEGER) FROM meta WHERE key = ?", [key], |row| row.get::<_, i64>(0))
        };
        let (Ok(from), Ok(upto)) = (mark("chunk_path_log_from"), mark("chunk_path_log_upto")) else {
            return Ok(None);
        };
        if from > self.token.generation || upto != now.generation {
            return Ok(None);
        }
        let changed: Vec<String> = conn
            .prepare_cached("SELECT file_path FROM chunk_path_log WHERE generation > ? LIMIT ?")
            .and_then(|mut statement| {
                statement
                    .query_map([self.token.generation, FOLLOWED as i64 + 1], |row| row.get(0))
                    .and_then(|rows| rows.collect())
            })
            .map_err(fail)?;
        if changed.len() > FOLLOWED {
            return Ok(None);
        }
        let mut pages = self.pages.clone();
        for path in changed {
            let (mut chunks, mut values) = (Vec::new(), Vec::new());
            let mut statement = conn
                .prepare_cached("SELECT chunk_idx, vector FROM chunks WHERE file_path = ? ORDER BY chunk_idx")
                .map_err(fail)?;
            let mut rows = statement.query([&path]).map_err(fail)?;
            while let Some(row) = rows.next().map_err(fail)? {
                chunks.push(row.get(0).map_err(fail)?);
                let blob = row.get_ref(1).ok().and_then(|blob| blob.as_blob().ok()).ok_or(Reason::StoreError)?;
                halve(blob, self.width, &mut values)?;
            }
            let block = Arc::new(Block { chunks: chunks.into(), values: values.into() });
            match pages.binary_search_by(|(held, _)| (**held).cmp(path.as_str())) {
                Ok(at) if block.chunks.is_empty() => drop(pages.remove(at)),
                Ok(at) => pages[at].1 = block,
                Err(_) if block.chunks.is_empty() => {}
                Err(at) => pages.insert(at, (Arc::from(path), block)),
            }
        }
        Ok(Some(Matrix::of(now, self.width, pages)))
    }

    /// Every row that can be among the best `most` rows of the pages that `admitted` lets through. Its scores are
    /// the rounded ones.
    pub fn nearest(
        &self,
        query: &[f32],
        most: usize,
        mut admitted: impl FnMut(&str) -> Result<bool, Reason>,
    ) -> Result<Vec<Row>, Reason> {
        if query.len() != self.width || most == 0 {
            return Ok(Vec::new());
        }
        let scores = self.scores(query);
        if scores.iter().any(|score| !score.is_finite()) {
            return Err(Reason::VectorLane);
        }
        let mut order: Vec<u32> = (0..scores.len() as u32).collect();
        let best = |one: &u32, other: &u32| scores[*other as usize].total_cmp(&scores[*one as usize]).then(one.cmp(other));
        let mut depth = most.saturating_mul(2).max(64);
        loop {
            if depth < order.len() {
                order.select_nth_unstable_by(depth, best);
            }
            let read = depth.min(order.len());
            order[..read].sort_unstable_by(best);
            let mut found: Vec<Row> = Vec::new();
            let mut whole = read == order.len();
            for at in &order[..read] {
                let score = scores[*at as usize];
                if found.len() >= most && score < found[most - 1].score - 2.0 * ROUNDING {
                    whole = true;
                    break;
                }
                let page = self.starts.partition_point(|start| *start <= *at as usize) - 1;
                let (path, block) = &self.pages[page];
                if admitted(path)? {
                    found.push(Row { path: path.clone(), chunk: block.chunks[*at as usize - self.starts[page]], score });
                }
            }
            if whole {
                return Ok(found);
            }
            depth *= 4;
        }
    }

    /// The places of a page's rows in `scores`.
    pub fn places(&self, path: &str) -> std::ops::Range<usize> {
        let page = self.pages.binary_search_by(|(known, _)| (**known).cmp(path));
        page.map_or(0..0, |page| self.starts[page]..self.starts[page + 1])
    }

    /// The row at this place of `scores`.
    pub fn row(&self, at: usize, score: f32) -> Row {
        let page = self.starts.partition_point(|start| *start <= at) - 1;
        let (path, block) = &self.pages[page];
        Row { path: path.clone(), chunk: block.chunks[at - self.starts[page]], score }
    }

    /// The rounded score of each row, in the order of the pages.
    pub fn scores(&self, query: &[f32]) -> Vec<f32> {
        let mut scores = vec![0.0f32; self.rows()];
        let threads = std::thread::available_parallelism().map_or(1, |count| count.get().min(THREADS));
        let share = self.rows().div_ceil(threads).max(1);
        std::thread::scope(|scope| {
            let mut rest = &mut scores[..];
            let mut from = 0;
            while from < self.pages.len() {
                let goal = self.starts[from] + share;
                let to = self.starts.partition_point(|start| *start < goal).clamp(from + 1, self.pages.len());
                let (part, after) = std::mem::take(&mut rest).split_at_mut(self.starts[to] - self.starts[from]);
                rest = after;
                let pages = &self.pages[from..to];
                let mut scan = move || {
                    let rows = pages.iter().flat_map(|(_, block)| block.values.chunks_exact(self.width));
                    for (score, row) in part.iter_mut().zip(rows) {
                        *score = dot(row, query);
                    }
                };
                // The last share needs no thread of its own.
                if to == self.pages.len() { scan() } else { drop(scope.spawn(scan)) }
                from = to;
            }
        });
        scores
    }
}

/// The rows of `nearest` that can decide the place of their page. Only its best one does when all of them fit, and a
/// filter that lets most pages through leaves more rows to read than any other step of a search.
pub fn decisive(mut near: Vec<Row>, most: usize) -> Vec<Row> {
    if near.len() <= most {
        let mut best: HashMap<Arc<str>, f32> = HashMap::new();
        near.retain(|row| row.score >= *best.entry(row.path.clone()).or_insert(row.score) - 2.0 * ROUNDING);
    }
    near
}

/// The scores of these rows from the sidecar's own bytes, best first; equal ones by page and chunk.
pub fn exact(conn: &Connection, query: &[f32], mut rows: Vec<Row>, control: &Control) -> Result<Vec<Row>, Reason> {
    // In the order of the file's index, which a disk reads far faster than the order of the scores.
    rows.sort_unstable_by(|one, other| (&one.path, one.chunk).cmp(&(&other.path, other.chunk)));
    let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
    let mut statement =
        conn.prepare_cached("SELECT vector FROM chunks WHERE file_path = ? AND chunk_idx = ?").map_err(fail)?;
    let mut scored = Vec::with_capacity(rows.len());
    for row in rows {
        let score = statement
            .query_row(rusqlite::params![&*row.path, row.chunk], |found| Ok(product(found.get_ref(0)?.as_blob()?, query)))
            .map_err(fail)?
            .ok_or(Reason::StoreError)?;
        scored.push(Row { score, ..row });
    }
    scored.sort_by(|one, other| {
        other.score.total_cmp(&one.score).then_with(|| (&one.path, one.chunk).cmp(&(&other.path, other.chunk)))
    });
    Ok(scored)
}

/// The dot product of a stored row and the query, summed at double width; None when their widths differ.
pub fn product(blob: &[u8], query: &[f32]) -> Option<f32> {
    let (values, rest) = blob.as_chunks::<4>();
    (values.len() == query.len() && rest.is_empty())
        .then(|| values.iter().zip(query).map(|(a, b)| f64::from(f32::from_le_bytes(*a)) * f64::from(*b)).sum::<f64>() as f32)
}

/// Add the rows read last to their page, which holds rows already when the file keeps them apart.
fn keep(pages: &mut HashMap<Arc<str>, Block>, path: &str, chunks: &mut Vec<i64>, values: &mut Vec<u16>) {
    if chunks.is_empty() {
        return;
    }
    if let Some(page) = pages.get_mut(path) {
        page.chunks = [&page.chunks, chunks.as_slice()].concat().into();
        page.values = [&page.values, values.as_slice()].concat().into();
    } else {
        pages.insert(Arc::from(path), Block { chunks: chunks.as_slice().into(), values: values.as_slice().into() });
    }
    chunks.clear();
    values.clear();
}

/// Values that one instruction converts.
const LANES: usize = 8;

/// Append a stored row at half precision. A row that is no unit vector breaks the bound that the scan relies on.
fn halve(blob: &[u8], width: usize, values: &mut Vec<u16>) -> Result<(), Reason> {
    let (row, rest) = blob.as_chunks::<4>();
    if row.len() != width || !rest.is_empty() {
        return Err(Reason::StoreError);
    }
    let square: f32 = row.iter().map(|value| f32::from_le_bytes(*value)).map(|value| value * value).sum();
    if square.is_nan() || (square - 1.0).abs() > UNIT {
        return Err(Reason::VectorLane);
    }
    let at = values.len();
    values.resize(at + width, 0);
    half::to(row, &mut values[at..]);
    Ok(())
}

/// Whether this processor converts half-precision values itself. Without it Python scans.
fn halves() -> bool {
    half::supported()
}

fn dot(row: &[u16], query: &[f32]) -> f32 {
    half::dot(row, query)
}

#[cfg(target_arch = "x86_64")]
mod half {
    use std::arch::x86_64::*;

    use super::LANES;

    pub fn supported() -> bool {
        is_x86_feature_detected!("avx2") && is_x86_feature_detected!("fma") && is_x86_feature_detected!("f16c")
    }

    pub fn to(row: &[[u8; 4]], out: &mut [u16]) {
        assert!(row.len() == out.len() && row.len().is_multiple_of(LANES));
        // SAFETY: `Matrix::load` refuses a processor without these instructions, and the lengths agree.
        unsafe { convert(row, out) }
    }

    pub fn dot(row: &[u16], query: &[f32]) -> f32 {
        assert!(row.len() == query.len() && row.len().is_multiple_of(LANES));
        // SAFETY: as above.
        unsafe { multiply(row, query) }
    }

    #[target_feature(enable = "avx,f16c")]
    unsafe fn convert(row: &[[u8; 4]], out: &mut [u16]) {
        for at in (0..row.len()).step_by(LANES) {
            let values = _mm256_loadu_ps(row.as_ptr().add(at).cast());
            let halves = _mm256_cvtps_ph::<_MM_FROUND_TO_NEAREST_INT>(values);
            _mm_storeu_si128(out.as_mut_ptr().add(at).cast(), halves);
        }
    }

    #[target_feature(enable = "avx2,fma,f16c")]
    unsafe fn multiply(row: &[u16], query: &[f32]) -> f32 {
        // Four sums at once keep the multiplier busy while each addition completes.
        let mut sums = [_mm256_setzero_ps(); 4];
        for at in (0..row.len()).step_by(LANES) {
            let values = _mm256_cvtph_ps(_mm_loadu_si128(row.as_ptr().add(at).cast()));
            let sum = &mut sums[at / LANES % 4];
            *sum = _mm256_fmadd_ps(values, _mm256_loadu_ps(query.as_ptr().add(at)), *sum);
        }
        let mut parts = [0.0f32; LANES];
        let whole = _mm256_add_ps(_mm256_add_ps(sums[0], sums[1]), _mm256_add_ps(sums[2], sums[3]));
        _mm256_storeu_ps(parts.as_mut_ptr(), whole);
        parts.iter().sum()
    }
}

#[cfg(not(target_arch = "x86_64"))]
mod half {
    pub fn supported() -> bool {
        false
    }

    pub fn to(_row: &[[u8; 4]], _out: &mut [u16]) {
        unreachable!("a load refuses first")
    }

    pub fn dot(_row: &[u16], _query: &[f32]) -> f32 {
        unreachable!("a load refuses first")
    }
}

#[cfg(test)]
mod tests {
    use std::collections::HashSet;
    use std::time::{Duration, Instant};

    use super::*;

    const WIDTH: usize = 32;

    /// Unit rows around one direction, closer to each other than half precision tells apart.
    fn vector(seed: u64) -> Vec<f32> {
        let mut state = seed.wrapping_mul(0x9e37_79b9_7f4a_7c15) | 1;
        let row: Vec<f32> = (0..WIDTH)
            .map(|at| {
                state ^= state << 13;
                state ^= state >> 7;
                state ^= state << 17;
                (at as f32 * 0.7).sin() + (state % 1000) as f32 * 2.0e-6
            })
            .collect();
        let norm = row.iter().map(|value| value * value).sum::<f32>().sqrt();
        row.iter().map(|value| value / norm).collect()
    }

    fn put(conn: &Connection, path: &str, chunk: i64, seed: u64) {
        let blob: Vec<u8> = vector(seed).iter().flat_map(|value| value.to_le_bytes()).collect();
        conn.execute("INSERT INTO chunks VALUES (?, ?, ?)", rusqlite::params![path, chunk, blob]).unwrap();
    }

    fn sidecar() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE chunks(file_path TEXT, chunk_idx INTEGER, vector BLOB);
             CREATE TABLE meta(key TEXT PRIMARY KEY, value);
             CREATE TABLE chunk_path_log(file_path TEXT, generation INTEGER);
             INSERT INTO meta VALUES ('generation', 7), ('instance', 3), ('chunk_path_log_from', 0),
                 ('chunk_path_log_upto', 7);",
        )
        .unwrap();
        for seed in 0..600 {
            put(&conn, &format!("page {}.md", seed % 90), seed as i64, seed);
        }
        conn
    }

    /// The best rows by the stored bytes alone.
    fn best(conn: &Connection, query: &[f32], most: usize, without: &str) -> Vec<Row> {
        let mut statement = conn.prepare("SELECT file_path, chunk_idx FROM chunks WHERE file_path <> ?").unwrap();
        let rows = statement
            .query_map([without], |row| {
                Ok(Row { path: Arc::from(row.get::<_, String>(0)?), chunk: row.get(1)?, score: 0.0 })
            })
            .unwrap()
            .map(Result::unwrap)
            .collect();
        let mut rows = exact(conn, query, rows, &control()).unwrap();
        rows.truncate(most);
        rows
    }

    fn control() -> Control {
        Control::until(Instant::now() + Duration::from_secs(20))
    }

    fn found(matrix: &Matrix, conn: &Connection, query: &[f32], most: usize, without: &str) -> Vec<Row> {
        let near = matrix.nearest(query, most, |path| Ok(path != without)).unwrap();
        let mut rows = exact(conn, query, near, &control()).unwrap();
        rows.truncate(most);
        rows
    }

    /// Rounded scores put these rows in another order, so a scan that kept only its own best would lose some.
    #[test]
    fn the_scan_finds_the_rows_that_the_stored_bytes_rank_first() {
        if !halves() {
            return;
        }
        let conn = sidecar();
        let matrix = Matrix::load(&conn, WIDTH, usize::MAX, &control()).unwrap();
        for (seed, most) in [(1000, 1), (1001, 9), (1002, 60), (1003, 5000)] {
            let query = vector(seed);
            assert_eq!(found(&matrix, &conn, &query, most, "page 4.md"), best(&conn, &query, most, "page 4.md"));
        }
        assert_eq!(Matrix::load(&conn, WIDTH, matrix.bytes() - 1, &control()).err(), Some(Reason::MemoryGrant));
    }

    /// Rounded scores can put another row of a page first, so to read that one alone would show the wrong text and rank
    /// the page too low. A lane that is cut short counts every row.
    #[test]
    fn a_page_keeps_every_row_that_can_be_its_best_one() {
        if !halves() {
            return;
        }
        let conn = sidecar();
        // A row in quite another direction can never be the best one.
        let far: Vec<u8> = (0..WIDTH).flat_map(|at| f32::from(u8::from(at == 0)).to_le_bytes()).collect();
        conn.execute("INSERT INTO chunks VALUES ('page 1.md', 600, ?)", [far]).unwrap();
        let matrix = Matrix::load(&conn, WIDTH, usize::MAX, &control()).unwrap();
        let query = vector(1004);
        let near = |most| matrix.nearest(&query, most, |_| Ok(true)).unwrap();
        let first = |rows: Vec<Row>| -> Vec<Row> {
            let mut seen = HashSet::new();
            let rows = exact(&conn, &query, rows, &control()).unwrap();
            rows.into_iter().filter(|row| seen.insert(row.path.clone())).collect()
        };
        assert_eq!(first(decisive(near(601), 601)), first(near(601)));
        assert_eq!((near(601).len(), decisive(near(601), 601).len()), (601, 600));
        assert_eq!(decisive(near(60), 60), near(60));
    }

    /// A page that was saved again would keep its old rows, and a deleted one would still be found.
    #[test]
    fn a_later_state_holds_the_rows_that_the_log_names() {
        if !halves() {
            return;
        }
        let conn = sidecar();
        let matrix = Matrix::load(&conn, WIDTH, usize::MAX, &control()).unwrap();
        conn.execute_batch(
            "DELETE FROM chunks WHERE file_path IN ('page 3.md', 'page 8.md');
             INSERT INTO chunk_path_log VALUES ('page 3.md', 8), ('page 8.md', 9), ('a new page.md', 9);
             UPDATE meta SET value = 9 WHERE key IN ('generation', 'chunk_path_log_upto');",
        )
        .unwrap();
        put(&conn, "page 3.md", 0, 5000);
        put(&conn, "a new page.md", 0, 5001);
        let now = Token::read(&conn).unwrap();
        let next = matrix.follow(&conn, now, &control()).unwrap().expect("the log names the changes");
        assert_eq!((next.token, next.rows()), (now, Matrix::load(&conn, WIDTH, usize::MAX, &control()).unwrap().rows()));
        let query = vector(5000);
        assert_eq!(found(&next, &conn, &query, 700, ""), best(&conn, &query, 700, ""));

        // A log that starts after the resident state does not name every change.
        conn.execute("UPDATE meta SET value = 8 WHERE key = 'chunk_path_log_from'", []).unwrap();
        assert!(matrix.follow(&conn, now, &control()).unwrap().is_none());
        // A rebuilt sidecar counts its generations anew.
        conn.execute("UPDATE meta SET value = 4 WHERE key = 'instance'", []).unwrap();
        assert!(matrix.follow(&conn, Token::read(&conn).unwrap(), &control()).unwrap().is_none());
    }
}
