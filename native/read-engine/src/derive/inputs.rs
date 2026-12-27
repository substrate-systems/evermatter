//! What a page's rows take from outside the page, by name. Python states all of it (`evermatter.save_state_rows`), so a
//! rule that two languages would have to keep in step is kept in one.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard};

use rusqlite::{params, Connection};
use serde::Deserialize;

use super::parse::Grammar;
use super::resolve::name_key;
use super::unicode::{casefold, strip, Version};
use super::{linkify_tables, lineage, media, scopes, stem, units, Derived, Refusal};

#[derive(Deserialize)]
pub struct Inputs {
    pub versions: Versions,
    pub generation: Generation,
    pub note_types: NoteTypes,
    /// The kind of a unit that has no heading.
    pub compact_kind: String,
    /// `semantic_units.MAX_CATEGORIES`: how many categories a unit may have.
    pub max_categories: usize,
    /// `semantic_labels`: the verdict that each folded spelling names.
    pub verdicts: BTreeMap<String, String>,
    /// The frontmatter keys that `structural_frontmatter` keeps.
    pub structural_fields: BTreeSet<String>,
    pub headings: Headings,
    pub relayouts: Relayouts,
    /// The metadata keys a unit's row reports, which this engine holds too; the two must agree.
    pub unit_metadata: Vec<String>,
    pub media: media::Rules,
    pub relations: Relations,
    /// How a page's words say whose sensitivity it takes.
    pub lineage: lineage::Rules,
    pub policy: scopes::Policy,
    pub layout: Layout,
    /// Tags that keep a page out of the review of its connections.
    pub breadth_tags: BTreeSet<String>,
    /// The spellings that name each Entity in prose, by the path of its page.
    pub entity_names: BTreeMap<String, Vec<String>>,
    /// What makes an Entity of a page. None where Python did not state it, or where the vault has several vocabularies.
    #[serde(default)]
    pub entity_types: Option<EntityTypes>,
    /// Markdown files that a link may name though the store does not own them.
    pub loose_files: BTreeSet<String>,
    places: Places,
    trail: Trail,
    /// The paths that were asked for and have no stated place.
    #[serde(skip)]
    pub unplaced: Unplaced,
}

/// Which pages name an Entity (`save_state_entity_names`).
#[derive(Deserialize)]
pub struct EntityTypes {
    /// The folder of all Entities, with its slash, and the folders of the types in it.
    pub prefix: String,
    pub folders: BTreeSet<String>,
    /// The types of an Entity's page.
    pub hubs: BTreeSet<String>,
    /// The words that name a type of Entity, and the case-folded names of the folders.
    pub tokens: BTreeSet<String>,
    pub names: BTreeSet<String>,
    /// The field and its value that keep a page's names out of prose, and the field that names a vocabulary.
    pub skip: (String, String),
    pub scope_field: String,
}

/// What the vault's layout and policy say of the paths that the core asked Python for.
#[derive(Deserialize)]
struct Places {
    /// The places that differ. A number below stands for one of them.
    kinds: Vec<Place>,
    paths: HashMap<String, usize>,
    /// The folders in which saves make pages, whose names are the saves' own.
    made: Folders,
    /// The last row of the audit trail that Python had read. None for a store without one.
    as_of: Option<i64>,
}

/// Which changes since leave something else to state.
#[derive(Deserialize)]
pub struct Trail {
    /// The last row of the audit trail that all of the state is as new as. None for a store without one.
    after: Option<i64>,
    /// The files and the folders, each folder with its slash, that Python reads to state anything here or in a command's
    /// own rules, and the folders in them that it reads for neither.
    read_from: Vec<String>,
    not_from: Vec<String>,
}

/// The most changes since that are looked at. Python states everything anew before the next save.
const MAX_CHANGED: i64 = 64;
const UNREAD: Refusal = Refusal("the store does not answer for a path");

impl Trail {
    /// Whether the changes since leave all of the state as it was.
    pub fn leaves(&self, store: &Connection) -> Derived<bool> {
        let Some(after) = self.after else { return Ok(true) };
        let is_read = |path: &str| {
            let below = |folders: &[String]| folders.iter().any(|folder| path.starts_with(folder.as_str()));
            below(&self.read_from) && !below(&self.not_from)
        };
        let changed = "SELECT a.path, a.from_path, EXISTS (SELECT 1 FROM store_pages s WHERE s.path = a.path) \
                       AND NOT EXISTS (SELECT 1 FROM pages p WHERE p.path = a.path AND p.in_vault = 1) \
                       FROM store_audit a WHERE a.seq > ?1 ORDER BY a.seq LIMIT ?2";
        let mut changed = store.prepare(changed).map_err(|_| UNREAD)?;
        let mut changed = changed.query(params![after, MAX_CHANGED + 1]).map_err(|_| UNREAD)?;
        let mut seen = 0;
        while let Some(row) = changed.next().map_err(|_| UNREAD)? {
            seen += 1;
            let read = (row.get(0), row.get(1), row.get(2));
            let (Ok(path), Ok(from), Ok(is_unlisted)): (_, _, _) = read else { return Err(UNREAD) };
            let (path, from): (Option<String>, Option<String>) = (path, from);
            let Some(path) = path else { return Ok(false) };
            let is_new = is_markdown(&path) && (is_unlisted || is_alone(store, &path)?);
            if is_new || is_read(&path) || from.is_some_and(|from| is_read(&from)) {
                return Ok(false);
            }
        }
        Ok(seen <= MAX_CHANGED)
    }
}

/// Whether the page is the only one in its folder. Such a folder may be new, and Python spells the folder of a later page
/// after one that is there.
fn is_alone(store: &Connection, path: &str) -> Derived<bool> {
    let Some(end) = path.rfind('/') else { return Ok(false) };
    let folder = &path[..=end];
    let alone = "SELECT EXISTS (SELECT 1 FROM store_pages WHERE path = ?1) AND NOT EXISTS \
                 (SELECT 1 FROM store_pages WHERE path > ?2 AND path < ?3 AND path != ?1)";
    let past = format!("{}0", &path[..end]); // '0' is the sign after '/'
    store.query_row(alone, params![path, folder, past], |row| row.get(0)).map_err(|_| UNREAD)
}

/// The paths whose place Python has still to state, and the places that it has given for others since it stated the inputs.
/// A save may not commit with one that is still to state: it went on with `PRESUMED` in its place only to find the others,
/// so that Python is asked once for all of them.
#[derive(Clone, Debug, Default)]
pub struct Unplaced(Arc<Mutex<Open>>);

#[derive(Debug, Default)]
struct Open {
    paths: BTreeSet<String>,
    given: BTreeMap<String, Place>,
}

impl Unplaced {
    fn open(&self) -> MutexGuard<'_, Open> {
        self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    pub fn is_empty(&self) -> bool {
        self.open().paths.is_empty()
    }

    pub fn list(&self) -> Vec<String> {
        self.open().paths.iter().cloned().collect()
    }

    /// Takes the places that Python gives for the paths. Whether everything that went on without them stands: each path has
    /// the place that was presumed. If not, what starts again from `Inputs::with_given` has the right ones.
    pub fn give(&self, places: BTreeMap<String, Place>) -> bool {
        let mut open = self.open();
        let stands = open.paths.iter().all(|path| places.get(path) == Some(&*PRESUMED));
        open.paths.retain(|path| !places.contains_key(path));
        open.given.extend(places);
        stands
    }

    fn presume(&self, path: &str) {
        let mut open = self.open();
        if open.given.get(path) != Some(&*PRESUMED) {
            open.paths.insert(path.to_owned());
        }
    }
}

/// The place of an ordinary note, which most pages have.
static PRESUMED: LazyLock<Place> = LazyLock::new(|| Place {
    in_kb: true,
    in_vault: true,
    admitted: true,
    identified: true,
    walked: true,
    owned: true,
    plain: true,
    graphed: true,
    tier: "read-write".into(),
    placed: true,
    routed: true,
    linkable: true,
    holds_name: true,
    ..Place::default()
});

/// The place of the files below a folder, named with its slash, by their ending. The nearest folder counts.
type Folders = HashMap<String, HashMap<String, usize>>;

fn nearest<'f>(folders: &'f Folders, path: &str) -> Option<&'f usize> {
    let name = path.rfind('/').map_or(0, |at| at + 1);
    let ending = path[name..].rfind('.').map_or("", |at| &path[name + at..]);
    let above = path.rmatch_indices('/').map(|(at, _)| &path[..=at]).chain([""]);
    above.filter_map(|folder| folders.get(folder)?.get(ending)).next()
}

impl Places {
    /// Whether the store had the path when Python read it. A page from before the audit trail has only its row.
    fn had(&self, store: &Connection, path: &str) -> Derived<bool> {
        let Some(as_of) = self.as_of else { return Ok(true) };
        let query = "SELECT COALESCE((SELECT seq <= ?2 FROM store_audit WHERE path = ?1 ORDER BY revision LIMIT 1), \
                     EXISTS (SELECT 1 FROM store_pages WHERE path = ?1))";
        let known = store.query_row(query, params![path, as_of], |row| row.get(0));
        known.map_err(|_| UNREAD)
    }
}

/// The tables and rules that this engine shares with the Python that wrote the rows.
#[derive(Deserialize)]
pub struct Versions {
    pub unicode: Version,
    pub stemmer: String,
    pub linkify: String,
    /// `semantic_index.PARSER_VERSION` and `page_admission.FACTS_VERSION`: the rules that this engine follows.
    pub parser: i64,
    pub admission_facts: i64,
    /// `epistemic_graph.SCHEMA_VERSION`, and the format of its dependency rows.
    pub graph: i64,
    pub dependencies: i64,
}

pub(crate) const PARSER: i64 = 17;
const ADMISSION_FACTS: i64 = 5;
const GRAPH: i64 = 20;
const DEPENDENCIES: i64 = 2;

/// The headings that open a unit of a shipped kind, by both keys that Python looks a heading up by.
#[derive(Deserialize)]
pub struct Headings {
    /// `semantic_blocks.normalize_label`.
    pub written: BTreeSet<String>,
    /// `semantic_language_registry.normalize_label`.
    pub resolved: BTreeSet<String>,
}

/// `relayout_record.Relayouts`: the old paths that the vault's record keeps for a page.
#[derive(Deserialize)]
pub struct Relayouts {
    pub by_id: BTreeMap<String, Vec<String>>,
    pub by_new_path: BTreeMap<String, Vec<String>>,
}

#[derive(Deserialize)]
pub struct Generation {
    pub schema: String,
    pub language_registry: String,
    pub relation_registry: String,
}

/// The note types with a role that decides a row.
#[derive(Deserialize)]
pub struct NoteTypes {
    pub captured_sources: BTreeSet<String>,
    /// The type that a skill page has without naming one.
    pub skill: Option<String>,
    entities: BTreeSet<String>,
    governed_endpoints: BTreeSet<String>,
    /// The fields that give a page of a type its scope, in order; `` is any type that is not listed.
    scopes: BTreeMap<String, Vec<String>>,
}

impl NoteTypes {
    fn key(note_type: &str) -> String {
        casefold(strip(note_type))
    }

    pub fn is_captured_source(&self, note_type: &str) -> bool {
        self.captured_sources.contains(&Self::key(note_type))
    }

    pub fn is_entity(&self, note_type: &str) -> bool {
        self.entities.contains(&Self::key(note_type))
    }

    pub fn is_governed_endpoint(&self, note_type: &str) -> bool {
        self.governed_endpoints.contains(&Self::key(note_type))
    }

    /// Python compares some types as written, and those with a role by their key.
    pub fn scope_fields(&self, note_type: Option<&str>) -> &[String] {
        let listed = note_type.and_then(|note_type| {
            self.scopes.get(note_type).or_else(|| {
                let has_role = self.is_entity(note_type) || self.is_captured_source(note_type);
                self.scopes.get(&Self::key(note_type)).filter(|_| has_role)
            })
        });
        listed.or_else(|| self.scopes.get("")).map_or(&[], Vec::as_slice)
    }
}

/// What the shipped registry makes of a relation.
#[derive(Deserialize)]
pub struct Relations {
    pub core_version: i64,
    pub extension_hash: String,
    /// Each spelling's meaning, by the origin of the edge that holds it.
    meanings: HashMap<String, HashMap<String, Meaning>>,
    /// The keys and aliases that no vocabulary of a vault changes.
    pub labels: BTreeSet<String>,
    /// The frontmatter fields that relate a page, each with its relation and direction, in order.
    pub fields: Vec<(String, String, Direction)>,
    /// The relation of an edge that a name in prose gives.
    pub mention: String,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Direction {
    Forward,
    Reverse,
}

#[derive(Deserialize)]
pub struct Meaning {
    pub canonical: String,
    pub parent: Option<String>,
    pub status: String,
    pub replacement: Option<String>,
    pub findings: Vec<BTreeMap<String, String>>,
}

impl Relations {
    /// None for a spelling that the shipped registry does not hold.
    pub fn meaning(&self, label: &str, origin: &str) -> Option<&Meaning> {
        self.meanings.get(origin)?.get(label)
    }
}

/// How paths stand to the folder that the vault manages.
#[derive(Deserialize)]
pub struct Layout {
    /// The managed folder with its slash; empty where the vault's root is that folder.
    prefix: String,
    /// The folders beside the managed ones where the vault's root is the managed folder.
    outside: BTreeSet<String>,
    /// The first folders that policy reads and does not write.
    curated: BTreeSet<String>,
}

/// `path.lower().endswith(".md")`.
pub fn is_markdown(path: &str) -> bool {
    path.len().checked_sub(3).is_some_and(|at| path.as_bytes()[at..].eq_ignore_ascii_case(b".md"))
}

impl Layout {
    /// Whether the vault's root is the managed folder.
    pub fn is_root(&self) -> bool {
        self.prefix.is_empty()
    }

    /// `kbdir.managed_join`.
    pub fn join(&self, relative: &str) -> String {
        format!("{}{relative}", self.prefix)
    }

    /// `kbdir.managed_split`.
    pub fn split<'p>(&self, path: &'p str) -> Option<&'p str> {
        if !self.prefix.is_empty() {
            return path.strip_prefix(&self.prefix);
        }
        let head = path.split('/').next().unwrap_or(path);
        (!head.starts_with('.') && !self.outside.contains(head)).then_some(path)
    }

    /// `kbdir.managed_relative`.
    pub fn relative<'p>(&self, path: &'p str) -> &'p str {
        path.strip_prefix(&self.prefix).unwrap_or(path)
    }

    /// The text of a link to a page where the vault is above the managed folder, whichever of the two the editor opens.
    pub fn linked<'p>(&self, path: &'p str, is_inside: bool) -> &'p str {
        let page = if is_inside { self.relative(path) } else { path };
        page.strip_suffix(".md").unwrap_or(page)
    }

    /// `sensitivity_lineage._full_path`: whether a path or a lookup key starts with the managed folder. Where the vault's
    /// root is that folder, no text shows it.
    pub fn is_full_path(&self, text: &str) -> bool {
        let folder = self.prefix.strip_suffix('/');
        folder.zip(text.split_once('/')).is_some_and(|(folder, (head, _))| name_key(head) == name_key(folder))
    }

    pub fn is_curated(&self, head: &str) -> bool {
        self.curated.contains(head)
    }

    /// `epistemic_graph._page_rel`: the exact path of a page, with the managed folder and `.md` supplied.
    pub fn page_path(&self, path: &str) -> String {
        let cleaned = strip(path).trim_matches('/');
        if cleaned.is_empty() {
            return String::new();
        }
        let mut out = if cleaned.contains('/') && !cleaned.starts_with(&self.prefix) {
            self.join(cleaned)
        } else {
            cleaned.to_owned()
        };
        if !is_markdown(&out) {
            out.push_str(".md");
        }
        out
    }

    /// `epistemic_graph._file_key`.
    pub fn file_key(&self, path: &str) -> String {
        format!("file:{}", self.page_path(path))
    }
}

/// A path as the vault's layout and policy see it.
#[derive(Clone, Debug, Default, Deserialize, PartialEq)]
pub struct Place {
    pub in_kb: bool,
    pub in_vault: bool,
    /// Whether recall policy lets the page have rows.
    pub admitted: bool,
    /// The lane that holds originals, when the page stands in one.
    pub lane: Option<Lane>,
    /// Whether the page may be a skill's.
    pub skill: bool,
    /// Whether the page may hold an identity.
    pub identified: bool,
    /// Whether the vault's walk reads the page for its links.
    pub walked: bool,
    /// Whether the vault owns the file as a page, Markdown or not.
    pub owned: bool,
    /// Whether nothing about the path alone makes its admission depend on more than the page.
    pub plain: bool,
    /// Whether the graph holds the page.
    pub graphed: bool,
    /// How policy lets a caller use the page.
    pub tier: String,
    /// Whether the path alone lets the page's connections be reviewed.
    pub placed: bool,
    /// Whether the page is a row of a collection, which answers for no unit by its text.
    pub structured: bool,
    /// Whether the page stands where the router of compiled notes selects.
    pub routed: bool,
    /// Whether the page stands where a link to it connects the page that links.
    pub linkable: bool,
    /// Whether the page keeps its name and its title from a new page.
    pub holds_name: bool,
}

impl Place {
    pub fn has_catalogue_rows(&self) -> bool {
        (self.in_kb || self.in_vault) && self.admitted
    }
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Lane {
    Sources,
    Evidence,
}

impl Inputs {
    /// Whether what Python stated is still so. It read some pages for it, and the audit trail names every page that has
    /// changed since. All other pages count as this store has them, but for one that no name table lists.
    pub fn hold(&self, store: &Connection) -> Derived<bool> {
        self.trail.leaves(store)
    }

    /// What the layout and the policy say of a page, stored or made by the save. A path that Python has not placed goes
    /// into `unplaced`, and has the place of an ordinary note until then.
    pub fn place(&self, store: &Connection, path: &str) -> Derived<&Place> {
        Ok(self.stated(store, path)?.unwrap_or_else(|| {
            self.unplaced.presume(path);
            &PRESUMED
        }))
    }

    /// The inputs with the places that Python has given for `unplaced`.
    pub fn with_given(mut self, unplaced: &Unplaced) -> Inputs {
        for (path, place) in &unplaced.open().given {
            self.places.paths.insert(path.clone(), self.places.kinds.len());
            self.places.kinds.push(place.clone());
        }
        self.unplaced = unplaced.clone();
        self
    }

    /// The place of a page if Python stated it, for a reader that can do without.
    pub fn stated(&self, store: &Connection, path: &str) -> Derived<Option<&Place>> {
        let places = &self.places;
        let kind = match places.paths.get(path) {
            None if !places.had(store, path)? => nearest(&places.made, path),
            kind => kind,
        };
        Ok(kind.and_then(|kind| places.kinds.get(*kind)))
    }

    pub fn read(text: &str) -> Result<Inputs, String> {
        let inputs: Inputs = serde_json::from_str(text).map_err(|error| format!("the inputs do not parse: {error}"))?;
        inputs.checked()
    }

    /// Refuses inputs of a Python whose tables differ from this engine's: equal text would give unequal rows.
    pub fn checked(self) -> Result<Inputs, String> {
        let inputs = self;
        for (name, theirs, ours) in [
            ("stemmer", &inputs.versions.stemmer, stem::VERSION),
            ("link matcher", &inputs.versions.linkify, linkify_tables::VERSION),
        ] {
            if theirs != ours {
                return Err(format!("the {name} tables differ: Python has {theirs}, this engine {ours}"));
            }
        }
        for (name, theirs, ours) in [
            ("unit parser", inputs.versions.parser, PARSER),
            ("admission facts", inputs.versions.admission_facts, ADMISSION_FACTS),
            ("graph rows", inputs.versions.graph, GRAPH),
            ("dependency rows", inputs.versions.dependencies, DEPENDENCIES),
        ] {
            if theirs != ours {
                return Err(format!("the rules of the {name} differ: Python has {theirs}, this engine {ours}"));
            }
        }
        if inputs.unit_metadata != units::GOVERNED_KEYS {
            return Err("the unit metadata keys differ from this engine's".into());
        }
        Ok(inputs)
    }

    /// Text in the lanes that hold originals is recorded as it came, so a comment in it attributes nothing.
    pub fn grammar(&self, place: &Place) -> Grammar<'_> {
        Grammar {
            attributes: place.lane.is_none(),
            compact_kind: &self.compact_kind,
            max_categories: self.max_categories,
            read_by_model: &self.media.read_by_model,
            unicode: self.versions.unicode,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A store with one page of notes that a name table lists, whose audit trail has a row for each of `changes`: the
    /// page and the one that it was before.
    fn store(changes: &[(&str, Option<&str>)]) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        let tables = "CREATE TABLE store_pages(path TEXT); CREATE TABLE pages(path TEXT, in_vault INTEGER);
                      CREATE TABLE store_audit(seq INTEGER PRIMARY KEY, path TEXT, from_path TEXT);
                      INSERT INTO store_pages VALUES ('Notes/a.md'), ('Notes/new.md'), ('Notes/map.png'), ('Notes/Bay/b.md');
                      INSERT INTO pages VALUES ('Notes/a.md', 1), ('Notes/Bay/b.md', 1);
                      INSERT INTO store_audit(path) VALUES ('_Schema/before.md');";
        store.execute_batch(tables).unwrap();
        for change in changes {
            store.execute("INSERT INTO store_audit(path, from_path) VALUES (?1, ?2)", *change).unwrap();
        }
        store
    }

    fn leaves(changes: &[(&str, Option<&str>)]) -> bool {
        let folders = |names: &[&str]| names.iter().map(|name| (*name).to_owned()).collect();
        let trail = Trail {
            after: Some(1),
            read_from: folders(&["_Schema/", "Entities/", "Records/"]),
            not_from: folders(&["_Schema/relation-reviews/"]),
        };
        trail.leaves(&store(changes)).unwrap()
    }

    /// Catches a save that keeps what it made for an ordinary note though the page is another, and one that has to begin
    /// again for a page that is what it was taken for.
    #[test]
    fn what_was_made_without_a_place_stands_only_for_an_ordinary_note() {
        let source = Place { lane: Some(Lane::Sources), ..PRESUMED.clone() };
        let given = |path: &str, place: &Place| BTreeMap::from([(path.to_owned(), place.clone())]);
        let unplaced = Unplaced::default();
        unplaced.presume("Notes/a.md");
        assert!(unplaced.give(given("Notes/a.md", &PRESUMED)));
        unplaced.presume("Notes/a.md");
        assert!(unplaced.is_empty(), "it was given, and what was made with it stands");
        unplaced.presume("Sources/b.md");
        assert!(!unplaced.give(given("Notes/a.md", &PRESUMED)));
        assert_eq!(unplaced.list(), ["Sources/b.md"], "nobody gave its place");
        assert!(!unplaced.give(given("Sources/b.md", &source)) && unplaced.is_empty());
        unplaced.presume("Sources/b.md");
        assert!(!unplaced.is_empty(), "a plan that does not have the place that was given");
    }

    /// A second plan that takes the names or the rules of before the other writer's commit is the wrong plan again.
    #[test]
    fn a_state_that_was_read_from_a_changed_page_is_out_of_date() {
        for changed in ["_Schema/kinds.md", "Entities/quokka.md", "Records/count.md"] {
            assert!(!leaves(&[("Notes/a.md", None), (changed, None)]), "{changed}");
        }
        assert!(!leaves(&[("Notes/a.md", Some("Entities/quokka.md"))]), "an Entity that became a note");
        assert!(!leaves(&[("Notes/new.md", None)]), "a page that no name table lists yet");
        assert!(!leaves(&[("Notes/Bay/b.md", None)]), "a folder whose spelling a new page follows");
    }

    /// Handing back every save after any other commit would leave nothing for the core on a busy vault.
    #[test]
    fn changes_that_python_does_not_read_leave_the_state_as_it_is() {
        assert!(leaves(&[]));
        assert!(leaves(&[("Notes/a.md", None), ("Notes/map.png", None), ("Notes/gone.md", None)]));
        assert!(leaves(&[("_Schema/relation-reviews/a.md", None)]));
    }

    #[test]
    fn more_changes_than_are_looked_at_count_as_one_that_matters() {
        let most = usize::try_from(MAX_CHANGED).unwrap();
        assert!(leaves(&vec![("Notes/a.md", None); most]));
        assert!(!leaves(&vec![("Notes/a.md", None); most + 1]));
    }
}
