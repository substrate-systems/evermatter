//! The names of a vault, judged as Python judges them, and its files, read without following a link.
//!
//! `Rules` ports the path classes of `reserved_paths.py` and the ownership rule of `vault_store/ownership.py`; every
//! name that they compare with comes in the frame. `Tree` opens each folder from the vault root down, one name at a
//! time, and never through a link. A name or a file that Python may judge in another way refuses the request.

use std::ffi::{CStr, CString};
use std::fs::File;
use std::io::{self, Read};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::path::Path;

use regex::RegexSet;
use unicode_normalization::UnicodeNormalization;

use super::{Family, State};
use crate::fold;
use crate::mount;
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::store::Control;

/// The reason for a name or a file that the port does not judge.
pub const UNSEEN: Reason = Reason::NameUnresolved;

/// What the path rules say of a path (`reserved_paths.classify_logical` and `omission_code`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Class {
    Ordinary,
    /// A name of a reserved family, and whether the store holds the family's files.
    Reserved { stored: bool },
    /// The name turns into a path when it is folded (`UNSAFE_NAME`).
    Unsafe,
    /// The rules refuse the name (`REFUSED_NAME`).
    Refused,
    /// The rules refuse the name, and it may spell a reserved one, so no listing hints at it.
    Silent,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Look {
    pub class: Class,
    /// The store holds what is at this path (`vault_store.ownership`: PAGE).
    pub page: bool,
}

/// What `_classify_spelling` says of one spelling.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Spelled {
    Ordinary,
    Reserved { stored: bool },
    Invalid,
}

struct Matchers {
    whole: RegexSet,
    head: RegexSet,
    leaf: RegexSet,
    component: RegexSet,
}

pub struct Rules<'a> {
    state: &'a State,
    /// The names of the layout, folded as a component is.
    wrapper: String,
    outside: Vec<String>,
    /// The collection layers as `collections._portable_path_key` keys them, and the first folder of each as a name.
    layers: Vec<String>,
    layer_names: Vec<String>,
    matchers: Vec<Option<Matchers>>,
    /// Every pattern at once: a path that none of these matches needs no look at one family's own.
    any: Matchers,
}

fn matcher(patterns: Vec<&String>) -> Result<RegexSet, Reason> {
    // Python tests each with `fullmatch`.
    RegexSet::new(patterns.into_iter().map(|pattern| format!("^(?:{pattern})$"))).map_err(|_| Reason::BadFrame)
}

impl Matchers {
    fn of(families: &[&Family]) -> Result<Matchers, Reason> {
        let all = |field: fn(&Family) -> &Vec<String>| {
            matcher(families.iter().flat_map(|family| field(family)).collect())
        };
        Ok(Matchers {
            whole: all(|family| &family.patterns)?,
            head: all(|family| &family.tree_patterns)?,
            leaf: all(|family| &family.leaf_patterns)?,
            component: all(|family| &family.component_patterns)?,
        })
    }

    fn matches(&self, parts: &[String]) -> bool {
        (parts.len() == 1 && self.whole.is_match(&parts[0]))
            || self.head.is_match(&parts[0])
            || self.leaf.is_match(&parts[parts.len() - 1])
            || parts.iter().any(|part| self.component.is_match(part))
    }
}

/// `value` is `base`, or lies below it.
pub fn under(base: &str, value: &str) -> bool {
    value.strip_prefix(base).is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
}

/// The path of `name` in `folder`, which is "" for the root.
pub fn join(folder: &str, name: &str) -> String {
    if folder.is_empty() { name.to_owned() } else { format!("{folder}/{name}") }
}

/// Whether a name ends in `.md`, in any letter case.
pub fn markdown(name: &str) -> bool {
    name.len() >= 3 && name.as_bytes()[name.len() - 3..].eq_ignore_ascii_case(b".md")
}

fn key(text: &str) -> Result<String, Reason> {
    fold::label_key(text).ok_or(UNSEEN)
}

fn portable(path: &str) -> Result<String, Reason> {
    Ok(path.split('/').map(key).collect::<Result<Vec<_>, _>>()?.join("/"))
}

/// `reserved_paths.changes_path_boundaries`.
fn moves_boundaries(raw: &str, normal: &str) -> bool {
    ['/', '\\'].iter().any(|mark| raw.matches(*mark).count() != normal.matches(*mark).count())
}

impl<'a> Rules<'a> {
    pub fn new(state: &'a State, layer_roots: &[String]) -> Result<Rules<'a>, Reason> {
        let families: Vec<&Family> = state.families.iter().collect();
        let own = |family: &&Family| {
            let bare = family.patterns.is_empty()
                && family.tree_patterns.is_empty()
                && family.leaf_patterns.is_empty()
                && family.component_patterns.is_empty();
            if bare { Ok(None) } else { Matchers::of(&[family]).map(Some) }
        };
        let leaf = |layer: &String| fold::name_key(layer.rsplit('/').next().unwrap_or_default()).ok_or(UNSEEN);
        Ok(Rules {
            wrapper: key(&state.layout.wrapper)?,
            outside: state.layout.outside.iter().map(|name| key(name)).collect::<Result<_, _>>()?,
            layers: layer_roots.iter().map(|layer| portable(layer)).collect::<Result<_, _>>()?,
            layer_names: layer_roots.iter().map(leaf).collect::<Result<_, _>>()?,
            matchers: families.iter().map(own).collect::<Result<_, _>>()?,
            any: Matchers::of(&families)?,
            state,
        })
    }

    /// Judge a vault-relative path.
    pub fn look(&self, path: &str) -> Result<Look, Reason> {
        // A control character in a name reaches rules of Python's that this port does not follow.
        if path.is_empty() || path.contains(|c: char| c.is_control() || c == '\\') {
            return Err(UNSEEN);
        }
        let class = self.class(path)?;
        Ok(Look { class, page: self.page(path, class)? })
    }

    fn class(&self, raw: &str) -> Result<Class, Reason> {
        let normal = fold::nfkc(raw).ok_or(UNSEEN)?;
        let mut spelled = self.spelling(&normal)?;
        if !matches!(spelled, Spelled::Reserved { .. }) && raw != normal {
            if !moves_boundaries(raw, &normal) {
                if spelled == Spelled::Invalid && self.kept_as_written(raw)? {
                    spelled = self.spelling(&self.opened(raw)?)?;
                }
            } else {
                let literal = self.spelling(raw)?;
                if literal != Spelled::Ordinary {
                    spelled = literal;
                } else if spelled == Spelled::Ordinary || !(normal.contains(':') || self.alias(&normal, false)?) {
                    return Ok(Class::Unsafe);
                }
            }
        }
        Ok(match spelled {
            Spelled::Ordinary => Class::Ordinary,
            Spelled::Reserved { stored } => Class::Reserved { stored },
            Spelled::Invalid if self.alias(&normal, true)? => Class::Silent,
            Spelled::Invalid => Class::Refused,
        })
    }

    /// `reserved_paths.name_key`.
    pub fn name_key(&self, name: &str) -> Result<String, Reason> {
        let folded = fold::nfkc(name).ok_or(UNSEEN)?;
        let composed: String = name.nfc().collect();
        let refused = |name: &str| Ok::<bool, Reason>(self.spelling(name)? == Spelled::Invalid);
        let kept = folded != name
            && composed != folded
            && !moves_boundaries(name, &folded)
            && refused(&folded)?
            && !refused(&composed)?;
        Ok(if kept { composed } else { folded })
    }

    /// `reserved_paths.kept_as_written`.
    pub fn kept_as_written(&self, path: &str) -> Result<bool, Reason> {
        for part in path.split('/') {
            if Some(self.name_key(part)?) != fold::nfkc(part) {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// `reserved_paths.open_spelling`: the spelling under which Python opens an existing path.
    pub fn opened(&self, path: &str) -> Result<String, Reason> {
        Ok(path.split('/').map(|part| self.name_key(part)).collect::<Result<Vec<_>, _>>()?.join("/"))
    }

    /// `_classify_spelling` with no colon allowed.
    fn spelling(&self, text: &str) -> Result<Spelled, Reason> {
        if text.is_empty() || py_strip(text) != text || text.starts_with(['/', '\\']) {
            return Ok(Spelled::Invalid);
        }
        let text = text.replace('\\', "/");
        let parts: Vec<&str> = text.split('/').collect();
        let bad = |part: &&str| {
            part.is_empty() || matches!(*part, "." | "..") || part.contains(':') || part.ends_with(['.', ' '])
        };
        if parts.iter().any(bad) {
            return Ok(Spelled::Invalid);
        }
        self.parts(&parts)
    }

    /// `_classify_vault_parts` and `_classify_parts`.
    fn parts(&self, parts: &[&str]) -> Result<Spelled, Reason> {
        let folded: Vec<String> = parts.iter().map(|part| key(part)).collect::<Result<_, _>>()?;
        let nested = !self.state.layout.root();
        let below = match folded.first() {
            Some(first) if nested && *first == self.wrapper => &folded[1..],
            _ => &folded[..],
        };
        if below.is_empty() {
            return Ok(Spelled::Ordinary);
        }
        let families = &self.state.families;
        if !nested && below.len() > 1 && below[0] == self.wrapper && !self.outside.contains(&below[0]) {
            // A relayout keeps a private copy at the spelling of the layout before it.
            if families.iter().any(|family| family.replica && family.trees.contains(&below[1])) {
                return Ok(Spelled::Reserved { stored: false });
            }
        }
        let joined = below.join("/");
        let patterned = self.any.matches(below);
        let mut found: Option<&Family> = None;
        for (family, matchers) in families.iter().zip(&self.matchers) {
            let hit = family.exact.contains(&joined)
                || family.trees.iter().any(|tree| under(tree, &joined))
                || (patterned && matchers.as_ref().is_some_and(|matchers| matchers.matches(below)));
            if !hit {
                continue;
            }
            if family.replica {
                return Ok(Spelled::Reserved { stored: family.stored });
            }
            if found.is_some() {
                // Python calls such a registry ambiguous.
                return Err(UNSEEN);
            }
            found = Some(family);
        }
        Ok(found.map_or(Spelled::Ordinary, |family| Spelled::Reserved { stored: family.stored }))
    }

    /// `_protected_alias`: whether a refused name may spell a reserved path as Windows reads it.
    fn alias(&self, normal: &str, streams: bool) -> Result<bool, Reason> {
        let slashed = normal.replace('\\', "/");
        let mut parts = Vec::new();
        for token in slashed.split('/') {
            let token = if streams { token.split(':').next().unwrap_or_default() } else { token };
            if token.trim_end_matches(' ') == ".." {
                // Python folds such a path once more.
                return Err(UNSEEN);
            }
            let part = token.trim_end_matches([' ', '.']);
            if !part.is_empty() {
                parts.push(part);
            }
        }
        Ok(self.parts(&parts)? != Spelled::Ordinary)
    }

    /// `ownership.classify_by_rule`: whether the store holds the file at the path as a page.
    fn page(&self, path: &str, class: Class) -> Result<bool, Reason> {
        let layout = &self.state.layout;
        let head = path.split('/').next().unwrap_or_default();
        let below = if layout.root() {
            if head.starts_with('.') || layout.outside.iter().any(|name| name == head) {
                return Ok(false);
            }
            path
        } else {
            match path.strip_prefix(layout.wrapper.as_str()).and_then(|rest| rest.strip_prefix('/')) {
                Some(below) => below,
                None => return Ok(false),
            }
        };
        let leaf = below.rsplit('/').next().unwrap_or_default();
        if below.split('/').any(|part| part.starts_with('.')) || leaf.contains(&self.state.names.conflict_copy) {
            return Ok(false);
        }
        let layered = if layout.root() {
            self.layer_names.contains(&fold::name_key(head).ok_or(UNSEEN)?)
        } else {
            self.layered(path)?
        };
        if layered {
            return Ok(false);
        }
        Ok(match class {
            Class::Reserved { stored } => stored,
            Class::Ordinary => {
                markdown(path)
                    || below.split_once('/').is_some_and(|(first, _)| first == self.state.names.overlay)
            }
            _ => false,
        })
    }

    /// `collection_store.ownership.relevant`: the path is a collection layer, or lies in one.
    pub fn layered(&self, path: &str) -> Result<bool, Reason> {
        let path = portable(path)?;
        Ok(self.layers.iter().any(|layer| under(layer, &path)))
    }

    /// `policy.is_governance_path`.
    pub fn governance(&self, path: &str) -> Result<bool, Reason> {
        let name = fold::casefold(&self.state.names.governance).ok_or(Reason::BadFrame)?;
        for part in path.split('/') {
            if fold::casefold(part).ok_or(UNSEEN)? == name {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// The folder that a caller names, when the port reads it: a plain spelling of an ordinary path. Python re-spells
    /// a managed root that is written in another letter case.
    pub fn folder(&self, path: &str) -> Result<(), Reason> {
        if path.is_empty() {
            return Ok(());
        }
        let head = path.split('/').next().unwrap_or_default();
        let respelled =
            !self.state.layout.root() && head != self.state.layout.wrapper && key(head)? == self.wrapper;
        if respelled || self.look(path)?.class != Class::Ordinary || self.governance(path)? {
            return Err(UNSEEN);
        }
        Ok(())
    }
}

/// What a file system says of an entry, by the entry itself: a link counts as no kind.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Stat {
    pub kind: Option<Kind>,
    pub links: u64,
    pub size: i64,
    pub mtime: (i64, i64),
    ctime: (i64, i64),
    dev: u64,
    mount: u64,
    ino: u64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Kind {
    Folder,
    File,
}

impl Stat {
    #[allow(clippy::unnecessary_cast)] // The width of each field differs between the systems.
    fn of(raw: &libc::stat, mount: u64) -> Stat {
        Stat {
            kind: match raw.st_mode & libc::S_IFMT {
                libc::S_IFDIR => Some(Kind::Folder),
                libc::S_IFREG => Some(Kind::File),
                _ => None,
            },
            links: raw.st_nlink as u64,
            size: raw.st_size as i64,
            mtime: (raw.st_mtime as i64, raw.st_mtime_nsec as i64),
            ctime: (raw.st_ctime as i64, raw.st_ctime_nsec as i64),
            dev: raw.st_dev as u64,
            mount,
            ino: raw.st_ino as u64,
        }
    }

    /// Both stand on one mount, below which Python opens a vault's files.
    fn beside(&self, other: &Stat) -> bool {
        (self.dev, self.mount) == (other.dev, other.mount)
    }

    /// `os.stat_result.st_mtime`.
    pub fn seconds(&self) -> f64 {
        self.mtime.0 as f64 + 1e-9 * self.mtime.1 as f64
    }
}

/// `PageMeta.mtime`: a stored time in seconds, rounded as Python rounds it.
pub fn stored_seconds(nanoseconds: i64) -> f64 {
    let (seconds, rest) = (nanoseconds.div_euclid(1_000_000_000), nanoseconds.rem_euclid(1_000_000_000));
    seconds as f64 + rest as f64 / 1e9
}

fn stat(fd: &OwnedFd) -> Result<Stat, Reason> {
    // SAFETY: `libc::stat` is plain data, and the call fills it for a descriptor that is open.
    unsafe {
        let mut raw: libc::stat = std::mem::zeroed();
        if libc::fstat(fd.as_raw_fd(), &mut raw) != 0 {
            return Err(UNSEEN);
        }
        Ok(Stat::of(&raw, mount::of(fd).ok_or(UNSEEN)?))
    }
}

fn stat_at(folder: &OwnedFd, name: &str) -> Result<Option<Stat>, Reason> {
    let name = CString::new(name).map_err(|_| UNSEEN)?;
    // SAFETY: as in `stat`; the name is a C string that outlives the call.
    unsafe {
        let mut raw: libc::stat = std::mem::zeroed();
        if libc::fstatat(folder.as_raw_fd(), name.as_ptr(), &mut raw, libc::AT_SYMLINK_NOFOLLOW) == 0 {
            return Ok(Some(Stat::of(&raw, mount::at(folder, &name).ok_or(UNSEEN)?)));
        }
    }
    match io::Error::last_os_error().kind() {
        io::ErrorKind::NotFound => Ok(None),
        _ => Err(UNSEEN),
    }
}

/// Open one entry of a folder. A link does not open, and a pipe does not wait.
fn open_at(folder: &OwnedFd, name: &str, flags: libc::c_int) -> Result<Option<OwnedFd>, Reason> {
    let name = CString::new(name).map_err(|_| UNSEEN)?;
    let flags = flags | libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC;
    // SAFETY: the name is a C string that outlives the call, and the descriptor that it returns is owned here alone.
    let opened = unsafe { libc::openat(folder.as_raw_fd(), name.as_ptr(), flags) };
    if opened >= 0 {
        return Ok(Some(unsafe { OwnedFd::from_raw_fd(opened) }));
    }
    match io::Error::last_os_error().kind() {
        io::ErrorKind::NotFound => Ok(None),
        _ => Err(UNSEEN),
    }
}

fn clear_errno() {
    // SAFETY: each call returns this thread's own errno.
    unsafe {
        #[cfg(target_os = "linux")]
        let errno = libc::__errno_location();
        #[cfg(not(target_os = "linux"))]
        let errno = libc::__error();
        *errno = 0;
    }
}

/// The names in a folder. A name that is no UTF-8 text refuses.
fn names(folder: &OwnedFd) -> Result<Vec<String>, Reason> {
    // A descriptor of its own, since the stream takes it and moves its position.
    let own = open_at(folder, ".", libc::O_DIRECTORY)?.ok_or(UNSEEN)?;
    // SAFETY: the stream owns the descriptor from `fdopendir` to `closedir`; each entry is read before the next call.
    unsafe {
        let stream = libc::fdopendir(own.as_raw_fd());
        if stream.is_null() {
            return Err(UNSEEN);
        }
        std::mem::forget(own);
        let mut found = Ok(Vec::new());
        loop {
            clear_errno();
            let entry = libc::readdir(stream);
            if entry.is_null() {
                if io::Error::last_os_error().raw_os_error() != Some(0) {
                    found = Err(UNSEEN);
                }
                break;
            }
            match CStr::from_ptr((*entry).d_name.as_ptr()).to_str() {
                Ok("." | "..") => {}
                Ok(name) => {
                    if let Ok(names) = &mut found {
                        names.push(name.to_owned());
                    }
                }
                Err(_) => {
                    found = Err(UNSEEN);
                    break;
                }
            }
        }
        libc::closedir(stream);
        found
    }
}

/// An open folder of the vault.
pub struct Folder {
    fd: OwnedFd,
    pub stat: Stat,
}

/// A vault's files, below a root that stays open.
pub struct Tree<'a> {
    root: Folder,
    control: &'a Control,
}

impl<'a> Tree<'a> {
    pub fn open(root: &Path, control: &'a Control) -> Result<Tree<'a>, Reason> {
        let fd = OwnedFd::from(File::open(root).map_err(|_| Reason::VaultLayout)?);
        let stat = stat(&fd)?;
        if stat.kind != Some(Kind::Folder) {
            return Err(Reason::VaultLayout);
        }
        Ok(Tree { root: Folder { fd, stat }, control })
    }

    /// The reason to stop now, if there is one.
    pub fn check(&self) -> Result<(), Reason> {
        self.control.stop_reason().map_or(Ok(()), Err)
    }

    /// Open a folder by its vault-relative path, or None when no such name exists. A link or a file on the way, a
    /// folder on another mount and one that may not be read refuse: Python reports each in a way of its own.
    pub fn folder(&self, path: &str) -> Result<Option<Folder>, Reason> {
        self.check()?;
        let mut at = open_at(&self.root.fd, ".", libc::O_DIRECTORY)?.ok_or(UNSEEN)?;
        for part in path.split('/').filter(|part| !part.is_empty()) {
            match open_at(&at, part, libc::O_DIRECTORY)? {
                Some(next) => at = next,
                None => return Ok(None),
            }
        }
        let found = stat(&at)?;
        if !found.beside(&self.root.stat) {
            return Err(UNSEEN);
        }
        Ok(Some(Folder { fd: at, stat: found }))
    }

    /// Whether the folder at the path is spelled so on the disk. A disk that folds letter case opens another spelling.
    pub fn spelled(&self, path: &str) -> Result<bool, Reason> {
        let mut parent = String::new();
        for part in path.split('/').filter(|part| !part.is_empty()) {
            let Some(folder) = self.folder(&parent)? else { return Ok(false) };
            if !names(&folder.fd)?.iter().any(|name| name == part) {
                return Ok(false);
            }
            parent = join(&parent, part);
        }
        Ok(true)
    }

    /// Whether the folder of the path holds another name with the same key as the path's own.
    pub fn twinned(&self, path: &str, key: impl Fn(&str) -> Result<String, Reason>) -> Result<bool, Reason> {
        let (folder, own) = path.rsplit_once('/').unwrap_or(("", path));
        let Some(folder) = self.folder(folder)? else { return Ok(false) };
        let wanted = key(own)?;
        for name in names(&folder.fd)? {
            self.check()?;
            if name != own && key(&name)? == wanted {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// The entries of a folder in name order, less those that `left_out` names. A folder that changes refuses.
    pub fn children(
        &self,
        folder: &Folder,
        left_out: impl Fn(&str) -> bool,
    ) -> Result<Vec<(String, Stat)>, Reason> {
        let mut found = Vec::new();
        for name in names(&folder.fd)? {
            self.check()?;
            if left_out(&name) {
                continue;
            }
            let entry = stat_at(&folder.fd, &name)?.ok_or(UNSEEN)?;
            if entry.kind.is_some() && !entry.beside(&self.root.stat) {
                return Err(UNSEEN);
            }
            found.push((name, entry));
        }
        self.unchanged(folder)?;
        found.sort_by(|left, right| left.0.cmp(&right.0));
        Ok(found)
    }

    pub fn unchanged(&self, folder: &Folder) -> Result<(), Reason> {
        if stat(&folder.fd)? == folder.stat { Ok(()) } else { Err(UNSEEN) }
    }

    /// The entry of this name now, by itself.
    pub fn entry(&self, folder: &Folder, name: &str) -> Result<Option<Stat>, Reason> {
        stat_at(&folder.fd, name)
    }

    /// Open a regular file that the walk saw as `seen`, and read its bytes when `wanted`.
    pub fn file(&self, folder: &Folder, name: &str, seen: &Stat, wanted: bool) -> Result<Vec<u8>, Reason> {
        self.check()?;
        if seen.kind != Some(Kind::File) || seen.links != 1 || !seen.beside(&self.root.stat) {
            return Err(UNSEEN);
        }
        let fd = open_at(&folder.fd, name, 0)?.ok_or(UNSEEN)?;
        if stat(&fd)? != *seen {
            return Err(UNSEEN);
        }
        let mut bytes = Vec::new();
        if wanted {
            let mut file = File::from(fd.try_clone().map_err(|_| UNSEEN)?);
            let mut chunk = vec![0; 1 << 16];
            loop {
                self.check()?;
                match file.read(&mut chunk) {
                    Ok(0) => break,
                    Ok(count) => bytes.extend_from_slice(&chunk[..count]),
                    Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                    Err(_) => return Err(UNSEEN),
                }
            }
            if stat(&fd)? != *seen || bytes.len() as i64 != seen.size {
                return Err(UNSEEN);
            }
        }
        Ok(bytes)
    }
}
