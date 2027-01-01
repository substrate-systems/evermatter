//! `recall_context` for the vault's owner, answered from one snapshot of the store and of the two sidecars that index
//! what exists: the activation index (`working_set_index.py`) and the context catalogue (`context_catalogue.py`).
//!
//! Python is the oracle: `commands.op_activate_context` in its maps mode. Each module here cites the function that it
//! follows. The worker computes the frame's `state.recall` with its own registries
//! (`read_engine_recall_state.recall_frame_state`): vocabulary and constants, never a stage's result.
//!
//! The packet is made of parts (`parts.rs`). While one is missing, `admit` refuses every recall before any work, and
//! `report` names it in the engine's status.

mod admitted;
pub mod anaphora;
mod anchors;
mod asked;
pub mod band;
mod because;
mod catalogue;
mod conversation;
mod day;
mod handed;
mod leads;
mod manifests;
mod map;
mod moment;
mod parts;
pub(crate) mod pyjson;
mod reach;
mod resolve;
pub(crate) mod row_names;
mod short_name;
mod slice;
mod state;
mod text;
pub(crate) mod tokens;
mod trail;
mod turn;
mod units;
mod work;

use std::collections::HashMap;
use std::path::Path;
use std::sync::Arc;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use crate::ask::Client;
use crate::protocol::{Reason, Record, Reply, Request, Status, StoreRef, Timings};
use crate::read::{self, Reader};
use crate::resident::Resident;
use crate::search;
use crate::search::pages::Pages;
use crate::store::{Control, Window, STORE_FILE};

use anchors::Anchors;
use asked::{Asked, Bounds, Host, Token};
pub use catalogue::World;
use catalogue::Row;
use conversation::Conversation;
use leads::{Basis, Meaning};
use map::State;
use parts::{Draft, Parts};
use reach::Words;
use resolve::Names;
use slice::{Lead, Leads, Match};
use state::States;
use trail::Trail;
use turn::Language;
use work::Claims;

pub use admitted::{PageLoad, PageWords};
pub use work::okapi::Corpus;
pub use work::{Corpora, Stand, WordLoad, WordRules};

/// The `recall` part of a request's `state`, as `read_engine_recall_state.recall_frame_state` builds it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Frame {
    schema: Schema,
    /// The setting of the worker that leaves every recall to Python (`read_engine_settings.leaves_recall`).
    left_by: Option<String>,
    files: Files,
    row_names: Option<row_names::Rules>,
    stamp: Stamp,
    /// The worker's turn grammar and deadline cue as JSON text, read once for as long as it stays the same.
    language: Option<String>,
    placement: catalogue::Placement,
    map: map::Spelling,
    slice: slice::Spelling,
    anchors: anchors::Shape,
    states: state::Rules,
    leads: leads::Rules,
    room: Bounds,
    behind: trail::Rules,
    conversation: Conversation,
    token: Token,
    host: Host,
    /// The rules of the other parts, by the part's name.
    #[serde(default)]
    parts: HashMap<String, Value>,
    /// Whether the worker encodes a turn with the encoder of its pages.
    shares_encoder: bool,
}

/// The files of the vault's schema folder as the worker read the frame's vocabularies from them.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Schema {
    folder: String,
    pages: i64,
    last: Option<i64>,
}

impl Schema {
    /// A file that changed after the frame was built makes the frame another vocabulary's. The folder's own folders hold
    /// histories and reviews, which no vocabulary comes from, so they are stepped over.
    fn unmoved(&self, reader: &Reader) -> Result<(), Reason> {
        let (mut pages, mut last, mut after) = (0, None, self.folder.clone());
        loop {
            let next: Option<(String, i64)> = reader
                .conn
                .prepare_cached("SELECT path, revision FROM store_pages WHERE path > ? ORDER BY path LIMIT 1")
                .and_then(|mut statement| statement.query_row([&after], |row| Ok((row.get(0)?, row.get(1)?))).optional())
                .map_err(reader.fail(Reason::StoreError))?;
            let Some((path, revision)) = next.filter(|(path, _)| path.starts_with(&self.folder)) else { break };
            after = match path[self.folder.len()..].split_once('/') {
                Some((within, _)) => format!("{}{within}/\u{10ffff}", self.folder),
                None => {
                    pages += 1;
                    last = last.max(Some(revision));
                    path
                }
            };
        }
        if (pages, last) == (self.pages, self.last) { Ok(()) } else { Err(Reason::RegistrySkew) }
    }
}

/// The names of the two sidecars.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Files {
    names: Option<String>,
    activation: String,
    catalogue: String,
}

/// What the worker's stamp of the recall corpus holds besides the store's own rows (`FreshnessSnapshot`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Stamp {
    parser: String,
    policy: String,
    access: String,
    /// The hash of the project registry, which the index records beside its stamp.
    projects: String,
    /// The rules of the catalogue's rows, which it records beside its stamp.
    rules: catalogue::Rules,
}

impl Stamp {
    /// `working_set_runtime._key_text(snapshot.projection_key("kb"))`: a sidecar with this stamp has folded in
    /// every page of this snapshot.
    fn written(&self, reader: &Reader, revision: i64) -> Result<String, Reason> {
        let (pages, rows): (i64, Option<String>) = reader
            .conn
            .query_row(
                "SELECT COUNT(*), (SELECT value FROM meta WHERE key = 'frequency_revision') FROM pages WHERE in_kb = 1",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .map_err(reader.fail(Reason::StoreError))?;
        let rows = rows.as_deref().unwrap_or("None");
        let Stamp { parser, policy, access, .. } = self;
        Ok(format!("({pages}, {revision}, 'store:{revision}:{rows}:parser:{parser}'):{policy}:{access}"))
    }
}

/// What a recall reads of one snapshot.
struct Recall<'a> {
    client: &'a Client<'a>,
    asked: &'a Asked,
    frame: &'a Frame,
    reader: &'a Reader<'a>,
    pages: &'a Pages<'a>,
    search: &'a search::State,
    activation: &'a Connection,
    catalogue: &'a Connection,
    language: Arc<Language>,
    anchors: Arc<Anchors>,
    world: Arc<World>,
    /// Whether files hold a Records collection: such a collection gives a state, and only Python queries it.
    filed: bool,
    names: Option<row_names::Checked>,
    /// The state of the corpus that this snapshot has, as the reply and the sidecars write it (`FreshnessSnapshot`).
    stamp: String,
    /// What the anchors and the world are behind by. None when they are current.
    trail: Option<Trail>,
    graph: String,
    meaning: Option<Meaning<'a>>,
    resident: &'a Arc<Resident>,
    store: &'a StoreRef,
    control: &'a Control,
}

impl Recall<'_> {
    /// The characters that the packet's own parts may take, beside what is held back for the others.
    fn room(&self, draft: &Draft) -> i64 {
        draft.limit - self.frame.room.next_action - draft.reserved
    }

    /// The current state of an anchor or a collection.
    fn state(&self, row: &Row) -> Result<Option<State>, Reason> {
        self.anchors.get(&row.id).map_or(Ok(None), |anchor| self.states().of(anchor))
    }

    fn states(&self) -> States<'_> {
        States { reader: self.reader, pages: self.pages, rules: &self.frame.states, filed: self.filed }
    }

    /// The words of the pages that the worker admits, where it ranks by them.
    fn words(&self) -> Option<Words<'_>> {
        self.frame.leads.ranks_admitted.then_some(Words { resident: self.resident, store: self.store })
    }

    /// What the turn reached.
    fn leads(&self) -> Result<Leads, Reason> {
        if self.asked.turn.is_empty() {
            return Ok(Leads::default());
        }
        let turn = self.language.analyse(&self.asked.turn)?;
        let resolution = self.frame.leads.resolution();
        let said = || self.frame.conversation.phrases(&turn, &self.language);
        if let Some(trail) = &self.trail {
            trail.unnamed(&said()?, &self.language, resolution)?;
        }
        // The worker gives a short name back where it looks at the anchors for the caller once more.
        let short = match self.asked.refresh {
            true => short_name::restored(&self.anchors, &said()?, &self.language),
            false => HashMap::new(),
        };
        let names = Names::of(&self.anchors, &short, &self.language, resolution);
        let claims = Claims::of(self)?;
        let basis = Basis {
            reader: self.reader,
            pages: self.pages,
            anchors: &self.anchors,
            activation: self.activation,
            names: &names,
            words: self.words(),
            language: &self.language,
            rules: &self.frame.leads,
            claims: &claims,
            meaning: self.meaning.as_ref(),
            conversation: &self.frame.conversation,
            trail: self.trail.as_ref(),
            refresh: self.asked.refresh,
        };
        let leads = basis.leads(&self.asked.turn, &turn)?;
        if let Some(trail) = &self.trail {
            leads.leads.iter().try_for_each(|lead| self.leads_now(trail, lead))?;
        }
        Ok(leads)
    }

    /// Refuse a lead that is not as the store has it, also one that the slice has no room for: the slice counts it.
    fn leads_now(&self, trail: &Trail, lead: &Lead) -> Result<(), Reason> {
        trail.unmoved(&lead.reference)?;
        match self.world.named.get(&lead.reference) {
            Some(row) => self.stands(row),
            // The index has an anchor that the catalogue does not have yet. Python leaves it out without a word.
            None if lead.matched == Match::Resolved => Err(trail.reason),
            None => Ok(()),
        }
    }

    /// Refuse an entry that is not as the store has it.
    fn stands(&self, row: &Row) -> Result<(), Reason> {
        self.trail.as_ref().map_or(Ok(()), |trail| trail.stands(row, self.catalogue, &self.anchors))
    }

    /// The words that the parts rank by: the turn's, and those of the focus that its caller gave it.
    fn said(&self) -> String {
        format!("{}\n{}", self.asked.turn, self.frame.conversation.focus)
    }

    /// What stands for a page's revision. A collection's manifest has none among the pages: its rows report the
    /// generation of the collection.
    fn revision(&self, path: &str) -> Result<i64, Reason> {
        if let Some(trail) = &self.trail {
            trail.unmoved(path)?;
        }
        if !self.pages.in_layer(path)? {
            return self.pages.revision(path);
        }
        self.reader
            .conn
            .prepare_cached("SELECT generation FROM collections WHERE manifest_path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)))
            .map_err(self.reader.fail(Reason::StoreError))
    }

    /// Refuse a line that is not as the store has it, in its row or in the page that its state quotes.
    fn holds(&self, row: &Row, state: Option<&State>) -> Result<(), Reason> {
        self.stands(row)?;
        match (&self.trail, state.and_then(|state| state.path.as_ref())) {
            (Some(trail), Some(quoted)) => trail.unmoved(quoted),
            _ => Ok(()),
        }
    }

    /// Record a served line, and the page that its state names, so that the door decides the release of both.
    fn serves(&self, draft: &mut Draft, row: &Row, state: Option<&State>, line: String) -> Result<(), Reason> {
        self.stands(row)?;
        // A topic is a name of the vault's vocabulary, not a page.
        if row.path.is_empty() {
            return Ok(());
        }
        if let Some(path) = state.and_then(|state| state.path.as_ref()).filter(|path| **path != row.path) {
            draft.records.push(Record {
                path: path.clone(),
                unit: path.clone(),
                revision: self.revision(path)?,
                fragment: line.clone(),
                whole: false,
            });
        }
        let (unit, revision) = (row.reference.clone(), self.revision(&row.path)?);
        draft.records.push(Record { path: row.path.clone(), unit, revision, fragment: line, whole: false });
        Ok(())
    }
}

/// A recall the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    search: search::State,
    frame: Frame,
    asked: Asked,
    parts: Parts,
    language: Arc<Language>,
}

/// The decisions that read no store. They run before the window opens.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let sent = request.state.get("recall").ok_or(Reason::BadFrame)?;
    // The hook of a coding agent fetches its session's context over REST.
    let (read, search) = search::open(request, &["mcp", "rest"])?;
    search.ranks_alike()?;
    let frame: Frame = Frame::deserialize(sent).map_err(|_| Reason::BadFrame)?;
    if frame.left_by.is_some() {
        return Err(Reason::Surface);
    }
    if search.vectors.is_some() && !frame.shares_encoder {
        return Err(Reason::VectorLane);
    }
    let asked = Asked::parse(&request.args, &frame.room, &frame.host, &frame.token)?;
    let parts = parts::admit(&asked, &frame.parts)?;
    let language = turn::language(frame.language.as_deref().ok_or(Reason::RecallLanguageUnavailable)?)?;
    Ok(Admitted { read, search, frame, asked, parts, language })
}

/// Whether the store does not hold one of these collections.
fn filed(reader: &Reader, collections: &[String]) -> Result<bool, Reason> {
    if collections.is_empty() || !reader.has_table("collections")? {
        return Ok(!collections.is_empty());
    }
    let mut held = reader
        .conn
        .prepare_cached("SELECT EXISTS(SELECT 1 FROM collections WHERE manifest_path = ?)")
        .map_err(reader.fail(Reason::StoreError))?;
    for path in collections {
        if !held.query_row([path], |row| row.get(0)).map_err(reader.fail(Reason::StoreError))? {
            return Ok(true);
        }
    }
    Ok(false)
}

pub fn serve(
    request: &Request,
    admitted: &Admitted,
    window: &mut Window,
    resident: &Arc<Resident>,
    client: &Client,
) -> Result<Reply, Reason> {
    let Admitted { read: state, search, frame, asked, parts, language } = admitted;
    let control = window.control();
    let vectors = search.vectors.as_ref().map(|vectors| (vectors, Path::new(&vectors.sidecar.file)));
    let sidecars = [Path::new(&frame.files.activation), Path::new(&frame.files.catalogue)];
    // The snapshots of the sidecars come before the store's, so their stamps show a page that changed after them.
    for name in sidecars.into_iter().chain(vectors.map(|(_, name)| name)) {
        if !window.granted(name) {
            return Err(if sidecars.contains(&name) { Reason::IndexMissing } else { Reason::VectorsBehind });
        }
        window.read(name)?;
    }
    if let Some(name) = frame.files.names.as_deref().map(Path::new) {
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
    let names = match (&frame.row_names, &frame.files.names) {
        // A message without a word asks for no name.
        (Some(_), Some(_)) if [&frame.conversation.focus, &asked.turn].iter().all(|text| text.trim().is_empty()) => None,
        (Some(rules), Some(name)) => Some(rules.read(
            window.opened(Path::new(name))?, &reader, &[&frame.conversation.focus, &asked.turn],
        )?),
        (None, None) => None,
        _ => return Err(Reason::BadFrame),
    };
    search::current(&reader, search)?;
    frame.schema.unmoved(&reader)?;
    let pages = search.pages(&reader);
    // Python recalls beside a page whose rows failed. This port does not yet tell what such a page changes in a recall.
    if !pages.behind()?.is_empty() {
        return Err(Reason::DerivationBehind);
    }
    let mut cold = false;
    // Without a turn there is nothing to encode.
    let meaning = match vectors.filter(|_| !asked.turn.is_empty()) {
        None => None,
        Some((vectors, name)) => {
            let sidecar = window.opened(name)?;
            let width = vectors.sidecar.width(sidecar)?;
            // Both load at once, and beside what the parts keep.
            match (resident.encoder(&vectors.encoder), resident.pages(sidecar, &request.store, name, width, &control)) {
                (Err(reason), _) | (_, Err(reason)) if reason != Reason::Warming => return Err(reason),
                (Ok(encoder), Ok(matrix)) => {
                    Some(Meaning::new(encoder, matrix, sidecar, &vectors.sidecar, &asked.turn, &frame.leads))
                }
                _ => {
                    cold = true;
                    None
                }
            }
        }
    };
    let [index_place, catalogue_place] = sidecars.map(|name| request.store.place(name));
    let anchors = anchors::anchors(activation, &index_place, &frame.anchors)?;
    if anchors.rows.is_empty() {
        return Err(Reason::IndexMissing);
    }
    // The revision that Python's snapshot has: a page's commit moves it, unlike the `commit_seq` of the collections.
    let revision: i64 = reader
        .conn
        .query_row("SELECT revision FROM store_mode WHERE id = 1", [], |row| row.get(0))
        .map_err(reader.fail(Reason::StoreError))?;
    let stamp = frame.stamp.written(&reader, revision)?;
    let current = catalogue::Current {
        freshness_key: &stamp,
        activation_token: &anchors.token.written(),
        projects: &frame.stamp.projects,
        rules: &frame.stamp.rules,
    };
    let lag = catalogue::lag(catalogue, activation, &frame.placement, &current)?;
    let read = trail::Files { reader: &reader, pages: &pages, activation, catalogue, anchors: &anchors };
    let trail = Trail::of(lag, &frame.behind, &stamp, &frame.stamp.projects, &read)?;
    manifests::unmoved(&reader, activation, catalogue)?;
    let world = catalogue::world(catalogue, &catalogue_place, &frame.placement, pages.silence()?)?;
    let recall = Recall {
        client,
        asked,
        frame,
        reader: &reader,
        pages: &pages,
        search,
        activation,
        catalogue,
        language: language.clone(),
        filed: filed(&reader, &world.records)?,
        names,
        world,
        stamp,
        trail,
        graph: catalogue::meta(catalogue, "graph_state").map_err(reader.fail(Reason::StoreError))?.unwrap_or_default(),
        anchors,
        meaning,
        resident,
        store: &request.store,
        control: &control,
    };
    // All that a turn needs loads at once.
    if let Some(words) = recall.words().filter(|_| !asked.turn.is_empty()) {
        match words.read(recall.reader, frame.leads.reach(), |_| Ok(())) {
            Err(Reason::Warming) => cold = true,
            found => found?,
        }
    }
    for (_, part) in parts {
        part.warm(&recall)?;
    }
    if cold {
        return Err(Reason::Warming);
    }
    let mut draft = Draft::new(asked.limit);
    parts::run(parts, &recall, &mut draft)?;
    // A part may name a page by a row of its own, or by what the store says of it now. Python's row may differ.
    if let Some(trail) = &recall.trail {
        draft.records.iter().try_for_each(|record| trail.unmoved(&record.path))?;
    }
    let (reply, records, intents) = draft.packet();
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents,
        revision: window.commit_seq,
        timings: Timings::default(),
    })
}
