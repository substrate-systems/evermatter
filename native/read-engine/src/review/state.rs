//! `.review-state.json`, changed under Python's locks (`review_state.ReviewStateStore.apply`).
//!
//! Python locks twice. Its state lock (`ReviewStateStore.locked`) spans the read, the change and the new file. Its
//! `review-state` domain lock (`reserved_paths._identity_coordination_scope`) is taken inside that one, once for the
//! read and once for the publication. The order here is the same. A `Refusal` left the state as it was, so Python can
//! make the change; `Outcome::Unsettled` did not.

use std::ffi::{CString, OsStr};
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use super::{apply, Applied, Decision, Rules};
use crate::json::J;
use crate::sha256;

/// `held_fs.PUBLISH_TEMP_PREFIX`. 32 hexadecimal digits follow it.
const TEMPORARY: &str = ".exomem-held-publish-";
const FOLDER: libc::c_int = libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC;
const LEAF: libc::c_int = libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC;

/// The files and the times of one `mutation_lock.VaultMutationCoordinator`, as Python resolved them.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Lock {
    /// `lock_path`, held while the holder works.
    lock: PathBuf,
    /// `metadata_lock_path`, held for each try of `lock`.
    metadata_lock: PathBuf,
    /// `metadata_path`, a record that a dead holder can leave. Whoever wins the lock clears it.
    holder: PathBuf,
    wait_ms: u64,
    poll_ms: u64,
}

/// Where one vault keeps its state, and what excludes its other writers.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Place {
    /// `review_state.state_path`.
    file: PathBuf,
    state: Lock,
    domain: Lock,
}

/// Why nothing changed.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Refusal {
    /// Another writer kept the state lock, or the domain lock, for the whole waiting time.
    StateBusy,
    DomainBusy,
    /// A lock file cannot be opened or locked.
    LockUnavailable,
    /// The folder of the state is not there. Python makes it, by the rules of the place where it stands.
    FolderMissing,
    /// The state or its folder is a link, no plain file, one with a second name, or cannot be read.
    StateUnsafe,
    StateTooLarge,
    /// A writer without the lock replaced the state after it was read.
    StateChanged,
    /// The new file could not be written, flushed or put in place.
    Publication,
    #[serde(untagged)]
    Change(super::Refusal),
}

/// What `vocabulary_review_index._signature` says of a file: device, inode, size, and the times of its last change.
pub type Signature = [i64; 5];

/// The vocabulary index still describes the file `before`, so it reports warming until Python passes both signatures
/// to `vocabulary_review_index.publish_delta`. Python does so under the state lock while the file is still `after`, and
/// rebuilds the index there when another save came first: a mark that comes late would leave it warming for good.
#[derive(Debug, Serialize)]
pub struct VocabularyBehind {
    pub before: Option<Signature>,
    pub after: Signature,
}

#[derive(Debug)]
#[must_use]
pub enum Outcome {
    Saved { reply: J, vocabulary: VocabularyBehind },
    /// The new file is in place, but its folder was not flushed or another file took its name. The change may hold and
    /// may be lost, so it is neither saved nor refused. Python raises here.
    Unsettled,
}

/// Save one decision (`ReviewStateStore.apply`).
pub fn decide(place: &Place, decision: &Decision, rules: &Rules) -> Result<Outcome, Refusal> {
    // Python judges the call before it waits for a lock.
    apply(None, decision, rules).map_err(Refusal::Change)?;
    replace(place, rules.state_read_limit, |stored| apply(stored, decision, rules))
}

/// The state as it is now, or none when there is no file (`ReviewStateStore.load`). Another writer may replace it at
/// once. The domain lock keeps out a first file that has two names for a moment.
pub fn read(place: &Place, limit: usize) -> Result<Option<(Vec<u8>, Signature)>, Refusal> {
    let _domain = place.domain.hold(Refusal::DomainBusy)?;
    let stored = Folder::open(&place.file)?.read(limit)?;
    reached("read");
    Ok(stored)
}

/// Replace the state by what `change` makes of its bytes, or of none when there is no file. `change` runs once, inside
/// the state lock, and so sees every earlier decision.
pub fn replace(
    place: &Place,
    read_limit: usize,
    change: impl FnOnce(Option<&[u8]>) -> Result<Applied, super::Refusal>,
) -> Result<Outcome, Refusal> {
    reached("begun");
    outlive_a_size_limit();
    let _state = place.state.hold(Refusal::StateBusy)?;
    reached("locked");
    let (bytes, before) = read(place, read_limit)?.unzip();
    let applied = change(bytes.as_deref()).map_err(Refusal::Change)?;
    let _domain = place.domain.hold(Refusal::DomainBusy)?;
    // By its path once more, as Python opens it: a tree that was put in place of this one since the read must get the
    // change or refuse it, never the tree that was moved away.
    let after = Folder::open(&place.file)?.publish(applied.bytes.as_bytes(), before)?;
    Ok(after.map_or(Outcome::Unsettled, |after| {
        Outcome::Saved { reply: applied.reply, vocabulary: VocabularyBehind { before, after } }
    }))
}

/// Have a write past a limit on file size fail with an error, as in Python, which ignores this signal too. The signal
/// would end the engine and leave its temporary file.
pub(crate) fn outlive_a_size_limit() {
    // SAFETY: SIG_IGN is no handler.
    unsafe { libc::signal(libc::SIGXFSZ, libc::SIG_IGN) };
}

/// A lock, held until it drops. The kernel drops it too when the process ends.
struct Held(#[allow(dead_code)] File);

impl Lock {
    /// `VaultMutationCoordinator._acquire_boundary`.
    fn hold(&self, busy: Refusal) -> Result<Held, Refusal> {
        let until = Instant::now() + Duration::from_millis(self.wait_ms);
        let unavailable = |_| Refusal::LockUnavailable;
        let lock = lock_file(&self.lock).map_err(unavailable)?;
        let turn = lock_file(&self.metadata_lock).map_err(unavailable)?;
        loop {
            while !flock(&turn, libc::LOCK_EX).map_err(unavailable)? {
                self.pause(until, busy)?;
            }
            let is_won = flock(&lock, libc::LOCK_EX).map_err(unavailable)?;
            if is_won {
                match fs::remove_file(&self.holder) {
                    Err(error) if error.kind() != io::ErrorKind::NotFound => return Err(Refusal::LockUnavailable),
                    _ => {}
                }
            }
            flock(&turn, libc::LOCK_UN).map_err(unavailable)?;
            if is_won {
                return Ok(Held(lock));
            }
            self.pause(until, busy)?;
        }
    }

    fn pause(&self, until: Instant, busy: Refusal) -> Result<(), Refusal> {
        let left = until.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(busy);
        }
        std::thread::sleep(left.min(Duration::from_millis(self.poll_ms)));
        Ok(())
    }
}

/// `mutation_lock._open_lock_handle`: with Python's mode, and the one byte that Windows locks.
fn lock_file(path: &Path) -> io::Result<File> {
    if let Some(folder) = path.parent() {
        fs::create_dir_all(folder)?;
    }
    let mut file = OpenOptions::new().read(true).append(true).create(true).open(path)?;
    if file.metadata()?.len() == 0 {
        file.write_all(b"\0")?;
    }
    Ok(file)
}

/// Whether the lock was free. `mutation_lock._BUSY_ERRNOS` says what counts as taken.
pub(crate) fn flock(file: &File, how: libc::c_int) -> io::Result<bool> {
    // SAFETY: flock on a descriptor that `file` owns.
    if unsafe { libc::flock(file.as_raw_fd(), how | libc::LOCK_NB) } == 0 {
        return Ok(true);
    }
    let error = io::Error::last_os_error();
    match error.raw_os_error() {
        Some(libc::EAGAIN | libc::EACCES | libc::EDEADLK) => Ok(false),
        _ => Err(error),
    }
}

/// The folder of the state, held so that every step reaches the same one.
struct Folder {
    parent: File,
    name: CString,
    held: File,
    leaf: CString,
}

impl Folder {
    fn open(file: &Path) -> Result<Folder, Refusal> {
        let refused = |error: io::Error| match error.raw_os_error() {
            Some(libc::ENOENT) => Refusal::FolderMissing,
            _ => Refusal::StateUnsafe,
        };
        let path = file.parent().filter(|_| file.is_absolute()).ok_or(Refusal::StateUnsafe)?;
        let (Some(root), Some(name), Some(leaf)) = (path.parent(), path.file_name(), file.file_name()) else {
            return Err(Refusal::StateUnsafe);
        };
        let (name, leaf) = (named(name)?, named(leaf)?);
        let parent = OpenOptions::new().read(true).custom_flags(FOLDER).open(root).map_err(refused)?;
        let held = open_at(&parent, &name, FOLDER).map_err(refused)?;
        Ok(Folder { parent, name, held, leaf })
    }

    /// Refuse when the folder's name leads elsewhere by now (`reserved_paths._owner_directory_is_current`).
    fn check(&self) -> Result<(), Refusal> {
        let named = open_at(&self.parent, &self.name, FOLDER).and_then(|file| file.metadata());
        match (named, self.held.metadata()) {
            (Ok(named), Ok(held)) if (named.dev(), named.ino()) == (held.dev(), held.ino()) => Ok(()),
            _ => Err(Refusal::StateUnsafe),
        }
    }

    /// The state's file, open to read, and what it is now. None when there is none.
    fn state(&self) -> Result<Option<(File, Metadata)>, Refusal> {
        let file = match open_at(&self.held, &self.leaf, libc::O_RDONLY | LEAF) {
            Err(error) if error.raw_os_error() == Some(libc::ENOENT) => return Ok(None),
            file => file.map_err(|_| Refusal::StateUnsafe)?,
        };
        let seen = file.metadata().map_err(|_| Refusal::StateUnsafe)?;
        if seen.is_file() && seen.nlink() == 1 { Ok(Some((file, seen))) } else { Err(Refusal::StateUnsafe) }
    }

    /// `reserved_paths._read_owner_bytes`.
    fn read(&self, limit: usize) -> Result<Option<(Vec<u8>, Signature)>, Refusal> {
        let Some((file, seen)) = self.state()? else { return Ok(None) };
        if seen.len() > limit as u64 {
            return Err(Refusal::StateTooLarge);
        }
        let mut bytes = Vec::with_capacity(seen.len() as usize);
        (&file).take(limit as u64 + 1).read_to_end(&mut bytes).map_err(|_| Refusal::StateUnsafe)?;
        // `publish` compares this once more, so a file that changed or grew under the read is never built upon.
        Ok(Some((bytes, signature(&seen))))
    }

    /// `reserved_paths._publish_owner_bytes` with `held_fs.publish_bytes`: a flushed temporary file takes the state's
    /// name, then the folder is flushed. None when the file is in place and the rest failed.
    fn publish(&self, bytes: &[u8], before: Option<Signature>) -> Result<Option<Signature>, Refusal> {
        if self.state()?.map(|(_, seen)| signature(&seen)) != before {
            return Err(Refusal::StateChanged);
        }
        let failed = |_| Refusal::Publication;
        let temporary = temporary().map_err(failed)?;
        let mut staged = open_at(&self.held, &temporary, libc::O_RDWR | libc::O_CREAT | libc::O_EXCL | LEAF).map_err(failed)?;
        let written = staged.write_all(bytes).and_then(|()| {
            reached("written");
            staged.sync_all()
        });
        reached("staged");
        if written.and_then(|()| self.install(&temporary, before.is_some())).is_err() {
            // SAFETY: a descriptor that `held` owns and a string that ends in a zero byte.
            unsafe { libc::unlinkat(self.held.as_raw_fd(), temporary.as_ptr(), 0) };
            return Err(Refusal::Publication);
        }
        reached("renamed");
        let is_flushed = self.held.sync_all().is_ok();
        reached("flushed");
        let named = self.state().ok().flatten().map(|(_, seen)| signature(&seen));
        let ours = staged.metadata().ok().map(|seen| signature(&seen));
        Ok(named.filter(|_| is_flushed && named == ours && self.check().is_ok()))
    }

    /// Give the temporary file the state's name. For a first file Python makes a link and then drops the temporary name.
    /// A writer that dies between the two leaves a state with two names, which Python never reads again. So a first file
    /// is renamed here too, by a rename that replaces nothing.
    fn install(&self, temporary: &CString, is_replacing: bool) -> io::Result<()> {
        let folder = self.held.as_raw_fd();
        let done = if is_replacing {
            // SAFETY: a descriptor that `held` owns and two strings that end in a zero byte.
            unsafe { libc::renameat(folder, temporary.as_ptr(), folder, self.leaf.as_ptr()) }
        } else {
            rename_new(folder, temporary, &self.leaf)
        };
        if done == 0 { Ok(()) } else { Err(io::Error::last_os_error()) }
    }
}

fn named(name: &OsStr) -> Result<CString, Refusal> {
    CString::new(name.as_bytes()).map_err(|_| Refusal::StateUnsafe)
}

/// `held_fs.publish_temporary_name`.
fn temporary() -> io::Result<CString> {
    Ok(CString::new(format!("{TEMPORARY}{}", random_digits()?))?)
}

/// 32 random hexadecimal digits, as `uuid.uuid4().hex` has.
pub(crate) fn random_digits() -> io::Result<String> {
    let mut random = [0; 16];
    File::open("/dev/urandom")?.read_exact(&mut random)?;
    Ok(sha256::hex(&random))
}

pub(crate) fn signature(seen: &Metadata) -> Signature {
    let ns = |seconds: i64, rest: i64| seconds * 1_000_000_000 + rest;
    // Python folds a device or a file number into the signed range as this does (`freshness.stored_file_number`).
    [seen.dev() as i64, seen.ino() as i64, seen.len() as i64, ns(seen.mtime(), seen.mtime_nsec()), ns(seen.ctime(), seen.ctime_nsec())]
}

/// `_held_fs_posix._linux_openat2`: never through a link and never onto another filesystem.
#[cfg(target_os = "linux")]
fn open_at(folder: &File, name: &CString, flags: libc::c_int) -> io::Result<File> {
    // SAFETY: `open_how` is plain numbers, for which zero is a value.
    let mut how: libc::open_how = unsafe { std::mem::zeroed() };
    how.flags = flags as u64;
    how.mode = if flags & libc::O_CREAT == 0 { 0 } else { 0o600 };
    how.resolve = libc::RESOLVE_BENEATH | libc::RESOLVE_NO_SYMLINKS | libc::RESOLVE_NO_MAGICLINKS | libc::RESOLVE_NO_XDEV;
    let size = std::mem::size_of::<libc::open_how>();
    // SAFETY: a descriptor that `folder` owns, a string that ends in a zero byte, and `how` with its own size.
    let opened = unsafe { libc::syscall(libc::SYS_openat2, folder.as_raw_fd(), name.as_ptr(), &how, size) };
    if opened < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: the call just made this descriptor, and nothing else has it.
    Ok(unsafe { File::from_raw_fd(opened as libc::c_int) })
}

#[cfg(target_os = "linux")]
fn rename_new(folder: libc::c_int, from: &CString, to: &CString) -> libc::c_int {
    // SAFETY: an open descriptor and two strings that end in a zero byte.
    unsafe { libc::renameat2(folder, from.as_ptr(), folder, to.as_ptr(), libc::RENAME_NOREPLACE) }
}

/// Python has no held filesystem outside Linux (`_held_fs_posix.platform_supported`), so the state is refused there.
#[cfg(not(target_os = "linux"))]
fn open_at(_: &File, _: &CString, _: libc::c_int) -> io::Result<File> {
    Err(io::ErrorKind::Unsupported.into())
}

#[cfg(not(target_os = "linux"))]
fn rename_new(_: libc::c_int, _: &CString, _: &CString) -> libc::c_int {
    -1
}

#[cfg(test)]
pub(crate) use tests::reached;

/// A test makes the process die or stop at a point.
#[cfg(not(test))]
pub(crate) fn reached(_: &'static str) {}

#[cfg(test)]
pub(crate) mod tests {
    use std::sync::{Mutex, OnceLock};

    use serde_json::{json, Value};

    use super::*;
    use crate::derive::pyjson::{dumps, UNICODE};

    /// The calls of `native/test_review_state_writers.py`, and the descriptor that takes one line for each answer.
    const CALLS: &str = "EVERMATTER_REVIEW_CALLS";
    const ANSWERS: &str = "EVERMATTER_REVIEW_ANSWERS";

    #[derive(Deserialize)]
    struct Calls {
        place: Place,
        rules: Rules,
        decisions: Vec<(String, Decision)>,
        /// Ask again while another writer has the locks, and give the others a turn after each decision.
        is_patient: bool,
        /// `die` or `stop`, and the point.
        at: Option<(String, String)>,
        /// Takes the name of each decision and the digest of the file that it made, inside the locks.
        order: Option<PathBuf>,
    }

    pub struct Watched {
        pub at: Option<(String, String)>,
        pub order: Option<(PathBuf, PathBuf)>,
        pub answers: File,
    }

    pub static WATCHED: OnceLock<Watched> = OnceLock::new();
    static NAME: Mutex<String> = Mutex::new(String::new());

    pub fn reached(point: &'static str) {
        let Some(watched) = WATCHED.get() else { return };
        if let (Some((order, state)), "flushed") = (&watched.order, point) {
            let digest = sha256::hex_digest(&fs::read(state).expect("the state"));
            let line = format!("{} {digest}\n", NAME.lock().unwrap());
            OpenOptions::new().append(true).create(true).open(order).unwrap().write_all(line.as_bytes()).expect("the order");
        }
        match &watched.at {
            // SAFETY: the process ends itself, with no cleanup, as a crash would.
            Some((what, at)) if at == point && what == "die" => unsafe {
                libc::kill(libc::getpid(), libc::SIGKILL);
            },
            Some((_, at)) if at == point => {
                (&watched.answers).write_all(b"\"stopped\"\n").expect("the parent reads the answers");
                let _ = io::stdin().read_line(&mut String::new());
            }
            _ => {}
        }
    }

    #[test]
    #[ignore = "native/test_review_state_writers.py gives the calls and runs it"]
    fn decide_the_calls() {
        let given = fs::read(std::env::var_os(CALLS).expect("the file of the calls")).expect("the calls");
        let calls: Calls = serde_json::from_slice(&given).expect("the calls are JSON");
        let descriptor = std::env::var(ANSWERS).expect("a descriptor").parse().expect("a number");
        // SAFETY: the parent opened this descriptor for this process, and nothing else here uses it.
        let answers = unsafe { File::from_raw_fd(descriptor) };
        let order = calls.order.map(|order| (order, calls.place.file.clone()));
        let watched = WATCHED.get_or_init(|| Watched { at: calls.at, order, answers });
        for (name, decision) in calls.decisions {
            NAME.lock().unwrap().clone_from(&name);
            let answer = loop {
                match decide(&calls.place, &decision, &calls.rules) {
                    Err(Refusal::StateBusy | Refusal::DomainBusy) if calls.is_patient => {}
                    Err(refusal) => break json!({"name": name, "refused": refusal}),
                    Ok(Outcome::Unsettled) => break json!({"name": name, "unsettled": true}),
                    Ok(Outcome::Saved { reply, vocabulary }) => {
                        break json!({"name": name, "reply": dumps(&reply, UNICODE), "vocabulary": vocabulary})
                    }
                }
            };
            if calls.is_patient {
                std::thread::sleep(Duration::from_millis(5));
            }
            (&watched.answers).write_all(format!("{}\n", Value::to_string(&answer)).as_bytes()).expect("an answer");
        }
    }
}
