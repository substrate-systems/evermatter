//! What the create of a collection leaves in the store (`writer._create_collection`), whoever declares the collection:
//! the row that starts it (`create.rs`) or a whole manifest of the caller (`declared.rs`).
//!
//! A transaction `create` holds the collection, its manifest, its empty tables and the pages that wait for their turn.
//! The commit also leaves the intent that names the marker to come, and Python publishes the collection after it
//! (`save_follow_create.py`).

use std::ffi::{CStr, CString};
use std::fs::{File, OpenOptions};
use std::io::Read;
use std::os::fd::{AsRawFd, FromRawFd, IntoRawFd};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{json, Value};

use super::{chain, object, tables, timeline, verify, Profile, WARNINGS};
use crate::derive::pyjson::{dumps, COMPACT, COMPACT_SORTED, DEFAULT};
use crate::derive::unicode::{casefold, nfkc};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape, StoreClosed, StoreError};
use crate::records::{from_value, Kind, PENDING_CREATE};
use crate::save::Refusal;
use crate::sha256::hex_digest;

const SECOND: i64 = 1_000_000_000;
/// The most bytes that the marker is read with. A longer one is Python's.
const MAX_MARKER_BYTES: u64 = 4 * 1024 * 1024;

/// `state.create` of the frame (`save_state_create.py`). None where only Python can make the collection.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Facts {
    /// Whether the owner lets an agent start a collection unasked.
    pub is_silent: bool,
    /// When the activity log says that a collection of files was started so.
    pub made: Vec<String>,
    pub bounds: Bounds,
    pub names: Names,
    /// The path of a manifest, before and after the name of its folder.
    pub path: (String, String),
    /// The manifest and the page that shows it: before the id, up to the title, and up to the natural key.
    pub text: [String; 3],
    pub view: [String; 3],
    /// The field of a page that says which version of which store it shows.
    pub stamp: String,
    /// The type of the new collection, and every type that ships, as the store must hold it.
    #[serde(rename = "type")]
    pub of: Type,
    pub types: Vec<Shipped>,
    pub marker: Marker,
    /// The manifest and the rows' place of each collection that is kept in files.
    pub files: Vec<(String, String)>,
    /// The key of `store_meta` that says that the replica cannot be published.
    pub held: String,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Bounds {
    pub fields: usize,
    pub creates: i64,
    pub window_seconds: i64,
    pub entries: usize,
}

/// What `vault.sanitize_title_filename` goes by.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Names {
    pub reserved: String,
    pub devices: Vec<String>,
    pub max_length: usize,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Type {
    pub name: String,
    pub version: i64,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Shipped {
    pub name: String,
    pub version: i64,
    pub text_hash: String,
    pub declaration_hash: String,
}

/// The file that names the collections of the store, and what it will hold beside the new one.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Marker {
    pub path: String,
    pub text: String,
    pub target: Value,
    pub entry: Value,
}

/// The page that shows the manifest: its text before the stamp and after it.
pub struct Page {
    pub head: String,
    pub tail: String,
}

/// A collection as its create stores it.
pub struct Founding {
    pub facts: Facts,
    pub vault: PathBuf,
    pub profile: Profile,
    pub id: String,
    /// The folder of the collection, its manifest and the place of its rows.
    pub folder: String,
    pub manifest: String,
    pub source: String,
    /// The pages that show the rows, in Python's order (`summary.page_paths`).
    pub pages: Vec<String>,
    pub fields: Vec<(String, Kind)>,
    pub natural_key: Vec<String>,
    pub text: String,
    /// `item_schema` as the store keeps it.
    pub schema: String,
    /// What the manifest gives every row (`governance.manifest_metadata`).
    pub governance: String,
    pub page: Page,
    /// The paths of the fields whose values the store finds rows by, each with the collection that it names, or no text.
    pub references: Vec<(String, String)>,
    /// The link fields that pass a sensitivity class on, each with its relation, by name.
    pub heirs: Vec<(String, String)>,
    pub is_dated: bool,
    pub why: String,
    pub is_scaffolded: bool,
    pub is_automatic: bool,
    /// What the answer warns of, kept with the receipt.
    pub warnings: Vec<String>,
    /// The arguments of the call, as the request is known by them.
    pub arguments: J,
    pub request_id: String,
    pub actor: String,
    pub transition: String,
    pub basis: String,
    pub token: String,
}

/// The transaction of a create.
pub struct Founded {
    pub txn: i64,
    pub request_hash: String,
    pub receipt: J,
    /// The number and the hash that the store's chain ends with now.
    pub seq: i64,
    pub head: String,
}

impl Founding {
    /// Whether nothing in the store or in the vault stands against the collection (`writer._create_collection`,
    /// `admission._prepare_new`).
    pub fn is_free(&self, conn: &Connection) -> Result<(), Refusal> {
        let has = |query: &str, bound: &[&str]| -> Result<bool, Refusal> {
            Ok(conn.query_row(&format!("SELECT EXISTS({query})"), rusqlite::params_from_iter(bound), |row| row.get(0))?)
        };
        require(!has(PENDING_CREATE, &[])?, StoreClosed)?;
        require(!has("SELECT 1 FROM store_meta WHERE key=?", &[&self.facts.held])?, StoreClosed)?;
        // Python answers a call that was served before.
        require(!has("SELECT 1 FROM txns WHERE request_id=?", &[&self.request_id])?, ArgsUnported)?;
        for shipped in &self.facts.types {
            let held = conn.query_row(
                "SELECT t.current_version,t.builtin,v.declaration_hash,v.declaration_json FROM collection_types t \
                 JOIN collection_type_versions v ON v.name=t.name AND v.version=t.current_version WHERE t.name=?",
                [&shipped.name],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
            );
            let held: Option<(i64, i64, String, String)> = held.optional()?;
            let is_shipped = held.is_some_and(|(version, builtin, text, declaration)| {
                version == shipped.version && builtin == 1 && text == shipped.text_hash
                    && hex_digest(declaration.as_bytes()) == shipped.declaration_hash
            });
            require(is_shipped, CollectionShape)?;
        }
        require(self.marker().as_deref() == Some(self.facts.marker.text.as_bytes()), StoreClosed)?;
        let store: String = conn.query_row("SELECT value FROM store_meta WHERE key='store_id'", [], |row| row.get(0))?;
        require(self.facts.marker.target.get("store_id").and_then(Value::as_str) == Some(&store), StoreClosed)?;
        self.is_apart(conn)?;
        self.is_absent()
    }

    fn marker(&self) -> Option<Vec<u8>> {
        let (folders, name) = self.facts.marker.path.rsplit_once('/')?;
        let folder = folders.split('/').try_fold(Folder::root(&self.vault)?, |at, part| at.enter(part))?;
        folder.read(name, MAX_MARKER_BYTES)
    }

    /// Whether no collection has its pages or its rows where the new one will have them.
    fn is_apart(&self, conn: &Connection) -> Result<(), Refusal> {
        let ours = folded(&self.folder);
        let within = |path: &str, folder: &str| path.strip_prefix(folder).is_some_and(|rest| rest.is_empty() || rest.starts_with('/'));
        let mut held = conn.prepare("SELECT manifest_path FROM collections UNION SELECT source_path FROM collections")?;
        let mut held = held.query_map([], |row| row.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
        let named = self.facts.marker.target.get("collections").and_then(Value::as_array).ok_or_else(|| back(StoreClosed))?;
        held.extend(named.iter().filter_map(|entry| entry.get("manifest_path")?.as_str().map(str::to_owned)));
        for path in &held {
            if within(&folded(path), &ours) {
                return Err(if within(path, &self.folder) { Refusal::PathHeld } else { Refusal::CaseTwin });
            }
        }
        let queued = "SELECT EXISTS(SELECT 1 FROM projection_state WHERE path>=?1||'/' AND path<?1||'0')";
        let is_queued: bool = conn.query_row(queued, [&self.folder], |row| row.get(0))?;
        let is_shared = self.facts.files.iter().any(|(manifest, source)| {
            let (manifest, source) = (folded(manifest), folded(source));
            within(&manifest, &ours) || within(&source, &ours) || within(&ours, &source)
        });
        if is_queued || is_shared { Err(Refusal::PathHeld) } else { Ok(()) }
    }

    /// Whether the folder of the collection is still to be made, and no other name on its path differs from it only by
    /// its spelling (`records._assert_portable_absent`).
    fn is_absent(&self) -> Result<(), Refusal> {
        let mut at = Folder::root(&self.vault).ok_or(Refusal::PathFailed)?;
        let mut parts = self.folder.split('/').peekable();
        while let Some(part) = parts.next() {
            let names = at.names(self.facts.bounds.entries).ok_or(Refusal::PathFailed)?;
            let wanted = folded(part);
            let is_there = names.iter().any(|name| name == part);
            match (is_there, names.iter().any(|name| name != part && folded(name) == wanted)) {
                (_, true) => return Err(Refusal::CaseTwin),
                (false, false) => return Ok(()),
                (true, false) if parts.peek().is_none() => return Err(Refusal::PathHeld),
                (true, false) => at = at.enter(part).ok_or(Refusal::PathFailed)?,
            }
        }
        Err(Refusal::PathHeld)
    }

    /// `automatic_collection.require_daily_room`.
    pub fn has_room(&self, conn: &Connection, at_ns: i64) -> Result<(), Refusal> {
        let since = timeline::written(at_ns - self.facts.bounds.window_seconds * SECOND);
        let made: i64 = conn.query_row(
            "SELECT COUNT(*) FROM collections c JOIN txns t ON t.txn_id=c.created_txn WHERE t.committed_at>=? \
             AND (CASE WHEN json_valid(t.receipt_json) THEN json_extract(t.receipt_json,'$.automatic')=1 END)",
            [&since],
            |row| row.get(0),
        )?;
        let logged = self.facts.made.iter().filter(|at| **at >= since).count() as i64;
        require(made + logged < self.facts.bounds.creates, ArgsUnported)
    }

    /// The transaction `create`.
    pub fn store(&self, tx: &Connection, at: &str) -> Result<Founded, Refusal> {
        let manifest_hash = hex_digest(self.text.as_bytes());
        let last: Option<(i64, String)> = tx
            .query_row("SELECT commit_seq,store_head_hash FROM txns ORDER BY commit_seq DESC LIMIT 1", [], |row| {
                Ok((row.get(0)?, row.get(1)?))
            })
            .optional()?;
        let (seq, head) = last.ok_or_else(|| back(StoreError))?;
        let meta = |key: &str| tx.query_row("SELECT value FROM store_meta WHERE key=?", [key], |row| row.get::<_, String>(0));
        require(meta("commit_seq")? == seq.to_string() && meta("store_head_hash")? == head, StoreError)?;
        let txn: i64 = tx.query_row("SELECT COALESCE(MAX(txn_id),0)+1 FROM txns", [], |row| row.get(0))?;
        let request_hash = chain::request("create", &self.manifest, self.arguments.clone());
        let event = J::obj([
            ("transition_id", J::str(&self.transition)),
            ("collection_id", J::str(&self.id)),
            ("operation", J::str("create")),
            ("generation_before", J::Int(0)),
            ("generation_after", J::Int(1)),
            ("manifest_version_before", J::Null),
            ("manifest_version_after", J::Int(1)),
            ("manifest_hash", J::str(&manifest_hash)),
            ("prev_event_hash", J::Null),
            ("committed_at", J::str(at)),
            ("why", J::str(&self.why)),
            ("request_hash", J::str(&request_hash)),
            ("effects", J::Null),
        ]);
        let event = hex_digest(format!("exomem-collection-event:v1\0{}", event.canonical()).as_bytes());
        let next = hex_digest(format!("exomem-store-head:v1\0{head}\0{}\0{event}", seq + 1).as_bytes());

        tx.execute(
            "INSERT INTO collections(collection_id,type_name,type_version,manifest_path,source_path,layout,manifest_version,\
             generation,audit_head,audit_reader_version,created_txn,updated_txn,verified_through_txn,query_plan_hash,\
             encoding,view_mode,derived,item_key_scheme) \
             VALUES(?1,?2,?3,?4,?5,'markdown-items',1,1,?6,1,?7,?7,NULL,?8,'typed-v2','summary',0,'hashed-v1')",
            params![
                self.id, self.facts.of.name, self.facts.of.version, self.manifest, self.source, event, txn,
                hex_digest(tables::plan().as_bytes()),
            ],
        )?;
        let kinds: Vec<(&str, Kind)> = self.fields.iter().map(|(name, kind)| (name.as_str(), *kind)).collect();
        let key = J::Arr(self.natural_key.iter().map(J::str).collect());
        tx.execute(
            "INSERT INTO collection_manifests(collection_id,manifest_version,manifest_text,manifest_hash,schema_json,\
             natural_key_json,txn_id,governance_json) VALUES(?,1,?,?,?,?,?,?)",
            params![self.id, self.text, manifest_hash, self.schema, key.canonical(), txn, self.governance],
        )?;
        self.index(tx)?;
        tables::create(tx, &self.id, &kinds, &self.basis)?;
        self.queue(tx)?;
        // Which links and which page name the rows, for the rules of who may see them (`sensitivity_lineage`).
        let has_rules = "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='sensitivity_owed')";
        if tx.query_row(has_rules, [], |row| row.get(0))? {
            let heir = |(name, relation): &(String, String)| J::Arr(vec![J::Arr(vec![J::str(name)]), J::str(relation)]);
            let heirs = J::Arr(self.heirs.iter().map(heir).collect());
            let links = dumps(&J::Arr(vec![heirs, J::str(&self.manifest)]), DEFAULT);
            tx.execute(
                "INSERT INTO store_meta(key,value) VALUES(?,?)",
                [format!("sensitivity_links:{}", self.id), format!("1:{}", hex_digest(links.as_bytes()))],
            )?;
        }
        let place = self.is_scaffolded.then_some(&self.source);
        let affected = std::iter::once(&self.manifest).chain(&self.pages).chain(place).map(J::str);
        let (kind, name) = match self.profile {
            Profile::Records => ("_record_receipt", "exomem.records-mutation"),
            Profile::Planning => ("_plan_receipt", "exomem.planning-mutation"),
        };
        let mut receipt = vec![
            (kind, J::str(name)),
            ("receipt_version", J::Int(1)),
            ("operation", J::str("create")),
            ("collection_id", J::str(&self.id)),
            (if self.profile == Profile::Planning { "plan_id" } else { "item_key" }, J::Null),
            ("before_item_hash", J::Null),
            ("after_item_hash", J::Null),
            ("before_container_hash", J::Null),
            ("after_container_hash", J::Str(chain::container(&self.id, 1, &event))),
            ("affected_paths", J::Arr(affected.collect())),
            ("payload_hash", J::Null),
            ("outcome", J::str("committed")),
            ("audit_correlation", J::str(&self.transition)),
        ];
        if self.is_automatic {
            receipt.push(("automatic", J::Bool(true)));
        }
        if !self.warnings.is_empty() {
            receipt.push((WARNINGS, J::Arr(self.warnings.iter().map(J::str).collect())));
        }
        let receipt = object(receipt);
        tx.execute(
            "INSERT INTO txns(txn_id,transition_id,collection_id,operation,generation_before,generation_after,\
             manifest_version_before,manifest_version_after,actor,why,request_id,request_hash,receipt_json,committed_at,\
             prev_event_hash,event_hash,commit_seq,store_head_hash,timeline_version,profile_operation,event_version) \
             VALUES(?,?,?,'create',0,1,NULL,1,?,?,?,?,?,?,NULL,?,?,?,NULL,?,1)",
            params![
                txn, self.transition, self.id, self.actor, self.why, self.request_id, request_hash, receipt.canonical(), at,
                event, seq + 1, next, (self.profile == Profile::Planning).then_some("plan_create"),
            ],
        )?;
        verify::manifest(tx, &self.id)?;
        Ok(Founded { txn, request_hash, receipt, seq: seq + 1, head: next })
    }

    /// The indexes over the rows, which begin empty (`reference_index.revise`, `date_index.revise`). An older store has
    /// no table of them.
    fn index(&self, tx: &Connection) -> Result<(), Refusal> {
        let has = |table: &str| {
            let query = "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name=?)";
            tx.query_row(query, [table], |row| row.get::<_, bool>(0))
        };
        if has("item_reference_state")? {
            for (path, target) in &self.references {
                tx.execute(
                    "INSERT INTO item_reference_state(collection_id,field_path,target_id,built_through,ready) VALUES(?,?,?,0,0)",
                    [&self.id, path, target],
                )?;
            }
        }
        if self.is_dated && has("item_date_state")? {
            tx.execute(
                "INSERT INTO item_date_state(collection_id,built_through,ready,cause) VALUES(?,0,1,'declaration')", [&self.id],
            )?;
        }
        Ok(())
    }

    /// Queue the page of the manifest as it will be rendered, and the page of the rows (`writer._pending`).
    fn queue(&self, tx: &Connection) -> Result<(), Refusal> {
        let sha256 = hex_digest(self.view(tx)?.as_bytes());
        let none = || J::Arr(Vec::new());
        let install = J::obj([
            ("token", J::str(&self.token)),
            ("source_pairs", none()),
            ("previous_published", J::Null),
            ("previous_pending", J::Null),
            ("preserved", none()),
            ("source_contexts", none()),
            ("render_context", J::obj([
                ("path", J::str(&self.manifest)),
                ("collection_id", J::str(&self.id)),
                ("kind", J::str("manifest")),
                ("row_id", J::Null),
                ("row_version", J::Int(1)),
                ("sha256", J::str(&sha256)),
                ("governance_json", J::str(&self.governance)),
            ])),
        ]);
        let queue = "INSERT INTO projection_state(path,collection_id,row_id,kind,pending_row_version,pending_sha256,state,\
                     install_json) VALUES(?,?,NULL,?,1,?,'pending',?)";
        tx.execute(queue, params![self.manifest, self.id, "manifest", sha256, dumps(&install, COMPACT)])?;
        for page in &self.pages {
            tx.execute(queue, params![page, self.id, "summary", None::<String>, None::<String>])?;
        }
        Ok(())
    }

    /// Queue the page that tells the history, for a collection without a row. The first row queues it too
    /// (`history.queue`).
    pub fn keep_history(&self, tx: &Connection) -> Result<(), Refusal> {
        tx.execute(
            "INSERT INTO projection_state(path,collection_id,row_id,kind,pending_row_version,pending_sha256,state,\
             install_json) VALUES(?,?,NULL,'history',0,NULL,'pending',NULL)",
            [format!("{}/_history.md", self.folder), self.id.clone()],
        )?;
        Ok(())
    }

    /// The page of the manifest with its stamp, in this store.
    fn view(&self, tx: &Connection) -> Result<String, Refusal> {
        let meta = |key: &str| tx.query_row("SELECT value FROM store_meta WHERE key=?", [key], |row| row.get::<_, String>(0));
        let (store, instance) = (meta("store_id")?, meta("instance_id")?);
        let written = |text: &str| super::create::scalar(text, 0).ok_or_else(|| back(ArgsUnported));
        let (stamp, hash) = (&self.facts.stamp, hex_digest(self.text.as_bytes()));
        let hash = hash.get(..12).ok_or_else(|| back(StoreError))?;
        let (store, instance, hash) = (written(&store)?, written(&instance)?, written(hash)?);
        let Page { head, tail } = &self.page;
        Ok(format!("{head}{stamp}:\n  s: {store}\n  i: {instance}\n  v: 1\n  h: {hash}\n{tail}"))
    }

    /// Leave the intent. No row can be added to a store that still has it.
    pub fn leave(&self, tx: &Connection, founded: &Founded) -> Result<(), Refusal> {
        let intent = "INSERT INTO store_meta(key,value) VALUES('pending_collection_create',?)";
        tx.execute(intent, [self.intent(founded)])?;
        Ok(())
    }

    /// `store_meta.pending_collection_create`: the create that Python finishes, with the marker that names it then
    /// (`admission._CreateAdmission.record`).
    fn intent(&self, founded: &Founded) -> String {
        let marker = &self.facts.marker;
        let mut entry = marker.entry.clone();
        for (name, value) in [("collection_id", &self.id), ("manifest_path", &self.manifest), ("source_path", &self.source)] {
            entry[name] = json!(value);
        }
        let mut target = marker.target.clone();
        if let Some(entries) = target.get_mut("collections").and_then(Value::as_array_mut) {
            entries.push(entry);
        }
        let target = from_value(&target).map_or_else(String::new, |target| dumps(&target, COMPACT_SORTED));
        let intent = J::obj([
            ("version", J::Int(1)),
            ("request_id", J::str(&self.request_id)),
            ("request_hash", J::str(&founded.request_hash)),
            ("collection_id", J::str(&self.id)),
            ("manifest_path", J::str(&self.manifest)),
            ("source_path", J::str(&self.source)),
            ("txn_id", J::Int(founded.txn)),
            ("expected_marker", J::str(&marker.text)),
            ("target_marker", J::Str(target)),
        ]);
        dumps(&intent, COMPACT_SORTED)
    }
}

pub fn folded(path: &str) -> String {
    casefold(&nfkc(path))
}

/// A folder of the vault that is held open. What lies in it is opened by its name in the open folder, so that nothing
/// that is put on the way meanwhile is followed: no link, and no folder of another device.
struct Folder {
    file: File,
    device: u64,
}

impl Folder {
    fn root(vault: &Path) -> Option<Folder> {
        let file = OpenOptions::new().read(true).custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW).open(vault).ok()?;
        let device = file.metadata().ok()?.dev();
        Some(Folder { file, device })
    }

    fn open(&self, name: &str, flags: i32) -> Option<File> {
        let name = CString::new(name).ok()?;
        // SAFETY: the folder is open and the name ends with a zero. The descriptor is new and gets one owner.
        let found = unsafe {
            let found = libc::openat(self.file.as_raw_fd(), name.as_ptr(), libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_CLOEXEC | flags);
            (found >= 0).then(|| File::from_raw_fd(found))
        }?;
        (found.metadata().ok()?.dev() == self.device).then_some(found)
    }

    fn enter(&self, name: &str) -> Option<Folder> {
        Some(Folder { file: self.open(name, libc::O_DIRECTORY)?, device: self.device })
    }

    /// The names in the folder, or none where it has more than `most` or one that is no text.
    fn names(&self, most: usize) -> Option<Vec<String>> {
        let own = self.open(".", libc::O_DIRECTORY)?.into_raw_fd();
        // SAFETY: the stream takes the descriptor over, which was opened for it, and is closed once below.
        let stream = unsafe { libc::fdopendir(own) };
        if stream.is_null() {
            // SAFETY: nothing took the descriptor over.
            drop(unsafe { File::from_raw_fd(own) });
            return None;
        }
        let (mut names, mut is_whole) = (Vec::new(), true);
        while is_whole {
            // SAFETY: the stream is open, and an entry is read before the next one is asked for.
            let name = unsafe {
                *errno() = 0;
                let entry = libc::readdir(stream);
                if entry.is_null() {
                    is_whole = *errno() == 0;
                    break;
                }
                CStr::from_ptr((*entry).d_name.as_ptr()).to_str().map(str::to_owned)
            };
            match name {
                Ok(name) if name == "." || name == ".." => {}
                Ok(name) if names.len() < most => names.push(name),
                _ => is_whole = false,
            }
        }
        // SAFETY: the stream was opened above and is used no more.
        unsafe { libc::closedir(stream) };
        is_whole.then_some(names)
    }

    /// The bytes of a plain file that has no second name.
    fn read(&self, name: &str, most: u64) -> Option<Vec<u8>> {
        let file = self.open(name, libc::O_NONBLOCK)?;
        file.metadata().ok().filter(|found| found.is_file() && found.nlink() == 1 && found.len() <= most)?;
        let mut bytes = Vec::new();
        file.take(most).read_to_end(&mut bytes).ok()?;
        Some(bytes)
    }
}

/// The place of the thread's last error.
fn errno() -> *mut i32 {
    #[cfg(target_os = "linux")]
    // SAFETY: the call has no conditions.
    return unsafe { libc::__errno_location() };
    #[cfg(not(target_os = "linux"))]
    // SAFETY: the call has no conditions.
    return unsafe { libc::__error() };
}

/// A proof's way in. `native/test_record_declared.py` records what Python stores for each call, as
/// `native/test_record_create.py` does.
#[cfg(test)]
mod proof {
    use super::*;
    use crate::derive::pyjson::UNICODE_COMPACT;
    use crate::save::plan::{Committed, Turn};
    use crate::save::{Decision, Request};

    fn saved(capture: &Path) -> Result<J, Refusal> {
        let call: Value = serde_json::from_slice(&std::fs::read(capture).expect("the file")).expect("the file is JSON");
        let mut store = Connection::open(capture.with_extension("sqlite"))?;
        store.execute_batch("PRAGMA foreign_keys = ON; PRAGMA recursive_triggers = ON;")?;
        let mut given = call["given"].clone();
        given["turn_ns"] = Value::Null;
        let is_plan = call["args"]["operation"] == "plans.create";
        let request: Request = serde_json::from_value(json!({
            "id": "s1", "token": "0188c4a0b0007abc8def012345678901",
            "command": if is_plan { "add_plan_item" } else { "change_records" }, "args": call["args"],
            "digests": {"due_state": null, "governance": "g", "access": null, "registry": null},
            "budget_ms": 60_000, "state": call["state"], "given": given,
            "principal": {"kind": "owner", "is_owner": true, "hash": "owner", "unrestricted": true},
            "store": {"root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {}},
        })).expect("the capture gives a request");
        let make = if is_plan { super::super::add_plan_item } else { super::super::change_records };
        let Decision::Commit(plan) = make(&request, &store)? else { panic!("no plan") };
        assert!(plan.writes.is_empty() && plan.derived.is_none() && plan.meta.is_empty() && !plan.collection_free);
        if let Some(change) = call["between"].as_str() {
            store.execute_batch(change).expect("the change of another writer");
        }
        if let Some(made) = call["folder_between"].as_str() {
            std::fs::create_dir_all(made).expect("the folder of another writer");
        }
        let turn = Turn { revision: 0, at_ns: call["given"]["at_ns"].as_i64().expect("a clock") };
        let tx = store.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let records = plan.records.expect("a collection")(&tx, &turn)?;
        tx.commit()?;
        let terminal = (plan.finish)(&Committed { revision: 0, records });
        Ok(J::obj([("terminal", terminal), ("intents", J::Arr(plan.intents))]))
    }

    #[test]
    #[ignore = "native/test_record_declared.py records the calls and runs it"]
    fn save_the_captures() {
        let folder = PathBuf::from(std::env::var_os("EVERMATTER_RECORD_CAPTURES").expect("the folder of captures"));
        let captures = std::fs::read_dir(folder).expect("the folder").map(|entry| entry.expect("an entry").path());
        for capture in captures.filter(|path| path.extension().is_some_and(|end| end == "json")) {
            eprintln!("{}", capture.display());
            let made = saved(&capture).unwrap_or_else(|refusal| J::obj([("refused", J::str(refusal.as_str()))]));
            std::fs::write(capture.with_extension("made"), dumps(&made, UNICODE_COMPACT)).expect("the answer is written");
        }
    }
}
