//! The pages that hold the same bytes, and the Sources that share an address but not their bytes (`duplicate_audit`).
//!
//! The derived rows only propose groups. Each page of a group is read again and its original is hashed anew. A group
//! that a fold could join goes back to Python: its steps need every page that cites one of the members. A group in both
//! lanes never folds, so it is served.

use std::collections::{BTreeSet, HashSet};
use std::io::Read;
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use serde::Deserialize;
use sha2::{Digest, Sha256};

use super::Frame;
use crate::address::{self, address, fenced_capture, is_sha256, plain_path, python_text, Lookup};
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::dataset::rows::repr;
use crate::fold;
use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{self, py_strip, Identity, Reader};
use crate::sha256;
use crate::silence::Silence;
use crate::yaml::Y;

const CONTENT: &str = "duplicate_content";
const SOURCE_URL: &str = "duplicate_source_url";

/// The rows that one value groups, oldest first (`lexstore._PAYLOAD_GROUPS_SQL` and `_SOURCE_URL_GROUPS_SQL`).
const PAYLOADS: &str = "SELECT payload_hash, path FROM pages WHERE payload_hash IN (SELECT payload_hash FROM pages \
    WHERE payload_hash IS NOT NULL GROUP BY payload_hash HAVING COUNT(*) > 1) ORDER BY payload_hash, mtime_ns, path";
const ADDRESSES: &str = "SELECT source_url, path FROM pages WHERE source_url IN (SELECT source_url FROM pages \
    WHERE source_url IS NOT NULL GROUP BY source_url HAVING COUNT(*) > 1) ORDER BY source_url, mtime_ns, path";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// What the lookup of an address goes by, which judges a Source in the same way.
    address: address::State,
    /// `duplicates.EVIDENCE`: the folder of the other lane.
    evidence: String,
    /// `source_coverage.CAPTURE_HEADING`, the statuses of a retired copy and the prefix of a protected name.
    capture_heading: String,
    retired: Vec<String>,
    protected_prefix: String,
    /// The categories in the order in which this process walks them, which the coverage keeps.
    order: Vec<String>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Lane {
    Sources,
    Evidence,
}

/// `duplicate_audit.Member`.
struct Member {
    path: String,
    reference: String,
    lane: Lane,
    captured: String,
    sha256: String,
    /// The size of the original. None for a page that holds its own text.
    size: Option<i64>,
    /// The address that the page's own header states.
    address: Option<String>,
    front: Y,
}

struct Check<'a> {
    corpus: &'a Corpus<'a>,
    rules: &'a Rules,
    lookup: Lookup<'a>,
}

type Groups = Vec<(String, Vec<String>)>;

pub fn check(corpus: &Corpus, state: &Frame, wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.duplicates;
    if !rules.address.indexed {
        return Err(Reason::RowsOutdated);
    }
    let reader = Reader { conn: corpus.reader.conn, control: corpus.control, state: corpus.reader.state };
    let lookup = Lookup { silence: Silence::read(&reader)?, reader, state: &rules.address };
    lookup.current()?;
    let check = Check { corpus, rules, lookup };
    let mut findings = Vec::new();
    let mut report = vec![("index", J::str("complete")), ("stale_index_groups", J::Int(0)), ("unverifiable_groups", J::Int(0))];
    if wanted.contains(CONTENT) {
        let mut copies = 0;
        for (sha256, paths) in check.groups(PAYLOADS)? {
            let paths: Vec<String> = paths.into_iter().filter(|path| !check.lookup.silence.covers(path)).collect();
            if paths.len() < 2 {
                continue;
            }
            let members = check.members(paths)?;
            let lanes = |lane| members.iter().any(|member| member.lane == lane);
            if members.iter().any(|member| member.sha256 != sha256) || !lanes(Lane::Sources) || !lanes(Lane::Evidence) {
                return Err(Reason::NotPorted);
            }
            copies += members.len() as i64 - 1;
            findings.push(content(members, &sha256)?);
        }
        let spanning = J::obj([
            ("groups", J::Int(findings.len() as i64)),
            ("copies", J::Int(copies)),
            ("verified", J::str("re-hashed")),
        ]);
        report.push(("content", if findings.is_empty() { J::Obj(Vec::new()) } else { J::obj([("spanning", spanning)]) }));
        findings.sort_by(|one: &Finding, other| one.path.cmp(&other.path));
    }
    if wanted.contains(SOURCE_URL) {
        let mut sources = 0;
        let mut shared = Vec::new();
        for (address, paths) in check.groups(ADDRESSES)? {
            let paths: Vec<String> = paths.into_iter().filter(|path| !check.lookup.silence.covers(path)).collect();
            if paths.len() < 2 {
                continue;
            }
            let members = check.members(paths)?;
            if members.iter().any(|member| member.address.as_deref() != Some(&address)) {
                return Err(Reason::NotPorted);
            }
            if members.iter().map(|member| &member.sha256).collect::<HashSet<_>>().len() > 1 {
                sources += members.len() as i64;
                shared.push(same_address(members, &address)?);
            }
        }
        report.push(("source_url", J::obj([
            ("groups", J::Int(shared.len() as i64)),
            ("sources", J::Int(sources)),
            ("verified", J::str("re-hashed")),
        ])));
        shared.sort_by(|one: &Finding, other| one.path.cmp(&other.path));
        findings.extend(shared);
    }
    let covered = rules.order.iter().filter(|name| wanted.contains(*name));
    let coverage = covered.filter_map(|name| [CONTENT, SOURCE_URL].into_iter().find(|known| known == name));
    Ok(Outcome {
        findings,
        coverage: coverage.map(|name| (name, J::str("complete"))).collect(),
        metadata: vec![("duplicates", J::obj(report))],
    })
}

impl Check<'_> {
    fn groups(&self, sql: &str) -> Result<Groups, Reason> {
        let failed = self.corpus.reader.fail(Reason::StoreError);
        let mut rows = self.corpus.reader.conn.prepare_cached(sql).map_err(&failed)?;
        let rows = rows.query_map([], |row| Ok((row.get(0)?, row.get(1)?))).map_err(&failed)?;
        let mut groups: Groups = Vec::new();
        for row in rows {
            let (value, path): (String, String) = row.map_err(&failed)?;
            match groups.last_mut() {
                Some((last, paths)) if *last == value => paths.push(path),
                _ => groups.push((value, vec![path])),
            }
        }
        Ok(groups)
    }

    /// `_member` for each path. A page that no longer holds what its row says goes back to Python, which counts it. The
    /// members come in `filing_order`.
    fn members(&self, paths: Vec<String>) -> Result<Vec<Member>, Reason> {
        let mut members = paths.into_iter().map(|path| self.member(path)).collect::<Result<Vec<_>, _>>()?;
        members.sort_by_cached_key(|member| (member.captured.is_empty(), member.captured.clone(), member.path.clone()));
        Ok(members)
    }

    fn member(&self, path: String) -> Result<Member, Reason> {
        self.corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let below = path.strip_prefix(&self.corpus.reader.state.vault.managed_prefix).ok_or(Reason::PageUnported)?;
        let evidence = below.split('/').next() == Some(&self.rules.evidence);
        let (body, _) = self.corpus.loader.row(&path)?.ok_or(Reason::PageUnported)?;
        let text = String::from_utf8(body).map_err(|_| Reason::PageUnported)?;
        let folded = fold::casefold(&path).ok_or(Reason::PageUnported)?;
        // The binding of a protected page decides whether its original counts.
        if !plain_path(&path) || folded.split('/').any(|name| name.starts_with(&self.rules.protected_prefix)) {
            return Err(Reason::PageUnported);
        }
        let (front, reference, original, lane) = if evidence {
            if folded.contains(".asice.documents/") {
                return Err(Reason::PageUnported);
            }
            let (front, reference, original) = self.evidence(&text)?;
            (front, reference, Some(original), Lane::Evidence)
        } else {
            if !self.lookup.in_sources(&path)? {
                return Err(Reason::PageUnported);
            }
            let source = self.lookup.source(path.clone())?.ok_or(Reason::NotPorted)?;
            let original = source.original.map(|original| (original.path, original.sha256));
            (source.front, source.reference, original, Lane::Sources)
        };
        let (sha256, size) = match original {
            Some((original, sha256)) => {
                let size = self.original(&path, &original, &sha256)?;
                (sha256, Some(size))
            }
            None => (self.held_text(&front, &text)?, None),
        };
        Ok(Member {
            captured: python_text(front.get("captured"))?,
            address: if lane == Lane::Sources { address(&front)? } else { None },
            path,
            reference,
            lane,
            sha256,
            size,
            front,
        })
    }

    /// The header of an Evidence page, its ref, and the original that it keeps (`duplicates.derive_page_payload`).
    fn evidence(&self, text: &str) -> Result<(Y, String, (String, String)), Reason> {
        let (front, _) = self.lookup.front(text)?;
        let retired = match front.get("status") {
            None | Some(Y::Null) => false,
            Some(Y::Str(status)) => self.rules.retired.contains(&fold::casefold(status).ok_or(Reason::PageUnported)?),
            Some(_) => return Err(Reason::PageUnported),
        };
        if retired || front.get("governance_companion").is_some() {
            return Err(Reason::NotPorted);
        }
        let original = match (front.get("evidence_file"), front.get("binary_sha256")) {
            (Some(Y::Str(path)), Some(Y::Str(sha256))) if is_sha256(sha256) => (path.clone(), sha256.clone()),
            _ => return Err(Reason::NotPorted),
        };
        let names = &self.corpus.reader.state.names;
        let Identity::Valid(id) = read::identity(&front, &names.identity_keys)? else { return Err(Reason::NotPorted) };
        Ok((front, format!("{}{id}", names.ref_prefix), original))
    }

    /// The hash of the text that a Source holds as its own.
    fn held_text(&self, front: &Y, text: &str) -> Result<String, Reason> {
        let heading = &self.rules.capture_heading;
        let held = if front.get("original_sha256").is_some() {
            fenced_capture(text, heading)
        } else {
            let (_, body) = self.lookup.front(text)?;
            body.split_once(&format!("\n{heading}\n")).map(|(_, held)| py_strip(held))
        };
        Ok(sha256::hex_digest(held.ok_or(Reason::PageUnported)?.as_bytes()))
    }

    /// `duplicates.original_size`: the size of an original that still has its hash. One that is not simply there can be
    /// in shared storage, so Python looks for it.
    fn original(&self, page: &str, original: &str, sha256: &str) -> Result<i64, Reason> {
        let folder = |path: &str| path.rsplit_once('/').map(|(folder, _)| folder.to_owned());
        if !plain_path(original) || folder(original) != folder(page) || original.to_ascii_lowercase().ends_with(".md") {
            return Err(Reason::PageUnported);
        }
        let root = Root::open(Path::new(&self.corpus.reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
        let mut file = root.file(original, libc::O_NONBLOCK).map_err(|_| Reason::PageUnported)?;
        let found = file.metadata().map_err(|_| Reason::PageUnported)?;
        if !found.is_file() || found.nlink() != 1 {
            return Err(Reason::PageUnported);
        }
        let (mut hash, mut size, mut part) = (Sha256::new(), 0, vec![0; 1 << 20]);
        loop {
            self.corpus.control.stop_reason().map_or(Ok(()), Err)?;
            let read = file.read(&mut part).map_err(|_| Reason::PageUnported)?;
            if read == 0 {
                break;
            }
            hash.update(&part[..read]);
            size += read as i64;
        }
        if sha256::hex(&hash.finalize()) == sha256 { Ok(size) } else { Err(Reason::NotPorted) }
    }
}

/// The paths of the members as Python prints them, one after the other.
fn listed(members: &[Member]) -> Result<String, Reason> {
    let names: Vec<String> = members.iter().map(|member| repr(&J::str(&member.path))).collect::<Result<_, _>>()?;
    Ok(names.join(", "))
}

fn content(members: Vec<Member>, sha256: &str) -> Result<Finding, Reason> {
    let why = "the identical bytes sit in both lanes, and a fold never crosses lanes";
    let short = &sha256[..12];
    let canonical = members[0].path.clone();
    Ok(Finding {
        category: CONTENT,
        severity: "info",
        detail: format!("{} live pages hold identical bytes ({short}), spanning: {}", members.len(), listed(&members)?),
        proposed_fix: Some(format!("No fold is offered: {why}.")),
        paths: members.iter().map(|member| member.path.clone()).collect(),
        meta: Some(J::obj([
            ("lane", J::str("spanning")),
            ("payload_sha256", J::str(sha256)),
            ("protected", J::Bool(false)),
            ("members", shown(&members)?),
            ("suggested_canonical", J::str(&canonical)),
            ("canonical_because", J::str("the oldest filing")),
            ("bytes_freed", J::Int(members[1..].iter().filter_map(|member| member.size).sum())),
            ("steps", J::Arr(Vec::new())),
            ("no_fold", J::str(why)),
        ])),
        path: canonical,
        ..Finding::default()
    })
}

fn same_address(members: Vec<Member>, address: &str) -> Result<Finding, Reason> {
    Ok(Finding {
        category: SOURCE_URL,
        severity: "info",
        path: members[0].path.clone(),
        detail: format!(
            "{} live Sources share the URL {address} but hold different bytes: {}",
            members.len(),
            listed(&members)?
        ),
        proposed_fix: Some(
            "No fold is offered, because the captured bytes differ. Link the Sources or supersede one through the normal \
             tools if one captures the same page again."
                .to_owned(),
        ),
        paths: members.iter().map(|member| member.path.clone()).collect(),
        meta: Some(J::obj([
            ("canonical_url", J::str(address)),
            ("members", shown(&members)?),
            ("no_fold", J::str("the bytes differ")),
        ])),
        ..Finding::default()
    })
}

/// `Member.as_dict`.
fn shown(members: &[Member]) -> Result<J, Reason> {
    let shown = members.iter().map(|member| {
        let (lane, name, value) = match member.lane {
            Lane::Sources => ("Sources", "mappings", mappings(&member.front)?),
            Lane::Evidence => ("Evidence", "families", families(member)?),
        };
        let captured = if member.captured.is_empty() { J::Null } else { J::str(&member.captured) };
        Ok(J::obj([
            ("ref", J::str(&member.reference)),
            ("path", J::str(&member.path)),
            ("lane", J::str(lane)),
            ("captured", captured),
            (name, value),
        ]))
    });
    Ok(J::Arr(shown.collect::<Result<_, Reason>>()?))
}

/// `evidence_reuse.listed_families` of a page that lists none: the folder that it lies in.
fn families(member: &Member) -> Result<J, Reason> {
    if member.front.get("families").is_some() {
        return Err(Reason::PageUnported);
    }
    let parts: Vec<&str> = member.path.rsplit('/').collect();
    // The scope and the category are the two folders between the lane and the page.
    let [_, category, scope, _, above @ ..] = parts.as_slice() else { return Err(Reason::PageUnported) };
    if above.len() > 1 {
        return Err(Reason::PageUnported);
    }
    Ok(J::Arr(vec![J::obj([("scope", J::str(*scope)), ("category", J::str(*category))])]))
}

/// `adoption_plan.page_mappings`: the paths from which an import took the page.
fn mappings(front: &Y) -> Result<J, Reason> {
    const FIELDS: [&str; 3] = ["imported_from", "import_collection", "collection_path"];
    let texts = |held: &Y| -> Vec<(String, String)> {
        let text = |name: &str| match held.get(name) {
            Some(Y::Str(text)) if !py_strip(text).is_empty() => Some((name.to_owned(), text.clone())),
            _ => None,
        };
        FIELDS.into_iter().filter_map(text).collect()
    };
    let named = |fields: &[(String, String)]| fields.first().is_some_and(|(name, _)| name == FIELDS[0]);
    let first = texts(front);
    // Python shows the page's own fields composed.
    if named(&first) && first.iter().any(|(_, text)| fold::nfkc(text).as_ref() != Some(text)) {
        return Err(Reason::PageUnported);
    }
    let more = match front.get("also_imported_from") {
        Some(Y::Seq(items)) => items.iter().filter(|item| matches!(item, Y::Map(_))).map(texts).collect(),
        _ => Vec::new(),
    };
    let shown = [first].into_iter().chain(more).filter(|fields| named(fields));
    Ok(J::Arr(
        shown.map(|fields| J::Obj(fields.into_iter().map(|(name, text)| (name, J::Str(text))).collect())).collect(),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::yaml;

    #[test]
    fn a_mapping_needs_the_path_that_it_names() {
        let front = "imported_from: a/b.txt\ncollection_path: ' '\nalso_imported_from:\n- {collection_path: c, imported_from: d}\n- {import_collection: e}\n- f\n";
        let shown = mappings(&yaml::parse(front).unwrap()).unwrap();
        let mut text = String::new();
        shown.write_compact(&mut text, false);
        assert_eq!(text, r#"[{"imported_from":"a/b.txt"},{"imported_from":"d","collection_path":"c"}]"#);
    }
}
