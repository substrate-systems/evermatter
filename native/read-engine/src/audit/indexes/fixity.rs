//! The stored originals that were restored, are gone or are damaged (`original_fixity.attention_findings`).
//!
//! A background pass fills the table. This reads its rows alone, never an original.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::time::SystemTime;

use serde::Deserialize;

use super::Frame;
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::dataset::rows::parse;
use crate::json::J;
use crate::protocol::Reason;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// `original_fixity.disabled`.
    disabled: bool,
    /// `SCHEMA_VERSION` as the table writes it.
    schema: String,
    /// How long a pass and a walk count: three intervals of the one and two of the other.
    pass_seconds: f64,
    walk_seconds: f64,
    /// What the owner does about each state that is reported (`_fix`).
    fixes: BTreeMap<String, String>,
    /// The state that needs no action.
    restored: String,
    /// `_VAULT_COPIES`: the copies whose path is one of the vault.
    vault_copies: Vec<String>,
}

pub fn check(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.fixity;
    // Python says for each of these that it does not know.
    let file = Path::new(&state.indexes.files.fixity);
    if rules.disabled || !corpus.window.granted(file) {
        return Err(Reason::IndexMissing);
    }
    let conn = corpus.window.opened(file)?;
    let failed = corpus.reader.fail(Reason::StoreError);
    let mut meta = BTreeMap::new();
    let mut values = conn.prepare("SELECT key, value FROM meta").map_err(&failed)?;
    let rows = values.query_map([], |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))).map_err(&failed)?;
    for row in rows {
        let (key, text) = row.map_err(&failed)?;
        if key == "schema" && text != rules.schema {
            return Err(Reason::RowsOutdated);
        }
        meta.insert(key, parse(&text).ok_or(Reason::PageUnported)?);
    }
    if !meta.contains_key("schema") {
        return Err(Reason::RowsOutdated);
    }
    let now = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).map_err(|_| Reason::IndexBehind)?.as_secs_f64();
    for (name, most) in [("pass_at", rules.pass_seconds), ("walk_at", rules.walk_seconds)] {
        let at = match meta.get(name) {
            Some(J::Int(at)) => *at as f64,
            Some(J::Float(at)) => *at,
            _ => return Err(Reason::IndexBehind),
        };
        if now - at > most {
            return Err(Reason::IndexBehind);
        }
    }
    let marks = vec!["?"; rules.fixes.len()].join(",");
    let mut originals = conn
        .prepare(&format!(
            "SELECT path, sha256, kind, binding, identity, state, cause, route FROM originals WHERE state IN ({marks}) \
             ORDER BY path"
        ))
        .map_err(&failed)?;
    let mut rows = originals.query(rusqlite::params_from_iter(rules.fixes.keys())).map_err(&failed)?;
    let mut findings = Vec::new();
    while let Some(row) = rows.next().map_err(&failed)? {
        let text = |at: usize| row.get::<_, String>(at).map_err(&failed);
        let (path, sha256, kind, binding, state) = (text(0)?, text(1)?, text(2)?, text(3)?, text(5)?);
        let identity: Option<String> = row.get(4).map_err(&failed)?;
        if identity.is_some_and(|identity| !identity.is_empty() && parse(&identity).is_none()) {
            return Err(Reason::PageUnported);
        }
        let cause: Option<String> = row.get(6).map_err(&failed)?;
        let route = parse(&text(7)?).ok_or(Reason::PageUnported)?;
        let mut paths = vec![path.clone()];
        let J::Arr(copies) = &route else { return Err(Reason::PageUnported) };
        for copy in copies {
            let Some(J::Str(source)) = copy.get("source") else { return Err(Reason::PageUnported) };
            if rules.vault_copies.contains(source) {
                let Some(J::Str(copy)) = copy.get("path") else { return Err(Reason::PageUnported) };
                if !paths.contains(copy) {
                    paths.push(copy.clone());
                }
            }
        }
        let because = cause.as_deref().filter(|cause| !cause.is_empty()).map_or(String::new(), |cause| format!(" ({cause})"));
        findings.push(Finding {
            category: "original_fixity",
            severity: if state == rules.restored { "info" } else { "error" },
            path: binding,
            detail: format!("stored original {path} is {state}{because}"),
            proposed_fix: Some(rules.fixes.get(&state).ok_or(Reason::StoreError)?.clone()),
            paths,
            meta: Some(J::obj([
                ("original_path", J::Str(path)),
                ("kind", J::Str(kind)),
                ("state", J::Str(state)),
                ("cause", cause.map_or(J::Null, J::Str)),
                ("expected_sha256", J::Str(sha256)),
                ("route", route),
            ])),
            decided_by: Vec::new(),
        });
    }
    Ok(findings.into())
}
