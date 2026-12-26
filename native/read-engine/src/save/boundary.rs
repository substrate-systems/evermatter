//! The vault's mutation boundary: the file lock that every writer takes before the store's write lock.

use std::fs::{self, File, OpenOptions};
use std::io;
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::io::AsRawFd;
use std::path::Path;
use std::time::{Duration, Instant};

use super::lease::Boundary;
use super::Refusal;

const POLL: Duration = Duration::from_millis(2);

/// Open a private file as Python's runtime files are opened, and make it when it is not there.
pub fn private(options: &mut OpenOptions, path: &Path) -> io::Result<File> {
    options.create(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(path)
}

fn lock(file: &File, how: libc::c_int) -> bool {
    // SAFETY: flock on a descriptor that `file` owns.
    unsafe { libc::flock(file.as_raw_fd(), how | libc::LOCK_NB) == 0 }
}

/// The sign that a writer waits, up until it drops. Background work that holds the boundary or the write lock then
/// steps aside. The sign only makes the wait shorter, so a save goes on without one.
pub struct Waiting(#[allow(dead_code)] Option<File>);

impl Waiting {
    pub fn raise(path: &Path) -> Waiting {
        let file = private(OpenOptions::new().read(true).write(true), path).ok();
        Waiting(file.filter(|file| lock(file, libc::LOCK_SH)))
    }
}

/// The boundary, held until it drops.
pub struct Held(#[allow(dead_code)] File);

/// Take the boundary before `until`, or refuse.
pub fn take(files: &Boundary, until: Instant) -> Result<Held, Refusal> {
    let file = private(OpenOptions::new().read(true).write(true), &files.lock).map_err(|_| Refusal::BoundaryBusy)?;
    while !lock(&file, libc::LOCK_EX) {
        if Instant::now() >= until {
            return Err(Refusal::BoundaryBusy);
        }
        std::thread::sleep(POLL);
    }
    // A holder that died leaves its record. Python would name it as the one that holds the boundary now.
    let _ = fs::remove_file(&files.holder);
    Ok(Held(file))
}

impl Held {
    /// Advance the commit generation (`writer_lease._bump_commit_generation`), so that nothing prepared before this
    /// commit is reused. The commit stands already, so a failure here is not an error of the save.
    pub fn advance(&self, generation: &Path) {
        let read = fs::read_to_string(generation).ok().and_then(|text| text.trim().parse::<u64>().ok());
        let next = generation.with_extension(format!("{}.next", std::process::id()));
        let written = private(OpenOptions::new().write(true).truncate(true), &next)
            .and_then(|mut file| io::Write::write_all(&mut file, (read.unwrap_or(0) + 1).to_string().as_bytes()))
            .and_then(|()| fs::rename(&next, generation));
        if written.is_err() {
            let _ = fs::remove_file(&next);
        }
    }
}
