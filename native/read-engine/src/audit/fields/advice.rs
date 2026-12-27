//! The advice on names that an import of outside edits left in the store (`audit._check_outside_name_advice`).

use std::collections::HashSet;
use std::path::Path;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;

use super::super::corpus::Corpus;
use super::super::finding::{Finding, Outcome};
use super::quoted;

pub const CATEGORY: &str = "outside_name_advice";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// `name_advice.KEY_PREFIX`, and the two kinds of advice that the audit tells.
    key_prefix: String,
    folder: String,
    vocabulary: String,
}

pub fn check(corpus: &Corpus, config: &Config) -> Result<Outcome, Reason> {
    let failed = corpus.reader.fail(Reason::StoreError);
    let mut query = corpus
        .reader
        .conn
        .prepare_cached("SELECT value FROM store_meta WHERE key LIKE ? ORDER BY key")
        .map_err(&failed)?;
    let mut rows = query.query([format!("{}%", config.key_prefix)]).map_err(&failed)?;
    let mut seen = HashSet::new();
    let mut findings = Vec::new();
    while let Some(row) = rows.next().map_err(&failed)? {
        corpus.live()?;
        let value: String = row.get(0).map_err(&failed)?;
        // Python passes over a text that it cannot read, by its own reader's rules.
        let advice: Value = serde_json::from_str(&value).map_err(|_| Reason::PageUnported)?;
        let text = |name: &str| advice.get(name).and_then(Value::as_str).map(str::to_owned);
        let (Some(path), Some(kind), Some(suggested), Some(term)) = (text("path"), text("kind"), text("suggested"), text("term"))
        else {
            continue;
        };
        if !seen.insert((path.clone(), kind.clone(), suggested.clone())) || !corpus.reader.stored(&path)? {
            continue;
        }
        if kind == config.vocabulary {
            // Python asks each registry again what it advises for the page.
            return Err(Reason::PageUnported);
        }
        if kind != config.folder {
            continue;
        }
        let Some((parent, _)) = path.rsplit_once('/') else { continue };
        if parent == suggested || !folder(corpus, &suggested)? {
            continue;
        }
        findings.push(Finding {
            category: CATEGORY,
            severity: "info",
            detail: format!(
                "The outside edit keeps the folder spelling {}; the registered spelling is {}.",
                quoted(parent)?,
                quoted(&suggested)?
            ),
            path,
            proposed_fix: Some(
                "move the page to the registered folder spelling, or keep the person's spelling deliberately".to_owned(),
            ),
            paths: Vec::new(),
            meta: Some(J::obj([
                ("advice_kind", J::Str(kind)),
                ("suggested_spelling", J::Str(suggested)),
                ("term", J::Str(term)),
            ])),
            decided_by: Vec::new(),
        });
    }
    findings.sort_by(|left, right| (&left.path, &left.detail).cmp(&(&right.path, &right.detail)));
    Ok(Outcome::from(findings))
}

/// Whether the store holds a page below the folder, or the disk holds the folder (`vault.folder_entries`).
fn folder(corpus: &Corpus, path: &str) -> Result<bool, Reason> {
    if path.split('/').any(|part| matches!(part, "" | "." | "..")) || path.contains(['\\', '\0']) {
        return Err(Reason::NameUnresolved);
    }
    // "0" is the character behind "/".
    let stored: Option<i64> = corpus
        .reader
        .conn
        .prepare_cached("SELECT 1 FROM store_pages WHERE path >= ? || '/' AND path < ? || '0' LIMIT 1")
        .and_then(|mut found| found.query_row([path, path], |row| row.get(0)).optional())
        .map_err(corpus.reader.fail(Reason::StoreError))?;
    if stored.is_some() {
        return Ok(true);
    }
    let root = Root::open(Path::new(&corpus.reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
    match root.list(path) {
        Ok(_) => Ok(true),
        Err(error) if matches!(error.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR)) => Ok(false),
        Err(_) => Err(Reason::VaultLayout),
    }
}
