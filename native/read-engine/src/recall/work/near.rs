//! The pages that the turn's vector leads to (`working_set._resident_vector_paths`), and whether a recording that a
//! page cites would say more (`recall_recording.choose`).

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex, Weak};

use rusqlite::{params_from_iter, OptionalExtension};
use serde::Deserialize;

use crate::protocol::Reason;
use crate::recall::band::Scores;
use crate::recall::catalogue::World;
use crate::recall::leads::Meaning;
use crate::recall::Recall;
use crate::resident::matrix::{Matrix, ROUNDING};
use crate::search::graph::arrangements;
use crate::search::links::Links;
use crate::search::semantic::listed;
use crate::search::ties::NEAR;

use super::ordering::selects;

/// More orders of pages that score alike than this cost more than Python's own answer.
const ORDERS: usize = 24;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The media whose pages hold a transcript of speech (`media_engines.SPEECH_KINDS`).
    speech: HashSet<String>,
    /// The keys of the note types whose pages may carry a recording's line (`note_types.ranks_as_compiled`): the
    /// compiled ones and Entities.
    carriers: HashSet<String>,
    /// The front matter fields that name a page's Sources (`epistemic_graph.source_fields`).
    sources: Vec<String>,
}

/// A page that the turn's vector leads to.
#[derive(Debug)]
struct Near {
    path: String,
    /// The score of its best row.
    score: f32,
}

/// What the turn's vector says of the pages (`recall_recording.Reading`): each one that beats chance, best first,
/// with the score of its best row.
pub struct Reading {
    /// Those that may lead.
    leads: Vec<Near>,
    /// The others.
    beside: Vec<Near>,
    /// Whether the rows of the pages that may lead are enough to tell chance.
    judged: bool,
}

impl Reading {
    /// None when no page that may lead has a row.
    pub fn of(recall: &Recall, meaning: &Meaning) -> Result<Option<Reading>, Reason> {
        let world = &recall.world;
        let rows = rows(&meaning.matrix, world);
        // Python encodes the turn before it knows of a row, and the choice of profiles reads that vector.
        meaning.vector()?;
        if rows.is_empty() {
            return Ok(None);
        }
        let mut scores = Scores {
            rough: meaning.scores()?,
            loose: f64::from(ROUNDING),
            exact: &mut |at| meaning.exact(at, recall.control),
        };
        let cleared = recall.frame.leads.band().cleared_over(&mut scores, &rows)?;
        let judged = cleared.is_some();
        let mut pages: HashMap<Arc<str>, f32> = HashMap::new();
        for (at, score) in cleared.unwrap_or_default() {
            let best = pages.entry(meaning.matrix.row(at, score).path).or_insert(score);
            *best = best.max(score);
        }
        let mut pages: Vec<Near> =
            pages.into_iter().map(|(path, score)| Near { path: path.to_string(), score }).collect();
        pages.sort_unstable_by(|one, other| other.score.total_cmp(&one.score).then_with(|| one.path.cmp(&other.path)));
        let (leads, beside) = pages.into_iter().partition(|page| world.carriers.contains_key(page.path.as_str()));
        Ok(Some(Reading { leads, beside, judged }))
    }

    /// The best `most` pages that may lead, in every order in which the worker may hold them.
    pub fn orders(&self, most: usize) -> Result<Vec<Vec<&str>>, Reason> {
        orders(&self.leads, most)
    }

    /// How many of the pages that may lead score higher, at least and at most.
    fn ahead(&self, score: f32) -> (usize, usize) {
        let above = |than: f32| self.leads.partition_point(|lead| lead.score > than);
        (above(score + NEAR), above(score - NEAR))
    }
}

/// The worker's scores and these may differ in the last bits, so pages that score alike here may stand either way there.
/// So may two pages with one vector: the worker's sum for a row depends on the place of that row.
fn orders(ranked: &[Near], most: usize) -> Result<Vec<Vec<&str>>, Reason> {
    let mut orders: Vec<Vec<&str>> = vec![Vec::new()];
    let mut at = 0;
    while at < ranked.len().min(most) {
        let mut end = at + 1;
        while end < ranked.len() && ranked[end - 1].score - ranked[end].score <= NEAR {
            end += 1;
        }
        let alike: Vec<usize> = (at..end).collect();
        let room = alike.len().min(most - at);
        let more = |ways: usize, taken: usize| Some(ways * (alike.len() - taken)).filter(|ways| *ways <= ORDERS);
        if (0..room).try_fold(orders.len(), more).is_none() {
            return Err(Reason::VectorLane);
        }
        let mut longer = Vec::new();
        for order in &orders {
            for standing in arrangements(&alike, room) {
                let mut order = order.clone();
                order.extend(standing.into_iter().map(|at| ranked[at].path.as_str()));
                longer.push(order);
            }
        }
        (orders, at) = (longer, end);
    }
    Ok(orders)
}

/// The places of the rows of the pages that may lead. They stay the same until a commit.
fn rows(matrix: &Arc<Matrix>, world: &Arc<World>) -> Arc<[usize]> {
    type Known = Option<(Weak<Matrix>, Weak<World>, Arc<[usize]>)>;
    static KNOWN: Mutex<Known> = Mutex::new(None);
    let mut known = KNOWN.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some((of, under, rows)) = &*known {
        let same = of.upgrade().is_some_and(|of| Arc::ptr_eq(&of, matrix))
            && under.upgrade().is_some_and(|under| Arc::ptr_eq(&under, world));
        if same {
            return rows.clone();
        }
    }
    let leading = matrix.spans().filter(|(path, _)| world.carriers.contains_key(*path));
    let rows: Arc<[usize]> = leading.flat_map(|(_, rows)| rows).collect();
    *known = Some((Arc::downgrade(matrix), Arc::downgrade(world), rows.clone()));
    rows
}

/// `recall_recording.choose` reports a failed lane when the graph cannot answer.
pub const READ_FAILED: &str = "read_failed";

/// What the reply reports of the recordings, for a task that leads to these pages.
pub struct Recordings<'a, 'r> {
    pub recall: &'a Recall<'r>,
    pub rules: &'a Rules,
    /// Whether the turn slice serves this page already.
    pub sliced: &'a dyn Fn(&str) -> bool,
    /// How many pages may lead, and how many of those that may not are looked at.
    pub limit: usize,
    pub depth: usize,
}

impl Recordings<'_, '_> {
    /// The outcome of `recall_recording.choose`. A recording that would carry a passage into the reply refuses.
    pub fn outcome(
        &self,
        meaning: Option<&Meaning>,
        reading: Option<&Reading>,
        leads: &[String],
        brought: &mut Option<String>,
    ) -> Result<&'static str, Reason> {
        let (Some(meaning), Some(reading)) = (meaning, reading) else { return Ok("dense_unavailable") };
        if self.cited(meaning, leads)? {
            return Ok("left_out");
        }
        if !reading.judged {
            return Ok("dense_unavailable");
        }
        let qualified = self.qualified(reading)?;
        if qualified.is_empty() {
            return Ok("none_qualified");
        }
        // Python consults the graph only after qualification. A disabled index cannot establish a citation.
        if !self.recall.search.graph.enabled {
            return Ok(READ_FAILED);
        }
        let citing = self.citing(&qualified)?;
        let mut sliced = false;
        for (at, recording) in qualified.iter().enumerate() {
            let Some(pages) = citing.get(&recording.path) else { continue };
            let mut available = pages.iter().filter(|page| !(self.sliced)(page)).peekable();
            if available.peek().is_none() {
                sliced = true;
                continue;
            }
            // The first servable recording wins. Rounding must not choose another carrier.
            for next in &qualified[at + 1..] {
                if recording.score - next.score <= NEAR && citing.contains_key(&next.path) {
                    return Err(Reason::VectorLane);
                }
            }
            self.untimed(meaning, &recording.path)?;
            if !leads.iter().any(|lead| pages.contains(lead) && !(self.sliced)(lead)) {
                // Discovery adds the carrier even when compilation finds no timed line to seat.
                let mut ranked = Vec::new();
                for page in available {
                    let score = meaning.best(page, self.recall.control)?.unwrap_or(f32::NEG_INFINITY);
                    ranked.push((score, page));
                }
                ranked.sort_by(|(a, x), (b, y)| b.total_cmp(a).then(x.cmp(y)));
                if let [(a, _), (b, _), ..] = ranked.as_slice() {
                    // With no vectors Python uses the path alone.
                    if a.is_finite() && a - b <= NEAR {
                        return Err(Reason::VectorLane);
                    }
                }
                *brought = Some(ranked.first().ok_or(Reason::EntryMissing)?.1.clone());
            }
            return Ok("left_out");
        }
        Ok(if sliced { "left_out" } else { "not_cited" })
    }

    /// `Passage.of` requires a digit after the opening bracket, whichever chunk matched.
    fn untimed(&self, meaning: &Meaning, path: &str) -> Result<(), Reason> {
        let pages = self.recall.pages;
        if !pages.recalled(path)? || meaning.withheld(self.recall.reader)?.contains(path) {
            return Err(Reason::VectorsBehind);
        }
        let page = pages.page(path)?;
        let text = pages.stored(path, &page)?.extracted.unwrap_or_default();
        if text.split('[').skip(1).any(|rest| rest.starts_with(char::is_numeric)) {
            return Err(Reason::NotPorted);
        }
        Ok(())
    }

    /// Whether `_from_leads` chose a recording that cannot carry a passage.
    fn cited(&self, meaning: &Meaning, leads: &[String]) -> Result<bool, Reason> {
        let Recall { reader, pages, frame, .. } = self.recall;
        let links = Links::new(reader, pages.silence()?, pages.behind()?, pages.passages).with_files();
        let recorded = |path: &str| -> Result<bool, Reason> {
            Ok(!meaning.matrix.span(path).is_empty() && pages.speaks(path)? && self.recorded(path)?)
        };
        for lead in leads {
            // A collection's manifest is compiled from nothing.
            if (self.sliced)(lead)
                || pages.in_layer(lead)?
                || !selects(&self.rules.carriers, pages.page(lead)?.page_type.as_deref())?
            {
                continue;
            }
            let (mut rows, mut best) = (0, f32::NEG_INFINITY);
            let mut candidates = Vec::new();
            for path in listed(&links, &self.rules.sources, lead, recorded)? {
                if !recorded(&path)? {
                    continue;
                }
                let span = meaning.matrix.span(&path);
                candidates.push(path);
                rows += span.len();
                best = meaning.scores()?[span].iter().copied().fold(best, f32::max);
            }
            let passes = frame.leads.band().may_pass(meaning.scores()?, f64::from(ROUNDING), rows, best)?;
            if passes == Some(true) {
                for path in &candidates {
                    self.untimed(meaning, path)?;
                }
                // Beating chance among all rows proves a win among the lead's smaller set of choices.
                // A possible win on the lower threshold alone still needs the worker's judgement.
                let mut scores = Scores {
                    rough: meaning.scores()?,
                    loose: f64::from(ROUNDING),
                    exact: &mut |at| meaning.exact(at, self.recall.control),
                };
                let cleared = frame.leads.band().cleared(&mut scores)?.unwrap_or_default();
                if cleared.iter().any(|(at, _)| candidates.iter().any(|path| meaning.matrix.span(path).contains(at))) {
                    return Ok(true);
                }
                return Err(Reason::NotPorted);
            }
        }
        Ok(false)
    }

    /// Whether the page is the transcript of a recording.
    fn recorded(&self, path: &str) -> Result<bool, Reason> {
        let Recall { reader, .. } = self.recall;
        let kind: Option<String> = reader
            .conn
            .prepare_cached("SELECT json_extract(ranking_json, '$.media_type') FROM pages WHERE path = ? AND in_kb = 1")
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
            .map_err(reader.fail(Reason::StoreError))?
            .flatten();
        Ok(kind.is_some_and(|kind| self.rules.speech.contains(&kind)))
    }

    /// The recordings that rank among the pages that may lead, as if they could.
    fn qualified<'a>(&self, reading: &'a Reading) -> Result<Vec<&'a Near>, Reason> {
        let (mut looked, mut after): (Vec<&Near>, Vec<&Near>) = (Vec::new(), Vec::new());
        for page in &reading.beside {
            let full = looked.len() == self.depth;
            if reading.ahead(page.score).0 >= self.limit
                || (full && looked.last().is_none_or(|last| last.score - page.score > NEAR))
            {
                break;
            }
            if self.recall.pages.speaks(&page.path)? {
                if full { after.push(page) } else { looked.push(page) }
            }
        }
        // Any page that scores alike may be the last one that is looked at. That matters for a recording alone.
        if let Some(next) = after.first() {
            for page in looked.iter().rev().take_while(|page| page.score - next.score <= NEAR).chain(&after) {
                if self.recorded(&page.path)? {
                    return Err(Reason::VectorLane);
                }
            }
        }
        let mut recordings: Vec<&Near> = Vec::new();
        for page in looked {
            if self.recorded(&page.path)? {
                recordings.push(page);
            }
        }
        let mut qualified = Vec::new();
        for page in recordings.iter().copied() {
            let Near { path, score } = page;
            let (least, most) = reading.ahead(*score);
            let before = |than: f32| recordings.iter().filter(|other| other.path != *path && other.score > than).count();
            if most + before(score - NEAR) < self.limit {
                qualified.push(page);
            } else if least + before(score + NEAR) < self.limit {
                return Err(Reason::VectorLane);
            }
        }
        Ok(qualified)
    }

    /// The notes that may lead and that name each of these pages in a source field (`epistemic_graph.naming_in_fields`).
    fn citing(&self, recordings: &[&Near]) -> Result<HashMap<String, HashSet<String>>, Reason> {
        let Recall { reader, pages, world, .. } = self.recall;
        let marks = |count: usize| vec!["?"; count].join(",");
        let sql = format!(
            "SELECT DISTINCT dst_key, source_path FROM graph_edges \
             WHERE dst_key IN ({}) AND origin = 'frontmatter' AND source_anchor IN ({})",
            marks(recordings.len()),
            marks(self.rules.sources.len()),
        );
        let values = recordings.iter().map(|page| format!("{FILE}{}", page.path)).chain(self.rules.sources.iter().cloned());
        let found: Vec<(String, String)> = reader
            .conn
            .prepare_cached(&sql)
            .and_then(|mut statement| {
                let rows = statement.query_map(params_from_iter(values), |row| Ok((row.get(0)?, row.get(1)?)))?;
                rows.collect()
            })
            .map_err(reader.fail(Reason::StoreError))?;
        let mut citing: HashMap<String, HashSet<String>> = HashMap::new();
        for (key, page) in found {
            let leads = world.carriers.contains_key(&page) && !pages.in_layer(&page)? && pages.recalled(&page)?;
            if leads && selects(&self.rules.carriers, pages.facts(&page)?.page_type.as_deref())? {
                let recording = key.strip_prefix(FILE).unwrap_or(&key).to_owned();
                citing.entry(recording).or_default().insert(page);
            }
        }
        Ok(citing)
    }
}

/// What a page's key in the graph starts with (`epistemic_graph._file_key`).
const FILE: &str = "file:";

#[cfg(test)]
mod tests {
    use super::*;

    /// Two scores that differ in a last bit stand either way in the worker, copies of one text too, so an answer that hangs
    /// on one order alone may not be the worker's.
    #[test]
    fn pages_that_score_alike_stand_in_each_order_that_the_worker_may_give_them() {
        let orders = |pages: &[(&str, f32)], most: usize| {
            let ranked: Vec<Near> =
                pages.iter().map(|(path, score)| Near { path: (*path).to_owned(), score: *score }).collect();
            let mut found: Vec<String> = orders(&ranked, most)?.iter().map(|order| order.concat()).collect();
            found.sort_unstable();
            Ok(found.join(" "))
        };
        let is = |orders: &str| Ok::<_, Reason>(orders.to_owned());
        assert_eq!(orders(&[("a", 0.9), ("b", 0.8), ("c", 0.7)], 2), is("ab"));
        assert_eq!(orders(&[("a", 0.9), ("b", 0.8), ("c", 0.8)], 3), is("abc acb"));
        // The pair stands across the cut, so either of them may be the last one.
        assert_eq!(orders(&[("a", 0.9), ("b", 0.8), ("c", 0.8)], 2), is("ab ac"));
        assert_eq!(orders(&[("a", 0.9), ("b", 0.9), ("c", 0.8), ("d", 0.8)], 4), is("abcd abdc bacd badc"));
        let alike = ["a", "b", "c", "d", "e"].map(|path| (path, 0.8));
        assert_eq!(orders(&alike, 5), Err(Reason::VectorLane));
        assert_eq!(orders(&alike, 1), is("a b c d e"));
        // Those after the cut turn nothing.
        assert_eq!(orders(&[&[("z", 0.9)], &alike[..]].concat(), 1), is("z"));
    }
}
