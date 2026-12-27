//! The worker's proposals and integrity findings (`review_memory` in the mode `upkeep`, `upkeep.review`).
//!
//! Python is the oracle. The worker computes the frame's `state.upkeep` with its own constants
//! (`read_engine_upkeep_state.upkeep_frame_state`), so no family, kind or reason is spelled here: this code branches on
//! what the state says of each. A family that Python computes anew by a rule that is not here goes to Python.

pub(super) mod decided;
mod duplicates;
pub(super) mod names;
pub(super) mod serve;
pub(super) mod view;

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::store::{Window, STORE_FILE};

use self::decided::Decided;
use self::duplicates::Duplicates;
use self::serve::Proposal;

use super::page::{self, Loader};
use super::request::{admit_vault, served, Args, DOORS};

/// The `upkeep` part of a request's `state`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// The operator's setting, which the reply repeats.
    setting: String,
    /// Whether the asking process hosts the worker, and how it stands there. It words only a list that is not there,
    /// which Python writes itself.
    #[allow(dead_code)]
    worker: Value,
    pub sidecar: view::Sidecar,
    pub decided: decided::Rules,
    bounds: Bounds,
    /// The states that a caller can ask for.
    states: Vec<String>,
    /// In the order in which the list shows them.
    pub families: Vec<Family>,
    kinds: HashMap<String, serve::Kind>,
    /// What a proposal's own reference starts with.
    prefix: String,
    /// The namespace of the references whose item keeps its whole reference as its id.
    held: String,
    calls: serve::Calls,
    pub permission: String,
    pub names: names::Rules,
    /// None from a worker that does not say how it computes them.
    #[serde(default)]
    duplicates: Option<duplicates::Rules>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Bounds {
    default: i64,
    most: i64,
    /// How many pieces of evidence an item shows.
    shown: usize,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Family {
    pub name: String,
    /// Whether the stored time of a row orders it. The time of one that is computed anew says nothing.
    clocked: bool,
    pub release: Release,
}

/// How Python gives a stored row of a family to the owner (`dreamer_families.release`).
#[derive(Debug, Clone, Copy, PartialEq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Release {
    Stored,
    Alias,
    Convention,
    /// Computed anew by a rule of its own part of the state. Python keeps a family that has none.
    Python,
}

pub struct Admitted {
    read: read::State,
    upkeep: State,
    state: String,
    wanted: HashSet<String>,
    bound: usize,
}

pub fn admit(request: &Request, args: &Args) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &DOORS)?;
    let upkeep = request.state.get("upkeep").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    admit_vault(&read)?;
    args.only(&["state", "categories", "limit"])?;
    // Python words its own error for a state that it does not know.
    let state = args.text("state")?.filter(|state| !state.is_empty()).unwrap_or("open").to_owned();
    if !upkeep.states.contains(&state) {
        return Err(Reason::ArgsUnported);
    }
    let wanted = match request.args.get("categories") {
        None | Some(Value::Null) => HashSet::new(),
        Some(Value::Array(names)) => {
            let names = names.iter().map(|name| name.as_str().map(str::to_owned).ok_or(Reason::ArgsUnported));
            names.collect::<Result<_, _>>()?
        }
        Some(_) => return Err(Reason::ArgsUnported),
    };
    let bound = args.number("limit")?.map_or(upkeep.bounds.default, |limit| limit.min(upkeep.bounds.most)).max(0);
    Ok(Admitted { read, upkeep, state, wanted, bound: bound as usize })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let (state, upkeep) = (&admitted.read, &admitted.upkeep);
    let control = window.control();
    read::custody_known(window, state, &control)?;
    let sidecar = &upkeep.sidecar.file;
    if !window.granted(sidecar) {
        return Err(Reason::IndexMissing);
    }
    upkeep.sidecar.free(&request.store.root)?;
    window.read(Path::new(STORE_FILE))?;
    window.read(sidecar)?;
    let window: &Window = window;
    let members = window.opened(sidecar)?;
    let view = upkeep.sidecar.view(members, &control)?;
    let decided = Decided::read(&upkeep.decided)?;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state };
    let mut pages = Pages { loader: Loader::new(&reader, &control)?, named: BTreeMap::new() };

    let mut duplicates = Duplicates::new(upkeep.duplicates.as_ref());
    let mut collected: Vec<(usize, f64, String, J)> = Vec::new();
    let (mut families, mut integrity): (Vec<(String, J)>, Vec<(String, J)>) = (Vec::new(), Vec::new());
    for row in &view.rows {
        control.stop_reason().map_or(Ok(()), Err)?;
        if !admitted.wanted.is_empty() && !admitted.wanted.contains(&row.family) {
            continue;
        }
        let disposition = decided.disposition(&row.family);
        if disposition == "off" {
            continue;
        }
        let rank = upkeep.families.iter().position(|family| family.name == row.family).ok_or(Reason::NotPorted)?;
        let family = &upkeep.families[rank];
        let stored = Proposal::of(row)?;
        let names = names::Names { rules: &upkeep.names, members, control: &control };
        let proposal = match family.release {
            Release::Python => duplicates.release(stored, &names, &mut pages)?,
            Release::Alias => names.alias(stored, &mut pages)?,
            Release::Convention => names.convention(stored, &mut pages)?,
            Release::Stored => Some(stored),
        };
        let Some(proposal) = proposal else { continue };
        let standing = serve::Standing {
            state: decided.state(&proposal.id, &proposal.fingerprint)?,
            delivered: view.delivered.get(&(proposal.id.clone(), proposal.fingerprint.clone())).copied().unwrap_or(0),
            disposition,
        };
        let Some(item) = serve::item(upkeep, &proposal, &standing, &mut pages)? else { continue };
        if standing.state == "open" {
            count(&mut families, &proposal.family);
        }
        if admitted.state == "all" || admitted.state == standing.state {
            collected.push((rank, if family.clocked { row.time } else { 0.0 }, proposal.id, item));
        }
    }
    for (category, paths, key) in &view.integrity {
        control.stop_reason().map_or(Ok(()), Err)?;
        if !key.is_empty() {
            let names = names::Names { rules: &upkeep.names, members, control: &control };
            if let Some(category) = names.ambiguity(key, &mut pages)? {
                count(&mut integrity, category);
            }
        } else {
            let mut whole = true;
            for path in paths {
                whole &= pages.visible(path)?;
            }
            if whole {
                count(&mut integrity, category);
            }
        }
    }
    collected.sort_by(|a, b| a.0.cmp(&b.0).then((a.1 + 0.0).total_cmp(&(b.1 + 0.0))).then_with(|| a.2.cmp(&b.2)));
    let truncated = collected.len() > admitted.bound;
    let items = collected.into_iter().take(admitted.bound).map(|(.., item)| item).collect();
    let complete = view.complete.into_iter().filter(|(family, _)| admitted.wanted.is_empty() || admitted.wanted.contains(family));
    let reply = J::obj([
        ("mode", J::str("upkeep")),
        ("mutated", J::Bool(false)),
        ("setting", J::str(upkeep.setting.as_str())),
        ("items", J::Arr(items)),
        ("families", J::Obj(families)),
        ("evidence_complete", J::Obj(complete.map(|(family, flag)| (family, J::Bool(flag))).collect())),
        ("integrity", J::Obj(integrity)),
        ("truncated", J::Bool(truncated)),
        ("status", J::str("available")),
    ]);
    control.stop_reason().map_or(Ok(()), Err)?;
    let mut records: Vec<_> = pages.named.into_iter().map(|(path, revision)| page::record(&path, revision)).collect();
    // Two pages can be cited by one row, and each names its collection.
    let mut held = HashSet::new();
    records.extend(duplicates.records.into_iter().filter(|record| held.insert((record.path.clone(), record.unit.clone()))));
    let revision = window.commit_seq;
    // A rule that came while the rows were read can hide one of their pages.
    read::governance_inert(&state.vault)?;
    Ok(served(request, reply, records, revision))
}

/// One more under `name`, which keeps the place where it first came up.
fn count(counts: &mut Vec<(String, J)>, name: &str) {
    match counts.iter_mut().find(|(counted, _)| counted == name) {
        Some((_, J::Int(count))) => *count += 1,
        _ => counts.push((name.to_owned(), J::Int(1))),
    }
}

/// The pages that the reply names, counts or is decided by, each with the revision that the store has of it.
pub struct Pages<'a> {
    pub loader: Loader<'a>,
    pub named: BTreeMap<String, i64>,
}

impl Pages<'_> {
    /// Whether the owner sees the page (`upkeep._visible`): each one but a replaced Source. A page that is gone is seen
    /// too. A path that names no page of the store goes to Python.
    pub fn visible(&mut self, path: &str) -> Result<bool, Reason> {
        let reader = self.loader.reader;
        if !read::served_path(path, reader.state) {
            return Err(Reason::NameUnresolved);
        }
        if self.loader.silence.covers(path) {
            return Ok(false);
        }
        if !self.named.contains_key(path) {
            use rusqlite::OptionalExtension;

            let revision: Option<i64> = reader
                .conn
                .prepare_cached("SELECT revision FROM store_pages WHERE path = ?")
                .and_then(|mut page| page.query_row([path], |row| row.get(0)).optional())
                .map_err(reader.fail(Reason::StoreError))?;
            self.named.insert(path.to_owned(), revision.unwrap_or(0));
        }
        Ok(true)
    }
}
