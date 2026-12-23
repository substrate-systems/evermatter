//! What Planning rules on beyond the schema of a collection (`planning.normalize_item`, `validate_hierarchy`).
//!
//! An item passes here only where Python would store it. A call that a rule refuses goes back, and Python says which
//! rule it was. So do an area and the parts of an item that link to other pages, which have rules of their own.

use std::collections::{BTreeMap, HashMap};

use rusqlite::Connection;
use serde::Deserialize;

use super::{Target, MAX_ROWS};
use crate::calendar::iso_date;
use crate::cells::Memo;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape};
use crate::read::canonical_uuid;
use crate::save::Refusal;

const MAX_TITLE_BYTES: usize = 512;
/// The most bytes that one field of another item is read with.
const MAX_FIELD_BYTES: usize = 32 * 1024;
/// `planning.STATUS_FIELD`, `COMMITMENT_FIELD` and `WINDOW_FIELDS`, by which the agenda reads a plan too.
pub const STATUS: &str = "status";
pub const COMMITMENT: &str = "commitment";
pub const WINDOW: [&str; 2] = ["window_start", "window_end"];
const TITLE: &str = "title";
const KIND: &str = "kind";
const LIFECYCLE: &str = "lifecycle";
const HORIZON: &str = "horizon";
const PARENT: &str = "parent";
const AREA: &str = "area";
/// The lifecycle of an item that is not archived (`planning._LIFECYCLES`).
const ACTIVE: &str = "active";
const RESULTS: &str = "results";
/// The fields that link to other pages or are read as commands. Python checks a new value of one.
const LINKING: [&str; 5] = ["tags", "progress_evidence", "execution", "motivation", RESULTS];
/// What the hierarchy reads of an item.
const PLACE: [&str; 5] = [KIND, LIFECYCLE, COMMITMENT, PARENT, AREA];

type Values = Vec<(String, J)>;

/// `state.plans` of the frame (`save_state_records.py`): the registry of Planning values, as Python's rules read
/// it for the owner.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The folded titles of the plans that are kept in files.
    pub file_titles: Vec<String>,
    /// How a reference to an item begins: as it is stored, and as it is written elsewhere.
    prefixes: [String; 2],
    /// What a new item gets in a field that the call leaves out.
    defaults: BTreeMap<String, String>,
    /// The values that a field may be given.
    governed: BTreeMap<String, Vec<String>>,
    /// The fields that an item has to have.
    required: Vec<String>,
    /// For each status, what an item of it may be.
    standings: BTreeMap<String, Standing>,
    /// The kinds of area.
    areas: Vec<String>,
    /// For each kind, the kinds that its parent may have: in this vault, and in the release alone.
    parents: BTreeMap<String, Vec<String>>,
    shipped_parents: BTreeMap<String, Vec<String>>,
    /// The commitments by which an item needs its parent.
    committed: Vec<String>,
    /// The statuses of a finished item, and what the answer says of one that links no result.
    done: Vec<String>,
    no_result: BTreeMap<String, String>,
}

/// The lifecycles, commitments and horizons that go with a status.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Standing {
    lifecycle: Vec<String>,
    commitment: Vec<String>,
    horizon: Vec<String>,
}

/// The name that a receipt has for an operation.
pub fn operation(operation: &str) -> &str {
    if operation == "append" { "add" } else { operation }
}

fn value<'a>(values: &'a [(String, J)], name: &str) -> Option<&'a J> {
    values.iter().find(|(field, _)| field == name).map(|(_, value)| value)
}

fn text<'a>(values: &'a [(String, J)], name: &str) -> Option<&'a str> {
    if let Some(J::Str(text)) = value(values, name) { Some(text) } else { None }
}

pub fn is_active(values: &[(String, J)]) -> bool {
    text(values, LIFECYCLE) == Some(ACTIVE)
}

/// Whether a named value is one of `allowed`.
fn is_one_of(allowed: &[String], value: Option<&str>) -> bool {
    value.is_some_and(|value| allowed.iter().any(|allowed| allowed == value))
}

impl Rules {
    /// Give a new item what it left out.
    pub fn complete(&self, values: &mut Values) {
        for (name, default) in &self.defaults {
            if value(values, name).is_none() {
                values.push((name.clone(), J::str(default)));
            }
        }
    }

    /// Check an item as Python does before it stores it, and spell the references of `values` as they are stored.
    /// `before` is what an edit found.
    pub fn check(
        &self, store: &Connection, target: &Target, key: &str, before: Option<&Values>, values: &mut Values,
    ) -> Result<(), Refusal> {
        for (_, value) in values.iter_mut().filter(|(name, _)| name == PARENT || name == AREA) {
            let J::Str(reference) = value else { return Err(back(ArgsUnported)) };
            if let Some(rest) = reference.strip_prefix(self.prefixes[1].as_str()) {
                *reference = format!("{}{rest}", self.prefixes[0]);
            }
        }
        // A reference in the key of a row is hashed by its own rule.
        require(!target.found.natural_key.iter().any(|name| name == PARENT || name == AREA), CollectionShape)?;
        let is_area = |values: &Values| is_one_of(&self.areas, text(values, KIND));
        require(!is_area(values) && !before.is_some_and(is_area), ArgsUnported)?;
        require(text(values, TITLE).is_some_and(|title| (1..=MAX_TITLE_BYTES).contains(&title.len())), ArgsUnported)?;

        let is_kept = |name: &str| before.is_some_and(|before| value(before, name) == value(values, name));
        require(self.required.iter().all(|name| value(values, name).is_some()), ArgsUnported)?;
        for (name, allowed) in &self.governed {
            // An item keeps a value that the registry has given up.
            require(value(values, name).is_none() || is_kept(name) || is_one_of(allowed, text(values, name)), ArgsUnported)?;
        }
        require(LINKING.iter().all(|name| value(values, name).is_none() || is_kept(name)), ArgsUnported)?;

        let standing = text(values, STATUS).and_then(|status| self.standings.get(status)).ok_or_else(|| back(ArgsUnported))?;
        let stands = is_one_of(&standing.lifecycle, text(values, LIFECYCLE))
            && is_one_of(&standing.commitment, text(values, COMMITMENT))
            && is_one_of(&standing.horizon, text(values, HORIZON));
        require(stands, ArgsUnported)?;

        let day = |name| match value(values, name) {
            None => Ok(None),
            Some(J::Str(text)) => iso_date(text).map(|day| Some(day.ordinal())).ok_or_else(|| back(ArgsUnported)),
            Some(_) => Err(back(ArgsUnported)),
        };
        let [start, end] = [day(WINDOW[0])?, day(WINDOW[1])?];
        require(start.zip(end).is_none_or(|(start, end)| start <= end), ArgsUnported)?;
        self.place(store, target, key, before, values)
    }

    /// `planning.validate_hierarchy`, over the item, those that name it and those that one of these names.
    fn place(
        &self, store: &Connection, target: &Target, key: &str, before: Option<&Values>, values: &Values,
    ) -> Result<(), Refusal> {
        let id = &target.found.id;
        let mut items = others(store, target)?;
        items.insert(key.to_owned(), values.clone());
        let mut judged = vec![key.to_owned()];
        for (other, item) in &items {
            if other != key && (self.named(id, item, PARENT)? == Some(key) || self.named(id, item, AREA)? == Some(key)) {
                judged.push(other.clone());
            }
        }
        let mut at = 0;
        while at < judged.len() {
            for name in [PARENT, AREA] {
                let named = self.named(id, &items[&judged[at]], name)?;
                if let Some(named) = named.filter(|named| items.contains_key(*named) && !judged.iter().any(|key| key == named)) {
                    judged.push(named.to_owned());
                }
            }
            at += 1;
        }

        let written = &items[key];
        // A new kind must still be one that each child may have above it.
        if let Some(before) = before.filter(|before| value(before, KIND) != value(written, KIND)) {
            for (_, child) in items.iter().filter(|(other, _)| *other != key) {
                if self.named(id, child, PARENT)? == Some(key) {
                    let rule = text(child, KIND).and_then(|kind| self.parents.get(kind));
                    let is_broken = |rule: &Vec<String>| {
                        !is_one_of(rule, text(written, KIND)) && is_one_of(rule, text(before, KIND))
                    };
                    require(!rule.is_some_and(is_broken), ArgsUnported)?;
                }
            }
        }
        for name in &judged {
            let item = &items[name];
            let kind = text(item, KIND).ok_or_else(|| back(CollectionShape))?;
            let (parent, area) = (self.named(id, item, PARENT)?, self.named(id, item, AREA)?);
            if is_one_of(&self.areas, Some(kind)) {
                require(parent.is_none() && area.is_none(), ArgsUnported)?;
                continue;
            }
            // An active item points at active ones.
            let above = |key: &str| items.get(key).filter(|above| !is_active(item) || is_active(above));
            let is_area = |above: &Values| is_one_of(&self.areas, text(above, KIND));
            require(area.is_none_or(|area| above(area).is_some_and(is_area)), ArgsUnported)?;
            // The vault's own rule binds the change that could break it. Each other item keeps the release's rule.
            let rule = if name == key && self.tightens(id, before, item)? {
                Some(self.parents.get(kind).ok_or_else(|| back(ArgsUnported))?)
            } else {
                self.shipped_parents.get(kind)
            };
            let Some(parent) = parent else {
                let needs_parent = is_active(item) && self.is_committed(item) && rule.is_some_and(|rule| !rule.is_empty());
                require(!needs_parent, ArgsUnported)?;
                continue;
            };
            let parent = above(parent).filter(|above| rule.is_none_or(|rule| is_one_of(rule, text(above, KIND))));
            let theirs = self.named(id, parent.ok_or_else(|| back(ArgsUnported))?, AREA)?;
            require(area.zip(theirs).is_none_or(|(area, theirs)| area == theirs), ArgsUnported)?;
        }
        // No item lies above itself.
        for name in &judged {
            let mut above = Some(name.as_str());
            for _ in 0..judged.len() {
                let item = above.and_then(|name| items.get(name));
                above = item.map_or(Ok(None), |item| self.named(id, item, PARENT))?;
            }
            require(above.is_none(), ArgsUnported)?;
        }
        Ok(())
    }

    fn is_committed(&self, values: &[(String, J)]) -> bool {
        is_one_of(&self.committed, text(values, COMMITMENT))
    }

    /// Whether a write can bring an item under a rule for its parent that it was not under before (`planning._tightens`).
    fn tightens(&self, id: &str, before: Option<&Values>, item: &Values) -> Result<bool, Refusal> {
        let Some(before) = before else { return Ok(true) };
        Ok(value(before, KIND) != value(item, KIND)
            || self.named(id, before, PARENT)? != self.named(id, item, PARENT)?
            || (self.is_committed(item) && !self.is_committed(before))
            || (is_active(item) && !is_active(before)))
    }

    /// The key of the item that a field names, empty for an item of another plan. Python reads the other spellings of a
    /// reference.
    fn named<'a>(&self, id: &str, values: &'a [(String, J)], name: &str) -> Result<Option<&'a str>, Refusal> {
        let reference = match value(values, name) {
            None | Some(J::Null) => return Ok(None),
            Some(J::Str(reference)) => reference,
            Some(_) => return Err(back(CollectionShape)),
        };
        let rest = self.prefixes.iter().find_map(|prefix| reference.strip_prefix(prefix.as_str()));
        let (plan, key) = rest.and_then(|rest| rest.split_once('/')).ok_or_else(|| back(ArgsUnported))?;
        require(canonical_uuid(plan) && canonical_uuid(key), ArgsUnported)?;
        Ok(Some(if plan == id { key } else { "" }))
    }

    /// What Python says of an item that this save finishes without a result (`planning.completion_advisory`).
    pub fn advice(&self, target: &Target, before: &Values, values: &Values) -> Values {
        let is_done = |values: &Values| is_one_of(&self.done, text(values, STATUS));
        let has_result = match value(values, RESULTS) {
            None | Some(J::Null) => false,
            Some(J::Str(text)) => !text.is_empty(),
            Some(J::Arr(items)) => !items.is_empty(),
            Some(_) => true,
        };
        let asks_for_one = target.found.fields.iter().any(|(name, _)| name == RESULTS);
        if !asks_for_one || has_result || !is_done(values) || is_done(before) {
            return Vec::new();
        }
        self.no_result.iter().map(|(name, advice)| (name.clone(), J::str(advice))).collect()
    }
}

/// The place of each item in its hierarchy, by key.
fn others(store: &Connection, target: &Target) -> Result<HashMap<String, Values>, Refusal> {
    let stored = &target.found.stored;
    let mut rows = store.prepare(&format!(
        "SELECT i.item_key,{},{} FROM {} WHERE i.collection_id=?", stored.current(), stored.columns(&PLACE), stored.join()
    ))?;
    let (mut rows, mut found, memo) = (rows.query([&target.found.id])?, HashMap::new(), Memo::default());
    while let Some(row) = rows.next()? {
        require(row.get(1)? && found.len() < MAX_ROWS, CollectionShape)?;
        let cells = stored.cells(row, 2, &PLACE, MAX_FIELD_BYTES).map_err(|_| back(CollectionShape))?;
        let mut item = Vec::with_capacity(PLACE.len());
        for (at, name) in PLACE.into_iter().enumerate() {
            let value = cells.value(store, &memo, row, at, name).map_err(|_| back(CollectionShape))?;
            item.push((name.to_owned(), value));
        }
        found.insert(row.get(0)?, item);
    }
    Ok(found)
}
