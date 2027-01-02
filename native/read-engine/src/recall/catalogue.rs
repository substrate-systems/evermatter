//! The context catalogue (`context_catalogue.py`): what exists in the vault, and the topics each entry joins.
//!
//! The rows change only when a fold commits, so the engine keeps the world it built from them until the
//! sidecar's token or the vocabulary that placed them changes, or another file is there.

use std::cmp::Ordering;
use std::collections::{BTreeSet, HashMap};
use std::sync::{Arc, Mutex};

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use crate::fold;
use crate::protocol::{Place, Reason};
use crate::resident::matrix::Token;
use crate::search::query::space;
use crate::silence::Silence;

use super::anchors;
use super::moment::Moment;

pub const ANCHOR: &str = "anchor";
pub const COLLECTION: &str = "collection";
/// `collection_profiles.RECORDS_PROFILE.name`.
const RECORDS: &str = "records";
const THREAD: &str = "thread";
pub const TOPIC: &str = "topic";

/// The vocabulary that places an entry: `read_engine_recall_state._map`.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Placement {
    /// Each spelling of a registered domain, and the domain that it resolves to.
    pub topics: HashMap<String, String>,
    /// The title, description and description origin of a domain's row.
    pub topic_rows: HashMap<String, (String, String, String)>,
    projects: HashMap<String, Vec<String>>,
    carried_projects: HashMap<String, Vec<String>>,
    carried_folders: Vec<(Vec<String>, Vec<String>)>,
    carried_tags: HashMap<String, Vec<String>>,
    homes: Vec<(Vec<String>, Vec<String>)>,
    home_parent: Vec<String>,
    /// The lifecycle classes that a map carries.
    pub carryable: Vec<String>,
    /// The managed root's prefix, which an entry's folder is read below.
    root_prefix: String,
    pub schema: i64,
    pub built: String,
}

impl Placement {
    /// The registered domain that a declared topic names (`vocabulary_resolution.resolve_topics`).
    pub fn domain(&self, topic: &str) -> Result<Option<&String>, Reason> {
        Ok(domain_key(topic)?.and_then(|key| self.topics.get(&key)))
    }
}

/// `context_views.Row`: one line's facts, before its state is read.
#[derive(Clone, Debug, PartialEq)]
pub struct Row {
    pub id: String,
    pub kind: String,
    pub anchor_kind: String,
    pub title: String,
    pub description: String,
    pub origin: String,
    pub reference: String,
    pub path: String,
    pub topics: Vec<String>,
    pub class: Option<String>,
    pub activity: String,
    pub collection_profile: String,
    /// The page that the activity is from, where it is not the row's own.
    pub lender: String,
    recency: Option<Moment>,
}

/// An activity, and the page that it is from (`context_views._Date`).
#[derive(Clone, Default)]
struct Date {
    recency: Option<Moment>,
    activity: String,
    lender: String,
}

/// What the owner may see: every entry with its topics, and the newest activity below each topic.
pub struct World {
    /// The rows of the map, in the order that it serves them: topics, then the carryable entries.
    pub map: Vec<Arc<Row>>,
    /// Every entry by its id and by its reference. Of two rows with one name, the first has it.
    pub named: HashMap<String, Arc<Row>>,
    /// Whether the catalogue holds no entry at all.
    pub empty: bool,
    /// What the catalogue says of each page, by its path. Of two entries with one page, the last speaks for it.
    pub carriers: HashMap<String, Carrier>,
    /// The manifests of the Records collections, by their paths.
    pub records: Vec<String>,
    /// The newest revision of the thread that each older revision belongs to, by their paths.
    pub newest: HashMap<String, String>,
    /// The skills and the collections, as a listing of them reads their entries.
    pub offers: Vec<Offer>,
}

/// A skill or a collection that the owner may be offered (`context_catalogue.Entry`).
pub struct Offer {
    pub id: String,
    pub path: String,
    pub reference: String,
    pub title: String,
    pub description: String,
    /// The name of a skill, or nothing, when to use it, and how the owner lets it be offered.
    pub skill: String,
    pub when: String,
    pub mode: String,
    pub class: Option<String>,
    /// The domains that the page itself declares.
    pub domains: BTreeSet<String>,
}

/// What a full fold that notes corrections leaves under `entry_tags_filled` (`context_catalogue.CORRECTIONS_FILLED`).
const CORRECTIONS_FILLED: &str = "2";

/// A page as the catalogue's entry for it names it (`context_catalogue.CatalogueRow`).
#[derive(Clone, Debug, PartialEq)]
pub struct Carrier {
    pub reference: String,
    pub title: String,
    pub status: String,
    pub collection: bool,
    /// The name of a skill, or nothing, and how the owner lets it be offered.
    pub skill: String,
    pub skill_mode: String,
    pub class: Option<String>,
    /// What the page corrected, for a reader that quotes one line of it (`page_preview.to_row`), or nothing.
    pub corrections: String,
}

/// The rules that a fold reads the kind and the class of a page by. They can change without a write of a page, as with a
/// release, and then the rows of an older fold stand under the stamp of today.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The hash of the activation conventions.
    conventions: String,
    /// The digest of the status registry that is shipped, for a fold that met no other label.
    statuses: String,
    /// The status registry of the vault: its instance, the revision of its binding and its digest. Nothing when it
    /// cannot be read now.
    vault_statuses: Option<(String, Option<String>, String)>,
}

impl Rules {
    /// Whether these are the rules of the fold that recorded `conventions` and `statuses` (`_Fold._owes_full`).
    fn hold(&self, conventions: Option<&str>, statuses: Option<&str>) -> bool {
        // `json.dumps(list(Basis.dependency))`, whose second text is a list of its own when the vault's registry was read.
        let Some((form, of)) = statuses.and_then(|text| serde_json::from_str::<(String, String)>(text).ok()) else {
            return false;
        };
        let same = match form.as_str() {
            "public" => of == self.statuses,
            "instances:v1" => serde_json::from_str::<Vec<(String, Option<String>, String)>>(&of)
                .is_ok_and(|read| read.iter().all(|one| Some(one) == self.vault_statuses.as_ref())),
            _ => false,
        };
        same && conventions == Some(self.conventions.as_str())
    }
}

/// The state that the index and the catalogue have once they followed every commit.
pub struct Current<'a> {
    pub freshness_key: &'a str,
    /// The hash of the project registry.
    pub projects: &'a str,
    /// `json.dumps(list(index.token()))` of the activation index that the anchors mirror.
    pub activation_token: &'a str,
    pub rules: &'a Rules,
}

/// What the index and the catalogue have not followed yet. Their rows are whole, and older than the store. It belongs to
/// a request and not to the `World`, which many requests share.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Lag {
    /// The last whole fold read the pages by other rules, so any row can have the kind or the class of before.
    pub rules: bool,
    /// The activation index was built with other projects, or without a collection (`anchors::misbuilt`).
    pub misbuilt: bool,
    /// The activation index is behind. A fold can stamp the catalogue with a newer state than its index has.
    pub index: bool,
    /// The pages of the store, or the index, have moved since the last fold.
    pub pages: bool,
    /// Entries wait for a fold of their own.
    pub entries: bool,
}

impl Lag {
    /// Whether the rows are only older than the store. `trail` can serve such rows, and no others.
    pub fn trails(self) -> bool {
        (self.index || self.pages) && !(self.entries || self.rules || self.misbuilt)
    }

    /// Why a recall is not served now. Entries come first: Python leaves their pages out of parts of the reply, while
    /// it serves the rows of an older index or fold as they are.
    pub fn reason(self) -> Option<Reason> {
        match self {
            Lag { entries: true, .. } => Some(Reason::EntriesBehind),
            Lag { rules: true, .. } => Some(Reason::RegistryBehind),
            Lag { misbuilt: true, .. } | Lag { index: true, .. } => Some(Reason::IndexBehind),
            Lag { pages: true, .. } => Some(Reason::CatalogueBehind),
            _ => None,
        }
    }
}

struct Entry {
    row: Row,
    status: String,
    skill: String,
    skill_mode: String,
    skill_when: String,
    corrections: String,
    thread_key: String,
    thread_order: String,
    projects: Vec<String>,
    tags: Vec<String>,
}

impl Entry {
    fn offer(&self, domains: BTreeSet<String>) -> Offer {
        let Row { id, path, reference, title, description, class, .. } = &self.row;
        Offer {
            id: id.clone(),
            path: path.clone(),
            reference: reference.clone(),
            title: title.clone(),
            description: description.clone(),
            skill: self.skill.clone(),
            when: self.skill_when.clone(),
            mode: self.skill_mode.clone(),
            class: class.clone(),
            domains,
        }
    }

    fn carrier(&self) -> Carrier {
        let Row { reference, title, kind, class, .. } = &self.row;
        Carrier {
            reference: reference.clone(),
            title: title.clone(),
            status: self.status.clone(),
            collection: kind == COLLECTION,
            skill: self.skill.clone(),
            skill_mode: self.skill_mode.clone(),
            class: class.clone(),
            corrections: self.corrections.clone(),
        }
    }
}

/// The world that the catalogue's rows describe, whatever `lag` says of them. A replaced Source is left out.
pub fn world(conn: &Connection, place: &Place, placement: &Placement, silence: &Silence) -> Result<Arc<World>, Reason> {
    type Known = Option<(Place, Token, Placement, Silence, Arc<World>)>;
    static KNOWN: Mutex<Known> = Mutex::new(None);
    let lost = |_: rusqlite::Error| Reason::StoreError;
    let token = Token::read(conn).map_err(lost)?;
    let known = || KNOWN.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some((from, at, by, without, world)) = known().as_ref() {
        if from == place && *at == token && by == placement && without == silence {
            return Ok(world.clone());
        }
    }
    let edges = pairs(conn, "SELECT entry_id, target_path FROM membership_edges").map_err(lost)?;
    let mut entries = entries(conn)?;
    entries.retain(|(entry, _)| !silence.covers(&entry.row.path));
    let world = Arc::new(build(entries, &edges, placement)?);
    *known() = Some((place.clone(), token, placement.clone(), silence.clone(), world.clone()));
    Ok(world)
}

pub fn meta(conn: &Connection, key: &str) -> rusqlite::Result<Option<String>> {
    conn.prepare_cached("SELECT value FROM catalogue_meta WHERE key = ?")?
        .query_row([key], |row| row.get(0))
        .optional()
}

/// How far the index and the catalogue are behind. A catalogue of another schema, or one that no fold has finished, has
/// no rows to be behind with, so it refuses.
pub fn lag(
    conn: &Connection,
    activation: &Connection,
    placement: &Placement,
    current: &Current,
) -> Result<Lag, Reason> {
    let lost = |_: rusqlite::Error| Reason::StoreError;
    let schema: Option<i64> = conn
        .query_row("SELECT value FROM meta WHERE key = 'schema_version'", [], |row| row.get(0))
        .optional()
        .map_err(lost)?;
    if schema != Some(placement.schema) {
        return Err(Reason::VersionMismatch);
    }
    let is = |key: &str, expected: &str| Ok(meta(conn, key).map_err(lost)?.as_deref() == Some(expected));
    if !is("built", &placement.built)? || !is("entry_tags_filled", CORRECTIONS_FILLED)? {
        return Err(Reason::IndexMissing);
    }
    let read = |key: &str| meta(conn, key).map_err(lost);
    Ok(Lag {
        rules: !current.rules.hold(read("conventions_hash")?.as_deref(), read("status_dependency")?.as_deref()),
        misbuilt: anchors::misbuilt(activation, current.projects)?,
        index: anchors::meta(activation, "freshness_key")?.as_deref() != Some(current.freshness_key),
        pages: !is("freshness_key", current.freshness_key)? || !is("activation_token", current.activation_token)?,
        entries: conn.query_row("SELECT EXISTS (SELECT 1 FROM pending)", [], |row| row.get(0)).map_err(lost)?,
    })
}

fn pairs(conn: &Connection, sql: &str) -> rusqlite::Result<HashMap<String, Vec<String>>> {
    let mut found: HashMap<String, Vec<String>> = HashMap::new();
    let mut statement = conn.prepare(sql)?;
    let mut rows = statement.query([])?;
    while let Some(row) = rows.next()? {
        found.entry(row.get(0)?).or_default().push(row.get(1)?);
    }
    Ok(found)
}

fn entries(conn: &Connection) -> Result<Vec<(Entry, Vec<String>)>, Reason> {
    let lost = |_: rusqlite::Error| Reason::StoreError;
    let mut topics = pairs(conn, "SELECT entry_id, raw FROM declared_topics_raw").map_err(lost)?;
    let mut projects = pairs(conn, "SELECT entry_id, project_key FROM entry_projects").map_err(lost)?;
    let mut tags = pairs(conn, "SELECT entry_id, tag FROM entry_tags").map_err(lost)?;
    let mut statement = conn
        .prepare(
            "SELECT entry_id, kind, anchor_kind, path, ref, title, description, description_origin, \
             lifecycle_class, activity, thread_key, thread_order, collection_profile, status, skill, skill_mode, skill_when, corrections \
             FROM entries ORDER BY entry_id",
        )
        .map_err(lost)?;
    let mut rows = statement.query([]).map_err(lost)?;
    let mut found = Vec::new();
    while let Some(row) = rows.next().map_err(lost)? {
        let text = |at: usize| row.get::<_, String>(at).map_err(lost);
        let id = text(0)?;
        let path = text(3)?;
        let named: Option<String> = row.get(4).map_err(lost)?;
        let activity = text(9)?;
        let reference = [named.unwrap_or_default(), path.clone(), id.clone()]
            .into_iter()
            .find(|name| !name.is_empty())
            .unwrap_or_default();
        let entry = Entry {
            thread_key: text(10)?,
            thread_order: text(11)?,
            projects: projects.remove(&id).unwrap_or_default(),
            tags: tags.remove(&id).unwrap_or_default(),
            status: text(13)?,
            skill: text(14)?,
            skill_mode: text(15)?,
            skill_when: text(16)?,
            corrections: text(17)?,
            row: Row {
                kind: text(1)?,
                anchor_kind: text(2)?,
                path,
                reference,
                title: text(5)?,
                description: text(6)?,
                origin: text(7)?,
                topics: Vec::new(),
                class: row.get(8).map_err(lost)?,
                recency: Moment::parse(&activity)?,
                activity,
                lender: String::new(),
                collection_profile: text(12)?,
                id: id.clone(),
            },
        };
        found.push((entry, topics.remove(&id).unwrap_or_default()));
    }
    Ok(found)
}

/// `_world_rows` over `ContextCatalogue.memberships`, then `_view_rows` of the map.
fn build(
    entries: Vec<(Entry, Vec<String>)>,
    edges: &HashMap<String, Vec<String>>,
    placement: &Placement,
) -> Result<World, Reason> {
    let carriers = entries
        .iter()
        .filter(|(entry, _)| !entry.row.path.is_empty())
        .map(|(entry, _)| (entry.row.path.clone(), entry.carrier()))
        .collect();
    let records = entries
        .iter()
        .filter(|(entry, _)| entry.row.collection_profile == RECORDS)
        .map(|(entry, _)| entry.row.path.clone())
        .collect();
    let newest_revisions = revisions(entries.iter().map(|(entry, _)| entry));
    let mut offers = Vec::new();
    for (entry, declared) in &entries {
        if !entry.row.path.is_empty() && (!entry.skill.is_empty() || entry.row.kind == COLLECTION) {
            offers.push(entry.offer(placement.declared(declared)?));
        }
    }
    let mut own: HashMap<String, BTreeSet<String>> = HashMap::new();
    for (entry, declared) in &entries {
        own.insert(entry.row.id.clone(), placement.own(entry, declared)?);
    }
    let reached: Vec<(&String, BTreeSet<String>)> = edges
        .iter()
        .map(|(id, targets)| (id, targets.iter().filter_map(|target| own.get(target)).flatten().cloned().collect()))
        .collect();
    for (id, topics) in reached {
        if let Some(own) = own.get_mut(id) {
            own.extend(topics);
        }
    }
    let mut newest: HashMap<String, Date> = HashMap::new();
    for (entry, _) in &entries {
        for key in &entry.projects {
            newest.entry(key.clone()).or_default().take_later(&entry.row.date());
        }
    }
    let mut heads: HashMap<String, usize> = HashMap::new();
    let mut threads: Vec<Entry> = Vec::new();
    let mut served: Vec<Entry> = Vec::new();
    for (entry, _) in entries {
        if entry.row.kind != THREAD {
            served.push(entry);
            continue;
        }
        match heads.get(&entry.thread_key) {
            None => {
                heads.insert(entry.thread_key.clone(), threads.len());
                threads.push(entry);
            }
            Some(&at) => {
                let head = &threads[at];
                if (&entry.thread_order, &entry.row.id) > (&head.thread_order, &head.row.id) {
                    threads[at] = entry;
                }
            }
        }
    }
    served.extend(threads);
    let empty = served.is_empty();
    let mut below: HashMap<String, Date> = HashMap::new();
    let mut rows = Vec::new();
    for Entry { mut row, projects, .. } in served {
        if row.activity.is_empty() {
            let mut best = Date::default();
            projects.iter().filter_map(|key| newest.get(key)).for_each(|date| best.take_later(date));
            Date { recency: row.recency, activity: row.activity, lender: row.lender } = best;
        }
        row.topics = own.remove(&row.id).unwrap_or_default().into_iter().collect();
        for key in &row.topics {
            below.entry(key.clone()).or_default().take_later(&row.date());
        }
        rows.push(Arc::new(row));
    }
    let mut named: HashMap<String, Arc<Row>> = HashMap::with_capacity(2 * rows.len());
    for row in &rows {
        for name in [&row.id, &row.reference] {
            named.entry(name.clone()).or_insert_with(|| row.clone());
        }
    }
    rows.retain(|row| {
        [ANCHOR, COLLECTION, THREAD].contains(&row.kind.as_str())
            && row.class.as_ref().is_some_and(|class| placement.carryable.contains(class))
    });
    let mut map = Vec::with_capacity(below.len() + rows.len());
    for (key, date) in below {
        map.push(Arc::new(placement.topic_row(&key, date)?));
    }
    order(&mut map);
    order(&mut rows);
    map.append(&mut rows);
    Ok(World { map, named, empty, carriers, records, newest: newest_revisions, offers })
}

/// `working_set.task_candidates`: a thread leads as its newest revision.
fn revisions<'e>(entries: impl Iterator<Item = &'e Entry>) -> HashMap<String, String> {
    let mut heads: HashMap<&str, &Entry> = HashMap::new();
    let mut threads: HashMap<&str, &str> = HashMap::new();
    for entry in entries.filter(|entry| !entry.row.path.is_empty()) {
        // Of two entries with one page, the last speaks for it.
        threads.insert(&entry.row.path, &entry.thread_key);
        if entry.row.kind != THREAD || entry.thread_key.is_empty() {
            continue;
        }
        let head = heads.entry(&entry.thread_key).or_insert(entry);
        if (&entry.thread_order, &entry.row.id) > (&head.thread_order, &head.row.id) {
            *head = entry;
        }
    }
    let head = |thread: &str| heads.get(thread).map(|head| head.row.path.as_str());
    let older = threads.into_iter().filter_map(|(path, thread)| Some((path, head(thread).filter(|head| *head != path)?)));
    older.map(|(path, head)| (path.to_owned(), head.to_owned())).collect()
}

impl Date {
    /// `context_views._later`: the later of the two, and the one already held when neither is.
    fn take_later(&mut self, other: &Date) {
        if other.recency > self.recency {
            self.clone_from(other);
        }
    }
}

impl Row {
    fn date(&self) -> Date {
        let lender = if self.lender.is_empty() { &self.path } else { &self.lender };
        Date { recency: self.recency, activity: self.activity.clone(), lender: lender.clone() }
    }
}

/// `_ordered`: the newest activity first, then by reference and entry.
fn order(rows: &mut [Arc<Row>]) {
    rows.sort_by(|left, right| {
        let names = || (&left.reference, &left.id).cmp(&(&right.reference, &right.id));
        match right.recency.cmp(&left.recency) {
            Ordering::Equal => names(),
            other => other,
        }
    });
}

impl Placement {
    /// The domains that an entry's own topics name (`vocabulary_resolution.resolve_topics`).
    fn declared(&self, declared: &[String]) -> Result<BTreeSet<String>, Reason> {
        let mut found = BTreeSet::new();
        for raw in declared {
            found.extend(self.domain(raw)?.cloned());
        }
        Ok(found)
    }

    /// The topics that an entry joins itself: declared, by project, by carrier, and by the home that holds it.
    fn own(&self, entry: &Entry, declared: &[String]) -> Result<BTreeSet<String>, Reason> {
        let mut found = self.declared(declared)?;
        let mut join = |topics: Option<&Vec<String>>| found.extend(topics.into_iter().flatten().cloned());
        for key in &entry.projects {
            join(self.projects.get(key));
            join(self.carried_projects.get(key));
        }
        let folder = self.folder(&entry.row.path)?;
        for (parts, topics) in &self.carried_folders {
            if !parts.is_empty() && folder.starts_with(parts.as_slice()) {
                join(Some(topics));
            }
        }
        for tag in &entry.tags {
            join(self.carried_tags.get(tag));
        }
        if let Some(below) = folder.strip_prefix(self.home_parent.as_slice()) {
            let mut best: Option<&(Vec<String>, Vec<String>)> = None;
            for home in &self.homes {
                if below.starts_with(home.0.as_slice()) && best.is_none_or(|best| home.0.len() > best.0.len()) {
                    best = Some(home);
                }
            }
            join(best.map(|home| &home.1));
        }
        Ok(found)
    }

    /// `folder_of`: the folded segments of the folder below the managed root.
    fn folder(&self, path: &str) -> Result<Vec<String>, Reason> {
        let Some(below) = path.strip_prefix(&self.root_prefix) else {
            return Ok(Vec::new());
        };
        let Some((folder, _)) = below.rsplit_once('/') else {
            return Ok(Vec::new());
        };
        folder.split('/').map(|part| fold::casefold(part).ok_or(Reason::PageUnported)).collect()
    }

    fn topic_row(&self, key: &str, Date { recency, activity, lender }: Date) -> Result<Row, Reason> {
        let (title, description, origin) = self.topic_rows.get(key).ok_or(Reason::BadFrame)?;
        Ok(Row {
            id: format!("{TOPIC}:{key}"),
            kind: TOPIC.to_owned(),
            anchor_kind: String::new(),
            title: title.clone(),
            description: description.clone(),
            origin: origin.clone(),
            reference: key.to_owned(),
            path: String::new(),
            topics: Vec::new(),
            class: None,
            activity,
            collection_profile: String::new(),
            lender,
            recency,
        })
    }
}

/// `source_taxonomy.normalize`: the registry key that a declared value spells, None for one that has no key.
fn domain_key(raw: &str) -> Result<Option<String>, Reason> {
    // Python transliterates other letters and decodes entities.
    if !raw.is_ascii() || raw.contains('&') {
        return Err(Reason::PageUnported);
    }
    let mut key = String::new();
    let text = raw.trim_matches(space).to_ascii_lowercase();
    let mut pending = false;
    for (at, c) in text.char_indices() {
        let bytes = text.as_bytes();
        if c == ',' && at > 0 && bytes[at - 1].is_ascii_digit() && bytes.get(at + 1).is_some_and(u8::is_ascii_digit) {
            continue;
        }
        if c.is_ascii_alphanumeric() {
            if pending && !key.is_empty() {
                key.push('-');
            }
            pending = false;
            key.push(c);
        } else {
            pending = true;
        }
    }
    Ok((!key.is_empty()).then_some(key))
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use crate::protocol::FileIdentity;

    use super::*;

    fn placement() -> Placement {
        serde_json::from_str(
            r#"{"topics": {}, "topic_rows": {}, "projects": {}, "carried_projects": {}, "carried_folders": [],
                "carried_tags": {}, "homes": [], "home_parent": [], "carryable": [], "root_prefix": "",
                "schema": 7, "built": "whole"}"#,
        )
        .unwrap()
    }

    /// A catalogue that is put back from a copy counts on to a number that it had before. A world that is kept by the
    /// number alone hides each page that was saved since.
    #[test]
    fn a_world_is_kept_for_one_file_and_for_its_own_schema_number() {
        let catalogue = |title: &str, schema: i64| {
            let conn = Connection::open_in_memory().unwrap();
            conn.execute_batch(&format!(
                "CREATE TABLE meta (key TEXT PRIMARY KEY, value);
                 INSERT INTO meta VALUES ('epoch', 1), ('generation', 4), ('instance', 9);
                 CREATE TABLE membership_edges (entry_id TEXT, target_path TEXT);
                 CREATE TABLE declared_topics_raw (entry_id TEXT, raw TEXT);
                 CREATE TABLE entry_projects (entry_id TEXT, project_key TEXT);
                 CREATE TABLE entry_tags (entry_id TEXT, tag TEXT);
                 CREATE TABLE entries (entry_id TEXT, kind TEXT, anchor_kind TEXT, path TEXT, ref TEXT, title TEXT,
                     description TEXT, description_origin TEXT, lifecycle_class TEXT, activity TEXT, thread_key TEXT,
                     thread_order TEXT, collection_profile TEXT, status TEXT, skill TEXT, skill_mode TEXT, skill_when TEXT,
                     corrections TEXT);
                 INSERT INTO entries VALUES
                     ('oil', 'anchor', 'entity', 'oil.md', NULL, '{title}', '', '', NULL, '', '', '', '', '', '', '', '', '');
                 PRAGMA schema_version = {schema};",
            ))
            .unwrap();
            conn
        };
        let title = |conn: &Connection, ino: u64| {
            let place = (PathBuf::from("catalogue"), Some(FileIdentity { dev: 1, ino }));
            world(conn, &place, &placement(), &Silence::default()).unwrap().carriers["oil.md"].title.clone()
        };
        assert_eq!(title(&catalogue("Sable oil", 40), 1), "Sable oil");
        assert_eq!(title(&catalogue("Ivory oil", 40), 1), "Sable oil", "control: nothing tells these two states apart");
        assert_eq!(title(&catalogue("Ivory oil", 41), 1), "Ivory oil", "put back into the same file");
        assert_eq!(title(&catalogue("Amber oil", 41), 2), "Amber oil", "another file at the same path");
    }

    /// A project and a topic show the date of another page. Once that page is gone, nothing else tells whose it was.
    #[test]
    fn a_borrowed_date_names_the_page_that_it_is_from() {
        let entry = |id: &str, path: &str, activity: &str, topics: &[&str]| {
            let row = Row {
                id: id.into(),
                kind: ANCHOR.into(),
                anchor_kind: String::new(),
                title: id.into(),
                description: String::new(),
                origin: String::new(),
                reference: id.into(),
                path: path.into(),
                topics: Vec::new(),
                class: None,
                activity: activity.into(),
                collection_profile: String::new(),
                lender: String::new(),
                recency: Moment::parse(activity).unwrap(),
            };
            let entry = Entry {
                row,
                status: String::new(),
                skill: String::new(),
                skill_mode: String::new(),
                skill_when: String::new(),
                corrections: String::new(),
                thread_key: String::new(),
                thread_order: String::new(),
                projects: vec!["pier".into()],
                tags: Vec::new(),
            };
            (entry, topics.iter().map(|topic| (*topic).to_owned()).collect())
        };
        let tides = || "tides".to_owned();
        let placement = Placement {
            topics: HashMap::from([(tides(), tides())]),
            topic_rows: HashMap::from([(tides(), Default::default())]),
            ..placement()
        };
        let entries = vec![
            entry("first", "first.md", "2031-05-01", &["tides"]),
            entry("newest", "newest.md", "2031-05-03", &[]),
            entry("as new", "as new.md", "2031-05-03", &[]),
            entry("project:pier", "", "", &["tides"]),
        ];
        let world = build(entries, &HashMap::new(), &placement).unwrap();
        let date = |row: &Row| (row.activity.clone(), row.lender.clone());
        let lent = ("2031-05-03".to_owned(), "newest.md".to_owned());
        assert_eq!(date(&world.named["project:pier"]), lent, "of two pages with one date, the first");
        assert_eq!(date(&world.map[0]), lent, "a topic has it from the project, and the project from the page");
        assert_eq!(date(&world.named["first"]), ("2031-05-01".to_owned(), String::new()), "its own date");
    }

    /// A recall that misses one of these serves the rows of before a save as the ones of now.
    #[test]
    fn each_thing_that_a_catalogue_has_not_followed_is_a_lag() {
        let placement = placement();
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value);
             CREATE TABLE catalogue_meta (key TEXT PRIMARY KEY, value TEXT);
             CREATE TABLE pending (path TEXT);
             INSERT INTO meta VALUES ('schema_version', 7);
             INSERT INTO catalogue_meta VALUES
                 ('entry_tags_filled', '2'), ('freshness_key', 'pages 2'), ('activation_token', 'index 2'),
                 ('conventions_hash', 'conventions 2'), ('status_dependency', '[\"public\", \"pack 2\"]');",
        )
        .unwrap();
        let index = Connection::open_in_memory().unwrap();
        index
            .execute_batch(
                "CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT);
                 INSERT INTO index_meta VALUES ('freshness_key', 'pages 2'), ('project_registry_hash', 'projects 2');",
            )
            .unwrap();
        let rules = Rules {
            conventions: "conventions 2".into(),
            statuses: "pack 2".into(),
            vault_statuses: Some(("public".into(), None, "vault 2".into())),
        };
        let of = |freshness_key: &str, activation_token: &str, projects: &str| {
            lag(&conn, &index, &placement, &Current { freshness_key, activation_token, projects, rules: &rules })
        };
        let now = || of("pages 2", "index 2", "projects 2").map(|lag| (lag.index, lag.pages, lag.entries));
        assert_eq!(now(), Err(Reason::IndexMissing), "no fold has finished");
        conn.execute("INSERT INTO catalogue_meta VALUES ('built', 'whole')", []).unwrap();
        assert_eq!(now(), Ok((false, false, false)));
        let behind = |index, pages, entries| Lag { rules: false, misbuilt: false, index, pages, entries };
        assert_eq!(of("pages 2", "index 3", "projects 2").unwrap(), behind(false, true, false));
        let other_projects = of("pages 2", "index 2", "projects 3").unwrap();
        assert_eq!(other_projects, Lag { misbuilt: true, ..behind(false, false, false) });
        assert_eq!((other_projects.reason(), other_projects.trails()), (Some(Reason::IndexBehind), false));
        let older = of("pages 3", "index 2", "projects 2").unwrap();
        assert_eq!((older, older.trails()), (behind(true, true, false), true));
        let stamped = |key: &str, value: &str| {
            index.execute("INSERT OR REPLACE INTO index_meta VALUES (?, ?)", [key, value]).unwrap();
        };
        stamped("freshness_key", "pages 1");
        assert_eq!(now(), Ok((true, false, false)), "a fold with the new stamp over an older index");
        stamped("freshness_key", "pages 2");
        stamped("store_unread", "1");
        let unread = of("pages 2", "index 2", "projects 2").unwrap();
        assert!(unread.misbuilt && !unread.trails(), "a build that could not read the collections of the store");
        index.execute("DELETE FROM index_meta WHERE key = 'store_unread'", []).unwrap();
        let folded_by = |key: &str, value: &str| {
            conn.execute("UPDATE catalogue_meta SET value = ? WHERE key = ?", [value, key]).unwrap();
            of("pages 2", "index 2", "projects 2").unwrap().reason()
        };
        for (key, held, others) in [
            ("conventions_hash", "conventions 2", vec!["conventions 1"]),
            ("status_dependency", r#"["public", "pack 2"]"#, vec![r#"["public", "pack 1"]"#, r#"["REGISTRY_UNAVAILABLE", ""]"#]),
            (
                "status_dependency",
                r#"["instances:v1", "[[\"public\",null,\"vault 2\"]]"]"#,
                vec![
                    r#"["instances:v1", "[[\"public\",null,\"vault 1\"]]"]"#,
                    r#"["instances:v1", "[[\"public\",\"another binding\",\"vault 2\"]]"]"#,
                    r#"["instances:v1", "[[\"public\",null,\"vault 2\"],[\"one more\",null,\"vault 2\"]]"]"#,
                ],
            ),
        ] {
            for other in others {
                assert_eq!(folded_by(key, other), Some(Reason::RegistryBehind), "{other}");
            }
            assert_eq!(folded_by(key, held), None, "{held}");
        }
        conn.execute("INSERT INTO pending VALUES ('a page')", []).unwrap();
        assert_eq!(now(), Ok((false, false, true)));
        let all = of("pages 3", "index 3", "projects 3").unwrap();
        assert_eq!((all.reason(), all.trails()), (Some(Reason::EntriesBehind), false));
    }
}
