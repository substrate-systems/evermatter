//! Store read windows (plan D2a, restated for a door process in D12). The engine reads the worker's
//! SQLite files read-only, one read transaction per request, and only while the worker has the store
//! open for it. A window holds the worker's read gate shared and begins after the gate's state, the
//! store's ids and the file identities match the frame; it ends before its reply is written. `close`
//! ends every window, drops every connection and only then acknowledges, so the worker can checkpoint,
//! copy or replace the store with no engine reader in the way.

use std::cell::RefCell;
use std::collections::HashMap;
use std::fs::{File, OpenOptions};
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::io::{AsRawFd, RawFd};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use rusqlite::functions::FunctionFlags;
use rusqlite::{Connection, OpenFlags};
use serde::Deserialize;

use crate::protocol::{FileIdentity, Reason, StoreRef};

/// The worker's collection store, which holds the store identity (`connection.STORE_FILENAME` in Python).
/// The integration test reads that constant and fails when the two disagree.
pub const STORE_FILE: &str = "collections.sqlite";
/// The stores that this engine reads and writes, each a `schema.SCHEMA_VERSION` as a text. A test looks for Python's own.
/// A store with another number may hold what the engine does not know, so Python answers there. From 26 on the store keeps
/// the history of each collection's shape (`record::keeps_shapes`).
pub const STORE_SCHEMAS: [&str; 2] = ["25", "26"];
/// The table of the custody mark file that holds a row once the worker has seen custody
/// (`session_emission.CUSTODY_TABLE`).
const CUSTODY_TABLE: &str = "custody";

/// SQLite calls the progress handler about every this many virtual machine steps; each call reads the clock.
pub const PROGRESS_STEPS: i32 = 1000;

/// What a window's work checks: its own deadline, whether a `close` cancelled it, and whether the peer
/// that asked has hung up.
#[derive(Debug)]
pub struct Control {
    deadline: Instant,
    cancelled: AtomicBool,
    /// The request's connection: a peer that hung up reads no reply.
    door: Option<RawFd>,
    /// A test's own clock: how many looks at it are left before the deadline. A release build never has one.
    looks: Option<AtomicI64>,
    /// The gate's state, for a window that no request waits for. Such a window can last for minutes, so it makes
    /// way as soon as the worker announces a transition.
    gate: Option<PathBuf>,
    /// The nearer end of a part of the work that has a time limit of its own (`within`).
    part: Mutex<Option<Clock>>,
}

/// The time that a part of a window's work has.
#[derive(Clone, Copy, Debug)]
enum Clock {
    Until(Instant),
    /// A test's own clock: how many looks at it are left.
    #[cfg(test)]
    Looks(i64),
}

/// The number in the file that this variable names is a test's own clock, so the machine's speed decides nothing.
const LOOKS: &str = "EVERMATTER_READ_ENGINE_LOOKS";

impl Control {
    fn new(deadline: Instant, door: Option<RawFd>, gate: Option<PathBuf>) -> Control {
        let given = std::env::var_os(LOOKS).filter(|_| cfg!(debug_assertions));
        let looks = given.and_then(|file| std::fs::read_to_string(file).ok()?.trim().parse().ok());
        Control {
            deadline,
            cancelled: AtomicBool::new(false),
            door,
            looks: looks.map(AtomicI64::new),
            gate,
            part: Mutex::new(None),
        }
    }

    /// A control with a deadline alone.
    pub fn until(deadline: Instant) -> Control {
        Control::new(deadline, None, None)
    }

    /// A control whose time ends after `looks` looks at the clock.
    #[cfg(test)]
    pub fn after(looks: i64) -> Control {
        let looks = Some(AtomicI64::new(looks));
        Control { looks, ..Control::until(Instant::now() + Duration::from_secs(60)) }
    }

    /// Does a part of the work that may take no longer than `limit`. When that time is over the request goes on without
    /// the part, so its end is no `stop_reason`: SQLite ends the part's statements, and `part_over` tells the two apart.
    pub fn within<T>(&self, limit: Duration, work: impl FnOnce() -> T) -> T {
        self.timed(Clock::Until(Instant::now() + limit), work)
    }

    /// As `within`, for a part whose time ends after `looks` looks at the clock.
    #[cfg(test)]
    pub fn within_looks<T>(&self, looks: i64, work: impl FnOnce() -> T) -> T {
        self.timed(Clock::Looks(looks), work)
    }

    fn timed<T>(&self, clock: Clock, work: impl FnOnce() -> T) -> T {
        *self.part.lock().unwrap_or_else(PoisonError::into_inner) = Some(clock);
        let done = work();
        *self.part.lock().unwrap_or_else(PoisonError::into_inner) = None;
        done
    }

    /// Whether the time of the current part is over.
    pub fn part_over(&self) -> bool {
        match self.part.lock().unwrap_or_else(PoisonError::into_inner).as_mut() {
            None => false,
            Some(Clock::Until(end)) => Instant::now() >= *end,
            #[cfg(test)]
            Some(Clock::Looks(left)) => {
                *left -= 1;
                *left < 0
            }
        }
    }

    /// The deadline itself, for a walk of the vault.
    pub fn deadline(&self) -> Instant {
        self.deadline
    }

    /// Whether the deadline is over: the check between rows, whose short statements end before SQLite calls the
    /// progress handler. Work that stops here refuses, for Python knows no answer from a part.
    pub fn late(&self) -> bool {
        let over = |looks: &AtomicI64| looks.fetch_sub(1, Ordering::Relaxed) <= 0;
        self.looks.as_ref().is_some_and(over) || Instant::now() >= self.deadline
    }

    /// The reason for a reading that gave no answer: the one to stop now, or `otherwise` while there is time.
    pub fn refusal(&self, otherwise: Reason) -> Reason {
        self.stop_reason().unwrap_or(otherwise)
    }

    /// The reason to stop now, if any. A cancellation wins: the worker is waiting on it.
    pub fn stop_reason(&self) -> Option<Reason> {
        if self.cancelled.load(Ordering::Acquire) {
            Some(Reason::StoreClosed)
        } else if self.late() {
            Some(Reason::Deadline)
        } else if self.door.is_some_and(hung_up) {
            Some(Reason::DoorGone)
        } else if self.gate.as_deref().is_some_and(|state| gate_state(state).is_none_or(|state| !state.open)) {
            Some(Reason::StoreClosed)
        } else {
            None
        }
    }
}

/// Whether the peer of `socket` closed its end: a one-byte peek that would return data or "try again" reads
/// end-of-file. It consumes nothing, so a next request stays in the socket.
fn hung_up(socket: RawFd) -> bool {
    let mut byte = 0u8;
    // SAFETY: a peek into a one-byte local buffer, on the request's connection, which outlives the request.
    unsafe {
        libc::recv(
            socket,
            (&mut byte as *mut u8).cast(),
            1,
            libc::MSG_PEEK | libc::MSG_DONTWAIT,
        ) == 0
    }
}

/// The fields of the gate's state that decide whether a window may start (`read_gate.State` in Python).
#[derive(Deserialize)]
struct GateState {
    open: bool,
    store_id: Option<String>,
    instance_id: Option<String>,
    fencing_token: Option<i64>,
}

fn gate_state(path: &Path) -> Option<GateState> {
    serde_json::from_slice(&std::fs::read(path).ok()?).ok()
}

/// The engine's own shared hold on the worker's gate for one window (design D12, D2a point 3). It never waits:
/// a transition that holds the gate, or has announced itself, leaves the window to Python.
fn hold_gate(store: &StoreRef) -> Result<File, Reason> {
    hold_gate_under(store, None)
}

/// The same hold for a save, which also needs the worker that granted it to be the store's writer still.
pub fn hold_gate_under(store: &StoreRef, fencing_token: Option<i64>) -> Result<File, Reason> {
    let lock = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW)
        .open(&store.gate.lock)
        .map_err(|_| Reason::StoreClosed)?;
    // SAFETY: flock on a descriptor that `lock` owns.
    if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_SH | libc::LOCK_NB) } != 0 {
        return Err(Reason::StoreClosed);
    }
    let state = gate_state(&store.gate.state).ok_or(Reason::StoreClosed)?;
    if !state.open {
        return Err(Reason::StoreClosed);
    }
    if state.store_id.as_deref() != Some(store.store_id.as_str())
        || state.instance_id.as_deref() != Some(store.instance_id.as_str())
    {
        return Err(Reason::IdentityMismatch);
    }
    if fencing_token.is_some() && state.fencing_token != fencing_token {
        return Err(Reason::StoreClosed);
    }
    Ok(lock)
}

thread_local! {
    // The window this thread is serving. SQLite's progress and busy handlers run on the thread that
    // steps the statement, so they find the right deadline here without a lock.
    static CURRENT: RefCell<Option<Arc<Control>>> = const { RefCell::new(None) };
}

fn current_stop() -> bool {
    CURRENT.with(|current| {
        current
            .borrow()
            .as_ref()
            .is_some_and(|control| control.stop_reason().is_some() || control.part_over())
    })
}

/// The SQL function that a statement asks for each row when one row can take long. SQLite calls the progress handler
/// only between its steps, and all the work of `bm25` on a row is one step.
pub const IN_TIME: &str = "evermatter_in_time";

/// Give the connection `IN_TIME`: true, or an error that ends the statement once the time is over.
pub fn add_clock(connection: &Connection) -> rusqlite::Result<()> {
    // It is not declared deterministic, so SQLite asks it again for each row.
    connection.create_scalar_function(IN_TIME, 1, FunctionFlags::SQLITE_UTF8, |_| {
        match CURRENT.with(|current| current.borrow().as_ref().is_some_and(|control| control.late())) {
            true => Err(rusqlite::Error::UserFunctionError("the time is over".into())),
            false => Ok(true),
        }
    })
}

/// Does `work` with the clock of `control`, as a window does.
#[cfg(test)]
pub fn during<T>(control: Control, work: impl FnOnce() -> T) -> T {
    CURRENT.with(|current| *current.borrow_mut() = Some(Arc::new(control)));
    let done = work();
    CURRENT.with(|current| *current.borrow_mut() = None);
    done
}

struct Pooled {
    connection: Connection,
    /// The file identity seen around the open. A pooled connection for a replaced file is dropped.
    identity: FileIdentity,
}

struct OpenStore {
    epoch: i64,
    pool: HashMap<PathBuf, Vec<Pooled>>,
}

struct State {
    open: Option<OpenStore>,
    /// Bumped by every close and reopen. A connection from an older generation is never pooled again.
    generation: u64,
    active: HashMap<u64, Arc<Control>>,
    next_window: u64,
}

pub struct Store {
    state: Mutex<State>,
    drained: Condvar,
}

/// What `hello` and `status` report about store access.
pub struct Snapshot {
    pub epoch: Option<i64>,
    pub active_windows: usize,
    pub pooled_connections: usize,
}

impl Default for Store {
    fn default() -> Store {
        Store::new()
    }
}

impl Store {
    /// The engine starts closed: it reads nothing until the worker grants an epoch.
    pub fn new() -> Store {
        Store {
            state: Mutex::new(State {
                open: None,
                generation: 0,
                active: HashMap::new(),
                next_window: 0,
            }),
            drained: Condvar::new(),
        }
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        // A request thread that panicked aborts the process (panic = "abort"), so a poisoned lock
        // only appears in tests; its state is still consistent because every update is one assignment.
        self.state
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    pub fn snapshot(&self) -> Snapshot {
        let state = self.lock();
        Snapshot {
            epoch: state.open.as_ref().map(|open| open.epoch),
            active_windows: state.active.len(),
            pooled_connections: state
                .open
                .as_ref()
                .map_or(0, |open| open.pool.values().map(Vec::len).sum()),
        }
    }

    /// End every window, drop every connection, then return. The caller acknowledges after this.
    pub fn close(&self) {
        let mut state = self.lock();
        state.open = None;
        state.generation += 1;
        for control in state.active.values() {
            control.cancelled.store(true, Ordering::Release);
        }
        while !state.active.is_empty() {
            state = self
                .drained
                .wait(state)
                .unwrap_or_else(|poisoned| poisoned.into_inner());
        }
    }

    /// Grant reads at `epoch`. A reopen at another epoch first ends the previous epoch's windows.
    pub fn reopen(&self, epoch: i64) {
        let mut state = self.lock();
        if state.open.as_ref().is_some_and(|open| open.epoch == epoch) {
            return;
        }
        drop(state);
        self.close();
        state = self.lock();
        state.open = Some(OpenStore {
            epoch,
            pool: HashMap::new(),
        });
        state.generation += 1;
    }

    /// Begin a request's window. Nothing is read when the store or its gate is closed or its identity
    /// differs. `door` is the connection that asked: the window stops once its peer hangs up. Without one, no request
    /// waits for the window.
    pub fn begin(
        self: &Arc<Store>,
        store: &StoreRef,
        deadline: Instant,
        door: Option<RawFd>,
    ) -> Result<Window, Reason> {
        let gate = door.is_none().then(|| store.gate.state.clone());
        self.window(store, Control::new(deadline, door, gate))
    }

    /// Begin the window in which a save is decided. It goes on when its door hangs up, for the store says what came of
    /// the save. It is as short as a read's, so it does not look at the gate again either.
    pub fn begin_save(self: &Arc<Store>, store: &StoreRef, deadline: Instant) -> Result<Window, Reason> {
        self.window(store, Control::until(deadline))
    }

    fn window(self: &Arc<Store>, store: &StoreRef, control: Control) -> Result<Window, Reason> {
        let control = Arc::new(control);
        let (key, generation) = {
            let mut state = self.lock();
            if state.open.is_none() {
                return Err(Reason::StoreClosed);
            }
            state.next_window += 1;
            let key = state.next_window;
            state.active.insert(key, control.clone());
            (key, state.generation)
        };
        CURRENT.with(|current| *current.borrow_mut() = Some(control.clone()));
        let mut window = Window {
            store: self.clone(),
            key,
            generation,
            control,
            root: store.root.clone(),
            files: store.files.clone(),
            held: Vec::new(),
            _gate: None,
            commit_seq: None,
        };
        if let Some(stop) = window.control.stop_reason() {
            return Err(stop);
        }
        window._gate = Some(hold_gate(store)?);
        for (name, expected) in &window.files {
            if FileIdentity::of(&window.root.join(name)) != Some(*expected) {
                return Err(Reason::IdentityMismatch);
            }
        }
        let main = window.read(Path::new(STORE_FILE))?;
        let (store_id, instance_id, commit_seq, schema, is_whole) =
            read_identity(main).map_err(|error| window.failure(&error))?;
        if store_id != store.store_id || instance_id != store.instance_id {
            return Err(Reason::IdentityMismatch);
        }
        if !schema.is_some_and(|schema| STORE_SCHEMAS.contains(&schema.as_str())) {
            return Err(Reason::StoreSchema);
        }
        if !is_whole {
            return Err(Reason::StoreError);
        }
        window.commit_seq = commit_seq;
        Ok(window)
    }

    fn take(&self, generation: u64, path: &Path, identity: FileIdentity) -> Option<Connection> {
        let mut state = self.lock();
        if state.generation != generation {
            return None;
        }
        let pool = state.open.as_mut()?.pool.get_mut(path)?;
        while let Some(pooled) = pool.pop() {
            if pooled.identity == identity {
                return Some(pooled.connection);
            }
        }
        None
    }

    fn give_back(&self, generation: u64, path: PathBuf, pooled: Pooled) {
        let mut state = self.lock();
        if state.generation == generation {
            if let Some(open) = state.open.as_mut() {
                open.pool.entry(path).or_default().push(pooled);
            }
        }
    }

    fn end(&self, key: u64) {
        let mut state = self.lock();
        state.active.remove(&key);
        if state.active.is_empty() {
            self.drained.notify_all();
        }
    }
}

/// The store's two ids, how many commits it counts, the number of its schema, and whether its migrations ended there.
type Identity = (String, String, Option<i64>, Option<String>, bool);

fn read_identity(connection: &Connection) -> rusqlite::Result<Identity> {
    connection.query_row(
        "SELECT (SELECT value FROM store_meta WHERE key = 'store_id'), \
                (SELECT value FROM store_meta WHERE key = 'instance_id'), \
                (SELECT value FROM store_meta WHERE key = 'commit_seq'), \
                (SELECT value FROM store_meta WHERE key = 'schema_version'), \
                (SELECT count(*) FROM alembic_version) = 1 \
                AND (SELECT version_num FROM alembic_version) IS (SELECT value FROM store_meta WHERE key = 'schema_version') \
                AND EXISTS(SELECT 1 FROM sqlite_schema WHERE name = 'store_mode' AND type = 'table')",
        [],
        |row| {
            Ok((
                row.get::<_, Option<String>>(0)?.unwrap_or_default(),
                row.get::<_, Option<String>>(1)?.unwrap_or_default(),
                Some(row.get::<_, String>(2)?.parse::<i64>().ok().filter(|seq| *seq >= 0)
                    .ok_or(rusqlite::Error::InvalidQuery)?),
                row.get(3)?,
                row.get(4)?,
            ))
        },
    )
}

fn open_read_only(path: &Path) -> rusqlite::Result<Connection> {
    // The read-only open flag is the URI `mode=ro` without percent-encoding the path.
    let mut connection = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    connection.pragma_update(None, "query_only", true)?;
    connection.progress_handler(PROGRESS_STEPS, Some(current_stop))?;
    add_clock(&connection)?;
    // A WAL reader waits only on recovery or a checkpoint's header swap; it waits within its own deadline.
    connection.busy_handler(Some(|_attempt: i32| {
        if current_stop() {
            return false;
        }
        std::thread::sleep(Duration::from_millis(2));
        true
    }))?;
    Ok(connection)
}

/// One request's read window. Every connection it holds is inside one read transaction, which ends
/// when the window drops: rolled back, then pooled, or closed after a `close`.
pub struct Window {
    store: Arc<Store>,
    key: u64,
    generation: u64,
    control: Arc<Control>,
    root: PathBuf,
    files: std::collections::BTreeMap<PathBuf, FileIdentity>,
    held: Vec<(PathBuf, Pooled)>,
    /// The engine's shared hold on the worker's gate, freed when the window drops.
    _gate: Option<File>,
    /// How many commits the store counts at the window's snapshot, which a read's reply names as its `revision`. A save
    /// compares its pages and relations with another number, `store_mode.revision`.
    pub commit_seq: Option<i64>,
}

impl Window {
    /// The reason to stop now. Work between SQLite statements calls this; statements check it themselves.
    pub fn check(&self) -> Result<(), Reason> {
        match self.control.stop_reason() {
            Some(reason) => Err(reason),
            None => Ok(()),
        }
    }

    /// Map a SQLite failure: the engine's own interrupt names its cause, anything else is a store error.
    /// A failure after the deadline or a close counts as that stop either way: Python serves the request.
    pub fn failure(&self, _error: &rusqlite::Error) -> Reason {
        self.control.stop_reason().unwrap_or(Reason::StoreError)
    }

    /// The window's stop signal, for work that holds one of its connections and so cannot borrow it.
    pub fn control(&self) -> Arc<Control> {
        self.control.clone()
    }

    /// Whether the request may open the file `name` under the root.
    pub fn granted(&self, name: &Path) -> bool {
        self.files.contains_key(name)
    }

    /// Whether the worker's custody mark is set in `file`, the session-emission file that every process of
    /// one service shares. A missing file means nothing was ever marked. The file is not one of the request's
    /// pinned files: it is read now, by a connection of its own that closes before the window ends.
    pub fn custody_marked(&self, file: &Path) -> Result<bool, Reason> {
        self.check()?;
        match file.try_exists() {
            Ok(true) => {}
            Ok(false) => return Ok(false),
            Err(_) => return Err(Reason::StoreError),
        }
        let fail = |error: rusqlite::Error| self.failure(&error);
        let connection = open_read_only(file).map_err(fail)?;
        let table: bool = connection
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?)",
                [CUSTODY_TABLE],
                |row| row.get(0),
            )
            .map_err(fail)?;
        if !table {
            return Ok(false);
        }
        connection
            .query_row(
                &format!("SELECT EXISTS(SELECT 1 FROM {CUSTODY_TABLE})"),
                [],
                |row| row.get(0),
            )
            .map_err(fail)
    }

    /// A connection that `read` opened before, for work that needs two of them at once.
    pub fn opened(&self, name: &Path) -> Result<&Connection, Reason> {
        let held = self.held.iter().find(|(held, _)| held == name);
        held.map(|(_, pooled)| &pooled.connection).ok_or(Reason::StoreError)
    }

    /// The connection for one of the request's files, inside this window's read transaction.
    /// A file the request did not name, or whose identity changed, is refused.
    pub fn read(&mut self, name: &Path) -> Result<&Connection, Reason> {
        if let Some(index) = self.held.iter().position(|(held, _)| held == name) {
            return Ok(&self.held[index].1.connection);
        }
        // A cancelled window opens nothing new: `close` is waiting for it to end.
        self.check()?;
        let expected = *self.files.get(name).ok_or(Reason::BadFrame)?;
        let path = self.root.join(name);
        let connection = match self.store.take(self.generation, &path, expected) {
            Some(connection) => connection,
            None => {
                let connection = open_read_only(&path).map_err(|error| self.failure(&error))?;
                if FileIdentity::of(&path) != Some(expected) {
                    return Err(Reason::IdentityMismatch);
                }
                connection
            }
        };
        // The first read takes the WAL snapshot; the identity check after it proves the snapshot is of
        // the file the worker pinned, not of a file renamed into its place since the stat above.
        let begun = connection
            .execute_batch("BEGIN DEFERRED; SELECT count(*) FROM sqlite_schema;")
            .map_err(|error| self.failure(&error));
        let pooled = Pooled {
            connection,
            identity: expected,
        };
        self.held.push((name.to_path_buf(), pooled));
        begun?;
        if FileIdentity::of(&path) != Some(expected) {
            return Err(Reason::IdentityMismatch);
        }
        let connection = &self.held.last().expect("just pushed").1.connection;
        // SQLite can read the leading pages of a file whose last page was only partly written.
        let page_size: u32 = connection.pragma_query_value(None, "page_size", |row| row.get(0))
            .map_err(|error| self.failure(&error))?;
        let size = std::fs::metadata(&path).map_err(|_| Reason::StoreError)?.len();
        if size.checked_rem(u64::from(page_size)) != Some(0) {
            return Err(Reason::StoreError);
        }
        Ok(connection)
    }
}

impl Drop for Window {
    fn drop(&mut self) {
        for (name, pooled) in self.held.drain(..) {
            // A connection that cannot end its transaction cleanly is closed rather than pooled.
            if pooled.connection.is_autocommit()
                || pooled.connection.execute_batch("ROLLBACK").is_ok()
            {
                self.store
                    .give_back(self.generation, self.root.join(name), pooled);
            }
        }
        CURRENT.with(|current| *current.borrow_mut() = None);
        self.store.end(self.key);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    use crate::protocol::GateRef;

    struct Fixture {
        dir: PathBuf,
        store: Arc<Store>,
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.dir);
        }
    }

    fn fixture(tag: &str) -> Fixture {
        let dir = std::env::temp_dir().join(format!("read-engine-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let writer = Connection::open(dir.join(STORE_FILE)).unwrap();
        writer
            .execute_batch(
                "PRAGMA journal_mode=WAL;
                 CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
                 INSERT INTO store_meta VALUES ('store_id','s-1'),('instance_id','i-1'),('commit_seq','7'),('schema_version','25');
                 CREATE TABLE alembic_version(version_num TEXT PRIMARY KEY) STRICT;
                 INSERT INTO alembic_version VALUES ('25');
                 CREATE TABLE store_mode(id INTEGER PRIMARY KEY, mode TEXT NOT NULL) STRICT;
                 INSERT INTO store_mode VALUES (1,'store');",
            )
            .unwrap();
        let store = Arc::new(Store::new());
        store.reopen(1);
        let fixture = Fixture { dir, store };
        std::fs::write(fixture.dir.join("read-gate.lock"), b"").unwrap();
        write_gate(&fixture, true);
        fixture
    }

    /// The gate state the worker would write for the fixture's store.
    fn write_gate(fixture: &Fixture, open: bool) {
        std::fs::write(
            fixture.dir.join("read-gate.json"),
            format!(r#"{{"epoch":1,"store_id":"s-1","instance_id":"i-1","fencing_token":1,"open":{open}}}"#),
        )
        .unwrap();
    }

    fn store_ref(fixture: &Fixture, instance_id: &str) -> StoreRef {
        let name = PathBuf::from(STORE_FILE);
        let identity = FileIdentity::of(&fixture.dir.join(&name)).unwrap();
        StoreRef {
            root: fixture.dir.clone(),
            store_id: "s-1".into(),
            instance_id: instance_id.into(),
            gate: GateRef {
                lock: fixture.dir.join("read-gate.lock"),
                state: fixture.dir.join("read-gate.json"),
            },
            files: BTreeMap::from([(name, identity)]),
        }
    }

    fn soon() -> Instant {
        Instant::now() + Duration::from_secs(5)
    }

    #[test]
    fn a_window_reads_the_custody_mark_from_the_shared_file_as_the_worker_wrote_it() {
        let fixture = fixture("custody");
        let window = fixture
            .store
            .begin(&store_ref(&fixture, "i-1"), soon(), None)
            .unwrap();
        let file = fixture.dir.join("session-emission.sqlite");
        assert_eq!(
            window.custody_marked(&file),
            Ok(false),
            "no file: nothing was ever marked"
        );
        // The worker's file in WAL mode, kept open by its own connection while the window reads it.
        let worker = Connection::open(&file).unwrap();
        worker
            .execute_batch(&format!(
                "PRAGMA journal_mode=WAL;
                 CREATE TABLE emission (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                 CREATE TABLE {CUSTODY_TABLE} (observed INTEGER PRIMARY KEY);"
            ))
            .unwrap();
        assert_eq!(
            window.custody_marked(&file),
            Ok(false),
            "a file with no mark"
        );
        worker
            .execute_batch(&format!("INSERT INTO {CUSTODY_TABLE} VALUES (1)"))
            .unwrap();
        assert_eq!(
            window.custody_marked(&file),
            Ok(true),
            "the mark the worker wrote after the window began"
        );
        drop(worker);
        for suffix in ["-wal", "-shm"] {
            let _ =
                std::fs::remove_file(fixture.dir.join(format!("session-emission.sqlite{suffix}")));
        }
        std::fs::write(&file, vec![b'x'; 4096]).unwrap();
        assert_eq!(
            window.custody_marked(&file),
            Err(Reason::StoreError),
            "an unreadable mark is not a guess"
        );
    }

    #[test]
    fn a_window_reads_the_store_revision_and_pools_its_connection_when_it_ends() {
        let fixture = fixture("revision");
        let window = fixture
            .store
            .begin(&store_ref(&fixture, "i-1"), soon(), None)
            .unwrap();
        assert_eq!(window.commit_seq, Some(7));
        assert_eq!(fixture.store.snapshot().active_windows, 1);
        drop(window);
        let after = fixture.store.snapshot();
        assert_eq!((after.active_windows, after.pooled_connections), (0, 1));
    }

    #[test]
    fn a_window_refuses_unrecognised_schema_and_commit_metadata() {
        let cases = [
            // The migrations ended at 25, so a store that says 26 is between the two.
            ("schema_version", "26", Reason::StoreError),
            ("schema_version", "24", Reason::StoreSchema),
            ("schema_version", "unknown", Reason::StoreSchema),
            ("commit_seq", "-1", Reason::StoreError),
            ("commit_seq", "1junk", Reason::StoreError),
        ];
        for (key, value, reason) in cases {
            let fixture = fixture("metadata");
            let writer = Connection::open(fixture.dir.join(STORE_FILE)).unwrap();
            writer.execute("UPDATE store_meta SET value = ? WHERE key = ?", [value, key]).unwrap();
            assert_eq!(
                fixture.store.begin(&store_ref(&fixture, "i-1"), soon(), None).err(),
                Some(reason),
                "{key} = {value}",
            );
        }
    }

    #[test]
    fn a_mismatched_instance_or_file_reads_nothing() {
        let fixture = fixture("mismatch");
        let mut replaced = store_ref(&fixture, "i-1");
        replaced
            .files
            .insert(PathBuf::from(STORE_FILE), FileIdentity { dev: 0, ino: 0 });
        assert_eq!(
            fixture.store.begin(&replaced, soon(), None).err(),
            Some(Reason::IdentityMismatch)
        );
        assert_eq!(
            fixture.store.snapshot().pooled_connections,
            0,
            "a file mismatch opens no connection"
        );
        // The instance id lives in the store, so checking it takes one read inside the window.
        let wrong_instance = fixture
            .store
            .begin(&store_ref(&fixture, "i-2"), soon(), None);
        assert_eq!(wrong_instance.err(), Some(Reason::IdentityMismatch));
        assert_eq!(fixture.store.snapshot().active_windows, 0);
    }

    #[test]
    fn a_gate_that_is_closed_or_held_by_a_transition_starts_no_window() {
        let fixture = fixture("gate");
        let begin = || {
            fixture
                .store
                .begin(&store_ref(&fixture, "i-1"), soon(), None)
                .err()
        };
        write_gate(&fixture, false);
        assert_eq!(
            begin(),
            Some(Reason::StoreClosed),
            "a transition announced itself"
        );
        write_gate(&fixture, true);
        // A separate open of the lock file, as the worker holds it: flock locks belong to open file descriptions.
        let worker = File::open(fixture.dir.join("read-gate.lock")).unwrap();
        // SAFETY: the file stays open for the call.
        assert_eq!(unsafe { libc::flock(worker.as_raw_fd(), libc::LOCK_EX) }, 0);
        assert_eq!(
            begin(),
            Some(Reason::StoreClosed),
            "a transition holds the gate"
        );
        drop(worker);
        assert_eq!(begin(), None);
        let window = fixture
            .store
            .begin(&store_ref(&fixture, "i-1"), soon(), None)
            .unwrap();
        let probe = File::open(fixture.dir.join("read-gate.lock")).unwrap();
        // SAFETY: the file stays open for the call.
        let exclusive = || unsafe { libc::flock(probe.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        assert_ne!(
            exclusive(),
            0,
            "a window holds the gate, so a transition waits for it"
        );
        drop(window);
        assert_eq!(exclusive(), 0, "an ended window holds nothing");
    }

    #[test]
    fn a_statement_for_a_door_that_hung_up_is_interrupted() {
        let fixture = fixture("hangup");
        let (engine_end, door_end) = std::os::unix::net::UnixStream::pair().unwrap();
        let mut window = fixture
            .store
            .begin(
                &store_ref(&fixture, "i-1"),
                Instant::now() + Duration::from_secs(60),
                Some(engine_end.as_raw_fd()),
            )
            .unwrap();
        drop(door_end);
        let connection = window.read(Path::new(STORE_FILE));
        let outcome = match connection {
            Ok(connection) => {
                let error = connection
                    .query_row("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n", [], |row| row.get::<_, i64>(0))
                    .unwrap_err();
                window.failure(&error)
            }
            Err(reason) => reason,
        };
        assert_eq!(outcome, Reason::DoorGone);
    }

    #[test]
    fn close_drops_every_connection_and_refuses_until_reopen() {
        let fixture = fixture("close");
        drop(
            fixture
                .store
                .begin(&store_ref(&fixture, "i-1"), soon(), None)
                .unwrap(),
        );
        fixture.store.close();
        let closed = fixture.store.snapshot();
        assert_eq!((closed.epoch, closed.pooled_connections), (None, 0));
        assert_eq!(
            fixture
                .store
                .begin(&store_ref(&fixture, "i-1"), soon(), None)
                .err(),
            Some(Reason::StoreClosed)
        );
        fixture.store.reopen(2);
        assert!(fixture
            .store
            .begin(&store_ref(&fixture, "i-1"), soon(), None)
            .is_ok());
    }

    #[test]
    fn close_waits_for_a_running_statement_which_it_interrupts() {
        let fixture = fixture("interrupt");
        let store = fixture.store.clone();
        let request = store_ref(&fixture, "i-1");
        let (begun, window_begun) = std::sync::mpsc::channel();
        let worker = std::thread::spawn(move || {
            let mut window = store
                .begin(&request, Instant::now() + Duration::from_secs(60), None)
                .unwrap();
            let connection = window.read(Path::new(STORE_FILE)).unwrap();
            // A close before this point refuses the window at its start, which is another path.
            begun.send(()).unwrap();
            let endless = connection.query_row(
                "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n",
                [],
                |row| row.get::<_, i64>(0),
            );
            let error = endless.unwrap_err();
            window.failure(&error)
        });
        window_begun.recv().unwrap();
        let started = Instant::now();
        fixture.store.close();
        assert!(started.elapsed() < Duration::from_secs(5));
        assert_eq!(worker.join().unwrap(), Reason::StoreClosed);
        assert_eq!(
            fixture.store.snapshot().pooled_connections,
            0,
            "the closed window's connection was dropped"
        );
    }

    #[test]
    fn a_statement_past_the_deadline_is_interrupted_as_a_deadline() {
        let fixture = fixture("deadline");
        let mut window = fixture
            .store
            .begin(
                &store_ref(&fixture, "i-1"),
                Instant::now() + Duration::from_millis(150),
                None,
            )
            .unwrap();
        let connection = window.read(Path::new(STORE_FILE)).unwrap();
        let started = Instant::now();
        let error = connection
            .query_row("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n", [], |row| row.get::<_, i64>(0))
            .unwrap_err();
        assert!(started.elapsed() < Duration::from_secs(2));
        assert_eq!(window.failure(&error), Reason::Deadline);
    }
}
