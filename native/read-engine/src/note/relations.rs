//! The relations between units and pages that the store holds: those that a note has and gains, and what each one says
//! for the note (`unit_edges`, `semantic_contract.stored_relationship_fact`). `stated` has the ones in a page's text.

use std::collections::{btree_map::Entry, BTreeMap, BTreeSet, HashSet};

use rusqlite::{params, Connection, OptionalExtension, Row, Rows};

use super::entity;
use super::page::{links_in, stored, with, Named, Side};
use super::review::{CONNECTIVITY, TYPED};
use super::rules::{self, Rules};
use super::{back, is_reserved, require};
use crate::derive::edges::{CANDIDATE, FRONTMATTER, NAME_MENTION, OF_PAGE, SEMANTIC_RELATION, STORED, WIKILINK};
use crate::derive::graph::path_keys;
use crate::derive::inputs::Inputs;
use crate::derive::pyjson::{dumps, Style};
use crate::derive::resolve::{name_key, title_key, without_suffix};
use crate::derive::unicode::{casefold, strip};
use crate::derive::work;
use crate::json::J;
use crate::model::{End, PageRef, Placement, Relation, RelationChange, RelationId, Retirement, Unit, UnitId};
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported};
use crate::save::derived::DEPENDENTS;
use crate::save::plan::Base;
use crate::save::{Ids, Refusal};
use crate::sha256::hex_digest;

/// The status of a relation that the shipped vocabulary defines.
pub const CORE: &str = "core";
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
    /// The references that the pages of both ends had when the relation was made, where its rows keep them.
    pub bound: (Option<String>, Option<String>),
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
           coalesce(target.parent_path, held.target_page_path), target.anchor, \
           source.parent_ref, coalesce(target.parent_ref, held.target_page_ref) \
         FROM held JOIN store_unit_ids AS source ON source.id = held.source_unit_id \
         LEFT JOIN store_unit_ids AS target ON target.id = held.target_unit_id",
    )?;
    let edges = rows.query_map([path], |row| {
        Ok(Edge {
            id: row.get(0)?,
            label: row.get(1)?,
            source: (row.get(2)?, row.get(3)?),
            target: (row.get(4)?, row.get(5)?),
            bound: (row.get(6)?, row.get(7)?),
        })
    })?;
    Ok(edges.collect::<Result<_, _>>()?)
}

/// The pages whose own text may state a relation with the page at `path`, by the rows of the store: an edge between
/// the two, or a name of the page that no edge follows. A field of a header may state its relation from the other end,
/// so the page can be either end of the edge.
pub fn relating(store: &Connection, path: &str, title: &str, inputs: &Inputs) -> Result<BTreeSet<String>, Refusal> {
    let mut found = loosely(store, path, title, inputs)?;
    let mut rows = store.prepare(&format!(
        "SELECT source_path FROM graph_edges WHERE (dst_page_key = ?1 OR src_key = ?1) AND source_path != ?2 \
         AND origin NOT IN ('{WIKILINK}', '{NAME_MENTION}') AND edge_key NOT LIKE '{STORED}%'"
    ))?;
    add(&mut found, rows.query([inputs.layout.file_key(path).as_str(), path])?)?;
    Ok(found)
}

fn add(found: &mut BTreeSet<String>, mut rows: Rows) -> Result<(), Refusal> {
    while let Some(row) = rows.next()? {
        found.insert(row.get(0)?);
        if found.len() > DEPENDENTS {
            return Err(Refusal::Dependents);
        }
    }
    Ok(())
}

/// The pages whose text states a relation with the page at `path` by a name that no edge follows. A header may name it
/// without brackets, in any case and form, and the edge then ends at the path that the name spells. A relation line
/// means its last link, also one in backticks, and its edge ends at the first. No index has either form, so this reads
/// the ends of all edges that a header can give, and all such lines.
pub fn loosely(store: &Connection, path: &str, title: &str, inputs: &Inputs) -> Result<BTreeSet<String>, Refusal> {
    let layout = &inputs.layout;
    let place = |words: &str| {
        let page = layout.page_path(&words.split(['|', '#']).next().unwrap_or(words).replace("[[", ""));
        name_key(strip(without_suffix(&page)))
    };
    let mut prior = store.prepare("SELECT prior_path FROM prior_paths WHERE path = ?")?;
    let mut paths = prior.query_map([path], |row| row.get(0))?.collect::<Result<Vec<String>, _>>()?;
    paths.push(path.to_owned());
    let mut names = BTreeSet::from([place(title)]);
    for path in &paths {
        let bare = without_suffix(path);
        let ends = bare.match_indices('/').map(|(at, _)| &bare[at + 1..]);
        names.extend(ends.chain([bare, layout.join(bare).as_str()]).map(place));
    }
    names.remove("");

    let mut found = BTreeSet::new();
    let own = layout.file_key(path);
    let is_name = |end: &str| {
        if !end.is_ascii() || end.contains(['|', '#', '[']) {
            return names.contains(&place(end));
        }
        let end = strip(without_suffix(end));
        names.iter().any(|name| name.eq_ignore_ascii_case(end))
    };
    let relations = &inputs.relations;
    let canonical = |label| relations.meaning(label, FRONTMATTER).map_or(label, |meaning| meaning.canonical.as_str());
    let in_header: BTreeSet<&str> = relations.fields.iter().map(|(_, label, _)| canonical(label.as_str())).collect();
    let mut ends = store.prepare("SELECT src_key, dst_key FROM graph_edges WHERE relation_type = ?")?;
    for relation in in_header {
        let mut rows = ends.query([relation])?;
        while let Some(row) = rows.next()? {
            let key = |at: usize| Ok::<_, rusqlite::Error>(row.get_ref(at)?.as_str()?);
            let (from, to) = (key(0)?, key(1)?);
            for (end, by) in [(from, to), (to, from)] {
                if let (Some(name), Some(by)) = (end.strip_prefix("file:"), by.strip_prefix("file:")) {
                    if end != own && is_name(name) {
                        found.insert(by.to_owned());
                    }
                }
            }
        }
    }
    // Nearly every edge leads from a unit to its page. A relation line with the same label has another status.
    for others in [
        format!("registry_status < '{CANDIDATE}'"),
        format!("registry_status > '{CANDIDATE}'"),
        format!("registry_status = '{CANDIDATE}' AND raw_relation < '{OF_PAGE}'"),
        format!("registry_status = '{CANDIDATE}' AND raw_relation > '{OF_PAGE}'"),
    ] {
        let mut lines = store.prepare(&format!(
            "SELECT source_path, CAST(json_extract(metadata, '$.line') AS TEXT) FROM graph_edges \
             WHERE {others} AND source_anchor > 'line-' AND source_anchor < 'line.' AND origin = '{SEMANTIC_RELATION}'"
        ))?;
        let mut rows = lines.query([])?;
        while let Some(row) = rows.next()? {
            let line: Option<String> = row.get(1)?;
            let last = line.as_deref().and_then(|line| links_in(line).pop());
            if last.is_some_and(|name| names.contains(&place(name))) {
                found.insert(row.get(0)?);
            }
        }
    }
    found.remove(path);
    if found.len() > DEPENDENTS {
        return Err(Refusal::Dependents);
    }
    Ok(found)
}

/// The pages at the other ends of a note's relations, each read once.
pub struct Others<'a> {
    pub store: &'a Connection,
    pub inputs: &'a Inputs,
    pub rules: &'a Rules,
    read: BTreeMap<String, (Side, Base)>,
    /// Those that describe a collection and that the store has no text of.
    manifests: BTreeMap<String, Side>,
}

impl<'a> Others<'a> {
    pub fn new(store: &'a Connection, inputs: &'a Inputs, rules: &'a Rules) -> Others<'a> {
        Others { store, inputs, rules, read: BTreeMap::new(), manifests: BTreeMap::new() }
    }

    /// The page at the other end of a new relation.
    pub fn read(&mut self, path: &str) -> Result<&(Side, Base), Refusal> {
        let rules = self.rules;
        let found = self.any(path)?;
        require(found.0.is_joinable(rules), PageUnported)?;
        Ok(found)
    }

    fn any(&mut self, path: &str) -> Result<&(Side, Base), Refusal> {
        if !self.read.contains_key(path) {
            let page = stored(self.store, path)?.ok_or_else(|| back(NameUnresolved))?;
            let side = with(self.store, path, page.text, self.inputs, |page| Side::any(page, self.rules))?;
            self.read.insert(path.to_owned(), (side, page.base));
        }
        Ok(&self.read[path])
    }

    /// The page at the other end of a relation that the vault has already, whatever its type is and whether or not it has
    /// an id. It may also describe a collection.
    pub fn side(&mut self, path: &str) -> Result<&Side, Refusal> {
        if !self.read.contains_key(path) && !self.manifests.contains_key(path) {
            if let Some(side) = Side::manifest(self.store, path, self.rules)? {
                self.manifests.insert(path.to_owned(), side);
            }
        }
        if self.manifests.contains_key(path) {
            return Ok(&self.manifests[path]);
        }
        Ok(&self.any(path)?.0)
    }
}

/// What the save changes for the links of one unit.
pub struct Added {
    pub change: RelationChange,
    /// The relations that the unit gains.
    pub edges: Vec<Edge>,
    pub reads: Vec<(PageRef, Base)>,
    /// What the save's token binds of the change (`plan_change`).
    pub digest: String,
    /// The relations that Python leaves the unit, though the call does not name them: what it replaces.
    pub kept: Vec<String>,
}

/// What becomes of the relations that the unit has already.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Earlier {
    /// It has none: the unit is new, or its line gets a place for them.
    Never,
    /// They stay beside the new ones.
    Stay,
    /// The call names the whole list, so the others go.
    Go,
}

/// One relation that the new unit states: to another page, or to a unit there or on the note itself.
pub struct Link {
    pub label: String,
    pub path: String,
    pub unit: Option<String>,
}

/// Whether Python writes these links of a line into the header of its page, and not as relations of the line
/// (`observe_memory._liftable_frontmatter_targets`): each one says that the line comes from a source.
pub fn are_citations(links: &[Link], inputs: &Inputs, rules: &Rules) -> bool {
    let is_citation = |link: &Link| {
        let relation = active(&link.label, inputs, rules).and_then(|label| rules.relations.get(label));
        relation.is_some_and(|relation| relation.is_citation) && rules.is_citable(&link.path)
    };
    !links.is_empty() && links.iter().all(is_citation)
}

/// `unit_edges.plan_change`. None for a unit that has no relation and gets none.
pub fn changed(
    store: &Connection,
    note: &Side,
    (anchor, earlier): (&str, Earlier),
    links: &[Link],
    others: &mut Others,
    ids: &mut Ids,
    (actor, reason): (&str, Option<&str>),
) -> Result<Option<Added>, Refusal> {
    // The revision of the pages and of their relations, which the commit compares with the unit's.
    let seen_at = store.query_row("SELECT revision FROM store_mode WHERE id = 1", [], |row| row.get(0))?;
    let was_known = known(store, note, anchor)?;
    require(was_known.is_none() || earlier != Earlier::Never, PageUnported)?;
    if links.is_empty() && was_known.is_none() {
        return Ok(None);
    }
    let (source, units) = match &was_known {
        Some(id) => (id.clone(), Vec::new()),
        None => {
            let id = UnitId(ids.take()?.to_owned());
            (id.clone(), vec![unit_at(note, anchor, id)?])
        }
    };
    let mut change = RelationChange {
        actor: actor.to_owned(),
        reason: reason.map(str::to_owned),
        units,
        seen: vec![source.clone()],
        seen_at,
        ..RelationChange::default()
    };
    let (mut read, mut found, mut wanted, mut targets) =
        (BTreeMap::new(), BTreeMap::<_, UnitId>::new(), BTreeMap::new(), Vec::new());
    for link in links {
        let Link { label, path, unit } = link;
        let label = active(label, others.inputs, others.rules).ok_or_else(|| back(ArgsUnported))?;
        require(others.rules.relations.get(label).is_some_and(|relation| relation.is_addable), ArgsUnported)?;
        // Python orders relations by the text of `repr`, which spells some characters in another way.
        let is_shown = |c: char| c.is_alphanumeric() || c == ' ' || c.is_ascii_graphic() && !matches!(c, '\'' | '\\');
        let mut spelled = path.chars().chain(unit.iter().flat_map(|unit| unit.chars()));
        require(links.len() == 1 || spelled.all(is_shown), ArgsUnported)?;
        let side = if *path == note.path {
            require(unit.is_some(), ArgsUnported)?;
            note
        } else {
            let (side, base) = others.read(path)?;
            read.insert(path.clone(), base.clone());
            side
        };
        let page_ref = side.stored_ref();
        let id = match unit {
            None => None,
            Some(unit) => {
                require(side.at(unit)?.is_some(), NameUnresolved)?;
                require(!is_reserved(store, side, unit)?, PageUnported)?;
                let place = (path.as_str(), unit.as_str());
                Some(match found.entry(place) {
                    Entry::Occupied(before) => before.get().clone(),
                    Entry::Vacant(new) => {
                        let id = match known(store, side, unit)? {
                            Some(id) => {
                                // Another save may relate to this unit in the meantime.
                                change.seen.push(id.clone());
                                id
                            }
                            None => {
                                let id = UnitId(ids.take()?.to_owned());
                                change.units.push(unit_at(side, unit, id.clone())?);
                                id
                            }
                        };
                        new.insert(id).clone()
                    }
                })
            }
        };
        let target = match &id {
            Some(id) => End::Unit(id.clone()),
            None => End::Page { page: page(path)?, page_ref: Some(page_ref.clone()) },
        };
        let (id, whole) = (id.as_ref().map(|id| id.0.as_str()), id.is_none());
        let (own_path, own_ref) = (whole.then_some(path.as_str()), whole.then_some(page_ref.as_str()));
        let key = Key::of([Some(label), id, own_path, own_ref]);
        wanted.insert(shown([Some(label), id, own_path, own_ref]), (label, link, target, key));
        let told = [Some(label), Some(path.as_str()), unit.as_deref(), Some(page_ref.as_str())];
        targets.push(told.map(|part| part.map(str::to_owned)));
    }
    // One page can have two names in the call, and Python's token binds each.
    require(wanted.len() == links.len(), ArgsUnported)?;
    let (mut held, mut last_retired) = (BTreeSet::new(), 0);
    let (mut kept, mut gone) = (Vec::new(), Vec::new());
    if was_known.is_some() {
        let keys: HashSet<&Key> = wanted.values().map(|(.., key)| key).collect();
        for Holds { id, key, end } in holds(store, &source)? {
            if keys.contains(&key) {
                held.insert(key);
            } else if earlier == Earlier::Go {
                let label = key.0[0].clone().unwrap_or_default();
                if others.rules.replacement.relations.contains(&label) {
                    kept.push(format!("The link {label} -> {end} stays: an edit does not remove it."));
                } else {
                    gone.push(id);
                }
            }
        }
        for (.., key) in wanted.values() {
            last_retired = last_retired.max(retired_at(store, &source, key)?);
        }
    }
    change.retired = gone.iter().map(|id| Retirement { id: RelationId(id.clone()), successor: None }).collect();
    gone.sort();
    let mut edges = Vec::new();
    for (label, link, target, key) in wanted.into_values() {
        if held.contains(&key) {
            continue;
        }
        let id = ids.take()?.to_owned();
        change.added.push(Relation {
            id: RelationId(id.clone()),
            source: source.clone(),
            label: label.to_owned(),
            target,
        });
        edges.push(Edge {
            id,
            label: label.to_owned(),
            source: (note.path.clone(), anchor.to_owned()),
            target: (link.path.clone(), link.unit.clone()),
            bound: (Some(note.stored_ref()), None),
        });
    }
    targets.sort_by_key(|target| shown(target.each_ref().map(Option::as_deref)));
    let targets = targets.iter().map(|target| {
        J::Arr(target.iter().map(|part| part.as_ref().map_or(J::Null, J::str)).collect())
    });
    let guards = read.iter().map(|(path, base)| J::Arr(vec![J::str(path), J::str(&base.sha256)]));
    let sealed = J::Arr(vec![
        J::str(&note.path),
        J::str(anchor),
        J::Arr(targets.collect()),
        J::Arr(gone.iter().map(J::str).collect()),
        J::Arr(guards.collect()),
        // The last revision that retired one of these relations.
        J::Int(last_retired),
    ]);
    let digest = hex_digest(dumps(&sealed, COMPACT).as_bytes());
    let reads = read.into_iter().map(|(path, base)| Ok((page(&path)?, base)));
    Ok(Some(Added { change, edges, reads: reads.collect::<Result<_, Refusal>>()?, digest, kept }))
}

/// A relation as its row names it: the label, and the other end by the unit or by the page and its reference
/// (`Relationship.key`).
#[derive(Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
struct Key([Option<String>; 4]);

impl Key {
    fn of(parts: [Option<&str>; 4]) -> Key {
        Key(parts.map(|part| part.map(str::to_owned)))
    }
}

/// A relation that a unit has.
struct Holds {
    id: String,
    key: Key,
    /// Its other end, as Python names it to the caller.
    end: String,
}

/// Every active relation that the unit states, in Python's order (`relationships.outgoing_unit`).
fn holds(store: &Connection, unit: &UnitId) -> Result<Vec<Holds>, Refusal> {
    let mut rows = store.prepare(
        "SELECT r.id, r.relation_type, r.target_unit_id, r.target_page_path, r.target_page_ref, \
           coalesce(t.parent_path || '#' || t.anchor, r.target_page_path) \
         FROM store_relationships r LEFT JOIN store_unit_ids t ON t.id = r.target_unit_id \
         WHERE r.source_unit_id = ?1 AND r.retired_revision IS NULL ORDER BY r.relation_type, r.id",
    )?;
    let holds = rows.query_map([&unit.0], |row| {
        let key = Key([row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?]);
        Ok(Holds { id: row.get(0)?, key, end: row.get(5)? })
    })?;
    let holds = holds.collect::<Result<Vec<_>, _>>()?;
    work::add(holds.len());
    Ok(holds)
}

/// The revision that last took this relation from the unit, or 0 (`relationships.last_retirement`).
fn retired_at(store: &Connection, unit: &UnitId, Key([label, other, page, page_ref]): &Key) -> Result<i64, Refusal> {
    let last = "SELECT coalesce(max(retired_revision), 0) FROM store_relationships \
                WHERE source_unit_id = ?1 AND relation_type = ?2 AND target_unit_id IS ?3 \
                AND target_page_path IS ?4 AND target_page_ref IS ?5 AND retired_revision IS NOT NULL";
    Ok(store.query_row(last, params![unit.0, label, other, page, page_ref], |row| row.get(0))?)
}

/// `repr` of a tuple whose texts have no character that `repr` spells in another way.
fn shown(parts: [Option<&str>; 4]) -> String {
    format!("({})", parts.map(|part| part.map_or("None".to_owned(), |text| format!("'{text}'"))).join(", "))
}

/// The relation that a label of the shipped vocabulary names. None for one of the vault's own and for a retired one.
fn active<'i>(label: &str, inputs: &'i Inputs, rules: &Rules) -> Option<&'i str> {
    let meaning = inputs.relations.meaning(label, SEMANTIC_RELATION)?;
    let is_active = meaning.status == CORE && meaning.replacement.is_none() && meaning.findings.is_empty();
    (is_active && !rules.own_relations.contains_key(label)).then_some(meaning.canonical.as_str())
}

/// The page's unit with this name, for the first time with an identity.
pub fn unit_at(note: &Side, anchor: &str, id: UnitId) -> Result<Unit, Refusal> {
    let place = Placement { page: page(&note.path)?, anchor: anchor.to_owned(), page_ref: Some(note.stored_ref()) };
    Ok(Unit { id, placements: vec![place] })
}

fn page(path: &str) -> Result<PageRef, Refusal> {
    PageRef::new(path).ok_or_else(|| back(PageUnported))
}

/// The identity that the page's unit with this name has, if a relation named it before.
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
    pub direction: Direction,
    pub identity: String,
    /// What an answer says of the relation itself (`RelationFact`).
    pub fact: J,
    /// Why it does not connect the note (`qualify_relation`). Empty where it does.
    pub reasons: Vec<String>,
    /// Whether the note states it, and it connects the note at least as a link does (`qualify_connectivity`).
    pub is_link: bool,
    pub is_generic: bool,
}

impl Said {
    /// `RejectedRelationFact.as_dict`.
    pub fn rejection(&self) -> Option<J> {
        let reasons = J::Arr(self.reasons.iter().map(J::str).collect());
        (!self.reasons.is_empty()).then(|| J::obj([("fact", self.fact.clone()), ("reasons", reasons)]))
    }
}

/// Everything that an answer says of the relations of a note, by direction and identity.
pub struct Relations(pub(crate) Vec<Said>);

impl Relations {
    /// Of the relations that the store holds, and of those that the text of a page has.
    pub fn of<'e>(
        edges: impl Iterator<Item = &'e Edge>,
        stated: Vec<Said>,
        note: &Side,
        others: &mut Others,
    ) -> Result<Relations, Refusal> {
        let mut found = stated;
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
    let canonical = active(&edge.label, others.inputs, rules).ok_or_else(|| back(PageUnported))?;
    let relation = rules.relations.get(canonical).ok_or_else(|| back(PageUnported))?;
    let is_outbound = edge.source.0 == note.path;
    let other = if is_outbound { &edge.target.0 } else { &edge.source.0 };
    let other = if *other == note.path { note } else { others.side(other)? };
    let (source, target) = if is_outbound { (note, other) } else { (other, note) };
    // Python leaves out a relation of a page that has had another id since then, or none.
    let is_bound = |bound: &Option<String>, side: &Side| bound.as_ref().is_none_or(|bound| *bound == side.stored_ref());
    require(is_bound(&edge.bound.0, source) && is_bound(&edge.bound.1, target), PageUnported)?;
    // Of a page without an id only the whole page may be an end.
    require(other.has_id() || is_outbound && edge.target.1.is_none(), PageUnported)?;
    // Python looks whether the replaced page names the note, but only of a page whose status says that it was replaced,
    // which this note's does not (`page::check`).
    let is_replacement = rules.replacement.relations.contains(canonical);
    require(target.is_eligible || !is_replacement || target.path == note.path, PageUnported)?;
    require(other.role != MANIFEST || relation.endpoints.is_none(), PageUnported)?;
    if let Some(ends) = &relation.endpoints {
        entity::joins(store, rules, canonical, (ends, relation.symmetric), source, target)?;
    }
    // A unit cannot relate to itself.
    require(edge.source.0 != edge.target.0 || edge.target.1.as_ref() != Some(&edge.source.1), PageUnported)?;
    let unit = edge.target.1.as_deref().map(|anchor| target.unit(anchor)).transpose()?;
    let fragment = unit.map(|unit| unit.anchor.as_str());
    let place = format!("{}{}", target.path, fragment.map(|name| format!("#{name}")).unwrap_or_default());
    let fact = told(&Fact {
        identity: &edge.id,
        by: source,
        line: None,
        anchor: Some(&edge.source.1),
        kind: &source.unit(&edge.source.1)?.kind,
        label: &edge.label,
        canonical,
        status: CORE,
        relation,
        origin: SEMANTIC_RELATION,
        source: (&source.path, Some(source.reference(Some(&edge.source.1)))),
        target: (&target.path, Some(target.reference(fragment))),
        raw_target: &place,
        reached: Reached {
            status: "resolved",
            path: Some(place.clone()),
            fragment,
            alias: None,
            note_type: Some(&target.note_type),
            unit,
            kind: FILE,
        },
    });
    let is_ineligible = !(source.is_eligible && target.is_eligible);
    let reasons = is_ineligible.then(|| INELIGIBLE.to_owned()).into_iter().chain(relation.unfit.iter().cloned());
    Ok(Said {
        direction: Direction::Outbound,
        identity: edge.id.clone(),
        fact,
        reasons: reasons.collect(),
        is_link: is_outbound && target.is_connectable.ok_or_else(|| back(PageUnported))?,
        is_generic: relation.is_generic,
    })
}

/// One relation, as an answer tells it.
pub struct Fact<'a> {
    pub identity: &'a str,
    /// The page that states it, with the place there.
    pub by: &'a Side,
    pub line: Option<usize>,
    pub anchor: Option<&'a str>,
    pub kind: &'a str,
    pub label: &'a str,
    pub canonical: &'a str,
    /// How the registry knows the label.
    pub status: &'a str,
    pub relation: &'a rules::Relation,
    pub origin: &'a str,
    /// Its ends: a path, and the reference of what is there.
    pub source: (&'a str, Option<String>),
    pub target: (&'a str, Option<String>),
    pub raw_target: &'a str,
    pub reached: Reached<'a>,
}

/// What the text for the page at the other end leads to.
pub struct Reached<'a> {
    pub status: &'a str,
    pub path: Option<String>,
    pub fragment: Option<&'a str>,
    pub alias: Option<&'a str>,
    pub note_type: Option<&'a str>,
    /// The unit that the fragment names.
    pub unit: Option<&'a Named>,
    /// What is there when no unit is.
    pub kind: &'a str,
}

/// `RelationFact.as_dict` of a relation that is in use.
pub fn told(fact: &Fact) -> J {
    let text = |value: Option<&str>| value.map_or(J::Null, J::str);
    let Reached { status, path, fragment, alias, note_type, unit, kind } = &fact.reached;
    // A fragment in a page says whether a unit answers to it.
    let found = fragment.and(*note_type).map(|_| if unit.is_some() { "found" } else { "missing" });
    J::obj([
        ("identity", J::str(fact.identity)),
        ("logical_source_path", J::str(fact.source.0)),
        ("logical_target_path", J::str(fact.target.0)),
        ("raw_target", J::str(fact.raw_target)),
        ("resolved_target_path", text(path.as_deref())),
        ("target_anchor", text(*fragment)),
        ("target_alias", text(*alias)),
        ("authored_path", J::str(&fact.by.path)),
        ("authored_line", fact.line.map_or(J::Null, |line| J::Int(line as i64))),
        ("authored_anchor", text(fact.anchor)),
        ("authored_projects", J::Arr(fact.by.projects.iter().map(|project| J::str(project)).collect())),
        ("authored_page_type", text(Some(fact.by.note_type.as_str()).filter(|name| !name.is_empty()))),
        ("source_kind", J::str(fact.kind)),
        ("target_page_type", text(note_type.filter(|name| !name.is_empty()))),
        ("raw_relation", J::str(fact.label)),
        ("canonical_relation", J::str(fact.canonical)),
        ("family", J::str(&fact.relation.family)),
        ("registry_status", J::str(fact.status)),
        ("origin", J::str(fact.origin)),
        ("authored", J::Bool(true)),
        ("reviewer_accepted", J::Bool(false)),
        ("target_status", J::str(*status)),
        ("registry_instance", J::str(&fact.relation.instance)),
        ("logical_source_ref", text(fact.source.1.as_deref())),
        ("logical_target_ref", text(fact.target.1.as_deref())),
        ("target_unit_status", text(found)),
        ("target_unit_fingerprint", text(unit.map(|unit| unit.fingerprint.as_str()))),
        ("target_kind", J::str(unit.map_or(*kind, |unit| unit.kind.as_str()))),
    ])
}

/// Why a relation to or from a page that is not of the vault's current knowledge connects no note.
pub const INELIGIBLE: &str = "ineligible_target";
/// The kind of a relation's end that is a whole page.
pub const FILE: &str = "file";
/// The role of a page that describes a collection. A relation may take one as its target by a rule of its own.
pub const MANIFEST: &str = "collection";

/// A page that a new note cites, with the text of the link to it.
pub struct Cited {
    pub path: String,
    pub link: String,
}

/// The stored pages with a link, or a name in the header, that can mean a new note with this title at `path`.
pub fn naming(store: &Connection, path: &str, title: &str, inputs: &Inputs) -> Result<BTreeSet<String>, Refusal> {
    let mut keys = path_keys(path, inputs);
    keys.insert(title_key(title));
    keys.extend(keys.iter().map(|key| casefold(key)).collect::<Vec<_>>());
    // A name without brackets has no key.
    let mut found = relating(store, path, title, inputs)?;
    let mut rows = store.prepare("SELECT source_path FROM graph_dependencies WHERE lookup_key = ?")?;
    for key in keys.iter().filter(|key| !key.is_empty()) {
        add(&mut found, rows.query([key])?)?;
    }
    Ok(found)
}
