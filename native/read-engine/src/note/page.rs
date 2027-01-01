//! A compiled note as Python's contract reads it: its page, its units and what the registries make of both.
//!
//! The engine takes only a page on which Python's check reports nothing. A page with any finding, also one that it had
//! before, gives the call back: its answer repeats the finding in Python's own words.

use std::collections::BTreeSet;
use std::fs;
use std::path::Path;

use rusqlite::{Connection, OptionalExtension, Row};

use super::entity::Kind;
use super::relations::MANIFEST;
use super::rules::{Class, Known, NoteType, Rules};
use super::{back, require};
use crate::derive::inputs::{Direction, Inputs, Place};
use crate::derive::interpret::{number, recognised};
use crate::derive::page::{Page, MEMORY, STORED_MEMORY};
use crate::derive::text::{lines, Fence};
use crate::derive::unicode::{casefold, nfkc, strip};
use crate::derive::units::{self, Form, Unit};
use crate::derive::value::V;
use crate::derive::{carriers, graph, parse};
use crate::edge::text::fields::claim;
use crate::links;
use crate::model::PageRef;
use crate::protocol::Reason::{NameUnresolved, PageUnported};
use crate::save::plan::Base;
use crate::save::Refusal;
use crate::units::vault_ref;

/// `access.TIER_READ_WRITE`.
pub const READ_WRITE: &str = "read-write";
/// `NoteIdentity.status` of a page whose id a reference can hold.
pub const VALID: &str = "valid";
/// What a page is of which no type says what it is.
const UNTYPED: NoteType = NoteType {
    role: None,
    is_compiled: false,
    takes_units: false,
    qualifies: false,
    is_connectable: false,
    is_raw: false,
    is_profile: false,
};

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
    let reading = read_text(text, place, inputs)?;
    read(&Page::new(path, place, &reading, inputs)?)
}

/// Reads the text of a page, in which the last print of each unit without a name is its own.
pub fn read_text(text: String, place: &Place, inputs: &Inputs) -> Result<parse::Reading, Refusal> {
    let mut reading = parse::read(text, inputs.grammar(place))?;
    if let Some(semantics) = &mut reading.semantics {
        number(&mut semantics.units, &inputs.headings);
    }
    Ok(reading)
}

/// Whether the page's own text relates it or one of its units to another page.
pub fn relates(page: &Page) -> bool {
    let mut fields = page.inputs.relations.fields.iter().map(|(field, ..)| field);
    fields.any(|field| page.field(field).is_some_and(V::truthy)) || relates_in_prose(page)
}

/// Whether a line of the page's prose, or a row under one of its units, relates it to another page.
fn relates_in_prose(page: &Page) -> bool {
    page.reading.semantics.as_ref().map(|semantics| &semantics.units).is_none_or(|units| {
        !units.notes.is_empty()
            || units.canonical_section_present
            || units.headings.iter().any(|heading| !heading.relations.is_empty())
    })
}

/// What a relation between two pages takes from one of them.
pub struct Side {
    pub path: String,
    /// Empty for a page that names none, which only a page at the other end of a relation may be.
    pub id: String,
    /// Empty for a page that names none.
    pub note_type: String,
    /// Empty for a page whose type has none.
    pub role: String,
    /// What the page is where a relation takes only some types of Entity.
    pub kind: Kind,
    pub projects: BTreeSet<String>,
    /// Whether a typed relation can connect the page and another one (`eligible_governed`).
    pub is_eligible: bool,
    /// Whether a plain link to the page connects the page that links. None where the engine cannot say.
    pub is_connectable: Option<bool>,
    /// What a page that is no longer current names as its successors.
    pub successors: Vec<String>,
    units: Vec<Named>,
    /// Whether `units` has every unit of the page that has a name.
    is_whole: bool,
}

/// A unit with a name of its own.
pub struct Named {
    pub anchor: String,
    pub kind: String,
    pub fingerprint: String,
}

impl Side {
    /// The page that the save changes. Refuses one whose type has no role.
    pub fn of(page: &Page, rules: &Rules) -> Result<Side, Refusal> {
        let side = Side::read(page, own_type(page, rules)?, rules)?;
        let has_role = !side.role.is_empty() || is_skill(page);
        require(side.has_id() && page.place.placed && page.reading.semantics.is_some() && has_role, PageUnported)?;
        Ok(side)
    }

    /// A page that a relation joins to the one that the save changes, whatever its type is. One that names no type, or a
    /// type that no registry holds, connects nothing (`eligible_governed`), and the answer tells the relation all the same.
    pub fn any(page: &Page, rules: &Rules) -> Result<Side, Refusal> {
        let written = page.text_field("type")?.unwrap_or_default();
        let meaning = rules.note_type(&written).unwrap_or(&UNTYPED);
        Side::read(page, (written, meaning), rules)
    }

    fn read(page: &Page, (note_type, meaning): (String, &NoteType), rules: &Rules) -> Result<Side, Refusal> {
        let id = page.identity.id.clone().filter(|_| page.identity.status == VALID);
        require(id.is_some() || !page.identity.present, PageUnported)?;
        let class = class(page, rules)?;
        let (mut units, mut is_whole) = (Vec::new(), page.reading.semantics.is_some());
        for unit in page.reading.semantics.iter().flat_map(|found| recognised(&found.units, &page.inputs.headings)) {
            let Some(anchor) = &unit.anchor else { continue };
            let Some(kind) = kind(unit, page.inputs, rules) else {
                is_whole = false;
                continue;
            };
            let (anchor, kind) = (anchor.clone(), kind.to_owned());
            units.push(Named { anchor, kind, fingerprint: fingerprint(unit)?.to_owned() });
        }
        let fields = page.inputs.relations.fields.iter().filter(|(_, relation, direction)| {
            let is_replacing = rules.replacement.relations.contains(relation);
            class == Class::Superseded && is_replacing && *direction == Direction::Reverse
        });
        let successors = fields.filter_map(|(field, ..)| page.field(field)).flat_map(targets).collect();
        Ok(Side {
            path: page.path.to_owned(),
            id: id.unwrap_or_default(),
            note_type,
            kind: Kind::of(page, meaning, rules),
            role: meaning.role.clone().unwrap_or_default(),
            projects: page.projects()?,
            is_eligible: page.place.placed && meaning.qualifies && is_current(page, rules)?,
            is_connectable: is_connectable(page, rules).ok(),
            successors,
            units,
            is_whole,
        })
    }

    /// The page that describes a collection. Python keeps it as a file, of which the store has rows and no text. None for
    /// a path where no such page is, and for one that the store has.
    pub fn manifest(store: &Connection, path: &str, rules: &Rules) -> Result<Option<Side>, Refusal> {
        let held = "SELECT page_type, pages.status, exomem_id FROM pages JOIN identities USING (path) \
                    WHERE path = ?1 AND in_vault = 1 AND identities.status = 'valid' \
                    AND NOT EXISTS (SELECT 1 FROM store_pages WHERE store_pages.path = ?1)";
        let row = |row: &Row| Ok((row.get(0)?, row.get(1)?, row.get(2)?));
        let held: Option<(Option<String>, Option<String>, Option<String>)> = store.query_row(held, [path], row).optional()?;
        let Some((Some(note_type), status, Some(id))) = held else { return Ok(None) };
        // Neither a typed relation nor a plain link to such a page connects a note.
        let is_manifest = |meaning: &NoteType| {
            meaning.role.as_deref() == Some(MANIFEST) && !meaning.qualifies && !meaning.is_connectable
        };
        if !rules.note_type(&note_type).is_some_and(is_manifest) {
            return Ok(None);
        }
        // The rows follow the file late, and Python reads the file.
        let page = PageRef::new(path).ok_or_else(|| back(PageUnported))?;
        let file = fs::read(Path::new(&rules.vault).join(path)).map_err(|_| back(NameUnresolved))?;
        require(claim(&page, &file)? == id && rules.class(status.as_deref()).is_some(), NameUnresolved)?;
        Ok(Some(Side {
            path: path.to_owned(),
            id,
            note_type,
            role: MANIFEST.to_owned(),
            kind: Kind::Note,
            projects: BTreeSet::new(),
            is_eligible: false,
            is_connectable: Some(false),
            successors: Vec::new(),
            units: Vec::new(),
            // Python looks for a unit that a relation names in the text.
            is_whole: false,
        }))
    }

    /// The one unit with this name.
    pub fn unit(&self, anchor: &str) -> Result<&Named, Refusal> {
        self.at(anchor)?.ok_or_else(|| back(PageUnported))
    }

    /// The unit to which a link with this fragment leads, or None for a fragment that names no unit
    /// (`SemanticUnitDocument.resolve_fragment`).
    pub fn at(&self, fragment: &str) -> Result<Option<&Named>, Refusal> {
        let mut named = self.units.iter().filter(|unit| unit.anchor == fragment);
        let (first, second) = (named.next(), named.next());
        // A fragment may also name a block, or a unit by its fingerprint.
        let is_plain = self.is_whole && !fragment.starts_with(['#', '^']) && !fragment.starts_with("unit-");
        require(second.is_none() && (first.is_some() || is_plain), PageUnported)?;
        Ok(first)
    }

    pub fn has_id(&self) -> bool {
        !self.id.is_empty()
    }

    /// Whether a new relation may join the page.
    pub fn is_joinable(&self, rules: &Rules) -> bool {
        self.has_id() && registered(&self.note_type, rules).is_some()
    }

    /// The reference of the page, or of one of its units, as an answer names it: by its path for a page without an id.
    pub fn reference(&self, anchor: Option<&str>) -> String {
        if self.has_id() { reference(MEMORY, &self.id, anchor) } else { reference("", &vault_ref(&self.path), anchor) }
    }

    /// That of the page as rows store it.
    pub fn stored_ref(&self) -> String {
        if self.has_id() { reference(STORED_MEMORY, &self.id, None) } else { links::stored(&vault_ref(&self.path)) }
    }
}

/// What a header field names: the text of each link in it, or the value itself
/// (`semantic_contract._frontmatter_targets`).
pub fn targets(value: &V) -> Vec<String> {
    match value {
        V::Str(text) => {
            let links = links_in(text);
            let plain = Some(strip(text)).filter(|text| links.is_empty() && !text.is_empty());
            links.into_iter().chain(plain).map(str::to_owned).collect()
        }
        V::Seq(items) => items.iter().flat_map(targets).collect(),
        V::Map(entries) => entries.iter().flat_map(|(_, value)| targets(value)).collect(),
        _ => Vec::new(),
    }
}

/// The text of each `[[...]]` on one line.
pub fn links_in(text: &str) -> Vec<&str> {
    let (mut found, mut rest) = (Vec::new(), text);
    while let Some(at) = rest.find("[[") {
        let inner = &rest[at + 2..];
        let end = inner.find([']', '\n']).filter(|end| *end > 0 && inner[*end..].starts_with("]]"));
        match end {
            Some(end) => {
                found.push(strip(&inner[..end]));
                rest = &inner[end + 2..];
            }
            None => rest = &rest[at + 1..],
        }
    }
    found
}

pub fn reference(scheme: &str, id: &str, anchor: Option<&str>) -> String {
    let anchor = anchor.map(|anchor| format!("#{anchor}")).unwrap_or_default();
    format!("{scheme}{id}{anchor}")
}

pub fn note_type<'r>(page: &Page, rules: &'r Rules) -> Result<(String, &'r NoteType), Refusal> {
    let written = page.text_field("type")?.ok_or_else(|| back(PageUnported))?;
    let found = registered(&written, rules).ok_or_else(|| back(PageUnported))?;
    Ok((written, found))
}

/// What a registry says of the type that a page names. An answer names the type as the page spells it.
pub fn registered<'r>(written: &str, rules: &'r Rules) -> Option<&'r NoteType> {
    rules.note_type(written).filter(|_| casefold(strip(written)) == written)
}

/// Whether the page is that of a skill, which names no type.
pub fn is_skill(page: &Page) -> bool {
    page.skill.is_some() && !page.field("type").is_some_and(V::truthy)
}

/// The type of a page that `check` or `check_edited` let through. That of a skill has none, and Python asks of it
/// nothing that it asks of a note.
pub fn own_type<'r>(page: &Page, rules: &'r Rules) -> Result<(String, &'r NoteType), Refusal> {
    if is_skill(page) { Ok((String::new(), &UNTYPED)) } else { note_type(page, rules) }
}

/// What the page's status lets it do.
fn class(page: &Page, rules: &Rules) -> Result<Class, Refusal> {
    let status = match page.field("status") {
        None | Some(V::Null) => None,
        Some(V::Str(status)) => Some(status.as_str()),
        Some(_) => return Err(back(PageUnported)),
    };
    rules.class(status).ok_or_else(|| back(PageUnported))
}

/// Whether the page's status and tags leave it among the vault's current knowledge.
fn is_current(page: &Page, rules: &Rules) -> Result<bool, Refusal> {
    Ok(class(page, rules)? == Class::Live && !graph::is_broad(page)?)
}

/// Whether Python asks for a relation of the note and keeps its reviews (`requires_semantic_unit`): not for the page
/// of an Entity or of a skill, and not for a note that is no longer among the current knowledge.
pub fn is_reviewed(page: &Page, rules: &Rules) -> Result<bool, Refusal> {
    Ok(own_type(page, rules)?.1.is_compiled && page.place.placed && is_current(page, rules)?)
}

/// Whether a plain link to the page connects the page that links (`connectable_target`).
pub fn is_connectable(page: &Page, rules: &Rules) -> Result<bool, Refusal> {
    require(page.place.admitted, PageUnported)?;
    // Python looks at the status only of a page whose type may connect, and a type that no registry holds never does.
    // The page of a skill connects whatever its type is, unless its status switches the skill off.
    let written = page.text_field("type")?;
    let is_connectable = written.and_then(|written| rules.note_type(&written)).is_some_and(|found| found.is_connectable);
    Ok((is_connectable || page.skill.is_some()) && page.place.linkable && is_current(page, rules)?)
}

/// The id of a page that a note may cite (`source_closure._resolve_one`).
pub fn cited(page: &Page, rules: &Rules) -> Result<String, Refusal> {
    let meaning = note_type(page, rules)?.1;
    let id = page.identity.id.clone().filter(|_| page.identity.status == VALID && page.reading.is_strict);
    require(meaning.is_raw && !meaning.qualifies && page.place.admitted && is_current(page, rules)?, PageUnported)?;
    id.ok_or_else(|| back(PageUnported))
}

/// The kind that a unit has, or None for a heading that names none that a new unit could have.
pub fn kind<'r>(unit: &Unit, inputs: &'r Inputs, rules: &'r Rules) -> Option<&'r str> {
    match unit.form {
        Form::Compact => Some(&inputs.compact_kind),
        Form::Rich => rules.kinds.get(&unit.kind).map(String::as_str),
    }
}

/// The category that each spelling of the unit names, the first one first. A heading that names none in a row, and whose
/// words no registry holds as one, has that of its kind (`semantic_units._selected_category`).
pub fn categories<'r>(unit: &'r Unit, inputs: &'r Inputs, rules: &'r Rules) -> Result<Vec<&'r str>, Refusal> {
    let is_of_its_kind = unit.form == Form::Rich && unit.metadata.get("category").is_none();
    let named = |(_, key): &'r (String, String)| match rules.category(key)? {
        (_, Known::Open) if is_of_its_kind => kind(unit, inputs, rules),
        (name, _) => Some(name),
    };
    unit.categories.iter().map(named).collect::<Option<_>>().ok_or_else(|| back(PageUnported))
}

/// What tells whether a unit changed: of its own words for a named one, and of its place among equals for another.
pub fn fingerprint(unit: &Unit) -> Result<&str, Refusal> {
    let fingerprints = &unit.identity.fingerprints;
    let own = if unit.anchor.is_some() { fingerprints.first() } else { fingerprints.last() };
    own.map(String::as_str).ok_or_else(|| back(PageUnported))
}

/// Refuses a page that Python would not let this save write, or that its contract finds a fault in. `stated::rows`
/// reads what the page relates to, and finds the faults there.
pub fn check(page: &Page, rules: &Rules) -> Result<(), Refusal> {
    let (_, meaning) = note_type(page, rules)?;
    // Only a folder of notes holds notes, and it holds nothing else.
    let is_note = page.skill.is_none() && page.place.routed == meaning.is_compiled && meaning.takes_units;
    require(is_note, PageUnported)?;
    checked(page, rules)
}

/// `check` of a page of which a save edits the text, which may also be that of a skill.
pub fn check_edited(page: &Page, rules: &Rules) -> Result<(), Refusal> {
    if !is_skill(page) {
        return check(page, rules);
    }
    require(!page.place.routed, PageUnported)?;
    checked(page, rules)
}

fn checked(page: &Page, rules: &Rules) -> Result<(), Refusal> {
    let place = page.place;
    require(place.tier == READ_WRITE && place.lane.is_none() && !place.structured, PageUnported)?;
    sound(page, rules)
}

/// The same of a captured page, for the one save that changes a field of its header and nothing else
/// (`classify`). Any other save of such a page is refused by `check`.
pub fn check_captured(page: &Page, rules: &Rules) -> Result<(), Refusal> {
    let place = page.place;
    let is_capture = place.tier != READ_WRITE && !place.structured && page.skill.is_none();
    let (_, meaning) = note_type(page, rules)?;
    // Python asks a compiled page and a profile for more than its units, wherever it stands.
    require(is_capture && !place.routed && !meaning.is_compiled && !meaning.is_profile, PageUnported)?;
    sound(page, rules)
}

/// Refuses a page whose text Python's contract finds a fault in.
fn sound(page: &Page, rules: &Rules) -> Result<(), Refusal> {
    // A page that another one replaced is history, which Python refuses to change (`edit.load_editable`).
    require(class(page, rules)? != Class::Superseded, PageUnported)?;
    let reading = page.reading;
    require(reading.is_valid && reading.is_strict && !carriers::may_carry(&reading.stored), PageUnported)?;
    require(!rules.foreign_fields.iter().any(|field| reading.fields.has(field)), PageUnported)?;
    let found = &reading.semantics.as_ref().ok_or_else(|| back(PageUnported))?.units;
    // A heading of a unit with nothing under it is a fault, and it hides the headings below.
    let is_empty = |heading: &units::Heading| {
        !heading.substantive_body && heading.level > 1 && page.inputs.headings.opens_unit(&heading.title)
    };
    require(!found.headings.iter().any(is_empty), PageUnported)?;
    require(sound_lines(page), PageUnported)?;
    let mut names = BTreeSet::new();
    for unit in recognised(found, &page.inputs.headings) {
        // A unit with an id may also name its blocks, and one of these names may be the id.
        let own: BTreeSet<&String> = unit.anchor.iter().chain(&unit.block_names).collect();
        let is_named_once = own.into_iter().all(|name| names.insert(name));
        let is_known = kind(unit, page.inputs, rules).is_some()
            && unit.categories.iter().all(|(_, key)| rules.category(key).is_some());
        require(is_named_once && is_known && has_plain_rows(unit, page.inputs), PageUnported)?;
    }
    Ok(())
}

/// Whether Python reports no line of the page as an observation that it cannot read.
pub(crate) fn sound_lines(page: &Page) -> bool {
    let mut fence = Fence::default();
    lines(&page.reading.body).iter().all(|line| fence.covers(line.body) || reads_whole(line.text(), page.inputs))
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
