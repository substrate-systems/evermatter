//! The pairs of pages whose vectors lie in the band (`audit._sweep_pairs`, `audit._band_pairs`).
//!
//! Python multiplies the rows with numpy at single precision, and in which order that adds the products hangs on the
//! machine and on the size of a block. So its score is known here only up to a bound:
//!
//! A row has `n` numbers. A score is `n` products and `n - 1` sums, and in any order, with or without a fused
//! multiplication, each product passes at most `n` roundings. Each rounding moves a value by at most `u = 2^-24` of
//! itself. So the score of Python lies within `n u / (1 - n u)` times the sum of the products' sizes of the exact one
//! (Higham, Accuracy and Stability of Numerical Algorithms, 3.1). The engine sums at double precision, whose own error
//! is the same with `2^-53`, and the bound takes both.
//!
//! Rows of short numbers have no error at all: when each number is a multiple of `2^-12`, each
//! product is one of `2^-24`, and a sum of these up to 1 fits a single number exactly.
//!
//! A score that this bound does not place inside or outside the band leaves the call to Python.

use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Arc;

use rusqlite::Connection;
use serde::Deserialize;

use crate::protocol::Reason;
use crate::resident::matrix::{self, Block, Matrix, ROUNDING, THREADS, UNIT};
use crate::store::Control;

use super::Eligible;

/// The band, and what orders the pairs in it. A number that is none is null in the frame.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    floor: Option<f64>,
    ceiling: Option<f64>,
    /// How much the use of a page counts beside the score, and how fast a use fades.
    pub weight: Option<f64>,
    pub decay: Option<f64>,
    /// How many pairs are shown; zero or less shows all.
    pub top: i64,
    /// How many days ago each page was used, and what each use counts. None without a log.
    pub events: Option<HashMap<String, Vec<(f64, f64)>>>,
}

/// The rows of the sidecar, and the pages whose rows the store does not vouch for.
pub struct Vectors<'a> {
    pub conn: &'a Connection,
    pub matrix: Arc<Matrix>,
    pub withheld: std::collections::HashSet<String>,
}

/// Two pages in the band, and between which numbers Python's score of them lies.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Near<'a> {
    pub one: &'a str,
    pub other: &'a str,
    pub score: Span,
}

/// Every number from the first to the second, both included.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Span(pub f64, pub f64);

/// Rows that are multiplied at once: as many pages as together have this many, or one page.
const TILE: usize = 48;

/// The rounding of a single and of a double number.
const SINGLE: f64 = 1.0 / (1u64 << 24) as f64;
const DOUBLE: f64 = f64::EPSILON / 2.0;
/// The numbers of a row without an error are multiples of one part in so many.
const COARSE: f32 = 4096.0;

pub fn pairs<'a>(
    vectors: &Vectors,
    rules: &Rules,
    eligible: &Eligible<'a>,
    authored: &BTreeSet<(String, String)>,
    control: &Control,
) -> Result<Vec<Near<'a>>, Reason> {
    // Python compares its single numbers with the edges as single numbers.
    let edge = |edge: Option<f64>| edge.map(|edge| f64::from(edge as f32)).ok_or(Reason::ArgsUnported);
    let (floor, ceiling) = (edge(rules.floor)?, edge(rules.ceiling)?);
    let mut pages: Vec<(&'a str, &Block)> = Vec::new();
    for (path, block) in &vectors.matrix.pages {
        if let Some(page) = eligible.page(path) {
            pages.push((page.path.as_str(), &**block));
        }
    }
    // Python would sweep rows of a text that the page no longer has, or miss the page.
    if vectors.withheld.iter().any(|path| eligible.page(path).is_some()) {
        return Err(Reason::VectorsBehind);
    }
    let width = vectors.matrix.width();
    // What a half-precision score below the band says for certain.
    let least = (floor - f64::from(ROUNDING) - bound(width, 1.0 + f64::from(UNIT))) as f32 - f32::EPSILON;
    let mut near = Vec::new();
    let mut first = 0;
    while first < pages.len() {
        control.stop_reason().map_or(Ok(()), Err)?;
        let (mut last, mut size) = (first, 0);
        while last < pages.len() && (last == first || size + pages[last].1.chunks.len() <= TILE) {
            size += pages[last].1.chunks.len();
            last += 1;
        }
        let tile = pages[first..last]
            .iter()
            .map(|(path, block)| rows(vectors.conn, path, block, width, control))
            .collect::<Result<Vec<Vec<Vec<f32>>>, Reason>>()?;
        for ((one, other), cells) in close(&pages, first, &tile, width, least) {
            let (one_path, other_path) = (pages[one].0, pages[other].0);
            if authored.contains(&(one_path.to_owned(), other_path.to_owned())) {
                continue;
            }
            let columns = rows(vectors.conn, other_path, pages[other].1, width, control)?;
            let scored: Vec<Cell> = cells
                .into_iter()
                .map(|(row, column)| Cell { row, column, score: score(&tile[one - first][row], &columns[column]) })
                .collect();
            if let Some(score) = best(&scored, floor, ceiling)? {
                near.push(Near { one: one_path, other: other_path, score });
            }
        }
        first = last;
    }
    Ok(near)
}

/// `n u / (1 - n u)` for both precisions, times the sum of the products' sizes.
fn bound(width: usize, sizes: f64) -> f64 {
    let part = |rounding: f64| {
        let all = width as f64 * rounding;
        all / (1.0 - all)
    };
    // The sum of the sizes has the engine's own error, which the last factor covers.
    (part(SINGLE) + part(DOUBLE)) * sizes * (1.0 + 1.0e-9)
}

/// Between which numbers Python's product of two rows lies.
fn score(one: &[f32], other: &[f32]) -> Span {
    let (mut sum, mut sizes) = (0.0f64, 0.0f64);
    for (left, right) in one.iter().zip(other) {
        let product = f64::from(*left) * f64::from(*right);
        sum += product;
        sizes += product.abs();
    }
    let coarse = |row: &[f32]| row.iter().all(|value| (value * COARSE).fract() == 0.0);
    if sizes <= 1.0 && coarse(one) && coarse(other) {
        return Span(sum, sum);
    }
    let error = bound(one.len(), sizes);
    Span(sum - error, sum + error)
}

/// A chunk of the one page with a chunk of the other.
struct Cell {
    row: usize,
    column: usize,
    score: Span,
}

/// The score of two pages, or None for a pair that the band leaves out. Every cell that is not among `cells` lies below
/// the band.
///
/// Seen from one page, a chunk of the other scores its best product, and one that lies outside the band counts for
/// nothing: a product above the band hides a lower one with the same chunk, but none with another. The pair takes the
/// best score that counts, seen from either page.
fn best(cells: &[Cell], floor: f64, ceiling: f64) -> Result<Option<Span>, Reason> {
    let mut seen: BTreeMap<(bool, usize), Span> = BTreeMap::new();
    for cell in cells {
        for side in [(false, cell.column), (true, cell.row)] {
            let held = seen.entry(side).or_insert(cell.score);
            *held = Span(held.0.max(cell.score.0), held.1.max(cell.score.1));
        }
    }
    let mut counted: Option<Span> = None;
    let mut open = f64::NEG_INFINITY;
    for Span(low, high) in seen.into_values() {
        if high < floor || low >= ceiling {
            continue;
        }
        if low >= floor && high < ceiling {
            let held = counted.unwrap_or(Span(low, high));
            counted = Some(Span(held.0.max(low), held.1.max(high)));
        } else {
            open = open.max(high);
        }
    }
    // One that may count changes nothing below a score that does.
    if open > counted.map_or(f64::NEG_INFINITY, |held| held.0) { Err(Reason::VectorLane) } else { Ok(counted) }
}

type Cells = BTreeMap<(usize, usize), Vec<(usize, usize)>>;

/// The chunks of the pages from `first` on, `tile` of them, with those of each later page, whose rounded score does not
/// say that they lie below the band.
fn close(pages: &[(&str, &Block)], first: usize, tile: &[Vec<Vec<f32>>], width: usize, least: f32) -> Cells {
    let threads = std::thread::available_parallelism().map_or(1, |count| count.get().min(THREADS));
    let share = (pages.len() - first).div_ceil(threads).max(1);
    let scan = |from: usize, columns: &[(&str, &Block)]| {
        let mut found: Vec<((usize, usize), (usize, usize))> = Vec::new();
        for (at, (_, block)) in columns.iter().enumerate() {
            let other = from + at;
            for (column, values) in block.values.chunks_exact(width).enumerate() {
                for (place, rows) in tile.iter().enumerate().take(other - first) {
                    for (row, query) in rows.iter().enumerate() {
                        // A score that is no number is not below the band.
                        if matrix::dot(values, query).partial_cmp(&least) != Some(Ordering::Less) {
                            found.push(((first + place, other), (row, column)));
                        }
                    }
                }
            }
        }
        found
    };
    let found: Vec<_> = std::thread::scope(|scope| {
        let scan = &scan;
        let parts: Vec<_> = pages[first..]
            .chunks(share)
            .enumerate()
            .map(|(at, columns)| scope.spawn(move || scan(first + at * share, columns)))
            .collect();
        parts.into_iter().flat_map(|part| part.join().expect("a scan does not panic")).collect()
    });
    let mut cells = Cells::new();
    for (pair, cell) in found {
        cells.entry(pair).or_default().push(cell);
    }
    cells
}

/// The stored rows of a page, in the order of its block.
fn rows(conn: &Connection, path: &str, block: &Block, width: usize, control: &Control) -> Result<Vec<Vec<f32>>, Reason> {
    let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
    let mut statement =
        conn.prepare_cached("SELECT chunk_idx, vector FROM chunks WHERE file_path = ?").map_err(fail)?;
    let mut stored = statement.query([path]).map_err(fail)?;
    let mut found: HashMap<i64, Vec<f32>> = HashMap::new();
    while let Some(row) = stored.next().map_err(fail)? {
        let blob = row.get_ref(1).ok().and_then(|blob| blob.as_blob().ok()).ok_or(Reason::StoreError)?;
        let (values, rest) = blob.as_chunks::<4>();
        if values.len() != width || !rest.is_empty() {
            return Err(Reason::StoreError);
        }
        found.insert(row.get(0).map_err(fail)?, values.iter().map(|value| f32::from_le_bytes(*value)).collect());
    }
    if found.len() != block.chunks.len() {
        return Err(Reason::StoreError);
    }
    block.chunks.iter().map(|chunk| found.remove(chunk).ok_or(Reason::StoreError)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cell(row: usize, column: usize, score: f64) -> Cell {
        Cell { row, column, score: Span(score, score) }
    }

    /// Two chunks of each page. A copy of one chunk hides the lower scores with the same chunk and no other.
    #[test]
    fn a_score_above_the_band_hides_its_own_row_and_column_alone() {
        let of = |scores: [f64; 4]| {
            let cells = [cell(0, 0, scores[0]), cell(0, 1, scores[1]), cell(1, 0, scores[2]), cell(1, 1, scores[3])];
            best(&cells, 0.5, 0.9)
        };
        assert_eq!(of([0.95, 0.6, 0.0, 0.1]), Ok(Some(Span(0.6, 0.6))), "seen by the column");
        assert_eq!(of([0.95, 0.0, 0.6, 0.1]), Ok(Some(Span(0.6, 0.6))), "seen by the row");
        assert_eq!(of([0.95, 0.6, 0.7, 0.95]), Ok(None), "each chunk is a copy");
        assert_eq!(of([0.95, 0.1, 0.1, 0.1]), Ok(None));
        assert_eq!(of([0.5, 0.1, 0.1, 0.9]), Ok(Some(Span(0.5, 0.5))), "the lower edge is in, the upper is not");
    }

    /// What the bound leaves open refuses, but not where a better score decides the pair.
    #[test]
    fn a_score_that_may_lie_in_the_band_refuses_when_it_decides() {
        let wide = |row, low, high| Cell { row, column: row, score: Span(low, high) };
        assert_eq!(best(&[wide(0, 0.49, 0.51)], 0.5, 0.9), Err(Reason::VectorLane));
        assert_eq!(best(&[wide(0, 0.89, 0.91)], 0.5, 0.9), Err(Reason::VectorLane));
        assert_eq!(best(&[wide(0, 0.49, 0.51), wide(1, 0.7, 0.71)], 0.5, 0.9), Ok(Some(Span(0.7, 0.71))));
        assert_eq!(best(&[wide(0, 0.7, 0.71), wide(1, 0.89, 0.91)], 0.5, 0.9), Err(Reason::VectorLane));
    }

    #[test]
    fn only_rows_of_short_numbers_have_no_error() {
        assert_eq!(score(&[0.75, 0.5], &[0.5, 0.25]), Span(0.5, 0.5));
        let Span(low, high) = score(&[0.1, 0.9], &[0.2, 0.8]);
        assert!(low < high && high - low < 1.0e-6);
        // The width decides how far apart they are.
        let far = |width: usize| {
            let row = vec![(0.9 / width as f32).sqrt(); width];
            let Span(low, high) = score(&row, &row);
            high - low
        };
        assert!(far(1024) > 25.0 * far(32), "{} {}", far(1024), far(32));
    }

    /// Two rows at both widths, with what numpy 2.4 gives for their product, alone and in a matrix.
    #[test]
    fn python_s_own_products_lie_within_the_bound() {
        let numpy = [(32, 0.011748259887099266, 0.01174826081842184), (1024, 0.5366350412368774, 0.5366350412368774)];
        for (width, alone, block) in numpy {
            let first = |at: i32| (at * 37 + 11) % 101 - 50;
            let one: Vec<f32> = (0..width).map(|at| first(at) as f32 / 930.0).collect();
            let second = |at: i32| (at * 53 + 29) % 97 - 48 + (20 * first(at)).div_euclid(21);
            let other: Vec<f32> = (0..width).map(|at| second(at) as f32 / 1700.0).collect();
            let Span(low, high) = score(&one, &other);
            let exact = (low + high) / 2.0;
            assert!((low..=high).contains(&alone) && (low..=high).contains(&block), "{width}: {low} {high}");
            assert!(alone != exact && block != exact, "{width}: the rounding shows");
        }
    }
}
