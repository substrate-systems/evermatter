//! Store read windows (plan D2a). The engine reads the worker's SQLite files read-only, one read
//! transaction per request, and only while the worker has the store open for it. A request's window
//! begins after its store id, instance id, epoch and file identities match the frame, and ends before
//! its reply is written. `close` ends every window, drops every connection and only then acknowledges,
//! so the worker can checkpoint, copy or replace the store with no engine reader in the way.

use std::cell::RefCell;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use rusqlite::{Connection, OpenFlags};

use crate::protocol::{FileIdentity, Reason, StoreRef};

/// The worker's collection store, which holds the store identity (`connection.STORE_FILENAME` in Python).
/// The integration test reads that constant and fails when the two disagree.
pub const STORE_FILE: &str = "collections.sqlite";
/// The table of the custody mark file that holds a row once the worker has seen custody
/// (`session_emission.CUSTODY_TABLE`).
const CUSTODY_TABLE: &str = "custody";

/// SQLite calls the progress handler about every this many virtual machine steps; each call reads the clock.
const PROGRESS_STEPS: i32 = 1000;

/// What a window's work checks: its own deadline, and whether a `close` cancelled it.
#[derive(Debug)]
pub struct Control {
    deadline: Instant,
    cancelled: AtomicBool,
}

impl Control {
    pub fn new(deadline: Instant) -> Control {
        Control {
            deadline,
            cancelled: AtomicBool::new(false),
        }
    }

    /// The reason to stop now, if any. A cancellation wins: the worker is waiting on it.
    pub fn stop_reason(&self) -> Option<Reason> {
        if self.cancelled.load(Ordering::Acquire) {
            Some(Reason::StoreClosed)
        } else if Instant::now() >= self.deadline {
            Some(Reason::Deadline)
        } else {
            None
        }
    }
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
            .is_some_and(|control| control.stop_reason().is_some())
    })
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

    /// Begin a request's window. Nothing is read when the store is closed or its identity differs.
    pub fn begin(self: &Arc<Store>, store: &StoreRef, deadline: Instant) -> Result<Window, Reason> {
        let control = Arc::new(Control::new(deadline));
        let (key, generation) = {
            let mut state = self.lock();
            let epoch = state
                .open
                .as_ref()
                .map(|open| open.epoch)
                .ok_or(Reason::StoreClosed)?;
            if epoch != store.epoch {
                return Err(Reason::IdentityMismatch);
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
            revision: None,
        };
        if let Some(stop) = window.control.stop_reason() {
            return Err(stop);
        }
        for (name, expected) in &window.files {
            if FileIdentity::of(&window.root.join(name)) != Some(*expected) {
                return Err(Reason::IdentityMismatch);
            }
        }
        let main = window.read(Path::new(STORE_FILE))?;
        let (store_id, instance_id, revision) =
            read_identity(main).map_err(|error| window.failure(&error))?;
        if store_id != store.store_id || instance_id != store.instance_id {
            return Err(Reason::IdentityMismatch);
        }
        window.revision = revision;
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

fn read_identity(connection: &Connection) -> rusqlite::Result<(String, String, Option<i64>)> {
    connection.query_row(
        "SELECT (SELECT value FROM store_meta WHERE key = 'store_id'), \
                (SELECT value FROM store_meta WHERE key = 'instance_id'), \
                (SELECT CAST(value AS INTEGER) FROM store_meta WHERE key = 'commit_seq')",
        [],
        |row| {
            Ok((
                row.get::<_, Option<String>>(0)?.unwrap_or_default(),
                row.get::<_, Option<String>>(1)?.unwrap_or_default(),
                row.get(2)?,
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
    /// The store's `commit_seq` at the window's snapshot.
    pub revision: Option<i64>,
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
            .query_row(&format!("SELECT EXISTS(SELECT 1 FROM {CUSTODY_TABLE})"), [], |row| row.get(0))
            .map_err(fail)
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
        Ok(&self.held.last().expect("just pushed").1.connection)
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
                 INSERT INTO store_meta VALUES ('store_id','s-1'),('instance_id','i-1'),('commit_seq','7');",
            )
            .unwrap();
        let store = Arc::new(Store::new());
        store.reopen(1);
        Fixture { dir, store }
    }

    fn store_ref(fixture: &Fixture, epoch: i64, instance_id: &str) -> StoreRef {
        let name = PathBuf::from(STORE_FILE);
        let identity = FileIdentity::of(&fixture.dir.join(&name)).unwrap();
        StoreRef {
            root: fixture.dir.clone(),
            store_id: "s-1".into(),
            instance_id: instance_id.into(),
            epoch,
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
            .begin(&store_ref(&fixture, 1, "i-1"), soon())
            .unwrap();
        let file = fixture.dir.join("session-emission.sqlite");
        assert_eq!(window.custody_marked(&file), Ok(false), "no file: nothing was ever marked");
        // The worker's file in WAL mode, kept open by its own connection while the window reads it.
        let worker = Connection::open(&file).unwrap();
        worker
            .execute_batch(&format!(
                "PRAGMA journal_mode=WAL;
                 CREATE TABLE emission (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                 CREATE TABLE {CUSTODY_TABLE} (observed INTEGER PRIMARY KEY);"
            ))
            .unwrap();
        assert_eq!(window.custody_marked(&file), Ok(false), "a file with no mark");
        worker
            .execute_batch(&format!("INSERT INTO {CUSTODY_TABLE} VALUES (1)"))
            .unwrap();
        assert_eq!(window.custody_marked(&file), Ok(true), "the mark the worker wrote after the window began");
        drop(worker);
        for suffix in ["-wal", "-shm"] {
            let _ = std::fs::remove_file(fixture.dir.join(format!("session-emission.sqlite{suffix}")));
        }
        std::fs::write(&file, vec![b'x'; 4096]).unwrap();
        assert_eq!(window.custody_marked(&file), Err(Reason::StoreError), "an unreadable mark is not a guess");
    }

    #[test]
    fn a_window_reads_the_store_revision_and_pools_its_connection_when_it_ends() {
        let fixture = fixture("revision");
        let window = fixture
            .store
            .begin(&store_ref(&fixture, 1, "i-1"), soon())
            .unwrap();
        assert_eq!(window.revision, Some(7));
        assert_eq!(fixture.store.snapshot().active_windows, 1);
        drop(window);
        let after = fixture.store.snapshot();
        assert_eq!((after.active_windows, after.pooled_connections), (0, 1));
    }

    #[test]
    fn a_mismatched_epoch_instance_or_file_reads_nothing() {
        let fixture = fixture("mismatch");
        let wrong_epoch = fixture.store.begin(&store_ref(&fixture, 2, "i-1"), soon());
        assert_eq!(wrong_epoch.err(), Some(Reason::IdentityMismatch));
        let mut replaced = store_ref(&fixture, 1, "i-1");
        replaced
            .files
            .insert(PathBuf::from(STORE_FILE), FileIdentity { dev: 0, ino: 0 });
        assert_eq!(
            fixture.store.begin(&replaced, soon()).err(),
            Some(Reason::IdentityMismatch)
        );
        assert_eq!(
            fixture.store.snapshot().pooled_connections,
            0,
            "an epoch or file mismatch opens no connection"
        );
        // The instance id lives in the store, so checking it takes one read inside the window.
        let wrong_instance = fixture.store.begin(&store_ref(&fixture, 1, "i-2"), soon());
        assert_eq!(wrong_instance.err(), Some(Reason::IdentityMismatch));
        assert_eq!(fixture.store.snapshot().active_windows, 0);
    }

    #[test]
    fn close_drops_every_connection_and_refuses_until_reopen() {
        let fixture = fixture("close");
        drop(
            fixture
                .store
                .begin(&store_ref(&fixture, 1, "i-1"), soon())
                .unwrap(),
        );
        fixture.store.close();
        let closed = fixture.store.snapshot();
        assert_eq!((closed.epoch, closed.pooled_connections), (None, 0));
        assert_eq!(
            fixture
                .store
                .begin(&store_ref(&fixture, 1, "i-1"), soon())
                .err(),
            Some(Reason::StoreClosed)
        );
        fixture.store.reopen(2);
        assert!(fixture
            .store
            .begin(&store_ref(&fixture, 2, "i-1"), soon())
            .is_ok());
    }

    #[test]
    fn close_waits_for_a_running_statement_which_it_interrupts() {
        let fixture = fixture("interrupt");
        let store = fixture.store.clone();
        let request = store_ref(&fixture, 1, "i-1");
        let worker = std::thread::spawn(move || {
            let mut window = store
                .begin(&request, Instant::now() + Duration::from_secs(60))
                .unwrap();
            let connection = window.read(Path::new(STORE_FILE)).unwrap();
            let endless = connection.query_row(
                "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n",
                [],
                |row| row.get::<_, i64>(0),
            );
            let error = endless.unwrap_err();
            window.failure(&error)
        });
        while fixture.store.snapshot().active_windows == 0 {
            std::thread::sleep(Duration::from_millis(5));
        }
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
                &store_ref(&fixture, 1, "i-1"),
                Instant::now() + Duration::from_millis(150),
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
