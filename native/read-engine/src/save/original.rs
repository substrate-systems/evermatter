//! A file of a save that is no page, such as the text that a person hands over as evidence: its bytes stand in the vault
//! itself, and the store keeps their hash.
//!
//! The bytes are written and synced before the turn, in the private stage where Python's uploads wait
//! (`upload_stage.py`). A core that dies leaves a part there whose lock is free, and Python's next start removes it.
//!
//! The engine writes no file in the vault. Python gives each file its name (`save_place.py`), when the turn asks it to
//! with the last question before COMMIT. If the engine then makes no commit, Python takes the file back
//! (`save_settle.py`), by the lines that the journal had of it before the question.

use std::ffi::OsStr;
use std::fs::{self, DirBuilder, File, Metadata, OpenOptions, Permissions};
use std::io::{self, Read, Write as _};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use super::journal::Journal;
use super::plan::{Bytes, Plan, Write};
use super::token::Token;
use super::Refusal;
use crate::model::PageRef;
use crate::protocol::Reason;
use crate::sha256::{hex, hex_digest};

/// What Python's own save leaves on a file, whatever the core's umask is, and what its stage has.
const FILE_MODE: u32 = 0o600;
const FOLDER_MODE: u32 = 0o700;
const CHUNK: usize = 1024 * 1024;

fn failed(_: io::Error) -> Refusal {
    Refusal::Engine(Reason::StoreError)
}

/// When the bytes of a file were written last, in nanoseconds.
fn written_ns(at: &Metadata) -> i64 {
    at.mtime() * 1_000_000_000 + at.mtime_nsec()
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
    /// `held_fs.stat_witness` of the synced part. By it Python knows the file that was hashed here without reading it.
    witness: [i64; 5],
    /// The synced part, which stays open: it is still this file when it has its name in the vault.
    synced: Option<File>,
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
            let Write::Original { stage, bytes, sha256, size, .. } = write else { continue };
            let same = |made: &Stage| made.folder == *stage && made.sha256 == *sha256 && made.size == *size;
            let staged = match spare.iter().position(same) {
                Some(at) => spare.swap_remove(at),
                None => self.stage(stage, bytes, sha256, *size, self.made.len() + spare.len())?,
            };
            self.made.push(staged);
        }
        Ok(())
    }

    fn stage(&self, folder: &Path, bytes: &Bytes, sha256: &str, size: u64, number: usize) -> Result<Stage, Refusal> {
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
        let mut stage = Stage {
            folder: folder.to_owned(), sha256: sha256.to_owned(), size, part, lock, witness: [0; 5], synced: None,
            _held: held,
        };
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
        let at = file.metadata().map_err(failed)?;
        let changed = at.ctime() * 1_000_000_000 + at.ctime_nsec();
        stage.witness = [at.dev() as i64, at.ino() as i64, size as i64, written_ns(&at), changed];
        stage.synced = Some(file);
        Ok(stage)
    }

    /// Refuse the commit when a file is not the one any more that was hashed. Someone may edit, replace or remove it as
    /// soon as it has its name, and the store would then state a hash that no file has.
    pub fn stand(&self) -> Result<(), Refusal> {
        let stands = |stage: &Stage| {
            let found = stage.synced.as_ref().and_then(|file| file.metadata().ok());
            found.is_some_and(|at| at.nlink() == 1 && at.size() == stage.size && written_ns(&at) == stage.witness[3])
        };
        if self.made.iter().all(stands) { Ok(()) } else { Err(Refusal::FilesUnsettled) }
    }

    /// Each file of `writes`, which are those of the last plan, with its page's path.
    fn named<'s>(&'s self, writes: &'s [Write]) -> impl Iterator<Item = (&'s PageRef, &'s Stage)> {
        let pages = writes.iter().filter(|write| matches!(write, Write::Original { .. })).map(Write::page);
        pages.zip(&self.made)
    }

    /// Say in the journal which files Python may be about to place.
    pub fn note(&self, writes: &[Write], journal: &mut Journal) -> Result<(), Refusal> {
        self.named(writes).try_for_each(|(page, stage)| journal.note(page, &stage.sha256, stage.witness[1]))
    }

    /// What Python is to place, in the form that `save_place._read` checks. The form also names a file of the vault as
    /// `from`, and as `over` the hash of the file that gives way. No save needs either yet, and Python refuses both.
    pub fn moves(&self, writes: &[Write]) -> Vec<Value> {
        let moves = self.named(writes).map(|(page, stage)| {
            json!({
                "from": {"staged": stage.part.file_name().and_then(OsStr::to_str)},
                "to": page.as_str(), "sha256": stage.sha256, "witness": stage.witness, "over": null,
            })
        });
        moves.collect()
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::edge::text::Body;

    const TEXT: &str = "Kelp was counted.\r\n\n";

    fn stage(name: &str) -> PathBuf {
        let stage = std::env::temp_dir().join(format!("evermatter-original-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&stage);
        stage
    }

    fn original(stage: &Path, page: &str, bytes: Bytes, size: u64) -> Plan {
        let sha256 = hex_digest(TEXT.as_bytes());
        let write = Write::Original { page: PageRef::new(page).unwrap(), stage: stage.to_owned(), bytes, sha256, size };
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

    /// Python places the part that has this name and this witness, and no other. The part goes with the save.
    #[test]
    fn a_move_names_the_synced_part_and_the_path_of_its_file() {
        let folder = stage("moves");
        let plan = original(&folder, "Evidence/Pier/Tide.txt", here(), TEXT.len() as u64);
        let token = token();
        let mut stages = Stages::new(&token);
        stages.fill(&plan).unwrap();
        let [moved] = &stages.moves(&plan.writes)[..] else { panic!("one file") };
        let part = folder.join(moved["from"]["staged"].as_str().unwrap());
        assert_eq!(fs::read(&part).unwrap(), TEXT.as_bytes());
        let found = fs::metadata(&part).unwrap();
        assert_eq!((found.mode() & 0o777, &moved["witness"][1]), (0o600, &json!(found.ino())));
        assert_eq!((&moved["to"], &moved["over"]), (&json!("Evidence/Pier/Tide.txt"), &Value::Null));
        drop(stages);
        assert_eq!(names(&folder), [""; 0]);
        fs::remove_dir_all(&folder).unwrap();
    }

    /// Someone may touch the file as soon as it has its name, and the commit comes a moment later.
    #[test]
    fn a_file_that_is_another_one_by_the_commit_does_not_stand() {
        let folder = stage("stand");
        let token = token();
        for case in ["placed", "edited", "removed", "replaced", "linked"] {
            let plan = original(&folder, "Tide.txt", here(), TEXT.len() as u64);
            let mut stages = Stages::new(&token);
            stages.fill(&plan).unwrap();
            let moved = stages.moves(&plan.writes);
            let [named, other] = ["Tide.txt", "other.txt"].map(|name| folder.join(name));
            fs::rename(folder.join(moved[0]["from"]["staged"].as_str().unwrap()), &named).unwrap();
            match case {
                "edited" => fs::write(&named, format!("{TEXT}?")).unwrap(),
                "removed" => fs::remove_file(&named).unwrap(),
                "replaced" => {
                    fs::write(&other, TEXT).unwrap();
                    fs::rename(&other, &named).unwrap();
                }
                "linked" => fs::hard_link(&named, &other).unwrap(),
                _ => {}
            }
            let expected = if case == "placed" { Ok(()) } else { Err(Refusal::FilesUnsettled) };
            assert_eq!(stages.stand(), expected, "{case}");
            drop(stages);
            fs::remove_dir_all(&folder).unwrap();
        }
    }

    /// The store would state a hash that the file does not have.
    #[test]
    fn a_staged_file_with_other_bytes_and_a_link_are_refused() {
        let [folder, kept] = [stage("staged"), stage("kept")];
        fs::create_dir(&kept).unwrap();
        let [staged, link] = ["staged.txt", "link.txt"].map(|name| kept.join(name));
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
            let plan = original(&folder, "Tide.txt", Bytes::Staged(path.clone()), size);
            assert_eq!(Stages::new(&token).fill(&plan).err(), refusal);
            assert_eq!(fs::read(&staged).unwrap(), held.as_bytes());
            assert_eq!(names(&folder), [""; 0]);
        }
        [folder, kept].iter().for_each(|folder| fs::remove_dir_all(folder).unwrap());
    }

    /// A plan that is made anew inside the turn mostly has the same file, which is synced already.
    #[test]
    fn a_plan_made_anew_keeps_the_file_that_is_staged() {
        let folder = stage("anew");
        let token = token();
        let size = TEXT.len() as u64;
        let mut stages = Stages::new(&token);
        let first = original(&folder, "Tide.txt", here(), size);
        stages.fill(&first).unwrap();
        let [before] = &stages.moves(&first.writes)[..] else { panic!("one file") };
        let anew = original(&folder, "Tide-2.txt", Bytes::Staged(folder.join("gone.txt")), size);
        stages.fill(&anew).unwrap();
        assert_eq!(names(&folder).len(), 2, "a part and its lock");
        let mut moved = before.clone();
        moved["to"] = json!("Tide-2.txt");
        assert_eq!(stages.moves(&anew.writes), [moved]);
        drop(stages);
        fs::remove_dir_all(&folder).unwrap();
    }
}
