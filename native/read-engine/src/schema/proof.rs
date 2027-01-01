//! The proof that `native/test_schema_saves.py` runs on what Python itself did.

use std::path::PathBuf;

use rusqlite::{params, Connection};
use serde_json::{json, Value};

use super::delta::apply;
use super::{opened, schema_memory, Call};
use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
use crate::edge::text::registry::rendered;
use crate::json::J;
use crate::save::{Decision, Refusal, Request};
use crate::sha256::hex_digest;

/// The answer to a proposal, and the text that a save of it would write.
fn answered(call: &Value) -> Result<J, Refusal> {
    let store = Connection::open_in_memory()?;
    store.execute_batch(
        "CREATE TABLE store_pages(path TEXT, body BLOB, revision INTEGER, sha256 TEXT);
         CREATE TABLE store_held(path TEXT);
         CREATE TABLE store_audit(seq INTEGER, path TEXT, from_path TEXT);
         CREATE TABLE pages(path TEXT, in_vault INTEGER)",
    )?;
    // The overlay, and the versions of it that the store keeps.
    let kept = call["kept"].as_object().into_iter().flatten().map(|(path, text)| (Some(path.as_str()), text.as_str()));
    for (path, text) in kept.chain([(call["page"].as_str(), call["text"].as_str())]) {
        if let Some(text) = text {
            let row = params![path, text.as_bytes(), hex_digest(text.as_bytes())];
            store.execute("INSERT INTO store_pages VALUES (?, ?, 7, ?)", row)?;
        }
    }
    let request: Request = serde_json::from_value(json!({
        "id": "s1", "token": "0188c4a0b0007abc8def012345678901", "command": "schema_memory", "args": call["args"],
        "digests": {"due_state": null, "governance": "g", "access": null, "registry": null, "connector_boundary": null},
        "budget_ms": 60_000, "state": call["state"], "given": call["given"],
        "principal": {"kind": "owner", "is_owner": true, "hash": "owner", "unrestricted": true, "ceiling": null},
        "store": {"root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {}},
    }))
    .expect("the call gives a request");
    let Decision::Answer(answer) = schema_memory(&request, &store)? else { panic!("a proposal is no commit") };
    let asked = serde_json::from_value::<Call>(request.args.clone()).expect("the arguments").arguments;
    let (registry, held) = opened(&request, &store, &request.inputs()?, &asked)?;
    let text = rendered(&apply(&registry, &held.overlay, &asked.proposal)?.after.document())?;
    Ok(J::obj([("answer", answer), ("text", J::Str(text))]))
}

#[test]
#[ignore = "native/test_schema_saves.py gives the calls and runs it"]
fn answer_the_proposals() {
    let folder = PathBuf::from(std::env::var_os("EVERMATTER_SCHEMA_CALLS").expect("the folder of the calls"));
    let calls = std::fs::read(folder.join("calls.json")).expect("the calls");
    let calls: Vec<Value> = serde_json::from_slice(&calls).expect("the calls are JSON");
    let one = |call| answered(call).unwrap_or_else(|refusal| J::obj([("refused", J::str(refusal.as_str()))]));
    let made = J::Arr(calls.iter().map(one).collect());
    std::fs::write(folder.join("made.json"), dumps(&made, UNICODE_COMPACT)).expect("the answers are written");
}
