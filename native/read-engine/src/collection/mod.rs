//! `record_memory` and `plan_memory` with the action `inspect` and a `collection`: what the vault owner is told of one
//! collection that the store keeps in the summary view mode. Python's path is `collection_store.preview.dispatch` ->
//! `CollectionWriter.inspect_collection` -> `_inspect_collection`. An agent takes the guards of a later save from this
//! reply, so what this port cannot read as Python does goes back by name, and Python serves it.
//!
//! The members come in the order in which Python's `payload` grows. What the store does not hold comes in the
//! `collection` part of the request's state (`read_engine_collection_state.collection_frame_state`), each value from
//! the function or the constant that Python's own inspection reads.

mod contract;
mod coverage;
mod linked;
mod proof;

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{Map, Value};
use unicode_normalization::UnicodeNormalization;

use crate::fold;
use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read;
use crate::records::{self, Name, PENDING_CREATE};
use crate::sha256;
use crate::store::{Control, Window, STORE_FILE};
use crate::yaml::{self, Y};
use contract::Contract;

/// The proofs of this process. They are kept by the identity of the store, not by the request.
static PROOFS: proof::Proofs = proof::Proofs::new();

/// The `collection` part of a request's state.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct State {
    /// The profile of the tool that was called (`facade_profile`).
    profile: String,
    /// `collection_profiles.RECORDS_PROFILE.name`, whose collections alone are compared with pages and list their
    /// indexes of the timeline.
    compared: String,
    /// The collections that the store owns, by id (`ownership.current`).
    admitted: Vec<String>,
    /// Governance releases every row of every collection to this caller, but for `tombstones`.
    released: bool,
    /// The tombstoned identities, case-folded. Null when Python cannot read them.
    tombstones: Option<Vec<String>>,
    /// The keys (`vault.title_key`) of the collections of this profile that are files, which the store does not list.
    file_titles: Vec<String>,
    /// Saves of the caller's own login that were still queued when the door stopped waiting for them.
    pending_saves: usize,
    /// `mutation_terminal.CONTROL_OPERATIONS`.
    controls: Vec<String>,
    /// `structured_collections._CLAIM_LISTS`, in the order of the worker's own process.
    claim_lists: Vec<String>,
    /// `structured_collections.PER_ITEM_RECIPES`.
    recipes: Vec<String>,
    /// The diagnostic of the recipes that a manifest of this view mode carries for nothing, by their names joined with a
    /// comma (`structured_collections.ignored_recipes_diagnostic`).
    ignored: BTreeMap<String, Finding>,
    limits: Limits,
    forms: linked::Forms,
    /// `summary.capacity()` as compact JSON text, which keeps the order of its keys.
    capacity: String,
    /// The same for the members that say why a coverage is unknown, by their reason.
    unknown: BTreeMap<String, String>,
    /// The same for `field_release_basis.release`.
    release: String,
    /// What waits for a row, as Python counted it. None where the caller names no collection that Python finds.
    observations: Option<coverage::Observations>,
    /// The reply to `describe`, rendered for this call alone.
    describe: Option<String>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    /// The most diagnostics of a reply.
    diagnostics: usize,
    /// `record_governance._HELD_REFERENCE_LIMIT` and `_OBSERVATION_REFERENCE_LIMIT`.
    held: usize,
    observations: usize,
    /// `reference_index.INBOUND_LIMIT`.
    inbound: usize,
    /// The longest reply that the closed contract of a plan lets pass, in bytes.
    plan_bytes: usize,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Finding {
    code: String,
    reason: String,
}

impl Finding {
    fn shown(&self) -> J {
        finding(&self.code, &self.reason)
    }
}

/// One entry of `diagnostics`.
fn finding(code: &str, reason: &str) -> J {
    J::obj([("code", J::str(code)), ("reason", J::str(reason))])
}

pub struct Admitted {
    read: read::State,
    state: State,
    asked: Asked,
}

enum Asked {
    Describe(J),
    Inspect(Name),
}

/// The decisions that read no store.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &["mcp"])?;
    let state: State = request
        .state
        .get("collection")
        .and_then(|sent| State::deserialize(sent).ok())
        .ok_or(Reason::BadFrame)?;
    if state.pending_saves > 0 {
        return Err(Reason::SavesPending);
    }
    if !read.vault.store_mode {
        return Err(Reason::FileMode);
    }
    if !read.vault.held_fs {
        return Err(Reason::HeldFs);
    }
    if !state.released || request.digests.governance.is_none() {
        return Err(Reason::Governance);
    }
    read::governance_inert(&read.vault)?;
    let args = request.args.as_object().ok_or(Reason::ArgsUnported)?;
    let asked = asked(args, &state, &read.names.ref_prefix)?;
    Ok(Admitted { read, state, asked })
}

/// What the call asks. An argument that this port does not know can make Python refuse the call.
fn asked(args: &Map<String, Value>, state: &State, ref_prefix: &str) -> Result<Asked, Reason> {
    let given = |known: &[&str]| args.iter().all(|(name, value)| value.is_null() || known.contains(&name.as_str()));
    match args.get("action").and_then(Value::as_str) {
        Some("inspect") if given(&["action", "collection"]) => {
            let named = args.get("collection").and_then(Value::as_str).ok_or(Reason::ArgsUnported)?;
            let named = records::name(named, ref_prefix)?;
            if matches!(&named, Name::Path(path) if !plain_path(path)) {
                return Err(Reason::NameUnresolved);
            }
            Ok(Asked::Inspect(named))
        }
        Some("describe") if given(&["action"]) => {
            let text = state.describe.as_deref().ok_or(Reason::NotPorted)?;
            J::from_compact(text).map(Asked::Describe).ok_or(Reason::BadFrame)
        }
        Some(_) => Err(Reason::NotPorted),
        None => Err(Reason::ArgsUnported),
    }
}

/// Whether Python reads this path as it is written (`structured_collections._reference_key`).
fn plain_path(path: &str) -> bool {
    path.nfc().eq(path.chars())
        && !path.contains(['\\', '%', ':'])
        && !path.contains(char::is_control)
        && path.split('/').all(|part| !part.is_empty() && !matches!(part, "." | "..") && part.trim() == part)
}

/// Serve the admitted call inside its window.
pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    let revision = window.commit_seq;
    let (reply, records) = match &admitted.asked {
        Asked::Describe(text) => (text.clone(), Vec::new()),
        Asked::Inspect(named) => {
            let store: proof::Identity = (
                request.store.place(Path::new(STORE_FILE)),
                request.store.store_id.clone(),
                request.store.instance_id.clone(),
            );
            let conn = window.read(Path::new(STORE_FILE))?;
            let inspection = Inspection {
                conn,
                control: &control,
                read: &admitted.read,
                state: &admitted.state,
                revision,
                decided: BTreeMap::new(),
            };
            inspection.reply(named, &store)?
        }
    };
    // A policy or a tombstone that landed while the store was read would decide it anew.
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
        timings: Timings::default(),
    })
}

/// The collection as its row and its manifest state it.
struct Collection {
    id: String,
    path: String,
    source: String,
    generation: i64,
    audit_head: Option<String>,
    legacy_audit: Option<String>,
    manifest: String,
    manifest_hash: String,
    /// `types.CollectionType.kind`.
    kind: Option<String>,
}

/// One inspection on the store's connection.
struct Inspection<'a> {
    conn: &'a Connection,
    control: &'a Control,
    read: &'a read::State,
    state: &'a State,
    /// The store's last commit in this window.
    revision: Option<i64>,
    /// Each manifest that decides something in the reply, also one that is only counted, by its path, with the id and the
    /// revision of its collection. The door asks for the release of every one.
    decided: BTreeMap<String, (String, i64)>,
}

impl Inspection<'_> {
    fn failed(&self, _error: rusqlite::Error) -> Reason {
        self.control.refusal(Reason::StoreError)
    }

    /// The reason for a reading of a manifest that gave no answer.
    fn unread(&self) -> Reason {
        self.control.refusal(Reason::CollectionShape)
    }

    fn live(&self) -> Result<(), Reason> {
        self.control.stop_reason().map_or(Ok(()), Err)
    }

    fn exists(&self, sql: &str, bound: impl rusqlite::Params) -> Result<bool, Reason> {
        self.conn
            .query_row(&format!("SELECT EXISTS({sql})"), bound, |row| row.get(0))
            .map_err(|error| self.failed(error))
    }

    fn count(&self, table: &str, id: &str) -> Result<usize, Reason> {
        let count: i64 = self
            .conn
            .query_row(&format!("SELECT COUNT(*) FROM {table} WHERE collection_id=?"), [id], |row| row.get(0))
            .map_err(|error| self.failed(error))?;
        usize::try_from(count).map_err(|_| Reason::StoreError)
    }

    fn reply(mut self, named: &Name, store: &proof::Identity) -> Result<(J, Vec<Record>), Reason> {
        if self.exists(PENDING_CREATE, [])? {
            return Err(Reason::StoreClosed);
        }
        let collection = self.collection(named)?;
        self.untouched(&collection)?;
        self.decides(&collection.path, &collection.id, collection.generation);
        let proof = proof::Proof { conn: self.conn, control: self.control, controls: &self.state.controls };
        let proved = proof.verify(&PROOFS, store, &collection.id)?;
        // An audit that the collection brought with it has a status of its own (`history.audit`).
        if collection.legacy_audit.is_some() || (proved.generation, &proved.head) != (collection.generation, &collection.audit_head) {
            return Err(Reason::CollectionShape);
        }
        let payload = self.payload(&collection)?;
        let records = self
            .decided
            .iter()
            .map(|(path, (id, revision))| Record {
                path: path.clone(),
                unit: id.clone(),
                revision: *revision,
                fragment: String::new(),
                whole: false,
            })
            .collect();
        Ok((payload, records))
    }

    fn decides(&mut self, path: &str, id: &str, revision: i64) {
        self.decided.insert(path.to_owned(), (id.to_owned(), revision));
    }

    /// The collection that the caller names (`writer._collection`).
    fn collection(&self, named: &Name) -> Result<Collection, Reason> {
        let (by, value) = match named {
            Name::Id(id) => ("collection_id", id.clone()),
            Name::Path(path) => ("manifest_path", path.clone()),
            Name::Title(key) => ("collection_id", self.titled(key)?),
        };
        let found = self
            .conn
            .query_row(
                &format!(
                    "SELECT c.collection_id,c.manifest_path,c.source_path,c.generation,c.audit_head,\
                     c.legacy_audit_status,m.manifest_text,m.manifest_hash,json_extract(t.declaration_json,'$.kind'),\
                     c.view_mode='summary' AND c.layout='markdown-items' AND NOT c.derived \
                     FROM collections c JOIN collection_manifests m \
                     ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
                     JOIN collection_type_versions t ON t.name=c.type_name AND t.version=c.type_version WHERE c.{by}=?"
                ),
                [value],
                |row| {
                    let collection = Collection {
                        id: row.get(0)?,
                        path: row.get(1)?,
                        source: row.get(2)?,
                        generation: row.get(3)?,
                        audit_head: row.get(4)?,
                        legacy_audit: row.get(5)?,
                        manifest: row.get(6)?,
                        manifest_hash: row.get(7)?,
                        kind: row.get(8)?,
                    };
                    Ok((collection, row.get::<_, bool>(9)?))
                },
            )
            .optional()
            .map_err(|error| self.failed(error))?;
        let (collection, ported) = found.ok_or(Reason::NameUnresolved)?;
        if !self.state.admitted.contains(&collection.id) {
            return Err(Reason::StoreClosed);
        }
        if !ported || sha256::hex_digest(collection.manifest.as_bytes()) != collection.manifest_hash {
            return Err(Reason::CollectionShape);
        }
        Ok(collection)
    }

    /// The one collection of the tool's profile that carries the title (`collection_refs.resolve_collection`).
    fn titled(&self, key: &str) -> Result<String, Reason> {
        let mut statement = self
            .conn
            .prepare(
                "SELECT c.collection_id,m.manifest_text FROM collections c JOIN collection_manifests m \
                 ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version",
            )
            .map_err(|error| self.failed(error))?;
        let mut rows = statement.query([]).map_err(|error| self.failed(error))?;
        let mut found = None;
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            self.live()?;
            let read = || -> rusqlite::Result<(String, String)> { Ok((row.get(0)?, row.get(1)?)) };
            let (id, manifest) = read().map_err(|error| self.failed(error))?;
            let member = |name: &str| records::header_text(&manifest, name, self.control);
            let unresolved = || self.control.refusal(Reason::NameUnresolved);
            let title = member("title").and_then(|title| fold::title_key(&title)).ok_or_else(unresolved)?;
            if title != key || member("semantic_profile").ok_or_else(unresolved)? != self.state.profile {
                continue;
            }
            if found.replace(id).is_some() {
                return Err(Reason::NameUnresolved);
            }
        }
        found.filter(|_| !self.state.file_titles.iter().any(|title| title == key)).ok_or(Reason::NameUnresolved)
    }

    /// Whether every row of the collection is released alike (`governance._summary_policy_release`). A tombstone that
    /// could name the collection, its folder or a held row, which can have a path of its own, leaves it to Python.
    fn untouched(&self, collection: &Collection) -> Result<(), Reason> {
        let tombstones = self.state.tombstones.as_deref().ok_or(Reason::Governance)?;
        let folder = collection.path.rsplit_once('/').map_or("", |(folder, _)| folder);
        let open = tombstones.is_empty()
            || (links::untouched(tombstones, &collection.id, &[folder, &collection.source])
                && self.count("held_candidates", &collection.id)? == 0);
        if open { Ok(()) } else { Err(Reason::Governance) }
    }

    /// `_inspect_collection`, for a caller that nothing is withheld from.
    fn payload(&mut self, collection: &Collection) -> Result<J, Reason> {
        let contract = Contract::read(self, collection)?;
        let snapshot = records::token(&[
            "exomem-collection-generation:v1",
            &collection.id,
            &collection.generation.to_string(),
            collection.audit_head.as_deref().unwrap_or(""),
        ]);
        let views = self.pending(collection)?;
        let held = self.held(collection)?;
        let mut diagnostics = contract.diagnostics(self)?;
        let saved_views = self.saved_views(collection, &contract, &snapshot)?;
        diagnostics.extend(saved_views.stale);
        diagnostics.extend(saved_views.refused);
        if views > 0 {
            diagnostics.push(finding("PROJECTION_PENDING", "collection views are pending publication"));
        }
        for code in held.corrections.iter().collect::<BTreeSet<_>>() {
            diagnostics.push(finding(code, "held collection view correction"));
        }
        diagnostics.truncate(self.state.limits.diagnostics);
        // `typed_storage.migration_diagnostic`: Python tells the reason of a conversion that failed.
        if self.exists(
            "SELECT 1 FROM (SELECT state FROM typed_encoding_mappings WHERE collection_id=? \
             ORDER BY generation DESC LIMIT 1) WHERE state NOT IN ('ready','retired')",
            [&collection.id],
        )? {
            return Err(Reason::CollectionShape);
        }

        // A call of the plans' own tool for a plan has a closed set of members (`planning._project_inspection`).
        let intended = collection.kind.as_deref() == Some("intended") && self.state.profile != self.state.compared;
        if self.state.profile != self.state.compared && contract.profile != self.state.profile {
            return Err(Reason::ArgsUnported);
        }
        let mut payload = vec![("kind", J::str("collection")), ("report_only", J::Bool(true))];
        // A manifest that declares a reference went back when its fields were read, so none is left to resolve.
        payload.push(("references", J::Arr(Vec::new())));
        let links = self.links(collection, &contract)?;
        payload.extend(links.map(|links| ("links", links)));
        payload.push(("inbound", self.inbound(collection)?));
        payload.push(("contract", contract.shown(collection, !intended)));
        payload.push(("snapshot", J::str(snapshot.as_str())));
        let version = J::obj([
            ("path", J::str(collection.path.as_str())), ("hash", J::str(collection.manifest_hash.as_str())),
        ]);
        payload.push(("source_versions", J::Arr(vec![version])));
        payload.push(("diagnostics", J::Arr(diagnostics)));
        let status = if collection.audit_head.as_deref().is_some_and(|head| !head.is_empty()) { "ok" } else { "baseline" };
        payload.push(("audit", J::obj([("status", J::str(status)), ("gaps", J::Arr(Vec::new()))])));
        payload.push(("saved_views", saved_views.json));
        payload.push(("lifecycle_guards", J::obj([
            ("expected_manifest_hash", J::str(collection.manifest_hash.as_str())),
            // The guard of a later save is over the collection's own state, whatever the snapshot names.
            ("expected_container_hash", J::str(snapshot.as_str())),
        ])));
        if let Some(sql) = saved_views.sql {
            // The closed contract of a plan has no such member, so Python refuses the whole reply there.
            if intended {
                return Err(Reason::CollectionShape);
            }
            payload.push(("sql_views", sql));
        }
        payload.push(("capacity", J::from_compact(&self.state.capacity).ok_or(Reason::BadFrame)?));
        if intended {
            payload = self.plan(payload)?;
        } else {
            payload.push(("legacy", J::Null));
            payload.push(("coverage", self.coverage(collection, &contract, &held)?));
            payload.push(("projection", J::obj([
                ("pending_views", whole(views)), ("held_view_corrections", whole(held.corrections.len())),
            ])));
            if contract.profile == self.state.compared {
                payload.push(("timeline_indexes", self.timeline_indexes(collection, &contract)?));
            }
        }
        payload.push(("field_release_basis", contract.basis(self, collection)?));
        Ok(J::obj(payload))
    }

    /// `planning._project_inspection`: a closed set of members, in the order in which they came. Python refuses a longer reply.
    fn plan<'n>(&self, payload: Vec<(&'n str, J)>) -> Result<Vec<(&'n str, J)>, Reason> {
        const MEMBERS: [&str; 13] = [
            "kind", "report_only", "contract", "snapshot", "source_versions", "diagnostics", "audit", "saved_views",
            "lifecycle_guards", "capacity", "references", "links", "inbound",
        ];
        if payload.iter().any(|(name, _)| !MEMBERS.contains(name)) {
            return Err(Reason::CollectionShape);
        }
        let shown = J::obj(payload.iter().map(|(name, value)| (*name, value.clone())));
        // The compact text is the one that Python measures.
        if shown.canonical().len() > self.state.limits.plan_bytes || !bounded(&shown, 0, &mut 0) {
            return Err(Reason::CollectionShape);
        }
        Ok(payload)
    }

    /// `timeline_index.listing`: the state of each index on a declared field.
    fn timeline_indexes(&self, collection: &Collection, contract: &Contract) -> Result<J, Reason> {
        let mut statement = self
            .conn
            .prepare("SELECT field_path,ready FROM field_span_state WHERE collection_id=? ORDER BY field_path")
            .map_err(|error| self.failed(error))?;
        let found: Vec<(String, bool)> = statement
            .query_map([&collection.id], |row| Ok((row.get(0)?, row.get(1)?)))
            .and_then(Iterator::collect)
            .map_err(|error| self.failed(error))?;
        let shown = found.into_iter().filter(|(field, _)| contract.fields.iter().any(|(name, _)| name == field));
        Ok(J::Arr(shown.map(|(field, ready)| {
            J::obj([("field", J::Str(field)), ("state", J::str(if ready { "ready" } else { "building" }))])
        }).collect()))
    }

    /// The header of a manifest as Python reads it, or a refusal by name.
    fn header(&self, manifest: &str) -> Result<Y, Reason> {
        let (header, _) = Some(manifest)
            .filter(|manifest| read::plain_text(manifest))
            .and_then(read::split_frontmatter)
            .ok_or(Reason::CollectionShape)?;
        yaml::parse_while(header, &|| !self.control.late()).map_err(|_| self.unread())
    }
}

fn whole(count: usize) -> J {
    J::Int(i64::try_from(count).unwrap_or(i64::MAX))
}

/// A part of what `planning._json_value` lets pass. A value past it goes back, so that Python decides.
fn bounded(value: &J, depth: usize, nodes: &mut usize) -> bool {
    *nodes += 1;
    if *nodes > 2_000 || depth > 7 {
        return false;
    }
    match value {
        J::Big(_) => false,
        J::Str(text) => text.len() <= 4_096,
        J::Arr(items) => items.len() <= 64 && items.iter().all(|item| bounded(item, depth + 1, nodes)),
        J::Obj(entries) => {
            entries.len() <= 64 && entries.iter().all(|(key, value)| key.len() <= 128 && bounded(value, depth + 1, nodes))
        }
        _ => true,
    }
}
