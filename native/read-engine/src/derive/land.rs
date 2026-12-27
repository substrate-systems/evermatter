//! Where a link lands: on a page, or on the unit of a page that its fragment names.
//!
//! The facts of other pages are an input that grows with the vault. They are read from the store as they are needed,
//! and a page that many links name is read once.

use std::cell::{OnceCell, RefCell};
use std::collections::{BTreeSet, HashMap, HashSet};
use std::rc::Rc;

use rusqlite::{Connection, OptionalExtension};

use super::inputs::{Inputs, Place};
use super::interpret::recognised;
use super::lineage::Stated;
use super::names::quoted;
use super::mentions::Index;
use super::page::{identity, stored_ref, Page};
use super::parse::{self, Reading};
use super::resolve::Names;
use super::stored::Relationship;
use super::text::lines;
use super::unicode::{casefold, is_space, strip};
use super::units::{Form, Unit};
use super::{Derived, Refusal};
use crate::json::J;
use crate::sha256::hex_digest;

/// Every fact outside a page's own bytes and policy that its rows depend on.
pub struct Catalogue<'a> {
    pub(super) store: &'a Connection,
    inputs: &'a Inputs,
    pub names: Names<'a>,
    /// Whether the store holds the old references of units that were given another name.
    has_aliases: bool,
    /// Whether the store numbers the revisions of its pages.
    has_revisions: bool,
    /// Whether the store records relationships between units apart from their text.
    has_relationships: bool,
    targets: RefCell<HashMap<String, Rc<Derived<Option<Target>>>>>,
    /// What another catalogue under the same inputs has read of the pages that links name. See `Read`.
    before: HashMap<String, Read>,
    /// What this one reads of them.
    read: RefCell<HashMap<String, Read>>,
    pub entities: Index,
}

/// A page that a link names, as a catalogue read it: its place, its bytes, their revision, and what they make. A later
/// catalogue takes what they made only if its own store holds the same three.
pub struct Read {
    place: Place,
    body: String,
    revision: Option<i64>,
    target: Rc<Derived<Option<Target>>>,
}

/// The links of one page. What the page itself holds comes from its own reading and not from the store.
pub struct Links<'a, 's> {
    pub page: &'a Page<'a>,
    pub catalogue: &'a Catalogue<'s>,
    own: OnceCell<Rc<Derived<Option<Target>>>>,
}

/// The units of a page that a fragment can name.
pub struct Target {
    stored_ref: Option<String>,
    source: String,
    source_hash: String,
    revision: Option<i64>,
    /// The keys of the units; what they answer to leads to a place in this list.
    units: Vec<String>,
    anchors: Answers,
    /// The anchors and the block names together, a unit once for each.
    names: Answers,
    /// The fingerprints of the units without an anchor.
    fingerprints: Answers,
    /// The same with this revision of the page in them.
    revised: OnceCell<Answers>,
    /// The titles of all headings, in the spelling that a fragment is compared by.
    headings: OnceCell<HashSet<String>>,
}

/// The first unit that answers to a name, and whether another one does too.
type Answers = HashMap<String, (usize, bool)>;

fn answer(answers: &mut Answers, name: &str, unit: usize) {
    match answers.get_mut(name) {
        Some((first, is_shared)) => *is_shared |= *first != unit,
        None => {
            answers.insert(name.to_owned(), (unit, false));
        }
    }
}

/// Where one link leads.
#[derive(Clone, Debug, PartialEq)]
pub struct Landed {
    /// The key of the page.
    pub page: String,
    /// The key of the unit on it that the fragment names.
    pub unit: Option<String>,
    pub is_resolved: bool,
    pub exists: bool,
    /// The fragment and what became of it.
    pub fragment: Option<(String, &'static str)>,
}

impl Landed {
    /// The key of the graph node where the link ends.
    pub fn node(&self) -> &str {
        self.unit.as_ref().unwrap_or(&self.page)
    }

    pub fn kind(&self) -> &'static str {
        if self.exists {
            "file"
        } else {
            "unresolved"
        }
    }

    pub fn details(&self) -> Vec<(String, J)> {
        let resolution = if self.is_resolved { "resolved" } else { "unresolved" };
        let mut out = vec![("target_resolution".to_owned(), J::str(resolution))];
        if let Some((fragment, outcome)) = &self.fragment {
            out.push(("target_fragment".to_owned(), J::str(fragment)));
            out.push(("fragment_resolution".to_owned(), J::str(*outcome)));
        }
        out
    }
}

/// `_split_target_fragment`: a link's text as the page and the fragment it names.
pub fn split_fragment(raw: &str) -> (&str, &str) {
    let text = strip(raw);
    let text = text.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).unwrap_or(text);
    let text = text.split('|').next().unwrap_or(text);
    let (page, fragment) = text.split_once('#').unwrap_or((text, ""));
    (strip(page), strip(fragment))
}

/// `is_unit_anchor_shaped`.
pub fn is_anchor_shaped(fragment: &str) -> bool {
    let bytes = fragment.as_bytes();
    let is_edge = |b: Option<&u8>| b.is_some_and(u8::is_ascii_alphanumeric);
    fragment.starts_with('^')
        || (bytes.len() <= 64
            && is_edge(bytes.first())
            && is_edge(bytes.last())
            && bytes.iter().all(|b| b.is_ascii_alphanumeric() || *b == b'-'))
        || fingerprint(fragment).is_some()
}

/// The hash in `unit-<hash>`.
fn fingerprint(name: &str) -> Option<&str> {
    name.strip_prefix("unit-")
        .filter(|hash| hash.len() == 64 && hash.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')))
}

/// `_candidate_key`: the graph key of a unit where a page holds it.
pub fn unit_key(path: &str, unit: &Unit) -> String {
    let kind = match unit.form {
        Form::Rich => "block",
        Form::Compact => "unit",
    };
    format!("{kind}:{}", &hex_digest(format!("{path}\n{}", unit.key).as_bytes())[..16])
}

/// The spelling in which `_names_a_heading` compares a title and a fragment.
fn title_key(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        if !(is_space(c) || matches!(c, '_' | '-')) {
            out.push(c);
        } else if !out.ends_with(' ') {
            out.push(' ');
        }
    }
    casefold(strip(&out))
}

fn heading_titles(source: &str) -> HashSet<String> {
    let mut titles = HashSet::new();
    let mut in_fence = false;
    for line in lines(source) {
        let line = line.text();
        let start = line.trim_start_matches(is_space);
        if start.starts_with("```") || start.starts_with("~~~") {
            in_fence = !in_fence;
            continue;
        }
        let text = line.trim_start_matches('#');
        let level = line.len() - text.len();
        if !in_fence && (1..=6).contains(&level) && text.starts_with(is_space) {
            titles.insert(title_key(strip(strip(text).trim_end_matches('#'))));
        }
    }
    titles
}

impl Target {
    /// None for a page whose units no reader can name.
    fn new(path: &str, reading: &Reading, revision: Option<i64>, inputs: &Inputs) -> Derived<Option<Target>> {
        let Some(found) = &reading.semantics else { return Ok(None) };
        let mut seen: HashMap<&str, usize> = HashMap::new();
        let (mut units, mut anchors, mut names) = (Vec::new(), Answers::new(), Answers::new());
        let mut fingerprints = Answers::new();
        for (at, unit) in recognised(&found.units, &inputs.headings).into_iter().enumerate() {
            units.push(unit_key(path, unit));
            unit.block_names.iter().for_each(|name| answer(&mut names, name, at));
            if let Some(anchor) = unit.anchor.as_deref().filter(|anchor| !anchor.is_empty()) {
                answer(&mut anchors, anchor, at);
                answer(&mut names, anchor, at);
                continue;
            }
            let count = seen.entry(&unit.identity.signature).or_default();
            *count += 1;
            if let Some(hash) = unit.identity.fingerprints.get(*count - 1) {
                answer(&mut fingerprints, hash, at);
            }
        }
        Ok(Some(Target {
            stored_ref: stored_ref(&identity(reading.stored_fields())?),
            source_hash: hex_digest(reading.stored.as_bytes()),
            source: reading.stored.clone(),
            revision,
            units,
            anchors,
            names,
            fingerprints,
            revised: OnceCell::new(),
            headings: OnceCell::new(),
        }))
    }

    /// `resolve_fragment` and `_fragment_outcome`: the unit that the fragment names, or why it names none.
    fn land(&self, fragment: &str) -> Derived<Result<&str, &'static str>> {
        let bare = fragment.strip_prefix('#').unwrap_or(fragment);
        let name = bare.strip_prefix('^').unwrap_or(bare);
        if bare.starts_with('^') {
            match self.names.get(name) {
                Some(&(unit, false)) => return Ok(Ok(&self.units[unit])),
                Some(_) => return Ok(Err("ambiguous")),
                None => {}
            }
        }
        let anchored = self.anchors.get(name).copied();
        let mut found = anchored.filter(|(_, is_shared)| !is_shared);
        if let Some(sought) = fingerprint(name).filter(|_| !self.fingerprints.is_empty()) {
            let Some(revision) = self.revision else {
                return Err(Refusal("a link to a unit by its revision, in a store without revisions"));
            };
            let revised = self.revised.get_or_init(|| {
                let revised = |hash: &str| hex_digest(format!("{hash}\0{}\0{revision}", self.source_hash).as_bytes());
                self.fingerprints.iter().map(|(hash, &unit)| (revised(hash), unit)).collect()
            });
            found = match (found, revised.get(sought).copied()) {
                (Some((unit, _)), Some(_)) => Some((unit, true)),
                (None, None) => self.fingerprints.get(sought).copied(),
                (known, other) => known.or(other),
            };
        }
        Ok(match found {
            Some((unit, false)) => Ok(&self.units[unit]),
            None if anchored.is_none() => Err(self.missing(fragment)),
            _ => Err("ambiguous"),
        })
    }

    fn missing(&self, fragment: &str) -> &'static str {
        let names_a_heading =
            || self.headings.get_or_init(|| heading_titles(&self.source)).contains(&title_key(fragment));
        if !is_anchor_shaped(fragment) || names_a_heading() {
            "not_unit"
        } else {
            "missing"
        }
    }
}

const UNREAD: Refusal = Refusal("the store does not answer for a link's target");
const UNREAD_RELATIONSHIPS: Refusal = Refusal("the store does not answer for a page's relationships");

impl<'a> Catalogue<'a> {
    pub fn load(store: &'a Connection, inputs: &'a Inputs) -> rusqlite::Result<Catalogue<'a>> {
        Catalogue::over(store, inputs, Index::new(&inputs.entity_names))
    }

    pub fn over(store: &'a Connection, inputs: &'a Inputs, entities: Index) -> rusqlite::Result<Catalogue<'a>> {
        let holds = |query: &str| Ok::<_, rusqlite::Error>(store.query_row(query, [], |_| Ok(())).optional()?.is_some());
        Ok(Catalogue {
            store,
            inputs,
            names: Names::over(store)?,
            has_aliases: holds("SELECT 1 FROM sqlite_master WHERE name = 'store_unit_aliases'")?,
            has_revisions: holds("SELECT 1 FROM pragma_table_info('store_pages') WHERE name = 'revision'")?,
            has_relationships: holds("SELECT 1 FROM sqlite_master WHERE name = 'store_relationships'")?,
            targets: RefCell::default(),
            before: HashMap::new(),
            read: RefCell::default(),
            entities,
        })
    }

    /// The catalogue with the pages that another one has `read`, under the same inputs but for the names of the Entities.
    pub fn with_read(self, read: HashMap<String, Read>) -> Catalogue<'a> {
        Catalogue { before: read, ..self }
    }

    pub fn into_read(self) -> HashMap<String, Read> {
        self.read.into_inner()
    }

    /// The page's own relationships that the store records apart from its text: the graph edges of them, and the relation
    /// and target page of each that holds.
    pub(super) fn recorded(&self, path: &str) -> Derived<(Vec<Stated>, Vec<(String, String)>)> {
        if !self.has_relationships {
            return Ok(Default::default());
        }
        let edges = "SELECT src_key, dst_key, dst_page_key, COALESCE(NULLIF(relation_type, ''), raw_relation), \
                     json_extract(metadata, '$.raw_target') FROM graph_edges \
                     WHERE source_path = ?1 AND edge_key LIKE 'stored:%'";
        let relationships = "SELECT r.relation_type, COALESCE(dst.parent_path, r.target_page_path) \
                             FROM store_unit_ids src JOIN store_relationships r \
                             ON r.source_unit_id = src.id AND r.retired_revision IS NULL \
                             LEFT JOIN store_unit_ids dst ON dst.id = r.target_unit_id WHERE src.parent_path = ?1";
        let read = || {
            let mut edges = self.store.prepare(edges)?;
            let edges = edges.query_map([path], |row| {
                Ok(Stated {
                    source: row.get(0)?,
                    target: row.get(1)?,
                    target_page: row.get(2)?,
                    relation: row.get::<_, Option<String>>(3)?.unwrap_or_default(),
                    raw_target: row.get(4)?,
                })
            })?;
            let mut relationships = self.store.prepare(relationships)?;
            let relationships = relationships.query_map([path], |row| Ok((row.get(0)?, row.get(1)?)))?;
            Ok::<_, rusqlite::Error>((edges.collect::<Result<_, _>>()?, relationships.collect::<Result<_, _>>()?))
        };
        read().map_err(|_| UNREAD_RELATIONSHIPS)
    }

    /// The relationships that stand from units of the page while it has the identity `stored_ref`, in Python's order.
    pub(super) fn relationships(&self, path: &str, stored_ref: &str) -> Derived<Vec<Relationship>> {
        if !self.has_relationships {
            return Ok(Vec::new());
        }
        let query = "SELECT r.id, r.relation_type, src.anchor, COALESCE(dst.parent_path, r.target_page_path), \
                     CASE WHEN dst.id IS NULL THEN r.target_page_ref ELSE dst.parent_ref END, dst.anchor \
                     FROM store_unit_ids src JOIN store_relationships r \
                     ON r.source_unit_id = src.id AND r.retired_revision IS NULL \
                     LEFT JOIN store_unit_ids dst ON dst.id = r.target_unit_id \
                     WHERE src.parent_path = ?1 AND src.parent_ref = ?2 ORDER BY src.id, r.relation_type, r.id";
        let read = || {
            let mut statement = self.store.prepare(query)?;
            let rows = statement.query_map([path, stored_ref], |row| {
                Ok(Relationship {
                    id: row.get(0)?,
                    relation: row.get(1)?,
                    source: row.get(2)?,
                    target_path: row.get(3)?,
                    target_ref: row.get(4)?,
                    target: row.get(5)?,
                })
            })?;
            rows.collect::<rusqlite::Result<_>>()
        };
        read().map_err(|_| UNREAD_RELATIONSHIPS)
    }

    /// The classes that the store has proven for these bytes of the page, and the generation of the proof. They come from
    /// every item that the page builds on, so no page's bytes give them.
    pub fn classes(&self, path: &str, source_hash: &str) -> Derived<(BTreeSet<String>, i64)> {
        let query = "SELECT i.generation, s.class FROM sensitivity_items i \
                     LEFT JOIN sensitivity_support s ON s.item_id = i.item_id \
                     WHERE i.key = ?1 AND i.content = ?2 AND NOT EXISTS(SELECT 1 FROM sensitivity_owed WHERE key = ?1)";
        let read = || {
            let mut statement = self.store.prepare(query)?;
            let rows = statement.query_map([path, source_hash], |row| Ok((row.get(0)?, row.get::<_, Option<String>>(1)?)))?;
            rows.collect::<rusqlite::Result<Vec<(i64, _)>>>()
        };
        let rows = read().map_err(|_| Refusal("the store does not answer for a page's sensitivity"))?;
        let generation = rows.first().ok_or(Refusal("a page whose sensitivity the store has not proven"))?.0;
        Ok((rows.into_iter().filter_map(|(_, class)| class).collect(), generation))
    }

    /// The stored bytes of a page.
    pub fn body(&self, path: &str) -> Derived<Option<Vec<u8>>> {
        let query = "SELECT body FROM store_pages WHERE path = ?1";
        let body = self.store.query_row(query, [path], |row| Ok(row.get_ref(0)?.as_bytes()?.to_vec())).optional();
        body.map_err(|_| Refusal("the store does not answer for a page's bytes"))
    }

    fn is_stored(&self, path: &str) -> Derived<bool> {
        let row = self.store.query_row("SELECT 1 FROM store_pages WHERE path = ?1", [path], |_| Ok(())).optional();
        Ok(row.map_err(|_| UNREAD)?.is_some())
    }

    fn read(&self, path: &str) -> Rc<Derived<Option<Target>>> {
        self.taken(path).unwrap_or_else(|refusal| Rc::new(Err(refusal)))
    }

    fn taken(&self, path: &str) -> Derived<Rc<Derived<Option<Target>>>> {
        let query = if self.has_revisions {
            "SELECT body, revision FROM store_pages WHERE path = ?1"
        } else {
            "SELECT body, NULL FROM store_pages WHERE path = ?1"
        };
        let row = self.store.query_row(query, [path], |row| {
            Ok((row.get_ref(0)?.as_bytes()?.to_vec(), row.get::<_, Option<i64>>(1)?))
        });
        let found = row.optional().map_err(|_| UNREAD)?;
        let found = found.and_then(|(body, revision)| Some((String::from_utf8(body).ok()?, revision)));
        let Some((body, revision)) = found else { return Ok(Rc::new(Ok(None))) };
        let place = self.inputs.place(self.store, path)?;
        if place.structured {
            return Ok(Rc::new(Ok(None)));
        }
        let before = self.before.get(path);
        if let Some(read) = before.filter(|read| read.body == body && read.revision == revision && read.place == *place) {
            return Ok(read.target.clone());
        }
        let reading = parse::read(body.clone(), self.inputs.grammar(place))?;
        let target = Rc::new(Target::new(path, &reading, revision, self.inputs));
        let read = Read { place: place.clone(), body, revision, target: target.clone() };
        self.read.borrow_mut().insert(path.to_owned(), read);
        Ok(target)
    }

    fn target(&self, path: &str) -> Rc<Derived<Option<Target>>> {
        if let Some(target) = self.targets.borrow().get(path) {
            return target.clone();
        }
        let target = self.read(path);
        self.targets.borrow_mut().insert(path.to_owned(), target.clone());
        target
    }

    /// The number of the stored page's last revision, in a store that counts them.
    fn revision(&self, path: &str) -> Derived<Option<i64>> {
        if !self.has_revisions {
            return Ok(None);
        }
        let query = "SELECT revision FROM store_pages WHERE path = ?1";
        self.store.query_row(query, [path], |row| row.get(0)).optional().map_err(|_| UNREAD)
    }

    /// A unit that was given another name still answers to its old one, by a table that this code does not read.
    fn refuse_alias(&self, target: &Target, fragment: &str) -> Derived<()> {
        if !self.has_aliases || !is_anchor_shaped(fragment) {
            return Ok(());
        }
        let name = format!("#{}", quoted(fragment.strip_prefix('^').unwrap_or(fragment)));
        let (query, name) = match &target.stored_ref {
            Some(stored) => ("SELECT 1 FROM store_unit_aliases WHERE old_ref = ?1", format!("{stored}{name}")),
            None => ("SELECT 1 FROM store_unit_aliases WHERE substr(old_ref, -length(?1)) = ?1", name),
        };
        let alias = self.store.query_row(query, [name], |_| Ok(())).optional();
        if alias.map_err(|_| Refusal("the store does not answer for a unit's old names"))?.is_some() {
            return Err(Refusal("a link to a unit by a name that it had"));
        }
        Ok(())
    }
}

impl<'a, 's> Links<'a, 's> {
    pub fn new(page: &'a Page<'a>, catalogue: &'a Catalogue<'s>) -> Links<'a, 's> {
        Links { page, catalogue, own: OnceCell::new() }
    }

    fn target(&self, path: &str) -> Rc<Derived<Option<Target>>> {
        if path != self.page.path {
            return self.catalogue.target(path);
        }
        let read = || {
            if self.page.place.structured {
                return Ok(None);
            }
            Target::new(path, self.page.reading, self.catalogue.revision(path)?, self.page.inputs)
        };
        self.own.get_or_init(|| Rc::new(read())).clone()
    }

    /// The key of the unit on the page at `path` that has this name.
    pub fn unit_at(&self, path: &str, anchor: &str) -> Derived<Option<String>> {
        match self.target(path).as_ref() {
            Err(refusal) => Err(*refusal),
            Ok(None) => Ok(None),
            Ok(Some(target)) => Ok(target.land(anchor)?.ok().map(str::to_owned)),
        }
    }

    /// `_link_target`: where the link `raw` on the page lands. None for a link that names nothing.
    pub fn land(&self, raw: &str) -> Derived<Option<Landed>> {
        let (inputs, catalogue) = (self.page.inputs, self.catalogue);
        let layout = &inputs.layout;
        let (target, fragment) = split_fragment(raw);
        let target = if target.is_empty() && !fragment.is_empty() { self.page.path } else { target };
        let destination = catalogue.names.resolve(target, layout)?;
        if destination.key.is_empty() {
            return Ok(None);
        }
        let path = layout.page_path(&destination.key);
        let is_loose = inputs.loose_files.contains(&path);
        let mut landed = Landed {
            page: format!("file:{path}"),
            unit: None,
            is_resolved: destination.is_page,
            exists: is_loose || path == self.page.path || catalogue.is_stored(&path)?,
            fragment: None,
        };
        if fragment.is_empty() {
            return Ok(Some(landed));
        }
        let outcome = if !destination.is_page {
            if catalogue.names.is_known(target, layout)? {
                "ambiguous"
            } else if is_anchor_shaped(fragment) {
                "missing"
            } else {
                "not_unit"
            }
        } else if is_loose {
            return Err(Refusal("a link into a file that the store does not hold"));
        } else {
            match self.target(&path).as_ref() {
                Err(refusal) => return Err(*refusal),
                Ok(None) => "missing",
                Ok(Some(target)) => {
                    catalogue.refuse_alias(target, fragment)?;
                    match target.land(fragment)? {
                        Ok(key) => {
                            landed.unit = Some(key.to_owned());
                            "unit"
                        }
                        Err(outcome) => outcome,
                    }
                }
            }
        };
        landed.fragment = Some((fragment.to_owned(), outcome));
        Ok(Some(landed))
    }
}
