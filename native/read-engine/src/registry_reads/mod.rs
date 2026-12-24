//! The owner's reads of a vocabulary registry through `schema_memory` (`commands.op_schema_memory`): `inspect` lists the
//! entries of one, and `history` its kept versions. Python is the oracle. Every other operation, and each shape that this
//! port cannot decide as Python does, refuses.
//!
//! The registry comes in the frame as the worker holds it in memory
//! (`read_engine_registry_reads_state.registry_reads_frame_state`), so no key, name or subject is held here.

mod history;
mod inspect;
mod usage;

use std::fs;
use std::io;
use std::path::Path;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Map, Value};

use crate::held::Root;
use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::store::{Window, STORE_FILE};

/// The `registry_reads` part of a request's `state`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    /// `op_schema_memory`'s parameters with their defaults.
    defaults: Map<String, Value>,
    /// The least and the most entries of one page (`contract.inspect`).
    limits: (i64, i64),
    /// `connector_boundary.requirement_relative_path`: the file that binds the registries to instances.
    requirement: String,
    derived: usage::Derived,
    /// None when the subject is no registry.
    registry: Option<Registry>,
}

/// One registry as the worker loaded it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Registry {
    subject: String,
    /// Whether the registries are bound to instances (`vocabulary.instances.configuration`).
    instance: bool,
    /// Whether the worker shows the whole registry to this caller (`contract.admission_refusal`, `raw_registry_refusal`).
    admitted: bool,
    overlay: Overlay,
    content_hash: String,
    /// None when the adapter decides by itself which entries it shows, or adds something to them.
    listed: Option<inspect::Listed>,
    history: history::Kept,
}

/// The file of the vault that the registry was read from, with the digest of its stored bytes.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Overlay {
    path: String,
    sha256: Option<String>,
}

/// A read the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    requirement: String,
    derived: usage::Derived,
    registry: Registry,
    asked: Asked,
}

enum Asked {
    Inspect(inspect::Asked),
    History,
}

/// The decisions that read no store.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &["mcp"])?;
    let sent = request.state.get("registry_reads").and_then(|sent| State::deserialize(sent).ok());
    let State { defaults, limits, requirement, derived, registry } = sent.ok_or(Reason::BadFrame)?;
    let given = Given { args: request.args.as_object().ok_or(Reason::ArgsUnported)?, defaults: &defaults };
    let operation = given.value("operation")?.as_str().ok_or(Reason::ArgsUnported)?;
    if !["inspect", "history"].contains(&operation) {
        return Err(Reason::NotPorted);
    }
    let registry = registry.ok_or(Reason::NotPorted)?;
    if given.value("subject")?.as_str() != Some(&registry.subject) {
        return Err(Reason::ArgsUnported);
    }
    let asked = if operation == "history" {
        given.only(&[])?;
        Asked::History
    } else {
        let listed = registry.listed.as_ref().ok_or(Reason::NotPorted)?;
        Asked::Inspect(inspect::asked(&given, limits, listed)?)
    };
    vault_ported(&read)?;
    if registry.instance {
        return Err(Reason::RegistrySkew);
    }
    if !registry.admitted {
        return Err(Reason::Governance);
    }
    let admitted = Admitted { read, requirement, derived, registry, asked };
    admitted.unruled()?;
    Ok(admitted)
}

/// The vault is one that this port reads: both layouts, in the store.
fn vault_ported(read: &read::State) -> Result<(), Reason> {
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
    if vault.custody || !root.is_absolute() || !placed || Path::new(&vault.managed) != root.join(prefix) {
        return Err(Reason::VaultLayout);
    }
    Ok(())
}

impl Admitted {
    /// No rule withholds anything from the caller, and none binds the registry to an instance. It is asked again when the
    /// reply is ready, because a rule can come while the store is read.
    fn unruled(&self) -> Result<(), Reason> {
        read::governance_inert(&self.read.vault)?;
        let root = Root::open(Path::new(&self.read.vault.root)).map_err(|_| Reason::VaultLayout)?;
        absent(&root, &self.requirement)?;
        if self.registry.overlay.sha256.is_none() {
            absent(&root, &self.registry.overlay.path)?;
        }
        Ok(())
    }

    /// The store holds the overlay that the registry was read from.
    fn overlay_held(&self, reader: &Reader) -> Result<(), Reason> {
        let held: Option<String> = reader
            .conn
            .query_row("SELECT sha256 FROM store_pages WHERE path = ?", [&self.registry.overlay.path], |row| row.get(0))
            .optional()
            .map_err(reader.fail(Reason::StoreError))?;
        if held == self.registry.overlay.sha256 { Ok(()) } else { Err(Reason::RegistrySkew) }
    }

    /// The overlay as a page that the reply tells of.
    fn overlay_record(&self, reader: &Reader, shown: &J) -> Result<Option<Record>, Reason> {
        let overlay = &self.registry.overlay;
        overlay.sha256.as_ref().map(|_| record(reader, &overlay.path, Some(shown))).transpose()
    }
}

/// Nothing is at `path`. A file there, or a way to it that the worker would not go, is a registry that is not known.
fn absent(root: &Root, path: &str) -> Result<(), Reason> {
    match root.look(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Ok(fs::Metadata { .. }) | Err(_) => Err(Reason::RegistrySkew),
    }
}

/// The arguments of the call, over the defaults that Python gives them.
struct Given<'a> {
    args: &'a Map<String, Value>,
    defaults: &'a Map<String, Value>,
}

impl Given<'_> {
    fn value(&self, name: &str) -> Result<&Value, Reason> {
        self.args.get(name).or_else(|| self.defaults.get(name)).ok_or(Reason::ArgsUnported)
    }

    /// Every argument but the operation, the subject and these is one that Python has, at its default.
    fn only(&self, read: &[&str]) -> Result<(), Reason> {
        let plain = |(name, value): (&String, &Value)| {
            ["operation", "subject"].contains(&name.as_str())
                || read.contains(&name.as_str())
                || self.defaults.get(name) == Some(value)
        };
        if self.args.iter().all(plain) { Ok(()) } else { Err(Reason::ArgsUnported) }
    }
}

/// Serve the admitted read inside its window.
pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    read::custody_known(window, &admitted.read, &control)?;
    let revision = window.commit_seq;
    let conn = window.read(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state: &admitted.read };
    admitted.overlay_held(&reader)?;
    let (reply, records) = match &admitted.asked {
        Asked::Inspect(asked) => inspect::serve(&reader, admitted, asked)?,
        Asked::History => history::serve(&reader, admitted)?,
    };
    admitted.unruled()?;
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

/// A page that the reply shows a part of, or only counts, for the door to decide its release. A page that the store does
/// not hold has no revision to name, so Python answers.
fn record(reader: &Reader, path: &str, shown: Option<&J>) -> Result<Record, Reason> {
    let revision = reader
        .conn
        .prepare_cached("SELECT revision FROM store_pages WHERE path = ?")
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::StoreError))?;
    Ok(Record {
        path: path.to_owned(),
        unit: path.to_owned(),
        revision: revision.ok_or(Reason::PageUnported)?,
        fragment: shown.map_or(Ok(String::new()), serde_json::to_string).map_err(|_| Reason::StoreError)?,
        whole: false,
    })
}
