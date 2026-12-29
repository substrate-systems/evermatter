//! The records of small datasets that a search finds by a value inside them (`dataset_values.search`).
//!
//! A record matches when one part of it, the fields below one path, holds enough of the query's rare words and at
//! least one of them stands in a value, or when the query is an identifier that stands inside a value. The index names
//! the record, and the dataset's own file says what a hit shows of it.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::path::Path;
use std::sync::{Arc, Mutex};

use rusqlite::Connection;
use serde::Deserialize;

use crate::journal::Position;
use crate::protocol::Reason;
use crate::read::{steady_file, Reader};
use crate::sha256;

use super::dataset::{self, Shape};
use super::pages::Pages;
use super::query::Query;
use super::{words, State};

/// `read_engine_search_state._values`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Values {
    pub file: String,
    /// What the index records about how it was written (`dataset_values._meta`).
    meta: BTreeMap<String, String>,
    /// The inspection states of a dataset whose values are indexed.
    statuses: HashSet<String>,
    most_bytes: i64,
    /// How short and how long an identifier may be to be looked for inside a value.
    compact: (usize, usize),
    part_fields: usize,
    coverage: f64,
    /// Whether this Python's `sum` carries what each addition rounds off, as it does from 3.12 on.
    compensated: bool,
    /// From how many datasets on a set of words is too common, and the share and the number that is.
    gate: (usize, f64, f64),
    /// How many records are looked at for the words and for an identifier, and how many datasets become hits.
    most_records: usize,
    most_rows: usize,
    most_hits: usize,
    shape: Shape,
}

/// A page that describes a dataset, and the dataset's own path.
struct Card {
    path: String,
    original: String,
    hash: String,
    /// The digest of the dataset's own bytes.
    bytes: String,
}

/// A dataset that a value in it brought (`_hit`). What a hit says about it is on its card.
pub struct Found {
    pub card: String,
    pub original: String,
    pub excerpt: String,
    pub passage: String,
    /// Whether the last records of the dataset are not searched.
    pub cut: bool,
}

/// The datasets with a value that the query finds, the best first. Refuses when only Python can bring the index up to
/// date or read the file.
pub fn search(
    reader: &Reader,
    index: Option<&Connection>,
    search: &State,
    query: &Query,
    pages: &Pages,
) -> Result<Vec<Found>, Reason> {
    let config = &search.values;
    let groups = query.value_groups(&search.function_stems);
    let identifier = identifier(&query.text, config.compact);
    if groups.is_empty() && identifier.is_none() {
        return Ok(Vec::new());
    }
    if query.vault {
        // Python reads the page of a data file wherever it is, and `cards` only those that the store holds.
        let outside = "SELECT path FROM pages WHERE in_kb < 1 AND in_vault = 1";
        let mut outside = reader.conn.prepare_cached(outside).map_err(reader.fail(Reason::StoreError))?;
        let paths = outside.query_map([], |row| row.get(0)).and_then(|rows| rows.collect::<Result<Vec<String>, _>>());
        if paths.map_err(reader.fail(Reason::StoreError))?.iter().any(|path| pages.card(path)) {
            return Err(Reason::DatasetValues);
        }
    }
    if pages.behind()?.paths().any(|path| pages.card(path)) {
        return Err(Reason::DerivationBehind);
    }
    let held = cards(reader, config, &search.captured, pages)?;
    // Which page recall may show is asked anew: a receipt that silences one is no page of the store.
    let mut cards = Vec::new();
    for card in held.iter() {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        if pages.recalled_in(&card.path, true)? {
            cards.push(card);
        }
    }
    if cards.is_empty() {
        return Ok(Vec::new());
    }
    let index = index.ok_or(Reason::DatasetValues)?;
    let fail = reader.fail(Reason::DatasetValues);
    let records = records(index, config, &cards).map_err(&fail)?.ok_or(Reason::DatasetValues)?;
    let mut best = if groups.is_empty() {
        HashMap::new()
    } else {
        Lane::read(index, &records, &groups, cards.len()).and_then(|lane| lane.best(index, config)).map_err(&fail)?
    };
    if let Some(identifier) = &identifier {
        for record in holding(index, identifier, &records, config.most_rows).map_err(&fail)? {
            let whole = Best { record, coverage: 1.0, size: 1, fields: None };
            best.entry(records[&record]).or_insert(whole);
        }
    }
    let mut ranked = Vec::new();
    for (at, best) in best {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        ranked.push((cards[at], pages.page(&cards[at].path)?, best));
    }
    // The words come before an identifier, and of two datasets that match alike the newer one leads.
    ranked.sort_by(|(card, page, one), (other, beside, next)| {
        (one.fields.is_none().cmp(&next.fields.is_none()))
            .then(next.coverage.total_cmp(&one.coverage))
            .then(one.size.cmp(&next.size))
            .then_with(|| beside.updated.cmp(&page.updated))
            .then_with(|| card.original.cmp(&other.original))
    });
    ranked.truncate(config.most_hits.min(query.value_limit));
    let needle = identifier.as_deref().unwrap_or_default();
    ranked.iter().map(|(card, _, best)| found(reader, index, &config.shape, card, best, needle, query)).collect()
}

/// What a hit shows of the record.
fn found(
    reader: &Reader,
    index: &Connection,
    shape: &Shape,
    card: &Card,
    best: &Best,
    needle: &str,
    query: &Query,
) -> Result<Found, Reason> {
    let fail = reader.fail(Reason::DatasetValues);
    let root = Path::new(&reader.state.vault.root);
    let file = root.join(&card.original);
    // Python reads no file that stands behind a link or a mount, and none that has another hard link.
    let direct = std::fs::canonicalize(root).is_ok_and(|root| std::fs::canonicalize(&file).ok() == Some(root.join(&card.original)));
    let (bytes, _) = steady_file(root, &card.original).ok_or(Reason::DatasetValues)?;
    if !direct || !card.original.to_ascii_lowercase().ends_with(".json") || sha256::hex_digest(&bytes) != card.bytes {
        return Err(Reason::DatasetValues);
    }
    let (records, cut) = dataset::records(&bytes, shape).ok_or(Reason::DatasetValues)?;
    let number: i64 = index
        .prepare_cached("SELECT record_no FROM records WHERE id = ?")
        .and_then(|mut statement| statement.query_row([best.record], |row| row.get(0)))
        .map_err(&fail)?;
    let record = usize::try_from(number).ok().and_then(|number| records.get(number)).ok_or(Reason::DatasetValues)?;
    // The index names the matching fields by their place, so both must read the same record.
    let fields = fields(index, best.record).map_err(&fail)?;
    if !fields.iter().map(|(_, path)| path).eq(record.iter().map(|(path, _)| path)) {
        return Err(Reason::DatasetValues);
    }
    let matching: Vec<usize> = match &best.fields {
        Some(held) => (0..fields.len()).filter(|at| held.contains(&fields[*at].0)).collect(),
        None => record.iter().position(|(_, text)| run(text).contains(needle)).into_iter().collect(),
    };
    let (excerpt, passage) = dataset::shown(record, &matching, shape, query)?;
    Ok(Found { card: card.path.clone(), original: card.original.clone(), excerpt, passage, cut })
}

/// The cards that qualify (`_card_of`), as far as their pages say it. They are kept while no page's row changes and the
/// vault's types of a captured Source stay the same.
fn cards(
    reader: &Reader,
    config: &Values,
    sources: &HashSet<String>,
    pages: &Pages,
) -> Result<Arc<Vec<Card>>, Reason> {
    type Known = Option<(String, Position, HashSet<String>, Arc<Vec<Card>>)>;
    static KNOWN: Mutex<Known> = Mutex::new(None);
    let root = &reader.state.vault.root;
    let known = || KNOWN.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let fail = reader.fail(Reason::StoreError);
    let at = Position::read(&reader.conn).map_err(&fail)?;
    if let (Some(at), Some((held, seen, types, cards))) = (&at, known().as_ref()) {
        if held == root && seen == at && types == sources {
            return Ok(cards.clone());
        }
    }
    let mut paths = Vec::new();
    {
        let mut every = reader.conn.prepare_cached("SELECT path FROM store_pages").map_err(&fail)?;
        let mut rows = every.query([]).map_err(&fail)?;
        while let Some(row) = rows.next().map_err(&fail)? {
            reader.control.stop_reason().map_or(Ok(()), Err)?;
            let path = row.get_ref(0).map_err(&fail)?.as_str().map_err(|_| Reason::StoreError)?;
            if pages.card(path) {
                paths.push(path.to_owned());
            }
        }
    }
    let mut facts = reader
        .conn
        .prepare_cached(
            "SELECT g.content_hash, json_extract(g.ranking_json, '$.page_type'), \
             json_extract(p.frontmatter_json, '$.source_type'), \
             json_type(p.frontmatter_json, '$.data_file') = 'text' \
             AND json_type(p.frontmatter_json, '$.binary_sha256') = 'text' \
             AND json_type(p.frontmatter_json, '$.binary_size') = 'integer' \
             AND json_type(p.frontmatter_json, '$.inspection_status') = 'text', \
             json_extract(p.frontmatter_json, '$.data_file'), \
             json_extract(p.frontmatter_json, '$.binary_size'), \
             json_extract(p.frontmatter_json, '$.inspection_status'), \
             json_extract(p.frontmatter_json, '$.binary_sha256') \
             FROM store_pages p JOIN pages g ON g.path = p.path \
             WHERE p.path = ? AND g.in_kb = 1 AND g.in_vault = 1 AND p.frontmatter_json IS NOT NULL",
        )
        .map_err(&fail)?;
    let mut cards = Vec::new();
    for path in paths {
        let mut rows = facts.query([&path]).map_err(&fail)?;
        let Some(row) = rows.next().map_err(&fail)? else { continue };
        // Read as one, so a value of another type is simply no card.
        if row.get::<_, Option<bool>>(3).map_err(&fail)? != Some(true) {
            continue;
        }
        let page_type: Option<String> = row.get(1).map_err(&fail)?;
        let source_type: Option<String> = row.get(2).unwrap_or(None);
        // `find_types.is_dataset_card_under`: the two spellings that the page format fixes.
        let card = page_type.as_deref() == Some("dataset")
            || (page_type.is_some_and(|held| sources.contains(&held)) && source_type.as_deref() == Some("dataset-export"));
        let original: String = row.get(4).map_err(&fail)?;
        let size: i64 = row.get(5).map_err(&fail)?;
        let status: String = row.get(6).map_err(&fail)?;
        if !card || path.get(..path.len() - 3) != Some(original.as_str()) || size > config.most_bytes || !config.statuses.contains(&status) {
            continue;
        }
        let (hash, bytes) = (row.get(0).map_err(&fail)?, row.get(7).map_err(&fail)?);
        cards.push(Card { path, original, hash, bytes });
    }
    let cards = Arc::new(cards);
    if let Some(at) = at {
        *known() = Some((root.clone(), at, sources.clone(), cards.clone()));
    }
    Ok(cards)
}

/// The records of these datasets, each with its dataset. None when the index was written in another way, or when it
/// lacks the current bytes of one of them (`_reconcile`).
fn records(index: &Connection, config: &Values, cards: &[&Card]) -> rusqlite::Result<Option<HashMap<i64, usize>>> {
    let meta: BTreeMap<String, String> = index
        .prepare_cached("SELECT key, value FROM meta")?
        .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?
        .collect::<Result<_, _>>()?;
    if meta != config.meta {
        return Ok(None);
    }
    let mut held = index.prepare_cached("SELECT card_hash FROM datasets WHERE original_path = ?")?;
    let mut below = index.prepare_cached("SELECT id FROM records WHERE original_path = ?")?;
    let mut records = HashMap::new();
    for (at, card) in cards.iter().enumerate() {
        let mut row = held.query([&card.original])?;
        let current = row.next()?.is_some_and(|row| row.get_ref(0).is_ok_and(|hash| hash.as_str() == Ok(&card.hash)));
        if !current {
            return Ok(None);
        }
        let mut rows = below.query([&card.original])?;
        while let Some(row) = rows.next()? {
            records.insert(row.get(0)?, at);
        }
    }
    Ok(Some(records))
}

/// The record of a dataset that matches best (`_Match`).
struct Best {
    record: i64,
    /// The share of the query's weight that the part holds, and how many fields it has.
    coverage: f64,
    size: usize,
    /// The fields of the part that hold a word of it. None when an identifier found the record.
    fields: Option<HashSet<i64>>,
}

/// The query's words over the index, each a group of stems.
struct Lane<'a> {
    groups: &'a [Vec<String>],
    records: &'a HashMap<i64, usize>,
    /// By group: the record and the field of each row that holds it, in the field's path or its value.
    held: Vec<Vec<(i64, i64)>>,
    weights: Vec<f64>,
    datasets: usize,
}

impl<'a> Lane<'a> {
    fn read(
        index: &Connection,
        records: &'a HashMap<i64, usize>,
        groups: &'a [Vec<String>],
        datasets: usize,
    ) -> rusqlite::Result<Lane<'a>> {
        let mut held = Vec::new();
        let mut weights = Vec::new();
        for group in groups {
            let rows = rows(index, &format!("({})", every(group)), |record| records.contains_key(&record))?;
            let holding: HashSet<usize> = rows.iter().map(|(record, _)| records[record]).collect();
            // The fewer datasets hold a word, the more it weighs.
            weights.push((1.0 + datasets as f64 / (holding.len() as f64 + 1.0)).ln());
            held.push(rows);
        }
        Ok(Lane { groups, records, held, weights, datasets })
    }

    /// By dataset, the record that explains most of the query by its smallest part. Of two alike, the one that the
    /// index ranks first wins.
    fn best(&self, index: &Connection, config: &Values) -> rusqlite::Result<HashMap<usize, Best>> {
        let total = sum(self.weights.iter().copied(), config.compensated);
        // A number is exact, so the part must hold each word with a digit, and all of them in one value.
        let exact: Vec<usize> = (0..self.groups.len())
            .filter(|at| self.groups[*at].iter().any(|stem| stem.chars().any(char::is_numeric)))
            .collect();
        let candidates = self.candidates(index, config, total)?;
        let kept: HashSet<i64> = candidates.iter().copied().collect();
        let kept = |record: i64| kept.contains(&record);
        let ids = |rows: &[(i64, i64)]| rows.iter().filter(|(record, _)| kept(*record)).map(|(_, field)| *field).collect();
        let held: Vec<HashSet<i64>> = self.held.iter().map(|rows| ids(rows)).collect();
        // A word touches a value when the value holds one of its stems; a number needs all of them there.
        let mut whole: Vec<HashSet<i64>> = Vec::new();
        let mut touching: Vec<HashSet<i64>> = Vec::new();
        for group in self.groups {
            whole.push(ids(&rows(index, &format!("words : ({})", every(group)), kept)?));
            touching.push(if group.len() > 1 {
                let any: Vec<String> = group.iter().map(|stem| phrase(stem)).collect();
                ids(&rows(index, &format!("({}) AND words : ({})", every(group), any.join(" OR ")), kept)?)
            } else {
                whole[whole.len() - 1].clone()
            });
        }
        let mut common: HashMap<Vec<usize>, bool> = HashMap::new();
        let mut datasets: HashMap<usize, Best> = HashMap::new();
        for record in candidates {
            let mut parts: BTreeMap<String, HashSet<i64>> = BTreeMap::new();
            let mut wanted: BTreeSet<String> = BTreeSet::new();
            for (field, path) in fields(index, record)? {
                let found = held.iter().any(|fields| fields.contains(&field));
                for above in above(&path) {
                    if found {
                        wanted.insert(above.to_owned());
                    }
                    parts.entry(above.to_owned()).or_default().insert(field);
                }
            }
            for part in wanted.iter().map(|above| &parts[above]) {
                let holds = |fields: &HashSet<i64>| part.iter().any(|field| fields.contains(field));
                let found: Vec<usize> = (0..held.len()).filter(|at| holds(&held[*at])).collect();
                let together = exact.is_empty()
                    || part.iter().any(|field| exact.iter().all(|at| whole[*at].contains(field)));
                let coverage = sum(found.iter().map(|at| self.weights[*at]), config.compensated) / total;
                if part.len() > config.part_fields
                    || !together
                    || !found.iter().any(|at| holds(&touching[*at]))
                    || coverage < config.coverage
                    || *common.entry(found.clone()).or_insert_with(|| self.common(&found, config))
                {
                    continue;
                }
                let better = |best: &Best| (coverage, best.size) > (best.coverage, part.len());
                let dataset = self.records[&record];
                if datasets.get(&dataset).is_none_or(better) {
                    let holding = |field: &&i64| found.iter().any(|at| held[*at].contains(*field));
                    let fields = Some(part.iter().filter(holding).copied().collect());
                    datasets.insert(dataset, Best { record, coverage, size: part.len(), fields });
                }
            }
        }
        Ok(datasets)
    }

    /// The records to look at, as the index ranks them. One without any of the words that weigh more than half of the
    /// query together cannot explain enough of it.
    fn candidates(&self, index: &Connection, config: &Values, total: f64) -> rusqlite::Result<Vec<i64>> {
        let mut heaviest: Vec<usize> = (0..self.groups.len()).collect();
        heaviest.sort_by(|one, next| self.weights[*next].total_cmp(&self.weights[*one]));
        let mut picked = Vec::new();
        let mut weight = 0.0;
        for at in heaviest {
            picked.push(format!("({})", every(&self.groups[at])));
            weight += self.weights[at];
            if weight > total / 2.0 {
                break;
            }
        }
        let mut statement = index.prepare_cached(
            "SELECT f.record_id FROM value_fields JOIN fields f ON f.id = value_fields.rowid \
             WHERE value_fields MATCH ? ORDER BY value_fields.rank",
        )?;
        let mut rows = statement.query([picked.join(" OR ")])?;
        let mut candidates = Vec::new();
        let mut seen = HashSet::new();
        while candidates.len() < config.most_records {
            let Some(row) = rows.next()? else { break };
            let record = row.get(0)?;
            if self.records.contains_key(&record) && seen.insert(record) {
                candidates.push(record);
            }
        }
        Ok(candidates)
    }

    /// Whether so many datasets hold these words in one record that they name none of them.
    fn common(&self, groups: &[usize], config: &Values) -> bool {
        let (least, share, number) = config.gate;
        if self.datasets < least {
            return false;
        }
        let mut both: Option<HashSet<i64>> = None;
        for at in groups {
            let records = self.held[*at].iter().map(|(record, _)| *record);
            both = Some(match both {
                None => records.collect(),
                Some(held) => records.filter(|record| held.contains(record)).collect(),
            });
        }
        let holding: HashSet<usize> = both.unwrap_or_default().iter().map(|record| self.records[record]).collect();
        holding.len() as f64 > number.max(share * self.datasets as f64)
    }
}

/// Python's `sum` of floats. A `compensated` one carries what each addition rounds off.
fn sum(weights: impl Iterator<Item = f64>, compensated: bool) -> f64 {
    let (mut total, mut lost) = (0.0_f64, 0.0);
    for weight in weights {
        let next = total + weight;
        lost += if total.abs() >= weight.abs() { (total - next) + weight } else { (weight - next) + total };
        total = next;
    }
    if compensated { total + lost } else { total }
}

/// The fields of a record, each by its row and its path, in the order of the file.
fn fields(index: &Connection, record: i64) -> rusqlite::Result<Vec<(i64, String)>> {
    index
        .prepare_cached("SELECT id, path FROM fields WHERE record_id = ? ORDER BY field_no")?
        .query_map([record], |row| Ok((row.get(0)?, row.get(1)?)))?
        .collect()
}

/// The first records with a value that holds this run of letters and digits, as the index ranks them.
fn holding(
    index: &Connection,
    identifier: &str,
    records: &HashMap<i64, usize>,
    most: usize,
) -> rusqlite::Result<Vec<i64>> {
    index
        .prepare_cached("SELECT rowid FROM value_compact WHERE value_compact MATCH ? ORDER BY value_compact.rank")?
        .query_map([phrase(identifier)], |row| row.get(0))?
        .filter(|record| record.as_ref().map_or(true, |record| records.contains_key(record)))
        .take(most)
        .collect()
}

/// The record and the field of each row that `expression` finds, for the records that `kept` names.
fn rows(index: &Connection, expression: &str, kept: impl Fn(i64) -> bool) -> rusqlite::Result<Vec<(i64, i64)>> {
    let mut statement = index.prepare_cached(
        "SELECT f.record_id, f.id FROM value_fields JOIN fields f ON f.id = value_fields.rowid \
         WHERE value_fields MATCH ?",
    )?;
    let mut rows = statement.query([expression])?;
    let mut found = Vec::new();
    while let Some(row) = rows.next()? {
        let record = row.get(0)?;
        if kept(record) {
            found.push((record, row.get(1)?));
        }
    }
    Ok(found)
}

fn every(group: &[String]) -> String {
    group.iter().map(|stem| phrase(stem)).collect::<Vec<_>>().join(" AND ")
}

/// One FTS5 string.
fn phrase(text: &str) -> String {
    format!("\"{}\"", text.replace('"', "\"\""))
}

/// `""` and each path above a dotted field path (`_prefixes`).
fn above(path: &str) -> impl Iterator<Item = &str> {
    std::iter::once("").chain(path.match_indices('.').map(|(at, _)| &path[..at]))
}

/// The letters and digits of a text as one run (`_compact`).
fn run(text: &str) -> String {
    words::folded(text).chars().filter(|c| words::letter_or_number(*c)).collect()
}

/// The query as one run, when that can be an identifier (`_needles`).
fn identifier(query: &str, (least, most): (usize, usize)) -> Option<String> {
    let run = run(query);
    ((least..=most).contains(&run.chars().count()) && run.chars().any(char::is_numeric)).then_some(run)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config() -> Values {
        Values {
            file: String::new(),
            meta: BTreeMap::from([("schema".to_owned(), "1".to_owned())]),
            statuses: HashSet::new(),
            most_bytes: 0,
            compact: (6, 64),
            part_fields: 3,
            coverage: 0.5,
            compensated: true,
            gate: (3, 0.5, 1.0),
            most_records: 2,
            most_rows: 2,
            most_hits: 3,
            shape: Shape::default(),
        }
    }

    /// Records as `path=value` fields, each the one record of its dataset.
    fn index(datasets: &[&[&str]]) -> (Connection, HashMap<i64, usize>) {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE fields(id INTEGER PRIMARY KEY, record_id INTEGER, field_no INTEGER, path TEXT);
             CREATE VIRTUAL TABLE value_fields USING fts5(paths, words);",
        )
        .unwrap();
        for (at, fields) in datasets.iter().enumerate() {
            for (place, field) in fields.iter().enumerate() {
                let (path, value) = field.split_once('=').unwrap();
                let row = (at as i64, place as i64, path);
                conn.execute("INSERT INTO fields(record_id, field_no, path) VALUES (?, ?, ?)", row).unwrap();
                conn.execute(
                    "INSERT INTO value_fields(rowid, paths, words) VALUES (?, ?, ?)",
                    (conn.last_insert_rowid(), path, value),
                )
                .unwrap();
            }
        }
        (conn, (0..datasets.len()).map(|at| (at as i64, at)).collect())
    }

    fn groups(query: &[&str]) -> Vec<Vec<String>> {
        query.iter().map(|word| word.split('+').map(str::to_owned).collect()).collect()
    }

    fn finds(datasets: &[&[&str]], query: &[&str]) -> bool {
        let (conn, records) = index(datasets);
        let groups = groups(query);
        !Lane::read(&conn, &records, &groups, datasets.len()).unwrap().best(&conn, &config()).unwrap().is_empty()
    }

    /// A match that is read as none loses the record that Python shows first.
    #[test]
    fn a_record_is_found_by_the_rare_words_in_one_part() {
        let ship: &[&str] = &["ship.name=brigantine", "ship.port=harbor", "crew=nine"];
        assert!(finds(&[ship, &["a=x"]], &["brigantine"]));
        // The name of a field alone finds nothing, and helps when a value of the part matches too.
        assert!(!finds(&[ship, &["a=x"]], &["port"]));
        assert!(finds(&[ship, &["a=x"]], &["port", "brigantine"]));
        // The words that no dataset holds outweigh the one that is there.
        assert!(!finds(&[ship, &["a=x"]], &["harbor", "tide", "moon"]));
        // Each part holds one of the two words, and only the whole record holds both, which is too large.
        let wide: &[&str] = &["a.b=brigantine", "c.d=harbor", "e=1", "f=2"];
        assert!(finds(&[wide, &["a=x"]], &["brigantine", "harbor"]));
        assert!(!finds(&[wide, &["a=x"]], &["brigantine", "harbor", "tide"]));
    }

    /// An account number that shares one group of digits with another must not find it.
    #[test]
    fn a_number_stands_whole_in_one_value() {
        let account: &[&str] = &["iban=ee12 3456", "note=ee12 paid", "day=7"];
        assert!(finds(&[account, &["a=x"]], &["ee12", "3456"]));
        assert!(!finds(&[account, &["a=x"]], &["ee12", "7"]));
        assert!(!finds(&[account, &["a=x"]], &["ee12", "9999"]));
    }

    /// A word that most datasets hold names none of them.
    #[test]
    fn words_that_many_datasets_hold_find_nothing() {
        let common: &[&str] = &["state=ready"];
        assert!(!finds(&[common, common, common, common], &["ready"]));
        assert!(finds(&[common, &["a=x"], &["a=y"], &["a=z"]], &["ready"]));
    }

    /// The hit would show another record of the dataset than Python's, or lines that do not match.
    #[test]
    fn the_smallest_part_of_the_first_ranked_record_leads() {
        let both: &[&str] = &["name=brigantine", "berth.quay=harbor", "berth.side=east", "berth.name=harbor brigantine"];
        let near: &[&str] = &["name=brigantine", "berth=harbor"];
        let (conn, records) = index(&[both, near, near, &["a=x"]]);
        let records = records.into_iter().map(|(record, at)| (record, at / 3)).collect();
        let groups = groups(&["harbor", "brigantine"]);
        let best = |most_records| {
            let lane = Lane::read(&conn, &records, &groups, 2).unwrap();
            let best = lane.best(&conn, &Values { most_records, ..config() }).unwrap().remove(&0).unwrap();
            (best.record, best.size, best.fields.unwrap().len())
        };
        assert_eq!(best(3), (1, 2, 2));
        // Of all records Python reads only the best ranked ones.
        assert_eq!(best(1), (0, 3, 2));
    }

    /// Half of the words of a query must count as half of their weight exactly where Python's sum says so. Its older sum
    /// makes three of six equal weights a little less than half.
    #[test]
    fn a_sum_keeps_what_it_rounds_off_where_pythons_does() {
        assert_eq!(sum([0.1; 10].into_iter(), true), 1.0);
        assert_eq!(sum([1e16, 1.0, -1e16].into_iter(), true), 1.0);
        assert_eq!(sum([0.1; 10].into_iter(), false), 0.9999999999999999);
        let half = |compensated| {
            let weights = |count| sum(std::iter::repeat_n(3.0_f64.ln(), count), compensated);
            weights(3) / weights(6)
        };
        assert_eq!((half(true), half(false)), (0.5, 0.49999999999999994));
    }

    #[test]
    fn an_identifier_holds_a_digit_and_enough_characters() {
        assert_eq!(identifier("AB-12 / 34", (6, 64)).as_deref(), Some("ab1234"));
        assert_eq!(identifier("harbor tide", (6, 64)), None);
        assert_eq!(identifier("a 1", (6, 64)), None);
        assert_eq!(above("a.b.c").collect::<Vec<_>>(), ["", "a", "a.b"]);
    }
}
