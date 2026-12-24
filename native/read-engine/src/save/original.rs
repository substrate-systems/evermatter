//! A file of a save that is no page, such as the text that a person hands over as evidence: its bytes stand in the vault
//! itself, and the store keeps their hash.
//!
//! The bytes are written and synced before the turn, in the private stage where Python's uploads wait
//! (`upload_stage.py`). A core that dies leaves a part there whose lock is free, and Python's next start removes it. The
//! turn then only gives the file its name, as its last step before COMMIT, and takes it back while it still holds the
//! store: once the store is free, Python may place a file of its own under that name.

use std::ffi::{CStr, CString};
use std::fs::{self, DirBuilder, File, OpenOptions, Permissions};
use std::io::{self, Read, Write as _};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

use sha2::{Digest, Sha256};

use super::plan::{Bytes, Place, Plan, Write};
use super::token::Token;
use super::txn::reached;
use super::Refusal;
use crate::derive::unicode::{casefold, nfc};
use crate::model::PageRef;
use crate::protocol::Reason;
use crate::sha256::{hex, hex_digest};

/// What Python's own save leaves on a file and on a folder that it makes, whatever the core's umask is.
const FILE_MODE: u32 = 0o600;
const FOLDER_MODE: u32 = 0o700;
const CHUNK: usize = 1024 * 1024;

fn failed(_: io::Error) -> Refusal {
    Refusal::Engine(Reason::StoreError)
}

/// The files of one save that wait for their names. What is left of them goes when this drops.
pub struct Stages<'a> {
    token: &'a Token,
    made: Vec<Stage>,
}

struct Stage {
    folder: PathBuf,
    sha256: String,
    size: u64,
    part: PathBuf,
    lock: PathBuf,
    /// Held for as long as the part is there: a part with a free lock belongs to nobody.
    _held: File,
}

impl Drop for Stage {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.part);
        let _ = fs::remove_file(&self.lock);
    }
}

impl<'a> Stages<'a> {
    pub fn new(token: &'a Token) -> Stages<'a> {
        Stages { token, made: Vec::new() }
    }

    /// Stage every file of `plan`. One that a plan before it staged is not written again.
    pub fn fill(&mut self, plan: &Plan) -> Result<(), Refusal> {
        let mut spare = std::mem::take(&mut self.made);
        for write in &plan.writes {
            let Write::Original { place, bytes, sha256, size, .. } = write else { continue };
            let same = |stage: &Stage| stage.folder == place.stage && stage.sha256 == *sha256 && stage.size == *size;
            let stage = match spare.iter().position(same) {
                Some(at) => spare.swap_remove(at),
                None => self.stage(place, bytes, sha256, *size, self.made.len() + spare.len())?,
            };
            self.made.push(stage);
        }
        Ok(())
    }

    fn stage(&self, place: &Place, bytes: &Bytes, sha256: &str, size: u64, number: usize) -> Result<Stage, Refusal> {
        let folder = &place.stage;
        match DirBuilder::new().mode(FOLDER_MODE).create(folder) {
            Err(error) if error.kind() != io::ErrorKind::AlreadyExists => return Err(failed(error)),
            _ => {}
        }
        if !fs::symlink_metadata(folder).map_err(failed)?.is_dir() {
            return Err(Reason::StoreError.into());
        }
        // `upload_stage._STAGE_NAME`: 32 hexadecimal digits, of a part and of its lock.
        let name = &hex_digest(format!("{}\0{number}", self.token.as_str()).as_bytes())[..32];
        let [part, lock] = ["part", "lock"].map(|kind| folder.join(format!("{name}.{kind}")));
        let private = |path: &Path| {
            OpenOptions::new().write(true).create_new(true).mode(FILE_MODE).custom_flags(libc::O_NOFOLLOW).open(path)
        };
        let held = private(&lock).map_err(failed)?;
        let stage = Stage { folder: folder.clone(), sha256: sha256.to_owned(), size, part, lock, _held: held };
        // SAFETY: flock on a descriptor that `stage` owns.
        if unsafe { libc::flock(stage._held.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return Err(Reason::StoreError.into());
        }
        let mut file = private(&stage.part).map_err(failed)?;
        let found = match bytes {
            Bytes::Here(body) => copied(&mut body.bytes(), &mut file, size)?,
            Bytes::Staged(path) => copied(&mut opened(path)?, &mut file, size)?,
        };
        if found != (size, sha256.to_owned()) {
            return Err(Refusal::Conflict); // these are not the bytes that the command decided on
        }
        file.set_permissions(Permissions::from_mode(FILE_MODE)).map_err(failed)?;
        file.sync_all().map_err(failed)?;
        Ok(stage)
    }

    /// Give every file of `writes`, which are those of the last plan, its name.
    pub fn place(&self, writes: &[Write]) -> Result<Placed, Refusal> {
        let mut placed = Placed::default();
        let originals = writes.iter().filter_map(|write| match write {
            Write::Original { page, place, .. } => Some((page, place)),
            _ => None,
        });
        for ((page, place), stage) in originals.zip(&self.made) {
            placed.put(&place.vault, page, &stage.part)?;
        }
        Ok(placed)
    }
}

/// A file that waits elsewhere, which stays as it is. A link or anything but a file is none.
fn opened(path: &Path) -> Result<File, Refusal> {
    let flags = libc::O_NOFOLLOW | libc::O_NONBLOCK;
    let file = OpenOptions::new().read(true).custom_flags(flags).open(path).map_err(|_| Refusal::Conflict)?;
    if file.metadata().map_err(failed)?.is_file() { Ok(file) } else { Err(Refusal::Conflict) }
}

/// Copy up to one byte more than `size`, and say how many bytes came and their hash.
fn copied(from: &mut dyn Read, to: &mut File, size: u64) -> Result<(u64, String), Refusal> {
    let mut from = from.take(size.saturating_add(1));
    let (mut hash, mut length, mut chunk) = (Sha256::new(), 0, vec![0; CHUNK.min(size as usize + 1)]);
    loop {
        let read = match from.read(&mut chunk) {
            Ok(0) => return Ok((length, hex(&hash.finalize()))),
            Ok(read) => read,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(failed(error)),
        };
        hash.update(&chunk[..read]);
        to.write_all(&chunk[..read]).map_err(failed)?;
        length += read as u64;
    }
}

/// The names that this save gave. Unless it is `kept`, each one goes when this drops, and with it each folder that the
/// save made. It must drop while the turn holds the store.
#[derive(Default)]
#[must_use]
pub struct Placed {
    /// The folder of each file, its name there, and the device and the number of the file.
    files: Vec<(File, CString, (u64, u64))>,
    /// Each folder that was made, in that of its parent.
    folders: Vec<(File, CString)>,
}

impl Placed {
    /// The commit stands, or only the store knows whether it does.
    pub fn kept(mut self) {
        self.files.clear();
        self.folders.clear();
    }

    fn put(&mut self, vault: &Path, page: &PageRef, part: &Path) -> Result<(), Refusal> {
        let (folders, name) = page.as_str().rsplit_once('/').unwrap_or(("", page.as_str()));
        let mut at = OpenOptions::new().read(true).custom_flags(libc::O_DIRECTORY).open(vault).map_err(failed)?;
        let mut path = vault.to_owned();
        for folder in folders.split('/').filter(|folder| !folder.is_empty()) {
            let name = c_name(folder)?;
            let next = match open_in(&at, &name) {
                Err(error) if error.kind() == io::ErrorKind::NotFound => {
                    self.make(&at, &path, folder)?;
                    open_in(&at, &name)
                }
                found => found,
            };
            at = next.map_err(failed)?;
            path.push(folder);
        }
        if has_variant(&path, name)? {
            return Err(Refusal::CaseTwin);
        }
        let file = fs::symlink_metadata(part).map_err(failed)?;
        reached("placing");
        let name = c_name(name)?;
        rename_new(part, &at, &name)?;
        let folder = at.try_clone();
        self.files.push((at, name, (file.dev(), file.ino())));
        folder.and_then(|folder| folder.sync_all()).map_err(failed)
    }

    fn make(&mut self, parent: &File, path: &Path, folder: &str) -> Result<(), Refusal> {
        if has_variant(path, folder)? {
            return Err(Refusal::CaseTwin);
        }
        let name = c_name(folder)?;
        let parent = parent.try_clone().map_err(failed)?;
        // SAFETY: a descriptor and a C string that live through the call.
        if unsafe { libc::mkdirat(parent.as_raw_fd(), name.as_ptr(), FOLDER_MODE as libc::mode_t) } != 0 {
            return Err(failed(io::Error::last_os_error()));
        }
        let made = open_in(&parent, &name);
        self.folders.push((parent, name));
        let made = made.map_err(failed)?;
        // The group bit that a folder takes from its parent stays, as it does on one that Python makes.
        let mode = made.metadata().map_err(failed)?.mode() & 0o7000 | FOLDER_MODE;
        made.set_permissions(Permissions::from_mode(mode)).map_err(failed)?;
        self.folders.last().map_or(Ok(()), |(parent, _)| parent.sync_all()).map_err(failed)
    }
}

impl Drop for Placed {
    fn drop(&mut self) {
        for (folder, name, file) in self.files.drain(..) {
            // Another file under that name is someone else's.
            if open_file_in(&folder, &name).and_then(|held| held.metadata()).is_ok_and(|held| (held.dev(), held.ino()) == file) {
                // SAFETY: a descriptor and a C string that live through the call.
                unsafe { libc::unlinkat(folder.as_raw_fd(), name.as_ptr(), 0) };
                let _ = folder.sync_all();
            }
        }
        for (parent, name) in self.folders.drain(..).rev() {
            // SAFETY: as above. A folder that holds something by now stays.
            unsafe { libc::unlinkat(parent.as_raw_fd(), name.as_ptr(), libc::AT_REMOVEDIR) };
        }
    }
}

fn c_name(name: &str) -> Result<CString, Refusal> {
    CString::new(name).map_err(|_| Reason::StoreError.into())
}

fn open_at(folder: &File, name: &CStr, flags: libc::c_int) -> io::Result<File> {
    // SAFETY: a descriptor and a C string that live through the call; the new descriptor has no other owner.
    unsafe {
        let opened = libc::openat(folder.as_raw_fd(), name.as_ptr(), flags | libc::O_NOFOLLOW | libc::O_CLOEXEC);
        if opened < 0 { Err(io::Error::last_os_error()) } else { Ok(File::from_raw_fd(opened)) }
    }
}

fn open_in(folder: &File, name: &CStr) -> io::Result<File> {
    open_at(folder, name, libc::O_RDONLY | libc::O_DIRECTORY)
}

fn open_file_in(folder: &File, name: &CStr) -> io::Result<File> {
    open_at(folder, name, libc::O_RDONLY | libc::O_NONBLOCK)
}

/// `held_fs.name_variants`: whether the folder has a name that differs from `name` only by letter case or Unicode form.
fn has_variant(folder: &Path, name: &str) -> Result<bool, Refusal> {
    let key = |name: &str| casefold(&nfc(name));
    for entry in fs::read_dir(folder).map_err(failed)? {
        let entry = entry.map_err(failed)?.file_name();
        if entry.as_bytes() != name.as_bytes() && entry.to_str().is_some_and(|other| key(other) == key(name)) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Move `part` to `name`, or refuse a name that is taken. Only the kernel can do both in one step.
#[cfg(target_os = "linux")]
fn rename_new(part: &Path, folder: &File, name: &CStr) -> Result<(), Refusal> {
    let part = CString::new(part.as_os_str().as_bytes()).map_err(|_| Refusal::Engine(Reason::StoreError))?;
    // SAFETY: a descriptor and two C strings that live through the call.
    let moved = unsafe {
        libc::renameat2(libc::AT_FDCWD, part.as_ptr(), folder.as_raw_fd(), name.as_ptr(), libc::RENAME_NOREPLACE)
    };
    match io::Error::last_os_error() {
        _ if moved == 0 => Ok(()),
        error if error.kind() == io::ErrorKind::AlreadyExists => Err(Refusal::Conflict),
        error => Err(failed(error)),
    }
}

/// Python has no such move elsewhere either, and says so.
#[cfg(not(target_os = "linux"))]
fn rename_new(_: &Path, _: &File, _: &CStr) -> Result<(), Refusal> {
    Err(Reason::StoreError.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::edge::text::Body;

    const TEXT: &str = "Kelp was counted.\r\n\n";

    fn vault(name: &str) -> Place {
        let vault = std::env::temp_dir().join(format!("evermatter-original-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&vault);
        fs::create_dir_all(&vault).unwrap();
        Place { stage: vault.join("stage"), vault }
    }

    fn original(place: &Place, page: &str, bytes: Bytes, size: u64) -> Plan {
        let write = Write::Original {
            page: PageRef::new(page).unwrap(), place: place.clone(), bytes, sha256: hex_digest(TEXT.as_bytes()), size,
        };
        super::super::canonical::tests::plan(vec![write])
    }

    fn token() -> Token {
        Token::try_from("0188c4a0b0007abc8def012345678901".to_owned()).unwrap()
    }

    fn here() -> Bytes {
        Bytes::Here(Body::whole(TEXT))
    }

    fn names(folder: &Path) -> Vec<String> {
        let mut names: Vec<_> =
            fs::read_dir(folder).unwrap().map(|entry| entry.unwrap().file_name().into_string().unwrap()).collect();
        names.sort();
        names
    }

    /// A save that fails after it placed its file would leave one that no row names, in folders that nobody made.
    #[test]
    fn a_file_goes_with_the_folders_that_the_save_made_unless_it_is_kept() {
        let place = vault("kept");
        fs::create_dir(place.vault.join("Evidence")).unwrap();
        let plan = original(&place, "Evidence/Pier/logs/Tide.txt", here(), TEXT.len() as u64);
        let token = token();
        let mut stages = Stages::new(&token);
        stages.fill(&plan).unwrap();
        let file = place.vault.join("Evidence/Pier/logs/Tide.txt");
        let placed = stages.place(&plan.writes).unwrap();
        assert_eq!(fs::read(&file).unwrap(), TEXT.as_bytes());
        let mode = |path: &Path| fs::metadata(path).unwrap().mode() & 0o777;
        assert_eq!((mode(&file), mode(file.parent().unwrap())), (0o600, 0o700));
        drop(placed);
        assert_eq!(names(&place.vault.join("Evidence")), [""; 0]);
        drop(stages);
        let mut stages = Stages::new(&token);
        stages.fill(&plan).unwrap();
        stages.place(&plan.writes).unwrap().kept();
        drop(stages);
        assert_eq!(fs::read(&file).unwrap(), TEXT.as_bytes());
        assert_eq!(names(&place.stage), [""; 0]);
        fs::remove_dir_all(&place.vault).unwrap();
    }

    /// Another file under the name is a person's, whatever it holds.
    #[test]
    fn a_taken_name_and_one_that_differs_only_by_its_letters_are_refused_and_left() {
        let place = vault("taken");
        let token = token();
        for (held, page, refusal) in [
            ("Tide.txt", "Tide.txt", Refusal::Conflict),
            ("LOG.txt", "Log.txt", Refusal::CaseTwin),
            ("pier/note.txt", "Pier/new/Tide.txt", Refusal::CaseTwin),
        ] {
            let held = place.vault.join(held);
            fs::create_dir_all(held.parent().unwrap()).unwrap();
            fs::write(&held, "mine").unwrap();
            let plan = original(&place, page, here(), TEXT.len() as u64);
            let mut stages = Stages::new(&token);
            stages.fill(&plan).unwrap();
            assert_eq!(stages.place(&plan.writes).err(), Some(refusal), "{page}");
            assert_eq!(fs::read(&held).unwrap(), b"mine");
        }
        assert_eq!(names(&place.vault), ["LOG.txt", "Tide.txt", "pier", "stage"]);
        assert_eq!(names(&place.stage), [""; 0]);
        fs::remove_dir_all(&place.vault).unwrap();
    }

    /// The store would state a hash that the file does not have.
    #[test]
    fn a_staged_file_with_other_bytes_and_a_link_are_refused() {
        let place = vault("staged");
        let [staged, link] = ["staged.txt", "link.txt"].map(|name| place.vault.join(name));
        std::os::unix::fs::symlink(&staged, &link).unwrap();
        let token = token();
        let size = TEXT.len() as u64;
        for (held, path, size, refusal) in [
            (TEXT, &staged, size, None),
            (TEXT, &link, size, Some(Refusal::Conflict)),
            (TEXT, &staged, size - 1, Some(Refusal::Conflict)),
            (TEXT, &staged, size + 1, Some(Refusal::Conflict)),
            ("Kelp was counted.\r\n ", &staged, size, Some(Refusal::Conflict)),
        ] {
            fs::write(&staged, held).unwrap();
            let plan = original(&place, "Tide.txt", Bytes::Staged(path.clone()), size);
            assert_eq!(Stages::new(&token).fill(&plan).err(), refusal);
            assert_eq!(fs::read(&staged).unwrap(), held.as_bytes());
            assert_eq!(names(&place.stage), [""; 0]);
        }
        fs::remove_dir_all(&place.vault).unwrap();
    }

    /// A plan that is made anew inside the turn mostly has the same file, which is synced already.
    #[test]
    fn a_plan_made_anew_keeps_the_file_that_is_staged() {
        let place = vault("anew");
        let token = token();
        let size = TEXT.len() as u64;
        let mut stages = Stages::new(&token);
        stages.fill(&original(&place, "Tide.txt", here(), size)).unwrap();
        let before = names(&place.stage);
        let gone = Bytes::Staged(place.vault.join("gone.txt"));
        let anew = original(&place, "Tide-2.txt", gone, size);
        stages.fill(&anew).unwrap();
        assert_eq!((names(&place.stage), before.len()), (before, 2));
        stages.place(&anew.writes).unwrap().kept();
        assert_eq!(fs::read(place.vault.join("Tide-2.txt")).unwrap(), TEXT.as_bytes());
        fs::remove_dir_all(&place.vault).unwrap();
    }
}
