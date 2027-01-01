//! The revision of a collection that a save makes for its new fields, before its row, in the same commit
//! (`record_memory._with_new_fields`, `plan_memory._with_own_fields`, `writer.revise_collection`).
//!
//! It is a transaction of its own in the chain. The save's row then goes on from the state that it leaves. What Python
//! would check, build or move beside the manifest, for a collection that has more than rows and pages, goes back.

use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{json, Map, Value};

use super::fields::{self, Added};
use super::{chain, governance, object, plan, timeline, transition, verify, views, Asker, Dates, Named, Profile, Save, Target};
use crate::derive::pyjson::{dumps, COMPACT};
use crate::derive::scopes::UNKNOWN_CLASS;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape, StoreError};
use crate::records::Spec;
use crate::save::terminal::dashed;
use crate::save::{Ids, Refusal, Request};
use crate::sha256::hex_digest;
use crate::yaml::Y;

const OPERATION: &str = "revise";
/// What the transaction adds to the request id of the save (`writer_lease.mutation_step`).
const STEP: &str = ":fields";
/// `structured_collections._MAX_SCHEMA_FIELDS` and `_MAX_MANIFEST_BYTES`.
const MAX_SCHEMA_FIELDS: usize = 128;
const MAX_MANIFEST_BYTES: usize = 512 * 1024;
/// The keys of a manifest beside which a new field changes nothing else. Python checks or carries on any other.
const KEYS: [&str; 19] = [
    "type", "evermatter_id", "exomem_id", "title", "description", "tags", "projects", "governance", "semantic_profile", "collection_version",
    "schema_version", "lifecycle", "storage", "item_schema", "view_mode", "views", "dated", "follow_up", "record_presentation",
];
const SCHEMA_KEYS: [&str; 2] = ["natural_key", "fields"];
/// The ids of a revision and of its row at most: two transitions, the basis of the cursors and a random row id.
const MOST_IDS: usize = 4;
/// The files that an installation of a page leaves behind when it did not end (`views.STAGE_PREFIX`, `ASIDE_PREFIX`).
const LEFT: [(&str, &str); 3] =
    [(".exomem-collection-stage-", ""), (".exomem-collection-aside-", "-0"), (".exomem-collection-aside-", "-1")];

/// `state.fields` of the frame (`save_state_fields.py`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// Whether the owner's settings let a save add a field that nobody confirmed.
    automatic: bool,
    /// The most fields that a collection may then have.
    most: usize,
    /// The names that the store gives to parts of a row that are no field.
    pub reserved: Vec<String>,
}

/// `state.plans`, as far as the hierarchy of the stored items is judged by it.
#[derive(Deserialize)]
struct Hierarchy {
    parents: Map<String, Value>,
    shipped_parents: Map<String, Value>,
}

/// The page of the manifest as Python published it, and what it becomes.
struct Page {
    published: (i64, String),
    installed: String,
    /// Under what it was published.
    context: J,
    /// The digest of the page that Python is to render.
    pending: String,
}

pub struct Revision {
    added: Vec<Added>,
    manifest: String,
    manifest_hash: String,
    page: Page,
    /// Whether the dates of the rows that are there have to be indexed anew.
    redates: bool,
    transition: String,
    basis: String,
    token: String,
    request_hash: String,
    why: String,
    /// The request of the row, whose guard names the state before this revision.
    guarded: Option<(&'static str, String, J)>,
}

/// The revision that the save `sent` needs, if it needs one. `named` then has the new fields, so that the row is
/// checked under them.
pub fn wanted(
    request: &Request, store: &Connection, named: &mut Named, ids: &mut Ids, asked: Option<Vec<String>>, sent: &J, why: &str,
    is_held: bool,
) -> Result<Option<Revision>, Refusal> {
    let J::Obj(values) = sent else { return Err(back(ArgsUnported)) };
    let target = &named.target;
    let added = if target.profile == Profile::Planning { window(target, values)? } else { asked_for(target, asked, values, is_held)? };
    if added.is_empty() {
        return Ok(None);
    }
    if super::keeps_shapes(store)? {
        return Err(Refusal::ShapeHistory);
    }
    let rules: Rules = super::stated(request, "fields")?;
    require(added.iter().all(|(name, _)| fields::is_plain(name) && !rules.reserved.contains(name)), ArgsUnported)?;
    if request.args.get("item").is_some() && target.profile == Profile::Records {
        // Python declares the fields in the order of `new_fields`, which a list keeps. The names of the item, whose order
        // the frame loses, must still be the ones that the caller wrote.
        let written: Vec<String> = super::stated(request, "fields_in_order").map_err(|_| back(ArgsUnported))?;
        let is_whole = written.len() == values.len() && values.iter().all(|(name, _)| written.contains(name));
        require(is_whole, ArgsUnported)?;
    }
    if target.profile == Profile::Records {
        let count = target.found.fields.iter().map(|(_, spec)| size(spec)).sum::<usize>() + added.len();
        require(rules.automatic && count <= rules.most, ArgsUnported)?;
    } else {
        let stated: Hierarchy = super::stated(request, "plans")?;
        // A revision judges every item by the release's own kinds. An item that the vault's kinds let in may fail there.
        let is_shipped = |(kind, parents): (&String, &Value)| stated.parents.get(kind) == Some(parents);
        require(stated.shipped_parents.iter().all(is_shipped), CollectionShape)?;
    }
    require(target.found.fields.len() + added.len() <= MAX_SCHEMA_FIELDS, ArgsUnported)?;
    is_simple(store, target)?;

    let held = "SELECT manifest_text FROM collection_manifests WHERE collection_id=? AND manifest_version=?";
    let held: String = store.query_row(held, params![target.found.id, target.manifest_version], |row| row.get(0))?;
    let header = fields::header(&held).ok_or_else(|| back(CollectionShape))?;
    let schema = header.iter().find(|(name, _)| name == "item_schema").map(|(_, schema)| schema);
    let Some(Y::Map(schema)) = schema else { return Err(back(CollectionShape)) };
    let is_simple = header.iter().all(|(name, _)| KEYS.contains(&name.as_str()))
        && schema.iter().all(|(name, _)| SCHEMA_KEYS.contains(&name.as_str()));
    let manifest = fields::declared(&held, &added).filter(|manifest| is_simple && manifest.len() <= MAX_MANIFEST_BYTES);
    let manifest = manifest.ok_or_else(|| back(CollectionShape))?;
    let manifest_hash = hex_digest(manifest.as_bytes());
    let page = Page::read(store, named, &added, &manifest_hash)?;
    let redates = target.profile == Profile::Planning && redates(target, &header, &added);

    let selector = if target.profile == Profile::Planning { named.selector.clone() } else { target.found.id.clone() };
    let arguments = J::obj([
        ("manifest_text", J::str(&manifest)), ("expected_manifest_hash", J::str(&target.found.manifest_hash)),
        ("expected_container_hash", J::str(&target.found.snapshot)), ("why", J::str(why)),
    ]);
    let revision = Revision {
        request_hash: chain::request(OPERATION, &selector, arguments),
        transition: transition(ids.take()?),
        basis: dashed(ids.take()?)?,
        token: last_id(request)?,
        why: why.to_owned(),
        guarded: None,
        added, manifest, manifest_hash, page, redates,
    };
    let target = &mut named.target;
    for (name, kind) in &revision.added {
        let spec: Spec = serde_json::from_value(json!({"type": kind})).map_err(|_| back(CollectionShape))?;
        target.found.fields.push((name.clone(), spec));
    }
    target.dates = Dates::declared(&revision.manifest, &request.control(), &target.found.fields, target.profile)?;
    Ok(Some(revision))
}

/// The fields that `new_fields` names and the collection lacks (`_validate_new_fields`, `fields_to_add`).
fn asked_for(
    target: &Target, asked: Option<Vec<String>>, values: &[(String, J)], is_held: bool,
) -> Result<Vec<Added>, Refusal> {
    let Some(names) = asked else { return Ok(Vec::new()) };
    let is_sound = |(at, name): (usize, &String)| !name.is_empty() && !names[..at].contains(name);
    require(!is_held && !names.is_empty() && names.iter().enumerate().all(is_sound), ArgsUnported)?;
    let mut added = Vec::new();
    for name in &names {
        let (_, value) = values.iter().find(|(field, _)| field == name).ok_or_else(|| back(ArgsUnported))?;
        if !target.found.fields.iter().any(|(field, _)| field == name) {
            added.push((name.clone(), fields::type_of(value).ok_or_else(|| back(ArgsUnported))?));
        }
    }
    Ok(added)
}

/// The window fields that a plan lacks, for an item that sets one of them (`planning.fields_to_add`). Python also names a
/// field for the day of a put-off in a plan that names none, and that save is Python's.
fn window(target: &Target, values: &[(String, J)]) -> Result<Vec<Added>, Refusal> {
    let is_declared = |name: &str| target.found.fields.iter().any(|(field, _)| field == name);
    let value = |wanted: &str| values.iter().find(|(name, _)| name == wanted).map(|(_, value)| value);
    let is_put_off = value(plan::DEFERRED).is_some_and(|value| *value != J::Null);
    require(!is_put_off || target.dates.as_ref().is_some_and(Dates::is_deferrable), ArgsUnported)?;
    if plan::WINDOW.iter().all(|name| value(name).is_none_or(|value| *value == J::Null)) {
        return Ok(Vec::new());
    }
    let added: Vec<Added> =
        plan::WINDOW.iter().filter(|name| !is_declared(name)).map(|name| ((*name).to_owned(), "date")).collect();
    require(added.iter().all(|(name, _)| value(name) != Some(&J::Null)), ArgsUnported)?;
    // Python adds nothing for an item that it refuses for another field.
    require(values.iter().all(|(name, _)| is_declared(name) || plan::WINDOW.contains(&name.as_str())), ArgsUnported)?;
    Ok(added)
}

/// The token of the page's installation: the last id of the request, beyond all that the two transactions take. Python's
/// view writer puts one of its own there when it installs the page.
fn last_id(request: &Request) -> Result<String, Refusal> {
    let mut ids = request.given.ids();
    for _ in 0..MOST_IDS {
        ids.take()?;
    }
    let mut last = ids.take()?;
    while let Ok(id) = ids.take() {
        last = id;
    }
    Ok(last.to_owned())
}

/// How many fields a declaration counts for (`automatic_collection.field_count`), a reference too.
fn size(spec: &Spec) -> usize {
    1 + spec.properties.iter().flatten().map(|(_, spec)| size(spec)).sum::<usize>() + spec.items.as_deref().map_or(0, size)
}

/// Whether the collection keeps a row that was refused. Python judges it by the new fields, and may refuse them for it.
fn keeps_refused(store: &Connection, id: &str) -> rusqlite::Result<bool> {
    store.query_row("SELECT EXISTS(SELECT 1 FROM held_candidates WHERE collection_id=?)", [id], |row| row.get(0))
}

/// Whether the collection has nothing beside its rows and pages that a revision checks or writes again
/// (`writer._prepare_revision`, `index_migrations.prepare_manifest`).
fn is_simple(store: &Connection, target: &Target) -> Result<(), Refusal> {
    let is_plain = |spec: &Spec| !spec.links() && !spec.is_indexed() && spec.unit.is_none() && spec.references.is_none();
    require(target.found.fields.iter().all(|(_, spec)| is_plain(spec)), CollectionShape)?;
    // What a row has beside it that marks nothing itself. Python writes a row with marks of its own again.
    let unmarked = governance::row_metadata(target.unicode, &target.found.fields, &[], &target.governance)?;
    let is_simple: bool = store.query_row(
        "SELECT NOT EXISTS(SELECT 1 FROM item_rows WHERE collection_id=?1 AND retracted_txn IS NULL AND governance_json IS NOT ?2) \
         AND EXISTS(SELECT 1 FROM query_projection_mappings q JOIN collections c USING(collection_id) \
         WHERE c.collection_id=?1 AND q.state='ready' AND q.plan_hash=c.query_plan_hash) \
         AND EXISTS(SELECT 1 FROM query_cursor_state WHERE collection_id=?1) \
         AND EXISTS(SELECT 1 FROM store_meta WHERE key='sensitivity_links:'||?1 AND value LIKE ?3||':%')",
        params![target.found.id, unmarked, target.manifest_version],
        |row| row.get(0),
    )?;
    let id = &target.found.id;
    let is_simple = is_simple && follows(store, target)? && !keeps_refused(store, id)? && !has_unknown_page(store, id)?;
    require(is_simple, CollectionShape)
}

/// Whether the index of a plan's items begins with each field that Python follows to another item
/// (`index_migrations._declared`). An index without one is older than that rule, and a revision builds it again.
fn follows(store: &Connection, target: &Target) -> rusqlite::Result<bool> {
    let is_led = "SELECT EXISTS(SELECT 1 FROM query_projection_mappings q, json_each(q.plan_json,'$.indexes') i \
                  WHERE q.collection_id=? AND q.state='ready' AND json_extract(i.value,'$.keys[0].field')=?)";
    for name in plan::FOLLOWED {
        let is_declared = target.profile == Profile::Planning && target.found.fields.iter().any(|(field, _)| field == name);
        if is_declared && !store.query_row(is_led, [target.found.id.as_str(), name], |row| row.get(0))? {
            return Ok(false);
        }
    }
    Ok(true)
}

/// Whether a page of the collection has a class of its own that nobody knows. Python reads such a page again after a
/// revision (`sensitivity_lineage.owe_changed_collections`). The store thread marks a page, which moves no counter.
fn has_unknown_page(store: &Connection, id: &str) -> rusqlite::Result<bool> {
    store.query_row(
        "SELECT EXISTS(SELECT 1 FROM sensitivity_items i JOIN sensitivity_support s ON s.item_id=i.item_id \
         WHERE s.basis='own' AND s.class=?2 AND i.key IN (\
         SELECT path FROM projection_state WHERE collection_id=?1 AND kind!='held' \
         UNION SELECT view_path FROM items WHERE collection_id=?1 AND view_path IS NOT NULL \
         UNION SELECT manifest_path FROM collections WHERE collection_id=?1 \
         UNION SELECT source_path FROM collections WHERE collection_id=?1))",
        params![id, UNKNOWN_CLASS],
        |row| row.get(0),
    )
}

/// Whether the plan's rows get another end of their window (`date_index._unchanged`). A field that no row had changes
/// no date. An end that was there without a start did not date a row before.
fn redates(target: &Target, header: &[(String, Y)], added: &[Added]) -> bool {
    let [start, end] = plan::WINDOW;
    let is_new = |name: &str| added.iter().any(|(field, _)| field == name);
    let dated = header.iter().find(|(name, _)| name == "dated").map(|(_, dated)| dated);
    let is_named = |role: &str| dated.and_then(|dated| dated.get(role)).is_some_and(|field| *field != Y::Null);
    let has_end = target.found.fields.iter().any(|(name, _)| name == end);
    is_new(start) && has_end && !is_named("starts") && !is_named("ends")
}

impl Page {
    /// The page must be the one that Python published last, whole. The answer to a call that comes before it is Python's.
    fn read(store: &Connection, named: &Named, added: &[Added], manifest_hash: &str) -> Result<Page, Refusal> {
        let target = &named.target;
        let (path, version) = (&target.found.path, target.manifest_version);
        let kept = "SELECT published_sha256,install_json FROM projection_state WHERE path=? AND collection_id=? \
                    AND kind='manifest' AND row_id IS NULL AND state='current' AND pending_sha256 IS NULL \
                    AND published_row_version=? AND published_sha256 IS NOT NULL AND install_json IS NOT NULL";
        let kept: Option<(String, String)> = store
            .query_row(kept, params![path, target.found.id, version], |row| Ok((row.get(0)?, row.get(1)?)))
            .optional()?;
        let (digest, installed) = kept.ok_or_else(|| back(ArgsUnported))?;
        let bytes = views::read(&named.rules.vault, path).filter(|bytes| hex_digest(bytes) == digest);
        let bytes = bytes.ok_or_else(|| back(ArgsUnported))?;
        let context = published(named, &installed, version, &digest).ok_or_else(|| back(CollectionShape))?;
        let stamps = [(version, target.found.manifest_hash.as_str()), (version + 1, manifest_hash)];
        let pending = std::str::from_utf8(&bytes).ok().and_then(|text| fields::page(text, added, stamps));
        let pending = hex_digest(pending.ok_or_else(|| back(CollectionShape))?.as_bytes());
        Ok(Page { published: (version, digest), installed, context, pending })
    }

    /// What Python goes on from to install the page (`views.PublicationBatch.prepare`).
    fn descriptor(&self, revision: &Revision, target: &Target, governance: &str) -> String {
        let pair = || J::Arr(vec![J::Int(self.published.0), J::str(&self.published.1)]);
        let context = object(vec![
            ("path", J::str(&target.found.path)), ("collection_id", J::str(&target.found.id)), ("kind", J::str("manifest")),
            ("row_id", J::Null), ("row_version", J::Int(self.published.0 + 1)), ("sha256", J::str(&self.pending)),
            ("governance_json", J::str(governance)),
        ]);
        let descriptor = object(vec![
            ("token", J::str(&revision.token)), ("source_pairs", J::Arr(vec![pair()])), ("previous_published", pair()),
            ("previous_pending", J::Null), ("preserved", J::Arr(Vec::new())),
            ("source_contexts", J::Arr(vec![self.context.clone()])), ("render_context", context),
        ]);
        dumps(&descriptor, COMPACT)
    }
}

/// Under what the present page of the manifest was published (`views.PublicationBatch.capture_previous`). An installation
/// that left a file of its own behind is Python's to end.
fn published(named: &Named, installed: &str, version: i64, digest: &str) -> Option<J> {
    let descriptor = J::parse(installed, false)?;
    let pair = J::Arr(vec![J::Int(version), J::str(digest)]);
    let is_done = descriptor.get("preserved") == Some(&J::Arr(Vec::new()))
        && descriptor.get("source_contexts").is_some()
        && descriptor.get("install_ready") == Some(&pair)
        && ["retired", "accepted", "unresolved_target_provenance"].iter().all(|name| descriptor.get(name).is_none());
    let Some(J::Str(token)) = descriptor.get("token") else { return None };
    let folder = named.rules.vault.join(&named.target.found.path).parent()?.to_path_buf();
    let is_gone = |(prefix, end): &(&str, &str)| {
        let left = folder.join(format!("{prefix}{token}{end}")).symlink_metadata();
        left.is_err_and(|error| error.kind() == std::io::ErrorKind::NotFound)
    };
    let context = descriptor.get("render_context").filter(|_| is_done && LEFT.iter().all(is_gone))?;
    let said = [
        ("path", J::str(&named.target.found.path)), ("collection_id", J::str(&named.target.found.id)),
        ("kind", J::str("manifest")), ("row_id", J::Null), ("row_version", J::Int(version)), ("sha256", J::str(digest)),
    ];
    said.iter().all(|(name, value)| context.get(name) == Some(value)).then(|| context.clone())
}

impl Revision {
    /// Keep the request of a row that says which state it was made for. It is moved on to the state after the revision.
    pub fn guard(&mut self, action: &'static str, selector: &str, arguments: &J) {
        self.guarded = Some((action, selector.to_owned(), arguments.clone()));
    }

    /// Store the revision, and let `save` go on from it.
    pub fn commit(self, tx: &Connection, at_ns: i64, asker: &Asker, save: &mut Save) -> Result<(), Refusal> {
        let target = &save.target;
        // A row that is refused and kept moves no counter of the store, so the plan is not made anew for it.
        let id = &target.found.id;
        if super::keeps_shapes(tx)? || !target.stands(tx)? || keeps_refused(tx, id)? || has_unknown_page(tx, id)? {
            return Err(Refusal::Conflict);
        }
        let at = timeline::written(at_ns);
        let entry = chain::Entry {
            target, operation: OPERATION, transition: &self.transition, at: &at, asker, why: &self.why,
            request_hash: &self.request_hash, effects: J::Null, complete: Vec::new(), timeline: None,
        };
        // It proves the heads that the transaction goes on from. The event of a revision has a form of its own.
        let mut link = entry.link(tx)?;
        let (version, generation) = (target.manifest_version + 1, target.found.revision + 1);
        link.event = digest("exomem-collection-event:v1", &J::obj([
            ("transition_id", J::str(&self.transition)), ("collection_id", J::str(id)), ("operation", J::str(OPERATION)),
            ("generation_before", J::Int(generation - 1)), ("generation_after", J::Int(generation)),
            ("manifest_version_before", J::Int(version - 1)), ("manifest_version_after", J::Int(version)),
            ("manifest_hash", J::str(&self.manifest_hash)), ("prev_event_hash", J::str(&target.audit_head)),
            ("committed_at", J::str(&at)), ("why", J::str(&self.why)), ("request_hash", J::str(&self.request_hash)),
            ("effects", J::Null),
        ]).canonical());

        self.manifest(tx, target, version, link.id)?;
        self.cursor(tx, id)?;
        self.dates(tx, target)?;
        views::queue(tx, &save.vault, target)?;
        let moved = tx.execute(
            "UPDATE collections SET manifest_version=?,audit_reader_version=2 WHERE collection_id=?", params![version, id])?;
        // The rows inherit nothing by a field that is no link, so only the version of what was judged moves on.
        let judged = tx.execute(
            "UPDATE store_meta SET value=?2||substr(value,instr(value,':')) WHERE key='sensitivity_links:'||?1 AND value LIKE ?3||':%'",
            params![id, version, version - 1],
        )?;
        require(moved == 1 && judged == 1, StoreError)?;
        entry.advance(tx, &link)?;
        let container = chain::container(id, generation, &link.event);
        self.insert(tx, target, (&at, asker), &link, &container)?;
        verify::manifest(tx, id)?;

        let audit_head = link.event;
        let target = &mut save.target;
        (target.manifest_version, target.audit_head) = (version, audit_head);
        (target.found.revision, target.found.snapshot) = (generation, container);
        target.found.manifest_hash = self.manifest_hash;
        if let Some((action, selector, J::Obj(mut arguments))) = self.guarded {
            for (_, guard) in arguments.iter_mut().filter(|(name, _)| name == "expected_container_hash") {
                *guard = J::str(&target.found.snapshot);
            }
            save.request_hash = chain::request(action, &selector, J::Obj(arguments));
        }
        let is_plan = target.profile == Profile::Planning;
        let named = self.added.iter();
        let named = if is_plan {
            J::Arr(named.map(|(name, _)| J::str(name)).collect())
        } else {
            save.advice.push(("automatic".to_owned(), J::Bool(true)));
            J::Obj(named.map(|(name, kind)| (name.clone(), J::str(*kind))).collect())
        };
        save.advice.push(("added_fields".to_owned(), named));
        Ok(())
    }

    /// The next version of the manifest and the page that shows it (`writer._manifest`).
    fn manifest(&self, tx: &Connection, target: &Target, version: i64, txn: i64) -> Result<(), Refusal> {
        let id = &target.found.id;
        let held = "SELECT schema_json,governance_json FROM collection_manifests WHERE collection_id=? AND manifest_version=?";
        let (schema, governance): (String, String) =
            tx.query_row(held, params![id, version - 1], |row| Ok((row.get(0)?, row.get(1)?)))?;
        let Some(J::Obj(mut schema)) = J::from_canonical(&schema) else { return Err(back(StoreError)) };
        let fields = schema.iter_mut().find(|(name, _)| name == "fields");
        let Some((_, J::Obj(fields))) = fields else { return Err(back(StoreError)) };
        fields.extend(self.added.iter().map(|(name, kind)| (name.clone(), J::obj([("type", J::str(*kind))]))));
        tx.execute(
            "INSERT INTO collection_manifests(collection_id,manifest_version,manifest_text,manifest_hash,schema_json,\
             natural_key_json,txn_id,governance_json) SELECT collection_id,?3,?4,?5,?6,natural_key_json,?7,governance_json \
             FROM collection_manifests WHERE collection_id=?1 AND manifest_version=?2",
            params![id, version - 1, version, self.manifest, self.manifest_hash, J::Obj(schema).canonical(), txn],
        )?;
        let queued = tx.execute(
            "UPDATE projection_state SET pending_row_version=?,pending_sha256=?,state='pending',install_json=? \
             WHERE path=? AND state='current' AND pending_sha256 IS NULL AND published_sha256=? AND install_json=?",
            params![
                version, self.page.pending, self.page.descriptor(self, target, &governance), target.found.path,
                self.page.published.1, self.page.installed,
            ],
        )?;
        if queued == 1 { Ok(()) } else { Err(Refusal::Conflict) }
    }

    /// Count the changes of each field from here on, the new ones too (`query_freshness.declare`).
    fn cursor(&self, tx: &Connection, id: &str) -> Result<(), Refusal> {
        let held = "SELECT fields_json FROM query_cursor_state WHERE collection_id=?";
        let held: String = tx.query_row(held, [id], |row| row.get(0))?;
        let Some(J::Obj(mut fields)) = J::from_canonical(&held) else { return Err(back(StoreError)) };
        fields.extend(self.added.iter().map(|(name, _)| (name.clone(), J::Arr(vec![J::Arr(vec![J::str(name)]), J::Int(0)]))));
        for (_, field) in &mut fields {
            let J::Arr(field) = field else { return Err(back(StoreError)) };
            let [_, count] = field.as_mut_slice() else { return Err(back(StoreError)) };
            *count = J::Int(0);
        }
        tx.execute(
            "UPDATE query_cursor_state SET basis_id=?,membership_revision=0,fields_json=? WHERE collection_id=?",
            params![self.basis, J::Obj(fields).canonical(), id],
        )?;
        Ok(())
    }

    /// `date_index.revise`: the index stays ready unless the rows that are there are dated otherwise now.
    fn dates(&self, tx: &Connection, target: &Target) -> Result<(), Refusal> {
        let id = &target.found.id;
        let is_built = "SELECT EXISTS(SELECT 1 FROM item_date_state WHERE collection_id=?)";
        let is_built: bool = tx.query_row(is_built, [id], |row| row.get(0))?;
        if target.dates.is_none() || self.redates {
            tx.execute("DELETE FROM item_dates WHERE family=? AND collection_id=?", [target.profile.name(), id])?;
        }
        if target.dates.is_none() {
            tx.execute("DELETE FROM item_date_state WHERE collection_id=?", [id])?;
        } else if self.redates || !is_built {
            tx.execute(
                "INSERT OR REPLACE INTO item_date_state(collection_id,built_through,ready,cause) VALUES(?,0,0,'declaration')", [id])?;
        }
        Ok(())
    }

    /// The row of the transaction, whose receipt is that of a change of the collection (`records._lifecycle_result`).
    fn insert(
        &self, tx: &Connection, target: &Target, (at, asker): (&str, &Asker), link: &chain::Link, container: &str,
    ) -> Result<(), Refusal> {
        let (id, before) = (&target.found.id, &target.found);
        let said = J::obj([
            ("acknowledged_gap_codes", J::Arr(Vec::new())), ("action", J::str(OPERATION)),
            ("before_container_hash", J::str(&before.snapshot)), ("before_manifest_hash", J::str(&before.manifest_hash)),
            ("collection_id", J::str(id)), ("proposed_manifest_hash", J::str(&self.manifest_hash)), ("rationale", J::str(&self.why)),
        ]);
        let is_plan = target.profile == Profile::Planning;
        let (mark, name) = if is_plan {
            ("_plan_receipt", "exomem.planning-mutation")
        } else {
            ("_record_receipt", "exomem.records-mutation")
        };
        let receipt = J::obj([
            (mark, J::str(name)), ("receipt_version", J::Int(2)), ("minimum_reader_version", J::Int(2)),
            ("operation", J::str(OPERATION)), ("outcome", J::str("committed")), ("collection_id", J::str(id)),
            ("item_key", J::Null), ("before_item_hash", J::Null), ("after_item_hash", J::Null),
            ("before_manifest_hash", J::str(&before.manifest_hash)), ("after_manifest_hash", J::str(&self.manifest_hash)),
            ("before_container_hash", J::str(&before.snapshot)), ("after_container_hash", J::str(container)),
            ("payload_hash", J::Str(digest("exomem-record-lifecycle-request:v2", &said.canonical()))),
            ("audit_correlation", J::str(&self.transition)), ("continuity", J::Bool(true)),
            ("acknowledged_gap_codes", J::Arr(Vec::new())), ("gap_fingerprint", J::Null),
            ("checkpoint_snapshot_hash", J::Null), ("affected_paths", J::Arr(vec![J::str(&before.path)])),
        ]);
        let last = "SELECT commit_seq,store_head_hash FROM txns ORDER BY commit_seq DESC LIMIT 1";
        let (seq, head): (i64, String) = tx.query_row(last, [], |row| Ok((row.get(0)?, row.get(1)?)))?;
        let head = digest("exomem-store-head:v1", &format!("{head}\0{}\0{}", seq + 1, link.event));
        tx.execute(
            "INSERT INTO txns(txn_id,transition_id,collection_id,operation,generation_before,generation_after,\
             manifest_version_before,manifest_version_after,actor,why,request_id,request_hash,receipt_json,committed_at,\
             prev_event_hash,event_hash,commit_seq,store_head_hash,profile_operation,event_version) \
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
            params![
                link.id, self.transition, id, OPERATION, before.revision, before.revision + 1, target.manifest_version,
                target.manifest_version + 1, asker.audience, self.why, format!("{}{STEP}", asker.request_id), self.request_hash,
                receipt.canonical(), at, target.audit_head, link.event, seq + 1, head, is_plan.then(|| format!("plan_{OPERATION}")),
            ],
        )?;
        Ok(())
    }
}

/// `tokens._digest`, of parts that are joined already.
fn digest(domain: &str, parts: &str) -> String {
    hex_digest(format!("{domain}\0{parts}").as_bytes())
}
