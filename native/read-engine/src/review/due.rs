//! A decision on an item whose short id belongs to a stored due entry (`commands.op_triage_memory` with an `item_id`).
//!
//! The steps are Python's: bind the id from the stored projection (`due_state.stored_by_head`,
//! `review_ids.bind_decision`), find the item on its page as the page stands now (`attention._item_from_projection`),
//! and save the decision (`review_state.apply_for_item`). Each such item has one category and one reason, so one record
//! is written. Where Python goes on to build its review queues, the call is refused by name.
//!
//! The page is looked at twice, before the wait for the state lock and inside it, and both looks must agree. So no
//! decision stands on a page that a save changed in between.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

use rusqlite::{Connection, OpenFlags};
use serde::{Deserialize, Serialize};

use super::state::{self, Outcome, Place};
use super::{apply, apply_if, at, entries_of, put_off_until, text, Decision, Rules};
use crate::calendar::Day;
use crate::derive::inputs::{Headings, Inputs};
use crate::derive::interpret::recognised;
use crate::derive::page::{Page, MEMORY, STORED_MEMORY};
use crate::derive::pyjson::{dumps, COMPACT_SORTED};
use crate::derive::temporal::{self, read_iso, Date, Iso};
use crate::derive::unicode::{casefold, is_space, lower, strip};
use crate::derive::units::{self, block_label, calendar_date, registry_label, Form, Unit};
use crate::derive::value::V;
use crate::json::J;
use crate::note::page as note;
use crate::note::rules::{token, Class};
use crate::protocol::{Principal, Reason};
use crate::read::part_id;
use crate::{derive, save, sha256};

/// `access.TIER_READ_WRITE`.
const READ_WRITE: &str = "read-write";
/// `NoteIdentity.status` of a page whose id a reference can hold.
const VALID: &str = "valid";

/// The caller's arguments, and what Python resolves for them.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Call {
    pub principal: Principal,
    /// The short id as the caller wrote it. Python compares it as it is.
    pub item_id: String,
    pub action: String,
    pub until: Option<String>,
    pub why: Option<String>,
    /// The clock as ISO text with its offset. Its day in UTC is the day that a check compares with.
    pub now: String,
    pub projection: Projection,
    /// `contradiction_stance.STANCE_ACTION`, which is about a pair of pages.
    pub stance: String,
    /// Whether the vault adds nothing to the shipped words for units (`semantic_language_registry`), by any instance.
    pub speaks_shipped_words: bool,
    /// The class of each status that the vault's registry holds, by its key (`lifecycle_statuses`).
    pub statuses: BTreeMap<String, Class>,
    /// The check of each category whose entry one page settles (`due_state._page_rechecks`).
    pub checks: BTreeMap<String, Check>,
}

/// The two files of `due_state.load`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Projection {
    main: PathBuf,
    side: PathBuf,
    /// `SCHEMA_VERSION`.
    version: i64,
    /// `SIDE_FAMILY`: the category that the second file holds, when the first one names it.
    side_family: String,
}

/// A check of `audit` on one page, with the limits and words that it takes from Python. The set is closed: each member
/// is a function here, and Python says which category has which.
#[derive(Debug, Deserialize)]
#[serde(tag = "check", rename_all = "snake_case")]
pub enum Check {
    /// `_check_prediction_window`: a unit whose own date has come.
    DatedClaim {
        skipped: BTreeSet<String>,
        /// Every spelling of a relation that has the behaviour `bears_on`.
        bears_on: BTreeSet<String>,
    },
    /// `_check_question_aging`: a unit that asks, on a page that is old enough.
    AgedQuestion {
        skipped: BTreeSet<String>,
        bears_on: BTreeSet<String>,
        days: i64,
        asks: Asks,
    },
    /// `note_cohesion`: a compiled page that has reached a size.
    SizeStep {
        /// `NAVIGATION_BASENAMES`.
        skipped: BTreeSet<String>,
        first: i64,
        factor: f64,
        /// Each note type of the vault, and whether it is compiled.
        types: BTreeMap<String, bool>,
    },
    /// A check that this engine does not have.
    #[serde(other)]
    Unported,
}

/// Which units have the trait `question`.
#[derive(Deserialize)]
pub struct Asks {
    /// The headings of a kind that has it.
    headings: Headings,
    /// The spellings of a category that has it.
    categories: BTreeSet<String>,
    /// The labels of `audit._question_prefilter`: a page that spells none of them is not looked at.
    labels: Vec<String>,
}

impl std::fmt::Debug for Asks {
    fn fmt(&self, out: &mut std::fmt::Formatter) -> std::fmt::Result {
        out.debug_struct("Asks").field("labels", &self.labels).finish_non_exhaustive()
    }
}

/// Why nothing changed. Python answers each of these calls.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Refusal {
    /// The caller is not the owner with access to everything. Its ids are over what it may see.
    RestrictedCaller,
    /// The id is a reference of its own kind, such as a kept save or a held pack item.
    OtherReference,
    /// A stance on a pair of pages.
    Stance,
    ProjectionMissing,
    /// Cut, from another release, or in a form that Python does not write.
    ProjectionUnreadable,
    /// Another writer replaced the projection between its two files.
    ProjectionChanged,
    /// No stored entry has the id. Python may hold a newer projection, and its queues hold more items.
    EntryNotStored,
    /// More than one stored entry has the id.
    EntryAmbiguous,
    /// More than one stored entry has the reference that the id stands for.
    ReferenceAmbiguous,
    CategoryNotPorted,
    /// The vault has words of its own for units.
    VocabularyExtended,
    /// The rules that Python sent are older than the store.
    StateBehind,
    /// Python has to send the place of the page.
    Unplaced,
    PageMissing,
    /// The page has a form, a type or a status that this engine does not read.
    PageUnported,
    /// The page has no id of its own, or shares it.
    PageIdentity,
    /// A page that has or may have this identity waits for its rows.
    DerivationBehind,
    /// The page no longer gives this finding, or gives it twice.
    EntryNotStanding,
    /// The finding stands with another fingerprint.
    SignalChanged,
    /// The page was saved while the decision waited for its lock.
    PageChanged,
    StoreUnreadable,
    /// The state's own refusals, or the decision's.
    #[serde(untagged)]
    State(state::Refusal),
}

impl Refusal {
    /// The name that a save's reply gives, and by which the door counts.
    pub fn as_str(self) -> &'static str {
        match self {
            Refusal::RestrictedCaller => "restricted_caller",
            Refusal::OtherReference => "other_reference",
            Refusal::Stance => "stance",
            Refusal::ProjectionMissing => "projection_missing",
            Refusal::ProjectionUnreadable => "projection_unreadable",
            Refusal::ProjectionChanged => "projection_changed",
            Refusal::EntryNotStored => "entry_not_stored",
            Refusal::EntryAmbiguous => "entry_ambiguous",
            Refusal::ReferenceAmbiguous => "reference_ambiguous",
            Refusal::CategoryNotPorted => "category_not_ported",
            Refusal::VocabularyExtended => "vocabulary_extended",
            Refusal::StateBehind => "state_behind",
            Refusal::Unplaced => "unplaced",
            Refusal::PageMissing => "page_missing",
            Refusal::PageUnported => "page_unported",
            Refusal::PageIdentity => "page_identity",
            Refusal::DerivationBehind => "derivation_behind",
            Refusal::EntryNotStanding => "entry_not_standing",
            Refusal::SignalChanged => "signal_changed",
            Refusal::PageChanged => "page_changed",
            Refusal::StoreUnreadable => "store_unreadable",
            Refusal::State(_) => "review_state",
        }
    }
}

impl From<derive::Refusal> for Refusal {
    fn from(_: derive::Refusal) -> Refusal {
        Refusal::PageUnported
    }
}

impl From<rusqlite::Error> for Refusal {
    fn from(_: rusqlite::Error) -> Refusal {
        Refusal::StoreUnreadable
    }
}

impl From<save::Refusal> for Refusal {
    fn from(refusal: save::Refusal) -> Refusal {
        match refusal {
            save::Refusal::Engine(Reason::StoreError) => Refusal::StoreUnreadable,
            _ => Refusal::PageUnported,
        }
    }
}

fn require(holds: bool, refusal: Refusal) -> Result<(), Refusal> {
    if holds { Ok(()) } else { Err(refusal) }
}

/// Save the decision. `store` is a snapshot of the store that `inputs` describe, and `fresh` opens a later one.
pub fn decide(
    call: &Call,
    inputs: &Inputs,
    rules: &Rules,
    place: &Place,
    store: &Connection,
    fresh: impl FnOnce() -> rusqlite::Result<Connection>,
) -> Result<Outcome, Refusal> {
    require(call.principal.is_owner && call.principal.reads_everything(), Refusal::RestrictedCaller)?;
    require(!call.item_id.contains("://"), Refusal::OtherReference)?;
    let action = lower(strip(&call.action));
    require(action != call.stance, Refusal::Stance)?;
    let entry = call.projection.read()?.bind(&call.item_id)?;
    let today = today(&call.now)?;
    let found = stands(call, inputs, store, &entry, today)?;
    let decision = Decision {
        review_id: entry.review_id()?.to_owned(),
        fingerprint: entry.fingerprint.clone(),
        until: call.until.clone(),
        why: call.why.clone(),
        origin: rules.manual.clone(),
        // `apply_for_item` names no family when it forgets.
        family: (action != rules.reopen).then(|| entry.category.clone()),
        action: call.action.clone(),
        now: call.now.clone(),
    };
    let refused = |refusal| Refusal::State(state::Refusal::Change(refusal));
    // Python judges the call before it waits for a lock.
    apply(None, &decision, rules).map_err(refused)?;
    reached("checked");
    let mut changed = None;
    let saved = state::replace(place, rules.state_read_limit, |stored| {
        reached("locked");
        let again = fresh().map_err(Refusal::from).and_then(|store| stands(call, inputs, &store, &entry, today));
        match again {
            Ok(again) if again == found => {}
            // A page that changed and still has the finding is another page than the one that was checked.
            Ok(_) => changed = Some(Refusal::PageChanged),
            Err(refusal) => changed = Some(refusal),
        }
        if changed.is_some() {
            return Err(super::Refusal::Reference); // `changed` says why
        }
        reached("confirmed");
        let mut applied = apply_if(stored, &decision, rules, |records| found.takes(records, rules))?;
        if let J::Obj(reply) = &mut applied.reply {
            let more = [
                ("path", J::str(&entry.path)),
                ("target_ref", J::str(&found.target_ref)),
                ("categories", J::Arr(vec![J::str(&entry.category)])),
            ];
            reply.extend(more.map(|(key, value)| (key.to_owned(), value)));
        }
        Ok(applied)
    });
    saved.map_err(|refusal| changed.unwrap_or(Refusal::State(refusal)))
}

/// The day of the call in UTC (`attention._item_from_projection`).
fn today(now: &str) -> Result<i64, Refusal> {
    let clock = Refusal::State(state::Refusal::Change(super::Refusal::Clock));
    match read_iso(now) {
        Ok(Some(Iso::Instant(moment))) if moment.offset.is_some() => {
            ordinal(moment.utc().map_err(|_| clock)?.date).ok_or(clock)
        }
        _ => Err(clock),
    }
}

fn ordinal(date: Date) -> Option<i64> {
    Day::new(date.year.into(), date.month.into(), date.day.into()).map(Day::ordinal)
}

// --- the stored entry ---------------------------------------------------------------------------

/// One row of the projection that has a reference and a fingerprint.
#[derive(Clone, Debug, PartialEq, Eq)]
struct Entry {
    /// In the stored spelling.
    reference: String,
    fingerprint: String,
    category: String,
    path: String,
}

#[derive(Deserialize)]
struct Main {
    version: i64,
    categories: BTreeMap<String, Pages>,
    side_files: Option<Vec<String>>,
}

#[derive(Deserialize)]
struct Side {
    version: i64,
    entries: Pages,
}

type Pages = BTreeMap<String, Bucket>;

#[derive(Deserialize)]
struct Bucket {
    #[serde(default)]
    open: Vec<Row>,
    #[serde(default)]
    pending: Vec<Row>,
}

#[derive(Deserialize)]
struct Row {
    #[serde(rename = "ref")]
    reference: Option<String>,
    fingerprint: Option<String>,
    path: Option<String>,
}

struct Entries(Vec<Entry>);

impl Projection {
    fn read(&self) -> Result<Entries, Refusal> {
        let (bytes, seen) = file(&self.main)?.ok_or(Refusal::ProjectionMissing)?;
        let main: Main = serde_json::from_slice(&bytes).map_err(|_| Refusal::ProjectionUnreadable)?;
        require(main.version == self.version, Refusal::ProjectionUnreadable)?;
        let mut categories = main.categories;
        if main.side_files.is_some_and(|named| named.contains(&self.side_family)) {
            let (bytes, _) = file(&self.side)?.ok_or(Refusal::ProjectionUnreadable)?;
            let side: Side = serde_json::from_slice(&bytes).map_err(|_| Refusal::ProjectionUnreadable)?;
            require(side.version == self.version, Refusal::ProjectionUnreadable)?;
            categories.insert(self.side_family.clone(), side.entries);
        }
        // Python writes the second file first, so the first one is the last to change.
        reached("projection");
        let is_same = file(&self.main)?.is_some_and(|(_, now)| now == seen);
        require(is_same, Refusal::ProjectionChanged)?;
        let mut entries = Vec::new();
        for (category, pages) in categories {
            for (page, bucket) in pages {
                for row in bucket.open.into_iter().chain(bucket.pending) {
                    let given = |text: Option<String>| text.filter(|text| !text.is_empty());
                    let (Some(reference), Some(fingerprint)) = (given(row.reference), given(row.fingerprint)) else {
                        continue;
                    };
                    entries.push(Entry {
                        reference: stored(&reference),
                        fingerprint,
                        category: category.clone(),
                        path: given(row.path).unwrap_or_else(|| page.clone()),
                    });
                }
            }
        }
        Ok(Entries(entries))
    }
}

/// A file's device, inode, size and time, which tell it from another version.
type Mark = [i64; 5];

/// A file's bytes, and the mark that it had before they were read. None when there is no file.
fn file(path: &Path) -> Result<Option<(Vec<u8>, Mark)>, Refusal> {
    let seen = match fs::symlink_metadata(path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        seen => seen.map_err(|_| Refusal::ProjectionUnreadable)?,
    };
    require(seen.is_file(), Refusal::ProjectionUnreadable)?;
    let mark = [seen.dev() as i64, seen.ino() as i64, seen.len() as i64, seen.mtime(), seen.mtime_nsec()];
    Ok(Some((fs::read(path).map_err(|_| Refusal::ProjectionUnreadable)?, mark)))
}

/// `context_refs.stored`.
fn stored(reference: &str) -> String {
    let scheme = |known: &'static str| known.split_inclusive("//").next().unwrap_or(known);
    let kept = scheme(STORED_MEMORY);
    let head = |scheme: &str| reference.get(..scheme.len()).filter(|head| head.eq_ignore_ascii_case(scheme));
    match [kept, scheme(MEMORY)].into_iter().find_map(head) {
        Some(head) => format!("{kept}{}", &reference[head.len()..]),
        None => reference.to_owned(),
    }
}

impl Entries {
    /// The one entry with this short id, whose reference no other entry has.
    fn bind(self, id: &str) -> Result<Entry, Refusal> {
        let mut named = self.0.iter().filter(|entry| part_id(&entry.reference, &entry.fingerprint) == id);
        let entry = named.next().ok_or(Refusal::EntryNotStored)?;
        // Python drops a reference with two fingerprints, and takes the first of two equal rows.
        let same = self.0.iter().filter(|other| other.reference == entry.reference).count();
        require(same == 1, Refusal::ReferenceAmbiguous)?;
        require(named.next().is_none(), Refusal::EntryAmbiguous)?;
        Ok(entry.clone())
    }
}

impl Entry {
    /// The item's id, from a reference to a review item. Other references have another namespace.
    fn review_id(&self) -> Result<&str, Refusal> {
        let id = self.reference.rsplit('/').next().unwrap_or_default();
        let is_id = id.len() == 24 && id.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'));
        require(is_id, Refusal::OtherReference)?;
        Ok(id)
    }
}

// --- the item on its page -----------------------------------------------------------------------

/// The page that the finding stands on.
#[derive(Debug, PartialEq, Eq)]
struct Found {
    revision: i64,
    sha256: String,
    target_ref: String,
    /// The ids of all items of the entry's category on the page.
    items: Vec<String>,
}

impl Found {
    /// Python reads how each of these items stands before it decides one of them (`attention._apply_review_state`), and
    /// refuses a put-off without a day. A put-off of an earlier text of an item is refused here too.
    fn takes(&self, records: &super::Entries, rules: &Rules) -> Result<(), super::Refusal> {
        for (key, record) in records {
            let is_here = key.split_once(':').is_some_and(|(id, _)| self.items.iter().any(|item| item == id));
            let Some(record) = entries_of(Some(record)).filter(|_| is_here) else { continue };
            let is_put_off = at(record, "action").and_then(text) == Some(rules.snooze.as_str());
            if is_put_off && put_off_until(record).is_none() {
                return Err(super::Refusal::SnoozeDate);
            }
        }
        Ok(())
    }
}

/// One finding: `signal_version` and `review_partition`.
struct Finding {
    version: String,
    partition: String,
}

/// Find the entry's item on its page, as the page is in `store`.
fn stands(call: &Call, inputs: &Inputs, store: &Connection, entry: &Entry, today: i64) -> Result<Found, Refusal> {
    let check = call.checks.get(&entry.category).ok_or(Refusal::CategoryNotPorted)?;
    require(!matches!(check, Check::Unported), Refusal::CategoryNotPorted)?;
    require(call.speaks_shipped_words, Refusal::VocabularyExtended)?;
    if store.is_autocommit() {
        store.execute_batch("BEGIN")?; // one snapshot for every read below
    }
    require(inputs.hold(store)?, Refusal::StateBehind)?;
    let page = note::stored(store, &entry.path)?.ok_or(Refusal::PageMissing)?;
    let looked = note::with(store, &entry.path, page.text, inputs, |page| Ok(look(call, check, store, page, entry, today)));
    // Without the page's place, any other reason may be wrong.
    require(inputs.unplaced.is_empty(), Refusal::Unplaced)?;
    let (target_ref, findings) = looked??;
    let review_id = entry.review_id()?;
    let target = stored(&target_ref);
    let item = |finding: &Finding| short_hash(&format!("{target}:{}", finding.partition));
    let items: Vec<String> = findings.iter().map(item).collect();
    let mut same = findings.iter().zip(&items).filter(|(_, item)| *item == review_id);
    let (finding, _) = same.next().ok_or(Refusal::EntryNotStanding)?;
    // Python folds two findings with one id into an item with another fingerprint.
    require(same.next().is_none(), Refusal::EntryNotStanding)?;
    require(fingerprint(&target, &entry.category, &finding.version) == entry.fingerprint, Refusal::SignalChanged)?;
    Ok(Found { revision: page.base.revision, sha256: page.base.sha256, target_ref, items })
}

fn short_hash(text: &str) -> String {
    sha256::hex_digest(text.as_bytes())[..24].to_owned()
}

/// `review_state.component_fingerprint` of a finding that names no other page.
fn fingerprint(target: &str, category: &str, version: &str) -> String {
    let none = || J::Arr(Vec::new());
    let reason = J::obj([("category", J::str(category)), ("related_paths", none()), ("version", J::str(version))]);
    let payload = J::obj([
        ("categories", J::Arr(vec![J::str(category)])),
        ("reasons", J::Arr(vec![reason])),
        ("related_refs", none()),
        ("target_ref", J::str(target)),
    ]);
    short_hash(&dumps(&payload, COMPACT_SORTED))
}

/// The page's reference, and what the check finds on it.
fn look(
    call: &Call, check: &Check, store: &Connection, page: &Page, entry: &Entry, today: i64,
) -> Result<(String, Vec<Finding>), Refusal> {
    require(page.reading.is_valid && !page.place.structured, Refusal::PageUnported)?;
    let target_ref = reference(store, page)?;
    let is_open = page.place.tier == READ_WRITE && is_live(call, page)?;
    let findings = if is_open { check.findings(page, &entry.category, today)? } else { Vec::new() };
    Ok((target_ref, findings))
}

/// `memory_refs.ReferenceIndex.refs_for_paths` of a page whose rows are as new as its bytes, and whose id is its own.
fn reference(store: &Connection, page: &Page) -> Result<String, Refusal> {
    let id = page.identity.id.as_deref().filter(|_| page.identity.status == VALID).ok_or(Refusal::PageIdentity)?;
    let behind = "SELECT EXISTS (SELECT 1 FROM store_derivation_queue WHERE operation = 'derive' \
                  AND (path = ?1 OR claim = ?2 OR claim IS NULL))";
    require(!store.query_row(behind, [page.path, id], |row| row.get(0))?, Refusal::DerivationBehind)?;
    let owners = "SELECT count(*) = 1 AND max(path) = ?1 FROM identities WHERE status = 'valid' AND exomem_id = ?2";
    let is_own: Option<bool> = store.query_row(owners, [page.path, id], |row| row.get(0))?;
    require(is_own == Some(true), Refusal::PageIdentity)?;
    Ok(format!("{MEMORY}{id}"))
}

/// `lifecycle_statuses.Basis.classify(...).live`. A status that is no text, or a blank one, is live.
fn is_live(call: &Call, page: &Page) -> Result<bool, Refusal> {
    let Some(V::Str(status)) = page.field("status") else { return Ok(true) };
    let status = casefold(strip(status));
    let class = if status.is_empty() { Some(&Class::Live) } else { call.statuses.get(&token(&status)) };
    Ok(*class.ok_or(Refusal::PageUnported)? == Class::Live)
}

impl Check {
    fn findings(&self, page: &Page, category: &str, today: i64) -> Result<Vec<Finding>, Refusal> {
        let name = page.path.rsplit('/').next().unwrap_or(page.path);
        match self {
            Check::DatedClaim { skipped, bears_on } if !skipped.contains(name) => open_units(page, bears_on, |unit| {
                let due = calendar_date(unit.metadata.get("check_by")).and_then(ordinal);
                due.is_some_and(|due| due <= today)
            }),
            Check::AgedQuestion { skipped, bears_on, days, asks } if !skipped.contains(name) => {
                let dated = ["created", "updated"].into_iter().filter_map(|key| page.field(key)).find(|date| date.truthy());
                let authored = temporal::parse(dated)?.and_then(|moment| ordinal(moment.day));
                if !authored.is_some_and(|authored| today - authored >= *days) || !asks.may_be_in(&page.reading.body) {
                    return Ok(Vec::new());
                }
                open_units(page, bears_on, |unit| asks.has(unit, &page.inputs.headings))
            }
            Check::SizeStep { skipped, first, factor, types } if !skipped.contains(&casefold(name)) => {
                let written = page.text_field("type")?.map(|written| casefold(strip(&written)));
                let is_compiled = written.map(|key| types.get(&key).copied().ok_or(Refusal::PageUnported)).transpose()?;
                if is_compiled != Some(true) || declares_breadth(page)? || !page.place.admitted {
                    return Ok(Vec::new());
                }
                let semantics = page.reading.semantics.as_ref().ok_or(Refusal::PageUnported)?;
                let count = recognised(&semantics.units, &page.inputs.headings).len() as i64;
                let reached = step(count, *first, *factor);
                let finding = |step: i64| Finding { version: step.to_string(), partition: category.to_owned() };
                Ok(reached.map(finding).into_iter().collect())
            }
            _ => Ok(Vec::new()),
        }
    }
}

/// The rich units that `is_due` holds for, with no verdict and no relation that bears on them.
fn open_units(page: &Page, bears_on: &BTreeSet<String>, is_due: impl Fn(&Unit) -> bool) -> Result<Vec<Finding>, Refusal> {
    let inputs = page.inputs;
    // These checks read the body as it stands, with its attribution.
    let found = units::scan(&page.reading.body, &inputs.compact_kind, inputs.max_categories).map_err(|_| Refusal::PageUnported)?;
    let has_verdict = |unit: &Unit| {
        let written = unit.metadata.get("verdict").map(|raw| casefold(&derive::unicode::nfkc(strip(raw))));
        written.is_some_and(|written| inputs.verdicts.contains_key(&written))
    };
    let mut twins: BTreeMap<&str, usize> = BTreeMap::new();
    let mut findings = Vec::new();
    for unit in recognised(&found, &inputs.headings) {
        // A unit without a name is told from its twins by its number among those that have none either, of the units that
        // the vocabulary knows (`semantic_units._bind_identities`).
        let is_named = unit.anchor.as_ref().is_some_and(|anchor| !anchor.is_empty());
        let mut number = 0;
        if !is_named {
            let twins = twins.entry(&unit.identity.signature).or_default();
            number = *twins;
            *twins += 1;
        }
        let is_open = unit.form == Form::Rich
            && is_due(unit)
            && !has_verdict(unit)
            && !unit.relations.iter().any(|relation| bears_on.contains(&relation.kind));
        if is_open {
            let own = unit.identity.fingerprints.get(number).ok_or(Refusal::PageUnported)?;
            findings.push(Finding { version: own.clone(), partition: own.clone() });
        }
    }
    Ok(findings)
}

impl Asks {
    /// `SemanticLanguageRegistry.unit_has`: by the unit's kind, or by any of its categories.
    fn has(&self, unit: &Unit, known: &Headings) -> bool {
        let title = unit.title.as_deref().unwrap_or_default();
        let written = block_label(title);
        let is_of_kind = if known.written.contains(&written) {
            self.headings.written.contains(&written)
        } else {
            self.headings.resolved.contains(&registry_label(title))
        };
        is_of_kind
            || unit.categories.iter().any(|(raw, _)| self.categories.contains(&registry_label(raw)))
    }

    /// Python looks for each label in any letter case, with any separators between its words. A spelling that only
    /// Python's pattern takes, such as a long s, is not found here, and Python answers the call.
    fn may_be_in(&self, body: &str) -> bool {
        let mut joined = String::with_capacity(body.len());
        for c in lower(body).chars() {
            if !(is_space(c) || matches!(c, '-' | '_')) {
                joined.push(c);
            } else if !joined.ends_with('_') {
                joined.push('_');
            }
        }
        self.labels.iter().any(|label| joined.contains(label.as_str()))
    }
}

/// `note_cohesion._breadth_declared`. One text is one tag.
fn declares_breadth(page: &Page) -> Result<bool, Refusal> {
    let tags = match page.field("tags") {
        Some(V::Seq(tags)) => tags.as_slice(),
        Some(tag @ V::Str(_)) => std::slice::from_ref(tag),
        _ => return Ok(false),
    };
    for tag in tags {
        if page.inputs.breadth_tags.contains(casefold(strip(&tag.text()?)).trim_start_matches('#')) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// `note_cohesion.step_for`: the last step that `count` has reached.
fn step(count: i64, first: i64, factor: f64) -> Option<i64> {
    let next = |step: i64| (step as f64 * factor).ceil() as i64;
    std::iter::successors(Some(first), |step| Some(next(*step)).filter(|next| next > step))
        .take_while(|step| *step <= count)
        .last()
}

/// A later snapshot of the same store, for `decide`.
pub fn reopened(store: &Connection) -> rusqlite::Result<Connection> {
    let path = store.path().filter(|path| !path.is_empty()).ok_or(rusqlite::Error::InvalidQuery)?;
    Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX)
}

#[cfg(test)]
use tests::reached;

/// A test makes the process stop at a point.
#[cfg(not(test))]
fn reached(_: &'static str) {}

#[cfg(test)]
mod tests {
    use std::fs::File;
    use std::io::{self, Write};
    use std::os::fd::FromRawFd;
    use std::sync::OnceLock;

    use serde_json::json;

    use super::*;
    use crate::derive::pyjson::UNICODE;

    /// The calls of `native/test_review_due_entry.py`, and the descriptor that takes one line for each answer.
    const CALLS: &str = "EVERMATTER_REVIEW_CALLS";
    const ANSWERS: &str = "EVERMATTER_REVIEW_ANSWERS";

    #[derive(Deserialize)]
    struct Calls {
        store: PathBuf,
        /// Read from a file of its own, since it is long and the same for many calls.
        inputs: PathBuf,
        rules: Rules,
        calls: Vec<(String, Place, Call)>,
        /// The point at which each call waits for a line.
        stop: Option<String>,
    }

    static STOPPED: OnceLock<(String, File)> = OnceLock::new();

    pub fn reached(point: &'static str) {
        let Some((at, answers)) = STOPPED.get() else { return };
        if at == point {
            let mut answers = answers;
            answers.write_all(b"\"stopped\"\n").expect("the parent reads the answers");
            let _ = io::stdin().read_line(&mut String::new());
        }
    }

    #[test]
    #[ignore = "native/test_review_due_entry.py gives the calls and runs it"]
    fn decide_the_calls() {
        let given = fs::read(std::env::var_os(CALLS).expect("the file of the calls")).expect("the calls");
        let calls: Calls = serde_json::from_slice(&given).expect("the calls are JSON");
        let descriptor = std::env::var(ANSWERS).expect("a descriptor").parse().expect("a number");
        // SAFETY: the parent opened this descriptor for this process, and nothing else here uses it.
        let mut answers = unsafe { File::from_raw_fd(descriptor) };
        if let Some(point) = calls.stop {
            let _ = STOPPED.set((point, answers.try_clone().expect("a second descriptor")));
        }
        let stated = fs::read_to_string(&calls.inputs).expect("the inputs");
        for (name, place, call) in calls.calls {
            let inputs = Inputs::read(&stated).expect("inputs of this engine");
            let open = || {
                let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX;
                Connection::open_with_flags(&calls.store, flags)
            };
            let store = open().expect("the store");
            let answer = match decide(&call, &inputs, &calls.rules, &place, &store, || reopened(&store)) {
                Err(refusal) => {
                    if !matches!(refusal, Refusal::State(_)) {
                        assert_eq!(json!(refusal), refusal.as_str(), "a refusal has one name");
                    }
                    json!({"name": name, "refused": refusal, "unplaced": inputs.unplaced.list()})
                }
                Ok(Outcome::Unsettled) => json!({"name": name, "unsettled": true}),
                Ok(Outcome::Saved { reply, vocabulary }) => {
                    json!({"name": name, "reply": dumps(&reply, UNICODE), "vocabulary": vocabulary})
                }
            };
            answers.write_all(format!("{answer}\n").as_bytes()).expect("an answer");
        }
    }

    #[test]
    fn a_step_is_reached_with_its_last_unit() {
        let steps = [8, 9, 13, 14, 20, 21, 31, 32, 48, 71, 72].map(|count| step(count, 9, 1.5));
        assert_eq!(steps, [None, Some(9), Some(9), Some(14), Some(14), Some(21), Some(21), Some(32), Some(48), Some(48), Some(72)]);
        assert_eq!(step(5, 1, 1.0), Some(1), "a factor that never grows ends");
    }

    #[test]
    fn a_reference_is_kept_in_one_spelling() {
        for written in ["exomem://review/a", "evermatter://review/a", "EverMatter://review/a"] {
            assert_eq!(stored(written), "exomem://review/a");
        }
        assert_eq!((stored("other://a"), stored("\u{e9}xomem://a")), ("other://a".to_owned(), "\u{e9}xomem://a".to_owned()));
    }
}
