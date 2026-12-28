use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use super::super::{fresh, Listing};
use super::*;
use crate::loose::{self, Rule};

/// A folder of files that only one test uses.
struct Vault {
    above: PathBuf,
    root: PathBuf,
}

impl Vault {
    fn new(name: &str) -> Vault {
        let above = std::env::temp_dir().join(format!("evermatter-listing-{name}-{}", std::process::id()));
        let root = above.join("vault");
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(above.join("out")).unwrap();
        assert!(is_told(&File::open(&root).unwrap()), "this test needs a temporary folder on one of the file systems of `NATIVE`");
        Vault { above, root }
    }
}

impl Drop for Vault {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.above);
    }
}

/// Another process, which changes the files.
struct Shell {
    child: Child,
    said: BufReader<ChildStdout>,
}

impl Shell {
    fn new(folder: &Path) -> Shell {
        let mut child = Command::new("/bin/sh");
        let child = child.current_dir(folder).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null());
        let mut child = child.spawn().unwrap();
        let said = BufReader::new(child.stdout.take().unwrap());
        Shell { child, said }
    }

    /// Start some changes. One that cannot be made changes nothing, or a part.
    fn send(&mut self, changes: &str) {
        writeln!(self.child.stdin.as_mut().unwrap(), "{{ {changes}\n}} </dev/null >/dev/null\necho done").unwrap();
    }

    fn wait(&mut self) {
        let mut line = String::new();
        self.said.read_line(&mut line).unwrap();
        assert_eq!(line, "done\n", "the other process ended");
    }

    fn make(&mut self, changes: &str) {
        self.send(changes);
        self.wait();
    }
}

impl Drop for Shell {
    fn drop(&mut self) {
        drop(self.child.stdin.take());
        let _ = self.child.wait();
    }
}

const NAMES: [&str; 11] =
    ["quay", "a b", "tide.md", "\u{e4}bc.MD", ".kept", ".x.md", "Base", "Rows", ".git", "pier.png", "x.md"];

/// The same drawn numbers for the same seed.
struct Draw(u64);

impl Draw {
    fn below(&mut self, end: usize) -> usize {
        self.0 = self.0.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
        (self.0 >> 33) as usize % end
    }

    fn one<'a>(&mut self, from: &'a [String]) -> &'a str {
        &from[self.below(from.len())]
    }

    /// One change of the vault in the shell's folder, as a line for it.
    fn change(&mut self, folders: &[String], files: &[String]) -> String {
        let name = NAMES[self.below(NAMES.len())];
        // A place that may be free or taken, by a file or by a folder.
        let to = format!("'{}/{name}'", self.one(folders));
        let out = format!("'../out/{}'", NAMES[self.below(NAMES.len())]);
        let file = if files.is_empty() { "tide.md" } else { self.one(files) };
        let file = format!("'{file}'");
        // The first folder is the vault itself, which no change below moves or removes.
        let below = folders.get(1..).filter(|below| !below.is_empty()).unwrap_or(folders);
        let (folder, other) = (format!("'{}'", self.one(below)), format!("'{}'", self.one(below)));
        let is_full = folders.len() > 50 || files.len() > 200;
        let kind = if is_full { 0 } else { self.below(18) };
        match kind {
            0 => format!("rm -rf {folder}"),
            1..=3 => format!("true > {to}"),
            4 => format!("mv -fT {file} {to}"),
            5 => format!("rm -rf {out}; mv -T {file} {out}"),
            6 => format!("rm -rf {out}; mv -T {folder} {out}"),
            7 | 8 => format!("mv -T {out} {to}"),
            9 => format!("rm -f {file}"),
            10 | 11 => format!("mkdir -p {to}/deep/down && true > {to}/x.md && true > {to}/deep/down/y.md"),
            12 => format!("mv -T {folder} {to}"),
            13 => format!("ln -sT \"$PWD/../out\" {to} || ln -T {file} {to}"),
            14 => format!("rm -rf {folder} && mkdir {folder} && true > {folder}/z.md"),
            15 => format!(
                "rm -rf ../swap; mv -T {folder} ../swap && mv -T {other} {folder}; \
                 mv -T ../swap {other} || mv -T ../swap {folder}"
            ),
            16 => format!("rm -f {file} && mkdir {file} && true > {file}/z.md"),
            _ => format!("chmod 750 {folder}; rm -rf {other} && true > {other}"),
        }
    }
}

/// Every folder and every file of the vault, the vault first.
fn everything(root: &Path) -> (Vec<String>, Vec<String>) {
    let (mut folders, mut files, mut at) = (vec![".".to_owned()], Vec::new(), 0);
    while at < folders.len() {
        for entry in fs::read_dir(root.join(&folders[at])).unwrap() {
            let entry = entry.unwrap();
            let path = format!("{}/{}", folders[at], entry.file_name().to_str().unwrap());
            let to = if entry.file_type().unwrap().is_dir() { &mut folders } else { &mut files };
            to.push(path);
        }
        at += 1;
    }
    (folders, files)
}

fn later() -> Instant {
    Instant::now() + Duration::from_secs(600)
}

/// What a request finds, by a rule of a vault with a collection layer or by one that enters each folder: first from the
/// kept listing, then by a walk of the disk.
fn both(listing: &Listing, root: &Path, all: bool) -> [Result<Vec<String>, Reason>; 2] {
    let (layers, skipped) = (["Base/Rows".to_owned()], [".git".to_owned()]);
    let rule = match all {
        true => Rule { root, managed: "Nowhere", layers: &[], skipped: &[], append_only: &[] },
        false => Rule { root, managed: "Base", layers: &layers, skipped: &skipped, append_only: &[] },
    };
    let kept = listing.walk(root, later(), |read| loose::walk(&rule, later(), read));
    let read = fresh(root, later(), |read| loose::walk(&rule, later(), read));
    [kept, read].map(|found| {
        found.map(|mut found| {
            found.sort();
            found
        })
    })
}

#[track_caller]
fn assert_same(listing: &Listing, root: &Path, all: bool, after: &str) -> Vec<String> {
    let [kept, read] = both(listing, root, all);
    assert_eq!(kept, read, "the kept listing and then the walk, after: {after}");
    kept.unwrap()
}

/// How many folders are kept.
fn count(listing: &Listing) -> usize {
    let held = listing.lock();
    held.tree.as_ref().map_or(0, |tree| tree.folders.values().filter(|folder| folder.held.is_some()).count())
}

/// Fails when a request reads the vault's own folder again although nothing changed: it does not find the name that
/// only the kept listing holds.
#[track_caller]
fn assert_kept(listing: &Listing, root: &Path) {
    both(listing, root, true)[0].as_ref().unwrap();
    {
        let mut held = listing.lock();
        let watched = held.tree.as_mut().expect("a tree is kept").folders.get_mut("").unwrap();
        let folders = watched.held.as_ref().unwrap().folders.clone();
        let planted: Box<str> = "planted.md".into();
        watched.held = Some(Arc::new(Folder { folders, pages: Box::new([planted]) }));
    }
    let found = both(listing, root, true)[0].clone().unwrap();
    assert!(found.iter().any(|path| path == "planted.md"), "the request read an unchanged folder again");
    listing.lock().tree.as_mut().unwrap().doubt("");
}

/// Catches a change that a kept listing misses, whatever the change is, when another process made it and ended it
/// before the request.
#[test]
fn a_kept_listing_equals_a_walk_after_each_change_of_another_process() {
    let vault = Vault::new("drawn");
    let (mut shell, listing, mut draw) = (Shell::new(&vault.root), Listing::new(), Draw(20_261_224));
    assert_same(&listing, &vault.root, true, "nothing");
    for step in 0..5_000 {
        let (folders, files) = everything(&vault.root);
        let several = if draw.below(8) == 0 { 2 + draw.below(5) } else { 1 };
        let changes: Vec<_> = (0..several).map(|_| draw.change(&folders, &files)).collect();
        let changes = changes.join("; ");
        shell.make(&changes);
        assert_same(&listing, &vault.root, step % 4 != 0, &format!("step {step}: {changes}"));
        if step % 500 == 0 {
            assert_kept(&listing, &vault.root);
        }
    }
    assert_kept(&listing, &vault.root);
}

/// Catches a change that is lost between two folders that a request reads while others write.
#[test]
fn a_kept_listing_equals_a_walk_once_four_writers_are_quiet() {
    let vault = Vault::new("writers");
    let (listing, mut draw) = (Listing::new(), Draw(4));
    let mut shells: Vec<_> = (0..4).map(|_| Shell::new(&vault.root)).collect();
    for round in 0..60 {
        let (folders, files) = everything(&vault.root);
        let is_quiet = AtomicBool::new(false);
        std::thread::scope(|scope| {
            for reader in 0..2 {
                let (listing, root, is_quiet) = (&listing, &vault.root, &is_quiet);
                scope.spawn(move || {
                    while !is_quiet.load(Ordering::Relaxed) {
                        // Files move while it reads, so there is no one right answer yet.
                        let _ = both(listing, root, reader == 0);
                    }
                });
            }
            for shell in &mut shells {
                let changes: Vec<_> = (0..30).map(|_| draw.change(&folders, &files)).collect();
                shell.send(&changes.join("; "));
            }
            shells.iter_mut().for_each(Shell::wait);
            is_quiet.store(true, Ordering::Relaxed);
        });
        assert_same(&listing, &vault.root, true, &format!("round {round}"));
        assert_same(&listing, &vault.root, false, &format!("round {round}"));
    }
    assert_kept(&listing, &vault.root);
}

/// Catches a listing that goes on after the system dropped an event.
#[test]
fn a_lost_event_has_the_whole_vault_read_again() {
    let vault = Vault::new("lost");
    let (mut shell, listing) = (Shell::new(&vault.root), Listing::new());
    let limit = fs::read_to_string("/proc/sys/fs/inotify/max_queued_events").unwrap();
    let limit: usize = limit.trim().parse().unwrap();
    assert!(limit <= 1 << 18, "a queue of {limit} events is too long to fill here");
    shell.make("mkdir many late");
    assert_same(&listing, &vault.root, true, "two folders");
    shell.make(&format!("i=0; while [ $i -le {limit} ]; do true > many/$i; i=$((i+1)); done; true > late/x.md"));
    assert_eq!(assert_same(&listing, &vault.root, true, "more events than the queue holds"), ["late/x.md"]);
    shell.make("mv late/x.md late/y.md");
    assert_eq!(assert_same(&listing, &vault.root, true, "a change after the lost one"), ["late/y.md"]);
    assert_kept(&listing, &vault.root);
}

/// Catches a request that fails, or answers from a part of the vault, where the system gives no more watches.
#[test]
fn a_refused_watch_leaves_the_walk() {
    let vault = Vault::new("refused");
    let mut shell = Shell::new(&vault.root);
    shell.make("mkdir -p a/b c/d && true > a/b/x.md && true > c/d/y.md");
    let listing = Listing { most: Some(3), ..Listing::new() };
    assert_eq!(listing.state(), "none");
    assert_eq!(assert_same(&listing, &vault.root, true, "five folders and three watches"), ["a/b/x.md", "c/d/y.md"]);
    let is_off = |held: &super::super::Held| held.tree.is_none() && held.refused.is_some();
    assert!(is_off(&listing.lock()));
    assert_eq!((listing.state(), listing.is_kept()), ("walks", false));
    shell.make("mv a/b/x.md c/d/z.md");
    assert_eq!(assert_same(&listing, &vault.root, true, "the refusal"), ["c/d/y.md", "c/d/z.md"]);
}

/// Catches a walk that begins again at each request that runs out of time, and a folder that is kept in part.
#[test]
fn a_listing_goes_on_where_the_time_ran_out() {
    let vault = Vault::new("late");
    let mut shell = Shell::new(&vault.root);
    shell.make("for i in 0 1 2 3 4 5 6 7 8 9; do mkdir $i && true > $i/x.md; done");
    let listing = Listing::new();
    let rule = Rule { root: &vault.root, managed: "Nowhere", layers: &[], skipped: &[], append_only: &[] };
    let stopped = listing.walk(&vault.root, later(), |read| {
        let mut left = 5;
        loose::walk(&rule, later(), &mut |folder: &str| {
            left -= 1;
            if left < 0 { Err(Reason::Deadline) } else { read(folder) }
        })
    });
    assert_eq!((stopped, count(&listing), listing.state()), (Err(Reason::Deadline), 5, "unfinished"));
    // The request ends within a folder.
    let late = {
        let mut held = listing.lock();
        let tree = held.tree.as_mut().unwrap();
        let unread = (0..10).map(|at| at.to_string()).find(|name| !tree.folders.contains_key(name.as_str())).unwrap();
        tree.folder(&Root::open(&vault.root).unwrap(), &unread, Instant::now()).err()
    };
    assert_eq!((late, count(&listing)), (Some(Reason::Deadline), 5));
    shell.make("mv 9 10 && rm 0/x.md");
    assert_eq!(assert_same(&listing, &vault.root, true, "a walk that stopped").len(), 9);
    assert_eq!((count(&listing), listing.state(), listing.is_kept()), (11, "kept", true));
}

/// Catches a second request that reads the vault while the first one does, or that waits past its own deadline.
#[test]
fn a_second_request_waits_for_the_first_while_it_has_time() {
    let vault = Vault::new("second");
    let listing = Listing::new();
    let ask = |deadline| listing.walk(&vault.root, deadline, |read| read("").map(|_| ()));
    let second = listing.walk(&vault.root, later(), |read| {
        read("")?;
        std::thread::scope(|scope| Ok(scope.spawn(|| ask(Instant::now() + Duration::from_millis(50))).join().unwrap()))
    });
    assert_eq!(second, Ok(Err(Reason::Deadline)));
    assert_eq!(ask(later()), Ok(()));
}

/// Catches a listing that outlives its root, and one that hides a name which ends each walk.
#[test]
fn a_new_root_and_a_name_that_is_no_text_are_seen() {
    let vault = Vault::new("root");
    let (mut shell, listing) = (Shell::new(&vault.above), Listing::new());
    shell.make("mkdir vault/a out/a && true > vault/a/x.md && true > out/a/y.md");
    assert_eq!(assert_same(&listing, &vault.root, true, "a file"), ["a/x.md"]);
    shell.make("mv -T vault old && mv -T out vault");
    assert_eq!(assert_same(&listing, &vault.root, true, "another root"), ["a/y.md"]);
    shell.make("mv -T vault out && ln -s old vault");
    assert_eq!(assert_same(&listing, &vault.root, true, "a root that is a link"), ["a/x.md"]);
    shell.make("true > \"vault/a/$(printf 'z\\377')\"");
    assert_eq!(both(&listing, &vault.root, true), [Err(Reason::NameUnresolved), Err(Reason::NameUnresolved)]);
    assert_eq!(listing.state(), "unfinished");
    shell.make("rm vault/a/z*");
    assert_eq!(assert_same(&listing, &vault.root, true, "the name went"), ["a/x.md"]);
    assert_eq!(listing.state(), "kept");
    shell.make("mv -T old older");
    assert_eq!(both(&listing, &vault.root, true), [Err(Reason::NameUnresolved), Err(Reason::NameUnresolved)]);
    shell.make("mv -T older old && mv old/a/x.md old/w.md");
    assert_eq!(assert_same(&listing, &vault.root, true, "the root came back"), ["w.md"]);
    assert_kept(&listing, &vault.root);
}

/// Catches a listing that is kept where a change can come without an event. `/proc` is a mount on each Linux system, so
/// this needs no right to make one. It names no folder of `/proc` but `sys`: a process that ends while `/proc` itself is
/// read ends the walk.
#[test]
fn nothing_is_kept_on_another_file_system_or_above_a_mount() {
    for (root, folder) in [("/proc/sys", ""), ("/", "proc/sys")] {
        let listing = Listing::new();
        let found = listing.walk(Path::new(root), later(), |read| {
            read("")?;
            read(folder).map(|names| names.folders.iter().any(|name| **name == *"kernel"))
        });
        assert_eq!((found, listing.state()), (Ok(true), "walks"), "{root}");
    }
}

/// Catches a listing that is given up for a long time because a folder left the vault while it was opened. The kernel has
/// the same error for that as for a mount.
#[test]
fn a_folder_that_leaves_the_vault_while_it_is_opened_ends_the_walk_alone() {
    let vault = Vault::new("leaves");
    fs::create_dir_all(vault.root.join("a/deep/down")).unwrap();
    let (held, inside, outside) = (Root::open(&vault.root).unwrap(), vault.root.join("a"), vault.above.join("out/a"));
    let mut tree = Tree::open(&held, None).unwrap();
    let is_over = AtomicBool::new(false);
    let refused = std::thread::scope(|scope| {
        scope.spawn(|| {
            while !is_over.load(Ordering::Relaxed) {
                fs::rename(&inside, &outside).and_then(|()| fs::rename(&outside, &inside)).unwrap();
            }
        });
        let until = Instant::now() + Duration::from_secs(120);
        let error = std::iter::repeat_with(|| held.file("a/deep/down", libc::O_DIRECTORY).err())
            .take_while(|_| Instant::now() < until)
            .find_map(|error| error.filter(|error| error.raw_os_error() == Some(libc::EXDEV)));
        is_over.store(true, Ordering::Relaxed);
        error.map(|error| (tree.fail(&held, &error), tree.is_refused()))
    });
    let refused = refused.expect("the kernel gave errno 18 for no folder on its way out: nothing is shown");
    assert_eq!(refused, (Reason::NameUnresolved, false), "errno 18 without a mount");

    // The same error on the way of a request: the walk ends, and the next one has the tree.
    let listing = Listing::new();
    let left = listing.walk(&vault.root, later(), |read| read("").and_then(|_| read("../out")).map(|_| ()));
    assert_eq!((left, listing.state()), (Err(Reason::NameUnresolved), "unfinished"));
    assert_kept(&listing, &vault.root);
}

/// Catches a listing that is given up for ten minutes because somebody closed a folder between its opening and its watch.
#[test]
fn a_folder_that_is_closed_before_its_watch_ends_the_walk_alone() {
    let vault = Vault::new("closed");
    let mut shell = Shell::new(&vault.root);
    shell.make("mkdir a && true > a/x.md");
    let held = Root::open(&vault.root).unwrap();
    let mut tree = Tree::open(&held, None).unwrap();
    let open = held.file("a", libc::O_DIRECTORY).unwrap();
    shell.make("chmod 0 a");
    assert_eq!(tree.watch("a", &open), Err(Reason::NameUnresolved), "this test needs a user whom a folder's rights bind");
    assert!(!tree.is_refused());

    // The next request that can read the folder keeps it.
    shell.make("chmod 700 a");
    assert_eq!((tree.folder(&held, "a", later()).err(), tree.is_refused()), (None, false));
}

/// Catches a mount below the root that is overlooked, also while a folder above the root has another name, and one
/// elsewhere that costs a walk.
#[test]
fn only_a_mount_below_the_root_counts() {
    let table = b"21 1 8:1 / / rw - ext4 /dev/a rw\n\
        22 21 0:5 / /srv/tide\\040log/Pictures rw shared:1 - fuse.x x rw\n\
        23 21 0:6 / /srv/quay rw - tmpfs tmpfs rw\n\
        24 23 0:7 / /srv/quay/pier/inner rw - tmpfs tmpfs rw\n";
    for (root, number, is_above) in [
        ("/", 21, true),
        ("/srv", 21, true),
        ("/srv/tide log", 21, true),
        ("/renamed/tide log", 21, true),
        ("/srv/tide log/Pictures", 22, false),
        ("/srv/tide", 21, false),
        ("/srv/qua", 21, false),
        ("/srv/quay", 23, true),
        ("/srv/quay/pier", 23, true),
        ("/srv/quay/inner", 23, false),
        // The folder that the mount 23 hides.
        ("/srv/quay/pier", 21, false),
    ] {
        assert_eq!(is_above_a_mount(Path::new(root), number, table), is_above, "{root} on {number}");
    }
}

/// Catches a listing of a vault whose mounts the table does not tell of.
#[test]
fn a_mount_is_named_by_its_own_number_alone() {
    let table = b"21 1 8:1 / / rw - ext4 /dev/a rw\n22 21 0:5 / /srv rw - tmpfs tmpfs rw\n";
    assert_eq!([1, 2, 21, 22, 8].map(|number| is_named(number, table)), [false, false, true, true, false]);
}

/// Catches a listing that holds a folder of the vault open between two requests: its drive could not be taken out.
#[test]
fn no_folder_of_the_vault_stays_open() {
    let vault = Vault::new("open");
    Shell::new(&vault.root).make("mkdir -p a/b && true > a/b/x.md");
    let listing = Listing::new();
    assert_kept(&listing, &vault.root);
    let open = fs::read_dir("/proc/self/fd").unwrap().filter_map(|entry| fs::read_link(entry.unwrap().path()).ok());
    let root = fs::canonicalize(&vault.root).unwrap();
    assert_eq!(open.filter(|path| path.starts_with(&root)).collect::<Vec<_>>(), Vec::<PathBuf>::new());
}
