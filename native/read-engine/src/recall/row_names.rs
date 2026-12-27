//! Hand a possible row match to the governed reader. An ordinary turn stays in the engine.

use std::collections::{HashMap, HashSet};

use rusqlite::{params, Connection};
use serde::Deserialize;
use unicode_normalization::{char::canonical_combining_class, UnicodeNormalization};
use unicode_properties::{GeneralCategory, UnicodeGeneralCategory};

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::search::words::{letter_or_number, mark, run_unit, unspaced};
use crate::store::Control;

/// `row_names.APOSTROPHES`
const APOSTROPHES: &str = "'’‘ʼ´＇`";
/// `row_names.MAX_CHARS`
const MAX_CHARS: usize = 300;
/// `row_names.MAX_WORDS`
const MAX_WORDS: usize = 8;
/// `row_names.TURN_WORDS`
const TURN_WORDS: usize = 512;
/// `record_words.RUN_CHARACTERS_PER_WORD`
const RUN: usize = 3;
/// `row_names.MAX_ROWS`
const MAX_ROWS: i64 = 5;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Rules {
    version: i64,
    rules: String,
    stops: HashSet<String>,
    profile: String,
    instance: String,
    pub title_move: Option<J>,
}

pub(super) struct Checked {
    pub weak: Option<String>,
    pub uncovered: bool,
}

impl Rules {
    pub fn read(&self, db: &Connection, reader: &Reader, texts: &[&str]) -> Result<Checked, Reason> {
        let uncovered = self
            .coverage(db, reader.conn)
            .map_err(reader.fail(Reason::IndexBehind))?;
        let weak = check(db, texts, &self.stops, reader.control)?;
        Ok(Checked { weak, uncovered })
    }

    fn coverage(&self, db: &Connection, store: &Connection) -> rusqlite::Result<bool> {
        let version: i64 = db.query_row("PRAGMA user_version", [], |row| row.get(0))?;
        if version != self.version {
            return Err(rusqlite::Error::QueryReturnedNoRows);
        }
        let mut read = db.prepare_cached(
            "SELECT collection,instance,generation,head,head_txn,manifest_version,rules,uncovered FROM collections",
        )?;
        let mut held = HashMap::new();
        let mut rows = read.query([])?;
        while let Some(row) = rows.next()? {
            let state: (String, i64, String, i64, i64) =
                (row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?);
            if row.get::<_, String>(6)? != self.rules {
                return Err(rusqlite::Error::QueryReturnedNoRows);
            }
            held.insert(
                row.get::<_, String>(0)?,
                (state, row.get::<_, Option<String>>(7)?.is_some()),
            );
        }
        let mut live = store.prepare_cached(
            "SELECT c.collection_id, c.derived, coalesce((SELECT value FROM store_meta WHERE key=?), ''), c.generation, c.audit_head,
             (SELECT coalesce(max(t.txn_id),0) FROM txns t WHERE t.collection_id=c.collection_id), c.manifest_version
             FROM collections c WHERE c.type_name=?")?;
        let mut rows = live.query([&self.instance, &self.profile])?;
        let mut uncovered = false;
        while let Some(row) = rows.next()? {
            if row.get::<_, bool>(1)? {
                uncovered = true;
                continue;
            }
            let (before, skipped) = held
                .remove(&row.get::<_, String>(0)?)
                .ok_or(rusqlite::Error::QueryReturnedNoRows)?;
            if before != (row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?, row.get(6)?) {
                return Err(rusqlite::Error::QueryReturnedNoRows);
            }
            uncovered |= skipped;
        }
        if !held.is_empty() {
            return Err(rusqlite::Error::QueryReturnedNoRows);
        }
        Ok(uncovered)
    }
}

fn fold_name(text: &str) -> Result<String, Reason> {
    let stripped = text.replace(|c: char| APOSTROPHES.contains(c), "");
    let folded = fold::label_key(&stripped).ok_or(Reason::NotPorted)?;
    Ok(folded
        .nfd()
        .filter(|c| canonical_combining_class(*c) == 0)
        .nfc()
        .collect())
}

fn keys(text: &str, stops: &HashSet<String>) -> Result<Vec<String>, Reason> {
    if text.chars().count() > MAX_CHARS {
        return Ok(Vec::new());
    }
    let chars: Vec<char> = fold_name(text)?.chars().collect();
    let mut at = 0;
    let mut words = Vec::new();
    while at < chars.len() {
        let start = at;
        let c = chars[at];
        at += 1;
        if !letter_or_number(c) {
            continue;
        }
        let run = unspaced(c);
        while at < chars.len() && (mark(chars[at]) || letter_or_number(chars[at]) && run == unspaced(chars[at])) {
            at += 1;
        }
        words.push(if run {
            run_unit(&chars[start..at]).stems.join(" ")
        } else {
            chars[start..at].iter().collect()
        });
    }
    if words.is_empty() {
        return Ok(Vec::new());
    }
    let mut first = 0;
    while words.len() - first > 2 && stops.contains(&words[first]) {
        first += 1;
    }
    let mut found = vec![words.join(" ")];
    if first > 0 {
        found.push(words[first..].join(" "));
    }
    Ok(found)
}

fn pieces(text: &str, left: &mut usize) -> Result<Vec<(usize, usize, bool)>, Reason> {
    let mut found = Vec::new();
    let mut start = None;
    let mut run = false;
    let mut size = 0;
    for (at, c) in text.char_indices().chain([(text.len(), ' ')]) {
        if mark(c) || APOSTROPHES.contains(c) {
            continue;
        }
        if run || unspaced(c) || !letter_or_number(c) {
            if let Some(from) = start.take() {
                let piece = text[from..at].trim_end_matches(|c: char| APOSTROPHES.contains(c));
                found.push((from, from + piece.len(), run));
            }
        }
        if start.is_none() && letter_or_number(c) {
            run = unspaced(c);
            size = if run && found.last().is_some_and(|(_, end, _)| *end == at) {
                size + 1
            } else {
                1
            };
            if !run || size % RUN == 1 {
                *left = left.checked_sub(1).ok_or(Reason::NotPorted)?;
            }
            start = Some(at);
        }
    }
    Ok(found)
}

fn check(
    db: &Connection,
    texts: &[&str],
    stops: &HashSet<String>,
    control: &Control,
) -> Result<Option<String>, Reason> {
    let fail = |_| control.refusal(Reason::IndexBehind);
    let mut lookup = db
        .prepare_cached(
            "SELECT EXISTS(SELECT 1 FROM counts WHERE key=?1 AND (n<=?2 OR flags<>0)),
         EXISTS(SELECT 1 FROM counts c JOIN names n USING(key,collection,field)
                WHERE c.key=?1 AND (c.n<=?2 OR c.flags<>0) AND n.spelling=?3)",
        )
        .map_err(fail)?;
    let mut weak = None;
    let mut left = TURN_WORDS;
    for text in texts {
        let parts = pieces(text, &mut left)?;
        for (i, &(start, _, _)) in parts.iter().enumerate() {
            if let Some(reason) = control.stop_reason() {
                return Err(reason);
            }
            let initial = i == 0 || text[parts[i - 1].1..start].contains(['.', '!', '?', '。', '！', '？', '\n']);
            let (mut size, mut run_size, mut real) = (0, 0, 0);
            for (j, &(at, end, run)) in parts.iter().enumerate().skip(i) {
                run_size = if run && j > i && parts[j - 1].1 == at {
                    run_size + 1
                } else {
                    1
                };
                let counts = !run || run_size % RUN == 1;
                size += usize::from(counts);
                if size > MAX_WORDS {
                    break;
                }
                let apostrophe = text[at..end].rfind(|c: char| APOSTROPHES.contains(c)).map(|k| k + at);
                let mut weight = 0;
                for last in apostrophe.into_iter().chain([end]) {
                    weight = usize::from(counts && (run || !stops.contains(&fold_name(&text[at..last])?)));
                    let raw = &text[start..last];
                    let Some(key) = keys(raw, stops)?.into_iter().next() else {
                        continue;
                    };
                    if key
                        .chars()
                        .all(|c| c == ' ' || c.general_category() == GeneralCategory::DecimalNumber)
                    {
                        continue;
                    }
                    let (held, exact): (bool, bool) = lookup
                        .query_row(params![key, MAX_ROWS, raw], |row| Ok((row.get(0)?, row.get(1)?)))
                        .map_err(fail)?;
                    if held {
                        let capital = raw.to_lowercase() == raw.to_uppercase()
                            || raw.chars().any(char::is_uppercase) && (!initial || i == 0 && j + 1 == parts.len());
                        if real + weight >= 2 || exact && capital {
                            return Err(Reason::NotPorted);
                        }
                        weak.get_or_insert_with(|| raw.to_owned());
                    }
                }
                real += weight;
            }
        }
    }
    Ok(weak)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn both_engines_make_the_same_keys() {
        let cases: Vec<(String, Vec<String>, Vec<String>)> =
            serde_json::from_str(include_str!("../../../../tests/fixtures/row_names.json")).unwrap();
        for (text, stops, expected) in cases {
            assert_eq!(keys(&text, &stops.into_iter().collect()).unwrap(), expected, "{text}");
        }
    }

    #[test]
    fn only_a_current_index_can_answer_even_a_miss() {
        let db = Connection::open_in_memory().unwrap();
        let store = Connection::open_in_memory().unwrap();
        let mut rules = Rules {
            version: 1,
            rules: "current".into(),
            stops: HashSet::new(),
            profile: "test".into(),
            instance: "instance".into(),
            title_move: None,
        };
        store
            .execute_batch(
                "CREATE TABLE collections(collection_id, derived, type_name, generation, audit_head, manifest_version);
             CREATE TABLE store_meta(key, value);
             CREATE TABLE txns(txn_id, collection_id);
             INSERT INTO collections VALUES ('a',0,'test',1,'head',1);",
            )
            .unwrap();
        assert!(rules.coverage(&db, &store).is_err());
        db.execute_batch(
            "PRAGMA user_version=1;
             CREATE TABLE collections(collection,instance,generation,head,head_txn,manifest_version,rules,uncovered);
             INSERT INTO collections VALUES ('a','',1,'head',0,1,'current',NULL);",
        )
        .unwrap();
        assert!(!rules.coverage(&db, &store).unwrap());
        db.execute("UPDATE collections SET uncovered='too many'", []).unwrap();
        assert!(rules.coverage(&db, &store).unwrap());
        rules.version = 2;
        assert!(rules.coverage(&db, &store).is_err());
        rules.version = 1;
        rules.rules = "changed".into();
        assert!(rules.coverage(&db, &store).is_err());
        rules.rules = "current".into();
        store.execute("UPDATE collections SET generation=2", []).unwrap();
        assert!(rules.coverage(&db, &store).is_err());
    }

    #[test]
    fn only_a_possible_match_leaves_the_engine() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE counts(key, collection, field, flags, n);
             CREATE TABLE names(key, collection, field, spelling);
             INSERT INTO counts VALUES ('quillmere','c','label',0,1),('silver lake city','c','city',0,40),
                 ('north quay inn','c','place',1,12),('lanterns hour','c','label',0,1),('青空 空文 文庫','c','label',0,1);
             INSERT INTO names VALUES ('quillmere','c','label','Quillmere'),('青空 空文 文庫','c','label','青空文庫');"
        ).unwrap();
        let control = Control::after(100000);
        let stops = HashSet::new();
        for turn in [
            "what about North Quay Inn?",
            "have we watched Quillmere?",
            "Quillmere?",
            "what about Quillmere’s?",
            "the lanterns hour",
            "青空文庫です",
        ] {
            assert_eq!(
                check(&db, &["", turn], &stops, &control),
                Err(Reason::NotPorted),
                "{turn}"
            );
        }
        assert_eq!(
            check(&db, &["Quillmere", "what about it?"], &stops, &control),
            Err(Reason::NotPorted)
        );
        assert_eq!(
            check(&db, &["what about quillmere?"], &stops, &control),
            Ok(Some("quillmere".to_owned()))
        );
        assert_eq!(
            check(&db, &["Quillmere was busy."], &stops, &control),
            Ok(Some("Quillmere".to_owned()))
        );
        assert_eq!(check(&db, &["Silver Lake City"], &stops, &control), Ok(None));
        assert_eq!(check(&db, &["the hour and the lanterns"], &stops, &control), Ok(None));
    }
}
