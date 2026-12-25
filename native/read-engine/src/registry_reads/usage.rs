//! How often the vault uses each entry of a registry (`vocabulary.usage`), counted over the derived rows. Each registry
//! counts something else, so each has a way of its own here. Python says beside its reply why it has no counts while the
//! rows are not there or not current; here such a reply is refused.

use std::collections::{BTreeSet, HashMap, HashSet};

use rusqlite::types::ValueRef;
use rusqlite::{OptionalExtension, Row};
use serde::Deserialize;

use crate::fold;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::units;

/// The entry that each spelling stands for, by its normal form.
type Names = HashMap<String, String>;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Usage {
    /// What the reply says that was counted.
    pub source: String,
    /// `epistemic_graph.graph_enabled`.
    graph: bool,
    counted: Counted,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
enum Counted {
    /// `usage.entity_types`: the pages of these types, by the type of entity that each names.
    Entities {
        hubs: HashSet<String>,
        /// By the token of an id or an alias, by a folded folder, and by the token of a folder: the first that is known.
        names: Names,
        folders: Names,
        folder_tokens: Names,
    },
    /// `usage.note_types`: the pages by the type that is stored with each.
    Types {},
    /// `usage.relations`: the edges that an author wrote.
    Relations { origins: HashSet<String>, candidate: String, names: Names },
    /// `usage.homes`: the pages below the folder of each entry, both folded.
    Folders { folders: Vec<(String, String)> },
    /// `usage.categories`: the units, each once under every category that it has.
    Units { names: Names },
    /// `usage.catalogue_axis`: the managed pages by one column of the catalogue.
    Axis { column: String, names: Names },
}

/// The counts by entry, and the pages that they were counted on.
#[derive(Debug, Default)]
pub struct Counts {
    counts: HashMap<String, i64>,
    pub pages: BTreeSet<String>,
}

impl Counts {
    pub fn of(&self, key: &str) -> i64 {
        self.counts.get(key).copied().unwrap_or(0)
    }

    fn add(&mut self, key: &str, count: i64, page: String) {
        *self.counts.entry(key.to_owned()).or_default() += count;
        self.pages.insert(page);
    }
}

/// What tells whether the derived rows are current: the keys and the versions of the worker (`vault_store.rederive`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Derived {
    overlay_revision_key: String,
    registry_revision_key: String,
    owner_schema_key: String,
    owner_schema: i64,
    admission_key: String,
    admission: i64,
    catalogue_schema: String,
}

impl Derived {
    /// The rows are of the worker's own versions, and reflect every page and every overlay. A page whose rows could not
    /// be made counts by what an earlier version of it said, so it refuses too.
    fn current(&self, reader: &Reader) -> Result<(), Reason> {
        let number = |key: &str| -> Result<Option<i64>, Reason> {
            let value: Option<String> = reader
                .conn
                .prepare_cached("SELECT value FROM store_meta WHERE key = ?")
                .and_then(|mut statement| statement.query_row([key], |row| row.get(0)).optional())
                .map_err(reader.fail(Reason::StoreError))?;
            // No number of the worker's is negative.
            Ok(value.map(|value| value.parse().unwrap_or(i64::MIN)))
        };
        reader.parser_current()?;
        let schema: Option<String> = reader
            .conn
            .query_row("SELECT value FROM meta WHERE key = 'schema_version'", [], |row| row.get(0))
            .optional()
            .map_err(reader.fail(Reason::RowsOutdated))?;
        let ours = number(&self.owner_schema_key)?.is_some_and(|owner| owner >= self.owner_schema)
            && number(&self.admission_key)? == Some(self.admission);
        if !ours || schema.as_deref() != Some(&self.catalogue_schema) {
            return Err(Reason::RowsOutdated);
        }
        let changed = number(&self.overlay_revision_key)?.unwrap_or(0);
        if changed < 0 || number(&self.registry_revision_key)?.is_none_or(|reflected| reflected < changed) {
            return Err(Reason::RegistryBehind);
        }
        let waiting: bool = reader
            .conn
            .query_row("SELECT EXISTS(SELECT 1 FROM store_derivation_queue)", [], |row| row.get(0))
            .map_err(reader.fail(Reason::DerivationBehind))?;
        if waiting { Err(Reason::DerivationBehind) } else { Ok(()) }
    }
}

/// A text of a row. Python passes over a value of another kind, and over an empty one.
fn text<'a>(row: &'a Row, at: usize) -> rusqlite::Result<Option<&'a str>> {
    match row.get_ref(at)? {
        ValueRef::Text(_) => Ok(Some(row.get_ref(at)?.as_str()?).filter(|text| !text.is_empty())),
        _ => Ok(None),
    }
}

impl Usage {
    /// The counts of the entries that `known` names.
    pub fn read(&self, reader: &Reader, derived: &Derived, known: &HashSet<&str>) -> Result<Counts, Reason> {
        if !self.graph && !matches!(self.counted, Counted::Axis { .. }) {
            return Err(Reason::Surface);
        }
        derived.current(reader)?;
        let mut counts = Counts::default();
        match &self.counted {
            Counted::Entities { hubs, names, folders, folder_tokens } => {
                let sql = "SELECT page_type, json_extract(metadata, '$.entity_type_raw'), path FROM graph_nodes \
                           WHERE kind = 'file' AND page_type IS NOT NULL";
                rows(reader, sql, |row| {
                    let hub = text(row, 0).map_err(unread)?.is_some_and(|kind| hubs.contains(kind));
                    let Some(label) = text(row, 1).map_err(unread)?.filter(|_| hub) else { return Ok(()) };
                    let token = token(label)?;
                    let key = match names.get(&token) {
                        Some(key) => Some(key),
                        None => {
                            let folder = fold::casefold(label.trim_matches(fold::is_space)).ok_or(Reason::NameUnresolved)?;
                            folders.get(&folder).or_else(|| folder_tokens.get(&token))
                        }
                    };
                    counts.tally(known, key.map(String::as_str), row, 2)
                })?;
            }
            Counted::Types {} => {
                rows(reader, "SELECT page_type, path FROM graph_nodes WHERE kind = 'file'", |row| {
                    counts.tally(known, text(row, 0).map_err(unread)?, row, 1)
                })?;
            }
            Counted::Relations { origins, candidate, names } => {
                let sql = "SELECT COALESCE(relation_type, raw_relation), source_path, origin, relation_type IS NULL, \
                           registry_status FROM graph_edges";
                rows(reader, sql, |row| {
                    let written = text(row, 2).map_err(unread)?.is_some_and(|origin| origins.contains(origin));
                    let typed = !row.get::<_, bool>(3).map_err(unread)? || text(row, 4).map_err(unread)? == Some(candidate);
                    let Some(label) = text(row, 0).map_err(unread)?.filter(|_| written && typed) else { return Ok(()) };
                    counts.tally(known, names.get(&relation(label)?).map(String::as_str), row, 1)
                })?;
            }
            Counted::Folders { folders } => {
                rows(reader, "SELECT path FROM graph_nodes WHERE kind = 'file'", |row| {
                    let path: String = row.get(0).map_err(unread)?;
                    let folded = fold::casefold(&path).ok_or(Reason::NameUnresolved)?;
                    for (key, _) in folders.iter().filter(|(_, folder)| folded.starts_with(folder.as_str())) {
                        counts.add(key, 1, path.clone());
                    }
                    Ok(())
                })?;
            }
            Counted::Units { names } => units_by_category(reader, names, known, &mut counts)?,
            Counted::Axis { column, names } => {
                if !column.bytes().all(|byte| byte.is_ascii_lowercase() || byte == b'_') {
                    return Err(Reason::BadFrame);
                }
                rows(reader, &format!("SELECT {column}, path FROM pages WHERE in_kb = 1"), |row| {
                    let value = text(row, 0).map_err(unread)?;
                    counts.tally(known, value.map(|value| names.get(value).map_or(value, String::as_str)), row, 1)
                })?;
            }
        }
        Ok(counts)
    }
}

impl Counts {
    /// Count one row under the entry `key`, for the page that the row names at `at`.
    fn tally(&mut self, known: &HashSet<&str>, key: Option<&str>, row: &Row, at: usize) -> Result<(), Reason> {
        if let Some(key) = key.filter(|key| known.contains(key)) {
            self.add(key, 1, row.get(at).map_err(unread)?);
        }
        Ok(())
    }
}

fn unread(_: rusqlite::Error) -> Reason {
    Reason::StoreError
}

/// Give each row to `take`, as long as the caller waits.
fn rows(reader: &Reader, sql: &str, mut take: impl FnMut(&Row) -> Result<(), Reason>) -> Result<(), Reason> {
    let mut held = reader.conn.prepare(sql).map_err(reader.fail(Reason::StoreError))?;
    let mut rows = held.query([]).map_err(reader.fail(Reason::StoreError))?;
    while let Some(row) = rows.next().map_err(reader.fail(Reason::StoreError))? {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        take(row)?;
    }
    Ok(())
}

/// A unit has its first category in its own row and the others in a table beside it. Two of its categories can have become
/// one, which then counts the unit once.
fn units_by_category(
    reader: &Reader,
    names: &Names,
    known: &HashSet<&str>,
    counts: &mut Counts,
) -> Result<(), Reason> {
    let more = "SELECT path, node_key, category_key FROM graph_unit_categories";
    let mut others: HashMap<(String, String), Vec<String>> = HashMap::new();
    // A vault that no unit with a second category was derived in can lack the table.
    if reader.has_table("graph_unit_categories")? {
        rows(reader, more, |row| {
            let unit = (row.get(0).map_err(unread)?, row.get(1).map_err(unread)?);
            others.entry(unit).or_default().push(row.get(2).map_err(unread)?);
            Ok(())
        })?;
    }
    rows(reader, "SELECT unit_category, path, node_key FROM graph_nodes WHERE unit_category IS NOT NULL", |row| {
        let unit: (String, String) = (row.get(1).map_err(unread)?, row.get(2).map_err(unread)?);
        let first: String = row.get(0).map_err(unread)?;
        let mut keys = BTreeSet::new();
        for label in others.get(&unit).into_iter().flatten().chain([&first]) {
            keys.extend(names.get(&units::label(label)?).filter(|key| known.contains(key.as_str())));
        }
        for key in keys {
            counts.add(key, 1, unit.0.clone());
        }
        Ok(())
    })
}

/// `entity_types.normalize_entity_token`.
fn token(value: &str) -> Result<String, Reason> {
    let lower = fold::lower(value).ok_or(Reason::NameUnresolved)?;
    let words = lower.split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit())).filter(|word| !word.is_empty());
    Ok(words.collect::<Vec<_>>().join("-"))
}

/// `relation_registry.normalize_relation`: each run of spaces and hyphens is one underscore.
fn relation(value: &str) -> Result<String, Reason> {
    let lower = fold::lower(value.trim_matches(fold::is_space)).ok_or(Reason::NameUnresolved)?;
    let (mut label, mut gap) = (String::new(), false);
    for c in lower.trim_end_matches(':').chars() {
        let separates = fold::is_space(c) || c == '-';
        if !separates {
            label.push(c);
        } else if !gap {
            label.push('_');
        }
        gap = separates;
    }
    Ok(label)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The normal forms that Python gives these spellings.
    #[test]
    fn a_label_has_pythons_normal_form() {
        for (written, form) in [
            ("Moors at", "moors_at"), (" moors - at :", "moors_at_"), ("-moors\u{1f}\u{a0}at::", "_moors_at"),
            ("core:Moors", "core:moors"), ("LIGT AAN \u{c9}", "ligt_aan_\u{e9}"), ("__a__", "__a__"),
        ] {
            assert_eq!(relation(written).as_deref(), Ok(form), "{written}");
        }
        for (written, form) in [("Light House", "light-house"), ("--Quay\u{e9}s 2!", "quay-s-2"), ("\u{c9}", ""), ("\u{212a}ey", "key")] {
            assert_eq!(token(written).as_deref(), Ok(form), "{written}");
        }
    }
}
