//! The folders of the vault and the names in them, kept between requests.
//!
//! Python proves the loose files by a walk of the whole vault for each lookup, so its answer holds every change that
//! ended before the lookup began. A kept listing keeps that promise with inotify: on a file system of this kernel the
//! event of a change is in the queue before the system call that made the change returns. So a request first empties
//! the queue, then reads again only the folders that an event named. Where the promise does not hold, nothing is kept
//! and the request walks.

use std::ffi::OsStr;
use std::fs;
use std::path::Path;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use crate::held::Root;
use crate::protocol::Reason;

#[cfg(target_os = "linux")]
mod tree;

use tree::Tree;

/// The other systems tell of a change only some time after it, so nothing is kept there.
#[cfg(not(target_os = "linux"))]
mod tree {
    use super::*;

    pub enum Tree {}

    impl Tree {
        pub fn open(_root: &Root, _most: Option<usize>) -> Option<Tree> {
            None
        }

        pub fn is_current(&mut self, _root: &Root, _deadline: Instant) -> Result<bool, Reason> {
            match *self {}
        }

        pub fn folder(&mut self, _root: &Root, _path: &str, _deadline: Instant) -> Result<Arc<Folder>, Reason> {
            match *self {}
        }

        pub fn is_refused(&self) -> bool {
            match *self {}
        }
    }
}

/// How long nothing is kept after the system refused a listing. The walk that found the refusal was for nothing.
const REFUSED: Duration = Duration::from_secs(600);

/// The names in one folder that a lookup of pages asks for.
pub struct Folder {
    pub folders: Box<[Box<str>]>,
    /// The regular files whose name ends as a page's does.
    pub pages: Box<[Box<str>]>,
}

/// How a walk reads the folder at a vault-relative path.
pub type Read<'a> = &'a mut (dyn FnMut(&str) -> Result<Arc<Folder>, Reason> + 'a);

impl Folder {
    fn read(folder: &Path, deadline: Instant) -> Result<Arc<Folder>, Reason> {
        let (mut folders, mut pages) = (Vec::<Box<str>>::new(), Vec::<Box<str>>::new());
        for entry in fs::read_dir(folder).map_err(|_| Reason::NameUnresolved)? {
            // At each name, for a vault can hold far more pictures than pages.
            if Instant::now() >= deadline {
                return Err(Reason::Deadline);
            }
            let entry = entry.map_err(|_| Reason::NameUnresolved)?;
            let kind = entry.file_type().map_err(|_| Reason::NameUnresolved)?;
            let name = entry.file_name();
            let name = match name.to_str() {
                Some(name) => name,
                // Both of Python's walks reject a regular attachment by its suffix before inspecting its path.
                None if kind.is_file() && has_non_markdown_extension(&name) => continue,
                None => return Err(Reason::NameUnresolved),
            };
            if kind.is_dir() {
                folders.push(name.into());
            } else if kind.is_file() && is_page(name) {
                // No walk of Python's follows a link.
                pages.push(name.into());
            }
        }
        Ok(Arc::new(Folder { folders: folders.into(), pages: pages.into() }))
    }
}

fn has_non_markdown_extension(name: &OsStr) -> bool {
    Path::new(name).extension().is_some_and(|extension| {
        let bytes = extension.as_encoded_bytes();
        !bytes.is_empty() && !bytes.eq_ignore_ascii_case(b"md")
    })
}

/// A page is a file that ends in `.md`, in any letter case (`ownership.is_markdown`).
pub(crate) fn is_page(name: &str) -> bool {
    name.to_lowercase().ends_with(".md")
}

/// The listing of the one vault this process serves.
pub static KEPT: Listing = Listing::new();

/// One request at a time has the tree, so that two requests do not both read the whole vault.
pub struct Listing {
    held: Mutex<Held>,
    free: Condvar,
    /// The most watches it takes, where the system's own limit does not say it.
    most: Option<usize>,
}

struct Held {
    tree: Option<Tree>,
    /// The last request with the tree walked to the end.
    whole: bool,
    /// A request has the tree.
    busy: bool,
    /// Nothing is kept until then.
    refused: Option<Instant>,
}

/// The time in which one request has the tree. No lock is held in it.
struct Turn<'a> {
    listing: &'a Listing,
    tree: Option<Tree>,
    whole: bool,
    refused: bool,
}

impl Listing {
    const fn new() -> Self {
        let held = Held { tree: None, whole: false, busy: false, refused: None };
        Listing { held: Mutex::new(held), free: Condvar::new(), most: None }
    }

    /// What `walk` finds in the vault as it is now, or later.
    pub fn walk<T>(
        &self,
        root: &Path,
        deadline: Instant,
        walk: impl Fn(Read) -> Result<T, Reason>,
    ) -> Result<T, Reason> {
        if let Some(mut turn) = self.turn(deadline)? {
            // Open for this request alone: nobody can take out a drive on which a folder is open.
            let held = Root::open(root).map_err(|_| Reason::NameUnresolved)?;
            let current = match &mut turn.tree {
                Some(tree) => tree.is_current(&held, deadline)?,
                None => false,
            };
            if !current {
                // The old tree gives its watches back before the new one takes any.
                turn.tree = None;
                turn.tree = Tree::open(&held, self.most);
            }
            if let Some(tree) = &mut turn.tree {
                let found = walk(&mut |folder: &str| tree.folder(&held, folder, deadline));
                if !tree.is_refused() {
                    turn.whole = found.is_ok();
                    return found;
                }
            }
            turn.tree = None;
            turn.refused = true;
        }
        fresh(root, deadline, walk)
    }

    /// What the engine's status says: `kept` after a walk that came to its end, `unfinished` after one that the time or a
    /// folder ended, `walks` while nothing is kept, `busy` while a request has the tree, and `none` before the first one.
    pub fn state(&self) -> &'static str {
        let held = self.lock();
        match held.refused {
            Some(until) if Instant::now() < until => "walks",
            _ if held.busy => "busy",
            _ if held.tree.is_some() && held.whole => "kept",
            _ if held.tree.is_some() => "unfinished",
            _ => "none",
        }
    }

    /// Whether a walk now reads only the folders that changed since the last one.
    pub fn is_kept(&self) -> bool {
        self.state() == "kept"
    }

    /// The tree, once no other request has it. None while nothing is kept.
    fn turn(&self, deadline: Instant) -> Result<Option<Turn<'_>>, Reason> {
        let mut held = self.lock();
        loop {
            let now = Instant::now();
            if held.refused.is_some_and(|until| now < until) {
                return Ok(None);
            }
            if !held.busy {
                held.busy = true;
                return Ok(Some(Turn { listing: self, tree: held.tree.take(), whole: false, refused: false }));
            }
            if now >= deadline {
                return Err(Reason::Deadline);
            }
            held = self.free.wait_timeout(held, deadline - now).unwrap_or_else(PoisonError::into_inner).0;
        }
    }

    fn lock(&self) -> MutexGuard<'_, Held> {
        self.held.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Drop for Turn<'_> {
    fn drop(&mut self) {
        let mut held = self.listing.lock();
        held.tree = self.tree.take();
        held.whole = self.whole;
        held.busy = false;
        held.refused = self.refused.then(|| Instant::now() + REFUSED);
        drop(held);
        self.listing.free.notify_all();
    }
}

/// What `walk` finds when it reads each folder from the disk.
fn fresh<T>(root: &Path, deadline: Instant, walk: impl Fn(Read) -> Result<T, Reason>) -> Result<T, Reason> {
    walk(&mut |folder: &str| Folder::read(&root.join(folder), deadline))
}
