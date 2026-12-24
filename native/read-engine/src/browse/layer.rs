//! The files of the store's own collections: which of them Python counts and lists.
//!
//! Python releases such a file to the owner only while its bytes are the store's current render of what the file
//! stands for (`governance.projection_decision` -> `_bytes_are_current_render`), and leaves any other file out without
//! a word. This module gives one of three answers for a path: it is no collection's file, it is one whose bytes are
//! proven to be the current render, or the call goes back to Python. It never says that a file does not count.
//!
//! # Why a row of `projection_state` does not prove it
//!
//! The row says which version was published and with which digest. Python does not stop there: it renders the file
//! again with the program that runs now and compares the bytes. The store keeps no version of the renderer. So after
//! an update that renders a row in another way, the old file still matches its row (`writer.reconcile_views` leaves
//! it alone, since its digest is the published one), and Python no longer counts it. No reading of the row can see
//! that. The proof here is therefore Python's own: render, and compare. A renderer that drifts from Python's costs a
//! refusal and never a wrong number, because the file on the disk was written by Python, and because the door runs no
//! engine but the one of its own release.
//!
//! The row must agree as well: `current`, nothing pending, and the file's digest the published one. A file below the
//! folder that waits for its publication hands the call back even before it is on the disk (`Layer::settled`), so the
//! moment after a save is a refusal and never a smaller number.
//!
//! # What is rendered
//!
//! * `manifest`: the stored text's header, written anew with the stamp of the store, and the body as it stands. Its
//!   inputs are the row in `collection_manifests` and the identity of the store.
//! * `item`: the values and the body of one row. A collection whose manifest declares a presentation is refused: its
//!   block shows labels that Python reads from other pages.
//! * `log`: the stored frame and every row in the log's order.
//! * `summary`: the overview page of the rows' count, and the page of each saved view that `records::saved` reads.
//! * `history`: the main page and the numbered pages of the collection's events (`browse::history`). The collection's
//!   whole chain of events is proved first, with every stored version that they name (`history.verify`). All pages of a
//!   collection come from one pass over its events, and the file is compared by its digest.
//!
//! # What is refused
//!
//! * A `history` page whose chain does not prove, or of an event or a row that `browse::history` does not read as Python
//!   does, and a file at the path of a page that the history does not have.
//! * `held`: the bytes of a correction that waits for its owner.
//! * A file with an earlier identity of the store, and an original from before the migration: Python counts both, by
//!   evidence of their own, and here the render differs.
//! * A value that the writer of headers below does not write for sure as Python does.

use std::cell::{OnceCell, RefCell};
use std::collections::{BTreeSet, HashMap};

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use crate::calendar;
use crate::cells::{Fault, Memo};
use crate::collection::proof;
use crate::fold;
use crate::json::{float_repr, J};
use crate::protocol::{Reason, Record};
use crate::read;
use crate::records::{saved, RECORD_ID};
use crate::rows::Stored;
use crate::sha256;
use crate::store::Control;
use crate::yaml::{self, Y};

use super::history::{History, Pages};

/// The refusal of a file that is not proven.
const UNPROVEN: Reason = Reason::CollectionShape;

/// The fragment of a file that the reply only counts. The door reads the fragment of each file of an overview as JSON, the
/// place of a file that the reply names.
const NO_PLACE: &str = "null";

/// A collection as the frame names it: whether the store may speak for it, and the paths that are its own
/// (`authority._owned_regions`), each with whether it holds a whole tree.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Entry {
    id: String,
    admitted: bool,
    regions: Vec<(String, bool)>,
}

/// `collections._portable_path_key`.
fn key(path: &str) -> Result<String, Reason> {
    let parts: Option<Vec<String>> = path.split('/').map(fold::label_key).collect();
    parts.map(|parts| parts.join("/")).ok_or(Reason::NameUnresolved)
}

/// What the store holds of one collection.
struct Collection {
    id: String,
    path: String,
    source: String,
    layout: String,
    view_mode: String,
    generation: i64,
    head: Option<String>,
    version: i64,
    hash: String,
    schema: String,
    frame: Option<String>,
    /// The rows are in the store, and the collection is one of records.
    ported: bool,
    item_type: Option<String>,
    encoding: String,
    header: Vec<(String, Y)>,
    body: String,
    stored: Option<Stored>,
}

/// The row of `projection_state` for a path.
struct Published {
    collection: Option<String>,
    row: Option<i64>,
    kind: String,
    digest: Option<String>,
    settled: bool,
}

pub struct Layer<'a> {
    conn: &'a Connection,
    control: &'a Control,
    entries: &'a [Entry],
    controls: &'a [String],
    store: &'a proof::Identity,
    regions: Vec<Vec<(String, bool)>>,
    identity: OnceCell<(String, String)>,
    read: RefCell<HashMap<usize, Option<std::rc::Rc<Collection>>>>,
    histories: RefCell<HashMap<usize, std::rc::Rc<Pages>>>,
    memo: Memo,
    records: RefCell<Vec<Record>>,
    told: RefCell<BTreeSet<usize>>,
}

impl<'a> Layer<'a> {
    pub fn new(
        conn: &'a Connection,
        control: &'a Control,
        entries: &'a [Entry],
        controls: &'a [String],
        store: &'a proof::Identity,
    ) -> Result<Layer<'a>, Reason> {
        let regions = entries
            .iter()
            .map(|entry| entry.regions.iter().map(|(path, tree)| Ok((key(path)?, *tree))).collect())
            .collect::<Result<_, Reason>>()?;
        Ok(Layer {
            conn, control, entries, controls, store, regions,
            identity: OnceCell::new(),
            read: RefCell::default(),
            histories: RefCell::default(),
            memo: Memo::default(),
            records: RefCell::default(),
            told: RefCell::default(),
        })
    }

    fn failed(&self, _error: rusqlite::Error) -> Reason {
        self.control.refusal(Reason::StoreError)
    }

    fn unproven(&self) -> Reason {
        self.control.refusal(UNPROVEN)
    }

    /// The frame names the collections of this very snapshot, each at its place: one that came, went or moved since
    /// would decide other files.
    pub fn agrees(&self) -> Result<(), Reason> {
        let mut statement = self
            .conn
            .prepare("SELECT collection_id,manifest_path,source_path,layout='markdown-items' FROM collections")
            .map_err(|error| self.failed(error))?;
        let stored: BTreeSet<(String, String, String, bool)> = statement
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)))
            .and_then(Iterator::collect)
            .map_err(|error| self.failed(error))?;
        let named: Option<BTreeSet<_>> = self
            .entries
            .iter()
            .map(|entry| match entry.regions.as_slice() {
                [(path, false), (source, tree), ..] => Some((entry.id.clone(), path.clone(), source.clone(), *tree)),
                _ => None,
            })
            .collect();
        if named.ok_or(Reason::BadFrame)? == stored { Ok(()) } else { Err(Reason::CollectionPending) }
    }

    /// Every file of a collection that the reply can name or count is published. A save that waits for its file leaves
    /// Python with a number that is too small for a moment, and that is no answer to give.
    pub fn settled(&self, folder: &str, deep: bool) -> Result<(), Reason> {
        const WAITING: &str = "SELECT EXISTS(SELECT 1 FROM (\
             SELECT path FROM projection_state WHERE state!='current' OR pending_row_version IS NOT NULL \
             OR pending_sha256 IS NOT NULL UNION ALL \
             SELECT i.view_path FROM collections c JOIN items i ON i.collection_id=c.collection_id \
             LEFT JOIN projection_state p ON p.path=i.view_path \
             WHERE c.layout='markdown-items' AND i.view_path IS NOT NULL AND p.path IS NULL) \
             WHERE substr(path,1,length(?1))=?1 AND (?2 OR instr(substr(path,length(?1)+1),'/')=0))";
        let within = if folder.is_empty() { String::new() } else { format!("{folder}/") };
        let waiting: bool = self
            .conn
            .query_row(WAITING, rusqlite::params![within, deep], |row| row.get(0))
            .map_err(|error| self.failed(error))?;
        if waiting { Err(UNPROVEN) } else { Ok(()) }
    }

    /// Whether the file is a collection's, and then a proven one. A path that no collection owns is an ordinary file.
    pub fn owns(&self, path: &str, text: Option<&[u8]>) -> Result<bool, Reason> {
        let wanted = key(path)?;
        let held = |(region, tree): &(String, bool)| {
            wanted == *region || (*tree && wanted.strip_prefix(region.as_str()).is_some_and(|rest| rest.starts_with('/')))
        };
        let Some(at) = self.regions.iter().position(|regions| regions.iter().any(held)) else { return Ok(false) };
        // Python gives a file that is no page no bytes of its own, and no render is empty.
        let text = text.ok_or(UNPROVEN)?;
        if !self.entries[at].admitted {
            return Err(Reason::CollectionPending);
        }
        let published = self.published(path)?.ok_or(UNPROVEN)?;
        if published.collection.as_deref() != Some(&self.entries[at].id)
            || !published.settled
            || published.digest.as_deref() != Some(&sha256::hex_digest(text))
        {
            return Err(UNPROVEN);
        }
        let collection = self.collection(at)?;
        if published.kind == "history" {
            // The digest that the row states is the file's own, by the test above.
            if self.history(at)?.digest(path) != published.digest.as_deref() {
                return Err(self.unproven());
            }
            self.tell(at, &collection, path)?;
            return Ok(true);
        }
        let rendered = match published.kind.as_str() {
            "manifest" if path == collection.path => self.manifest(&collection)?,
            "item" => self.item(&collection, path, published.row.ok_or(UNPROVEN)?)?,
            "log" if path == collection.source => self.log(&collection)?,
            "summary" => self.summary(&collection, path)?,
            _ => None,
        };
        if rendered.ok_or_else(|| self.unproven())?.as_bytes() != text {
            return Err(UNPROVEN);
        }
        self.tell(at, &collection, path)?;
        Ok(true)
    }

    /// Give the door a record of the file, and one of the manifest that its render was made by.
    fn tell(&self, at: usize, collection: &Collection, path: &str) -> Result<(), Reason> {
        let mut records = self.records.borrow_mut();
        if self.told.borrow_mut().insert(at) {
            records.push(Record {
                path: collection.path.clone(),
                unit: collection.id.clone(),
                revision: collection.generation,
                fragment: NO_PLACE.to_owned(),
                whole: false,
            });
        }
        records.push(Record {
            path: path.to_owned(),
            unit: path.to_owned(),
            revision: 0,
            fragment: NO_PLACE.to_owned(),
            whole: false,
        });
        Ok(())
    }

    /// The records of every file that decided a part of the reply, less those that the reply names itself.
    pub fn records(&self, named: &[Record]) -> Vec<Record> {
        let named: BTreeSet<&str> = named.iter().map(|record| record.unit.as_str()).collect();
        self.records.take().into_iter().filter(|record| !named.contains(record.unit.as_str())).collect()
    }

    fn published(&self, path: &str) -> Result<Option<Published>, Reason> {
        self.conn
            .prepare_cached(
                "SELECT collection_id,row_id,kind,published_sha256,\
                 state='current' AND pending_row_version IS NULL AND pending_sha256 IS NULL \
                 FROM projection_state WHERE path=?",
            )
            .and_then(|mut found| {
                found
                    .query_row([path], |row| {
                        Ok(Published {
                            collection: row.get(0)?,
                            row: row.get(1)?,
                            kind: row.get(2)?,
                            digest: row.get(3)?,
                            settled: row.get(4)?,
                        })
                    })
                    .optional()
            })
            .map_err(|error| self.failed(error))
    }

    /// `views.store_identity`.
    fn identity(&self) -> Result<&(String, String), Reason> {
        if self.identity.get().is_none() {
            let one = |name: &str| {
                self.conn
                    .query_row("SELECT value FROM store_meta WHERE key=?", [name], |row| row.get::<_, String>(0))
                    .map_err(|error| self.failed(error))
            };
            let _ = self.identity.set((one("store_id")?, one("instance_id")?));
        }
        self.identity.get().ok_or(Reason::StoreError)
    }

    /// `views.stamp`.
    fn stamp(&self, version: i64, hash: &str) -> Result<J, Reason> {
        let (store, instance) = self.identity()?;
        let short = hash.get(..12).ok_or(UNPROVEN)?;
        Ok(J::obj([
            ("s", J::str(store.as_str())), ("i", J::str(instance.as_str())), ("v", J::Int(version)), ("h", J::str(short)),
        ]))
    }

    fn collection(&self, at: usize) -> Result<std::rc::Rc<Collection>, Reason> {
        if let Some(known) = self.read.borrow().get(&at) {
            return known.clone().ok_or(UNPROVEN);
        }
        let found = self.open(&self.entries[at].id)?.map(std::rc::Rc::new);
        self.read.borrow_mut().insert(at, found.clone());
        found.ok_or_else(|| self.unproven())
    }

    fn open(&self, id: &str) -> Result<Option<Collection>, Reason> {
        let found = self
            .conn
            .query_row(
                "SELECT c.manifest_path,c.source_path,c.layout,c.view_mode,c.generation,c.audit_head,\
                 m.manifest_version,m.manifest_hash,m.manifest_text,m.schema_json,c.log_frame_json,\
                 c.type_name='records' AND NOT c.derived,json_extract(t.declaration_json,'$.item_type'),c.encoding \
                 FROM collections c JOIN collection_manifests m \
                 ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
                 LEFT JOIN collection_type_versions t ON t.name=c.type_name AND t.version=c.type_version \
                 WHERE c.collection_id=?",
                [id],
                |row| {
                    let collection = Collection {
                        id: id.to_owned(),
                        path: row.get(0)?,
                        source: row.get(1)?,
                        layout: row.get(2)?,
                        view_mode: row.get(3)?,
                        generation: row.get(4)?,
                        head: row.get(5)?,
                        version: row.get(6)?,
                        hash: row.get(7)?,
                        schema: row.get(9)?,
                        frame: row.get(10)?,
                        ported: row.get(11)?,
                        item_type: row.get(12)?,
                        encoding: row.get(13)?,
                        header: Vec::new(),
                        body: String::new(),
                        stored: None,
                    };
                    Ok((collection, row.get::<_, String>(8)?))
                },
            )
            .optional()
            .map_err(|error| self.failed(error))?;
        let Some((mut collection, text)) = found else { return Ok(None) };
        if sha256::hex_digest(text.as_bytes()) != collection.hash || !read::plain_text(&text) {
            return Ok(None);
        }
        let Some((header, body)) = read::split_frontmatter(&text) else { return Ok(None) };
        let Ok(Y::Map(entries)) = yaml::parse_while(header, &|| !self.control.late()) else {
            return Err(self.unproven());
        };
        collection.header = entries;
        collection.body = body.to_owned();
        collection.stored =
            Stored::open(self.conn, id, &collection.encoding).map_err(|error| self.failed(error))?;
        Ok(Some(collection))
    }

    /// Every page of a collection's history, from one pass over its events.
    fn history(&self, at: usize) -> Result<std::rc::Rc<Pages>, Reason> {
        if let Some(known) = self.histories.borrow().get(&at) {
            return Ok(known.clone());
        }
        let history = History { conn: self.conn, control: self.control, controls: self.controls, store: self.store };
        let pages = std::rc::Rc::new(history.pages(&self.entries[at].id)?);
        self.histories.borrow_mut().insert(at, pages.clone());
        Ok(pages)
    }

    /// `views._manifest_view`.
    fn manifest(&self, collection: &Collection) -> Result<Option<String>, Reason> {
        const LEFT_OUT: [&str; 2] = ["record_audit", "plan_audit"];
        let stamp = self.stamp(collection.version, &collection.hash)?;
        let render = || {
            let mut header = Vec::new();
            for (name, value) in collection.header.iter().filter(|(name, _)| !LEFT_OUT.contains(&name.as_str())) {
                header.push((name.clone(), saved::plain(value)?));
            }
            set(&mut header, STAMP, stamp);
            let gap = if collection.body.is_empty() { "" } else { "\n" };
            Some(format!("---\n{}\n---\n{gap}{}", write_header(&header)?, collection.body))
        };
        Ok(render())
    }

    /// `record_formats.render_markdown_item`.
    fn item(&self, collection: &Collection, path: &str, row_id: i64) -> Result<Option<String>, Reason> {
        const PRESENTED: [&str; 2] = ["record_presentation", "item_presentation"];
        let (Some(stored), Some(item_type)) = (&collection.stored, &collection.item_type) else { return Ok(None) };
        if !collection.ported
            || collection.layout != "markdown-items"
            || collection.view_mode != "items"
            || collection.header.iter().any(|(name, _)| PRESENTED.contains(&name.as_str()))
        {
            return Ok(None);
        }
        let mut statement = self
            .conn
            .prepare_cached(&format!(
                "SELECT i.item_key,i.row_version,i.payload_hash,i.body,{},{} FROM {} \
                 WHERE i.row_id=? AND i.collection_id=? AND i.view_path=?",
                stored.current(), stored.row_columns(), stored.join()
            ))
            .map_err(|error| self.failed(error))?;
        let mut rows =
            statement.query(rusqlite::params![row_id, collection.id, path]).map_err(|error| self.failed(error))?;
        let Some(row) = rows.next().map_err(|error| self.failed(error))? else { return Ok(None) };
        let head = || -> rusqlite::Result<(String, i64, String, String, Option<bool>)> {
            Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?))
        };
        let (item_key, version, hash, body, current) = head().map_err(|error| self.failed(error))?;
        let Some(values) = self.values(stored, row, 5)?.filter(|_| current == Some(true)) else { return Ok(None) };
        let schema_version = collection.header.iter().find(|(name, _)| name == "schema_version").map(|(_, value)| value);
        let Some(Y::Int(schema_version)) = schema_version else { return Ok(None) };
        if !read::canonical_uuid(&item_key) {
            return Ok(None);
        }
        let mut header = vec![
            ("type".to_owned(), J::str(item_type.as_str())),
            ("collection_id".to_owned(), J::str(collection.id.as_str())),
            (RECORD_ID.to_owned(), J::Str(item_key)),
            ("schema_version".to_owned(), J::Int(*schema_version)),
        ];
        for (name, value) in values {
            set(&mut header, &name, value);
        }
        set(&mut header, STAMP, self.stamp(version, &hash)?);
        let gap = if body.is_empty() { "" } else { "\n" };
        Ok(write_header(&header).map(|header| format!("---\n{header}\n---\n{gap}{body}")))
    }

    fn values(&self, stored: &Stored, row: &rusqlite::Row, first: usize) -> Result<Option<Vec<(String, J)>>, Reason> {
        /// A longer row is left to Python.
        const MOST_BYTES: usize = 1 << 20;
        match stored.row(self.conn, &self.memo, row, first, MOST_BYTES) {
            Ok(J::Obj(values)) => Ok(Some(values)),
            Ok(_) | Err(Fault::Cell(_)) => Ok(None),
            Err(Fault::Sql(error)) => Err(self.failed(error)),
        }
    }

    /// `log_view.render`, over the rows as `log_view.rows` orders them.
    fn log(&self, collection: &Collection) -> Result<Option<String>, Reason> {
        let Some(stored) = &collection.stored else { return Ok(None) };
        if !collection.ported || collection.layout != "markdown-log" {
            return Ok(None);
        }
        let storage = collection.header.iter().find(|(name, _)| name == "storage").and_then(|(_, value)| saved::plain(value));
        let Some((grammar, storage)) = storage.as_ref().and_then(|storage| Some((Grammar::of(storage)?, storage))) else {
            return Ok(None);
        };
        let Some(frame) = Frame::of(collection.frame.as_deref(), &grammar) else { return Ok(None) };
        let order = if storage.get("insertion") == Some(&J::str("newest-first")) { "DESC" } else { "ASC" };
        let mut statement = self
            .conn
            .prepare(&format!(
                "SELECT i.item_key,i.row_version,i.payload_hash,{},{} FROM {} \
                 WHERE i.collection_id=? ORDER BY i.created_txn {order},i.row_id {order}",
                stored.current(), stored.row_columns(), stored.join()
            ))
            .map_err(|error| self.failed(error))?;
        let mut rows = statement.query([&collection.id]).map_err(|error| self.failed(error))?;
        let mut blocks = String::new();
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            if let Some(reason) = self.control.stop_reason() {
                return Err(reason);
            }
            let head = || -> rusqlite::Result<(String, i64, String, Option<bool>)> {
                Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
            };
            let (item_key, version, hash, current) = head().map_err(|error| self.failed(error))?;
            let Some(values) = self.values(stored, row, 4)?.filter(|_| current == Some(true)) else { return Ok(None) };
            let stamp = self.stamp(version, &hash)?;
            let Some(block) = grammar.block(&J::Obj(values), &item_key, &stamp) else { return Ok(None) };
            blocks.push_str(&block);
        }
        let digest = sha256::hex_digest(frame.canonical().as_bytes());
        let (store, instance) = self.identity()?;
        let stamp = J::obj([
            ("s", J::str(store.as_str())), ("i", J::str(instance.as_str())), ("v", J::Int(collection.generation)),
            ("h", J::Str(digest)),
        ]);
        Ok(frame.around(blocks, &grammar, &stamp.canonical()))
    }

    /// `summary.render_page`: the overview of the rows, or the page of one saved view.
    fn summary(&self, collection: &Collection, path: &str) -> Result<Option<String>, Reason> {
        if !collection.ported || collection.view_mode != "summary" {
            return Ok(None);
        }
        let member = |name: &str| collection.header.iter().find(|(key, _)| key == name).map(|(_, value)| value);
        let Some(Y::Str(title)) = member("title") else { return Ok(None) };
        let Some(name) = path.strip_prefix(collection.source.as_str()).and_then(|rest| rest.strip_prefix('/')) else {
            return Ok(None);
        };
        let stamp = self.stamp(collection.generation, collection.head.as_deref().ok_or(UNPROVEN)?)?;
        if name == "_summary.md" {
            let rows: i64 = self
                .conn
                .query_row("SELECT COUNT(*) FROM items WHERE collection_id=?", [&collection.id], |row| row.get(0))
                .map_err(|error| self.failed(error))?;
            let header = [
                ("type", J::str("collection-summary")),
                ("collection_id", J::str(collection.id.as_str())),
                ("metric", J::str("committed rows")),
                ("value", J::Int(rows)),
                ("window", J::str("all committed rows")),
                ("source", J::str("collection store")),
                ("basis", J::obj([("generation", J::Int(collection.generation)), ("release", J::str("owner"))])),
                ("completeness", J::str("complete at basis")),
                (STAMP, stamp),
            ];
            return Ok(write_header(&named(header)).map(|header| format!(
                "---\n{header}\n---\n\n# {title}: summary\n\n{rows} committed rows as of collection generation {}.\n\n\
                 Generated read-only from the collection store. Edits here are held, not applied, and later commits \
                 appear when this page is next published.\n",
                collection.generation
            )));
        }
        let views = member("views").and_then(|views| saved::all(views, &collection.schema));
        let Some((view, definition)) = views.as_deref().and_then(|views| view_at(views, name)) else { return Ok(None) };
        let header = [
            ("type", J::str("collection-saved-view")),
            ("collection_id", J::str(collection.id.as_str())),
            ("view", J::str(view)),
            ("source", J::str("collection manifest")),
            ("basis", J::obj([("manifest_version", J::str(collection.hash.as_str()))])),
            (STAMP, stamp),
        ];
        let render = || {
            Some(format!(
                "---\n{}\n---\n\n# {title}: {view}\n\nRun this saved view with the collection's query action and \
                 `view: {view}` for its current rows.\n\n```json\n{}\n```\n\nGenerated read-only from the collection \
                 manifest. Edits here are held, not applied.\n",
                write_header(&named(header))?, shown(definition)?
            ))
        };
        Ok(render())
    }
}

/// The view whose page has this name (`summary.view_pages`). None unless each name is its own slug, so that no two
/// pages meet and none takes a number.
fn view_at<'v>(views: &'v [(String, J)], page: &str) -> Option<(&'v str, &'v J)> {
    /// `summary.MAX_PAGES`, less the overview. A view past it has no page, so a collection that has more is refused.
    const MOST_PAGES: usize = 15;
    let slug = |name: &str| {
        name.len() <= 60
            && name.split('-').all(|part| {
                !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit())
            })
    };
    if views.len() > MOST_PAGES || !views.iter().all(|(name, _)| slug(name)) {
        return None;
    }
    let wanted = page.strip_prefix("_view-")?.strip_suffix(".md")?;
    views.iter().find(|(name, _)| name == wanted).map(|(name, view)| (name.as_str(), view))
}

/// The definition on a view's page: `json.dumps(…, default=str)` of a mapping that JSON does not know, so the JSON text
/// of what Python prints for it.
fn shown(definition: &J) -> Option<String> {
    /// `summary.MAX_PAGE_BYTES // 2`, less the room for any escape. A longer definition has another text.
    const MOST_BYTES: usize = 16 * 1024;
    fn printed(value: &J, top: bool) -> Option<String> {
        Some(match value {
            J::Null => "None".to_owned(),
            J::Bool(value) => if *value { "True" } else { "False" }.to_owned(),
            J::Int(value) => value.to_string(),
            J::Float(value) => float_repr(*value),
            J::Str(text) if text.bytes().all(|byte| matches!(byte, b' '..=b'~') && !b"'\"\\".contains(&byte)) => {
                format!("'{text}'")
            }
            J::Str(_) | J::Big(_) => return None,
            J::Arr(items) => {
                let items: Vec<String> = items.iter().map(|item| printed(item, false)).collect::<Option<_>>()?;
                format!("({}{})", items.join(", "), if items.len() == 1 { "," } else { "" })
            }
            J::Obj(entries) => {
                let entries: Vec<String> = entries
                    .iter()
                    .map(|(name, value)| Some(format!("{}: {}", printed(&J::str(name.as_str()), false)?, printed(value, false)?)))
                    .collect::<Option<_>>()?;
                let entries = format!("{{{}}}", entries.join(", "));
                if top { entries } else { format!("mappingproxy({entries})") }
            }
        })
    }
    printed(definition, true).filter(|text| text.len() <= MOST_BYTES).map(|text| format!("\"{text}\""))
}

/// The words between the parts of an entry of a log (`record_formats._heading_grammar`, `_child_grammar`).
struct Grammar {
    section: (usize, String),
    level: usize,
    /// Each field of the heading, with the form of a date.
    fields: Vec<(String, Option<String>)>,
    separator: String,
    note: Option<(String, String, String)>,
    prefix: String,
    delimiter: String,
    columns: Vec<String>,
    container: String,
}

fn text_of(value: Option<&J>) -> Option<String> {
    match value? {
        J::Str(text) => Some(text.clone()),
        _ => None,
    }
}

fn level_of(value: Option<&J>) -> Option<usize> {
    match value? {
        J::Int(level @ 1..=6) => Some(*level as usize),
        _ => None,
    }
}

impl Grammar {
    fn of(storage: &J) -> Option<Grammar> {
        // A status that Python derives from the note is checked against the row, and this port does not derive it.
        if storage.get("defaults").is_some() || storage.get("note_rules").is_some() {
            return None;
        }
        let (section, heading, child) =
            (storage.get("section")?, storage.get("item_heading")?, storage.get("child_rows")?);
        let J::Arr(fields) = heading.get("fields")? else { return None };
        let J::Arr(columns) = child.get("fields")? else { return None };
        let field = |field: &J| {
            let name = text_of(field.get("name"))?;
            match (text_of(field.get("type"))?.as_str(), field.get("format")) {
                ("string", None) => Some((name, None)),
                ("date", format) => Some((name, Some(text_of(format)?))),
                _ => None,
            }
        };
        let note = match heading.get("note") {
            None => None,
            Some(note) => Some((text_of(note.get("field"))?, text_of(note.get("open"))?, text_of(note.get("close"))?)),
        };
        Some(Grammar {
            section: (level_of(section.get("level"))?, text_of(section.get("title"))?),
            level: level_of(heading.get("level"))?,
            fields: fields.iter().map(field).collect::<Option<_>>()?,
            separator: text_of(heading.get("separator"))?,
            note,
            prefix: text_of(child.get("prefix"))?,
            delimiter: text_of(child.get("delimiter"))?,
            columns: columns.iter().map(|column| text_of(Some(column))).collect::<Option<_>>()?,
            container: text_of(child.get("container_field"))?,
        })
    }

    /// `record_formats.render_markdown_log_item`. A value that Python cannot write, and one that this port does not,
    /// gives none.
    fn block(&self, values: &J, item_key: &str, stamp: &J) -> Option<String> {
        let one_line = |text: &str| !text.contains(['\r', '\n']);
        let mut title = Vec::new();
        for (name, format) in &self.fields {
            let J::Str(value) = values.get(name)? else { return None };
            let part = match format {
                Some(format) => dated(value, format)?,
                None => value.clone(),
            };
            if part.is_empty() || !one_line(&part) || part.contains(self.separator.as_str()) {
                return None;
            }
            title.push(part);
        }
        let mut title = title.join(&self.separator);
        if let Some((name, open, close)) = &self.note {
            match values.get(name) {
                None | Some(J::Null) => {}
                Some(J::Str(note)) => {
                    let kept = read::py_strip(note);
                    if kept.is_empty() || !one_line(note) || note.contains(open.as_str()) || note.contains(close.as_str()) {
                        return None;
                    }
                    title.push_str(&format!("{open}{kept}{close}"));
                }
                Some(_) => return None,
            }
        }
        let mut lines = vec![format!("{} {title}", "#".repeat(self.level))];
        if !read::canonical_uuid(item_key) {
            return None;
        }
        lines.push(format!("<!-- exomem-record-id: {item_key} -->"));
        let member = |name: &str| match stamp.get(name) {
            Some(J::Str(text)) => Some(text.clone()),
            Some(J::Int(version)) => Some(version.to_string()),
            _ => None,
        };
        lines.push(format!("<!-- exomem-view s={} i={} v={} h={} -->", member("s")?, member("i")?, member("v")?, member("h")?));
        match values.get(&self.container) {
            None => {}
            Some(J::Arr(rows)) => {
                for row in rows {
                    let J::Obj(cells) = row else { return None };
                    if cells.len() != self.columns.len() {
                        return None;
                    }
                    let cells: Vec<String> = self
                        .columns
                        .iter()
                        .map(|column| {
                            text_of(row.get(column)).filter(|cell| one_line(cell) && !cell.contains(self.delimiter.as_str()))
                        })
                        .collect::<Option<_>>()?;
                    lines.push(format!("{}{}", self.prefix, cells.join(&format!(" {} ", self.delimiter))));
                }
            }
            Some(_) => return None,
        }
        lines.push(String::new());
        Some(lines.join("\n") + "\n")
    }
}

/// `date.strftime`, for a form of the year, the month and the day alone.
fn dated(value: &str, format: &str) -> Option<String> {
    let day = calendar::iso_date(value)?.iso();
    // Python writes a year before 1000 as the machine's own library does.
    if day.starts_with('0') {
        return None;
    }
    let mut out = String::new();
    let mut marks = format.chars();
    while let Some(mark) = marks.next() {
        if mark != '%' {
            out.push(mark);
            continue;
        }
        out.push_str(match marks.next()? {
            'Y' => day.get(..4)?,
            'm' => day.get(5..7)?,
            'd' => day.get(8..10)?,
            _ => return None,
        });
    }
    Some(out)
}

/// `log_view.LogFrame`, for a frame with plain line ends.
struct Frame {
    text: String,
    suffix: String,
    bom: bool,
    final_newline: bool,
}

impl Frame {
    /// `log_view.load`.
    fn of(stored: Option<&str>, grammar: &Grammar) -> Option<Frame> {
        let Some(stored) = stored else {
            let (level, title) = &grammar.section;
            let text = format!("{} {title}\n", "#".repeat(*level));
            return Some(Frame { text, suffix: String::new(), bom: false, final_newline: true });
        };
        let frame = J::from_canonical(stored)?;
        let flag = |name| if let Some(J::Bool(value)) = frame.get(name) { Some(*value) } else { None };
        let J::Obj(members) = &frame else { return None };
        // The older frame of a text alone is Python's.
        if members.len() != 6 || frame.get("version") != Some(&J::Int(1)) || text_of(frame.get("newline"))? != "\n" {
            return None;
        }
        Some(Frame {
            text: text_of(frame.get("text"))?,
            suffix: text_of(frame.get("suffix"))?,
            bom: flag("bom")?,
            final_newline: flag("final_newline")?,
        })
    }

    /// `LogFrame.as_json`.
    fn canonical(&self) -> String {
        J::obj([
            ("version", J::Int(1)), ("text", J::str(self.text.as_str())), ("suffix", J::str(self.suffix.as_str())),
            ("bom", J::Bool(self.bom)), ("newline", J::str("\n")), ("final_newline", J::Bool(self.final_newline)),
        ])
        .canonical()
    }

    /// `log_view.render`: the blocks between the two parts of the frame, and the frame's stamp below its section.
    fn around(&self, mut blocks: String, grammar: &Grammar, stamp: &str) -> Option<String> {
        let mut text = self.text.clone();
        if !blocks.is_empty() && !text.is_empty() && !text.ends_with('\n') {
            text.push('\n');
        }
        // A line that opens a fence hides the headings after it, and a carriage return ends a line of its own.
        let fenced = |line: &str| {
            let line = line.trim_start_matches(' ');
            line.starts_with("```") || line.starts_with("~~~")
        };
        if text.contains('\r') || text.lines().any(fenced) {
            return None;
        }
        let mut at = 0;
        let mut section = None;
        for line in text.split_inclusive('\n') {
            if heading(line).is_some_and(|(level, title)| (level, title) == (grammar.section.0, grammar.section.1.as_str())) {
                section = Some((at, at + line.len()));
                break;
            }
            at += line.len();
        }
        let (start, end) = section?;
        if !blocks.is_empty() && self.suffix.is_empty() && !self.final_newline {
            blocks.truncate(blocks.strip_suffix("\n\n").map_or(blocks.len(), str::len));
        }
        let whole = format!("{text}{blocks}{}", self.suffix);
        let boundary = if end == whole.len() && !whole.ends_with(['\n', '\r']) { start } else { end };
        let (before, after) = whole.split_at(boundary);
        let gap = if before.is_empty() || before.ends_with(['\n', '\r']) { "" } else { "\n" };
        Some(format!("{before}{gap}<!-- exomem-frame {stamp} -->\n{after}"))
    }
}

/// A line that is a heading, with its level and its title (`record_formats._HEADING`).
fn heading(line: &str) -> Option<(usize, &str)> {
    let rest = line.trim_start_matches('#');
    let level = line.len() - rest.len();
    let title = read::py_strip(rest);
    let apart = rest.starts_with(|mark: char| mark.is_ascii_whitespace() || mark == '\u{b}');
    ((1..=6).contains(&level) && apart && !title.is_empty()).then_some((level, title))
}

// --- The writer of headers (`vault.serialize_frontmatter`) ---

/// The member of a header that names the store and the version of what the page shows.
const STAMP: &str = "exomem_view";

fn named<const N: usize>(entries: [(&str, J); N]) -> Vec<(String, J)> {
    entries.into_iter().map(|(name, value)| (name.to_owned(), value)).collect()
}

/// Set a member as a dict does: one that is there keeps its place.
fn set(entries: &mut Vec<(String, J)>, name: &str, value: J) {
    match entries.iter_mut().find(|(known, _)| known == name) {
        Some(entry) => entry.1 = value,
        None => entries.push((name.to_owned(), value)),
    }
}

/// `vault.serialize_frontmatter`, or none where a value could read otherwise in Python.
fn write_header(entries: &[(String, J)]) -> Option<String> {
    let lines: Vec<String> = entries.iter().map(|(name, value)| line(name, value)).collect::<Option<_>>()?;
    Some(lines.join("\n"))
}

/// `vault._format_yaml_line`.
fn line(name: &str, value: &J) -> Option<String> {
    let nested = |item: &J| matches!(item, J::Arr(_) | J::Obj(_));
    Some(match value {
        J::Null => format!("{name}:"),
        J::Bool(value) => format!("{name}: {value}"),
        J::Int(value) => format!("{name}: {value}"),
        J::Big(digits) => format!("{name}: {digits}"),
        J::Float(value) => format!("{name}: {}", float_repr(*value)),
        J::Str(text) => format!("{name}: {}", scalar(text)?),
        J::Arr(items) if items.is_empty() => format!("{name}: []"),
        J::Arr(items) if !items.iter().any(nested) => {
            let items: Vec<String> = items.iter().map(|item| scalar(&as_text(item))).collect::<Option<_>>()?;
            format!("{name}: [{}]", items.join(", "))
        }
        value => {
            let mut out = String::new();
            entry(&mut out, name, value, 0)?;
            out.truncate(out.trim_end_matches('\n').len());
            out
        }
    })
}

/// `str(value)`.
fn as_text(value: &J) -> String {
    match value {
        J::Null => "None".to_owned(),
        J::Bool(value) => if *value { "True" } else { "False" }.to_owned(),
        J::Float(value) => float_repr(*value),
        J::Str(text) => text.clone(),
        value => value.canonical(),
    }
}

/// Characters that both YAML readers of Python take in a plain text, and that no writer escapes for another reason.
fn ordinary(text: &str) -> bool {
    text.chars().all(|mark| {
        !mark.is_control() && !matches!(mark, '\u{2028}' | '\u{2029}' | '\u{feff}') && mark < '\u{fffe}'
    })
}

/// What the text loads as when it stands alone (`yaml.load`), as far as `yaml_scalar` asks: whether it reads back.
fn reads_back(text: &str) -> Option<bool> {
    // The start of a document, and an end, are read with the lines around them.
    if text.starts_with("---") || text.starts_with("...") {
        return None;
    }
    let Some(first) = text.chars().next() else { return Some(false) };
    let alone = text[first.len_utf8()..].chars().next().is_none_or(|next| next == ' ');
    if matches!(first, '!' | '&' | '*' | '|' | '>' | '@' | '`' | '%' | '"' | '\'') || (matches!(first, '-' | '?') && alone) {
        return Some(false);
    }
    match yaml::resolve(text) {
        Ok(Y::Str(read)) => Some(read == text),
        Ok(_) => Some(false),
        // Python raises at a day that does not exist, and quotes the two marks of a merge and of a value.
        Err(_) => matches!(text, "<<" | "=").then_some(false),
    }
}

/// `vault.yaml_scalar`.
fn scalar(text: &str) -> Option<String> {
    if !ordinary(text) {
        return None;
    }
    let quoted = text.contains([':', '#', '[', ']', '{', '}', ',']) || read::py_strip(text) != text;
    if quoted || !reads_back(text)? {
        return Some(J::str(text).canonical());
    }
    Some(text.to_owned())
}

/// The widest line that PyYAML never folds. It may fold a longer one at a space or inside quotes.
const WIDTH: usize = 78;

/// One entry of a block mapping (`yaml.safe_dump` with `default_flow_style=False, sort_keys=False`).
fn entry(out: &mut String, name: &str, value: &J, indent: usize) -> Option<()> {
    let name = dumped(name)?;
    if name.len() > WIDTH / 2 || indent > WIDTH / 2 {
        return None;
    }
    match value {
        J::Obj(entries) if !entries.is_empty() => {
            out.push_str(&format!("{name}:\n"));
            mapping(out, entries, indent + 2, false)
        }
        // A sequence in a mapping stands under its key.
        J::Arr(items) if !items.is_empty() => {
            out.push_str(&format!("{name}:\n"));
            sequence(out, items, indent, false)
        }
        value => {
            let value = leaf(value)?;
            fits(indent + name.len() + 2, &value)?;
            out.push_str(&format!("{name}: {value}\n"));
            Some(())
        }
    }
}

fn mapping(out: &mut String, entries: &[(String, J)], indent: usize, inline: bool) -> Option<()> {
    for (at, (name, value)) in entries.iter().enumerate() {
        if at > 0 || !inline {
            out.push_str(&" ".repeat(indent));
        }
        entry(out, name, value, indent)?;
    }
    Some(())
}

fn sequence(out: &mut String, items: &[J], indent: usize, inline: bool) -> Option<()> {
    for (at, item) in items.iter().enumerate() {
        if at > 0 || !inline {
            out.push_str(&" ".repeat(indent));
        }
        out.push_str("- ");
        match item {
            J::Obj(entries) if !entries.is_empty() => mapping(out, entries, indent + 2, true)?,
            J::Arr(items) if !items.is_empty() => sequence(out, items, indent + 2, true)?,
            item => {
                let item = leaf(item)?;
                fits(indent + 2, &item)?;
                out.push_str(&item);
                out.push('\n');
            }
        }
    }
    Some(())
}

fn fits(before: usize, value: &str) -> Option<()> {
    (before + value.len() <= WIDTH || !value.contains([' ', '"'])).then_some(())
}

fn leaf(value: &J) -> Option<String> {
    Some(match value {
        J::Null => "null".to_owned(),
        J::Bool(value) => value.to_string(),
        J::Int(value) => value.to_string(),
        J::Big(digits) => digits.clone(),
        // `represent_float` puts a point before an exponent that has none.
        J::Float(value) => match float_repr(*value) {
            text if !text.contains('.') => text.replacen('e', ".0e", 1),
            text => text,
        },
        J::Str(text) => dumped(text)?,
        J::Arr(_) => "[]".to_owned(),
        J::Obj(_) => "{}".to_owned(),
    })
}

/// A text as PyYAML's emitter writes it on one line (`analyze_scalar`, `choose_scalar_style`).
fn dumped(text: &str) -> Option<String> {
    if !ordinary(text) {
        return None;
    }
    if !text.is_ascii() {
        let mut out = String::from("\"");
        for mark in text.chars() {
            match (mark, u32::from(mark)) {
                ('"' | '\\', _) => out.extend(['\\', mark]),
                ('\u{a0}', _) => out.push_str("\\_"),
                (_, 0x20..=0x7e) => out.push(mark),
                (_, code @ 0..=0xff) => out.push_str(&format!("\\x{code:02X}")),
                (_, code) => out.push_str(&format!("\\u{code:04X}")),
            }
        }
        out.push('"');
        return Some(out);
    }
    let bytes = text.as_bytes();
    let spaced = |at: usize| bytes.get(at).is_none_or(|next| *next == b' ');
    let block = text.starts_with("---")
        || text.starts_with("...")
        || text.starts_with(' ')
        || text.ends_with(' ')
        || bytes.iter().enumerate().any(|(at, mark)| match mark {
            b'#' => at == 0 || bytes[at - 1] == b' ',
            b':' => spaced(at + 1),
            b'?' | b'-' if at == 0 => spaced(1),
            b',' | b'[' | b']' | b'{' | b'}' | b'&' | b'*' | b'!' | b'|' | b'>' | b'\'' | b'"' | b'%' | b'@' | b'`' => at == 0,
            _ => false,
        });
    let plain = !block && matches!(yaml::resolve(text), Ok(Y::Str(_)));
    Some(if plain { text.to_owned() } else { format!("'{}'", text.replace('\'', "''")) })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Each line is what `vault._format_yaml_line` gives for the value. `native/test_browse_collections_parity.py`
    /// compares many more with Python itself.
    #[test]
    fn a_header_is_written_as_python_writes_it() {
        let written = |text: &str| line("key", &J::from_compact(text).expect("a value"));
        for (value, wanted) in [
            ("null", "key:"),
            ("true", "key: true"),
            ("1.5", "key: 1.5"),
            ("\"plain words\"", "key: plain words"),
            ("\"yes\"", "key: \"yes\""),
            ("\"1998-05-04\"", "key: \"1998-05-04\""),
            ("\"a: b\"", "key: \"a: b\""),
            ("[]", "key: []"),
            ("[1,\"b\",true]", "key: [\"1\", b, \"True\"]"),
            ("{\"b\":{},\"ab\":[1,{\"x\":null,\"y\":[]},[2,3]]}", "key:\n  b: {}\n  ab:\n  - 1\n  - x: null\n    y: []\n  - - 2\n    - 3"),
            ("{\"a\":\" · \",\"b\":\"- \",\"c\":\"it's\",\"d\":\"12\"}", "key:\n  a: \" \\xB7 \"\n  b: '- '\n  c: it's\n  d: '12'"),
        ] {
            assert_eq!(written(value).as_deref(), Some(wanted), "{value}");
        }
        let long = "word ".repeat(30);
        for value in ["\"tab\\there\"".to_owned(), "\"--- x\"".to_owned(), format!("{{\"a\":\"{}\"}}", long.trim())] {
            assert_eq!(written(&value), None, "{value}");
        }
    }

    #[test]
    fn a_heading_needs_a_space_and_a_title() {
        assert_eq!(heading("## Entries \n"), Some((2, "Entries")));
        for line in ["##Entries\n", "####### Deep\n", "## \n", "Entries\n", "\u{feff}## Entries\n"] {
            assert_eq!(heading(line), None, "{line:?}");
        }
    }

    #[test]
    fn a_date_takes_only_the_marks_of_a_day() {
        assert_eq!(dated("2026-01-02", "%d.%m.%Y").as_deref(), Some("02.01.2026"));
        for (value, format) in [("2026-01-02", "%y"), ("0999-01-02", "%Y"), ("2 January", "%Y"), ("2026-01-02", "%")] {
            assert_eq!(dated(value, format), None, "{value} {format}");
        }
    }
}
