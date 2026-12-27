//! Stored relationships and links whose unit or page is gone (`audit._check_relationship_orphans`).

use std::collections::{BTreeMap, HashSet};

use rusqlite::{params, OptionalExtension};
use serde_json::Value;

use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::json::J;
use crate::protocol::Reason;
use crate::units;
use crate::yaml::Y;

use super::receipts::page_id;
use super::Rules;

/// The most pages or links that a finding lists (`referrer_review.PAGE_SIZE`, `block_names.REVIEW_PAGE_SIZE`).
const LISTED: usize = 50;

const DETACHED: &str = "detached";

pub fn check(corpus: &Corpus, rules: &Rules) -> Result<Outcome, Reason> {
    current(corpus, rules)?;
    let mut detached = HashSet::new();
    let mut findings = referrers(corpus, rules, &mut detached)?;
    findings.extend(shared_names(corpus)?);
    findings.extend(units_gone(corpus, &detached)?);
    findings.extend(pages_gone(corpus, rules)?);
    Ok(Outcome { findings, ..Outcome::default() })
}

/// The rows are those of this build, with the proof of the links between units (`vault_store.rederive.read`). Python
/// leaves out what older rows cannot tell, and says nothing of it.
fn current(corpus: &Corpus, rules: &Rules) -> Result<(), Reason> {
    corpus.derived()?;
    let lost = || corpus.reader.fail(Reason::StoreError);
    let mut meta = corpus.reader.conn.prepare("SELECT value FROM store_meta WHERE key = ?").map_err(lost())?;
    let mut number = |key: &str| -> Result<Option<i64>, Reason> {
        let found: Option<String> = meta.query_row([key], |row| row.get(0)).optional().map_err(lost())?;
        Ok(found.and_then(|value| value.parse().ok()))
    };
    let rows = &rules.rows;
    if number(&rows.owner_schema_key)?.is_none_or(|owner| owner < rows.owner_schema)
        || number(&rows.admission_key)? != Some(rows.admission)
    {
        return Err(Reason::RowsOutdated);
    }
    let changed = number(&rows.overlay_revision_key)?.unwrap_or(0);
    if number(&rows.registry_revision_key)?.is_none_or(|reflected| reflected < changed) {
        return Err(Reason::RegistryBehind);
    }
    let (schema, proved): (Option<String>, bool) = corpus
        .reader
        .conn
        .query_row(
            "SELECT (SELECT CAST(value AS TEXT) FROM meta WHERE key = 'schema_version'), \
             EXISTS (SELECT 1 FROM graph_meta proof LEFT JOIN graph_meta generation ON generation.key = 'generation' \
             WHERE proof.key = 'unit_links_generation' AND proof.value = COALESCE(generation.value, '0'))",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .map_err(lost())?;
    if schema.as_deref() != Some(rows.catalogue_schema.as_str()) {
        return Err(Reason::RowsOutdated);
    }
    if proved { Ok(()) } else { Err(Reason::GraphBehind) }
}

fn finding(path: String, detail: String, fix: &str, meta: J) -> Finding {
    Finding {
        category: "relationship_orphan",
        severity: "warn",
        path,
        detail,
        proposed_fix: Some(fix.to_owned()),
        paths: Vec::new(),
        meta: Some(meta),
        decided_by: Vec::new(),
    }
}

/// `json.dumps(items, separators=(",", ":"))`: where the next part of a list starts.
fn cursor(items: Vec<J>) -> J {
    let (mut text, mut out) = (String::new(), String::new());
    J::Arr(items).write_compact(&mut text, false);
    for character in text.chars() {
        match character {
            ' '..='~' => out.push(character),
            _ => {
                let mut pair = [0; 2];
                for half in character.encode_utf16(&mut pair) {
                    out.push_str(&format!("\\u{half:04x}"));
                }
            }
        }
    }
    J::Str(out)
}

/// `referrer_review.pages`: the links that lost their unit, or that name it by a prior name.
fn referrers(corpus: &Corpus, rules: &Rules, detached: &mut HashSet<(String, String)>) -> Result<Vec<Finding>, Reason> {
    let rows: Vec<(String, String, String, String)> = corpus
        .reader
        .conn
        .prepare(
            "SELECT DISTINCT kind, target_path, fragment, source_path FROM store_unit_referrer_reviews \
             ORDER BY kind, target_path, fragment, source_path",
        )
        .and_then(|mut rows| {
            rows.query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)))?.collect()
        })
        .map_err(corpus.reader.fail(Reason::StoreError))?;
    let mut subjects: BTreeMap<(String, String, String), Vec<String>> = BTreeMap::new();
    for (kind, path, fragment, source) in rows {
        subjects.entry((kind, path, fragment)).or_default().push(source);
    }
    let mut findings = Vec::new();
    for ((kind, path, fragment), sources) in subjects {
        corpus.live()?;
        let mut decided = sources.clone();
        let (says, fix) = match kind.as_str() {
            "alias" => (
                "still name the unit through its prior reference",
                "Update the referring pages to the new unit reference.",
            ),
            "alias-conflict" => (
                "use a prior unit name that the old page has reused",
                "Rename the newer block, then update the referring pages to the moved unit.",
            ),
            DETACHED => (
                "name a unit or block name that no longer resolves",
                "Restore the anchor, attach it to another unit, or retire the references.",
            ),
            _ => return Err(Reason::RowsOutdated),
        };
        let anchor = fragment.strip_prefix('^').unwrap_or(&fragment);
        if kind == DETACHED {
            detached.insert((path.clone(), anchor.to_owned()));
        } else {
            // An alias that names no unit any more is none.
            let Some(now) = alias(corpus, rules, &path, anchor)? else { continue };
            decided.push(now);
        }
        let listed = &sources[..sources.len().min(LISTED)];
        let next = match sources.len() > LISTED {
            true => cursor([&kind, &path, &fragment, &listed[LISTED - 1]].map(J::str).into()),
            false => J::Null,
        };
        let partition = format!("unit-referrers:{kind}:{fragment}");
        let paths = J::Arr(listed.iter().map(J::str).collect());
        let mut found = finding(
            path,
            format!("{} referring pages {says} {fragment}.", sources.len()),
            fix,
            J::obj([
                ("review_partition", J::str(&partition)),
                ("signal_version", J::Str(partition)),
                ("referrer_kind", J::Str(kind)),
                ("unit_fragment", J::Str(fragment)),
                (
                    "referring_pages",
                    J::obj([("paths", paths), ("total", J::Int(sources.len() as i64)), ("continuation", next)]),
                ),
            ]),
        );
        found.paths = listed.to_vec();
        found.decided_by = decided;
        findings.push(found);
    }
    Ok(findings)
}

/// The page that holds the unit which once had this address (`unit_anchors.lookup_many`).
fn alias(corpus: &Corpus, rules: &Rules, path: &str, anchor: &str) -> Result<Option<String>, Reason> {
    // Python writes any other letter by its number.
    if !anchor.bytes().all(|byte| byte.is_ascii_alphanumeric() || b"_.-~".contains(&byte)) {
        return Err(Reason::NotPorted);
    }
    let lost = || corpus.reader.fail(Reason::StoreError);
    let conn = corpus.reader.conn;
    let parent: Option<String> = conn
        .query_row("SELECT parent_ref FROM graph_parent_refs WHERE path = ?", [path], |row| row.get(0))
        .optional()
        .map_err(lost())?;
    let parent = parent.filter(|parent| !parent.is_empty()).unwrap_or_else(|| units::vault_ref(path));
    let rest = parent.split_once("://").ok_or(Reason::StoreError)?.1;
    conn.query_row(
        "SELECT unit.parent_path FROM store_unit_aliases alias JOIN store_unit_ids unit ON unit.id = alias.unit_id \
         WHERE alias.old_ref = ?",
        [format!("{}://{rest}#{anchor}", rules.stored_scheme)],
        |row| row.get(0),
    )
    .optional()
    .map_err(lost())
}

/// `block_names.review_conflicts`: the names that several units of a page share.
fn shared_names(corpus: &Corpus) -> Result<Vec<Finding>, Reason> {
    let lost = || corpus.reader.fail(Reason::StoreError);
    let conn = corpus.reader.conn;
    let names: Vec<(String, String, i64)> = conn
        .prepare("SELECT path, name, units FROM store_unit_block_conflicts ORDER BY path, name")
        .and_then(|mut rows| rows.query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?.collect())
        .map_err(lost())?;
    let mut links = conn
        .prepare(
            "SELECT source_path, occurrence, line FROM graph_unit_links WHERE target_path = ? AND fragment = '^' || ? \
             AND resolution = 'ambiguous' ORDER BY source_path, occurrence",
        )
        .map_err(lost())?;
    let mut findings = Vec::new();
    for (path, name, count) in names {
        corpus.live()?;
        let linked: Vec<(String, i64, i64)> = links
            .query_map(params![path, name], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))
            .and_then(Iterator::collect)
            .map_err(lost())?;
        let listed = &linked[..linked.len().min(LISTED)];
        let item = |(path, occurrence, line): &(String, i64, i64)| {
            J::obj([("path", J::str(path)), ("occurrence", J::Int(*occurrence)), ("line", J::Int(*line))])
        };
        let next = match listed.last().filter(|_| listed.len() < linked.len()) {
            Some((source, occurrence, _)) => {
                cursor(vec![J::str(&path), J::str(&name), J::str(source), J::Int(*occurrence)])
            }
            None => J::Null,
        };
        let partition = format!("unit-block-name:{name}");
        let mut found = finding(
            path,
            format!("{count} units share the block name ^{name}."),
            "Give each unit a distinct block name and update its referring links.",
            J::obj([
                ("review_partition", J::str(&partition)),
                ("signal_version", J::Str(partition)),
                ("block_name", J::Str(name)),
                (
                    "referring_links",
                    J::obj([
                        ("items", J::Arr(listed.iter().map(item).collect())),
                        ("total", J::Int(linked.len() as i64)),
                        ("continuation", next),
                    ]),
                ),
            ]),
        );
        found.decided_by = linked.into_iter().map(|(source, _, _)| source).collect();
        findings.push(found);
    }
    Ok(findings)
}

/// Python reads a page that the store does not own from the disk, with its units.
fn owned(corpus: &Corpus, path: &str) -> Result<(), Reason> {
    if corpus.owned(path)? { Ok(()) } else { Err(Reason::NotPorted) }
}

/// `relationships.orphaned_units`: the units that a relationship names and that their page has not, or has twice.
fn units_gone(corpus: &Corpus, detached: &HashSet<(String, String)>) -> Result<Vec<Finding>, Reason> {
    let rows: Vec<(String, String, String)> = corpus
        .reader
        .conn
        .prepare(
            "WITH held AS (SELECT DISTINCT parent_path FROM store_unit_ids), \
             present AS (SELECT s.parent_path, s.parent_ref, s.anchor FROM held \
             CROSS JOIN semantic_units s ON s.parent_path = held.parent_path \
             JOIN store_pages p ON p.path = s.parent_path AND p.sha256 = s.parent_source_hash \
             WHERE s.anchor IS NOT NULL GROUP BY s.parent_path, s.parent_ref, s.anchor HAVING COUNT(*) = 1) \
             SELECT u.id, u.parent_path, u.anchor FROM store_unit_ids u \
             LEFT JOIN present ON present.parent_path = u.parent_path AND present.anchor = u.anchor \
             AND (u.parent_ref IS NULL OR present.parent_ref = u.parent_ref) \
             WHERE present.parent_path IS NULL \
             AND EXISTS (SELECT 1 FROM store_relationships r \
             WHERE (r.source_unit_id = u.id OR r.target_unit_id = u.id) AND r.retired_revision IS NULL) \
             ORDER BY u.parent_path, u.anchor, u.id",
        )
        .and_then(|mut rows| rows.query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))?.collect())
        .map_err(corpus.reader.fail(Reason::StoreError))?;
    let mut findings = Vec::new();
    for (id, path, anchor) in rows {
        let unit = (path, anchor);
        if detached.contains(&unit) {
            continue;
        }
        let (path, anchor) = unit;
        owned(corpus, &path)?;
        findings.push(finding(
            path,
            format!("Stored relationships still name the missing unit #{anchor}."),
            "Restore the original anchor or update its stored relationships.",
            J::obj([("unit_id", J::str(&id)), ("anchor", J::Str(anchor)), ("signal_version", J::Str(id))]),
        ));
    }
    Ok(findings)
}

/// `relationships.orphaned_pages`: the pages that a relationship names and that are gone, or have another identity.
fn pages_gone(corpus: &Corpus, rules: &Rules) -> Result<Vec<Finding>, Reason> {
    type Row = (String, Option<String>, Option<String>, Option<String>);
    let rows: Vec<Row> = corpus
        .reader
        .conn
        .prepare(
            "WITH targets AS (SELECT DISTINCT target_page_path AS path, target_page_ref AS ref FROM store_relationships \
             WHERE retired_revision IS NULL AND target_page_path IS NOT NULL) \
             SELECT targets.path, targets.ref, p.path, p.frontmatter_json FROM targets \
             LEFT JOIN store_pages p ON p.path = targets.path ORDER BY targets.path, targets.ref",
        )
        .and_then(|mut rows| {
            rows.query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)))?.collect()
        })
        .map_err(corpus.reader.fail(Reason::StoreError))?;
    let mut findings = Vec::new();
    for (path, reference, live, fields) in rows {
        if live.is_some() && (reference.is_none() || of_page(corpus, rules, fields.as_deref())? == reference) {
            continue;
        }
        owned(corpus, &path)?;
        let version = reference.clone().unwrap_or_else(|| path.clone());
        findings.push(finding(
            path,
            "Stored relationships still name the missing page.".to_owned(),
            "Restore the original page or update its stored relationships.",
            J::obj([("page_ref", reference.map_or(J::Null, J::Str)), ("signal_version", J::Str(version))]),
        ));
    }
    Ok(findings)
}

/// `relationships.page_reference`.
fn of_page(corpus: &Corpus, rules: &Rules, fields: Option<&str>) -> Result<Option<String>, Reason> {
    let fields: Value = serde_json::from_str(fields.filter(|text| !text.is_empty()).unwrap_or("{}"))
        .map_err(|_| Reason::StoreError)?;
    let keys = &corpus.reader.state.names.identity_keys;
    let mut front = Vec::new();
    for key in keys {
        let value = match fields.get(key) {
            None => continue,
            Some(Value::Null) => Y::Null,
            Some(Value::String(text)) => Y::Str(text.clone()),
            Some(Value::Number(number)) => Y::Int(number.as_i64().ok_or(Reason::PageUnported)?),
            Some(_) => Y::Bool(true),
        };
        front.push((key.clone(), value));
    }
    Ok(page_id(&Y::Map(front), keys)?.map(|id| format!("{}{id}", rules.ref_stored)))
}
