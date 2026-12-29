//! What the engine keeps in memory between requests: the query encoders and the rows of the vector sidecars.
//!
//! Both take seconds to load, so a request that finds one missing starts the load on a thread of its own and
//! refuses; Python answers until it is there. A small vault's load ends while the request can wait for it. Everything
//! here together stays within the memory grant: a load starts only when there is room for it, and what a request brings
//! to a later state of its file is counted anew.

pub mod matrix;
pub mod pictures;
pub mod proof;

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use rusqlite::Connection;
use serde_json::{json, Value};

use crate::encoder::{Encoder, Settings};
use crate::protocol::{Place, Reason, StoreRef};
use crate::recall::{Corpora, Corpus, PageLoad, PageWords, Stand, WordLoad, WordRules, World};
use crate::store::{Control, Store, STORE_FILE};
use matrix::{Matrix, Partial, Table, Token, Units};
use pictures::Pictures;

/// Kept out of what the grant can hold: the connections' page caches and the requests themselves.
const RESERVE: u64 = 128 << 20;
/// The longest that one store window of a load may last, and the longest that a load waits for the store to open again.
const LOAD: Duration = Duration::from_secs(180);
/// A request waits for loads of so many bytes together, and for so long. More does not load in that time, and then
/// waiting would only delay Python's answer.
const QUICK: u64 = 32 << 20;
const PATIENCE: Duration = Duration::from_millis(250);
/// After a load that what the files hold made fail, requests are refused with that reason for so long, and then it is
/// tried again, since a repair may have come. Without this pause every request would start the same load, and be told
/// that it is under way.
const PAUSE: Duration = Duration::from_secs(30);
/// How often a load looks whether the store is open again.
const CLOSED: Duration = Duration::from_millis(250);

/// One resident thing: what it was asked for with, and where it stands.
struct Slot<K, V> {
    key: Option<K>,
    state: State<V>,
    bytes: u64,
    loaded_ms: u64,
}

enum State<V> {
    Absent,
    Loading,
    Ready(Arc<V>),
    /// It could not be loaded from the files as they were then.
    Paused(Reason, Instant),
}

impl<K, V> Default for Slot<K, V> {
    fn default() -> Slot<K, V> {
        Slot { key: None, state: State::Absent, bytes: 0, loaded_ms: 0 }
    }
}

impl<K: PartialEq, V> Slot<K, V> {
    fn end(&mut self, key: &K, found: Result<(V, u64), Reason>, started: Instant) {
        if self.key.as_ref() != Some(key) || !matches!(self.state, State::Loading) {
            return;
        }
        self.loaded_ms = started.elapsed().as_millis() as u64;
        self.bytes = 0;
        self.state = match found {
            Ok((value, bytes)) => {
                self.bytes = bytes;
                State::Ready(Arc::new(value))
            }
            // The store closed or changed under the load, or outgrew its room: the next request tries again.
            Err(Reason::StoreClosed | Reason::IdentityMismatch | Reason::Warming) => State::Absent,
            Err(reason) => State::Paused(reason, Instant::now()),
        };
    }

    /// How many bytes it is loading.
    fn loading(&self) -> Option<u64> {
        matches!(self.state, State::Loading).then_some(self.bytes)
    }

    fn report(&self) -> Value {
        let state = match &self.state {
            State::Absent => "absent",
            State::Loading => "loading",
            State::Ready(_) => "ready",
            State::Paused(reason, _) => reason.as_str(),
        };
        json!({"state": state, "bytes": self.bytes, "loaded_ms": self.loaded_ms})
    }
}

#[derive(Default)]
struct Held {
    encoder: Slot<Settings, Encoder>,
    picture_encoder: Slot<Settings, Encoder>,
    pages: Slot<Place, Matrix>,
    units: Slot<Place, Matrix<Units>>,
    pictures: Slot<Place, Pictures>,
    words: Slot<Place, Mutex<Corpora>>,
    page_words: Slot<Place, Mutex<PageWords>>,
}

impl Held {
    fn bytes(&self) -> u64 {
        let encoders = self.encoder.bytes + self.picture_encoder.bytes;
        let vectors = self.pages.bytes + self.units.bytes + self.pictures.bytes;
        encoders + vectors + self.words.bytes + self.page_words.bytes
    }

    /// How many bytes are loading. None when nothing is.
    fn loading(&self) -> Option<u64> {
        let encoders = [self.encoder.loading(), self.picture_encoder.loading()];
        let vectors = [self.pages.loading(), self.units.loading(), self.pictures.loading()];
        let words = [self.words.loading(), self.page_words.loading()];
        encoders.into_iter().chain(vectors).chain(words).flatten().reduce(|one, other| one + other)
    }
}

/// Which of the resident things a function is about.
type Which<K, V> = fn(&mut Held) -> &mut Slot<K, V>;

const PAGES: Which<Place, Matrix> = |held| &mut held.pages;
const UNITS: Which<Place, Matrix<Units>> = |held| &mut held.units;
const PICTURES: Which<Place, Pictures> = |held| &mut held.pictures;
const WORDS: Which<Place, Mutex<Corpora>> = |held| &mut held.words;
const PAGE_WORDS: Which<Place, Mutex<PageWords>> = |held| &mut held.page_words;

pub struct Resident {
    store: Arc<Store>,
    grant: Option<u64>,
    held: Mutex<Held>,
    /// A load has ended.
    ended: Condvar,
}

impl Resident {
    pub fn new(store: Arc<Store>, grant: Option<u64>) -> Arc<Resident> {
        Arc::new(Resident { store, grant, held: Mutex::default(), ended: Condvar::new() })
    }

    fn lock(&self) -> MutexGuard<'_, Held> {
        self.held.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    pub fn report(&self) -> Value {
        let held = self.lock();
        json!({
            "encoder": held.encoder.report(),
            "picture_encoder": held.picture_encoder.report(),
            "page_vectors": held.pages.report(),
            "unit_vectors": held.units.report(),
            "picture_vectors": held.pictures.report(),
            "task_words": held.words.report(),
            "page_words": held.page_words.report(),
        })
    }

    /// Wait until nothing loads. False when that takes longer than a request may wait.
    pub fn settled(&self, deadline: Instant) -> bool {
        let until = deadline.min(Instant::now() + PATIENCE);
        let mut held = self.lock();
        while let Some(bytes) = held.loading() {
            let left = until.saturating_duration_since(Instant::now());
            if bytes > QUICK || left.is_zero() {
                return false;
            }
            held = self.ended.wait_timeout(held, left).unwrap_or_else(|poisoned| poisoned.into_inner()).0;
        }
        true
    }

    /// The encoder with these settings, once it is loaded.
    pub fn encoder(self: &Arc<Self>, settings: &Settings) -> Result<Arc<Encoder>, Reason> {
        let which: Which<Settings, Encoder> =
            if settings.output.is_some() { |held| &mut held.picture_encoder } else { |held| &mut held.encoder };
        if let Some(encoder) = self.known(which, settings)? {
            return Ok(encoder);
        }
        let lane = if settings.output.is_some() { Reason::ImageLane } else { Reason::VectorLane };
        // The weights' file is close to what the open model holds of them.
        let bytes = settings.bytes().map_err(|_| lane)?;
        let key = settings.clone();
        Err(self.start(which, key.clone(), bytes, move |_| {
            Encoder::open(&key).map(|encoder| (encoder, bytes)).map_err(|_| lane)
        }))
    }

    /// The rows of the vector sidecar `file` at the state that `conn` reads. A state a few commits later than the
    /// resident one is caught up with here; any other is loaded again.
    pub fn pages(
        self: &Arc<Self>,
        conn: &Connection,
        store: &StoreRef,
        file: &Path,
        width: usize,
        control: &Control,
    ) -> Result<Arc<Matrix>, Reason> {
        self.rows(PAGES, conn, store, file, width, control)
    }

    /// The vectors of the units in the same `file`. Only a search that ranks units loads them.
    pub fn units(
        self: &Arc<Self>,
        conn: &Connection,
        store: &StoreRef,
        file: &Path,
        width: usize,
        control: &Control,
    ) -> Result<Arc<Matrix<Units>>, Reason> {
        self.rows(UNITS, conn, store, file, width, control)
    }

    fn rows<T: Table>(
        self: &Arc<Self>,
        which: Which<Place, Matrix<T>>,
        conn: &Connection,
        store: &StoreRef,
        file: &Path,
        width: usize,
        control: &Control,
    ) -> Result<Arc<Matrix<T>>, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        let now = Token::of::<T>(conn).map_err(fail)?;
        let place = store.place(file);
        let mut read = Partial::new(width);
        if let Some(matrix) = self.known(which, &place)?.filter(|matrix| matrix.width() == width) {
            if matrix.token == now {
                return Ok(matrix);
            }
            if let Some(next) = matrix.follow(conn, now, control)? {
                let next = Arc::new(next);
                let mut held = self.lock();
                // Another request may have caught up further meanwhile.
                let slot = which(&mut held);
                let newer = matches!(&slot.state, State::Ready(newest) if next.token.follows(&newest.token));
                if !newer || slot.key.as_ref() != Some(&place) {
                    return Ok(next);
                }
                slot.state = State::Ready(next.clone());
                if self.recount(&mut held, which, next.bytes() as u64) {
                    return Ok(next);
                }
            }
            // This request reads an older state than another one already did: the rows are not at fault.
            if matrix.token.follows(&now) {
                return Err(Reason::Warming);
            }
            read = Partial::of(&matrix);
        }
        let bytes = Matrix::<T>::size(conn, width).map_err(fail)?;
        let (store, file) = (only(store, file), file.to_path_buf());
        Err(self.start(which, place, bytes as u64, move |resident| {
            let matrix = resident.windows(&store, &file, |conn, control| read.read(conn, bytes, control));
            // More rows came meanwhile than the room was made for: the next request makes it anew.
            let matrix = matrix.map_err(|reason| if reason == Reason::MemoryGrant { Reason::Warming } else { reason })?;
            let bytes = matrix.bytes() as u64;
            Ok((matrix, bytes))
        }))
    }

    /// What `read` makes of `file`, in one store window after another. Where one ends early, to let the worker pass or
    /// because it lasted too long, `read` goes on in the next from what it has.
    fn windows<T>(
        &self,
        store: &StoreRef,
        file: &Path,
        mut read: impl FnMut(&Connection, &Control) -> Result<T, Reason>,
    ) -> Result<T, Reason> {
        let mut opened = Instant::now();
        loop {
            let found = self.store.begin(store, Instant::now() + LOAD, None).and_then(|mut window| {
                opened = Instant::now();
                let control = window.control();
                read(window.read(file)?, &control)
            });
            match found {
                Err(Reason::Deadline | Reason::StoreClosed) if opened.elapsed() < 2 * LOAD => std::thread::sleep(CLOSED),
                found => return found,
            }
        }
    }

    /// The rows of the picture sidecar `file` at the state that `conn` reads. They load in a moment, so another
    /// state is a new load.
    pub fn pictures(
        self: &Arc<Self>,
        conn: &Connection,
        store: &StoreRef,
        file: &Path,
        control: &Control,
    ) -> Result<Arc<Pictures>, Reason> {
        let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
        let now = Token::read(conn).map_err(fail)?;
        if let Some(pictures) = self.known(PICTURES, &store.place(file))? {
            if pictures.token == now {
                return Ok(pictures);
            }
            if pictures.token.follows(&now) {
                return Err(Reason::Warming);
            }
        }
        let bytes = Pictures::size(conn).map_err(fail)?;
        Err(self.read(PICTURES, store, file, bytes, move |conn, control| {
            Pictures::load(conn, bytes, control).map(|pictures| (pictures.bytes() as u64, pictures))
        }))
    }

    /// What `read` makes of the words of the pages that a task may lead to, at the state that `conn` reads. A state a
    /// few commits later than the held one is caught up with here; any other is loaded again.
    pub fn words<T>(
        self: &Arc<Self>,
        conn: &Connection,
        store: &StoreRef,
        world: &Arc<World>,
        rules: &Arc<WordRules>,
        control: &Control,
        read: impl FnOnce(&Corpora) -> Result<T, Reason>,
    ) -> Result<T, Reason> {
        let mut load = WordLoad::new(world.clone(), rules.clone());
        self.followed(
            WORDS,
            store,
            read,
            |words| words.follow(conn, world, rules, control),
            || Corpora::size(conn, world).map_err(|_| control.stop_reason().unwrap_or(Reason::StoreError)),
            move |conn, control| load.read(conn, control).map(|words| (words.bytes(), words)),
        )
    }

    /// What `read` makes of the words of every page outside the `raw` folders, at the state that `conn` reads.
    pub fn page_words<T>(
        self: &Arc<Self>,
        conn: &Connection,
        store: &StoreRef,
        raw: &[String],
        control: &Control,
        read: impl FnOnce(&Corpus) -> Result<T, Reason>,
    ) -> Result<T, Reason> {
        let mut load = PageLoad::new(raw.to_vec());
        self.followed(
            PAGE_WORDS,
            store,
            |words| read(&words.pages),
            |words| words.follow(conn, raw, control),
            || PageWords::size(conn).map_err(|_| control.stop_reason().unwrap_or(Reason::StoreError)),
            move |conn, control| load.read(conn, control).map(|words| (words.pages.bytes(), words)),
        )
    }

    /// What `read` makes of a value of the store that `follow` brings to the request's own state. A value that it
    /// cannot bring there, or that grew past the grant, is loaded anew, by `load`, within the `size` that a request can
    /// tell before.
    fn followed<V: Send + 'static, T>(
        self: &Arc<Self>,
        which: Which<Place, Mutex<V>>,
        store: &StoreRef,
        read: impl FnOnce(&V) -> Result<T, Reason>,
        follow: impl FnOnce(&mut V) -> Result<Stand, Reason>,
        size: impl FnOnce() -> Result<u64, Reason>,
        mut load: impl FnMut(&Connection, &Control) -> Result<(u64, V), Reason> + Send + 'static,
    ) -> Result<T, Reason> {
        let place = store.place(Path::new(STORE_FILE));
        if let Some(value) = self.known(which, &place)? {
            // The lock is kept while it is read, so that no other recall moves it on meanwhile.
            let mut now = value.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
            match follow(&mut now)? {
                Stand::Moved(bytes) if !self.counted(which, &value, bytes) => {}
                Stand::Current | Stand::Moved(_) => return read(&now),
                Stand::Older => return Err(Reason::Warming),
                Stand::Lost => {}
            }
        }
        let bytes = size()?;
        let store = only(store, Path::new(STORE_FILE));
        Err(self.start(which, place, bytes, move |resident| {
            let (held, value) = resident.windows(&store, Path::new(STORE_FILE), &mut load)?;
            // The room was made for so much, and no more.
            if held > bytes { Err(Reason::MemoryGrant) } else { Ok((Mutex::new(value), held)) }
        }))
    }

    /// Count a held `value` that a request has just changed at its `bytes`. False when it had to go.
    fn counted<V>(&self, which: Which<Place, V>, value: &Arc<V>, bytes: u64) -> bool {
        let mut held = self.lock();
        // A value that another request has let go meanwhile is no longer held, only read.
        let holds = matches!(&which(&mut held).state, State::Ready(kept) if Arc::ptr_eq(kept, value));
        !holds || self.recount(&mut held, which, bytes)
    }

    /// Count what `which` holds at `bytes`. When the grant has no room for so many it is let go, and the answer is
    /// false: a new load may take less, and it tells the request when there is no room for that either.
    fn recount<K, V>(&self, held: &mut Held, which: Which<K, V>, bytes: u64) -> bool {
        which(held).bytes = bytes;
        let fits = self.fits(held, 0) && matches!(which(held).state, State::Ready(_));
        if !fits {
            *which(held) = Slot::default();
        }
        fits
    }

    /// Whether the grant has room for `more` bytes beside what is held. An engine without a grant holds nothing.
    /// The vectors of the units go when that makes the room: the fewest searches need them.
    fn fits(&self, held: &mut Held, more: u64) -> bool {
        let over = (RESERVE + held.bytes() + more).saturating_sub(self.grant.unwrap_or(0));
        let spare = if matches!(held.units.state, State::Ready(_)) { held.units.bytes } else { 0 };
        if over > 0 && over <= spare {
            held.units = Slot::default();
        }
        over <= spare
    }

    /// Whether a search has met pictures, so that the next one needs its query among them.
    pub fn pictured(&self) -> bool {
        matches!(self.lock().pictures.state, State::Ready(_))
    }

    /// The value under this key, or none when nothing under it was ever asked for.
    fn known<K: PartialEq, V>(&self, which: Which<K, V>, key: &K) -> Result<Option<Arc<V>>, Reason> {
        let mut held = self.lock();
        let slot = which(&mut held);
        match &slot.state {
            _ if slot.key.as_ref() != Some(key) => Ok(None),
            State::Ready(value) => Ok(Some(value.clone())),
            State::Loading => Err(Reason::Warming),
            State::Paused(reason, since) if since.elapsed() < PAUSE => Err(*reason),
            State::Paused(..) | State::Absent => Ok(None),
        }
    }

    /// Load `file` on a thread of its own, in a store window of its own.
    fn read<V: Send + Sync + 'static>(
        self: &Arc<Self>,
        which: Which<Place, V>,
        store: &StoreRef,
        file: &Path,
        bytes: usize,
        load: impl FnOnce(&Connection, &Control) -> Result<(u64, V), Reason> + Send + 'static,
    ) -> Reason {
        let (store, file) = (only(store, file), file.to_path_buf());
        self.start(which, store.place(&file), bytes as u64, move |resident| {
            let mut window = resident.store.begin(&store, Instant::now() + LOAD, None)?;
            let control = window.control();
            load(window.read(&file)?, &control).map(|(bytes, value)| (value, bytes))
        })
    }

    /// Start a load of `bytes` when the grant has room for it. The reason says why this request is not served.
    fn start<K, V>(
        self: &Arc<Self>,
        which: Which<K, V>,
        key: K,
        bytes: u64,
        open: impl FnOnce(&Resident) -> Result<(V, u64), Reason> + Send + 'static,
    ) -> Reason
    where
        K: Clone + PartialEq + Send + 'static,
        V: Send + Sync + 'static,
    {
        let mut held = self.lock();
        let slot = which(&mut held);
        if slot.key.as_ref() == Some(&key) && matches!(slot.state, State::Loading) {
            return Reason::Warming;
        }
        // The old value goes first, so that a new load never holds two.
        *slot = Slot::default();
        if !self.fits(&mut held, bytes) {
            return Reason::MemoryGrant;
        }
        *which(&mut held) = Slot { key: Some(key.clone()), state: State::Loading, bytes, loaded_ms: 0 };
        drop(held);
        let resident = self.clone();
        std::thread::spawn(move || {
            let started = Instant::now();
            let found = open(&resident);
            which(&mut resident.lock()).end(&key, found, started);
            resident.ended.notify_all();
        });
        Reason::Warming
    }
}

/// The store with this file alone, beside the one that holds its identity.
fn only(store: &StoreRef, file: &Path) -> StoreRef {
    let files = store.files.iter().filter(|(name, _)| [Path::new(STORE_FILE), file].contains(&name.as_path()));
    let files: BTreeMap<_, _> = files.map(|(name, identity)| (name.clone(), *identity)).collect();
    StoreRef { files, ..store.clone() }
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;
    use std::sync::mpsc::channel;

    use crate::protocol::{FileIdentity, GateRef};

    use super::matrix::tests::{put, put_units, sidecar, WIDTH};
    use super::*;

    fn place(ino: u64) -> Place {
        (PathBuf::from("rows"), Some(FileIdentity { dev: 1, ino }))
    }

    /// A request that does not wait for a small load is lost, and one that waits for a large load only comes late.
    #[test]
    fn a_request_waits_for_a_small_load_and_not_for_a_large_one() {
        let settled = |resident: &Resident| resident.settled(Instant::now() + Duration::from_secs(60));
        for (bytes, waits) in [(QUICK, true), (QUICK + 1, false)] {
            let resident = Resident::new(Arc::new(Store::new()), Some(1 << 30));
            assert!(settled(&resident), "nothing loads");
            let (end, wait) = channel::<()>();
            let started = resident.start(PAGES, place(1), bytes, move |_| {
                let _ = wait.recv();
                Err(Reason::VectorLane)
            });
            assert_eq!(started, Reason::Warming);
            let asked = Instant::now();
            assert!(!settled(&resident), "the load goes on");
            assert_eq!(asked.elapsed() >= PATIENCE, waits);
            drop(end);
            assert!((0..200).any(|_| settled(&resident) || { std::thread::sleep(PATIENCE / 10); false }));
        }
    }

    /// A request that is told `warming` asks again, so a load that always fails would run without end behind it. And one
    /// that is never tried again leaves every search to Python until a restart, also after the bad row is repaired.
    #[test]
    fn a_load_that_the_files_make_fail_is_refused_with_its_own_reason_and_tried_again_later() {
        let stored = [Reason::ProjectionBehind, Reason::VectorLane, Reason::ImageLane, Reason::MemoryGrant];
        for reason in stored.into_iter().chain([Reason::StoreClosed, Reason::Warming]) {
            let known = if stored.contains(&reason) { Err(reason) } else { Ok(()) };
            let resident = Resident::new(Arc::new(Store::new()), Some(1 << 30));
            assert_eq!(resident.start(PAGES, place(1), 1, move |_| Err(reason)), Reason::Warming);
            assert!((0..200).any(|_| resident.settled(Instant::now() + Duration::from_secs(60))));
            let asked = || resident.known(PAGES, &place(1)).map(|found| assert!(found.is_none()));
            assert_eq!(asked(), known);
            if let State::Paused(_, since) = &mut resident.lock().pages.state {
                *since -= PAUSE;
            }
            assert_eq!(asked(), Ok(()));
        }
    }

    /// The two resident things that follow the store, each as a request reads it, with a grant that has so much room beside
    /// what was loaded: how many bytes count as loaded, what a read finds before and after a save, and how many count then.
    fn followed_with(room: u64) -> [(u64, [Result<usize, Reason>; 2], u64); 2] {
        let control = Control::until(Instant::now() + Duration::from_secs(20));
        let gate = GateRef { lock: PathBuf::new(), state: PathBuf::new() };
        let (store_id, instance_id) = (String::new(), String::new());
        let store = StoreRef { root: PathBuf::from("vault"), store_id, instance_id, gate, files: BTreeMap::new() };
        let resident = |bytes: u64| Resident::new(Arc::new(Store::new()), Some(RESERVE + bytes + room));

        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE pages (path TEXT, in_kb INTEGER); CREATE TABLE fts (stemmed TEXT);
             CREATE TABLE catalogue_changes (seq INTEGER PRIMARY KEY, path TEXT, stamp BLOB DEFAULT x'01');",
        )
        .unwrap();
        for (event, row) in [("insert", "new"), ("update", "new"), ("delete", "old")] {
            conn.execute_batch(&format!(
                "CREATE TRIGGER catalogue_change_pages_{event} AFTER {event} ON pages
                     BEGIN INSERT INTO catalogue_changes (path) VALUES ({row}.path); END;"
            ))
            .unwrap();
        }
        conn.execute_batch("INSERT INTO pages VALUES ('page 1', 1); INSERT INTO fts VALUES ('tide');").unwrap();
        let words = PageLoad::new(Vec::new()).read(&conn, &control).unwrap();
        let bytes = words.pages.bytes();
        let held = resident(bytes);
        let (key, state) = (Some(store.place(Path::new(STORE_FILE))), State::Ready(Arc::new(Mutex::new(words))));
        held.lock().page_words = Slot { key, state, bytes, loaded_ms: 0 };
        let read = || held.page_words(&conn, &store, &[], &control, |pages| Ok(pages.frequency("ebb")));
        let before = read();
        conn.execute_batch("UPDATE fts SET stemmed = 'tide ebb'; UPDATE pages SET in_kb = 1;").unwrap();
        let found = [before, read()];
        let words = (bytes, found, held.lock().page_words.bytes);

        let (conn, file) = (sidecar(), Path::new("rows"));
        let rows = Partial::new(WIDTH).read(&conn, usize::MAX, &control).unwrap();
        let bytes = rows.bytes() as u64;
        let held = resident(bytes);
        let (key, state) = (Some(store.place(file)), State::Ready(Arc::new(rows)));
        held.lock().pages = Slot { key, state, bytes, loaded_ms: 0 };
        let read = || {
            let new = |rows: Arc<Matrix>| rows.spans().filter(|(path, _)| *path == "a new page.md").count();
            held.pages(&conn, &store, file, WIDTH, &control).map(new)
        };
        let before = read();
        put(&conn, "a new page.md", 0, 5001);
        conn.execute_batch(
            "INSERT INTO chunk_path_log VALUES ('a new page.md', 8);
             UPDATE meta SET value = 8 WHERE key IN ('generation', 'chunk_path_log_upto');",
        )
        .unwrap();
        let found = [before, read()];
        let rows = (bytes, found, held.lock().pages.bytes);
        [words, rows]
    }

    /// A value grows with the saves that it follows. Counted at the size of its load, it takes the engine past its grant,
    /// and the status shows nothing of it.
    #[test]
    fn what_follows_the_store_is_counted_anew_and_goes_when_the_grant_has_no_room_for_it() {
        if !matrix::halves() {
            return;
        }
        for (loaded, found, counted) in followed_with(1 << 20) {
            assert_eq!(found, [Ok(0), Ok(1)]);
            assert!(counted > loaded, "{counted} after {loaded}");
        }
        for (_, found, counted) in followed_with(0) {
            assert_eq!((found, counted), ([Ok(0), Err(Reason::MemoryGrant)], 0));
        }
    }

    /// Few searches rank units. Their vectors must not push out what the others need, nor go where that gives none of it
    /// room: each search for units would read them all again.
    #[test]
    fn the_vectors_of_the_units_make_room_for_everything_else_and_take_none() {
        if !matrix::halves() {
            return;
        }
        let control = Control::until(Instant::now() + Duration::from_secs(20));
        let conn = sidecar();
        put_units(&conn, "page 1.md", &[1, 2], "one", "one");
        let rows = Arc::new(Partial::<Units>::new(WIDTH).read(&conn, usize::MAX, &control).unwrap());
        let resident = Resident::new(Arc::new(Store::new()), Some(RESERVE + 100));
        let (key, state) = (Some(place(1)), State::Ready(rows));
        resident.lock().units = Slot { key, state, bytes: 60, loaded_ms: 0 };
        let pages = |bytes| {
            let told = resident.start(PAGES, place(1), bytes, |_| Err(Reason::Warming));
            assert!((0..200).any(|_| resident.settled(Instant::now() + Duration::from_secs(60))));
            (told, matches!(resident.lock().units.state, State::Ready(_)))
        };
        assert_eq!(pages(101), (Reason::MemoryGrant, true), "no room without them either");
        assert_eq!(pages(40), (Reason::Warming, true), "room beside them");
        assert_eq!(pages(41), (Reason::Warming, false));

        resident.lock().pages.bytes = 60;
        assert_eq!(resident.start(UNITS, place(1), 41, |_| Err(Reason::Warming)), Reason::MemoryGrant);
        assert_eq!(resident.lock().pages.bytes, 60);
    }

    /// A copy that is renamed into the place of a sidecar can bear the number that the file before it had. Its rows are
    /// others, so the ones that are kept are not its own.
    #[test]
    fn what_is_kept_belongs_to_one_file_and_not_to_its_path() {
        let resident = Resident::new(Arc::new(Store::new()), Some(1 << 30));
        let which: Which<Place, Mutex<Corpora>> = WORDS;
        which(&mut resident.lock()).key = Some(place(1));
        which(&mut resident.lock()).state = State::Paused(Reason::VectorLane, Instant::now());
        assert_eq!(resident.known(which, &place(1)).err(), Some(Reason::VectorLane), "control: the same file");
        assert!(resident.known(which, &place(2)).is_ok_and(|found| found.is_none()));
    }
}
