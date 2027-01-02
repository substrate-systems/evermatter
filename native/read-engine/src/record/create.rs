//! The first row of a collection that it makes itself (`record_memory._append_creating`).
//!
//! One commit holds two transactions: the create of a minimal collection, drafted from the row, and the append of the
//! row. The append is the ordinary one, on the collection as the turn just stored it. The commit also leaves the intent
//! that names the marker to come, and Python publishes the collection after it (`save_follow_create.py`).

use std::path::{Path, PathBuf};

use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{json, Map, Value};

use super::{
    append, chain, is_plain, is_reason, object, planned, revise, stated, tables, timeline, transition, values, verify, Asker,
    Rules, MAX_ROWS,
};
use crate::calendar;
use crate::derive::pyjson::{dumps, COMPACT, COMPACT_SORTED, DEFAULT};
use crate::derive::unicode::{casefold, class, is_alnum, is_mark, is_space, nfkc, split_space, strip, Class};
use crate::edge::text::recap::scalar as shown;
use crate::fold::{title_key, Unicode};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape, NameUnresolved, RegistrySkew, StoreClosed, StoreError};
use crate::read::canonical_uuid;
use crate::records::{from_value, header_text, Kind, Spec, State, PENDING_CREATE};
use crate::save::plan::{Plan, Rows, Turn};
use crate::save::terminal::dashed;
use crate::save::{Decision, Refusal, Request};
use crate::sha256::hex_digest;
use crate::yaml::{self, Y};

/// The most columns of a line that PyYAML writes without a break.
const WIDTH: usize = 80;
/// The longest name of a field here. Python takes a longer one.
const MAX_NAME: usize = 64;
const SECOND: i64 = 1_000_000_000;

/// `state.create` of the frame (`save_state_create.py`). None where only Python can make the collection.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Facts {
    /// Whether the owner lets an agent start a collection unasked.
    is_silent: bool,
    /// When the activity log says that a collection of files was started so.
    made: Vec<String>,
    bounds: Bounds,
    names: Names,
    /// The path of a manifest, before and after the name of its folder.
    path: (String, String),
    /// The manifest and the page that shows it: before the id, up to the title, and up to the natural key.
    text: [String; 3],
    view: [String; 3],
    /// The field of a page that says which version of which store it shows.
    stamp: String,
    /// The type of the new collection, and every type that ships, as the store must hold it.
    #[serde(rename = "type")]
    of: Type,
    types: Vec<Shipped>,
    marker: Marker,
    /// The manifest and the rows' place of each collection that is kept in files.
    files: Vec<(String, String)>,
    /// The key of `store_meta` that says that the replica cannot be published.
    held: String,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Bounds {
    fields: usize,
    creates: i64,
    window_seconds: i64,
    entries: usize,
}

/// What `vault.sanitize_title_filename` goes by.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Names {
    reserved: String,
    devices: Vec<String>,
    max_length: usize,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Type {
    name: String,
    version: i64,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Shipped {
    name: String,
    version: i64,
    text_hash: String,
    declaration_hash: String,
}

/// The file that names the collections of the store, and what it will hold beside the new one.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Marker {
    path: String,
    text: String,
    target: Value,
    entry: Value,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Call {
    collection: String,
    item: Map<String, Value>,
    why: String,
    body: Option<String>,
    new_collection: Declared,
    #[serde(default, rename = "hold")]
    _hold: Option<bool>,
    #[serde(default, rename = "effective_at")]
    _effective_at: Option<String>,
    #[serde(rename = "detail")]
    _detail: Option<crate::save::wire::Detail>,
    held: Option<String>,
    options: Option<super::append::Options>,
    sensitivity: Option<Vec<String>>,
}

/// A reference to another collection is Python's.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Declared {
    natural_key: Vec<String>,
    references: Option<std::collections::BTreeMap<String, Value>>,
}

pub fn is_asked(request: &Request) -> bool {
    request.args.get("new_collection").is_some_and(|declared| !declared.is_null())
}

pub fn record(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    let call: Call = serde_json::from_value(request.args.clone()).map_err(|_| back(ArgsUnported))?;
    let names = &call.new_collection.natural_key;
    let is_key = !names.is_empty() && names.iter().enumerate().all(|(at, name)| !name.is_empty() && !names[..at].contains(name));
    require(call.held.is_none() && call.options.is_none() && call.sensitivity.is_none() && call.new_collection.references.is_none()
        && is_reason(&call.why) && is_key, ArgsUnported)?;
    require(is_plain(call.body.as_deref().unwrap_or_default()), ArgsUnported)?;
    let state = State::released(&request.state, &request.digests)?;
    let rules: Rules = stated(request, "record")?;
    request.agrees(rules.trail.leaves(store)?, "a registry or a manifest that the state was read from changed since")?;

    let title = strip(&call.collection).to_owned();
    require(is_title(&title, &state.ref_prefix), NameUnresolved)?;
    if is_taken(store, &title, state.file_titles()?, request)? {
        // Python drops the declaration for a title that names a collection.
        let mut plan = append::record(&plain(request, &request.args, None)?, store)?.plan(request);
        made(&mut plan, J::Null);
        return Ok(Decision::Commit(Box::new(plan)));
    }
    if super::keeps_shapes(store)? {
        return Err(Refusal::ShapeHistory);
    }
    // A path or a page that is retired may hide what is there from the caller.
    let retired = request.state.get("records").and_then(|records| records.get("tombstones"));
    require(retired.and_then(Value::as_array).is_some_and(Vec::is_empty), NameUnresolved)?;
    let facts: Option<Facts> = stated(request, "create")?;
    let facts = facts.ok_or_else(|| back(StoreClosed))?;
    require(facts.is_silent, ArgsUnported)?;
    let draft = Draft::of(request, call, title, facts, rules)?;
    draft.is_free(store)?;
    draft.has_room(store, request.given.at_ns)?;
    Ok(Decision::Commit(Box::new(draft.plan(request))))
}

/// Tell the door which collection the call made, or none: Python logs no write of a call that declares one.
fn made(plan: &mut Plan, id: J) {
    if let Some(J::Obj(saved)) = plan.intents.last_mut() {
        saved.push(("collection_made".to_owned(), id));
    }
}

/// Whether a text can only be the title of a collection (`collection_refs.names_a_manifest`).
fn is_title(title: &str, ref_prefix: &str) -> bool {
    !title.is_empty() && !title.starts_with(ref_prefix) && !title.contains(['/', '\\']) && !title.ends_with(".md")
        && !canonical_uuid(title) && title.chars().filter(char::is_ascii_hexdigit).count() != 32
}

/// Whether the store has a collection of this title that a row can go to.
fn is_taken(store: &Connection, title: &str, files: &[String], request: &Request) -> Result<bool, Refusal> {
    let key = title_key(title).ok_or_else(|| back(NameUnresolved))?;
    require(!files.contains(&key), NameUnresolved)?;
    let facts: Option<Facts> = stated(request, "create")?;
    let mut held = store.prepare(
        "SELECT c.type_name,m.manifest_text FROM collections c JOIN collection_manifests m \
         ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version",
    )?;
    let mut held = held.query([])?;
    let control = request.control();
    let mut found = false;
    while let Some(row) = held.next()? {
        let (name, manifest): (String, String) = (row.get(0)?, row.get(1)?);
        let title = header_text(&manifest, "title", &control).and_then(|title| title_key(&title));
        if title.ok_or_else(|| back(NameUnresolved))? == key {
            // Python says of a collection of another type that it is one.
            require(facts.as_ref().is_none_or(|facts| facts.of.name == name), NameUnresolved)?;
            found = true;
        }
    }
    Ok(found)
}

/// The call as an ordinary append of the row, to the collection that `made` names by its id and its path.
fn plain(request: &Request, args: &Value, made: Option<(&str, &str, Vec<String>)>) -> Result<Request, Refusal> {
    let (mut args, mut state) = (args.clone(), request.state.clone());
    let given = &request.given;
    let mut ids = given.ids.clone();
    let broken = || back(StoreError);
    let args_of = args.as_object_mut().ok_or_else(broken)?;
    args_of.remove("new_collection");
    if let Some((id, path, left)) = made {
        args_of.insert("collection".to_owned(), json!(path));
        let admitted = state.get_mut("records").and_then(|records| records.get_mut("admitted"));
        admitted.and_then(Value::as_array_mut).ok_or_else(broken)?.push(json!(id));
        ids = left;
    }
    // The append reads the call, the state and what is given. The store is the connection that it runs on.
    serde_json::from_value(json!({
        "id": request.id, "token": request.token.as_str(), "command": "add_record", "args": args, "state": state,
        "budget_ms": request.budget_ms,
        "digests": {"governance": request.digests.governance, "due_state": null, "access": null, "registry": null, "connector_boundary": null},
        "principal": {"kind": "owner", "is_owner": true, "hash": "", "unrestricted": true, "ceiling": null},
        "store": {
            "root": request.store.root, "store_id": request.store.store_id, "instance_id": request.store.instance_id,
            "gate": {"lock": request.store.gate.lock, "state": request.store.gate.state}, "files": {},
        },
        "given": {
            "at_ns": given.at_ns, "turn_ns": given.turn_ns, "day": given.day, "release": given.release,
            "audience": given.audience, "surface": given.surface, "request_id": given.request_id,
            "receipt_id": given.receipt_id, "idempotency_key": given.idempotency_key, "ids": ids,
        },
    }))
    .map_err(|_| broken())
}

/// The collection as the row declares it.
struct Draft {
    facts: Facts,
    vault: PathBuf,
    id: String,
    title: String,
    /// The folder of the collection, its manifest and the place of its rows.
    folder: String,
    manifest: String,
    source: String,
    natural_key: Vec<String>,
    fields: Vec<(String, Kind)>,
    text: String,
    hash: String,
    why: String,
    request_id: String,
    actor: String,
    transition: String,
    basis: String,
    token: String,
    append: Request,
}

impl Draft {
    fn of(request: &Request, call: Call, title: String, facts: Facts, rules: Rules) -> Result<Draft, Refusal> {
        let unicode = Unicode::named(&rules.unicode).ok_or_else(|| back(RegistrySkew))?;
        let order: Vec<String> = stated(request, "fields_in_order").map_err(|_| back(ArgsUnported))?;
        let is_whole = order.len() == call.item.len() && order.iter().all(|name| call.item.contains_key(name));
        require(is_whole, ArgsUnported)?;
        let natural_key = call.new_collection.natural_key;
        let mut fields = Vec::new();
        let mut given = Vec::new();
        for name in order {
            require(fields.iter().all(|(other, _)| *other != name), ArgsUnported)?;
            let value = from_value(&call.item[&name]).ok_or_else(|| back(ArgsUnported))?;
            fields.push((name.clone(), kind(&value).ok_or_else(|| back(ArgsUnported))?));
            given.push((name, value));
        }
        for name in &natural_key {
            if fields.iter().all(|(other, _)| other != name) {
                fields.push((name.clone(), Kind::String));
            }
        }
        require(fields.len() <= facts.bounds.fields, ArgsUnported)?;
        let reserved = stated::<revise::Rules>(request, "fields")?.reserved;
        for (at, (name, _)) in fields.iter().enumerate() {
            let folded = casefold(name);
            let is_twin = fields[..at].iter().any(|(other, _)| casefold(other) == folded);
            let is_kept = rules.excluded.contains(&folded) || reserved.contains(name);
            require(is_field(name) && !is_twin && !is_kept, ArgsUnported)?;
        }
        let specs = fields.iter().map(|(name, kind)| {
            let spec = json!({"type": type_name(*kind)?, "required": natural_key.contains(name)});
            Some((name.clone(), serde_json::from_value::<Spec>(spec).ok()?))
        });
        let specs = specs.collect::<Option<Vec<_>>>().ok_or_else(|| back(ArgsUnported))?;
        values::checked(&specs, given, false)?;

        let name = facts.names.folder(&title, unicode).ok_or_else(|| back(ArgsUnported))?;
        let manifest = format!("{}{name}{}", facts.path.0, facts.path.1);
        let folder = manifest.rsplit_once('/').ok_or_else(|| back(CollectionShape))?.0.to_owned();
        let mut ids = request.given.ids();
        let id = dashed(ids.take()?)?;
        let (transition, basis) = (transition(ids.take()?), dashed(ids.take()?)?);
        let mut left = Vec::new();
        while let Ok(id) = ids.take() {
            left.push(id.to_owned());
        }
        // It names a publication that is over when the page is written, so it has no place among the ids that stay.
        let token = left.pop().filter(|_| !left.is_empty()).ok_or(Refusal::NoIds)?;
        let line = scalar(&title, "title: ".len()).ok_or_else(|| back(ArgsUnported))?;
        let own = own_part(&natural_key, &fields).ok_or_else(|| back(ArgsUnported))?;
        let [before, between, after] = &facts.text;
        let text = format!("{before}{id}{between}{line}{after}{own}---\n");
        Ok(Draft {
            append: plain(request, &request.args, Some((&id, &manifest, left)))?,
            source: format!("{folder}/{}", source(after).ok_or_else(|| back(CollectionShape))?),
            hash: hex_digest(text.as_bytes()),
            vault: rules.vault,
            why: call.why,
            request_id: format!("{}:create", request.given.request_id),
            actor: request.given.audience.clone(),
            facts, id, title, folder, manifest, natural_key, fields, text, transition, basis, token,
        })
    }

    /// Whether nothing in the store or in the vault stands against the collection (`writer._create_collection`,
    /// `admission._prepare_new`).
    fn is_free(&self, conn: &Connection) -> Result<(), Refusal> {
        let has = |query: &str, bound: &[&str]| -> Result<bool, Refusal> {
            Ok(conn.query_row(&format!("SELECT EXISTS({query})"), rusqlite::params_from_iter(bound), |row| row.get(0))?)
        };
        require(!has(PENDING_CREATE, &[])?, StoreClosed)?;
        require(!has("SELECT 1 FROM store_meta WHERE key=?", &[&self.facts.held])?, StoreClosed)?;
        // Python answers a call that was served before.
        let row = &self.append.given.request_id;
        require(!has("SELECT 1 FROM txns WHERE request_id IN (?,?)", &[&self.request_id, row])?, ArgsUnported)?;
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
        let marker = std::fs::read(self.vault.join(&self.facts.marker.path)).map_err(|_| back(StoreClosed))?;
        require(marker == self.facts.marker.text.as_bytes(), StoreClosed)?;
        let store: String = conn.query_row("SELECT value FROM store_meta WHERE key='store_id'", [], |row| row.get(0))?;
        require(self.facts.marker.target.get("store_id").and_then(Value::as_str) == Some(&store), StoreClosed)?;
        self.is_apart(conn)?;
        self.is_absent()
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
        // Python reads the classes of such a page again once the collection is there (`owe_changed_collections`).
        let known = "SELECT EXISTS(SELECT 1 FROM sensitivity_items WHERE key>=?1||'/' AND key<?1||'0' AND retired=0)";
        let is_known = has_lineage(conn)? && conn.query_row(known, [&self.folder], |row| row.get(0))?;
        let is_shared = self.facts.files.iter().any(|(manifest, source)| {
            let (manifest, source) = (folded(manifest), folded(source));
            within(&manifest, &ours) || within(&source, &ours) || within(&ours, &source)
        });
        if is_queued || is_known || is_shared { Err(Refusal::PathHeld) } else { Ok(()) }
    }

    /// Whether the folder of the collection is still to be made, and no other name on its path differs from it only by
    /// its spelling (`records._assert_portable_absent`).
    fn is_absent(&self) -> Result<(), Refusal> {
        let mut at = self.vault.clone();
        let mut parts = self.folder.split('/').peekable();
        while let Some(part) = parts.next() {
            let is_folder = |at: &Path| at.symlink_metadata().is_ok_and(|found| found.is_dir());
            if !is_folder(&at) {
                return Err(Refusal::PathFailed);
            }
            let wanted = folded(part);
            let (mut is_there, mut has_twin) = (false, false);
            for (seen, entry) in std::fs::read_dir(&at).map_err(|_| Refusal::PathFailed)?.enumerate() {
                let entry = entry.map_err(|_| Refusal::PathFailed)?.file_name();
                let name = entry.to_str().ok_or(Refusal::PathFailed)?;
                if seen >= self.facts.bounds.entries {
                    return Err(Refusal::PathFailed);
                }
                is_there |= name == part;
                has_twin |= name != part && folded(name) == wanted;
            }
            match (is_there, has_twin) {
                (_, true) => return Err(Refusal::CaseTwin),
                (false, false) => return Ok(()),
                (true, false) if parts.peek().is_none() => return Err(Refusal::PathHeld),
                (true, false) => at.push(part),
            }
        }
        Err(Refusal::PathHeld)
    }

    /// `automatic_collection.require_daily_room`.
    fn has_room(&self, conn: &Connection, at_ns: i64) -> Result<(), Refusal> {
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

    fn plan(self, request: &Request) -> Plan {
        let id = J::str(&self.id);
        let rows = Rows {
            manifest: self.manifest.clone(),
            source: self.source.clone(),
            pages: vec![self.summary(), super::views::history(&self.manifest)],
        };
        let mut plan = planned(request, "append", rows, true, Box::new(move |tx, turn| self.commit(tx, turn)));
        made(&mut plan, id);
        plan
    }

    /// Store the collection, its first row and the intent, and give the answer of the call (`_created_reply`).
    fn commit(self, tx: &Connection, turn: &Turn) -> Result<J, Refusal> {
        if super::keeps_shapes(tx)? {
            return Err(Refusal::Conflict);
        }
        self.is_free(tx).and_then(|()| self.has_room(tx, turn.at_ns)).map_err(|_| Refusal::Conflict)?;
        let taken = "SELECT m.manifest_text FROM collections c JOIN collection_manifests m \
                     ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version LIMIT ?";
        let mut held = tx.prepare(taken)?;
        let held = held.query_map([MAX_ROWS as i64], |row| row.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
        let (key, control) = (title_key(&self.title), self.append.control());
        let title = |manifest: &String| header_text(manifest, "title", &control).and_then(|title| title_key(&title));
        if held.iter().any(|manifest| title(manifest) == key) {
            return Err(Refusal::Conflict);
        }
        let (txn, request_hash) = self.store(tx, &timeline::written(turn.at_ns))?;
        let row = append::record(&self.append, tx)?.commit(tx, turn, &Asker::of(&self.append))?;
        // No row can be added to a store that still has this.
        tx.execute(
            "INSERT INTO store_meta(key,value) VALUES('pending_collection_create',?)", [self.intent(txn, &request_hash)],
        )?;
        let J::Obj(mut reply) = row else { return Err(back(StoreError)) };
        // The pages of a collection that is not served yet are no news.
        reply.retain(|(name, _)| name != "warnings");
        let list = |names: Vec<&str>| J::Arr(names.into_iter().map(J::str).collect());
        reply.push(("automatic".to_owned(), J::Bool(true)));
        reply.push(("created_collection".to_owned(), J::obj([
            ("collection_id", J::str(&self.id)),
            ("title", J::str(&self.title)),
            ("manifest_path", J::str(&self.manifest)),
            ("natural_key", list(self.natural_key.iter().map(String::as_str).collect())),
            ("fields", list(self.fields.iter().map(|(name, _)| name.as_str()).collect())),
        ])));
        Ok(J::Obj(reply))
    }

    /// The transaction `create`: its number, and the hash of its request.
    fn store(&self, tx: &Connection, at: &str) -> Result<(i64, String), Refusal> {
        let last: Option<(i64, String)> = tx
            .query_row("SELECT commit_seq,store_head_hash FROM txns ORDER BY commit_seq DESC LIMIT 1", [], |row| {
                Ok((row.get(0)?, row.get(1)?))
            })
            .optional()?;
        let (seq, head) = last.ok_or_else(|| back(StoreError))?;
        let meta = |key: &str| tx.query_row("SELECT value FROM store_meta WHERE key=?", [key], |row| row.get::<_, String>(0));
        require(meta("commit_seq")? == seq.to_string() && meta("store_head_hash")? == head, StoreError)?;
        let txn: i64 = tx.query_row("SELECT COALESCE(MAX(txn_id),0)+1 FROM txns", [], |row| row.get(0))?;
        let request_hash = chain::request("create", &self.manifest, J::obj([
            ("manifest_text", J::str(&self.text)), ("why", J::str(&self.why)), ("scaffold", J::Bool(true)),
            ("automatic", J::Bool(true)),
        ]));
        let event = J::obj([
            ("transition_id", J::str(&self.transition)),
            ("collection_id", J::str(&self.id)),
            ("operation", J::str("create")),
            ("generation_before", J::Int(0)),
            ("generation_after", J::Int(1)),
            ("manifest_version_before", J::Null),
            ("manifest_version_after", J::Int(1)),
            ("manifest_hash", J::str(&self.hash)),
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
        let none = || J::Arr(Vec::new());
        let governance = J::obj([("classes", none()), ("projects", none()), ("tags", none())]).canonical();
        let key = J::Arr(self.natural_key.iter().map(J::str).collect());
        let schema = J::obj([("fields", self.schema()), ("natural_key", key.clone())]);
        tx.execute(
            "INSERT INTO collection_manifests(collection_id,manifest_version,manifest_text,manifest_hash,schema_json,\
             natural_key_json,txn_id,governance_json) VALUES(?,1,?,?,?,?,?,?)",
            params![self.id, self.text, self.hash, schema.canonical(), key.canonical(), txn, governance],
        )?;
        tables::create(tx, &self.id, &kinds, &self.basis)?;
        self.queue(tx, &governance)?;
        // Which links and which page name the rows, for the rules of who may see them (`sensitivity_lineage`).
        if has_lineage(tx)? {
            let links = dumps(&J::Arr(vec![none(), J::str(&self.manifest)]), DEFAULT);
            tx.execute(
                "INSERT INTO store_meta(key,value) VALUES(?,?)",
                [format!("sensitivity_links:{}", self.id), format!("1:{}", hex_digest(links.as_bytes()))],
            )?;
        }
        let affected = [self.manifest.clone(), self.summary(), self.source.clone()];
        let receipt = object(vec![
            ("_record_receipt", J::str("exomem.records-mutation")),
            ("receipt_version", J::Int(1)),
            ("operation", J::str("create")),
            ("collection_id", J::str(&self.id)),
            ("item_key", J::Null),
            ("before_item_hash", J::Null),
            ("after_item_hash", J::Null),
            ("before_container_hash", J::Null),
            ("after_container_hash", J::Str(chain::container(&self.id, 1, &event))),
            ("affected_paths", J::Arr(affected.into_iter().map(J::Str).collect())),
            ("payload_hash", J::Null),
            ("outcome", J::str("committed")),
            ("audit_correlation", J::str(&self.transition)),
            ("automatic", J::Bool(true)),
        ]);
        tx.execute(
            "INSERT INTO txns(txn_id,transition_id,collection_id,operation,generation_before,generation_after,\
             manifest_version_before,manifest_version_after,actor,why,request_id,request_hash,receipt_json,committed_at,\
             prev_event_hash,event_hash,commit_seq,store_head_hash,timeline_version,profile_operation,event_version) \
             VALUES(?,?,?,'create',0,1,NULL,1,?,?,?,?,?,?,NULL,?,?,?,NULL,NULL,1)",
            params![
                txn, self.transition, self.id, self.actor, self.why, self.request_id, request_hash, receipt.canonical(), at,
                event, seq + 1, next,
            ],
        )?;
        verify::manifest(tx, &self.id)?;
        Ok((txn, request_hash))
    }

    /// `item_schema.fields` as the store keeps it.
    fn schema(&self) -> J {
        J::Obj(self.fields.iter().map(|(name, kind)| {
            let mut spec = vec![("type", J::str(type_name(*kind).unwrap_or_default()))];
            if self.natural_key.contains(name) {
                spec.push(("required", J::Bool(true)));
            }
            (name.clone(), object(spec))
        }).collect())
    }

    fn summary(&self) -> String {
        format!("{}/_summary.md", self.source)
    }

    /// Queue the page of the manifest as it will be rendered, and the page of the rows (`writer._pending`).
    fn queue(&self, tx: &Connection, governance: &str) -> Result<(), Refusal> {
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
                ("governance_json", J::str(governance)),
            ])),
        ]);
        let queue = "INSERT INTO projection_state(path,collection_id,row_id,kind,pending_row_version,pending_sha256,state,\
                     install_json) VALUES(?,?,NULL,?,1,?,'pending',?)";
        tx.execute(queue, params![self.manifest, self.id, "manifest", sha256, dumps(&install, COMPACT)])?;
        tx.execute(queue, params![self.summary(), self.id, "summary", None::<String>, None::<String>])?;
        Ok(())
    }

    /// `views.manifest_view`: the page that shows the manifest.
    fn view(&self, tx: &Connection) -> Result<String, Refusal> {
        let meta = |key: &str| tx.query_row("SELECT value FROM store_meta WHERE key=?", [key], |row| row.get::<_, String>(0));
        let (store, instance) = (meta("store_id")?, meta("instance_id")?);
        let written = |text: &str| scalar(text, 0).ok_or_else(|| back(ArgsUnported));
        let [before, between, after] = &self.facts.view;
        let (id, title) = (&self.id, shown(&self.title).ok_or_else(|| back(ArgsUnported))?);
        let own = own_part(&self.natural_key, &self.fields).ok_or_else(|| back(ArgsUnported))?;
        let (stamp, hash) = (&self.facts.stamp, self.hash.get(..12).ok_or_else(|| back(StoreError))?);
        let (store, instance, hash) = (written(&store)?, written(&instance)?, written(hash)?);
        Ok(format!(
            "{before}{id}{between}{title}{after}{own}{stamp}:\n  s: {store}\n  i: {instance}\n  v: 1\n  h: {hash}\n---\n"
        ))
    }

    /// `store_meta.pending_collection_create`: the create that Python finishes, with the marker that names it then
    /// (`admission._CreateAdmission.record`).
    fn intent(&self, txn: i64, request_hash: &str) -> String {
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
            ("request_hash", J::str(request_hash)),
            ("collection_id", J::str(&self.id)),
            ("manifest_path", J::str(&self.manifest)),
            ("source_path", J::str(&self.source)),
            ("txn_id", J::Int(txn)),
            ("expected_marker", J::str(&marker.text)),
            ("target_marker", J::Str(target)),
        ]);
        dumps(&intent, COMPACT_SORTED)
    }
}

/// `automatic_collection._field_type`, for a value that says its type.
fn kind(value: &J) -> Option<Kind> {
    match value {
        J::Bool(_) => Some(Kind::Boolean),
        J::Int(_) | J::Float(_) => Some(Kind::Number),
        J::Str(text) if calendar::iso_date(text).is_some_and(|day| day.iso() == *text) => Some(Kind::Date),
        J::Str(_) => Some(Kind::String),
        J::Null | J::Big(_) | J::Arr(_) | J::Obj(_) => None,
    }
}

fn type_name(kind: Kind) -> Option<&'static str> {
    match kind {
        Kind::Boolean => Some("boolean"),
        Kind::Number => Some("number"),
        Kind::Date => Some("date"),
        Kind::String => Some("string"),
        _ => None,
    }
}

/// Whether a name of a field is written alike with and without `allow_unicode`.
fn is_field(name: &str) -> bool {
    let is_edge = |letter: Option<char>| letter.is_some_and(|letter| letter.is_ascii_alphanumeric() || letter == '_');
    name.len() <= MAX_NAME && is_edge(name.chars().next()) && is_edge(name.chars().last())
        && name.chars().all(|letter| letter.is_ascii_alphanumeric() || matches!(letter, '_' | '-' | ' '))
}

/// The part of the manifest that the row declares, as `yaml.safe_dump` writes it below `item_schema`.
fn own_part(natural_key: &[String], fields: &[(String, Kind)]) -> Option<String> {
    let mut text = "  natural_key:\n".to_owned();
    for name in natural_key {
        text += &format!("  - {}\n", scalar(name, 4)?);
    }
    text += "  fields:\n";
    for (name, kind) in fields {
        text += &format!("    {}:\n      type: {}\n", scalar(name, 4)?, type_name(*kind)?);
        if natural_key.contains(name) {
            text += "      required: true\n";
        }
    }
    Some(text)
}

/// The folder of the rows, from the manifest's own text of `storage.source`.
fn source(after: &str) -> Option<&str> {
    after.lines().find_map(|line| line.strip_prefix("  source: "))
}

/// Whether the store keeps the rules of who may see what (`sensitivity_lineage.owner_tables_present`).
fn has_lineage(conn: &Connection) -> rusqlite::Result<bool> {
    let owed = "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='sensitivity_owed')";
    conn.query_row(owed, [], |row| row.get(0))
}

fn folded(path: &str) -> String {
    casefold(&nfkc(path))
}

/// Whether Python and this engine agree on what a character is: no control, no format and no space but the plain one.
fn is_known(letter: char) -> bool {
    let is_mark_of_text = |letter| {
        matches!(letter, '\u{a1}'..='\u{ac}' | '\u{ae}'..='\u{bf}' | '\u{2010}'..='\u{2027}' | '\u{2030}'..='\u{205e}'
            | '\u{3001}'..='\u{3003}' | '\u{3008}'..='\u{3011}' | '\u{3014}'..='\u{301f}' | '\u{30fb}')
    };
    (' '..='~').contains(&letter)
        || (!letter.is_ascii() && (is_alnum(letter) || is_mark(letter) || class(letter) == Class::Symbol || is_mark_of_text(letter)))
}

impl Names {
    /// `vault.sanitize_title_filename`, for a title that it neither cuts nor takes a hidden character from.
    fn folder(&self, title: &str, unicode: Unicode) -> Option<String> {
        if !title.chars().all(|letter| is_known(letter) && !unicode.predates(letter)) {
            return None;
        }
        let mut kept = String::new();
        for letter in nfkc(title).chars() {
            if is_space(letter) || self.reserved.contains(letter) {
                kept.push(' ');
            } else if is_known(letter) {
                kept.push(letter);
            } else {
                return None;
            }
        }
        let name = split_space(&nfkc(&kept)).collect::<Vec<_>>().join(" ");
        if name.chars().count() > self.max_length {
            return None;
        }
        let name = name.trim_end_matches(['.', ' ']);
        let stem = name.split('.').next()?.to_lowercase();
        // A folder that starts so is one of the vault's own, or hidden.
        let is_plain = !name.is_empty() && !name.starts_with(['_', '.']) && !self.devices.contains(&stem);
        is_plain.then(|| name.to_owned())
    }
}

/// A text as `yaml.safe_dump` with `allow_unicode` writes it after `before` columns: plain or in single quotes, on one
/// line. None for a text that needs another form.
fn scalar(text: &str, before: usize) -> Option<String> {
    let letters: Vec<char> = text.chars().collect();
    let is_edged = letters.first().is_none_or(|first| *first == ' ') || letters.last() == Some(&' ');
    if is_edged || !letters.iter().all(|letter| is_known(*letter)) {
        return None;
    }
    let ends = |at: Option<&char>| at.is_none_or(|letter| *letter == ' ');
    let is_indicator = |(at, letter): (usize, &char)| {
        let is_followed = ends(letters.get(at + 1));
        if at == 0 {
            "#,[]{}&*!|>'\"%@`".contains(*letter) || (matches!(letter, '?' | ':' | '-') && is_followed)
        } else {
            (*letter == ':' && is_followed) || (*letter == '#' && letters[at - 1] == ' ')
        }
    };
    let is_text = match yaml::resolve(text) {
        Ok(Y::Str(_)) => true,
        Ok(_) => false,
        Err(_) => return None,
    };
    let has_indicator = text.starts_with("---") || text.starts_with("...") || letters.iter().enumerate().any(is_indicator);
    let written = if is_text && !has_indicator { text.to_owned() } else { format!("'{}'", text.replace('\'', "''")) };
    (before + written.chars().count() <= WIDTH).then_some(written)
}

/// A proof's way in. `native/test_record_create.py` records what Python stores for each call, as
/// `native/test_record_saves.py` does, and gives the titles whose forms it compares.
#[cfg(test)]
mod proof {
    use super::*;
    use crate::derive::pyjson::UNICODE_COMPACT;
    use crate::save::plan::Committed;

    fn folder() -> PathBuf {
        PathBuf::from(std::env::var_os("EVERMATTER_RECORD_CAPTURES").expect("the folder of captures"))
    }

    fn read(path: &Path) -> Value {
        serde_json::from_slice(&std::fs::read(path).expect("the file")).expect("the file is JSON")
    }

    fn saved(capture: &Path) -> Result<J, Refusal> {
        let call = read(capture);
        let mut store = Connection::open(capture.with_extension("sqlite"))?;
        store.execute_batch("PRAGMA foreign_keys = ON; PRAGMA recursive_triggers = ON;")?;
        let mut given = call["given"].clone();
        given["turn_ns"] = Value::Null;
        let request: Request = serde_json::from_value(json!({
            "id": "s1", "token": "0188c4a0b0007abc8def012345678901", "command": "add_record", "args": call["args"],
            "digests": {"due_state": null, "governance": "g", "access": null, "registry": null, "connector_boundary": null},
            "budget_ms": 60_000, "state": call["state"], "given": given,
            "principal": {"kind": "owner", "is_owner": true, "hash": "owner", "unrestricted": true, "ceiling": null},
            "store": {"root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {}},
        })).expect("the capture gives a request");
        let Decision::Commit(plan) = super::super::add_record(&request, &store)? else { panic!("no plan") };
        assert!(plan.writes.is_empty() && plan.derived.is_none() && plan.meta.is_empty() && !plan.collection_free);
        if let Some(change) = call["between"].as_str() {
            store.execute_batch(change).expect("the change of another writer");
        }
        if let Some(made) = call["folder_between"].as_str() {
            std::fs::create_dir_all(made).expect("the folder of another writer");
        }
        let turn = Turn { revision: 0, at_ns: call["given"]["at_ns"].as_i64().expect("a clock") };
        let tx = store.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let records = plan.records.expect("a row").run(&tx, &turn)?;
        tx.commit()?;
        let terminal = (plan.finish)(&Committed { revision: 0, records });
        Ok(J::obj([("terminal", terminal), ("intents", J::Arr(plan.intents))]))
    }

    #[test]
    #[ignore = "native/test_record_create.py records the calls and runs it"]
    fn save_the_captures() {
        let captures = std::fs::read_dir(folder()).expect("the folder").map(|entry| entry.expect("an entry").path());
        for capture in captures.filter(|path| path.extension().is_some_and(|end| end == "json")) {
            eprintln!("{}", capture.display());
            let made = saved(&capture).unwrap_or_else(|refusal| J::obj([("refused", J::str(refusal.as_str()))]));
            std::fs::write(capture.with_extension("made"), dumps(&made, UNICODE_COMPACT)).expect("the answer is written");
        }
    }

    /// Of each title: the name of its folder and its two spellings, or null for one that goes back to Python.
    #[test]
    #[ignore = "native/test_record_create.py gives the titles and runs it"]
    fn spell_the_titles() {
        let given = read(&folder().join("titles.in"));
        let names: Names = serde_json::from_value(given["names"].clone()).expect("the rules of a name");
        let unicode = Unicode::named(given["unicode"].as_str().expect("a version")).expect("a version that is known");
        let titles = given["titles"].as_array().expect("titles").iter().map(|title| {
            let title = title.as_str().expect("a title");
            let spelled = || {
                Some(J::Arr(vec![
                    J::Str(names.folder(title, unicode)?), J::Str(scalar(title, "title: ".len())?), J::Str(shown(title)?),
                ]))
            };
            spelled().unwrap_or(J::Null)
        });
        std::fs::write(folder().join("titles.out"), dumps(&J::Arr(titles.collect()), UNICODE_COMPACT)).expect("the forms");
    }
}
