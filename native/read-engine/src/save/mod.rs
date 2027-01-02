//! Saves: the core decides one command whole and commits it once, or refuses it whole before it writes.
//!
//! The door gives each save a token T and writes it down before it asks. The first row of the core's transaction is
//! `core.outcome.T` = `saved`, a unique key, so the store itself says whether T was saved.
//!
//! To port a command, register its function in `decider`. It reads the store and returns a `Decision`; it opens no
//! transaction and writes nothing. It is asked once before the turn, and once more inside it when another writer has
//! changed the store since: what is committed is always the plan of the store as the commit finds it.

pub mod bin;
mod boundary;
mod canonical;
pub mod derived;
mod journal;
pub mod lease;
mod lineage;
pub mod moved;
mod names;
mod original;
mod parts;
mod permission;
pub mod plan;
#[cfg(test)]
pub(crate) mod proof;
mod relations;
pub mod rotation;
pub mod secrets;
pub mod terminal;
pub mod token;
mod txn;
pub(crate) mod wire;

use std::cell::RefCell;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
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
use crate::pointer::Folder;
use crate::protocol::{Digests, Principal, Reason, StoreRef, MAX_ID_CHARS};
use crate::store::{Control, Store, STORE_FILE};
use lease::{Grant, Leases};
use plan::Plan;
use token::Token;
use txn::Ask;
pub use permission::MAY_WRITE;
pub use txn::CONFIRM;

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
    ManagePacks,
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
        Command::SchemaMemory => Some(crate::schema::schema_memory),
        Command::ConnectMemory => Some(crate::note::connect_memory),
        Command::ManagePacks => Some(crate::packs::export::export),
        Command::DecideReviewItem
        | Command::DismissSaves
        | Command::MemorySettings
        | Command::ConfigureMemory
        | Command::ReserveSourceCapture
        | Command::SettleSourceCapture
        | Command::CreateGuardedNote
        | Command::SupersedeGuardedNote
        | Command::SetGuardedNoteStatus => None,
    }
}

impl Command {
    /// Whether the command files a Source, or an original that one can rest on. A store that names removed Sources takes
    /// such a save from Python alone, which knows each of them by its keys.
    pub fn files_a_source(self) -> bool {
        match self {
            Command::SaveSource
            | Command::SaveEvidence
            | Command::ReserveSourceCapture
            | Command::SettleSourceCapture
            | Command::ManageMemoryFile
            | Command::ManagePacks => true,
            Command::AddObservation
            | Command::EditNote
            | Command::SaveEpisode
            | Command::CreateNote
            | Command::SupersedeNote
            | Command::AddRecord
            | Command::EditRecord
            | Command::AddPlanItem
            | Command::EditPlanItem
            | Command::ChangeRecords
            | Command::DecideReviewItem
            | Command::DismissSaves
            | Command::MemorySettings
            | Command::ConfigureMemory
            | Command::ConnectMemory
            | Command::SchemaMemory
            | Command::CreateGuardedNote
            | Command::SupersedeGuardedNote
            | Command::SetGuardedNoteStatus => false,
        }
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
    /// The save needs the place of paths that the state does not hold, or the pages without a row that a link of a row may
    /// name. The reply names the paths or the link, and the worker asks again with what it lacked.
    Unplaced,
    /// A page is not what the command read.
    Conflict,
    /// A writer committed after the worker had looked at the files beside the store. It looks and asks again.
    LookedBefore,
    /// The entry takes the log past its bound, and the plan has no archive for the entries that go. Python rotates it.
    LogRotation,
    /// An edit of a page's text would lose or tidy up other text.
    EdgeCheck,
    /// The plan replaces a page without the entry that keeps its old text.
    BytesUnkept,
    /// The side file of a page in the bin is missing, does not read, or names another page than the one that moves.
    SideFile,
    /// The side file of a page in the bin says more than a delete of this release writes. Another change has taken a
    /// statement out of the page, and whether such a page may come back is not decided.
    StatementRemoved,
    /// The save files a Source or an original, and the store names a Source that its owner removed for good
    /// (`txn::removed`). Whether it is this one, Python decides.
    SourcesRemoved,
    /// The private journal could not keep the request and the old bytes, or no folder can take the record of a pointer
    /// write.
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

impl Serialize for Refusal {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(self.as_str())
    }
}

impl Refusal {
    /// The wire token; the one place each name is spelled.
    pub fn as_str(self) -> &'static str {
        match self {
            Refusal::Engine(reason) => reason.as_str(),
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
            Refusal::LookedBefore => "looked_before",
            Refusal::LogRotation => "log_rotation",
            Refusal::EdgeCheck => "edge_check",
            Refusal::BytesUnkept => "bytes_unkept",
            Refusal::SideFile => "side_file",
            Refusal::StatementRemoved => "statement_removed",
            Refusal::SourcesRemoved => "sources_removed",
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
    #[serde(deserialize_with = "wire::nullable")]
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
    #[serde(deserialize_with = "wire::nullable")]
    pub receipt_id: Option<String>,
    /// The key that the caller gave itself. The terminal names it only then.
    #[serde(deserialize_with = "wire::nullable")]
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
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    pub id: String,
    pub token: Token,
    pub command: Command,
    /// The checked arguments, kept in their wire spelling for the journal and the plan.
    pub args: Value,
    #[serde(with = "wire::SavePrincipal")]
    pub principal: Principal,
    pub budget_ms: u64,
    pub store: StoreRef,
    #[serde(with = "wire::SaveDigests")]
    pub digests: Digests,
    /// Settings that the door resolved for this vault, as a read request carries them.
    pub state: Map<String, Value>,
    pub given: Given,
    /// The commit generation at which the worker looked at the files beside the store. None: it looks when it confirms.
    #[serde(default)]
    pub looked_at: Option<u64>,
    /// The first plan can use the inputs already decoded at the door.
    #[serde(skip)]
    prepared_inputs: RefCell<Option<Inputs>>,
    #[serde(skip)]
    pub(crate) unplaced: Unplaced,
    /// See `Reply::skew`.
    #[serde(skip)]
    skew: OnceLock<String>,
    /// `Grant::pointer_writes` of the grant that the save is planned under.
    #[serde(skip)]
    pointer_writes: OnceLock<PathBuf>,
}

impl Request {
    fn parse(mut frame: Map<String, Value>) -> Result<Request, wire::BadField> {
        frame.remove("op");
        for field in ["args", "given", "principal", "digests"] {
            if frame.get(field).is_some_and(|value| !value.is_object()) {
                return Err(field.to_owned());
            }
        }
        if frame.get("principal").and_then(|principal| principal.get("ceiling"))
            .is_some_and(|ceiling| !(ceiling.is_object() || ceiling.is_null()))
        {
            return Err("principal.ceiling".to_owned());
        }
        if let Some(store) = frame.get("store") {
            wire::only(store, "store", &["root", "store_id", "instance_id", "gate", "files"])?;
            if let Some(gate) = store.get("gate") {
                wire::only(gate, "store.gate", &["lock", "state"])?;
            }
        }
        let request: Request = wire::read(Value::Object(frame), "")?;
        let is_id = |id: &String| id.len() == 32 && id.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'));
        let named = !request.id.is_empty() && request.id.chars().count() <= MAX_ID_CHARS;
        if !named {
            return Err("id".to_owned());
        }
        if let Some(index) = request.given.ids.iter().position(|id| !is_id(id)) {
            return Err(format!("given.ids[{index}]"));
        }
        wire::arguments(&request)?;
        if !request.given.ids.is_empty() {
            wire::state(&request)?;
        }
        Ok(request)
    }

    /// The time that one reading of the store may take, which is all that the save was given.
    pub fn control(&self) -> Control {
        Control::until(Instant::now() + Duration::from_millis(self.budget_ms))
    }

    /// The folder of the records that take a pointer write back. Without one no such write is made.
    pub fn pointer_writes(&self) -> Result<Folder, Refusal> {
        let folder = self.pointer_writes.get().ok_or(Refusal::Journal)?;
        Folder::open(folder).map_err(|_| Refusal::Journal)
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

    /// What the pages' rows take from outside the pages. The reply names each path that this lacks the place of. The
    /// worker's tables must be this engine's, and they must know every character of the call: titles, keys, names and
    /// hashes are made from it.
    pub fn inputs(&self) -> Result<Inputs, Refusal> {
        let mut inputs = match self.prepared_inputs.take() {
            Some(inputs) => inputs,
            None => self.stated("inputs")?,
        };
        inputs.unplaced = self.unplaced.clone();
        let inputs = inputs.checked().map_err(|what| self.skewed(what))?;
        require_assigned(inputs.versions.unicode, &self.args.to_string()).map_err(|_| Reason::ArgsUnported)?;
        Ok(inputs)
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
    /// Deriving the pages' rows, inside the turn.
    pub derive_ms: f64,
}

/// The answer to a `save` frame.
#[derive(Debug, Serialize)]
pub struct Reply {
    pub id: Option<String>,
    pub token: Option<String>,
    pub status: Status,
    pub reason: Option<Refusal>,
    /// Path of the rejected field. Only a malformed frame carries this.
    pub field: Option<String>,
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
        Reply { reason: Some(refusal), ..Reply::empty(id, token, refusal.status()) }
    }

    fn empty(id: Option<String>, token: Option<String>, status: Status) -> Reply {
        Reply {
            id,
            token,
            status,
            reason: None,
            field: None,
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
        let reason = reply.reason.map(Refusal::as_str).unwrap_or_default();
        match reply.status {
            Status::Saved => counters.saved += 1,
            Status::Answered => counters.answered += 1,
            Status::Refused => *counters.refused.entry(reason).or_default() += 1,
            Status::Unsettled => *counters.unsettled.entry(reason).or_default() += 1,
        }
    }

    fn serve(&self, request: &Request, store: &Arc<Store>, received: Instant, ask: &Ask) -> Result<Reply, Refusal> {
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
        if let Some(folder) = &self.leases.covering(&request.store)?.pointer_writes {
            let _ = request.pointer_writes.set(folder.clone());
        }
        let deadline = received + Duration::from_millis(request.budget_ms);
        let (planned_at, decision) = {
            let mut window = store.begin_save(&request.store, deadline)?;
            let control = window.control();
            let store = window.read(Path::new(STORE_FILE))?;
            // A statement that this window stopped fails as any other does: the refusal names why it was stopped.
            let named = |refusal| match refusal {
                Refusal::Engine(Reason::StoreError) => control.stop_reason().map_or(refusal, Refusal::from),
                other => other,
            };
            (txn::Point::of(store)?, decide(request, store).map_err(named)?)
        };
        if !request.unplaced.is_empty() {
            return Err(Refusal::Unplaced);
        }
        let mut reply = Reply::empty(Some(request.id.clone()), Some(request.token.as_str().to_owned()), Status::Answered);
        match decision {
            Decision::Answer(answer) => reply.reply = answer,
            Decision::Commit(plan) => {
                let again = |store: &Connection| match decide(request, store)? {
                    Decision::Commit(_) if !request.unplaced.is_empty() => Err(Refusal::Unplaced),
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
                    looked_at: request.looked_at,
                    again: &again,
                    governance: request.digests.governance.as_deref(),
                    ask,
                };
                let admitted = permission::Admitted::ask(&order, *plan, deadline)?;
                let _turn = self.turn();
                // The saves of this process wait for each other here without a limit of their own.
                if Instant::now() >= deadline {
                    return Err(Reason::Deadline.into());
                }
                let saved = txn::commit(&order, admitted, &mut reply.timings)?;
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
        let mut reply = match Request::parse(frame) {
            Ok(request) if request.given.ids.is_empty() => request.refused(Refusal::NoIds),
            Ok(request) if request.skew.get().is_some() => request.refused(Reason::RegistrySkew.into()),
            Ok(request) => self.saves.serve(&request, store, received, ask)
                .unwrap_or_else(|refusal| request.refused(refusal)),
            Err(field) => Reply {
                field: Some(field),
                ..Reply::refused(id, token, Reason::BadFrame.into())
            },
        };
        reply.timings.wall_ms = received.elapsed().as_secs_f64() * 1000.0;
        reply.timings.cpu_ms = thread_cpu_ms() - spent;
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
        let digests = json!({"due_state": null, "governance": null, "access": null, "registry": null, "connector_boundary": null});
        let (args, state) = if command == "add_observation" {
            (json!({"note": "Harbor log", "category": "event", "text": "The beacon was lit."}),
             json!({"inputs": {}, "note": {}}))
        } else {
            (json!({}), json!({}))
        };
        let reply = session.save(Some("s1".into()), object(json!({
            "id": "s1", "op": "save", "token": token, "command": command, "args": args, "budget_ms": 1000,
            "principal": {"kind": "owner", "is_owner": true, "hash": "owner", "unrestricted": false, "ceiling": null},
            "store": store(), "digests": digests, "state": state,
            "given": {
                "at_ns": 1, "turn_ns": null, "day": "2026-03-10", "release": "1", "audience": "a", "surface": "s",
                "request_id": "r", "receipt_id": null, "idempotency_key": null, "ids": ids,
            },
        })), &Arc::new(Store::new()), Instant::now(), &|_, _| None);
        assert_eq!((reply.id.as_deref(), reply.token.as_deref()), (Some("s1"), Some(token)), "the reply names its save");
        (reply.status, reply.reason.map(Refusal::as_str))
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
