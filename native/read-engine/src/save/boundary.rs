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

/// Make the folder of `path` where it is missing, with its name on the disk.
fn folder_of(path: &Path) -> io::Result<()> {
    let Some(folder) = path.parent().filter(|folder| !folder.is_dir()) else { return Ok(()) };
    folder_of(folder)?;
    match fs::create_dir(folder) {
        Err(error) if error.kind() != io::ErrorKind::AlreadyExists => Err(error),
        _ => folder.parent().map_or(Ok(()), |above| File::open(above)?.sync_all()),
    }
}

/// Lock `file` as `how` says, or give false at once where another holds it.
pub fn lock(file: &File, how: libc::c_int) -> bool {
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
    /// commit is reused. A save does it on both sides of its COMMIT: before it, so that a number that cannot be written
    /// ends the save, and what was prepared earlier is out also when this process dies with the COMMIT; after it, for
    /// what was prepared from the old rows meanwhile.
    pub fn advance(&self, generation: &Path) -> Result<(), Refusal> {
        let read = fs::read_to_string(generation).ok().and_then(|text| text.trim().parse::<u64>().ok());
        let next = generation.with_extension(format!("{}.next", std::process::id()));
        folder_of(generation)
            .and_then(|()| private(OpenOptions::new().write(true).truncate(true), &next))
            .and_then(|mut file| io::Write::write_all(&mut file, (read.unwrap_or(0) + 1).to_string().as_bytes()))
            .and_then(|()| fs::rename(&next, generation))
            .map_err(|_| {
                let _ = fs::remove_file(&next);
                Refusal::Generation
            })
    }
}

#[cfg(test)]
mod tests {
    use std::io::{BufRead, BufReader};
    use std::path::PathBuf;
    use std::process::{Command, Stdio};
    use std::sync::atomic::{AtomicU32, Ordering};
    use std::sync::mpsc;

    use super::*;

    /// More time than any step here takes, so only a fault uses it up.
    const ENOUGH: Duration = Duration::from_secs(20);

    struct Folder(PathBuf);

    impl Folder {
        fn new(name: &str) -> Folder {
            let folder = std::env::temp_dir().join(format!("evermatter-boundary-{name}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&folder);
            fs::create_dir_all(&folder).unwrap();
            Folder(folder)
        }
    }

    impl Drop for Folder {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn files(folder: &Path) -> Boundary {
        let [lock, waiters, holder, generation] =
            ["lock", "waiters", "holder.json", "generation.txt"].map(|name| folder.join(name));
        Boundary { lock, waiters, holder, generation }
    }

    fn soon() -> Instant {
        Instant::now() + ENOUGH
    }

    /// What another writer hears that asks until `until`, and when. One that never hears anything fails the test.
    fn asked(folder: &Path, until: Instant) -> (Option<Refusal>, Instant) {
        let (files, (says, hears)) = (files(folder), mpsc::channel());
        std::thread::spawn(move || says.send((take(&files, until).err(), Instant::now())));
        hears.recv_timeout(ENOUGH).expect("a writer waits past its deadline")
    }

    /// Two writers inside at once each write over what the other one saved. One that waits for ever answers nobody.
    #[test]
    fn a_second_writer_is_refused_at_its_deadline_and_gets_in_once_the_first_lets_go() {
        let folder = Folder::new("second");
        let files = files(&folder.0);
        let first = take(&files, soon()).unwrap();
        fs::write(&files.holder, "{}").unwrap();
        let until = Instant::now() + 10 * POLL;
        let (refused, at) = asked(&folder.0, until);
        assert_eq!(refused, Some(Refusal::BoundaryBusy));
        assert!(at >= until, "refused while the first could still let go in time");
        assert_eq!(asked(&folder.0, Instant::now()).0, Some(Refusal::BoundaryBusy));
        assert!(files.holder.exists(), "who was refused took away the record of the one that holds the boundary");
        drop(first);
        let second = take(&files, soon());
        assert!(second.is_ok() && !files.holder.exists(), "Python would name the first as the one that holds it now");
    }

    /// Every writer adds one to the same number, so a turn that two of them share is missing from it.
    #[test]
    fn writers_of_one_process_hold_the_boundary_one_at_a_time() {
        const WRITERS: u32 = 4;
        const TURNS: u32 = 50;
        let folder = Folder::new("threads");
        let (files, inside) = (files(&folder.0), AtomicU32::new(0));
        std::thread::scope(|scope| {
            for _ in 0..WRITERS {
                scope.spawn(|| {
                    for _ in 0..TURNS {
                        let held = take(&files, soon()).unwrap();
                        assert_eq!(inside.fetch_add(1, Ordering::SeqCst), 0, "two writers hold the boundary");
                        held.advance(&files.generation).unwrap();
                        inside.fetch_sub(1, Ordering::SeqCst);
                    }
                });
            }
        });
        assert_eq!(fs::read_to_string(&files.generation).unwrap(), (WRITERS * TURNS).to_string());
    }

    /// Python's writers are other processes. One that is killed frees the boundary and leaves its record.
    #[test]
    fn a_writer_of_another_process_keeps_the_boundary_until_it_dies() {
        const NAME: &str = "save::boundary::tests::a_writer_of_another_process_keeps_the_boundary_until_it_dies";
        const FOLDER: &str = "EVERMATTER_TEST_HOLDS_BOUNDARY_IN";
        const HOLDS: &str = "holds the boundary";
        if let Some(folder) = std::env::var_os(FOLDER) {
            let files = files(Path::new(&folder));
            let _held = take(&files, soon()).unwrap();
            fs::write(&files.holder, "{}").unwrap();
            println!("\n{HOLDS}");
            let _ = io::stdin().read_line(&mut String::new()); // it ends with the test too, should that one fail
            return;
        }
        let folder = Folder::new("process");
        let files = files(&folder.0);
        let mut other = Command::new(std::env::current_exe().unwrap())
            .args(["--exact", NAME, "--nocapture"])
            .env(FOLDER, &folder.0)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let mut said = BufReader::new(other.stdout.take().unwrap()).lines().map_while(Result::ok);
        assert!(said.any(|line| line == HOLDS), "the other process took no boundary");
        assert_eq!(asked(&folder.0, Instant::now()).0, Some(Refusal::BoundaryBusy));
        other.kill().unwrap();
        other.wait().unwrap();
        assert!(files.holder.exists());
        assert!(take(&files, soon()).is_ok() && !files.holder.exists());
    }

    /// Python uses again what it prepared as long as this number stands (`writer_lease.read_commit_generation`), and it
    /// reads a missing one as 0 (`_bump_commit_generation`: an unreadable one starts again too).
    #[test]
    fn each_commit_adds_one_to_the_generation() {
        let folder = Folder::new("generation");
        let files = files(&folder.0);
        let held = take(&files, soon()).unwrap();
        let after = || {
            held.advance(&files.generation).unwrap();
            fs::read_to_string(&files.generation).unwrap_or_else(|_| "no number".into())
        };
        assert_eq!([after(), after()], ["1", "2"]);
        for (before, next) in [("41", "42"), ("9\n", "10"), ("", "1"), ("torn", "1")] {
            fs::write(&files.generation, before).unwrap();
            assert_eq!(after(), next, "after {before:?}");
        }
        let left = fs::read_dir(&folder.0).unwrap().map(|entry| entry.unwrap().file_name()).filter(|name| name != "lock");
        assert_eq!(left.collect::<Vec<_>>(), ["generation.txt"]);
    }

    /// A new state folder has no folder for the number yet, and a number that stays 0 lets an old preparation pass.
    #[test]
    fn the_first_commit_makes_the_folder_of_its_number() {
        let folder = Folder::new("first");
        let files = files(&folder.0);
        let number = folder.0.join("state").join("commit-generations").join("vault.txt");
        let held = take(&files, soon()).unwrap();
        held.advance(&number).unwrap();
        assert_eq!(fs::read_to_string(&number).ok().as_deref(), Some("1"));
        assert_eq!(held.advance(&number.join("vault.txt")), Err(Refusal::Generation));
    }

    /// The journal is opened this way too, and it holds the text of people's notes.
    #[test]
    fn a_private_file_is_its_owners_alone_and_never_a_link() {
        use std::os::unix::fs::PermissionsExt;
        let folder = Folder::new("private");
        let open = |name: &str| private(OpenOptions::new().write(true), &folder.0.join(name));
        let mode = open("own").unwrap().metadata().unwrap().permissions().mode();
        assert_eq!(mode & 0o077, 0, "others can read it");
        std::os::unix::fs::symlink(folder.0.join("own"), folder.0.join("link")).unwrap();
        assert!(open("link").is_err());
    }

    /// Background work asks for this lock alone, and steps aside where it does not get it.
    #[test]
    fn a_writer_that_waits_shows_it_until_it_drops() {
        let folder = Folder::new("waiting");
        let path = files(&folder.0).waiters;
        let background = private(OpenOptions::new().read(true).write(true), &path).unwrap();
        let (first, second) = (Waiting::raise(&path), Waiting::raise(&path));
        assert!(!lock(&background, libc::LOCK_EX));
        drop(first);
        assert!(!lock(&background, libc::LOCK_EX), "the second still waits");
        drop(second);
        assert!(lock(&background, libc::LOCK_EX));
    }
}
