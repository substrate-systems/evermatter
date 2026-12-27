//! The files beside the store that the worker writes and this engine only reads: the stored due entries
//! (`due_state.load`), the points that they cover (`due_state_queue`), and what the owner decided.
//!
//! An entry says that a finding stood on a page when the entry was made. Whether it still stands, the page says.

use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

use serde::de::IgnoredAny;
use serde::Deserialize;
use serde_json::{Map, Value};

use crate::held::Root;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::review::decisions::{Config, Ledger};

/// `vault_store.read.AUDIT_ROWS_PER_READ`: the most changes that are followed one by one.
const FOLLOWED: usize = 1024;

/// Where the stored entries are, and what the worker says of them.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    main: PathBuf,
    side: PathBuf,
    covered: PathBuf,
    /// `due_state.SCHEMA_VERSION`.
    version: i64,
    /// The category that the second file holds when the first one names it.
    side_family: String,
    most_bytes: u64,
    /// Whether the asking process keeps the entries in memory and writes them behind (`due_state_queue`).
    queued: bool,
    /// Whether what it keeps is what it wrote last.
    written: bool,
}

/// One stored entry.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Entry {
    pub reference: String,
    pub fingerprint: String,
    pub path: String,
    /// Whether the entry rests on a component that Python checks again when it serves it.
    pub component: bool,
}

/// The entries of each category, in the order of the pages' paths.
#[derive(Debug)]
pub struct Entries(pub BTreeMap<String, Vec<Entry>>);

#[derive(Deserialize)]
struct Main {
    version: i64,
    categories: BTreeMap<String, Pages>,
    side_files: Option<Vec<String>>,
}

#[derive(Deserialize)]
struct Side {
    version: i64,
    entries: Pages,
}

type Pages = BTreeMap<String, Bucket>;

#[derive(Deserialize)]
struct Bucket {
    open: Option<Vec<Row>>,
    pending: Option<Vec<Row>>,
}

#[derive(Deserialize)]
struct Row {
    #[serde(rename = "ref")]
    reference: Option<String>,
    fingerprint: Option<String>,
    path: Option<String>,
    component: Option<IgnoredAny>,
}

#[derive(Deserialize)]
struct Covered {
    lost: bool,
    store: Option<String>,
    audit: Option<i64>,
    txn: Option<i64>,
}

/// A file's device, inode, size and times, which tell it from another version.
pub type Mark = [i64; 7];

/// The bytes of a file that this service wrote: a plain file with one name, across no link and no mount. None where no
/// file is.
pub fn bytes(file: &Path, most: u64, refusal: Reason) -> Result<Option<(Vec<u8>, Mark)>, Reason> {
    let failed = |_: io::Error| refusal;
    let (Some(folder), Some(name)) = (file.parent(), file.file_name().and_then(|name| name.to_str())) else {
        return Err(Reason::BadFrame);
    };
    let held = match Root::open(folder).map_err(failed)?.file(name, libc::O_NONBLOCK) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        held => held.map_err(failed)?,
    };
    let meta = held.metadata().map_err(failed)?;
    if !meta.is_file() || meta.nlink() != 1 || meta.len() > most {
        return Err(refusal);
    }
    let mut bytes = Vec::new();
    held.take(most + 1).read_to_end(&mut bytes).map_err(failed)?;
    if bytes.len() as u64 != meta.len() {
        return Err(refusal);
    }
    let times = [meta.mtime(), meta.mtime_nsec(), meta.ctime(), meta.ctime_nsec()];
    let [mtime, fine, ctime, finer] = times;
    Ok(Some((bytes, [meta.dev() as i64, meta.ino() as i64, meta.len() as i64, mtime, fine, ctime, finer])))
}

/// The owner's decisions, with the mark of their file, by which `unchanged` tells a decision that came during the call.
pub fn ledger(config: &Config) -> Result<(Ledger<'_>, Option<Mark>), Reason> {
    match bytes(Path::new(&config.file), config.most_bytes, Reason::PageUnported)? {
        None => Ok((Ledger { config, held: Map::new() }, None)),
        Some((bytes, mark)) => Ok((Ledger::of(config, &bytes)?, Some(mark))),
    }
}

/// The owner decided nothing since `mark`.
pub fn unchanged(config: &Config, mark: Option<Mark>) -> Result<(), Reason> {
    let now = bytes(Path::new(&config.file), config.most_bytes, Reason::PageUnported)?.map(|(_, mark)| mark);
    if now == mark { Ok(()) } else { Err(Reason::PageUnported) }
}

impl Rules {
    /// `due_state.load`. Entries that are not there go back, and so do those that Python would not take, those that
    /// another writer replaced meanwhile, and those of a queue that do not cover this snapshot of the store.
    pub fn read(&self, reader: &Reader) -> Result<Entries, Reason> {
        const BEHIND: Reason = Reason::DueStateBehind;
        let file = |path: &Path| bytes(path, self.most_bytes, BEHIND);
        if self.queued && !self.written {
            return Err(BEHIND);
        }
        // The covered points are written after the entries, so points that are read first are never ahead of them.
        match file(&self.covered)? {
            None if self.queued => return Err(BEHIND),
            None => {}
            Some((bytes, _)) => serde_json::from_slice::<Covered>(&bytes).map_err(|_| BEHIND)?.reach(reader)?,
        }
        let (bytes, seen) = file(&self.main)?.ok_or(BEHIND)?;
        let main: Main = serde_json::from_slice(&bytes).map_err(|_| BEHIND)?;
        if main.version != self.version {
            return Err(BEHIND);
        }
        let mut categories = main.categories;
        if main.side_files.is_some_and(|named| named.contains(&self.side_family)) {
            let (bytes, _) = file(&self.side)?.ok_or(BEHIND)?;
            let side: Side = serde_json::from_slice(&bytes).map_err(|_| BEHIND)?;
            if side.version != self.version {
                return Err(BEHIND);
            }
            categories.insert(self.side_family.clone(), side.entries);
        }
        // Python writes the second file first, so the first one is the last to change.
        if file(&self.main)?.is_none_or(|(_, now)| now != seen) {
            return Err(BEHIND);
        }
        let entries = |(page, bucket): (String, Bucket)| {
            let rows = bucket.open.into_iter().chain(bucket.pending).flatten();
            let entry = move |row: Row| Entry {
                reference: row.reference.unwrap_or_default(),
                fingerprint: row.fingerprint.unwrap_or_default(),
                path: row.path.filter(|path| !path.is_empty()).unwrap_or_else(|| page.clone()),
                component: row.component.is_some(),
            };
            rows.map(entry).collect::<Vec<_>>()
        };
        Ok(Entries(categories.into_iter().map(|(name, pages)| (name, pages.into_iter().flat_map(entries).collect())).collect()))
    }
}

impl Covered {
    /// The entries hold every commit of this snapshot that can change them (`due_state_queue._start_check`).
    fn reach(&self, reader: &Reader) -> Result<(), Reason> {
        const BEHIND: Reason = Reason::DueStateBehind;
        let (conn, fail) = (reader.conn, reader.fail(Reason::StoreError));
        let (Some(held), Some(audit), Some(txn), false) = (&self.store, self.audit, self.txn, self.lost) else {
            return Err(BEHIND);
        };
        let (store, latest): (String, i64) = conn
            .prepare_cached(
                "SELECT (SELECT value FROM store_meta WHERE key = 'store_id') || ':' \
                 || (SELECT value FROM store_meta WHERE key = 'instance_id'), COALESCE(MAX(txn_id), 0) FROM txns",
            )
            .and_then(|mut statement| statement.query_row([], |row| Ok((row.get(0)?, row.get(1)?))))
            .map_err(&fail)?;
        if *held != store || txn < latest {
            return Err(BEHIND);
        }
        let mut statement = conn
            .prepare_cached("SELECT path, from_path FROM store_audit WHERE seq > ? ORDER BY seq LIMIT ?")
            .map_err(&fail)?;
        let changed = statement
            .query_map((audit, FOLLOWED as i64 + 1), |row| Ok([row.get(0)?, row.get(1)?]))
            .and_then(Iterator::collect::<Result<Vec<[Option<String>; 2]>, _>>)
            .map_err(&fail)?;
        let page = |path: &String| path.to_ascii_lowercase().ends_with(".md");
        let harmless = |paths: &[Option<String>; 2]| paths[0].is_some() && !paths.iter().flatten().any(page);
        if changed.len() <= FOLLOWED && changed.iter().all(harmless) { Ok(()) } else { Err(BEHIND) }
    }
}

/// `due_state._ref_id`.
pub fn ref_id(reference: &str) -> &str {
    reference.rsplit('/').next().unwrap_or_default()
}

/// The ids of these entries (`due_state.standing_ids`), and those among them that Python would check again.
pub fn standing(entries: &[Entry]) -> (BTreeSet<&str>, BTreeSet<&str>) {
    let ids = |component: bool| {
        entries.iter().filter(move |entry| entry.component == component).map(|entry| ref_id(&entry.reference)).collect()
    };
    let (plain, checked): (BTreeSet<&str>, BTreeSet<&str>) = (ids(false), ids(true));
    let checked = checked.difference(&plain).copied().collect();
    (plain, checked)
}

/// A field of a JSON row that holds text or nothing.
pub fn plain(value: Option<&Value>) -> Result<crate::json::J, Reason> {
    use crate::json::J;
    match value {
        None | Some(Value::Null) => Ok(J::Null),
        Some(Value::Bool(value)) => Ok(J::Bool(*value)),
        Some(Value::String(text)) => Ok(J::str(text)),
        Some(Value::Number(number)) => number.as_i64().map(J::Int).ok_or(Reason::PageUnported),
        // The order of the keys that Python would show is lost here.
        Some(_) => Err(Reason::PageUnported),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(reference: &str, component: bool) -> Entry {
        Entry { reference: reference.into(), fingerprint: String::new(), path: String::new(), component }
    }

    /// An id that one plain entry holds stands, whatever a second entry of it rests on.
    #[test]
    fn an_entry_that_python_checks_again_is_told_apart() {
        let entries = [entry("evermatter://review/b", true), entry("evermatter://review/a", false), entry("evermatter://review/a", true), entry("", false)];
        let (plain, checked) = standing(&entries);
        assert_eq!(plain.into_iter().collect::<Vec<_>>(), ["", "a"]);
        assert_eq!(checked.into_iter().collect::<Vec<_>>(), ["b"]);
    }

    #[test]
    fn a_file_of_the_service_is_read_through_no_link_and_with_one_name() {
        let folder = std::env::temp_dir().join(format!("evermatter-stored-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let path = |name: &str| folder.join(name);
        std::fs::write(path("one"), "tin").unwrap();
        std::os::unix::fs::symlink("one", path("link")).unwrap();
        let read = |name: &str| bytes(&path(name), 3, Reason::DueStateBehind).map(|held| held.map(|(bytes, _)| bytes));
        assert_eq!((read("one"), read("gone")), (Ok(Some(b"tin".to_vec())), Ok(None)));
        assert_eq!(read("link"), Err(Reason::DueStateBehind));
        std::fs::write(path("long"), "zinc").unwrap();
        assert_eq!(read("long"), Err(Reason::DueStateBehind));
        std::fs::hard_link(path("one"), path("two")).unwrap();
        assert_eq!((read("one"), read("two")), (Err(Reason::DueStateBehind), Err(Reason::DueStateBehind)));
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
