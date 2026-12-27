//! The pages nearest to a page by the vectors of its own passages (`epistemic_graph._embedding_proximity_candidates` over
//! `corpus_aware._best_cosine_per_file`). Nothing is encoded here: a passage without a stored vector refuses, and so does
//! every score whose place or whose rounding another order of the sums could change.

use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};
use std::path::Path;

use rusqlite::Connection;
use serde::Deserialize;

use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::resident::matrix::product;
use crate::search::pages::Pages;
use crate::search::query::space;
use crate::search::semantic::Vectors;

use super::candidates::Candidate;

const EMBEDDING_PROXIMITY: &str = "embedding_proximity";
/// How far the worker's score of a pair of rows can lie from the one that is computed here.
const ERROR: f64 = 1.0e-6;
/// `corpus_aware._require_advisory_vectors`: how far the length of a vector may lie from 1. Half of it is asked here.
const UNIT: f64 = 5.0e-4;
/// The rows between two looks at the deadline.
const STEP: usize = 512;
/// The most tokens that a tokeniser puts around a text.
const MARKS: usize = 8;

/// What `read_engine_relation_suggest_state._nearest` tells of the worker.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// The worker compares no vectors, and proposes nothing by them.
    pub off: bool,
    /// The worker has at hand what it compares the vectors with. Else it leaves these candidates out without a word.
    pub ready: bool,
    /// The rows that each passage finds.
    rows: usize,
    /// The words of a passage, and the letters of one whose script has no spaces.
    words: usize,
    letters: usize,
    /// The first and the last character of each block of such a script.
    unspaced: Vec<(u32, u32)>,
}

/// The candidates of the page at `from`, best first.
pub fn of_page(
    reader: &Reader,
    pages: &Pages,
    config: &Config,
    vectors: &Vectors,
    sidecar: &Connection,
    from: &str,
    body: &str,
) -> Result<Vec<Candidate>, Reason> {
    let width = vectors.sidecar.width(sidecar)?;
    for path in vectors.sidecar.withheld(reader.conn, sidecar, reader.control)? {
        if reader.stored(&path)? && pages.recalled(&path)? {
            return Err(Reason::VectorsBehind);
        }
    }
    let title = pages.page(from)?.title.clone();
    let own = own(reader, sidecar, from)?;
    let Some(passages) = config.passages(&title, body)? else { return Ok(Vec::new()) };
    if passages.is_empty() {
        return if own.is_empty() { Ok(Vec::new()) } else { Err(Reason::PageUnported) };
    }
    // The worker counts the tokens of each passage, and proposes nothing when one has more than its model takes.
    if passages.iter().any(|passage| most_tokens(passage) > vectors.encoder.max_tokens) {
        return Err(Reason::VectorLane);
    }
    let mut queries = Vec::new();
    for passage in passages.iter().collect::<HashSet<_>>() {
        queries.push(vector(own.get(passage).ok_or(Reason::VectorsBehind)?, width)?);
    }
    let (paths, scores) = scored(reader, sidecar, &queries)?;
    let root = Root::open(Path::new(&reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
    let mut admitted: Vec<Option<bool>> = vec![None; paths.len()];
    let mut admits = |at: usize| -> Result<bool, Reason> {
        if let Some(known) = admitted[at] {
            return Ok(known);
        }
        let path = &paths[at];
        let held = path.starts_with(&reader.state.vault.managed_prefix) && reader.stored(path)? && pages.recalled(path)?;
        // Python takes the pages from a walk of the folders.
        if held && !root.look(path).is_ok_and(|found| found.is_file()) {
            return Err(Reason::ProjectionBehind);
        }
        admitted[at] = Some(held);
        Ok(held)
    };
    let mut best: HashMap<usize, f64> = HashMap::new();
    for scores in scores {
        for (at, score) in first(scores, config.rows, &mut admits)? {
            let held = best.entry(at).or_insert(score);
            *held = held.max(score);
        }
    }
    let mut found: Vec<(&str, f64)> =
        best.into_iter().map(|(at, score)| (paths[at].as_str(), score)).filter(|(path, _)| *path != from).collect();
    found.sort_by(|one, other| other.1.total_cmp(&one.1).then_with(|| one.0.cmp(other.0)));
    if found.windows(2).any(|pair| pair[0].1 - pair[1].1 <= 2.0 * ERROR) {
        return Err(Reason::VectorLane);
    }
    let candidate = |(path, score): (&str, f64)| {
        Ok(Candidate {
            from: from.to_owned(),
            to: path.to_owned(),
            relation: None,
            method: EMBEDDING_PROXIMITY,
            evidence: J::obj([("cosine", J::Float(rounded(score)?))]),
            named: Vec::new(),
        })
    };
    found.into_iter().map(candidate).collect()
}

impl Config {
    /// The passages of a page with the title that it shows (`embeddings.chunk_text`), or None when the worker compares no such page
    /// (`corpus_aware._require_complete_advisory_body`).
    fn passages(&self, title: &str, body: &str) -> Result<Option<Vec<String>>, Reason> {
        let title = title.trim_matches(space);
        let words = |text: &str| text.split(space).filter(|word| !word.is_empty()).count();
        self.spaced(title)?;
        for paragraph in body.split("\n\n") {
            self.spaced(paragraph)?;
            if words(paragraph) > self.words {
                return Ok(None);
            }
        }
        let body = body.trim_matches(space);
        let passages: Vec<String> = if body.is_empty() {
            Some(title).filter(|title| !title.is_empty()).map(str::to_owned).into_iter().collect()
        } else {
            let paragraphs = body.split("\n\n").map(|paragraph| paragraph.trim_matches(space)).filter(|paragraph| !paragraph.is_empty());
            paragraphs.map(|paragraph| if title.is_empty() { paragraph.to_owned() } else { format!("{title}\n\n{paragraph}") }).collect()
        };
        Ok((!passages.iter().any(|passage| words(passage) > self.words)).then_some(passages))
    }

    /// Refuses a text that Python may cut by its letters (`embeddings._needs_character_cap`), which is not ported.
    fn spaced(&self, text: &str) -> Result<(), Reason> {
        let long = |text: &str| text.chars().count() > self.letters;
        let unspaced = |c: char| self.unspaced.iter().any(|(first, last)| (*first..=*last).contains(&u32::from(c)));
        let cut = long(text) && (text.split(space).any(long) || text.chars().any(unspaced));
        if cut { Err(Reason::PageUnported) } else { Ok(()) }
    }
}

/// The most tokens that a text can have. A token holds one character at least, of the text that the tokeniser makes of
/// this one: a character there can become many, but one of a Latin script no more than three.
fn most_tokens(text: &str) -> usize {
    let most = |c: char| match c {
        '\0'..='\x7f' => 1,
        '\u{80}'..='\u{24f}' => 3,
        _ => 18,
    };
    // A tokeniser can write a mark before each word that follows no space.
    text.chars().map(most).sum::<usize>() + MARKS
}

/// The stored vector of each passage of the page, by its text.
fn own(reader: &Reader, sidecar: &Connection, path: &str) -> Result<HashMap<String, Vec<u8>>, Reason> {
    let mut statement = sidecar
        .prepare_cached("SELECT chunk_text, vector FROM chunks WHERE file_path = ?")
        .map_err(reader.fail(Reason::StoreError))?;
    let rows: Vec<(String, Vec<u8>)> = statement
        .query_map([path], |row| Ok((row.get(0)?, row.get(1)?)))
        .and_then(|rows| rows.collect())
        .map_err(reader.fail(Reason::StoreError))?;
    let mut held = HashMap::new();
    for (text, vector) in rows {
        // Which of two vectors of one text Python takes is a matter of the order of the rows.
        if held.get(&text).is_some_and(|known| *known != vector) {
            return Err(Reason::VectorLane);
        }
        held.insert(text, vector);
    }
    Ok(held)
}

/// A stored vector that Python compares with others: of the sidecar's width, and of length 1.
fn vector(blob: &[u8], width: usize) -> Result<Vec<f32>, Reason> {
    let (values, rest) = blob.as_chunks::<4>();
    let values: Vec<f32> = values.iter().map(|value| f32::from_le_bytes(*value)).collect();
    let length = values.iter().map(|value| f64::from(*value).powi(2)).sum::<f64>().sqrt();
    let whole = rest.is_empty() && values.len() == width && (length - 1.0).abs() <= UNIT;
    if whole { Ok(values) } else { Err(Reason::VectorLane) }
}

/// A row by the place of its page in the list of the paths, and its score.
type Row = (usize, f64);

/// The path of each page with vectors, and the scores of all rows for each of `queries`.
fn scored(reader: &Reader, sidecar: &Connection, queries: &[Vec<f32>]) -> Result<(Vec<String>, Vec<Vec<Row>>), Reason> {
    let fail = || reader.fail(Reason::StoreError);
    let mut statement = sidecar.prepare_cached("SELECT file_path, vector FROM chunks").map_err(fail())?;
    let mut rows = statement.query([]).map_err(fail())?;
    let (mut paths, mut places) = (Vec::new(), HashMap::new());
    let mut scores = vec![Vec::new(); queries.len()];
    let mut read = 0;
    while let Some(row) = rows.next().map_err(fail())? {
        read += 1;
        if read % STEP == 0 {
            reader.control.stop_reason().map_or(Ok(()), Err)?;
        }
        let path = row.get_ref(0).map_err(fail())?.as_str().map_err(|_| Reason::StoreError)?;
        let at = match places.get(path) {
            Some(at) => *at,
            None => {
                places.insert(path.to_owned(), paths.len());
                paths.push(path.to_owned());
                paths.len() - 1
            }
        };
        let blob = row.get_ref(1).map_err(fail())?.as_blob().map_err(|_| Reason::StoreError)?;
        for (query, scores) in queries.iter().zip(&mut scores) {
            let score = product(blob, query).filter(|score| score.is_finite()).ok_or(Reason::VectorLane)?;
            scores.push((at, f64::from(score)));
        }
    }
    Ok((paths, scores))
}

/// The best `most` rows of the pages that `admits` lets through. Refuses when rows that score alike leave open which
/// pages are among them.
fn first(mut rows: Vec<Row>, most: usize, admits: &mut impl FnMut(usize) -> Result<bool, Reason>) -> Result<Vec<Row>, Reason> {
    rows.sort_by(|one, other| other.1.total_cmp(&one.1));
    let mut taken: Vec<Row> = Vec::new();
    let mut open: Vec<usize> = Vec::new();
    for (at, score) in rows {
        // `taken` is full when this is not infinite.
        let last = if taken.len() < most { f64::NEG_INFINITY } else { taken.last().map_or(f64::INFINITY, |row| row.1) };
        if last - score > 2.0 * ERROR {
            break;
        }
        if admits(at)? {
            if taken.len() < most { taken.push((at, score)) } else { open.push(at) }
        }
    }
    if !open.is_empty() {
        // The rows in reach of the end change places with those behind it. That says nothing of a page which stands
        // among the best with another row.
        let last = taken.last().map_or(f64::INFINITY, |row| row.1);
        let edge = taken.partition_point(|row| row.1 - last > 2.0 * ERROR);
        let sure: HashSet<usize> = taken[..edge].iter().map(|row| row.0).collect();
        if open.iter().chain(taken[edge..].iter().map(|row| &row.0)).any(|at| !sure.contains(at)) {
            return Err(Reason::VectorLane);
        }
    }
    Ok(taken)
}

/// Python's `round(score, 4)`, when each value that the worker can have in place of `score` gives the same.
fn rounded(score: f64) -> Result<f64, Reason> {
    let round = |score: f64| format!("{score:.4}").parse::<f64>().map_err(|_| Reason::VectorLane);
    let (low, high) = (round(score - ERROR)?, round(score + ERROR)?);
    // A zero can come with a sign.
    if low.partial_cmp(&high) == Some(Ordering::Equal) && low != 0.0 { Ok(low) } else { Err(Reason::VectorLane) }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config() -> Config {
        Config { off: false, ready: true, rows: 10, words: 6, letters: 20, unspaced: vec![(0x3040, 0x309f)] }
    }

    #[test]
    fn a_page_is_cut_at_its_empty_lines() {
        let cut = |title: &str, body: &str| config().passages(title, body);
        let list = |texts: &[&str]| Ok(Some(texts.iter().map(|text| (*text).to_owned()).collect::<Vec<_>>()));
        assert_eq!(cut(" Tar ", "\n# Tar\n\n \n\nHot tar\n"), list(&["Tar\n\n# Tar", "Tar\n\nHot tar"]));
        assert_eq!(cut("", "Hot tar"), list(&["Hot tar"]));
        assert_eq!((cut("Tar", " \n"), cut("", "")), (list(&["Tar"]), list(&[])));
        // More words than a passage holds, in the text alone and with the title.
        assert_eq!((cut("", "a b c d e f g"), cut("Tar", "a b c d e f")), (Ok(None), Ok(None)));
        for body in ["aaaaaaaaaaaaaaaaaaaaaaaaa", "\u{3042} a a a a aaaaaaaaaaaaaaaa"] {
            assert_eq!(cut("Tar", body), Err(Reason::PageUnported));
        }
    }

    #[test]
    fn rows_that_score_alike_at_the_end_leave_the_pages_open() {
        let first = |rows: &[Row], most| first(rows.to_vec(), most, &mut |at| Ok(at != 9));
        let rows = [(1, 0.5), (9, 0.9), (0, 0.8), (2, 0.4), (3, 0.4 - 1.0e-7), (0, 0.4 - 2.0e-7)];
        assert_eq!(first(&rows, 2), Ok(vec![(0, 0.8), (1, 0.5)]));
        assert_eq!(first(&rows, 3), Err(Reason::VectorLane));
        assert_eq!(first(&rows, 5).map(|rows| rows.len()), Ok(5));
        // Every row at the end is of a page that stands there already.
        assert_eq!(first(&[(0, 0.8), (0, 0.4), (0, 0.4)], 2).map(|rows| rows.len()), Ok(2));
    }

    #[test]
    fn a_score_near_an_edge_of_the_rounding_goes_back() {
        assert_eq!(rounded(0.812_34), Ok(0.8123));
        assert_eq!(rounded(-0.812_36), Ok(-0.8124));
        for score in [0.812_35, 0.812_350_5, 0.0, -0.000_01] {
            assert_eq!(rounded(score), Err(Reason::VectorLane), "{score}");
        }
    }

    #[test]
    fn only_a_whole_vector_of_length_one_is_compared() {
        let blob = |values: &[f32]| values.iter().flat_map(|value| value.to_le_bytes()).collect::<Vec<u8>>();
        assert_eq!(vector(&blob(&[0.6, 0.8]), 2), Ok(vec![0.6, 0.8]));
        for (values, width) in [(vec![0.6, 0.8], 3), (vec![0.6, 0.9], 2), (vec![f32::NAN, 0.8], 2)] {
            assert_eq!(vector(&blob(&values), width), Err(Reason::VectorLane));
        }
    }
}
