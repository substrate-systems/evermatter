//! The operations of `manage_memory` on the records of a collection that this engine makes (`writer.retract_record`,
//! `writer.discard_held`).
//!
//! A row that is taken back leaves the present state and the indexes, and keeps its key and its versions. A write of the
//! same key brings it back (`append.rs`). A refused row that is discarded was never part of the collection, so the chain
//! says nothing of it.

use rusqlite::Connection;
use serde::de::DeserializeOwned;
use serde::Deserialize;
use serde_json::{Map, Value};

use super::held::Held;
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
struct Call {
    operation: String,
    arguments: Value,
    /// How much of the answer the caller sees. The answer that is stored is the same.
    #[serde(default, rename = "detail")]
    _detail: Option<String>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// `records.retract`: the row by its id, which names its version too, or by its key with both guards.
#[derive(Deserialize)]
struct Retract {
    collection: String,
    why: String,
    item_id: Option<String>,
    item_key: Option<String>,
    expected_container_hash: Option<String>,
    expected_item_version: Option<String>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// `records.discard`.
#[derive(Deserialize)]
struct Discard {
    collection: String,
    why: String,
    held: String,
    #[serde(flatten)]
    other: Map<String, Value>,
}

pub fn decide(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let call: Call = read(&request.args)?;
    require(call.other.values().all(Value::is_null), ArgsUnported)?;
    match call.operation.as_str() {
        "records.retract" => retract(request, store, read(&call.arguments)?),
        "records.discard" => discard(request, store, read(&call.arguments)?),
        _ => Err(back(ArgsUnported)),
    }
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
    require(call.other.values().all(Value::is_null) && is_reason(&call.why), ArgsUnported)?;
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
    let (asker, path) = (Asker::of(request), target.found.path.clone());
    let retraction = Retraction {
        request_hash: chain::request("retract", &named.selector, arguments),
        transition: transition(request.given.ids().take()?),
        why: call.why,
        vault: named.rules.vault,
        target: named.target,
        row,
    };
    Ok(planned(request, "retract", &path, Box::new(move |tx, turn| retraction.commit(tx, turn, &asker))))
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

fn discard(request: &Request, store: &Connection, call: Discard) -> Result<Plan, Refusal> {
    require(call.other.values().all(Value::is_null) && is_reason(&call.why), ArgsUnported)?;
    let named = Named::read(request, store, &call.collection, Profile::Records)?;
    let held = Held::read(store, &named.rules.vault, &named.target, &call.held)?;
    let token = request.given.ids().take()?.to_owned();
    let collection = named.target.found;
    let id = collection.id;
    let stage = move |tx: &Connection, _: &Turn| {
        held.release(tx, &token)?;
        Ok(object(vec![
            ("_record_receipt", J::str("exomem.records-mutation")),
            ("receipt_version", J::Int(1)),
            ("operation", J::str("discard")),
            ("collection_id", J::Str(id)),
            ("held_id", J::str(&held.id)),
            ("affected_paths", J::Arr(vec![J::str(&held.page)])),
            ("outcome", J::str("discarded")),
            ("audit_correlation", J::Null),
        ]))
    };
    Ok(planned(request, "discard", &collection.path, Box::new(stage)))
}
