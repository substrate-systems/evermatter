//! One proposal of the worker by its reference (`upkeep._current`, `upkeep.item`).
//!
//! Only a row that Python computes again from the names or the tags that pages share is served: its release is its whole
//! revalidation. Python proposes each other row anew, by a rule that is not here.

use std::collections::BTreeMap;
use std::path::Path;

use serde::Deserialize;

use crate::json::J;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::review::page::{self, Loader};
use crate::review::request::served;
use crate::review::upkeep::decided::Decided;
use crate::review::upkeep::names::Names;
use crate::review::upkeep::serve::{self, Proposal, Standing};
use crate::review::upkeep::view::View;
use crate::review::upkeep::{Pages, Release, State};
use crate::store::{Control, Window, STORE_FILE};

/// The `upkeep` part of a request's `state`.
pub fn state(request: &Request) -> Result<State, Reason> {
    request.state.get("upkeep").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)
}

/// Opens the store and the worker's sidecar, which Python would have to find readable too.
pub fn open(request: &Request, upkeep: &State, window: &mut Window) -> Result<(), Reason> {
    let sidecar = &upkeep.sidecar.file;
    if !window.granted(sidecar) {
        return Err(Reason::IndexMissing);
    }
    upkeep.sidecar.free(&request.store.root)?;
    window.read(Path::new(STORE_FILE))?;
    window.read(sidecar)?;
    Ok(())
}

/// The open proposal with this id, as it stands now. One that Python would not find goes back, for Python words that.
pub fn current(
    upkeep: &State, view: &View, id: &str, window: &Window, control: &Control, pages: &mut Pages,
) -> Result<Proposal, Reason> {
    let row = view.rows.iter().find(|row| row.id == id).ok_or(Reason::NameUnresolved)?;
    let family = upkeep.families.iter().find(|family| family.name == row.family).ok_or(Reason::NotPorted)?;
    let names = Names { rules: &upkeep.names, members: window.opened(&upkeep.sidecar.file)?, control };
    let stored = Proposal::of(row)?;
    let found = match family.release {
        Release::Alias if row.kind == upkeep.names.alias => names.alias(stored, pages)?,
        Release::Convention if row.kind == upkeep.names.tag => names.convention(stored, pages)?,
        _ => return Err(Reason::NotPorted),
    };
    found.ok_or(Reason::NameUnresolved)
}

pub fn serve(request: &Request, read: &read::State, upkeep: &State, id: &str, asked: &str, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    read::custody_known(window, read, &control)?;
    open(request, upkeep, window)?;
    let window: &Window = window;
    let view = upkeep.sidecar.view(window.opened(&upkeep.sidecar.file)?, &control)?;
    let decided = Decided::read(&upkeep.decided)?;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state: read };
    let mut pages = Pages { loader: Loader::new(&reader, &control)?, named: BTreeMap::new() };
    let proposal = current(upkeep, &view, id, window, &control, &mut pages)?;
    let standing = Standing {
        state: decided.state(&proposal.id, &proposal.fingerprint)?,
        // Only the list counts the deliveries.
        delivered: 0,
        disposition: decided.disposition(&proposal.family),
    };
    let item = serve::item(upkeep, &proposal, &standing, &mut pages)?.ok_or(Reason::NameUnresolved)?;
    let reply = J::obj([
        ("mode", J::str("item")),
        ("mutated", J::Bool(false)),
        ("item", item),
        ("upkeep_ref", J::str(asked)),
    ]);
    control.stop_reason().map_or(Ok(()), Err)?;
    let records = pages.named.into_iter().map(|(path, revision)| page::record(&path, revision)).collect();
    let revision = window.commit_seq;
    // A rule that came while the rows were read can hide one of their pages.
    read::governance_inert(&read.vault)?;
    Ok(served(request, reply, records, revision))
}
