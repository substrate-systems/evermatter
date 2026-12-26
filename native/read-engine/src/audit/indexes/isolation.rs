//! The rows of derived tables that name a page which recall does not take, or which is gone
//! (`audit._check_semantic_recall_isolation`).
//!
//! Python reads at most a fixed count of rows of each table, and says where it stopped. A table that it could not read
//! is a finding of its own there, and it depends on how the read failed, so the engine leaves that to Python.

use std::collections::{HashMap, HashSet};
use std::path::Path;
use std::{fs, io};

use rusqlite::types::Value;
use rusqlite::Connection;
use serde::Deserialize;

use super::counts::owned;
use super::drift::{look, never_recalled, persisted, stored};
use super::Frame;
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::fold;
use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{present, py_strip};
use crate::sha256;
use crate::store::STORE_FILE;

const CATEGORY: &str = "semantic_recall_isolation";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// `_SEMANTIC_ISOLATION_CENSUS_LIMIT`.
    limit: usize,
    /// The folder of the derived files.
    folder: String,
    vectors: String,
    claims: String,
    deferred: String,
    images: String,
}

impl Rules {
    pub fn files(&self) -> [&String; 4] {
        [&self.vectors, &self.claims, &self.deferred, &self.images]
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
enum Standing {
    Suppressed,
    Missing,
    Corrupt,
}

#[derive(Clone, PartialEq, Eq, Hash)]
struct Row {
    /// The page, or nothing for a value that names none.
    path: String,
    component: &'static str,
    raw: String,
    column: &'static str,
    state: Standing,
}

struct Census<'a> {
    corpus: &'a Corpus<'a>,
    state: &'a Frame<'a>,
    rules: &'a Rules,
    root: Root,
    pages: HashSet<String>,
    known: HashMap<String, Option<(String, Standing)>>,
    seen: HashSet<Row>,
    rows: Vec<Row>,
    cut: Vec<&'static str>,
}

/// The tables that name one page in each row, in Python's order, up to the images.
const TABLES: [(&str, &str, &str); 7] = [
    ("lexical", "pages", "path"),
    ("lexical_units", "semantic_units", "parent_path"),
    ("vector", "chunks", "file_path"),
    ("vector_units", "semantic_unit_vectors", "parent_path"),
    ("graph", "graph_nodes", "path"),
    ("claims", "claims", "file_path"),
    ("deferred_semantic", "semantic_upserts", "rel_path"),
];

pub fn check(corpus: &Corpus, state: &Frame, _wanted: &std::collections::BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.isolation;
    let root = Root::open(Path::new(&corpus.reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
    let mut census = Census {
        corpus,
        state,
        rules,
        root,
        pages: stored(corpus)?,
        known: HashMap::new(),
        seen: HashSet::new(),
        rows: Vec::new(),
        cut: Vec::new(),
    };
    for (component, table, column) in TABLES {
        let file = match component {
            "vector" | "vector_units" => &rules.vectors,
            "claims" => &rules.claims,
            "deferred_semantic" => &rules.deferred,
            _ => STORE_FILE,
        };
        let sql = format!("SELECT DISTINCT {column} FROM {table} WHERE {column} > '' ORDER BY {column}");
        for row in census.read(component, file, &sql, 1)? {
            let raw = text(&row[0])?;
            census.judge(component, raw, raw, "")?;
        }
    }
    let sql = "SELECT DISTINCT file_path FROM images WHERE file_path > '' ORDER BY file_path";
    for row in census.read("clip", &rules.images, sql, 1)? {
        let raw = text(&row[0])?;
        census.judge("clip", raw, &format!("{raw}.md"), "")?;
    }
    census.edges()?;
    census.dependencies()?;
    Ok(census.findings().into())
}

/// Python prints a value of another type in a form of its own.
fn text(value: &Value) -> Result<&str, Reason> {
    match value {
        Value::Text(text) => Ok(text),
        _ => Err(Reason::PageUnported),
    }
}

impl Census<'_> {
    /// `_sidecar_rows`: the first rows of a table. A file that is not there has none.
    fn read(&mut self, component: &'static str, file: &str, sql: &str, columns: usize) -> Result<Vec<Vec<Value>>, Reason> {
        self.corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let window = self.corpus.window;
        if file != STORE_FILE {
            self.plain(file)?;
        }
        let conn: &Connection = if window.granted(Path::new(file)) {
            window.opened(Path::new(file))?
        } else if present(&Path::new(&self.rules.folder).join(file))? {
            return Err(Reason::IndexMissing);
        } else {
            return Ok(Vec::new());
        };
        let failed = self.corpus.reader.fail(Reason::StoreError);
        let mut statement = conn.prepare(&format!("{sql} LIMIT {}", self.rules.limit + 1)).map_err(&failed)?;
        let rows = statement.query_map([], |row| (0..columns).map(|at| row.get(at)).collect());
        let mut rows: Vec<Vec<Value>> = rows.and_then(Iterator::collect).map_err(&failed)?;
        if rows.len() > self.rules.limit {
            rows.truncate(self.rules.limit);
            self.cut.push(component);
        }
        Ok(rows)
    }

    /// `_bind_posix_sidecar`: Python opens a file, its journals and the two folders above it only when none is a link,
    /// and tells the owner when one is. The engine leaves that to it.
    fn plain(&self, file: &str) -> Result<(), Reason> {
        let folder = Path::new(&self.rules.folder);
        let above = folder.parent().ok_or(Reason::StoreError)?;
        let names = ["", "-wal", "-shm", "-journal"].map(|end| (folder.join(format!("{file}{end}")), false));
        for (path, directory) in [(above.to_owned(), true), (folder.to_owned(), true)].into_iter().chain(names) {
            match fs::symlink_metadata(&path) {
                Ok(found) if directory && found.is_dir() || !directory && found.is_file() => {}
                Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                _ => return Err(Reason::StoreError),
            }
        }
        Ok(())
    }

    /// `_classify_semantic_isolation_row`: whether the row must go, which it notes.
    fn judge(&mut self, component: &'static str, raw: &str, named: &str, column: &'static str) -> Result<bool, Reason> {
        let found = match self.known.get(named) {
            Some(found) => found.clone(),
            None => {
                let found = self.found(named)?;
                self.known.insert(named.to_owned(), found.clone());
                found
            }
        };
        let Some((path, state)) = found else { return Ok(false) };
        let row = Row { path, component, raw: raw.to_owned(), column, state };
        if self.seen.insert(row.clone()) {
            self.rows.push(row);
        }
        Ok(true)
    }

    fn found(&self, named: &str) -> Result<Option<(String, Standing)>, Reason> {
        self.corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let Some(path) = persisted(named)? else { return Ok(Some((String::new(), Standing::Corrupt))) };
        if self.pages.contains(path) {
            return Ok(None);
        }
        let there = look(&self.root, path)?.is_some();
        let missing = Ok(Some((path.to_owned(), Standing::Missing)));
        if !there {
            // The store refuses a name that only it can place; every other name is gone.
            if path.starts_with(&self.corpus.reader.state.vault.managed_prefix) {
                owned(self.corpus, self.state, path)?;
            }
            return missing;
        }
        // Python decides by the place of a file beside the store: a folder that Evermatter does not manage, a manifest.
        if never_recalled(self.corpus, path)? {
            return Ok(Some((path.to_owned(), Standing::Suppressed)));
        }
        Err(Reason::PageUnported)
    }

    /// The pages at the two ends of an edge, and the one that wrote it.
    fn edges(&mut self) -> Result<(), Reason> {
        let sql = "SELECT source_path, src_key, dst_key, dst_page_key FROM graph_edges WHERE edge_key > '' ORDER BY edge_key";
        for row in self.read("graph_edges", STORE_FILE, sql, 4)? {
            let page = |value: &Value| match value {
                Value::Text(text) => text.strip_prefix("file:").map(str::to_owned),
                _ => None,
            };
            let source = text(&row[0])?;
            self.judge("graph_edges", source, source, "source_path")?;
            if let Some(named) = page(&row[1]) {
                self.judge("graph_edges", text(&row[1])?, &named, "src_key")?;
            }
            if let Some(named) = page(&row[3]) {
                self.judge("graph_edges", text(&row[2])?, &named, "dst_key")?;
            }
        }
        Ok(())
    }

    fn dependencies(&mut self) -> Result<(), Reason> {
        let sql = "SELECT source_path FROM graph_dependency_coverage WHERE rowid > 0 ORDER BY rowid";
        for row in self.read("graph_dependency_coverage", STORE_FILE, sql, 1)? {
            let source = text(&row[0])?;
            self.judge("graph_dependency_coverage", source, source, "")?;
        }
        let sql = "SELECT source_path, lookup_key, raw_target FROM graph_dependencies WHERE rowid > 0 ORDER BY rowid";
        for row in self.read("graph_dependencies", STORE_FILE, sql, 3)? {
            let source = text(&row[0])?;
            if self.judge("graph_dependencies", source, source, "source_path")? {
                continue;
            }
            // Python shows a record whose key no target gives. One that is not simply right is Python's to judge.
            if !self.gives(text(&row[2])?, text(&row[1])?) {
                return Err(Reason::PageUnported);
            }
        }
        Ok(())
    }

    /// Whether the target gives this key by its path alone (`epistemic_graph._dependency_lookup_keys`).
    fn gives(&self, target: &str, key: &str) -> bool {
        let target = py_strip(target);
        let target = target.strip_prefix("[[").and_then(|target| target.strip_suffix("]]")).map_or(target, py_strip);
        let target = target.split(['|', '#']).next().map_or(target, py_strip);
        let target = py_strip(target.strip_suffix(".md").unwrap_or(target)).trim_matches('/');
        let Some(folded) = fold::casefold(target).filter(|folded| !folded.is_empty()) else { return false };
        let Some(prefix) = fold::casefold(&self.corpus.reader.state.vault.managed_prefix) else { return false };
        if key == folded || fold::title_key(target).as_deref() == Some(key) {
            return true;
        }
        // A target below the managed folder also has the key without that folder, and any other one the key with it.
        let written = self.corpus.reader.state.vault.managed_prefix.as_str();
        match target.strip_prefix(written) {
            _ if prefix.is_empty() => false,
            Some(below) => fold::casefold(below).as_deref() == Some(key),
            None => !folded.starts_with(prefix.trim_end_matches('/')) && key == prefix + &folded,
        }
    }

    fn findings(mut self) -> Vec<Finding> {
        self.rows.sort_by(|one, other| {
            (&one.path, one.component, &one.raw).cmp(&(&other.path, other.component, &other.raw))
        });
        let finding = |severity: &'static str, path: String, detail: String, fix: &str, meta: Vec<(&str, J)>| Finding {
            category: CATEGORY,
            severity,
            path,
            detail,
            proposed_fix: Some(fix.to_owned()),
            meta: Some(J::obj(meta)),
            ..Finding::default()
        };
        let of = |state: Standing| self.rows.iter().filter(move |row| row.state == state);
        let mut findings: Vec<Finding> = of(Standing::Suppressed)
            .map(|row| {
                finding(
                    "warn",
                    row.path.clone(),
                    format!("live suppressed Markdown remains in the {} semantic sidecar", row.component),
                    "Run `reconcile` to purge the stale semantic row.",
                    vec![("component", J::str(row.component))],
                )
            })
            .collect();
        findings.extend(of(Standing::Corrupt).map(|row| {
            let print = &sha256::hex_digest(row.raw.as_bytes())[..16];
            finding(
                "warn",
                format!("<corrupt-sidecar-row:{print}>"),
                "corrupt persisted semantic identity is quarantined from path routing".to_owned(),
                "Run `reconcile` to purge the exact corrupt sidecar row.",
                vec![("component", J::str(row.component)), ("state", J::str("corrupt"))],
            )
        }));
        findings.extend(of(Standing::Missing).map(|row| {
            finding(
                "warn",
                row.path.clone(),
                "missing Markdown remains in a semantic sidecar".to_owned(),
                "Run `reconcile` to purge stale derived rows.",
                vec![("component", J::str(row.component)), ("state", J::str("missing"))],
            )
        }));
        findings.extend(self.cut.iter().map(|component| {
            finding(
                "info",
                self.corpus.reader.state.vault.managed_prefix.clone(),
                format!("{component} census capped; at least 1 persisted row remains"),
                "Run `reconcile` again to continue bounded semantic cleanup.",
                vec![
                    ("component", J::str(*component)),
                    ("state", J::str("truncated")),
                    ("remaining_at_least", J::Int(1)),
                ],
            )
        }));
        findings
    }
}
