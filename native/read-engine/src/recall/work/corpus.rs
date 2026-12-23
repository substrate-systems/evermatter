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

    /// Read the words of every entry of `world`. It takes longer than a recall may, so it runs on no recall's thread.
    pub fn load(
        conn: &Connection,
        world: Arc<World>,
        rules: Arc<methods::Rules>,
        control: &Control,
    ) -> Result<Corpora, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        let at = Position::read(conn).map_err(fail)?.ok_or(Reason::DerivationBehind)?;
        let (pages, units, silent) = (Corpus::default(), Units::default(), HashSet::new());
        let mut corpora = Corpora { at, world: world.clone(), rules: rules.clone(), pages, units, silent };
        let sql = "SELECT p.path, fts.stemmed FROM fts CROSS JOIN pages p ON p.rowid = fts.rowid WHERE p.in_kb = 1";
        let mut statement = conn.prepare(sql).map_err(fail)?;
        let mut rows = statement.query([]).map_err(fail)?;
        while let Some(row) = rows.next().map_err(fail)? {
            let text = |at| row.get_ref(at).ok().and_then(|text| text.as_str().ok()).ok_or(Reason::StoreError);
            if world.carriers.contains_key(text(0)?) && !corpora.pages.hold(text(0)?.into(), text(1)?) {
                return Err(Reason::MemoryGrant);
            }
        }
        corpora.silent = world.carriers.keys().filter(|path| !corpora.pages.holds(path.as_str())).cloned().collect();
        // In the order of the file: by path, a cold file is read at random, and that takes longer than a load may.
        let sql = "SELECT parent_path FROM semantic_units WHERE in_kb = 1 GROUP BY parent_path ORDER BY MIN(rowid)";
        let mut statement = conn.prepare(sql).map_err(fail)?;
        let paths = statement.query_map([], |row| row.get(0)).map_err(fail)?;
        for path in paths.collect::<rusqlite::Result<Vec<String>>>().map_err(fail)? {
            if world.carriers.contains_key(&path) {
                let read = methods::read(conn, &rules, &path, control)?;
                if !corpora.units.hold(&path, read) {
                    return Err(Reason::MemoryGrant);
                }
            }
        }
        Ok(corpora)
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
