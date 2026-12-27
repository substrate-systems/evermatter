//! The store's own rows of a commit, as `vault_store.write.commit` writes them for a governed save: the page, its audit
//! row, custody, path keys, the relations and the two queues, in Python's order.

use rusqlite::{params, Connection, OptionalExtension, Row};
use serde_json::Value;

use super::plan::{Base, PackRecord, Plan, RegistryPage, Write};
use super::{bin, moved, names, relations, Refusal};
use crate::derive::unicode::{casefold, nfc, require_assigned, Version};
use crate::edge::text::fields::{changed, claim, fields};
use crate::edge::text::registry::overlay;
use crate::edge::text::{evidence, shared, superseded, Body};
use crate::model::{HistoryId, PageRef};
use crate::protocol::Reason;
use crate::sha256::hex_digest;

/// How the audit row names a governed save (`write.Origin`).
pub(super) const ORIGIN: &str = "governed write";
/// `path_keys.FOLD_VERSION`: the rule of the stored case keys, which the store records with its Unicode version.
const FOLD: i64 = 2;
/// Past every character that a path can hold.
const AFTER: char = '\u{10ffff}';
/// The folder of the registries and the policy, where the JSON files of the review state stand too.
const SCHEMA_FOLDER: &str = "_Schema";
/// The registry of projects, whose lists a binding changes (`project_keys.registry_relpath`).
const PROJECTS: &str = "_Schema/project-keys.yaml";

impl From<rusqlite::Error> for Refusal {
    /// A statement that failed before COMMIT: the transaction rolls back whole.
    fn from(_: rusqlite::Error) -> Refusal {
        Refusal::Engine(Reason::StoreError)
    }
}

/// A page as the store holds it.
pub struct Stored {
    pub revision: i64,
    pub sha256: String,
    pub body: Vec<u8>,
    pub(super) fields: Option<String>,
}

pub fn stored(store: &Connection, page: &PageRef) -> Result<Option<Stored>, Refusal> {
    let held = "SELECT revision, sha256, body, frontmatter_json FROM store_pages WHERE path = ?1";
    let read = |row: &Row| {
        Ok(Stored { revision: row.get(0)?, sha256: row.get(1)?, body: row.get(2)?, fields: row.get(3)? })
    };
    Ok(store.query_row(held, [page.as_str()], read).optional()?)
}

pub fn exists(store: &Connection, sql: &str, values: impl rusqlite::Params) -> Result<bool, Refusal> {
    Ok(store.prepare_cached(sql)?.exists(values)?)
}

/// One page of the save, before and after.
pub struct Image {
    pub page: PageRef,
    /// The page as the store holds it: at `from`, for one that moves.
    pub before: Option<Stored>,
    pub from: Option<PageRef>,
    pub(super) body: Body,
}

pub(super) fn matches(before: Option<&Stored>, base: Option<&Base>) -> bool {
    before.map(|held| (held.revision, held.sha256.as_str())) == base.map(|base| (base.revision, base.sha256.as_str()))
}

/// Every page of the plan as the turn finds it and leaves it. A file that is no page has no image. Refuses a page that is
/// not what the command read, and one whose old text the same plan does not keep.
pub fn images(tx: &Connection, plan: &Plan) -> Result<Vec<Image>, Refusal> {
    for (page, base) in &plan.reads {
        if !matches(stored(tx, page)?.as_ref(), Some(base)) {
            return Err(Refusal::Conflict);
        }
    }
    if let Some(pack) = pack(plan) {
        whole(tx, plan, pack)?;
    }
    let mut images: Vec<Option<Image>> = plan.writes.iter().map(|_| None).collect();
    // A prepared transition holds a digest of the other writes, so it is rendered after them, in its own place.
    let (last, first): (Vec<_>, Vec<_>) =
        plan.writes.iter().enumerate().partition(|(_, write)| matches!(write, Write::Prepared { .. }));
    // The record of a pack is no page: `write` gives it its rows.
    let first = first.into_iter().filter(|(_, write)| !matches!(write, Write::Pack(_)));
    let mut trim = None;
    for (at, write) in first.chain(last) {
        let page = write.page();
        if write.is_file() {
            untaken(tx, plan, at)?;
            continue;
        }
        if images.iter().flatten().any(|image| image.page == *page) {
            return Err(Refusal::Conflict); // the second change was decided without the first
        }
        let before = stored(tx, write.held_at())?;
        if matches!(write, Write::Moved { .. }) {
            moved::check(tx, plan, write, before.as_ref())?;
        }
        let body = match write {
            Write::Create { body, .. } | Write::Replace { body, .. } | Write::State { body, .. } => body.clone(),
            Write::Pointed { body, .. } => body.clone(),
            Write::History(entry) => entry.body().clone(),
            Write::Registry(RegistryPage::Overlay { body, .. }) => body.clone(),
            Write::Registry(RegistryPage::Kept(kept)) => kept.body().clone(),
            Write::Registry(RegistryPage::Listing { edit, .. }) => {
                let held = std::str::from_utf8(&before.as_ref().ok_or(Refusal::Conflict)?.body);
                overlay(&edit.made(held.map_err(|_| Refusal::EdgeCheck)?)?)
            }
            Write::Shared { edits, .. } => {
                shared::apply(edits, &before.as_ref().ok_or(Refusal::Conflict)?.body, &mut trim)?
            }
            Write::Anchors { gains, .. } => shared::anchored(gains, &before.as_ref().ok_or(Refusal::Conflict)?.body)?,
            Write::Superseded { link, second, .. } => {
                let held = std::str::from_utf8(&before.as_ref().ok_or(Refusal::Conflict)?.body).ok();
                held.and_then(|held| superseded::marked(held, link, second)).ok_or(Refusal::EdgeCheck)?
            }
            Write::Original { .. } | Write::Beside { .. } => continue,
            Write::Prepared { record, .. } => {
                let written = |page: &PageRef| images.iter().flatten().find(|image| image.page == *page);
                record
                    .render(|page| written(page).map(|image| hex_digest(image.body.bytes())))
                    .ok_or(Refusal::EdgeCheck)?
            }
            Write::Pack(_) => continue,
            Write::Relinked { text, .. } => {
                let held = &before.as_ref().ok_or(Refusal::Conflict)?.body;
                let (from, to) = the_move(plan).ok_or(Refusal::BytesUnkept)?;
                text.text(held, from, to).ok_or(Refusal::BytesUnkept)?
            }
            Write::Moved { from, to, text, .. } => {
                let held = &before.as_ref().ok_or(Refusal::Conflict)?.body;
                text.text(held, from, to).ok_or(Refusal::BytesUnkept)?
            }
        };
        let is_state = matches!(write, Write::State { .. } | Write::Prepared { .. });
        let is_registry = matches!(write, Write::Registry(_));
        if (is_state || is_registry) != in_schema(page) {
            // Python derives every page again after a change of a registry, and a `State` has no other place.
            return Err(if is_state || is_registry { Refusal::BytesUnkept } else { Refusal::PolicyChange });
        }
        if !matches!(write, Write::Shared { .. }) && !matches(before.as_ref(), write.base()) {
            return Err(Refusal::Conflict);
        }
        if let Write::Registry(registry) = write {
            keeps_version(plan, registry, before.as_ref())?;
        }
        if let Some(before) = &before {
            kept(plan, write, before)?;
        }
        let from = matches!(write, Write::Moved { .. }).then(|| write.held_at().clone());
        images[at] = Some(Image { page: page.clone(), before, from, body });
    }
    Ok(images.into_iter().flatten().collect())
}

/// The record of a pack that the save writes.
pub fn pack(plan: &Plan) -> Option<&PackRecord> {
    plan.writes.iter().find_map(|write| match write {
        Write::Pack(pack) => Some(pack),
        _ => None,
    })
}

/// Refuse the record of a pack beside anything but the one skill that it tells of, or one that is not as the plan says.
fn whole(tx: &Connection, plan: &Plan, pack: &PackRecord) -> Result<(), Refusal> {
    let count = |of: fn(&Write) -> bool| plan.writes.iter().filter(|write| of(write)).count();
    let records = count(|write| matches!(write, Write::Pack(_)));
    let pages = [
        count(|write| matches!(write, Write::Replace { .. })),
        count(|write| matches!(write, Write::History(_))),
        count(|write| matches!(write, Write::Shared { .. })),
    ];
    let is_alone = pages == [0; 3];
    if records != 1 || !(is_alone || pages == [1; 3]) || plan.writes.len() != records + pages.iter().sum::<usize>() {
        return Err(Reason::NotPorted.into());
    }
    if plan.relations.is_some() || !plan.landings.is_empty() || plan.records.is_some() || !plan.collection_free {
        return Err(Reason::NotPorted.into());
    }
    let is_told = |write: &Write| match write {
        Write::Replace { page, base, .. } => pack.tells_of(page, &base.sha256),
        _ => true,
    };
    if !plan.writes.iter().all(is_told) {
        return Err(Refusal::BytesUnkept);
    }
    let path = pack.page().as_str();
    if bin::held(tx, pack.page())?.as_ref() != Some(pack.base()) {
        return Err(Refusal::Conflict);
    }
    // Python reads the custody of a file from the page beside it, and keeps that of one which was made from another.
    let beside = "SELECT 1 FROM store_pages WHERE path = ?1 OR (path > ?1 || '.' AND path < ?1 || '/')";
    let derived = "SELECT 1 FROM store_canonicity WHERE path = ?1 AND derivation <> 'original'";
    let keyed = "SELECT 1 FROM store_path_keys WHERE path = ?1";
    if exists(tx, beside, [path])? || exists(tx, derived, [path])? || !exists(tx, keyed, [path])? {
        return Err(Reason::PageUnported.into());
    }
    // A rule may have come over the skill since the step before.
    plan.writes.iter().filter(|write| matches!(write, Write::Replace { .. })).try_for_each(|write| bin::unruled(tx, write.page()))
}

/// Refuse a file at a path that the store knows already, or that the plan names twice.
fn untaken(tx: &Connection, plan: &Plan, at: usize) -> Result<(), Refusal> {
    let page = plan.writes[at].page();
    if in_schema(page) || page.is_markdown() {
        return Err(Refusal::ReservedTree);
    }
    let held = "SELECT 1 FROM store_binaries WHERE path = ?1 UNION ALL SELECT 1 FROM store_pages WHERE path = ?1";
    let twice = plan.writes.iter().enumerate().any(|(other, write)| other != at && write.page() == page);
    if twice || exists(tx, held, [page.as_str()])? { Err(Refusal::Conflict) } else { Ok(()) }
}

pub(super) fn in_schema(page: &PageRef) -> bool {
    page.as_str().split('/').any(|part| part == SCHEMA_FOLDER)
}

/// Prove that a change of a registry stores the new overlay together with the bytes `before` that the store holds of it.
///
/// The lists of the registry of projects have no kept version: that page stands alone, and only its own edit changes it.
fn keeps_version(plan: &Plan, registry: &RegistryPage, before: Option<&Stored>) -> Result<(), Refusal> {
    let mut pages = plan.writes.iter().filter_map(|write| match write {
        Write::Registry(page) => Some(page),
        _ => None,
    });
    let is_whole = match (pages.next(), pages.next(), pages.next()) {
        (Some(RegistryPage::Overlay { page, .. }), Some(RegistryPage::Kept(kept)), None) => {
            let is_kept = match registry {
                RegistryPage::Overlay { .. } => kept.holds(before.map(|held| held.body.as_slice())),
                RegistryPage::Kept(_) => before.is_none(),
                RegistryPage::Listing { .. } => false,
            };
            kept.of() == page && is_kept && !page.as_str().ends_with(".json")
        }
        (Some(RegistryPage::Listing { page, .. }), None, None) => {
            page.as_str() == PROJECTS || page.as_str().ends_with(&format!("/{PROJECTS}"))
        }
        _ => false,
    };
    if !is_whole {
        return Err(Refusal::BytesUnkept);
    }
    // Python drops what it holds of the registries only after such a commit.
    if plan.collection_free { Err(Refusal::PolicyChange) } else { Ok(()) }
}

/// The two paths of the page that the plan moves.
fn the_move(plan: &Plan) -> Option<(&PageRef, &PageRef)> {
    plan.writes.iter().find_map(|write| match write {
        Write::Moved { from, to, .. } => Some((from, to)),
        _ => None,
    })
}

/// Prove that the same commit keeps the bytes `before` that `write` replaces.
fn kept(plan: &Plan, write: &Write, before: &Stored) -> Result<(), Refusal> {
    let is_in_history = |page: &PageRef, kept_by: &HistoryId| {
        // `kept_sha256` is the hash of the text that the entry holds, and `before` is the row of this very turn.
        plan.writes.iter().any(|other| match other {
            Write::History(entry) => entry.id() == kept_by && entry.of() == page && entry.kept_sha256() == before.sha256,
            _ => false,
        })
    };
    let proven = match write {
        Write::Replace { page, kept_by, .. } => is_in_history(page, kept_by),
        // Every byte outside the record's spans stands on both sides, and the spans hold the rest.
        Write::Pointed { page, body, record, kept_by, .. } => {
            let sides = [before.body.as_slice(), body.bytes()].map(std::str::from_utf8);
            let is_recorded = matches!(sides, [Ok(old), Ok(new)] if record.keeps(old, new));
            let is_alone = plan.writes.iter().filter(|other| other.record().is_some()).count() == 1;
            let is_entered = kept_by.as_ref().is_none_or(|kept_by| is_in_history(page, kept_by));
            record.page == page.as_str() && is_recorded && is_alone && is_entered
        }
        // A page that says so stays behind the current ones, so the page that it names has to come with it.
        Write::Superseded { by, .. } => {
            plan.writes.iter().any(|other| matches!(other, Write::Create { page, .. } if page == by))
        }
        // The review state holds no text of a person, and the other two keep the text themselves.
        Write::State { page, .. } | Write::Prepared { page, .. } => page.as_str().ends_with(".json"),
        Write::Shared { .. } | Write::Anchors { .. } => true,
        // Only the names of the page that the same plan moves go (`relocated::Relinked`).
        Write::Relinked { .. } => the_move(plan).is_some(),
        // `Relocated` leaves every byte of the page and adds what it says.
        Write::Moved { .. } => true,
        // `keeps_version` proved it, for an overlay that the store does not hold too.
        Write::Registry(RegistryPage::Overlay { .. } | RegistryPage::Listing { .. }) => true,
        Write::Create { .. } | Write::History(_) | Write::Pack(_) => false,
        Write::Original { .. } | Write::Beside { .. } => false,
        Write::Registry(RegistryPage::Kept(_)) => false,
    };
    if proven { Ok(()) } else { Err(Refusal::BytesUnkept) }
}

/// The numbers and times that every row of the commit takes.
pub struct Stamp {
    pub revision: i64,
    pub at_ns: i64,
    /// `write.timestamp()` of `at_ns`. The audit's rows have it too, also after a clock that once ran ahead.
    pub at: String,
}

/// Write the rows of `images`. A plan that creates a page states the worker's Unicode version.
pub fn write(
    tx: &Connection, plan: &Plan, images: &[Image], stamp: &Stamp, unicode: Option<Version>,
) -> Result<(), Refusal> {
    let reason = format!("{ORIGIN}: {}", plan.operation);
    let is_new = |image: &&Image| image.before.is_none() || image.from.is_some();
    let mut created: Vec<&PageRef> = images.iter().filter(is_new).map(|image| &image.page).collect();
    let side = bin::of(plan);
    created.extend(bin::placed(plan));
    if let Some(side) = side {
        free(tx, &side.page)?;
    }
    let originals = plan.writes.iter().filter(|write| matches!(write, Write::Original { .. })).map(Write::page);
    created.extend(originals.clone());
    let folders = new_folders(tx, &created)?;
    for page in originals {
        free(tx, page)?;
    }
    for image in images {
        free(tx, &image.page)?;
        if let Some(from) = &image.from {
            free(tx, from)?;
            moved::derived(tx, from)?;
            moved::derived(tx, &image.page)?;
        }
    }
    if let Some(side) = side {
        bin::classless(tx, side)?;
    }
    if let Some(pack) = pack(plan) {
        free(tx, pack.page())?;
    }
    let mut queued = Vec::with_capacity(images.len());
    let mut names_entities = false;
    // Python writes the pages first and moves then, and the audit and the queues keep that order.
    let (moves, writes): (Vec<_>, Vec<_>) =
        plan.writes.iter().partition(|write| matches!(write, Write::Moved { .. }));
    for write in writes.into_iter().chain(moves) {
        if let Write::Original { page, sha256, size, .. } = write {
            original(tx, page, (sha256, *size as i64), stamp, &reason)?;
            continue;
        }
        if matches!(write, Write::Pack(_) | Write::Beside { .. }) {
            continue; // `record` writes the rows of a pack after those of the pages, and a file beside the store has none
        }
        let image = images.iter().find(|image| image.page == *write.page()).ok_or(Reason::StoreError)?;
        let (path, bytes) = (image.page.as_str(), image.body.bytes());
        let (sha256, size) = (hex_digest(bytes), bytes.len() as i64);
        if let Some(from) = &image.from {
            let held = fields(&image.page, &image.body)?;
            moved::write(tx, image, held.json.as_deref(), &sha256, stamp, &reason)?;
            queued.extend([(from.as_str().to_owned(), String::new()), (path.to_owned(), held.claim)]);
            continue;
        }
        let held = match plan.writes.iter().find(|write| is_original_of(write, path)) {
            Some(file) if image.before.is_none() => evidence::fields(&image.page, &image.body, file.page())?,
            _ => fields(&image.page, &image.body)?,
        };
        if path.starts_with(&plan.entities) {
            names_entities = true;
            let before = image.before.as_ref().and_then(|before| before.fields.as_deref());
            if image.before.is_none() || changed(before, held.json.as_deref()) {
                // The pages that mention its names derive again with the save (`super::derived`).
                unicode.ok_or(Reason::PageUnported)?;
                names::keep(tx, path, before)?;
            }
        }
        tx.execute(
            "INSERT INTO store_pages(path, body, sha256, size, frontmatter_json, revision, mtime_ns) \
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7) ON CONFLICT(path) DO UPDATE SET body = excluded.body, \
             sha256 = excluded.sha256, size = excluded.size, frontmatter_json = excluded.frontmatter_json, \
             revision = excluded.revision, mtime_ns = excluded.mtime_ns",
            params![path, bytes, sha256, size, held.json, stamp.revision, stamp.at_ns],
        )?;
        tx.execute(
            "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at, from_path) \
             VALUES (?1, ?2, 'write', ?3, ?4, ?5, ?6, NULL)",
            params![stamp.revision, path, ORIGIN, sha256, reason, stamp.at],
        )?;
        // A page that is recorded as derived from another stays so: only its own columns move.
        tx.execute(
            "INSERT INTO store_canonicity(path, origin, sha256, size, format, derivation, revision) \
             VALUES (?1, ?2, ?3, ?4, ?5, 'original', ?6) ON CONFLICT(path) DO UPDATE SET origin = excluded.origin, \
             sha256 = excluded.sha256, size = excluded.size, format = excluded.format, revision = excluded.revision",
            params![path, ORIGIN, sha256, size, format(&image.page), stamp.revision],
        )?;
        queued.push((path.to_owned(), held.claim));
    }
    if let Some(pack) = pack(plan) {
        record(tx, pack, stamp, &reason)?;
    }
    if let Some(side) = side {
        bin::write(tx, side, stamp, &reason)?;
    }
    key(tx, &created, unicode)?;
    single_spelling(tx, &created, &folders)?;
    if let Some(change) = &plan.relations {
        // The projection of a page shows its relations, and its derived rows hold them.
        for path in relations::apply(tx, change, stamp, &reason)? {
            if queued.iter().all(|(written, _)| *written != path) {
                let page = PageRef::new(path.as_str()).ok_or(Reason::StoreError)?;
                still(tx, &page)?;
                let held = stored(tx, &page)?.ok_or(Reason::StoreError)?;
                queued.push((path, claim(&page, &held.body)?));
            }
        }
    }
    relations::land(tx, &plan.landings, images)?;
    let moved = moved::paths(images);
    let is_moved = |path: &str| moved.is_some_and(|(from, to)| path == from || path == to);
    for (path, _) in queued.iter().filter(|(path, _)| !is_moved(path)) {
        // The queue keeps the age of the oldest change.
        tx.execute(
            "INSERT INTO store_projection_queue(path, revision, operation, from_path, queued_at) \
             VALUES (?1, ?2, 'write', NULL, ?3) ON CONFLICT(path) DO UPDATE SET revision = excluded.revision, \
             operation = excluded.operation, from_path = excluded.from_path",
            params![path, stamp.revision, stamp.at],
        )?;
    }
    if let Some(moved) = moved {
        moved::project(tx, moved, stamp)?;
    }
    if let Some(side) = side {
        bin::project(tx, side, stamp)?;
    }
    // The save's own derivation takes them out again (`super::derived`).
    for (path, claim) in &queued {
        tx.execute(
            "INSERT INTO store_derivation_queue(path, revision, operation, queued_at, metered, relationship_move, \
             claim) VALUES (?1, ?2, 'derive', ?3, 0, ?5, ?4) ON CONFLICT(path) DO UPDATE SET \
             revision = excluded.revision, operation = excluded.operation, metered = 0, \
             relationship_move = MAX(relationship_move, excluded.relationship_move), claim = excluded.claim, \
             attempts = 0, failed_code = NULL, retry_at = NULL",
            params![path, stamp.revision, stamp.at, claim, moved.is_some_and(|(_, to)| path == to)],
        )?;
    }
    let is_overlay = |write: &Write| {
        let is_listing = matches!(write, Write::Registry(RegistryPage::Listing { .. }));
        is_listing || matches!(write, Write::Registry(RegistryPage::Overlay { is_derived_from: true, .. }))
    };
    if plan.writes.iter().any(is_overlay) {
        // `rederive.record_overlay_change`: Python's pass derives the pages again. The overlay may name the Entity types.
        tx.execute(
            "INSERT INTO store_meta(key, value) VALUES ('vault_store_overlay_revision', ?1) \
             ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [stamp.revision.to_string()],
        )?;
        names_entities = true;
    }
    if names_entities {
        tx.execute(
            "INSERT INTO store_meta(key, value) VALUES ('vault_store_entity_names', lower(hex(randomblob(16)))) \
             ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [],
        )?;
    }
    Ok(())
}

/// `write._record_binary` for the record of a pack. The store takes the new hash, and its triggers mark the file for
/// Python's next pass over the classes.
fn record(tx: &Connection, pack: &PackRecord, stamp: &Stamp, reason: &str) -> Result<(), Refusal> {
    let path = pack.page().as_str();
    let (sha256, size) = (hex_digest(pack.text().as_bytes()), pack.text().len() as i64);
    tx.execute(
        "UPDATE store_binaries SET sha256 = ?2, size = ?3, revision = ?4 WHERE path = ?1",
        params![path, sha256, size, stamp.revision],
    )?;
    // The file is there, so a removal of an earlier one that still waits must not run.
    tx.execute("DELETE FROM store_projection_queue WHERE path = ?1", [path])?;
    tx.execute(
        "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at, from_path) \
         VALUES (?1, ?2, 'write', ?3, ?4, ?5, ?6, NULL)",
        params![stamp.revision, path, ORIGIN, sha256, reason, stamp.at],
    )?;
    tx.execute(
        "INSERT INTO store_canonicity(path, origin, sha256, size, format, derivation, revision) \
         VALUES (?1, ?2, ?3, ?4, ?5, 'original', ?6) ON CONFLICT(path) DO UPDATE SET origin = excluded.origin, \
         sha256 = excluded.sha256, size = excluded.size, format = excluded.format, revision = excluded.revision",
        params![path, ORIGIN, sha256, size, format(pack.page()), stamp.revision],
    )?;
    Ok(())
}

/// Whether `write` is the file whose page is at `path` (`originals.sidecar_key`).
fn is_original_of(write: &Write, path: &str) -> bool {
    matches!(write, Write::Original { page, .. } if path.strip_suffix(".md") == Some(page.as_str()))
}

/// `write._record_binary`: the rows of a file that is no page. Nothing projects or derives it.
fn original(tx: &Connection, page: &PageRef, (sha256, size): (&str, i64), stamp: &Stamp, reason: &str) -> Result<(), Refusal> {
    let path = page.as_str();
    tx.execute(
        "INSERT INTO store_binaries(path, sha256, size, revision) VALUES (?1, ?2, ?3, ?4)",
        params![path, sha256, size, stamp.revision],
    )?;
    // The file is there when this commits, so a queued removal of an earlier one must not run.
    tx.execute("DELETE FROM store_projection_queue WHERE path = ?1", [path])?;
    tx.execute(
        "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at, from_path) \
         VALUES (?1, ?2, 'write', ?3, ?4, ?5, ?6, NULL)",
        params![stamp.revision, path, ORIGIN, sha256, reason, stamp.at],
    )?;
    let stated = companion(tx, path, sha256, size)?;
    tx.execute(
        "INSERT INTO store_canonicity(path, origin, sha256, size, format, derivation, revision) \
         VALUES (?1, ?2, ?3, ?4, ?5, 'original', ?6) ON CONFLICT(path) DO UPDATE SET origin = excluded.origin, \
         sha256 = excluded.sha256, size = excluded.size, format = excluded.format, revision = excluded.revision",
        params![path, ORIGIN, sha256, size, stated.as_deref().unwrap_or(format(page)), stamp.revision],
    )?;
    Ok(())
}

/// The format that the file's page states of these very bytes (`canonicity.custody_for_binary`).
fn companion(tx: &Connection, path: &str, sha256: &str, size: i64) -> Result<Option<String>, Refusal> {
    let page = "SELECT frontmatter_json FROM store_pages WHERE path = ?1 || '.md'";
    let held: Option<String> = tx.query_row(page, [path], |row| row.get(0)).optional()?.flatten();
    let Some(Value::Object(fields)) = held.and_then(|held| serde_json::from_str(&held).ok()) else { return Ok(None) };
    let descriptor = fields.get("governance_companion").and_then(Value::as_object);
    let within = |name: &str| descriptor.and_then(|descriptor| descriptor.get(name));
    // A frame of a film names the bytes that it comes from, and has other rows.
    if within("parent_sha256").is_some() {
        return Err(Reason::PageUnported.into());
    }
    // `originals.binary_binding`: every field that names the file, its hash or its size says the same.
    let agree = |stated: [Option<&Value>; 3], is: Value| {
        let mut stated = stated.into_iter().flatten().peekable();
        stated.peek().is_some() && stated.all(|value| *value == is)
    };
    let is_bound = agree([fields.get("evidence_file"), fields.get("data_file"), within("artifact_path")], path.into())
        && agree([fields.get("binary_sha256"), within("artifact_sha256"), None], sha256.into())
        && agree([fields.get("binary_size"), within("artifact_size"), None], size.into());
    let stated = ["media_type", "format"].into_iter().filter_map(|name| fields.get(name)?.as_str());
    Ok(stated.filter(|stated| is_bound && !stated.is_empty()).map(str::to_owned).next())
}

/// Refuse a page whose file, or whose derived rows, wait for something that Python settles first.
fn free(tx: &Connection, page: &PageRef) -> Result<(), Refusal> {
    let path = [page.as_str()];
    if exists(tx, "SELECT 1 FROM store_held WHERE path = ?1", path)? {
        return Err(Refusal::PathHeld);
    }
    if exists(tx, "SELECT 1 FROM store_derivation_queue WHERE path = ?1 AND failed_code IS NOT NULL", path)? {
        return Err(Refusal::PathFailed);
    }
    still(tx, page)
}

/// Refuse a page whose file waits for its rename, or whose lineage waits for Python: this save would derive it too, and
/// take away the mark by which Python comes back to it.
fn still(tx: &Connection, page: &PageRef) -> Result<(), Refusal> {
    let moving = "SELECT 1 FROM store_projection_queue WHERE operation = 'move' AND (path = ?1 OR from_path = ?1)";
    if exists(tx, moving, [page.as_str()])? {
        return Err(Refusal::MovePending);
    }
    let owed = "SELECT 1 FROM sensitivity_owed WHERE key = ?1 UNION ALL \
                SELECT 1 FROM store_meta WHERE key IN ('sensitivity_unread:' || ?1, 'sensitivity_untold:' || ?1)";
    if exists(tx, owed, [page.as_str()])? { Err(Refusal::LineageOwed) } else { Ok(()) }
}

/// The last part of a page's name after its last dot, which custody records (`canonicity.custody_for_page`).
pub(super) fn format(page: &PageRef) -> &str {
    let name = page.as_str().rsplit('/').next().unwrap_or_default();
    match name.rsplit_once('.') {
        _ if page.is_markdown() => "markdown",
        Some((_, suffix)) if !suffix.is_empty() => suffix,
        _ => "unknown",
    }
}

fn fold(text: &str) -> String {
    casefold(&nfc(text))
}

/// `path_keys.record` for pages that the store did not hold.
fn key(tx: &Connection, created: &[&PageRef], unicode: Option<Version>) -> Result<(), Refusal> {
    if created.is_empty() {
        return Ok(());
    }
    let unicode = unicode.ok_or(Reason::RegistrySkew)?;
    let rule = format!("{FOLD}:{}", unicode.name);
    if !exists(tx, "SELECT 1 FROM store_meta WHERE key = 'store_path_key_fold' AND value = ?1", [rule])? {
        return Err(Reason::StoreSchema.into());
    }
    for page in created {
        let path = page.as_str();
        require_assigned(unicode, path).map_err(|_| Reason::PageUnported)?;
        let name = path.rsplit('/').next().unwrap_or_default();
        let name = page.is_markdown().then(|| fold(&name[..name.len() - ".md".len()]));
        let add = "INSERT OR IGNORE INTO store_path_keys(path, path_key, name_key) VALUES (?1, ?2, ?3)";
        tx.execute(add, params![path, fold(path), name])?;
    }
    Ok(())
}

/// The folders of `created` below which the store holds nothing yet (`case_check.new_folders`).
fn new_folders<'a>(tx: &Connection, created: &[&'a PageRef]) -> Result<Vec<&'a str>, Refusal> {
    let mut folders = Vec::new();
    for page in created {
        let mut path = page.as_str();
        while let Some((folder, _)) = path.rsplit_once('/') {
            let below = "SELECT 1 FROM store_path_keys WHERE path >= ?1 AND path < ?2 LIMIT 1";
            if exists(tx, below, [format!("{folder}/"), format!("{folder}/{AFTER}")])? {
                break;
            }
            folders.push(folder);
            path = folder;
        }
    }
    Ok(folders)
}

/// Refuse a new page or folder that differs from a stored one only by letter case or Unicode form. Python then names
/// the two, or finds that they never meet in one folder.
fn single_spelling(tx: &Connection, created: &[&PageRef], folders: &[&str]) -> Result<(), Refusal> {
    for page in created {
        let twin = "SELECT 1 FROM store_path_keys WHERE path_key = ?1 AND path <> ?2 LIMIT 1";
        if exists(tx, twin, [fold(page.as_str()).as_str(), page.as_str()])? {
            return Err(Refusal::CaseTwin);
        }
    }
    for folder in folders {
        let low = format!("{}/", fold(folder));
        let own = format!("{folder}/");
        let beside = "SELECT 1 FROM store_path_keys WHERE path_key >= ?1 AND path_key < ?2 \
                      AND substr(path, 1, length(?3)) <> ?3 LIMIT 1";
        if exists(tx, beside, params![low, format!("{low}{AFTER}"), own])? {
            return Err(Refusal::CaseTwin);
        }
    }
    Ok(())
}

#[cfg(test)]
pub(super) mod tests {
    use super::*;
    use crate::edge::text::history::{Change, HistoryEntry};
    use crate::edge::text::registry::Kept;
    use crate::json::J;
    use crate::schema::binding::edit::Edit;
    use crate::schema::binding::target::Target;

    const OLD: &str = "# A\n\nold\n";
    /// A page with a header.
    const HEADED: &str = "---\nstatus: active\n---\n\n# D\n";

    const LISTS: &str = "projects:\n  atlas:\n    folder: Atlas  # the big one\n";

    fn page(path: &str) -> PageRef {
        PageRef::new(path).unwrap()
    }

    fn base(text: &str) -> Base {
        Base { revision: 3, sha256: hex_digest(text.as_bytes()) }
    }

    fn entry(id: &str, of: &str, text: &str) -> Write {
        let change = Change {
            transition: HistoryId(id.into()),
            of: page(of),
            folder: page("_Compiled/history"),
            memory: "11111111-1111-4111-8111-111111111111".into(),
            at: "2026-03-10T09:00:21.250000Z".into(),
            operation: "edit_memory".into(),
            after_sha256: String::new(),
            units: Vec::new(),
            reason: None,
            audience: "owner".into(),
            surface: "mcp".into(),
            binding: J::Null,
            release: "1.0.0".into(),
        };
        Write::History(HistoryEntry::keep(change, text.as_bytes()).unwrap())
    }

    fn planned(writes: Vec<Write>) -> Result<usize, Refusal> {
        planned_as(true, writes)
    }

    fn planned_as(collection_free: bool, writes: Vec<Write>) -> Result<usize, Refusal> {
        let store = Connection::open_in_memory().unwrap();
        store.execute_batch("CREATE TABLE store_pages(path, revision, sha256, body, frontmatter_json)").unwrap();
        let bare = ["Notes/A.md", "Notes/B.md", "Notes/state.json", "_Schema/state.json", "_Schema/kinds.yaml"];
        let listed = [("Notes/D.md", HEADED), (PROJECTS, LISTS), ("Notes/project-keys.yaml", LISTS), ("_Schema/keys.yaml", LISTS)];
        for (path, text) in bare.map(|path| (path, OLD)).into_iter().chain(listed) {
            let held = params![path, 3, hex_digest(text.as_bytes()), text.as_bytes()];
            store.execute("INSERT INTO store_pages VALUES (?1, ?2, ?3, ?4, NULL)", held).unwrap();
        }
        images(&store, &Plan { collection_free, ..plan(writes) }).map(|images| images.len())
    }

    pub fn plan(writes: Vec<Write>) -> Plan {
        Plan {
            operation: "edit_memory".into(),
            writes,
            reads: Vec::new(),
            relations: None,
            landings: Vec::new(),
            entities: "Entities/".into(),
            meta: Vec::new(),
            records: None,
            derived: None,
            collection_free: true,
            governed: None,
            intents: Vec::new(),
            finish: Box::new(|_| J::Null),
        }
    }

    /// The type only names an entry. A wrong one would lose the page's text for good, with every hash in order.
    #[test]
    fn a_page_is_replaced_only_beside_the_entry_that_keeps_what_the_store_holds() {
        let id = "2222222211111111";
        let replace = |read: &str| {
            let (body, kept_by) = (Body::whole("# A\n\nnew\n"), HistoryId(id.into()));
            Write::Replace { page: page("Notes/A.md"), base: base(read), body, kept_by }
        };
        assert_eq!(planned(vec![entry(id, "Notes/A.md", OLD), replace(OLD)]), Ok(2));
        for wrong in [
            entry("0000000000000000", "Notes/A.md", OLD),
            entry(id, "Notes/B.md", OLD),
            entry(id, "Notes/A.md", "# A\n\nanother\n"),
        ] {
            assert_eq!(planned(vec![wrong, replace(OLD)]), Err(Refusal::BytesUnkept));
        }
        assert_eq!(planned(vec![replace(OLD)]), Err(Refusal::BytesUnkept));
        let moved = "# A\n\nanother\n";
        assert_eq!(planned(vec![entry(id, "Notes/A.md", moved), replace(moved)]), Err(Refusal::Conflict));
    }

    /// A page marked without its successor would vanish from the current ones, and nothing would stand in its place.
    #[test]
    fn a_page_is_superseded_only_beside_the_page_that_takes_its_place() {
        let marked = |path: &str, text: &str, by: &str| Write::Superseded {
            page: page(path),
            base: base(text),
            by: page(by),
            link: "Notes/C".into(),
            second: "2026-03-10T09:00:21Z".into(),
        };
        let created = || Write::Create { page: page("Notes/C.md"), body: Body::whole("# C\n") };
        let older = |by: &str| marked("Notes/D.md", HEADED, by);
        assert_eq!(planned(vec![older("Notes/C.md"), created()]), Ok(2));
        for wrong in [vec![older("Notes/C.md")], vec![older("Notes/A.md"), created()]] {
            assert_eq!(planned(wrong), Err(Refusal::BytesUnkept));
        }
        assert_eq!(planned(vec![marked("Notes/D.md", OLD, "Notes/C.md"), created()]), Err(Refusal::Conflict));
        // A page without a header can name no successor.
        assert_eq!(planned(vec![marked("Notes/A.md", OLD, "Notes/C.md"), created()]), Err(Refusal::EdgeCheck));
    }

    /// `State` needs no entry, so any other page that passes for one is lost. A registry changes every derived row.
    #[test]
    fn only_the_review_state_is_overwritten_without_an_entry() {
        let state = |path: &str| Write::State { page: page(path), base: Some(base(OLD)), body: Body::whole("{}") };
        assert_eq!(planned(vec![state("_Schema/state.json")]), Ok(1));
        for path in ["Notes/A.md", "Notes/state.json", "_Schema/kinds.yaml"] {
            assert_eq!(planned(vec![state(path)]), Err(Refusal::BytesUnkept), "{path}");
        }
        let create = |path: &str| Write::Create { page: page(path), body: Body::whole("{}") };
        assert_eq!(planned(vec![create("_Schema/new.yaml")]), Err(Refusal::PolicyChange));
        assert_eq!(planned(vec![create("Notes/A.md")]), Err(Refusal::Conflict));
        assert_eq!(planned(vec![create("Notes/C.md"), create("Notes/C.md")]), Err(Refusal::Conflict));
    }

    /// An overlay without its old bytes beside it could never be restored. A registry changes what a derived row means.
    #[test]
    fn a_registry_changes_only_beside_the_version_that_keeps_what_the_store_holds() {
        const KINDS: &str = "_Schema/kinds.yaml";
        const NEW: &str = "_Schema/new.yaml";
        let overlay = |path: &str, read: Option<&str>| {
            let (body, base) = (Body::whole("entries: {}\n"), read.map(base));
            Write::Registry(RegistryPage::Overlay { page: page(path), base, body, is_derived_from: true })
        };
        let kept = |of: &str, text: Option<&str>| {
            let at = page("_Schema/history/kinds/1.yaml");
            Write::Registry(RegistryPage::Kept(Kept::keep(at, page(of), &J::Obj(Vec::new()), text)))
        };
        let changed = |writes: Vec<Write>| planned_as(false, writes);
        assert_eq!(changed(vec![overlay(KINDS, Some(OLD)), kept(KINDS, Some(OLD))]), Ok(2));
        assert_eq!(changed(vec![overlay(NEW, None), kept(NEW, None)]), Ok(2));
        let whole = || vec![overlay(KINDS, Some(OLD)), kept(KINDS, Some(OLD))];
        assert_eq!(planned(whole()), Err(Refusal::PolicyChange));
        for wrong in [
            vec![overlay(KINDS, Some(OLD))],
            vec![kept(KINDS, Some(OLD))],
            vec![overlay(KINDS, Some(OLD)), kept(KINDS, Some("# A\n\nanother\n"))],
            vec![overlay(KINDS, Some(OLD)), kept(KINDS, None)],
            vec![overlay(KINDS, Some(OLD)), kept(NEW, Some(OLD))],
            vec![overlay(NEW, None), kept(NEW, Some(OLD))],
            vec![overlay("_Schema/state.json", Some(OLD)), kept("_Schema/state.json", Some(OLD))],
            vec![overlay("Notes/A.md", Some(OLD)), kept("Notes/A.md", Some(OLD))],
            vec![overlay(KINDS, Some(OLD)), kept(KINDS, Some(OLD)), overlay(NEW, None)],
        ] {
            assert_eq!(changed(wrong.clone()), Err(Refusal::BytesUnkept), "{wrong:?}");
        }
        assert_eq!(changed(vec![overlay(KINDS, Some("moved")), kept(KINDS, Some("moved"))]), Err(Refusal::Conflict));
        // Any other write of such a page stays refused, also beside a proven change of a registry.
        let create = Write::Create { page: page("_Schema/other.yaml"), body: Body::whole("{}") };
        let beside = whole().into_iter().chain([create]).collect();
        assert_eq!(changed(beside), Err(Refusal::PolicyChange));
    }

    fn listing(path: &str, read: &str, project: &str, is_put: bool) -> Write {
        let target = Target::parse("example.org/tools/lantern").unwrap();
        let edit = Edit { target, projects: vec![project.into()], is_put };
        Write::Registry(RegistryPage::Listing { page: page(path), base: base(read), edit })
    }

    /// This page keeps no version, so any other page that passes for it, or any other change of it, is lost for good.
    #[test]
    fn a_list_of_the_registry_of_projects_changes_alone_and_nothing_else_does() {
        assert_eq!(planned_as(false, vec![listing(PROJECTS, LISTS, "atlas", true)]), Ok(1));
        assert_eq!(planned(vec![listing(PROJECTS, LISTS, "atlas", true)]), Err(Refusal::PolicyChange));
        let kept = Kept::keep(page("_Schema/history/kinds/1.yaml"), page(PROJECTS), &J::Obj(Vec::new()), Some(LISTS));
        for wrong in [
            vec![listing("Notes/project-keys.yaml", LISTS, "atlas", true)],
            vec![listing("_Schema/keys.yaml", LISTS, "atlas", true)],
            vec![listing(PROJECTS, LISTS, "atlas", true), Write::Registry(RegistryPage::Kept(kept))],
        ] {
            assert_eq!(planned_as(false, wrong.clone()), Err(Refusal::BytesUnkept), "{wrong:?}");
        }
        assert_eq!(planned_as(false, vec![listing(PROJECTS, OLD, "atlas", true)]), Err(Refusal::Conflict));
        for (project, is_put) in [("kite", true), ("atlas", false)] {
            assert!(planned_as(false, vec![listing(PROJECTS, LISTS, project, is_put)]).is_err(), "{project}");
        }
    }

    /// Each such page is Python's to save: its file waits for its rename, was changed beside the store, or has no rows.
    #[test]
    fn a_registry_that_waits_is_left_alone() {
        let store = Connection::open_in_memory().unwrap();
        store
            .execute_batch(
                "CREATE TABLE store_held(path); CREATE TABLE store_derivation_queue(path, failed_code);
                 CREATE TABLE store_projection_queue(operation, path, from_path);
                 CREATE TABLE store_meta(key, value); CREATE TABLE sensitivity_owed(key)",
            )
            .unwrap();
        assert_eq!(free(&store, &page(PROJECTS)), Ok(()));
        for (row, refusal) in [
            ("store_held VALUES (?1)", Refusal::PathHeld),
            ("store_derivation_queue VALUES (?1, 'BROKEN')", Refusal::PathFailed),
            ("store_projection_queue VALUES ('move', ?1, NULL)", Refusal::MovePending),
            ("sensitivity_owed VALUES (?1)", Refusal::LineageOwed),
        ] {
            store.execute_batch("SAVEPOINT one").unwrap();
            store.execute(&format!("INSERT INTO {row}"), [PROJECTS]).unwrap();
            assert_eq!(free(&store, &page(PROJECTS)), Err(refusal));
            store.execute_batch("ROLLBACK TO one").unwrap();
        }
    }
}
