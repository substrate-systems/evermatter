//! The vault map as a page of its own: `read_page` on `evermatter://map` (`context_views.read_view`).
//!
//! The rows and their order are those of a recall's map. A read serves all of them, a page at a time, so it needs a
//! token that holds its place (`token.rs`). It is answered only from an index and a catalogue that follow the store:
//! Python reads older rows again one by one.

use std::collections::HashMap;
use std::path::Path;
use std::sync::{Arc, Mutex};

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::links::emitted;
use crate::protocol::{self, Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::search;
use crate::search::pages::Pages;
use crate::sha256;
use crate::store::{Window, STORE_FILE};

use super::anchors::{self, Anchors};
use super::catalogue::{self, Row, World, ANCHOR, COLLECTION};
use super::map::{Spelling, State};
use super::state::{self, States};
use super::token::{self, Place};
use super::{filed, manifests, pyjson, revision, Files, Schema, Stamp};

/// The `view` part of a request's `state`, as `read_engine_recall_state.map_frame_state` builds it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Frame {
    schema: Schema,
    files: Files,
    stamp: Stamp,
    placement: catalogue::Placement,
    map: Spelling,
    anchors: anchors::Shape,
    states: state::Rules,
    token: token::Rules,
    /// The rows of one page.
    page: usize,
    /// What Python says of a catalogue that follows the store. Its service calls each one stale.
    stale: bool,
}

/// A read of the map that the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    search: search::State,
    frame: Frame,
    more: Option<String>,
}

/// Whether the door sent what a read of the map needs, which it does for no other page.
pub fn asked(request: &Request) -> bool {
    request.state.contains_key("view")
}

pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let (read, search) = search::open(request, &["mcp"])?;
    let frame = request.state.get("view").and_then(|sent| Frame::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    let args = request.args.as_object().ok_or(Reason::ArgsUnported)?;
    let mut more = None;
    for (name, value) in args.iter().filter(|(_, value)| !value.is_null()) {
        match (name.as_str(), value) {
            // Python keeps the items under the reference as it was asked, so another spelling is its own to answer.
            ("page", Value::String(page)) if page == frame.map.map_ref() => {}
            ("more", Value::String(token)) => more = Some(token.clone()),
            _ => return Err(Reason::ArgsUnported),
        }
    }
    Ok(Admitted { read, search, frame, more })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { read: state, search, frame, more } = admitted;
    let control = window.control();
    let sidecars = [Path::new(&frame.files.activation), Path::new(&frame.files.catalogue)];
    // The snapshots of the sidecars come before the store's, as in a recall.
    for name in sidecars {
        if !window.granted(name) {
            return Err(Reason::IndexMissing);
        }
        window.read(name)?;
    }
    read::recall_settled(window, state, &control)?;
    window.read(Path::new(STORE_FILE))?;
    let window = &*window;
    let [activation, catalogue] = sidecars.map(|name| window.opened(name));
    let (activation, catalogue) = (activation?, catalogue?);
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state };
    search::current(&reader, search)?;
    frame.schema.unmoved(&reader)?;
    let pages = search.pages(&reader);
    if !pages.behind()?.is_empty() {
        return Err(Reason::DerivationBehind);
    }
    let [index_place, catalogue_place] = sidecars.map(|name| request.store.place(name));
    let anchors = anchors::anchors(activation, &index_place, &frame.anchors)?;
    // An index that holds no anchor is not built yet, or is another vault's. Python then says so, as in a recall.
    if anchors.rows.is_empty() {
        return Err(Reason::IndexMissing);
    }
    let stamp = frame.stamp.of(&reader)?;
    let current = catalogue::Current {
        freshness_key: &stamp,
        activation_token: &anchors.token.written(),
        projects: &frame.stamp.projects,
        rules: &frame.stamp.rules,
    };
    if let Some(reason) = catalogue::lag(catalogue, activation, &frame.placement, &current)?.reason() {
        return Err(reason);
    }
    manifests::unmoved(&reader, activation, catalogue)?;
    let lost = reader.fail(Reason::StoreError);
    let secret = catalogue::meta(catalogue, "continuation_secret").map_err(lost)?.filter(|secret| !secret.is_empty());
    // Python makes the key when it first needs one, so a file without it is Python's to serve.
    let secret = || secret.as_deref().ok_or(Reason::TokenKeyMissing);
    let place = more.as_ref().map(|token| frame.token.open(secret()?, token, token::now())).transpose()?;
    let world = catalogue::world(catalogue, &catalogue_place, &frame.placement, pages.silence()?)?;
    let filed = filed(&reader, &world.records)?;
    let basis = Basis {
        store: request.store.place(Path::new(STORE_FILE)),
        stamp,
        written: window.revision,
        anchors,
        world,
        filed,
        layers: state.vault.layer_roots.clone(),
        rules: frame.states.clone(),
        spelling: frame.map.clone(),
    };
    let view = compiled(basis, |basis| {
        let states = States { reader: &reader, pages: &pages, rules: &frame.states, filed };
        let states = of_the_rows(&basis.world, &basis.anchors, |anchor| states.of(anchor))?;
        Ok((generation(&basis.world, &states, &frame.map)?, states))
    })?;
    let (world, states, generation) = (&view.basis.world, &view.states, view.generation.clone());
    let from = match place {
        None => 0,
        Some(place) if place.generation == generation => place.offset.min(world.map.len()),
        Some(_) => return Err(Reason::TokenStale),
    };
    let to = (from + frame.page).min(world.map.len());
    let continuation = if to < world.map.len() {
        J::Str(frame.token.mint(secret()?, &Place { generation: generation.clone(), offset: to }, token::now()))
    } else {
        J::Null
    };
    let (mut items, mut records) = (Vec::new(), Vec::new());
    for row in &world.map[from..to] {
        let state = states.get(row.id.as_str());
        items.push(J::Obj(frame.map.item(row, state)));
        record(&reader, &pages, row, state, frame.map.line(row, state), &mut records)?;
    }
    let graph = catalogue::meta(catalogue, "graph_state").map_err(reader.fail(Reason::StoreError))?.unwrap_or_default();
    let mut reply = J::obj([
        ("ref", J::str(frame.map.map_ref())),
        ("state", J::str("ready")),
        ("generation", J::Str(generation)),
        ("stale", J::Bool(frame.stale)),
        ("items", J::Arr(items)),
        ("continuation", continuation),
        ("membership_graph", J::Str(graph)),
    ]);
    reply.emit_references();
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents: Vec::new(),
        revision: window.revision,
        timings: Timings::default(),
    })
}

/// Everything that the states of the rows and the generation are made from.
struct Basis {
    store: protocol::Place,
    /// The state of the store's pages (`Stamp::of`), and the last commit to its collections.
    stamp: String,
    written: Option<i64>,
    /// The index and the catalogue as they were read. Each is kept while its rows, and what it was read with, are the same.
    anchors: Arc<Anchors>,
    world: Arc<World>,
    filed: bool,
    layers: Vec<String>,
    rules: state::Rules,
    spelling: Spelling,
}

impl Basis {
    fn same(&self, other: &Basis) -> bool {
        let Basis { store, stamp, written, anchors, world, filed, layers, rules, spelling } = self;
        Arc::ptr_eq(anchors, &other.anchors)
            && Arc::ptr_eq(world, &other.world)
            && (store, stamp, written) == (&other.store, &other.stamp, &other.written)
            && (filed, layers, rules, spelling) == (&other.filed, &other.layers, &other.rules, &other.spelling)
    }
}

/// The whole map, of which a read serves one part.
struct Compiled {
    basis: Basis,
    generation: String,
    states: HashMap<String, State>,
}

/// The map that is made from this. The last one is kept, so that its next part reads and hashes nothing again.
fn compiled(
    basis: Basis,
    make: impl FnOnce(&Basis) -> Result<(String, HashMap<String, State>), Reason>,
) -> Result<Arc<Compiled>, Reason> {
    static KNOWN: Mutex<Option<Arc<Compiled>>> = Mutex::new(None);
    let known = || KNOWN.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some(view) = known().as_ref().filter(|view| view.basis.same(&basis)) {
        return Ok(view.clone());
    }
    let (generation, states) = make(&basis)?;
    let view = Arc::new(Compiled { basis, generation, states });
    *known() = Some(view.clone());
    Ok(view)
}

/// `context_views._states`: the states of the anchors and collections on the map, by their ids. Python finds the anchor
/// of a state by its reference, so of two anchors with one reference the last one gets the last state.
fn of_the_rows(
    world: &World,
    anchors: &Anchors,
    state: impl Fn(&anchors::Anchor) -> Result<Option<State>, Reason>,
) -> Result<HashMap<String, State>, Reason> {
    let mut wanted: Vec<_> = world
        .map
        .iter()
        .filter(|row| row.kind == ANCHOR || row.kind == COLLECTION)
        .filter_map(|row| anchors.get(&row.id))
        .collect();
    wanted.sort_by(|left, right| left.id.cmp(&right.id));
    let named: HashMap<&str, &str> = wanted.iter().map(|anchor| (anchor.name(), anchor.id.as_str())).collect();
    let mut found = HashMap::new();
    for anchor in &wanted {
        if let Some(state) = state(anchor)? {
            found.insert(named[anchor.name()].to_owned(), state);
        }
    }
    Ok(found)
}

/// The generation of the whole map (`context_views._compile`): each row and each state that is served, in their order.
fn generation(world: &World, states: &HashMap<String, State>, spelling: &Spelling) -> Result<String, Reason> {
    let mut digested = "true".to_owned();
    let mut digest = |value: &J| -> Result<(), Reason> {
        digested.push_str(&sha256::hex_digest(pyjson::sorted(value)?.as_bytes())[..32]);
        Ok(())
    };
    for row in &world.map {
        digest(&J::Arr(vec![J::str(&row.id), J::Obj(spelling.item(row, None))]))?;
        digest(&states.get(row.id.as_str()).map_or(J::Null, State::written))?;
    }
    Ok(sha256::hex_digest(digested.as_bytes()))
}

/// Record every page that a row speaks of, so that the door decides its release: the row's own, the one that its state
/// quotes, and the one that lent it a date. A topic and a project without a page have none of their own.
fn record(
    reader: &Reader,
    pages: &Pages,
    row: &Row,
    state: Option<&State>,
    line: String,
    records: &mut Vec<Record>,
) -> Result<(), Reason> {
    let quoted = state.and_then(|state| state.path.as_ref());
    for path in [Some(&row.path), quoted, Some(&row.lender)].into_iter().flatten().filter(|path| !path.is_empty()) {
        if records.iter().any(|record| record.path == *path) {
            continue;
        }
        let unit = if *path == row.path { emitted(&row.reference) } else { path.clone() };
        let revision = revision(reader, pages, path)?;
        records.push(Record { path: path.clone(), unit, revision, fragment: line.clone(), whole: false });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn basis(stamp: &str, anchors: &Arc<Anchors>, world: &Arc<World>) -> Basis {
        let rules = serde_json::json!({
            "canonical_kinds": [], "canonical_field": "current", "stateful_kinds": [], "fields": [], "live": [],
            "statuses": [], "statement_chars": 80, "profile": "profile", "note": "note",
        });
        let spelling = serde_json::json!({
            "ref": "evermatter://map", "description": "", "unchanged": "", "shares": [], "planning_tool": null,
            "topic_prefix": "", "unfiled_ref": "", "profile_prefix": "",
        });
        Basis {
            store: ("store.sqlite".into(), None),
            stamp: stamp.to_owned(),
            written: Some(1),
            anchors: anchors.clone(),
            world: world.clone(),
            filed: false,
            layers: Vec::new(),
            rules: serde_json::from_value(rules).unwrap(),
            spelling: serde_json::from_value(spelling).unwrap(),
        }
    }

    /// A next part must not hash the map again, and a map of an earlier state must never stand for a later one.
    #[test]
    fn a_map_is_kept_until_anything_that_it_is_made_from_moves() {
        let (anchors, world) = (Arc::new(Anchors::default()), Arc::new(World::default()));
        let made = std::cell::Cell::new(0);
        let read = |basis: Basis| {
            let make = |_: &Basis| {
                made.set(made.get() + 1);
                Ok((format!("map {}", made.get()), HashMap::new()))
            };
            compiled(basis, make).unwrap().generation.clone()
        };
        assert_eq!(read(basis("one", &anchors, &world)), "map 1");
        assert_eq!(read(basis("one", &anchors, &world)), "map 1");
        assert_eq!(read(basis("two", &anchors, &world)), "map 2");
        assert_eq!(read(basis("two", &Arc::new(Anchors::default()), &world)), "map 3");
        assert_eq!(read(basis("two", &anchors, &Arc::new(World::default()))), "map 4");
        assert_eq!(read(Basis { written: Some(2), ..basis("two", &anchors, &world) }), "map 5");
        assert_eq!(read(Basis { filed: true, ..basis("two", &anchors, &world) }), "map 6");
        assert_eq!(read(Basis { layers: vec!["Base/Rows".into()], ..basis("two", &anchors, &world) }), "map 7");
        assert_eq!(read(Basis { store: ("other.sqlite".into(), None), ..basis("two", &anchors, &world) }), "map 8");
        // Only the last one is kept, and a map that could not be made leaves it.
        assert!(compiled(basis("three", &anchors, &world), |_| Err(Reason::PageUnported)).is_err());
        assert_eq!(read(Basis { store: ("other.sqlite".into(), None), ..basis("two", &anchors, &world) }), "map 8");
        assert_eq!(read(basis("one", &anchors, &world)), "map 9");
    }
}
