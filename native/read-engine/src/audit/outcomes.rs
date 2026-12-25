//! The checks that ask whether a record reflects what happened: plan items that events joined, rows that tell of one
//! failure again, and observations that no collection took in.
//!
//! They read the collections of the store. A collection that lies in files, or one whose manifest or schema this port
//! does not read, leaves the call to Python.

pub(super) mod claims;
pub(super) mod observations;
mod plans;
mod recurring;
mod tracked;

use std::cell::RefCell;
use std::collections::BTreeSet;
use std::sync::OnceLock;

use serde::Deserialize;

use crate::calendar::{self, Day};
use crate::cells::Memo;
use crate::derive::unicode::Version;
use crate::fold;
use crate::json::J;
use crate::links::{self, Links};
use crate::note::words::Words;
use crate::protocol::{Reason, Request};
use crate::read::{self, py_strip};
use crate::recall::spell;
use crate::records::{self, header_text, header_value, Collection, Kept, Name, Query, PENDING_CREATE};
use crate::yaml::Y;

use super::corpus::Corpus;
use super::finding::Outcome;

/// The types of a collection, as the store names them.
pub(super) const RECORDS: &str = "records";
const PLANNING: &str = "planning";

/// The `outcomes` part of `state.audit` (`read_engine_audit_outcomes_state.outcomes_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// What a query of records reads by. `admit` judges it. None when the worker cannot tell what the store owns.
    records: Option<records::State>,
    /// No collection of the vault lies in a file, readable or not.
    in_store: bool,
    /// The most collections that Python lists, and the most rows that it reads of one.
    most_collections: usize,
    most_rows: usize,
    /// The due date of a finding that has none (`dt.date.min`).
    undated: String,
    /// The most references that a finding lists.
    listed: usize,
    plans: plans::Rules,
    recurring: recurring::Rules,
    /// The predicates of `claims.match`, in Python's order (`collection_claims.MATCH_KEYS`).
    facets: Vec<Facet>,
    pub(super) words: Folding,
    /// None in a frame that does not ask for them.
    pub(super) observations: Option<observations::Rules>,
    /// What the worker's file said before the store opened.
    #[serde(skip)]
    tracked: OnceLock<tracked::Tracked>,
}

/// Where a page says what one predicate compares.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Facet {
    key: String,
    fields: Vec<String>,
    /// The names of all fields count, at any depth of their lists (`project_membership.all_projects`).
    nested: bool,
}

/// How two words compare.
#[derive(Deserialize)]
#[serde(from = "Folded")]
pub(super) struct Folding(Words);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Folded {
    lists: Words,
    unicode: Version,
}

impl From<Folded> for Folding {
    fn from(Folded { mut lists, unicode }: Folded) -> Folding {
        lists.unicode = Some(unicode);
        Folding(lists)
    }
}

impl std::ops::Deref for Folding {
    type Target = Words;

    fn deref(&self) -> &Words {
        &self.0
    }
}

impl std::fmt::Debug for Folding {
    fn fmt(&self, to: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        to.write_str("Folding")
    }
}

/// The categories that this file answers.
const CATEGORIES: [&str; 3] = [plans::CATEGORY, recurring::CATEGORY, observations::CATEGORY];

pub fn serves(name: &str) -> bool {
    CATEGORIES.contains(&name)
}

/// Whether a check follows links to pages by their titles.
pub fn links(name: &str) -> bool {
    name == recurring::CATEGORY
}

/// The decisions that read no store: every row of every collection is released to this caller, and the store holds all.
/// What an earlier pass found is read here, before the store opens.
pub fn admit(request: &Request, state: &super::State, wanted: &BTreeSet<String>) -> Result<(), Reason> {
    let state = state.outcomes.as_ref().ok_or(Reason::BadFrame)?;
    let sent = request.state.get("audit").and_then(|audit| audit.get("outcomes")).and_then(|sent| sent.as_object());
    let records = state.records.as_ref().ok_or(Reason::StoreClosed)?;
    records::State::released(sent.ok_or(Reason::BadFrame)?, &request.digests)?;
    if !state.in_store {
        return Err(Reason::FileMode);
    }
    if records.tombstones.as_ref().is_none_or(|tombstones| !tombstones.is_empty()) {
        return Err(Reason::Governance);
    }
    if wanted.contains(observations::CATEGORY) {
        let rules = state.observations.as_ref().ok_or(Reason::BadFrame)?;
        let _ = state.tracked.set(rules.tracked.read()?);
    }
    Ok(())
}

/// What an earlier pass found is still what the reply was made by.
pub fn stands(state: &super::State) -> Result<(), Reason> {
    let Some(state) = &state.outcomes else { return Ok(()) };
    match (&state.observations, state.tracked.get()) {
        (Some(rules), Some(tracked)) => rules.tracked.stands(tracked),
        _ => Ok(()),
    }
}

pub fn check(
    corpus: &Corpus, state: &super::State, wanted: &BTreeSet<String>,
) -> Result<Vec<(&'static str, Outcome)>, Reason> {
    let state = state.outcomes.as_ref().ok_or(Reason::BadFrame)?;
    let shelf = Shelf::open(corpus, state)?;
    let mut found = Vec::new();
    if wanted.contains(plans::CATEGORY) {
        found.push((plans::CATEGORY, plans::check(&shelf, state)?));
    }
    if wanted.contains(recurring::CATEGORY) {
        found.push((recurring::CATEGORY, recurring::check(&shelf, state)?));
    }
    if wanted.contains(observations::CATEGORY) {
        let (rules, tracked) = state.observations.as_ref().zip(state.tracked.get()).ok_or(Reason::BadFrame)?;
        found.push((observations::CATEGORY, observations::check(&shelf, state, rules, tracked)?));
    }
    Ok(found)
}

/// One collection as the store lists it.
pub(super) struct Listed {
    pub(super) id: String,
    pub(super) path: String,
    type_name: String,
    manifest: String,
}

/// One current row.
struct Row {
    key: String,
    /// The page that Python names as its source (`reader.row_source`).
    path: String,
    values: J,
}

/// The collections of the store, by the path of their manifest.
pub(super) struct Shelf<'a> {
    pub(super) corpus: &'a Corpus<'a>,
    state: &'a State,
    records: &'a records::State,
    today: Day,
    listed: Vec<Listed>,
    /// The manifests that a reply rests on. Each gets a record.
    read: RefCell<BTreeSet<String>>,
}

impl<'a> Shelf<'a> {
    pub(super) fn open(corpus: &'a Corpus<'a>, state: &'a State) -> Result<Shelf<'a>, Reason> {
        let records = state.records.as_ref().ok_or(Reason::StoreClosed)?;
        let today = calendar::iso_date(&records.day.today).ok_or(Reason::BadFrame)?;
        let mut shelf = Shelf { corpus, state, records, today, listed: Vec::new(), read: RefCell::default() };
        if !corpus.reader.has_table("collections")? {
            return Ok(shelf);
        }
        let query = shelf.query(RECORDS);
        if query.exists(PENDING_CREATE, [])? {
            return Err(Reason::StoreClosed);
        }
        let mut rows = query
            .conn
            .prepare(
                "SELECT c.collection_id,c.manifest_path,c.type_name,m.manifest_text FROM collections c \
                 LEFT JOIN collection_manifests m \
                 ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version ORDER BY c.manifest_path",
            )
            .map_err(|error| query.failed(error))?;
        let listed = rows
            .query_map([], |row| {
                Ok(Listed { id: row.get(0)?, path: row.get(1)?, type_name: row.get(2)?, manifest: row.get(3)? })
            })
            .and_then(Iterator::collect::<rusqlite::Result<Vec<Listed>>>)
            .map_err(|error| query.failed(error))?;
        drop(rows);
        if listed.len() > state.most_collections {
            return Err(Reason::CollectionShape);
        }
        if !listed.iter().all(|found| records.admitted.contains(&found.id)) {
            return Err(Reason::StoreClosed);
        }
        // Another type says in its manifest alone what it is.
        if !listed.iter().all(|found| [RECORDS, PLANNING].contains(&found.type_name.as_str())) {
            return Err(Reason::CollectionShape);
        }
        shelf.listed = listed;
        Ok(shelf)
    }

    fn query(&self, type_name: &'static str) -> Query<'a> {
        Query {
            conn: self.corpus.reader.conn,
            control: self.corpus.control,
            memo: Memo::default(),
            links: Links::default(),
            state: self.records,
            today: self.today,
            type_name,
        }
    }

    pub(super) fn of(&self, type_name: &'static str) -> impl Iterator<Item = &Listed> {
        self.listed.iter().filter(move |found| found.type_name == type_name)
    }

    /// The value of one key of a manifest's header, None where the header lacks it.
    pub(super) fn declared(&self, found: &Listed, name: &str) -> Result<Option<Y>, Reason> {
        header_value(&found.manifest, name, self.corpus.control).ok_or_else(|| self.unread())
    }

    pub(super) fn title(&self, found: &Listed) -> Result<String, Reason> {
        header_text(&found.manifest, "title", self.corpus.control).ok_or_else(|| self.unread())
    }

    fn unread(&self) -> Reason {
        self.corpus.control.refusal(Reason::CollectionShape)
    }

    pub(super) fn collection(&self, found: &Listed, type_name: &'static str) -> Result<Collection, Reason> {
        self.corpus.live()?;
        self.rests_on(&found.path);
        let query = self.query(type_name);
        let collection = query.collection(&Name::Id(found.id.clone()))?;
        if query.released_whole(&collection)? { Ok(collection) } else { Err(Reason::Governance) }
    }

    /// Give the page a record, for the reply says something by it.
    pub(super) fn rests_on(&self, path: &str) {
        if self.read.borrow_mut().insert(path.to_owned()) {
            self.corpus.counted.borrow_mut().push(path.to_owned());
        }
    }

    /// Python reads no part of a collection with more rows, and says so.
    pub(super) fn bounded(&self, collection: &Collection) -> Result<(), Reason> {
        let reader = self.corpus.reader;
        let count: i64 = reader
            .conn
            .prepare_cached("SELECT count(*) FROM items WHERE collection_id=?")
            .and_then(|mut rows| rows.query_row([&collection.id], |row| row.get(0)))
            .map_err(reader.fail(Reason::StoreError))?;
        if count as usize > self.state.most_rows { Err(Reason::CollectionShape) } else { Ok(()) }
    }

    /// Show `visit` each current row (`StoreAdapter.read`), in the order of the store.
    fn rows(
        &self, collection: &Collection, type_name: &'static str, mut visit: impl FnMut(Row) -> Result<(), Reason>,
    ) -> Result<(), Reason> {
        self.bounded(collection)?;
        let query = self.query(type_name);
        let mut ids = query
            .conn
            .prepare("SELECT row_id FROM items WHERE collection_id=? ORDER BY row_id")
            .map_err(|error| query.failed(error))?;
        let ids = ids
            .query_map([&collection.id], |row| row.get(0))
            .and_then(Iterator::collect::<rusqlite::Result<Vec<i64>>>)
            .map_err(|error| query.failed(error))?;
        let mut statement = query.whole_row(collection)?;
        for row_id in ids {
            self.corpus.live()?;
            let (head, values) = query.stored_row(&mut statement, collection, row_id)?;
            let path = match collection.kept {
                Kept::Summary => collection.path.clone(),
                Kept::Log { .. } => collection.source.clone(),
                Kept::Files => {
                    head.file.filter(|file| links::under(&collection.source, file)).ok_or(Reason::PageUnported)?
                }
            };
            visit(Row { key: head.key, path, values: shown(values, collection) })?;
        }
        Ok(())
    }
}

/// The values of the declared fields (`StoreAdapter._snapshot`).
fn shown(values: J, collection: &Collection) -> J {
    match values {
        J::Obj(entries) => J::Obj(entries.into_iter().filter(|(name, _)| collection.field(name).is_some()).collect()),
        other => other,
    }
}

/// `str(value)`, for a value that no list and no object is.
fn text(value: &J) -> Result<String, Reason> {
    let mut out = String::new();
    match value {
        J::Str(text) => return Ok(text.clone()),
        J::Arr(_) | J::Obj(_) => return Err(Reason::PageUnported),
        value => spell(value, &mut out)?,
    }
    Ok(out)
}

/// `repr(text)`.
fn quoted(text: &str) -> Result<String, Reason> {
    let mut out = String::new();
    spell(&J::str(text), &mut out)?;
    Ok(out)
}

/// `str(value or fallback).strip().lower()`.
fn word(value: Option<&J>, fallback: &str) -> Result<String, Reason> {
    let value = match value {
        Some(value) if super::holds(value) => text(value)?,
        _ => fallback.to_owned(),
    };
    fold::lower(py_strip(&value)).ok_or(Reason::NameUnresolved)
}

/// The first 16 digits of the digest of `json.dumps(value, separators=(",", ":"))`.
pub(super) fn signal(value: &J) -> String {
    let mut text = String::new();
    value.write_compact(&mut text, false);
    digest(&crate::page::ascii(&text))
}

/// The first 16 digits of the digest of a text.
fn digest(text: &str) -> String {
    let mut digest = crate::sha256::hex_digest(text.as_bytes());
    digest.truncate(16);
    digest
}

fn row_ref(type_name: &str, collection: &str, key: &str) -> Result<J, Reason> {
    links::row_ref(type_name, collection, key).map(J::Str).ok_or(Reason::PageUnported)
}

/// The id in a reference to a page (`memory_refs.parse_memory_ref`): `Some(None)` for a reference to no page, and None
/// for a text that is no such reference.
fn referenced(text: &str) -> Result<Option<Option<&str>>, Reason> {
    let Some(rest) = links::unschemed(text) else { return Ok(None) };
    let Some((head, id)) = rest.split_at_checked(links::PAGE.len()) else { return Err(Reason::NameUnresolved) };
    if !head.eq_ignore_ascii_case(links::PAGE) {
        return Err(Reason::NameUnresolved);
    }
    if read::canonical_uuid(id) {
        return Ok(Some(Some(id)));
    }
    // Python reads other spellings of an id too.
    match id.chars().filter(char::is_ascii_hexdigit).count() {
        32 => Err(Reason::NameUnresolved),
        _ => Ok(Some(None)),
    }
}
