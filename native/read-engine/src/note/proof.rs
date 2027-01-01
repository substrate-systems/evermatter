//! A proof's way into the decision. `native/test_note_plans.py` records what Python plans and answers for each call,
//! with a copy of the store as the call found it, and this driver writes down what the engine makes of the same call.

use std::path::{Path, PathBuf};

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{json, Value};

use super::edited::{sectioned, Position};
use super::links::written;
use super::page::stored;
use super::routing::Routing;
use super::rules::Editor;
use super::words::Words;
use crate::derive::inputs::Layout;
use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
use crate::derive::resolve::Names;
use crate::derive::unicode::Version;
use crate::edge::text::shared::{anchored, apply};
use crate::edge::text::SharedEdit;
use crate::json::J;
use crate::model::{End, Unit};
use crate::save::plan::{Base, Committed, Plan, Turn, Write};
use crate::save::{Command, Refusal, Request};

/// The folder of the captures, `<name>.json` beside `<name>.sqlite`.
const CAPTURES: &str = "EVERMATTER_NOTE_CAPTURES";

fn request(call: &Value) -> Request {
    let digests = json!({"due_state": null, "governance": null, "access": null, "registry": null, "connector_boundary": null});
    let mut given = call["given"].clone();
    given["turn_ns"] = Value::Null;
    serde_json::from_value(json!({
        "id": "s1", "token": "0188c4a0b0007abc8def012345678901", "command": call["tool"], "args": call["args"],
        "budget_ms": 1000, "digests": digests, "state": call["state"], "given": given,
        "principal": {"kind": "owner", "is_owner": true, "hash": "owner", "unrestricted": call["external"] != true, "ceiling": null},
        "store": {
            "root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {},
        },
    }))
    .expect("the capture gives a request")
}

fn text(bytes: &[u8]) -> J {
    J::str(std::str::from_utf8(bytes).expect("a page is text"))
}

fn optional(value: Option<&String>) -> J {
    value.map_or(J::Null, J::str)
}

fn base(base: &Base) -> J {
    J::Arr(vec![J::Int(base.revision), J::str(&base.sha256)])
}

fn unit(unit: &Unit) -> J {
    let place = unit.placed().expect("one place per unit");
    let named = [&unit.id.0, place.page.as_str(), &place.anchor].map(J::str);
    J::Arr(named.into_iter().chain([optional(place.page_ref.as_ref())]).collect())
}

fn list<T>(items: &[T], one: impl Fn(&T) -> J) -> J {
    J::Arr(items.iter().map(one).collect())
}

/// A write with the page's text after it. `trim` goes from page to page, as in the transaction.
fn write(write: &Write, store: &Connection, trim: &mut Option<String>) -> Result<J, Refusal> {
    let (kind, own) = match write {
        Write::Create { body, .. } => ("create", vec![("text", text(body.bytes()))]),
        Write::Replace { body, kept_by, .. } => {
            ("replace", vec![("text", text(body.bytes())), ("kept_by", J::str(&kept_by.0))])
        }
        Write::State { body, .. } => ("state", vec![("text", text(body.bytes()))]),
        Write::History(entry) => ("history", vec![("text", text(entry.body().bytes()))]),
        Write::Shared { page, edits } => {
            let held = stored(store, page.as_str())?.expect("a page of the store").text;
            ("shared", vec![("text", text(apply(edits, held.as_bytes(), trim)?.bytes()))])
        }
        Write::Anchors { page, gains, .. } => {
            let held = stored(store, page.as_str())?.expect("a page of the store").text;
            let made = anchored(gains, held.as_bytes()).expect("the gains stand in the page");
            ("anchors", vec![("text", text(made.bytes()))])
        }
        Write::Superseded { by, link, second, .. } => {
            ("superseded", vec![("by", J::str(by.as_str())), ("link", J::str(link)), ("second", J::str(second))])
        }
        // The digest covers files that only the transaction completes, so each one stands here for itself.
        Write::Prepared { record, .. } => {
            let body = record.render(|page| Some(page.as_str().to_owned())).expect("a record of its files");
            ("prepared", vec![("text", text(body.bytes()))])
        }
        Write::Kept { .. } => ("kept", vec![]),
        Write::Registry(_) => unreachable!("a note changes no registry"),
        Write::Relinked { .. } | Write::Moved { .. } => unreachable!("a move of a page has a proof of its own"),
        Write::Pointed { .. } => unreachable!("native/test_note_classify.py proves this one through the door"),
        Write::Beside { .. } => unreachable!("no note has a file that the store does not know"),
        Write::Original { sha256, .. } => ("original", vec![("sha256", J::str(sha256))]),
    };
    let page = J::str(write.page().as_str());
    let base = write.base().map_or(J::Null, base);
    let mut fields = vec![("kind", J::str(kind)), ("page", page), ("base", base)];
    fields.extend(own);
    Ok(J::Obj(fields.into_iter().map(|(key, value)| (key.to_owned(), value)).collect()))
}

fn plan(plan: &Plan, store: &Connection) -> Result<J, Refusal> {
    let mut trim = None;
    let writes = plan.writes.iter().map(|each| write(each, store, &mut trim)).collect::<Result<Vec<_>, _>>()?;
    let relations = plan.relations.as_ref().map_or(J::Null, |change| {
        J::obj([
            ("actor", J::str(&change.actor)),
            ("reason", optional(change.reason.as_ref())),
            ("seen_at", J::Int(change.seen_at)),
            ("units", list(&change.units, unit)),
            ("added", list(&change.added, |edge| {
                let mut named: Vec<J> = [&edge.id.0, &edge.source.0, &edge.label].map(J::str).into();
                named.extend(match &edge.target {
                    End::Unit(target) => [J::str(&target.0), J::Null, J::Null],
                    End::Page { page, page_ref } => [J::Null, J::str(page.as_str()), optional(page_ref.as_ref())],
                });
                J::Arr(named)
            })),
            ("retired", list(&change.retired, |old| {
                J::Arr(vec![J::str(&old.id.0), optional(old.successor.as_ref().map(|id| &id.0))])
            })),
            ("seen", list(&change.seen, |unit| J::str(&unit.0))),
        ])
    });
    Ok(J::obj([
        ("operation", J::str(&plan.operation)),
        ("entities", J::str(&plan.entities)),
        ("collection_free", J::Bool(plan.collection_free)),
        ("writes", J::Arr(writes)),
        ("meta", list(&plan.meta, |(key, value)| J::Arr(vec![J::str(key), J::str(value)]))),
        ("reads", list(&plan.reads, |(page, base)| {
            J::Arr(vec![J::str(page.as_str()), J::Int(base.revision), J::str(&base.sha256)])
        })),
        ("relations", relations),
        ("landings", list(&plan.landings, |landing| {
            J::Arr(vec![unit(&landing.unit), list(&landing.old_refs, |old| J::str(old))])
        })),
    ]))
}

fn planned(capture: &Path) -> Result<J, Refusal> {
    let call: Value = serde_json::from_slice(&std::fs::read(capture).expect("the capture")).expect("a capture is JSON");
    let mut store = Connection::open(capture.with_extension("sqlite"))?;
    let request = request(&call);
    let answer = |made: Plan, store: &Connection| -> Result<J, Refusal> {
        let records = made.records.map_or(Ok(J::Null), |stage| stage.run(store, &Turn { revision: 0, at_ns: 0 }))?;
        Ok((made.finish)(&Committed { revision: 0, records }))
    };
    let decide = |store: &Connection| match request.command {
        Command::AddObservation => super::observed(&request, store),
        Command::CreateNote => super::create::plan(&request, store),
        Command::EditNote => super::changed(&request, store),
        other => unreachable!("no plan for {other:?}"),
    };
    let made = decide(&store)?;
    let (said, intents, governed) = (plan(&made, &store)?, made.intents.clone(), optional(made.governed.as_ref()));
    let told = answer(made, &store)?;
    // The same save, with a commit to each collection between its decision and its turn.
    let made = decide(&store)?;
    let other = store.transaction()?;
    other.execute("UPDATE collections SET audit_head = 'another', updated_txn = updated_txn + 1", [])?;
    let late = answer(made, &other)?;
    Ok(J::obj([
        ("plan", said),
        ("terminal", told),
        ("late", late),
        ("intents", J::Arr(intents)),
        ("governed", governed),
    ]))
}

/// The file of texts with links, and the vault's names and layout.
const LINKS: &str = "EVERMATTER_NOTE_LINKS";

#[test]
#[ignore = "native/test_note_links.py gives the texts and runs it"]
fn write_the_links() {
    let file = PathBuf::from(std::env::var_os(LINKS).expect("the file of texts"));
    let given: Value = serde_json::from_slice(&std::fs::read(&file).expect("the texts")).expect("the texts are JSON");
    let layout = Layout::deserialize(&given["layout"]).expect("a layout");
    let editor = Editor::deserialize(&given["editor"]).expect("an editor");
    let store = Connection::open(file.with_extension("sqlite")).expect("the names");
    let names = Names::over(&store).expect("the names");
    let made = given["texts"].as_array().expect("texts").iter().map(|text| {
        match written(text.as_str().expect("a text"), &names, &layout, &editor) {
            Ok(made) => J::Arr(vec![J::Str(made.text), J::Arr(made.warnings.into_iter().map(J::Str).collect())]),
            Err(refusal) => J::str(refusal.as_str()),
        }
    });
    std::fs::write(file.with_extension("made"), dumps(&J::Arr(made.collect()), UNICODE_COMPACT)).expect("the answer");
}

/// The file of texts and pages, and what the collections declare.
const ROUTES: &str = "EVERMATTER_NOTE_ROUTES";

#[test]
#[ignore = "native/test_note_routing.py gives the pages and runs it"]
fn route_the_pages() {
    let file = PathBuf::from(std::env::var_os(ROUTES).expect("the file of pages"));
    let given: Value = serde_json::from_slice(&std::fs::read(&file).expect("the pages")).expect("the pages are JSON");
    let store = Connection::open(file.with_extension("sqlite")).expect("the rows");
    let unicode = Some(Version::deserialize(&given["unicode"]).expect("a version that the engine has the tables of"));
    let mut words = Words::deserialize(&given["routing"]["words"]).expect("the word lists");
    words.unicode = unicode;
    let read = |text: &Value| -> Result<J, Refusal> {
        let text = text.as_str().expect("a text");
        let terms = words.terms([text])?.into_iter().map(J::Str).collect();
        Ok(J::Arr(vec![J::Arr(terms), J::Str(words.value(text)?)]))
    };
    let mut routing = Routing::deserialize(&given["routing"]).expect("the declarations");
    routing.words.unicode = unicode;
    let route = |page: &Value| -> Result<J, Refusal> {
        let written: Vec<String> = Vec::deserialize(&page["words"]).expect("words");
        let stated = page["facets"].as_object().expect("facets").iter();
        let stated = stated.map(|(key, values)| (key.as_str(), Vec::deserialize(values).expect("values")));
        let (found, _) = routing.find(&store, written.iter().map(String::as_str), stated)?;
        Ok(found.map_or(J::Null, |found| routing.answer(&found)))
    };
    let all = |name: &str, made: &dyn Fn(&Value) -> Result<J, Refusal>| {
        let given = given[name].as_array().expect("a list").iter();
        J::Arr(given.map(|each| made(each).unwrap_or_else(|refusal| J::str(refusal.as_str()))).collect())
    };
    let made = J::obj([("texts", all("texts", &read)), ("pages", all("pages", &route))]);
    std::fs::write(file.with_extension("made"), dumps(&made, UNICODE_COMPACT)).expect("the answer");
}

/// The file of pages in which people write too, and what goes into each.
const HAND_WRITTEN: &str = "EVERMATTER_HAND_WRITTEN";

#[test]
#[ignore = "native/test_hand_written_text.py gives the pages and runs it"]
fn write_into_the_pages() {
    let file = PathBuf::from(std::env::var_os(HAND_WRITTEN).expect("the file of pages"));
    let given: Value = serde_json::from_slice(&std::fs::read(&file).expect("the pages")).expect("the pages are JSON");
    let text = |value: &Value| value.as_str().expect("a text").to_owned();
    let section = |case: &Value| {
        let position = Position::deserialize(&case["position"]).expect("a position");
        let is_made = case["is_made"] == true;
        sectioned(&text(&case["body"]), &text(&case["heading"]), position, is_made, &text(&case["content"])).map(J::Str)
    };
    let index = |case: &Value| {
        let mut edits = vec![SharedEdit::Recent { section: text(&given["recent"]), line: text(&case["line"]) }];
        edits.extend(match case["kind"].as_str() {
            Some("note") => ["Notes", "Notes (insight)"].map(|row| SharedEdit::Count { row: row.into() }).into(),
            Some(_) => vec![SharedEdit::Counted { row: "Sources".into(), value: "4 (letter: 3, web: 1)".into() }],
            None => Vec::new(),
        });
        let mut trim = None;
        let made = apply(&edits, text(&case["text"]).as_bytes(), &mut trim)?;
        let made = std::str::from_utf8(made.bytes()).expect("a page is text").to_owned();
        Ok(J::obj([("text", J::Str(made)), ("trim", trim.map_or(J::Null, J::Str))]))
    };
    let all = |name: &str, made: &dyn Fn(&Value) -> Result<J, Refusal>| {
        let cases = given[name].as_array().map_or(&[][..], Vec::as_slice).iter();
        let refused = |refusal: Refusal| J::obj([("refused", J::str(refusal.as_str()))]);
        J::Arr(cases.map(|case| made(case).unwrap_or_else(refused)).collect())
    };
    let made = J::obj([("sections", all("sections", &section)), ("indexes", all("indexes", &index))]);
    std::fs::write(file.with_extension("made"), dumps(&made, UNICODE_COMPACT)).expect("the answer");
}

#[test]
#[ignore = "native/test_note_plans.py records the calls and runs it"]
fn plan_the_captures() {
    let folder = PathBuf::from(std::env::var_os(CAPTURES).expect("the folder of captures"));
    let captures = std::fs::read_dir(folder).expect("the folder").map(|entry| entry.expect("an entry").path());
    let captures = captures.filter(|path| path.extension().is_some_and(|end| end == "json"));
    for capture in captures {
        eprintln!("{}", capture.file_stem().expect("a name").to_string_lossy());
        let made = planned(&capture).unwrap_or_else(|refusal| J::obj([("refused", J::str(refusal.as_str()))]));
        std::fs::write(capture.with_extension("made"), dumps(&made, UNICODE_COMPACT)).expect("the answer is written");
    }
}
