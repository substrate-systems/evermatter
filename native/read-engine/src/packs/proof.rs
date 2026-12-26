//! The proof that `native/test_pack_switch.py` runs on what Python itself did.

use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use rusqlite::{Connection, OpenFlags};
use serde::Deserialize;
use serde_json::Value;

use super::disable::{decide, Action, Step};
use super::switch::{Page, Rules, Shown, Vault};
use super::{Packs, State};
use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason::PageUnported;
use crate::save::Refusal;
use crate::store::Control;

/// What `decide` makes of one call: each commit, and the answer.
fn decided(call: &Value) -> Result<J, Refusal> {
    let word = |name: &str| call[name].as_str().expect("the call names it");
    let state = State::deserialize(&call["state"]["packs"]).expect("the state of the packs");
    let rules = Rules::deserialize(&call["state"]["switch"]).expect("the state of the switch");
    let control = Control::until(Instant::now() + Duration::from_secs(60));
    let root = Root::open(std::path::Path::new(word("root"))).expect("the copy of the vault");
    let mut packs = Packs { root, control: &control, state: &state, records: Vec::new() };
    let page = |path: &str, _: &str| match &call["pages"][path] {
        Value::String(text) => Ok(Page::Text(text.clone())),
        Value::Bool(false) => Ok(Page::Gone),
        _ => Err(PageUnported.into()),
    };
    let live = |name: &str| {
        let paths = call["live"].get(name).and_then(Value::as_array).ok_or(PageUnported)?;
        Ok(paths.iter().filter_map(Value::as_str).map(str::to_owned).collect())
    };
    let action = if word("action") == "enable" { Action::Enable } else { Action::Disable };
    let vault = Vault { page: &page, live: &live };
    let made = decide(&mut packs, &rules, &vault, action, word("pack"), word("at"))?;
    let step = |step: Step| match step {
        Step::Record(record) => J::obj([("record", J::Str(record))]),
        Step::Skill(made) => J::obj([
            ("path", J::Str(made.path)),
            ("before", J::Str(made.before)),
            ("page", J::Str(made.page)),
            ("op", J::str(made.logged.0)),
            ("log", J::Str(made.logged.1)),
            ("record", J::Str(made.record)),
        ]),
    };
    Ok(J::obj([("steps", J::Arr(made.steps.into_iter().map(step).collect())), ("answer", made.answer)]))
}

#[test]
#[ignore = "native/test_pack_switch.py gives the calls and runs it"]
fn decide_the_calls() {
    let folder = PathBuf::from(std::env::var_os("EVERMATTER_PACK_CALLS").expect("the folder of the calls"));
    let calls = std::fs::read(folder.join("calls.json")).expect("the calls");
    let calls: Vec<Value> = serde_json::from_slice(&calls).expect("the calls are JSON");
    let one = |call| decided(call).unwrap_or_else(|refusal| J::obj([("refused", J::str(refusal.as_str()))]));
    let made = J::Arr(calls.iter().map(one).collect());
    std::fs::write(folder.join("made.json"), dumps(&made, UNICODE_COMPACT)).expect("the answers are written");
}

/// What the engine finds in a vault of its own accord: the pages of some skills, and who has some names.
#[test]
#[ignore = "native/test_pack_chain.py gives the questions and runs it"]
fn read_the_vault() {
    let folder = PathBuf::from(std::env::var_os("EVERMATTER_PACK_CALLS").expect("the folder of the questions"));
    let asked: Value = serde_json::from_slice(&std::fs::read(folder.join("asked.json")).expect("the questions")).expect("JSON");
    let open = |name: &str| {
        let file = Path::new(asked[name].as_str().expect("a file"));
        file.is_file().then(|| Connection::open_with_flags(file, OpenFlags::SQLITE_OPEN_READ_ONLY).expect("a database"))
    };
    let (store, catalogue) = (open("store").expect("the store"), open("catalogue"));
    let rules = Rules::deserialize(&asked["state"]["switch"]).expect("the state of the switch");
    let control = Control::until(Instant::now() + Duration::from_secs(60));
    let files = Root::open(Path::new(asked["root"].as_str().expect("the vault"))).expect("the vault");
    let vault = Shown { store: &store, catalogue: catalogue.as_ref(), files: &files, control: &control };
    let refused = |refusal: Refusal| J::obj([("refused", J::str(refusal.as_str()))]);
    let texts = |value: &Value| -> Vec<String> { serde_json::from_value(value.clone()).expect("texts") };
    let page = |asked: &Value| {
        let asked = texts(asked);
        vault.page(&asked[0], &asked[1]).map_or_else(refused, |page| match page {
            Page::Text(text) => J::Str(text),
            Page::Gone => J::Bool(false),
        })
    };
    let live = |name: &String| {
        vault.live(&rules, name).map_or_else(refused, |paths| J::Arr(paths.into_iter().map(J::Str).collect()))
    };
    let pages = asked["pages"].as_array().expect("pages").iter().map(page).collect();
    let made = J::obj([("pages", J::Arr(pages)), ("live", J::Arr(texts(&asked["names"]).iter().map(live).collect()))]);
    std::fs::write(folder.join("read.json"), dumps(&made, UNICODE_COMPACT)).expect("the answers are written");
}
