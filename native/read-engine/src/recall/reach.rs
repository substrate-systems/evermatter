//! Which pages the turn's own words reach in the text index, when they name no anchor
//! (`working_set_runtime.lexical_evidence`, `carry_named_groups` and `title_listing`).
//!
//! The text index ranks pages, so everything here is a page's path. An owner may read every page of the scope, so the
//! index's own statistics rank them. Only where a collection may withhold a page, and the turn is asked for any page that
//! it names, do those of the pages that the worker admits rank them (`admitted`).

mod population;

use std::cell::OnceCell;
use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::sync::Arc;

use rusqlite::types::Value;
use rusqlite::{params_from_iter, Connection, OptionalExtension};
use serde::Deserialize;

use crate::fold;
use crate::protocol::{Reason, StoreRef};
use crate::read::Reader;
use crate::records::header_value;
use crate::resident::Resident;
use crate::search::lexical::best_first;
use crate::search::pages::Pages;
use crate::search::rank::registry_token;
use crate::search::words::{self, Unit};
use crate::yaml::Y;

use super::resolve::Scope;
use super::tokens::{normalize, tokens_again};
use super::turn::{letter, Language};
use super::work::okapi::Corpus;

/// `working_set_runtime._SENTENCE_BREAK`: where a sentence ends. Two words on either side of one are not said together.
const ENDS: &str = ".!?;\n\r\u{964}\u{965}\u{37e}\u{61f}\u{6d4}\u{589}\u{1362}\u{3002}\u{ff61}\u{ff0e}\u{ff1b}\u{ff01}\u{ff1f}";

/// `read_engine_recall_state._reach`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// `lexstore.QueryTermBudget`: how much of a long turn the index is asked for.
    most_units: usize,
    most_stems: usize,
    common_fraction: f64,
    common_least_pages: i64,
    /// The larger budget, for a turn whose phrases hold more words than `most_units` (`material_term_budget`).
    more_units: usize,
    more_stems: usize,
    /// How many pages the anchors' lane returns.
    evidence: usize,
    fetch: usize,
    least_score: f64,
    rare_least: usize,
    least_rare: usize,
    window: usize,
    /// How many phrases are searched each on its own.
    most_phrases: usize,
    /// How many pages are carried, and how many are listed without being carried.
    most_pages: usize,
    least_pages: usize,
    most_named: usize,
    /// The folders whose pages are raw material, with their end.
    raw: Vec<String>,
    navigation: Vec<String>,
    /// The statuses that a page out of use carries, as registry tokens.
    not_carried: HashSet<String>,
}

impl Rules {
    /// The budget of the anchors' lane.
    pub fn budget(&self) -> Budget {
        Budget {
            most_units: self.most_units,
            most_stems: self.most_stems,
            common_after: self.most_units,
            common_fraction: self.common_fraction,
            common_least_pages: self.common_least_pages,
        }
    }

    /// Whether a page is a generated list (`find_corpus.NAVIGATION_BASENAMES`).
    pub fn lists(&self, path: &str) -> bool {
        let name = fold::casefold(path.rsplit('/').next().unwrap_or(path));
        name.is_some_and(|name| self.navigation.contains(&name))
    }

    pub fn window(&self) -> usize {
        self.window
    }
}

/// `lexstore.QueryTermBudget`: how much of a long turn an index is asked for.
#[derive(Clone, Copy, Debug)]
pub struct Budget {
    pub most_units: usize,
    pub most_stems: usize,
    /// With no more words than this, none is too common.
    pub common_after: usize,
    pub common_fraction: f64,
    pub common_least_pages: i64,
}

type Pair = (String, String);
pub type Hits = Vec<(String, f64)>;
/// The words of one sentence: the token of the text that each comes from, and its stems (none for a word that cannot be
/// said beside another).
type Sentence = Vec<(usize, Unit)>;

/// Two rare words said together: the sentence, the places of both words in it, and their stems in order.
type Occurrence = (usize, usize, usize, Pair);

/// Where in the turn stand the two words that found a page, for each page.
pub type Contacts = HashMap<String, BTreeSet<(usize, usize)>>;

/// What a row must hold, besides one of the stems asked for.
enum Test {
    /// At least so many of these words.
    Words(usize, Vec<Word>),
    /// Every stem of one of these groups.
    Groups(Vec<Vec<String>>),
}

impl Test {
    fn stems(&self) -> impl Iterator<Item = &String> {
        let (words, groups) = match self {
            Test::Words(_, words) => (words.as_slice(), [].as_slice()),
            Test::Groups(groups) => ([].as_slice(), groups.as_slice()),
        };
        words.iter().flat_map(|word| &word.stems).chain(groups.iter().flatten())
    }

    fn passes(&self, holds: impl Fn(&str) -> bool) -> bool {
        match self {
            Test::Words(least, words) => words.iter().filter(|word| word.held(&holds)).count() >= *least,
            Test::Groups(groups) => groups.iter().any(|group| group.iter().all(|stem| holds(stem))),
        }
    }
}

/// A word that counts toward a test: its own stems, and how many of them a page must hold.
struct Word {
    stems: Vec<String>,
    needed: usize,
}

impl Word {
    fn held(&self, holds: &impl Fn(&str) -> bool) -> bool {
        self.stems.iter().filter(|stem| holds(stem)).count() >= self.needed
    }
}

/// `lexstore._term_units`: a stem counts for the first word that has it.
fn counted<'u>(units: impl IntoIterator<Item = &'u Unit>) -> Vec<Word> {
    let mut owned: HashSet<&str> = HashSet::new();
    let mut counted = Vec::new();
    for unit in units {
        let stems: Vec<String> = distinct(unit).into_iter().filter(|stem| owned.insert(stem)).cloned().collect();
        if !stems.is_empty() {
            counted.push(Word { needed: if unit.run { stems.len() / 2 + 1 } else { 1 }, stems });
        }
    }
    counted
}

fn distinct(unit: &Unit) -> Vec<&String> {
    if unit.run {
        return words::content_stems(&unit.stems);
    }
    let mut seen = HashSet::new();
    unit.stems.iter().filter(|stem| seen.insert(*stem)).collect()
}

/// `lexstore.select_query_units`: the rarest words of a long turn, and the words that count toward a test.
/// `frequency` says how many documents hold a stem, and `pages` how many there are.
pub fn select(
    units: &[Unit],
    budget: &Budget,
    least: usize,
    frequency: impl Fn(&str) -> Result<i64, Reason>,
    pages: impl FnOnce() -> Result<i64, Reason>,
) -> Result<(Vec<Unit>, Vec<Unit>), Reason> {
    let mut seen = HashSet::new();
    let mut frequencies: HashMap<&String, i64> = HashMap::new();
    // How often its rarest stem is held, its place, and the word.
    let mut ranked: Vec<(i64, usize, Unit)> = Vec::new();
    for (place, unit) in units.iter().enumerate().filter(|(_, unit)| seen.insert(&unit.stems)) {
        let stems = distinct(unit);
        for stem in &stems {
            if !frequencies.contains_key(*stem) {
                frequencies.insert(*stem, frequency(stem)?);
            }
        }
        if let Some(held) = stems.iter().map(|stem| frequencies[*stem]).filter(|held| *held > 0).min() {
            ranked.push((held, place, Unit { stems: stems.into_iter().cloned().collect(), run: unit.run }));
        }
    }
    let mut common = Vec::new();
    if ranked.len() > budget.common_after {
        let pages = pages()?;
        let ceiling = budget.common_fraction * pages as f64;
        let telling = ranked.iter().filter(|(held, ..)| *held as f64 <= ceiling).count();
        if pages >= budget.common_least_pages && telling >= least {
            (ranked, common) = ranked.into_iter().partition(|(held, ..)| *held as f64 <= ceiling);
        }
    }
    for part in [&mut ranked, &mut common] {
        part.sort_by_key(|(held, place, unit)| (*held, unit.stems.len(), *place));
    }
    ranked.truncate(budget.most_units);
    let mut room = budget.most_stems;
    let mut kept: Vec<(usize, Unit)> = Vec::new();
    for (_, place, mut unit) in ranked {
        if room == 0 {
            break;
        }
        if unit.stems.len() > room {
            let mut rarest: Vec<&String> = unit.stems.iter().collect();
            rarest.sort_by_key(|stem| (frequencies[*stem] <= 0, frequencies[*stem]));
            let rarest: HashSet<String> = rarest.into_iter().take(room).cloned().collect();
            unit.stems.retain(|stem| rarest.contains(stem));
        }
        room -= unit.stems.len();
        kept.push((place, unit));
    }
    let mut counted = kept.clone();
    for (_, place, unit) in common {
        if unit.stems.len() > room {
            break;
        }
        room -= unit.stems.len();
        counted.push((place, unit));
    }
    let ordered = |mut units: Vec<(usize, Unit)>| -> Vec<Unit> {
        units.sort_by_key(|(place, _)| *place);
        units.into_iter().map(|(_, unit)| unit).collect()
    };
    Ok((ordered(kept), ordered(counted)))
}

/// `_title_units`: the units of a title. Of the parts that apostrophes join, only the longest counts, the later of two.
fn title_units(title: &str) -> Result<Vec<Unit>, Reason> {
    let written = super::tokens::name(title);
    if !written.contains('\'') {
        return said_on(title);
    }
    let mut units = Vec::new();
    for token in tokens_again(&written) {
        for word in token.split('-') {
            let longest = word.split('\'').max_by_key(|part| part.chars().count()).unwrap_or_default();
            if !longest.is_empty() {
                units.extend(said_on(longest)?);
            }
        }
    }
    Ok(units)
}

/// `_names_title`: the turn says two words of the title near each other. Of the turn's stems, `only` those count.
pub fn names(sentences: &[Sentence], title: &str, window: usize, only: Option<&HashSet<String>>) -> Result<bool, Reason> {
    let mut units: Vec<Unit> = Vec::new();
    for unit in title_units(title)? {
        if !units.contains(&unit) {
            units.push(unit);
        }
    }
    if units.len() < 2 {
        return Ok(false);
    }
    let words: Vec<Option<Word>> = units.iter().map(|unit| counted([unit]).pop()).collect();
    Ok(sentences.iter().any(|sentence| {
        let placed: Vec<(usize, &Unit, Vec<usize>)> = sentence
            .iter()
            .filter_map(|(index, unit)| {
                let said = counted([unit]).pop()?;
                let counts = |stem: &String| only.is_none_or(|only| only.contains(stem));
                let matched: Vec<usize> = words
                    .iter()
                    .enumerate()
                    .filter(|(_, word)| {
                        word.as_ref().is_some_and(|word| {
                            let shared = said.stems.iter().filter(|stem| counts(stem) && word.stems.contains(stem)).count();
                            shared >= word.needed && shared >= said.needed
                        })
                    })
                    .map(|(id, _)| id)
                    .collect();
                (!matched.is_empty()).then_some((*index, unit, matched))
            })
            .collect();
        placed.iter().enumerate().any(|(at, (left_at, left, one))| {
            placed[at + 1..]
                .iter()
                .take_while(|(right_at, ..)| right_at - left_at <= window)
                .any(|(_, right, other)| left != right && one.iter().any(|a| other.iter().any(|b| a != b)))
        })
    }))
}

/// What the text index is asked for.
struct Ask<'q> {
    units: &'q [Unit],
    limit: usize,
    /// Rank only these pages, by the text index's own statistics: the worker asks for them without an admission.
    among: Option<&'q BTreeSet<String>>,
    /// Leave out generated lists and raw material.
    kept: bool,
    /// Ask for the turn's rarest words only, once this many of them are left.
    bounded: Option<(usize, Budget)>,
}

/// The stems that a query ranks by and what a page must hold, None when no page can. `rarest` gives the words of a query
/// that is asked for its rarest alone, as `select` does.
fn asked(
    ask: &Ask,
    test: impl Fn(&[Unit]) -> Test,
    rarest: impl FnOnce(usize, &Budget) -> Result<(Vec<Unit>, Vec<Unit>), Reason>,
) -> Result<Option<(Vec<String>, Test)>, Reason> {
    let stems: Vec<String> = ask.units.iter().flat_map(|unit| unit.stems.iter().cloned()).collect();
    if stems.is_empty() || ask.limit == 0 {
        return Ok(None);
    }
    let Some((least, budget)) = &ask.bounded else { return Ok(Some((stems, test(ask.units)))) };
    let (kept, counted) = rarest(*least, budget)?;
    let mut seen = HashSet::new();
    let stems: Vec<String> =
        kept.into_iter().flat_map(|unit| unit.stems).filter(|stem| seen.insert(stem.clone())).collect();
    Ok((!stems.is_empty()).then(|| (stems, test(&counted))))
}

/// Where the engine keeps the words of the pages that the worker admits.
#[derive(Clone, Copy)]
pub struct Words<'a> {
    pub resident: &'a Arc<Resident>,
    pub store: &'a StoreRef,
}

impl Words<'_> {
    /// What `read` makes of them at the state that `reader` reads.
    pub fn read<T>(
        &self,
        reader: &Reader,
        rules: &Rules,
        read: impl FnOnce(&Corpus) -> Result<T, Reason>,
    ) -> Result<T, Reason> {
        self.resident.page_words(reader.conn, self.store, &rules.raw, reader.control, read)
    }
}

pub struct Reach<'a> {
    pub reader: &'a Reader<'a>,
    pub pages: &'a Pages<'a>,
    pub language: &'a Language,
    pub rules: &'a Rules,
    /// The turn without the paths it cites.
    pub turn: &'a str,
    /// The clauses of the turn in which one owner stands.
    pub scopes: &'a [Scope],
    corpus: OnceCell<i64>,
    /// None where the text index's own statistics rank.
    words: Option<Words<'a>>,
}

/// The pages whose titles a turn names, and the wider window they were found in.
pub struct Titled {
    pub window: Hits,
    pub named: Hits,
    /// Whether the window ended at a page that the turn names, so that a later one may be named too.
    pub more: bool,
}

/// What `named_uncarried` gives: the pages that the phrases name and the packet does not carry, and whether some are
/// left out.
pub struct Uncarried {
    pub pages: Vec<String>,
    pub cut: bool,
}

impl<'a> Reach<'a> {
    pub fn new(
        reader: &'a Reader<'a>,
        pages: &'a Pages<'a>,
        language: &'a Language,
        rules: &'a Rules,
        turn: &'a str,
        scopes: &'a [Scope],
    ) -> Reach<'a> {
        Reach { reader, pages, language, rules, turn, scopes, corpus: OnceCell::new(), words: None }
    }

    /// Rank over these words.
    pub fn over(self, words: Option<Words<'a>>) -> Reach<'a> {
        Reach { words, ..self }
    }

    /// `domain_profile_selection._lexical_scores`: those of `paths` that hold a word of the turn, best first.
    pub fn among(&self, paths: &BTreeSet<String>) -> Result<Hits, Reason> {
        let units = said(&self.language.content(self.turn)?)?;
        let ask = Ask { units: &units, limit: paths.len(), among: Some(paths), kept: false, bounded: None };
        self.ranked(&ask, |units| Test::Words(1, counted(units)))
    }

    /// `lexical_evidence`: the anchors' pages, best first, that hold two words of the turn.
    pub fn anchors(&self, paths: &BTreeSet<String>) -> Result<Vec<String>, Reason> {
        Ok(self.held(paths, self.rules.evidence, &BTreeSet::new())?.into_iter().map(|(path, _)| path).collect())
    }

    /// `lexical_hits_without`: which of `paths` still hold two words of the turn when these words do not count.
    pub fn without(&self, paths: &BTreeSet<String>, left_out: &BTreeSet<String>) -> Result<HashSet<String>, Reason> {
        Ok(self.held(paths, paths.len(), left_out)?.into_iter().map(|(path, _)| path).collect())
    }

    fn held(&self, paths: &BTreeSet<String>, limit: usize, left_out: &BTreeSet<String>) -> Result<Hits, Reason> {
        if paths.is_empty() {
            return Ok(Vec::new());
        }
        let units = said(&self.language.content(self.turn)?)?;
        let dropped: HashSet<String> = match left_out.is_empty() {
            true => HashSet::new(),
            false => {
                let words: Vec<&str> = left_out.iter().map(String::as_str).collect();
                said(&words.join(" "))?.into_iter().flat_map(|unit| unit.stems).collect()
            }
        };
        let ask = Ask { units: &units, limit: limit.min(paths.len()), among: Some(paths), kept: false, bounded: Some((2, self.rules.budget())) };
        self.ranked(&ask, |units| {
            Test::Words(2, counted(units.iter().filter(|unit| unit.stems.iter().all(|stem| !dropped.contains(stem)))))
        })
    }

    /// `pairable_stems`: the stems of the words that can be said beside another.
    fn pairable(&self, text: &str) -> Result<Vec<String>, Reason> {
        let mut seen = HashSet::new();
        Ok(said(&self.language.content(text)?)?
            .into_iter()
            .filter(|unit| !unit.run)
            .flat_map(|unit| unit.stems)
            .filter(|stem| seen.insert(stem.clone()))
            .collect())
    }

    /// The pages of the scope that are not raw material (`_request_admitted_paths`): a generated list counts.
    fn corpus(&self) -> Result<i64, Reason> {
        if let Some(pages) = self.corpus.get() {
            return Ok(*pages);
        }
        let pages = self.population()?;
        Ok(*self.corpus.get_or_init(|| pages))
    }

    fn count(&self, sql: &str, values: Vec<Value>) -> Result<i64, Reason> {
        self.reader
            .conn
            .prepare_cached(sql)
            .and_then(|mut statement| statement.query_row(params_from_iter(values), |row| row.get(0)))
            .map_err(self.reader.fail(Reason::StoreError))
    }

    /// `_excluded_rows_clause` for lists and raw material.
    fn kept(&self) -> (String, Vec<Value>) {
        self.left_out(&self.rules.navigation)
    }

    /// Leave out the raw material, and the pages with these names.
    fn left_out(&self, navigation: &[String]) -> (String, Vec<Value>) {
        let mut clause = String::new();
        let mut values = Vec::new();
        let names = vec!["p.path LIKE ? OR p.path LIKE ?"; navigation.len()].join(" OR ");
        let folders = vec!["substr(p.path, 1, ?) = ?"; self.rules.raw.len()].join(" OR ");
        for part in [names, folders].iter().filter(|part| !part.is_empty()) {
            clause.push_str(&format!(" AND NOT ({part})"));
        }
        for name in navigation {
            values.extend([Value::Text(name.clone()), Value::Text(format!("%/{name}"))]);
        }
        for folder in &self.rules.raw {
            values.extend([Value::Integer(folder.chars().count() as i64), Value::Text(folder.clone())]);
        }
        (clause, values)
    }

    /// `rare_document_cap` over the scope.
    fn rare_cap(&self) -> Result<usize, Reason> {
        let pages = usize::try_from(self.corpus()?).unwrap_or_default();
        Ok(self.rules.rare_least.max((pages * 5).div_ceil(1000)))
    }

    fn fetch_size(&self) -> Result<usize, Reason> {
        Ok(self.rules.fetch.max(self.rare_cap()? + 1))
    }

    /// `lexstore.search_bm25_result`: pages by `-bm25`, then path. `test` gives what each must hold from the words
    /// that count.
    fn ranked(&self, ask: &Ask, test: impl Fn(&[Unit]) -> Test) -> Result<Hits, Reason> {
        if let (Some(words), None) = (&self.words, ask.among) {
            return words.read(self.reader, self.rules, |corpus| {
                let rarest = |least, budget: &Budget| {
                    let frequency = |stem: &str| Ok(corpus.frequency(stem) as i64);
                    select(ask.units, budget, least, frequency, || Ok(corpus.len() as i64))
                };
                let Some((stems, test)) = asked(ask, test, rarest)? else { return Ok(Vec::new()) };
                Ok(self.best(corpus, ask, &stems, &test))
            });
        }
        let Some((stems, test)) = asked(ask, test, |least, budget| self.select(ask.units, budget, least))? else { return Ok(Vec::new()) };
        let mut sql = "SELECT fts.rowid, bm25(fts) FROM fts WHERE fts MATCH ?".to_owned();
        let mut values = vec![Value::Text(any(&stems))];
        if let Some(among) = ask.among {
            sql.push_str(" AND +fts.rowid IN (SELECT rowid FROM pages WHERE path IN (SELECT value FROM json_each(?)))");
            values.push(Value::Text(serde_json::to_string(among).map_err(|_| Reason::StoreError)?));
        }
        if let Test::Groups(groups) = &test {
            sql.push_str(" AND +fts.rowid IN (SELECT rowid FROM fts WHERE fts MATCH ?)");
            let groups: Vec<String> = groups.iter().map(|group| format!("({})", all(group))).collect();
            values.push(Value::Text(groups.join(" OR ")));
        }
        sql.push_str(" ORDER BY bm25(fts)");
        let kept = if ask.kept { self.kept() } else { Default::default() };
        passing(self.reader.conn, &sql, values, &kept, &test, ask.limit).map_err(self.reader.fail(Reason::StoreError))
    }

    /// `lexstore._bm25_query` over the admitted pages.
    fn best(&self, corpus: &Corpus, ask: &Ask, stems: &[String], test: &Test) -> Hits {
        let holders: HashMap<&str, HashSet<&str>> = test
            .stems()
            .map(|stem| (stem.as_str(), corpus.holders(stem).map(|path| &**path).collect()))
            .collect();
        let lists = |path: &str| {
            let name = path.rsplit('/').next().unwrap_or(path);
            self.rules.navigation.iter().any(|list| list.eq_ignore_ascii_case(name))
        };
        let found = |path: &Arc<str>| {
            !(ask.kept && lists(path))
                && test.passes(|stem| holders.get(stem).is_some_and(|holders| holders.contains(&**path)))
        };
        let best = corpus.best(stems, ask.limit, found, Ord::cmp);
        best.into_iter().map(|(path, score)| (path.to_string(), score)).collect()
    }

    /// `select` over the whole scope.
    fn select(&self, units: &[Unit], budget: &Budget, least: usize) -> Result<(Vec<Unit>, Vec<Unit>), Reason> {
        // Counted without a read of each hit's row in `pages`.
        let holding = "SELECT COUNT(*) FROM fts \
                       WHERE fts MATCH ? AND +fts.rowid NOT IN (SELECT rowid FROM pages WHERE in_kb < 1)";
        select(
            units,
            budget,
            least,
            |stem| self.count(holding, vec![Value::Text(any(&[stem.to_owned()]))]),
            || self.count("SELECT COUNT(*) FROM pages p WHERE p.in_kb = 1", Vec::new()),
        )
    }

    /// `rare_turn_terms`: the stems that few pages in use hold, each with those pages.
    fn rare(&self, stems: &[String]) -> Result<Vec<(String, HashSet<String>)>, Reason> {
        let cap = self.rare_cap()?;
        let limit = cap + self.rules.fetch;
        let (clause, kept) = self.kept();
        let sql = format!(
            "SELECT p.path FROM fts CROSS JOIN pages p ON p.rowid = fts.rowid WHERE fts MATCH ? AND p.in_kb = 1{clause}"
        );
        let mut rare = Vec::new();
        for stem in stems {
            let mut values = vec![Value::Text(any(std::slice::from_ref(stem)))];
            values.extend(kept.iter().cloned());
            let mut carried = Vec::new();
            {
                let mut statement =
                    self.reader.conn.prepare_cached(&sql).map_err(self.reader.fail(Reason::StoreError))?;
                let mut rows =
                    statement.query(params_from_iter(values)).map_err(self.reader.fail(Reason::StoreError))?;
                while let Some(row) = rows.next().map_err(self.reader.fail(Reason::StoreError))? {
                    let path: String = row.get(0).map_err(self.reader.fail(Reason::StoreError))?;
                    if self.in_use(&path)? {
                        carried.push(path);
                        if carried.len() > limit {
                            break;
                        }
                    }
                }
            }
            let mut held = carried.len();
            if cap < held && held <= limit {
                for path in &carried {
                    held -= usize::from(!self.current(path)?);
                }
            }
            if held <= cap {
                let pages = if held > 0 { carried.into_iter().collect() } else { HashSet::new() };
                rare.push((stem.clone(), pages));
            }
        }
        Ok(rare)
    }

    /// Whether the page's status lets a turn carry it.
    pub fn in_use(&self, path: &str) -> Result<bool, Reason> {
        let facts = self.pages.facts(path)?;
        Ok(match facts.status.as_deref() {
            Some(status) => !self.rules.not_carried.contains(&registry_token(status)?),
            None => true,
        })
    }

    /// `_is_current_page`.
    pub fn current(&self, path: &str) -> Result<bool, Reason> {
        let speaks = path.ends_with(".md") && self.pages.speaks(path)? && self.pages.page(path)?.superseded_by.is_empty();
        Ok(speaks && self.in_use(path)?)
    }

    /// `_page_title`, or the path of a page without one.
    pub fn title(&self, path: &str) -> Result<String, Reason> {
        if !path.ends_with(".md") {
            return Ok(String::new());
        }
        let control = self.reader.control;
        let title = match self.pages.in_layer(path)? {
            // The manifest of a collection has no row among the stored pages.
            true => match header_value(&self.pages.manifest_text(path)?, "title", control)
                .ok_or_else(|| control.refusal(Reason::PageUnported))?
            {
                Some(Y::Str(title)) => Some(title),
                None | Some(Y::Null) => None,
                Some(_) => return Err(Reason::PageUnported),
            },
            false => self.pages.written_title(path)?,
        };
        let title = match title.filter(|title| !title.is_empty()) {
            Some(title) => title,
            None => self.pages.page(path)?.title.clone(),
        };
        Ok(title.trim_matches(crate::search::query::space).to_owned())
    }

    /// `carry_named_groups`: the pages that hold two rare words which the turn says together, by phrase. A word of
    /// `skipped` counts for none. `contacts` gets what found each page, for a turn with an owner's clause.
    pub fn groups(&self, skipped: &str, contacts: &mut Contacts) -> Result<Vec<Hits>, Reason> {
        let mut stems = self.pairable(self.turn)?;
        if !skipped.is_empty() {
            let skipped = self.pairable(skipped)?;
            stems.retain(|stem| !skipped.contains(stem));
        }
        if stems.len() < self.rules.least_rare || self.corpus()? < self.rules.least_pages as i64 {
            return Ok(Vec::new());
        }
        let rare = self.rare(&stems)?;
        if rare.is_empty() {
            return Ok(Vec::new());
        }
        let sentences = placed(self.turn)?;
        let telling: BTreeSet<&str> = rare.iter().map(|(stem, _)| stem.as_str()).collect();
        let together = occurrences(&sentences, &telling, &telling, self.rules.window);
        let paired = if telling.len() >= self.rules.least_rare { together.as_slice() } else { &[] };
        let pairs: BTreeSet<Pair> = paired.iter().map(|(.., pair)| pair.clone()).collect();
        // Two words that no page holds together name nothing. So they ask nothing, and they do not join the phrases on
        // both sides of them.
        let holders: HashMap<&str, &HashSet<String>> = rare.iter().map(|(stem, pages)| (stem.as_str(), pages)).collect();
        let held: Vec<Occurrence> = paired
            .iter()
            .filter(|(.., (one, other))| !holders[one.as_str()].is_disjoint(holders[other.as_str()]))
            .cloned()
            .collect();
        let phrases = self.phrases(&sentences, &held);
        // The budget keeps the rarest words of the query, and with more words than it holds the last phrases would not
        // rank their pages.
        let words: HashSet<&String> = phrases.iter().flatten().flat_map(|(one, other)| [one, other]).collect();
        let budget = match words.len() <= self.rules.most_units {
            true => self.rules.budget(),
            false => Budget { most_units: self.rules.more_units, most_stems: self.rules.more_stems, ..self.rules.budget() },
        };
        let units = said(&self.language.content(self.turn)?)?;
        let fetch = self.fetch_size()?;
        let mut searches: Vec<(Vec<Pair>, usize)> = phrases.into_iter().map(|phrase| (phrase, fetch)).collect();
        if searches.len() > self.rules.most_phrases {
            // Past the runaway bound the last phrases share one search, which holds as many rows as their own would have.
            let shared = searches.split_off(self.rules.most_phrases - 1);
            let rows = fetch * shared.len();
            searches.push((shared.into_iter().flat_map(|(phrase, _)| phrase).collect(), rows));
        }
        let mut groups = Vec::new();
        for (phrase, fetch) in searches {
            let ask = Ask { units: &units, limit: fetch, among: None, kept: true, bounded: Some((1, budget)) };
            let found = self.ranked(&ask, |_| Test::Groups(phrase.iter().map(both).collect()))?;
            let full = found.len() >= fetch;
            let hits = self.current_hits(found)?;
            let (lettered, numeric): (Vec<&Pair>, Vec<&Pair>) = phrase.iter().partition(|(one, other)| {
                one.chars().chain(other.chars()).any(letter)
            });
            if numeric.is_empty() && self.scopes.is_empty() {
                if !hits.is_empty() {
                    groups.push(hits);
                }
                continue;
            }
            // Numbers alone name no page: another pair of the phrase must stand on it, or its title hold them.
            let mut supported = Vec::new();
            for (path, score) in &hits {
                let page = self.pages.page(path)?;
                let stems: HashSet<String> = said_on(&self.written(&format!("{} {}", page.title_norm, page.body_norm)))?
                    .into_iter()
                    .flat_map(|unit| unit.stems)
                    .collect();
                let told: Vec<&&Pair> =
                    lettered.iter().filter(|(one, other)| stems.contains(one) && stems.contains(other)).collect();
                if numeric.is_empty() || !told.is_empty() {
                    supported.push((path.clone(), *score));
                    self.touch(contacts, path, &sentences, together.iter().filter(|(.., pair)| told.contains(&&pair)));
                }
            }
            if !supported.is_empty() {
                groups.push(supported);
            }
            if !numeric.is_empty() && !full {
                let numbers: Vec<Occurrence> =
                    together.iter().filter(|(.., pair)| numeric.contains(&pair)).cloned().collect();
                let mut titles = Vec::new();
                for (path, score) in &hits {
                    titles.push((path.clone(), *score, self.pages.page(path)?.title.clone()));
                }
                groups.extend(self.titled(&sentences, &stems, titles, &numbers, false, contacts)?);
            }
        }
        if groups.is_empty() {
            groups = self.loose(&sentences, &stems, &rare, &pairs, contacts)?;
        }
        Ok(groups)
    }

    /// `_carry_components`: the phrases of the words said together. Words in an owner's clause and words outside it are
    /// never one phrase.
    fn phrases(&self, sentences: &[Sentence], together: &[Occurrence]) -> Vec<Vec<Pair>> {
        let mut clauses: BTreeMap<Option<usize>, BTreeSet<Pair>> = BTreeMap::new();
        for one in together {
            let place = place(sentences, one);
            let clause = self.scopes.iter().position(|scope| scope.holds(place));
            clauses.entry(clause).or_default().insert(one.3.clone());
        }
        clauses.values().flat_map(components).collect()
    }

    /// Note where the words stand that found a page.
    fn touch<'o>(&self, contacts: &mut Contacts, path: &str, sentences: &[Sentence], by: impl Iterator<Item = &'o Occurrence>) {
        if !self.scopes.is_empty() {
            contacts.entry(path.to_owned()).or_default().extend(by.map(|one| place(sentences, one)));
        }
    }

    /// The text without its stopwords, for a page: `content_words`.
    fn written(&self, text: &str) -> String {
        let words: Vec<String> = tokens_again(&super::tokens::name(text))
            .into_iter()
            .filter(|word| !self.language.stopword(word))
            .collect();
        words.join(" ")
    }

    fn current_hits(&self, found: Hits) -> Result<Hits, Reason> {
        let mut hits = Vec::new();
        for (path, score) in found {
            if self.current(&path)? {
                hits.push((path, score));
            }
        }
        Ok(hits)
    }

    /// `_carry_title_groups`: a rare word said beside a common one names a page by its title alone.
    fn loose(
        &self,
        sentences: &[Sentence],
        stems: &[String],
        rare: &[(String, HashSet<String>)],
        strict: &BTreeSet<Pair>,
        contacts: &mut Contacts,
    ) -> Result<Vec<Hits>, Reason> {
        let telling: BTreeSet<&str> = rare.iter().map(|(stem, _)| stem.as_str()).collect();
        let every: BTreeSet<&str> = stems.iter().map(String::as_str).chain(telling.iter().copied()).collect();
        let mut together = occurrences(sentences, &telling, &every, self.rules.window);
        together.retain(|(.., pair)| !strict.contains(pair));
        let pairs: BTreeSet<&Pair> = together.iter().map(|(.., pair)| pair).collect();
        if pairs.is_empty() {
            return Ok(Vec::new());
        }
        let units = said(&self.language.content(self.turn)?)?;
        let fetch = self.fetch_size()?;
        let ask = Ask { units: &units, limit: fetch, among: None, kept: true, bounded: None };
        let found = self.ranked(&ask, |_| Test::Groups(pairs.iter().copied().map(both).collect()))?;
        if found.len() >= fetch {
            return Ok(Vec::new());
        }
        let current = self.current_hits(found)?;
        let mut titles = Vec::new();
        for (path, score) in &current {
            let title = self.title(path)?;
            if !title.is_empty() {
                titles.push((path.clone(), *score, title));
            }
        }
        let groups = self.titled(sentences, stems, titles, &together, true, contacts)?;
        let lettered = |stem: &&String| stem.chars().any(letter);
        let lone: Vec<&String> = rare.iter().filter(|(_, held)| !held.is_empty()).map(|(stem, _)| stem).filter(lettered).collect();
        let unseen = rare.iter().filter(|(_, held)| held.is_empty()).map(|(stem, _)| stem).filter(lettered).count();
        let words = stems.iter().filter(lettered).count();
        if groups.is_empty() && lone.len() == 1 && 2 * unseen <= words {
            return self.beside(sentences, lone[0], &current, &together, contacts);
        }
        Ok(groups)
    }

    /// `_loose_body_group`: the pages whose text says the one rare word in a sentence with a word said beside it.
    fn beside(
        &self,
        sentences: &[Sentence],
        lone: &str,
        current: &Hits,
        together: &[Occurrence],
        contacts: &mut Contacts,
    ) -> Result<Vec<Hits>, Reason> {
        let wanted: BTreeSet<&Pair> = together
            .iter()
            .map(|(.., pair)| pair)
            .filter(|(one, other)| (one == lone || other == lone) && [one, other].iter().all(|stem| stem.chars().any(letter)))
            .collect();
        let partners: BTreeSet<&str> =
            wanted.iter().flat_map(|(one, other)| [one.as_str(), other.as_str()]).filter(|stem| *stem != lone).collect();
        let mut kept = Vec::new();
        for (path, score) in current {
            if wanted.is_empty() {
                break;
            }
            let page = self.pages.page(path)?;
            let text = placed_on(&format!("{}\n{}", page.title_norm, page.body_norm))?;
            let mut told: BTreeSet<&Pair> = BTreeSet::new();
            for sentence in &text {
                let mut lone_at: Vec<usize> = Vec::new();
                let mut partner_at: Vec<(usize, &str)> = Vec::new();
                for (place, (_, unit)) in sentence.iter().enumerate().filter(|(_, (_, unit))| !unit.run) {
                    for stem in &unit.stems {
                        if stem == lone {
                            lone_at.push(place);
                        } else if let Some(partner) = partners.get(stem.as_str()) {
                            partner_at.push((place, *partner));
                        }
                    }
                }
                for (place, partner) in partner_at {
                    if lone_at.iter().any(|at| *at != place) {
                        told.extend(wanted.get(&pair(lone, partner)).copied());
                    }
                }
            }
            if !told.is_empty() {
                kept.push((path.clone(), *score));
                self.touch(contacts, path, sentences, together.iter().filter(|(.., pair)| told.contains(pair)));
            }
        }
        Ok(if kept.is_empty() { Vec::new() } else { vec![kept] })
    }

    /// `_qualified_carry_title_groups`: the pages whose title the turn says, and (`partial`) those whose title holds a
    /// pair that it says elsewhere.
    fn titled(
        &self,
        sentences: &[Sentence],
        stems: &[String],
        titles: Vec<(String, f64, String)>,
        together: &[Occurrence],
        partial: bool,
        contacts: &mut Contacts,
    ) -> Result<Vec<Hits>, Reason> {
        struct Title {
            path: String,
            score: f64,
            stems: HashSet<String>,
            sentences: Vec<Vec<Vec<String>>>,
        }
        let spoken = |words: &Sentence| -> Vec<Vec<String>> { words.iter().map(|(_, unit)| spoken(unit)).collect() };
        let eligible: HashSet<&String> = stems.iter().collect();
        let mut candidates = Vec::new();
        for (path, score, title) in titles {
            let written: HashSet<String> = said_on(&self.written(&title))?
                .into_iter()
                .filter(|unit| !unit.run)
                .flat_map(|unit| unit.stems)
                .collect();
            let sentences = placed_on(&title)?.iter().filter(|words| !words.is_empty()).map(spoken).collect();
            candidates.push(Title { path, score, stems: written, sentences });
        }
        let turn: Vec<Vec<Vec<String>>> = sentences.iter().map(spoken).collect();
        let mut matches: BTreeSet<(usize, usize, usize)> = BTreeSet::new();
        for title in &candidates {
            let [words] = title.sentences.as_slice() else { continue };
            if !title.stems.iter().all(|stem| eligible.contains(stem)) || words.iter().any(Vec::is_empty) {
                continue;
            }
            for (id, said) in turn.iter().enumerate() {
                for (start, window) in said.windows(words.len()).enumerate() {
                    let end = start + words.len();
                    let named = |(sentence, left, right, _): &Occurrence| {
                        *sentence == id && start <= *left && left < right && *right < end
                    };
                    if window == words.as_slice() && together.iter().any(named) {
                        matches.insert((id, start, end));
                    }
                }
            }
        }
        let inner = |one: &(usize, usize, usize)| {
            matches.iter().any(|outer| outer != one && outer.0 == one.0 && outer.1 <= one.1 && one.2 <= outer.2)
        };
        let matches: Vec<(usize, usize, usize)> = matches.iter().copied().filter(|one| !inner(one)).collect();
        let mut qualified: Vec<(Vec<(usize, usize, usize)>, HashSet<usize>)> = Vec::new();
        for (id, start, end) in &matches {
            let phrase = &turn[*id][*start..*end];
            let mut supporting: HashSet<usize> = (0..candidates.len())
                .filter(|at| candidates[*at].sentences.iter().any(|words| words.windows(phrase.len()).any(|w| w == phrase)))
                .collect();
            let mut spans = vec![(*id, *start, *end)];
            let mut rest = Vec::new();
            for (others, paths) in std::mem::take(&mut qualified) {
                if others.iter().any(|(sentence, left, right)| sentence == id && left < end && start < right) {
                    spans.extend(others);
                    supporting.extend(paths);
                } else {
                    rest.push((others, paths));
                }
            }
            rest.push((spans, supporting));
            qualified = rest;
        }
        let hit = |title: &Title| (title.path.clone(), title.score);
        let mut groups: Vec<Hits> = qualified
            .iter()
            .map(|(_, paths)| (0..candidates.len()).filter(|at| paths.contains(at)).map(|at| hit(&candidates[at])).collect())
            .collect();
        let elsewhere = |(sentence, left, right, (one, other)): &&Occurrence| {
            partial
                && one.chars().chain(other.chars()).any(letter)
                && !matches.iter().any(|(id, start, end)| {
                    id == sentence && ((start <= left && left < end) || (start <= right && right < end))
                })
        };
        let holds = |title: &Title, (one, other): &Pair| title.stems.contains(one) && title.stems.contains(other);
        let remaining: Vec<Occurrence> = together.iter().filter(elsewhere).cloned().collect();
        for phrase in self.phrases(sentences, &remaining) {
            let group: Hits =
                candidates.iter().filter(|title| phrase.iter().any(|pair| holds(title, pair))).map(hit).collect();
            if !group.is_empty() {
                groups.push(group);
            }
        }
        for (at, title) in candidates.iter().enumerate() {
            let within = |(sentence, left, right, _): &Occurrence| {
                qualified.iter().any(|(spans, paths)| {
                    paths.contains(&at)
                        && spans.iter().any(|(id, start, end)| id == sentence && start <= left && left < right && right < end)
                })
            };
            let by = together.iter().filter(|one| holds(title, &one.3) && (elsewhere(one) || within(one)));
            self.touch(contacts, &title.path, sentences, by);
        }
        // A group of a matched title is never empty: the title itself is in it.
        Ok(groups)
    }

    /// `title_listing`: the pages that hold two words of the turn, and those of them whose title says two together.
    pub fn listing(&self) -> Result<Titled, Reason> {
        let units = said(self.turn)?;
        let mut seen: Vec<&Unit> = Vec::new();
        for unit in &units {
            if !seen.contains(&unit) {
                seen.push(unit);
            }
        }
        if seen.len() < 2 {
            return Ok(Titled { window: Vec::new(), named: Vec::new(), more: false });
        }
        let limit = self.fetch_size()?;
        let ask = Ask { units: &units, limit, among: None, kept: true, bounded: Some((2, self.rules.budget())) };
        let window = self.ranked(&ask, |units| Test::Words(2, counted(units)))?;
        let sentences = placed(self.turn)?;
        let mut named = Vec::new();
        for (path, score) in &window {
            if self.names(&sentences, &self.title(path)?)? && self.current(path)? {
                named.push((path.clone(), *score));
            }
        }
        let more = window.len() >= limit && named.last() == window.last();
        Ok(Titled { window, named, more })
    }

    fn names(&self, sentences: &[Sentence], title: &str) -> Result<bool, Reason> {
        names(sentences, title, self.rules.window, None)
    }

    /// `named_domains`: the pages that a phrase names alone, best first.
    pub fn domains(&self, groups: &[Hits], exclude: &HashSet<&str>) -> Hits {
        let mut alone: BTreeMap<&str, f64> = BTreeMap::new();
        for group in groups {
            let live: Vec<&(String, f64)> = group.iter().filter(|(path, _)| !exclude.contains(path.as_str())).collect();
            if let [(path, score)] = live.as_slice() {
                if *score > self.rules.least_score {
                    let known = alone.entry(path).or_insert(*score);
                    *known = known.max(*score);
                }
            }
        }
        let mut hits: Hits = alone.into_iter().map(|(path, score)| (path.to_owned(), score)).collect();
        hits.sort_by(better);
        hits.truncate(self.rules.most_pages);
        hits
    }

    /// `named_uncarried`: every phrase gives its best page before any phrase gives its second, so a subject with many
    /// pages never takes the places of a subject with one.
    pub fn uncarried(&self, groups: &[Hits], exclude: &HashSet<&str>) -> Uncarried {
        let ranked: Vec<Hits> = groups
            .iter()
            .map(|group| {
                let mut hits: Hits = group.iter().filter(|(path, _)| !exclude.contains(path.as_str())).cloned().collect();
                hits.sort_by(better);
                hits
            })
            .collect();
        let mut pages: Vec<String> = Vec::new();
        for turn in 0..ranked.iter().map(Vec::len).max().unwrap_or_default() {
            let mut round: Hits = ranked.iter().filter_map(|hits| hits.get(turn)).cloned().collect();
            round.sort_by(better);
            for (path, _) in round {
                if !pages.contains(&path) {
                    pages.push(path);
                }
            }
        }
        let cut = pages.len() > self.rules.most_named;
        pages.truncate(self.rules.most_named);
        Uncarried { pages, cut }
    }

    /// How many pages a listing shows.
    pub fn most_named(&self) -> usize {
        self.rules.most_named
    }
}

/// The better page first, then by path.
fn better(one: &(String, f64), other: &(String, f64)) -> Ordering {
    other.1.total_cmp(&one.1).then_with(|| one.0.cmp(&other.0))
}

/// The first `limit` pages of the scope among `sql`'s rows that hold what `test` asks. `kept` leaves pages out.
fn passing(
    conn: &Connection,
    sql: &str,
    values: Vec<Value>,
    (clause, kept): &(String, Vec<Value>),
    test: &Test,
    limit: usize,
) -> rusqlite::Result<Hits> {
    let mut page = conn.prepare_cached(&format!("SELECT p.path FROM pages p WHERE p.rowid = ? AND p.in_kb = 1{clause}"))?;
    let mut read = conn.prepare_cached("SELECT stemmed FROM fts WHERE rowid = ?")?;
    let hits = best_first(conn, sql, values, limit, |at| {
        let values = std::iter::once(Value::Integer(at)).chain(kept.iter().cloned());
        let Some(path) = page.query_row(params_from_iter(values), |row| row.get(0)).optional()? else { return Ok(None) };
        let stemmed: String = read.query_row([at], |row| row.get(0))?;
        let stemmed: HashSet<&str> = stemmed.split(' ').collect();
        Ok(test.passes(|stem| stemmed.contains(stem)).then_some(path))
    })?;
    Ok(hits.into_iter().map(|(path, score)| (path, -score)).collect())
}

fn any(stems: &[String]) -> String {
    let quoted: Vec<String> = stems.iter().map(|stem| format!("\"{stem}\"")).collect();
    quoted.join(" OR ")
}

fn all(stems: &[String]) -> String {
    let quoted: Vec<String> = stems.iter().map(|stem| format!("\"{stem}\"")).collect();
    quoted.join(" AND ")
}

fn both(pair: &Pair) -> Vec<String> {
    vec![pair.0.clone(), pair.1.clone()]
}

fn pair(one: &str, other: &str) -> Pair {
    if one <= other { (one.to_owned(), other.to_owned()) } else { (other.to_owned(), one.to_owned()) }
}

/// The distinct stems of a word that can be said beside another; none for a run of an unspaced script.
fn spoken(unit: &Unit) -> Vec<String> {
    if unit.run { Vec::new() } else { distinct(unit).into_iter().cloned().collect() }
}

/// `token_units` of the turn's text.
fn said(text: &str) -> Result<Vec<Unit>, Reason> {
    words::units(text, true).map_err(|_| Reason::NotPorted)
}

/// `token_units` of a page's text. A word in a script whose stemmer is not ported equals none of the turn's words, so
/// it stands as a word without stems. A letter that the worker may not know refuses.
fn said_on(text: &str) -> Result<Vec<Unit>, Reason> {
    if let Ok(units) = words::units(text, true) {
        return Ok(units);
    }
    let mut units = Vec::new();
    for word in text.split(|c: char| !words::letter_or_number(c) && !words::mark(c)).filter(|word| !word.is_empty()) {
        match words::units(word, true) {
            Ok(found) => units.extend(found),
            Err(_) if words::foreign(word) => units.push(Unit { stems: Vec::new(), run: false }),
            Err(_) => return Err(Reason::PageUnported),
        }
    }
    Ok(units)
}

/// `_positioned_units`: the words of each sentence with the token that each comes from.
pub fn placed(turn: &str) -> Result<Vec<Sentence>, Reason> {
    sentences(turn, &|text| normalize(text), &said)
}

fn placed_on(text: &str) -> Result<Vec<Sentence>, Reason> {
    sentences(text, &|text| Ok(super::tokens::name(text)), &said_on)
}

fn sentences(
    text: &str,
    normal: &impl Fn(&str) -> Result<String, Reason>,
    units: &impl Fn(&str) -> Result<Vec<Unit>, Reason>,
) -> Result<Vec<Sentence>, Reason> {
    let mut sentences = Vec::new();
    // A stretch of marks ends one sentence, and so does one at either end of the text.
    let mut parts: Vec<&str> = Vec::new();
    let mut start = 0;
    let mut chars = text.char_indices().peekable();
    while let Some((at, c)) = chars.next() {
        if !ENDS.contains(c) {
            continue;
        }
        let mut end = at + c.len_utf8();
        while let Some((next, c)) = chars.next_if(|(_, c)| ENDS.contains(*c)) {
            end = next + c.len_utf8();
        }
        parts.push(&text[start..at]);
        start = end;
    }
    parts.push(&text[start..]);
    let mut before = 0;
    for part in parts {
        let mut words = Vec::new();
        let written = tokens_again(&normal(part)?);
        for (index, token) in (before..).zip(&written) {
            for part in token.split(['\'', '-']).filter(|part| !part.is_empty()) {
                words.extend(units(part)?.into_iter().map(|unit| (index, unit)));
            }
        }
        before += written.len();
        sentences.push(words);
    }
    Ok(sentences)
}

/// Where in the turn stand two words said together (`_carry_occurrence_positions`).
fn place(sentences: &[Sentence], (sentence, left, right, _): &Occurrence) -> (usize, usize) {
    (sentences[*sentence][*left].0, sentences[*sentence][*right].0)
}

/// `_pair_occurrences`: each two different words said near each other, of which one is telling.
fn occurrences(sentences: &[Sentence], telling: &BTreeSet<&str>, wanted: &BTreeSet<&str>, window: usize) -> Vec<Occurrence> {
    let mut found = Vec::new();
    if telling.is_empty() || wanted.len() < 2 {
        return found;
    }
    for (id, words) in sentences.iter().enumerate() {
        let placed: Vec<(usize, usize, String)> = words
            .iter()
            .enumerate()
            .flat_map(|(place, (index, unit))| spoken(unit).into_iter().map(move |stem| (*index, place, stem)))
            .filter(|(.., stem)| wanted.contains(stem.as_str()))
            .collect();
        for (at, (left_at, left_place, left)) in placed.iter().enumerate() {
            for (right_at, right_place, right) in &placed[at + 1..] {
                if right_at - left_at > window {
                    break;
                }
                let one_tells = telling.contains(left.as_str()) || telling.contains(right.as_str());
                if left != right && left_place != right_place && one_tells {
                    found.push((id, *left_place, *right_place, pair(left, right)));
                }
            }
        }
    }
    found
}

/// `phrase_components`: pairs that share a word are one phrase.
fn components(pairs: &BTreeSet<Pair>) -> Vec<Vec<Pair>> {
    let mut groups: Vec<(HashSet<String>, BTreeSet<Pair>)> = Vec::new();
    for pair in pairs {
        let mut stems: HashSet<String> = both(pair).into_iter().collect();
        let mut merged = BTreeSet::from([pair.clone()]);
        let mut rest = Vec::new();
        for (known, members) in groups {
            if known.is_disjoint(&stems) {
                rest.push((known, members));
            } else {
                stems.extend(known);
                merged.extend(members);
            }
        }
        rest.push((stems, merged));
        groups = rest;
    }
    groups.into_iter().map(|(_, members)| members.into_iter().collect()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// One word of the turn with its ending must not name a title by itself, or any note with that name leads.
    #[test]
    fn a_word_and_its_ending_are_one_word_of_a_title() {
        let named = |turn: &str, title: &str| names(&placed(turn).unwrap(), title, 8, None).unwrap();
        for apostrophe in ["'", "\u{2019}"] {
            let title = format!("Marlow{apostrophe}s position on harbour tolls");
            assert!(!named(&format!("Recall Marlow{apostrophe}s viewing history"), &title));
            assert!(named(&format!("What was Marlow{apostrophe}s position?"), &title));
        }
        // Hyphens join separate words.
        assert!(named("the low-tide plan", "Low-tide walks"));
    }

    /// A recall that ranks a page it must leave out, or that counts one toward its limit, loses a lead without a sign.
    #[test]
    fn the_pages_that_pass_come_by_score_and_then_by_path() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE pages(path TEXT PRIMARY KEY, in_kb INTEGER NOT NULL);
             CREATE VIRTUAL TABLE fts USING fts5(stemmed);
             INSERT INTO pages VALUES ('raw/a.md', 1), ('out.md', 0), ('z.md', 1), ('y.md', 1), ('x.md', 1), ('w.md', 1);
             INSERT INTO fts(stemmed) VALUES ('tide tide kelp crane'), ('tide tide kelp crane'), ('tide kelp crane crane'),
               ('tide kelp crane crane'), ('tide tide gull gull'), ('tide kelp crane crane crane crane'), ('tide tide kelp crane');",
        )
        .unwrap();
        let sql = "SELECT rowid, bm25(fts) FROM fts WHERE fts MATCH ? ORDER BY bm25(fts)";
        let kept = (" AND NOT (substr(p.path, 1, ?) = ?)".to_owned(), vec![Value::Integer(4), Value::Text("raw/".to_owned())]);
        let test = Test::Groups(vec![vec!["tide".to_owned(), "kelp".to_owned()]]);
        let found = |kept: &(String, Vec<Value>), limit| {
            let hits = passing(&conn, sql, vec![Value::Text("tide".to_owned())], kept, &test, limit).unwrap();
            assert!(hits.iter().all(|(_, score)| *score > 0.0), "a better page has a higher score: {hits:?}");
            hits.into_iter().map(|(path, _)| path).collect::<Vec<_>>()
        };
        assert_eq!(found(&kept, 9), ["y.md", "z.md", "w.md"]);
        assert_eq!(found(&kept, 1), ["y.md"]);
        assert_eq!(found(&Default::default(), 2), ["raw/a.md", "y.md"]);
    }
}
