//! The pages that the turn's vector leads to (`working_set._resident_vector_paths`), and whether a recording that a
//! page cites would say more (`recall_recording.choose`).

use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::{Arc, Mutex, Weak};

use rusqlite::{params_from_iter, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use crate::protocol::Reason;
use crate::recall::band::Scores;
use crate::recall::catalogue::World;
use crate::recall::leads::Meaning;
use crate::recall::Recall;
use crate::resident::matrix::{Matrix, ROUNDING};
use crate::search::links::link;
use crate::search::query::space;
use crate::search::ties::NEAR;

use super::ordering;

/// More orders of pages that score alike than this cost more than Python's own answer.
const ORDERS: usize = 24;
/// Four vectors that score alike already stand in more orders than that.
const ALIKE: usize = 4;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The media whose pages hold a transcript of speech (`media_engines.SPEECH_KINDS`).
    speech: HashSet<String>,
    /// The front matter fields that name a page's Sources (`epistemic_graph.source_fields`).
    sources: Vec<String>,
}

/// A page that the turn's vector leads to.
#[derive(Debug)]
struct Near {
    path: String,
    /// The score of its best row.
    score: f32,
    /// Its rows that may be the best one: the worker's rounding decides between them.
    best: Vec<usize>,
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
        let mut pages: HashMap<Arc<str>, Vec<(usize, f32)>> = HashMap::new();
        for (at, score) in cleared.unwrap_or_default() {
            pages.entry(meaning.matrix.row(at, score).path).or_default().push((at, score));
        }
        let mut pages: Vec<Near> = pages
            .into_iter()
            .map(|(path, rows)| {
                let score = rows.iter().map(|(_, score)| *score).fold(f32::NEG_INFINITY, f32::max);
                let best = rows.into_iter().filter(|(_, other)| score - other <= NEAR).map(|(at, _)| at).collect();
                Near { path: path.to_string(), score, best }
            })
            .collect();
        pages.sort_unstable_by(|one, other| other.score.total_cmp(&one.score).then_with(|| one.path.cmp(&other.path)));
        let (leads, beside) = pages.into_iter().partition(|page| world.carriers.contains_key(page.path.as_str()));
        Ok(Some(Reading { leads, beside, judged }))
    }

    /// The best `most` pages that may lead, in every order in which the worker may hold them.
    pub fn orders(&self, recall: &Recall, meaning: &Meaning, most: usize) -> Result<Vec<Vec<&str>>, Reason> {
        orders(&self.leads, most, &mut |at| meaning.stored(at, recall.control))
    }

    /// How many of the pages that may lead score higher, at least and at most.
    fn ahead(&self, score: f32) -> (usize, usize) {
        let above = |than: f32| self.leads.partition_point(|lead| lead.score > than);
        (above(score + NEAR), above(score - NEAR))
    }
}

/// The worker's scores and these may differ in the last bits, so two vectors that score alike here may stand either way
/// there, or score the same. One vector has one score, whichever pages hold it, and pages of one score go by path.
fn orders<'a>(
    ranked: &'a [Near],
    most: usize,
    stored: &mut dyn FnMut(usize) -> Result<Vec<u8>, Reason>,
) -> Result<Vec<Vec<&'a str>>, Reason> {
    let mut orders: Vec<Vec<&str>> = vec![Vec::new()];
    let mut at = 0;
    while at < ranked.len().min(most) {
        let mut end = at + 1;
        while end < ranked.len() && ranked[end - 1].score - ranked[end].score <= NEAR {
            end += 1;
        }
        // The pages by the vectors that may give them their score.
        let mut kinds: Vec<(BTreeSet<Vec<u8>>, Vec<&str>)> = Vec::new();
        for page in &ranked[at..end] {
            let of = match end - at {
                1 => BTreeSet::new(),
                _ => page.best.iter().map(|at| stored(*at)).collect::<Result<_, _>>()?,
            };
            match kinds.iter().position(|(known, _)| *known == of) {
                Some(kind) => kinds[kind].1.push(&page.path),
                None if kinds.len() == ALIKE => return Err(Reason::VectorLane),
                None => kinds.push((of, vec![&page.path])),
            }
        }
        let all: Vec<usize> = (0..kinds.len()).collect();
        let mut longer = Vec::new();
        for order in &orders {
            for standing in standings(&all) {
                let mut order = order.clone();
                for level in standing {
                    let mut pages: Vec<&str> = level.iter().flat_map(|kind| &kinds[*kind].1).copied().collect();
                    pages.sort_unstable();
                    order.extend(pages);
                }
                order.truncate(most);
                if !longer.contains(&order) {
                    longer.push(order);
                }
            }
        }
        if longer.len() > ORDERS {
            return Err(Reason::VectorLane);
        }
        (orders, at) = (longer, end);
    }
    Ok(orders)
}

/// Every way to rank these when some of them may share a place.
fn standings(all: &[usize]) -> Vec<Vec<Vec<usize>>> {
    if all.is_empty() {
        return vec![Vec::new()];
    }
    let mut found = Vec::new();
    for chosen in 1..1usize << all.len() {
        let part = |first: bool| -> Vec<usize> {
            all.iter().enumerate().filter(|(at, _)| (chosen >> at & 1 == 1) == first).map(|(_, one)| *one).collect()
        };
        for mut standing in standings(&part(false)) {
            standing.insert(0, part(true));
            found.push(standing);
        }
    }
    found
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

/// What the reply reports of the recordings, for a task that leads to these pages.
pub struct Recordings<'a, 'r> {
    pub recall: &'a Recall<'r>,
    pub rules: &'a Rules,
    pub types: &'a ordering::Rules,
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
    ) -> Result<&'static str, Reason> {
        let (Some(meaning), Some(reading)) = (meaning, reading) else { return Ok("dense_unavailable") };
        self.cited(meaning, leads)?;
        if !reading.judged {
            return Ok("dense_unavailable");
        }
        let qualified = self.qualified(reading)?;
        if qualified.is_empty() {
            return Ok("none_qualified");
        }
        let citing = self.citing(&qualified)?;
        let mut sliced = false;
        for recording in &qualified {
            let Some(pages) = citing.get(recording) else { continue };
            if pages.iter().any(|page| !(self.sliced)(page)) {
                return Err(Reason::NotPorted);
            }
            sliced = true;
        }
        Ok(if sliced { "left_out" } else { "not_cited" })
    }

    /// `_from_leads`: refuses when a note that leads cites a recording of which a line may beat chance.
    fn cited(&self, meaning: &Meaning, leads: &[String]) -> Result<(), Reason> {
        let Recall { pages, frame, .. } = self.recall;
        for lead in leads {
            // A collection's manifest is compiled from nothing.
            if (self.sliced)(lead)
                || pages.in_layer(lead)
                || !self.types.compiled(pages.page(lead)?.page_type.as_deref())?
            {
                continue;
            }
            let (mut rows, mut best) = (0, f32::NEG_INFINITY);
            for path in self.named(lead)? {
                let span = meaning.matrix.span(&path);
                if span.is_empty() || !pages.speaks(&path)? || !self.recorded(&path)? {
                    continue;
                }
                rows += span.len();
                best = meaning.scores()?[span].iter().copied().fold(best, f32::max);
            }
            let passes = frame.leads.band().may_pass(meaning.scores()?, f64::from(ROUNDING), rows, best)?;
            if passes == Some(true) {
                return Err(Reason::NotPorted);
            }
        }
        Ok(())
    }

    /// `transcript_passages.cited_paths` of the links in a page's source fields.
    fn named(&self, page: &str) -> Result<HashSet<String>, Reason> {
        let Recall { reader, .. } = self.recall;
        let text = reader.stored_frontmatter(page)?.ok_or(Reason::PageUnported)?;
        let properties: Value = serde_json::from_str(&text).map_err(|_| Reason::PageUnported)?;
        let mut links = Vec::new();
        for field in &self.rules.sources {
            written(properties.get(field), &mut links);
        }
        let managed = &reader.state.vault.managed_prefix;
        let mut paths = HashSet::new();
        for link in links {
            let key = link.strip_suffix(".md").unwrap_or(&link).trim_matches(space).trim_matches('/');
            if !key.is_empty() {
                paths.insert(format!("{key}.md"));
                if !key.starts_with(managed.as_str()) {
                    paths.insert(format!("{managed}{key}.md"));
                }
            }
        }
        Ok(paths)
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
    fn qualified(&self, reading: &Reading) -> Result<Vec<String>, Reason> {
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
        for Near { path, score, .. } in recordings.iter().copied() {
            let (least, most) = reading.ahead(*score);
            let before = |than: f32| recordings.iter().filter(|other| other.path != *path && other.score > than).count();
            if most + before(score - NEAR) < self.limit {
                qualified.push(path.clone());
            } else if least + before(score + NEAR) < self.limit {
                return Err(Reason::VectorLane);
            }
        }
        Ok(qualified)
    }

    /// The notes that may lead and that name each of these pages in a source field (`epistemic_graph.naming_in_fields`).
    fn citing(&self, recordings: &[String]) -> Result<HashMap<String, HashSet<String>>, Reason> {
        let Recall { reader, pages, search, world, .. } = self.recall;
        if !search.graph.enabled {
            return Err(Reason::NotPorted);
        }
        let marks = |count: usize| vec!["?"; count].join(",");
        let sql = format!(
            "SELECT DISTINCT dst_key, source_path FROM graph_edges \
             WHERE dst_key IN ({}) AND origin = 'frontmatter' AND source_anchor IN ({})",
            marks(recordings.len()),
            marks(self.rules.sources.len()),
        );
        let values = recordings.iter().map(|path| format!("{FILE}{path}")).chain(self.rules.sources.iter().cloned());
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
            let leads = world.carriers.contains_key(&page) && !pages.in_layer(&page) && pages.recalled(&page)?;
            if leads && self.types.compiled(pages.facts(&page)?.page_type.as_deref())? {
                let recording = key.strip_prefix(FILE).unwrap_or(&key).to_owned();
                citing.entry(recording).or_default().insert(page);
            }
        }
        Ok(citing)
    }
}

/// What a page's key in the graph starts with (`epistemic_graph._file_key`).
const FILE: &str = "file:";

/// `epistemic_graph._frontmatter_links`.
fn written(value: Option<&Value>, found: &mut Vec<String>) {
    match value {
        Some(Value::String(text)) => {
            let (mut rest, mut linked) = (text.as_str(), false);
            while let Some(at) = rest.find("[[") {
                rest = &rest[at..];
                match link(rest) {
                    // A bar without a name behind it is no link.
                    Some((target, alias, length)) if alias.len() != 1 => {
                        linked = true;
                        if !target.trim_matches(space).is_empty() {
                            found.push(target.split('#').next().unwrap_or(target).trim_matches(space).to_owned());
                        }
                        rest = &rest[length..];
                    }
                    _ => rest = &rest[1..],
                }
            }
            let whole = text.trim_matches(space);
            if !linked && !whole.is_empty() {
                found.push(whole.to_owned());
            }
        }
        Some(Value::Array(items)) => items.iter().for_each(|item| written(Some(item), found)),
        Some(Value::Object(items)) => items.values().for_each(|item| written(Some(item), found)),
        _ => {}
    }
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    /// Two vectors whose scores differ in a last bit stand either way in the worker, so an answer that hangs on one order
    /// alone may not be the worker's. Copies of one text go by path in both.
    #[test]
    fn pages_that_score_alike_stand_in_each_order_that_the_worker_may_give_them() {
        // Each page with its score and the vectors of its best rows.
        let orders = |pages: &[(&str, f32, &[usize])], most: usize| {
            let ranked: Vec<Near> = pages
                .iter()
                .map(|(path, score, best)| Near { path: (*path).to_owned(), score: *score, best: best.to_vec() })
                .collect();
            let found = orders(&ranked, most, &mut |at| Ok(vec![at as u8]))?;
            let mut found: Vec<String> = found.iter().map(|order| order.concat()).collect();
            found.sort_unstable();
            Ok(found.join(" "))
        };
        let is = |orders: &str| Ok::<_, Reason>(orders.to_owned());
        assert_eq!(orders(&[("a", 0.9, &[1]), ("b", 0.8, &[2]), ("c", 0.7, &[3])], 2), is("ab"));
        assert_eq!(orders(&[("a", 0.9, &[1]), ("b", 0.8, &[2]), ("c", 0.8, &[3])], 3), is("abc acb"));
        // The pair stands across the cut, so either of them may be the last one.
        assert_eq!(orders(&[("a", 0.9, &[1]), ("b", 0.8, &[2]), ("c", 0.8, &[3])], 2), is("ab ac"));
        let one: Vec<(&str, f32, &[usize])> = ["a", "b", "c", "d", "e", "f"].map(|path| (path, 0.8, &[1][..])).to_vec();
        assert_eq!(orders(&one, 5), is("abcde"));
        // Two copies stand before or after another text, or around it when all three score the same.
        assert_eq!(orders(&[("a", 0.8, &[1]), ("b", 0.8, &[2]), ("c", 0.8, &[1])], 3), is("abc acb bac"));
        // A page with a second row that scores alike may score higher than the page that shares its first one.
        assert_eq!(orders(&[("a", 0.8, &[1]), ("b", 0.8, &[1, 2])], 2), is("ab ba"));
        let apart: Vec<(&str, f32, &[usize])> =
            vec![("a", 0.8, &[1]), ("b", 0.8, &[2]), ("c", 0.8, &[3]), ("d", 0.8, &[4]), ("e", 0.8, &[5])];
        assert_eq!(orders(&apart, 5), Err(Reason::VectorLane));
        // Those after the cut turn nothing.
        assert_eq!(orders(&[&[("z", 0.9, &[6][..])], &apart[..]].concat(), 1), is("z"));
    }

    /// A source field is written in several ways, and one that is misread would hide the recording that it names.
    #[test]
    fn a_source_field_names_what_it_links() {
        let mut found = Vec::new();
        written(
            Some(&json!(["[[Sources/Tides|the tides]] and [[Hull#Keel]]", " plain ", {"a": "[[b|]]"}, 7])),
            &mut found,
        );
        assert_eq!(found, ["Sources/Tides", "Hull", "plain", "[[b|]]"]);
    }
}
