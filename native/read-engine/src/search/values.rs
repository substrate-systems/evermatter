//! Whether a search meets a value inside a small dataset (`dataset_values.search`). Python then adds the record it
//! found to the hits. This port decides only that the lane finds nothing: where it finds a record, or cannot tell,
//! the search refuses.
//!
//! A record matches when one part of it, the fields below one path, holds enough of the query's rare words and at
//! least one of them stands in a value. Python reads the best 500 records; every record is read here, so a record
//! past those can only refuse a search that Python answers without it.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::{Arc, Mutex};

use rusqlite::Connection;
use serde::Deserialize;
use unicode_normalization::UnicodeNormalization;

use crate::protocol::Reason;
use crate::read::Reader;

use super::pages::Pages;
use super::query::Query;
use super::State;

/// Rounding must never turn a match into none.
const LEAN: f64 = 1.0e-9;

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
    /// From how many datasets on a set of words is too common, and the share and the number that is.
    gate: (usize, f64, f64),
}

/// A page that describes a dataset, and the dataset's own path.
struct Card {
    original: String,
    hash: String,
}

/// Refuses when the lane finds a record for this query, or when only Python can bring its index up to date.
pub fn quiet(
    reader: &Reader,
    index: Option<&Connection>,
    search: &State,
    query: &Query,
    pages: &Pages,
    revision: Option<i64>,
) -> Result<(), Reason> {
    let config = &search.values;
    let groups = query.value_groups(&search.function_stems);
    let identifier = identifier(&query.text, config.compact);
    if groups.is_empty() && identifier.is_none() {
        return Ok(());
    }
    let cards = cards(reader, config, &search.corrections.types, pages, revision)?;
    if cards.is_empty() {
        return Ok(());
    }
    let index = index.ok_or(Reason::DatasetValues)?;
    let fail = reader.fail(Reason::DatasetValues);
    let records = records(index, config, &cards).map_err(&fail)?.ok_or(Reason::DatasetValues)?;
    if let Some(identifier) = identifier {
        let mut statement = index
            .prepare_cached("SELECT rowid FROM value_compact WHERE value_compact MATCH ?")
            .map_err(&fail)?;
        let mut rows = statement.query([phrase(&identifier)]).map_err(&fail)?;
        while let Some(row) = rows.next().map_err(&fail)? {
            if records.contains_key(&row.get(0).map_err(&fail)?) {
                return Err(Reason::DatasetValues);
            }
        }
    }
    if groups.is_empty() {
        return Ok(());
    }
    let lane = Lane::read(index, &records, &groups, cards.len()).map_err(&fail)?;
    if lane.matches(index, config).map_err(&fail)? {
        return Err(Reason::DatasetValues);
    }
    Ok(())
}

/// The cards that qualify (`_card_of`), kept for the store revision they were read at.
fn cards(
    reader: &Reader,
    config: &Values,
    sources: &HashSet<String>,
    pages: &Pages,
    revision: Option<i64>,
) -> Result<Arc<Vec<Card>>, Reason> {
    type Known = Option<(String, i64, Arc<Vec<Card>>)>;
    static KNOWN: Mutex<Known> = Mutex::new(None);
    let root = &reader.state.vault.root;
    let known = || KNOWN.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let (Some(at), Some((held, seen, cards))) = (revision, known().as_ref()) {
        if held == root && *seen == at {
            return Ok(cards.clone());
        }
    }
    let fail = reader.fail(Reason::StoreError);
    let mut paths = Vec::new();
    {
        let mut every = reader.conn.prepare_cached("SELECT path FROM store_pages").map_err(&fail)?;
        let mut rows = every.query([]).map_err(&fail)?;
        while let Some(row) = rows.next().map_err(&fail)? {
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
             json_extract(p.frontmatter_json, '$.inspection_status') \
             FROM store_pages p JOIN pages g ON g.path = p.path \
             WHERE p.path = ? AND g.in_kb = 1 AND p.frontmatter_json IS NOT NULL",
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
        if !pages.recalled(&path)? {
            continue;
        }
        cards.push(Card { original, hash: row.get(0).map_err(&fail)? });
    }
    let cards = Arc::new(cards);
    if let Some(at) = revision {
        *known() = Some((root.clone(), at, cards.clone()));
    }
    Ok(cards)
}

/// The records of these datasets, each with its dataset. None when the index was written in another way, or when it
/// lacks the current bytes of one of them (`_reconcile`).
fn records(index: &Connection, config: &Values, cards: &[Card]) -> rusqlite::Result<Option<HashMap<i64, usize>>> {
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

    fn matches(&self, index: &Connection, config: &Values) -> rusqlite::Result<bool> {
        let floor = config.coverage * self.weights.iter().sum::<f64>() - LEAN;
        // A number is exact, so the part must hold each word with a digit, and all of them in one value.
        let exact: Vec<usize> = (0..self.groups.len())
            .filter(|at| self.groups[*at].iter().any(|stem| stem.chars().any(char::is_numeric)))
            .collect();
        let mut by_record: HashMap<i64, Vec<usize>> = HashMap::new();
        for (at, rows) in self.held.iter().enumerate() {
            for (record, _) in rows {
                let groups = by_record.entry(*record).or_default();
                if groups.last() != Some(&at) {
                    groups.push(at);
                }
            }
        }
        by_record.retain(|_, groups| {
            groups.iter().map(|at| self.weights[*at]).sum::<f64>() >= floor
                && exact.iter().all(|at| groups.contains(at))
        });
        if by_record.is_empty() {
            return Ok(false);
        }
        let kept = |record: i64| by_record.contains_key(&record);
        let fields = |rows: &[(i64, i64)]| rows.iter().filter(|(record, _)| kept(*record)).map(|(_, field)| *field).collect();
        let held: Vec<HashSet<i64>> = self.held.iter().map(|rows| fields(rows)).collect();
        // A word touches a value when the value holds one of its stems; a number needs all of them there.
        let mut whole: Vec<HashSet<i64>> = Vec::new();
        let mut touching: Vec<HashSet<i64>> = Vec::new();
        for group in self.groups {
            let whole_rows = rows(index, &format!("words : ({})", every(group)), kept)?;
            whole.push(fields(&whole_rows));
            touching.push(if group.len() > 1 {
                let any: Vec<String> = group.iter().map(|stem| phrase(stem)).collect();
                fields(&rows(index, &format!("({}) AND words : ({})", every(group), any.join(" OR ")), kept)?)
            } else {
                whole[whole.len() - 1].clone()
            });
        }
        let mut common: HashMap<Vec<usize>, bool> = HashMap::new();
        let mut paths = index.prepare_cached("SELECT id, path FROM fields WHERE record_id = ?")?;
        for record in by_record.keys() {
            let mut parts: BTreeMap<String, HashSet<i64>> = BTreeMap::new();
            let mut wanted: HashSet<String> = HashSet::new();
            let mut rows = paths.query([record])?;
            while let Some(row) = rows.next()? {
                let (field, path): (i64, String) = (row.get(0)?, row.get(1)?);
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
                if part.len() > config.part_fields
                    || !together
                    || !found.iter().any(|at| holds(&touching[*at]))
                    || found.iter().map(|at| self.weights[*at]).sum::<f64>() < floor
                {
                    continue;
                }
                if !*common.entry(found.clone()).or_insert_with(|| self.common(&found, config)) {
                    return Ok(true);
                }
            }
        }
        Ok(false)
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

/// The query's letters and digits as one run, when they can be an identifier (`_needles`).
fn identifier(query: &str, (least, most): (usize, usize)) -> Option<String> {
    let folded: String = query.nfkc().flat_map(char::to_lowercase).collect::<String>().replace('\u{df}', "ss");
    let run: String = folded.chars().filter(|c| c.is_alphanumeric()).collect();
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
            gate: (3, 0.5, 1.0),
        }
    }

    /// Datasets of one record each, as `path=value` fields.
    fn index(datasets: &[&[&str]]) -> (Connection, HashMap<i64, usize>) {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE fields(id INTEGER PRIMARY KEY, record_id INTEGER, path TEXT);
             CREATE VIRTUAL TABLE value_fields USING fts5(paths, words);",
        )
        .unwrap();
        for (at, fields) in datasets.iter().enumerate() {
            for field in *fields {
                let (path, value) = field.split_once('=').unwrap();
                conn.execute("INSERT INTO fields(record_id, path) VALUES (?, ?)", (at as i64, path)).unwrap();
                conn.execute(
                    "INSERT INTO value_fields(rowid, paths, words) VALUES (?, ?, ?)",
                    (conn.last_insert_rowid(), path, value),
                )
                .unwrap();
            }
        }
        (conn, (0..datasets.len()).map(|at| (at as i64, at)).collect())
    }

    fn finds(datasets: &[&[&str]], query: &[&str]) -> bool {
        let (conn, records) = index(datasets);
        let groups: Vec<Vec<String>> = query.iter().map(|word| word.split('+').map(str::to_owned).collect()).collect();
        Lane::read(&conn, &records, &groups, datasets.len()).unwrap().matches(&conn, &config()).unwrap()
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

    #[test]
    fn an_identifier_holds_a_digit_and_enough_characters() {
        assert_eq!(identifier("AB-12 / 34", (6, 64)).as_deref(), Some("ab1234"));
        assert_eq!(identifier("harbor tide", (6, 64)), None);
        assert_eq!(identifier("a 1", (6, 64)), None);
        assert_eq!(above("a.b.c").collect::<Vec<_>>(), ["", "a", "a.b"]);
    }
}
