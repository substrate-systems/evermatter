//! One small settings file, replaced under the lock file that Python takes for it (`filelock.FileLock`).

use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::{Deserialize, Serialize};

use super::Refusal;
use crate::review::state::{flock, outlive_a_size_limit, random_digits, reached, signature, Signature};
use crate::save::lease::boot_ns;
use crate::sha256;

/// `FileLock`'s own pause between two tries.
const POLL: Duration = Duration::from_millis(50);
/// More than any settings file holds. Python refuses a longer one, or reads it alone.
const LIMIT: u64 = 1024 * 1024;

/// A settings file and the lock file of its writers, as Python resolved them.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Place {
    file: PathBuf,
    lock: PathBuf,
}

/// What was written. Python reads the file back after it, and tells by the marks whether a later writer replaced it.
#[derive(Debug, Serialize)]
pub struct Written {
    /// The digest of the new file, or `ABSENT`.
    pub digest: String,
    pub marks: Marks,
}

/// Which file had the name before the change and after it.
#[derive(Debug, Serialize)]
pub struct Marks {
    pub before: Option<Signature>,
    pub after: Option<Signature>,
}

/// Replace the file by what `change` makes of its bytes, or of none when there is no file. No text takes the file away.
///
/// Nothing is written after `until`, a time on `boot_ns`. Python waits longer than that before it makes the change
/// itself, so a late one never lands over what came after it.
pub fn replace(
    place: &Place,
    mode: u32,
    until: u64,
    change: impl FnOnce(Option<&[u8]>) -> Result<Option<String>, Refusal>,
) -> Result<Written, Refusal> {
    reached("begun");
    outlive_a_size_limit();
    if !place.file.is_absolute() || !place.lock.is_absolute() {
        return Err(Refusal::Unsafe);
    }
    let _turn = Turn::take(&place.lock, until)?;
    reached("locked");
    let (stored, before) = read(&place.file)?.unzip();
    let made = change(stored.as_deref())?;
    reached("read");
    match &made {
        Some(text) => publish(&place.file, mode, text.as_bytes(), until),
        None => fs::remove_file(&place.file).map_err(|_| Refusal::Publication),
    }?;
    // As in Python, the change stands without this. After a power cut, the folder may still name the earlier file.
    if let Some(folder) = place.file.parent() {
        let _ = File::open(folder).and_then(|folder| folder.sync_all());
    }
    reached("flushed");
    // Nobody replaces the file while the lock is held.
    let after = fs::symlink_metadata(&place.file).ok().map(|seen| signature(&seen));
    Ok(Written { digest: digest(made.as_ref().map(String::as_bytes)), marks: Marks { before, after } })
}

/// What Python calls a file that is not there.
const ABSENT: &str = "missing";

pub fn digest(file: Option<&[u8]>) -> String {
    file.map_or_else(|| ABSENT.to_owned(), sha256::hex_digest)
}

/// The lock file, held until this drops. The kernel gives the lock back when the process ends.
struct Turn<'p>(&'p Path, #[allow(dead_code)] File);

impl Turn<'_> {
    /// `UnixFileLock._acquire`.
    fn take(path: &Path, until: u64) -> Result<Turn<'_>, Refusal> {
        loop {
            let file = OpenOptions::new()
                .read(true)
                .write(true)
                .create(true)
                .truncate(false)
                .mode(0o644)
                .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC)
                .open(path)
                .map_err(|error| match error.kind() {
                    io::ErrorKind::NotFound => Refusal::FolderMissing,
                    _ => Refusal::LockUnavailable,
                })?;
            let is_won = flock(&file, libc::LOCK_EX).map_err(|_| Refusal::LockUnavailable)?;
            // A holder takes the name away before it lets go, so a lock on a file without a name excludes nobody.
            let is_named = file.metadata().map_err(|_| Refusal::LockUnavailable)?.nlink() != 0;
            let turn = (is_won && is_named).then(|| Turn(path, file));
            if boot_ns() >= until {
                return Err(Refusal::Busy);
            }
            if let Some(turn) = turn {
                return Ok(turn);
            }
            if !is_won {
                std::thread::sleep(POLL);
            }
        }
    }
}

impl Drop for Turn<'_> {
    fn drop(&mut self) {
        let _ = fs::remove_file(self.0);
    }
}

/// The bytes of a plain file and its mark, or none when there is no file.
fn read(path: &Path) -> Result<Option<(Vec<u8>, Signature)>, Refusal> {
    let file = match OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC).open(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        file => file.map_err(|_| Refusal::Unsafe)?,
    };
    let seen = file.metadata().map_err(|_| Refusal::Unsafe)?;
    if !seen.is_file() {
        return Err(Refusal::Unsafe);
    }
    let mut bytes = Vec::new();
    file.take(LIMIT + 1).read_to_end(&mut bytes).map_err(|_| Refusal::Unsafe)?;
    if bytes.len() as u64 > LIMIT { Err(Refusal::Unsafe) } else { Ok(Some((bytes, signature(&seen)))) }
}

/// A flushed temporary file takes the name, so that a reader sees the old settings or the new ones whole.
fn publish(path: &Path, mode: u32, bytes: &[u8], until: u64) -> Result<(), Refusal> {
    let failed = |_| Refusal::Publication;
    let name = path.file_name().and_then(|name| name.to_str()).ok_or(Refusal::Unsafe)?;
    // The name that `durable_write.temporary_name` gives.
    let temporary = path.with_file_name(format!(".{name}.{}.tmp", random_digits().map_err(failed)?));
    let written = OpenOptions::new().write(true).create_new(true).mode(mode).open(&temporary).and_then(|mut staged| {
        staged.write_all(bytes)?;
        reached("written");
        staged.sync_all()
    });
    reached("staged");
    let renamed = match written {
        // The flush can take long.
        Ok(()) if boot_ns() >= until => Err(Refusal::Busy),
        written => written.and_then(|()| fs::rename(&temporary, path)).map_err(failed),
    };
    match renamed {
        Ok(()) => reached("renamed"),
        Err(_) => drop(fs::remove_file(&temporary)),
    }
    renamed
}
