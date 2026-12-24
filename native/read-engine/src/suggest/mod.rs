//! What a draft can stand on: the pages that it should link (`connect_memory`, operation `suggest-links`) and the
//! scaffold of a note from captured Sources (`prepare_note`), answered from one store snapshot.
//!
//! Python is the oracle: `commands.op_suggest_links` and `commands.op_propose_compilation`, which both rank by
//! `corpus_aware.suggest_related`. Neither writes. Whatever the search itself refuses, these refuse too.
//!
//! The door computes the frame's `state.suggest` with the worker's own functions
//! (`read_engine_suggest_state.suggest_frame_state`), beside the `state.search` of a search.

pub(crate) mod compilation;
pub(crate) mod coverage;
mod links;
mod related;

use std::path::Path;
use std::sync::Arc;

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::resident::Resident;
use crate::search::{self, Snapshot};
use crate::store::{Window, STORE_FILE};

/// The `suggest` part of a request's `state`, as `read_engine_suggest_state.suggest_frame_state` builds it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    related: related::Config,
    links: links::Config,
    compilation: compilation::Config,
    coverage: coverage::Config,
    /// The access file, with its stamp when it bars no page from being read and none from being written.
    access: read::Access,
}

/// A suggestion the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    search: search::State,
    state: State,
    asked: Asked,
}

enum Asked {
    Links(links::Asked),
    Note(compilation::Asked),
}

/// The decisions that read no store. They run before the window opens.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let (read, search) = search::open(request, &["mcp"])?;
    // As for a recall: a search says that its vectors may miss pages (`unchecked`), and `find.find` does not.
    let state = request.state.get("suggest").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    if !state.related.ported() {
        return Err(Reason::RegistrySkew);
    }
    state.access.inert()?;
    let args = request.args.as_object().ok_or(Reason::ArgsUnported)?;
    let asked = if args.contains_key("operation") {
        Asked::Links(links::Asked::read(args, &state.links)?)
    } else {
        Asked::Note(compilation::Asked::read(args)?)
    };
    Ok(Admitted { read, search, state, asked })
}

pub fn serve(
    request: &Request,
    admitted: &Admitted,
    window: &mut Window,
    resident: &Arc<Resident>,
) -> Result<Reply, Reason> {
    let Admitted { read, search, state, asked } = admitted;
    let control = window.control();
    // Python ranks here by `find.find`, which reads no values of datasets.
    let held = search::snapshots(request, (read, search), false, true, window, resident)?;
    let window = &*window;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state: read };
    search::whole(&reader, search)?;
    let pages = search.pages(&reader);
    let from = Snapshot { request, search, held: &held, window, resident, reader: &reader, pages: &pages };
    let (reply, records) = match asked {
        Asked::Links(asked) => links::suggest(&from, state, asked)?,
        Asked::Note(asked) => compilation::propose(&from, state, asked)?,
    };
    control.stop_reason().map_or(Ok(()), Err)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents: Vec::new(),
        revision: held.revision,
        timings: Timings::default(),
    })
}

/// The record by which the door releases `shown`, which the page at `path` gave to the reply.
fn record(path: &str, revision: i64, shown: &J) -> Result<Record, Reason> {
    Ok(Record {
        path: path.to_owned(),
        unit: path.to_owned(),
        revision,
        fragment: serde_json::to_string(shown).map_err(|_| Reason::StoreError)?,
        whole: false,
    })
}

/// A text argument; null and an absent one are none.
fn text(args: &Map<String, Value>, name: &str) -> Result<Option<String>, Reason> {
    match args.get(name) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(text)) => Ok(Some(text.clone())),
        Some(_) => Err(Reason::ArgsUnported),
    }
}

/// Refuses an argument that the port does not read, unless it asks for nothing.
fn only(args: &Map<String, Value>, known: &[&str]) -> Result<(), Reason> {
    let read = args.iter().all(|(name, value)| value.is_null() || known.contains(&name.as_str()));
    if read { Ok(()) } else { Err(Reason::ArgsUnported) }
}
