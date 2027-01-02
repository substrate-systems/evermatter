//! What the text of a page relates it to: the fields of its header, the relation lines of its prose and the rows of its
//! units (`semantic_contract._derive_relation_facts`). And what an answer says of each such relation of a note, its own
//! and those of other pages to it (`qualify_relation`, `qualify_connectivity`).

use std::collections::{BTreeSet, HashMap, HashSet};

use rusqlite::Connection;

use super::entity::joins;
use super::names::referred;
use super::page::{kind, links_in, reference, stored, targets, with, Named, Side};
use super::relations::{told, Direction, Fact, Others, Reached, Said, CORE, FILE, INELIGIBLE, MANIFEST};
use super::rules::Rules;
use super::terminal::name;
use super::{back, is_shared, require};
use crate::derive::edges::{normalized, FRONTMATTER, MARKDOWN_RELATION, SEMANTIC_RELATION};
use crate::derive::inputs::{self, Headings, Inputs, Meaning};
use crate::derive::interpret::recognised;
use crate::derive::page::{Page, STORED_MEMORY};
use crate::derive::pyjson::{dumps, SORTED, UNICODE_COMPACT_SORTED};
use crate::derive::resolve::{name_key, Found, Names};
use crate::derive::unicode::strip;
use crate::derive::units::{Form, Heading, Units};
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported};
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// Why a relation connects no note, whatever it says.
const UNRESOLVED: &str = "unresolved_target";
const AMBIGUOUS: &str = "ambiguous_target";
const SELF: &str = "self_target";

/// What an id in the header of a page is to Python.
const ID_KIND: &str = "exomem_id";
/// The statuses of a relation in use: a shipped one, one that the vault adds, and either by another name.
const IN_USE: [&str; 3] = [CORE, "extension", "alias"];
/// The registry that all pages of a vault read beside the shipped one (`instances.PUBLIC_INSTANCE`).
const PUBLIC: &str = "public";
/// The status of a relation at a place where its registry does not allow it.
const OUTSIDE: &str = "scope_violation";

/// One relation that the text of a page states.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Row {
    origin: &'static str,
    /// The relation and its target, as the page writes them.
    label: String,
    target: String,
    /// The line of the body, from 1.
    pub line: Option<usize>,
    /// The field of the header, or the unit with a name of its own, that states it.
    anchor: Option<String>,
    /// The same as a reference to it ends, for each unit.
    unit: Option<String>,
    /// What states it: the page or a kind of unit.
    kind: String,
    /// Whether the page is the target, and the page that it names the source.
    is_reverse: bool,
    /// Its number among equal ones on the page.
    occurrence: i64,
}

impl Row {
    /// The same relation, whatever its line.
    pub fn unplaced(&self) -> Row {
        Row { line: None, ..self.clone() }
    }

    /// Whether the text states it, and not the header.
    pub fn is_compared(&self) -> bool {
        self.origin != FRONTMATTER
    }

    /// Whether a line of a section for relations states it.
    pub fn is_listed(&self) -> bool {
        self.origin == MARKDOWN_RELATION
    }

    /// Whether this field of the header states it.
    pub fn is_field(&self, name: &str) -> bool {
        self.origin == FRONTMATTER && self.anchor.as_deref() == Some(name)
    }

    /// Whether a unit of the page states it, and not the page itself.
    pub fn is_of_unit(&self) -> bool {
        self.unit.is_some()
    }

    /// Whether it leaves the page or a unit with a name of its own: what else states it is another after an edit.
    pub fn has_lasting_ends(&self) -> bool {
        self.kind == FILE || self.anchor.is_some()
    }

    /// What its author wrote (`relation_census.fact_operand`).
    fn words(&self) -> [Option<&str>; 4] {
        [Some(&self.label), Some(&self.target), self.anchor.as_deref(), Some(&self.kind)]
    }

    /// The relation that the registries make of it. A word that none of them knows, a retired relation and one that Python
    /// alone judges give the call back.
    pub fn meaning<'i>(&self, inputs: &'i Inputs, rules: &'i Rules) -> Result<&'i Meaning, Refusal> {
        let label = normalized(&self.label);
        let own = rules.own_relations.get(&label);
        let second = (self.origin == MARKDOWN_RELATION).then_some(SEMANTIC_RELATION);
        let mut meanings = [Some(self.origin), second].into_iter().flatten();
        let meaning = meanings.find_map(|origin| {
            let meaning = own.map_or_else(|| inputs.relations.meaning(&label, origin), |own| own.get(origin));
            meaning.filter(|meaning| meaning.status != OUTSIDE)
        });
        let meaning = meaning.ok_or_else(|| back(PageUnported))?;
        let is_active = IN_USE.contains(&&*meaning.status) && meaning.replacement.is_none() && meaning.findings.is_empty();
        require(is_active, PageUnported)?;
        Ok(meaning)
    }

    /// The instance of the registry that Python counts to what tells a relation apart. The shipped registry has none.
    fn instance(&self, inputs: &Inputs, rules: &Rules) -> Option<&'static str> {
        let label = normalized(&self.label);
        let is_shipped = inputs.relations.meaning(&label, SEMANTIC_RELATION).is_some();
        (!is_shipped || rules.own_relations.contains_key(&label)).then_some(PUBLIC)
    }

    /// What tells the relation from every other one that a text states.
    fn identity(&self, by: &Side, inputs: &Inputs, rules: &Rules) -> String {
        let text = |value: Option<&str>| value.map_or(J::Null, J::str);
        let unit = self.unit.as_ref().map(|name| reference(STORED_MEMORY, &by.id, Some(name)));
        let mut bound = vec![
            ("authored_identity_kind", J::str(ID_KIND)),
            ("authored_identity", J::str(&by.id)),
            ("origin", J::str(self.origin)),
            ("relation", J::Str(normalized(&self.label))),
            ("raw_target", J::str(&self.target)),
            ("authored_anchor", text(self.anchor.as_deref())),
            ("authored_element_identity", text(unit.as_deref().or(self.anchor.as_deref()))),
            ("source_kind", J::str(&self.kind)),
            ("reverse", J::Bool(self.is_reverse)),
            ("occurrence", J::Int(self.occurrence)),
        ];
        bound.extend(self.instance(inputs, rules).map(|instance| ("registry_instance", J::str(instance))));
        hex_digest(dumps(&J::obj(bound), UNICODE_COMPACT_SORTED).as_bytes())
    }
}

fn row(origin: &'static str, label: &str, target: &str) -> Row {
    Row {
        origin,
        label: label.to_owned(),
        target: target.to_owned(),
        line: None,
        anchor: None,
        unit: None,
        kind: FILE.to_owned(),
        is_reverse: false,
        occurrence: 0,
    }
}

/// Every relation that the text of the page states, and whether Python finds no fault in how it states them.
pub fn rows(page: &Page, rules: &Rules) -> Result<(Vec<Row>, bool), Refusal> {
    let found = &page.reading.semantics.as_ref().ok_or_else(|| back(PageUnported))?.units;
    let (mut rows, is_sound) = in_prose(found, &page.inputs.headings, page.inputs, rules)?;
    for (field, relation, direction) in &page.inputs.relations.fields {
        for target in page.field(field).map(targets).unwrap_or_default() {
            let is_reverse = *direction == inputs::Direction::Reverse;
            rows.push(Row { anchor: Some(field.clone()), is_reverse, ..row(FRONTMATTER, relation, &target) });
        }
    }
    let mut seen = HashMap::new();
    for row in &mut rows {
        let place = (row.origin, normalized(&row.label), row.target.clone(), row.anchor.clone(), row.unit.clone());
        let count = seen.entry(place).or_insert(0);
        *count += 1;
        row.occurrence = *count;
    }
    Ok((rows, is_sound))
}

/// The same of the lines of a text alone, in which these headings open a unit. Its relations have no number yet.
pub fn in_prose(
    found: &Units,
    headings: &Headings,
    inputs: &Inputs,
    rules: &Rules,
) -> Result<(Vec<Row>, bool), Refusal> {
    let (relations, mut is_sound, mut rows) = (&inputs.relations, true, Vec::new());
    for note in &found.notes {
        let Some(label) = note.raw_kind.as_ref().filter(|raw| !note.canonical || **raw == note.kind) else {
            is_sound = false;
            continue;
        };
        let own = rules.own_relations.get(&note.kind);
        require(own.is_none_or(|meanings| !meanings.is_empty()), PageUnported)?;
        // Of the lines outside a section for relations, only one with a known word or a colon states any.
        if !note.canonical && !note.has_colon && own.is_none() && !relations.labels.contains(&note.kind) {
            continue;
        }
        if note.target.is_empty() {
            is_sound &= !note.canonical;
            continue;
        }
        let origin = if note.canonical { MARKDOWN_RELATION } else { SEMANTIC_RELATION };
        let target = links_in(&note.raw).last().map_or(note.target.as_str(), |link| *link);
        rows.push(Row { line: Some(note.line), ..row(origin, label, target) });
    }
    // A unit keeps only the entries of its row that say all of a relation; its heading has them as written.
    let is_whole = |heading: &&Heading| heading.relations.iter().all(|row| row.has_colon && !row.target.is_empty());
    let whole: HashSet<usize> = found.headings.iter().filter(is_whole).map(|heading| heading.span.line).collect();
    for unit in recognised(found, headings) {
        is_sound &= unit.form == Form::Compact || whole.contains(&unit.span.line);
        if unit.relations.is_empty() {
            continue;
        }
        let kind = kind(unit, inputs, rules).ok_or_else(|| back(PageUnported))?;
        for entry in &unit.relations {
            let label = if entry.raw_kind.is_empty() { &entry.kind } else { &entry.raw_kind };
            rows.push(Row {
                line: Some(entry.line),
                anchor: unit.anchor.clone(),
                unit: Some(name(unit)?),
                kind: kind.to_owned(),
                ..row(SEMANTIC_RELATION, label, &entry.target)
            });
        }
    }
    Ok((rows, is_sound))
}

/// The words for a target, apart.
struct Words<'r> {
    page: &'r str,
    fragment: Option<&'r str>,
    alias: Option<&'r str>,
}

impl Words<'_> {
    fn of(target: &str) -> Words<'_> {
        let parts = |text, mark| match str::split_once(text, mark) {
            Some((first, second)) => (strip(first), Some(second)),
            None => (text, None),
        };
        let bare = strip(target);
        let bare = bare.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).map_or(bare, strip);
        let (address, alias) = parts(bare, '|');
        let (page, fragment) = parts(address, '#');
        Words { page, fragment, alias: alias.map(strip).filter(|alias| !alias.is_empty()) }
    }
}

/// Where a target leads.
enum Leads {
    To(String),
    Astray(&'static str, &'static str),
}

fn leads(words: &Words, by: &str, names: &Names, inputs: &Inputs) -> Result<Leads, Refusal> {
    if words.page.is_empty() && words.fragment.is_some_and(|name| !strip(name).is_empty()) {
        return Ok(Leads::To(by.to_owned()));
    }
    Ok(match names.find(words.page, &inputs.layout)? {
        Found::Pages(_, mut paths) if paths.len() == 1 => Leads::To(paths.remove(0)),
        Found::Pages(..) => Leads::Astray("ambiguous", AMBIGUOUS),
        Found::Nothing(_) => Leads::Astray("unresolved", UNRESOLVED),
    })
}

/// Where a link of a call leads: to a page, or to the unit with this name there. Python finds no page by its short id
/// here and refuses the call.
pub fn end(
    store: &Connection,
    written: &str,
    by: &str,
    names: &Names,
    inputs: &Inputs,
) -> Result<(String, Option<String>), Refusal> {
    let words = Words::of(written);
    let is_name = |name: &str| !name.is_empty() && strip(name) == name && !name.starts_with(['#', '^']);
    require(words.fragment.is_none_or(is_name), ArgsUnported)?;
    let path = match referred(store, words.page)? {
        Some((path, _)) => path,
        None => match leads(&words, by, names, inputs)? {
            Leads::To(path) => path,
            Leads::Astray(..) => return Err(back(NameUnresolved)),
        },
    };
    Ok((path, words.fragment.map(str::to_owned)))
}

/// What an answer says of the relations of a note that its own text states, and that the text of the pages among
/// `relating` does.
pub fn stated(
    store: &Connection,
    (page, note): (&Page, &Side),
    relating: &BTreeSet<String>,
    names: &Names,
    others: &mut Others,
) -> Result<Vec<Said>, Refusal> {
    let (inputs, rules) = (others.inputs, others.rules);
    let (own, is_sound) = rows(page, rules)?;
    require(is_sound, PageUnported)?;
    let mut found = Vec::new();
    for row in &own {
        // A claim that another one on its page replaces has a part of the answer to itself.
        let canonical = &row.meaning(inputs, rules)?.canonical;
        require(row.unit.is_none() || !rules.replacement.relations.contains(canonical), PageUnported)?;
        said(note, note, row, names, others, &mut found)?;
    }
    for path in relating {
        let Some(held) = stored(store, path)? else {
            // The text of a collection's page is a file.
            require(Side::manifest(store, path, rules)?.is_none(), PageUnported)?;
            continue;
        };
        let rows = with(store, path, held.text, inputs, |page| {
            let mut found = Vec::new();
            for row in rows(page, rules)?.0 {
                match leads(&Words::of(&row.target), path, names, inputs)? {
                    Leads::To(to) if to == note.path => found.push(row),
                    _ => {}
                }
            }
            Ok(if found.is_empty() { None } else { Some((Side::any(page, rules)?, found)) })
        })?;
        let Some((by, rows)) = rows else { continue };
        require(by.has_id() && !is_shared(store, &by.id, path)?, PageUnported)?;
        for row in &rows {
            said(note, &by, row, names, others, &mut found)?;
        }
    }
    Ok(found)
}

/// Both ends of a relation that a text states.
struct Ends<'e> {
    leads: Leads,
    /// The page at the other end, and the unit that the text names there.
    other: Option<&'e Side>,
    unit: Option<&'e Named>,
    /// The end that states it, and the one that it names: a path, and the reference of what is there.
    here: (&'e str, Option<String>),
    there: (&'e str, Option<String>),
}

fn ends<'e>(
    note: &'e Side,
    by: &'e Side,
    (row, words): (&Row, &Words<'e>),
    names: &Names,
    others: &'e mut Others,
) -> Result<Ends<'e>, Refusal> {
    let leads = leads(words, &by.path, names, others.inputs)?;
    // Python's two readers of a link differ on these.
    let is_exact = |name: &str| !name.is_empty() && strip(name) == name;
    require(words.fragment.map_or(!words.page.is_empty(), is_exact), PageUnported)?;
    let other = match &leads {
        Leads::To(path) if *path == by.path => Some(by),
        Leads::To(path) if *path == note.path => Some(note),
        Leads::To(path) => Some(others.side(path)?),
        Leads::Astray(..) => None,
    };
    let unit = match (other, words.fragment) {
        (Some(other), Some(name)) => other.at(name)?,
        _ => None,
    };
    require(unit.is_none() || other.is_none_or(Side::has_id), PageUnported)?;
    let there = match other {
        None => (words.page, None),
        Some(other) if words.fragment.is_some() => {
            (other.path.as_str(), unit.map(|unit| other.reference(Some(&unit.anchor))))
        }
        Some(other) => (other.path.as_str(), Some(other.reference(None))),
    };
    Ok(Ends { leads, other, unit, here: (&by.path, Some(by.reference(row.unit.as_deref()))), there })
}

/// The relations that a save adds to the vault, as its record keeps them (`relation_census.added_edges`): of a page's
/// rows, those that it did not have `before`. One that Python refuses, or that it asks about first, goes back
/// (`relation_barrier.evaluate`), as does one that replaces what it names.
pub fn gained(
    before: Option<(&[Row], &Side)>,
    after: (&[Row], &Side),
    names: &Names,
    others: &mut Others,
) -> Result<Vec<J>, Refusal> {
    gained_or_accepted(before, after, names, others, None)
}

/// The same where the caller accepted one relation, by its name and the path of the page that it leads to, which needs
/// no other review (`relation_barrier._accepted`).
pub fn gained_or_accepted(
    before: Option<(&[Row], &Side)>,
    (own, note): (&[Row], &Side),
    names: &Names,
    others: &mut Others,
    accepted: Option<(&str, &str)>,
) -> Result<Vec<J>, Refusal> {
    let bare = |path: &str| path.strip_suffix(".md").unwrap_or(path).to_owned();
    let (inputs, rules) = (others.inputs, others.rules);
    let compared = |(rows, by): (&[Row], &Side)| {
        let mut rows: Vec<Row> = rows.iter().filter(|row| row.is_compared()).cloned().collect();
        rows.sort_by_cached_key(|row| row.identity(by, inputs, rules));
        rows
    };
    let (mut old, mut new) = (before.map_or_else(Vec::new, compared), compared((own, note)));
    // The same words name the same relation, whatever they lead to now.
    new.retain(|row| {
        let place = old.iter().position(|old| old.words() == row.words());
        place.map(|at| old.remove(at)).is_none()
    });
    require(new.is_empty() || rules.entity_ends.is_some(), PageUnported)?;

    // Another way to write a relation that the page had is no new one either.
    let mut held: HashMap<Edge, usize> = HashMap::new();
    if let Some((_, by)) = before.filter(|_| !new.is_empty()) {
        for row in old.iter().filter(|row| row.has_lasting_ends()) {
            *held.entry(edge(row, by, names, others)?.0).or_default() += 1;
        }
    }
    // Python keeps a relation between two Entities as a promotion, also one that an edit adds, and of these only a new
    // Entity's are ported (`hub::promoted`).
    let is_edited_entity = before.is_some() && note.kind.is_entity();
    let (mut gained, mut seen) = (Vec::new(), HashMap::new());
    for row in &new {
        let canonical = &row.meaning(inputs, rules)?.canonical;
        let relation = rules.relations.get(canonical).ok_or_else(|| back(PageUnported))?;
        let is_open = |to: Option<&str>| {
            let is_same = |path: &str| to.is_none_or(|to| bare(to) == bare(path));
            relation.is_addable || accepted.is_some_and(|(name, path)| name == canonical && is_same(path))
        };
        require(is_open(None) && !rules.replacement.relations.contains(canonical), ArgsUnported)?;
        // Nothing proves that a unit without a name is the same one after a later save.
        if !row.has_lasting_ends() {
            require(relation.is_addable, ArgsUnported)?;
            require(!is_edited_entity, PageUnported)?;
            continue;
        }
        let (key, from, path, class) = edge(row, note, names, others)?;
        require(is_open(Some(path.as_str())), ArgsUnported)?;
        require(!is_edited_entity || class != Some("entity_to_entity"), PageUnported)?;
        if let Some(count) = held.get_mut(&key).filter(|count| **count > 0) {
            *count -= 1;
            continue;
        }
        let to = key.to.clone();
        let count = seen.entry(key).or_insert(0);
        *count += 1;
        let mut place: Vec<J> = [from.as_str(), &to, canonical, &relation.instance].map(J::str).into();
        place.push(J::Int(*count));
        gained.push(J::obj([
            ("endpoint_class", class.map_or(J::Null, J::str)),
            ("generic", J::Bool(relation.is_generic)),
            ("identity", J::Str(hex_digest(dumps(&J::Arr(place), SORTED).as_bytes()))),
            ("origin", J::str(row.origin)),
            ("reason", J::Null),
            ("reason_recorded", J::Bool(false)),
            ("registry_instance", J::str(&relation.instance)),
            ("relation", J::str(canonical)),
            ("source", J::str(&from)),
            ("source_path", J::str(&note.path)),
            ("target", J::str(&to)),
            ("target_path", J::str(&path)),
        ]));
    }
    Ok(gained)
}

/// What makes two relations of a page one, however the page writes them.
#[derive(PartialEq, Eq, Hash)]
struct Edge {
    anchor: Option<String>,
    kind: String,
    to: String,
    canonical: String,
}

/// That of a row, with the reference of the end that states it, the path of the other one, and what kinds of page both
/// are, where they have one.
fn edge(
    row: &Row,
    by: &Side,
    names: &Names,
    others: &mut Others,
) -> Result<(Edge, String, String, Option<&'static str>), Refusal> {
    let rules = others.rules;
    let canonical = row.meaning(others.inputs, rules)?.canonical.clone();
    let words = Words::of(&row.target);
    let Ends { other, here, there, .. } = ends(by, by, (row, &words), names, others)?;
    let is_joinable = |other: &Side| other.path == by.path || other.role != MANIFEST && other.is_joinable(rules);
    require(other.is_none_or(is_joinable), PageUnported)?;
    let to = there.1.unwrap_or_else(|| {
        let page = other.map_or_else(|| there.0.to_owned(), |other| format!("{ID_KIND}:{}", other.id));
        words.fragment.map_or(page.clone(), |name| format!("{page}#{name}"))
    });
    let role = |side: &Side| (!side.role.is_empty()).then(|| side.kind.is_entity());
    let class = role(by).zip(other.and_then(role)).map(|is_entity| match is_entity {
        (true, true) => "entity_to_entity",
        (false, true) => "note_to_entity",
        (true, false) => "entity_to_note",
        (false, false) => "note_to_note",
    });
    let edge = Edge { anchor: row.anchor.clone(), kind: row.kind.clone(), to, canonical };
    Ok((edge, here.1.unwrap_or_default(), there.0.to_owned(), class))
}

/// What the page `by` states of `note`, once for each end that the note is.
fn said(
    note: &Side,
    by: &Side,
    row: &Row,
    names: &Names,
    others: &mut Others,
    found: &mut Vec<Said>,
) -> Result<(), Refusal> {
    let (store, inputs, rules) = (others.store, others.inputs, others.rules);
    let (meaning, words) = (row.meaning(inputs, rules)?, Words::of(&row.target));
    let relation = rules.relations.get(&meaning.canonical).ok_or_else(|| back(PageUnported))?;
    let Ends { leads, other, unit, here, there } = ends(note, by, (row, &words), names, others)?;
    // Only a relation that declares its ends may take the page of a collection as its target.
    let is_plain = relation.endpoints.is_none() && !rules.replacement.relations.contains(&meaning.canonical);
    require(is_plain || other.is_none_or(|other| other.role != MANIFEST), PageUnported)?;
    let mut reasons: Vec<String> = Vec::new();
    let mut is_link = false;
    if let Leads::Astray(_, reason) = &leads {
        reasons.push((*reason).to_owned());
    }
    if let Some(other) = other {
        let (source, target) = if row.is_reverse { (other, by) } else { (by, other) };
        // A page that writes an edge outside the ends of its relation gets a finding.
        if let (Some(ends), true) = (&relation.endpoints, by.path == note.path) {
            joins(store, rules, &meaning.canonical, (ends, relation.symmetric), source, target)?;
        }
        let is_mutual = rules.replacement.relations.contains(&meaning.canonical)
            && names_successor(target, &source.path, names)?;
        let is_self = here.1.as_deref().unwrap_or(here.0) == there.1.as_deref().unwrap_or(there.0);
        if !source.is_eligible || !(target.is_eligible || is_mutual) {
            reasons.push(INELIGIBLE.to_owned());
        }
        if is_self {
            reasons.push(SELF.to_owned());
        }
        if row.origin != FRONTMATTER && source.path == note.path && source.is_eligible && !is_self {
            is_link = is_mutual || target.is_connectable.ok_or_else(|| back(PageUnported))?;
        }
    }
    let unfit = if row.origin == FRONTMATTER { &relation.unfit_in_header } else { &relation.unfit };
    reasons.extend(unfit.iter().cloned());

    let (source, target) = if row.is_reverse { (there, here) } else { (here, there) };
    let (from, to) = (source.0 == note.path, target.0 == note.path);
    let identity = row.identity(by, inputs, rules);
    let fragment = words.fragment.map(|name| format!("#{name}")).unwrap_or_default();
    let fact = told(&Fact {
        identity: &identity,
        by,
        line: row.line,
        anchor: row.anchor.as_deref(),
        kind: &row.kind,
        label: &row.label,
        canonical: &meaning.canonical,
        status: &meaning.status,
        relation,
        origin: row.origin,
        source,
        target,
        raw_target: &row.target,
        reached: Reached {
            status: if let Leads::Astray(status, _) = leads { status } else { "resolved" },
            path: other.map(|other| format!("{}{fragment}", other.path)),
            fragment: words.fragment,
            alias: words.alias,
            note_type: other.map(|other| other.note_type.as_str()),
            unit,
            kind: if other.is_some() { FILE } else { "unresolved" },
        },
    });
    for direction in [from.then_some(Direction::Outbound), to.then_some(Direction::Inbound)].into_iter().flatten() {
        found.push(Said {
            direction,
            identity: identity.clone(),
            fact: fact.clone(),
            reasons: reasons.clone(),
            is_link: is_link && direction == Direction::Outbound,
            is_generic: relation.is_generic,
        });
    }
    Ok(())
}

/// Whether the replaced page `old` names the page at `path` as what replaced it.
fn names_successor(old: &Side, path: &str, names: &Names) -> Result<bool, Refusal> {
    let bare = |path: &str| name_key(strip(path.strip_suffix(".md").unwrap_or(path)).trim_matches('/'));
    for words in old.successors.iter().map(|target| Words::of(target)) {
        if bare(words.page) == bare(path) || names.successor(words.page)?.is_some_and(|found| found == path) {
            return Ok(true);
        }
    }
    Ok(false)
}
