//! A page of notes on its way to the bin and back (`delete_file._delete_file_local`,
//! `recover_from_trash._recover_in_store`), as the operations `files.delete` and `files.recover` of the public tool ask
//! for them.
//!
//! The engine opens no file of the vault. The worker says what stands on the disk and which place in the bin it chose, and
//! it has put the side file's bytes beside that place (`save_state_lifecycle`). This engine works out the same place and
//! the same bytes from the store, and gives the call back where they differ.

mod delete;
mod recover;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use super::{back, require, Vault};
use crate::edge::text::SharedEdit;
use crate::json::J;
use crate::model::PageRef;
use crate::protocol::Reason::{ArgsUnported, Governance, PageUnported};
use crate::save::bin::Bin;
use crate::save::plan::{Plan, Write};
use crate::save::{Decision, Refusal, Request};

/// The operations of the public tool that this module takes.
const DELETE: &str = "files.delete";
const RECOVER: &str = "files.recover";
/// How the audit rows name the save.
const COMMAND: &str = "manage_memory_file";

/// Whether the call takes a page into the bin or out of it.
pub fn is_asked(args: &Value) -> bool {
    args["operation"] == DELETE || args["operation"] == RECOVER
}

pub fn decide(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    let plan = if request.args["operation"] == DELETE { delete::plan } else { recover::plan };
    Ok(Decision::Commit(Box::new(plan(request, store)?)))
}

/// What Python states of the bin (`evermatter.save_state_lifecycle`), beside the call's own part.
#[derive(Deserialize)]
struct Stated<T> {
    folder: String,
    suffix: String,
    /// What the name of the page beside a Markdown file has in place of its ending.
    companion: String,
    /// The digest of the relations that carry a class.
    claims: String,
    /// Whether no two pages of the vault may have one name, whatever their folders.
    is_vault_wide: bool,
    /// How policy lets a caller use a page that a person's writer may change.
    tier: String,
    /// The local time of the call, as `datetime.isoformat` writes it.
    now: String,
    /// None where a rule of Python's refuses the call, or one that this engine does not have.
    asked: Option<T>,
}

impl<T> Stated<T> {
    fn bin(&self) -> Bin {
        Bin { folder: self.folder.clone(), suffix: self.suffix.clone() }
    }
}

/// The state of a vault without an access policy, whose caller is its owner.
fn vault(request: &Request, store: &Connection) -> Result<Vault, Refusal> {
    let vault = Vault::of(request, store)?;
    require(vault.inputs.policy.scopes.is_empty(), Governance)?;
    Ok(vault)
}

fn page(path: &str) -> Result<PageRef, Refusal> {
    PageRef::new(path).ok_or_else(|| back(PageUnported))
}

/// Whether a change from outside waits at the page.
fn unheld(store: &Connection, path: &str) -> Result<(), Refusal> {
    let held = store.query_row("SELECT 1 FROM store_held WHERE path = ?", [path], |_| Ok(())).optional()?;
    if held.is_some() { Err(Refusal::PathHeld) } else { Ok(()) }
}

/// Whether the page is one that this engine may move: an ordinary page of the vault's own.
fn is_ordinary(vault: &Vault, store: &Connection, path: &str, tier: &str) -> Result<(), Refusal> {
    let place = vault.inputs.place(store, path)?;
    require(place.tier == tier && place.lane.is_none() && !place.structured, PageUnported)?;
    require(place.owned && !path.starts_with(&vault.rules.entities), PageUnported)
}

/// The line that the save adds to the log (`vault.plan_log_entry`). Python writes no line that stands there already.
fn logged(vault: &Vault, store: &Connection, day: &str, does: &str, path: &str, told: &str) -> Result<Write, Refusal> {
    let title = vault.inputs.layout.relative(path.strip_suffix(".md").unwrap_or(path));
    let heading = format!("## [{day}] {does} | {title}");
    let log = super::page::stored(store, &vault.rules.log)?.ok_or_else(|| back(PageUnported))?;
    let text = format!("> {told}");
    require(!log.text.contains(&format!("{heading}\n\n{text}\n")), PageUnported)?;
    Ok(Write::Shared { page: page(&vault.rules.log)?, edits: vec![SharedEdit::Log { heading, text, names_trim: false }] })
}

/// The plan of a save that adds a line to the log and moves one page. `governed` is the page that leaves for the bin:
/// Python counts a delete as a governed write, and a recovery not.
fn moving(
    vault: &Vault, writes: Vec<Write>, reads: Vec<(PageRef, crate::save::plan::Base)>, governed: Option<String>, intent: J,
    answer: J,
) -> Plan {
    Plan {
        operation: COMMAND.to_owned(),
        writes,
        reads,
        relations: None,
        landings: Vec::new(),
        entities: vault.rules.entities.clone(),
        meta: Vec::new(),
        records: None,
        derived: Some(vault.inputs.clone()),
        collection_free: true,
        governed,
        intents: vec![intent],
        finish: Box::new(|_| answer),
    }
}

/// `batch.row_report(..).as_dict()` of a save whose own commit holds every derived row of the page.
fn report(does: &str, path: &str) -> J {
    let paths = || J::Arr(vec![J::str(path)]);
    J::obj([
        ("operation", J::str(does)),
        ("requested_paths", paths()),
        ("eligible_paths", paths()),
        ("paths_truncated", J::Bool(false)),
        ("components", super::terminal::derived()),
        ("reconcile_required", J::Bool(false)),
        ("reconcile_guidance", J::Null),
    ])
}

/// What a call of the public tool holds, whose every field this engine must know.
fn arguments<'a, T: Deserialize<'a>>(args: &'a Value) -> Result<T, Refusal> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Wire<T> {
        #[serde(rename = "operation")]
        _operation: String,
        arguments: T,
    }
    Ok(Wire::deserialize(args).map_err(|_| back(ArgsUnported))?.arguments)
}
