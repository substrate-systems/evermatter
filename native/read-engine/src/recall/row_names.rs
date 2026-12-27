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
pub(crate) const MAX_ROWS: i64 = 5;

/// What makes the names of an index comparable: a recall and a title search read by the same rules.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Rules {
    version: i64,
    rules: String,
    stops: HashSet<String>,
    profile: String,
    instance: String,
    /// The search that a recall offers for a name. A title search is that search.
    pub title_move: Option<J>,
}

pub(super) struct Checked {
    pub weak: Option<String>,
    pub uncovered: bool,
}

/// How the index stands to one Records collection of the store (`row_name_index.snapshot`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Standing {
    /// It holds the collection's names as the store has them now.
    Current,
    /// It has not read the collection's last change.
    Behind,
    /// It read the collection and left its names out, as for one with too many rows.
    Uncovered,
    /// The rows are derived, and the index reads none of those.
    Derived,
}

/// How the index stands to the store.
pub(crate) struct Coverage {
    /// Each Records collection of the store, by its id.
    pub collections: HashMap<String, Standing>,
    /// The index was made at each collection's very last state, and holds none that is gone.
    unmoved: bool,
}

/// What tells one state of a collection from the next: its instance, generation, head, the transaction of that head and
/// the version of its manifest (`record_word_index.State`).
type State = (String, i64, Option<String>, i64, i64);

impl Rules {
    pub(super) fn read(&self, db: &Connection, reader: &Reader, texts: &[&str]) -> Result<Checked, Reason> {
        let uncovered = self
            .coverage(db, reader.conn)
            .map_err(reader.fail(Reason::IndexBehind))?;
        let weak = check(db, texts, &self.stops, reader.control)?;
        Ok(Checked { weak, uncovered })
    }

    /// Whether the index leaves some collection out. An error unless it holds the store's very last state.
    fn coverage(&self, db: &Connection, store: &Connection) -> rusqlite::Result<bool> {
        let found = self
            .standing(db, store)?
            .filter(|found| found.unmoved)
            .ok_or(rusqlite::Error::QueryReturnedNoRows)?;
        Ok(found.collections.values().any(|standing| *standing != Standing::Current))
    }

    /// The name keys of a text.
    pub(crate) fn keys(&self, text: &str) -> Result<Vec<String>, Reason> {
        keys(text, &self.stops)
    }

    /// `row_name_index.snapshot`: how the index stands to every collection. None for an index that was made by another
    /// version or by other rules.
    pub(crate) fn standing(&self, db: &Connection, store: &Connection) -> rusqlite::Result<Option<Coverage>> {
        let version: i64 = db.query_row("PRAGMA user_version", [], |row| row.get(0))?;
        if version != self.version {
            return Ok(None);
        }
        let mut read = db.prepare_cached(
            "SELECT collection,instance,generation,head,head_txn,manifest_version,rules,uncovered FROM collections",
        )?;
        let mut held = HashMap::new();
        let mut rows = read.query([])?;
        while let Some(row) = rows.next()? {
            let state: State = (row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?);
            if row.get::<_, String>(6)? != self.rules {
                return Ok(None);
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
        let (mut collections, mut unmoved) = (HashMap::new(), true);
        while let Some(row) = rows.next()? {
            let id: String = row.get(0)?;
            let standing = if row.get(1)? {
                Standing::Derived
            } else {
                let now: State = (row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?, row.get(6)?);
                let before = held.remove(&id);
                unmoved &= before.as_ref().is_some_and(|(before, _)| *before == now);
                match before {
                    Some((before, uncovered)) if before == now || unchanged(store, &id, &before, &now)? => {
                        if uncovered { Standing::Uncovered } else { Standing::Current }
                    }
                    _ => Standing::Behind,
                }
            };
            collections.insert(id, standing);
        }
        Ok(Some(Coverage { collections, unmoved: unmoved && held.is_empty() }))
    }
}

/// `record_word_index._current`: whether the collection went on from the state `read` to `now` without a change to a row.
/// A head that no longer stands at its transaction says that the store was restored.
fn unchanged(store: &Connection, id: &str, read: &State, now: &State) -> rusqlite::Result<bool> {
    let ((instance, generation, head, head_txn, manifest), (now_instance, now_generation, _, now_txn, now_manifest)) = (read, now);
    if (instance, generation, manifest) != (now_instance, now_generation, now_manifest) {
        return Ok(false);
    }
    store
        .prepare_cached(
            "SELECT EXISTS(SELECT 1 FROM txns WHERE txn_id=?2 AND collection_id=?1 AND event_hash=?3)
             AND NOT EXISTS(SELECT 1 FROM txns WHERE collection_id=?1 AND txn_id>?2 AND txn_id<=?4
                            AND generation_after<>generation_before)",
        )?
        .query_row(params![id, head_txn, head, now_txn], |row| row.get(0))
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
             CREATE TABLE txns(txn_id, collection_id, event_hash, generation_before, generation_after);
             INSERT INTO collections VALUES ('a',0,'test',1,'head',1);
             INSERT INTO txns VALUES (4,'a','head',0,1);",
            )
            .unwrap();
        assert!(rules.coverage(&db, &store).is_err());
        db.execute_batch(
            "PRAGMA user_version=1;
             CREATE TABLE collections(collection,instance,generation,head,head_txn,manifest_version,rules,uncovered);
             INSERT INTO collections VALUES ('a','',1,'head',4,1,'current',NULL);",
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
    fn an_index_is_behind_only_where_a_row_changed_or_the_history_is_another() {
        let db = Connection::open_in_memory().unwrap();
        let store = Connection::open_in_memory().unwrap();
        let rules = Rules {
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
             CREATE TABLE txns(txn_id, collection_id, event_hash, generation_before, generation_after);
             INSERT INTO collections VALUES ('a',0,'test',1,'first',1),('b',0,'test',3,'other',1),('c',1,'test',1,'c',1),
                 ('d',0,'another',1,'d',1);
             INSERT INTO txns VALUES (1,'a','first',0,1),(2,'b','other',2,3);",
            )
            .unwrap();
        db.execute_batch(
            "PRAGMA user_version=1;
             CREATE TABLE collections(collection,instance,generation,head,head_txn,manifest_version,rules,uncovered);
             INSERT INTO collections VALUES ('a','',1,'first',1,1,'current',NULL),('b','',3,'other',2,1,'current','too many');",
        )
        .unwrap();
        let standing = |id: &str| {
            let found = rules.standing(&db, &store).unwrap().unwrap();
            (found.collections.get(id).copied(), found.unmoved)
        };
        let change = |connection: &Connection, sql: &str| assert_eq!(connection.execute(sql, []).unwrap(), 1, "{sql}");
        assert_eq!(standing("a"), (Some(Standing::Current), true));
        assert_eq!(standing("b"), (Some(Standing::Uncovered), true));
        assert_eq!(standing("c"), (Some(Standing::Derived), true));
        assert_eq!(standing("d"), (None, true));

        // An event that changes no row.
        change(&store, "INSERT INTO txns VALUES (3,'a','second',1,1)");
        change(&store, "UPDATE collections SET audit_head='second' WHERE collection_id='a'");
        assert_eq!(standing("a"), (Some(Standing::Current), false));
        // The rows went to another state and back to this count of changes.
        change(&store, "UPDATE txns SET generation_before=0 WHERE txn_id=3");
        assert_eq!(standing("a"), (Some(Standing::Behind), false));
        change(&store, "UPDATE txns SET generation_before=1 WHERE txn_id=3");
        // A restored store has another event where the index read its head.
        change(&store, "UPDATE txns SET event_hash='restored' WHERE txn_id=1");
        assert_eq!(standing("a"), (Some(Standing::Behind), false));
        change(&store, "UPDATE txns SET event_hash='first' WHERE txn_id=1");
        for lasting in ["generation=2", "manifest_version=2"] {
            change(&store, &format!("UPDATE collections SET {lasting} WHERE collection_id='a'"));
            assert_eq!(standing("a"), (Some(Standing::Behind), false), "{lasting}");
            change(&store, "UPDATE collections SET generation=1, manifest_version=1 WHERE collection_id='a'");
        }
        change(&store, "INSERT INTO store_meta VALUES ('instance','restored')");
        assert_eq!(standing("a"), (Some(Standing::Behind), false));
        change(&store, "DELETE FROM store_meta");
        change(&db, "DELETE FROM collections WHERE collection='a'");
        assert_eq!(standing("a"), (Some(Standing::Behind), false));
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
