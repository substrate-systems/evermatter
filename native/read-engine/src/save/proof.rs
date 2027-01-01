//! A proof's way into the transaction. `write_conformance.planned` hands it a plan that Python made, for a commit
//! beside Python's own (`native/test_save_commit.py`) or one that dies at a point of the transaction.

use std::fs::File;
use std::io::Write as _;
use std::os::fd::FromRawFd;
use std::path::PathBuf;
use std::sync::{Arc, OnceLock};
use std::time::Instant;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{json, Map, Value};

use super::bin::{Bin, SideFile, Way};
use super::lease::{Grant, Leases};
use super::permission::{Admitted, MAY_WRITE};
use super::plan::{Base, Bytes, Plan, Write};
use super::token::Token;
use super::txn::{self, Order, Point};
use super::{Command, Decision, Refusal, Timings};
use crate::derive::inputs::Inputs;
use crate::edge::text::history::{Affected, Change, HistoryEntry};
use crate::edge::text::prepared::Prepared;
use crate::edge::text::relocated::{Entry, Relocated, SelfLink};
use crate::edge::text::{Body, Gain, SharedEdit};
use crate::json::J;
use crate::model::{
    End, HistoryId, Landing, PageRef, Placement, Relation, RelationChange, RelationId, Retirement, Unit, UnitId,
};
use crate::protocol::StoreRef;
use crate::store::STORE_FILE;

#[derive(Deserialize)]
struct Proof {
    token: Token,
    command: Command,
    args: Value,
    turn_ns: Option<i64>,
    /// Where the process dies, or stops until the next line of its input: `late` before the boundary, `held` after
    /// the outcome row. It sleeps past the turn's time at `underived`, before the derived rows, and at `overrun`, once
    /// the files have their names. Any other name lets the save end.
    point: String,
    operation: String,
    entities: String,
    collection_free: bool,
    writes: Vec<Written>,
    reads: Vec<(String, i64, String)>,
    #[serde(default)]
    relations: Option<Related>,
    #[serde(default)]
    landings: Vec<(Located, Vec<String>)>,
    meta: Vec<(String, String)>,
    inputs: Inputs,
    terminal: Value,
    /// Whether the plan can be made again when another writer came first. It then holds as it stands.
    #[serde(default)]
    again: bool,
    /// The same save as another plan, which the turn makes because the store moved after the first one.
    #[serde(default)]
    anew: Option<Value>,
    /// A save of a row, which the core plans itself. Nothing else of the plan then counts.
    #[serde(default)]
    row: Option<Value>,
}

/// A change of one page as Python planned it, its text as Python wrote it.
#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Written {
    Create { page: String, text: String },
    Replace { page: String, base: (i64, String), text: String, kept_by: String },
    State { page: String, base: Option<(i64, String)>, text: String },
    Prepared { page: String, base: Option<(i64, String)>, fields: Map<String, Value>, covers: Vec<String> },
    Shared { page: String, edits: Vec<Edit> },
    Anchors { page: String, base: (i64, String), gains: Vec<(usize, String)> },
    Superseded { page: String, base: (i64, String), by: String, link: String, second: String },
    History(Kept),
    /// `lineage` is what the entry of the old path says besides it, and `links` names the page's links to itself, each at
    /// its byte.
    Moved {
        page: String,
        base: (i64, String),
        to: String,
        linked_from: Option<Vec<String>>,
        links: Vec<(usize, String)>,
        lineage: Option<Lineage>,
        #[serde(default)]
        side: Option<Beside>,
    },
    /// A file, with its text or with the path where it is staged.
    Original { page: String, stage: PathBuf, text: Option<String>, staged: Option<PathBuf>, sha256: String, size: u64 },
}

/// The side file of a page in the bin: the bin's folder and what a side file's name ends with, the file's path and text,
/// and either the temporary that holds it or what the store has recorded of it.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Beside {
    folder: String,
    suffix: String,
    page: String,
    text: String,
    claims: String,
    way: On,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum On {
    Placed(String),
    Dropped(i64, String),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Lineage {
    operation: Option<String>,
}

#[derive(Deserialize)]
#[serde(tag = "edit", rename_all = "snake_case")]
enum Edit {
    Log { heading: String, text: String },
    Recent { section: String, line: String },
    Capture { section: String, line: String },
    Counted { row: String, value: String },
    Heading { heading: String },
}

#[derive(Deserialize)]
struct Kept {
    of: String,
    folder: String,
    memory: String,
    transition: String,
    at: String,
    operation: String,
    after_sha256: String,
    units: Vec<(String, Option<String>, Option<String>)>,
    reason: Option<String>,
    audience: String,
    surface: String,
    binding: Value,
    release: String,
    source: String,
}

/// A unit's id, page path, anchor and page reference.
type Located = (String, String, String, Option<String>);

#[derive(Deserialize)]
struct Related {
    actor: String,
    reason: Option<String>,
    units: Vec<Located>,
    /// A relation's id, source, label and target: a unit, or a page's path and reference.
    added: Vec<(String, String, String, Option<String>, Option<String>, Option<String>)>,
    retired: Vec<(String, Option<String>)>,
    seen: Vec<String>,
    seen_at: i64,
}

static POINT: OnceLock<String> = OnceLock::new();
static ANSWERS: OnceLock<File> = OnceLock::new();

/// Let the first save of this process that gets to `point` end the process there.
pub fn die_at(point: String) {
    POINT.set(point).expect("one point for a process");
}

/// Die here, or stop here, when the proof said so.
pub fn reached(point: &'static str) {
    let Some(asked) = POINT.get() else { return };
    if asked == point {
        // SAFETY: the process ends itself, with no cleanup, as a crash would.
        unsafe { libc::kill(libc::getpid(), libc::SIGKILL) };
    }
    if (asked.as_str(), point) == ("late", "journal") || (asked.as_str(), point) == ("held", "after") {
        answer(&json!(asked));
        let _ = std::io::stdin().read_line(&mut String::new());
    }
    if matches!((asked.as_str(), point), ("overrun", "placed") | ("underived", "pages")) {
        std::thread::sleep(super::txn::HOLD + std::time::Duration::from_millis(20));
    }
}

fn answer(said: &Value) {
    let mut answers = ANSWERS.get().expect("the descriptor for answers");
    answers.write_all(format!("{said}\n").as_bytes()).expect("the parent reads the answers");
}

/// Python already admitted the plan in this transaction fixture. The parent still has to place its files.
fn placed(question: &Value, until: Instant) -> Option<Map<String, Value>> {
    if question["op"] == MAY_WRITE {
        let mut reply = question.as_object()?.clone();
        reply.insert("allowed".into(), question["targets"].clone());
        return Some(reply);
    }
    if question["moves"].as_array().is_none_or(Vec::is_empty) {
        if POINT.get().is_some_and(|point| point == "unconfirmed") {
            return None;
        }
        let mut reply = question.as_object()?.clone();
        // A save that ran out of time before its rows were derived has no question left.
        reply.insert("holds".into(), Value::Bool(POINT.get().is_none_or(|point| point != "underived")));
        return Some(reply);
    }
    answer(question);
    let mut said = String::new();
    std::io::stdin().read_line(&mut said).ok()?;
    if Instant::now() > until { None } else { serde_json::from_str(&said).ok() }
}

fn page(path: String) -> PageRef {
    PageRef::new(path).expect("a store path")
}

fn base((revision, sha256): (i64, String)) -> Base {
    Base { revision, sha256 }
}

fn j(value: &Value) -> J {
    match value {
        Value::Null => J::Null,
        Value::Bool(value) => J::Bool(*value),
        Value::Number(number) => number.as_i64().map_or_else(|| J::Float(number.as_f64().unwrap()), J::Int),
        Value::String(text) => J::str(text),
        Value::Array(items) => J::Arr(items.iter().map(j).collect()),
        Value::Object(fields) => J::Obj(fields.iter().map(|(key, value)| (key.clone(), j(value))).collect()),
    }
}

fn unit((id, path, anchor, page_ref): Located) -> Unit {
    Unit { id: UnitId(id), placements: vec![Placement { page: page(path), anchor, page_ref }] }
}

fn relations(change: Related) -> RelationChange {
    let added = change.added.into_iter().map(|(id, source, label, unit, path, page_ref)| {
        let target = match unit {
            Some(unit) => End::Unit(UnitId(unit)),
            None => End::Page { page: page(path.expect("a relation's end")), page_ref },
        };
        Relation { id: RelationId(id), source: UnitId(source), label, target }
    });
    let retired = change.retired.into_iter();
    RelationChange {
        actor: change.actor,
        reason: change.reason,
        units: change.units.into_iter().map(unit).collect(),
        added: added.collect(),
        retired: retired.map(|(id, next)| Retirement { id: RelationId(id), successor: next.map(RelationId) }).collect(),
        seen: change.seen.into_iter().map(UnitId).collect(),
        seen_at: change.seen_at,
    }
}

fn beside(side: Beside) -> SideFile {
    let way = match side.way {
        On::Placed(temporary) => Way::Placed { temporary: page(temporary) },
        On::Dropped(revision, sha256) => Way::Dropped { base: Base { revision, sha256 }, home: None },
    };
    let bin = Bin { folder: side.folder, suffix: side.suffix };
    SideFile { bin, page: page(side.page), text: side.text, claims: side.claims, way }
}

fn write(written: Written) -> Write {
    match written {
        Written::Create { page: path, text } => Write::Create { page: page(path), plain: None, body: Body::whole(text) },
        Written::Replace { page: path, base: read, text, kept_by } => {
            Write::Replace { page: page(path), base: base(read), body: Body::whole(text), kept_by: HistoryId(kept_by) }
        }
        Written::State { page: path, base: read, text } => {
            Write::State { page: page(path), base: read.map(base), body: Body::whole(text) }
        }
        Written::Prepared { page: path, base: read, fields, covers } => {
            let record = Prepared::new(fields, covers.into_iter().map(page).collect());
            Write::Prepared { page: page(path), base: read.map(base), record }
        }
        Written::Original { page: path, stage, text, staged, sha256, size } => {
            let bytes = match (text, staged) {
                (Some(text), None) => Bytes::Here(Body::whole(text)),
                (None, Some(path)) => Bytes::Staged(path),
                _ => panic!("a file has its text or its path"),
            };
            Write::Original { page: page(path), stage, bytes, sha256, size }
        }
        Written::Shared { page: path, edits } => {
            let edits = edits.into_iter().map(|edit| match edit {
                // Python's text names the dropped lines already.
                Edit::Log { heading, text } => SharedEdit::Log { heading, text, names_trim: false },
                Edit::Recent { section, line } => SharedEdit::Recent { section, line },
                Edit::Capture { section, line } => SharedEdit::Capture { section, asked: line.clone(), line },
                Edit::Counted { row, value } => SharedEdit::Counted { row, value },
                Edit::Heading { heading } => SharedEdit::Heading { heading, row: None },
            });
            Write::Shared { page: page(path), edits: edits.collect() }
        }
        Written::Anchors { page: path, base: read, gains } => {
            let gains = gains.into_iter().map(|(at, text)| Gain { at, text }).collect();
            Write::Anchors { page: page(path), base: base(read), gains }
        }
        Written::Superseded { page: path, base: read, by, link, second } => {
            Write::Superseded { page: page(path), base: base(read), by: page(by), link, second }
        }
        Written::Moved { page: path, base: read, to, linked_from, links, lineage, side } => {
            let links = links.into_iter().map(|(at, name)| SelfLink { at, name }).collect();
            let entry = lineage.map(|lineage| Entry { operation: lineage.operation });
            let linked_from = linked_from.map(|pages| pages.into_iter().map(page).collect());
            let text = Relocated { links, entry };
            Write::Moved { from: page(path), base: base(read), to: page(to), linked_from, text, side: side.map(beside) }
        }
        Written::History(kept) => {
            let units = kept.units.into_iter().map(|(unit_ref, before, after)| Affected { unit_ref, before, after });
            let change = Change {
                transition: HistoryId(kept.transition),
                of: page(kept.of),
                folder: page(kept.folder),
                memory: kept.memory,
                at: kept.at,
                operation: kept.operation,
                after_sha256: kept.after_sha256,
                units: units.collect(),
                reason: kept.reason,
                audience: kept.audience,
                surface: kept.surface,
                binding: j(&kept.binding),
                release: kept.release,
            };
            Write::History(HistoryEntry::keep(change, kept.source.as_bytes()).expect("an entry"))
        }
    }
}

/// The plan of Python, or the core's own one for a row, made from what `store` holds.
fn plan(proof: Proof, store: &Connection) -> Result<Plan, Refusal> {
    if let Some(row) = &proof.row {
        let request = crate::record::proof::request(row);
        let decide = super::decider(request.command).expect("a command of the core");
        let Decision::Commit(plan) = decide(&request, store)? else { panic!("a save of a row commits") };
        return Ok(*plan);
    }
    let terminal = j(&proof.terminal);
    Ok(Plan {
        operation: proof.operation,
        writes: proof.writes.into_iter().map(write).collect(),
        reads: proof.reads.into_iter().map(|(path, revision, sha256)| (page(path), base((revision, sha256)))).collect(),
        relations: proof.relations.map(relations),
        landings: proof.landings.into_iter().map(|(place, old_refs)| Landing { unit: unit(place), old_refs }).collect(),
        entities: proof.entities,
        meta: proof.meta,
        records: None,
        derived: Some(Arc::new(proof.inputs.checked().expect("inputs of this Python"))),
        collection_free: proof.collection_free,
        governed: None,
        intents: Vec::new(),
        finish: Box::new(move |_| terminal),
    })
}

/// Commit the plan in the file that `EVERMATTER_SAVE_PLAN` names, and say how it ended.
#[test]
#[ignore = "write_conformance.planned runs it with a plan"]
fn commit_a_plan() {
    let file = std::env::var("EVERMATTER_SAVE_PLAN").expect("the plan's file");
    let descriptor = std::env::var("EVERMATTER_SAVE_ANSWERS").expect("a descriptor").parse().expect("a number");
    // SAFETY: the parent opened this descriptor for this process, and nothing else here uses it.
    let _ = ANSWERS.set(unsafe { File::from_raw_fd(descriptor) });
    let mut frame: Value = serde_json::from_slice(&std::fs::read(file).unwrap()).unwrap();
    let grant: Grant = serde_json::from_value(frame["grant"].take()).unwrap();
    let store: StoreRef = serde_json::from_value(frame["store"].take()).unwrap();
    let looked_at = frame["save"].as_object_mut().and_then(|save| save.remove("looked_at")).and_then(|at| at.as_u64());
    let save = frame["save"].take();
    let mut proof: Proof = serde_json::from_value(save.clone()).unwrap();
    let _ = POINT.set(proof.point.clone());
    let leases = Leases::default();
    leases.take(0, grant).expect("the stand-in grant");

    let (token, command, args, turn_ns) = (proof.token.clone(), proof.command, proof.args.clone(), proof.turn_ns);
    let (anew, held) = (proof.anew.take(), Connection::open(store.root.join(STORE_FILE)).expect("the store"));
    if anew.is_some() {
        // A plan of an older store, as another writer's commit leaves it.
        held.execute_batch("CREATE TEMP TABLE store_mode AS SELECT id, revision - 1 AS revision FROM main.store_mode")
            .expect("an older point");
    }
    let anew = anew.or_else(|| proof.again.then_some(save));
    let order = Order {
        id: "proof",
        token: &token,
        command,
        args: &args,
        store: &store,
        leases: &leases,
        turn_ns,
        // The plan is Python's, and it holds as long as no page that it read has changed.
        planned_at: Point::of(&held).expect("its point"),
        looked_at,
        again: &|store| match &anew {
            Some(anew) => plan(serde_json::from_value(anew.clone()).expect("a plan"), store),
            None => Err(Refusal::Conflict),
        },
        governance: Some("proof"),
        ask: &placed,
    };
    let mut timings = Timings::default();
    let admitted = plan(proof, &held).and_then(|plan| Admitted::ask(&order, plan, Instant::now() + txn::HOLD));
    match admitted.and_then(|plan| txn::commit(&order, plan, &mut timings)) {
        Ok(saved) => answer(&json!({"revision": saved.revision, "timings": timings})),
        Err(refusal) => answer(&json!({"refused": refusal.as_str()})),
    }
}
