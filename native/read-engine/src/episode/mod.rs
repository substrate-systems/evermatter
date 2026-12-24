//! The reads of `episode_memory` for the vault's owner: `inspect`, `candidates` and `coverage` of one episode.
//!
//! The history of an episode is a file of the vault, not of its store. The engine holds the lock that every writer of the
//! vault takes, from before its window opens until the reply is made, so the history, the evidence of the runs and the
//! pages of the store are of one moment. Python is the oracle. Each shape that this port cannot decide as Python does
//! refuses, and so does each history that Python answers with an error, because Python words it.

mod coverage;
mod journal;
mod model;
mod shown;

use std::cell::RefCell;
use std::collections::BTreeSet;
use std::fs::{File, Metadata, OpenOptions};
use std::io::{self, Read};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;

use rusqlite::OptionalExtension;
use serde::Deserialize;

use self::journal::{Episode, Owner};
use self::model::{Fault, Rules};
use crate::held::Root;
use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::store::{Window, STORE_FILE};

/// `state.episode` of the frame (`read_engine_episode_state.episode_frame_state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    /// The audience of the caller, who sees the episodes of no other.
    audience: String,
    /// Whether the service runs the leaves of an episode.
    enabled: bool,
    /// The file whose lock every writer of the vault holds.
    lock: String,
    /// The folder of the episodes and of the runs, below the root of the vault.
    folder: String,
    journal_bytes: u64,
    transitions: usize,
    /// The most bytes of one file of a run.
    artifact_bytes: u64,
    rules: Rules,
    /// The outcomes of a receipt that record a commit.
    committed: Vec<String>,
    sink: coverage::Sink,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Action {
    Inspect,
    Candidates,
    Coverage,
}

/// A read the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    state: State,
    action: Action,
    key: String,
    /// Held until the reply is made.
    _writers: File,
}

/// The decisions that read no store: who asks, what it asks, the vault's configuration, and that no writer is at work.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &["mcp", "rest"])?;
    let (action, key) = arguments(request)?;
    let state = request.state.get("episode").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    if read::py_strip(&state.audience).is_empty() || state.audience.contains('\0') {
        return Err(Reason::NotOwner);
    }
    admit_vault(&read, &state)?;
    read::governance_inert(&read.vault)?;
    let writers = hold_writers(Path::new(&state.lock))?;
    Ok(Admitted { read, state, action, key, _writers: writers })
}

/// The action and the key of the episode. Python answers any other argument, and a key of another shape, with an error.
fn arguments(request: &Request) -> Result<(Action, String), Reason> {
    let args = request.args.as_object().ok_or(Reason::ArgsUnported)?;
    let given = |name: &str| args.get(name).and_then(|value| value.as_str());
    let action = match given("action") {
        Some("inspect") => Action::Inspect,
        Some("candidates") => Action::Candidates,
        Some("coverage") => Action::Coverage,
        _ => return Err(Reason::NotPorted),
    };
    let named = |name: &str| matches!(name, "action" | "episode");
    if args.iter().any(|(name, value)| !named(name) && !value.is_null()) {
        return Err(Reason::ArgsUnported);
    }
    let key = given("episode").filter(|key| key.strip_prefix("ep-").is_some_and(|hex| model::is_hex(hex, 32)));
    Ok((action, key.ok_or(Reason::ArgsUnported)?.to_owned()))
}

/// The vault answers from its store, in one of the two layouts, and the worker can hold its files.
fn admit_vault(read: &read::State, state: &State) -> Result<(), Reason> {
    let vault = &read.vault;
    let root = Path::new(&vault.root);
    let prefix = vault.managed_prefix.strip_suffix('/').unwrap_or(&vault.managed_prefix);
    let placed = match vault.layout.as_str() {
        "nested" => read::plain_segment(prefix),
        "root" => prefix.is_empty(),
        _ => false,
    };
    if !vault.store_mode {
        return Err(Reason::FileMode);
    }
    if !vault.held_fs {
        return Err(Reason::HeldFs);
    }
    let below = state.folder.strip_prefix(&vault.managed_prefix).is_some_and(|below| !below.starts_with('/'));
    if vault.custody || !root.is_absolute() || !placed || !below || Path::new(&vault.managed) != root.join(prefix) {
        return Err(Reason::VaultLayout);
    }
    Ok(())
}

/// Hold off every writer of the vault, as `EpisodeStore._guard` does. Python waits for one that is at work, and this
/// never waits.
fn hold_writers(lock: &Path) -> Result<File, Reason> {
    let lock = OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW).open(lock).map_err(|_| Reason::StoreClosed)?;
    // SAFETY: flock on a descriptor that `lock` owns.
    if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_SH | libc::LOCK_NB) } != 0 {
        return Err(Reason::StoreClosed);
    }
    Ok(lock)
}

fn refused(fault: Fault) -> Reason {
    match fault {
        Fault::Invalid | Fault::Unported => Reason::PageUnported,
        Fault::Stopped => Reason::Deadline,
    }
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    let (state, rules) = (&admitted.state, &admitted.state.rules);
    let files = Files::open(&admitted.read)?;
    let (path, identity) = journal::file(&state.audience, &admitted.key).map_err(refused)?;
    let text = files.text(&format!("{}/episodes/{path}", state.folder), state.journal_bytes)?;
    let owner = Owner { audience: &state.audience, identity: &identity, transitions: state.transitions };
    let episode = journal::replay(&text, &owner, rules, &|| !control.late())
        .map_err(|fault| control.refusal(refused(fault)))?;

    read::custody_known(window, &admitted.read, &control)?;
    let revision = window.commit_seq;
    let conn = window.read(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state: &admitted.read };
    let pages = Pages { reader, prefixes: &rules.ref_prefixes, decided: RefCell::default() };
    let reply = match admitted.action {
        Action::Inspect => {
            let latest = pages.latest(episode.state.latest().reference.as_deref())?;
            shown::inspect(&admitted.key, &episode.state, latest, pages.materials(&episode)?)
        }
        Action::Candidates => J::obj(admitted.projection(&pages, &episode)?),
        Action::Coverage => coverage::reply(admitted, &pages, &files, &episode)?,
    };
    let records = pages.records()?;
    // A policy, a rule of access or a history that landed while the call ran would decide it anew.
    read::governance_inert(&admitted.read.vault)?;
    files.unchanged()?;
    control.stop_reason().map_or(Ok(()), Err)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        // None of the three writes a log.
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    })
}

impl Admitted {
    fn projection(&self, pages: &Pages, episode: &Episode) -> Result<Vec<(&'static str, J)>, Reason> {
        let materials = pages.materials(episode)?;
        shown::projection(&self.key, episode, materials, self.state.enabled, &self.state.rules).map_err(refused)
    }
}

/// The files of the vault that decide the reply. Each is opened from the root of the vault, and looked at again before the
/// reply leaves.
struct Files {
    root: Root,
    read: RefCell<Vec<(String, Stamp)>>,
}

#[derive(PartialEq, Eq)]
struct Stamp([i64; 7]);

impl Stamp {
    fn of(meta: &Metadata) -> Stamp {
        let ids = [meta.dev() as i64, meta.ino() as i64, meta.size() as i64];
        Stamp([ids[0], ids[1], ids[2], meta.mtime(), meta.mtime_nsec(), meta.ctime(), meta.ctime_nsec()])
    }
}

/// A file that is not there, or one behind a link or a mount.
fn unopened(error: io::Error) -> Reason {
    if error.kind() == io::ErrorKind::NotFound { Reason::EntryMissing } else { Reason::VaultLayout }
}

impl Files {
    fn open(read: &read::State) -> Result<Files, Reason> {
        let root = Root::open(Path::new(&read.vault.root)).map_err(|_| Reason::VaultLayout)?;
        Ok(Files { root, read: RefCell::default() })
    }

    /// The text of a plain file of at most `most` bytes that has no second name.
    fn text(&self, path: &str, most: u64) -> Result<String, Reason> {
        let file = self.root.file(path, libc::O_NONBLOCK).map_err(unopened)?;
        let meta = file.metadata().map_err(|_| Reason::VaultLayout)?;
        if !meta.is_file() || meta.nlink() != 1 {
            return Err(Reason::VaultLayout);
        }
        self.read.borrow_mut().push((path.to_owned(), Stamp::of(&meta)));
        let mut bytes = Vec::new();
        file.take(most + 1).read_to_end(&mut bytes).map_err(|_| Reason::VaultLayout)?;
        if bytes.len() as u64 > most {
            return Err(Reason::PageUnported);
        }
        String::from_utf8(bytes).map_err(|_| Reason::PageUnported)
    }

    /// Each file that was read is still the one at its path, with the same bytes.
    fn unchanged(&self) -> Result<(), Reason> {
        for (path, stamp) in self.read.borrow().iter() {
            let now = self.root.look(path).map_err(unopened)?;
            if Stamp::of(&now) != *stamp || now.nlink() != 1 {
                return Err(Reason::StoreClosed);
            }
        }
        Ok(())
    }
}

/// The pages that the reply rests on. Each one is noted where it is looked up, so that the door asks for its release.
struct Pages<'a> {
    reader: Reader<'a>,
    prefixes: &'a [String],
    decided: RefCell<BTreeSet<String>>,
}

impl Pages<'_> {
    /// The one page that holds this id. Python also says that a page is not there to see, but no record tells the door of
    /// a page that is gone, so such a call goes back.
    fn owner(&self, id: &str) -> Result<String, Reason> {
        self.reader.parser_current()?;
        self.reader.backlog_readable()?;
        let mut owners = self.reader.owners(id)?.0;
        match (owners.pop_first(), owners.is_empty()) {
            (Some(path), true) if read::served_path(&path, self.reader.state) => {
                read::no_symlinks(self.reader.state, &path)?;
                self.decided.borrow_mut().insert(path.clone());
                Ok(path)
            }
            _ => Err(Reason::NameUnresolved),
        }
    }

    /// The reference of the last input, when `egress.visible_memory_refs` would name it. A reference with a unit or a
    /// version, and a path from an older time, name no page there.
    fn latest<'r>(&self, reference: Option<&'r str>) -> Result<Option<&'r str>, Reason> {
        let Some(reference) = reference else { return Ok(None) };
        if let Some(id) = model::page_of(reference, self.prefixes) {
            return self.owner(id).map(|_| Some(reference));
        }
        let start = |prefix: &String| {
            let bare = read::py_strip(reference);
            bare.get(..prefix.len()).is_some_and(|head| head.eq_ignore_ascii_case(prefix))
        };
        // Another spelling of a reference, which Python may still read as one.
        if self.prefixes.iter().any(start) && !reference.contains('#') {
            return Err(Reason::NameUnresolved);
        }
        Ok(None)
    }

    /// `episode_materials.handles`, or None for an episode that never brought materials.
    fn materials(&self, episode: &Episode) -> Result<Option<J>, Reason> {
        let Some((revision, envelope)) = episode.state.materials() else { return Ok(None) };
        let mut handles = Vec::new();
        for item in model::items(envelope.get("items")).map_err(refused)? {
            for part in ["original", "reading"] {
                let Some(J::Str(reference)) = item.get(part).and_then(|part| part.get("reference")) else { continue };
                let parent = reference.split('#').next().unwrap_or_default();
                self.owner(model::page_of(parent, self.prefixes).ok_or(Reason::NameUnresolved)?)?;
            }
            handles.push(J::obj([
                ("input_revision", J::Int(revision)),
                ("material_key", item.get("key").cloned().unwrap_or(J::Null)),
                ("recovery_current", J::str("unchecked")),
            ]));
        }
        Ok(Some(J::Arr(handles)))
    }

    /// The bytes of a page of the store, its hash and its revision.
    fn page(&self, path: &str) -> Result<(Vec<u8>, String, i64), Reason> {
        self.reader
            .conn
            .prepare_cached("SELECT body, sha256, revision FROM store_pages WHERE path = ?")
            .and_then(|mut statement| {
                statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?))).optional()
            })
            .map_err(self.reader.fail(Reason::StoreError))?
            .ok_or(Reason::NameUnresolved)
    }

    fn records(&self) -> Result<Vec<Record>, Reason> {
        let decided = self.decided.borrow();
        let record = |path: &String| {
            let revision = self.page(path)?.2;
            Ok(Record { unit: path.clone(), path: path.clone(), revision, fragment: String::new(), whole: false })
        };
        decided.iter().map(record).collect()
    }
}
