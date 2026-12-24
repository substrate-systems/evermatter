//! Identities that name no page or two, paths that a page left, and the page that the owner marked as their own
//! (`audit._check_reference_identity`, `audit._prior_path_findings`, `audit._check_owner_identity`).

use std::collections::{BTreeMap, HashMap};

use rusqlite::Connection;

use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::json::J;
use crate::protocol::Reason;
use crate::search::rank::registry_token;

use super::{fill, Owner, Rules};

pub fn references(corpus: &Corpus, rules: &Rules) -> Result<Outcome, Reason> {
    corpus.derived()?;
    let mut findings = Vec::new();
    for (kind, value, path) in issues(corpus)? {
        let keys: Vec<String> =
            corpus.reader.state.names.identity_keys.iter().map(|key| format!("`{key}`")).collect();
        let (detail, fix) = if kind == "conflict" {
            (
                format!("the note holds two different identities, so it resolves under neither: {value}"),
                format!("Keep one value: delete {} from the note, so one identity remains.", keys.join(" or ")),
            )
        } else {
            (
                format!("{kind} identity: {value}"),
                format!(
                    "Give the note one identity key, `{}`, with a unique UUID, then run `maintain_memory` with mode `reconcile`.",
                    rules.id_field
                ),
            )
        };
        findings.push(Finding {
            category: "reference_identity",
            severity: "error",
            detail,
            proposed_fix: Some(fix),
            paths: Vec::new(),
            meta: Some(J::obj([("kind", J::Str(kind)), ("value", J::Str(value)), ("path", J::str(&path))])),
            path,
            decided_by: Vec::new(),
        });
    }
    findings.extend(left(corpus)?);
    Ok(Outcome { findings, ..Outcome::default() })
}

/// `memory_refs._identity_issues`: the kind of each fault, the value and the page.
fn issues(corpus: &Corpus) -> Result<Vec<(String, String, String)>, Reason> {
    let mut issues: Vec<(String, String, String)> = corpus
        .reader
        .conn
        .prepare(
            "SELECT 'duplicate', exomem_id, path FROM identities WHERE exomem_id IN (SELECT exomem_id FROM identities \
             WHERE status = 'valid' GROUP BY exomem_id HAVING COUNT(*) > 1) \
             UNION ALL SELECT status, raw_id, path FROM identities WHERE status IN ('malformed', 'conflict')",
        )
        .and_then(|mut rows| rows.query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?.collect())
        .map_err(corpus.reader.fail(Reason::StoreError))?;
    issues.sort();
    Ok(issues)
}

/// The paths that several pages left, or that a page took since (`prior_claims.issues`).
fn left(corpus: &Corpus) -> Result<Vec<Finding>, Reason> {
    if !corpus.reader.has_table("prior_paths")? {
        return Ok(Vec::new());
    }
    let rows: Vec<(String, String, Option<String>)> = corpus
        .reader
        .conn
        .prepare(
            "SELECT p.prior_path, p.path, i.status FROM prior_paths p LEFT JOIN identities i ON i.path = p.prior_path \
             ORDER BY p.prior_path, p.path",
        )
        .and_then(|mut rows| rows.query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?.collect())
        .map_err(corpus.reader.fail(Reason::StoreError))?;
    let mut claimed: BTreeMap<String, (Vec<String>, Option<String>)> = BTreeMap::new();
    for (prior, path, status) in rows {
        let entry = claimed.entry(prior).or_default();
        entry.0.push(path);
        entry.1 = status.or(entry.1.take());
    }
    let mut findings = Vec::new();
    for (path, (paths, status)) in claimed {
        let named = paths.join(", ");
        let mut report = |kind: &str, detail: String, fix: &str| {
            findings.push(Finding {
                category: "reference_identity",
                severity: "warn",
                path: path.clone(),
                detail: format!("{kind}: {path} {detail}"),
                proposed_fix: Some(fix.to_owned()),
                paths: paths.clone(),
                meta: Some(J::obj([
                    ("kind", J::str(kind)),
                    ("path", J::str(&path)),
                    ("claimants", J::Arr(paths.iter().map(J::str).collect())),
                ])),
                decided_by: Vec::new(),
            });
        };
        if paths.len() > 1 {
            report(
                "prior_path_conflict",
                format!("is claimed by {named}; links to it stay unresolved"),
                "Repoint the links to the page they mean, then move or correct the other claimant.",
            );
        }
        match status.as_deref() {
            None => {}
            Some("valid") => report(
                "reserved_path_identified",
                format!(
                    "holds its own identity and sits where {named} moved from; links written before that move now resolve to it"
                ),
                "Repoint the old links that mean the moved page, or move the page at the reserved path to its own name.",
            ),
            Some(_) => report(
                "reserved_path_occupied",
                format!("has no identity and sits where {named} moved from; links to it resolve to the moved page"),
                "Move or remove the file at the reserved path, or give it its own name.",
            ),
        }
    }
    Ok(findings)
}

struct Marked {
    path: String,
    title: String,
}

/// The pages that carry the owner's mark, as the rows of the context catalogue have them (`owner_identity.resolve`). Where
/// Python says that the rows cannot tell, it answers.
pub fn owner(catalogue: &Connection, rules: &Owner) -> Result<Outcome, Reason> {
    let lost = |_: rusqlite::Error| Reason::StoreError;
    let told = |table: &str, key: &str| -> Result<Option<String>, Reason> {
        let found = catalogue
            .prepare(&format!("SELECT CAST(value AS TEXT) FROM {table} WHERE key = ?"))
            .and_then(|mut rows| rows.query_map([key], |row| row.get(0))?.next().transpose());
        found.map_err(lost)
    };
    if told("meta", "schema_version")?.as_deref() != Some(rules.schema.as_str()) {
        return Err(Reason::VersionMismatch);
    }
    if told("catalogue_meta", "built")?.as_deref() != Some(rules.built.as_str()) {
        return Err(Reason::IndexMissing);
    }
    let waits: bool =
        catalogue.query_row("SELECT EXISTS (SELECT 1 FROM pending)", [], |row| row.get(0)).map_err(lost)?;
    if waits {
        return Err(Reason::EntriesBehind);
    }
    let rows: Vec<(String, String, String, Option<String>)> = catalogue
        .prepare("SELECT path, title, entity_type, lifecycle_class FROM entries WHERE self_mark = 1 ORDER BY path, entry_id")
        .and_then(|mut rows| {
            rows.query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)))?.collect()
        })
        .map_err(lost)?;
    let (mut stray, mut live) = (Vec::new(), Vec::new());
    for (path, title, kind, class) in rows {
        let page = Marked { path, title };
        if !rules.types.contains(&registry_token(&kind)?) {
            stray.push(page);
        } else if class.ok_or(Reason::EntriesBehind)? == rules.live {
            live.push(page);
        }
    }
    let listed = |pages: &[Marked]| {
        pages.iter().map(|page| format!("{} (\"{}\")", page.path, page.title)).collect::<Vec<_>>().join(", ")
    };
    let report = |pages: &[Marked], detail: String, fix: String| Finding {
        category: "owner_identity",
        severity: "warn",
        path: pages[0].path.clone(),
        detail,
        proposed_fix: Some(fix),
        paths: pages.iter().map(|page| page.path.clone()).collect(),
        meta: None,
        decided_by: Vec::new(),
    };
    let mut findings = Vec::new();
    if !stray.is_empty() {
        let said = format!(
            "{} page(s) carry the owner's self mark on an entity type that cannot hold it, so none is the owner's page: {}",
            stray.len(),
            listed(&stray)
        );
        findings.push(report(&stray, said, rules.stray_fix.clone()));
    }
    if live.len() > 1 {
        let said = format!(
            "{} live pages carry the owner's self mark, so none is the owner's page: {}",
            live.len(),
            listed(&live)
        );
        let paths: Vec<&str> = live.iter().map(|page| page.path.as_str()).collect();
        let fix = fill(&rules.live_fix, &HashMap::from([("paths", paths.join(", "))]))?;
        findings.push(report(&live, said, fix));
    }
    Ok(Outcome { findings, coverage: vec![("owner_identity", J::str("complete"))], ..Outcome::default() })
}
