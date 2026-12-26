//! What the store of the collections holds for the owner: the edits of a view that were not applied
//! (`edit_back.attention_findings`), and the files that an import did not take (`served_import.unacknowledged`).

use std::collections::{BTreeMap, BTreeSet};

use rusqlite::OptionalExtension;
use serde::Deserialize;

use super::Frame;
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::dataset::rows::parse;
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::records::PENDING_CREATE;
use crate::sha256;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// Whether the store owns collections (`ownership.current(root).marker`), and which. Null when that cannot be proved.
    admitted: Option<Admitted>,
    /// `capability.records_summary_enabled`.
    summaries: bool,
    /// The prefixes of the gaps' keys and of their acknowledgements.
    gap: String,
    acknowledged: String,
    /// `served_import.message` without a path: what stands before and after the count of files.
    told: [String; 2],
    /// `served_import.OPERATION`.
    operation: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Admitted {
    marked: bool,
    collections: BTreeSet<String>,
}

/// A row's `governance_json`: the metadata that `governance._metadata` reads, by its three names.
fn metadata(text: Option<&str>) -> Result<J, Reason> {
    let metadata = text.and_then(parse).ok_or(Reason::PageUnported)?;
    let J::Obj(entries) = &metadata else { return Err(Reason::PageUnported) };
    for name in ["projects", "tags", "classes"] {
        let Some(J::Arr(values)) = metadata.get(name) else { return Err(Reason::PageUnported) };
        let mut before: Option<&str> = None;
        for value in values {
            // Python takes sorted lower-case texts, each once. One that is no plain text is its own to judge.
            let J::Str(value) = value else { return Err(Reason::PageUnported) };
            if before.is_some_and(|before| before >= value.as_str()) || fold::lower(value).as_ref() != Some(value) {
                return Err(Reason::PageUnported);
            }
            before = Some(value);
        }
    }
    // A class of sensitivity is a fourth name.
    if entries.len() == 3 { Ok(metadata) } else { Err(Reason::PageUnported) }
}

pub fn corrections(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.queues;
    let admitted = rules.admitted.as_ref().ok_or(Reason::StoreClosed)?;
    if !admitted.marked {
        return Ok(Outcome::default());
    }
    let conn = corpus.reader.conn;
    let failed = corpus.reader.fail(Reason::StoreError);
    if conn.query_row(PENDING_CREATE, [], |_| Ok(())).optional().map_err(&failed)?.is_some() {
        return Err(Reason::StoreClosed);
    }
    let mut collections = conn
        .prepare(
            "SELECT c.collection_id,c.view_mode,m.manifest_text,m.manifest_hash,m.governance_json,\
             EXISTS(SELECT 1 FROM collection_type_versions t WHERE t.name=c.type_name AND t.version=c.type_version) \
             FROM collections c LEFT JOIN collection_manifests m \
             ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version ORDER BY c.collection_id",
        )
        .map_err(&failed)?;
    let mut rows = conn
        .prepare(
            "SELECT governance_json FROM items WHERE collection_id=?1 \
             UNION SELECT governance_json FROM held_candidates WHERE collection_id=?1",
        )
        .map_err(&failed)?;
    let mut held = conn
        .prepare(
            "SELECT held_id,view_path,code FROM held_candidates WHERE collection_id=? AND kind='view-correction' \
             ORDER BY held_id",
        )
        .map_err(&failed)?;
    let mut findings = Vec::new();
    let mut each = collections.query([]).map_err(&failed)?;
    while let Some(row) = each.next().map_err(&failed)? {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let text = |at: usize| row.get::<_, String>(at).map_err(&failed);
        let (id, manifest, hash) = (text(0)?, text(2)?, text(3)?);
        // Python leaves out a collection that it cannot read, or does not know what is held. Neither is decided here.
        if !admitted.collections.contains(&id) || !row.get::<_, bool>(5).map_err(&failed)? {
            return Err(Reason::StoreClosed);
        }
        if sha256::hex_digest(manifest.as_bytes()) != hash {
            return Err(Reason::PageUnported);
        }
        if text(1)? == "summary" && !rules.summaries {
            continue;
        }
        let projects = metadata(Some(&text(4)?))?.get("projects").cloned();
        for of_row in rows.query_map([&id], |row| row.get::<_, Option<String>>(0)).map_err(&failed)? {
            if metadata(of_row.map_err(&failed)?.as_deref())?.get("projects").cloned() != projects {
                return Err(Reason::PageUnported);
            }
        }
        let mut each = held.query([&id]).map_err(&failed)?;
        while let Some(row) = each.next().map_err(&failed)? {
            let text = |at: usize| row.get::<_, Option<String>>(at).map_err(&failed)?.ok_or(Reason::PageUnported);
            let (held, path, code) = (text(0)?, text(1)?, text(2)?);
            findings.push(Finding {
                category: "collection_view_corrections",
                severity: "warn",
                path,
                detail: format!("{code}: an owner edit of a collection view is held for review"),
                meta: Some(J::obj([
                    ("collection_id", J::str(id.as_str())),
                    ("held_id", J::Str(held)),
                    ("code", J::Str(code)),
                ])),
                ..Finding::default()
            });
        }
    }
    Ok(findings.into())
}

/// The values below a prefix, by the collection and the number that their keys name.
fn numbered(corpus: &Corpus, prefix: &str) -> Result<BTreeMap<(String, i64), J>, Reason> {
    let failed = corpus.reader.fail(Reason::StoreError);
    let mut values = corpus
        .reader
        .conn
        .prepare("SELECT key,value FROM store_meta WHERE key >= ?1 || ':' AND key < ?1 || ';' ORDER BY key")
        .map_err(&failed)?;
    let rows = values.query_map([prefix], |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))).map_err(&failed)?;
    let mut found = BTreeMap::new();
    for row in rows {
        let (key, value) = row.map_err(&failed)?;
        let (id, number) = key[prefix.len() + 1..].rsplit_once(':').ok_or(Reason::PageUnported)?;
        let count: i64 = number.parse().map_err(|_| Reason::PageUnported)?;
        // Python's `int` takes more spellings of a number than the one that it writes.
        if count.to_string() != number {
            return Err(Reason::PageUnported);
        }
        found.insert((id.to_owned(), count), parse(&value).ok_or(Reason::PageUnported)?);
    }
    Ok(found)
}

pub fn gaps(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.queues;
    let acknowledged = numbered(corpus, &rules.acknowledged)?;
    if acknowledged.values().any(|value| !matches!(value, J::Obj(_))) {
        return Err(Reason::PageUnported);
    }
    let mut findings = Vec::new();
    for (key, record) in numbered(corpus, &rules.gap)? {
        let J::Obj(_) = &record else { return Err(Reason::PageUnported) };
        if acknowledged.contains_key(&key) {
            continue;
        }
        let Some(J::Arr(paths)) = record.get("paths") else { return Err(Reason::PageUnported) };
        let paths = paths.iter().map(|path| match path {
            J::Str(path) => Some(path.clone()),
            _ => None,
        });
        let paths: Vec<String> = paths.collect::<Option<_>>().ok_or(Reason::PageUnported)?;
        let first = paths.first().ok_or(Reason::PageUnported)?.clone();
        let (id, number) = key;
        findings.push(Finding {
            category: "collection_import_gaps",
            severity: "warn",
            path: first,
            detail: format!("{}{}{}", rules.told[0], paths.len(), rules.told[1]),
            proposed_fix: Some(format!(
                "Review these files, then call manage_memory with operation {}, acknowledge_skipped=true, collection and \
                 the plan_id that its preview names.",
                rules.operation
            )),
            paths,
            meta: Some(J::obj([("collection_id", J::Str(id)), ("gap", J::Int(number))])),
            decided_by: Vec::new(),
        });
    }
    Ok(findings.into())
}
