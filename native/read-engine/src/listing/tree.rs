//! The kept folders of one vault, each with an inotify watch.
//!
//! Three orders carry the promise. The watch of a folder stands before the folder is read, so no change falls between
//! the two. Every folder above a kept one has its watch too, so a folder that moves takes all below it out of the tree.
//! And a request opens the root before it compares it with the tree's, and reads below that handle and never across a
//! mount, so all kept folders are of one root and of its own mount.

use std::collections::{BTreeMap, HashMap};
use std::ffi::{CString, OsString};
use std::fs::{self, File};
use std::io::{self, Read, Seek, SeekFrom};
use std::ops::Bound::{Excluded, Included};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::ffi::OsStringExt;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Instant;

use super::{is_page, Folder};
use crate::held::{path_of, Root};
use crate::protocol::Reason;

/// The file systems that this kernel alone writes, by their magic number: ext4, XFS, Btrfs and tmpfs. On any other one a
/// change can come from elsewhere and give no event. An overlay is such a one: its lower folder can be written directly.
const NATIVE: [u32; 4] = [0xef53, 0x5846_5342, 0x9123_683e, 0x0102_1994];

/// Every event that changes which names a folder holds, or whether it can be read.
const CHANGES: u32 = libc::IN_CREATE
    | libc::IN_DELETE
    | libc::IN_MOVED_FROM
    | libc::IN_MOVED_TO
    | libc::IN_ATTRIB
    | libc::IN_DELETE_SELF
    | libc::IN_MOVE_SELF;

pub struct Tree {
    /// The vault's root, which is not held open between two requests.
    place: Place,
    folders: BTreeMap<Arc<str>, Watched>,
    /// The folder of each watch.
    paths: HashMap<i32, Arc<str>>,
    events: File,
    mounts: File,
    /// The most watches it takes.
    most: usize,
    refused: bool,
}

struct Watched {
    watch: i32,
    /// None until the folder was read whole, and after an event that named it.
    held: Option<Arc<Folder>>,
}

impl Tree {
    /// An empty tree. None where the system gives no events, or does not tell of the mounts in the vault.
    pub fn open(root: &Root, most: Option<usize>) -> Option<Tree> {
        // Open before any folder is read, so that `poll` tells of each change after this.
        let mut mounts = File::open("/proc/self/mountinfo").ok()?;
        let (place, most) = (place_of(root)?, most.or_else(share)?);
        // The table names the mounts of this process's own namespace. A path through `/proc/PID/root` leads to another.
        if !is_named(place.3, &table_of(&mut mounts).ok()?) {
            return None;
        }
        // SAFETY: the descriptor that the call gives belongs to the file alone.
        let events = unsafe {
            let events = libc::inotify_init1(libc::IN_NONBLOCK | libc::IN_CLOEXEC);
            if events < 0 {
                return None;
            }
            File::from_raw_fd(events)
        };
        Some(Tree { place, folders: BTreeMap::new(), paths: HashMap::new(), events, mounts, most, refused: false })
    }

    /// Whether the tree still knows its folders, once it took in every change that ended before this call.
    pub fn is_current(&mut self, root: &Root, deadline: Instant) -> Result<bool, Reason> {
        if place_of(root) != Some(self.place) || self.is_mounted_below(root) {
            return Ok(false);
        }
        self.drain(deadline)
    }

    /// The system gave no watch for a folder, or a folder's changes may give no event. So the tree can hold no whole
    /// listing.
    pub fn is_refused(&self) -> bool {
        self.refused
    }

    /// The names in a folder, read again only after an event that named it.
    pub fn folder(&mut self, root: &Root, path: &str, deadline: Instant) -> Result<Arc<Folder>, Reason> {
        if let Some(Watched { held: Some(folder), .. }) = self.folders.get(path) {
            return Ok(folder.clone());
        }
        // A mount at the folder, or on the way to it, is an error.
        let open = root.file(if path.is_empty() { "." } else { path }, libc::O_DIRECTORY);
        let open = open.map_err(|error| self.fail(root, &error))?;
        if !is_told(&open) {
            self.refused = true;
            return Err(Reason::NameUnresolved);
        }
        self.watch(path, &open)?;
        let folder = Folder::read(Path::new(&path_of(&open)), deadline)?;
        if let Some(watched) = self.folders.get_mut(path) {
            watched.held = Some(folder.clone());
        }
        Ok(folder)
    }

    /// A folder that is gone or closed, or a link by now, ends a walk too. So does one that leaves the vault while it is
    /// opened: the kernel has one error for that and for a mount, and the table tells them apart. Any other error is the
    /// system's refusal.
    fn fail(&mut self, root: &Root, error: &io::Error) -> Reason {
        let ends = [libc::ENOENT, libc::ENOTDIR, libc::ELOOP, libc::EACCES];
        self.refused = match error.raw_os_error() {
            Some(libc::EXDEV) => self.has_a_mount(root).unwrap_or(false),
            code => !code.is_some_and(|code| ends.contains(&code)),
        };
        Reason::NameUnresolved
    }

    fn watch(&mut self, path: &str, open: &File) -> Result<(), Reason> {
        let before = self.folders.get(path).map(|watched| watched.watch);
        if before.is_none() && self.folders.len() >= self.most {
            self.refused = true;
            return Err(Reason::NameUnresolved);
        }
        let place = CString::new(path_of(open)).map_err(|_| Reason::NameUnresolved)?;
        // SAFETY: the path outlives the call.
        let watch = unsafe { libc::inotify_add_watch(self.events.as_raw_fd(), place.as_ptr(), CHANGES) };
        if watch < 0 {
            let error = io::Error::last_os_error().raw_os_error();
            // The folder can be closed since it was opened, and that ends this walk alone. SELinux has a right of its own
            // for a watch. Its refusal gives the same error for a folder that can still be read.
            // SAFETY: the path outlives the call.
            let is_closed = error == Some(libc::EACCES) && unsafe { libc::access(place.as_ptr(), libc::R_OK) } != 0;
            self.refused = !is_closed;
            return Err(Reason::NameUnresolved);
        }
        if before == Some(watch) {
            return Ok(());
        }
        let path: Arc<str> = path.into();
        let other = self.paths.insert(watch, path.clone());
        if before.is_none() && other.is_none() {
            self.folders.insert(path, Watched { watch, held: None });
            return Ok(());
        }
        // A folder moved during this walk. Its events are still in the queue, and the next request takes them in.
        for moved in other.iter().chain([&path]) {
            self.forget(moved);
        }
        self.unwatch(watch, &path);
        Err(Reason::NameUnresolved)
    }

    /// Give a watch back, unless another folder has it by now.
    fn unwatch(&mut self, watch: i32, path: &str) {
        if self.paths.get(&watch).is_some_and(|held| **held == *path) {
            self.paths.remove(&watch);
            // SAFETY: the call takes two numbers. It fails for the watch of a folder that is gone, which has ended.
            unsafe { libc::inotify_rm_watch(self.events.as_raw_fd(), watch) };
        }
    }

    /// Drop a folder and every folder below it.
    fn forget(&mut self, path: &str) {
        // `0` is the character after `/`.
        let (first, end) = (format!("{path}/"), format!("{path}0"));
        let below = self.folders.range::<str, _>((Included(first.as_str()), Excluded(end.as_str())));
        let mut gone: Vec<Arc<str>> = below.map(|(path, _)| path.clone()).collect();
        gone.push(path.into());
        for path in gone {
            if let Some(watched) = self.folders.remove(&path) {
                self.unwatch(watched.watch, &path);
            }
        }
    }

    /// Have a folder read again. Its watch stays, so that the folder cannot move unseen until then.
    fn doubt(&mut self, path: &str) {
        if let Some(watched) = self.folders.get_mut(path) {
            watched.held = None;
        }
    }

    /// Take in every event of the queue. False when an event was lost, or the root itself changed.
    fn drain(&mut self, deadline: Instant) -> Result<bool, Reason> {
        let mut events = vec![0_u8; 1 << 16];
        loop {
            if Instant::now() >= deadline {
                return Err(Reason::Deadline);
            }
            match self.events.read(&mut events) {
                Ok(length) if length > 0 => {
                    if !self.apply(&events[..length]) {
                        return Ok(false);
                    }
                }
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => return Ok(true),
                Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                _ => return Ok(false),
            }
        }
    }

    fn apply(&mut self, mut events: &[u8]) -> bool {
        // An event: the watch, the mask, a cookie and the length of the name, then the name, filled up with zeros.
        while let Some((head, rest)) = events.split_first_chunk::<16>() {
            let field = |at: usize| u32::from_ne_bytes([head[at], head[at + 1], head[at + 2], head[at + 3]]);
            let (watch, mask) = (field(0) as i32, field(4));
            let (name, rest) = rest.split_at(field(12) as usize);
            events = rest;
            if mask & libc::IN_Q_OVERFLOW != 0 {
                return false;
            }
            // The tree gave the watch back, and read the folder again since then or has it no more.
            let Some(folder) = self.paths.get(&watch).cloned() else {
                continue;
            };
            let name = name.split(|byte| *byte == 0).next().unwrap_or_default();
            if name.is_empty() {
                // The folder itself moved, went, was unmounted or has other rights.
                if folder.is_empty() {
                    return false;
                }
                self.doubt(folder.rsplit_once('/').map_or("", |(parent, _)| parent));
                self.forget(&folder);
            } else if mask & libc::IN_ISDIR != 0 {
                self.doubt(&folder);
                if let Ok(name) = std::str::from_utf8(name) {
                    self.forget(&if folder.is_empty() { name.to_owned() } else { format!("{folder}/{name}") });
                }
            } else if mask & libc::IN_ATTRIB == 0 && std::str::from_utf8(name).map_or(true, is_page) {
                // A name that is no text ends each walk, so its coming and its going count.
                self.doubt(&folder);
            }
        }
        true
    }

    /// Whether a mount may have come below the root since this was last asked. It hides a kept folder, and no event tells
    /// of it. A mount elsewhere, such as a container's, changes nothing here.
    fn is_mounted_below(&mut self, root: &Root) -> bool {
        let mut mounts = libc::pollfd { fd: self.mounts.as_raw_fd(), events: libc::POLLPRI, revents: 0 };
        // SAFETY: the one entry outlives the call.
        if unsafe { libc::poll(&mut mounts, 1, 0) } == 0 {
            return false;
        }
        self.has_a_mount(root).unwrap_or(true)
    }

    /// Whether the table can have a mount below the root now. None where that cannot be told: the root can be renamed
    /// while the table is read, and the event of that comes a moment later.
    fn has_a_mount(&mut self, root: &Root) -> Option<bool> {
        let (before, table) = (root.path().ok()?, table_of(&mut self.mounts).ok()?);
        (root.path().ok()? == before).then(|| is_above_a_mount(&before, self.place.3, &table))
    }
}

/// The device, the inode and the mount of a folder. One folder can be mounted at two places, with other mounts in it.
type Place = (u32, u32, u64, u64);

/// None on a kernel that does not name the mount.
fn place_of(root: &Root) -> Option<Place> {
    let found = facts(&root.file(".", libc::O_PATH).ok()?).ok()?;
    let is_whole = found.stx_mask & libc::STATX_MNT_ID != 0;
    is_whole.then_some((found.stx_dev_major, found.stx_dev_minor, found.stx_ino, found.stx_mnt_id))
}

/// Whether each change of the names in a folder gives an event. This alone decides on which file systems a listing is
/// kept. In an encrypted folder all names change when its key comes or goes, with no event, and a watch would keep them
/// readable without the key.
fn is_told(folder: &File) -> bool {
    // SAFETY: `statfs` is plain data that is valid as zeros. It outlives the call.
    let kind = unsafe {
        let mut found: libc::statfs = std::mem::zeroed();
        if libc::fstatfs(folder.as_raw_fd(), &mut found) != 0 {
            return false;
        }
        found.f_type as u32
    };
    let encrypted = libc::STATX_ATTR_ENCRYPTED as u64;
    NATIVE.contains(&kind) && facts(folder).is_ok_and(|found| found.stx_attributes & encrypted == 0)
}

/// What the kernel says of an open folder beyond `fstat`. It is called by its number, for the C library that the package
/// is built with has no `statx`.
fn facts(folder: &File) -> io::Result<libc::statx> {
    // SAFETY: `statx` is plain data that is valid as zeros. It and the empty path outlive the call.
    unsafe {
        let mut found: libc::statx = std::mem::zeroed();
        let (at, wanted) = (folder.as_raw_fd(), libc::STATX_INO | libc::STATX_MNT_ID);
        if libc::syscall(libc::SYS_statx, at, c"".as_ptr(), libc::AT_EMPTY_PATH, wanted, &raw mut found) != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(found)
    }
}

/// Half of the watches that one user may have: the worker and the user's other programs watch files too.
fn share() -> Option<usize> {
    let limit = fs::read_to_string("/proc/sys/fs/inotify/max_user_watches").ok()?;
    Some(limit.trim().parse::<usize>().ok()? / 2)
}

/// The text of `/proc/self/mountinfo`, as it is now.
fn table_of(mounts: &mut File) -> io::Result<Vec<u8>> {
    let mut table = Vec::new();
    mounts.seek(SeekFrom::Start(0))?;
    mounts.read_to_end(&mut table)?;
    Ok(table)
}

/// Of each line of that text the number of the mount, the number of the mount that it stands on, and its mount point: its
/// first, second and fifth word.
fn lines(table: &[u8]) -> impl Iterator<Item = (u64, u64, PathBuf)> + '_ {
    table.split(|byte| *byte == b'\n').filter_map(|line| {
        let mut words = line.split(|byte| *byte == b' ');
        let mut number = || std::str::from_utf8(words.next()?).ok()?.parse::<u64>().ok();
        let (own, on) = (number()?, number()?);
        Some((own, on, PathBuf::from(OsString::from_vec(unescaped(words.nth(2)?)))))
    })
}

/// Whether the table names the mount `number`.
fn is_named(number: u64, table: &[u8]) -> bool {
    lines(table).any(|(own, ..)| own == number)
}

/// Whether the table can have a mount below `root`, which is a folder of the mount `number`. The first mount on the way
/// down stands on that one, and its mount point has the root's own name on the way. A folder above the root can have
/// another name while the table is read, so the rest of the way is not compared. A mount elsewhere that has the root's
/// name on its way counts too.
fn is_above_a_mount(root: &Path, number: u64, table: &[u8]) -> bool {
    let is_through = |place: &Path| match (root.file_name(), place.parent()) {
        (Some(name), Some(way)) => way.iter().any(|part| part == name),
        // Each mount is below `/`.
        (name, _) => name.is_none(),
    };
    lines(table).any(|(_, on, place)| on == number && is_through(&place))
}

/// The kernel writes a space, a tab, a line end and a backslash of a path as a backslash and three octal digits.
fn unescaped(mut place: &[u8]) -> Vec<u8> {
    let mut found = Vec::with_capacity(place.len());
    while let [first, rest @ ..] = place {
        if let [b'\\', a @ b'0'..=b'3', b @ b'0'..=b'7', c @ b'0'..=b'7', rest @ ..] = place {
            found.push((a - b'0') * 64 + (b - b'0') * 8 + (c - b'0'));
            place = rest;
        } else {
            found.push(*first);
            place = rest;
        }
    }
    found
}

#[cfg(test)]
mod tests;
