//! The neighbourhood of a page or of units in the typed graph (`commands.op_graph_context`), with one reply for the vault's
//! owner alone, and what the frame says of the vault for it (`read_engine_graph_context_state.graph_context_frame_state`).
//!
//! A free text that no category and no kind goes with is not ported, nor is a link that the store holds beside the pages.

mod plan;
mod units;
mod view;
mod walk;

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Map, Value};

use crate::fold;
use crate::json::J;
use crate::protocol::{unported, Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::search;
use crate::search::pages::Pages;
use crate::search::referents::token;
use crate::store::{Window, STORE_FILE};

use plan::Wanted;
use units::{From, Texts};
use view::View;
use walk::{walk, Found};

/// The `graph_context` part of a request's `state`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// The files that the registries were read from: those of the `search` part, or the two are of different times.
    overlays: Value,
    /// What each argument is in a call that does not give it.
    defaults: Map<String, Value>,
    relations: plan::Relations,
    entities: Entities,
    /// None where a registry of the units cannot be read.
    units: Option<crate::units::Vocabulary>,
    labels: plan::Labels,
    generation: units::Generation,
    traversal: plan::Traversal,
    candidate: Candidate,
    /// `traversal_profiles.MAX_DEPTH`, `MAX_NODES` and `MAX_EDGES`.
    bounds: (i64, i64, i64),
    /// `EDGE_INSPECTION_MULTIPLIER`: how many edges a walk may look at for each that it may show.
    inspections: usize,
    /// The most rows that one level reads.
    rows: usize,
}

/// How the graph marks what only its page's own definitions give a meaning.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Candidate {
    kind: String,
    status: String,
}

/// The entity types (`entity_types.EntityTypeRegistry`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Entities {
    fingerprint: String,
    /// The `type` keys that make a page the hub of an entity.
    hubs: HashSet<String>,
    /// A type's id by its token and by those of its aliases, by its folded folder, and by that folder's token.
    names: HashMap<String, String>,
    folders: HashMap<String, String>,
    folder_tokens: HashMap<String, String>,
    /// The family of each type.
    families: HashMap<String, String>,
}

impl Entities {
    /// The type that a text names, with its family (`EntityTypeRegistry.resolve`, `family_of`).
    fn resolve(&self, value: &str) -> Result<Option<(&str, &str)>, Reason> {
        let token = token(value);
        let id = match self.names.get(&token) {
            Some(id) => Some(id),
            None => {
                let folder = fold::casefold(read::py_strip(value)).ok_or(Reason::PageUnported)?;
                self.folders.get(&folder).or_else(|| self.folder_tokens.get(&token))
            }
        };
        Ok(id.and_then(|id| Some((id.as_str(), self.families.get(id)?.as_str()))))
    }
}

/// What a call asks of the walk, before the profile bounds it.
pub struct Asked {
    depth: i64,
    nodes: i64,
    edges: i64,
    /// The traversal profile by its name. Python names the profile of a call without one.
    profile: Option<String>,
    relations: Vec<String>,
    kinds: HashSet<String>,
}

/// A call that the engine may answer once its window opens.
pub struct Admitted {
    read: read::State,
    search: search::State,
    state: State,
    page: Option<read::Reference>,
    unit: Option<String>,
    wanted: Option<Wanted>,
    /// A text that each unit has in it.
    text: Option<String>,
    asked: Asked,
}

/// The arguments of a call, each one absent at its default.
struct Given<'a> {
    args: &'a Map<String, Value>,
    defaults: &'a Map<String, Value>,
}

impl Given<'_> {
    fn value(&self, name: &str) -> Result<&Value, Reason> {
        self.args.get(name).or_else(|| self.defaults.get(name)).ok_or(Reason::ArgsUnported)
    }

    /// A text that says something, or none.
    fn text(&self, name: &str) -> Result<Option<String>, Reason> {
        match self.value(name)? {
            Value::Null => Ok(None),
            Value::String(text) => Ok(Some(text.clone()).filter(|text| !text.is_empty())),
            _ => Err(Reason::ArgsUnported),
        }
    }

    fn number(&self, name: &str) -> Result<i64, Reason> {
        self.value(name)?.as_i64().ok_or(Reason::ArgsUnported)
    }

    fn texts(&self, name: &str) -> Result<Vec<String>, Reason> {
        match self.value(name)? {
            Value::Null => Ok(Vec::new()),
            Value::Array(items) => {
                items.iter().map(|item| item.as_str().map(str::to_owned).ok_or(Reason::ArgsUnported)).collect()
            }
            _ => Err(Reason::ArgsUnported),
        }
    }

    /// Every argument but these is one that Python has, at its default.
    fn only(&self, read: &[&str]) -> Result<(), Reason> {
        let mut others = self.args.iter().filter(|(name, _)| !read.contains(&name.as_str()));
        let other = others.find(|(name, value)| self.defaults.get(*name) != Some(*value));
        other.map_or(Ok(()), |(name, _)| Err(unported(name)))
    }
}

/// The decisions that read no store. They run before the window opens.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let (read, search) = search::open(request, &["mcp"])?;
    let state = request.state.get("graph_context").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    if request.state.get("search").and_then(|search| search.get("overlays")) != Some(&state.overlays) {
        return Err(Reason::RegistrySkew);
    }
    let given = Given { args: request.args.as_object().ok_or(Reason::ArgsUnported)?, defaults: &state.defaults };
    given.only(&[
        "path", "query", "unit_ref", "categories", "kinds", "depth", "relation_types", "node_types", "max_nodes", "max_edges",
        "traversal_profile",
    ])?;
    let wanted = Wanted::of(&state.labels, &given.texts("categories")?, &given.texts("kinds")?)?;
    // An address without a text names no unit, and Python says so in its own words.
    let unit = match given.value("unit_ref")? {
        Value::Null => None,
        _ => Some(given.text("unit_ref")?.ok_or(Reason::ArgsUnported)?),
    };
    let page = given.text("path")?.map(|page| read::Reference::of(&page, &read)).transpose()?;
    let text = given.text("query")?;
    if unit.is_none() && wanted.is_none() && page.is_none() {
        return Err(if text.is_some() { unported("query") } else { Reason::NotPorted });
    }
    // SQLite would end the text at this character.
    if text.as_ref().is_some_and(|text| text.contains('\0')) {
        return Err(Reason::ArgsUnported);
    }
    let asked = Asked {
        depth: given.number("depth")?,
        nodes: given.number("max_nodes")?,
        edges: given.number("max_edges")?,
        profile: given.text("traversal_profile")?,
        relations: given.texts("relation_types")?,
        kinds: given.texts("node_types")?.into_iter().collect(),
    };
    Ok(Admitted { read, search, state, page, unit, wanted, text, asked })
}

/// Serve the admitted call inside its window.
pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { read: state, search, .. } = admitted;
    let control = window.control();
    read::custody_known(window, state, &control)?;
    let revision = window.revision;
    let conn = window.read(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state };
    search::current(&reader, search)?;
    let pages = search.pages(&reader);
    // The graph still has the rows from before the save that failed.
    if !pages.behind()?.is_empty() {
        return Err(Reason::DerivationBehind);
    }
    profiles_held(&reader, &admitted.state.traversal)?;
    let page = admitted.page.as_ref().map(|page| speaking(&reader, &pages, page)).transpose()?;
    let from = match (&admitted.unit, &admitted.wanted, &page) {
        (Some(address), wanted, page) => From::Unit { address, page: page.as_deref(), wanted: wanted.as_ref() },
        (None, Some(wanted), page) => From::Units { page: page.as_deref(), text: admitted.text.as_deref(), wanted },
        // A page wins over the text beside it.
        (None, None, Some(page)) => From::Page(page),
        (None, None, None) => return Err(Reason::NotPorted),
    };
    let texts = Texts::default();
    let view = View::new(&reader, &pages, search, &admitted.state, &texts);
    let (reply, mut told) = shown(walk(&view, &from, &admitted.asked)?);
    // Python also reads the page of a call that shows nothing of it.
    if let Some(page) = page {
        told.entry(page).or_default();
    }
    let records = records(&reader, &pages, told)?;
    // A policy or a tombstone that landed while the pages were read would decide them anew.
    read::governance_inert(&state.vault)?;
    control.stop_reason().map_or(Ok(()), Err)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    })
}

/// The page that a call names, which speaks for itself.
fn speaking(reader: &Reader, pages: &Pages, named: &read::Reference) -> Result<String, Reason> {
    let path = named.path(reader)?;
    // Python goes on to the page that speaks for a replaced one.
    if !pages.speaks(&path)? {
        return Err(Reason::Replaced);
    }
    if pages.in_layer(&path)? || !pages.recalled(&path)? {
        return Err(Reason::PageUnported);
    }
    Ok(path)
}

/// The store holds the file of the traversal profiles that the worker read, or there is none.
fn profiles_held(reader: &Reader, file: &plan::Traversal) -> Result<(), Reason> {
    let held: Option<String> = reader
        .conn
        .prepare_cached("SELECT sha256 FROM store_pages WHERE path = ?")
        .and_then(|mut rows| rows.query_row([&file.path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::StoreError))?;
    let beside = held.is_none() && read::present(&Path::new(&reader.state.vault.root).join(&file.path))?;
    if held == file.sha256 && !beside { Ok(()) } else { Err(Reason::RegistrySkew) }
}

/// The reply with its keys in Python's order, and the pages that it tells of.
fn shown(found: Found) -> (J, BTreeMap<String, Vec<J>>) {
    let mut graph = vec![
        ("available", J::Bool(true)),
        ("reason", J::Null),
        ("seeds", J::Arr(found.seeds)),
        ("nodes", J::Arr(found.nodes)),
        ("edges", J::Arr(found.edges)),
        ("truncation", J::Arr(found.truncation.into_iter().map(J::Str).collect())),
    ];
    let of_unit = [("unit_status", found.status), ("unit_filter_status", found.filter)];
    let of_unit = of_unit.into_iter().filter_map(|(name, status)| Some((name, J::str(status?))));
    let warned = !found.warnings.is_empty();
    let warnings = ("warnings", J::Arr(found.warnings));
    if let Some((profile, registry, families)) = found.meaning {
        let [profiled, scoped, unregistered] = found.excluded;
        graph.extend([
            ("profile", profile),
            ("registry", registry),
            ("included_relation_families", families),
            ("excluded", J::obj([
                ("profile", J::Int(profiled)), ("scope_violation", J::Int(scoped)), ("unregistered", J::Int(unregistered)),
            ])),
            warnings,
        ]);
        graph.extend(of_unit);
    } else {
        graph.extend(of_unit);
        graph.extend(warned.then_some(warnings));
    }
    (J::obj(graph), found.pages)
}

/// One record for each page that the reply names or counts, since the door decides on each of them. An edge can lead to
/// a page that the vault lacks, of which there is nothing to decide.
fn records(reader: &Reader, pages: &Pages, told: BTreeMap<String, Vec<J>>) -> Result<Vec<Record>, Reason> {
    let mut records = Vec::new();
    for (path, shown) in told {
        let fragment = if !shown.is_empty() {
            serde_json::to_string(&J::Arr(shown)).map_err(|_| Reason::StoreError)?
        } else if reader.stored(&path)? {
            // The reply has no part that is of this page.
            String::new()
        } else {
            continue;
        };
        records.push(Record { revision: pages.revision(&path)?, unit: path.clone(), path, fragment, whole: false });
    }
    Ok(records)
}
