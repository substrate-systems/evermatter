//! The kept folders of one vault, each with an inotify watch.
//!
//! Two orders carry the promise. The watch of a folder stands before the folder is read, so no change falls between the
//! two. And every folder above a kept one has its watch too, so a folder that moves takes all below it out of the tree.

use std::collections::{BTreeMap, HashMap};
use std::ffi::{CString, OsStr};
use std::fs::{self, File};
use std::io::{self, Read, Seek, SeekFrom};
use std::ops::Bound::{Excluded, Included};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Instant;

use super::{is_page, Folder};
use crate::protocol::Reason;

/// The file systems that this kernel alone writes, by their magic number: ext4, XFS, Btrfs, tmpfs and overlayfs. On any
/// other one a change can come from elsewhere and give no event.
const NATIVE: [u32; 5] = [0xef53, 0x5846_5342, 0x9123_683e, 0x0102_1994, 0x794c_7630];

/// Every event that changes which names a folder holds, or whether it can be read.
const CHANGES: u32 = libc::IN_CREATE
    | libc::IN_DELETE
    | libc::IN_MOVED_FROM
    | libc::IN_MOVED_TO
    | libc::IN_ATTRIB
    | libc::IN_DELETE_SELF
    | libc::IN_MOVE_SELF;

pub struct Tree {
    root: PathBuf,
    /// The device and inode of the root: another folder can come to its path.
    place: (u64, u64),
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
    /// An empty tree. None where no event can prove a listing.
    pub fn open(root: &Path, most: Option<usize>) -> Result<Option<Tree>, Reason> {
        let place = place_of(root)?;
        let (true, Some(most)) = (is_native(root), most.or_else(share)) else {
            return Ok(None);
        };
        // Open before it is read, so that `poll` tells of each change after this reading.
        let Ok(mut mounts) = File::open("/proc/self/mountinfo") else {
            return Ok(None);
        };
        if is_mounted_below(root, &mut mounts) {
            return Ok(None);
        }
        // SAFETY: the descriptor that the call gives belongs to the file alone.
        let events = unsafe {
            let events = libc::inotify_init1(libc::IN_NONBLOCK | libc::IN_CLOEXEC);
            if events < 0 {
                return Ok(None);
            }
            File::from_raw_fd(events)
        };
        let (root, folders, paths) = (root.to_owned(), BTreeMap::new(), HashMap::new());
        Ok(Some(Tree { root, place, folders, paths, events, mounts, most, refused: false }))
    }

    /// Whether the tree still knows its folders, once it took in every change that ended before this call.
    pub fn is_current(&mut self, root: &Path, deadline: Instant) -> Result<bool, Reason> {
        if root != self.root || place_of(root)? != self.place || self.is_mounted() {
            return Ok(false);
        }
        self.drain(deadline)
    }

    /// The system refused a watch, so the tree can hold no whole listing.
    pub fn is_refused(&self) -> bool {
        self.refused
    }

    /// The names in a folder, read again only after an event that named it.
    pub fn folder(&mut self, path: &str, deadline: Instant) -> Result<Arc<Folder>, Reason> {
        if let Some(Watched { held: Some(folder), .. }) = self.folders.get(path) {
            return Ok(folder.clone());
        }
        self.watch(path)?;
        let folder = Folder::read(&self.root.join(path), deadline)?;
        if let Some(watched) = self.folders.get_mut(path) {
            watched.held = Some(folder.clone());
        }
        Ok(folder)
    }

    fn watch(&mut self, path: &str) -> Result<(), Reason> {
        let before = self.folders.get(path).map(|watched| watched.watch);
        if before.is_none() && self.folders.len() >= self.most {
            self.refused = true;
            return Err(Reason::NameUnresolved);
        }
        let place = CString::new(self.root.join(path).as_os_str().as_bytes()).map_err(|_| Reason::NameUnresolved)?;
        // The root may be a link, as for a walk.
        let only = libc::IN_ONLYDIR | if path.is_empty() { 0 } else { libc::IN_DONT_FOLLOW };
        // SAFETY: the path outlives the call.
        let watch = unsafe { libc::inotify_add_watch(self.events.as_raw_fd(), place.as_ptr(), CHANGES | only) };
        if watch < 0 {
            use io::ErrorKind::{NotADirectory, NotFound, PermissionDenied};
            // A folder that is gone or closed ends a walk too. Any other error is a watch that the system refused.
            self.refused = !matches!(io::Error::last_os_error().kind(), NotFound | NotADirectory | PermissionDenied);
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

    /// Whether a mount came below the root since the table of mounts was last read.
    fn is_mounted(&mut self) -> bool {
        let mut table = libc::pollfd { fd: self.mounts.as_raw_fd(), events: libc::POLLPRI, revents: 0 };
        // SAFETY: the one entry outlives the call.
        let changed = unsafe { libc::poll(&mut table, 1, 0) } != 0;
        changed && is_mounted_below(&self.root, &mut self.mounts)
    }
}

fn place_of(root: &Path) -> Result<(u64, u64), Reason> {
    fs::metadata(root).map(|found| (found.dev(), found.ino())).map_err(|_| Reason::NameUnresolved)
}

/// Whether every change of the root's file system gives an event. With no mount below the root, one file system holds
/// the whole vault.
fn is_native(root: &Path) -> bool {
    let Ok(path) = CString::new(root.as_os_str().as_bytes()) else {
        return false;
    };
    // SAFETY: `statfs` is plain data that is valid as zeros. It and the path outlive the call.
    let kind = unsafe {
        let mut found: libc::statfs = std::mem::zeroed();
        if libc::statfs(path.as_ptr(), &mut found) != 0 {
            return false;
        }
        found.f_type as u32
    };
    NATIVE.contains(&kind)
}

/// Half of the watches that one user may have: the worker and the user's other programs watch files too.
fn share() -> Option<usize> {
    let limit = fs::read_to_string("/proc/sys/fs/inotify/max_user_watches").ok()?;
    Some(limit.trim().parse::<usize>().ok()? / 2)
}

/// Whether anything is mounted below the root, or may be. A mount can be of any file system, and it can show one folder
/// at two paths.
fn is_mounted_below(root: &Path, mounts: &mut File) -> bool {
    let mut table = Vec::new();
    let read = mounts.seek(SeekFrom::Start(0)).and_then(|_| mounts.read_to_end(&mut table));
    match (read, fs::canonicalize(root)) {
        (Ok(_), Ok(root)) => names_below(&root, &table),
        _ => true,
    }
}

/// Whether the text of `/proc/self/mountinfo` names a mount below `root`. The mount point is the fifth word of a line.
fn names_below(root: &Path, table: &[u8]) -> bool {
    let places = table.split(|byte| *byte == b'\n').filter_map(|line| line.split(|byte| *byte == b' ').nth(4));
    places.map(unescaped).any(|place| {
        Path::new(OsStr::from_bytes(&place)).strip_prefix(root).is_ok_and(|below| !below.as_os_str().is_empty())
    })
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
