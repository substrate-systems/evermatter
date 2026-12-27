//! The pages that the vectors and the graph no longer agree with (`audit._check_embedding_drift`,
//! `epistemic_graph.graph_drift`).
//!
//! Python names some pages in the order in which it meets them on the disk. So the walk here keeps the order of each
//! folder's listing, and enters a folder where it stands.

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::fs;
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use rusqlite::types::Value;
use serde::Deserialize;

use super::counts::owned;
use super::Frame;
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{self, display_title, present, py_strip, steady_file, MANIFEST_FILE};
use crate::review::page::{Text, Walk};
use crate::sha256;
use crate::skill;
use crate::yaml::{self, Y};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The sidecar of the vectors that serves now.
    sidecar: String,
    /// Whether the vectors cover the managed folder alone, and not the whole vault.
    managed_only: bool,
    /// `SKIP_MARKDOWN_NAMES`: pages that no index holds, in lower case.
    skipped: Vec<String>,
    /// `graph_enabled`.
    graph: bool,
}

/// A Markdown file that the walk of the managed folder takes.
struct File {
    path: String,
    /// The store holds the pages of this path, so the file is only its image.
    owned: bool,
}

/// `find_corpus.walk_name_admits`: whether the walk takes a page of this name, and whether it enters a folder of it.
fn admits(rules: &Walk, name: &str) -> (bool, bool) {
    let page = name.len() > 3 && name.to_ascii_lowercase().ends_with(".md") && !name.contains(".sync-conflict-");
    let skipped = rules.skipped.iter().any(|known| known == name)
        || rules.skipped_prefixes.iter().any(|prefix| name.starts_with(prefix));
    (page, !skipped)
}

/// `find_corpus.walk_md`, in its own order.
fn walk(corpus: &Corpus, state: &Frame) -> Result<Vec<File>, Reason> {
    let vault = &corpus.reader.state.vault;
    if !state.indexes.counts.whole() {
        return Err(Reason::VaultLayout);
    }
    let base = Path::new(&vault.managed);
    let device = fs::metadata(base).map_err(|_| Reason::VaultLayout)?.dev();
    let list = |folder: &str| fs::read_dir(base.join(folder)).map_err(|_| Reason::VaultLayout);
    let rules = &state.common.walk;
    let patterns = rules.patterns()?;
    let mut files = Vec::new();
    let mut open = vec![(String::new(), list("")?)];
    while let Some((folder, entries)) = open.last_mut() {
        let Some(entry) = entries.next() else {
            open.pop();
            continue;
        };
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let entry = entry.map_err(|_| Reason::VaultLayout)?;
        let name = entry.file_name().into_string().map_err(|_| Reason::NameUnresolved)?;
        let top = folder.is_empty() && vault.managed_prefix.is_empty();
        if top && (name.starts_with('.') || name == rules.staging) {
            continue;
        }
        let (page, enters) = admits(rules, &name);
        if !page && !enters {
            continue;
        }
        let below = format!("{folder}{name}");
        if rules.blocked(&below, &patterns)? {
            continue;
        }
        let found = entry.metadata().map_err(|_| Reason::VaultLayout)?;
        if found.is_dir() && enters {
            if found.dev() != device {
                return Err(Reason::VaultLayout);
            }
            let entries = list(&below)?;
            open.push((format!("{below}/"), entries));
        } else if page && found.is_file() && found.nlink() == 1 {
            let path = format!("{}{below}", vault.managed_prefix);
            files.push(File { owned: owned(corpus, state, &path)?, path });
        }
    }
    Ok(files)
}

/// A file of a collection layer that is no manifest, which recall never takes.
pub(super) fn never_recalled(corpus: &Corpus, path: &str) -> Result<bool, Reason> {
    let layered = read::layered(path, corpus.reader.state).ok_or(Reason::NameUnresolved)?;
    Ok(layered && path.rsplit('/').next() != Some(MANIFEST_FILE))
}

/// The paths of the stored pages.
pub(super) fn stored(corpus: &Corpus) -> Result<HashSet<String>, Reason> {
    let failed = corpus.reader.fail(Reason::StoreError);
    let mut paths = corpus.reader.conn.prepare_cached("SELECT path FROM store_pages").map_err(&failed)?;
    let rows = paths.query_map([], |row| row.get(0)).and_then(Iterator::collect);
    rows.map_err(failed)
}

/// A path that a row holds, as `_safe_persisted_markdown_rel` takes it. None for one that it leaves out.
pub(super) fn persisted(value: &str) -> Result<Option<&str>, Reason> {
    let bytes = value.as_bytes();
    // Python looks at the first two characters as Unicode.
    let drive = value.chars().nth(1) == Some(':') && value.chars().next().is_some_and(char::is_alphabetic);
    if value.is_empty() || value.contains(['\\', '\0']) || drive || bytes[0] == b'/' {
        return Ok(None);
    }
    if !value.is_ascii() && !value.ends_with(".md") {
        return Err(Reason::NameUnresolved);
    }
    if !value.to_ascii_lowercase().ends_with(".md") || value.split('/').any(|part| part == "..") {
        return Ok(None);
    }
    // Python writes such a path anew.
    if value.split('/').any(|part| part.is_empty() || part == ".") {
        return Err(Reason::NameUnresolved);
    }
    Ok(Some(value))
}

/// What stands at a path of the vault. A link or a mount on the way hands the call back.
pub(super) fn look(root: &Root, path: &str) -> Result<Option<fs::Metadata>, Reason> {
    match root.look(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Ok(found) if found.is_file() => Ok(Some(found)),
        _ => Err(Reason::VaultLayout),
    }
}

pub fn embeddings(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.drift;
    let file = Path::new(&state.indexes.files.embeddings);
    if !corpus.window.granted(file) {
        return if present(Path::new(&rules.sidecar))? { Err(Reason::IndexMissing) } else { Ok(Outcome::default()) };
    }
    if !rules.managed_only {
        return Err(Reason::NotPorted);
    }
    let conn = corpus.window.opened(file)?;
    let failed = corpus.reader.fail(Reason::StoreError);
    let mut rows = conn.prepare("SELECT file_path, MAX(file_mtime) FROM chunks GROUP BY file_path").map_err(&failed)?;
    let mut rows = rows.query([]).map_err(&failed)?;
    let root = Root::open(Path::new(&corpus.reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
    let stored = stored(corpus)?;
    let finding = |path: &str, detail: String, fix: &str| Finding {
        category: "embedding_drift",
        severity: "info",
        path: path.to_owned(),
        detail,
        proposed_fix: Some(fix.to_owned()),
        ..Finding::default()
    };
    let mut findings = Vec::new();
    let mut seen = HashSet::new();
    while let Some(row) = rows.next().map_err(&failed)? {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let Value::Text(path) = row.get(0).map_err(&failed)? else { continue };
        let Some(path) = persisted(&path)? else { continue };
        seen.insert(path.to_owned());
        let owned = owned(corpus, state, path)?;
        let there = look(&root, path)?;
        if owned && !stored.contains(path) && there.is_some() {
            continue;
        }
        let Some(there) = there else {
            if !stored.contains(path) {
                findings.push(finding(
                    path,
                    "sidecar row for file no longer on disk".to_owned(),
                    "Run `audit_fix(rebuild_embeddings=true)` to drop stale rows.",
                ));
            }
            continue;
        };
        // As CPython makes `st_mtime`.
        let changed = there.mtime() as f64 + 1e-9 * there.mtime_nsec() as f64;
        let held = match row.get(1).map_err(&failed)? {
            Value::Null => 0.0,
            Value::Integer(time) => time as f64,
            Value::Real(time) => time,
            _ => return Err(Reason::PageUnported),
        };
        if changed <= held + 1.0 {
            continue;
        }
        if !owned {
            if never_recalled(corpus, path)? {
                continue;
            }
            return Err(Reason::PageUnported);
        }
        findings.push(finding(
            path,
            format!(
                "file mtime ({:.0}) newer than sidecar ({:.0}) — likely external edit.",
                changed.round_ties_even(),
                held.round_ties_even()
            ),
            "Run `reconcile` (or `audit_fix(rebuild_embeddings=true)`) to refresh.",
        ));
    }
    for file in walk(corpus, state)? {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let path = &file.path;
        let leaf = path.rsplit('/').next().unwrap_or(path).to_ascii_lowercase();
        if rules.skipped.contains(&leaf) || seen.contains(path) || (file.owned && !stored.contains(path)) {
            continue;
        }
        if !file.owned {
            if never_recalled(corpus, path)? {
                continue;
            }
            return Err(Reason::PageUnported);
        }
        if chunked(corpus, path)? {
            findings.push(finding(
                path,
                "file has no sidecar row — never embedded (out-of-band create).".to_owned(),
                "Run `reconcile` to embed it incrementally.",
            ));
        }
    }
    Ok(findings.into())
}

/// Whether `embeddings.chunk_text` makes a chunk of a stored page: each paragraph is one, and else the title is.
fn chunked(corpus: &Corpus, path: &str) -> Result<bool, Reason> {
    let (body, revision) = corpus.loader.row(path)?.ok_or(Reason::StoreError)?;
    // Python leaves out a page that is no text.
    let Some(text) = Text::of(body, revision) else { return Ok(false) };
    if !py_strip(&text.body).is_empty() {
        return Ok(true);
    }
    let front = match &text.front {
        Some(front) => yaml::parse(front).map_err(|_| Reason::PageUnported)?,
        None => Y::Map(Vec::new()),
    };
    let skill = if skill::is_file(path) { skill::name(&front)? } else { None };
    let title = display_title(path, skill.as_deref(), Some(&front), &text.body)?;
    Ok(!py_strip(&title).is_empty())
}

pub fn graph(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    if !state.indexes.drift.graph {
        return Ok(Outcome::default());
    }
    let vault = &corpus.reader.state.vault;
    let failed = corpus.reader.fail(Reason::StoreError);
    // The last row of a path speaks for it.
    let mut nodes: BTreeMap<String, Option<String>> = BTreeMap::new();
    let mut rows = corpus
        .reader
        .conn
        .prepare("SELECT path, source_hash FROM graph_nodes WHERE kind = 'file' ORDER BY node_key")
        .map_err(&failed)?;
    let mut rows = rows.query([]).map_err(&failed)?;
    while let Some(row) = rows.next().map_err(&failed)? {
        nodes.insert(row.get(0).map_err(&failed)?, row.get(1).map_err(&failed)?);
    }
    let mut findings = Vec::new();
    let mut tell = |path: &str, reason: &str| {
        findings.push(Finding {
            category: "graph_drift",
            severity: "info",
            path: path.to_owned(),
            detail: reason.to_owned(),
            proposed_fix: Some("Run `reconcile` to refresh the derived graph sidecar.".to_owned()),
            meta: Some(J::obj([("path", J::str(path)), ("reason", J::str(reason))])),
            ..Finding::default()
        });
    };
    let rules = &state.common.walk;
    let patterns = rules.patterns()?;
    let mut held = BTreeSet::new();
    let mut read = HashSet::new();
    let mut pages =
        corpus.reader.conn.prepare("SELECT path, body FROM store_pages ORDER BY path").map_err(&failed)?;
    let mut rows = pages.query([]).map_err(&failed)?;
    while let Some(row) = rows.next().map_err(&failed)? {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let path: String = row.get(0).map_err(&failed)?;
        held.insert(path.clone());
        // `kb_walk_member`: the walk of the disk would reach a file of this name.
        let Some(below) = path.strip_prefix(&vault.managed_prefix) else { continue };
        let (folders, leaf) = below.rsplit_once('/').map_or((None, below), |(folders, leaf)| (Some(folders), leaf));
        let entered = folders.is_none_or(|folders| folders.split('/').all(|folder| admits(rules, folder).1));
        if !entered || !admits(rules, leaf).0 || rules.blocked(below, &patterns)? {
            continue;
        }
        let body = row.get_ref(1).map_err(&failed)?.as_bytes().map_err(|_| Reason::StoreError)?;
        if std::str::from_utf8(body).is_err() {
            continue;
        }
        match nodes.get(&path) {
            None => tell(&path, "missing graph row"),
            Some(hash) if hash.as_deref() != Some(&sha256::hex_digest(body)) => tell(&path, "stale graph row"),
            Some(_) => {}
        }
        read.insert(path);
    }
    let root = Path::new(&vault.root);
    for file in walk(corpus, state)?.into_iter().filter(|file| !file.owned) {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        if never_recalled(corpus, &file.path)? {
            continue;
        }
        let (bytes, _) = steady_file(root, &file.path).ok_or(Reason::PageUnported)?;
        // Python admits a manifest by its whole grammar before it says anything about it.
        if nodes.get(&file.path).map(Option::as_deref) != Some(Some(&sha256::hex_digest(&bytes))) {
            return Err(Reason::PageUnported);
        }
        read.insert(file.path);
    }
    let root = Root::open(root).map_err(|_| Reason::VaultLayout)?;
    for path in nodes.keys().filter(|path| !read.contains(*path)) {
        if held.contains(path) {
            tell(path, "graph row for missing file");
        } else if !owned(corpus, state, path)? && !never_recalled(corpus, path)? && look(&root, path)?.is_some() {
            return Err(Reason::PageUnported);
        }
    }
    Ok(findings.into())
}
