//! The transaction: one planned save, committed whole or not at all.
//!
//! The order is what makes a kill at any point safe. The journal keeps the old bytes before anything else. The first
//! statement claims T, so T can be saved once. Every row of the save, its outcome and its result share one COMMIT.
//! Just before it, the worker confirms the save and gives its files their names, and then the lease and the gate must
//! still stand. Locks belong to file descriptors, so they end with the process.
//!
//! The plan was made before the turn. Where another writer has changed the store since, the turn makes the plan anew
//! from its own transaction, so no part of a commit rests on what was read before it.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use rusqlite::config::DbConfig;
use rusqlite::{params, Connection, ErrorCode, OpenFlags, OptionalExtension, Transaction, TransactionBehavior};
use serde_json::{json, Map, Value};

use super::boundary::{self, Waiting};
use super::canonical::{self, Stamp};
use super::derived::{self, Known};
use super::journal::{self, Journal};
use super::lease::{Grant, Leases};
use super::original::Stages;
use super::permission::Admitted;
use super::plan::{Committed, Plan, Turn, Write};
use super::token::Token;
use super::{now_ns, rows, Command, Refusal, Timings};
use crate::derive::pyjson;
use crate::engine::thread_cpu_ms;
use crate::json::J;
use crate::pointer::{Folder, Pending};
use crate::protocol::{FileIdentity, Reason, StoreRef};
use crate::store::{hold_gate_under, PROGRESS_STEPS, STORE_FILE, STORE_SCHEMAS};

/// How long a save waits for its turn, and how long it may then keep every other writer out. Python makes a save that ends
/// here, so the others then wait for both.
const WAIT: Duration = Duration::from_millis(250);
pub(super) const HOLD: Duration = Duration::from_millis(750);
/// The tokens whose outcome and whose result stay however old the clock makes them, counted by the row numbers that
/// `store_meta` has given out since: a save takes two, a save of a page puts a third row back (`lineage::keep_naming`),
/// and each transaction of the records takes one more, Python's too, whose head hash is a new row
/// (`schema._TRIGGERS_V1`). A clock that jumped ahead makes every token old, and one that then comes back would find a
/// save without its outcome, which reads as a save that never landed.
const KEPT_ROWS: [(&str, i64); 2] = [(rows::OUTCOME, 6_000), (rows::RESULT, 600)];

/// The operation of the frame that asks the worker, and of the one that answers.
pub const CONFIRM: &str = "confirm";

/// Ask the worker about the plan or the commit. None when it does not answer until then, or is gone.
pub type Ask<'a> = dyn Fn(&Value, Instant) -> Option<Map<String, Value>> + 'a;

/// Who asks for the save, and under which right.
pub struct Order<'a> {
    pub id: &'a str,
    pub token: &'a Token,
    pub command: Command,
    pub args: &'a Value,
    pub store: &'a StoreRef,
    pub leases: &'a Leases,
    /// The clock of the commit's rows. None reads the machine's inside the turn.
    pub turn_ns: Option<i64>,
    /// The point of the store that the plan was made from, and the way to make it from another one.
    pub planned_at: Point,
    /// `Request::looked_at`.
    pub looked_at: Option<u64>,
    pub again: Again<'a>,
    /// `digests.governance` of the frame: the policy that the command decided under, for one that rests on it.
    pub governance: Option<&'a str>,
    pub ask: &'a Ask<'a>,
}

type Again<'a> = &'a dyn Fn(&Connection) -> Result<Plan, Refusal>;

/// How far the store's pages and its collections have come. Every commit that changes one of them moves it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Point {
    pages: i64,
    collections: Option<i64>,
}

impl Point {
    pub fn of(store: &Connection) -> Result<Point, Refusal> {
        let at = "SELECT revision, (SELECT CAST(value AS INTEGER) FROM store_meta WHERE key = 'commit_seq') \
                  FROM store_mode WHERE id = 1";
        Ok(store.query_row(at, [], |row| Ok(Point { pages: row.get(0)?, collections: row.get(1)? }))?)
    }
}

#[derive(Debug)]
pub struct Saved {
    pub revision: i64,
    pub terminal: J,
    pub intents: Vec<J>,
}

/// Where a proof ends the process, or stops it.
#[cfg(not(test))]
pub fn reached(_: &'static str) {}
#[cfg(test)]
pub use super::proof::reached;

/// Commit `plan` once under the order's token, or refuse it with nothing written.
pub(super) fn commit(order: &Order, admitted: Admitted, timings: &mut Timings) -> Result<Saved, Refusal> {
    let mut plan = admitted.take();
    let grant = order.leases.covering(order.store)?;
    let _gate = hold_gate_under(order.store, Some(grant.fencing_token))?;
    let mut store = open(order.store)?;
    let known = plan.derived.take().map(Known::of);
    let mut journal = Journal::begin(&grant.journal, order.token, order.command, order.args)?;
    let mut record = None;
    let mut stages = Stages::new(order.token);
    let saved = stages.fill(&plan).and_then(|()| keep(&store, &plan, &stages, &mut journal)).and_then(|()| {
        record = recorded(order, &grant, &plan)?;
        reached("journal");
        turn(order, &grant, plan, known, &mut store, &mut journal, &mut record, &mut stages, timings)
    });
    // A commit that may stand keeps its pending record, and Python finds out from the page.
    if let Some(record) = record.filter(|_| !matches!(saved, Ok(_) | Err(Refusal::CommitUnknown))) {
        record.withdraw();
    }
    // Python needs the lines to take the files back.
    if !matches!(saved, Ok(_) | Err(Refusal::CommitUnknown | Refusal::FilesUnsettled)) {
        journal.discard();
    }
    journal::prune(&grant.journal, &store, super::now_ms());
    saved
}

fn since(began: Instant) -> f64 {
    began.elapsed().as_secs_f64() * 1000.0
}

/// Write the present bytes of every page that the plan changes to the journal, and what each of its files will be.
fn keep(store: &Connection, plan: &Plan, stages: &Stages, journal: &mut Journal) -> Result<(), Refusal> {
    stages.note(&plan.writes, journal)?;
    for write in plan.writes.iter().filter(|write| !write.is_file()) {
        if let Some(held) = canonical::stored(store, write.held_at())? {
            journal.keep(write.held_at(), &held)?;
        }
    }
    journal.sync()
}

/// Store what takes the plan's pointer write back, pending until the commit.
fn recorded(order: &Order, grant: &Grant, plan: &Plan) -> Result<Option<Pending>, Refusal> {
    let Some(record) = plan.writes.iter().find_map(Write::record) else { return Ok(None) };
    let folder = grant.pointer_writes.as_deref().ok_or(Refusal::Journal)?;
    let begun = Folder::open(folder).and_then(|folder| folder.begin(record, order.turn_ns.unwrap_or_else(now_ns)));
    Ok(Some(begun.map_err(|_| Refusal::Journal)?))
}

#[allow(clippy::too_many_arguments)]
fn turn(
    order: &Order, grant: &Grant, mut plan: Plan, mut known: Option<Known>, store: &mut Connection, journal: &mut Journal,
    record: &mut Option<Pending>, stages: &mut Stages, timings: &mut Timings,
) -> Result<Saved, Refusal> {
    let asked = Instant::now();
    let until = asked + WAIT;
    let waiting = Waiting::raise(&grant.boundary.waiters);
    let boundary = boundary::take(&grant.boundary, until)?;
    reached("boundary");
    // Before any work of the turn: a save that waited behind another one would do all of it in vain.
    if order.looked_at.is_some_and(|looked_at| boundary::generation(&grant.boundary.generation) != Some(looked_at)) {
        return Err(Refusal::LookedBefore);
    }
    store.busy_timeout(until.saturating_duration_since(Instant::now()).max(Duration::from_millis(1)))?;
    let stop = watched(store)?;
    let tx = store.transaction_with_behavior(TransactionBehavior::Immediate).map_err(|error| {
        match error.sqlite_error_code() {
            Some(ErrorCode::DatabaseBusy | ErrorCode::DatabaseLocked) => Refusal::TurnBusy,
            _ => error.into(),
        }
    })?;
    drop(waiting);
    let (began, spent) = (Instant::now(), thread_cpu_ms());
    timings.wait_ms = (began - asked).as_secs_f64() * 1000.0;

    reached("before");
    outcome(&tx, order.token)?;
    reached("after");
    let revision = admitted(&tx, order.store)?;
    // The journal is behind when the plan is another one, or when a page that every save shares has moved.
    let mut moved = Point::of(&tx)? != order.planned_at;
    if moved {
        let next = within(&stop, began + HOLD, || (order.again)(&tx))?;
        plan = Admitted::ask(order, next, began + HOLD)?.take();
        known = plan.derived.take().map(Known::of);
        journal.anew()?;
        // The record of the new plan has the same name and other places.
        record.take().map(Pending::withdraw);
        *record = recorded(order, grant, &plan)?;
        stages.fill(&plan)?;
        stages.note(&plan.writes, journal)?;
    }
    // Asked of the plan that is committed, in the transaction that commits it: a removal can end between the two.
    if (order.command.files_a_source() || plan.writes.iter().any(Write::is_file)) && removed(&tx)? {
        return Err(Refusal::SourcesRemoved);
    }
    let images = canonical::images(&tx, &plan)?;
    for image in &images {
        if let Some(before) = &image.before {
            moved |= journal.keep(image.from.as_ref().unwrap_or(&image.page), before)?;
        }
    }
    if moved {
        journal.sync()?;
    }

    super::moved::linked(&tx, &plan, known.as_ref().map(Known::layout))?;

    let now = order.turn_ns.unwrap_or_else(now_ns);
    let is_stored = |write: &Write| !matches!(write, Write::Beside { .. });
    let moves = plan.writes.iter().any(is_stored) || plan.relations.is_some();
    let turn = Turn { revision: revision + i64::from(moves), at_ns: now };
    let records = plan.records.take().map_or(Ok(J::Null), |stage| stage.run(&tx, &turn))?;
    if moves {
        let stamp = stamp(&tx, &turn)?;
        canonical::write(&tx, &plan, &images, &stamp, known.as_ref().map(Known::unicode))?;
        reached("pages");
        tx.execute("UPDATE store_mode SET revision = ?1 WHERE id = 1", [turn.revision])?;
        if let Some(known) = known {
            let derives = Instant::now();
            let moved = super::moved::paths(&images);
            within(&stop, began + HOLD, || {
                derived::write(&tx, known, turn.revision, moved, super::bin::placed(&plan).is_some())?;
                if let Some(moved) = moved {
                    super::bin::derived(&tx, &plan, moved)?;
                    super::moved::reproject(&tx, moved, &stamp)?;
                }
                Ok(())
            })?;
            timings.derive_ms = since(derives);
        }
    }
    for (key, value) in &plan.meta {
        set(&tx, key, value)?;
    }
    count(&tx, moves, plan.collection_free)?;
    let terminal = (plan.finish)(&Committed { revision: turn.revision, records });
    // The door follows a commit by its pages: their heat, the report on their rows, and what a new page is asked once.
    // A file has none of these, and Python's batch leaves it out of all three.
    // The due state and the observations follow the governed page alone, once for each save.
    let named = |of: fn(&Write) -> bool| {
        J::Arr(plan.writes.iter().filter(|write| of(write)).map(|write| J::str(write.page().as_str())).collect())
    };
    // A page that went to the bin is gone for every reader, so it is only one that moved.
    // A file is no page.
    let is_read = |write: &Write| match write {
        Write::Moved { side: Some(side), .. } => !side.is_placed(),
        write => !write.is_file(),
    };
    let mut pages = vec![
        ("wrote", named(is_read)),
        ("created", named(|write| matches!(write, Write::Create { .. }))),
        ("governed", plan.governed.take().map_or(J::Null, J::Str)),
    ];
    // Such a page has no row in the trail of this revision, and the audit looks for none.
    if plan.writes.iter().any(|write| matches!(write, Write::Kept { .. })) {
        pages.push(("kept", named(|write| matches!(write, Write::Kept { .. }))));
    }
    if let Some((from, to)) = super::moved::paths(&images) {
        pages.push(("moved", J::Arr(vec![J::Arr(vec![J::str(from), J::str(to)])])));
    }
    plan.intents.push(J::obj(pages));
    let kept = J::obj([
        ("terminal", terminal.clone()),
        ("intents", J::Arr(plan.intents.clone())),
        ("revision", J::Int(turn.revision)),
    ]);
    let result = format!("{}{}", rows::RESULT, order.token.as_str());
    set(&tx, &result, &pyjson::dumps(&kept, pyjson::DEFAULT))?;
    forget(&tx, now)?;

    let files = stages.moves(&plan.writes);
    if !files.is_empty() {
        reached("placing");
    }
    confirmed(order, grant, &files, began + HOLD)?;
    reached("placed");
    let still = || {
        if order.leases.covering(order.store)?.fencing_token != grant.fencing_token {
            return Err(Refusal::NoLease);
        }
        let gate = hold_gate_under(order.store, Some(grant.fencing_token))?;
        if began.elapsed() > HOLD { Err(Reason::Deadline.into()) } else { Ok(gate) }
    };
    let _still_open = still().map_err(|refusal| if files.is_empty() { refusal } else { Refusal::FilesUnsettled })?;
    reached("whole");
    // A failed COMMIT may stand, and then its files are the save's.
    tx.commit().map_err(|_| Refusal::CommitUnknown)?;
    reached("committed");
    boundary.advance(&grant.boundary.generation);
    reached("advanced");
    if let Some(record) = record.take() {
        record.publish();
        reached("published");
    }
    drop(boundary);
    timings.turn_ms = since(began);
    timings.turn_cpu_ms = thread_cpu_ms() - spent;
    Ok(Saved { revision: turn.revision, terminal, intents: plan.intents })
}

/// The outcome of a `work` that the turn does until `at`, or a refusal once the turn has taken its time. SQLite may have
/// taken the transaction back by then, so nothing may follow that refusal. A work of short statements is not stopped on
/// its way, and what it ends with too late is refused all the same, before the worker places a file.
fn within<T>(stop: &Stop, at: Instant, work: impl FnOnce() -> Result<T, Refusal>) -> Result<T, Refusal> {
    let set = |at| *stop.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = at;
    set(Some(at));
    let done = work();
    let is_late = passed(stop);
    set(None);
    if is_late { Err(Reason::Deadline.into()) } else { done }
}

/// When the turn's connection stops the statement that it runs. None outside `within`, so that no COMMIT is stopped.
type Stop = Arc<Mutex<Option<Instant>>>;

fn watched(store: &mut Connection) -> Result<Stop, Refusal> {
    let stop = Stop::default();
    let at = stop.clone();
    store.progress_handler(PROGRESS_STEPS, Some(move || passed(&at)))?;
    Ok(stop)
}

fn passed(stop: &Stop) -> bool {
    stop.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).is_some_and(|at| Instant::now() > at)
}

/// A write connection for one save. Python is the store's only checkpointer, so this one moves no page from the WAL.
fn open(store: &StoreRef) -> Result<Connection, Refusal> {
    let file = store.root.join(STORE_FILE);
    let connection =
        Connection::open_with_flags(&file, OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX)?;
    connection.set_db_config(DbConfig::SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, true)?;
    connection.set_prepared_statement_cache_capacity(derived::STATEMENTS);
    // The pragmas of Python's writer (`connection.open_writer`).
    connection.execute_batch(
        "PRAGMA wal_autocheckpoint = 0; PRAGMA synchronous = FULL; PRAGMA foreign_keys = ON; \
         PRAGMA recursive_triggers = ON;",
    )?;
    let journal: String = connection.query_row("PRAGMA journal_mode", [], |row| row.get(0))?;
    // Asked only here, once the mode was read from the file: asked before the open, it would hold for a file that may be
    // another one by now.
    let granted = store.files.get(std::path::Path::new(STORE_FILE));
    if journal != "wal" || granted.is_none() || FileIdentity::of(&file).as_ref() != granted {
        return Err(Reason::IdentityMismatch.into());
    }
    Ok(connection)
}

/// Claim T with the transaction's first row.
fn outcome(tx: &Transaction, token: &Token) -> Result<(), Refusal> {
    let key = format!("{}{}", rows::OUTCOME, token.as_str());
    let claimed = "INSERT INTO store_meta(key, value) VALUES (?1, ?2) ON CONFLICT(key) DO NOTHING";
    if tx.execute(claimed, [key.as_str(), rows::SAVED])? == 1 { Ok(()) } else { Err(Refusal::TokenUsed) }
}

/// The store's revision, once the store is the one that was granted, in a form that this engine writes, and in use.
fn admitted(tx: &Transaction, store: &StoreRef) -> Result<i64, Refusal> {
    let meta = |key: &str| -> Result<Option<String>, Refusal> {
        Ok(tx.query_row("SELECT value FROM store_meta WHERE key = ?1", [key], |row| row.get(0)).optional()?)
    };
    if meta("store_id")?.as_ref() != Some(&store.store_id) || meta("instance_id")?.as_ref() != Some(&store.instance_id)
    {
        return Err(Reason::IdentityMismatch.into());
    }
    if !meta("schema_version")?.is_some_and(|schema| STORE_SCHEMAS.contains(&schema.as_str())) {
        return Err(Reason::StoreSchema.into());
    }
    unfenced(tx)?;
    let (mode, revision): (String, i64) =
        tx.query_row("SELECT mode, revision FROM store_mode WHERE id = 1", [], |row| Ok((row.get(0)?, row.get(1)?)))?;
    if mode == "store" { Ok(revision) } else { Err(Reason::FileMode.into()) }
}

/// The rows of `store_meta` by which Python's writer refuses every save, each with the value that does it: a replica
/// that diverged, a view that another copy of the store wrote, the owner's rollback of the collections, and a create, a
/// migration or an export that owns the store until it ends. A create that adds a collection to a store in use stops no
/// other save (`authority.routine_create`). `native/test_save_commit.py` sets each of them and asks both writers, and it
/// fails when Python asks for a row that neither this list nor the test knows.
const FENCES: [(&str, &str); 4] = [
    ("replica_divergence", "TRUE"),
    ("diverged", "value = '1'"),
    ("records_summary_disabled", "TRUE"),
    (
        "pending_collection_create",
        "json_extract(value, '$.version') IS NOT 1 OR json_extract(value, '$.expected_marker') IS NULL \
         OR json_extract(value, '$.supersedes') IS NOT NULL",
    ),
];

fn unfenced(store: &Connection) -> Result<(), Refusal> {
    for (key, forbids) in FENCES {
        let stands = format!("SELECT EXISTS(SELECT 1 FROM store_meta WHERE key = ?1 AND ({forbids}))");
        if store.query_row(&stands, [key], |row| row.get(0))? {
            return Err(Refusal::StoreDiverged);
        }
    }
    Ok(())
}

/// Whether the store names a Source that its owner removed for good. Only Python knows such a Source by its keys, and
/// forgets one that the owner saves again on purpose, so one row leaves every save of a Source to it. A store has the
/// table once its release can remove a Source.
fn removed(store: &Connection) -> Result<bool, Refusal> {
    let holds = |ask: &str| store.query_row(ask, [], |row| row.get::<_, bool>(0));
    Ok(holds("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'store_removals')")?
        && holds("SELECT EXISTS(SELECT 1 FROM store_removals)")?)
}

fn stamp(tx: &Connection, turn: &Turn) -> Result<Stamp, Refusal> {
    let at = "SELECT strftime('%Y-%m-%dT%H:%M:%SZ', ?1, 'unixepoch')";
    let at = tx.query_row(at, [turn.at_ns.div_euclid(1_000_000_000)], |row| row.get(0))?;
    Ok(Stamp { revision: turn.revision, at_ns: turn.at_ns, at })
}

/// Have the worker confirm what this process cannot see, as Python's writer asks inside its own transaction: that no
/// other machine took the lease (`validate_fencing_token`), and that the policy is still the one that the command
/// decided under (`recheck_selected`). Even a local lease needs the policy check.
///
/// The worker gives the files their names once it has confirmed the save, and says how much of them it placed. Every
/// other writer waits meanwhile, so the question names what is left of the turn's time. A worker that does not say that
/// it placed nothing may have placed something, also when its answer never came.
fn confirmed(order: &Order, grant: &Grant, files: &[Value], until: Instant) -> Result<(), Refusal> {
    if order.governance.is_none() {
        return Err(Reason::Governance.into());
    }
    let question = json!({
        "id": order.id, "op": CONFIRM, "token": order.token.as_str(), "fencing_token": grant.fencing_token,
        "governance": order.governance, "moves": files,
        "within_ms": until.saturating_duration_since(Instant::now()).as_millis() as u64,
    });
    let unsaid = if files.is_empty() { Reason::Deadline.into() } else { Refusal::FilesUnsettled };
    let answer = (order.ask)(&question, until).ok_or(unsaid)?;
    let said = |field: &str| answer.get(field).and_then(Value::as_str);
    let is_same = ["id", "op", "token"].iter().all(|field| answer.get(*field) == question.get(*field));
    let is_unplaced = files.is_empty() || is_same && said("placed") == Some("none");
    let refusal = if !is_same || answer.get("holds") != Some(&Value::Bool(true)) {
        Refusal::NoLease
    } else if order.governance.is_some_and(|read| said("governance") != Some(read)) {
        Refusal::Conflict
    } else if files.is_empty() || said("placed") == Some("all") {
        return Ok(());
    } else {
        match said("refused") {
            Some("conflict") => Refusal::Conflict,
            Some("case_twin") => Refusal::CaseTwin,
            Some("deadline") => Reason::Deadline.into(),
            Some("args_unported") => Reason::ArgsUnported.into(),
            Some("bad_frame") => Reason::BadFrame.into(),
            _ => Reason::StoreError.into(),
        }
    };
    Err(if is_unplaced { refusal } else { Refusal::FilesUnsettled })
}

fn set(tx: &Transaction, key: &str, value: &str) -> Result<(), Refusal> {
    let set = "INSERT INTO store_meta(key, value) VALUES (?1, ?2) ON CONFLICT(key) DO UPDATE SET value = excluded.value";
    tx.execute(set, [key, value])?;
    Ok(())
}

/// The core's own counts, which Python's caches follow (`core_witness`). It reads the first two together or not at all.
fn count(tx: &Transaction, moves: bool, collection_free: bool) -> Result<(), Refusal> {
    let add = "INSERT INTO store_meta(key, value) VALUES (?1, CAST(?2 AS TEXT)) \
               ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + ?2 AS TEXT)";
    tx.execute(add, params![rows::COMMITS, 1])?;
    tx.execute(add, params![rows::REVISIONS, i64::from(moves)])?;
    if !collection_free {
        let made: String =
            tx.query_row("SELECT value FROM store_meta WHERE key = ?1", [rows::COMMITS], |row| row.get(0))?;
        set(tx, rows::MIXED, &made)?;
    }
    Ok(())
}

/// Drop the outcomes and results of tokens that no claim settles from any more.
fn forget(tx: &Connection, now: i64) -> Result<(), Refusal> {
    let expired = Token::expired_below(now.unsigned_abs() / 1_000_000);
    for (prefix, kept) in KEPT_ROWS {
        // The row of a token that is set again keeps its number, so a higher one is a later token.
        let old = "DELETE FROM store_meta WHERE key >= ?1 AND key < ?2 \
                   AND rowid <= (SELECT MAX(rowid) FROM store_meta) - ?3";
        tx.execute(old, params![prefix, format!("{prefix}{expired}"), kept])?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::edge::text::Body;
    use crate::model::PageRef;
    use crate::protocol::GateRef;

    #[test]
    fn a_plan_needs_every_target_under_its_own_policy() {
        let store: StoreRef = serde_json::from_value(json!({
            "root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {},
        })).unwrap();
        let token = Token::try_from("0188c4a0b0007abc8def012345678901".to_owned()).unwrap();
        let leases = Leases::default();
        let check = |writes: Vec<Write>, change: Value| {
            let ask = |question: &Value, _: Instant| {
                assert_eq!(question["targets"], json!([
                    {"kind": "page", "path": "Notes/Log.md"}, {"kind": "folder", "path": "Notes"},
                ]));
                let mut answer = question.as_object()?.clone();
                answer.insert("allowed".into(), question["targets"].clone());
                answer.extend(change.as_object()?.clone());
                Some(answer)
            };
            let order = Order {
                id: "s1", token: &token, command: Command::AddObservation, args: &Value::Null, store: &store, leases: &leases,
                turn_ns: None, looked_at: None, planned_at: Point { pages: 1, collections: None },
                again: &|_| Err(Refusal::Conflict),
                governance: Some("p"), ask: &ask,
            };
            Admitted::ask(&order, canonical::tests::plan(writes), Instant::now() + HOLD).map(|_| ())
        };
        let pages = || vec![Write::Create { page: PageRef::new("Notes/Log.md").unwrap(), plain: None, body: Body::whole("text") }];
        let refused = Err(Reason::Governance.into());
        assert_eq!(check(Vec::new(), json!({})), refused);
        assert_eq!(check(pages(), json!({"allowed": [{"kind": "page", "path": "Notes/Log.md"}]})), refused);
        assert_eq!(check(pages(), json!({"governance": "q"})), refused);
        assert_eq!(check(pages(), json!({"token": "another"})), refused);
        assert_eq!(check(pages(), json!({})), Ok(()));
    }

    /// A rule can stand on any folder above a page, and Python's answer about the page and its own folder does not show
    /// it. The two pages share their upper folder.
    #[test]
    fn a_rule_on_any_folder_above_a_page_stops_its_save() {
        let store: StoreRef = serde_json::from_value(json!({
            "root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {},
        })).unwrap();
        let token = Token::try_from("0188c4a0b0007abc8def012345678901".to_owned()).unwrap();
        let leases = Leases::default();
        let asked_under_a_rule_on = |refused: &str| {
            let ask = |question: &Value, _: Instant| {
                let targets = question["targets"].as_array()?.iter();
                let mut answer = question.as_object()?.clone();
                answer.insert("allowed".into(), targets.filter(|target| target["path"] != refused).cloned().collect());
                Some(answer)
            };
            let order = Order {
                id: "s1", token: &token, command: Command::AddObservation, args: &Value::Null, store: &store, leases: &leases,
                turn_ns: None, looked_at: None, planned_at: Point { pages: 1, collections: None },
                again: &|_| Err(Refusal::Conflict),
                governance: Some("p"), ask: &ask,
            };
            let pages = ["Notes/Harbor/Log.md", "Notes/Pier/Log.md"].map(|page| PageRef::new(page).unwrap());
            let writes = pages.map(|page| Write::Create { page, plain: None, body: Body::whole("text") }).into();
            Admitted::ask(&order, canonical::tests::plan(writes), Instant::now() + HOLD).map(|_| ())
        };
        assert_eq!(asked_under_a_rule_on("Another folder"), Ok(()));
        for folder in ["Notes", "Notes/Harbor", "Notes/Pier"] {
            assert_eq!(asked_under_a_rule_on(folder), Err(Reason::Governance.into()), "{folder}");
        }
    }

    /// The other writer saves what this one has read. A save that goes on beside it, or that goes on afterwards from its
    /// old plan, writes over that.
    #[test]
    fn a_save_that_was_planned_before_the_commit_of_another_writer_is_refused_while_it_holds_and_after_it() {
        let root = std::env::temp_dir().join(format!("evermatter-overtaken-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("journal")).unwrap();
        let other = Connection::open(root.join(STORE_FILE)).unwrap();
        other.execute_batch(
            "PRAGMA journal_mode = WAL;
             CREATE TABLE store_mode(id INTEGER PRIMARY KEY, mode TEXT, revision INTEGER);
             INSERT INTO store_mode VALUES (1, 'store', 7);
             CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
             INSERT INTO store_meta VALUES ('store_id', 's'), ('instance_id', 'i'), ('schema_version', '26'), ('commit_seq', '1');
             CREATE TABLE store_pages(path, revision, sha256, body, frontmatter_json);",
        ).unwrap();
        let gate = GateRef { lock: root.join("gate.lock"), state: root.join("gate.json") };
        std::fs::write(&gate.lock, "").unwrap();
        let open = json!({"open": true, "store_id": "s", "instance_id": "i", "fencing_token": 1});
        std::fs::write(&gate.state, open.to_string()).unwrap();
        let files = std::collections::BTreeMap::from([
            (STORE_FILE.into(), FileIdentity::of(&root.join(STORE_FILE)).unwrap()),
        ]);
        let store = StoreRef { root: root.clone(), store_id: "s".into(), instance_id: "i".into(), gate, files };
        let boundary = || super::super::lease::Boundary {
            lock: root.join("boundary"), waiters: root.join("waiters"), holder: root.join("holder.json"),
            generation: root.join("generation.txt"),
        };
        let leases = Leases::default();
        leases.take(0, Grant {
            store: store.clone(), fencing_token: 1, follows: true, _coordinated: false,
            expires_ns: super::super::lease::boot_ns() + 60_000_000_000, sqlite_version: "3.51.3".into(),
            boundary: boundary(), journal: root.join("journal"), pointer_writes: None,
        }).unwrap();
        let token = Token::try_from("0188c4a0b0007abc8def012345678901".to_owned()).unwrap();
        let ask = |question: &Value, _: Instant| {
            let mut answer = question.as_object()?.clone();
            answer.insert("allowed".into(), question["targets"].clone());
            Some(answer)
        };
        let order = Order {
            id: "s1", token: &token, command: Command::CreateNote, args: &Value::Null, store: &store, leases: &leases,
            turn_ns: None, looked_at: None, planned_at: Point::of(&other).unwrap(),
            again: &|_| Err(Refusal::Conflict),
            governance: Some("p"), ask: &ask,
        };
        let save = || {
            let page = PageRef::new("Notes/Log.md").unwrap();
            let plan = canonical::tests::plan(vec![Write::Create { page, plain: None, body: Body::whole("text") }]);
            let admitted = Admitted::ask(&order, plan, Instant::now() + HOLD)?;
            commit(&order, admitted, &mut Timings::default()).map(|saved| saved.revision)
        };

        let held = boundary::take(&boundary(), Instant::now() + WAIT).unwrap();
        let beside = save();
        other.execute("UPDATE store_meta SET value = '2' WHERE key = 'commit_seq'", []).unwrap();
        held.advance(&boundary().generation);
        drop(held);
        let afterwards = save();
        let rows: i64 = other.query_row("SELECT count(*) FROM store_meta", [], |row| row.get(0)).unwrap();
        let journals = std::fs::read_dir(root.join("journal")).unwrap().count();
        let generation = std::fs::read_to_string(boundary().generation).unwrap();
        std::fs::remove_dir_all(&root).unwrap();
        assert_eq!((beside, afterwards), (Err(Refusal::BoundaryBusy), Err(Refusal::Conflict)));
        assert_eq!((rows, journals, generation.as_str()), (4, 0, "1"), "a refused save left something");
    }

    /// A second plan that reads on, or rows that take long to derive, keep every other writer out. A limit that outlives
    /// them stops the commit. A work in time keeps what it ended with.
    #[test]
    fn a_work_in_the_turn_ends_with_the_time_of_the_turn() {
        let mut store = Connection::open_in_memory().unwrap();
        store.execute_batch("CREATE TABLE t(x)").unwrap();
        let stop = watched(&mut store).unwrap();
        let soon = || Instant::now() + Duration::from_millis(5);
        let endless = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n)";
        let late = Refusal::from(Reason::Deadline);
        let number = |sql: &str| store.query_row(sql, [], |row| row.get::<_, i64>(0));

        let read = format!("{endless} SELECT max(i) FROM n");
        assert_eq!(within::<i64>(&stop, soon(), || Ok(number(&read)?)), Err(late));
        let (tx, insert) = (store.unchecked_transaction().unwrap(), format!("{endless} INSERT INTO t SELECT i FROM n"));
        assert_eq!(within::<usize>(&stop, soon(), || Ok(tx.execute(&insert, [])?)), Err(late));
        drop(tx);
        assert_eq!(number("SELECT count(*) FROM t").unwrap(), 0);
        let unstopped = within::<()>(&stop, soon(), || {
            std::thread::sleep(Duration::from_millis(10));
            Ok(())
        });
        assert_eq!(unstopped, Err(late));

        assert!(!passed(&stop));
        let ends = Instant::now() + Duration::from_secs(60);
        assert_eq!(within::<i64>(&stop, ends, || Ok(1)), Ok(1));
        assert_eq!(within::<i64>(&stop, ends, || Err(Refusal::Conflict)), Err(Refusal::Conflict));
    }

    /// A store that was put back from a copy has every row of the granted one, its names too. A save that lands in the
    /// file that the worker no longer reads is lost.
    #[test]
    fn only_the_file_that_was_granted_is_opened() {
        let root = std::env::temp_dir().join(format!("evermatter-granted-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let file = root.join(STORE_FILE);
        Connection::open(&file).unwrap().execute_batch("PRAGMA journal_mode = WAL; CREATE TABLE t(x);").unwrap();
        let gate = GateRef { lock: root.join("gate.lock"), state: root.join("gate.json") };
        let files = std::collections::BTreeMap::from([(STORE_FILE.into(), FileIdentity::of(&file).unwrap())]);
        let store = StoreRef { root: root.clone(), store_id: "s".into(), instance_id: "i".into(), gate, files };
        assert!(open(&store).is_ok());
        let copy = root.join("copy");
        std::fs::copy(&file, &copy).unwrap();
        std::fs::rename(&copy, &file).unwrap();
        let refused = open(&store).err();
        std::fs::remove_dir_all(&root).unwrap();
        assert!(refused == Some(Reason::IdentityMismatch.into()), "another file under the name of the granted one");
    }

    /// After `refused` nobody looks for a file of the save, so only a worker that says it placed nothing gets that.
    #[test]
    fn a_save_whose_files_may_stand_is_never_called_refused() {
        let store = json!({"root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {}});
        let grant: Grant = serde_json::from_value(json!({
            "store": store, "fencing_token": 1, "follows": true, "coordinated": false, "expires_ns": 1,
            "sqlite_version": "3.51.3", "journal": "/j",
            "boundary": {"lock": "/l", "waiters": "/w", "holder": "/o", "generation": "/c"},
        }))
        .unwrap();
        let store: StoreRef = serde_json::from_value(store).unwrap();
        let (token, leases) = (Token::try_from("0188c4a0b0007abc8def012345678901".to_owned()).unwrap(), Leases::default());
        let ends = |files: &[Value], changes: Option<Value>| {
            let ask = |question: &Value, _: Instant| {
                assert_eq!((&question["governance"], question["moves"].as_array().unwrap().len()), (&json!("p"), files.len()));
                let mut said = json!({"holds": true, "governance": "p", "placed": "none", "refused": null});
                for (field, value) in ["id", "op", "token"].iter().map(|field| (*field, &question[*field])) {
                    said[field] = value.clone();
                }
                said.as_object_mut().unwrap().extend(changes.clone()?.as_object().unwrap().clone());
                said.as_object().cloned()
            };
            let order = Order {
                id: "s1", token: &token, command: Command::SaveEvidence, args: &Value::Null, store: &store, leases: &leases,
                turn_ns: None, looked_at: None, planned_at: Point { pages: 1, collections: None },
                again: &|_| Err(Refusal::Conflict),
                governance: Some("p"), ask: &ask,
            };
            let unsigned = Order { governance: None, ..order };
            assert_eq!(confirmed(&unsigned, &grant, &[], Instant::now() + HOLD), Err(Reason::Governance.into()));
            confirmed(&order, &grant, files, Instant::now() + HOLD)
        };
        let (file, unsettled) = ([json!({})], Err(Refusal::FilesUnsettled));
        for (said, end) in [
            (Some(json!({"placed": "all"})), Ok(())),
            (Some(json!({"refused": "conflict"})), Err(Refusal::Conflict)),
            (Some(json!({"refused": "case_twin"})), Err(Refusal::CaseTwin)),
            (Some(json!({"refused": "deadline"})), Err(Reason::Deadline.into())),
            (Some(json!({"refused": "args_unported"})), Err(Reason::ArgsUnported.into())),
            (Some(json!({"refused": "store_error"})), Err(Reason::StoreError.into())),
            (Some(json!({"holds": false})), Err(Refusal::NoLease)),
            (Some(json!({"governance": "q", "refused": "conflict"})), Err(Refusal::Conflict)),
            (Some(json!({"governance": "q", "placed": "all"})), unsettled),
            (Some(json!({"placed": "some", "refused": "conflict"})), unsettled),
            (Some(json!({"placed": null})), unsettled),
            (Some(json!({"token": "another"})), unsettled),
            (None, unsettled),
        ] {
            assert_eq!(ends(&file, said.clone()), end, "{said:?}");
        }
        assert_eq!(ends(&[], None), Err(Reason::Deadline.into()));
        assert_eq!(ends(&[], Some(json!({"placed": null}))), Ok(()));
    }

    /// A pending create stops every save or only its own collection's, by what it says of itself. A save that comes
    /// beside a migration or an export lands in a store that Python is about to replace or to give back to files.
    #[test]
    fn a_fence_stands_by_its_value() {
        let stands = |key: &str, value: &str| {
            let store = Connection::open_in_memory().unwrap();
            store.execute_batch("CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT").unwrap();
            store.execute("INSERT INTO store_meta VALUES (?1, ?2)", [key, value]).unwrap();
            unfenced(&store) != Ok(())
        };
        let create = "pending_collection_create";
        assert!(stands(create, r#"{"version":2,"kind":"export","expected_marker":"{}"}"#), "an export");
        assert!(stands(create, r#"{"version":2,"kind":"migrate","expected_marker":"{}"}"#), "a migration");
        assert!(stands(create, r#"{"version":1,"expected_marker":null}"#), "the first collection of a store");
        assert!(stands(create, r#"{"version":1,"expected_marker":"{}","supersedes":"{}"}"#), "a new store for an old one");
        assert!(stands(create, "not json"), "an intent that nobody can read");
        assert!(!stands(create, r#"{"version":1,"expected_marker":"{}"}"#), "one more collection");
        assert!(!stands(create, r#"{"version":1,"expected_marker":"{}","supersedes":null}"#), "one more collection");
        assert!(!stands("diverged", "0"), "a reconcile ended it");
    }

    /// A store that another machine or release took over may still be the granted file. A save into it would be missing
    /// from the store that counts, or be written in a form that the newer release no longer reads.
    #[test]
    fn a_store_that_became_another_one_admits_no_save() {
        let granted = json!({"root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {}});
        let granted: StoreRef = serde_json::from_value(granted).unwrap();
        let admits = |change: &str| {
            let mut store = Connection::open_in_memory().unwrap();
            store
                .execute_batch(
                    "CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
                     CREATE TABLE store_mode(id INTEGER PRIMARY KEY, mode TEXT NOT NULL, revision INTEGER NOT NULL) STRICT;
                     INSERT INTO store_meta VALUES ('store_id', 'a'), ('instance_id', 'b'), ('schema_version', '26');
                     INSERT INTO store_mode VALUES (1, 'store', 7);",
                )
                .unwrap();
            store.execute_batch(change).unwrap();
            let tx = store.transaction().unwrap();
            admitted(&tx, &granted)
        };
        assert_eq!(admits(""), Ok(7));
        for (change, reason) in [
            ("UPDATE store_meta SET value = '27' WHERE key = 'schema_version'", Reason::StoreSchema),
            ("DELETE FROM store_meta WHERE key = 'schema_version'", Reason::StoreSchema),
            ("UPDATE store_meta SET value = 'x' WHERE key = 'store_id'", Reason::IdentityMismatch),
            ("UPDATE store_meta SET value = 'x' WHERE key = 'instance_id'", Reason::IdentityMismatch),
            ("UPDATE store_mode SET mode = 'file'", Reason::FileMode),
        ] {
            assert_eq!(admits(change), Err(reason.into()), "{change}");
        }
        let diverged = "INSERT INTO store_meta VALUES ('replica_divergence', '{\"reason\": \"invented\"}')";
        assert_eq!(admits(diverged), Err(Refusal::StoreDiverged));
    }

    /// A row that took its time from the audit row before it would keep the date of a clock that once ran ahead, and
    /// nobody could say when each later save was made.
    #[test]
    fn a_save_has_the_time_of_its_turn_to_the_second() {
        let store = Connection::open_in_memory().unwrap();
        let turn = Turn { revision: 2, at_ns: 1_773_133_200_999_999_999 };
        let stamp = stamp(&store, &turn).unwrap();
        assert_eq!((stamp.revision, stamp.at_ns, stamp.at.as_str()), (2, turn.at_ns, "2026-03-10T09:00:00Z"));
    }

    /// A clock that jumps ahead for one save and then comes back would let a retry save again what stands, and would take
    /// the only copy of the pages that the last saves replaced.
    #[test]
    fn a_clock_that_jumps_ahead_leaves_the_outcomes_and_the_journals_of_the_last_saves() {
        let store = Connection::open_in_memory().unwrap();
        store.execute_batch("CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT").unwrap();
        let made = |at: u64| format!("{at:012x}7abc8def012345678901");
        let now = 1_800_000_000_000u64;
        let long_ago = now - 2 * super::super::token::KEPT_MS;
        for at in (0..3_000).map(|at| long_ago + at).chain([now]) {
            for (prefix, _) in KEPT_ROWS {
                store.execute("INSERT INTO store_meta VALUES (?1, 'saved')", [format!("{prefix}{}", made(at))]).unwrap();
            }
            super::super::lineage::keep_naming(&store, "[3, 3, null]").unwrap();
        }
        let is_kept = |prefix: &str, at: u64| -> bool {
            let kept = "SELECT EXISTS(SELECT 1 FROM store_meta WHERE key = ?1)";
            store.query_row(kept, [format!("{prefix}{}", made(at))], |row| row.get(0)).unwrap()
        };
        let ahead = now + 10 * 86_400_000;
        forget(&store, ahead as i64 * 1_000_000).unwrap();
        assert!(is_kept(rows::OUTCOME, now) && is_kept(rows::RESULT, now), "the last save, before the clock jumped");
        assert!(is_kept(rows::OUTCOME, long_ago + 1_500), "one of the last 2000 saves");
        assert!(!is_kept(rows::RESULT, long_ago + 1_500), "its answer, which no claim waits for");
        assert!(!is_kept(rows::OUTCOME, long_ago), "an old save");

        let folder = std::env::temp_dir().join(format!("evermatter-journals-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&folder);
        std::fs::create_dir_all(&folder).unwrap();
        let journals = [long_ago, long_ago + 1_500, now].map(|at| folder.join(format!("{}.jsonl", made(at))));
        journals.iter().for_each(|journal| std::fs::write(journal, b"").unwrap());
        journal::prune(&folder, &store, ahead);
        let left = journals.map(|journal| journal.exists());
        std::fs::remove_dir_all(&folder).unwrap();
        assert_eq!(left, [false, true, true]);
    }
}
