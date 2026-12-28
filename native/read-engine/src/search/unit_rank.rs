//! Ranks the units of the asked categories and kinds (`find._find_semantic_units` with an exact filter). Python scores
//! every one of them, so this reads them all, and of each only what decides whether it counts and where it stands: its
//! labels, its page's filters and status, its words and its vector. What only a hit shows is for `unit_hit.rs` to judge.

use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};
use std::rc::Rc;

use rusqlite::types::Value as Sql;
use rusqlite::{params, params_from_iter, Connection, OptionalExtension};

use crate::json::J;
use crate::protocol::Reason;
use crate::resident::matrix;
use crate::store::Control;

use super::filters::Filters;
use super::rank::{self, Config};
use super::ties::NEAR;
use super::unit_hit::{carried, further, quoted, shadowed, Units};
use super::units;

/// Different scores by words this close can stand in either order: Python may round a sum of logarithms otherwise.
const SAME: f64 = 1.0e-12;

/// What the units are read for.
pub enum Pass<'n> {
    /// A ranking (`find._find_semantic_units`), which leaves out what a heading's text holds. With the words of the units
    /// that only the asked project keeps out, when these are asked for.
    Ranks(Option<&'n [String]>),
    /// The numbers of their categories (`lexstore._unit_counts`), which count what a heading's text holds too.
    Counts,
}

/// A unit of the asked categories and kinds.
pub struct Member<'m> {
    pub rowid: i64,
    pub path: &'m Rc<str>,
    /// Its place on the page.
    pub order: i64,
    key: &'m str,
    hash: &'m str,
    generation: &'m str,
    /// What its labels mean on its page, the main one first.
    pub categories: &'m [Result<String, Reason>],
    /// Its words, as Python cut them, when the search ranks it.
    pub stems: Option<&'m str>,
    /// Whether only the asked project keeps it out, and it holds every one of the words that were probed.
    pub unfiled: bool,
}

/// The page whose units are read.
struct Reading {
    page: units::Page,
    /// The reference that its units carry.
    own: String,
    carried: HashSet<String>,
    /// The names that more than one unit has: none of these has an address, and Python leaves them all out.
    doubled: HashSet<String>,
    /// Whether the search ranks its units.
    passes: bool,
    /// Whether it belongs to no project and passes every other filter.
    unfiled: bool,
    /// Where the next unit probably stands.
    next: usize,
    /// Whether one of its units counted.
    met: bool,
}

impl Units<'_> {
    /// Hands `take` the units in `scope` of the asked categories and kinds, in the order of the store. A count gets only
    /// those that pass the filters.
    pub fn members(
        &self,
        scope: &str,
        filters: &Filters,
        pass: Pass,
        mut take: impl FnMut(Member) -> Result<(), Reason>,
    ) -> Result<(), Reason> {
        let lost = |error| self.reader.fail(Reason::StoreError)(error);
        let (ordered, proposed) = self.asked.labels.rows(scope, None);
        let (counts, probe) = match pass {
            Pass::Ranks(probe) => (false, probe),
            Pass::Counts => (true, None),
        };
        let needles = probe.unwrap_or_default();
        let stemmed = if counts { "NULL" } else { "(SELECT stemmed FROM unit_fts WHERE rowid = u.rowid)" };
        let probed = format!("{}{}", i32::from(probe.is_some()), " AND instr(lower(u.content), ?) > 0".repeat(needles.len()));
        let sql = format!(
            "SELECT u.rowid, u.parent_path, u.source_order, u.unit_ref, u.category, u.parent_source_hash, u.parent_generation,
                    {stemmed}, {probed}, {}
             FROM ({ordered}) candidates CROSS JOIN semantic_units u ON u.rowid = candidates.rowid",
            further(&self.schema)
        );
        let mut statement = self.reader.conn.prepare(&sql).map_err(lost)?;
        let values = needles.iter().cloned().map(Sql::Text).chain(proposed);
        let mut rows = statement.query(params_from_iter(values)).map_err(lost)?;
        let mut open: Option<(Rc<str>, Option<Reading>)> = None;
        // The addresses so far, and which texts of a page an id has had.
        let (mut held, mut texts) = (HashSet::new(), HashSet::new());
        while let Some(row) = rows.next().map_err(lost)? {
            self.reader.control.stop_reason().map_or(Ok(()), Err)?;
            let text = |at: usize| -> rusqlite::Result<&str> { Ok(row.get_ref(at)?.as_str()?) };
            let path = text(1).map_err(lost)?;
            if open.as_ref().is_none_or(|(known, _)| &**known != path) {
                open = Some((Rc::from(path), self.reading(path, filters, probe.is_some())?));
            }
            let Some((path, Some(reading))) = &mut open else { continue };
            let path: &Rc<str> = path;
            let (key, hash) = (text(3).map_err(lost)?, text(5).map_err(lost)?);
            if reading.page.source.as_deref() != Some(hash) {
                return Err(Reason::DerivationBehind);
            }
            let count = reading.page.units.len();
            let place = (0..count).map(|step| (reading.next + step) % count).find(|at| reading.page.units[*at].key == key);
            let Some(place) = place else { continue };
            reading.next = place + 1;
            let unit = &reading.page.units[place];
            let (kind, categories) =
                self.meant(unit, row.get(4).map_err(lost)?, row.get(9).map_err(self.reader.fail(Reason::RowsOutdated))?)?;
            if !self.holds(kind, &categories)? {
                continue;
            }
            let carried = !counts && reading.carried.contains(key);
            let stands = reading.passes && !carried;
            let unfiled = reading.unfiled && !carried && row.get(8).map_err(lost)?;
            if let Some(anchor) = &unit.anchor {
                if reading.doubled.contains(anchor) {
                    continue;
                }
                if !self.schema.aliases {
                    return Err(Reason::StoreError);
                }
                let reference = format!("{}#{}", reading.own, quoted(anchor));
                if shadowed(self.reader, path, &reading.own, anchor, &reference)? {
                    continue;
                }
                // Two pages under one id can give their units one address.
                if (stands || unfiled) && !held.insert(reference) {
                    return Err(Reason::PageUnported);
                }
            }
            // Two copies of a page under one id give their units one address each.
            if !reading.met && !texts.insert((reading.own.clone(), hash.to_owned())) {
                return Err(Reason::PageUnported);
            }
            reading.met = true;
            if counts && !stands {
                continue;
            }
            let stems = row.get_ref(7).map_err(lost)?.as_str_or_null().map_err(|_| Reason::RowsOutdated)?;
            if stands && stems.is_none() && !counts {
                return Err(Reason::RowsOutdated);
            }
            take(Member {
                rowid: row.get(0).map_err(lost)?,
                path,
                order: row.get(2).map_err(lost)?,
                key,
                hash,
                generation: text(6).map_err(lost)?,
                categories: &categories,
                stems: stems.filter(|_| stands),
                unfiled,
            })?;
        }
        Ok(())
    }

    /// The page at `path`, or None for one that recall never returns.
    fn reading(&self, path: &str, filters: &Filters, probed: bool) -> Result<Option<Reading>, Reason> {
        let Self { reader, pages, .. } = *self;
        if !pages.recalled(path)? {
            return Ok(None);
        }
        let structure: Option<Option<String>> = reader
            .conn
            .prepare_cached(
                "SELECT structure_json FROM pages WHERE path = ? AND ranking_json IS NOT NULL AND eligibility_view_json IS NOT NULL",
            )
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
            .map_err(reader.fail(Reason::StoreError))?;
        let structure = structure.flatten().ok_or(Reason::RowsOutdated)?;
        let page = units::of_text(&structure, self.units, reader.parser_version())?.ok_or(Reason::RowsOutdated)?;
        if page.source.as_ref() != Some(&pages.version(path)?) {
            return Err(Reason::DerivationBehind);
        }
        let shown = !pages.navigation(path);
        Ok(Some(Reading {
            own: page.parent_ref.clone().unwrap_or_else(|| crate::units::vault_ref(path)),
            carried: carried(&structure)?,
            doubled: doubled(&page),
            passes: shown && filters.parent(reader, path, false)?,
            unfiled: shown && probed && filters.parent(reader, path, true)?,
            next: 0,
            met: false,
            page,
        }))
    }
}

/// The names that more than one unit of `page` has.
fn doubled(page: &units::Page) -> HashSet<String> {
    let mut names = HashSet::new();
    let again = page.units.iter().filter_map(|unit| unit.anchor.as_ref()).filter(|name| !names.insert(*name));
    again.cloned().collect()
}

/// How often a word stands in the units.
struct Word {
    units: usize,
    /// The last unit that held it.
    last: usize,
    /// Its place among the asked words.
    asked: Option<usize>,
}

/// The words of the ranked units (`rank_bm25.BM25Okapi`), with each word at the place of its first use, in whose order
/// Python adds up its logarithms.
pub struct Corpus<'q> {
    asked: &'q [String],
    places: HashMap<String, usize>,
    words: Vec<Word>,
    lengths: Vec<usize>,
    /// How often each unit holds each asked word.
    counts: Vec<u32>,
}

impl<'q> Corpus<'q> {
    pub fn new(asked: &'q [String]) -> Corpus<'q> {
        Corpus { asked, places: HashMap::new(), words: Vec::new(), lengths: Vec::new(), counts: Vec::new() }
    }

    /// Adds a unit by its words, which one space separates.
    pub fn add(&mut self, stems: &str) {
        let (unit, start) = (self.lengths.len() + 1, self.counts.len());
        self.counts.resize(start + self.asked.len(), 0);
        let mut length = 0;
        for stem in stems.split(' ').filter(|stem| !stem.is_empty()) {
            length += 1;
            let place = match self.places.get(stem) {
                Some(place) => *place,
                None => {
                    let asked = self.asked.iter().position(|asked| asked == stem);
                    self.places.insert(stem.to_owned(), self.words.len());
                    self.words.push(Word { units: 0, last: 0, asked });
                    self.words.len() - 1
                }
            };
            let word = &mut self.words[place];
            if word.last != unit {
                (word.units, word.last) = (word.units + 1, unit);
            }
            if let Some(asked) = word.asked {
                self.counts[start + asked] += 1;
            }
        }
        self.lengths.push(length);
    }

    /// Hands `take` the score of each unit that holds an asked word.
    pub fn scores(&self, mut take: impl FnMut(usize, f64)) {
        if self.words.is_empty() || self.asked.is_empty() {
            return;
        }
        let size = self.lengths.len() as f64;
        let average = self.lengths.iter().sum::<usize>() as f64 / size;
        let rarity = |word: &Word| {
            let count = word.units as f64;
            (size - count + 0.5).ln() - (count + 0.5).ln()
        };
        let floor = 0.25 * (self.words.iter().map(rarity).sum::<f64>() / self.words.len() as f64);
        // A word that is asked twice counts twice, and `add` counted it under its first place.
        let asked: Vec<Option<(usize, f64)>> = self
            .asked
            .iter()
            .map(|stem| {
                let word = &self.words[*self.places.get(stem)?];
                let term = rarity(word);
                Some((word.asked?, if term < 0.0 { floor } else { term }))
            })
            .collect();
        for (unit, (length, counts)) in self.lengths.iter().zip(self.counts.chunks(self.asked.len())).enumerate() {
            let (mut holds, mut score) = (false, 0.0);
            for (at, weight) in asked.iter().flatten() {
                if counts[*at] > 0 {
                    holds = true;
                    let count = f64::from(counts[*at]);
                    score += weight * (count * 2.5 / (count + 1.5 * (0.25 + 0.75 * *length as f64 / average)));
                }
            }
            if holds {
                take(unit, score);
            }
        }
    }
}

/// The units' vectors (`EmbeddingIndex.search_semantic_units`). A search within a few categories reads theirs one by one,
/// and one among all units reads them all.
pub struct Vectors<'a> {
    pub sidecar: &'a Connection,
    pub query: &'a [f32],
    /// The pages whose vectors the store does not vouch for.
    pub withheld: HashSet<String>,
    pub parser: i64,
    pub control: &'a Control,
    /// The pages whose records were found in order.
    pub proven: HashSet<String>,
}

/// The row of a unit's vector.
pub struct Held {
    pub path: String,
    pub key: String,
    pub generation: String,
    pub hash: String,
    /// Whether the running parser cut the unit.
    pub parsed: bool,
}

impl Vectors<'_> {
    fn lost(&self) -> impl Fn(rusqlite::Error) -> Reason + '_ {
        move |_| self.control.stop_reason().unwrap_or(Reason::StoreError)
    }

    /// How near each vector stands to the query, with its row, the nearest first.
    pub fn nearest(&self) -> Result<Vec<(f32, i64)>, Reason> {
        let lost = self.lost();
        let mut statement =
            self.sidecar.prepare("SELECT rowid, parent_path, vector FROM semantic_unit_vectors").map_err(&lost)?;
        let mut rows = statement.query([]).map_err(&lost)?;
        let mut near: Vec<(f32, i64)> = Vec::new();
        while let Some(row) = rows.next().map_err(&lost)? {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            let read = || -> rusqlite::Result<_> { Ok((row.get::<_, i64>(0)?, row.get_ref(1)?.as_str()?, row.get_ref(2)?.as_blob()?)) };
            let (at, path, vector) = read().map_err(&lost)?;
            if self.withheld.contains(path) {
                continue;
            }
            near.push((matrix::product(vector, self.query).filter(|score| !score.is_nan()).ok_or(Reason::VectorLane)?, at));
        }
        near.sort_unstable_by(|(one, a), (other, b)| other.total_cmp(one).then(a.cmp(b)));
        Ok(near)
    }

    pub fn held(&self, at: i64) -> Result<Held, Reason> {
        self.sidecar
            .prepare_cached(
                "SELECT parent_path, unit_key, parent_generation, parent_source_hash, parser_version = ? \
                 FROM semantic_unit_vectors WHERE rowid = ?",
            )
            .and_then(|mut statement| {
                statement.query_row([self.parser, at], |row| {
                    Ok(Held { path: row.get(0)?, key: row.get(1)?, generation: row.get(2)?, hash: row.get(3)?, parsed: row.get(4)? })
                })
            })
            .map_err(self.lost())
    }

    /// Refuses where the record that Python admits a page by is of another text than the store's.
    pub fn vouch(&mut self, path: &str, generation: &str, hash: &str) -> Result<(), Reason> {
        if self.proven.contains(path) {
            return Ok(());
        }
        // `embedding_index.coverage_record`, written without spaces.
        let marks = [("parent_generation", generation), ("parent_source_hash", hash)];
        let [generation, hash] = marks.map(|(name, value)| format!("\"{name}\":\"{value}\""));
        let proven = self
            .sidecar
            .prepare_cached("SELECT EXISTS(SELECT 1 FROM meta WHERE key = ? AND instr(value, ?) > 0 AND instr(value, ?) > 0)")
            .and_then(|mut statement| {
                statement.query_row([format!("{COVERAGE}{path}"), generation, hash], |row| row.get::<_, bool>(0))
            })
            .map_err(self.lost())?;
        if !proven {
            return Err(Reason::VectorsBehind);
        }
        self.proven.insert(path.to_owned());
        Ok(())
    }

    /// How near a unit stands to the query, or None for one without a vector. Refuses where the vector, or the record that
    /// Python admits its page by, is of another text than the store's.
    pub fn score(&mut self, unit: &Member) -> Result<Option<f32>, Reason> {
        let path = &**unit.path;
        if self.withheld.contains(path) {
            return Ok(None);
        }
        let found: Option<(Option<f32>, bool)> = self
            .sidecar
            .prepare_cached(
                "SELECT vector, parent_generation = ? AND parent_source_hash = ? AND parser_version = ? \
                 FROM semantic_unit_vectors WHERE parent_path = ? AND unit_key = ?",
            )
            .and_then(|mut statement| {
                let wanted = params![unit.generation, unit.hash, self.parser, path, unit.key];
                statement
                    .query_row(wanted, |row| Ok((matrix::product(row.get_ref(0)?.as_blob()?, self.query), row.get(1)?)))
                    .optional()
            })
            .map_err(self.lost())?;
        let Some((score, current)) = found else { return Ok(None) };
        if !current {
            return Err(Reason::VectorsBehind);
        }
        self.vouch(path, unit.generation, unit.hash)?;
        score.map(Some).ok_or(Reason::VectorLane)
    }
}

/// `embedding_index.COVERAGE_PREFIX`.
const COVERAGE: &str = "occurrence_coverage:";

/// What decides the place of a ranked unit.
pub struct Standing {
    pub rowid: i64,
    pub path: Rc<str>,
    pub order: i64,
    pub superseded: bool,
    /// Its score by words, when it holds one of them.
    pub words: Option<f64>,
    /// How near it stands to the query, when it has a vector.
    pub vector: Option<f32>,
}

impl Standing {
    /// The order of two units with one score.
    fn before(&self, other: &Standing) -> Ordering {
        self.path.cmp(&other.path).then(self.order.cmp(&other.order))
    }
}

/// A place in one lane, from 0, and the first and the last that the unit can have there.
#[derive(Clone, Copy)]
struct Place {
    at: usize,
    first: usize,
    last: usize,
}

/// The place of each unit in the lane of its `score`. Neighbours at most `near` apart can stand in either order; where
/// `exact`, equal ones cannot.
fn places(units: &[Standing], score: impl Fn(&Standing) -> Option<f64>, near: f64, exact: bool) -> Vec<Option<Place>> {
    let mut lane: Vec<(usize, f64)> = units.iter().enumerate().filter_map(|(at, unit)| Some((at, score(unit)?))).collect();
    lane.sort_by(|(a, x), (b, y)| y.total_cmp(x).then_with(|| units[*a].before(&units[*b])));
    let mut places = vec![None; units.len()];
    let mut first = 0;
    for group in lane.chunk_by(|(_, one), (_, next)| one - next <= near) {
        let end = first + group.len();
        let sure = exact && group.iter().all(|(_, score)| *score == group[0].1);
        for (at, (unit, _)) in (first..end).zip(group) {
            places[*unit] = Some(if sure { Place { at, first: at, last: at } } else { Place { at, first, last: end - 1 } });
        }
        first = end;
    }
    places
}

/// A ranked unit, with its place from 1 and its score in each lane that has it.
pub struct Placed {
    pub rowid: i64,
    words: Option<(usize, f64)>,
    vector: Option<(usize, f32)>,
    /// Whether no other order of close scores gives it other places.
    pub sure: bool,
}

impl Placed {
    /// `SemanticUnitHit.signals`, with its places in the order that the engine found.
    pub fn signals(&self) -> Result<J, Reason> {
        let mut signals = Vec::new();
        for (names, lane) in [
            (["bm25_rank", "bm25_score"], self.words),
            (["vector_rank", "vector_score"], self.vector.map(|(rank, score)| (rank, f64::from(score)))),
        ] {
            if let Some((rank, score)) = lane {
                let rounded = format!("{score:.6}").parse().map_err(|_| Reason::StoreError)?;
                signals.extend([(names[0], J::Int(rank as i64)), (names[1], J::Float(rounded))]);
            }
        }
        Ok(J::obj(signals))
    }
}

/// `find._unit_rank_score`.
pub fn tuned(score: f64, superseded: bool, penalty: f64) -> f64 {
    match superseded {
        false => score,
        true if score >= 0.0 => score * penalty,
        true => score / penalty,
    }
}

/// The best `depth` of `units` in the order of the reply (`final_ranking` in `find._find_semantic_units`). `weights` are
/// those of the lanes by meaning and by words, and that by which the words of a unit without a vector stand in for it.
/// Refuses where scores too close to tell apart leave that order open.
pub fn best(units: &[Standing], weights: [f64; 3], config: &Config, depth: usize) -> Result<Vec<Placed>, Reason> {
    struct Ranked {
        unit: usize,
        score: f64,
        /// The least and the most that Python can make of the score.
        low: f64,
        high: f64,
    }
    let words = places(units, |unit| unit.words, SAME, true);
    let vectors = places(units, |unit| unit.vector.map(f64::from), f64::from(NEAR), false);
    let by_vector = vectors.iter().any(Option::is_some);
    let fused = by_vector && words.iter().any(Option::is_some);
    let votes = |word: Option<usize>, vector: Option<usize>| {
        let mut sum = vector.map_or(0.0, |at| rank::vote(weights[0], at, config));
        if let Some(at) = word {
            sum += rank::vote(weights[1], at, config);
            if vector.is_none() {
                sum += rank::borrowed(weights[2], at, config);
            }
        }
        sum
    };
    let mut ranked: Vec<Ranked> = Vec::new();
    for (at, unit) in units.iter().enumerate() {
        let (word, vector) = (words[at], vectors[at]);
        let (score, low, high) = match (unit.vector, unit.words) {
            (None, None) => continue,
            _ if fused => {
                let of = |place: fn(Place) -> usize| votes(word.map(place), vector.map(place));
                (of(|place| place.at), of(|place| place.last), of(|place| place.first))
            }
            (Some(score), _) => {
                let (score, half) = (f64::from(score), f64::from(NEAR) / 2.0);
                (score, score - half, score + half)
            }
            (_, Some(score)) => (score, score, score),
        };
        let tuned = |score| tuned(score, unit.superseded, config.superseded_penalty);
        ranked.push(Ranked { unit: at, score: tuned(score), low: tuned(low), high: tuned(high) });
    }
    ranked.sort_by(|a, b| {
        let (one, other) = (&units[a.unit], &units[b.unit]);
        b.score.total_cmp(&a.score).then(one.superseded.cmp(&other.superseded)).then_with(|| one.before(other))
    });
    let (slack, doubt) = if by_vector { (0.0, Reason::VectorLane) } else { (SAME, Reason::UnitSearchUnported) };
    for (at, one) in ranked.iter().enumerate().take(depth) {
        let sure = |other: &Ranked| {
            one.low - other.high > slack || (one.low == one.high && other.low == other.high && one.low == other.low)
        };
        if !ranked[at + 1..].iter().all(sure) {
            return Err(doubt);
        }
    }
    let stated = |place: Option<Place>| place.is_none_or(|place| place.first == place.last);
    let placed = ranked.iter().take(depth).map(|one| {
        let (unit, word, vector) = (&units[one.unit], words[one.unit], vectors[one.unit]);
        Placed {
            rowid: unit.rowid,
            words: word.zip(unit.words).map(|(place, score)| (place.at + 1, score)),
            vector: vector.zip(unit.vector).map(|(place, score)| (place.at + 1, score)),
            sure: stated(word) && stated(vector),
        }
    });
    Ok(placed.collect())
}

#[cfg(test)]
mod tests {
    use super::super::rank::tests::config;
    use super::*;

    fn unit(order: i64, words: Option<f64>, vector: Option<f32>) -> Standing {
        Standing { rowid: order, path: Rc::from("page"), order, superseded: false, words, vector }
    }

    fn rows(units: &[Standing], depth: usize) -> Result<Vec<i64>, Reason> {
        Ok(best(units, [1.0; 3], &config(), depth)?.into_iter().map(|placed| placed.rowid).collect())
    }

    /// Catches an order that Python need not give: two units whose vectors stand too close decide the reply only where
    /// their places can change it.
    #[test]
    fn close_vectors_refuse_only_where_they_decide_the_order() {
        let close = 0.5 + NEAR / 2.0;
        let units = [unit(0, None, Some(0.9)), unit(1, None, Some(close)), unit(2, None, Some(0.5)), unit(3, None, Some(0.1))];
        assert_eq!(rows(&units, 1), Ok(vec![0]));
        assert_eq!(rows(&units, 2), Err(Reason::VectorLane));
        // The words put one of them so far ahead that no order of the two vectors matters, but its place stays open.
        let units = [unit(0, Some(3.0), Some(0.5)), unit(1, None, Some(close)), unit(2, Some(1.0), Some(0.1))];
        let placed = best(&units, [1.0; 3], &config(), 1).unwrap();
        assert_eq!((placed[0].rowid, placed[0].sure), (0, false));
    }

    /// Catches a unit without a vector that sinks below one that both lanes put last.
    #[test]
    fn a_unit_without_a_vector_stands_by_its_words_in_both_lanes() {
        let units = [unit(0, Some(3.0), None), unit(1, Some(2.0), Some(0.2)), unit(2, None, Some(0.3)), unit(3, None, None)];
        assert_eq!(rows(&units, 4), Ok(vec![0, 1, 2]));
        // Among all units such a one is not among the nearest, and its words count once.
        let ranked = best(&units, [1.0, 1.0, 0.0], &config(), 4).unwrap();
        assert_eq!(ranked.iter().map(|placed| placed.rowid).collect::<Vec<_>>(), [1, 0, 2]);
    }
}
