//! The owner's search: MCP `search_memory` (`ask_memory`) with a query and a limit, answered from one store
//! snapshot (plan D1).
//!
//! Python is the oracle: `commands.op_ask_memory` reaches `find.find`, whose hybrid mode fuses the lanes of
//! `find_candidates.collect_candidates` and builds the hits. Each module here cites the function it follows.
//! A search that needs a lane, a field or a page kind the port does not carry refuses by name.
//!
//! The door computes the frame's `state.search` with the worker's own registries and settings
//! (`read_engine_search_state.search_frame_state`): vocabulary and constants, never a stage's result.

mod behind;
mod browse;
mod category_counts;
mod category_ties;
mod dataset;
mod excerpt;
mod expression;
mod filters;
mod frames;
pub mod graph;
mod images;
pub mod lexical;
mod long_rank;
pub mod links;
mod listing;
pub mod pages;
mod pagination;
mod paging;
mod parents;
mod people;
mod passage;
mod pointers;
mod preview_links;
pub mod query;
mod question_text;
pub use question_text::prove as prove_text;
pub mod rank;
mod referents;
mod refusal;
mod rest;
pub mod semantic;
mod unit_rank;
mod unit_search;
mod stem;
pub mod ties;
mod timed;
mod unfiled;
pub mod unit_hit;
pub mod units;
mod values;
pub mod words;

pub use rank::calendar_day;

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;
use std::rc::Rc;
use std::sync::Arc;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use crate::citations::Citations;
use crate::encoder::Settings;
use crate::fold;
use crate::json::J;
use crate::protocol::{unported, Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::resident::pictures::Pictures;
use crate::resident::{matrix, Resident};
use crate::store::{Control, Window, STORE_FILE};

use filters::{Eligible, Filters};
use frames::Scene;
use pages::{Page, Pages, Stored};
use parents::{Joined, Parents};
use passage::Passage;
use query::Query;
use refusal::Stop;
use semantic::Meaning;
use ties::{beats, Bounds, Contest, Held, Lane};
use values::Found;

/// The query length from which the worker may rerank (`find_policy.should_rerank`).
const RERANK_WORDS: usize = 5;
/// `CandidateBundle.neutral_prefix`: the first places of the ranking without the type factors.
const NEUTRAL: usize = 3;
/// `page_citations.RECALL_CITATIONS`: how many citations a hit names.
const CITATIONS: usize = 3;
/// The longest field of a filter that an error repeats: a key that `governance.scrubber` takes out has more characters.
const MOST_FIELD_NAME: usize = 19;
/// `page_citations._HIT_ITEM`: what a hit says of each.
const CITATION: [&str; 4] = ["ref", "label", "collection_title", "field"];

/// A sentence that states a number: the one for 1, and the one for more, cut at its number.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct NumberedSentence {
    one: String,
    more: Vec<String>,
}

impl NumberedSentence {
    fn of(&self, count: usize) -> String {
        if count == 1 { self.one.clone() } else { self.more.join(&count.to_string()) }
    }
}

/// The `search` part of a request's `state`, as `read_engine_search_state.search_frame_state` builds it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// The version of the stemmer that wrote the text index.
    stemmer: String,
    #[serde(default)]
    unicode: String,
    /// The files that the vocabulary below was read from.
    overlays: Vec<Overlay>,
    derived: Derived,
    /// What a reply says while the rows of a page are behind its bytes (`vault_store.read.registry_notice`).
    behind: String,
    /// What a reply says of the pages that wait for their vector (`commands._pages_waiting_notice`).
    waiting: NumberedSentence,
    pages: pages::Config,
    pictures: pointers::Pictures,
    passages: passage::Passages,
    parts: parents::Parts,
    frames: frames::Frames,
    values: values::Values,
    /// Stems that carry a question's grammar (`find_policy._function_word_stems`).
    function_stems: HashSet<String>,
    /// The words that a question's content words leave out (`working_set_index.STOPWORDS`).
    question_stops: HashSet<String>,
    referents: referents::Config,
    policy: rank::Policy,
    pub ranking: rank::Config,
    pub graph: graph::Config,
    units: units::Vocabulary,
    unit_notices: unit_search::Notices,
    /// The worker's day, `YYYY-MM-DD`.
    pub today: String,
    /// The types of a captured Source (`note_types.captured_source`).
    captured: HashSet<String>,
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
    /// The types of the pages whose transcripts a hit quotes (`note_types.raw`).
    quoted: HashSet<String>,
    /// How much of a recording its step shows on each side of the moment that matched, in seconds.
    moment_half: i64,
    /// `media_types.VISUAL_KINDS`: the kinds of file that the pictures' lane ranks.
    visual_kinds: HashSet<String>,
    /// Whether the vocabularies are bound to instances (`vocabulary.instances.configuration`).
    instances: bool,
    paging: Paging,
    listing: listing::Vocabulary,
    category_counts: category_counts::Config,
    /// The answer to a filter on a field that no page has (`structured_filters._parse_field`).
    unknown_field: refusal::Naming,
}

/// What the pages of a search are cut by, and the step that each names, as the JSON text of the step. None when the
/// caller's surface cannot search.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Paging {
    /// How deep the ranking of a continued page is read, which is also the largest page (`ranked_paging.POOL_DEPTH`).
    depth: i64,
    /// What a request that names no argument digests, by the name of the argument.
    defaults: BTreeMap<String, J>,
    /// The step to the next page of a ranking, cut where the count of the hits stands, and the same when it changed.
    more: Option<Vec<String>>,
    more_changed: Option<Vec<String>>,
    /// The step when the ranking has no deeper pool.
    narrow: Option<String>,
    /// The steps of a complete list of units: to its next page, the same when the memory changed, and the last page of one
    /// that changed.
    list_more: Option<String>,
    list_more_changed: Option<String>,
    list_changed: Option<String>,
    /// What the first line of a changed list adds (`unit_listing.CHANGED_SUMMARY`).
    list_changed_summary: String,
    refused: Refused,
}

/// The `error` of Python's reply to a `more` value that it refuses (`unit_listing`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Refused {
    not_returned: J,
    different_search: J,
    not_continuable: J,
}

/// `governance.projection_runtime._PROJECTED_CONTINUATION_PREFIX`: the start of a value that a search for another reader returned.
const PROJECTED: &str = "pc1.";

/// The `more` value of a request. Only the worker knows the values of a search for another reader.
fn more(args: &Value) -> Result<Option<&str>, Reason> {
    let more = args.get("more").and_then(Value::as_str);
    if more.is_some_and(|more| more.starts_with(PROJECTED)) { Err(Reason::ArgsUnported) } else { Ok(more) }
}

impl Paging {
    /// The page that a request asks for. Its digest names every argument that decides the ranking as `op_find` gets it,
    /// so an empty list and none are two requests.
    fn page(&self, args: &Value, limit: i64) -> Result<paging::Page, Stop> {
        let fields = self.fields(args, limit)?;
        let named: Vec<(&str, J)> = fields.iter().map(|(name, value)| (name.as_str(), value.clone())).collect();
        let request = paging::ranked_request_digest(&named, &[], false);
        let size = usize::try_from(limit.clamp(1, self.depth.max(1))).map_err(|_| Reason::BadFrame)?;
        let more = more(args)?;
        let of_a_list = more.is_some_and(|more| !paging::is_token(more));
        let cursor = match more {
            None => None,
            Some(more) if of_a_list => {
                listing::continued(more, &listing::digest(&fields)).map_err(|refusal| self.stop(refusal, more))?;
                None
            }
            Some(more) => Some(paging::decode(more, &request).map_err(|refusal| self.stop(refusal, more))?),
        };
        Ok(paging::Page { request, size, cursor, of_a_list })
    }

    /// Python's answer to the value `more` that no page follows from.
    fn stop(&self, refusal: paging::Refusal, more: &str) -> Stop {
        match refusal {
            paging::Refusal::DifferentSearch => Stop::Refused(self.refused.different_search.clone()),
            paging::Refusal::NotReturned if paging::beyond(more) => Stop::HandBack(Reason::ArgsUnported),
            paging::Refusal::NotReturned | paging::Refusal::TooLong => Stop::Refused(self.refused.not_returned.clone()),
        }
    }

    /// Each argument that a digest names, as `op_find` gets it.
    fn fields(&self, args: &Value, limit: i64) -> Result<BTreeMap<String, J>, Reason> {
        let mut fields = self.defaults.clone();
        let options = args.get("options").and_then(Value::as_object);
        for (name, value) in args.as_object().into_iter().chain(options).flatten().filter(|(_, value)| !value.is_null()) {
            if let Some(field) = fields.get_mut(name) {
                *field = J::deserialize(value).map_err(|_| Reason::ArgsUnported)?;
            }
        }
        fields.insert("limit".to_owned(), J::Int(limit));
        // Only a search that widens its categories names that, so every other one keeps its digest.
        if options.and_then(|options| options.get("widen_categories")) == Some(&Value::Bool(true)) {
            fields.insert("widen_categories".to_owned(), J::Bool(true));
        }
        Ok(fields)
    }

    /// The step that a page of `shown` hits asks for. None when the surface cannot search.
    fn step(&self, next: paging::Next, shown: usize) -> Result<Option<J>, Reason> {
        let count = shown.max(1).to_string();
        let text = match next {
            paging::Next::Narrow => self.narrow.clone(),
            paging::Next::More { changed: false } => self.more.as_ref().map(|text| text.join(&count)),
            paging::Next::More { changed: true } => self.more_changed.as_ref().map(|text| text.join(&count)),
        };
        text.map(|text| Moves::step(&text)).transpose()
    }

    /// The step that a page of a list of units asks for (`read_next_action.state`), beside the one of a search that finds
    /// nothing.
    fn list_step(&self, placed: &listing::Placed) -> Result<Option<J>, Reason> {
        let text = match (&placed.next, placed.changed) {
            (Some(_), false) => &self.list_more,
            (Some(_), true) => &self.list_more_changed,
            (None, true) => &self.list_changed,
            (None, false) => &None,
        };
        text.as_deref().map(Moves::step).transpose()
    }
}

impl State {
    pub fn units(&self) -> &units::Vocabulary {
        &self.units
    }

    /// Whether the engine can rank by the vectors that the worker ranks by, if any.
    pub fn ranks_alike(&self) -> Result<(), Reason> {
        if self.embeddings == self.vectors.is_some() { Ok(()) } else { Err(Reason::VectorLane) }
    }

    /// Refuses where Python says beside the hits that some may be missing for want of vectors
    /// (`commands._search_notice`): not ported.
    fn covered(&self) -> Result<(), Reason> {
        if self.vectors.as_ref().is_some_and(|vectors| vectors.unchecked) { Err(Reason::VectorLane) } else { Ok(()) }
    }

    /// The vector of a query, when the worker ranks by vectors.
    fn encoded(&self, resident: &Arc<Resident>, text: &str) -> Result<Option<Vec<f32>>, Reason> {
        encoded(resident, self.vectors.as_ref().map(|vectors| &vectors.encoder), text, Reason::VectorLane)
    }

    /// The day of the request.
    pub fn day(&self) -> Result<(u32, u32, u32), Reason> {
        calendar_day(&self.today).ok_or(Reason::BadFrame)
    }

    pub fn pages<'a>(&'a self, reader: &'a Reader<'a>) -> Pages<'a> {
        Pages::new(reader, &self.pages, &self.passages)
    }
}

/// The vector of `text` by the encoder of `settings`, or None while that loads. Encoding takes most of a search's time, so
/// it happens before the window opens. An encoder that fails refuses with the reason of its `lane`.
fn encoded(resident: &Arc<Resident>, settings: Option<&Settings>, text: &str, lane: Reason) -> Result<Option<Vec<f32>>, Reason> {
    match settings.map(|settings| resident.encoder(settings)) {
        None | Some(Err(Reason::Warming)) => Ok(None),
        Some(encoder) => encoder?.query(text).map(Some).map_err(|_| lane),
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

/// The next steps that a search names (`read_next_action.move`), each as the JSON text of the step.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Moves {
    /// The step of a search without a hit.
    miss: String,
    /// The step that shows a file of each kind that the caller's surface reads.
    views: HashMap<String, String>,
    /// The same for a hit that names a moment, of each kind whose step shows that moment alone.
    moments: HashMap<String, String>,
    /// What stands for the file in those steps, and for the start and the end of what a step shows.
    place: String,
    window: [i64; 2],
    rows: Rows,
}

/// The lines that name the call for a dataset's rows, each cut where the path of the dataset stands.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rows {
    /// The line of a dataset whose last records are not searched.
    cut: Vec<String>,
    next: Vec<String>,
}

impl Moves {
    /// The step that shows this file, when the surface reads its kind. `shown` is what to show of a recording: its
    /// start and its end.
    fn view(&self, kind: Option<&str>, file: Option<&str>, shown: Option<[i64; 2]>) -> Result<Option<J>, Reason> {
        let file = file.filter(|file| !file.is_empty());
        let timed = shown.and(kind).and_then(|kind| self.moments.get(kind));
        let (Some(text), Some(file)) = (timed.or(kind.and_then(|kind| self.views.get(kind))), file) else {
            return Ok(None);
        };
        fn place(value: &mut J, put: &impl Fn(&J) -> Option<J>) {
            match value {
                J::Arr(items) => items.iter_mut().for_each(|item| place(item, put)),
                J::Obj(entries) => entries.iter_mut().for_each(|(_, value)| place(value, put)),
                value => *value = put(value).unwrap_or(std::mem::replace(value, J::Null)),
            }
        }
        let mut step = Self::step(text)?;
        place(&mut step, &|value| match value {
            J::Str(text) if *text == self.place => Some(J::str(file)),
            J::Int(at) => self.window.iter().position(|held| held == at).zip(shown).map(|(end, shown)| J::Int(shown[end])),
            _ => None,
        });
        Ok(Some(step))
    }

    fn step(text: &str) -> Result<J, Reason> {
        serde_json::from_str(text).map_err(|_| Reason::BadFrame)
    }
}

/// A search the engine may serve once its window opens.
pub enum Admitted {
    Ranked(Box<Ranked>),
    Listed(Box<Listed>),
    Counted(Box<Counted>),
    /// The `error` that Python answers.
    Refused(J),
}

/// A list of units.
pub struct Listed {
    read: read::State,
    search: State,
    asked: listing::Asked,
}

/// The numbers of the categories in place of a list.
pub struct Counted {
    read: read::State,
    search: State,
    counting: category_counts::Counting,
}

/// A search that ranks pages.
pub struct Ranked {
    read: read::State,
    search: State,
    query: Option<Query>,
    /// The page that the reply is cut to. None where Python says nothing of a next page: with people.
    page: Option<paging::Page>,
    units: Option<unit_search::Asked>,
    /// The person or the thing that the query asks for by a noun.
    cue: Option<referents::Cue>,
    /// The query's vector; none while the encoder loads.
    vector: Option<Vec<f32>>,
    /// The same query among pictures; none until a search met one.
    pictured: Option<Vec<f32>>,
    people: Option<people::Restriction>,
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
    for overlay in search.overlays.iter().filter(|overlay| overlay.sha256.is_none()) {
        if read::present(&root.join(&overlay.path))? {
            return Err(Reason::RegistrySkew);
        }
    }
    Ok((read, search))
}

/// The decisions that read no store. They run before the window opens.
pub fn admit(request: &Request, resident: &Arc<Resident>) -> Result<Admitted, Reason> {
    let (read, search) = open(request, &["mcp", "rest"])?;
    // A caller of REST gets an error in other words.
    let rest = read.surface.kind == "rest";
    match planned(request, read, search, resident) {
        Ok(admitted) => Ok(admitted),
        Err(Stop::Refused(_)) if rest => Err(Reason::ArgsUnported),
        Err(Stop::Refused(error)) => Ok(Admitted::Refused(error)),
        Err(Stop::HandBack(reason)) => Err(reason),
    }
}

/// How the engine answers the request.
fn planned(request: &Request, read: read::State, mut search: State, resident: &Arc<Resident>) -> Result<Admitted, Stop> {
    let rest = read.surface.kind == "rest";
    let counting = if rest { None } else { category_counts::arguments(&request.args, &search)? };
    if let Some(counting) = counting {
        return Ok(Admitted::Counted(Box::new(Counted { read, search, counting })));
    }
    let words = request.args.get("query").and_then(Value::as_str).is_some_and(|text| !text.trim_matches(query::space).is_empty());
    let keyword = request.args.pointer("/options/mode").is_some_and(|mode| mode == "keyword");
    // Without words, or with words that it takes literally, Python lists every unit of the asked categories and kinds.
    let listed = !rest && (keyword || !words);
    let listed = if listed { search.listing.asked(&request.args, search.default_limit, &search.paging)? } else { None };
    if let Some(asked) = listed {
        // Python may answer a question that points at a thing.
        if asked.words && referents::Cue::of(&asked.query, &search.referents)?.is_some() {
            return Err(Reason::ArgsUnported.into());
        }
        return Ok(Admitted::Listed(Box::new(Listed { read, search, asked })));
    }
    let units = if words && !rest { unit_search::arguments(&request.args, &search)? } else { None };
    if let Some(units) = units {
        search.ranks_alike()?;
        search.covered()?;
        let page = Some(search.paging.page(&request.args, units.limit())?);
        let vector = search.encoded(resident, units.text())?;
        return Ok(Admitted::Ranked(Box::new(Ranked { read, search, query: None, page, units: Some(units), cue: None, vector, pictured: None, people: None })));
    }
    let people = if rest { None } else { people::restriction(request)? };
    let specific = |reason| {
        let argument = matches!(reason, Reason::ArgsUnported | Reason::Unported(_));
        if people.is_some() && argument { Reason::PeopleUnported } else { reason }
    };
    let asked = if rest {
        rest::arguments(&request.args, search.default_limit)?
    } else {
        let mut args = request.args.clone();
        if let Some(args) = args.as_object_mut() {
            args.remove("people");
        }
        arguments(&args, search.default_limit).map_err(specific)?
    };
    if !asked.query.is_ascii() && crate::fold::Unicode::named(&search.unicode).is_none() {
        return Err(Reason::QuestionUnicodeVersion.into());
    }
    let browse = asked.query.trim_matches(query::space).is_empty();
    // A browse shows what it prepared, and at a limit below one that is a page the worker's slice drops.
    if people.is_some() && (asked.filters.any() || asked.unknown_field.is_some() || asked.limit < 1) {
        return Err(Reason::PeopleUnported.into());
    }
    let continued = request.args.get("more").is_some_and(|more| !more.is_null());
    let page = if people.is_some() {
        // No reply gave a value to continue by, and Python words the refusal of any other.
        pagination::check_more(&request.args)?;
        None
    } else if continued && asked.limit < 1 {
        return Err(Reason::SearchMoreUnported.into());
    } else {
        Some(search.paging.page(&request.args, asked.limit)?)
    };
    if let Some(name) = &asked.unknown_field {
        // Python takes a word out of an error that reads as a key, or while the release gate acts as the name of a page.
        let word = name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_');
        if name.len() > MOST_FIELD_NAME || search.release_gate.is_some() && !word {
            return Err(Reason::ArgsUnported.into());
        }
        // Python reads the filters after the value of a further page and before anything of the vault.
        return Err(Stop::Refused(search.unknown_field.of(name)));
    }
    let spare = search.release_gate.unwrap_or(0);
    // A continued page is cut from the deepest ranking, and the log still names the caller's own limit.
    let deepest = page.as_ref().is_some_and(|page| page.cursor.is_some());
    let ranked = if deepest { search.paging.depth } else { asked.limit };
    let mut query = Query::parse(&asked.query, ranked, spare).map_err(specific)?;
    if deepest {
        // It holds every hit of that ranking, also those that the search looks for while the release gate acts.
        query.shown = query.pool;
    }
    query.asked = asked.limit;
    query.never_rerank = asked.never_rerank;
    query.full = asked.full;
    query.vault = asked.vault;
    query.filters = asked.filters;
    // `open` admitted the vault's owner, whom no connector and no rule limits. No other caller's preview is trimmed.
    query.whole_links = true;
    // A search without words ranks nothing, by people too, so no refusal of a ranker is for it.
    if browse {
        // The worker prepares a page at a limit below one and shows none.
        if query.asked < 1 {
            return Err(Reason::SearchLimitUnported.into());
        }
        (search.vectors, search.images) = (None, None);
        return Ok(Admitted::Ranked(Box::new(Ranked { read, search, query: Some(query), page, units: None, cue: None, vector: None, pictured: None, people })));
    }
    search.ranks_alike()?;
    search.covered()?;
    // A shorter question is reranked when its word and vector ranks disagree, so vectors make each one a case.
    if search.auto_rerank && !query.never_rerank && (search.embeddings || query.word_count() >= RERANK_WORDS) {
        return Err(Reason::Reranker.into());
    }
    let cue = referents::Cue::of(&query.text, &search.referents).map_err(specific)?;
    // Vectors and pictures rank past the pages of the named people, so words with people go back before any encoding.
    let full_width = search.vectors.is_some() || search.images.is_some();
    if people.as_ref().is_some_and(|people| people.picture_words || full_width) {
        return Err(Reason::PeopleUnported.into());
    }
    let vector = search.encoded(resident, &query.text)?;
    let pictures = search.images.as_ref().and_then(|images| images.encoder.as_ref());
    let pictured = encoded(resident, pictures.filter(|_| resident.pictured()), &query.text, Reason::ImageLane)?;
    Ok(Admitted::Ranked(Box::new(Ranked { read, search, query: Some(query), page, units: None, cue, vector, pictured, people })))
}

/// `search_memory`'s arguments (`public_tools.SearchMemory`) that the port applies.
#[derive(Debug, PartialEq)]
struct Asked {
    query: String,
    limit: i64,
    /// The caller ruled out a rerank (`options.rerank` false) instead of leaving it to the worker's own rule.
    never_rerank: bool,
    full: bool,
    vault: bool,
    filters: Filters,
    /// The field of the caller's expression that Python does not know.
    unknown_field: Option<String>,
}

fn arguments(args: &Value, default_limit: i64) -> Result<Asked, Reason> {
    let (query, filters) = (String::new(), Filters::default());
    let mut asked =
        Asked { query, limit: default_limit, never_rerank: false, full: false, vault: false, filters, unknown_field: None };
    let mut query = None;
    for (key, value) in args.as_object().ok_or(Reason::ArgsUnported)? {
        match key.as_str() {
            // Python takes a null for an argument that was not given, and refuses one under a name that it does not know.
            "query" | "types" | "projects" | "tags" | "file_types" | "filters" | "options" | "limit" | "detail" | "more"
                if value.is_null() => {}
            "query" => query = Some(value.as_str().ok_or(Reason::ArgsUnported)?),
            // `Paging::page` reads it.
            "more" if value.is_string() => {}
            "limit" => asked.limit = pagination::asked_limit(value)?,
            "detail" => match value.as_str() {
                Some("full") => asked.full = true,
                Some("compact") => {}
                _ => return Err(Reason::ArgsUnported),
            },
            "types" | "projects" | "tags" | "file_types" => asked.filters.set(key, value)?,
            "filters" if value.as_object().is_some_and(|filters| filters.is_empty()) => {}
            "filters" => match expression::unknown_field(value) {
                Some(name) => asked.unknown_field = Some(name.to_owned()),
                None => asked.filters.express(value).map_err(|_| unported(key))?,
            },
            "options" => {
                for (option, value) in value.as_object().ok_or(Reason::ArgsUnported)? {
                    match (option.as_str(), value) {
                        // It refuses a null for `scope`, and one for `file_types` beside the argument of that name.
                        ("rerank" | "exclude_file_types" | "categories" | "kinds", Value::Null) => {}
                        ("categories" | "kinds", Value::Array(values)) if values.is_empty() => {}
                        ("rerank", Value::Bool(false)) => asked.never_rerank = true,
                        ("rerank", Value::Bool(true)) => return Err(Reason::Reranker),
                        ("scope", Value::String(scope)) if scope == "vault" => asked.vault = true,
                        ("scope", Value::String(scope)) if scope == "kb" => {}
                        // A client with an older list of the arguments still sends `file_types` here.
                        ("file_types" | "exclude_file_types", _) => asked.filters.set(option, value)?,
                        _ => return Err(unported(option)),
                    }
                }
            }
            _ => return Err(unported(key)),
        }
    }
    asked.query = query.unwrap_or_default().to_owned();
    Ok(asked)
}

/// One selected page and the text that shows why.
struct Selected {
    path: String,
    page: Rc<Page>,
    stored: Stored,
    shown: Shown,
    /// The moment of a video that a picture of it brought, in seconds.
    seen: Option<f64>,
    scene: Option<Scene>,
    /// The page of its own that ranked for a Source and lent it what the hit shows, with its revision in the store.
    lender: Option<(String, i64)>,
}

/// What a hit shows of the text that matched.
#[derive(PartialEq)]
struct Shown {
    excerpt: String,
    passage: Option<Passage>,
    /// The time of the matched line, of a recording or a transcript.
    said: Option<i64>,
    /// Whether the passage quotes a captured transcript, which can lift the hit.
    quoted: bool,
}

/// A page of a Source that ranked for it: a picture of the video, or a further part of the extraction.
struct Lent {
    path: String,
    page: Rc<Page>,
    stored: Stored,
    /// The part of the Source's extraction that the page holds, and where that starts in the whole.
    number: i64,
    start: usize,
}

/// The lanes that ranked, each page by its place from 1.
#[derive(Default)]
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
    let ranked = match admitted {
        Admitted::Refused(error) => return Ok(refusal::reply(request, error, window.commit_seq)),
        Admitted::Listed(listed) => return list(request, listed, window),
        Admitted::Counted(counted) => {
            return category_counts::serve(request, &counted.read, &counted.search, &counted.counting, window)
        }
        Admitted::Ranked(ranked) => &**ranked,
    };
    let reply = rank(request, ranked, window, resident)?;
    if ranked.page.as_ref().is_some_and(|page| page.of_a_list) {
        // `unit_listing.not_continuable`: Python has searched when it finds that no list gave the page.
        return Ok(refusal::reply(request, &ranked.search.paging.refused.not_continuable, reply.revision));
    }
    Ok(reply)
}

/// Serve a search that ranks pages.
fn rank(request: &Request, admitted: &Ranked, window: &mut Window, resident: &Arc<Resident>) -> Result<Reply, Reason> {
    let Ranked { read: state, search, query, page, units, cue, vector, pictured, people } = admitted;
    if let (Some(units), Some(page)) = (units, page) {
        return unit_search::serve(request, admitted, units, page, window, resident);
    }
    let query = query.as_ref().ok_or(Reason::BadFrame)?;
    let control = window.control();
    let membership = people.as_ref().map(|people| people.paths(window, query.shown)).transpose()?;
    if let Some(paths) = membership.as_ref().filter(|_| query.norm.is_empty()) {
        return people::browse(request, admitted, query, window, paths);
    }
    if people.is_some() {
        people::words_fit(window, query.shown)?;
    }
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
    // Python looks for the values of small datasets only for words, and when nothing filters the pages.
    let valued = !query.lists() && !query.filters.any();
    let kept = valued && window.granted(values);
    if kept {
        window.read(values)?;
    } else if valued && read::present(&request.store.root.join(values))? {
        return Err(Reason::DatasetValues);
    }
    read::recall_settled(window, state, &control)?;
    let revision = window.commit_seq;
    window.read(Path::new(STORE_FILE))?;
    let window = &*window;
    let conn = window.opened(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state };
    current(&reader, search)?;
    let pages = search.pages(&reader);
    if query.lists() {
        let run = Run {
            reader: &reader,
            search,
            query,
            page: page.as_ref(),
            cue: None,
            pages: &pages,
            eligible: None,
            only_visual: false,
            by_person: false,
            depth: 0,
            meaning: None,
            pictures: None,
            found: &[],
            unfiled: &[],
        };
        return run.render(request, run.listed()?, &Ranks::default(), revision);
    }
    let eligible = match membership {
        Some(paths) => Some(people::eligible(&reader, &pages, &search.visual_kinds, query, paths)?),
        None => query.filters.pages(&reader, &pages, query.scope())?,
    };
    let only_visual = people.is_some() || query.filters.only(&search.visual_kinds)?;
    let held = |path: &str| -> Result<bool, Reason> {
        Ok(eligible.as_ref().is_none_or(|eligible| eligible.holds(path)) && pages.recalled(path)?)
    };
    // Every lane is read deep enough for all the pages that pass the filters.
    let depth = search.ranking.depth(query.pool).max(eligible.as_ref().map_or(0, Eligible::len));
    let meaning = match &search.vectors {
        None if cold => return Err(Reason::Warming),
        None => None,
        Some(vectors) => {
            let name = Path::new(&vectors.sidecar.file);
            let sidecar = window.opened(name)?;
            let width = vectors.sidecar.width(sidecar)?;
            let matrix = resident.pages(sidecar, &request.store, name, width, &control)?;
            let vector = vector.as_ref().filter(|_| !cold).ok_or(Reason::Warming)?;
            let withheld = vectors.sidecar.withheld(conn, sidecar, &control)?;
            let most = depth * semantic::ROWS_PER_PAGE;
            // The opening of a page ranks it like any passage, and the page goes on waiting for its full vectors.
            let openings = vectors.sidecar.openings(&withheld, conn, sidecar, &control)?;
            let unread: HashSet<String> = withheld.difference(&openings).cloned().collect();
            let near = matrix.nearest(vector, most, |path| Ok(!unread.contains(path) && held(path)?))?;
            // Python says that a lane without rows is behind when a page that the search admits waits for its vectors.
            if near.is_empty() {
                for path in &withheld {
                    if held(path)? {
                        return Err(Reason::VectorsBehind);
                    }
                }
            }
            let mut waiting = vectors.sidecar.waiting(&withheld, conn, sidecar, &control)?;
            for path in &withheld {
                if waiting.contains(path) && !held(path)? {
                    waiting.remove(path);
                }
            }
            Some((Meaning { sidecar, matrix, query: vector, waiting, withheld: unread }, matrix::decisive(near, most)))
        }
    };
    let index = if kept { Some(window.opened(values)?) } else { None };
    let found = if valued {
        values::search(&reader, index, search, query, &pages)?
    } else {
        Vec::new()
    };
    // The worker still looks for dataset values with people alone. Let it answer if that lane adds any.
    if people.is_some() && !found.is_empty() {
        return Err(Reason::DatasetValues);
    }
    let clip = match (&pictures, pictured) {
        (Some(pictures), Some(vector)) => images::lane(pictures, vector, &search.ranking, only_visual, depth, |path| {
            // Python looks for the page's file, and drops the picture of a page that has none yet. A search for
            // pictures only does not look.
            let held = held(path)?;
            if held && !only_visual && !read::present(&Path::new(&state.vault.root).join(path))? {
                return Err(Reason::ProjectionBehind);
            }
            Ok(held)
        })?,
        _ => Lane::default(),
    };
    // The indexes count and rank the replaced Sources, which give their places away here.
    let silence = pages.silence()?;
    let bm25 = silence.refill(depth, |rows| lexical::bm25(&reader, query, rows, eligible.as_ref()))?;
    let keyword = silence
        .refill(depth * lexical::ROWS_PER_PAGE, |rows| lexical::keyword(&reader, query, rows, eligible.as_ref()))?;
    // A later page says nothing of what no page of the search will show.
    let first = page.as_ref().is_none_or(|page| page.cursor.is_none());
    let unfiled = if first && query.filters.of_projects() {
        let links = links::Links::new(&reader, silence, pages.behind()?, &search.passages).with_files();
        unfiled::matches(&reader, search, query, &pages, &links)?
    } else {
        Vec::new()
    };
    let run = Run {
        reader: &reader,
        search,
        query,
        page: page.as_ref(),
        cue: cue.as_ref(),
        pages: &pages,
        eligible: eligible.as_ref(),
        only_visual,
        by_person: people.is_some(),
        depth,
        meaning: meaning.as_ref().map(|(meaning, _)| meaning),
        pictures: pictures.as_deref(),
        found: &found,
        unfiled: &unfiled,
    };
    let answer = |lane: Lane| -> Result<Reply, Reason> {
        let mut parents = Parents::new(&reader, &pages, &search.parts);
        // Python joins the lanes in this order, and the first page of a Source is the one that its hit names.
        let (lane, clip) = (lane.collapse(&mut parents)?, clip.collapse(&mut parents)?);
        let (bm25, keyword) = (parents.collapse(&bm25)?, parents.collapse(&keyword)?);
        let field = run.field(lane, clip, bm25, keyword, parents.joined)?;
        let mut served: Option<Reply> = None;
        for expansion in field.expansions(&search.graph, eligible.as_ref())? {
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
    };
    let (Some((meaning, (near, most))), Some(vectors)) = (&meaning, &search.vectors) else {
        return answer(Lane::default());
    };
    // A filter that most pages pass leaves more rows to read than any other step of a search, and a hit is seldom far
    // down among them. So the first rows are read alone, and all of them only when the reply depends on the others.
    if eligible.is_some() && near.len().min(*most) > vectors.first_rows {
        match answer(meaning.lane(near, *most, vectors.first_rows, depth, &control)?) {
            Err(Reason::VectorLane) => {}
            settled => return settled,
        }
    }
    answer(meaning.lane(near, *most, near.len(), depth, &control)?)
}

/// One page of a complete list of units (`find._find_semantic_units` without a query).
fn list(request: &Request, listed: &Listed, window: &mut Window) -> Result<Reply, Reason> {
    let Listed { read: state, search, asked } = listed;
    let control = window.control();
    read::recall_settled(window, state, &control)?;
    let revision = window.commit_seq;
    window.read(Path::new(STORE_FILE))?;
    let conn = window.opened(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state };
    let pages = search.pages(&reader);
    complete(&reader, search, &pages)?;
    let scope = if asked.vault { "in_vault" } else { "in_kb" };
    let units = unit_hit::Units::new(&reader, &pages, &search.units, &search.listing, asked)?;
    let mut memory = listing::memory(&reader, scope)?;
    let widening = asked.widening.as_ref();
    if let Some(widening) = widening {
        // Python gives the exact list for some widened ones beyond this, by how it can page them.
        if units.exceed(scope, search.listing.widened_whole)? {
            return Err(Reason::NotPorted);
        }
        memory = listing::revision(&J::Arr(vec![J::Str(memory), J::Str(widening.digest()?)]));
    }
    let after = asked.cursor.as_ref().map(|cursor| &cursor.after);
    // Python reads a list whole when words or what a page states cut it. A widened one reads the same either way.
    let (count, (mut found, exhausted)) = if asked.words || asked.filters.any() || widening.is_some() {
        (None, (units.whole(scope)?, true))
    } else {
        (Some(units.count(scope)?), units.read(scope, after)?)
    };
    if asked.words {
        for unit in &mut found {
            let facts = pages.facts(&unit.key.parent_path)?;
            unit.key.demoted = search.policy.superseded(&facts)?.into();
        }
    }
    if let Some(widening) = widening {
        for unit in &mut found {
            unit.key.tier = Some(widening.tier(unit.categories.as_ref().map_err(|reason| *reason)?));
        }
    }
    if asked.words || widening.is_some() {
        found.sort_by(|a, b| listing::order(&a.key, &b.key));
    }
    let keys: Vec<listing::Key> = found.iter().map(|unit| unit.key.clone()).collect();
    let page = listing::Listing { size: asked.size, cursor: asked.cursor.as_ref(), revision: memory };
    let mut placed = page.place(&keys, count, exhausted);
    placed.tiers = widening.map(|_| {
        let related = keys.iter().filter(|key| key.tier == Some(1)).count();
        [keys.len() - related, related]
    });
    let near = if search.listing.short(asked, placed.total) { category_counts::near(&reader, &pages, search, asked)? } else { None };
    let left = match &asked.unfiled {
        Some(others) => {
            // Python counts them without what the ties add.
            let named = (!asked.named.is_empty()).then(|| asked.named.iter().cloned().collect());
            let of = search.listing.of(named, asked.kinds.clone());
            let probe = listing::Asked { labels: listing::Labels { others: others.clone(), ..of.labels }, ..of };
            let units = unit_hit::Units::new(&reader, &pages, &search.units, &search.listing, &probe)?;
            units.whole(scope)?.len()
        }
        None => 0,
    };
    let (mut hits, mut records) = (Vec::new(), Vec::new());
    for unit in &found[placed.first..][..placed.shown] {
        let (mut hit, mut record) = units.hit(unit)?;
        let why = widening.zip(unit.categories.as_ref().ok()).and_then(|(widening, categories)| widening.reason(categories));
        if let (J::Obj(fields), Some(why)) = (&mut hit, why) {
            fields.push(("related_reason".to_owned(), J::str(why)));
            record.fragment = serde_json::to_string(&hit).map_err(|_| Reason::StoreError)?;
        }
        hits.push(hit);
        records.push(record);
    }
    let step = match search.paging.list_step(&placed)? {
        None if placed.shown == 0 && placed.offset == 0 && !placed.changed => Some(Moves::step(&search.moves.miss)?),
        step => step,
    };
    let summary = placed.summary(&search.paging.list_changed_summary);
    let said = asked.note.as_ref().or(near.as_ref().map(|near| &near.line));
    let summary = said.map_or_else(|| summary.clone(), |said| format!("{summary} {said}"));
    let mut reply = vec![("user_summary".to_owned(), J::Str(summary)), ("hits".to_owned(), J::Arr(hits))];
    reply.extend(placed.fields(&asked.request));
    reply.extend(near.into_iter().flat_map(|near| near.fields));
    if left > 0 {
        reply.push(("notice".to_owned(), J::Str(unfiled::listed(left, asked.limit as usize))));
    }
    reply.extend(step.map(|step| ("next_action".to_owned(), step)));
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply: J::Obj(reply),
        records,
        intents: vec![logged_list(asked, placed.shown)],
        revision,
        timings: Timings::default(),
    })
}

/// Whether the rows hold every unit of a list as it now is.
fn complete(reader: &Reader, search: &State, pages: &Pages) -> Result<(), Reason> {
    current(reader, search)?;
    search.listing.settled(reader)?;
    // A unit of such a page is missing from the list, and Python says so beside it.
    if pages.behind()?.is_empty() { Ok(()) } else { Err(Reason::DerivationBehind) }
}

/// The row that the log gets for a list that shows `shown` units. It names no page of a unit.
fn logged_list(asked: &listing::Asked, shown: usize) -> J {
    let unit = || J::obj([("path", J::Null), ("type", J::Null), ("signals", J::Obj(Vec::new()))]);
    logged_search(
        Searched {
            query: &asked.query,
            vault: asked.vault,
            filters: asked.filters.logged(),
            keyword: asked.keyword,
            limit: asked.limit,
            never_rerank: asked.never_rerank,
        },
        shown,
        std::iter::repeat_with(unit).take(shown).collect(),
    )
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

/// The derived rows were written by the worker's own vocabulary, parser and schema, and no page still waits for its own.
/// As in Python (`derivation.holds_back`), a page whose rows the store could not make holds nobody back: `Pages::behind`
/// says which these are.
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
    let ours = number(&derived.owner_schema_key)?.is_some_and(|owner| owner >= derived.owner_schema)
        && number(&derived.admission_key)? == Some(derived.admission);
    let (waiting, schema): (bool, Option<String>) = reader
        .conn
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM store_derivation_queue WHERE failed_code IS NULL), \
             (SELECT value FROM meta WHERE key = 'schema_version')",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .map_err(reader.fail(Reason::DerivationBehind))?;
    if !ours || schema.as_deref() != Some(&derived.catalogue_schema) {
        return Err(Reason::RowsOutdated);
    }
    if !matches!((reflected, changed), (Some(reflected), Some(changed)) if reflected >= changed) {
        return Err(Reason::RegistryBehind);
    }
    if waiting {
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
    /// The places that the words of pages which wait for their vector lend them in the first lane.
    stand_ins: rank::StandIns,
    /// The Sources that a page of theirs brought into a lane.
    joined: HashMap<String, Joined>,
    reach: graph::Reach,
    seats: graph::Seats,
    /// The recency lane.
    recent: Vec<String>,
    weights: [f64; rank::LANES.len()],
}

impl Field {
    /// What the graph adds in each order that the seeds can have.
    fn expansions(&self, config: &graph::Config, eligible: Option<&Eligible>) -> Result<Vec<graph::Expansion>, Reason> {
        let primary: HashSet<&str> = self.lane.ranking.iter().chain(&self.bm25).map(String::as_str).collect();
        let mut found: Vec<graph::Expansion> = Vec::new();
        for order in self.reach.orders(&self.seats, &primary).ok_or(Reason::VectorLane)? {
            let expansion = self.reach.expand(config, &order, &primary, eligible);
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
    page: Option<&'a paging::Page>,
    cue: Option<&'a referents::Cue>,
    pages: &'a Pages<'a>,
    /// The pages that pass the caller's filters; none without one.
    eligible: Option<&'a Eligible>,
    /// Whether the filters let only pictures and videos pass.
    only_visual: bool,
    by_person: bool,
    /// How many pages each lane is read to.
    depth: usize,
    meaning: Option<&'a Meaning<'a>>,
    pictures: Option<&'a Pictures>,
    /// The datasets that a value in them brought.
    found: &'a [Found],
    /// The matches that the caller's project filter left out because they belong to no project.
    unfiled: &'a [String],
}

/// One hit, by its place among the pages or among the datasets.
#[derive(Debug, PartialEq)]
enum Place {
    Page(usize),
    Dataset(usize),
}

/// The first `most` hits. A dataset follows the page of its own rank (`dataset_values.fuse`).
fn fused(pages: usize, datasets: usize, most: usize) -> Vec<Place> {
    let page = |at: usize| (at < pages).then_some(Place::Page(at));
    let dataset = |at: usize| (at < datasets).then_some(Place::Dataset(at));
    (0..pages.max(datasets)).flat_map(|at| [page(at), dataset(at)]).flatten().take(most).collect()
}

/// `repr` of a path, or none for one that Python writes with an escape.
fn quoted(path: &str) -> Option<String> {
    use unicode_properties::{GeneralCategoryGroup::{Other, Separator}, UnicodeGeneralCategory};
    let mark = if path.contains('\'') { '"' } else { '\'' };
    let plain = |c: char| c == ' ' || (c != mark && c != '\\' && !matches!(c.general_category_group(), Other | Separator));
    path.chars().all(plain).then(|| format!("{mark}{path}{mark}"))
}

impl Run<'_> {
    /// The hits of a search without words.
    fn listed(&self) -> Result<Vec<Selected>, Reason> {
        let Run { reader, query, pages, .. } = *self;
        let mut selected = Vec::new();
        for browse::Listed { path, newest, frame } in browse::newest(reader, pages, query)? {
            let page = pages.page(&path)?;
            let stored = pages.stored(&path, &page)?;
            let lent = if newest == path { None } else { Some(pages.lending(&newest, &*pages.page(&newest)?)?) };
            let excerpt = excerpt::leading(&lent.as_ref().unwrap_or(&stored).text.body, None, query.whole_links)
                .map_err(|_| Reason::PageUnported)?;
            let scene = match frame {
                None => None,
                Some(frame) => {
                    let held = pages.page(&frame)?;
                    Some(Scene { file: held.media_file.clone().unwrap_or_default(), time: held.frame_ts, page: frame })
                }
            };
            let lender = lent.map(|lent| (newest, lent.revision));
            let shown = Shown { excerpt, passage: None, said: None, quoted: false };
            selected.push(Selected { path, page, stored, shown, seen: None, scene, lender });
        }
        Ok(selected)
    }

    /// The lanes and the graph's edges at the best pages (`find_candidates.collect_candidates`).
    fn field(
        &self,
        lane: Lane,
        clip: Lane,
        bm25: Vec<String>,
        keyword: Vec<String>,
        joined: HashMap<String, Joined>,
    ) -> Result<Field, Reason> {
        let Run { reader, search, query, pages, only_visual, depth, .. } = *self;
        let config = &search.ranking;
        let weights = config.weights(&search.policy, &query.text, only_visual)?;
        let mut stand_ins = self.stand_ins(&lane, [&bm25, &keyword], &joined)?;
        let words = [&bm25[..], &keyword[..]];
        let withheld =
            semantic::withheld(query, &lane, words, &stand_ins, &weights, config, depth, &search.function_stems, pages)?;
        let voting = |lane: Vec<String>| -> Vec<String> {
            lane.into_iter().filter(|path| !withheld.contains(path)).collect()
        };
        let (bm25, keyword) = (voting(bm25), voting(keyword));
        if !withheld.is_empty() {
            stand_ins = self.stand_ins(&lane, [&bm25, &keyword], &joined)?;
        }

        let shared = lane.shared(config.graph_seed_cap).ok_or(Reason::VectorLane)?;
        let seats = lane.ranking.len().min(config.graph_seed_cap);
        let mut seeds = lane.ranking[..shared.last().map_or(seats, |group| group.end.max(seats))].to_vec();
        let mut words = Vec::new();
        for path in bm25.iter().take(config.graph_seed_cap) {
            let ranked = lane.best.contains_key(path);
            // Python has such a page in the lane or not, and then only its words make it a seed.
            if (!ranked || lane.unsure(path)) && !self.holds_words(path)? {
                if lane.unsure(path) {
                    return Err(Reason::VectorLane);
                }
                continue;
            }
            words.push(seeds.iter().position(|seed| seed == path).unwrap_or_else(|| {
                seeds.push(path.clone());
                seeds.len() - 1
            }));
        }
        let seats = graph::Seats { seats, shared, words };
        if !search.graph.enabled {
            return Err(Reason::RegistrySkew);
        }
        let behind = pages.behind()?;
        if seeds.iter().any(|seed| behind.touches(seed)) {
            return Err(Reason::DerivationBehind);
        }
        let today = calendar_day(&search.today).ok_or(Reason::BadFrame)?;
        let reach = graph::Reach::read(reader, &search.graph, &search.units, today, seeds, |path| pages.recalled(path))?;
        if behind.paths().any(|path| reach.reaches(path)) {
            return Err(Reason::DerivationBehind);
        }
        // The graph brings in only what the text lanes lack, so whether they hold the page must be known.
        if lane.edge().any(|path| reach.reaches(path) && !bm25.contains(path)) {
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
            rank::recency(&lanes, depth, |path| pages.updated(path))?
        } else {
            Vec::new()
        };
        Ok(Field { lane, clip, bm25, keyword, stand_ins, joined, reach, seats, recent, weights })
    }

    /// The place that the words of each page which waits for its vector lend it in the lane by meaning, BM25's first
    /// (`find_candidates._word_ranks`). A Source waits when the page that ranked for it does.
    fn stand_ins(
        &self,
        lane: &Lane,
        words: [&[String]; 2],
        joined: &HashMap<String, Joined>,
    ) -> Result<rank::StandIns, Reason> {
        let mut stand_ins = rank::StandIns::new();
        let Some(waiting) = self.meaning.map(|meaning| &meaning.waiting).filter(|waiting| !waiting.is_empty()) else {
            return Ok(stand_ins);
        };
        // Python lends nothing beside a lane that is empty.
        if lane.ranking.is_empty() {
            return Ok(stand_ins);
        }
        for (at, path) in words.iter().flat_map(|lane| lane.iter().enumerate()) {
            if stand_ins.contains_key(path) {
                continue;
            }
            let mut by_opening = lane.bringers(path).map(|page| waiting.contains(page));
            let waits = if lane.best.contains_key(path) && !lane.unsure(path) {
                let waits = by_opening.next().unwrap_or_default();
                // Which page brought the Source to its place can depend on the order of the lane.
                if by_opening.any(|other| other != waits) {
                    return Err(Reason::VectorLane);
                }
                waits
            } else {
                let brought = joined.get(path);
                let waits = waiting.contains(path) || brought.is_some_and(|brought| waiting.contains(&brought.page));
                // So can whether the lane holds the page.
                if (lane.unsure(path) && (waits || by_opening.any(|waits| waits)))
                    || (!waiting.contains(path) && brought.is_some_and(|brought| !brought.sure))
                {
                    return Err(Reason::VectorLane);
                }
                waits
            };
            if waits {
                stand_ins.insert(path.clone(), at);
            }
        }
        Ok(stand_ins)
    }

    /// Whether the query's own words support a page that no lane ranks by meaning.
    fn holds_words(&self, path: &str) -> Result<bool, Reason> {
        let page = self.pages.page(path)?;
        Ok(self.query.literal_in(&page.title_norm, &page.body_norm) || self.query.stems_in(&page.stems))
    }

    /// The pages that become hits, in order (`find._find_semantic`), when they are the same in every order of the
    /// rows that score alike.
    fn select(&self, field: &Field, expansion: graph::Expansion) -> Result<(Vec<Selected>, Ranks), Reason> {
        let Run { search, query, pages, depth, .. } = *self;
        let Field { lane, clip, bm25, keyword, stand_ins, recent, weights, .. } = field;
        let config = &search.ranking;
        // `rank::LANES`.
        let lanes = [&lane.ranking[..], bm25, keyword, &clip.ranking, &expansion.ranking, recent];
        let fused = rank::fuse(&lanes, weights, stand_ins, config);
        let facts = |path: &str| pages.facts(path);
        // A filter makes the lanes deep, and few pages of them are read, so the order is settled as far as it is read.
        let mut settled = config.depth(query.pool).max(1);
        let mut ranked = rank::adjust(&fused, config, &search.policy, true, settled, facts)?;
        let neutral = rank::adjust(&fused, config, &search.policy, false, NEUTRAL, facts)?;

        let graphed: HashSet<&str> = expansion.ranking.iter().map(String::as_str).collect();
        let literal: HashSet<&str> = keyword.iter().map(String::as_str).collect();
        let vouched = |path: &str| {
            lane.best.contains_key(path)
                || clip.best.contains_key(path)
                || graphed.contains(path)
                || literal.contains(path)
                || field.joined.contains_key(path)
        };
        // Whether the page can be a hit, wherever it ranks.
        let eligible = |path: &str| -> Result<bool, Reason> {
            if !pages.admissible(path)? {
                return Ok(false);
            }
            if vouched(path) {
                return Ok(true);
            }
            let page = pages.page(path)?;
            Ok(query.literal_in(&page.title_norm, &page.body_norm)
                || query.supported(&page.stems, &search.function_stems))
        };
        let hit = |path: &str, rows: Option<&[i64]>| {
            let bare = clip.best.contains_key(path) || graphed.contains(path) || field.joined.contains_key(path);
            self.hit(path, field, rows, vouched(path), bare)
        };
        let mut selected: Vec<Selected> = Vec::new();
        for at in 0..ranked.len() {
            if selected.len() >= query.shown {
                break;
            }
            if at >= settled && settled < depth {
                settled = (settled * 2).min(depth);
                ranked = rank::adjust(&fused, config, &search.policy, true, settled, facts)?;
            }
            let path = &ranked[at].0;
            if eligible(path)? {
                selected.push(hit(path, None)?);
            }
        }
        let mut leading: Vec<String> = neutral.into_iter().take(NEUTRAL).map(|(path, _)| path).collect();
        let mut sure = true;
        let contest = Contest {
            lanes: [
                Held::Open(lane),
                Held::fixed(bm25),
                Held::fixed(keyword),
                Held::Open(clip),
                Held::fixed(&expansion.ranking),
                Held::fixed(recent),
            ],
            stand_ins,
            weights,
            config,
        };
        if contest.open() {
            let places: Vec<_> =
                contest.pages(&fused).into_iter().map(|path| { let held = contest.bounds(&path); (path, held) }).collect();
            self.settled(&contest, &places, &selected, depth, eligible)?;
            leading = self.leading(&places)?;
            sure = false;
        }
        self.lift(&mut selected, &leading, sure, eligible, |path| hit(path, None))?;
        self.cite(field, &mut selected, eligible, hit)?;
        selected.truncate(query.shown);
        // Such a hit states the places and the scores that it ranked by.
        if query.full && !selected.iter().all(|held| lane.states(&held.path) && clip.states(&held.path)) {
            return Err(Reason::VectorLane);
        }
        let scored = |lane: &Lane| -> Result<HashMap<String, (i64, f32)>, Reason> {
            let row = |path: &String| lane.best.get(path).ok_or(Reason::VectorLane);
            lane.ranking.iter().zip(1..).map(|(path, at)| Ok((path.clone(), (at, row(path)?.1)))).collect()
        };
        let ranks = Ranks {
            bm25: places(bm25),
            keyword: places(keyword),
            vector: scored(lane)?,
            clip: scored(clip)?,
            expansion,
        };
        Ok((selected, ranks))
    }

    /// The least and the most that each of these pages can score, from what its places give. Leaves out the pages that
    /// cannot reach `floor`: a filter makes the lanes thousands long, and a page's facts take a read of its own.
    fn bounds<'p>(
        &self,
        places: &'p [(String, Bounds)],
        prefer_compiled: bool,
        floor: f64,
    ) -> Result<Vec<(&'p str, Bounds)>, Reason> {
        let search = self.search;
        let (_, most) = rank::factors(&search.ranking, prefer_compiled);
        let weigh = |raw, path: &str| {
            let facts = self.pages.facts(path)?;
            rank::weigh(raw, &facts, &search.ranking, &search.policy, prefer_compiled)
        };
        places
            .iter()
            .filter(|(_, held)| held.high * most >= floor)
            .map(|(path, held)| {
                Ok((path.as_str(), Bounds { low: weigh(held.low, path)?, high: weigh(held.high, path)? }))
            })
            .collect()
    }

    /// Refuses unless `selected` are the hits, in this order, wherever the rows that score alike stand.
    fn settled(
        &self,
        contest: &Contest,
        places: &[(String, Bounds)],
        selected: &[Selected],
        depth: usize,
        eligible: impl Fn(&str) -> Result<bool, Reason>,
    ) -> Result<(), Reason> {
        let picks: Vec<_> = selected.iter().map(|held| (held.path.clone(), contest.bounds(&held.path))).collect();
        let picks = self.bounds(&picks, true, 0.0)?;
        let sure = picks.iter().all(|(path, _)| !contest.unsure(path))
            && picks.windows(2).all(|pair| beats(pair[0], pair[1]));
        if !sure {
            return Err(Reason::VectorLane);
        }
        let last = picks.last().filter(|_| picks.len() >= self.query.shown);
        let mut ahead = 0;
        for (path, bounds) in self.bounds(places, true, last.map_or(0.0, |(_, held)| held.low))? {
            if picks.iter().any(|(held, _)| *held == path) {
                continue;
            }
            let beaten = picks.last().is_some_and(|last| beats(*last, (path, bounds)));
            ahead += usize::from(!beaten);
            let joins = last.is_none() || !beaten;
            // A page that a lane may lack counts as one that it holds.
            if joins && if contest.unsure(path) { self.pages.admissible(path)? } else { eligible(path)? } {
                return Err(Reason::VectorLane);
            }
        }
        // Past the depth, pages keep the order that they had before their factors.
        if ahead + picks.len() > depth { Err(Reason::VectorLane) } else { Ok(()) }
    }

    /// Every page that can be among the first without the type factors.
    fn leading(&self, places: &[(String, Bounds)]) -> Result<Vec<String>, Reason> {
        let (least, _) = rank::factors(&self.search.ranking, false);
        let mut lows: Vec<f64> = places.iter().map(|(_, held)| held.low * least).collect();
        lows.sort_unstable_by(|one, other| other.total_cmp(one));
        let pages = self.bounds(places, false, lows.get(NEUTRAL - 1).copied().unwrap_or(0.0))?;
        let behind = |path: &str, bounds: Bounds| {
            pages.iter().filter(|held| beats(**held, (path, bounds))).take(NEUTRAL).count() >= NEUTRAL
        };
        Ok(pages.iter().filter(|(path, bounds)| !behind(path, *bounds)).map(|(path, _)| (*path).to_owned()).collect())
    }

    /// Moves the first of the `leading` pages that quotes a captured transcript to one of the first places, above the
    /// notes that cite it. It joins the hits when it is none (`bundle.neutral_prefix` in `find._find_semantic`).
    /// `sure` when `leading` are the first pages without the type factors, in their order; else each can be one.
    fn lift(
        &self,
        selected: &mut Vec<Selected>,
        leading: &[String],
        sure: bool,
        eligible: impl Fn(&str) -> Result<bool, Reason>,
        hit: impl Fn(&str) -> Result<Selected, Reason>,
    ) -> Result<(), Reason> {
        let quoted = |path: &str| -> Result<bool, Reason> {
            let page = self.pages.page(path)?;
            Ok(self.transcript(path, &page, &self.pages.stored(path, &page)?)?.is_some())
        };
        let mut lifted: Option<(&String, Option<Selected>)> = None;
        for path in leading.iter().filter(|path| self.pages.is_source(path)) {
            let held = match selected.iter().find(|held| held.path == *path) {
                Some(held) if held.shown.quoted => None,
                Some(_) => continue,
                None if eligible(path)? && quoted(path)? => match hit(path)? {
                    held if held.shown.quoted => Some(held),
                    _ => continue,
                },
                None => continue,
            };
            if lifted.is_some() || (!sure && leading.len() > NEUTRAL) {
                return Err(Reason::VectorLane);
            }
            lifted = Some((path, held));
            if sure {
                break;
            }
        }
        let Some((source, held)) = lifted else { return Ok(()) };
        // `transcript_passages.preferred_position`
        let links = links::Links::new(self.reader, self.pages.silence()?, self.pages.behind()?, &self.search.passages).with_files();
        let at = selected.iter().position(|held| held.path == *source);
        let mut to = at.unwrap_or(selected.len()).min(NEUTRAL - 1);
        for (above, note) in selected[..to].iter().enumerate() {
            let cites = self.search.recordings.note(note.page.page_type.as_deref())?
                && semantic::cites(&links, &self.search.recordings, &note.path, &note.page.links, source)?;
            if cites {
                to = above;
                break;
            }
        }
        if let Some(moved) = at.map(|at| selected.remove(at)).or(held) {
            selected.insert(to, moved);
        }
        Ok(())
    }

    /// Moves the recording that a hit lists to the place after it, when the recording is nearer to the query than chance
    /// brings it and shows the time of its words (`find._place_cited_recording`). It joins the hits when it is none.
    fn cite(
        &self,
        field: &Field,
        selected: &mut Vec<Selected>,
        eligible: impl Fn(&str) -> Result<bool, Reason>,
        hit: impl Fn(&str, Option<&[i64]>) -> Result<Selected, Reason>,
    ) -> Result<(), Reason> {
        let Run { reader, search, pages, meaning, .. } = *self;
        let Some(meaning) = meaning else { return Ok(()) };
        let links = links::Links::new(reader, pages.silence()?, pages.behind()?, &search.passages).with_files();
        let returned = selected.len().min(self.query.shown);
        let mut notes = Vec::new();
        let mut shown = Vec::new();
        for (at, held) in selected.iter().enumerate() {
            if !search.recordings.note(held.page.page_type.as_deref())? {
                continue;
            }
            if at + 1 < returned && notes.len() < semantic::NOTES {
                shown.push((at, notes.len()));
            }
            notes.push(semantic::listed_recordings(&links, pages, &search.recordings, &held.path, self.eligible)?);
        }
        let listed: HashSet<&String> = shown.iter().flat_map(|(_, note)| &notes[*note]).collect();
        if listed.is_empty() {
            return Ok(());
        }
        pages.survey()?;
        let held = |path: &str| Ok(self.eligible.is_none_or(|pages| pages.holds(path)) && pages.recalled(path)?);
        let picks = meaning.picks(reader, &search.recordings, &notes, &listed, held)?;
        let count = selected.len();
        for (at, note) in shown {
            for pick in picks.iter().filter(|pick| notes[note].contains(&pick.path)) {
                let place = match selected.iter().position(|held| held.path == pick.path) {
                    Some(place) => place,
                    None if !eligible(&pick.path)? => continue,
                    // The ranks that its hit reports are open.
                    None if field.lane.unsure(&pick.path) || field.clip.unsure(&pick.path) => {
                        return Err(Reason::VectorLane);
                    }
                    None => {
                        selected.push(hit(&pick.path, Some(pick.chunks.as_slice()))?);
                        count
                    }
                };
                let shown = &selected[place].shown;
                let timed = !shown.quoted && shown.passage.as_ref().is_some_and(|passage| passage.time.is_some());
                if timed && place > at + 1 {
                    let recording = selected.remove(place);
                    selected.insert(at + 1, recording);
                    return Ok(());
                }
                selected.truncate(count);
            }
        }
        Ok(())
    }

    /// The hit at `path` and the text that shows why. `vouched` when a lane other than BM25 ranks it, and `bare` when
    /// that lane reads no text. `rows` are rows of the page that can show it, in place of those that ranked it.
    fn hit(
        &self,
        path: &str,
        field: &Field,
        rows: Option<&[i64]>,
        vouched: bool,
        bare: bool,
    ) -> Result<Selected, Reason> {
        let Run { reader, search, query, pages, meaning, pictures, .. } = *self;
        if field.lane.guesses(path) {
            return Err(Reason::VectorLane);
        }
        let page = pages.page(path)?;
        let stored = pages.stored(path, &page)?;
        let lent = match field.joined.get(path) {
            // Which of its pages comes first depends on the order of their rows.
            Some(joined) if !joined.sure => return Err(Reason::VectorLane),
            Some(joined) => Some(self.lent(path, &stored, &joined.page)?),
            None => None,
        };
        let transcript = self.transcript(path, &page, &stored)?;
        let recording = page.media_type.as_ref().is_some_and(|kind| search.recordings.kinds.contains(kind));
        let by_stem = || excerpt::by_stem(&stored.text, query).map_err(|_| Reason::PageUnported);
        let unported = |_| Reason::PageUnported;
        let literal = excerpt::literal(&stored.text, query).map_err(unported)?;
        let matched = match &literal {
            Some(excerpt) => Some(excerpt.clone()),
            None if !vouched => Some(by_stem()?),
            None if bare => {
                let lent = match lent.as_ref() {
                    Some(lent) => excerpt::literal(&lent.stored.text, query).map_err(unported)?,
                    None => None,
                };
                Some(match lent {
                    Some(lent) => lent,
                    None => excerpt::leading(&stored.text.body, Some(query), query.whole_links).map_err(unported)?,
                })
            }
            None => None,
        };
        // `chunk` is the text of the row that ranked, and `own` says that the page itself holds it.
        let shown = |chunk: Option<&str>, own: bool| -> Result<Shown, Reason> {
            if let Some(text) = &transcript {
                if let Some(passage) = search.passages.quote(text, &page.title, chunk, &query.text)? {
                    let excerpt = excerpt::collapsed(&passage.text, query).map_err(|_| Reason::PageUnported)?;
                    return Ok(Shown { excerpt, said: passage.time, passage: Some(passage), quoted: true });
                }
            }
            let excerpt = match (&literal, chunk) {
                // A chunk can hold words that the extraction withheld, so its text is not shown.
                (literal, _) if stored.cut => {
                    literal.clone().filter(|literal| !literal.is_empty()).map_or_else(by_stem, Ok)?
                }
                (_, Some(chunk)) => {
                    let holder = match lent.as_ref().filter(|_| !own) {
                        Some(lent) => excerpt::Holder { title: &lent.page.title, body: &lent.stored.text.body },
                        None => excerpt::Holder { title: &page.title, body: &stored.text.body },
                    };
                    semantic::excerpt(chunk, &page.title, matched.as_deref(), &holder, query)?
                }
                _ => matched.clone().unwrap_or_default(),
            };
            let (matched, text, number, start) = match lent.as_ref().filter(|_| !own) {
                Some(lent) => (lent.path.as_str(), &lent.stored.extracted, lent.number, lent.start),
                None => (path, &stored.extracted, 1, 0),
            };
            let passage = match text {
                None => None,
                Some(text) => {
                    let title = if chunk.is_some() { pages.written_title(matched)? } else { None };
                    let found = search.passages.around(text, title.as_deref(), chunk, query)?;
                    found.map(|found| Passage { part: number, offset: start + found.offset, ..found })
                }
            };
            let said = match passage.as_ref().and_then(|passage| passage.time) {
                _ if !recording => None,
                Some(time) => Some(time),
                None => timed::before(chunk, &stored.body, &query.needles)?,
            };
            Ok(Shown { excerpt, passage, said, quoted: false })
        };
        let (holder, rows) = match rows {
            Some(rows) => (path, rows.to_vec()),
            None => (field.lane.holder(path), field.lane.rows(path)),
        };
        if lent.as_ref().is_some_and(|lent| holder != path && holder != lent.path) {
            return Err(Reason::VectorLane);
        }
        let mut chunks = Vec::new();
        if let Some(meaning) = meaning {
            for row in rows {
                chunks.push(semantic::chunk_text(reader, meaning.sidecar, holder, row)?);
            }
        }
        chunks.dedup();
        let first = shown(chunks.first().map(String::as_str), if chunks.is_empty() { lent.is_none() } else { holder == path })?;
        // Any of the chunks that score alike can be the one that Python shows.
        for chunk in chunks.iter().skip(1) {
            if shown(Some(chunk), holder == path)? != first {
                return Err(Reason::VectorLane);
            }
        }
        let mut seen: Vec<Option<f64>> = Vec::new();
        if let Some(pictures) = pictures {
            seen.extend(field.clip.rows(path).into_iter().map(|row| pictures.row(row as usize).1));
        }
        seen.dedup();
        if seen.len() > 1 {
            return Err(Reason::VectorLane);
        }
        let seen = seen.pop().flatten();
        let scene = match lent.as_ref().filter(|lent| !lent.page.part) {
            Some(Lent { path, page, .. }) => {
                let file = page.media_file.clone().filter(|file| !file.is_empty()).unwrap_or_else(|| path.clone());
                Some(Scene { file, time: page.frame_ts, page: path.clone() })
            }
            None => self.scene(&page, seen.or(first.said.map(|time| time as f64)))?,
        };
        let lender = lent.map(|lent| (lent.path, lent.stored.revision));
        Ok(Selected { path: path.to_owned(), page, stored, shown: first, seen, scene, lender })
    }

    /// The picture that a video keeps of the moment `at`.
    fn scene(&self, page: &Page, at: Option<f64>) -> Result<Option<Scene>, Reason> {
        let Run { reader, search, pages, .. } = *self;
        let file = page.media_file.as_deref().filter(|file| !file.is_empty());
        let (Some(at), Some(file)) = (at, file.filter(|_| page.media_type.as_ref() == Some(&search.frames.kind))) else {
            return Ok(None);
        };
        let silence = pages.silence()?;
        let scene = search.frames.nearest(Path::new(&reader.state.vault.root), file, at, |page| silence.covers(page))?;
        // Python leaves the hit out when the picture has no page.
        scene.as_ref().map_or(Ok(()), |scene| pages.page(&scene.page).map(|_| ()))?;
        Ok(scene)
    }

    /// What the page at `path` lends to the hit of its Source, at `source`.
    fn lent(&self, source: &str, stored: &Stored, path: &str) -> Result<Lent, Reason> {
        let Run { search, pages, .. } = *self;
        let page = pages.page(path)?;
        let (number, start) = if page.part {
            let first = stored.extracted.as_ref().map_or(0, |text| text.chars().count());
            parents::standing(pages, &search.parts, path, source, first)?
        } else {
            (1, 0)
        };
        Ok(Lent { path: path.to_owned(), stored: pages.lending(path, &page)?, page, number, start })
    }

    /// The text of a captured Source of several timed lines, which a hit quotes by its turns
    /// (`find._transcript_match`).
    fn transcript(&self, path: &str, page: &Page, stored: &Stored) -> Result<Option<Vec<char>>, Reason> {
        let Run { reader, search, pages, .. } = *self;
        let timed = |text: &[char]| timed::lines(text).map(|lines| lines.len() > 1);
        if !pages.is_source(path) || !stored.body.contains('[') || !timed(&stored.body.chars().collect::<Vec<char>>())? {
            return Ok(None);
        }
        let raw = page.page_type.as_deref().and_then(fold::casefold).is_some_and(|kind| search.quoted.contains(&kind));
        if !raw || parents::count(reader, path)? > 1 {
            return Ok(None);
        }
        let Some(text) = &stored.extracted else {
            // The text that an import fenced is not ported.
            return if page.media_type.is_some() { Ok(None) } else { Err(Reason::PageUnported) };
        };
        if search.passages.attributed(text) {
            return Err(Reason::PageUnported);
        }
        Ok(if search.passages.quotable(&stored.body)? { Some(text.chars().collect()) } else { None })
    }

    /// Cuts the page that the request asks for from the ranking: what its reply says of the rest, and the hits that it
    /// shows. No other hit is read any further.
    fn cut(&self, order: Vec<Place>, selected: Vec<Selected>) -> (Option<paging::Cut>, Vec<Place>, Vec<Selected>) {
        let depth = usize::try_from(self.search.paging.depth).unwrap_or(0);
        let digest = |place: &Place| {
            paging::hit_digest(&match place {
                Place::Page(at) => paging::identity(None, &selected[*at].path, false),
                Place::Dataset(at) => paging::identity(None, &self.found[*at].original, true),
            })
        };
        let ranking: Vec<String> = order.iter().map(digest).collect();
        let cut = self.page.and_then(|page| page.cut(&ranking, selected.len() >= depth, depth));
        let places = cut.as_ref().map_or_else(|| (0..order.len()).collect(), |cut| cut.shown.clone());
        let mut held: Vec<Option<Selected>> = selected.into_iter().map(Some).collect();
        let mut pages = Vec::new();
        let mut shown = Vec::new();
        for place in places {
            match order[place] {
                Place::Page(at) => {
                    shown.push(Place::Page(pages.len()));
                    pages.extend(held[at].take());
                }
                Place::Dataset(at) => shown.push(Place::Dataset(at)),
            }
        }
        (cut, shown, pages)
    }

    fn render(
        &self,
        request: &Request,
        selected: Vec<Selected>,
        ranks: &Ranks,
        revision: Option<i64>,
    ) -> Result<Reply, Reason> {
        let Run { reader, search, query, pages, .. } = *self;
        // Python cuts the pages and the datasets together at the caller's own limit, which can be more than a lane gives.
        // It cuts a continued page from all of them.
        let continued = self.page.is_some_and(|page| page.cursor.is_some());
        let most = if continued { usize::MAX } else { pagination::release_limit(query.asked) };
        let order = fused(selected.len(), self.found.len(), most);
        let (cut, order, selected) = self.cut(order, selected);
        // A vault without collections says nothing of citations.
        let kept = !selected.is_empty() && reader.has_table("collections")? && reader.has_table("collection_manifests")?;
        let citations = if kept { Some(Citations::open(reader.conn, reader.control)?) } else { None };
        let mut links = links::Links::new(reader, pages.silence()?, pages.behind()?, &search.passages).with_files();
        let rest = reader.state.surface.kind == "rest";
        let linking: Vec<_> =
            selected.iter().map(|held| (held.path.as_str(), &*held.page, held.stored.attributed)).collect();
        let pointed = search.pictures.attach(reader, pages, &links, &linking)?;
        let mut hits = Vec::new();
        let mut records = Vec::new();
        let mut logged = Vec::new();
        // The first file that the caller can look at: a hit's own, else a linked picture.
        let (mut own, mut linked) = (None, None);
        let mut pointed = pointed.into_iter();
        for (at, place) in order.iter().enumerate() {
            reader.control.stop_reason().map_or(Ok(()), Err)?;
            let held = match place {
                Place::Page(page) => &selected[*page],
                Place::Dataset(found) => {
                    let (hit, record, row) = self.dataset(&self.found[*found])?;
                    let card = self.found[*found].card.clone();
                    records.push(Record {
                        path: card.clone(),
                        unit: card,
                        revision: record.revision,
                        fragment: String::new(),
                        whole: false,
                    });
                    hits.push(hit);
                    records.push(record);
                    logged.push(row);
                    continue;
                }
            };
            let pointed = pointed.next().ok_or(Reason::StoreError)?;
            let Selected { path, page, stored, shown: Shown { excerpt, passage, said, .. }, seen, scene, lender } = held;
            let id = identity(reader, path)?;
            let named = if rest {
                J::str(path)
            } else {
                let (written, file) = match stored.file.clone().map_or_else(|| projected(reader, path), Ok) {
                    Err(Reason::ProjectionBehind) => pages.file_version(path)?,
                    stored => (id.clone(), stored?),
                };
                J::Str(read::page_id(written.as_deref(), path, &file))
            };
            let memory_ref = id.as_ref().map(|id| format!("{}{id}", reader.state.names.ref_prefix));
            let page_type = pages.listed_type(path, page)?.map_or(J::Null, J::str);
            let facts = pages.facts(path)?;
            let signals = J::Obj(signals(path, ranks, *seen));
            let mut hit = vec![
                if query.full || rest { ("path".to_owned(), J::str(path)) } else { ("id".to_owned(), named.clone()) },
                ("type".to_owned(), page_type.clone()),
                ("title".to_owned(), J::str(&page.title)),
                ("updated".to_owned(), J::str(&page.updated)),
            ];
            if rest {
                rest::name_links(&mut links, &page.title)?;
            }
            if let Some(shown) = self.excerpt(excerpt, &mut links)? {
                if rest {
                    rest::name_links(&mut links, &shown)?;
                }
                if self.by_person {
                    people::named(&mut links, &shown)?;
                }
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
                        whole: false,
                    });
                }
                hit.push(("graph".to_owned(), shown));
            }
            hit.extend(self.media(path, page)?);
            if own.is_none() {
                let half = search.moment_half;
                let shown = said.map(|at| [0.max(at - half), at + half]);
                own = search.moves.view(page.media_type.as_deref(), page.media_file.as_deref(), shown)?;
            }
            if !pointed.pictures.is_empty() {
                for pointer in &pointed.pictures {
                    if linked.is_none() {
                        linked = search.moves.view(Some(&search.pictures.kind), Some(&pointer.file), None)?;
                    }
                    // Each names another page, whose release the door decides too.
                    records.push(Record {
                        path: pointer.path.clone(),
                        unit: pointer.path.clone(),
                        revision: pages.revision(&pointer.path)?,
                        fragment: serde_json::to_string(&pointer.shown).map_err(|_| Reason::StoreError)?,
                        whole: false,
                    });
                }
                let shown = pointed.pictures.into_iter().map(|pointer| pointer.shown).collect();
                hit.push(("pictures".to_owned(), J::Arr(shown)));
            }
            if pointed.more {
                hit.push(("pictures_truncated".to_owned(), J::Bool(true)));
            }
            if let Some(at) = seen {
                hit.push(("clip_match_at".to_owned(), J::Str(timed::shown(*at))));
            }
            if let Some(Scene { file, time, page }) = scene {
                hit.push(("scene_frame".to_owned(), J::str(file)));
                hit.extend(time.map(|time| ("scene_match_at".to_owned(), J::Str(timed::shown(time)))));
                if lender.as_ref().is_none_or(|(lender, _)| lender != page) {
                    records.push(Record {
                        path: page.clone(),
                        unit: page.clone(),
                        revision: pages.revision(page)?,
                        fragment: serde_json::to_string(file).map_err(|_| Reason::StoreError)?,
                        whole: false,
                    });
                }
            }
            if let Some(Passage { text, part, offset, length, .. }) = passage {
                if rest {
                    rest::name_links(&mut links, text)?;
                }
                if self.by_person {
                    people::named(&mut links, text)?;
                }
                hit.push(("matched_part".to_owned(), J::Int(*part)));
                let passage = [
                    ("text", J::str(text)),
                    ("part", J::Int(*part)),
                    ("offset", J::Int(*offset as i64)),
                    ("length", J::Int(*length as i64)),
                ];
                hit.push(("passage".to_owned(), J::obj(passage)));
            }
            if let Some(at) = said {
                hit.push(("transcript_match_at".to_owned(), J::Str(timed::shown(*at as f64))));
            }
            if let Some(status) = facts.status.as_deref().filter(|status| *status != "active") {
                hit.push(("status".to_owned(), J::str(status)));
            }
            if !page.superseded_by.is_empty() {
                for link in &page.superseded_by {
                    // The replacement is named here and need not be a hit, so the door decides its release too.
                    let Some(replacement) = links.target(links::page_part(link), |_| Ok(true))? else {
                        if rest {
                            return Err(Reason::SearchRestLinksUnported);
                        }
                        continue;
                    };
                    records.push(Record {
                        revision: pages.revision(&replacement)?,
                        fragment: serde_json::to_string(link).map_err(|_| Reason::StoreError)?,
                        unit: replacement.clone(),
                        path: replacement,
                        whole: false,
                    });
                }
                hit.push(("superseded_by".to_owned(), J::Arr(page.superseded_by.iter().map(J::str).collect())));
            }
            if query.full && !matches!(&signals, J::Obj(held) if held.is_empty()) {
                hit.push(("signals".to_owned(), signals.clone()));
            }
            if let (Some(memory_ref), Some(id)) = (&memory_ref, &id) {
                hit.push(("ref".to_owned(), J::str(memory_ref)));
                if let Some(citations) = citations.as_ref().filter(|_| at < search.cited_hits) {
                    let cited = citations.of(id, CITATIONS)?;
                    hit.push(("cited_by_count".to_owned(), J::Int(cited.count)));
                    if !cited.items.is_empty() {
                        let named = |item: &Vec<(String, J)>| {
                            J::Obj(CITATION.iter().filter_map(|name| item.iter().find(|(held, _)| held == name)).cloned().collect())
                        };
                        hit.push(("cited_by".to_owned(), J::Arr(cited.items.iter().map(named).collect())));
                    }
                    records.extend(cited.records);
                }
            }
            if query.full {
                hit.push(("id".to_owned(), named));
            }
            let hit = J::Obj(hit);
            let fragment = serde_json::to_string(&hit).map_err(|_| Reason::StoreError)?;
            // What a page of the Source lent can stand anywhere in the hit, so the hit is released with both.
            if let Some((lender, revision)) = lender {
                records.push(Record {
                    path: lender.clone(),
                    unit: lender.clone(),
                    revision: *revision,
                    fragment: fragment.clone(),
                    whole: false,
                });
            }
            records.push(Record {
                path: path.clone(),
                unit: memory_ref.unwrap_or_else(|| path.clone()),
                revision: stored.revision,
                fragment,
                whole: false,
            });
            hits.push(hit);
            logged.push(J::obj([
                ("path", J::str(path)),
                ("type", page_type),
                ("signals", signals),
            ]));
        }
        for path in links.named {
            // The store has no row of a note outside the managed folder. The door decides it by its file.
            let managed = path.starts_with(&reader.state.vault.managed_prefix);
            let revision = if managed { pages.revision(&path)? } else { revision.ok_or(Reason::PageUnported)? };
            records.push(Record { unit: path.clone(), path, revision, fragment: String::new(), whole: false });
        }
        let count = hits.len();
        let summary = match (&cut, count) {
            (Some(cut), _) => cut.summary(),
            (_, 0) => "Found no matches.".to_owned(),
            (_, 1) => "Found 1 match.".to_owned(),
            _ => format!("Found {count} matches."),
        };
        let mut reply = vec![("user_summary".to_owned(), J::Str(summary)), ("hits".to_owned(), J::Arr(hits))];
        reply.extend(cut.iter().zip(self.page).flat_map(|(cut, page)| cut.fields(&page.request)));
        if let Some((block, named)) = self.referents(&order, &selected, ranks)? {
            reply.push(("referents".to_owned(), block));
            for entity in named {
                reader.control.stop_reason().map_or(Ok(()), Err)?;
                records.push(entity.record(pages)?);
            }
        }
        // Like the total of a list, the counts name no page. The engine serves only an owner from whom nothing is
        // withheld, and the door checks that again before the reply leaves.
        let mut notices = Vec::new();
        if let Some(meaning) = self.meaning.filter(|meaning| !meaning.waiting.is_empty()) {
            notices.push(search.waiting.of(meaning.waiting.len()));
        }
        if !pages.behind()?.is_empty() {
            notices.push(search.behind.clone());
        } else if !self.unfiled.is_empty() {
            notices.push(unfiled::notice(self.unfiled.len()));
        }
        if !notices.is_empty() {
            reply.push(("notice".to_owned(), J::Str(notices.join(" "))));
        }
        // `read_next_action.state`: a file to look at comes before the next page, and an empty page behind others missed
        // nothing.
        let step = match (own.or(linked), cut.as_ref().and_then(paging::Cut::next)) {
            (Some(view), _) => Some(view),
            (None, Some(next)) => search.paging.step(next, count)?,
            (None, None) if count == 0 && !cut.as_ref().is_some_and(paging::Cut::continued) => {
                Some(Moves::step(&search.moves.miss)?)
            }
            (None, None) => None,
        };
        if let Some(step) = step {
            reply.push(("next_action".to_owned(), step));
        }
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        Ok(Reply {
            id: Some(request.id.clone()),
            status: Status::Served,
            reason: None,
            reply: J::Obj(reply),
            records,
            intents: vec![logged_search(
                Searched {
                    query: &query.text,
                    vault: query.vault,
                    filters: query.filters.logged(),
                    keyword: false,
                    limit: query.asked,
                    never_rerank: query.never_rerank,
                },
                count,
                logged,
            )],
            revision,
            timings: Timings::default(),
        })
    }

    /// The excerpt as a hit shows it: whole and with its stored links in a detailed one. A compact hit has none that is
    /// empty.
    fn excerpt(&self, excerpt: &str, links: &mut links::Links) -> Result<Option<String>, Reason> {
        if self.query.full {
            links.render(excerpt, self.query.whole_links)?;
            return Ok(Some(excerpt.to_owned()));
        }
        let shown = excerpt::compact(excerpt, self.query).map_err(|_| Reason::PageUnported)?;
        let rendered = links.render(&shown, self.query.whole_links)?;
        let shown = if self.reader.state.surface.links_by_title { rendered } else { shown };
        Ok(Some(shown).filter(|shown| !shown.is_empty()))
    }

    /// The hit of a dataset that a value in it brought, the record that the door releases it by, and its row in the log.
    /// It names the file, which has no id, and its passage has no offset, because no page holds the text.
    fn dataset(&self, found: &Found) -> Result<(J, Record, J), Reason> {
        let Run { search, pages, .. } = *self;
        let (page, facts) = (pages.page(&found.card)?, pages.facts(&found.card)?);
        let path = quoted(&found.original).ok_or(Reason::DatasetValues)?;
        let mut passage = vec![found.passage.clone()];
        if found.cut {
            passage.push(search.moves.rows.cut.join(&path));
        }
        passage.push(search.moves.rows.next.join(&path));
        let page_type = page.page_type.as_ref().map_or(J::Null, J::str);
        let mut hit = vec![
            ("path".to_owned(), J::str(&found.original)),
            ("type".to_owned(), page_type.clone()),
            ("title".to_owned(), J::str(&page.title)),
            ("updated".to_owned(), J::str(&page.updated)),
        ];
        // It quotes a value of the dataset, so a link in it stays as it is written there.
        let excerpt = if self.query.full {
            found.excerpt.clone()
        } else {
            excerpt::compact(&found.excerpt, self.query).map_err(|_| Reason::PageUnported)?
        };
        hit.push(("excerpt".to_owned(), J::Str(excerpt)));
        hit.push(("passage".to_owned(), J::obj([("text", J::Str(passage.join("\n\n")))])));
        if let Some(status) = facts.status.as_deref().filter(|status| *status != "active") {
            hit.push(("status".to_owned(), J::str(status)));
        }
        let hit = J::Obj(hit);
        let record = Record {
            path: found.original.clone(),
            unit: found.original.clone(),
            revision: pages.revision(&found.card)?,
            fragment: serde_json::to_string(&hit).map_err(|_| Reason::StoreError)?,
            whole: true,
        };
        let row = J::obj([("path", J::str(&found.original)), ("type", page_type), ("signals", J::Obj(Vec::new()))]);
        Ok((hit, record, row))
    }

    /// The people and things that the query asks for, resolved over the hits.
    fn referents(
        &self,
        order: &[Place],
        selected: &[Selected],
        ranks: &Ranks,
    ) -> Result<Option<(J, Vec<referents::Match>)>, Reason> {
        let Run { reader, search, pages, .. } = *self;
        let Some(cue) = self.cue else { return Ok(None) };
        let mut titles = Vec::new();
        for found in self.found {
            titles.push(pages.page(&found.card)?);
        }
        let hits = order.iter().map(|place| {
            let held = match place {
                Place::Page(page) => &selected[*page],
                Place::Dataset(at) => {
                    let Found { card, original, .. } = &self.found[*at];
                    let (path, title) = (original.as_str(), titles[*at].title.as_str());
                    return Ok(referents::Hit { path, facts: pages.facts(card)?, title, body: None, lanes: Vec::new() });
                }
            };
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
                body: Some(&held.stored.body),
                lanes: lanes.into_iter().filter(|(_, ranked)| *ranked).map(|(lane, _)| lane).collect(),
            })
        });
        let hits = hits.collect::<Result<Vec<referents::Hit>, Reason>>()?;
        let day = calendar_day(&search.today).ok_or(Reason::BadFrame)?;
        let reach = if search.graph.enabled {
            // A dataset has no edges.
            let page = |path: &&str| !self.found.iter().any(|found| found.original == *path);
            let seeds: Vec<String> = search.referents.anchors(&hits).filter(page).map(str::to_owned).collect();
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
        if page.media_type.as_ref().is_some_and(|kind| kind.to_lowercase() == search.pictures.kind) {
            show("label", search.pictures.label(reader, path)?.as_ref());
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

/// The digest of the stored page's file, which can carry a relations block that the stored body lacks. While a write
/// waits for the projector or an owner's edit is held, the file is another version or none.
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
fn signals(path: &str, ranks: &Ranks, seen: Option<f64>) -> Vec<(String, J)> {
    let mut signals = Vec::new();
    let bm25 = ranks.bm25.get(path);
    if let Some(rank) = bm25 {
        signals.push(("bm25_rank".to_owned(), J::Int(*rank)));
    }
    let vector = ranks.vector.get(path);
    if let Some((rank, score)) = vector {
        signals.push(("vector_rank".to_owned(), J::Int(*rank)));
        signals.push(("vector_score".to_owned(), J::Float(ties::rounded(*score))));
    }
    if let Some((rank, score)) = ranks.clip.get(path) {
        signals.push(("clip_rank".to_owned(), J::Int(*rank)));
        signals.push(("clip_score".to_owned(), J::Float(ties::rounded(*score))));
    }
    if let Some(at) = seen {
        signals.push(("clip_frame_ts".to_owned(), J::Float(format!("{at:.2}").parse().unwrap_or(0.0))));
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

/// What the log keeps of a request.
struct Searched<'a> {
    query: &'a str,
    vault: bool,
    filters: J,
    keyword: bool,
    limit: i64,
    never_rerank: bool,
}

/// The row that `query_log.log_find_call` appends. The writer stamps its time and request.
fn logged_search(asked: Searched, count: usize, top: Vec<J>) -> J {
    J::obj([
        ("kind", J::str("query_log")),
        ("query", J::str(asked.query)),
        ("mode", J::str(if asked.keyword { "keyword" } else { "hybrid" })),
        ("scope", J::str(if asked.vault { "vault" } else { "kb" })),
        ("filters", asked.filters),
        ("limit", J::Int(asked.limit)),
        ("rerank", if asked.never_rerank { J::Bool(false) } else { J::Null }),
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

    /// A dataset must not take the place of the page that ranks with it, nor push the hits past the limit.
    #[test]
    fn a_dataset_follows_the_page_of_its_rank() {
        use Place::{Dataset, Page};
        assert_eq!(fused(3, 1, 9), [Page(0), Dataset(0), Page(1), Page(2)]);
        assert_eq!(fused(1, 2, 9), [Page(0), Dataset(0), Dataset(1)]);
        assert_eq!(fused(3, 3, 3), [Page(0), Dataset(0), Page(1)]);
    }

    /// The call that a hit names must open the dataset, whatever its name holds.
    #[test]
    fn a_path_is_quoted_as_python_quotes_it() {
        assert_eq!(quoted("a b/\u{e9}\u{2013}.json").unwrap(), "'a b/\u{e9}\u{2013}.json'");
        assert_eq!(quoted("keeper's.json").unwrap(), "\"keeper's.json\"");
        assert!(["a'b\"c", "a\\b", "a\u{a0}b", "a\u{200b}b"].iter().all(|path| quoted(path).is_none()));
    }

    /// A filter or an option that the port ignored would return pages that the caller excluded.
    #[test]
    fn an_argument_the_port_does_not_apply_refuses() {
        let asked = |limit, never_rerank, filters| {
            Ok(Asked { query: "tide".to_owned(), limit, never_rerank, full: false, vault: false, filters, unknown_field: None })
        };
        let tide = |limit, never_rerank| asked(limit, never_rerank, Filters::default());
        assert_eq!(arguments(&json!({"query": "tide", "limit": 500, "types": null, "options": null}), 15), tide(500, false));
        assert_eq!(arguments(&json!({"query": "tide", "options": {"rerank": null}}), 15), tide(15, false));
        assert_eq!(arguments(&json!({"query": "tide"}), 15), tide(15, false));
        assert_eq!(arguments(&json!({"query": "tide", "limit": 0, "more": null}), 15), tide(0, false));
        assert_eq!(arguments(&json!({"query": "tide", "limit": -2}), 15), tide(-2, false));
        assert_eq!(arguments(&json!({"query": "tide", "options": {"rerank": false}}), 15), tide(15, true));
        assert_eq!(arguments(&json!({"query": "tide", "filters": {}, "detail": "compact"}), 15), tide(15, false));
        for args in [
            json!({"query": "tide", "file_types": ["image"]}),
            json!({"query": "tide", "options": {"file_types": ["image"]}}),
        ] {
            let mut same = Filters::default();
            same.set("file_types", &json!(["image"])).unwrap();
            assert_eq!(arguments(&args, 15), asked(15, false, same), "{args}");
        }
        // Without a query, or with a null one, Python lists the newest pages.
        for args in [json!({"limit": 3}), json!({"limit": 3, "query": null}), json!({"limit": 3, "query": ""})] {
            assert_eq!(arguments(&args, 15).unwrap(), Asked { query: String::new(), ..tide(3, false).unwrap() }, "{args}");
        }
        for args in [
            json!({"query": "tide", "types": "alpha"}),
            json!({"query": "tide", "file_types": ["image"], "options": {"file_types": ["video"]}}),
            json!({"query": "tide", "detail": "whole"}),
            json!({"query": "tide", "limit": true}),
            json!({"query": "tide", "deep": false}),
            json!({"query": "tide", "options": {"scope": "kb-only"}}),
            json!({"query": "tide", "nope": null}),
            json!({"query": "tide", "options": {"nope": null}}),
            json!({"query": "tide", "options": {"scope": null}}),
            json!({"query": "tide", "file_types": ["image"], "options": {"file_types": null}}),
            json!({"query": 3}),
        ] {
            assert_eq!(arguments(&args, 15), Err(Reason::ArgsUnported), "{args}");
        }
        for (args, reason) in [
            (json!({"query": "tide", "more": 3}), "args_unported_more"),
            (json!({"query": "tide", "people": ["alpha"]}), "args_unported_people"),
            (json!({"query": "tide", "filters": {"page.type": "alpha"}}), "args_unported_filters"),
            (json!({"query": "tide", "options": {"rerank": false, "mode": "keyword"}}), "args_unported_mode"),
        ] {
            assert_eq!(arguments(&args, 15).unwrap_err().as_str(), reason, "{args}");
        }
    }
}
