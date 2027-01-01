//! The saved lines that fit the turn best, from the pages that the recall reaches (`fitting_lines.compile_block`).
//!
//! The words and the meaning of a line rank it together. Python's sums and products may differ from these in the last
//! bits, so lines that score almost alike are ranked in every order that Python may have, and the block is served only
//! when all of them give the same one.

use std::collections::{HashMap, HashSet};

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::links::stored;
use crate::protocol::{Reason, Record};
use crate::recall::asked::Asked;
use crate::recall::band::Scores;
use crate::recall::handed::{Listed, Message, Reached};
use crate::recall::map::length;
use crate::recall::parts::{rules, Draft, Entry, Part};
use crate::recall::Recall;
use crate::resident::matrix::ROUNDING;
use crate::search::query::space;
use crate::search::rank::{vote, Config};
use crate::search::ties::NEAR;
use crate::search::unit_hit::{self, Image};
use crate::search::units;
use crate::search::words::Unit;
use crate::units::vault_ref;

use super::session::{self, may_not_hold, standing, Admitted, Marked, Session, Standing, Wanted};
use super::truthy;

/// It runs behind every block that shows lines, since it leaves those out.
pub const PART: Entry = Entry::ported(
    "fitting_lines",
    &["turn_slice", "task_context", "stance", "positions", "standing_rules", "domain_profiles", "recurrence", "skills"],
    admit,
);

/// `fitting_lines.PER_PAGE`.
const PER_PAGE: usize = 2;
/// `fitting_lines.MOST`.
const MOST: usize = 6;
/// `fitting_lines.SHARED_TERMS`.
const SHARED_TERMS: usize = 2;
/// `fitting_lines.PAGES_OPENED`.
const PAGES_OPENED: usize = 8;
/// `fitting_lines.ROWS_RANKED`.
const ROWS_RANKED: usize = 4096;

/// More orders of lines that score alike than this cost more than Python's own answer.
const ORDERS: usize = 24;
/// Sums of the same few logarithms that are as close as this may be equal in Python, or stand either way.
const ALIKE: f64 = 1e-12;

/// `read_engine_recall_units._fitting_lines`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    about: String,
    /// The characters that it may take (`budgets.fitting_lines_max_chars`).
    room: i64,
    standing: Marked,
    /// A position is no rule in force.
    position: Marked,
    /// The categories of a method's units, and the verdict on a method that nobody decided on.
    methods: HashSet<String>,
    unapproved: String,
    /// How a line turned out, by each folded spelling of a verdict.
    verdicts: HashMap<String, String>,
    /// How the block says whether a later unit was looked for, by whether it was.
    checked: String,
    unchecked: String,
    session: session::Rules,
}

fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<Rules>(sent)?))
}

/// One unit of a reached page, as the index has it.
struct Row {
    path: String,
    /// Its reference as the store keeps it.
    reference: String,
    text: String,
}

/// A line that fits the turn.
struct Fit {
    row: Row,
    /// The weight of the turn's words that it shares, and on how many pages each of them stands.
    weight: f64,
    shared: Vec<usize>,
    /// Its likeness to the turn. None where there is no level of chance to hold it against.
    score: Option<f32>,
}

/// What the block says of one order of the lines.
#[derive(Default)]
struct Filled {
    /// Each item with its record, in the order in which they took their places.
    items: Vec<(J, Record)>,
    omitted: i64,
}

impl Part for Rules {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        if self.room == 0 {
            let block = self.block("unavailable", Some("disabled"), &self.unchecked, Vec::new(), 0);
            return draft.put("fitting_lines", block);
        }
        let message: &Message = draft.held()?;
        let gap = draft.held::<Reached>()?.gap.clone();
        let mut pages: Vec<&str> = Vec::new();
        // A project and a topic have no page.
        let listed = draft.held::<Listed>()?.0.iter().map(|(path, _)| path).filter(|path| !path.is_empty());
        for path in listed.chain(&message.leads) {
            if !pages.contains(&path.as_str()) {
                pages.push(path);
            }
        }
        if pages.is_empty() || recall.asked.turn.is_empty() {
            // No page to read is a quiet turn only when the search for pages finished.
            let (state, checked) =
                if gap.is_some() { ("unavailable", &self.unchecked) } else { ("empty", &self.checked) };
            return draft.put("fitting_lines", self.block(state, gap.as_deref(), checked, Vec::new(), 0));
        }
        let mut rows = rows(recall, &pages)?;
        let truncated = rows.len() > ROWS_RANKED;
        if truncated {
            // The rows come by path. The bound keeps those of the best pages.
            rows.sort_by_key(|row| pages.iter().position(|path| *path == row.path));
            rows.truncate(ROWS_RANKED);
        }
        let scores = scores(recall, message, &pages, &rows)?;
        let unread = scores.as_ref().is_some_and(|scores| {
            rows.iter().any(|row| !row.text.trim_matches(space).is_empty() && !scores.contains_key(&row.text))
        });
        // A gap in discovery outranks this block's own: it says that whole pages may be missing.
        let gap = gap.or(unread.then(|| "meaning_unread".to_owned())).or(truncated.then(|| "truncated".to_owned()));
        let lines = self.fitting(recall, message, rows, &scores.unwrap_or_default())?;
        let shown = shown(draft);
        let mut filled: Option<(Vec<usize>, Filled)> = None;
        for order in orders(&lines, &recall.search.ranking)? {
            let order: Vec<usize> = order.into_iter().filter(|at| !shown.contains(&lines[*at].row.reference)).collect();
            if filled.as_ref().is_some_and(|(before, _)| *before == order) {
                continue;
            }
            let this = self.filled(recall, message, &lines, &order)?;
            match &filled {
                Some((_, before)) if !before.same(&this) => return Err(Reason::VectorLane),
                Some(_) => {}
                None => filled = Some((order, this)),
            }
        }
        let (order, Filled { items, omitted }) = filled.unwrap_or_default();
        let state = match (&gap, order.is_empty() || (items.is_empty() && omitted == 0)) {
            (Some(_), _) => "partial",
            (None, true) => "empty",
            (None, false) => "ready",
        };
        let (items, records): (Vec<J>, Vec<Record>) = items.into_iter().unzip();
        draft.records.extend(records);
        draft.put("fitting_lines", self.block(state, gap.as_deref(), &self.checked, items, omitted))
    }
}

/// Every unit with an address on these pages, by path and then as the page has them (`lexstore.units_of`).
fn rows(recall: &Recall, pages: &[&str]) -> Result<Vec<Row>, Reason> {
    let reader = recall.reader;
    let lost = |error| reader.fail(Reason::StoreError)(error);
    let mut sorted = pages.to_vec();
    sorted.sort_unstable();
    let mut statement = reader
        .conn
        .prepare_cached("SELECT unit_ref, content FROM semantic_units WHERE parent_path = ? ORDER BY source_order")
        .map_err(lost)?;
    let mut rows = Vec::new();
    for path in sorted {
        let held = statement.query_map([path], |row| Ok((row.get(0)?, row.get(1)?))).map_err(lost)?;
        let held: Vec<(String, String)> = held.collect::<rusqlite::Result<_>>().map_err(lost)?;
        if held.is_empty() {
            continue;
        }
        let page = units::of_page(reader, recall.search.units(), path)?.ok_or(Reason::UnitsBehind)?;
        let (hash, revision): (String, i64) = reader
            .conn
            .prepare_cached("SELECT sha256, revision FROM store_pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))))
            .map_err(reader.fail(Reason::PageUnported))?;
        // A unit has an address only in a reading of the text that the store holds now.
        if page.source.as_ref() != Some(&hash) {
            return Err(Reason::UnitsBehind);
        }
        let parent = page.parent_ref.clone().unwrap_or_else(|| vault_ref(path));
        let image = Image { path, hash: &hash, revision };
        for (key, text) in held {
            let Some(unit) = page.unit(&key).filter(|unit| !unit_hit::doubled(&page, unit)) else { continue };
            if let Some(address) = unit_hit::address(reader, &page, unit, &parent, &image)? {
                rows.push(Row { path: path.to_owned(), reference: stored(&address.reference), text });
            }
        }
    }
    Ok(rows)
}

/// The likeness of each text to the turn, None where no encoder reads it or no page was compared with it
/// (`fitting_lines._scores`).
fn scores(
    recall: &Recall,
    message: &Message,
    pages: &[&str],
    rows: &[Row],
) -> Result<Option<HashMap<String, f32>>, Reason> {
    let Some(meaning) = recall.meaning.as_ref().filter(|_| message.near) else { return Ok(None) };
    let mut scores = HashMap::new();
    if !rows.is_empty() {
        for path in pages {
            scores.extend(meaning.units(path, recall.control)?);
        }
    }
    Ok(Some(scores))
}

/// The references of the lines whose text another block shows (`fitting_lines.shown_refs`).
fn shown(draft: &Draft) -> HashSet<String> {
    fn of(value: &J, found: &mut HashSet<String>) {
        match value {
            J::Obj(entries) => {
                if let Some(J::Str(reference)) = value.get("ref").filter(|_| truthy(value.get("text"))) {
                    found.insert(stored(reference));
                }
                entries.iter().for_each(|(_, value)| of(value, found));
            }
            J::Arr(items) => items.iter().for_each(|value| of(value, found)),
            _ => {}
        }
    }
    let mut found = HashSet::new();
    draft.entries().filter(|(name, _)| *name != "map").for_each(|(_, block)| of(block, &mut found));
    found
}

/// How many different words of the turn `shared` holds, each with a stem that is not common
/// (`fitting_lines._shared_words`). Pairs of an unspaced script that follow each other are one stretch of text, so they
/// count as one word.
fn shared_words<'u>(units: &'u [Unit], shared: &HashSet<String>, common: &HashSet<String>) -> usize {
    let (mut words, mut counted) = (0, HashSet::new());
    for unit in units {
        for stretch in unit.stems.split(|stem| !shared.contains(stem)) {
            let new = |stem: &&'u String| !common.contains(*stem) && !counted.contains(stem);
            words += usize::from(stretch.iter().any(|stem| new(&stem)));
            counted.extend(stretch);
        }
    }
    words
}

impl Rules {
    /// The lines that fit the turn, the last one of the rows first (`fitting_lines._ranked`): a later line on a page
    /// revises an earlier one, so it goes first where both readings say the same.
    fn fitting(
        &self,
        recall: &Recall,
        message: &Message,
        rows: Vec<Row>,
        scores: &HashMap<String, f32>,
    ) -> Result<Vec<Fit>, Reason> {
        let chance = match recall.meaning.as_ref().filter(|_| message.near && !rows.is_empty()) {
            Some(meaning) => {
                let held: Vec<f32> = rows.iter().filter_map(|row| scores.get(&row.text).copied()).collect();
                let mut all = Scores {
                    rough: meaning.scores()?,
                    loose: f64::from(ROUNDING),
                    exact: &mut |at| meaning.exact(at, recall.control),
                };
                recall.frame.leads.band().floor(&mut all, rows.len(), &held)?
            }
            None => None,
        };
        let mut lines = Vec::new();
        for row in rows {
            recall.control.stop_reason().map_or(Ok(()), Err)?;
            let shared = recall.language.stems_among(&row.text, |stem| message.frequencies.contains_key(stem))?;
            let score = chance.and_then(|_| scores.get(&row.text).copied());
            let fits = match (score, chance) {
                (Some(score), Some(chance)) => f64::from(score) >= chance,
                _ => shared_words(&message.units, &shared, &message.common) >= SHARED_TERMS,
            };
            if fits {
                let mut shared: Vec<usize> = shared.iter().map(|stem| message.frequencies[stem]).collect();
                shared.sort_unstable();
                // The rarity of BM25, in the form that stays above zero for a word on most pages.
                let weigh = |held: &usize| {
                    let held = *held as f64;
                    ((message.pages as f64 - held + 0.5) / (held + 0.5)).ln_1p()
                };
                lines.push(Fit { weight: shared.iter().map(weigh).sum(), shared, score, row });
            }
        }
        lines.reverse();
        Ok(lines)
    }

    /// The items that one order of the lines gives (`fitting_lines._served`).
    fn filled(&self, recall: &Recall, message: &Message, lines: &[Fit], order: &[usize]) -> Result<Filled, Reason> {
        if order.is_empty() {
            return Ok(Filled::default());
        }
        let ranked: Vec<&Row> = order.iter().map(|at| &lines[*at].row).collect();
        let mut opened: Vec<&String> = Vec::new();
        for row in &ranked {
            if opened.len() < PAGES_OPENED && !opened.contains(&&row.path) {
                opened.push(&row.path);
            }
        }
        let (read, unopened): (Vec<&Row>, Vec<&Row>) = ranked.into_iter().partition(|row| opened.contains(&&row.path));
        let references = read.iter().map(|row| row.reference.clone()).collect();
        let wanted = Wanted { references, verdicts: &self.verdicts };
        opened.sort_unstable();
        let session = Session::new(recall, &self.session)?;
        let Admitted { lines: admitted, .. } =
            session.admit_only(opened, |page| Ok(!self.session.framed_elsewhere(page)?), &wanted)?;
        let current: HashMap<String, (&session::Line, Option<String>)> = admitted
            .iter()
            .filter_map(|line| match standing(line, session.today) {
                Standing::Current(due) => Some((stored(&line.reference), (line, due))),
                _ => None,
            })
            .collect();
        let lines: Vec<&(&session::Line, Option<String>)> =
            read.iter().filter_map(|row| current.get(&row.reference)).collect();
        let (mut placed, mut items, mut used) = (HashSet::new(), Vec::new(), 0);
        let mut of_page: HashMap<&str, usize> = HashMap::new();
        // Every page gets its turn first. Then the places and the room that are left go to the next lines.
        for most in [PER_PAGE, MOST] {
            for (place, (line, due)) in lines.iter().enumerate() {
                let taken = of_page.entry(&line.path).or_default();
                if items.len() == MOST || placed.contains(&place) || *taken >= most {
                    continue;
                }
                // A rule whose words say that it does not hold yet, or may not hold any more, is no rule in force.
                let rule = self.standing.holds(line) && !self.position.holds(line) && !may_not_hold(&line.text);
                let approval = self.lacking(message, line)?;
                let text = written(line, due.as_deref(), rule, approval);
                let more = length(&text) + 1;
                if used + more <= self.room {
                    used += more;
                    *taken += 1;
                    placed.insert(place);
                    let record = Record {
                        path: line.path.clone(),
                        unit: line.reference.clone(),
                        revision: line.revision,
                        fragment: text,
                        whole: false,
                    };
                    items.push((item(line, due.as_deref(), rule, approval), record));
                }
            }
        }
        Ok(Filled { omitted: (lines.len() - items.len() + unopened.len()) as i64, items })
    }

    /// The verdict to name on a line of a method that the person has not approved (`fitting_lines._Approvals`).
    fn lacking(&self, message: &Message, line: &session::Line) -> Result<Option<&str>, Reason> {
        if line.categories.iter().all(|category| !self.methods.contains(category)) {
            return Ok(None);
        }
        // Whether the decision still stands depends on the text that it was made on, which Python compares.
        let page = line.reference.split('#').next().unwrap_or_default();
        if message.decided.contains(page.rsplit('/').next().unwrap_or_default()) {
            return Err(Reason::Approval);
        }
        Ok(Some(&self.unapproved))
    }

    fn block(&self, state: &str, reason: Option<&str>, supersession: &str, items: Vec<J>, omitted: i64) -> J {
        let mut block = Vec::new();
        if !items.is_empty() {
            // The framing comes first: a line is read in the light of it.
            block.push(("about", J::str(&self.about)));
        }
        block.extend([("state", J::str(state)), ("supersession", J::str(supersession))]);
        block.extend(reason.map(|reason| ("reason", J::str(reason))));
        block.extend([("items", J::Arr(items)), ("omitted", J::Int(omitted))]);
        J::obj(block)
    }
}

impl Filled {
    fn same(&self, other: &Filled) -> bool {
        self.omitted == other.omitted
            && self.items.len() == other.items.len()
            && self.items.iter().zip(&other.items).all(|((one, _), (two, _))| one == two)
    }
}

/// `fitting_lines._entry`.
fn item(line: &session::Line, due: Option<&str>, rule: bool, approval: Option<&str>) -> J {
    let mut item = vec![
        ("category", J::str(line.categories.first().map_or("", String::as_str))),
        ("text", J::str(&line.text)),
        ("title", J::str(&line.title)),
    ];
    if !line.date.is_empty() {
        item.push(("date", J::str(&line.date)));
    }
    item.extend(due.map(|day| ("review_due", J::str(day))));
    item.extend(rule.then_some(("rule_in_force", J::Bool(true))));
    item.extend(approval.map(|verdict| ("approval", J::str(verdict))));
    // A refuted line ranks like any other, so only this field tells the reader.
    item.extend(line.verdict.as_ref().map(|verdict| ("verdict", J::str(verdict))));
    item.push(("ref", J::str(&line.reference)));
    J::obj(item)
}

/// `fitting_lines.item_line`.
fn written(line: &session::Line, due: Option<&str>, rule: bool, approval: Option<&str>) -> String {
    let category = line.categories.first().map_or("line", String::as_str);
    let rule = if rule { ", rule in force" } else { "" };
    let approval = approval.map(|verdict| format!(", procedure {verdict}")).unwrap_or_default();
    let verdict = line.verdict.as_ref().map(|verdict| format!(", {verdict}")).unwrap_or_default();
    let dated = if line.date.is_empty() { String::new() } else { format!("{}, ", line.date) };
    let due = due.map(|day| format!(" (review due {day})")).unwrap_or_default();
    format!("- {category}{rule}{approval}{verdict} ({dated}{}): {}{due} [{}]", line.title, line.text, line.reference)
}

/// The lines, best first by words and by meaning together (`fusion.reciprocal_rank_fusion_scored`), in every order that
/// Python may have them in.
fn orders(lines: &[Fit], config: &Config) -> Result<Vec<Vec<usize>>, Reason> {
    let ranked = |mut scored: Vec<(usize, f64)>| {
        scored.sort_by(|one, other| other.1.total_cmp(&one.1));
        scored
    };
    let weighed = lines.iter().enumerate().filter(|(_, line)| line.weight > 0.0);
    let scored = lines.iter().enumerate().filter_map(|(at, line)| Some((at, f64::from(line.score?))));
    let by_words = ranked(weighed.map(|(at, line)| (at, line.weight)).collect());
    let by_meaning = ranked(scored.collect());
    let words = standings(&by_words, ALIKE, |one, other| lines[one].shared == lines[other].shared)?;
    let meaning = standings(&by_meaning, f64::from(NEAR), |one, other| lines[one].row.text == lines[other].row.text)?;
    if words.len() * meaning.len() > ORDERS {
        return Err(Reason::VectorLane);
    }
    let mut found = Vec::new();
    for words in &words {
        for meaning in &meaning {
            let mut fused: HashMap<usize, f64> = HashMap::new();
            for (line, at) in words.iter().chain(meaning) {
                *fused.entry(*line).or_default() += vote(1.0, *at, config);
            }
            let mut order: Vec<(usize, f64)> = fused.into_iter().collect();
            order.sort_unstable_by(|one, other| other.1.total_cmp(&one.1).then(one.0.cmp(&other.0)));
            found.push(order.into_iter().map(|(line, _)| line).collect());
        }
    }
    Ok(found)
}

/// The place of each line in a lane that is sorted by score, in every way in which Python may give them. Equal scores
/// share the better place. Lines whose scores are within `near` stand either way, or share one, unless they are the
/// `same`.
fn standings(
    sorted: &[(usize, f64)],
    near: f64,
    same: impl Fn(usize, usize) -> bool,
) -> Result<Vec<Vec<(usize, usize)>>, Reason> {
    let mut ways: Vec<Vec<(usize, usize)>> = vec![Vec::new()];
    let mut at = 0;
    while at < sorted.len() {
        let mut groups: Vec<Vec<usize>> = vec![vec![sorted[at].0]];
        let mut end = at + 1;
        while end < sorted.len() && sorted[end - 1].1 - sorted[end].1 <= near {
            let line = sorted[end].0;
            match groups.iter_mut().find(|group| same(group[0], line)) {
                Some(group) => group.push(line),
                None => groups.push(vec![line]),
            }
            end += 1;
        }
        let levels = weak_orders(groups.len())?;
        if ways.len() * levels.len() > ORDERS {
            return Err(Reason::VectorLane);
        }
        ways = ways
            .iter()
            .flat_map(|way| {
                levels.iter().map(|levels| {
                    let (mut way, mut place) = (way.clone(), at);
                    for level in levels {
                        let lines: Vec<usize> = level.iter().flat_map(|group| groups[*group].iter().copied()).collect();
                        way.extend(lines.iter().map(|line| (*line, place)));
                        place += lines.len();
                    }
                    way
                })
            })
            .collect();
        at = end;
    }
    Ok(ways)
}

/// Every way to stand `count` things in a row in which some may share a place.
fn weak_orders(count: usize) -> Result<Vec<Vec<Vec<usize>>>, Reason> {
    // Four of them have more orders than are tried.
    if count > 3 {
        return Err(Reason::VectorLane);
    }
    fn of(left: &[usize]) -> Vec<Vec<Vec<usize>>> {
        if left.is_empty() {
            return vec![Vec::new()];
        }
        (1..1usize << left.len())
            .flat_map(|first| {
                let taken = |(at, _): &(usize, &usize)| first & (1 << at) != 0;
                let (level, rest): (Vec<_>, Vec<_>) = left.iter().enumerate().partition(taken);
                let level: Vec<usize> = level.into_iter().map(|(_, one)| *one).collect();
                let rest: Vec<usize> = rest.into_iter().map(|(_, one)| *one).collect();
                of(&rest).into_iter().map(move |after| [vec![level.clone()], after].concat())
            })
            .collect()
    }
    Ok(of(&(0..count).collect::<Vec<_>>()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn set(words: &[&str]) -> HashSet<String> {
        words.iter().map(|word| (*word).to_owned()).collect()
    }

    /// Two pairs of one unspaced word would let in a line that shares nothing else with the turn.
    #[test]
    fn a_stretch_of_pairs_is_one_word_and_a_word_counts_once() {
        let unit = |stems: &[&str], run| Unit { stems: stems.iter().map(|stem| (*stem).to_owned()).collect(), run };
        let one = |word| unit(&[word], false);
        let said = [unit(&["ab", "bc", "cd"], true), one("clay"), one("clay"), one("the")];
        let count = |shared: &[&str]| shared_words(&said, &set(shared), &set(&["the"]));
        assert_eq!(count(&["ab", "bc"]), 1);
        assert_eq!(count(&["ab", "cd"]), 2);
        assert_eq!(count(&["clay", "the"]), 1);
        assert_eq!(count(&["clay", "bc", "the"]), 2);
        assert_eq!(count(&[]), 0);
    }

    /// Two lines whose products differ by less than the rounding would stand as this engine happened to compute them.
    #[test]
    fn lines_that_score_alike_stand_in_every_order() {
        let ways = |scores: &[f64], same: fn(usize, usize) -> bool| {
            let sorted: Vec<(usize, f64)> = scores.iter().copied().enumerate().collect();
            standings(&sorted, 0.01, same).map(|ways| {
                ways.into_iter()
                    .map(|mut way| {
                        way.sort_unstable();
                        way.into_iter().map(|(_, place)| place).collect::<Vec<_>>()
                    })
                    .collect::<Vec<_>>()
            })
        };
        assert_eq!(ways(&[0.9, 0.5, 0.5, 0.1], |_, _| true).unwrap(), [[0, 1, 1, 3]]);
        let mut open = ways(&[0.9, 0.505, 0.5, 0.1], |_, _| false).unwrap();
        open.sort_unstable();
        assert_eq!(open, [[0, 1, 1, 3], [0, 1, 2, 3], [0, 2, 1, 3]]);
        assert_eq!(ways(&[0.5, 0.5, 0.5], |_, _| false).unwrap().len(), 13);
        assert_eq!(ways(&[0.5; 4], |_, _| false), Err(Reason::VectorLane));
    }
}
