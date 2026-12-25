//! The queue of relations to accept (`relation_queue.build_queue` over `EpistemicGraphIndex.relation_review_batch`).
//! It proposes and writes nothing.

mod items;
mod makers;
mod sources;

use std::collections::{BTreeSet, HashMap};
use std::path::Path;

use serde::Deserialize;
use serde_json::Value;

use crate::connect::{Graph, Menu, View, FRONTMATTER_SOURCES, LIFT, SHARED_QUESTION, SHARED_SOURCES, SHARED_TARGET, WIKILINK};
use crate::json::J;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::search;
use crate::store::{Window, STORE_FILE};

use super::activation;
use super::backlog::PageRules;
use super::decisions;
use super::page::Loader;
use super::queue;
use super::request::{served, Args, State, DOORS};

use items::Items;
use makers::Makers;

/// The `relations` part of `state.review` (`read_engine_relation_queue_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Part {
    /// The files that the vocabularies were read from: those of the `search` part, or the two are of different times.
    overlays: Value,
    /// False where a move left a folder behind, whose pages the access file knows by another path.
    served: bool,
    /// Whether the worker reads its graph, and whether a model's readings of relations add to the queue.
    graph_on: bool,
    sensing: bool,
    /// The worker's own day, `YYYY-MM-DD`.
    today: String,
    access: read::Access,
    caps: Caps,
    /// The makers in their order, which the engine names itself too.
    makers: Vec<String>,
    /// The start of an item's reference (`RELATION_REVIEW_PREFIX`), and `UNSTATED_RELATION_ROUTE`.
    review: String,
    unstated: String,
    /// The relation that a link states, and the one that says no more than that two pages are related.
    link: String,
    generic: String,
    /// The instance whose registries a page has that names no other.
    public: String,
    /// The class of each status of the shipped registry.
    canonical: HashMap<String, String>,
    decisions: decisions::Config,
    pages: PageRules,
    rules: activation::Rules,
    graph: Graph,
    menu: Menu,
}

/// The bounds of `relation_review_batch`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Caps {
    default: i64,
    pages: i64,
    per_page: usize,
    sources: usize,
    /// The most items of a page, and rows of one maker for it.
    items: usize,
    rows: usize,
    /// The most rows of one maker in the whole batch, for each source that it could have.
    branch: usize,
}

/// The makers that the engine has, in Python's order.
const MAKERS: [&str; 6] =
    [LIFT, SHARED_QUESTION, SHARED_TARGET, WIKILINK, FRONTMATTER_SOURCES, SHARED_SOURCES];

pub struct Admitted {
    read: read::State,
    search: search::State,
    part: Part,
    /// How many pages the reply can show.
    pages: usize,
}

pub fn admit(request: &Request, args: &Args) -> Result<Admitted, Reason> {
    let (read, search) = search::open(request, &DOORS)?;
    let part = State::of(request)?.relations.ok_or(Reason::BadFrame)?;
    args.only(&["limit"])?;
    if request.state.get("search").and_then(|search| search.get("overlays")) != Some(&part.overlays) {
        return Err(Reason::RegistrySkew);
    }
    if part.makers != MAKERS {
        return Err(Reason::RegistrySkew);
    }
    if !part.served {
        return Err(Reason::UpkeepDue);
    }
    if part.sensing {
        return Err(Reason::NotPorted);
    }
    part.access.inert()?;
    let limit = args.number("limit")?.unwrap_or(part.caps.default);
    let pages = usize::try_from(limit.clamp(0, part.caps.pages)).map_err(|_| Reason::BadFrame)?;
    Ok(Admitted { read, search, part, pages })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { read: state, search, part, .. } = admitted;
    let control = window.control();
    read::custody_known(window, state, &control)?;
    window.read(Path::new(STORE_FILE))?;
    let revision = window.commit_seq;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state };
    let mut named = BTreeSet::new();
    let reply = if part.graph_on {
        search::whole(&reader, search)?;
        listed(admitted, &Loader::new(&reader, &control)?, &mut named)?
    } else {
        unavailable()
    };
    let records = queue::records(&reader, &named)?;
    control.stop_reason().map_or(Ok(()), Err)?;
    // A rule that came while the pages were read can hide one of them.
    read::governance_inert(&state.vault)?;
    part.access.inert()?;
    Ok(served(request, reply, records, revision))
}

/// The queue of a graph that the worker reads. `named` gets each page that the reply shows or counts.
fn listed(admitted: &Admitted, loader: &Loader, named: &mut BTreeSet<String>) -> Result<J, Reason> {
    let (part, reader) = (&admitted.part, loader.reader);
    let caps = &part.caps;
    let most = caps.sources.min(admitted.pages * caps.per_page);
    let pages = admitted.search.pages(reader);
    let found = sources::read(admitted, loader, &pages, most)?;
    let empty = found.first.is_empty() || admitted.pages == 0;
    named.extend(found.eligible);
    let eligible = found.coverage.eligible;
    if !empty {
        let mut view = View::new(reader, &pages, &part.graph, admitted.search.units());
        let from: Vec<String> = found.first.iter().map(|source| source.path.clone()).collect();
        let authored = view.authored(&from)?;
        let mut batch = Makers { view: &mut view, part, from, authored, all: most * caps.branch }.all()?;
        // Python takes every reference from a snapshot of all identities, and a store lends none: it answers `warming`.
        if batch.identified || found.first.iter().any(|source| source.identified) {
            return Err(Reason::NameUnresolved);
        }
        let groups = Items::new(&mut view, part)?.groups(&found.first, &mut batch, admitted.pages, named)?;
        for path in view.held.keys() {
            // What such a page means is read by registries that are not there.
            if reader.stored_frontmatter(path)?.is_some_and(|header| sources::lacks_definitions(&header, &part.public)) {
                return Err(Reason::PageUnported);
            }
        }
        named.extend(batch.mentioned);
        named.extend(batch.reached.difference(&batch.placeholders.into_iter().collect()).cloned());
        let shown = [groups.shown.len() as i64, groups.items];
        let more = groups.scanned < eligible;
        return Ok(J::obj([
            ("status", J::str("available")),
            ("mode", J::str("relation-queue")),
            ("mutated", J::Bool(false)),
            ("groups", J::Arr(groups.shown)),
            ("shown", J::Int(shown[1])),
            ("pages_shown", J::Int(shown[0])),
            ("pages_scanned", J::Int(groups.scanned)),
            ("pages_truncated", J::Bool(more)),
            ("pages_unscanned", J::Int((eligible - groups.scanned).max(0))),
            ("items_truncated", J::Bool(batch.cut || groups.cut)),
            ("filtered", groups.filtered.shown()),
            ("coverage", found.coverage.shown(found.unavailable, groups.scanned, shown, !more && found.unavailable == 0)),
            ("retryable", J::Bool(false)),
        ]));
    }
    Ok(J::obj([
        ("status", J::str("available")),
        ("groups", J::Arr(Vec::new())),
        ("shown", J::Int(0)),
        ("pages_shown", J::Int(0)),
        ("pages_scanned", J::Int(0)),
        ("pages_truncated", J::Bool(eligible > 0)),
        ("items_truncated", J::Bool(false)),
        ("filtered", Filtered::default().shown()),
        ("coverage", found.coverage.shown(found.unavailable, 0, [0, 0], eligible == 0)),
        ("mode", J::str("relation-queue")),
        ("mutated", J::Bool(false)),
        ("retryable", J::Bool(false)),
    ]))
}

/// How many candidates of the pages that were looked at left the queue, by what took them out.
#[derive(Default)]
struct Filtered {
    authored: i64,
    placeholder: i64,
    decided: i64,
}

impl Filtered {
    fn shown(&self) -> J {
        J::obj([
            ("authored_edge", J::Int(self.authored)),
            ("placeholder_target", J::Int(self.placeholder)),
            ("decided", J::Int(self.decided)),
        ])
    }
}

/// What Python answers while its graph is switched off.
fn unavailable() -> J {
    J::obj([
        ("status", J::str("unavailable")),
        ("groups", J::Arr(Vec::new())),
        ("shown", J::Int(0)),
        ("pages_shown", J::Int(0)),
        ("pages_scanned", J::Int(0)),
        ("pages_truncated", J::Bool(false)),
        ("items_truncated", J::Bool(false)),
        ("filtered", Filtered::default().shown()),
        ("coverage", J::obj([("eligible_pages", J::Int(0)), ("relation_scan_complete", J::Bool(false))])),
        ("mode", J::str("relation-queue")),
        ("mutated", J::Bool(false)),
        ("retryable", J::Bool(true)),
        ("retry_after", J::str("graph-current")),
        ("next_action", J::str("retry-relation-queue")),
    ])
}
