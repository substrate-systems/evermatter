//! A refused row that its caller throws away (`writer.discard_held`).
//!
//! Python writes no transaction for it, so the history and the head stay as they are, and the receipt names no audit
//! entry. Everything that the save rests on is read again in its own turn: neither a refused row that is written, taken
//! or thrown away nor its page moves the clock by which a plan that is too old is known.

use std::path::Path;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{Map, Value};

use super::{is_reason, planned, Held, Named, Profile, Target};
use crate::held::Root;
use crate::json::J;
use crate::note::require;
use crate::protocol::Reason::{ArgsUnported, CollectionShape};
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};

/// `records.discard`: the refused row by its id.
#[derive(Deserialize)]
pub struct Discard {
    collection: String,
    held: String,
    why: String,
    #[serde(flatten)]
    other: Map<String, Value>,
}

pub fn plan(request: &Request, store: &Connection, call: Discard) -> Result<Plan, Refusal> {
    require(call.other.values().all(Value::is_null) && is_reason(&call.why), ArgsUnported)?;
    let named = Named::read(request, store, &call.collection, Profile::Records)?;
    let (target, vault, id) = (named.target, named.rules.vault, call.held);
    read(store, &vault, &target, &id)?;
    let (token, path) = (request.given.ids().take()?.to_owned(), target.found.path.clone());
    // Python gives no advice about a row that never was.
    Ok(planned(request, "discard", &path, false, Box::new(move |tx, _turn| {
        if !target.stands(tx)? {
            return Err(Refusal::Conflict);
        }
        let held = read(tx, &vault, &target, &id)?;
        held.release(tx, &token)?;
        Ok(J::obj([
            ("_record_receipt", J::str("exomem.records-mutation")), ("receipt_version", J::Int(1)),
            ("operation", J::str("discard")), ("collection_id", J::str(&target.found.id)), ("held_id", J::str(&held.id)),
            ("affected_paths", J::Arr(vec![J::str(&held.page)])), ("outcome", J::str("discarded")), ("audit_correlation", J::Null),
        ]))
    })))
}

/// The refused row, whose page is a file with no other name, reached from the vault's root over no link and no mount.
fn read(conn: &Connection, vault: &Path, target: &Target, id: &str) -> Result<Held, Refusal> {
    let held = Held::read(conn, vault, target, id)?;
    let found = Root::open(vault).and_then(|root| root.look(&held.page));
    require(found.is_ok_and(|found| is_alone(&found)), CollectionShape)?;
    Ok(held)
}

#[cfg(unix)]
fn is_alone(found: &std::fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;

    found.is_file() && found.nlink() == 1
}
