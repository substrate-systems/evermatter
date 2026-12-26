//! Whether the vault spells a tag as the call does (`tag_variants`). Python never changes a tag, but at one level of
//! its engagement it tells the caller of a form that more pages use.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::sync::{Arc, Mutex, PoisonError};

use rusqlite::{Connection, OptionalExtension, params};

use super::rules::New;
use super::words::Words;
use super::{back, require};
use crate::protocol::Reason::ArgsUnported;
use crate::save::Refusal;

/// The pages of a list that have one of some tags now, outside some folders. `CROSS JOIN` has SQLite start from the
/// list: it does not know how short the list is, and else reads it once for each page of the vault.
const USERS: &str = "SELECT p.path, tag.value FROM json_each(?1) AS held CROSS JOIN pages p ON p.path = held.value \
       CROSS JOIN json_each(p.tags_json) AS tag \
     WHERE p.in_kb = 1 AND tag.type = 'text' AND tag.value IN (SELECT value FROM json_each(?2)) \
       AND NOT ('/' || p.path) GLOB '*/.*/*' \
       AND NOT EXISTS (SELECT 1 FROM json_each(?3) AS f WHERE instr(lower('/' || p.path), f.value) > 0)";

/// The form in which every writer stores a tag (`tag_variants.written_form`).
fn written(spelling: &str) -> String {
    spelling.trim_matches([' ', '\t', '\n', '\r', '\x0c', '\x0b']).replace([' ', '_'], "-")
}

/// Refuses a tag of which another form is on as many pages. Python then answers by counts that it keeps for a while,
/// and those may name either form.
pub fn check(store: &Connection, tags: &[String], new: &New, words: &Words) -> Result<(), Refusal> {
    if tags.is_empty() {
        return Ok(());
    }
    let tags = tags.iter().map(|tag| Ok((tag, words.key(tag)?))).collect::<Result<Vec<_>, Refusal>>()?;
    // Most tags have one form. Only another form needs a count of its pages.
    let (related, paths) = others(store, &tags, words)?;
    if related.is_empty() {
        return Ok(());
    }
    let listed = |items: &[&str]| serde_json::to_string(items).map_err(|_| back(ArgsUnported));
    let untagged: Vec<&str> = new.untagged.iter().map(String::as_str).collect();
    let mut pages = store.prepare(USERS)?;
    let (related, paths): (Vec<&str>, Vec<&str>) =
        (related.iter().map(String::as_str).collect(), paths.iter().map(AsRef::as_ref).collect());
    let mut pages = pages.query(params![listed(&paths)?, listed(&related)?, listed(&untagged)?])?;
    let mut users: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    while let Some(row) = pages.next()? {
        users.entry(written(&row.get::<_, String>(1)?)).or_default().insert(row.get(0)?);
    }
    for (tag, key) in &tags {
        let own = users.get(*tag).map_or(0, BTreeSet::len);
        for (form, users) in &users {
            require(form == *tag || users.len() < own || words.key(form)? != *key, ArgsUnported)?;
        }
    }
    Ok(())
}

/// The spellings of the tags that have another form, and the pages that may hold one of them. Nothing where every tag
/// has one form.
pub(crate) fn others(
    store: &Connection, tags: &[(&String, String)], words: &Words,
) -> Result<(BTreeSet<String>, BTreeSet<Arc<str>>), Refusal> {
    let mut held = HELD.lock().unwrap_or_else(PoisonError::into_inner);
    let forms = match held.take() {
        Some(known) if known.is_of(store)? => known.caught_up(store, words)?,
        _ => Held::read(store, words)?,
    };
    let forms = &held.insert(forms).forms;
    let (mut related, mut paths) = (BTreeSet::new(), BTreeSet::new());
    for (tag, key) in tags {
        let Some(forms) = forms.get(key).filter(|forms| forms.keys().any(|form| written(form) != **tag)) else {
            continue;
        };
        related.extend(forms.keys().cloned());
        paths.extend(forms.values().flatten().cloned());
    }
    Ok((related, paths))
}

/// Each spelling of a tag with the pages that had it when they were read, by what its forms have in common.
type Forms = HashMap<String, HashMap<String, HashSet<Arc<str>>>>;

/// The tags of all pages as of one entry of the store's history. A page that has lost a tag since stays listed with it,
/// so a count reads the listed pages again.
struct Held {
    store: Option<String>,
    last: Entry,
    /// The pages whose rows were still to be made.
    waiting: Vec<String>,
    forms: Forms,
}

/// One change of the store. A change without a path is one of the whole store.
#[derive(PartialEq)]
struct Entry {
    number: i64,
    at: String,
    path: Option<String>,
}

/// One store's tags. Reading all of them takes far longer than the rest of a save.
static HELD: Mutex<Option<Held>> = Mutex::new(None);

const WAITING: &str = "SELECT path FROM store_derivation_queue";

impl Entry {
    fn read(store: &Connection, which: &str) -> rusqlite::Result<Option<Entry>> {
        let sql = format!("SELECT seq, at, path FROM store_audit {which}");
        let read = |row: &rusqlite::Row| Ok(Entry { number: row.get(0)?, at: row.get(1)?, path: row.get(2)? });
        store.query_row(&sql, [], read).optional()
    }

    /// The last change of the store.
    fn last(store: &Connection) -> rusqlite::Result<Entry> {
        let last = Entry::read(store, "ORDER BY seq DESC LIMIT 1")?;
        Ok(last.unwrap_or(Entry { number: 0, at: String::new(), path: None }))
    }
}

impl Held {
    fn read(store: &Connection, words: &Words) -> Result<Held, Refusal> {
        let empty = Held {
            store: store.path().map(str::to_owned),
            last: Entry::last(store)?,
            waiting: waiting(store)?,
            forms: Forms::new(),
        };
        empty.with(store, words, "?1 = ''", "")
    }

    /// Whether these are the tags of this store, and every change since names its page.
    fn is_of(&self, store: &Connection) -> rusqlite::Result<bool> {
        let number = self.last.number;
        Ok(self.store.as_deref() == store.path()
            && Entry::read(store, &format!("WHERE seq = {number}"))?.as_ref() == Some(&self.last)
            && Entry::read(store, &format!("WHERE seq > {number} AND path IS NULL LIMIT 1"))?.is_none())
    }

    /// The same with the pages that changed since.
    fn caught_up(mut self, store: &Connection, words: &Words) -> Result<Held, Refusal> {
        let since = self.last.number;
        let before = std::mem::replace(&mut self.waiting, waiting(store)?);
        self.last = Entry::last(store)?;
        if before.is_empty() && self.last.number == since {
            return Ok(self);
        }
        let before = serde_json::to_string(&before).map_err(|_| back(ArgsUnported))?;
        self.with(store, words, &changed(since), &before)
    }

    /// The same with the tags of the pages that `which` selects, given `before`.
    fn with(mut self, store: &Connection, words: &Words, which: &str, before: &str) -> Result<Held, Refusal> {
        let mut rows = store.prepare(&tagged(which))?;
        let mut rows = rows.query([before])?;
        let (mut path, mut keys): (Arc<str>, HashMap<String, String>) = (Arc::from(""), HashMap::new());
        while let Some(row) = rows.next()? {
            let named = row.get_ref(0)?.as_str().map_err(rusqlite::Error::from)?;
            let spelling: String = row.get(1)?;
            if *path != *named {
                path = Arc::from(named);
            }
            let key = match keys.get(&spelling) {
                Some(key) => key.clone(),
                None => keys.entry(spelling.clone()).or_insert(words.key(&spelling)?).clone(),
            };
            self.forms.entry(key).or_default().entry(spelling).or_default().insert(path.clone());
        }
        Ok(self)
    }
}

/// The tags of the pages that `which` selects. The `+` leaves the index of `in_kb` out: a few changed pages are found
/// by their paths, and not among all pages.
fn tagged(which: &str) -> String {
    format!(
        "SELECT p.path, tag.value FROM pages p, json_each(p.tags_json) AS tag \
         WHERE +p.in_kb = 1 AND p.tags_json != '[]' AND tag.type = 'text' AND {which}"
    )
}

/// The pages that changed after an entry of the store's history, and the ones of a list.
fn changed(since: i64) -> String {
    format!("p.path IN (SELECT path FROM store_audit WHERE seq > {since} UNION SELECT value FROM json_each(?1))")
}

fn waiting(store: &Connection) -> rusqlite::Result<Vec<String>> {
    store.prepare(WAITING)?.query_map([], |row| row.get(0))?.collect()
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    const SHAPE: &str = "
        CREATE TABLE pages(path TEXT PRIMARY KEY, in_kb INTEGER NOT NULL DEFAULT 1, tags_json TEXT, mtime_ns INTEGER);
        CREATE INDEX pages_kb ON pages(in_kb, mtime_ns);
        CREATE TABLE store_derivation_queue(path TEXT PRIMARY KEY);
        CREATE TABLE store_audit(seq INTEGER PRIMARY KEY, at TEXT NOT NULL, path TEXT);
    ";

    fn store(steps: &str) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        store.execute_batch(SHAPE).unwrap();
        store.execute_batch(steps).unwrap();
        store
    }

    /// Catches a count that goes through every page of the vault for a tag, or for the pages that changed since the
    /// last save. SQLite joins from the pages unless the query says otherwise. Only the changed paths are sorted.
    #[test]
    fn the_pages_of_a_tag_are_found_by_their_paths() {
        let store = store("");
        for (query, is_sorted) in [(USERS, false), (&tagged(&changed(7)), true)] {
            let mut plan = store.prepare(&format!("EXPLAIN QUERY PLAN {query}")).unwrap();
            let asked = vec!["[]"; plan.parameter_count()];
            let plan = plan.query_map(rusqlite::params_from_iter(asked), |row| row.get(3)).unwrap();
            let plan = plan.collect::<Result<Vec<String>, _>>().unwrap();
            let pages: Vec<&String> = plan.iter().filter(|step| step.split(' ').nth(1) == Some("p")).collect();
            assert_eq!(pages, ["SEARCH p USING INDEX sqlite_autoindex_pages_1 (path=?)"], "{plan:?}");
            assert_eq!(plan.iter().any(|step| step.contains("FOR ORDER BY")), is_sorted, "{plan:?}");
        }
    }

    /// The spellings that the call is warned of beside its own tag.
    fn others_of(store: &Connection, tag: &str) -> Vec<String> {
        let words: Words = serde_json::from_value(json!({"glue": [], "singular": []})).unwrap();
        let (related, paths) = others(store, &[(&tag.to_owned(), words.key(tag).unwrap())], &words).unwrap();
        assert_eq!(related.is_empty(), paths.is_empty());
        related.into_iter().collect()
    }

    /// A save would say nothing of a second form of its tag that came into the vault after the first save, or that a
    /// page still waiting then brought, or it would answer for another store that was put in the place of this one.
    #[test]
    fn a_form_that_comes_later_is_seen() {
        let vault = store(
            "INSERT INTO pages(path, in_kb, tags_json) VALUES
               ('a.md', 1, '[\"harbor\"]'), ('b.md', 1, '[\"pier\", 7]'), ('c.md', 1, NULL);
             INSERT INTO store_audit VALUES (1, 'monday', NULL), (2, 'monday', 'b.md');",
        );
        assert_eq!(others_of(&vault, "harbor"), [""; 0]);
        vault.execute_batch(
            "UPDATE pages SET tags_json = '[\"harbors\"]' WHERE path = 'b.md';
             INSERT INTO store_audit VALUES (3, 'monday', 'b.md'), (4, 'monday', 'c.md');
             INSERT INTO store_derivation_queue VALUES ('c.md');",
        ).unwrap();
        assert_eq!(others_of(&vault, "harbor"), ["harbor", "harbors"]);
        assert_eq!(others_of(&vault, "pier"), [""; 0]);
        vault.execute_batch(
            "UPDATE pages SET tags_json = '[\"Piers\"]' WHERE path = 'c.md'; DELETE FROM store_derivation_queue;",
        ).unwrap();
        assert_eq!(others_of(&vault, "pier"), ["Piers", "pier"]);

        let restored = store(
            "INSERT INTO pages(path, in_kb, tags_json) VALUES ('d.md', 1, '[\"harbor\"]'), ('e.md', 1, '[\"quays\"]');
             INSERT INTO store_audit VALUES (4, 'friday', 'd.md');",
        );
        assert_eq!(others_of(&restored, "harbor"), [""; 0]);
        assert_eq!(others_of(&restored, "quay"), ["quays"]);
        restored.execute_batch(
            "UPDATE pages SET tags_json = '[\"harbors\"]'; INSERT INTO store_audit VALUES (5, 'friday', NULL);",
        ).unwrap();
        assert_eq!(others_of(&restored, "harbor"), ["harbors"]);
    }
}
