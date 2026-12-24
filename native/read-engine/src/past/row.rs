//! The page of one row's earlier versions (`history.row_history`): which row the caller names, the revisions of its
//! history in Python's order, and what each of them shows.

use std::collections::{BTreeMap, BTreeSet};
use std::io;
use std::path::Path;

use serde::Deserialize;
use serde_json::{Map, Value};
use unicode_normalization::UnicodeNormalization;

use super::{proof, times, Reads, UNPROVED};
use crate::calendar;
use crate::fold;
use crate::held;
use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Record, Reply, Request, Status};
use crate::read;
use crate::records::{self, Name};
use crate::sha256;
use crate::store::{Window, STORE_FILE};
use crate::yaml::Y;

/// `state.past` of the frame (`read_engine_past_state.state`): each value comes from the function or the constant that
/// Python's own reading goes by.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    /// The profile of the leaf that was called, which is also the name of its collection type.
    profile: String,
    /// The version of that type, and the fields that its validators follow to another row.
    type_version: i64,
    references: Vec<String>,
    /// Whether the leaf names a row by `plan_id` instead of the other three ways.
    by_plan: bool,
    /// The values that the vault registers for a field of the profile, by the field. A saved view that names another one
    /// makes Python refuse the manifest.
    registered: BTreeMap<String, Vec<String>>,
    /// Saves of the caller's own login that were still queued when the door stopped waiting for them.
    pending_saves: usize,
    /// The vault keeps its collections in the store, and these ones it owns (`ownership.current`).
    store_mode: bool,
    admitted: Vec<String>,
    /// Governance releases every row to this caller, and no page was forgotten.
    released: bool,
    forgotten: bool,
    /// For a collection named by its title: the keys of the titles of this profile's collections that are files.
    file_titles: Option<Vec<String>>,
    /// `memory_refs.REF_PREFIX`.
    ref_prefix: String,
    /// `record_history.history_root()`.
    history_root: String,
    /// `record_history.PAGE_DEFAULT` and `PAGE_MAX`.
    page_default: i64,
    page_max: i64,
    /// `row_binding.ROW_HEAD_MAX_ROWS`: a larger collection finds a row by its id in another way.
    head_rows: usize,
    /// `mutation_terminal.CONTROL_OPERATIONS`.
    control_operations: Vec<String>,
    /// `raw_protection.PREFIX`, and the folder that a move of the vault left (`kbdir.bound().former`), if there is one.
    raw_prefix: String,
    former: String,
}

/// The arguments of the leaf action, as the door passes them.
#[derive(Debug, Default, Deserialize)]
struct Args {
    action: String,
    collection: Option<String>,
    item_key: Option<String>,
    item_id: Option<String>,
    natural_key: Option<Map<String, Value>>,
    plan_id: Option<String>,
    limit: Option<i64>,
    continuation: Option<String>,
    #[serde(flatten)]
    other: BTreeMap<String, Value>,
}

/// How the caller names the row.
enum Selector {
    Key(String),
    /// The head of a row's short id.
    Head(String),
    Natural(Map<String, Value>),
}

pub struct Admitted {
    state: State,
    read: read::State,
    collection: Name,
    row: Selector,
    limit: usize,
    continuation: Option<String>,
}

/// The decisions that read no store.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &["mcp"])?;
    let state = request.state.get("past").cloned();
    let state: State = state.and_then(|value| serde_json::from_value(value).ok()).ok_or(Reason::BadFrame)?;
    if state.pending_saves > 0 {
        return Err(Reason::SavesPending);
    }
    if !state.store_mode || !read.vault.store_mode {
        return Err(Reason::FileMode);
    }
    // Python takes a folder that it cannot open for one that keeps nothing.
    if !read.vault.held_fs {
        return Err(Reason::HeldFs);
    }
    if read.vault.custody {
        return Err(Reason::VaultLayout);
    }
    if !state.released || state.forgotten || request.digests.governance.is_none() {
        return Err(Reason::Governance);
    }
    read::governance_inert(&read.vault)?;
    let args: Args = serde_json::from_value(request.args.clone()).map_err(|_| Reason::ArgsUnported)?;
    let absent = |value: &Value| value.is_null() || *value == Value::Bool(false);
    if args.action != "history" || !args.other.values().all(absent) {
        return Err(Reason::ArgsUnported);
    }
    let row = match (args.item_key, args.item_id, args.natural_key, args.plan_id) {
        (Some(key), None, None, None) if !state.by_plan => Selector::Key(key),
        (None, None, None, Some(key)) if state.by_plan => Selector::Key(key),
        (None, Some(id), None, None) if !state.by_plan && read::is_short_id(&id) => {
            Selector::Head(id.split('.').next().unwrap_or_default().to_owned())
        }
        (None, None, Some(values), None) if !state.by_plan => Selector::Natural(values),
        _ => return Err(Reason::ArgsUnported),
    };
    let limit = args.limit.unwrap_or(state.page_default);
    if !(1..=state.page_max).contains(&limit) || !args.continuation.as_deref().is_none_or(position) {
        return Err(Reason::ArgsUnported);
    }
    let collection = records::name(args.collection.as_deref().ok_or(Reason::ArgsUnported)?, &state.ref_prefix)?;
    Ok(Admitted { state, read, collection, row, limit: limit as usize, continuation: args.continuation })
}

/// `registry_history.VERSION_RE`: `20260307T090000000001Z-0a1b2c3d`.
fn position(text: &str) -> bool {
    let text = text.as_bytes();
    let digits = |part: &[u8]| part.iter().all(u8::is_ascii_digit);
    text.len() == 31
        && digits(&text[..8])
        && text[8] == b'T'
        && digits(&text[9..21])
        && text[21] == b'Z'
        && text[22] == b'-'
        && lower_hex(&text[23..])
}

fn lower_hex(text: &[u8]) -> bool {
    text.iter().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(byte))
}

/// `registry_history.version_id`.
fn version_id(committed_at: &str, sequence: i64, transition: &str) -> Option<String> {
    let moment = times::moment(times::committed(committed_at)?.checked_add(sequence)?)?;
    let head: String = transition.chars().take(8).collect();
    let head = if head.len() == 8 && lower_hex(head.as_bytes()) {
        head
    } else {
        sha256::hex_digest(transition.as_bytes())[..8].to_owned()
    };
    Some(format!("{moment}-{head}"))
}

/// A declared field, for its type alone (`structured_collections.FieldSpec`).
#[derive(Deserialize)]
struct Spec {
    #[serde(rename = "type")]
    kind: String,
    items: Option<Box<Spec>>,
}

impl Spec {
    /// Whether the field is a link or a list of them (`structured_collections._link_spec`).
    fn is_link(&self) -> bool {
        self.kind == "link" || (self.kind == "array" && self.items.as_deref().is_some_and(Spec::is_link))
    }
}

#[derive(Deserialize)]
struct Schema {
    fields: BTreeMap<String, Spec>,
    #[serde(default)]
    natural_key: Vec<String>,
}

struct Collection {
    id: String,
    path: String,
    generation: i64,
    schema: Schema,
    /// The manifest's `schema_version`.
    version: i64,
    /// Whether a row's key hashes its natural key. The other scheme keeps the order of the keys.
    hashed: bool,
}

/// A transaction that changed the row, as the page shows it.
struct Revision {
    version: String,
    txn: i64,
    committed_at: String,
    operation: String,
    why: String,
    transition: String,
    actor: String,
    receipt: J,
    /// The version before the change, and its hash.
    before: i64,
    hash: Option<String>,
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    let revision = window.commit_seq;
    let reads = Reads::new(window.read(Path::new(STORE_FILE))?, &control);
    let page = Page { reads, admitted };
    let store = proof::Identity {
        place: request.store.place(Path::new(STORE_FILE)),
        store_id: request.store.store_id.clone(),
        instance_id: request.store.instance_id.clone(),
    };
    let (reply, records) = page.render(&store)?;
    // A folder of kept files or a rule that came while this ran decides the reply too.
    read::governance_inert(&admitted.read.vault)?;
    control.stop_reason().map_or(Ok(()), Err)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents: Vec::new(),
        revision,
        timings: Default::default(),
    })
}

/// Python brings an older store up to date before it reads one, so one that lacks a column of the timeline goes back.
fn current_schema(reads: &Reads) -> Result<(), Reason> {
    let sql = "SELECT EXISTS(SELECT 1 FROM pragma_table_info('txns') WHERE name='timeline_version') \
               AND EXISTS(SELECT 1 FROM pragma_table_info('collections') WHERE name='item_key_scheme')";
    match reads.one(sql, [], |row| row.get::<_, bool>(0))? {
        Some(true) => Ok(()),
        _ => Err(UNPROVED),
    }
}

struct Page<'a> {
    reads: Reads<'a>,
    admitted: &'a Admitted,
}

impl Page<'_> {
    fn render(&self, store: &proof::Identity) -> Result<(J, Vec<Record>), Reason> {
        let (reads, admitted, state) = (&self.reads, self.admitted, &self.admitted.state);
        current_schema(reads)?;
        let collection = self.collection()?;
        let key = match &admitted.row {
            Selector::Key(key) => key.clone(),
            Selector::Head(head) => self.by_head(&collection, head)?,
            Selector::Natural(values) => self.by_natural_key(&collection, values)?,
        };
        // `record_history._SAFE_SEGMENT`: another key has no place for its kept files, which Python refuses.
        let safe = |byte: &u8| byte.is_ascii_alphanumeric() || b"._-".contains(byte);
        let named = key.bytes().next().is_some_and(|byte| byte.is_ascii_alphanumeric());
        if !named || key.len() > 128 || !key.as_bytes().iter().all(safe) {
            return Err(Reason::NameUnresolved);
        }
        let (row_id, row_version, view) = reads
            .one(
                "SELECT row_id,row_version,view_path FROM item_rows WHERE collection_id=? AND item_key=?",
                (&collection.id, &key),
                |row| Ok((row.get::<_, i64>(0)?, row.get::<_, i64>(1)?, row.get::<_, Option<String>>(2)?)),
            )?
            .ok_or(Reason::NameUnresolved)?;
        let kept = format!("{}/{}/{key}", state.history_root, collection.id);
        self.keeps_no_files(&kept)?;

        let mut paths = BTreeSet::from([collection.path.clone()]);
        paths.extend(view.clone());
        let found = self.revisions(row_id, &mut paths)?;
        if !paths.iter().all(|path| self.open(path)) {
            return Err(Reason::Governance);
        }
        let after = match &admitted.continuation {
            // A position that is not in the list stands for its end.
            Some(after) => found.iter().position(|held| held.version == *after).map_or(found.len(), |at| at + 1),
            None => 0,
        };
        let older = &found[after..];
        let shown = &older[..older.len().min(admitted.limit)];
        // A stated time of any transaction of the row can move a point of the page.
        let mut decide: BTreeSet<i64> = shown.iter().map(|revision| revision.txn).collect();
        decide.extend(reads.all(
            "SELECT t.txn_id FROM audit_effects e JOIN txns t ON t.txn_id=e.txn_id \
             WHERE e.row_id=? AND t.timeline_version IS NOT NULL",
            [row_id],
            |row| row.get::<_, i64>(0),
        )?);
        let decide: Vec<i64> = decide.into_iter().collect();
        proof::prove(reads, store, &collection.id, &state.control_operations, &decide)?;

        let revisions = if shown.is_empty() { Vec::new() } else { self.shown(&collection, &key, row_id, shown)? };
        let truncated = older.len() > shown.len();
        let last = shown.last().filter(|_| truncated).map_or(J::Null, |revision| J::str(revision.version.as_str()));
        self.keeps_no_files(&kept)?;
        let count = |count: usize| J::Int(count as i64);
        let reply = J::obj([
            ("collection_id", J::str(collection.id.as_str())),
            ("item_key", J::str(key.as_str())),
            ("status", J::str("complete")),
            ("retained", count(found.len())),
            ("returned", count(shown.len())),
            ("truncated", J::Bool(truncated)),
            ("continuation", last),
            ("revisions", J::Arr(revisions)),
        ]);
        if !whole(&reply) {
            return Err(Reason::PageUnported);
        }
        let record = |path: &str, unit: &str, revision| Record {
            path: path.to_owned(), unit: unit.to_owned(), revision, fragment: String::new(), whole: false,
        };
        let mut records = vec![
            record(&collection.path, &collection.id, collection.generation),
            record(view.as_deref().unwrap_or(&collection.path), &key, row_version),
        ];
        // Each path that a change of the row named decides whether the history is complete.
        let named = paths.iter().filter(|path| **path != collection.path && Some(*path) != view.as_ref());
        records.extend(named.map(|path| record(path, path, collection.generation)));
        Ok((reply, records))
    }

    /// The collection that the caller names (`writer._collection`), if this port reads its history.
    fn collection(&self) -> Result<Collection, Reason> {
        let (reads, state) = (&self.reads, &self.admitted.state);
        // A creation that has not finished can hold back the collections that it touches.
        if reads.one(records::PENDING_CREATE, [], |_| Ok(()))?.is_some() {
            return Err(Reason::StoreClosed);
        }
        let (by, name) = match &self.admitted.collection {
            Name::Id(id) => ("collection_id", id.clone()),
            Name::Path(path) => ("manifest_path", path.clone()),
            Name::Title(key) => ("collection_id", self.titled(key)?),
        };
        let sql = format!(
            "SELECT c.collection_id,c.manifest_path,c.generation,m.manifest_hash,m.manifest_text,m.schema_json,\
             c.type_name=? AND c.type_version=? AND NOT c.derived AND c.legacy_audit_status IS NULL,\
             c.item_key_scheme='hashed-v1' FROM collections c JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version WHERE c.{by}=?"
        );
        let ((id, path, generation), (hash, manifest, schema), ported, hashed) = reads
            .one(&sql, (&state.profile, state.type_version, &name), |row| {
                Ok((
                    (row.get::<_, String>(0)?, row.get::<_, String>(1)?, row.get::<_, i64>(2)?),
                    (row.get::<_, String>(3)?, row.get::<_, String>(4)?, row.get::<_, String>(5)?),
                    row.get::<_, bool>(6)?,
                    row.get::<_, bool>(7)?,
                ))
            })?
            .ok_or(Reason::NameUnresolved)?;
        if !state.admitted.contains(&id) {
            return Err(Reason::StoreClosed);
        }
        if !ported || !read::canonical_uuid(&id) || sha256::hex_digest(manifest.as_bytes()) != hash {
            return Err(UNPROVED);
        }
        let schema: Schema = serde_json::from_str(&schema).map_err(|_| UNPROVED)?;
        let odd = || reads.control.refusal(UNPROVED);
        let header = |name: &str| records::header_value(&manifest, name, reads.control).ok_or_else(odd);
        let text = |value: Option<Y>| match value {
            Some(Y::Str(text)) => Some(text),
            _ => None,
        };
        let Some(Y::Int(version)) = header("schema_version")? else { return Err(UNPROVED) };
        if text(header("semantic_profile")?).as_ref() != Some(&state.profile)
            || text(header("lifecycle")?).as_deref() != Some("active")
        {
            return Err(UNPROVED);
        }
        let odd_view = |views: Option<Y>| views.is_some_and(|views| !asks_registered(&views, &state.registered));
        if !state.registered.is_empty() && odd_view(header("views")?) {
            return Err(UNPROVED);
        }
        Ok(Collection { id, path, generation, schema, version, hashed })
    }

    /// The one collection of the profile that carries the title (`collection_refs.resolve_collection`).
    fn titled(&self, key: &str) -> Result<String, Reason> {
        let (reads, state) = (&self.reads, &self.admitted.state);
        let files = state.file_titles.as_ref().ok_or(Reason::BadFrame)?;
        let failed = |error| reads.failed(error);
        let mut statement = reads
            .conn
            .prepare_cached(
                "SELECT c.collection_id,m.manifest_text FROM collections c JOIN collection_manifests m \
                 ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version WHERE c.type_name=?",
            )
            .map_err(failed)?;
        let mut rows = statement.query([&state.profile]).map_err(failed)?;
        let mut found = None;
        while let Some(row) = rows.next().map_err(failed)? {
            let manifest: String = row.get(1).map_err(failed)?;
            let title = records::header_text(&manifest, "title", reads.control)
                .and_then(|title| fold::title_key(&title))
                .ok_or_else(|| reads.control.refusal(Reason::NameUnresolved))?;
            if title == key && found.replace(row.get(0).map_err(failed)?).is_some() {
                return Err(Reason::NameUnresolved);
            }
        }
        found.filter(|_| !files.iter().any(|title| title == key)).ok_or(Reason::NameUnresolved)
    }

    /// The one current row whose short id has this head (`row_binding.readable_matches`). A reader takes the row at its
    /// present version, whatever version the id names.
    fn by_head(&self, collection: &Collection, head: &str) -> Result<String, Reason> {
        let reads = &self.reads;
        let failed = |error| reads.failed(error);
        let mut statement =
            reads.conn.prepare_cached("SELECT item_key FROM items WHERE collection_id=?").map_err(failed)?;
        let mut rows = statement.query([&collection.id]).map_err(failed)?;
        let (mut found, mut count) = (None, 0);
        while let Some(row) = rows.next().map_err(failed)? {
            count += 1;
            if count > self.admitted.state.head_rows {
                return Err(Reason::NameUnresolved);
            }
            if count % 1024 == 0 {
                reads.check()?;
            }
            let key: String = row.get(0).map_err(failed)?;
            if read::id_head(None, &links::stored(&key)) == head && found.replace(key).is_some() {
                return Err(Reason::NameUnresolved);
            }
        }
        found.ok_or(Reason::NameUnresolved)
    }

    /// `history._natural_key_item`: the current row that holds the natural key, else the one that was taken back and
    /// whose own key derives from it.
    fn by_natural_key(&self, collection: &Collection, values: &Map<String, Value>) -> Result<String, Reason> {
        let text = natural_key_text(collection, values).ok_or(Reason::ArgsUnported)?;
        let current = "SELECT item_key FROM items WHERE collection_id=? AND natural_key=?";
        if let Some(key) = self.reads.one(current, (&collection.id, &text), |row| row.get(0))? {
            return Ok(key);
        }
        if !collection.hashed {
            return Err(Reason::NameUnresolved);
        }
        let back = "SELECT item_key FROM item_rows WHERE collection_id=? AND item_key=? AND retracted_txn IS NOT NULL";
        self.reads
            .one(back, (&collection.id, derived_key(&collection.id, &text)), |row| row.get(0))?
            .ok_or(Reason::NameUnresolved)
    }

    /// No corrections of the row are kept as files beside the store (`registry_history.kept_names`).
    fn keeps_no_files(&self, folder: &str) -> Result<(), Reason> {
        let found = held::Root::open(Path::new(&self.admitted.read.vault.root)).and_then(|root| root.look(folder));
        match found {
            Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
            _ => Err(Reason::VaultLayout),
        }
    }

    /// Whether everyone who reads the vault whole may hear of the path (`raw_protection.floored`).
    fn open(&self, path: &str) -> bool {
        let state = &self.admitted.state;
        let Some(key) = fold::name_key(path).filter(|_| !path.contains(['%', '\\'])) else { return false };
        let first = key.trim_matches('/').split('/').next().unwrap_or_default();
        !key.contains(&state.raw_prefix) && (state.former.is_empty() || first != state.former)
    }

    /// The transactions that changed the row, newest first, and the paths that they name.
    fn revisions(&self, row_id: i64, paths: &mut BTreeSet<String>) -> Result<Vec<Revision>, Reason> {
        let reads = &self.reads;
        let failed = |error| reads.failed(error);
        let mut statement = reads
            .conn
            .prepare_cached(
                "SELECT t.txn_id,t.committed_at,COALESCE(NULLIF(t.profile_operation,''),t.operation),t.why,t.transition_id,\
                 t.actor,t.receipt_json,t.commit_seq,t.legacy_event_json IS NOT NULL,e.version_before,e.hash_before,\
                 e.hash_before IS e.hash_after AND e.effect<>'insert' AND t.timeline_version IS NULL \
                 FROM audit_effects e JOIN txns t ON t.txn_id=e.txn_id WHERE e.row_id=? ORDER BY t.txn_id DESC",
            )
            .map_err(failed)?;
        let mut rows = statement.query([row_id]).map_err(failed)?;
        let (mut found, mut last) = (Vec::new(), None);
        while let Some(row) = rows.next().map_err(failed)? {
            reads.check()?;
            let txn: i64 = row.get(0).map_err(failed)?;
            // Python shows a transaction once for each of its effects on the row, all by the first one.
            if last.replace(txn) == Some(txn) || row.get::<_, bool>(8).map_err(failed)? {
                return Err(UNPROVED);
            }
            let before: Option<i64> = row.get(9).map_err(failed)?;
            let Some(before) = before.filter(|_| !matches!(row.get(11), Ok(true))) else { continue };
            let text = |at| row.get::<_, String>(at).map_err(failed);
            let receipt = J::from_canonical(&text(6)?).ok_or(UNPROVED)?;
            for path in match receipt.get("affected_paths") {
                Some(J::Arr(paths)) => paths.as_slice(),
                None => &[],
                Some(_) => return Err(UNPROVED),
            } {
                let J::Str(path) = path else { return Err(UNPROVED) };
                paths.insert(path.clone());
            }
            let (committed_at, transition) = (text(1)?, text(4)?);
            let sequence = row.get(7).map_err(failed)?;
            found.push(Revision {
                version: version_id(&committed_at, sequence, &transition).ok_or(UNPROVED)?,
                txn,
                committed_at,
                operation: text(2)?,
                why: text(3)?,
                transition,
                actor: text(5)?,
                receipt,
                before,
                hash: row.get(10).map_err(failed)?,
            });
        }
        Ok(found)
    }

    fn shown(&self, collection: &Collection, key: &str, row_id: i64, page: &[Revision]) -> Result<Vec<J>, Reason> {
        let reads = &self.reads;
        let line = times::line(reads, &collection.id, key, row_id)?;
        let references = &self.admitted.state.references;
        let linked = |name: &str| {
            collection.schema.fields.get(name).is_some_and(|spec| spec.is_link() || references.iter().any(|held| held == name))
        };
        let mut found = Vec::with_capacity(page.len());
        for revision in page {
            reads.check()?;
            let prior = reads.version(&collection.id, (row_id, revision.before))?;
            // A reference is stored in one scheme and shown in the current one.
            let values = prior.values.into_iter().map(|(name, value)| {
                let value = if linked(&name) { emitted(value) } else { value };
                (name, value)
            });
            let hash = |name: &str| revision.receipt.get(name).cloned().unwrap_or(J::Null);
            let mut shown = vec![
                ("version", J::str(revision.version.as_str())),
                ("status", J::str("available")),
                ("at", J::str(revision.committed_at.as_str())),
                ("operation", J::str(revision.operation.as_str())),
                ("why", J::str(revision.why.as_str())),
                ("transition_id", J::str(revision.transition.as_str())),
                ("before_item_hash", hash("before_item_hash")),
                ("after_item_hash", hash("after_item_hash")),
            ];
            shown.extend(revision.receipt.get("named_item_hash").map(|named| ("named_item_hash", named.clone())));
            shown.push(("prior", J::obj([
                ("values", J::Obj(values.collect())), ("body", J::Str(prior.body)),
                ("payload_hash", revision.hash.as_deref().map_or(J::Null, J::str)),
            ])));
            shown.extend(line.revision(revision.txn, &revision.committed_at).ok_or(UNPROVED)?);
            shown.push(("binding", J::Null));
            shown.push(("actor", J::obj([("audience", J::str(revision.actor.as_str()))])));
            found.push(J::obj(shown));
        }
        Ok(found)
    }
}

/// Whether each filter of the saved views names only values that the vault registers for its field
/// (`structured_collections._validate_saved_view_literals`). It asks more than Python does: any mapping that names such a
/// field as its column is a filter here, whatever its operator.
fn asks_registered(views: &Y, registered: &BTreeMap<String, Vec<String>>) -> bool {
    match views {
        Y::Seq(items) => items.iter().all(|item| asks_registered(item, registered)),
        Y::Map(entries) => {
            let known = match views.get("column") {
                Some(Y::Str(column)) => registered.get(column),
                _ => None,
            };
            let named = |value: &Y| matches!((value, known), (Y::Str(text), Some(known)) if known.contains(text));
            let sound = known.is_none()
                || match views.get("value") {
                    Some(Y::Seq(items)) => items.iter().all(named),
                    Some(value) => named(value),
                    None => true,
                };
            sound && entries.iter().all(|(_, value)| asks_registered(value, registered))
        }
        _ => true,
    }
}

/// `context_refs.emitted_values`.
fn emitted(value: J) -> J {
    match value {
        J::Str(text) => J::Str(links::emitted(&text)),
        J::Arr(items) => J::Arr(items.into_iter().map(emitted).collect()),
        J::Obj(entries) => J::Obj(entries.into_iter().map(|(name, value)| (name, emitted(value))).collect()),
        value => value,
    }
}

/// Whether the wire keeps every number of the value: a reply holds no whole number outside `i64`.
fn whole(value: &J) -> bool {
    match value {
        J::Big(_) => false,
        J::Arr(items) => items.iter().all(whole),
        J::Obj(entries) => entries.iter().all(|(_, value)| whole(value)),
        _ => true,
    }
}

/// `record_history.natural_key_text`, or none for a key whose text this port cannot prove to be the stored one.
fn natural_key_text(collection: &Collection, values: &Map<String, Value>) -> Option<String> {
    let declared = &collection.schema.natural_key;
    let stated: BTreeSet<&str> = values.keys().map(String::as_str).collect();
    if declared.is_empty() || stated != declared.iter().map(String::as_str).collect() {
        return None;
    }
    let member = |name: &String| {
        let value = natural_value(values.get(name)?, &collection.schema.fields.get(name)?.kind)?;
        Some(J::Arr(vec![J::str(name.as_str()), value]))
    };
    let members = declared.iter().map(member).collect::<Option<Vec<_>>>()?;
    let mut text = String::new();
    J::Arr(vec![J::Int(collection.version), J::Arr(members)]).write_compact(&mut text, false);
    Some(text)
}

/// `structured_collections._natural_key_value`.
fn natural_value(value: &Value, kind: &str) -> Option<J> {
    match (kind, value) {
        ("date", Value::String(text)) => calendar::iso_date(text).map(|day| J::Str(day.iso())),
        ("datetime", Value::String(text)) => iso_moment(text).map(J::Str),
        ("date" | "datetime", _) => None,
        // The supported Pythons do not agree on the composed form of the newest characters.
        (_, Value::String(text)) if text.chars().any(fold::recent) => None,
        ("link", Value::String(text)) => Some(J::Str(links::stored(&text.nfc().collect::<String>()))),
        (_, Value::String(text)) => Some(J::Str(text.nfc().collect())),
        (_, Value::Bool(_) | Value::Number(_)) => records::from_value(value),
        _ => None,
    }
}

/// `datetime.fromisoformat(text.replace("Z", "+00:00")).isoformat()` for the full spelling of a moment. Others go back.
fn iso_moment(text: &str) -> Option<String> {
    let (day, time) = (text.get(..10)?, text.get(11..19)?);
    let zoned = text.get(19..)?;
    let (fraction, zone) = zoned.split_at(zoned.find(['Z', '+', '-']).unwrap_or(zoned.len()));
    let shown = match fraction.strip_prefix('.') {
        None if fraction.is_empty() => String::new(),
        Some(digits) if matches!(digits.len(), 3 | 6) && digits.bytes().all(|byte| byte.is_ascii_digit()) => {
            let digits = format!("{digits:0<6}");
            if digits == "000000" { String::new() } else { format!(".{digits}") }
        }
        _ => return None,
    };
    let zone = match zone {
        "Z" | "-00:00" => "+00:00",
        zone if zone.is_empty() || calendar::offset_minutes(zone).is_some() => zone,
        _ => return None,
    };
    // The calendar and the clock of the text, whatever its zone.
    calendar::instant(&format!("{day}T{time}Z"))?;
    matches!(text.as_bytes()[10], b'T' | b' ').then(|| format!("{day}T{time}{shown}{zone}"))
}

/// `structured_collections.inferred_item_key`: a UUID of version 5 in the namespace of the collection's id.
fn derived_key(collection: &str, natural_key: &str) -> String {
    let hex: String = collection.chars().filter(|c| *c != '-').collect();
    let byte = |at: usize| u8::from_str_radix(&hex[at..at + 2], 16).expect("a canonical id");
    let mut named: Vec<u8> = (0..32).step_by(2).map(byte).collect();
    named.extend(natural_key.as_bytes());
    let mut id = sha1(&named);
    id[6] = id[6] & 0x0f | 0x50;
    id[8] = id[8] & 0x3f | 0x80;
    let hex = sha256::hex(&id[..16]);
    [&hex[..8], &hex[8..12], &hex[12..16], &hex[16..20], &hex[20..32]].join("-")
}

/// SHA-1, only for the name of a version 5 UUID: no crate of this build has it. A wrong digest names no row, so it can
/// refuse a history but never give one of another row.
fn sha1(data: &[u8]) -> [u8; 20] {
    let mut state: [u32; 5] = [0x6745_2301, 0xefcd_ab89, 0x98ba_dcfe, 0x1032_5476, 0xc3d2_e1f0];
    let mut padded = data.to_vec();
    padded.push(0x80);
    padded.resize((padded.len() + 8).next_multiple_of(64) - 8, 0);
    padded.extend((data.len() as u64 * 8).to_be_bytes());
    for block in padded.chunks_exact(64) {
        let mut words = [0u32; 80];
        for (word, bytes) in words.iter_mut().zip(block.chunks_exact(4)) {
            *word = u32::from_be_bytes(bytes.try_into().expect("four bytes"));
        }
        for at in 16..80 {
            words[at] = (words[at - 3] ^ words[at - 8] ^ words[at - 14] ^ words[at - 16]).rotate_left(1);
        }
        let [mut a, mut b, mut c, mut d, mut e] = state;
        for (at, word) in words.iter().enumerate() {
            let (mixed, constant) = match at / 20 {
                0 => ((b & c) | (!b & d), 0x5a82_7999),
                1 => (b ^ c ^ d, 0x6ed9_eba1),
                2 => ((b & c) | (b & d) | (c & d), 0x8f1b_bcdc),
                _ => (b ^ c ^ d, 0xca62_c1d6u32),
            };
            let next = a.rotate_left(5).wrapping_add(mixed).wrapping_add(e).wrapping_add(constant).wrapping_add(*word);
            (e, d, c, b, a) = (d, c, b.rotate_left(30), a, next);
        }
        for (held, value) in state.iter_mut().zip([a, b, c, d, e]) {
            *held = held.wrapping_add(value);
        }
    }
    let mut out = [0; 20];
    for (bytes, word) in out.chunks_exact_mut(4).zip(state) {
        bytes.copy_from_slice(&word.to_be_bytes());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::store::Control;

    #[test]
    fn a_store_older_than_the_timeline_goes_back() {
        let conn = rusqlite::Connection::open_in_memory().unwrap();
        let control = Control::after(1000);
        conn.execute_batch("CREATE TABLE txns(txn_id); CREATE TABLE collections(item_key_scheme)").unwrap();
        assert_eq!(current_schema(&Reads::new(&conn, &control)), Err(UNPROVED));
        conn.execute_batch("ALTER TABLE txns ADD COLUMN timeline_version").unwrap();
        assert_eq!(current_schema(&Reads::new(&conn, &control)), Ok(()));
    }

    #[test]
    fn a_saved_view_names_only_registered_values() {
        let filter = |value: Y| {
            let entry = |name: &str, value: Y| (name.to_owned(), value);
            Y::Map(vec![entry("filters", Y::Seq(vec![Y::Map(vec![
                entry("column", Y::Str("stage".into())), entry("op", Y::Str("in".into())), entry("value", value),
            ])]))])
        };
        let known = |fields: &str| BTreeMap::from([(fields.to_owned(), vec!["next".to_owned()])]);
        assert!(asks_registered(&filter(Y::Str("next".into())), &known("stage")));
        assert!(asks_registered(&filter(Y::Seq(vec![Y::Str("next".into())])), &known("stage")));
        assert!(asks_registered(&filter(Y::Str("other".into())), &known("area")));
        assert!(!asks_registered(&filter(Y::Str("other".into())), &known("stage")));
        assert!(!asks_registered(&filter(Y::Seq(vec![Y::Str("next".into()), Y::Null])), &known("stage")));
    }

    #[test]
    fn a_key_that_was_derived_is_pythons_uuid() {
        // `hashlib.sha1` and `uuid.uuid5`.
        assert_eq!(sha256::hex(&sha1(b"abc")), "a9993e364706816aba3e25717850c26c9cd0d89d");
        for (length, digest) in [(55, "c1c8bbdc22796e28c0e15163d20899b65621d65a"), (56, "c2db330f6083854c99d4b5bfb6e8f29f201be699"), (64, "0098ba824b5c16427bd7a1122a5a442a25ec644d"), (200, "e61cfffe0d9195a525fc6cf06ca2d77119c24a40")] {
            assert_eq!(sha256::hex(&sha1(&vec![b'a'; length])), digest, "{length}");
        }
        assert_eq!(derived_key("00000000-0000-4000-8000-000000000001", "[1,[[\"tool\",\"S\u{e4}ge\"]]]"), "dcd8d593-bebb-5882-8b4f-a8e1207915be");
    }

    #[test]
    fn a_moment_of_a_natural_key_reads_as_python_writes_it() {
        for (text, shown) in [
            ("2026-03-07T09:00:00Z", "2026-03-07T09:00:00+00:00"),
            ("2026-03-07 09:00:00.120-05:30", "2026-03-07T09:00:00.120000-05:30"),
            ("2026-03-07T09:00:00.000", "2026-03-07T09:00:00"),
        ] {
            assert_eq!(iso_moment(text).as_deref(), Some(shown), "{text}");
        }
        for text in ["2026-03-07", "2026-03-07T09:00", "2026-03-07T24:00:00Z", "2026-02-30T09:00:00", "2026-03-07T09:00:00.1Z",
                     "2026-03-07t09:00:00Z", "2026-03-07T09:00:00+02", "\u{e9}026-03-07T09:00:00Z", ""] {
            assert_eq!(iso_moment(text), None, "{text}");
        }
    }

    #[test]
    fn a_position_is_the_moment_of_the_commit_and_its_number() {
        let version = version_id("2026-03-07T09:00:00Z", 12, "0a1b2c3d4e").unwrap();
        assert_eq!(version, "20260307T090000000012Z-0a1b2c3d");
        assert!(position(&version));
        let hashed = version_id("2026-03-07T09:00:00Z", 12, "none").unwrap();
        assert_eq!(hashed, format!("20260307T090000000012Z-{}", &sha256::hex_digest(b"none")[..8]));
        for other in ["", "20260307T090000000012Z-0A1B2C3D", "20260307T090000000012Z-0a1b2c3d\n", "x"] {
            assert!(!position(other), "{other}");
        }
    }
}
