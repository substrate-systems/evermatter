//! Hand a possible row match to the governed reader. An ordinary turn stays in the engine.

use std::collections::{HashMap, HashSet};
use std::time::Instant;

use rusqlite::{params, CachedStatement, Connection, OptionalExtension};
use serde::Deserialize;
use unicode_normalization::{char::canonical_combining_class, UnicodeNormalization};
use unicode_properties::{GeneralCategory, UnicodeGeneralCategory};

use crate::fold;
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
/// The part of the recall's time that the walk over the message may take.
const SHARE: u32 = 4;

/// What makes the names of an index comparable: a recall and a title search read by the same rules.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Rules {
    version: i64,
    /// Every table, index and trigger of a whole index, by its type and name (`row_name_index.schema_objects`).
    parts: HashSet<(String, String)>,
    rules: String,
    stops: HashSet<String>,
    profile: String,
    instance: String,
}

pub(super) struct Checked {
    pub weak: Option<String>,
    pub uncovered: bool,
    /// Not all of the message was read.
    pub cut: bool,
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
        let now = Instant::now();
        let until = now + reader.control.deadline().saturating_duration_since(now) / SHARE;
        let Seen { weak, cut } = check(db, texts, &self.stops, reader.control, until)?;
        Ok(Checked { weak, uncovered, cut })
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

    /// `row_name_index._readable`: whether the file is of this version and holds every part of it. Without a trigger the
    /// counts miss a name while the states say that they are current, so a search would say that no row has the title.
    fn readable(&self, db: &Connection) -> rusqlite::Result<bool> {
        let version: i64 = db.query_row("PRAGMA user_version", [], |row| row.get(0))?;
        if version != self.version {
            return Ok(false);
        }
        let mut objects = db.prepare_cached("SELECT type,name FROM sqlite_schema")?;
        let found: HashSet<(String, String)> =
            objects.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?.collect::<Result<_, _>>()?;
        Ok(self.parts.is_subset(&found))
    }

    /// `row_name_index.snapshot`: how the index stands to every collection. None for an index that was made by another
    /// version or by other rules, or that lacks a part.
    pub(crate) fn standing(&self, db: &Connection, store: &Connection) -> rusqlite::Result<Option<Coverage>> {
        if !self.readable(db)? {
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
    let folded = fold::nfkc(&stripped).map(|normal| crate::search::fold_case(&normal)).ok_or(Reason::NotPorted)?;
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

/// How the key of a piece joins the words before it (`row_names._pieces`): as further words, as the next character of one
/// unspaced run, or only by keying the whole stretch, because a character there changes its neighbour.
#[derive(Clone, Copy, PartialEq)]
enum Joins {
    Words,
    Run,
    Whole,
}

/// One spaced word, or one character of an unspaced run, with its marks (`row_names._Piece`).
struct Piece {
    start: usize,
    end: usize,
    /// The same two places, counted in characters.
    from: usize,
    to: usize,
    run: bool,
    /// None when the piece is too long for a key.
    key: Option<String>,
    joins: Joins,
}

/// The key of one piece, and whether a piece that touches it can change that key (`row_names._form`).
fn form(raw: &str, size: usize, run: bool) -> Result<(Option<String>, bool), Reason> {
    if size > MAX_CHARS {
        return Ok((None, true));
    }
    if raw.bytes().all(|byte| byte.is_ascii_alphanumeric()) {
        return Ok((Some(raw.to_ascii_lowercase()), false));
    }
    let folded = fold_name(raw)?;
    let key = whole_key(raw)?;
    let steady = match key.chars().next() {
        Some(c) if run => key == folded && unspaced(c) && key.chars().skip(1).all(mark),
        first => first.is_some() && !folded.chars().any(unspaced),
    };
    Ok((Some(key), !steady))
}

fn whole_key(raw: &str) -> Result<String, Reason> {
    Ok(keys(raw, &HashSet::new())?.into_iter().next().unwrap_or_default())
}

fn quoted(c: char) -> bool {
    APOSTROPHES.contains(c)
}

/// The pieces of `text` within the words that are `left`, and whether that cut it.
fn pieces(text: &str, left: &mut usize) -> Result<(Vec<Piece>, bool), Reason> {
    let mut found: Vec<Piece> = Vec::new();
    let mut open: Option<(usize, usize, bool)> = None;
    let mut size = 0;
    let mut loose_before = false;
    for (place, (at, c)) in text.char_indices().chain([(text.len(), ' ')]).enumerate() {
        if mark(c) || quoted(c) {
            continue;
        }
        if open.is_some_and(|(_, _, run)| run) || unspaced(c) || !letter_or_number(c) {
            if let Some((start, from, run)) = open.take() {
                let raw = text[start..at].trim_end_matches(quoted);
                let to = place - text[start + raw.len()..at].chars().count();
                let (key, loose) = form(raw, to - from, run)?;
                let joins = match found.last() {
                    None => Joins::Words,
                    Some(before) => {
                        let gap = &text[before.end..start];
                        // A second letter of a Hangul syllable takes the one before it in.
                        let second = |key: &String| key.chars().next().is_none_or(|c| ('\u{1161}'..='\u{11ff}').contains(&c));
                        if gap.chars().all(quoted) {
                            match () {
                                _ if loose || loose_before || key.as_ref().is_none_or(second) => Joins::Whole,
                                _ if run && before.run => Joins::Run,
                                _ => Joins::Words,
                            }
                        } else if gap.is_ascii() || from - before.to > MAX_CHARS || !fold_name(gap)?.contains(letter_or_number) {
                            Joins::Words
                        } else {
                            Joins::Whole
                        }
                    }
                };
                loose_before = loose;
                found.push(Piece { start, end: start + raw.len(), from, to, run, key, joins });
            }
        }
        if open.is_none() && letter_or_number(c) {
            let run = unspaced(c);
            size = if run && found.last().is_some_and(|before| before.end == at) { size + 1 } else { usize::from(run) };
            if !run || size % RUN == 1 {
                let Some(fewer) = left.checked_sub(1) else { return Ok((found, true)) };
                *left = fewer;
            }
            open = Some((at, place, run));
        }
    }
    Ok((found, false))
}

/// `row_names.stands`: whether `spelling` is written at this stretch of `text`, with the signs around it that its key
/// leaves out.
fn stands(text: &str, start: usize, end: usize, spelling: &str) -> bool {
    let raw = &text[start..end];
    spelling
        .match_indices(raw)
        .any(|(at, _)| text[..start].ends_with(&spelling[..at]) && text[end..].starts_with(&spelling[at + raw.len()..]))
}

/// The walk over the messages of one recall (`row_names.held_stretches`), up to the first name that Python must read.
struct Walk<'a> {
    next: CachedStatement<'a>,
    /// The collections and fields that hold a name.
    held: CachedStatement<'a>,
    /// The stored spellings of a name in one of them, one after the other.
    spelling: CachedStatement<'a>,
    /// The first key of the index that is not before a key that was asked for.
    nearest: HashMap<String, String>,
}

impl<'a> Walk<'a> {
    fn new(db: &'a Connection) -> rusqlite::Result<Walk<'a>> {
        Ok(Walk {
            next: db.prepare_cached("SELECT key FROM counts WHERE key>=? ORDER BY key LIMIT 1")?,
            held: db.prepare_cached("SELECT collection,field FROM counts WHERE key=? AND (n<=? OR flags<>0)")?,
            spelling: db.prepare_cached(
                "SELECT spelling FROM names WHERE key=? AND collection=? AND field=? AND spelling>? ORDER BY spelling LIMIT 1",
            )?,
            nearest: HashMap::new(),
        })
    }

    fn first_from(&mut self, key: &str) -> rusqlite::Result<&str> {
        if !self.nearest.contains_key(key) {
            let found = self.next.query_row([key], |row| row.get(0)).optional()?.unwrap_or_default();
            self.nearest.insert(key.to_owned(), found);
        }
        Ok(&self.nearest[key])
    }

    /// Whether the index holds a name by this key, and whether the text writes a stored spelling of it at this stretch.
    fn name(&mut self, key: &str, text: &str, start: usize, end: usize) -> rusqlite::Result<(bool, bool)> {
        let number = |c: char| c == ' ' || c.general_category() == GeneralCategory::DecimalNumber;
        if key.chars().all(number) || self.first_from(key)? != key {
            return Ok((false, false));
        }
        let held: Vec<(String, String)> =
            self.held.query_map(params![key, MAX_ROWS], |row| Ok((row.get(0)?, row.get(1)?)))?.collect::<Result<_, _>>()?;
        for (collection, field) in &held {
            let mut last = String::new();
            while let Some(found) =
                self.spelling.query_row([key, collection, field, &last], |row| row.get(0)).optional()?
            {
                last = found;
                if stands(text, start, end, &last) {
                    return Ok((true, true));
                }
            }
        }
        Ok((!held.is_empty(), false))
    }
}

/// The first weak name of a message that is worth a title lookup, and whether not all of the message was read.
#[derive(Debug, Default, PartialEq)]
struct Seen {
    weak: Option<String>,
    cut: bool,
}

/// Look up the names of `texts` while the index has a key that begins with the words so far, and until `until`. An error
/// when Python must read a name.
fn check(
    db: &Connection,
    texts: &[&str],
    stops: &HashSet<String>,
    control: &Control,
    until: Instant,
) -> Result<Seen, Reason> {
    let fail = |_| control.refusal(Reason::IndexBehind);
    let mut walk = Walk::new(db).map_err(fail)?;
    let mut seen = Seen::default();
    let mut left = TURN_WORDS;
    for text in texts {
        let (parts, short) = pieces(text, &mut left)?;
        seen.cut |= short;
        for (i, first) in parts.iter().enumerate() {
            if let Some(reason) = control.stop_reason() {
                return Err(reason);
            }
            if Instant::now() >= until {
                return Ok(Seen { cut: true, ..seen });
            }
            let initial = i == 0 || text[parts[i - 1].end..first.start].contains(['.', '!', '?', '。', '！', '？', '\n']);
            let mut key = first.key.clone();
            // `joined` counts the characters of the key's last run, 0 when it is unknown.
            let (mut size, mut run_size, mut real, mut joined) = (0, 0, 0, usize::from(first.run));
            for (j, part) in parts.iter().enumerate().skip(i) {
                run_size = if part.run && j > i && parts[j - 1].end == part.start { run_size + 1 } else { usize::from(part.run) };
                let counts = !part.run || run_size % RUN == 1;
                size += usize::from(counts);
                if size > MAX_WORDS || part.from - first.from > MAX_CHARS {
                    break;
                }
                if j > i {
                    let before = &parts[j - 1];
                    let held = key.as_deref().unwrap_or_default();
                    // A run of one character is keyed by it, and a longer one by its pairs, so "ab" goes on from "a".
                    let alone = part.joins == Joins::Run && joined < 2;
                    if part.joins != Joins::Whole && !held.is_empty() {
                        let found = walk.first_from(held).map_err(fail)?;
                        let more = found.strip_prefix(held).is_some_and(|rest| alone || rest.is_empty() || rest.starts_with(' '));
                        if !more {
                            break;
                        }
                    }
                    let whole = part.joins == Joins::Whole || part.joins == Joins::Run && joined == 0;
                    (key, joined) = match &part.key {
                        Some(own) if part.to - first.from <= MAX_CHARS => match part.joins {
                            _ if whole => (Some(whole_key(&text[first.start..part.end])?), 0),
                            Joins::Run if alone => (Some(format!("{held}{own}")), joined + 1),
                            Joins::Run => {
                                (Some(format!("{held} {}{own}", before.key.as_deref().unwrap_or_default())), joined + 1)
                            }
                            _ if held.is_empty() || own.is_empty() => (Some(format!("{held}{own}")), usize::from(part.run)),
                            _ => (Some(format!("{held} {own}")), usize::from(part.run)),
                        },
                        _ => (None, usize::from(part.run)),
                    };
                }
                let quote = text[part.start..part.end].rfind(quoted).map(|k| k + part.start);
                let shorter = quote.map(|quote| Ok::<_, Reason>((quote, whole_key(&text[first.start..quote])?))).transpose()?;
                let mut weight = 0;
                for (end, key) in shorter.into_iter().chain([(part.end, key.clone().unwrap_or_default())]) {
                    let raw = &text[first.start..end];
                    let (held, exact) = match key.is_empty() {
                        true => (false, false),
                        false => walk.name(&key, text, first.start, end).map_err(fail)?,
                    };
                    weight = usize::from(counts && (part.run || !stops.contains(&fold_name(&text[part.start..end])?)));
                    if held {
                        let alone = i == 0 && j + 1 == parts.len() && !seen.cut;
                        let capital = raw.to_lowercase() == raw.to_uppercase()
                            || raw.chars().any(char::is_uppercase) && (!initial || alone);
                        if real + weight >= 2 || exact && capital {
                            return Err(Reason::NotPorted);
                        }
                        // One common word in small letters is not worth a title lookup (`row_names.Stretch.likely`).
                        if capital || alone {
                            seen.weak.get_or_insert_with(|| raw.to_owned());
                        }
                    }
                }
                real += weight;
            }
        }
    }
    Ok(seen)
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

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
    fn both_engines_read_the_same_spelling_in_a_turn() {
        let cases: Vec<(String, String, String, bool)> =
            serde_json::from_str(include_str!("../../../../tests/fixtures/row_name_spellings.json")).unwrap();
        for (turn, piece, spelling, expected) in cases {
            let at = turn.find(&piece).unwrap();
            assert_eq!(stands(&turn, at, at + piece.len(), &spelling), expected, "{turn} {spelling}");
        }
    }

    /// What the small indexes of these tests are made of.
    fn parts() -> HashSet<(String, String)> {
        [("table", "collections"), ("index", "by_state")].map(|(kind, name)| (kind.to_owned(), name.to_owned())).into()
    }

    #[test]
    fn only_a_current_index_can_answer_even_a_miss() {
        let db = Connection::open_in_memory().unwrap();
        let store = Connection::open_in_memory().unwrap();
        let mut rules = Rules {
            version: 1,
            parts: parts(),
            rules: "current".into(),
            stops: HashSet::new(),
            profile: "test".into(),
            instance: "instance".into(),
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
             CREATE INDEX by_state ON collections(rules);
             INSERT INTO collections VALUES ('a','',1,'head',4,1,'current',NULL);",
        )
        .unwrap();
        assert!(!rules.coverage(&db, &store).unwrap());
        db.execute("UPDATE collections SET uncovered='too many'", []).unwrap();
        assert!(rules.coverage(&db, &store).unwrap());
        db.execute("DROP INDEX by_state", []).unwrap();
        assert!(rules.standing(&db, &store).unwrap().is_none() && rules.coverage(&db, &store).is_err());
        db.execute("CREATE INDEX by_state ON collections(rules)", []).unwrap();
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
            parts: parts(),
            rules: "current".into(),
            stops: HashSet::new(),
            profile: "test".into(),
            instance: "instance".into(),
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
             CREATE INDEX by_state ON collections(rules);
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
                 ('north quay inn','c','place',1,12),('lanterns hour','c','label',0,1),('青空 空文 文庫','c','label',0,1),
                 ('v','c','label',0,2);
             INSERT INTO names VALUES ('quillmere','c','label','Quillmere'),('青空 空文 文庫','c','label','青空文庫'),
                 ('v','c','label','V#'),('v','c','label','V++');"
        ).unwrap();
        let check = |texts: &[&str]| {
            let until = Instant::now() + Duration::from_secs(60);
            check(&db, texts, &HashSet::new(), &Control::after(100000), until).map(|seen| seen.weak)
        };
        for turn in [
            "what about North Quay Inn?",
            "have we watched Quillmere?",
            "Quillmere?",
            "what about Quillmere’s?",
            "the lanterns hour",
            "青空文庫です",
            "please explain V++",
        ] {
            assert_eq!(check(&["", turn]), Err(Reason::NotPorted), "{turn}");
        }
        assert_eq!(check(&["Quillmere", "what about it?"]), Err(Reason::NotPorted));
        for turn in ["what about quillmere?", "Quillmere was busy.", "Is it? Quillmere was busy."] {
            assert_eq!(check(&[turn]), Ok(None), "{turn}");
        }
        for turn in ["quillmere?", "QUILLMERE", "what about QUILLMERE?"] {
            assert_eq!(check(&[turn]), Ok(Some(turn.trim_end_matches('?').rsplit(' ').next().unwrap().to_owned())));
        }
        assert_eq!(check(&["please explain V"]), Ok(Some("V".to_owned())));
        assert_eq!(check(&["Silver Lake City"]), Ok(None));
        assert_eq!(check(&["the hour and the lanterns"]), Ok(None));
    }

    /// A text, and the two ends of a stretch of it.
    type Place<'t> = (&'t str, usize, usize);

    /// Each stretch of `texts` keyed by itself: its key, its place, its real words, whether a weak name may stand there,
    /// and whether it is all of its text. The walk must find the same names with fewer questions.
    fn every_stretch<'t>(texts: &[&'t str], stops: &HashSet<String>) -> Vec<(String, Place<'t>, usize, bool, bool)> {
        let mut all = Vec::new();
        for &text in texts {
            let (parts, _) = pieces(text, &mut 9999).unwrap();
            for (i, first) in parts.iter().enumerate() {
                let start = first.start;
                let initial =
                    i == 0 || text[parts[i - 1].end..start].contains(['.', '!', '?', '。', '！', '？', '\n']);
                let (mut size, mut run, mut real) = (0, 0, 0);
                for (j, part) in parts.iter().enumerate().skip(i) {
                    run = if part.run && j > i && parts[j - 1].end == part.start { run + 1 } else { usize::from(part.run) };
                    let counts = !part.run || run % RUN == 1;
                    size += usize::from(counts);
                    if size > MAX_WORDS {
                        break;
                    }
                    let quote = text[part.start..part.end].rfind(quoted).map(|at| at + part.start);
                    let mut weight = 0;
                    for end in quote.into_iter().chain([part.end]) {
                        let word = fold_name(&text[part.start..end]).unwrap();
                        weight = usize::from(counts && (part.run || !stops.contains(&word)));
                        let raw = &text[start..end];
                        let key = whole_key(raw).unwrap();
                        if key.chars().all(|c| c == ' ' || c.general_category() == GeneralCategory::DecimalNumber) {
                            continue;
                        }
                        let alone = i == 0 && j + 1 == parts.len();
                        let capital = raw.to_lowercase() == raw.to_uppercase()
                            || raw.chars().any(char::is_uppercase) && (!initial || alone);
                        all.push((key, (text, start, end), real + weight, capital, alone));
                    }
                    real += weight;
                }
            }
        }
        all
    }

    #[test]
    fn the_walk_finds_what_every_stretch_finds() {
        let words = [
            "the", "Lantern", "lantern", "Hour", "Dr", "12", "É", "naïve", "Straße", "a", "Is", "Мир", "ﬁn", "①", "½", "İ", "ß",
        ];
        let runs = [
            "青", "空", "文", "あ", "ガ", "カ", "か\u{3099}", "ｶ", "ﾞ", "ﾟ", "ー", "々", "ヿ", "㈠", "㊀", "一", "가", "각", "ᄀ", "ᅡ", "ᆨ",
            "ㄱ", "ㅏ", "น", "้", "ำ", "ກ", "ຳ", "ໜ", "豈", "𠮷",
        ];
        let signs = [
            " ", " ", " ", " ", ". ", "! ", "。", "\n", "-", "'", "’", "' ", "ʼ", "`", "\u{301}", " \u{301}", "™", "™ ", "Ⓐ", "℃",
            "゛", "・", "_", "\u{200d}", "🙂", "\u{20dd}",
        ];
        let stops: HashSet<String> = ["the", "a", "is"].map(str::to_owned).into();
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE counts(key, collection, field, flags, n); CREATE TABLE names(key, collection, field, spelling);
             INSERT INTO counts VALUES ('','c','label',0,1); INSERT INTO names VALUES ('','c','label','');",
        )
        .unwrap();
        let control = Control::until(Instant::now() + Duration::from_secs(600));
        let mut state = 7u64;
        let mut pick = |n: usize| {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            (state % n as u64) as usize
        };
        for _ in 0..400 {
            let texts = [0, 1].map(|_| {
                (0..pick(14))
                    .map(|_| match pick(5) {
                        0 | 1 => signs[pick(signs.len())],
                        2 | 3 => runs[pick(runs.len())],
                        _ => words[pick(words.len())],
                    })
                    .collect::<String>()
            });
            let texts = texts.each_ref().map(String::as_str);
            let all = every_stretch(&texts, &stops);
            for (key, (text, start, end), ..) in &all {
                let spelling = &text[*start..*end];
                db.execute("UPDATE counts SET key=?", [key]).unwrap();
                db.execute("UPDATE names SET key=?, spelling=?", [key.as_str(), spelling]).unwrap();
                let mut expected = Ok(None);
                for (_, (text, start, end), real, capital, alone) in all.iter().filter(|(held, ..)| held == key) {
                    if *real >= 2 || *capital && stands(text, *start, *end, spelling) {
                        expected = Err(Reason::NotPorted);
                        break;
                    }
                    let likely = (*capital || *alone).then(|| text[*start..*end].to_owned());
                    expected = expected.map(|weak: Option<String>| weak.or(likely));
                }
                let seen = check(&db, &texts, &stops, &control, Instant::now() + Duration::from_secs(60));
                assert_eq!(seen.map(|seen| seen.weak), expected, "{texts:?} {key}");
            }
        }
    }

    #[test]
    fn a_name_found_before_the_time_ends_stays() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE counts(key, collection, field, flags, n); CREATE TABLE names(key, collection, field, spelling);
             INSERT INTO counts VALUES ('quillmere','c','label',0,1);",
        )
        .unwrap();
        let look = |text: &str, until| check(&db, &["", text], &HashSet::new(), &Control::after(100000), until);
        let later = Instant::now() + Duration::from_secs(60);
        assert_eq!(look("have we seen it", Instant::now()), Ok(Seen { weak: None, cut: true }));
        let long = format!("a Quillmere {}", "word ".repeat(TURN_WORDS - 1));
        assert_eq!(look(&long, later), Ok(Seen { weak: Some("Quillmere".to_owned()), cut: true }));
        assert_eq!(look(&long[..long.len() - 5], later), Ok(Seen { weak: Some("Quillmere".to_owned()), cut: false }));
    }
}
