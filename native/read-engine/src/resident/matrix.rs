//! The rows of a vector sidecar in memory, and the search over them.
//!
//! A row is kept at half precision, which halves what the largest table of the engine costs. The scan ranks by
//! those halves and returns every row that can still be among the best; the caller scores these from the sidecar's
//! own bytes (`exact`), so no rounded score leaves this module.
//!
//! Python ranks chunks by page, and a chunk names no unit, so a row's key is its page and its chunk number.

use std::collections::hash_map::Entry;
use std::collections::{BTreeSet, HashMap, HashSet};
use std::ops::Range;
use std::sync::Arc;

use rusqlite::Connection;

use crate::protocol::Reason;
use crate::store::Control;

/// How far a half-precision score can lie from the exact one: 11 significant bits over two unit vectors, plus the
/// rounding of the sums.
pub const ROUNDING: f32 = 5.0e-4;
/// How far a stored row's squared length may lie from 1 before the bound above no longer holds.
pub const UNIT: f32 = 1.0e-3;
/// A commit that changed more pages than this is read by a new load, not by the request that finds it.
const FOLLOWED: usize = 256;
/// The scan divides over this many threads at most, so that a search leaves cores to the worker.
pub const THREADS: usize = 4;

/// The state of a sidecar (`sidecar_store.read_meta_token`): every change of its rows moves the generation.
///
/// Rows that are put back into the file from a copy count on from the copy's generation, to numbers that stood for other
/// rows before. SQLite then gives the file a new schema number, so a state holds only under its own one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Token {
    schema: i64,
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
        Ok(Token {
            schema: conn.prepare_cached("PRAGMA schema_version")?.query_row([], |row| row.get(0))?,
            epoch: value("epoch")?,
            generation: value("generation")?,
            instance: value("instance")?,
        })
    }

    /// `json.dumps(list(index.token()))`, the form that the catalogue records.
    pub fn written(&self) -> String {
        format!("[{}, {}, {}]", self.epoch, self.generation, self.instance)
    }

    pub fn generation(&self) -> i64 {
        self.generation
    }

    /// Whether `self` is a later state of the same sidecar.
    pub fn follows(&self, held: &Token) -> bool {
        self.schema == held.schema
            && self.epoch == held.epoch
            && self.instance == held.instance
            && held.generation > 0
            && self.generation > held.generation
    }
}

/// The rows of one page.
pub struct Block {
    pub chunks: Box<[i64]>,
    pub values: Box<[u16]>,
}

pub struct Matrix {
    pub token: Token,
    width: usize,
    pub pages: Vec<(Arc<str>, Arc<Block>)>,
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
        let Some(changed) = changed(conn, &self.token, now, FOLLOWED).map_err(fail)? else { return Ok(None) };
        let mut pages = self.pages.clone();
        for path in changed {
            let block = Arc::new(block(conn, &path, self.width, control)?);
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

/// The rows that a load has read so far. A load takes longer than one store window on a busy machine, so it goes on in
/// the next window from here. The pages that the log names since then are read again; no other row has moved.
pub struct Partial {
    width: usize,
    /// The state of the sidecar that these rows are of; none before the first window.
    token: Option<Token>,
    pages: HashMap<Arc<str>, Arc<Block>>,
    rows: usize,
    /// Every row up to this one of the file is read, but for the pages in `named`.
    upto: i64,
    /// The pages that are read by their name, wherever their rows lie in the file.
    named: HashSet<String>,
    /// Those of them that are still to be read.
    unread: BTreeSet<String>,
}

impl Partial {
    pub fn new(width: usize) -> Partial {
        Partial {
            width,
            token: None,
            pages: HashMap::new(),
            rows: 0,
            upto: i64::MIN,
            named: HashSet::new(),
            unread: BTreeSet::new(),
        }
    }

    /// A load that starts from a matrix which is too far behind for a request to catch up with.
    pub fn of(matrix: &Matrix) -> Partial {
        let pages = matrix.pages.iter().cloned().collect();
        Partial { token: Some(matrix.token), pages, rows: matrix.rows(), upto: i64::MAX, ..Partial::new(matrix.width) }
    }

    /// Read what is missing of the state that `conn` reads. This takes seconds, so it runs on no request's thread. When
    /// the window ends first, what was read stays here.
    pub fn read(&mut self, conn: &Connection, most: usize, control: &Control) -> Result<Matrix, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        if !halves() || !self.width.is_multiple_of(LANES) {
            return Err(Reason::VectorLane);
        }
        let now = Token::read(conn).map_err(fail)?;
        // A generation of zero moves for no write, so nothing would show that these rows are old.
        if now.generation <= 0 {
            return Err(Reason::VectorLane);
        }
        if self.token != Some(now) {
            let changed = match self.token {
                Some(held) if now.follows(&held) => changed(conn, &held, now, usize::MAX).map_err(fail)?,
                _ => None,
            };
            match changed {
                Some(paths) => paths.into_iter().for_each(|path| self.forget(path)),
                None => *self = Partial::new(self.width),
            }
            self.token = Some(now);
        }
        while let Some(path) = self.unread.first() {
            let (path, read) = (path.clone(), block(conn, path, self.width, control)?);
            self.unread.remove(&path);
            self.keep(Arc::from(path), read, most)?;
        }
        self.scan(conn, most, control)?;
        // Places in the file show what is read. A file whose rows were numbered anew would lose some here.
        let stored: i64 = conn.query_row("SELECT count(*) FROM chunks", [], |row| row.get(0)).map_err(fail)?;
        if stored as usize != self.rows {
            return Err(Reason::StoreError);
        }
        let mut pages: Vec<_> = std::mem::take(&mut self.pages).into_iter().collect();
        pages.sort_by(|one, other| one.0.cmp(&other.0));
        Ok(Matrix::of(now, self.width, pages))
    }

    /// Read the rows after `upto`, in the order of the file.
    fn scan(&mut self, conn: &Connection, most: usize, control: &Control) -> Result<(), Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        let mut statement = conn
            .prepare("SELECT rowid, file_path, chunk_idx, vector FROM chunks WHERE rowid > ? ORDER BY rowid")
            .map_err(fail)?;
        let mut rows = statement.query([self.upto]).map_err(fail)?;
        let (mut current, mut upto, mut chunks, mut values) = (String::new(), self.upto, Vec::new(), Vec::new());
        loop {
            let next = rows.next().map_err(fail);
            let row = match &next {
                Ok(Some(row)) => Some(row),
                _ => None,
            };
            let path = row.map(|row| row.get_ref(1).ok().and_then(|path| path.as_str().ok()).ok_or(Reason::StoreError));
            let path = path.transpose()?;
            if path != Some(current.as_str()) {
                // The end of the window is one end of a page's rows: the page takes the rest of them later.
                let read = Block { chunks: chunks.as_slice().into(), values: values.as_slice().into() };
                self.keep(Arc::from(current.as_str()), read, most)?;
                self.upto = upto;
                chunks.clear();
                values.clear();
            }
            let (Some(row), Some(path)) = (row, path) else { return next.map(|_| ()) };
            if path != current {
                path.clone_into(&mut current);
            }
            upto = row.get(0).map_err(fail)?;
            if !self.named.contains(path) {
                chunks.push(row.get(2).map_err(fail)?);
                let blob = row.get_ref(3).ok().and_then(|blob| blob.as_blob().ok()).ok_or(Reason::StoreError)?;
                halve(blob, self.width, &mut values)?;
            }
        }
    }

    /// Let go of a page that the log names, and read it by its name.
    fn forget(&mut self, path: String) {
        self.rows -= self.pages.remove(path.as_str()).map_or(0, |block| block.chunks.len());
        self.unread.insert(path.clone());
        self.named.insert(path);
    }

    /// Add these rows to their page, which holds rows already when the file keeps them apart.
    fn keep(&mut self, path: Arc<str>, read: Block, most: usize) -> Result<(), Reason> {
        if read.chunks.is_empty() {
            return Ok(());
        }
        self.rows += read.chunks.len();
        if self.rows * (self.width * 2 + 8) > most {
            return Err(Reason::MemoryGrant);
        }
        match self.pages.entry(path) {
            Entry::Vacant(page) => drop(page.insert(Arc::new(read))),
            Entry::Occupied(mut page) => {
                let held = page.get();
                *page.get_mut() = Arc::new(Block {
                    chunks: [&held.chunks[..], &read.chunks].concat().into(),
                    values: [&held.values[..], &read.values].concat().into(),
                });
            }
        }
        Ok(())
    }
}

/// The pages whose rows changed after the state `held`, at most `most` of them. None when the log does not say, or when
/// it names more.
fn changed(conn: &Connection, held: &Token, now: Token, most: usize) -> rusqlite::Result<Option<Vec<String>>> {
    let mark = |key: &str| {
        conn.query_row("SELECT CAST(value AS INTEGER) FROM meta WHERE key = ?", [key], |row| row.get::<_, i64>(0))
    };
    let (Ok(from), Ok(upto)) = (mark("chunk_path_log_from"), mark("chunk_path_log_upto")) else { return Ok(None) };
    if from > held.generation || upto != now.generation {
        return Ok(None);
    }
    let most = i64::try_from(most).unwrap_or(i64::MAX);
    let paths: Vec<String> = conn
        .prepare_cached("SELECT file_path FROM chunk_path_log WHERE generation > ? LIMIT ?")?
        .query_map([held.generation, most.saturating_add(1)], |row| row.get(0))?
        .collect::<rusqlite::Result<_>>()?;
    Ok((paths.len() as i64 <= most).then_some(paths))
}

/// The rows of one page, none for a page that has none.
fn block(conn: &Connection, path: &str, width: usize, control: &Control) -> Result<Block, Reason> {
    let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
    let (mut chunks, mut values) = (Vec::new(), Vec::new());
    let mut statement = conn
        .prepare_cached("SELECT chunk_idx, vector FROM chunks WHERE file_path = ? ORDER BY chunk_idx")
        .map_err(fail)?;
    let mut rows = statement.query([path]).map_err(fail)?;
    while let Some(row) = rows.next().map_err(fail)? {
        chunks.push(row.get(0).map_err(fail)?);
        let blob = row.get_ref(1).ok().and_then(|blob| blob.as_blob().ok()).ok_or(Reason::StoreError)?;
        halve(blob, width, &mut values)?;
    }
    Ok(Block { chunks: chunks.into(), values: values.into() })
}

/// The rows of `nearest` that can decide the place of their page, and how many of them the lane takes: `most`, less the
/// rows left out. Only its best row decides for a page, and a filter that lets most pages through leaves more rows to
/// read than any other step of a search. When there are more rows than the lane takes, those near its last one stay,
/// since each of them can be that one.
pub fn decisive(mut near: Vec<Row>, most: usize) -> (Vec<Row>, usize) {
    let cut = most > 0 && near.len() > most;
    let sure = if cut { near[most - 1].score + 2.0 * ROUNDING } else { f32::NEG_INFINITY };
    let all = near.len();
    let mut best: HashMap<Arc<str>, f32> = HashMap::new();
    near.retain(|row| {
        let best = *best.entry(row.path.clone()).or_insert(row.score);
        row.score <= sure || row.score >= best - 2.0 * ROUNDING
    });
    let taken = most - (all - near.len());
    (near, taken)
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

/// The places in `exact`'s rows that hold the same vector as the place before them, as copies of one text do.
pub fn copies(conn: &Connection, rows: &[Row], control: &Control) -> Result<HashSet<usize>, Reason> {
    let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
    let mut statement = conn
        .prepare_cached(
            "SELECT one.vector = other.vector FROM chunks one, chunks other \
             WHERE one.file_path = ? AND one.chunk_idx = ? AND other.file_path = ? AND other.chunk_idx = ?",
        )
        .map_err(fail)?;
    let mut found = HashSet::new();
    for (at, pair) in rows.windows(2).enumerate().filter(|(_, pair)| pair[0].score == pair[1].score) {
        let places = rusqlite::params![&*pair[0].path, pair[0].chunk, &*pair[1].path, pair[1].chunk];
        if statement.query_row(places, |row| row.get(0)).map_err(fail)? {
            found.insert(at + 1);
        }
    }
    Ok(found)
}

/// The dot product of a stored row and the query, summed at double width; None when their widths differ.
pub fn product(blob: &[u8], query: &[f32]) -> Option<f32> {
    let (values, rest) = blob.as_chunks::<4>();
    (values.len() == query.len() && rest.is_empty())
        .then(|| values.iter().zip(query).map(|(a, b)| f64::from(f32::from_le_bytes(*a)) * f64::from(*b)).sum::<f64>() as f32)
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
pub fn halves() -> bool {
    half::supported()
}

pub fn dot(row: &[u16], query: &[f32]) -> f32 {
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
        // SAFETY: `Partial::read` refuses a processor without these instructions, and the lengths agree.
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
pub(super) mod tests {
    use std::collections::HashSet;
    use std::sync::atomic::{AtomicI64, Ordering::Relaxed};
    use std::time::{Duration, Instant};

    use super::*;

    pub const WIDTH: usize = 32;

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

    pub fn put(conn: &Connection, path: &str, chunk: i64, seed: u64) {
        let blob: Vec<u8> = vector(seed).iter().flat_map(|value| value.to_le_bytes()).collect();
        conn.execute("INSERT INTO chunks VALUES (?, ?, ?)", rusqlite::params![path, chunk, blob]).unwrap();
    }

    pub fn sidecar() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE chunks(file_path TEXT, chunk_idx INTEGER, vector BLOB, PRIMARY KEY (file_path, chunk_idx));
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

    fn load(conn: &Connection, most: usize) -> Result<Matrix, Reason> {
        Partial::new(WIDTH).read(conn, most, &control())
    }

    /// What a matrix holds, whatever the order in which a load met the rows of a page.
    fn rows(matrix: &Matrix) -> Vec<(&str, i64, &[u16])> {
        let mut rows = Vec::new();
        for (path, block) in &matrix.pages {
            rows.extend(block.chunks.iter().zip(block.values.chunks(WIDTH)).map(|(chunk, row)| (&**path, *chunk, row)));
        }
        rows.sort_unstable();
        rows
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
        let matrix = load(&conn, usize::MAX).unwrap();
        for (seed, most) in [(1000, 1), (1001, 9), (1002, 60), (1003, 5000)] {
            let query = vector(seed);
            assert_eq!(found(&matrix, &conn, &query, most, "page 4.md"), best(&conn, &query, most, "page 4.md"));
        }
        assert_eq!(load(&conn, matrix.bytes() - 1).err(), Some(Reason::MemoryGrant));
    }

    /// Two texts can score alike to the last bit. Only the stored bytes say that they are one.
    #[test]
    fn only_the_same_stored_vector_is_a_copy() {
        let conn = sidecar();
        for (path, chunk) in [("copy.md", 0), ("another copy.md", 4)] {
            put(&conn, path, chunk, 77);
        }
        let row = |path: &str, chunk: i64, score: f32| Row { path: Arc::from(path), chunk, score };
        let rows = [
            row("another copy.md", 4, 0.5),
            row("copy.md", 0, 0.5),
            row("page 77.md", 77, 0.5),
            row("page 78.md", 78, 0.5),
            row("page 78.md", 78, 0.4),
        ];
        assert_eq!(copies(&conn, &rows, &control()), Ok(HashSet::from([1, 2])));
    }

    /// Rounded scores can put another row of a page first, so to read that one alone would show the wrong text and rank
    /// the page too low.
    #[test]
    fn a_page_keeps_every_row_that_can_be_its_best_one() {
        if !halves() {
            return;
        }
        let conn = sidecar();
        // A row in quite another direction can never be the best one.
        let far: Vec<u8> = (0..WIDTH).flat_map(|at| f32::from(u8::from(at == 0)).to_le_bytes()).collect();
        conn.execute("INSERT INTO chunks VALUES ('page 1.md', 600, ?)", [far]).unwrap();
        let matrix = load(&conn, usize::MAX).unwrap();
        let query = vector(1004);
        let near = |most| matrix.nearest(&query, most, |_| Ok(true)).unwrap();
        let first = |rows: Vec<Row>| -> Vec<Row> {
            let mut seen = HashSet::new();
            let rows = exact(&conn, &query, rows, &control()).unwrap();
            rows.into_iter().filter(|row| seen.insert(row.path.clone())).collect()
        };
        let (rows, taken) = decisive(near(601), 601);
        assert_eq!((near(601).len(), rows.len(), taken), (601, 600, 600));
        assert_eq!(first(rows), first(near(601)));
    }

    /// A page that was saved again would keep its old rows, and a deleted one would still be found.
    #[test]
    fn a_later_state_holds_the_rows_that_the_log_names() {
        if !halves() {
            return;
        }
        let conn = sidecar();
        let matrix = load(&conn, usize::MAX).unwrap();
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
        let anew = load(&conn, usize::MAX).unwrap();
        assert_eq!((next.token, next.rows()), (now, anew.rows()));
        let query = vector(5000);
        assert_eq!(found(&next, &conn, &query, 700, ""), best(&conn, &query, 700, ""));

        // A load takes the rows that stand, when a request would have too many pages to read.
        assert_eq!(rows(&Partial::of(&matrix).read(&conn, usize::MAX, &control()).unwrap()), rows(&anew));

        // A log that starts after the resident state does not name every change.
        conn.execute("UPDATE meta SET value = 8 WHERE key = 'chunk_path_log_from'", []).unwrap();
        assert!(matrix.follow(&conn, now, &control()).unwrap().is_none());
        // A rebuilt sidecar counts its generations anew.
        conn.execute("UPDATE meta SET value = 4 WHERE key = 'instance'", []).unwrap();
        assert!(matrix.follow(&conn, Token::read(&conn).unwrap(), &control()).unwrap().is_none());
    }

    /// Rows that are put back from a copy count on to a number that stood for other rows. A matrix that is kept or
    /// followed by the number alone would never show the pages that were saved since.
    #[test]
    fn a_state_is_another_one_once_the_file_was_put_back_from_a_copy() {
        let conn = sidecar();
        let held = Token::read(&conn).unwrap();
        assert_eq!((Token::read(&conn).unwrap(), held.written()), (held, "[0, 7, 3]".to_owned()));
        let moved = |generation: i64| {
            conn.execute("UPDATE meta SET value = ? WHERE key = 'generation'", [generation]).unwrap();
            Token::read(&conn).unwrap()
        };
        assert!(moved(8).follows(&held));
        // What SQLite's backup does to the file that it writes.
        let schema: i64 = conn.query_row("PRAGMA schema_version", [], |row| row.get(0)).unwrap();
        conn.execute_batch(&format!("PRAGMA schema_version = {}", schema + 1)).unwrap();
        assert!(!moved(8).follows(&held));
        assert_ne!(moved(7), held);
    }

    /// On a busy machine every window ends before the last row. A load that started again would never be ready, and one
    /// that went on past a change would keep a page's old rows, or have the rows at the edge twice.
    #[test]
    fn a_load_goes_on_from_the_rows_that_its_last_window_read() {
        if !halves() {
            return;
        }
        let mut conn = sidecar();
        let steps = Arc::new(AtomicI64::new(i64::MAX));
        let left = steps.clone();
        conn.progress_handler(50, Some(move || left.fetch_sub(1, Relaxed) < 0)).unwrap();
        let save = |path: &str, chunks: std::ops::Range<i64>, generation: i64| {
            conn.execute("DELETE FROM chunks WHERE file_path = ?", [path]).unwrap();
            chunks.for_each(|chunk| put(&conn, path, chunk, 7000 + (generation * 10 + chunk) as u64));
            conn.execute("DELETE FROM chunk_path_log WHERE file_path = ?", [path]).unwrap();
            conn.execute("INSERT INTO chunk_path_log VALUES (?, ?)", rusqlite::params![path, generation]).unwrap();
            conn.execute(
                "UPDATE meta SET value = ? WHERE key IN ('generation', 'chunk_path_log_upto')",
                [generation],
            )
            .unwrap();
        };
        let mut read = Partial::new(WIDTH);
        let mut windows = 0;
        let matrix = loop {
            windows += 1;
            assert!(windows < 100, "{} rows", read.rows);
            steps.store(8, Relaxed);
            let found = read.read(&conn, usize::MAX, &Control::until(Instant::now()));
            steps.store(i64::MAX, Relaxed);
            match found {
                Ok(matrix) => break matrix,
                Err(reason) => assert_eq!(reason, Reason::Deadline),
            }
            match windows {
                // Its first rows are read, the others not.
                2 => save("page 3.md", 0..4, 8),
                3 => save("page 8.md", 0..0, 9),
                4 => save("a new page.md", 0..2, 10),
                5 => save("page 3.md", 0..1, 11),
                // A rebuilt sidecar: the log names no change since then.
                6 => conn
                    .execute_batch(
                        "DELETE FROM chunks WHERE file_path = 'page 5.md';
                         UPDATE meta SET value = 4 WHERE key = 'instance';",
                    )
                    .unwrap(),
                12 => save("page 60.md", 0..3, 12),
                _ => {}
            }
        };
        assert!(windows > 12, "{windows}");
        assert_eq!(rows(&matrix), rows(&load(&conn, usize::MAX).unwrap()));
    }
}
