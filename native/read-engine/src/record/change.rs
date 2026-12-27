//! The operation of `manage_memory` on the records of a collection that this engine makes (`writer.retract_record`).
//!
//! A row that is taken back leaves the present state and the indexes, and keeps its key and its versions. A write of the
//! same key brings it back (`append.rs`). A refused row is Python's to discard: its answer names the page only once the
//! page is gone, and this engine leaves its removal to Python.

use rusqlite::Connection;
use serde::de::DeserializeOwned;
use serde::Deserialize;
use serde_json::Value;

use super::row::Present;
use super::{
    chain, edit, is_reason, object, planned, spans, timeline, totals, transition, verify, views, Asker, Named, Profile,
    Target,
};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::ArgsUnported;
use crate::save::plan::{Plan, Turn};
use crate::save::{Refusal, Request};

/// The public arguments of `manage_memory`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Call {
    operation: String,
    arguments: Retract,
    /// How much of the answer the caller sees. The answer that is stored is the same.
    #[serde(rename = "detail")]
    _detail: Option<crate::save::wire::Detail>,
}

/// `records.retract`: the row by its id, which names its version too, or by its key with both guards.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Retract {
    collection: String,
    why: String,
    item_id: Option<String>,
    item_key: Option<String>,
    expected_container_hash: Option<String>,
    expected_item_version: Option<String>,
}

pub fn decide(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let call: Call = read(&request.args)?;
    match call.operation.as_str() {
        "records.retract" => retract(request, store, call.arguments),
        _ => Err(back(ArgsUnported)),
    }
}

pub(super) fn check_frame(args: &Value) -> Result<(), crate::save::wire::BadField> {
    let call: Call = crate::save::wire::read(args, "args")?;
    if call.operation != "records.retract" {
        return Err("args.operation".to_owned());
    }
    if call.arguments.item_id.is_none() {
        for (field, present) in [
            ("item_key", call.arguments.item_key.is_some()),
            ("expected_container_hash", call.arguments.expected_container_hash.is_some()),
            ("expected_item_version", call.arguments.expected_item_version.is_some()),
        ] {
            if !present {
                return Err(format!("args.arguments.{field}"));
            }
        }
    }
    Ok(())
}

fn read<T: DeserializeOwned>(given: &Value) -> Result<T, Refusal> {
    serde_json::from_value(given.clone()).map_err(|_| back(ArgsUnported))
}

/// The row that a call takes back.
struct Retraction {
    target: Target,
    row: Present,
    why: String,
    request_hash: String,
    transition: String,
    vault: std::path::PathBuf,
}

fn retract(request: &Request, store: &Connection, call: Retract) -> Result<Plan, Refusal> {
    require(is_reason(&call.why), ArgsUnported)?;
    let named = Named::read(request, store, &call.collection, Profile::Records)?;
    let target = &named.target;
    let guards = (call.item_key, call.expected_container_hash, call.expected_item_version);
    let row = match (call.item_id, guards) {
        (Some(id), (None, None, None)) => edit::bound(store, target, &id)?,
        (None, (Some(key), Some(container), Some(item))) => {
            let row = Present::read(store, target, &key)?.ok_or_else(|| back(ArgsUnported))?;
            require(container == target.found.snapshot && item == version(target, &row), ArgsUnported)?;
            row
        }
        _ => return Err(back(ArgsUnported)),
    };
    let arguments = object(vec![
        ("item_key", J::str(&row.key)), ("expected_container_hash", J::str(&target.found.snapshot)),
        ("expected_item_version", J::Str(version(target, &row))), ("why", J::str(&call.why)),
    ]);
    let (asker, rows) = (Asker::of(request), target.rows());
    let retraction = Retraction {
        request_hash: chain::request("retract", &named.selector, arguments),
        transition: transition(request.given.ids().take()?),
        why: call.why,
        vault: named.rules.vault,
        target: named.target,
        row,
    };
    // Python gives no advice about a row that is gone.
    Ok(planned(request, "retract", rows, false, Box::new(move |tx, turn| retraction.commit(tx, turn, &asker))))
}

fn version(target: &Target, row: &Present) -> String {
    chain::item(&target.found.id, &row.key, row.version, &row.payload)
}

impl Retraction {
    /// Take the row out of the present state and link that in the chain, and give what the caller of the leaf gets.
    fn commit(self, tx: &Connection, turn: &Turn, asker: &Asker) -> Result<J, Refusal> {
        let (target, row) = (&self.target, &self.row);
        if !target.stands(tx)? {
            return Err(Refusal::Conflict);
        }
        let entry = chain::Entry {
            target,
            operation: "retract",
            transition: &self.transition,
            at: &timeline::written(turn.at_ns),
            asker,
            why: &self.why,
            request_hash: &self.request_hash,
            effects: J::obj([
                ("key", J::str(&row.key)), ("retracted_version", J::Int(row.version)), ("payload_hash", J::str(&row.payload)),
            ]),
            complete: Vec::new(),
            timeline: None,
        };
        let link = entry.link(tx)?;
        row.retract(tx, target, link.id)?;
        totals::forget(tx, target, row)?;
        views::queue(tx, &self.vault, target)?;
        entry.advance(tx, &link)?;
        let mut result = entry.receipt(&link, &row.key, Some((row.version, &row.payload)), None);
        entry.insert(tx, &link, &object(result.clone()))?;
        spans::forget(tx, target, row.row)?;
        verify::newest(tx, target)?;
        // The pages that show the row are rendered after the save.
        result.push(("warnings", J::Arr(vec![J::str("projection_pending")])));
        Ok(object(result))
    }
}
