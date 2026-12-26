//! The parts of packs that wait for the owner's decision (`held.review_page`), without a choice by review state.

use super::record::{self, text, Keys};
use super::{truthy, Packs, UNPORTED};
use crate::json::J;
use crate::protocol::Reason;
use crate::sha256;

// The closed values that the record and the hold carry: `format.KIND_SKILL`, the dispositions of `record.py`,
// `mapped.BLOCKING`, `compare.DELETED` and `compare.REVISE_REFUSED`.
const SKILL: &str = "skill";
const CREATED: &str = "created";
const MAPPED: &str = "mapped";
const BLOCKING: &str = "blocking_differences";
const DELETED: &str = "deleted_by_you";
const REVISE_REFUSED: &str = "revise_refused";

/// How much of the packs the page covers. A page that covers them all says nothing.
const PARTIAL: &str = "partial";
const UNKNOWN: &str = "unknown";

/// The findings of one page, its status, and where the next page starts: the three values of `held.review_page`.
pub fn review_page(packs: &mut Packs, limit: usize, continuation: Option<&str>) -> Result<J, Reason> {
    let (start, first_part) = continuation.map_or(("", ""), |at| at.split_once('/').unwrap_or((at, "")));
    let Some(Keys { shown, more }) = record::page_keys(packs, start)? else {
        return Ok(answer(Vec::new(), Some(UNKNOWN), None));
    };
    let mut found = Vec::new();
    let mut status = (more.is_some() || !start.is_empty()).then_some(PARTIAL);
    for key in &shown {
        let first = if key == start { first_part } else { "" };
        let Some(pack) = record::read_document(packs, key)? else {
            status = Some(UNKNOWN);
            continue;
        };
        match findings(packs, &pack, first, limit, &mut found)? {
            Read::Whole => {}
            Read::Broken => status = Some(UNKNOWN),
            Read::Full(part) => return Ok(answer(found, status.or(Some(PARTIAL)), Some(format!("{key}/{part}")))),
        }
    }
    if let Some(more) = &more {
        packs.rests_on(&record::path_of(&packs.state.records, more), more);
    }
    Ok(answer(found, status, more))
}

fn answer(found: Vec<J>, status: Option<&str>, next: Option<String>) -> J {
    let next = next.map_or(J::Null, J::Str);
    J::obj([("findings", J::Arr(found)), ("status", status.map_or(J::Null, J::str)), ("next", next)])
}

/// How the reading of one pack ended.
enum Read {
    Whole,
    /// Python stops at a part that is not valid. What it found before stays.
    Broken,
    /// The page is full, and this held part is the first of the next one.
    Full(String),
}

/// The held parts of one pack from `first` on, in the order of their ids.
fn findings(packs: &mut Packs, pack: &J, first: &str, limit: usize, found: &mut Vec<J>) -> Result<Read, Reason> {
    let Some(parts) = record::part_documents(pack) else { return Ok(Read::Broken) };
    let mut parts: Vec<_> = parts.iter().filter(|(id, _)| id.as_str() >= first).collect();
    parts.sort_unstable_by(|left, right| left.0.cmp(&right.0));
    let known = record::known_fields(pack, &packs.state.record_fields);
    for (id, part) in parts {
        packs.go_on()?;
        if !matches!(part, J::Obj(_)) {
            return Ok(Read::Broken);
        }
        if matches!(part.get("held"), None | Some(J::Null)) {
            continue;
        }
        if !known || !record::valid_part(part) {
            return Ok(Read::Broken);
        }
        if limit > 0 && found.len() == limit {
            return Ok(Read::Full(id.clone()));
        }
        found.push(finding(packs, pack, part)?);
    }
    Ok(Read::Whole)
}

/// The text of a field that Python's dataclass holds unchecked. Another value is one whose `str` this port does not give.
fn plain<'a>(part: &'a J, name: &str) -> Result<Option<&'a str>, Reason> {
    match part.get(name) {
        None | Some(J::Null) => Ok(None),
        Some(J::Str(text)) => Ok(Some(text)),
        Some(_) => Err(UNPORTED),
    }
}

/// `held._finding`, as `AuditFinding.as_dict` gives it.
fn finding(packs: &mut Packs, pack: &J, part: &J) -> Result<J, Reason> {
    let held = part.get("held").ok_or(UNPORTED)?;
    // A reply holds no whole number outside 64 bits.
    if big(held) {
        return Err(UNPORTED);
    }
    let named = |name: &str| plain(part, name)?.ok_or(UNPORTED);
    let (id, kind, disposition) = (named("id")?, named("kind")?, named("disposition")?);
    let base = plain(part, "base_version")?;
    let (pack_id, version) = (text(pack, "id").ok_or(UNPORTED)?, text(pack, "version").ok_or(UNPORTED)?);
    // `held._page_of`.
    let target = plain(part, "target")?;
    let planned = if kind == SKILL { None } else { record::part_page(pack, id) };
    let page = planned.or(target);
    let reason = plain(held, "reason")?;
    let differs = held.get("differences").is_some_and(truthy);
    let label = match reason {
        Some(BLOCKING) if !differs => "mapped collection unverified".to_owned(),
        Some(REVISE_REFUSED) => "update refused".to_owned(),
        _ => reason.filter(|reason| !reason.is_empty()).unwrap_or("part mismatch").replace('_', " "),
    };
    let mut detail = format!("Pack {pack_id} {version} · part {id} · {label}");
    if let Some(base) = base.filter(|base| !base.is_empty() && *base != version) {
        detail.push_str(&format!(" · base {base}"));
    }
    if reason == Some(BLOCKING) || (kind != SKILL && disposition == CREATED) {
        detail.push_str(" · managed skills off");
    }
    let fix = how_to_resolve(id, kind, disposition, held, reason, differs)?;
    let category = &packs.state.category;
    let mut meta = vec![
        ("pack", J::str(pack_id)),
        ("part", J::str(id)),
        ("pack_version", J::str(version)),
        ("base_version", base.map_or(J::Null, J::str)),
        ("review_partition", J::Str(format!("{category}:{pack_id}:{id}"))),
        ("signal_version", J::Str(signal(version, base, held))),
    ];
    if let Some(note) = held.get("note").filter(|note| truthy(note)) {
        meta.push(("note", note.clone()));
    }
    meta.extend([
        ("reason", reason.map_or(J::Null, J::str)),
        ("blocking", held.get("blocking").cloned().unwrap_or(J::Arr(Vec::new()))),
        ("proposed", held.get("proposed").cloned().unwrap_or(J::Obj(Vec::new()))),
    ]);
    let finding = J::obj([
        ("category", J::str(category)),
        ("severity", J::str("warn")),
        // `str(None)` is a word too.
        ("path", J::str(page.unwrap_or("None"))),
        ("detail", J::Str(detail)),
        ("proposed_fix", J::Str(fix)),
        ("meta", J::obj(meta)),
    ]);
    if let Some(page) = page {
        // `held.reference`.
        let reference = format!("{}{pack_id}/{id}", packs.state.reference);
        packs.rests_on(page, &reference);
    }
    Ok(finding)
}

fn big(value: &J) -> bool {
    match value {
        J::Big(_) => true,
        J::Arr(items) => items.iter().any(big),
        J::Obj(entries) => entries.iter().any(|(_, value)| big(value)),
        _ => false,
    }
}

/// `held._signal`: the hash of this version of the hold. Unlike the hash of a plan, its text has no ASCII escapes.
fn signal(version: &str, base: Option<&str>, held: &J) -> String {
    let change = J::Arr(vec![J::str(version), base.map_or(J::Null, J::str), held.clone()]);
    let mut written = String::new();
    change.write_compact(&mut written, true);
    sha256::hex_digest(written.as_bytes())
}

/// `held._how_to_resolve`: the calls that settle the part, with the answers that apply to it.
fn how_to_resolve(
    id: &str,
    kind: &str,
    disposition: &str,
    held: &J,
    reason: Option<&str>,
    differs: bool,
) -> Result<String, Reason> {
    // Python puts the other answer into the finished sentence, so an id with that word in it changes too.
    let first = format!(
        "Call pack.preview with the pack source and the resolution {{\"{id}\": {{\"take_pack\": true}}}}, then pack.install with its \
         plan_id; with a source of a higher version, call pack.upgrade instead. "
    );
    let keep = || first.replace("take_pack", "keep_mine");
    Ok(match reason {
        Some(BLOCKING) if !differs => "Check access to the mapped collection. Restore it if missing, then call pack.enable to \
                                       check it again."
            .to_owned(),
        Some(BLOCKING) => {
            let blocking = match held.get("blocking") {
                None => Vec::new(),
                Some(J::Arr(items)) => {
                    let name = |item: &J| if let J::Str(name) = item { Ok(name.clone()) } else { Err(UNPORTED) };
                    items.iter().map(name).collect::<Result<_, _>>()?
                }
                Some(_) => return Err(UNPORTED),
            }
            .join(", ");
            let blocking = if blocking.is_empty() { "the differences" } else { &blocking };
            format!(
                "{first}Use \"take_pack\" to add the pack's optional fields to your collection, \"keep_mine\" to keep it as it is, \
                 or \"accept_differences\" to accept {blocking}."
            )
        }
        _ if disposition == MAPPED && kind == SKILL => {
            format!("{}Use \"keep_mine\" to record the pack's new text as the base and keep your skill.", keep())
        }
        Some(DELETED) => {
            format!("{}Use \"keep_mine\" to leave it deleted, or restore it first and then use \"take_pack\".", keep())
        }
        _ => format!(
            "{first}Use \"take_pack\" to replace your part with the pack's version, or \"keep_mine\" to keep yours and record the \
             pack's version as the base."
        ),
    })
}
