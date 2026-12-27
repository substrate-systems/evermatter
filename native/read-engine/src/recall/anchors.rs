//! The activation index (`working_set_index.py`): the anchors a turn can reach, by the words that name them.
//!
//! Loaded whole and kept until the sidecar's write token changes, as Python keeps its rows, or another file is there.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::{Arc, Mutex};

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use crate::protocol::{Place, Reason};
use crate::resident::matrix::Token;

/// `read_engine_recall_state._anchors`.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Shape {
    pub schema: i64,
    /// The relations that say something about an anchor and name no neighbour of it.
    pub not_neighbours: HashSet<String>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Anchor {
    pub id: String,
    pub path: String,
    pub reference: Option<String>,
    pub title: String,
    pub kind: String,
    pub lifecycle: String,
    pub signature: String,
    pub aliases: Vec<String>,
    pub terms: Vec<String>,
    pub categories: Vec<String>,
    /// The other page, the relation, and whether it points here.
    pub links: Vec<(String, String, String)>,
    /// The pages it is linked to, in path order.
    pub neighbourhood: BTreeSet<String>,
    /// Those of them that are anchors themselves.
    pub anchor_neighbourhood: BTreeSet<String>,
    pub entity_type: String,
    pub relationship: String,
    pub row_ref: String,
}

#[derive(Default)]
pub struct Anchors {
    pub token: Token,
    /// In `anchor_id` order.
    pub rows: Vec<Anchor>,
    at: HashMap<String, usize>,
    /// How many anchors a term of a title or an alias names (`term_anchor_counts`).
    pub term_counts: HashMap<String, i64>,
}

impl Anchor {
    /// `working_set_resolve.anchor_ref`: what a reply calls it.
    pub fn name(&self) -> &str {
        let names = [self.reference.as_deref().unwrap_or_default(), &self.path, &self.id];
        names.into_iter().find(|name| !name.is_empty()).unwrap_or_default()
    }
}

impl Anchors {
    pub fn get(&self, id: &str) -> Option<&Anchor> {
        self.at.get(id).map(|&at| &self.rows[at])
    }
}

pub fn anchors(conn: &Connection, place: &Place, shape: &Shape) -> Result<Arc<Anchors>, Reason> {
    type Known = Option<(Place, Shape, Arc<Anchors>)>;
    static KNOWN: Mutex<Known> = Mutex::new(None);
    let lost = |_: rusqlite::Error| Reason::StoreError;
    let schema: Option<i64> = conn
        .query_row("SELECT value FROM meta WHERE key = 'schema_version'", [], |row| row.get(0))
        .optional()
        .map_err(lost)?;
    if schema != Some(shape.schema) {
        return Err(Reason::VersionMismatch);
    }
    let token = Token::read(conn).map_err(lost)?;
    let known = || KNOWN.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some((from, by, anchors)) = known().as_ref() {
        if from == place && anchors.token == token && by == shape {
            return Ok(anchors.clone());
        }
    }
    let read = Arc::new(load(conn, shape, token).map_err(lost)?);
    *known() = Some((place.clone(), shape.clone(), read.clone()));
    Ok(read)
}

/// Whether the index was built with another project registry, or without a collection that its build could not read
/// (`working_set_runtime.ensure_index`). A build that changes no anchor moves its stamps and not its token, so they are
/// read for each request.
pub fn misbuilt(conn: &Connection, projects: &str) -> Result<bool, Reason> {
    Ok(meta(conn, "project_registry_hash")?.as_deref() != Some(projects)
        || meta(conn, "store_unread")?.is_some_and(|unread| !unread.is_empty()))
}

/// What a build of the index recorded beside its anchors. `freshness_key` is the vault's state that it read.
pub fn meta(conn: &Connection, key: &str) -> Result<Option<String>, Reason> {
    conn.prepare_cached("SELECT value FROM index_meta WHERE key = ?")
        .and_then(|mut statement| statement.query_row([key], |row| row.get(0)).optional())
        .map_err(|_| Reason::StoreError)
}

fn load(conn: &Connection, shape: &Shape, token: Token) -> rusqlite::Result<Anchors> {
    let mut aliases = lists(conn, "SELECT anchor_id, alias FROM anchor_aliases ORDER BY anchor_id, alias")?;
    let mut categories = lists(conn, "SELECT anchor_id, category FROM anchor_categories ORDER BY anchor_id, category")?;
    let mut terms = lists(conn, "SELECT anchor_id, term FROM anchor_term_rows ORDER BY anchor_id, term")?;
    let mut entity_types = lists(conn, "SELECT anchor_id, entity_type FROM anchor_entity_types")?;
    let mut relationships = lists(conn, "SELECT anchor_id, relationship FROM anchor_relationships")?;
    let mut row_refs = lists(conn, "SELECT anchor_id, row_ref FROM anchor_rows")?;
    let mut links: HashMap<String, Vec<(String, String, String)>> = HashMap::new();
    let mut statement = conn.prepare(
        "SELECT anchor_id, other_path, relation_type, direction FROM anchor_links \
         ORDER BY anchor_id, other_path, relation_type, direction",
    )?;
    let mut found = statement.query([])?;
    while let Some(row) = found.next()? {
        links.entry(row.get(0)?).or_default().push((row.get(1)?, row.get(2)?, row.get(3)?));
    }
    let mut statement = conn.prepare("SELECT path FROM anchors")?;
    let paths = statement.query_map([], |row| row.get(0))?.collect::<rusqlite::Result<HashSet<String>>>()?;
    let mut statement = conn
        .prepare("SELECT anchor_id, path, ref, title, kind, lifecycle, signature FROM anchors ORDER BY anchor_id")?;
    let mut found = statement.query([])?;
    let mut rows = Vec::new();
    while let Some(row) = found.next()? {
        let id: String = row.get(0)?;
        let links = links.remove(&id).unwrap_or_default();
        let one = |values: &mut HashMap<String, Vec<String>>| {
            values.remove(&id).and_then(|mut values| values.pop()).unwrap_or_default()
        };
        let neighbourhood: BTreeSet<String> = links
            .iter()
            .filter(|(_, relation, _)| !shape.not_neighbours.contains(relation))
            .map(|(other, _, _)| other.clone())
            .collect();
        rows.push(Anchor {
            path: row.get(1)?,
            reference: row.get(2)?,
            title: row.get(3)?,
            kind: row.get(4)?,
            lifecycle: row.get(5)?,
            signature: row.get(6)?,
            aliases: aliases.remove(&id).unwrap_or_default(),
            terms: terms.remove(&id).unwrap_or_default(),
            categories: categories.remove(&id).unwrap_or_default(),
            anchor_neighbourhood: neighbourhood.iter().filter(|path| paths.contains(*path)).cloned().collect(),
            neighbourhood,
            links,
            entity_type: one(&mut entity_types),
            relationship: one(&mut relationships),
            row_ref: one(&mut row_refs),
            id,
        });
    }
    let mut term_counts = HashMap::new();
    let mut statement = conn.prepare("SELECT term, anchor_count FROM term_anchor_counts")?;
    let mut found = statement.query([])?;
    while let Some(row) = found.next()? {
        term_counts.insert(row.get(0)?, row.get(1)?);
    }
    let at = rows.iter().enumerate().map(|(at, row)| (row.id.clone(), at)).collect();
    Ok(Anchors { token, rows, at, term_counts })
}

fn lists(conn: &Connection, sql: &str) -> rusqlite::Result<HashMap<String, Vec<String>>> {
    let mut held: HashMap<String, Vec<String>> = HashMap::new();
    let mut statement = conn.prepare(sql)?;
    let mut rows = statement.query([])?;
    while let Some(row) = rows.next()? {
        held.entry(row.get(0)?).or_default().push(row.get(1)?);
    }
    Ok(held)
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use crate::protocol::FileIdentity;

    use super::*;

    /// An index with one anchor. Its state is the same whatever the anchor's title.
    fn index(title: &str, schema: i64) -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(&format!(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value);
             INSERT INTO meta VALUES ('schema_version', 7), ('epoch', 1), ('generation', 4), ('instance', 9);
             CREATE TABLE anchor_aliases (anchor_id TEXT, alias TEXT);
             CREATE TABLE anchor_categories (anchor_id TEXT, category TEXT);
             CREATE TABLE anchor_term_rows (anchor_id TEXT, term TEXT);
             CREATE TABLE anchor_entity_types (anchor_id TEXT, entity_type TEXT);
             CREATE TABLE anchor_relationships (anchor_id TEXT, relationship TEXT);
             CREATE TABLE anchor_rows (anchor_id TEXT, row_ref TEXT);
             CREATE TABLE anchor_links (anchor_id TEXT, other_path TEXT, relation_type TEXT, direction TEXT);
             CREATE TABLE term_anchor_counts (term TEXT, anchor_count INTEGER);
             CREATE TABLE anchors (anchor_id TEXT, path TEXT, ref TEXT, title TEXT, kind TEXT, lifecycle TEXT, signature TEXT);
             INSERT INTO anchors VALUES ('oil', 'oil.md', NULL, '{title}', 'entity', 'active', '');
             PRAGMA schema_version = {schema};",
        ))
        .unwrap();
        conn
    }

    /// An index that is put back from a copy counts on to a number that it had before. Rows that are kept by the number
    /// alone hide each page that was saved since, and the reply says that nothing is missing.
    #[test]
    fn the_anchors_are_kept_for_one_file_and_for_its_own_schema_number() {
        let shape = Shape { schema: 7, not_neighbours: HashSet::new() };
        let title = |conn: &Connection, ino: u64| {
            let place = (PathBuf::from("index"), Some(FileIdentity { dev: 1, ino }));
            anchors(conn, &place, &shape).unwrap().rows[0].title.clone()
        };
        assert_eq!(title(&index("Sable oil", 40), 1), "Sable oil");
        assert_eq!(title(&index("Ivory oil", 40), 1), "Sable oil", "control: nothing tells these two states apart");
        assert_eq!(title(&index("Ivory oil", 41), 1), "Ivory oil", "put back into the same file");
        assert_eq!(title(&index("Amber oil", 41), 2), "Amber oil", "another file at the same path");
    }
}
