//! What a review asks, and the decisions that read no store.

use std::path::Path;
use std::sync::Arc;

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read;
use crate::resident::Resident;
use crate::store::Window;

use super::{
    activation, audited, backlog, claims, context, dispositions, evolution, imports, item, page, provenance, relations, stale, upkeep,
};

/// The doors that a review comes in by.
pub const DOORS: [&str; 1] = ["mcp"];

/// The `review` part of a request's `state`, as `read_engine_review_state.review_frame_state` builds it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    pub walk: page::Walk,
    pub claims: claims::Rules,
    pub evolution: evolution::Rules,
    /// What the queue of relations reads (`read_engine_relation_queue_state`). Only a request for it carries the part.
    #[serde(default)]
    pub relations: Option<relations::Part>,
    /// What the list of the imports reads (`read_engine_review_state.imports_frame_state`), carried as the one before.
    #[serde(default)]
    pub imports: Option<imports::Rules>,
}

impl State {
    pub fn of(request: &Request) -> Result<State, Reason> {
        request.state.get("review").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)
    }
}

pub enum Admitted {
    Provenance(Box<provenance::Admitted>),
    Evolution(Box<evolution::Admitted>),
    Upkeep(Box<upkeep::Admitted>),
    Backlog(Box<backlog::Admitted>),
    Stale(Box<stale::Admitted>),
    Activation(Box<activation::Admitted>),
    Audited(Box<audited::Admitted>),
    Dispositions(Box<dispositions::Admitted>),
    Item(Box<item::Admitted>),
    Context(Box<context::Admitted>),
    Relations(Box<relations::Admitted>),
    Imports(Box<imports::Admitted>),
}

/// The decisions that a review takes before its window opens. Each other mode stays with Python.
pub fn admit(request: &Request, resident: &Arc<Resident>) -> Result<Admitted, Reason> {
    let args = Args(request.args.as_object().ok_or(Reason::ArgsUnported)?);
    match args.text("mode")? {
        Some("provenance") => provenance::admit(request, &args).map(|admitted| Admitted::Provenance(Box::new(admitted))),
        Some("evolution") => evolution::admit(request, &args, resident).map(|admitted| Admitted::Evolution(Box::new(admitted))),
        Some("upkeep") => upkeep::admit(request, &args).map(|admitted| Admitted::Upkeep(Box::new(admitted))),
        Some("unprocessed-sources") => backlog::admit(request, &args).map(|admitted| Admitted::Backlog(Box::new(admitted))),
        Some("stale") => stale::admit(request, &args).map(|admitted| Admitted::Stale(Box::new(admitted))),
        Some("activation") => activation::admit(request, &args).map(|admitted| Admitted::Activation(Box::new(admitted))),
        Some("relation-debt") => audited::admit(request, &args, "relation_debt").map(|admitted| Admitted::Audited(Box::new(admitted))),
        Some("contradiction") => audited::admit(request, &args, "contradiction").map(|admitted| Admitted::Audited(Box::new(admitted))),
        Some("dispositions") => dispositions::admit(request, &args).map(|admitted| Admitted::Dispositions(Box::new(admitted))),
        Some("adoption") => imports::admit(request, &args).map(|admitted| Admitted::Imports(Box::new(admitted))),
        Some("item") => item::admit(request, &args).map(|admitted| Admitted::Item(Box::new(admitted))),
        Some("relation-queue") => relations::admit(request, &args).map(|admitted| Admitted::Relations(Box::new(admitted))),
        // `op_review_item_context` has no mode, so the frame gives it one.
        Some("item-context") => context::admit(request, &args).map(|admitted| Admitted::Context(Box::new(admitted))),
        _ => Err(Reason::ArgsUnported),
    }
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window, resident: &Arc<Resident>) -> Result<Reply, Reason> {
    match admitted {
        Admitted::Provenance(admitted) => provenance::serve(request, admitted, window),
        Admitted::Evolution(admitted) => evolution::serve(request, admitted, window, resident),
        Admitted::Upkeep(admitted) => upkeep::serve(request, admitted, window),
        Admitted::Backlog(admitted) => backlog::serve(request, admitted, window),
        Admitted::Stale(admitted) => stale::serve(request, admitted, window),
        Admitted::Activation(admitted) => activation::serve(request, admitted, window),
        Admitted::Audited(admitted) => audited::serve(request, admitted, window, resident),
        Admitted::Dispositions(admitted) => dispositions::serve(request, admitted, window),
        Admitted::Item(admitted) => item::serve(request, admitted, window),
        Admitted::Context(admitted) => context::serve(request, admitted, window),
        Admitted::Relations(admitted) => relations::serve(request, admitted, window),
        Admitted::Imports(admitted) => imports::serve(request, admitted, window),
    }
}

/// The vault is one that a search serves too, in both layouts (`search::open`), and no policy hides a page of it.
pub fn admit_vault(read: &read::State) -> Result<(), Reason> {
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
    let whole = placed && root.is_absolute() && Path::new(&vault.managed) == root.join(prefix);
    if vault.custody || !whole || !vault.layer_roots.iter().all(|layer| layer.is_ascii()) {
        return Err(Reason::VaultLayout);
    }
    read::governance_inert(vault)
}

/// The arguments of `op_review_memory` that the caller gave. A null is one that it left out.
pub struct Args<'a>(&'a Map<String, Value>);

impl<'a> Args<'a> {
    /// The mode uses no argument beside these.
    pub fn only(&self, used: &[&str]) -> Result<(), Reason> {
        let known = |key: &str| key == "mode" || used.contains(&key);
        if self.0.iter().all(|(key, value)| value.is_null() || known(key)) { Ok(()) } else { Err(Reason::ArgsUnported) }
    }

    pub fn text(&self, key: &str) -> Result<Option<&'a str>, Reason> {
        match self.0.get(key) {
            None | Some(Value::Null) => Ok(None),
            Some(Value::String(text)) => Ok(Some(text)),
            Some(_) => Err(Reason::ArgsUnported),
        }
    }

    pub fn number(&self, key: &str) -> Result<Option<i64>, Reason> {
        match self.0.get(key) {
            None | Some(Value::Null) => Ok(None),
            Some(value) => value.as_i64().map(Some).ok_or(Reason::ArgsUnported),
        }
    }
}

pub fn served(request: &Request, reply: J, records: Vec<Record>, revision: Option<i64>) -> Reply {
    Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    }
}
