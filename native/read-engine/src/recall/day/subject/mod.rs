//! What the Records rows that cite a page of the turn add up to, for a turn that claims their collection
//! (`subject_records.py`). It takes one statement over the citing rows of each page, as Python does, so its cost grows
//! with those rows and with nothing else.

use std::borrow::Cow;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::merged;
use crate::protocol::{Reason, Record};
use crate::read::Reader;

use super::super::asked::Asked;
use super::super::handed::Ledgers;
use super::super::parts::{rules, Draft, Part};
use super::super::Recall;
use super::agenda::{self, day::Zone};
use super::manifest::{admits, Column, Manifest, Subject};
use super::records::reach::{identity, leads, text};
use super::records::Visits;

pub mod claims;
mod columns;
mod entry;
mod method;
mod sums;

use entry::{fit, Entry, Head, Maker, Most, Texts, KEY};
use sums::Citing;

/// `read_engine_recall_day._subject_records`: null for a turn that no declared claim can hold.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    now: i64,
    /// Every word that the claims' fold makes one of the turn's words of.
    words: HashSet<String>,
    room: Room,
    most: Most,
    texts: Texts,
    /// Whether the SQL of a saved view runs. Python then names such views beside the sums.
    sql: bool,
    /// Whether the worker holds a corpus that tells which page an identity names. Python gives no number without one.
    corpus: bool,
    units: BTreeMap<String, String>,
    zone: Zone,
}

/// The room that the block holds back before the packet is made (`subject_records.reserve`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Room {
    share: f64,
    floor: i64,
    /// The smallest packet that a caller may ask for.
    least: i64,
}

struct Subjects(Option<Rules>);

pub fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(Subjects(rules(sent)?)))
}

/// A collection that declares a subject and that the turn claims.
struct Ledger {
    id: String,
    path: String,
    encoding: String,
    revision: i64,
    manifest: Arc<Manifest>,
    hash: String,
}

impl Ledger {
    /// Record the collection once, for the door to decide the release of each entry that names it.
    fn record(&self, records: &mut Vec<Record>) {
        if records.iter().any(|record| record.unit == self.id) {
            return;
        }
        let (path, unit) = (self.path.clone(), self.id.clone());
        records.push(Record { path, unit, revision: self.revision, fragment: String::new(), whole: false });
    }
}

/// The `evidence` of a lead whose own title or alias the turn spells.
const NAMED: &str = "exact_alias";

impl Part for Subjects {
    fn reserve(&self, recall: &Recall, draft: &mut Draft) -> Result<i64, Reason> {
        let Some(Rules { room: Room { share, floor, least }, words, .. }) = &self.0 else { return Ok(0) };
        let room = recall.room(draft);
        let held = ((room as f64 * share) as i64).max(*floor);
        if room - held < *least || ledgers(recall.reader, words)?.is_empty() {
            return Ok(0);
        }
        Ok(held)
    }

    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        draft.hold(Ledgers(BTreeMap::new()));
        draft.hold(Visits(0));
        let Some(rules) = &self.0 else { return Ok(()) };
        if draft.get("abstained") == Some(&J::Bool(true)) {
            return Ok(());
        }
        let named = named(draft, rules.most.leads)?;
        if named.is_empty() {
            return Ok(());
        }
        let ledgers = ledgers(recall.reader, &rules.words)?;
        if !rules.corpus && !ledgers.is_empty() {
            return Err(Reason::Citations);
        }
        let (entries, records, visits) = rules.entries(recall, &ledgers, &named)?;
        draft.records.extend(records);
        draft.hold(Visits(visits));
        let Some(fitted) = fit(&entries, draft.limit - draft.used) else { return Ok(()) };
        let mut listed: Ledgers = Ledgers(BTreeMap::new());
        for (reference, cites) in fitted.listed {
            listed.0.entry(reference).or_default().insert(cites);
        }
        draft.hold(listed);
        draft.used += fitted.charge;
        draft.put(KEY, fitted.block)
    }
}

/// A lead that the turn names, by its reference, its title and what `item_references` finds it by
/// (`reference_index.link_match`).
struct Named {
    reference: String,
    title: String,
    key: String,
    /// The identity of a page. None for a row.
    page: Option<String>,
}

fn named(draft: &Draft, most: usize) -> Result<Vec<Named>, Reason> {
    let mut found = Vec::new();
    for lead in leads(draft).iter().take(most) {
        let evidence = matches!(lead.get("evidence"), Some(J::Arr(kinds)) if kinds.contains(&J::str(NAMED)));
        let Some(reference) = text(lead, "ref").filter(|_| evidence) else { continue };
        let page = identity(reference)?;
        let key = match &page {
            Some(id) => format!("memory:{id}"),
            None => match row(reference)? {
                Some(key) => key,
                None => continue,
            },
        };
        let title = text(lead, "title").unwrap_or_default().to_owned();
        found.push(Named { reference: reference.to_owned(), title, key, page });
    }
    Ok(found)
}

/// A row's reference as `item_references` holds it, for a reference that the store itself spelled.
fn row(reference: &str) -> Result<Option<String>, Reason> {
    let Some((_, rest)) = reference.split_once("://") else { return Ok(None) };
    let Some((kind @ ("record" | "plan"), row)) = rest.split_once('/') else { return Ok(None) };
    if row.contains('%') {
        return Err(Reason::NotPorted);
    }
    Ok(Some(format!("{kind}:{row}")))
}

/// Whether a manifest's text has the word that declares a subject, by the manifest's hash. Its text never changes
/// under its hash, so a recall reads the text of a changed manifest alone.
static DECLARES: LazyLock<Mutex<HashMap<String, bool>>> = LazyLock::new(Mutex::default);
const MOST_HELD: usize = 4096;

/// `_Reader._declaring` and `_candidate`: the collections that declare a subject and a claim of the turn, by identity.
fn ledgers(reader: &Reader, words: &HashSet<String>) -> Result<Vec<Ledger>, Reason> {
    let fail = reader.fail(Reason::StoreError);
    let mut statement = reader
        .conn
        .prepare_cached(
            "SELECT c.collection_id,c.manifest_path,c.encoding,c.generation,m.manifest_hash \
             FROM collections c JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version ORDER BY c.collection_id",
        )
        .map_err(&fail)?;
    let mut rows = statement.query([]).map_err(&fail)?;
    let mut found = Vec::new();
    while let Some(row) = rows.next().map_err(&fail)? {
        let (id, hash): (String, String) = (row.get(0).map_err(&fail)?, row.get(4).map_err(&fail)?);
        if !declares(reader, &id, &hash)? {
            continue;
        }
        let manifest = agenda::manifest(reader, &id, &hash)?;
        if manifest.derived || manifest.subject == Some(None) {
            continue;
        }
        // Python leaves out a manifest that it refuses, and this reading does not decide that for each one.
        let claims = manifest.claims.as_ref().ok_or(Reason::CollectionShape)?;
        if claims.is_disjoint(words) {
            continue;
        }
        manifest.subject.as_ref().ok_or(Reason::CollectionShape)?;
        found.push(Ledger {
            id,
            path: row.get(1).map_err(&fail)?,
            encoding: row.get(2).map_err(&fail)?,
            revision: row.get(3).map_err(&fail)?,
            manifest,
            hash,
        });
    }
    Ok(found)
}

fn declares(reader: &Reader, id: &str, hash: &str) -> Result<bool, Reason> {
    let lock = || DECLARES.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some(declares) = lock().get(hash) {
        return Ok(*declares);
    }
    let declares: bool = reader
        .conn
        .query_row(
            "SELECT instr(manifest_text,'subject')>0 FROM collection_manifests WHERE collection_id=? AND manifest_hash=?",
            [id, hash],
            |row| row.get(0),
        )
        .map_err(reader.fail(Reason::StoreError))?;
    let mut held = lock();
    if held.len() >= MOST_HELD {
        held.clear();
    }
    held.insert(hash.to_owned(), declares);
    Ok(declares)
}

/// A ledger's subject with its columns, and the entry's collection. Refused where Python shows more than the sums.
struct Read<'a> {
    ledger: &'a Ledger,
    subject: &'a Subject,
    columns: Cow<'a, [Column]>,
    method: Option<J>,
}

impl Rules {
    /// The entries in the order of the pages and then of the ledgers, the pages they are read from, and the rows that
    /// Python's reader counts as visited.
    fn entries(
        &self, recall: &Recall, ledgers: &[Ledger], named: &[Named],
    ) -> Result<(Vec<Entry>, Vec<Record>, i64), Reason> {
        let reader = recall.reader;
        let maker = Maker { most: &self.most, texts: &self.texts, units: &self.units };
        let mut reads: Vec<Option<Read>> = ledgers.iter().map(|_| None).collect();
        let (mut entries, mut records, mut visits) = (Vec::new(), Vec::new(), 0);
        for ledger in ledgers {
            // A field whose index is not built yet is one that Python says so of.
            let subject = ledger.manifest.subject.iter().flatten().next().ok_or(Reason::CollectionShape)?;
            if !ready(reader, &ledger.id, &subject.field)? {
                return Err(Reason::Citations);
            }
        }
        for lead in named {
            let mut readable = None;
            let others = match &lead.page {
                Some(id) => merged::ids(reader.conn, id).map_err(reader.fail(Reason::StoreError))?,
                None => Vec::new(),
            };
            for (ledger, read) in ledgers.iter().zip(&mut reads) {
                let subject = ledger.manifest.subject.iter().flatten().next().ok_or(Reason::CollectionShape)?;
                // Python sums the rows that name a page which was merged into this one together with this one's own.
                for id in &others {
                    if cited(reader, &ledger.id, &subject.field, &format!("{}{id}", merged::MEMORY))? {
                        return Err(Reason::NotPorted);
                    }
                }
                if !cited(reader, &ledger.id, &subject.field, &lead.key)? {
                    continue;
                }
                let readable = match readable {
                    Some(known) => known,
                    // The rows that cite a row are read by the rules of that row's own collection.
                    None => *readable.insert(method::at(recall, lead.page.as_ref().ok_or(Reason::NotPorted)?)?.is_some()),
                };
                if !readable {
                    continue;
                }
                let full = entries.len() < self.most.entries;
                let read = match read {
                    Some(read) => read,
                    None => read.insert(self.read(reader, ledger, subject)?),
                };
                let mut head = Head {
                    anchor: (lead.reference.clone(), lead.title.clone()),
                    collection: (format!("evermatter://memory/{}", ledger.id), ledger.manifest.title.clone()),
                    method: None,
                };
                let cites = (ledger.id.clone(), subject.field.clone());
                if !full {
                    entries.push(maker.capped(&head, cites));
                    ledger.record(&mut records);
                    continue;
                }
                let named = ledger.manifest.method.as_ref().ok_or(Reason::CollectionShape)?;
                if let Some(named) = named.as_ref().filter(|_| read.method.is_none()) {
                    if let Some((method, record)) = method::shown(recall, &self.most, named)? {
                        read.method = Some(method);
                        records.push(record);
                    }
                }
                head.method = read.method.clone();
                let citing = Citing {
                    reader,
                    id: &read.ledger.id,
                    encoding: &read.ledger.encoding,
                    columns: &read.columns,
                    subject: read.subject,
                    key: &lead.key,
                };
                let found = match citing.sums()? {
                    Some(sums) if sums.rows == 0 => continue,
                    Some(sums) => {
                        let newest = if subject.recent > 0 { citing.newest(self.now, &self.zone)? } else { Vec::new() };
                        visits += newest.len() as i64;
                        Some((sums, newest))
                    }
                    None => None,
                };
                entries.push(maker.entry(&head, cites, &read.columns, subject, found)?);
                ledger.record(&mut records);
            }
        }
        Ok((entries, records, visits))
    }

    fn read<'a>(&self, reader: &Reader, ledger: &'a Ledger, subject: &'a Subject) -> Result<Read<'a>, Reason> {
        let manifest = &ledger.manifest;
        let columns = match &manifest.columns {
            Some(columns) => Cow::Borrowed(columns.as_slice()),
            None => Cow::Owned(columns::read(reader, &ledger.id, &ledger.hash, subject)?),
        };
        if self.sql && manifest.sql_views != Some(false) {
            return Err(Reason::CollectionShape);
        }
        // Python shows no sum over a role that the reader may not read, and leaves such a field out of the newest rows.
        let mut roles = [&subject.measure].into_iter().chain(&subject.state).chain(&subject.order).chain(&subject.show);
        if !roles.all(|name| admits(&columns, name)) {
            return Err(Reason::CollectionShape);
        }
        Ok(Read { ledger, subject, columns, method: None })
    }
}

/// Whether the index of a collection's link field is built (`reference_index.link_pending`).
fn ready(reader: &Reader, id: &str, field: &str) -> Result<bool, Reason> {
    reader
        .conn
        .prepare_cached(
            "SELECT EXISTS(SELECT 1 FROM item_reference_state \
             WHERE collection_id=? AND field_path=? AND target_id='' AND ready=1)",
        )
        .and_then(|mut statement| statement.query_row([id, field], |row| row.get(0)))
        .map_err(reader.fail(Reason::StoreError))
}

fn cited(reader: &Reader, id: &str, field: &str, key: &str) -> Result<bool, Reason> {
    reader
        .conn
        .prepare_cached(
            "SELECT EXISTS(SELECT 1 FROM item_references WHERE collection_id=? AND field_path=? AND match=?)",
        )
        .and_then(|mut statement| statement.query_row([id, field, key], |row| row.get(0)))
        .map_err(reader.fail(Reason::StoreError))
}
