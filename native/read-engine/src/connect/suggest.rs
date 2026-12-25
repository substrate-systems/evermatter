//! `suggest-relations`: the relations that a page, or a draft that is not saved yet, may state
//! (`epistemic_graph.suggest_relations`). It proposes, and writes nothing.

use std::collections::{HashMap, HashSet};
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::Value;

use crate::fold;
use crate::held::Root;
use crate::json::J;
use crate::protocol::{Reason, Record, Request};
use crate::read::{self, Reader};
use crate::search;
use crate::search::links::Links;
use crate::search::pages::Pages;
use crate::search::words;
use crate::store::Window;

use super::candidates::{self, Candidate};
use super::proximity;
use super::structural::{self, View};
use super::{entity, record, Admitted, Given, Lookup, Noting};

/// The `relation_suggest` part of a request's `state` (`read_engine_relation_suggest_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// The files that the vocabularies were read from: those of the `search` part, or the two are of different times.
    overlays: Value,
    /// `relation_queue.UNSTATED_RELATION_ROUTE`.
    unstated: String,
    /// What a reply says to a caller who asks for the suggestions of a model.
    model_warning: String,
    eligible: Eligible,
    graph: structural::Config,
    menu: Menu,
    nearest: proximity::Config,
}

/// What makes a page one that the relation queue reviews (`activation.is_eligible_governed_page`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Eligible {
    /// The types of such a page.
    types: HashSet<String>,
    /// The statuses of a page that is not current.
    settled: HashSet<String>,
}

/// The relations that can stand between two pages (`relation_options.ranked_options`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Menu {
    /// The most options of one candidate.
    most: usize,
    /// The role of each type of page. A type can have none.
    roles: HashMap<String, Option<String>>,
    /// The role of the pages that have an entity type, the field that holds it, and the type that each name stands for.
    entity: String,
    entity_field: String,
    entity_names: HashMap<String, String>,
    entity_folders: HashMap<String, String>,
    entity_folder_tokens: HashMap<String, String>,
    /// The kinds of page that each word for an end of a relation names.
    tokens: HashMap<String, HashSet<String>>,
    /// In the order of the registry.
    relations: Vec<Relation>,
    /// A relation can be tied to the subjects of a page, which then comes first: whether one is for certain, or may be
    /// by the file at this path, and the fields that give a page its subjects.
    tied: bool,
    ties: String,
    tie_fields: Vec<String>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Relation {
    /// The option as the reply shows it.
    option: String,
    fallback: bool,
    /// The relation names its ends itself, and not only the relation that it extends.
    own: bool,
    /// What the ends of the relation can be, and the words of them that name a page by its own type or role.
    sides: Option<[Vec<String>; 2]>,
    named: Option<[Vec<String>; 2]>,
    symmetric: bool,
    /// The relation holds only between some pages, which is not ported.
    scoped: bool,
}

pub struct Asked {
    config: Config,
    of: Of,
    limit: i64,
    model: bool,
}

enum Of {
    Page(String),
    Draft { title: String, body: String },
}

pub fn asked(request: &Request, given: &Given) -> Result<Asked, Reason> {
    given.only(&["path", "draft_title", "draft_body", "limit", "include_model_suggestions"])?;
    let config = request.state.get("relation_suggest").and_then(|sent| Config::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    if given.state.overlays != config.overlays {
        return Err(Reason::RegistrySkew);
    }
    let text = |name| Ok(given.text(name)?.unwrap_or_default());
    let (path, title, body) = (text("path")?, text("draft_title")?, text("draft_body")?);
    // Every whole number is a limit here: one below 1 leaves nothing.
    let limit = given.value("limit")?.as_i64().ok_or(Reason::ArgsUnported)?;
    let model = given.value("include_model_suggestions")?.as_bool().ok_or(Reason::ArgsUnported)?;
    let of = if path.is_empty() { Of::Draft { title, body } } else { Of::Page(path) };
    Ok(Asked { config, of, limit, model })
}

impl Asked {
    /// Opens the vectors that the answer needs, before the store: the store's log then names every page that changed
    /// after them. None for a draft, and where the worker compares no vectors.
    pub fn vectors<'a>(&self, admitted: &'a Admitted, window: &mut Window) -> Result<Option<&'a Path>, Reason> {
        let nearest = &self.config.nearest;
        if matches!(self.of, Of::Draft { .. }) || nearest.off {
            return Ok(None);
        }
        let vectors = admitted.search.vectors.as_ref().filter(|vectors| nearest.ready && !vectors.unchecked);
        let name = Path::new(&vectors.ok_or(Reason::VectorLane)?.sidecar.file);
        if !window.granted(name) {
            return Err(Reason::VectorLane);
        }
        window.read(name)?;
        Ok(Some(name))
    }
}

pub fn serve(noting: &Noting, admitted: &Admitted, asked: &Asked, sidecar: Option<&Connection>) -> Result<(J, Vec<Record>), Reason> {
    let reader: &Reader = noting;
    search::whole(reader, &admitted.search)?;
    let pages = admitted.search.pages(reader);
    let Asked { config, of, .. } = asked;
    let links = Links::new(reader, pages.silence()?, pages.behind()?, pages.passages).with_files();
    let mut view = View::new(reader, &pages, &config.graph, &admitted.search.units);
    let mut page = None;
    let found = match of {
        Of::Page(named) => {
            let path = path(reader, admitted, named)?;
            // A page that recall leaves out proposes nothing, and neither does a name that no page has.
            let found = if reader.stored(&path)? && pages.recalled(&path)? {
                of_page(&mut view, &links, admitted, asked, sidecar, &path)?
            } else {
                Vec::new()
            };
            page = Some(path);
            found
        }
        Of::Draft { title, body } => {
            let from = format!("draft:{}", if title.is_empty() { "untitled" } else { title });
            let found = candidates::of_links(&links, &from, false, body)?;
            if !found.is_empty() {
                no_page(reader, &from)?;
            }
            found
        }
    };
    let mut speaking = Vec::new();
    for candidate in found {
        if speaks(&pages, &candidate)? {
            // One that the limit or a relation with a meaning leaves out decides about the others too.
            for path in [&candidate.to].into_iter().chain(&candidate.named) {
                if reader.stored(path)? {
                    noting.decides(path);
                }
            }
            speaking.push(candidate);
        }
    }
    if let Some(path) = &page {
        speaking = unsettled(&mut view, path, speaking)?;
    }
    let proposed = candidates::first_of_each(speaking, asked.limit);
    if let Some(path) = page.as_ref().filter(|_| !proposed.is_empty()) {
        // The reviews that the relation queue holds open for such a page are not ported.
        if reviewed(&pages, path, &config.eligible)? {
            return Err(Reason::NotPorted);
        }
    }
    let root = Root::open(Path::new(&reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
    for path in page.iter().chain(proposed.iter().map(|candidate| &candidate.to)) {
        plain(&root, path)?;
    }
    let mut records = Vec::new();
    let mut shown = Vec::new();
    let mut menus = Menus { reader, pages: &pages, menu: &config.menu, kinds: HashMap::new(), held: HashMap::new() };
    for candidate in proposed {
        // A draft has no page, so no relation is known to fit it.
        let bare = match &candidate.relation {
            None => true,
            Some(label) => config.graph.spelling(label)?.bare,
        };
        let options = if bare && page.is_some() { menus.between(&candidate.from, &candidate.to)? } else { Vec::new() };
        let entry = entry(&candidate, bare.then_some(options), config)?;
        for path in page.iter().chain([&candidate.to]).chain(&candidate.named) {
            records.push(record(reader, path, &entry)?);
        }
        shown.push(entry);
    }
    let shown = J::Arr(shown);
    if let Some(path) = &page {
        // That the page proposes nothing tells of it too.
        if records.is_empty() && reader.stored(path)? {
            records.push(record(reader, path, &shown)?);
        }
    }
    let warnings = if asked.model { vec![J::str(&config.model_warning)] } else { Vec::new() };
    let reply = J::obj([
        ("candidates", shown),
        ("warnings", J::Arr(warnings)),
        ("model_suggestions_available", J::Bool(false)),
        ("mutated", J::Bool(false)),
    ]);
    Ok((reply, records))
}

/// The path of the page that `named` names, or the one that Python looks for when it names none.
fn path(reader: &Reader, admitted: &Admitted, named: &str) -> Result<String, Reason> {
    let path = Lookup { reader, deadline: admitted.deadline }.page(named)?;
    let state = reader.state;
    let prefix = state.vault.managed_prefix.as_str();
    if path.starts_with('/') || path.ends_with('/') {
        return Err(Reason::NameUnresolved);
    }
    // `_page_rel`
    let placed = if path.contains('/') && !path.starts_with(prefix) { format!("{prefix}{path}") } else { path };
    let ending = placed.get(placed.len().saturating_sub(3)..).is_some_and(|ending| ending.eq_ignore_ascii_case(".md"));
    let path = if ending { placed } else { placed + ".md" };
    if reader.stored(&path)? {
        // A page of a collection has parts in files that the store does not hold.
        let plain = path.starts_with(prefix) && read::served_path(&path, state);
        return if plain { Ok(path) } else { Err(Reason::PageUnported) };
    }
    let root = Root::open(Path::new(&state.vault.root)).map_err(|_| Reason::VaultLayout)?;
    if root.look(&path).is_err_and(|error| absent(&error)) { Ok(path) } else { Err(Reason::NameUnresolved) }
}

/// Refuses a page whose file is reached by a link or a mount, or has a second name. The store alone may have a page whose
/// file is still to be written.
pub fn plain(root: &Root, path: &str) -> Result<(), Reason> {
    match root.look(path) {
        Ok(found) if found.is_file() && found.nlink() == 1 => Ok(()),
        Err(error) if absent(&error) => Ok(()),
        _ => Err(Reason::VaultLayout),
    }
}

/// Nothing stands at the path, and no link or mount on the way to it hides what does.
fn absent(error: &std::io::Error) -> bool {
    matches!(error.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR))
}

/// The candidates of a stored page, in the order of Python's makers.
fn of_page(
    view: &mut View,
    links: &Links,
    admitted: &Admitted,
    asked: &Asked,
    sidecar: Option<&Connection>,
    path: &str,
) -> Result<Vec<Candidate>, Reason> {
    let (body, _) = view.pages.body(path)?;
    let header = view.reader.stored_frontmatter(path)?.ok_or(Reason::PageUnported)?;
    let graph = view.config;
    let mut found = view.structural(path)?;
    found.extend(candidates::of_links(links, path, true, &body)?);
    found.extend(candidates::of_header(links, path, &header, &graph.field, &graph.sources)?);
    found.extend(view.shared_sources(path)?);
    if let (Some(vectors), Some(sidecar)) = (&admitted.search.vectors, sidecar) {
        found.extend(proximity::of_page(view.reader, view.pages, &asked.config.nearest, vectors, sidecar, path, &body)?);
    }
    Ok(found)
}

/// `_without_settled_generics`: a relation with a meaning of its own leaves nothing to say for a plain one.
fn unsettled(view: &mut View, path: &str, mut found: Vec<Candidate>) -> Result<Vec<Candidate>, Reason> {
    let mut bare = Vec::new();
    for candidate in &found {
        bare.push(match &candidate.relation {
            None => true,
            Some(label) => view.config.spelling(label)?.bare,
        });
    }
    if bare.contains(&true) {
        let joined = view.joined(path)?;
        let mut bare = bare.into_iter();
        found.retain(|candidate| !(bare.next() == Some(true) && joined.contains(&candidate.to)));
    }
    Ok(found)
}

/// Whether the relation queue can hold reviews of the page. Only a page that is surely none of its own says no.
fn reviewed(pages: &Pages, path: &str, eligible: &Eligible) -> Result<bool, Reason> {
    let facts = pages.facts(path)?;
    let governed = match &facts.page_type {
        None => false,
        Some(written) => eligible.types.contains(&folded(written)?),
    };
    let settled = facts.status.as_ref().is_some_and(|status| eligible.settled.contains(status.trim_matches(' ')));
    Ok(governed && !settled)
}

/// `activation.normalized_page_type`.
fn folded(written: &str) -> Result<String, Reason> {
    if words::portable(written) { fold::casefold(read::py_strip(written)).ok_or(Reason::PageUnported) } else { Err(Reason::PageUnported) }
}

/// The relations that fit between two pages, each asked for once.
pub struct Menus<'a> {
    pub(crate) reader: &'a Reader<'a>,
    pub(crate) pages: &'a Pages<'a>,
    pub(crate) menu: &'a Menu,
    pub(crate) kinds: HashMap<String, Option<Kind>>,
    pub(crate) held: HashMap<(Kind, Kind), Vec<J>>,
}

/// What a page is for the ends of a relation: its role, with the entity type after a stroke. None for a page whose type
/// no registry has.
pub(crate) type Kind = Option<String>;

impl Menus<'_> {
    /// `relation_queue.RelationFit.options`.
    pub fn between(&mut self, from: &str, to: &str) -> Result<Vec<J>, Reason> {
        let (Some(subject), Some(object)) = (self.kind(from)?, self.kind(to)?) else { return Ok(Vec::new()) };
        self.untied(from)?;
        let key = (subject, object);
        if !self.held.contains_key(&key) {
            let options = self.menu.options(key.0.as_deref(), key.1.as_deref())?;
            self.held.insert(key.clone(), options);
        }
        Ok(self.held[&key].clone())
    }

    /// The kind of the page at `path`, or None when recall has no such page.
    fn kind(&mut self, path: &str) -> Result<Option<Kind>, Reason> {
        if let Some(known) = self.kinds.get(path) {
            return Ok(known.clone());
        }
        let kind = if self.reader.stored(path)? && self.pages.recalled(path)? { Some(self.read(path)?) } else { None };
        self.kinds.insert(path.to_owned(), kind.clone());
        Ok(kind)
    }

    fn read(&self, path: &str) -> Result<Kind, Reason> {
        let Some(written) = &self.pages.facts(path)?.page_type else { return Ok(None) };
        let Some(Some(role)) = self.menu.roles.get(&folded(written)?) else { return Ok(None) };
        if *role != self.menu.entity {
            return Ok(Some(role.clone()));
        }
        let header = self.reader.stored_frontmatter(path)?.ok_or(Reason::PageUnported)?;
        let named = match header.get(&self.menu.entity_field) {
            None | Some(Value::Null) => None,
            Some(Value::String(named)) => Some(named).filter(|named| !named.is_empty()),
            Some(_) => return Err(Reason::PageUnported),
        };
        let id = match named {
            None => None,
            Some(named) => self.menu.entity_type(named)?,
        };
        Ok(Some(id.map_or_else(|| role.clone(), |id| format!("{role}/{id}"))))
    }

    /// Refuses a page to whose subjects a relation may be tied.
    fn untied(&self, path: &str) -> Result<(), Reason> {
        if !self.menu.tied && !self.reader.stored(&self.menu.ties)? {
            return Ok(());
        }
        let header = self.reader.stored_frontmatter(path)?.ok_or(Reason::PageUnported)?;
        let subject = |field: &String| header.get(field).is_some_and(|value| !value.is_null());
        if self.menu.tie_fields.iter().any(subject) { Err(Reason::PageUnported) } else { Ok(()) }
    }
}

impl Menu {
    /// `EntityTypeRegistry.resolve`.
    fn entity_type(&self, named: &str) -> Result<Option<&String>, Reason> {
        let token = entity::token(named);
        if let Some(id) = self.entity_names.get(&token) {
            return Ok(Some(id));
        }
        let folder = fold::casefold(read::py_strip(named)).ok_or(Reason::PageUnported)?;
        Ok(self.entity_folders.get(&folder).or_else(|| self.entity_folder_tokens.get(&token)))
    }

    /// The first relations that fit between a page of the kind `subject` and one of the kind `object`, best first.
    fn options(&self, subject: Option<&str>, object: Option<&str>) -> Result<Vec<J>, Reason> {
        let mut fitting = Vec::new();
        for relation in &self.relations {
            let tier = match &relation.sides {
                None => 2,
                Some(sides) => match self.firmness(relation, sides, subject, object) {
                    None => continue,
                    // The ends of the relation that this one extends name the pages no more firmly than a wildcard.
                    Some(tier) => if relation.own { tier } else { 1 },
                },
            };
            if relation.scoped {
                return Err(Reason::PageUnported);
            }
            fitting.push((relation.fallback, tier, relation));
        }
        fitting.sort_by_key(|(fallback, tier, _)| (*fallback, *tier));
        let read = |(.., relation): (bool, u8, &Relation)| serde_json::from_str(&relation.option).map_err(|_| Reason::BadFrame);
        fitting.into_iter().take(self.most).map(read).collect()
    }

    /// `relation_options._specificity`: 0 where the relation names both pages by type or role, 1 where a wildcard does.
    fn firmness(&self, relation: &Relation, sides: &[Vec<String>; 2], subject: Option<&str>, object: Option<&str>) -> Option<u8> {
        let (subject, object) = (subject?, object?);
        let fits = |words: &[String], kind: &str| words.iter().any(|word| self.tokens.get(word).is_some_and(|kinds| kinds.contains(kind)));
        let joins = |sides: &[Vec<String>; 2], one: &str, other: &str| fits(&sides[0], one) && fits(&sides[1], other);
        let mut found = None;
        for (one, other) in [(subject, object), (object, subject)].into_iter().take(1 + usize::from(relation.symmetric)) {
            if relation.named.as_ref().is_some_and(|named| joins(named, one, other)) {
                return Some(0);
            }
            if joins(sides, one, other) {
                found = Some(1);
            }
        }
        found
    }
}

/// `_speaking_candidates`: no page of the candidate is a replaced Source.
fn speaks(pages: &Pages, candidate: &Candidate) -> Result<bool, Reason> {
    for path in [&candidate.from, &candidate.to].into_iter().chain(&candidate.named) {
        if !pages.speaks(path)? {
            return Ok(false);
        }
    }
    Ok(true)
}

/// A candidate that names no relation shows the ones that fit in its place (`relation_queue.generic_choice`).
fn entry(candidate: &Candidate, options: Option<Vec<J>>, config: &Config) -> Result<J, Reason> {
    let (relation, label) = match (&candidate.relation, &options) {
        (Some(relation), None) => (J::str(relation), J::str(&config.graph.spelling(relation)?.label)),
        _ => (J::Null, J::Null),
    };
    let mut fields = vec![
        ("from", J::str(&candidate.from)),
        ("to", J::str(&candidate.to)),
        ("relation_type", relation),
        ("method", J::str(candidate.method)),
        ("evidence", candidate.evidence.clone()),
        ("relation_label", label),
    ];
    if let Some(options) = options {
        fields.extend([
            ("bullet", J::Null),
            ("options", J::Arr(options)),
            ("when_none_is_stated", J::str(&config.unstated)),
        ]);
    }
    Ok(J::obj(fields))
}

/// Python looks for a page by the name that stands for the draft. One that is there would have a type.
fn no_page(reader: &Reader, from: &str) -> Result<(), Reason> {
    if from.contains('\\') || from.chars().any(char::is_control) || from.split('/').any(|part| part == "." || part == "..") {
        return Err(Reason::ArgsUnported);
    }
    let bare = read::py_strip(from).trim_matches('/');
    let root = Root::open(Path::new(&reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
    for prefix in ["", &reader.state.vault.managed_prefix] {
        for ending in ["", ".md"] {
            let path = format!("{prefix}{bare}{ending}");
            if reader.stored(&path)? || !root.look(&path).is_err_and(|error| absent(&error)) {
                return Err(Reason::ArgsUnported);
            }
        }
    }
    Ok(())
}
