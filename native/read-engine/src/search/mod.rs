//! The owner's search: MCP `search_memory` (`ask_memory`) with a query and a limit, answered from one store
//! snapshot (plan D1).
//!
//! Python is the oracle: `commands.op_ask_memory` reaches `find.find`, whose hybrid mode fuses the lanes of
//! `find_candidates.collect_candidates` and builds the hits. Each module here cites the function it follows.
//! A search that needs a lane, a field or a page kind the port does not carry refuses by name.
//!
//! The door computes the frame's `state.search` with the worker's own registries and settings
//! (`read_engine_search_state.search_frame_state`): vocabulary and constants, never a stage's result.

mod citations;
mod excerpt;
pub mod graph;
mod images;
mod lexical;
pub mod links;
pub mod pages;
mod parents;
mod passage;
mod pointers;
pub mod query;
pub mod rank;
mod referents;
pub mod semantic;
mod stem;
pub mod ties;
mod values;
pub mod words;

pub use rank::calendar_day;

use std::collections::{HashMap, HashSet};
use std::path::Path;
use std::sync::Arc;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use crate::encoder::Settings;
use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::resident::pictures::Pictures;
use crate::resident::{matrix, Resident};
use crate::store::{Control, Window, STORE_FILE};
use crate::units;

use pages::{Page, Pages, Stored};
use parents::Parents;
use passage::Passage;
use query::Query;
use rank::Scored;
use ties::{beats, Bounds, Contest, Held, Lane};

/// The query length from which the worker may rerank (`find_policy.should_rerank`).
const RERANK_WORDS: usize = 5;
/// `CandidateBundle.neutral_prefix`: the first places of the ranking without the type factors.
const NEUTRAL: usize = 3;

/// The `search` part of a request's `state`, as `read_engine_search_state.search_frame_state` builds it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// The version of the stemmer that wrote the text index.
    stemmer: String,
    /// The files that the vocabulary below was read from.
    overlays: Vec<Overlay>,
    derived: Derived,
    pages: pages::Config,
    pictures: pointers::Pictures,
    passages: passage::Passages,
    parts: parents::Parts,
    values: values::Values,
    /// Stems that carry a question's grammar (`find_policy._function_word_stems`).
    function_stems: HashSet<String>,
    referents: referents::Config,
    policy: rank::Policy,
    pub ranking: rank::Config,
    pub graph: graph::Config,
    units: units::Vocabulary,
    /// The worker's day, `YYYY-MM-DD`.
    pub today: String,
    corrections: Corrections,
    /// `commands.op_ask_memory`'s own limit.
    default_limit: i64,
    /// While the release gate acts: how many more hits a search looks for, so that the gate can drop some.
    release_gate: Option<i64>,
    /// How many hits carry their citations (`page_citations.RECALL_HITS`).
    cited_hits: usize,
    moves: Moves,
    /// Whether the worker may rerank a search by its own rule.
    auto_rerank: bool,
    /// Whether the worker ranks by embeddings, and then with what, when the engine can do the same.
    embeddings: bool,
    pub vectors: Option<semantic::Vectors>,
    /// The pictures' vectors, when the worker ranks pictures by what they show.
    images: Option<images::Images>,
    recordings: semantic::Recordings,
    /// Whether the vocabularies are bound to instances (`vocabulary.instances.configuration`).
    instances: bool,
}

impl State {
    pub fn units(&self) -> &crate::units::Vocabulary {
        &self.units
    }

    /// The day of the request.
    pub fn day(&self) -> Result<(u32, u32, u32), Reason> {
        calendar_day(&self.today).ok_or(Reason::BadFrame)
    }

    pub fn pages<'a>(&'a self, reader: &'a Reader<'a>) -> Pages<'a> {
        Pages::new(reader, &self.pages, &self.passages, Path::new(&self.corrections.receipts))
    }
}

/// An overlay file and the digest of the bytes that the worker read, or none when it does not exist.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Overlay {
    path: String,
    sha256: Option<String>,
}

/// What `store_meta` must record for the derived rows to be the worker's own (`vault_store.rederive.read`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Derived {
    overlay_revision_key: String,
    registry_revision_key: String,
    owner_schema_key: String,
    owner_schema: i64,
    admission_key: String,
    admission: i64,
    catalogue_schema: String,
}

/// `source_corrections`: where a correction of a Source is recorded, and the types of such a page.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Corrections {
    receipts: String,
    types: HashSet<String>,
}

/// The next steps that a search names (`read_next_action.move`), each as the JSON text of the step.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Moves {
    /// The step of a search without a hit.
    miss: String,
    /// The step that shows a file of each kind that the caller's surface reads.
    views: HashMap<String, String>,
    /// What stands for the file in those steps.
    place: String,
}

impl Moves {
    /// The step that shows this file, when the surface reads its kind.
    fn view(&self, kind: Option<&str>, file: Option<&str>) -> Result<Option<J>, Reason> {
        let file = file.filter(|file| !file.is_empty());
        let (Some(text), Some(file)) = (kind.and_then(|kind| self.views.get(kind)), file) else { return Ok(None) };
        fn place(value: &mut J, held: &str, file: &str) {
            match value {
                J::Str(text) if text == held => *text = file.to_owned(),
                J::Arr(items) => items.iter_mut().for_each(|item| place(item, held, file)),
                J::Obj(entries) => entries.iter_mut().for_each(|(_, value)| place(value, held, file)),
                _ => {}
            }
        }
        let mut step = Self::step(text)?;
        place(&mut step, &self.place, file);
        Ok(Some(step))
    }

    fn step(text: &str) -> Result<J, Reason> {
        serde_json::from_str(text).map_err(|_| Reason::BadFrame)
    }
}

/// A search the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    search: State,
    query: Query,
    /// The person or the thing that the query asks for by a noun.
    cue: Option<referents::Cue>,
    /// The query's vector; none while the encoder loads.
    vector: Option<Vec<f32>>,
    /// The same query among pictures; none until a search met one.
    pictured: Option<Vec<f32>>,
}

/// The owner's request, at one of these `doors`, over a vault whose vocabularies the engine reads as the worker does.
/// Recall asks for the same. It reads no store.
pub fn open(request: &Request, doors: &[&str]) -> Result<(read::State, State), Reason> {
    let read = read::admit_owner(request, doors)?;
    let search = request.state.get("search").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    let vault = &read.vault;
    let root = Path::new(&vault.root);
    let prefix = vault.managed_prefix.strip_suffix('/').unwrap_or(&vault.managed_prefix);
    let placed = match vault.layout.as_str() {
        "nested" => read::plain_segment(prefix),
        "root" => prefix.is_empty(),
        _ => false,
    };
    if !vault.store_mode {
        return Err(Reason::FileMode);
    }
    if !vault.held_fs {
        return Err(Reason::HeldFs);
    }
    if vault.custody
        || !root.is_absolute()
        || !placed
        || Path::new(&vault.managed) != root.join(prefix)
        || !vault.layer_roots.iter().all(|layer| layer.is_ascii())
    {
        return Err(Reason::VaultLayout);
    }
    if search.stemmer != stem::VERSION || search.instances || !search.ranking.ported() {
        return Err(Reason::RegistrySkew);
    }
    read::governance_inert(vault)?;
    if search.embeddings != search.vectors.is_some() {
        return Err(Reason::VectorLane);
    }
    for overlay in search.overlays.iter().filter(|overlay| overlay.sha256.is_none()) {
        if read::present(&root.join(&overlay.path))? {
            return Err(Reason::RegistrySkew);
        }
    }
    Ok((read, search))
}

/// The decisions that read no store. They run before the window opens.
pub fn admit(request: &Request, resident: &Arc<Resident>) -> Result<Admitted, Reason> {
    let (read, search) = open(request, &["mcp"])?;
    let asked = arguments(&request.args, search.default_limit)?;
    let mut query = Query::parse(&asked.query, asked.limit, search.release_gate.unwrap_or(0))?;
    query.never_rerank = asked.never_rerank;
    // A shorter question is reranked when its word and vector ranks disagree, so vectors make each one a case.
    if search.auto_rerank && !query.never_rerank && (search.embeddings || query.word_count() >= RERANK_WORDS) {
        return Err(Reason::Reranker);
    }
    let cue = referents::Cue::of(&query.text, &search.referents).map_err(|_| Reason::ArgsUnported)?;
    // Encoding takes most of a search's time, so it happens before the window opens.
    let encoded = |settings: Option<&Settings>, lane: Reason| match settings.map(|settings| resident.encoder(settings)) {
        None | Some(Err(Reason::Warming)) => Ok(None),
        Some(encoder) => encoder?.query(&query.text).map(Some).map_err(|_| lane),
    };
    let vector = encoded(search.vectors.as_ref().map(|vectors| &vectors.encoder), Reason::VectorLane)?;
    let pictures = search.images.as_ref().and_then(|images| images.encoder.as_ref());
    let pictured = encoded(pictures.filter(|_| resident.pictured()), Reason::ImageLane)?;
    Ok(Admitted { read, search, query, cue, vector, pictured })
}

/// `search_memory`'s arguments (`public_tools.SearchMemory`) that the port applies.
#[derive(Debug, PartialEq)]
struct Asked {
    query: String,
    limit: i64,
    /// The caller ruled out a rerank (`options.rerank` false) instead of leaving it to the worker's own rule.
    never_rerank: bool,
}

fn arguments(args: &Value, default_limit: i64) -> Result<Asked, Reason> {
    let mut asked = Asked { query: String::new(), limit: default_limit, never_rerank: false };
    let mut query = None;
    for (key, value) in args.as_object().ok_or(Reason::ArgsUnported)? {
        match key.as_str() {
            _ if value.is_null() => {}
            "query" => query = value.as_str(),
            // Zero asks for nothing and a negative limit for one hit: both are rare, and Python answers them.
            "limit" => asked.limit = value.as_i64().filter(|limit| *limit > 0).ok_or(Reason::ArgsUnported)?,
            "options" => {
                for (option, value) in value.as_object().ok_or(Reason::ArgsUnported)? {
                    match (option.as_str(), value) {
                        (_, Value::Null) => {}
                        ("rerank", Value::Bool(false)) => asked.never_rerank = true,
                        ("rerank", Value::Bool(true)) => return Err(Reason::Reranker),
                        _ => return Err(Reason::ArgsUnported),
                    }
                }
            }
            _ => return Err(Reason::ArgsUnported),
        }
    }
    asked.query = query.ok_or(Reason::ArgsUnported)?.to_owned();
    Ok(asked)
}

/// One selected page and the text that shows why.
struct Selected {
    path: String,
    page: std::rc::Rc<Page>,
    stored: Stored,
    excerpt: String,
    passage: Option<Passage>,
}

/// The lanes that ranked, each page by its place from 1.
struct Ranks {
    bm25: HashMap<String, i64>,
    keyword: HashMap<String, i64>,
    vector: HashMap<String, (i64, f32)>,
    clip: HashMap<String, (i64, f32)>,
    expansion: graph::Expansion,
}

pub fn serve(
    request: &Request,
    admitted: &Admitted,
    window: &mut Window,
    resident: &Arc<Resident>,
) -> Result<Reply, Reason> {
    let Admitted { read: state, search, query, cue, vector, pictured } = admitted;
    let control = window.control();
    // Whatever is missing loads beside the rest, so that one refusal warms all of it.
    let mut cold = false;
    let pictures = match &search.images {
        None => None,
        Some(images) => match pictures(window, request, resident, images, &control) {
            Err(Reason::Warming) => {
                cold = true;
                None
            }
            found => found?,
        },
    };
    if pictures.is_some() && pictured.is_none() {
        let encoder = search.images.as_ref().and_then(|images| images.encoder.as_ref()).ok_or(Reason::ImageLane)?;
        if let Err(reason) = resident.encoder(encoder) {
            if reason != Reason::Warming {
                return Err(reason);
            }
        }
        cold = true;
    }
    if let Some(vectors) = &search.vectors {
        let sidecar = Path::new(&vectors.sidecar.file);
        if !window.granted(sidecar) {
            return Err(Reason::VectorLane);
        }
        // The vectors' snapshot comes before the store's, so the store's log names every page that changed after it.
        window.read(sidecar)?;
    }
    let values = Path::new(&search.values.file);
    let kept = window.granted(values);
    if kept {
        window.read(values)?;
    } else if read::present(&request.store.root.join(values))? {
        return Err(Reason::DatasetValues);
    }
    read::recall_settled(window, state, &control)?;
    let revision = window.revision;
    window.read(Path::new(STORE_FILE))?;
    let window = &*window;
    let conn = window.opened(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state };
    current(&reader, search)?;
    let pages = search.pages(&reader);
    let depth = search.ranking.depth(query.pool);
    let (sidecar, lane) = match &search.vectors {
        None if cold => return Err(Reason::Warming),
        None => (None, Lane::default()),
        Some(vectors) => {
            let name = Path::new(&vectors.sidecar.file);
            let sidecar = window.opened(name)?;
            let width = vectors.sidecar.width(sidecar)?;
            let matrix = resident.pages(sidecar, &request.store, name, width, &control)?;
            let vector = vector.as_ref().filter(|_| !cold).ok_or(Reason::Warming)?;
            let withheld = vectors.sidecar.withheld(conn, sidecar, &control)?;
            let most = depth * semantic::ROWS_PER_PAGE;
            let near =
                matrix.nearest(vector, most, |path| Ok(!withheld.contains(path) && pages.recalled(path)?))?;
            let rows = matrix::exact(sidecar, vector, near, &control)?;
            // Python reports a lane without rows as partial when some of them wait for their page.
            if rows.is_empty() && !withheld.is_empty() {
                return Err(Reason::DerivationBehind);
            }
            (Some(sidecar), Lane::new(&rows, most, depth))
        }
    };
    let index = if kept { Some(window.opened(values)?) } else { None };
    values::quiet(&reader, index, search, query, &pages, revision)?;
    let clip = match (&pictures, pictured) {
        (Some(pictures), Some(vector)) => images::lane(pictures, vector, &search.ranking, depth, |path| {
            // Python looks for the page's file, and drops the picture of a page that has none yet.
            let held = pages.recalled(path)?;
            if held && !read::present(&Path::new(&state.vault.root).join(path))? {
                return Err(Reason::ProjectionBehind);
            }
            Ok(held)
        })?,
        _ => Lane::default(),
    };
    let mut parents = Parents::new(&reader, &pages, &search.parts);
    let bm25 = parents.collapse(&lexical::bm25(&reader, query, depth)?)?;
    let keyword = parents.collapse(&lexical::keyword(&reader, query, depth)?)?;
    let (lane, clip) = (lane.collapse(&mut parents)?, clip.collapse(&mut parents)?);
    let run = Run { reader: &reader, search, query, cue: cue.as_ref(), pages: &pages, sidecar, pictures: pictures.as_deref() };
    let field = run.field(lane, clip, bm25, keyword, parents.joined)?;
    let mut served: Option<Reply> = None;
    for expansion in field.expansions(&search.graph)? {
        let (selected, ranks) = run.select(&field, expansion)?;
        control.stop_reason().map_or(Ok(()), Err)?;
        let reply = run.render(request, selected, &ranks, revision)?;
        // Which order of its seeds Python holds is not known here, so all of them must say the same.
        if served.as_ref().is_some_and(|first| first.reply != reply.reply) {
            return Err(Reason::VectorLane);
        }
        served.get_or_insert(reply);
    }
    served.ok_or(Reason::VectorLane)
}

/// The pictures that the worker ranks by what they show, or none when it holds none (`_prepare_clip_query`).
fn pictures(
    window: &mut Window,
    request: &Request,
    resident: &Arc<Resident>,
    images: &images::Images,
    control: &Control,
) -> Result<Option<Arc<Pictures>>, Reason> {
    let name = Path::new(&images.file);
    if !window.granted(name) {
        return if read::present(&request.store.root.join(name))? { Err(Reason::ImageLane) } else { Ok(None) };
    }
    let conn = window.read(name)?;
    let held: Option<bool> = conn.query_row("SELECT EXISTS(SELECT 1 FROM images)", [], |row| row.get(0)).ok();
    if !held.ok_or(Reason::ImageLane)? {
        return Ok(None);
    }
    let rows = resident.pictures(conn, &request.store, name, control);
    match (rows, &images.encoder) {
        (Err(Reason::Warming), Some(encoder)) => resident.encoder(encoder).and(Err(Reason::Warming)),
        (rows, _) => rows.map(Some),
    }
}

/// The derived rows are whole and were written by the worker's own vocabulary, parser and schema.
pub fn current(reader: &Reader, search: &State) -> Result<(), Reason> {
    let derived = &search.derived;
    let meta = |key: &str| -> Result<Option<String>, Reason> {
        reader
            .conn
            .prepare_cached("SELECT value FROM store_meta WHERE key = ?")
            .and_then(|mut statement| statement.query_row([key], |row| row.get(0)).optional())
            .map_err(reader.fail(Reason::StoreError))
    };
    let number = |key: &str| Ok(meta(key)?.and_then(|value| value.parse::<i64>().ok()));
    reader.parser_current()?;
    let changed = match meta(&derived.overlay_revision_key)? {
        None => Some(0),
        Some(value) => value.parse::<i64>().ok(),
    };
    let reflected = number(&derived.registry_revision_key)?;
    let settled = matches!((reflected, changed), (Some(reflected), Some(changed)) if reflected >= changed)
        && number(&derived.owner_schema_key)?.is_some_and(|owner| owner >= derived.owner_schema)
        && number(&derived.admission_key)? == Some(derived.admission);
    let (waiting, schema): (bool, Option<String>) = reader
        .conn
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM store_derivation_queue), \
             (SELECT value FROM meta WHERE key = 'schema_version')",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .map_err(reader.fail(Reason::DerivationBehind))?;
    if !settled || waiting || schema.as_deref() != Some(&derived.catalogue_schema) {
        return Err(Reason::DerivationBehind);
    }
    for overlay in &search.overlays {
        let held: Option<String> = reader
            .conn
            .prepare_cached("SELECT sha256 FROM store_pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([&overlay.path], |row| row.get(0)).optional())
            .map_err(reader.fail(Reason::StoreError))?;
        if held != overlay.sha256 {
            return Err(Reason::RegistrySkew);
        }
    }
    Ok(())
}

fn places(lane: &[String]) -> HashMap<String, i64> {
    let mut places = HashMap::new();
    for (at, path) in lane.iter().enumerate() {
        places.entry(path.clone()).or_insert(at as i64 + 1);
    }
    places
}

/// What one search ranks, before the graph's pages join it.
struct Field {
    lane: Lane,
    clip: Lane,
    /// The lanes that match words, without the votes that are withheld.
    bm25: Vec<String>,
    keyword: Vec<String>,
    /// The Sources that a page of theirs brought into a lane.
    joined: HashSet<String>,
    reach: graph::Reach,
    /// The groups of seeds that share their places.
    shared: Vec<std::ops::Range<usize>>,
    /// The recency lane.
    recent: Vec<String>,
    weights: [f64; rank::LANES.len()],
    depth: usize,
}

impl Field {
    /// What the graph adds in each order that the seeds can have.
    fn expansions(&self, config: &graph::Config) -> Result<Vec<graph::Expansion>, Reason> {
        let primary: HashSet<&str> = self.lane.ranking.iter().chain(&self.bm25).map(String::as_str).collect();
        let mut found: Vec<graph::Expansion> = Vec::new();
        for order in self.reach.orders(&self.shared, &primary).ok_or(Reason::VectorLane)? {
            let expansion = self.reach.expand(config, &order, &primary);
            if !found.contains(&expansion) {
                found.push(expansion);
            }
        }
        Ok(found)
    }
}

/// One search over one snapshot of the store.
#[derive(Clone, Copy)]
struct Run<'a> {
    reader: &'a Reader<'a>,
    search: &'a State,
    query: &'a Query,
    cue: Option<&'a referents::Cue>,
    pages: &'a Pages<'a>,
    sidecar: Option<&'a Connection>,
    pictures: Option<&'a Pictures>,
}

impl Run<'_> {
    /// The lanes and the graph's edges at the best pages (`find_candidates.collect_candidates`).
    fn field(
        &self,
        lane: Lane,
        clip: Lane,
        bm25: Vec<String>,
        keyword: Vec<String>,
        joined: HashSet<String>,
    ) -> Result<Field, Reason> {
        let Run { reader, search, query, pages, .. } = *self;
        let config = &search.ranking;
        let depth = config.depth(query.pool);
        let weights = *config.weights(&search.policy, &query.text)?;
        let withheld =
            semantic::withheld(query, &lane, [&bm25, &keyword], &weights, config, depth, &search.function_stems, pages)?;
        let voting = |lane: Vec<String>| -> Vec<String> {
            lane.into_iter().filter(|path| !withheld.contains(path)).collect()
        };
        let (bm25, keyword) = (voting(bm25), voting(keyword));

        let mut seeds: Vec<String> = Vec::new();
        for path in [&lane.ranking, &bm25].into_iter().flat_map(|lane| lane.iter().take(config.graph_seed_cap)) {
            if seeds.contains(path) {
                continue;
            }
            let ranked = lane.best.contains_key(path);
            // Python has such a page in the lane or not, and then only its words make it a seed.
            if (!ranked || lane.unsure(path)) && !self.holds_words(path)? {
                if ranked {
                    return Err(Reason::VectorLane);
                }
                continue;
            }
            seeds.push(path.clone());
        }
        let shared = lane.shared(config.graph_seed_cap).ok_or(Reason::VectorLane)?;
        if !search.graph.enabled {
            return Err(Reason::RegistrySkew);
        }
        let today = calendar_day(&search.today).ok_or(Reason::BadFrame)?;
        let reach = graph::Reach::read(reader, &search.graph, &search.units, today, seeds, |path| pages.recalled(path))?;
        // The graph brings in only what the text lanes lack, so whether they hold the page must be known.
        if lane.edge().any(|path| !bm25.contains(path) && reach.reaches(path)) {
            return Err(Reason::VectorLane);
        }
        let recent = if search.policy.temporal(&query.text)? {
            let lanes = [&lane.ranking[..], &bm25, &keyword, &clip.ranking];
            let sure = |path: &String| {
                let held = |lane: &Lane| lane.ranking.contains(path) && !lane.unsure(path);
                bm25.contains(path) || keyword.contains(path) || held(&lane) || held(&clip)
            };
            if lane.edge().chain(clip.edge()).any(|path| !sure(path)) {
                return Err(Reason::VectorLane);
            }
            rank::recency(&lanes, depth, |path| pages.facts(path))?
        } else {
            Vec::new()
        };
        Ok(Field { lane, clip, bm25, keyword, joined, reach, shared, recent, weights, depth })
    }

    /// Whether the query's own words support a page that no lane ranks by meaning.
    fn holds_words(&self, path: &str) -> Result<bool, Reason> {
        let page = self.pages.page(path)?;
        Ok(self.query.literal_in(&page.title_norm, &page.body_norm) || self.query.stems_in(&page.stems))
    }

    /// The pages that become hits, in order (`find._find_semantic`), when they are the same in every order of the
    /// rows that score alike.
    fn select(&self, field: &Field, expansion: graph::Expansion) -> Result<(Vec<Selected>, Ranks), Reason> {
        let Run { search, query, pages, .. } = *self;
        let Field { lane, clip, bm25, keyword, recent, weights, depth, .. } = field;
        let config = &search.ranking;
        // `rank::LANES`.
        let lanes = [&lane.ranking[..], bm25, keyword, &clip.ranking, &expansion.ranking, recent];
        let fused = rank::fuse(&lanes, weights, config);
        let facts = |path: &str| pages.facts(path);
        let ranked = rank::adjust(&fused, config, &search.policy, true, *depth, facts)?;
        let neutral = rank::adjust(&fused, config, &search.policy, false, NEUTRAL, facts)?;

        let graphed: HashSet<&str> = expansion.ranking.iter().map(String::as_str).collect();
        let literal: HashSet<&str> = keyword.iter().map(String::as_str).collect();
        let vouched = |path: &str| {
            lane.best.contains_key(path)
                || clip.best.contains_key(path)
                || graphed.contains(path)
                || literal.contains(path)
        };
        // Whether the page can be a hit, wherever it ranks.
        let eligible = |path: &str| -> Result<bool, Reason> {
            if !pages.admissible(path)? {
                return Ok(false);
            }
            // A frame or a part that ranked for its Source vouches for it and adds its own fields.
            if field.joined.contains(path) {
                return Err(Reason::PageUnported);
            }
            if vouched(path) {
                return Ok(true);
            }
            let page = pages.page(path)?;
            Ok(query.literal_in(&page.title_norm, &page.body_norm)
                || query.supported(&page.stems, &search.function_stems))
        };
        let mut selected: Vec<Selected> = Vec::new();
        for (path, _) in &ranked {
            if selected.len() >= query.shown {
                break;
            }
            if eligible(path)? {
                let bare = clip.best.contains_key(path) || graphed.contains(path.as_str());
                selected.push(self.hit(path, field, vouched(path), bare)?);
            }
        }
        let mut leading: Vec<String> = neutral.into_iter().take(NEUTRAL).map(|(path, _)| path).collect();
        let contest = Contest {
            lanes: [
                Held::Open(lane),
                Held::fixed(bm25),
                Held::fixed(keyword),
                Held::Open(clip),
                Held::fixed(&expansion.ranking),
                Held::fixed(recent),
            ],
            weights,
            config,
        };
        if contest.open() {
            self.settled(&contest, &fused, &selected, *depth, eligible)?;
            leading = self.leading(&contest, &fused)?;
        }
        // A captured Source that leads without the type factors can join the hits for its transcript alone, and
        // `stored` refuses a page that holds one.
        for path in &leading {
            if pages.is_source(path) && !selected.iter().any(|held| held.path == *path) && pages.admissible(path)? {
                pages.stored(path, &*pages.page(path)?)?;
            }
        }
        let scored =
            |lane: &Lane| lane.ranking.iter().zip(1..).map(|(path, at)| (path.clone(), (at, lane.best[path].1))).collect();
        let ranks = Ranks {
            bm25: places(bm25),
            keyword: places(keyword),
            vector: scored(lane),
            clip: scored(clip),
            expansion,
        };
        Ok((selected, ranks))
    }

    /// Each page that lanes rank, with the least and the most that it can score.
    fn bounds(&self, contest: &Contest, fused: &Scored, prefer_compiled: bool) -> Result<Vec<(String, Bounds)>, Reason> {
        let search = self.search;
        let weigh = |raw, path: &str| {
            let facts = self.pages.facts(path)?;
            rank::weigh(raw, &facts, &search.ranking, &search.policy, prefer_compiled)
        };
        contest
            .pages(fused)
            .into_iter()
            .map(|path| {
                let Bounds { low, high } = contest.bounds(&path);
                let bounds = Bounds { low: weigh(low, &path)?, high: weigh(high, &path)? };
                Ok((path, bounds))
            })
            .collect()
    }

    /// Refuses unless `selected` are the hits, in this order, wherever the rows that score alike stand.
    fn settled(
        &self,
        contest: &Contest,
        fused: &Scored,
        selected: &[Selected],
        depth: usize,
        eligible: impl Fn(&str) -> Result<bool, Reason>,
    ) -> Result<(), Reason> {
        let pages = self.bounds(contest, fused, true)?;
        let find = |path: &str| pages.iter().find(|(held, _)| held == path).map(|(path, bounds)| (path.as_str(), *bounds));
        let picks: Vec<(&str, Bounds)> = selected.iter().filter_map(|held| find(&held.path)).collect();
        let sure = picks.len() == selected.len()
            && picks.iter().all(|(path, _)| !contest.unsure(path))
            && picks.windows(2).all(|pair| beats(pair[0], pair[1]));
        if !sure {
            return Err(Reason::VectorLane);
        }
        let mut ahead = 0;
        for (path, bounds) in &pages {
            if picks.iter().any(|(held, _)| held == path) {
                continue;
            }
            let beaten = picks.last().is_some_and(|last| beats(*last, (path, *bounds)));
            ahead += usize::from(!beaten);
            let joins = selected.len() < self.query.shown || !beaten;
            // A page that a lane may lack counts as one that it holds.
            if joins && if contest.unsure(path) { self.pages.admissible(path)? } else { eligible(path)? } {
                return Err(Reason::VectorLane);
            }
        }
        // Past the depth, pages keep the order that they had before their factors.
        if ahead + picks.len() > depth { Err(Reason::VectorLane) } else { Ok(()) }
    }

    /// Every page that can be among the first without the type factors.
    fn leading(&self, contest: &Contest, fused: &Scored) -> Result<Vec<String>, Reason> {
        let pages = self.bounds(contest, fused, false)?;
        let behind = |path: &str, bounds: Bounds| {
            pages.iter().filter(|(other, held)| beats((other, *held), (path, bounds))).take(NEUTRAL).count() >= NEUTRAL
        };
        Ok(pages.iter().filter(|(path, bounds)| !behind(path, *bounds)).map(|(path, _)| path.clone()).collect())
    }

    /// The hit at `path` and the text that shows why. `vouched` when a lane other than BM25 ranks it, and `bare` when
    /// that lane reads no text.
    fn hit(&self, path: &str, field: &Field, vouched: bool, bare: bool) -> Result<Selected, Reason> {
        let Run { reader, search, query, pages, sidecar, pictures, .. } = *self;
        let moment = |row: &i64| pictures.is_some_and(|pictures| pictures.row(*row as usize).1.is_some());
        // A hit that a moment of a video brought names that moment.
        if field.clip.rows(path).iter().any(moment) {
            return Err(Reason::PageUnported);
        }
        let page = pages.page(path)?;
        let stored = pages.stored(path, &page)?;
        let by_stem = || excerpt::by_stem(&stored.text, query).map_err(|_| Reason::PageUnported);
        let literal = excerpt::literal(&stored.text, query);
        let matched = match &literal {
            Some(excerpt) => Some(excerpt.clone()),
            None if !vouched => Some(by_stem()?),
            None if bare => Some(excerpt::leading(&stored.text.body)),
            None => None,
        };
        let shown = |chunk: Option<String>| -> Result<(String, Option<Passage>), Reason> {
            let excerpt = match (&literal, &chunk) {
                // A chunk can hold words that the extraction withheld, so its text is not shown.
                (literal, _) if stored.cut => {
                    literal.clone().filter(|literal| !literal.is_empty()).map_or_else(by_stem, Ok)?
                }
                (_, Some(chunk)) => semantic::excerpt(chunk, &page.title, matched.as_deref()),
                _ => matched.clone().unwrap_or_default(),
            };
            let passage = match &stored.extracted {
                None => None,
                Some(text) => {
                    let title = if chunk.is_some() { pages.written_title(path)? } else { None };
                    search.passages.around(text, title.as_deref(), chunk.as_deref(), query)?
                }
            };
            Ok((excerpt, passage))
        };
        let mut chunks = Vec::new();
        if let Some(sidecar) = sidecar {
            for row in field.lane.rows(path) {
                chunks.push(semantic::chunk_text(reader, sidecar, path, row)?);
            }
        }
        chunks.dedup();
        let mut chunks = chunks.into_iter();
        let (excerpt, passage) = shown(chunks.next())?;
        // Any of the chunks that score alike can be the one that Python shows.
        for chunk in chunks {
            if shown(Some(chunk))? != (excerpt.clone(), passage.clone()) {
                return Err(Reason::VectorLane);
            }
        }
        // Python scores the lines of a recording that a hit lists, which needs the vector lane.
        if sidecar.is_some() && semantic::lists_recording(reader, &search.recordings, path)? {
            return Err(Reason::PageUnported);
        }
        Ok(Selected { path: path.to_owned(), page, stored, excerpt, passage })
    }

    fn render(
        &self,
        request: &Request,
        selected: Vec<Selected>,
        ranks: &Ranks,
        revision: Option<i64>,
    ) -> Result<Reply, Reason> {
        let Run { reader, search, query, pages, .. } = *self;
        let cited = !selected.is_empty() && citations::kept(reader)?;
        let mut links = links::Links::new(reader);
        let linking: Vec<_> =
            selected.iter().map(|held| (held.path.as_str(), &*held.page, held.stored.attributed)).collect();
        let pointed = search.pictures.attach(reader, pages, &links, &linking)?;
        let mut hits = Vec::new();
        let mut records = Vec::new();
        let mut logged = Vec::new();
        // The first file that the caller can look at: a hit's own, else a linked picture.
        let (mut own, mut linked) = (None, None);
        for (at, (held, pointed)) in selected.iter().zip(pointed).enumerate() {
            let Selected { path, page, stored, excerpt, passage } = held;
            let file = stored.file.clone().map_or_else(|| projected(reader, path), Ok)?;
            let id = identity(reader, path)?;
            let memory_ref = id.as_ref().map(|id| format!("{}{id}", reader.state.names.ref_prefix));
            let page_type = page.page_type.as_ref().map_or(J::Null, J::str);
            let facts = pages.facts(path)?;
            let mut hit = vec![
                ("id".to_owned(), J::Str(read::page_id(id.as_deref(), path, &file))),
                ("type".to_owned(), page_type.clone()),
                ("title".to_owned(), J::str(&page.title)),
                ("updated".to_owned(), J::str(&page.updated)),
            ];
            let shown = excerpt::compact(excerpt);
            if !shown.is_empty() {
                let shown = if reader.state.surface.links_by_title { links.render(&shown)? } else { shown };
                hit.push(("excerpt".to_owned(), J::Str(shown)));
            }
            if let Some(provenance) = ranks.expansion.provenance.get(path) {
                let shown = provenance.to_json();
                // The page that led to this hit is named too, so the door decides its release beside the hits'.
                if !selected.iter().any(|held| held.path == provenance.seed) {
                    records.push(Record {
                        path: provenance.seed.clone(),
                        unit: provenance.seed.clone(),
                        revision: pages.revision(&provenance.seed)?,
                        fragment: serde_json::to_string(&shown).map_err(|_| Reason::StoreError)?,
                    });
                }
                hit.push(("graph".to_owned(), shown));
            }
            hit.extend(self.media(path, page)?);
            if own.is_none() {
                own = search.moves.view(page.media_type.as_deref(), page.media_file.as_deref())?;
            }
            if !pointed.pictures.is_empty() {
                for pointer in &pointed.pictures {
                    if linked.is_none() {
                        linked = search.moves.view(Some(&search.pictures.kind), Some(&pointer.file))?;
                    }
                    // Each names another page, whose release the door decides too.
                    records.push(Record {
                        path: pointer.path.clone(),
                        unit: pointer.path.clone(),
                        revision: pages.revision(&pointer.path)?,
                        fragment: serde_json::to_string(&pointer.shown).map_err(|_| Reason::StoreError)?,
                    });
                }
                let shown = pointed.pictures.into_iter().map(|pointer| pointer.shown).collect();
                hit.push(("pictures".to_owned(), J::Arr(shown)));
            }
            if pointed.more {
                hit.push(("pictures_truncated".to_owned(), J::Bool(true)));
            }
            if let Some(Passage { text, offset, length }) = passage {
                hit.push(("matched_part".to_owned(), J::Int(1)));
                let passage = [
                    ("text", J::str(text)),
                    ("part", J::Int(1)),
                    ("offset", J::Int(*offset as i64)),
                    ("length", J::Int(*length as i64)),
                ];
                hit.push(("passage".to_owned(), J::obj(passage)));
            }
            if let Some(status) = facts.status.as_deref().filter(|status| *status != "active") {
                hit.push(("status".to_owned(), J::str(status)));
            }
            if let (Some(memory_ref), Some(id)) = (&memory_ref, &id) {
                if facts.page_type.as_ref().is_some_and(|held| search.corrections.types.contains(held))
                    && read::present(&Path::new(&search.corrections.receipts).join(format!("{id}.json")))?
                {
                    return Err(Reason::PageUnported);
                }
                hit.push(("ref".to_owned(), J::str(memory_ref)));
                if cited && at < search.cited_hits {
                    citations::uncited(reader, id)?;
                    hit.push(("cited_by_count".to_owned(), J::Int(0)));
                }
            }
            let hit = J::Obj(hit);
            records.push(Record {
                path: path.clone(),
                unit: memory_ref.unwrap_or_else(|| path.clone()),
                revision: stored.revision,
                fragment: serde_json::to_string(&hit).map_err(|_| Reason::StoreError)?,
            });
            hits.push(hit);
            logged.push(J::obj([
                ("path", J::str(path)),
                ("type", page_type),
                ("signals", J::Obj(signals(path, ranks))),
            ]));
        }
        let count = hits.len();
        let summary = match count {
            0 => "Found no matches.".to_owned(),
            1 => "Found 1 match.".to_owned(),
            _ => format!("Found {count} matches."),
        };
        let mut reply = vec![("user_summary".to_owned(), J::Str(summary)), ("hits".to_owned(), J::Arr(hits))];
        if let Some((block, named)) = self.referents(&selected, ranks)? {
            reply.push(("referents".to_owned(), block));
            for entity in named {
                records.push(Record {
                    revision: pages.revision(&entity.path)?,
                    fragment: serde_json::to_string(&entity.shown).map_err(|_| Reason::StoreError)?,
                    unit: entity.reference.unwrap_or_else(|| entity.path.clone()),
                    path: entity.path,
                });
            }
        }
        let step = if count == 0 { Some(Moves::step(&search.moves.miss)?) } else { own.or(linked) };
        if let Some(step) = step {
            reply.push(("next_action".to_owned(), step));
        }
        Ok(Reply {
            id: Some(request.id.clone()),
            status: Status::Served,
            reason: None,
            reply: J::Obj(reply),
            records,
            intents: vec![logged_search(query, count, logged)],
            revision,
            timings: Timings::default(),
        })
    }

    /// The people and things that the query asks for, resolved over the hits.
    fn referents(&self, selected: &[Selected], ranks: &Ranks) -> Result<Option<(J, Vec<referents::Match>)>, Reason> {
        let Run { reader, search, pages, .. } = *self;
        let Some(cue) = self.cue else { return Ok(None) };
        let hits = selected.iter().map(|held| {
            let path = held.path.as_str();
            let lanes = [
                ("bm25", ranks.bm25.contains_key(path)),
                ("keyword", ranks.keyword.contains_key(path)),
                ("vector", ranks.vector.contains_key(path)),
            ];
            Ok(referents::Hit {
                path,
                facts: pages.facts(path)?,
                title: &held.page.title,
                body: (!held.stored.cut).then(|| held.stored.text.body.iter().collect()),
                lanes: lanes.into_iter().filter(|(_, ranked)| *ranked).map(|(lane, _)| lane).collect(),
            })
        });
        let hits = hits.collect::<Result<Vec<referents::Hit>, Reason>>()?;
        let day = calendar_day(&search.today).ok_or(Reason::BadFrame)?;
        let reach = if search.graph.enabled {
            let seeds: Vec<String> = search.referents.anchors(&hits).map(str::to_owned).collect();
            // Only an entity's page and another seed can meet a seed in the block.
            let entities = search.referents.root(reader);
            let known = seeds.clone();
            let meets = |path: &str| Ok(path.starts_with(&entities) || known.iter().any(|seed| seed == path));
            Some(graph::Reach::read(reader, &search.graph, &search.units, day, seeds, meets)?)
        } else {
            None
        };
        let ties: Vec<graph::Tie> = reach.iter().flat_map(|reach| reach.ties(&search.graph)).collect();
        referents::resolve(reader, pages, &search.referents, cue, &hits, &ties, search.release_gate.is_some())
    }

    /// What a hit says about the file that its page stands for.
    fn media(&self, path: &str, page: &Page) -> Result<Vec<(String, J)>, Reason> {
        let Run { reader, search, pages, .. } = *self;
        let mut shown = Vec::new();
        let mut show = |key: &str, value: Option<&String>| {
            if let Some(value) = value.filter(|value| !value.is_empty()) {
                shown.push((key.to_owned(), J::str(value)));
            }
        };
        show("media_type", page.media_type.as_ref());
        show("media_file", page.media_file.as_ref());
        show("capture_date_source", pages.capture_date_source(path)?.as_ref());
        if let Some(kind) = page.media_type.as_ref().map(|kind| kind.to_lowercase()) {
            // The lines of a recording and the moments of a video are shown by rules that are not ported.
            if search.recordings.kinds.contains(&kind) {
                return Err(Reason::PageUnported);
            }
            if search.pictures.kind == kind {
                show("label", search.pictures.label(reader, path)?.as_ref());
            }
        }
        Ok(shown)
    }
}

/// The page's own id when one valid row holds it and no other page does (`MemoryRefs._store_refs`).
fn identity(reader: &Reader, path: &str) -> Result<Option<String>, Reason> {
    let (status, id, holders): (String, Option<String>, i64) = reader
        .conn
        .prepare_cached(
            "SELECT i.status, i.exomem_id, \
             (SELECT count(*) FROM identities o WHERE o.status = 'valid' AND o.exomem_id = i.exomem_id) \
             FROM identities i WHERE i.path = ?",
        )
        .and_then(|mut statement| {
            statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?))).optional()
        })
        .map_err(reader.fail(Reason::StoreError))?
        .ok_or(Reason::PageUnported)?;
    match (status.as_str(), id) {
        ("missing", None) => Ok(None),
        ("valid", Some(id)) if holders == 1 && read::canonical_uuid(&id) => Ok(Some(id)),
        _ => Err(Reason::PageUnported),
    }
}

/// The digest of the page's file, which names the version in a hit's id (`page_names.read_identity`). The file can
/// carry a relations block that the stored body lacks. While a write waits for the projector or an owner's edit
/// is held, the file is another version or none, and Python answers from it.
fn projected(reader: &Reader, path: &str) -> Result<String, Reason> {
    reader
        .conn
        .prepare_cached(
            "SELECT sha256 FROM store_manifest m WHERE path = ?1 \
             AND NOT EXISTS(SELECT 1 FROM store_projection_queue q WHERE q.path = m.path) \
             AND NOT EXISTS(SELECT 1 FROM store_held h WHERE h.path = m.path)",
        )
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::StoreError))?
        .filter(|digest: &String| digest.len() == 64 && digest.is_ascii())
        .ok_or(Reason::ProjectionBehind)
}

/// `Hit.as_dict()["signals"]` for the lanes that this port has.
fn signals(path: &str, ranks: &Ranks) -> Vec<(String, J)> {
    let mut signals = Vec::new();
    let bm25 = ranks.bm25.get(path);
    if let Some(rank) = bm25 {
        signals.push(("bm25_rank".to_owned(), J::Int(*rank)));
    }
    // Python's `round`: from the exact value, half to even.
    let round = |value: f64, digits: usize| J::Float(format!("{value:.digits$}").parse().unwrap_or(0.0));
    let vector = ranks.vector.get(path);
    if let Some((rank, score)) = vector {
        signals.push(("vector_rank".to_owned(), J::Int(*rank)));
        signals.push(("vector_score".to_owned(), round(f64::from(*score), 4)));
    }
    if let Some((rank, score)) = ranks.clip.get(path) {
        signals.push(("clip_rank".to_owned(), J::Int(*rank)));
        signals.push(("clip_score".to_owned(), round(f64::from(*score), 4)));
    }
    if bm25.is_none() && vector.is_none() && ranks.expansion.provenance.contains_key(path) {
        signals.push(("graph_hop".to_owned(), J::Bool(true)));
    }
    if let Some(degree) = ranks.expansion.in_degree.get(path) {
        signals.push(("graph_in_degree".to_owned(), J::Int(*degree)));
    }
    if let Some(rank) = ranks.keyword.get(path) {
        signals.push(("keyword_rank".to_owned(), J::Int(*rank)));
    }
    signals
}

/// The row that `query_log.log_find_call` appends. The writer stamps its time and request.
fn logged_search(query: &Query, count: usize, top: Vec<J>) -> J {
    J::obj([
        ("kind", J::str("query_log")),
        ("query", J::str(&query.text)),
        ("mode", J::str("hybrid")),
        ("scope", J::str("kb")),
        ("filters", J::obj([("types", J::Null), ("projects", J::Null), ("tags", J::Null)])),
        ("limit", J::Int(query.asked)),
        ("rerank", if query.never_rerank { J::Bool(false) } else { J::Null }),
        ("prefer_compiled", J::Bool(true)),
        ("prefer_used", J::Bool(false)),
        ("graph", J::Bool(true)),
        ("n_results", J::Int(count as i64)),
        ("top_k", J::Arr(top)),
    ])
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// A filter or an option that the port ignored would return pages that the caller excluded.
    #[test]
    fn an_argument_the_port_does_not_apply_refuses() {
        let tide = |limit, never_rerank| Ok(Asked { query: "tide".to_owned(), limit, never_rerank });
        assert_eq!(arguments(&json!({"query": "tide", "limit": 500, "deep": null}), 15), tide(500, false));
        assert_eq!(arguments(&json!({"query": "tide"}), 15), tide(15, false));
        assert_eq!(arguments(&json!({"query": "tide", "options": {"rerank": false}}), 15), tide(15, true));
        for args in [
            json!({"query": "tide", "types": ["alpha"]}),
            json!({"query": "tide", "limit": 0}),
            json!({"query": "tide", "limit": true}),
            json!({"query": "tide", "deep": false}),
            json!({"query": "tide", "options": {"rerank": false, "mode": "keyword"}}),
            json!({"limit": 3}),
        ] {
            assert_eq!(arguments(&args, 15), Err(Reason::ArgsUnported), "{args}");
        }
    }
}
