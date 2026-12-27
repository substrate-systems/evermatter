//! The private journal: each save's request and the bytes that it replaces, written before the save starts.
//!
//! One file per save, named by its token, with one JSON object on each line: the request first, then every page that
//! the save changes, as it was, and the path, the hash and the file number (inode) of every file that is no page, by
//! which Python takes back a file that it placed for no commit. A save that begins anew, or whose plan is made anew,
//! writes its request again, so what counts is the last request and what follows it. It lies outside the vault and is
//! kept for seven days at least (`prune`).

use std::collections::BTreeMap;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

use rusqlite::{params, Connection};
use serde_json::{json, Value};

use super::canonical::Stored;
use super::token::Token;
use super::{boundary, rows, Command, Refusal};
use crate::model::PageRef;

pub struct Journal {
    path: PathBuf,
    file: File,
    request: String,
    /// The revision of each page that the file holds.
    kept: BTreeMap<PageRef, i64>,
    /// How much an earlier attempt under the same token had written.
    start: u64,
}

fn failed(_: io::Error) -> Refusal {
    Refusal::Journal
}

impl Journal {
    /// Take the file of `token`, and write the request in it. The one attempt that has the file keeps it until its save
    /// stands or is refused. One that comes meanwhile, or after an outcome in `store`, writes nothing: its lines would
    /// stand behind those of the save that has the token.
    pub fn begin(folder: &Path, token: &Token, command: Command, args: &Value, store: &Connection) -> Result<Journal, Refusal> {
        let path = folder.join(format!("{}.jsonl", token.as_str()));
        let file = boundary::private(OpenOptions::new().append(true), &path).map_err(failed)?;
        let is_alone = boundary::lock(&file, libc::LOCK_EX);
        let found = file.metadata().map_err(failed)?;
        if !is_alone || found.nlink() == 0 {
            return Err(Refusal::TokenUsed);
        }
        let request = format!("{}\n", json!({"token": token.as_str(), "command": command, "args": args}));
        let journal = Journal { path, file, request, kept: BTreeMap::new(), start: found.len() };
        let has_outcome = "SELECT EXISTS(SELECT 1 FROM store_meta WHERE key = ?1)";
        match store.query_row(has_outcome, [format!("{}{}", rows::OUTCOME, token.as_str())], |row| row.get(0)) {
            Ok(false) => journal.begun(),
            said => {
                journal.discard();
                Err(said.map_or_else(Refusal::from, |_: bool| Refusal::TokenUsed))
            }
        }
    }

    /// The journal with its request in it. Where the disk has no room for that, no part of it stays: the audit takes a
    /// journal without an outcome for a save that may be lost.
    fn begun(mut self) -> Result<Journal, Refusal> {
        match self.anew() {
            Ok(()) => Ok(self),
            Err(refusal) => {
                self.discard();
                Err(refusal)
            }
        }
    }

    /// Begin for another plan, which may leave alone a page that is kept already.
    pub fn anew(&mut self) -> Result<(), Refusal> {
        self.kept.clear();
        self.file.write_all(self.request.as_bytes()).map_err(failed)
    }

    /// Keep `page` as the store holds it, unless this revision is kept already. Returns whether it wrote.
    pub fn keep(&mut self, page: &PageRef, stored: &Stored) -> Result<bool, Refusal> {
        if self.kept.get(page) == Some(&stored.revision) {
            return Ok(false);
        }
        // A line of JSON cannot carry a page that is not UTF-8.
        let body = std::str::from_utf8(&stored.body).map_err(|_| Refusal::Journal)?;
        let line = json!({"path": page.as_str(), "revision": stored.revision, "sha256": stored.sha256, "body": body});
        self.file.write_all(format!("{line}\n").as_bytes()).map_err(failed)?;
        self.kept.insert(page.clone(), stored.revision);
        Ok(true)
    }

    /// Say which file Python is about to place for the save, with the number that it keeps under its new name, so that
    /// it can be taken back when no commit follows (`save_settle`). The line has no `path`, which the line of a page has.
    pub fn note(&mut self, page: &PageRef, sha256: &str, inode: i64) -> Result<(), Refusal> {
        let line = json!({"original": page.as_str(), "sha256": sha256, "inode": inode});
        self.file.write_all(format!("{line}\n").as_bytes()).map_err(failed)
    }

    /// Put the lines on the disk, with the name of the journal and of its folder. Without the names, a power failure takes
    /// the older text of a page that the store keeps no version of, and the word that no save has a file in the vault.
    pub fn sync(&self) -> Result<(), Refusal> {
        self.file.sync_data().map_err(failed)?;
        self.path.ancestors().skip(1).take(2).try_for_each(|folder| File::open(folder)?.sync_all()).map_err(failed)
    }

    /// Drop the lines of a save that changed nothing.
    pub fn discard(self) {
        let _ = match self.start {
            0 => fs::remove_file(&self.path),
            start => self.file.set_len(start),
        };
    }
}

/// The saves whose journal stays however old the clock makes them, counted by the row numbers that `store_meta` has
/// given out since: a save takes two, a save of a page puts a third row back (`lineage::keep_naming`), and each
/// transaction of the records takes one more, Python's too, whose head hash is a new row (`schema._TRIGGERS_V1`).
const KEPT_ROWS: i64 = 6_000;

/// Remove the files of tokens that are past their time, but never one of the last saves in `store`: by the clock alone,
/// one jump ahead would take the files of all of them.
///
/// The outcome and the result of a save stay, whatever the clock says, because a token without them reads as a save that
/// never landed. Nothing ends an outcome, and the daily audit alone ends a result (`save_audit_expiry`).
pub fn prune(folder: &Path, store: &Connection, now_ms: u64) {
    let expired = Token::expired_below(now_ms);
    let is_below = |path: &Path, end: &str| {
        path.file_name().and_then(|name| name.to_str()).is_some_and(|name| name.ends_with(".jsonl") && name < end)
    };
    let mut old: Vec<PathBuf> = fs::read_dir(folder).into_iter().flatten().flatten().map(|entry| entry.path()).collect();
    old.retain(|path| is_below(path, &expired));
    if old.is_empty() {
        return;
    }
    // The row of a token that is set again keeps its number, so a higher one is a later token.
    let last = "SELECT MIN(key) FROM store_meta WHERE key >= ?1 AND key < ?1 || ?2 \
                AND rowid > (SELECT MAX(rowid) FROM store_meta) - ?3";
    let Ok(last) = store.query_row(last, params![rows::RESULT, expired, KEPT_ROWS], |row| row.get::<_, Option<String>>(0))
    else { return };
    let kept = last.as_deref().and_then(|key| key.strip_prefix(rows::RESULT)).unwrap_or(&expired);
    for path in old.iter().filter(|path| is_below(path, kept)) {
        let _ = fs::remove_file(path);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::save::canonical;

    /// A store without an outcome.
    fn empty() -> Connection {
        let store = Connection::open_in_memory().unwrap();
        store.execute_batch("CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT").unwrap();
        store
    }

    /// The audit takes each page after the last request for one that the save replaced.
    #[test]
    fn a_page_of_an_earlier_plan_is_not_counted_with_the_save() {
        let store = empty();
        let pages = "CREATE TABLE store_pages(path TEXT, revision INTEGER, sha256 TEXT, body BLOB, frontmatter_json TEXT);
                     INSERT INTO store_pages VALUES ('gone.md', 3, 'a', CAST('one' AS BLOB), NULL),
                                                    ('log.md', 4, 'b', CAST('two' AS BLOB), NULL);";
        store.execute_batch(pages).unwrap();
        let folder = std::env::temp_dir().join(format!("evermatter-journal-{}", std::process::id()));
        fs::create_dir_all(&folder).unwrap();
        let token = Token::try_from("0123456789ab7000800000000000abcd".to_owned()).unwrap();
        let request = json!({"title": "Fog at the pier"});
        let mut journal = Journal::begin(&folder, &token, Command::SaveEpisode, &request, &store).unwrap();
        let keep = |journal: &mut Journal, name: &str| {
            let page = PageRef::new(name).unwrap();
            let held = canonical::stored(&store, &page).unwrap().unwrap();
            journal.keep(&page, &held).unwrap()
        };
        assert!(keep(&mut journal, "gone.md") && keep(&mut journal, "log.md") && !keep(&mut journal, "log.md"));
        journal.anew().unwrap();
        assert!(keep(&mut journal, "log.md"));
        let written = fs::read_to_string(&journal.path).unwrap();
        fs::remove_dir_all(&folder).unwrap();
        let lines: Vec<Value> = written.lines().map(|line| serde_json::from_str(line).unwrap()).collect();
        let last = lines.iter().rposition(|line| line["command"] == "save_episode").unwrap();
        assert_eq!(lines[last]["args"]["title"], "Fog at the pier");
        assert_eq!(lines[last + 1..].iter().map(|line| &line["path"]).collect::<Vec<_>>(), ["log.md"]);
    }

    /// A token that comes twice is refused by its outcome, and the save that has it is the one whose old text stands here.
    #[test]
    fn a_second_attempt_under_a_token_drops_its_own_lines_and_no_others() {
        let folder = std::env::temp_dir().join(format!("evermatter-journal-twice-{}", std::process::id()));
        fs::create_dir_all(&folder).unwrap();
        let store = empty();
        let token = Token::try_from("0123456789ab7000800000000000abcd".to_owned()).unwrap();
        let begin = |title: &str| Journal::begin(&folder, &token, Command::SaveEpisode, &json!({"title": title}), &store);
        let read = || fs::read_to_string(folder.join(format!("{}.jsonl", token.as_str()))).ok();
        let first = begin("Fog at the pier").unwrap();
        let written = read();
        let beside = (begin("Rain at the pier").err(), read());
        drop(first); // its process ended with no outcome
        let second = begin("Rain at the pier").unwrap();
        let after_it = read();
        second.discard();
        let left = read();
        store.execute("INSERT INTO store_meta VALUES (?1, 'saved')", [format!("{}{}", rows::OUTCOME, token.as_str())]).unwrap();
        let late = (begin("Rain at the pier").err(), read());
        fs::remove_file(folder.join(format!("{}.jsonl", token.as_str()))).unwrap();
        let alone = (begin("Rain at the pier").err(), read());
        fs::remove_dir_all(&folder).unwrap();
        assert!(written.is_some() && after_it != written);
        assert_eq!((left, beside), (written.clone(), (Some(Refusal::TokenUsed), written.clone())));
        assert_eq!((late, alone), ((Some(Refusal::TokenUsed), written), (Some(Refusal::TokenUsed), None)));
    }

    /// Without its journal, one of the last saves cannot give back the text that it replaced.
    #[test]
    fn pruning_ends_right_before_the_last_saves_and_at_the_last_millisecond_that_is_kept() {
        let folder = std::env::temp_dir().join(format!("evermatter-journal-edge-{}", std::process::id()));
        let now = 1_800_000_000_000u64;
        let edge = now - crate::save::token::KEPT_MS;
        let made = |at: u64, end: &str| format!("{at:012x}7abc8def0123456789{end}");
        let left = |result: Option<&str>, tokens: [&str; 2]| {
            let store = empty();
            if let Some(token) = result {
                store.execute("INSERT INTO store_meta VALUES (?1, '{}')", [format!("{}{token}", rows::RESULT)]).unwrap();
            }
            let _ = fs::remove_dir_all(&folder);
            fs::create_dir_all(&folder).unwrap();
            let journals = tokens.map(|token| folder.join(format!("{token}.jsonl")));
            journals.iter().for_each(|journal| fs::write(journal, "").unwrap());
            prune(&folder, &store, now);
            let left = journals.map(|journal| journal.exists());
            fs::remove_dir_all(&folder).unwrap();
            left
        };
        // Both are past their time, and the second is one of the last saves in the store.
        let (before, oldest) = (made(edge - 9, "01"), made(edge - 9, "02"));
        assert_eq!(left(Some(&oldest), [&before, &oldest]), [false, true]);
        assert_eq!(left(None, [&made(edge - 1, "ff"), &made(edge, "00")]), [false, true]);
    }

    /// The folder is gone here, so the name of the journal cannot get to the disk any more, while its lines still can.
    #[cfg(target_os = "linux")]
    #[test]
    fn a_journal_is_on_the_disk_with_its_own_name() {
        let folder = std::env::temp_dir().join(format!("evermatter-journal-name-{}", std::process::id()));
        fs::create_dir_all(&folder).unwrap();
        let token = Token::try_from("0123456789ab7000800000000000abcd".to_owned()).unwrap();
        let request = json!({"title": "Fog at the pier"});
        let journal = Journal::begin(&folder, &token, Command::SaveEvidence, &request, &empty()).unwrap();
        journal.sync().unwrap();
        fs::remove_dir_all(&folder).unwrap();
        assert!(matches!(journal.sync(), Err(Refusal::Journal)));
    }

    /// A file that stays is read as a save that may be lost, for a save that never began.
    #[cfg(target_os = "linux")]
    #[test]
    fn a_full_disk_leaves_no_journal_of_the_save_that_it_stopped() {
        let path = std::env::temp_dir().join(format!("evermatter-journal-full-{}.jsonl", std::process::id()));
        let on_a_full_disk = |start| {
            fs::write(&path, "").unwrap();
            let file = OpenOptions::new().append(true).open("/dev/full").unwrap();
            let request = "{}\n".into();
            let journal = Journal { path: path.clone(), file, request, kept: BTreeMap::new(), start, noted: false };
            assert!(matches!(journal.begun(), Err(Refusal::Journal)));
            path.exists()
        };
        assert!(!on_a_full_disk(0));
        // The lines of an earlier attempt under the same token are not this one's to remove.
        assert!(on_a_full_disk(3));
        fs::remove_file(&path).unwrap();
    }
}
