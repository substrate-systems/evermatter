//! The relations that a note has and gains, and what each one says for the note (`unit_edges`,
//! `semantic_contract.qualify_relation`).

use std::collections::{BTreeMap, BTreeSet, HashSet};

use rusqlite::{params, Connection, OptionalExtension, Row};

use super::entity;
use super::page::{self, reference, stored, with, Named, Side, SOURCES};
use super::review::{CONNECTIVITY, TYPED};
use super::rules::Rules;
use super::{back, is_shared, require};
use crate::derive::edges::{FRONTMATTER, NAME_MENTION, SEMANTIC_RELATION, WIKILINK};
use crate::derive::graph::{field_links, path_keys};
use crate::derive::inputs::{self, Inputs};
use crate::derive::land::split_fragment;
use crate::derive::page::{Page, MEMORY};
use crate::derive::pyjson::{dumps, Style, UNICODE_COMPACT_SORTED};
use crate::derive::resolve::{title_key, Found, Names};
use crate::derive::unicode::{casefold, strip};
use crate::derive::value::V;
use crate::json::J;
use crate::model::{End, PageRef, Placement, Relation, RelationChange, RelationId, Unit, UnitId};
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported, RegistrySkew};
use crate::save::derived::DEPENDENTS;
use crate::save::plan::Base;
use crate::save::{Ids, Refusal};
use crate::sha256::hex_digest;

/// The status of a relation that the shipped vocabulary defines.
pub(super) const CORE: &str = "core";
/// `json.dumps(value, separators=(",", ":"))`.
pub(super) const COMPACT: Style = Style { ascii: true, compact: true, sort_keys: false };

/// One active relation, by the places that it joins.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Edge {
    pub id: String,
    pub label: String,
    pub source: (String, String),
    /// The page, and the unit on it when the relation names one.
    pub target: (String, Option<String>),
}

/// Every active relation of the page's units, or to the page or one of its units.
pub fn stored_edges(store: &Connection, path: &str) -> Result<Vec<Edge>, Refusal> {
    let mut rows = store.prepare(
        "WITH here AS (SELECT id FROM store_unit_ids WHERE parent_path = ?1), \
         held AS (\
           SELECT * FROM store_relationships \
           WHERE retired_revision IS NULL AND source_unit_id IN (SELECT id FROM here) \
           UNION \
           SELECT * FROM store_relationships \
           WHERE retired_revision IS NULL AND target_unit_id IN (SELECT id FROM here) \
           UNION \
           SELECT * FROM store_relationships WHERE retired_revision IS NULL AND target_page_path = ?1) \
         SELECT held.id, held.relation_type, source.parent_path, source.anchor, \
           coalesce(target.parent_path, held.target_page_path), target.anchor \
         FROM held JOIN store_unit_ids AS source ON source.id = held.source_unit_id \
         LEFT JOIN store_unit_ids AS target ON target.id = held.target_unit_id",
    )?;
    let edges = rows.query_map([path], |row| {
        Ok(Edge {
            id: row.get(0)?,
            label: row.get(1)?,
            source: (row.get(2)?, row.get(3)?),
            target: (row.get(4)?, row.get(5)?),
        })
    })?;
    Ok(edges.collect::<Result<_, _>>()?)
}

/// The pages that cite the page at `path` in their header. Refuses a page to which another page's own text relates in
/// another way that the store does not hold as a relation. A field of a header may state its relation from the other end,
/// so the page can be either end of it.
pub fn only_stored(store: &Connection, path: &str, edges: &[Edge]) -> Result<BTreeSet<String>, Refusal> {
    let mut rows = store.prepare(
        "SELECT source_path, source_anchor, raw_relation, origin FROM graph_edges \
         WHERE (dst_page_key = 'file:' || ?1 OR src_key = 'file:' || ?1) AND source_path != ?1 \
           AND origin NOT IN (?2, ?3)",
    )?;
    let mut rows = rows.query([path, WIKILINK, NAME_MENTION])?;
    let held: HashSet<_> = edges
        .iter()
        .map(|Edge { label, source: (path, anchor), .. }| (path.as_str(), Some(anchor.as_str()), label.as_str()))
        .collect();
    let mut citing = BTreeSet::new();
    while let Some(row) = rows.next()? {
        let found: (String, Option<String>, String) = (row.get(0)?, row.get(1)?, row.get(2)?);
        if row.get::<_, String>(3)? == FRONTMATTER && found.1.as_deref() == Some(SOURCES) {
            citing.insert(found.0);
            continue;
        }
        require(held.contains(&(found.0.as_str(), found.1.as_deref(), found.2.as_str())), PageUnported)?;
    }
    Ok(citing)
}

/// The pages at the other ends of a note's relations, each read once.
pub struct Others<'a> {
    store: &'a Connection,
    inputs: &'a Inputs,
    rules: &'a Rules,
    read: BTreeMap<String, (Side, Base)>,
}

impl<'a> Others<'a> {
    pub fn new(store: &'a Connection, inputs: &'a Inputs, rules: &'a Rules) -> Others<'a> {
        Others { store, inputs, rules, read: BTreeMap::new() }
    }

    pub fn read(&mut self, path: &str) -> Result<&(Side, Base), Refusal> {
        if !self.read.contains_key(path) {
            let page = stored(self.store, path)?.ok_or_else(|| back(NameUnresolved))?;
            let side = with(self.store, path, page.text, self.inputs, |page| Side::other(page, self.rules))?;
            self.read.insert(path.to_owned(), (side, page.base));
        }
        Ok(&self.read[path])
    }
}

/// What the save adds for the links of one new unit.
pub struct Added {
    pub change: RelationChange,
    pub edges: Vec<Edge>,
    pub reads: Vec<(PageRef, Base)>,
    /// What the save's token binds of the change (`plan_change`).
    pub digest: String,
}

/// One relation that the new unit states: to a page, or to a unit of the note itself.
pub struct Link {
    pub label: String,
    pub path: String,
    pub unit: Option<String>,
}

/// `unit_edges.plan_change` for a unit that no relation has yet.
pub fn added(
    store: &Connection,
    note: &Side,
    anchor: &str,
    links: &[Link],
    others: &mut Others,
    ids: &mut Ids,
    (actor, reason): (&str, Option<&str>),
) -> Result<Added, Refusal> {
    // The revision of the pages and of their relations, which the commit compares with the unit's.
    let seen_at = store.query_row("SELECT revision FROM store_mode WHERE id = 1", [], |row| row.get(0))?;
    let relations = &others.inputs.relations;
    let mut wanted = BTreeSet::new();
    let mut read = BTreeMap::new();
    for Link { label, path, unit } in links {
        let meaning = relations.meaning(label, SEMANTIC_RELATION).ok_or_else(|| back(ArgsUnported))?;
        let is_core = meaning.status == CORE && meaning.replacement.is_none() && meaning.findings.is_empty();
        let is_addable = others.rules.relations.get(&meaning.canonical).is_some_and(|relation| relation.is_addable);
        require(is_core && is_addable && unit.is_some() == (*path == note.path), ArgsUnported)?;
        // Python orders relations by the text of `repr`, which spells some characters in another way.
        let is_shown = |c: char| c.is_alphanumeric() || c == ' ' || c.is_ascii_graphic() && !matches!(c, '\'' | '\\');
        require(links.len() == 1 || path.chars().all(is_shown), ArgsUnported)?;
        let page_ref = if unit.is_some() {
            note.stored_ref()
        } else {
            let (target, base) = others.read(path)?;
            read.insert(path.clone(), base.clone());
            target.stored_ref()
        };
        wanted.insert((meaning.canonical.clone(), path.clone(), unit.clone(), page_ref));
    }
    // One page can have two names in the call, and Python's token binds each.
    require(wanted.len() == links.len(), ArgsUnported)?;
    require(known(store, note, anchor)?.is_none(), PageUnported)?;
    let source = UnitId(ids.take()?.to_owned());
    let mut change = RelationChange {
        actor: actor.to_owned(),
        reason: reason.map(str::to_owned),
        units: vec![unit_at(note, anchor, source.clone())?],
        seen: vec![source.clone()],
        seen_at,
        ..RelationChange::default()
    };
    let mut own = BTreeMap::new();
    for anchor in links.iter().filter_map(|link| link.unit.as_ref()) {
        let id = match known(store, note, anchor)? {
            Some(id) => {
                // Another save may relate to this unit in the meantime.
                change.seen.push(id.clone());
                id
            }
            None => {
                let id = UnitId(ids.take()?.to_owned());
                change.units.push(unit_at(note, anchor, id.clone())?);
                id
            }
        };
        own.insert(anchor, id);
    }
    let mut edges = Vec::new();
    for (label, path, unit, page_ref) in &wanted {
        let target = match unit {
            None => End::Page { page: page(path)?, page_ref: Some(page_ref.clone()) },
            Some(anchor) => End::Unit(own[anchor].clone()),
        };
        let id = ids.take()?.to_owned();
        change.added.push(Relation {
            id: RelationId(id.clone()),
            source: source.clone(),
            label: label.clone(),
            target,
        });
        edges.push(Edge {
            id,
            label: label.clone(),
            source: (note.path.clone(), anchor.to_owned()),
            target: (path.clone(), unit.clone()),
        });
    }
    let targets = wanted.iter().map(|(label, path, unit, page_ref)| {
        J::Arr(vec![J::str(label), J::str(path), unit.as_ref().map_or(J::Null, J::str), J::str(page_ref)])
    });
    let guards = read.iter().map(|(path, base)| J::Arr(vec![J::str(path), J::str(&base.sha256)]));
    let sealed = J::Arr(vec![
        J::str(&note.path),
        J::str(anchor),
        J::Arr(targets.collect()),
        J::Arr(Vec::new()),
        J::Arr(guards.collect()),
        // The last revision that retired one of these relations: none did, because the unit is new.
        J::Int(0),
    ]);
    let digest = hex_digest(dumps(&sealed, COMPACT).as_bytes());
    let reads = read.into_iter().map(|(path, base)| Ok((page(&path)?, base)));
    Ok(Added { change, edges, reads: reads.collect::<Result<_, Refusal>>()?, digest })
}

/// The note's unit with this name, for the first time with an identity.
pub fn unit_at(note: &Side, anchor: &str, id: UnitId) -> Result<Unit, Refusal> {
    let place = Placement { page: page(&note.path)?, anchor: anchor.to_owned(), page_ref: Some(note.stored_ref()) };
    Ok(Unit { id, placements: vec![place] })
}

fn page(path: &str) -> Result<PageRef, Refusal> {
    PageRef::new(path).ok_or_else(|| back(PageUnported))
}

/// The identity that the note's unit with this name has, if a relation named it before.
pub(super) fn known(store: &Connection, note: &Side, anchor: &str) -> Result<Option<UnitId>, Refusal> {
    let known = "SELECT id, parent_ref FROM store_unit_ids WHERE parent_path = ? AND anchor = ?";
    let row = |row: &Row| Ok((row.get(0)?, row.get(1)?));
    let Some((id, page_ref)) = store.query_row(known, params![note.path, anchor], row).optional()? else {
        return Ok(None);
    };
    let page_ref: Option<String> = page_ref;
    require(page_ref == Some(note.stored_ref()), PageUnported)?;
    Ok(Some(UnitId(id)))
}

/// Whether a relation comes from another page or goes there.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Direction {
    Inbound,
    Outbound,
}

impl Direction {
    pub fn name(self) -> &'static str {
        match self {
            Direction::Inbound => "inbound",
            Direction::Outbound => "outbound",
        }
    }
}

/// How a relation stands to the page with this path: one between two places of the page both leaves and enters it.
fn directions(edge: &Edge, path: &str) -> impl Iterator<Item = Direction> {
    let enters = (edge.target.0 == path).then_some(Direction::Inbound);
    enters.into_iter().chain((edge.source.0 == path).then_some(Direction::Outbound))
}

/// One relation of a note, and what it is worth to the note.
#[derive(Clone)]
pub struct Said {
    direction: Direction,
    identity: String,
    /// What an answer says of the relation itself (`RelationFact`).
    fact: J,
    /// Why it does not connect the note (`qualify_relation`). Empty where it does.
    reasons: Vec<String>,
    /// Whether the note states it, and it connects the note at least as a link does (`qualify_connectivity`).
    is_link: bool,
    is_generic: bool,
}

impl Said {
    /// `RejectedRelationFact.as_dict`.
    pub fn rejection(&self) -> Option<J> {
        let reasons = J::Arr(self.reasons.iter().map(J::str).collect());
        (!self.reasons.is_empty()).then(|| J::obj([("fact", self.fact.clone()), ("reasons", reasons)]))
    }
}

/// Everything that an answer says of the relations of a note, by direction and identity.
pub struct Relations(Vec<Said>);

impl Relations {
    /// `cited` is what `citations` makes of the note's citations.
    pub fn of<'e>(
        edges: impl Iterator<Item = &'e Edge>,
        cited: Vec<Said>,
        note: &Side,
        others: &mut Others,
    ) -> Result<Relations, Refusal> {
        let mut found = cited;
        for edge in edges {
            let said = said(edge, note, others)?;
            for direction in directions(edge, &note.path) {
                let is_link = said.is_link && direction == Direction::Outbound;
                found.push(Said { direction, is_link, ..said.clone() });
            }
        }
        found.sort_by(|one, other| (one.direction, &one.identity).cmp(&(other.direction, &other.identity)));
        Ok(Relations(found))
    }

    /// The typed relations that connect the note. Without any, those that connect it as a link does.
    pub fn connecting(&self) -> (&'static str, Vec<(Direction, J)>) {
        let those = |counts: fn(&Said) -> bool| -> Vec<(Direction, J)> {
            self.0.iter().filter(|said| counts(said)).map(|said| (said.direction, said.fact.clone())).collect()
        };
        let typed = those(|said| said.reasons.is_empty());
        if typed.is_empty() { (CONNECTIVITY, those(|said| said.is_link)) } else { (TYPED, typed) }
    }

    pub fn rejected(&self) -> Vec<J> {
        self.0.iter().filter_map(Said::rejection).collect()
    }

    /// Whether every relation that the note states says no more than that two pages are related
    /// (`_authored_generic_finding`).
    pub fn is_generic(&self) -> bool {
        let mut stated = self.0.iter().filter(|said| said.is_link).peekable();
        stated.peek().is_some() && stated.all(|said| said.is_generic)
    }
}

/// What a relation of the note says, for a relation that enters the note as for one that leaves it.
fn said(edge: &Edge, note: &Side, others: &mut Others) -> Result<Said, Refusal> {
    let (store, rules) = (others.store, others.rules);
    let meaning = others.inputs.relations.meaning(&edge.label, SEMANTIC_RELATION).ok_or_else(|| back(PageUnported))?;
    let relation = rules.relations.get(&meaning.canonical).ok_or_else(|| back(PageUnported))?;
    let is_active = meaning.status == CORE && meaning.replacement.is_none() && meaning.findings.is_empty();
    require(is_active, PageUnported)?;
    let is_outbound = edge.source.0 == note.path;
    let other = if is_outbound { &edge.target.0 } else { &edge.source.0 };
    let other = if *other == note.path { note } else { &others.read(other)?.0 };
    let (source, target) = if is_outbound { (note, other) } else { (other, note) };
    // Where the note replaced the page at the other end, Python looks whether that page names the note.
    let is_replacement = rules.replacement.relations.contains(&meaning.canonical);
    require(target.is_eligible || !is_replacement, PageUnported)?;
    if let Some(ends) = &relation.endpoints {
        entity::joins(store, rules, &meaning.canonical, (ends, relation.symmetric), source, target)?;
    }
    let target_unit = edge.target.1.as_deref().map(|anchor| target.unit(anchor)).transpose()?;
    let place = match target_unit {
        Some(unit) => format!("{}#{}", target.path, unit.anchor),
        None => target.path.clone(),
    };
    // A unit cannot relate to itself.
    require(edge.source.0 != edge.target.0 || edge.target.1.as_ref() != Some(&edge.source.1), PageUnported)?;
    let fact = told(&Fact {
        identity: &edge.id,
        source,
        anchor: &edge.source.1,
        unit: Some(source.unit(&edge.source.1)?),
        label: &edge.label,
        canonical: &meaning.canonical,
        family: &relation.family,
        origin: SEMANTIC_RELATION,
        raw_target: &place,
        target: &target.path,
        target_type: &target.note_type,
        target_id: &target.id,
        target_unit,
    });
    let is_ineligible = !(source.is_eligible && target.is_eligible);
    let reasons = is_ineligible.then(|| INELIGIBLE.to_owned()).into_iter().chain(relation.unfit.iter().cloned());
    Ok(Said {
        direction: Direction::Outbound,
        identity: edge.id.clone(),
        fact,
        reasons: reasons.collect(),
        is_link: is_outbound && target.is_connectable,
        is_generic: relation.is_generic,
    })
}

/// One relation, as an answer tells it.
pub(super) struct Fact<'a> {
    pub(super) identity: &'a str,
    pub(super) source: &'a Side,
    /// The unit that states it, or the field of the header.
    pub(super) anchor: &'a str,
    pub(super) unit: Option<&'a Named>,
    pub(super) label: &'a str,
    pub(super) canonical: &'a str,
    pub(super) family: &'a str,
    pub(super) origin: &'a str,
    pub(super) raw_target: &'a str,
    pub(super) target: &'a str,
    pub(super) target_type: &'a str,
    pub(super) target_id: &'a str,
    pub(super) target_unit: Option<&'a Named>,
}

/// `RelationFact.as_dict` of an active relation of the shipped vocabulary.
pub(super) fn told(fact: &Fact) -> J {
    let text = |value: Option<&str>| value.map_or(J::Null, J::str);
    let target_anchor = fact.target_unit.map(|unit| unit.anchor.as_str());
    let hash = target_anchor.map(|anchor| format!("#{anchor}")).unwrap_or_default();
    let kind = |unit: Option<&Named>| J::str(unit.map_or("file", |unit| &unit.kind));
    J::obj([
        ("identity", J::str(fact.identity)),
        ("logical_source_path", J::str(&fact.source.path)),
        ("logical_target_path", J::str(fact.target)),
        ("raw_target", J::str(fact.raw_target)),
        ("resolved_target_path", J::Str(format!("{}{hash}", fact.target))),
        ("target_anchor", text(target_anchor)),
        ("target_alias", J::Null),
        ("authored_path", J::str(&fact.source.path)),
        ("authored_line", J::Null),
        ("authored_anchor", J::str(fact.anchor)),
        ("authored_projects", J::Arr(fact.source.projects.iter().map(J::str).collect())),
        ("authored_page_type", J::str(&fact.source.note_type)),
        ("source_kind", kind(fact.unit)),
        ("target_page_type", J::str(fact.target_type)),
        ("raw_relation", J::str(fact.label)),
        ("canonical_relation", J::str(fact.canonical)),
        ("family", J::str(fact.family)),
        ("registry_status", J::str(CORE)),
        ("origin", J::str(fact.origin)),
        ("authored", J::Bool(true)),
        ("reviewer_accepted", J::Bool(false)),
        ("target_status", J::str("resolved")),
        ("registry_instance", J::str("core")),
        ("logical_source_ref", J::Str(fact.source.reference(fact.unit.map(|unit| unit.anchor.as_str())))),
        ("logical_target_ref", J::Str(reference(MEMORY, fact.target_id, target_anchor))),
        ("target_unit_status", text(fact.target_unit.map(|_| "found"))),
        ("target_unit_fingerprint", text(fact.target_unit.map(|unit| unit.fingerprint.as_str()))),
        ("target_kind", kind(fact.target_unit)),
    ])
}

/// Why a relation to or from a page that is not of the vault's current knowledge connects no note.
const INELIGIBLE: &str = "ineligible_target";

/// A page that a note cites, as the note's header names it.
pub struct Cited {
    pub path: String,
    /// The text of the link.
    pub link: String,
    pub note_type: String,
    pub id: String,
}

/// The text of a citation that is one plain link.
fn citation(item: &V) -> Option<&str> {
    let link = item.as_str()?.strip_prefix("[[")?.strip_suffix("]]")?;
    Some(link).filter(|link| !link.contains(['[', ']', '|', '#']) && strip(link) == *link)
}

/// The one page to which a citation leads.
fn cited_page(link: &str, names: &Names, inputs: &Inputs) -> Result<Option<String>, Refusal> {
    Ok(match names.find(link, &inputs.layout)? {
        Found::Pages(_, mut paths) if paths.len() == 1 => Some(paths.remove(0)),
        _ => None,
    })
}

/// The pages that a stored note cites. A citation of another form than one plain link to one such page gives the call
/// back.
pub fn cites(store: &Connection, page: &Page, names: &Names, rules: &Rules) -> Result<Vec<Cited>, Refusal> {
    let items = match page.field(SOURCES) {
        None | Some(V::Null) => return Ok(Vec::new()),
        Some(V::Seq(items)) => items,
        Some(_) => return Err(back(PageUnported)),
    };
    let cited = items.iter().map(|item| {
        let link = citation(item).ok_or_else(|| back(PageUnported))?;
        let path = cited_page(link, names, page.inputs)?.ok_or_else(|| back(PageUnported))?;
        let held = stored(store, &path)?.ok_or_else(|| back(PageUnported))?;
        let (note_type, id) = with(store, &path, held.text, page.inputs, |page| page::cited(page, rules))?;
        Ok(Cited { path, link: link.to_owned(), note_type, id })
    });
    cited.collect()
}

/// The stored pages with a link, or a name in the header, that can mean a new note with this title at `path`.
pub fn naming(store: &Connection, path: &str, title: &str, inputs: &Inputs) -> Result<BTreeSet<String>, Refusal> {
    let layout = &inputs.layout;
    let mut keys = path_keys(path, inputs);
    keys.insert(title_key(title));
    keys.extend(keys.iter().map(|key| casefold(key)).collect::<Vec<_>>());
    // A name without brackets has no key. The edge of its field has the path that the name writes at one end.
    let bare = path.strip_suffix(".md").unwrap_or(path);
    let ends = bare.match_indices('/').map(|(at, _)| &bare[at + 1..]).chain([bare, title]);
    let ends: BTreeSet<String> = ends.map(|name| layout.file_key(&layout.page_path(name))).collect();
    let mut found = BTreeSet::new();
    for (sql, names) in [
        ("SELECT source_path FROM graph_dependencies WHERE lookup_key = ?", &keys),
        (
            "SELECT source_path FROM graph_edges WHERE (dst_page_key = ?1 OR src_key = ?1) AND origin = 'frontmatter'",
            &ends,
        ),
    ] {
        let mut rows = store.prepare(sql)?;
        for name in names.iter().filter(|name| !name.is_empty()) {
            let mut rows = rows.query([name])?;
            while let Some(row) = rows.next()? {
                found.insert(row.get(0)?);
                if found.len() > DEPENDENTS {
                    return Err(Refusal::Dependents);
                }
            }
        }
    }
    Ok(found)
}

/// A page that cites the note, with the text of its link.
pub struct Citing {
    by: Side,
    link: String,
}

/// The pages among `paths` that cite the note at `own`. One that relates to it in another way gives the call back.
pub fn citing(
    store: &Connection,
    paths: &BTreeSet<String>,
    own: &str,
    names: &Names,
    inputs: &Inputs,
    rules: &Rules,
) -> Result<Vec<Citing>, Refusal> {
    let mut found = Vec::new();
    for path in paths {
        let Some(held) = stored(store, path)? else { continue };
        with(store, path, held.text, inputs, |page| {
            let mut others = page::related(page)?;
            for item in page.field(SOURCES).map(items).unwrap_or_default() {
                match citation(item) {
                    None => others.extend(field_links(item).into_iter().map(|link| link.target)),
                    Some(link) if cited_page(link, names, inputs)?.as_deref() == Some(own) => {
                        let by = Side::of(page, rules)?;
                        require(!is_shared(store, &by.id, path)?, PageUnported)?;
                        found.push(Citing { by, link: link.to_owned() });
                    }
                    Some(_) => {}
                }
            }
            for target in others.iter().map(|target| strip(split_fragment(target).0)).filter(|name| !name.is_empty()) {
                require(format!("{}.md", names.resolve(target, &inputs.layout)?.key) != own, PageUnported)?;
            }
            Ok(())
        })?;
    }
    Ok(found)
}

/// The values of a header field that may be a list.
fn items(value: &V) -> &[V] {
    match value {
        V::Seq(items) => items,
        value => std::slice::from_ref(value),
    }
}

/// What an answer says of the pages that cite the note and of those that it cites, in its order: no citation connects a
/// note to the vault's knowledge.
pub fn citations(
    citing: &[Citing],
    cited: &[Cited],
    note: &Side,
    inputs: &Inputs,
    rules: &Rules,
) -> Result<Vec<Said>, Refusal> {
    if citing.is_empty() && cited.is_empty() {
        return Ok(Vec::new());
    }
    let mut fields = inputs.relations.fields.iter().filter(|(field, ..)| field == SOURCES);
    let (Some((_, label, inputs::Direction::Forward)), None) = (fields.next(), fields.next()) else {
        return Err(back(RegistrySkew));
    };
    let meaning = inputs.relations.meaning(label, FRONTMATTER).ok_or_else(|| back(RegistrySkew))?;
    let relation = rules.relations.get(&meaning.canonical).ok_or_else(|| back(RegistrySkew))?;
    let is_active = meaning.status == CORE && meaning.replacement.is_none() && meaning.findings.is_empty();
    require(is_active && !relation.unfit_in_header.is_empty(), RegistrySkew)?;
    let inbound = citing.iter().map(|Citing { by, link }| {
        (Direction::Inbound, by, link, (&note.path, &note.note_type, &note.id), None)
    });
    let outbound = cited.iter().map(|Cited { path, link, note_type, id }| {
        (Direction::Outbound, note, link, (path, note_type, id), Some(INELIGIBLE))
    });
    let mut found = BTreeMap::new();
    for (direction, by, link, (target, target_type, target_id), unfit) in inbound.chain(outbound) {
        let bound = J::obj([
            ("authored_identity_kind", J::str("exomem_id")),
            ("authored_identity", J::str(&by.id)),
            ("origin", J::str(FRONTMATTER)),
            ("relation", J::str(label)),
            ("raw_target", J::str(link)),
            ("authored_anchor", J::str(SOURCES)),
            ("authored_element_identity", J::str(SOURCES)),
            ("source_kind", J::str("file")),
            ("reverse", J::Bool(false)),
            ("occurrence", J::Int(1)),
        ]);
        let identity = hex_digest(dumps(&bound, UNICODE_COMPACT_SORTED).as_bytes());
        let fact = told(&Fact {
            identity: &identity,
            source: by,
            anchor: SOURCES,
            unit: None,
            label,
            canonical: &meaning.canonical,
            family: &relation.family,
            origin: FRONTMATTER,
            raw_target: link,
            target,
            target_type,
            target_id,
            target_unit: None,
        });
        let reasons = unfit.map(str::to_owned).into_iter().chain(relation.unfit_in_header.iter().cloned()).collect();
        let said = Said { direction, identity: identity.clone(), fact, reasons, is_link: false, is_generic: false };
        require(found.insert((direction, identity), said).is_none(), PageUnported)?;
    }
    Ok(found.into_values().collect())
}
