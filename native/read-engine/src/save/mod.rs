//! Saves: the core decides one command whole and commits it once, or refuses it whole before it writes.
//!
//! The door gives each save a token T and writes it down before it asks. The first row of the core's transaction is
//! `core.outcome.T` = `saved`, a unique key, so the store itself says whether T was saved.
//!
//! To port a command, register its function in `decider`. It reads the store and returns a `Decision`; it opens no
//! transaction and writes nothing. It is asked once before the turn, and once more inside it when another writer has
//! changed the store since: what is committed is always the plan of the store as the commit finds it.

mod boundary;
mod canonical;
pub mod derived;
mod journal;
pub mod lease;
mod lineage;
mod names;
mod original;
mod permission;
pub mod plan;
#[cfg(test)]
mod proof;
mod relations;
pub mod secrets;
pub mod terminal;
pub mod token;
mod txn;

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};

use crate::derive::inputs::{Inputs, Unplaced};
use crate::derive::unicode::require_assigned;
use crate::engine::thread_cpu_ms;
use crate::json::J;
use crate::protocol::{Digests, Principal, Reason, StoreRef, MAX_ID_CHARS};
use crate::store::{Control, Store, STORE_FILE};
use lease::{Grant, Leases};
use plan::Plan;
use token::Token;
use txn::Ask;
pub use permission::MAY_WRITE;
pub use txn::CONFIRM;

/// The question which place each of some pages has (`derive::inputs::Place`).
pub const PLACES: &str = "places";
/// How many plans of one save are made again for a place, `save_route._ASKS_AGAIN`. Each can lead to other pages.
const ASKS_AGAIN: usize = 4;

/// The `store_meta` rows of each core commit, written in the save's own transaction. Python reads them in
/// `save_settle` and `core_witness`, and writes only an outcome.
pub mod rows {
    /// + T. The transaction's first statement inserts `SAVED`, so it fails when T has an outcome already.
    pub const OUTCOME: &str = "core.outcome.";
    /// + T: the committed terminal as JSON.
    pub const RESULT: &str = "core.result.";
    /// How many commits the core has made in this store, this one included, in decimal digits.
    pub const COMMITS: &str = "core.commits";
    /// How many of them moved the store's revision. Python reads this row and `COMMITS` together or drops its caches.
    pub const REVISIONS: &str = "core.revisions";
    /// The number of the last core commit that was not collection-free.
    pub const MIXED: &str = "core.mixed";
    pub const SAVED: &str = "saved";
}

/// The public commands that save. A closed set: the frame of any other name is a `bad_frame`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Command {
    AddObservation,
    EditNote,
    SaveEpisode,
    CreateNote,
    SupersedeNote,
    AddRecord,
    EditRecord,
    AddPlanItem,
    EditPlanItem,
    ChangeRecords,
    SaveSource,
    SaveEvidence,
    DecideReviewItem,
    DismissSaves,
    MemorySettings,
    ConfigureMemory,
    ConnectMemory,
    SchemaMemory,
    ManageMemoryFile,
    ReserveSourceCapture,
    SettleSourceCapture,
    CreateGuardedNote,
    SupersedeGuardedNote,
    SetGuardedNoteStatus,
}

/// Decide one save from its request and one snapshot of the store.
type Decide = fn(&Request, &Connection) -> Result<Decision, Refusal>;

/// The function that decides a command, or None while Python serves it.
fn decider(command: Command) -> Option<Decide> {
    match command {
        Command::AddObservation => Some(crate::note::add_observation),
        Command::CreateNote => Some(crate::note::create_note),
        Command::EditNote => Some(crate::note::edit_note),
        Command::SupersedeNote => Some(crate::note::supersede_note),
        Command::SaveEpisode => Some(crate::source::save_episode),
        Command::SaveSource => Some(crate::source::save_source),
        Command::SaveEvidence => Some(crate::source::save_evidence),
        Command::AddRecord => Some(crate::record::add_record),
        Command::EditRecord => Some(crate::record::edit_record),
        Command::AddPlanItem => Some(crate::record::add_plan_item),
        Command::EditPlanItem => Some(crate::record::edit_plan_item),
        Command::ChangeRecords => Some(crate::record::change_records),
        Command::ManageMemoryFile => Some(crate::note::manage_memory_file),
        Command::DecideReviewItem
        | Command::DismissSaves
        | Command::MemorySettings
        | Command::ConfigureMemory
        | Command::ConnectMemory
        | Command::SchemaMemory
        | Command::ReserveSourceCapture
        | Command::SettleSourceCapture
        | Command::CreateGuardedNote
        | Command::SupersedeGuardedNote
        | Command::SetGuardedNoteStatus => None,
    }
}

pub enum Decision {
    /// Commit this plan, then give the terminal that it stored.
    Commit(Box<Plan>),
    /// The command's own answer without a save, such as a missing argument or a preview: the reply that Python gives.
    #[allow(dead_code)] // the ported command gives such a call back
    Answer(J),
}

/// Why the core did not save, or does not know whether it did. A closed set: the door counts by these names.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refusal {
    /// A reason that reads give as well, among them `not_ported`, `not_owner`, `connector_boundary`, `governance`,
    /// `registry_skew`, `args_unported`, `page_unported`, `store_closed`, `store_schema`, `identity_mismatch` and
    /// `deadline`.
    Engine(Reason),
    /// The save gives a new field to a collection whose rows are kept as documents. Python builds its index again.
    DocumentField,
    /// Python is building an index of the collection, or the layout of its rows, and carries it on with each row.
    IndexBuilding,
    /// A value has no sort key in an index of the collection.
    IndexValue,
    /// The save changes the shape of a collection in a store that keeps a history of it, which Python alone writes.
    ShapeHistory,
    /// The save would move a class of the access policy from one page to another.
    ClassScope,
    /// Python has still to derive the names or the classes of a page that the save writes, or could not read its file.
    LineageOwed,
    /// The store does not say that its items have their names by the rule that this engine follows.
    NameRule,
    /// The save writes in a reserved tree.
    #[allow(dead_code)] // no ported command writes there
    ReservedTree,
    /// An outside change is held at a page that the save writes, or that page's derivation failed.
    PathHeld,
    PathFailed,
    /// The file of a page that the save writes is still to be moved on disk.
    MovePending,
    /// A new page or folder differs from a stored one only by letter case or Unicode form.
    CaseTwin,
    /// The save changes a registry or the access policy.
    PolicyChange,
    /// More than 32 other pages depend on what the save changes.
    Dependents,
    /// The vault's boundary, or the store's write lock behind it, was not free within the bound.
    BoundaryBusy,
    TurnBusy,
    /// No grant covers this store now, or it ended before COMMIT.
    NoLease,
    /// The worker does not follow the core's commits.
    NotFollowed,
    /// The worker's SQLite, or the core's own, has the WAL-reset bug.
    SqliteUnfixed,
    /// The save needs the place of paths that the state does not hold, and the reply names them. The worker asks again
    /// with their places.
    Unplaced,
    /// A page is not what the command read.
    Conflict,
    /// The entry would take the log past its bound, and Python rotates it.
    LogRotation,
    /// An edit of a page's text would lose or tidy up other text.
    EdgeCheck,
    /// The plan replaces a page without the entry that keeps its old text.
    BytesUnkept,
    /// The private journal could not keep the request and the old bytes.
    Journal,
    /// A row of the store forbids every save, until its owner decides or a change of the whole store ends
    /// (`txn::FENCES`).
    StoreDiverged,
    /// The save needs more random ids than the door sent.
    NoIds,
    /// T already has an outcome, or is too old for the store to know that it has none. The worker reads the store.
    TokenUsed,
    TokenOld,
    /// COMMIT failed in a way that does not say whether the save stands.
    CommitUnknown,
    /// A file of the save may have its name in the vault, and the save has no commit. Whoever settles the token takes the
    /// file back (`save_place.py`).
    FilesUnsettled,
}

impl From<Reason> for Refusal {
    fn from(reason: Reason) -> Refusal {
        Refusal::Engine(reason)
    }
}

impl Refusal {
    /// The wire token; the one place each name is spelled.
    pub fn as_str(self) -> &'static str {
        match self {
            Refusal::Engine(reason) => reason.as_str(),
            Refusal::DocumentField => "document_field",
            Refusal::IndexBuilding => "index_building",
            Refusal::IndexValue => "index_value",
            Refusal::ShapeHistory => "shape_history",
            Refusal::ClassScope => "class_scope",
            Refusal::LineageOwed => "lineage_owed",
            Refusal::NameRule => "name_rule",
            Refusal::ReservedTree => "reserved_tree",
            Refusal::PathHeld => "path_held",
            Refusal::PathFailed => "path_failed",
            Refusal::MovePending => "move_pending",
            Refusal::CaseTwin => "case_twin",
            Refusal::PolicyChange => "policy_change",
            Refusal::Dependents => "dependents",
            Refusal::BoundaryBusy => "boundary_busy",
            Refusal::TurnBusy => "turn_busy",
            Refusal::NoLease => "no_lease",
            Refusal::NotFollowed => "not_followed",
            Refusal::SqliteUnfixed => "sqlite_unfixed",
            Refusal::Unplaced => "unplaced",
            Refusal::Conflict => "conflict",
            Refusal::LogRotation => "log_rotation",
            Refusal::EdgeCheck => "edge_check",
            Refusal::BytesUnkept => "bytes_unkept",
            Refusal::Journal => "journal",
            Refusal::StoreDiverged => "store_diverged",
            Refusal::NoIds => "no_ids",
            Refusal::TokenUsed => "token_used",
            Refusal::TokenOld => "token_old",
            Refusal::CommitUnknown => "commit_unknown",
            Refusal::FilesUnsettled => "files_unsettled",
        }
    }

    pub fn status(self) -> Status {
        match self {
            Refusal::TokenUsed | Refusal::TokenOld | Refusal::CommitUnknown | Refusal::FilesUnsettled => Status::Unsettled,
            _ => Status::Refused,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    /// The commit stands. `terminal` is the one that the store keeps under T. The door makes the caller's reply from it
    /// (`mutation_terminal.project_terminal`), now and for every retry, so the two are the same.
    Saved,
    /// Nothing is saved, and `reply` is the caller's whole reply. T is free: the core wrote nothing for it.
    Answered,
    /// Nothing is saved. T is free, and Python serves the call.
    Refused,
    /// Only the store knows. The worker settles T before anyone serves the call.
    Unsettled,
}

/// What a save takes from outside the store, so that its plan is a function of its inputs. The door fills it from its
/// clock, its principal and its claim (`save_protocol.Given`); the write oracle gives the values that Python had.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Given {
    /// The clock of the plan, in nanoseconds since the epoch: every time in page text, which exists before the turn.
    pub at_ns: i64,
    /// The clock of the commit's rows. None in service, where the transaction reads its own clock inside the turn.
    pub turn_ns: Option<i64>,
    /// The machine's local calendar day at `at_ns`, `YYYY-MM-DD`. A changed page's `updated` line holds it.
    pub day: String,
    /// The product release, which a history entry names.
    pub release: String,
    /// `effective_principal()`'s `audience_id` and `surface`, which a history entry names.
    pub audience: String,
    pub surface: String,
    /// The ids of the claim, which the terminal names.
    pub request_id: String,
    pub receipt_id: Option<String>,
    /// The key that the caller gave itself. The terminal names it only then.
    pub idempotency_key: Option<String>,
    /// Random ids for what the save stores, 32 lowercase hexadecimal digits each. A plan takes them in the order in
    /// which Python draws its own, through `Given::ids`.
    pub ids: Vec<String>,
}

impl Given {
    pub fn ids(&self) -> Ids<'_> {
        Ids(self.ids.iter())
    }
}

/// The ids that are left for one plan.
pub struct Ids<'a>(std::slice::Iter<'a, String>);

impl<'a> Ids<'a> {
    /// The next id, which no other row has. The save is refused when the door sent too few.
    pub fn take(&mut self) -> Result<&'a str, Refusal> {
        self.0.next().map(String::as_str).ok_or(Refusal::NoIds)
    }
}

/// The `save` frame, without its `op`. A field that this engine does not know refuses the save.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    pub id: String,
    pub token: Token,
    pub command: Command,
    /// The command's arguments as the caller sent them.
    pub args: Value,
    pub principal: Principal,
    pub budget_ms: u64,
    pub store: StoreRef,
    pub digests: Digests,
    /// Settings that the door resolved for this vault, as a read request carries them.
    pub state: Map<String, Value>,
    pub given: Given,
    #[serde(skip)]
    unplaced: Unplaced,
    /// See `Reply::skew`.
    #[serde(skip)]
    skew: OnceLock<String>,
}

impl Request {
    fn parse(mut frame: Map<String, Value>) -> Result<Request, Refusal> {
        frame.remove("op");
        let request: Request =
            serde_json::from_value(Value::Object(frame)).map_err(|_| Refusal::Engine(Reason::BadFrame))?;
        let is_id = |id: &String| id.len() == 32 && id.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'));
        let named = !request.id.is_empty() && request.id.chars().count() <= MAX_ID_CHARS;
        if !named || !request.given.ids.iter().all(is_id) {
            return Err(Reason::BadFrame.into());
        }
        if request.given.ids.is_empty() {
            return Err(Refusal::NoIds);
        }
        Ok(request)
    }

    /// The time that one reading of the store may take, which is all that the save was given.
    pub fn control(&self) -> Control {
        Control::until(Instant::now() + Duration::from_millis(self.budget_ms))
    }

    /// What the door states of the vault under `name`.
    pub fn stated<'a, T: Deserialize<'a>>(&'a self, name: &str) -> Result<T, Refusal> {
        let stated = self.state.get(name).ok_or_else(|| self.skewed(format!("the state has no {name}")))?;
        T::deserialize(stated).map_err(|error| {
            let error = error.to_string();
            // What the error quotes may be text of the vault.
            let unquoted = error.split('"').next().unwrap_or_default();
            self.skewed(format!("the state's {name}: {unquoted}"))
        })
    }

    /// Refuses a save whose state this engine cannot go by, and says what is wrong with it.
    pub fn agrees(&self, holds: bool, what: &str) -> Result<(), Refusal> {
        if holds { Ok(()) } else { Err(self.skewed(what.to_owned())) }
    }

    fn skewed(&self, what: String) -> Refusal {
        #[cfg(test)]
        eprintln!("{what}");
        let _ = self.skew.set(what);
        Refusal::Engine(Reason::RegistrySkew)
    }

    /// What the pages' rows take from outside the pages. `settle` asks for each path that this lacks the place of. The
    /// worker's tables must be this engine's, and they must know every character of the call: titles, keys, names and
    /// hashes are made from it.
    pub fn inputs(&self) -> Result<Inputs, Refusal> {
        let inputs = self.stated::<Inputs>("inputs")?.with_given(&self.unplaced);
        let inputs = inputs.checked().map_err(|what| self.skewed(what))?;
        require_assigned(inputs.versions.unicode, &self.args.to_string()).map_err(|_| Reason::ArgsUnported)?;
        Ok(inputs)
    }

    /// Ask the worker for the places that the save went on without. What it made until now stands if each is the presumed
    /// one. If not, it is `Unplaced`, and a new plan has the places that the worker gave.
    fn settle(&self, ask: &Ask, until: Instant) -> Result<(), Refusal> {
        let paths = self.unplaced.list();
        if paths.is_empty() {
            return Ok(());
        }
        let question = json!({"op": PLACES, "id": self.id, "token": self.token.as_str(), "paths": paths});
        let mut answer = ask(&question, until).ok_or(Refusal::Unplaced)?;
        let is_same = ["op", "id", "token"].iter().all(|field| answer.get(*field) == question.get(*field));
        let places = answer.remove("places").filter(|_| is_same).ok_or(Refusal::Unplaced)?;
        let places = serde_json::from_value(places).map_err(|_| self.skewed("the places of an answer".to_owned()))?;
        if self.unplaced.give(places) { Ok(()) } else { Err(Refusal::Unplaced) }
    }

    /// The answer to a save that was not made. Without a place that it lacked, any other reason to refuse it may be wrong.
    fn refused(&self, refusal: Refusal) -> Reply {
        let unplaced = if refusal.status() == Status::Refused { self.unplaced.list() } else { Vec::new() };
        let refusal = if unplaced.is_empty() { refusal } else { Refusal::Unplaced };
        let named = Reply::refused(Some(self.id.clone()), Some(self.token.as_str().to_owned()), refusal);
        Reply { unplaced, skew: self.skew.get().cloned(), ..named }
    }
}

#[derive(Debug, Default, Serialize)]
pub struct Timings {
    pub wall_ms: f64,
    pub cpu_ms: f64,
    /// How long the save waited for the boundary and the store's write lock, and how long it then held them.
    pub wait_ms: f64,
    pub turn_ms: f64,
    pub turn_cpu_ms: f64,
    /// Reading the request and making the plan, before the turn. An answer that saves nothing spends all of its time so.
    pub plan_ms: f64,
    /// Reading the plan's pages and making the rows that their bytes give by themselves, before the turn.
    pub ready_ms: f64,
    /// The turn's own parts: the plan made again where the store has moved, the pages' bytes, their derived rows, and the
    /// COMMIT with its sync.
    pub again_ms: f64,
    pub write_ms: f64,
    pub derive_ms: f64,
    pub commit_ms: f64,
    /// How often the save was planned from the start: once more for each round of places that were not the presumed ones.
    pub attempts: usize,
    #[serde(flatten)]
    pub derived: derived::Parts,
    /// When the turn began, and the processor time of its thread then. None before it.
    #[serde(skip)]
    began: Option<(Instant, f64)>,
}

impl Timings {
    /// The turn has ended, with a commit or without one.
    fn ended(&mut self) {
        if let Some((began, spent)) = self.began.take() {
            self.turn_ms = began.elapsed().as_secs_f64() * 1000.0;
            self.turn_cpu_ms = thread_cpu_ms() - spent;
        }
    }
}

/// The answer to a `save` frame.
#[derive(Debug, Serialize)]
pub struct Reply {
    pub id: Option<String>,
    pub token: Option<String>,
    pub status: Status,
    pub reason: Option<&'static str>,
    /// The paths whose places a refused save lacked.
    pub unplaced: Vec<String>,
    /// What of the state does not fit this engine or this store, for a save refused with `registry_skew`.
    pub skew: Option<String>,
    pub reply: J,
    pub terminal: J,
    /// Work that the door does with a saved result.
    pub intents: Vec<J>,
    /// The store revision of the commit.
    pub revision: Option<i64>,
    pub timings: Timings,
}

impl Reply {
    fn refused(id: Option<String>, token: Option<String>, refusal: Refusal) -> Reply {
        Reply { reason: Some(refusal.as_str()), ..Reply::empty(id, token, refusal.status()) }
    }

    fn empty(id: Option<String>, token: Option<String>, status: Status) -> Reply {
        Reply {
            id,
            token,
            status,
            reason: None,
            unplaced: Vec::new(),
            skew: None,
            reply: J::Null,
            terminal: J::Null,
            intents: Vec::new(),
            revision: None,
            timings: Timings::default(),
        }
    }
}

#[derive(Default)]
struct Counters {
    saved: u64,
    answered: u64,
    refused: BTreeMap<&'static str, u64>,
    unsettled: BTreeMap<&'static str, u64>,
}

/// The save side of the engine: the lease and the counters.
#[derive(Default)]
pub struct Saves {
    leases: Leases,
    /// Held by the one save that commits.
    turn: Mutex<()>,
    sessions: AtomicU64,
    counters: Mutex<Counters>,
}

impl Saves {
    /// Bind one client connection. A grant that it sends ends with it.
    pub fn session(&self) -> Session<'_> {
        Session { saves: self, key: self.sessions.fetch_add(1, Ordering::Relaxed) }
    }

    /// End the lease, and wait for the save that has its turn, which then refuses or has committed. The engine
    /// acknowledges the worker's `close` after this returns.
    pub fn close(&self) {
        self.leases.close();
        drop(self.turn());
    }

    fn turn(&self) -> MutexGuard<'_, ()> {
        self.turn.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn counters(&self) -> MutexGuard<'_, Counters> {
        self.counters.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    pub fn status(&self) -> Value {
        let counters = self.counters();
        json!({
            "lease": self.leases.held(),
            "saved": counters.saved, "answered": counters.answered,
            "refused": counters.refused, "unsettled": counters.unsettled,
        })
    }

    fn count(&self, reply: &Reply) {
        let mut counters = self.counters();
        let reason = reply.reason.unwrap_or_default();
        match reply.status {
            Status::Saved => counters.saved += 1,
            Status::Answered => counters.answered += 1,
            Status::Refused => *counters.refused.entry(reason).or_default() += 1,
            Status::Unsettled => *counters.unsettled.entry(reason).or_default() += 1,
        }
    }

    fn serve(
        &self, request: &Request, store: &Arc<Store>, received: Instant, ask: &Ask, timings: &mut Timings,
    ) -> Result<Reply, Refusal> {
        let decide = decider(request.command).ok_or(Refusal::Engine(Reason::NotPorted))?;
        if !request.principal.is_owner {
            return Err(Reason::NotOwner.into());
        }
        if !request.principal.reads_everything() {
            return Err(Reason::ConnectorBoundary.into());
        }
        if !request.token.fresh(now_ms()) {
            return Err(Refusal::TokenOld);
        }
        for attempts in 1.. {
            *timings = Timings { attempts, ..Timings::default() };
            match self.attempt(request, decide, store, received, ask, timings) {
                // The worker has given another place than the save went on with.
                Err(Refusal::Unplaced) if request.unplaced.is_empty() && attempts <= ASKS_AGAIN => {}
                ended => return ended,
            }
        }
        Err(Refusal::Unplaced)
    }

    fn attempt(
        &self, request: &Request, decide: Decide, store: &Arc<Store>, received: Instant, ask: &Ask, timings: &mut Timings,
    ) -> Result<Reply, Refusal> {
        self.leases.covering(&request.store)?;
        let deadline = received + Duration::from_millis(request.budget_ms);
        let (planned_at, decision) = {
            let mut window = store.begin_save(&request.store, deadline)?;
            let store = window.read(Path::new(STORE_FILE))?;
            (txn::Point::of(store)?, decide(request, store))
        };
        request.settle(ask, deadline)?;
        let decision = decision?;
        timings.plan_ms = received.elapsed().as_secs_f64() * 1000.0;
        let mut reply = Reply::empty(Some(request.id.clone()), Some(request.token.as_str().to_owned()), Status::Answered);
        match decision {
            Decision::Answer(answer) => reply.reply = answer,
            Decision::Commit(plan) => {
                let again = |store: &Connection| match decide(request, store)? {
                    Decision::Commit(plan) => Ok(*plan),
                    Decision::Answer(_) => Err(Refusal::Conflict), // Python gives the answer
                };
                let order = txn::Order {
                    id: &request.id,
                    token: &request.token,
                    command: request.command,
                    args: &request.args,
                    store: &request.store,
                    leases: &self.leases,
                    turn_ns: request.given.turn_ns,
                    planned_at,
                    again: &again,
                    settled: &|until| request.settle(ask, until),
                    governance: request.digests.governance.as_deref(),
                    ask,
                };
                let admitted = permission::Admitted::ask(&order, *plan, deadline)?;
                let _turn = self.turn();
                let saved = txn::commit(&order, admitted, timings)?;
                reply.status = Status::Saved;
                (reply.terminal, reply.intents, reply.revision) = (saved.terminal, saved.intents, Some(saved.revision));
            }
        }
        Ok(reply)
    }
}

fn now_ns() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |since| since.as_nanos() as i64)
}

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |since| since.as_millis() as u64)
}

pub struct Session<'a> {
    saves: &'a Saves,
    key: u64,
}

impl Drop for Session<'_> {
    fn drop(&mut self) {
        self.saves.leases.ended(self.key);
    }
}

impl Session<'_> {
    pub fn grant(&self, id: Option<String>, mut frame: Map<String, Value>) -> Value {
        frame.retain(|field, _| field != "op" && field != "id");
        let taken = serde_json::from_value::<Grant>(Value::Object(frame))
            .map_err(|_| Refusal::Engine(Reason::BadFrame))
            .and_then(|grant| self.saves.leases.take(self.key, grant));
        json!({
            "id": id, "op": "grant", "sqlite_version": rusqlite::version(),
            "status": if taken.is_ok() { "ok" } else { "refused" },
            "reason": taken.err().map(Refusal::as_str),
        })
    }

    pub fn save(
        &self, id: Option<String>, frame: Map<String, Value>, store: &Arc<Store>, received: Instant, ask: &Ask,
    ) -> Reply {
        let token = frame.get("token").and_then(Value::as_str).map(str::to_owned);
        let spent = thread_cpu_ms();
        let mut timings = Timings::default();
        let served = Request::parse(frame).and_then(|request| {
            let served = self.saves.serve(&request, store, received, ask, &mut timings);
            Ok(served.unwrap_or_else(|refusal| request.refused(refusal)))
        });
        let mut reply = served.unwrap_or_else(|refusal| Reply::refused(id, token, refusal));
        timings.wall_ms = received.elapsed().as_secs_f64() * 1000.0;
        timings.cpu_ms = thread_cpu_ms() - spent;
        reply.timings = timings;
        self.saves.count(&reply);
        reply
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOKEN: &str = "0188c4a0b0007abc8def012345678901";

    fn object(value: Value) -> Map<String, Value> {
        value.as_object().expect("an object").clone()
    }

    fn store() -> Value {
        json!({"root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {}})
    }

    fn save(session: &Session, command: &str, token: &str) -> (Status, Option<&'static str>) {
        save_with(session, command, token, &[TOKEN])
    }

    fn save_with(session: &Session, command: &str, token: &str, ids: &[&str]) -> (Status, Option<&'static str>) {
        let digests = json!({"due_state": null, "governance": null, "access": null, "registry": null});
        let reply = session.save(Some("s1".into()), object(json!({
            "id": "s1", "op": "save", "token": token, "command": command, "args": {}, "budget_ms": 1000,
            "principal": {"kind": "owner", "is_owner": true, "hash": "owner"},
            "store": store(), "digests": digests, "state": {},
            "given": {
                "at_ns": 1, "turn_ns": null, "day": "2026-03-10", "release": "1", "audience": "a", "surface": "s",
                "request_id": "r", "receipt_id": null, "idempotency_key": null, "ids": ids,
            },
        })), &Arc::new(Store::new()), Instant::now(), &|_, _| None);
        assert_eq!((reply.id.as_deref(), reply.token.as_deref()), (Some("s1"), Some(token)), "the reply names its save");
        (reply.status, reply.reason)
    }

    fn grant(session: &Session, changes: Value) -> Value {
        let mut frame = object(json!({
            "store": store(), "fencing_token": 1, "follows": true, "sqlite_version": "3.51.3", "journal": "/j",
            "expires_ns": lease::boot_ns() + 60_000_000_000, "coordinated": false,
            "boundary": {"lock": "/l", "waiters": "/w", "holder": "/o", "generation": "/c"},
        }));
        frame.extend(object(changes));
        session.grant(Some("grant".into()), frame)["reason"].clone()
    }

    /// Python serves a refused save at once, so `refused` for a frame that wrote nothing is what keeps it served.
    #[test]
    fn an_unported_or_malformed_save_is_refused_and_its_token_is_free() {
        let saves = Saves::default();
        let session = saves.session();
        assert_eq!(save(&session, "settle_source_capture", TOKEN), (Status::Refused, Some("not_ported")));
        assert_eq!(save(&session, "read_page", TOKEN), (Status::Refused, Some("bad_frame")));
        // A token without a time could not be pruned, so no save takes one.
        let timeless = "0188c4a0b0004abc8def012345678901";
        assert_eq!(save(&session, "add_observation", timeless), (Status::Refused, Some("bad_frame")));
        // Rows with an id that is empty, or that another row has, could not be told apart later.
        assert_eq!(save_with(&session, "add_observation", TOKEN, &[]), (Status::Refused, Some("no_ids")));
        assert_eq!(save_with(&session, "add_observation", TOKEN, &["1"]), (Status::Refused, Some("bad_frame")));
        assert_eq!(saves.status()["refused"], json!({"bad_frame": 3, "no_ids": 1, "not_ported": 1}));
    }

    /// Calling one of these refused would let Python save again beside a save that stands.
    #[test]
    fn a_token_whose_outcome_is_not_known_is_never_called_free() {
        for refusal in [Refusal::TokenUsed, Refusal::TokenOld, Refusal::CommitUnknown, Refusal::FilesUnsettled] {
            assert_eq!(refusal.status(), Status::Unsettled, "{}", refusal.as_str());
        }
    }

    /// A grant that outlives what it rests on lets the core write beside a new owner, or unseen by the worker's caches.
    #[test]
    fn a_grant_ends_with_its_connection_its_time_a_close_and_the_following() {
        let saves = Saves::default();
        let (worker, other) = (saves.session(), saves.session());
        assert_eq!(grant(&worker, json!({"sqlite_version": "3.50.4"})), "sqlite_unfixed");
        assert_eq!(grant(&worker, json!({"journal": "relative"})), "bad_frame");
        assert_eq!(grant(&worker, json!({"unknown": 1})), "bad_frame", "a field that this engine would ignore");
        assert!(!saves.leases.held());

        assert_eq!(grant(&worker, json!({})), Value::Null);
        assert!(saves.leases.held());
        drop(other);
        assert!(saves.leases.held(), "another connection ended the worker's grant");
        assert_eq!(grant(&worker, json!({"follows": false})), "not_followed");
        assert!(!saves.leases.held(), "a worker that stops following takes the grant back");

        assert_eq!(grant(&worker, json!({"expires_ns": 1})), Value::Null);
        assert!(!saves.leases.held(), "the grant outlived its time");

        assert_eq!(grant(&worker, json!({})), Value::Null);
        saves.close();
        assert!(!saves.leases.held(), "the grant outlived the close");

        assert_eq!(grant(&worker, json!({})), Value::Null);
        drop(worker);
        assert!(!saves.leases.held(), "the grant outlived the connection that carried it");
    }

    #[test]
    fn a_grant_covers_only_its_own_store() {
        let saves = Saves::default();
        let session = saves.session();
        assert_eq!(grant(&session, json!({})), Value::Null);
        let asked = |changes: Value| {
            let mut frame = object(store());
            frame.extend(object(changes));
            serde_json::from_value::<StoreRef>(Value::Object(frame)).unwrap()
        };
        assert!(saves.leases.covering(&asked(json!({}))).is_ok());
        for replaced in [json!({"instance_id": "c"}), json!({"store_id": "c"}), json!({"root": "/t"})] {
            assert_eq!(saves.leases.covering(&asked(replaced)).err(), Some(Refusal::NoLease));
        }
    }
}
