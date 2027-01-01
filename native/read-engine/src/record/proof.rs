//! A proof's way into the save of a record. `native/test_record_saves.py` records what Python stores for each call, with
//! a copy of the store as the call's transaction found it, and this driver saves the same call on that copy.

use std::path::{Path, PathBuf};

use rusqlite::{Connection, TransactionBehavior};
use serde_json::{json, Value};

use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
use crate::json::J;
use crate::save::plan::{Committed, Turn};
use crate::save::{Decision, Refusal, Request};

/// The folder of the captures, `<name>.json` beside `<name>.sqlite`.
const CAPTURES: &str = "EVERMATTER_RECORD_CAPTURES";

/// The request of a capture, or of the row that `save::proof` commits.
pub(crate) fn request(call: &Value) -> Request {
    let digests = json!({"due_state": null, "governance": "g", "access": null, "registry": null, "connector_boundary": null});
    let mut given = call["given"].clone();
    given["turn_ns"] = Value::Null;
    serde_json::from_value(json!({
        "id": "s1", "token": "0188c4a0b0007abc8def012345678901", "command": call["tool"], "args": call["args"],
        "budget_ms": 60_000, "digests": digests, "state": call["state"], "given": given,
        "principal": {"kind": "owner", "is_owner": true, "hash": "owner", "unrestricted": true, "ceiling": null},
        "store": {"root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {}},
    }))
    .expect("the capture gives a request")
}

/// Decide and store as the transaction does (`save::txn`), whose own part `native/test_save_commit.py` proves.
fn saved(capture: &Path) -> Result<J, Refusal> {
    let call: Value = serde_json::from_slice(&std::fs::read(capture).expect("the capture")).expect("a capture is JSON");
    let mut store = Connection::open(capture.with_extension("sqlite"))?;
    store.execute_batch("PRAGMA foreign_keys = ON; PRAGMA recursive_triggers = ON;")?;
    let request = request(&call);
    let decide = match call["tool"].as_str() {
        Some("add_record") => super::add_record,
        Some("edit_record") => super::edit_record,
        Some("add_plan_item") => super::add_plan_item,
        Some("edit_plan_item") => super::edit_plan_item,
        Some("change_records") => super::change_records,
        tool => panic!("no save of a row: {tool:?}"),
    };
    let Decision::Commit(plan) = decide(&request, &store)? else { panic!("a save of a row commits") };
    assert!(plan.writes.is_empty() && plan.derived.is_none() && plan.meta.is_empty() && !plan.collection_free);
    let turn = Turn { revision: 0, at_ns: call["given"]["at_ns"].as_i64().expect("a clock") };
    if let Some(change) = call["between"].as_str() {
        store.execute_batch(&format!("PRAGMA foreign_keys = OFF; {change}; PRAGMA foreign_keys = ON;"))
            .expect("the change of another writer");
    }
    let tx = store.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let records = plan.records.expect("a row").run(&tx, &turn)?;
    tx.commit()?;
    let terminal = (plan.finish)(&Committed { revision: 0, records });
    Ok(J::obj([("terminal", terminal), ("intents", J::Arr(plan.intents))]))
}

#[test]
#[ignore = "native/test_record_saves.py records the calls and runs it"]
fn save_the_captures() {
    let folder = PathBuf::from(std::env::var_os(CAPTURES).expect("the folder of captures"));
    let captures = std::fs::read_dir(folder).expect("the folder").map(|entry| entry.expect("an entry").path());
    for capture in captures.filter(|path| path.extension().is_some_and(|end| end == "json")) {
        eprintln!("{}", capture.file_stem().expect("a name").to_string_lossy());
        let made = saved(&capture).unwrap_or_else(|refusal| J::obj([("refused", J::str(refusal.as_str()))]));
        std::fs::write(capture.with_extension("made"), dumps(&made, UNICODE_COMPACT)).expect("the answer is written");
    }
}
