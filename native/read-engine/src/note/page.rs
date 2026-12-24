//! A compiled note as Python's contract reads it: its page, its units and what the registries make of both.
//!
//! The engine takes only a page on which Python's check reports nothing. A page with any finding, also one that it had
//! before, gives the call back: its answer repeats the finding in Python's own words.

use std::collections::{BTreeMap, BTreeSet};

use rusqlite::{Connection, OptionalExtension};

use super::rules::{Class, NoteType, Rules};
use super::{back, require};
use crate::derive::inputs::Inputs;
use crate::derive::interpret::recognised;
use crate::derive::page::{Page, MEMORY, STORED_MEMORY};
use crate::derive::text::{lines, Fence};
use crate::derive::unicode::{casefold, nfkc, strip};
use crate::derive::units::{self, Form, Unit};
use crate::derive::value::V;
use crate::derive::{carriers, graph, parse};
use crate::protocol::Reason::PageUnported;
use crate::save::plan::Base;
use crate::save::Refusal;

/// `access.TIER_READ_WRITE`.
const READ_WRITE: &str = "read-write";
/// `NoteIdentity.status` of a page whose id a reference can hold.
const VALID: &str = "valid";

/// A page's bytes in the store, with what the commit checks them against.
pub struct Stored {
    pub text: String,
    pub base: Base,
}

pub fn stored(store: &Connection, path: &str) -> Result<Option<Stored>, Refusal> {
    let mut row = store.prepare("SELECT body, revision, sha256 FROM store_pages WHERE path = ?")?;
    let row = row.query_row([path], |row| Ok((row.get::<_, Vec<u8>>(0)?, row.get(1)?, row.get(2)?)));
    let Some((body, revision, sha256)) = row.optional()? else { return Ok(None) };
    let text = String::from_utf8(body).map_err(|_| back(PageUnported))?;
    Ok(Some(Stored { text, base: Base { revision, sha256 } }))
}

/// What `read` makes of the page with this text.
pub fn with<T>(
    store: &Connection,
    path: &str,
    text: String,
    inputs: &Inputs,
    read: impl FnOnce(&Page) -> Result<T, Refusal>,
) -> Result<T, Refusal> {
    let place = inputs.place(store, path)?;
    let reading = parse::read(text, inputs.grammar(place))?;
    read(&Page::new(path, place, &reading, inputs)?)
}

/// The header field that names the pages that a note draws from.
pub const SOURCES: &str = "sources";

/// Whether the page's own text relates it or one of its units to another page.
pub fn relates(page: &Page) -> bool {
    relates_in_header(page, |_| true) || relates_in_prose(page)
}

fn relates_in_header(page: &Page, counts: impl Fn(&str) -> bool) -> bool {
    let mut fields = page.inputs.relations.fields.iter().map(|(field, ..)| field);
    fields.any(|field| counts(field) && page.field(field).is_some_and(V::truthy))
}

fn relates_in_prose(page: &Page) -> bool {
    page.reading.semantics.as_ref().map(|semantics| &semantics.units).is_none_or(|units| {
        !units.notes.is_empty()
            || units.canonical_section_present
            || units.headings.iter().any(|heading| !heading.relations.is_empty())
    })
}

/// What the page's relations name, but for its citations.
pub fn related(page: &Page) -> Result<Vec<String>, Refusal> {
    let units = &page.reading.semantics.as_ref().ok_or_else(|| back(PageUnported))?.units;
    let fields = page.inputs.relations.fields.iter().filter(|(field, ..)| field != SOURCES);
    let in_header = fields.filter_map(|(field, ..)| page.field(field)).flat_map(graph::field_links);
    let on_lines = units.headings.iter().flat_map(|heading| &heading.relations).map(|relation| &relation.target);
    let in_prose = on_lines.chain(units.notes.iter().map(|note| &note.target)).cloned();
    Ok(in_header.map(|link| link.target).chain(in_prose).collect())
}

/// What a relation between two pages takes from one of them.
pub struct Side {
    pub path: String,
    pub id: String,
    pub note_type: String,
    pub role: String,
    pub projects: BTreeSet<String>,
    /// Whether a typed relation can connect the page and another one (`eligible_governed`).
    pub is_eligible: bool,
    /// Whether a plain link to the page connects the page that links.
    pub is_connectable: bool,
    units: Vec<Named>,
}

/// A unit with a name of its own.
pub struct Named {
    pub anchor: String,
    pub kind: String,
    pub fingerprint: String,
}

impl Side {
    /// Refuses a page that no typed relation connects.
    pub fn of(page: &Page, rules: &Rules) -> Result<Side, Refusal> {
        let side = Side::other(page, rules)?;
        require(side.is_eligible, PageUnported)?;
        Ok(side)
    }

    /// The page at the other end of a relation: also one that the note replaced, or that somebody else wrote.
    pub fn other(page: &Page, rules: &Rules) -> Result<Side, Refusal> {
        let (note_type, meaning) = note_type(page, rules)?;
        require(meaning.qualifies || meaning.is_raw, PageUnported)?;
        let id = page.identity.id.clone().filter(|_| page.identity.status == VALID);
        let semantics = page.reading.semantics.as_ref().ok_or_else(|| back(PageUnported))?;
        let mut units = Vec::new();
        for unit in recognised(&semantics.units, &page.inputs.headings) {
            if let (Some(anchor), Some(kind)) = (&unit.anchor, kind(unit, page.inputs, rules)) {
                let (anchor, kind) = (anchor.clone(), kind.to_owned());
                units.push(Named { anchor, kind, fingerprint: fingerprint(unit)?.to_owned() });
            }
        }
        Ok(Side {
            path: page.path.to_owned(),
            id: id.ok_or_else(|| back(PageUnported))?,
            note_type,
            role: meaning.role.clone().ok_or_else(|| back(PageUnported))?,
            projects: page.projects()?,
            is_eligible: page.place.placed && meaning.qualifies && is_current(page, rules)?,
            is_connectable: is_connectable(page, rules)?,
            units,
        })
    }

    /// The one unit with this name.
    pub fn unit(&self, anchor: &str) -> Result<&Named, Refusal> {
        let mut named = self.units.iter().filter(|unit| unit.anchor == anchor);
        named.next().filter(|_| named.next().is_none()).ok_or_else(|| back(PageUnported))
    }

    /// The reference of the page, or of one of its units, as an answer names it.
    pub fn reference(&self, anchor: Option<&str>) -> String {
        reference(MEMORY, &self.id, anchor)
    }

    /// The same as rows store it.
    pub fn stored_ref(&self) -> String {
        reference(STORED_MEMORY, &self.id, None)
    }
}

pub fn reference(scheme: &str, id: &str, anchor: Option<&str>) -> String {
    let anchor = anchor.map(|anchor| format!("#{anchor}")).unwrap_or_default();
    format!("{scheme}{id}{anchor}")
}

pub fn note_type<'r>(page: &Page, rules: &'r Rules) -> Result<(String, &'r NoteType), Refusal> {
    let written = page.text_field("type")?.ok_or_else(|| back(PageUnported))?;
    // An answer names the type as the page spells it.
    let found = rules.note_type(&written).filter(|_| casefold(strip(&written)) == written);
    Ok((written, found.ok_or_else(|| back(PageUnported))?))
}

/// Whether the page's status and tags leave it among the vault's current knowledge.
fn is_current(page: &Page, rules: &Rules) -> Result<bool, Refusal> {
    let status = match page.field("status") {
        None | Some(V::Null) => None,
        Some(V::Str(status)) => Some(status.as_str()),
        Some(_) => return Err(back(PageUnported)),
    };
    let class = rules.class(status).ok_or_else(|| back(PageUnported))?;
    Ok(class == Class::Live && !graph::is_broad(page)?)
}

/// Whether a plain link to the page connects the page that links (`connectable_target`).
pub fn is_connectable(page: &Page, rules: &Rules) -> Result<bool, Refusal> {
    // A link to a method connects by rules of its own.
    require(page.skill.is_none() && page.place.admitted, PageUnported)?;
    let meaning = page.text_field("type")?.map(|written| rules.note_type(&written).ok_or_else(|| back(PageUnported)));
    let is_connectable = meaning.transpose()?.is_some_and(|meaning| meaning.is_connectable);
    Ok(is_connectable && page.place.linkable && is_current(page, rules)?)
}

/// The type and the id of a page that a note may cite (`source_closure._resolve_one`).
pub fn cited(page: &Page, rules: &Rules) -> Result<(String, String), Refusal> {
    let (written, meaning) = note_type(page, rules)?;
    let id = page.identity.id.clone().filter(|_| page.identity.status == VALID && page.reading.is_strict);
    require(meaning.is_raw && !meaning.qualifies && page.place.admitted && is_current(page, rules)?, PageUnported)?;
    Ok((written, id.ok_or_else(|| back(PageUnported))?))
}

/// The kind that a unit has, or None for a heading that names none that a new unit could have.
pub fn kind<'r>(unit: &Unit, inputs: &'r Inputs, rules: &'r Rules) -> Option<&'r str> {
    match unit.form {
        Form::Compact => Some(&inputs.compact_kind),
        Form::Rich => rules.kinds.get(&unit.kind).map(String::as_str),
    }
}

/// What tells whether a unit changed: of its own words for a named one, and of its place among equals for another. The
/// last fingerprint counts every equal unit before this one, and `check` refuses a page where Python counts fewer.
pub fn fingerprint(unit: &Unit) -> Result<&str, Refusal> {
    let fingerprints = &unit.identity.fingerprints;
    let own = if unit.anchor.is_some() { fingerprints.first() } else { fingerprints.last() };
    own.map(String::as_str).ok_or_else(|| back(PageUnported))
}

/// Refuses a page that Python would not let this save write, or that its contract finds a fault in. Its header may cite
/// pages, which `relations::cites` reads.
pub fn check(page: &Page, rules: &Rules) -> Result<(), Refusal> {
    let place = page.place;
    let is_note = place.tier == READ_WRITE && place.lane.is_none() && !place.structured && page.skill.is_none();
    require(is_note && place.routed && !relates_in_prose(page), PageUnported)?;
    require(!relates_in_header(page, |field| field != SOURCES), PageUnported)?;
    let (_, meaning) = note_type(page, rules)?;
    require(meaning.is_compiled && meaning.takes_units, PageUnported)?;
    let reading = page.reading;
    require(reading.is_valid && reading.is_strict && !carriers::may_carry(&reading.stored), PageUnported)?;
    require(!rules.foreign_fields.iter().any(|field| reading.fields.has(field)), PageUnported)?;
    let found = &reading.semantics.as_ref().ok_or_else(|| back(PageUnported))?.units;
    // A heading of a unit with nothing under it is a fault, and it hides the headings below.
    let is_empty = |heading: &units::Heading| {
        !heading.substantive_body && heading.level > 1 && page.inputs.headings.opens_unit(&heading.title)
    };
    require(!found.headings.iter().any(is_empty), PageUnported)?;
    let mut fence = Fence::default();
    let body = lines(&reading.body);
    let is_sound = body.iter().all(|line| fence.covers(line.body) || reads_whole(line.text(), page.inputs));
    require(is_sound, PageUnported)?;
    let mut anchors = BTreeSet::new();
    let mut twins: BTreeMap<&str, usize> = BTreeMap::new();
    for unit in recognised(found, &page.inputs.headings) {
        if unit.anchor.is_none() {
            // Python numbers a unit without a name among the known ones without a name (`semantic_units._bind_identities`).
            let number = twins.entry(&unit.identity.signature).or_default();
            *number += 1;
            require(unit.identity.fingerprints.len() == *number, PageUnported)?;
        }
        let is_named_once = unit.anchor.as_ref().is_none_or(|anchor| anchors.insert(anchor));
        let is_known = kind(unit, page.inputs, rules).is_some()
            && unit.categories.iter().all(|(_, key)| rules.category(key).is_some());
        require(is_named_once && is_known && has_plain_rows(unit, page.inputs), PageUnported)?;
    }
    Ok(())
}

/// Whether Python takes the line for an observation or for no observation, and reports neither.
fn reads_whole(line: &str, inputs: &Inputs) -> bool {
    let Some((label, tail)) = units::compact_line(line) else { return true };
    let label = strip(label);
    if units::is_task_mark(label) || tail.chars().next().is_some_and(|c| !crate::derive::unicode::is_space(c)) {
        return true;
    }
    match units::categories(label, inputs.max_categories) {
        Some(_) => !units::suffixes(strip(tail)).0.is_empty(),
        None => !label.contains(',') && !label.starts_with(crate::derive::unicode::is_letter),
    }
}

/// Whether every row under the unit's heading has a value that Python accepts, of the few rows that it checks.
fn has_plain_rows(unit: &Unit, inputs: &Inputs) -> bool {
    let day = |key| unit.metadata.get(key).map(|raw| units::calendar_date(Some(raw)));
    let is_ordered = !matches!((day("as_of"), day("until")), (Some(Some(from)), Some(Some(until))) if from > until);
    let is_plain = |(key, value): &(String, String)| match key.as_str() {
        "category" => units::categories(value, inputs.max_categories).is_some(),
        "id" => units::is_anchor(value),
        "tags" => !unit.tags.is_empty(),
        "context" => unit.context.is_some(),
        "verdict" => inputs.verdicts.contains_key(&casefold(&nfkc(strip(value)))),
        "check_by" | "as_of" | "until" => units::calendar_date(Some(value)).is_some(),
        key => !units::GOVERNED_KEYS.contains(&key),
    };
    is_ordered && unit.metadata.0.iter().all(is_plain)
}
