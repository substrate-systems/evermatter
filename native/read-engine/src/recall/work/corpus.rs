//! The words of the pages that a task may lead to and of their units, held between recalls
//! (`lexstore._admitted_corpus_statistics` and `_admitted_unit_statistics`).
//!
//! A load reads every page once. After it, a recall reads again only the pages that the store's change journal names
//! since the last one, and compares the paths of the catalogue's entries when the catalogue itself moved.

use std::collections::{BTreeSet, HashSet};
use std::sync::Arc;

use rusqlite::{Connection, OptionalExtension};

use crate::protocol::Reason;
use crate::recall::catalogue::World;
use crate::store::Control;

use super::methods::{self, Units};
use super::okapi::Corpus;

/// A commit that changed more pages than this is read by a new load, not by the recall that finds it.
const FOLLOWED: usize = 256;
/// The tables whose writes the journal names (`lexstore._JOURNALED_PATHS`), as far as a store has them.
const JOURNALED: [&str; 3] = ["pages", "unit_revisions", "fts_content"];
/// What a load reserves before it knows better: for the vocabulary, for each entry and for each unit.
const VOCABULARY: u64 = 16 << 20;
const PAGE: u64 = 4096;
const UNIT: u64 = 1024;

/// Where the change journal stands (`lexstore._JournalPosition`). A change of the schema could drop a trigger, and the
/// journal would then miss a write, so a position holds only under its own schema.
#[derive(Clone, Debug, PartialEq, Eq)]
struct Position {
    schema: i64,
    seq: i64,
    stamp: Vec<u8>,
}

impl Position {
    /// None when the journal cannot vouch for a later write.
    fn read(conn: &Connection) -> rusqlite::Result<Option<Position>> {
        let held = |kind: &str, name: &str| -> rusqlite::Result<bool> {
            conn.prepare_cached("SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE type = ? AND name = ?)")?
                .query_row([kind, name], |row| row.get(0))
        };
        if !held("table", "catalogue_changes")? {
            return Ok(None);
        }
        for table in JOURNALED {
            if held("table", table)? {
                for event in ["insert", "update", "delete"] {
                    if !held("trigger", &format!("catalogue_change_{table}_{event}"))? {
                        return Ok(None);
                    }
                }
            }
        }
        let schema = conn.query_row("PRAGMA schema_version", [], |row| row.get(0))?;
        conn.prepare_cached("SELECT seq, stamp FROM catalogue_changes ORDER BY seq DESC LIMIT 1")?
            .query_row([], |row| Ok(Position { schema, seq: row.get(0)?, stamp: row.get(1)? }))
            .optional()
    }

    /// The paths that were written between `self` and `now`, None when the journal no longer tells
    /// (`lexstore._changed_paths`).
    fn changed(&self, now: &Position, conn: &Connection) -> rusqlite::Result<Option<BTreeSet<String>>> {
        if self == now {
            return Ok(Some(BTreeSet::new()));
        }
        if self.schema != now.schema || self.seq >= now.seq {
            return Ok(None);
        }
        let stamp: Option<Vec<u8>> = conn
            .prepare_cached("SELECT stamp FROM catalogue_changes WHERE seq = ?")?
            .query_row([self.seq], |row| row.get(0))
            .optional()?;
        if stamp.as_ref() != Some(&self.stamp) {
            return Ok(None);
        }
        let mut statement = conn.prepare_cached("SELECT DISTINCT path FROM catalogue_changes WHERE seq > ? LIMIT ?")?;
        let rows = statement.query_map([self.seq, FOLLOWED as i64 + 1], |row| row.get(0))?;
        let paths: BTreeSet<String> = rows.collect::<rusqlite::Result<_>>()?;
        Ok((paths.len() <= FOLLOWED).then_some(paths))
    }
}

/// Whether the held words are those of a recall's own snapshot.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Stand {
    Current,
    /// The snapshot is older than what another recall already read.
    Older,
    /// Only a new load can tell.
    Lost,
}

/// A read of the words of every entry. It takes longer than a recall may, so it runs on no recall's thread, and where its
/// window ends, it goes on in the next one: a busy machine makes it late, not endless.
pub struct Load {
    world: Arc<World>,
    rules: Arc<methods::Rules>,
    read: Option<Corpora>,
    /// The last page whose text was read.
    row: i64,
    /// The pages whose units are still to be read, the next one last. None until every text was read.
    left: Option<Vec<String>>,
}

impl Load {
    pub fn new(world: Arc<World>, rules: Arc<methods::Rules>) -> Load {
        Load { world, rules, read: None, row: i64::MIN, left: None }
    }

    /// Read on at the snapshot of `conn`.
    pub fn read(&mut self, conn: &Connection, control: &Control) -> Result<Corpora, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        if let Some(read) = &mut self.read {
            if read.follow(conn, &self.world, &self.rules, control)? != Stand::Current {
                *self = Load::new(self.world.clone(), self.rules.clone());
            }
        }
        let read = match &mut self.read {
            Some(read) => read,
            none => none.insert(Corpora {
                at: Position::read(conn).map_err(fail)?.ok_or(Reason::DerivationBehind)?,
                world: self.world.clone(),
                rules: self.rules.clone(),
                pages: Corpus::default(),
                units: Units::default(),
                silent: HashSet::new(),
            }),
        };
        let carriers = &self.world.carriers;
        if self.left.is_none() {
            let sql = "SELECT p.path, fts.stemmed, fts.rowid FROM fts CROSS JOIN pages p ON p.rowid = fts.rowid \
                       WHERE fts.rowid > ? AND p.in_kb = 1 ORDER BY fts.rowid";
            let mut statement = conn.prepare(sql).map_err(fail)?;
            let mut rows = statement.query([self.row]).map_err(fail)?;
            while let Some(row) = rows.next().map_err(fail)? {
                let text = |at| row.get_ref(at).ok().and_then(|text| text.as_str().ok()).ok_or(Reason::StoreError);
                if carriers.contains_key(text(0)?) && !read.pages.hold(text(0)?.into(), text(1)?) {
                    return Err(Reason::MemoryGrant);
                }
                self.row = row.get(2).map_err(fail)?;
            }
            read.silent = carriers.keys().filter(|path| !read.pages.holds(path.as_str())).cloned().collect();
            // In the order of the file: by path, a cold file is read at random, and that takes far longer.
            let sql = "SELECT parent_path FROM semantic_units WHERE in_kb = 1 GROUP BY parent_path ORDER BY MIN(rowid) DESC";
            let mut statement = conn.prepare(sql).map_err(fail)?;
            let paths = statement.query_map([], |row| row.get(0)).map_err(fail)?;
            self.left = Some(paths.collect::<rusqlite::Result<_>>().map_err(fail)?);
        }
        let left = self.left.get_or_insert_default();
        while let Some(path) = left.last() {
            if carriers.contains_key(path) {
                let found = methods::read(conn, &self.rules, path, control)?;
                if !read.units.hold(path, found) {
                    return Err(Reason::MemoryGrant);
                }
            }
            left.pop();
        }
        self.read.take().ok_or(Reason::Warming)
    }
}

pub struct Corpora {
    at: Position,
    world: Arc<World>,
    rules: Arc<methods::Rules>,
    pub pages: Corpus,
    pub units: Units,
    /// The entries that have no words: a page that the index does not hold, and the manifest of a collection.
    silent: HashSet<String>,
}

impl Corpora {
    /// About how many bytes a load will hold at most. `bytes` tells it afterwards.
    pub fn size(conn: &Connection, world: &World) -> rusqlite::Result<u64> {
        let units: i64 = conn.query_row("SELECT COUNT(*) FROM semantic_units", [], |row| row.get(0))?;
        Ok(VOCABULARY + world.carriers.len() as u64 * PAGE + units as u64 * UNIT)
    }

    pub fn bytes(&self) -> u64 {
        self.pages.bytes() + self.units.bytes()
    }

    /// Catch up with the snapshot that `conn` reads, whose entries are those of `world`. Nothing is changed unless all
    /// of it could be read.
    pub fn follow(
        &mut self,
        conn: &Connection,
        world: &Arc<World>,
        rules: &Arc<methods::Rules>,
        control: &Control,
    ) -> Result<Stand, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        let Some(now) = Position::read(conn).map_err(fail)? else { return Ok(Stand::Lost) };
        if self.at.schema == now.schema && self.at.seq > now.seq {
            return Ok(Stand::Older);
        }
        if self.rules != *rules {
            return Ok(Stand::Lost);
        }
        let Some(mut changed) = self.at.changed(&now, conn).map_err(fail)? else { return Ok(Stand::Lost) };
        if !Arc::ptr_eq(&self.world, world) {
            let known = |path: &str| self.pages.holds(path) || self.silent.contains(path);
            changed.extend(world.carriers.keys().filter(|path| !known(path)).cloned());
            let held = self.pages.keys().map(|path| &**path).chain(self.silent.iter().map(String::as_str));
            changed.extend(held.filter(|path| !world.carriers.contains_key(*path)).map(str::to_owned));
            if changed.len() > FOLLOWED {
                return Ok(Stand::Lost);
            }
        }
        let sql = "SELECT fts.stemmed FROM pages p CROSS JOIN fts ON fts.rowid = p.rowid \
                   WHERE p.path = ? AND p.in_kb = 1";
        let mut statement = conn.prepare_cached(sql).map_err(fail)?;
        let mut read = Vec::new();
        for path in changed {
            let (mut text, mut units): (Option<String>, _) = (None, None);
            if world.carriers.contains_key(&path) {
                text = statement.query_row([&path], |row| row.get(0)).optional().map_err(fail)?;
                units = methods::read(conn, rules, &path, control)?;
            }
            read.push((path, text, units));
        }
        for (path, text, units) in read {
            self.silent.remove(&path);
            if !self.units.hold(&path, units) {
                return Ok(Stand::Lost);
            }
            match text {
                Some(text) if !self.pages.hold(path.as_str().into(), &text) => return Ok(Stand::Lost),
                Some(_) => {}
                None => {
                    self.pages.drop(path.as_str());
                    if world.carriers.contains_key(&path) {
                        self.silent.insert(path);
                    }
                }
            }
        }
        (self.at, self.world) = (now, world.clone());
        Ok(Stand::Current)
    }
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::time::Instant;

    use super::*;
    use crate::recall::catalogue::Carrier;

    fn store() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE pages (path TEXT, in_kb INTEGER); CREATE TABLE fts (stemmed TEXT);
             CREATE TABLE semantic_units (unit_ref TEXT, parent_path TEXT, in_kb INTEGER);
             CREATE TABLE unit_fts (stemmed TEXT);
             CREATE TABLE catalogue_changes (seq INTEGER PRIMARY KEY, path TEXT, stamp BLOB DEFAULT x'01');
             CREATE TRIGGER catalogue_change_pages_insert AFTER INSERT ON pages
                 BEGIN INSERT INTO catalogue_changes (path) VALUES (new.path); END;
             CREATE TRIGGER catalogue_change_pages_update AFTER UPDATE ON pages
                 BEGIN INSERT INTO catalogue_changes (path) VALUES (new.path); END;
             CREATE TRIGGER catalogue_change_pages_delete AFTER DELETE ON pages
                 BEGIN INSERT INTO catalogue_changes (path) VALUES (old.path); END;
             WITH RECURSIVE at (n) AS (VALUES (1) UNION ALL SELECT n + 1 FROM at WHERE n < 600)
                 INSERT INTO pages SELECT 'page ' || n, 1 FROM at;
             INSERT INTO fts (rowid, stemmed) SELECT rowid, 'tide ' || path FROM pages;",
        )
        .unwrap();
        conn
    }

    fn world() -> Arc<World> {
        let carrier = |at: i32| {
            let empty = String::new;
            let (reference, title, status, skill, skill_mode) = (empty(), empty(), empty(), empty(), empty());
            (format!("page {at}"), Carrier { reference, title, status, collection: false, skill, skill_mode, class: None })
        };
        let carriers = (1..=600).map(carrier).collect();
        let (named, newest) = (HashMap::new(), HashMap::new());
        Arc::new(World { map: Vec::new(), named, empty: false, carriers, records: Vec::new(), newest, offers: Vec::new() })
    }

    /// On a busy machine a window ends before the load does. A load that then started anew would never end, and one that
    /// lost a page there, or kept what a page said before a commit between two windows, would hide it from every recall.
    #[test]
    fn a_load_goes_on_where_its_window_ended() {
        let rules: methods::Rules = methods::Rules {
            vocabulary: serde_json::from_str(
                r#"{"format": 1, "headings": {}, "scoped": [], "title_level": 1, "precisions": {}, "precision": "day"}"#,
            )
            .unwrap(),
            methods: serde_json::from_str(
                r#"{"categories": [], "known": [], "labels": [], "scoped": [], "most": 1, "parser_version": 1}"#,
            )
            .unwrap(),
        };
        let (mut conn, world, rules) = (store(), world(), Arc::new(rules));
        let control = Control::until(Instant::now());
        let mut load = Load::new(world.clone(), rules.clone());
        let mut windows = 0;
        let read = loop {
            conn.progress_handler(2000, Some(|| true)).unwrap();
            let found = load.read(&conn, &control);
            conn.progress_handler(0, None::<fn() -> bool>).unwrap();
            windows += 1;
            match found {
                Ok(read) => break read,
                Err(reason) => assert_eq!(reason, Reason::Deadline),
            }
            if windows == 1 {
                conn.execute_batch(
                    "UPDATE fts SET stemmed = 'ebb' WHERE rowid = 2; UPDATE pages SET in_kb = 1 WHERE rowid = 2;
                     DELETE FROM pages WHERE rowid = 3; DELETE FROM fts WHERE rowid = 3;",
                )
                .unwrap();
            }
        };
        let whole = Load::new(world, rules).read(&conn, &control).unwrap();
        assert!(windows > 2, "{windows}");
        assert!(read.pages.keys().eq(whole.pages.keys()) && read.silent == whole.silent);
        assert_eq!((read.pages.len(), read.pages.frequency("tide"), read.pages.frequency("ebb")), (599, 598, 1));
        assert!(read.at == whole.at);
    }
}
