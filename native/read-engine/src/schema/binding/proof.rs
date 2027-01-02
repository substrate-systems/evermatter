//! The proof that `native/test_schema_binding.py` runs on what Python itself did.

use std::path::PathBuf;

use rusqlite::{params, Connection};
use serde_json::{json, Value};

use super::target::Target;
use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
use crate::json::J;
use crate::save::plan::{RegistryPage, Write};
use crate::save::{Decision, Refusal, Request};
use crate::schema::schema_memory;
use crate::sha256::hex_digest;

/// The answer to a call, and the text that a save of it writes.
fn answered(call: &Value) -> Result<J, Refusal> {
    if let Some(text) = call["parse"].as_str() {
        let Target { kind, value, label } = Target::parse(text)?;
        return Ok(J::Arr(vec![J::str(kind.field()), J::Str(value), J::Str(label)]));
    }
    let store = Connection::open_in_memory()?;
    store.execute_batch(
        "CREATE TABLE store_pages(path TEXT, body BLOB, revision INTEGER, sha256 TEXT);
         CREATE TABLE pages(path TEXT, in_vault INTEGER);
         CREATE TABLE store_audit(seq INTEGER PRIMARY KEY, path TEXT, from_path TEXT);",
    )?;
    if let Some(text) = call["text"].as_str() {
        let row = params![call["page"].as_str(), text.as_bytes(), hex_digest(text.as_bytes())];
        store.execute("INSERT INTO store_pages VALUES (?, ?, 7, ?)", row)?;
    }
    if let Some(changed) = call["changed"].as_str() {
        let after = call["state"]["inputs"]["trail"]["after"].as_i64().unwrap_or_default();
        store.execute("INSERT INTO store_audit VALUES (?, ?, NULL)", params![after + 1, changed])?;
    }
    let mut request = json!({
        "id": "s1", "token": "0188c4a0b0007abc8def012345678901", "command": "schema_memory", "args": call["args"],
        "digests": {"due_state": null, "governance": "g", "access": null, "registry": null, "connector_boundary": null},
        "budget_ms": 60_000, "state": call["state"], "given": call["given"],
        "principal": {"kind": "owner", "is_owner": true, "hash": "owner", "unrestricted": true, "ceiling": null},
        "store": {"root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {}},
    });
    if call["restricted"] == json!(true) {
        request["principal"]["unrestricted"] = json!(false);
    }
    let request: Request = serde_json::from_value(request).expect("the call gives a request");
    match schema_memory(&request, &store)? {
        Decision::Answer(answer) => Ok(J::obj([("answer", answer), ("text", J::Null)])),
        Decision::Commit(plan) => {
            let [Write::Registry(RegistryPage::Listing { edit, .. })] = plan.writes.as_slice() else {
                panic!("a binding writes one page")
            };
            let shown = format!("{edit:?}");
            assert!(!shown.contains(&edit.target.label) || edit.target.label.len() < 2, "a log line shows the path");
            let text = edit.made(call["text"].as_str().expect("a page"))?;
            Ok(J::obj([("answer", (plan.finish)(&crate::save::plan::Committed { revision: 8, records: J::Null })), ("text", J::Str(text))]))
        }
    }
}

#[test]
#[ignore = "native/test_schema_binding.py gives the calls and runs it"]
fn answer_the_bindings() {
    let folder = PathBuf::from(std::env::var_os("EVERMATTER_BINDING_CALLS").expect("the folder of the calls"));
    let calls = std::fs::read(folder.join("calls.json")).expect("the calls");
    let calls: Vec<Value> = serde_json::from_slice(&calls).expect("the calls are JSON");
    let one = |call| answered(call).unwrap_or_else(|refusal| J::obj([("refused", J::str(refusal.as_str()))]));
    let made = J::Arr(calls.iter().map(one).collect());
    std::fs::write(folder.join("made.json"), dumps(&made, UNICODE_COMPACT)).expect("the answers are written");
}
