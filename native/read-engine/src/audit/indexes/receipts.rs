//! The chains of the governance receipts (`governance.receipts.verify_chain`), read and never written.
//!
//! Every line of every file is proved: its shape, its number, its link to the line before and its own hash. Then the end
//! of the chain is compared with what this machine remembers of it. A line whose fault Python words by its JSON reader,
//! and a time in another spelling than the one that Python writes, hand the call back.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::io;
use std::path::Path;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use super::Frame;
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::calendar::Day;
use crate::dataset::rows::parse;
use crate::fold;
use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{canonical_uuid, present, steady_file};
use crate::sha256;

const GENESIS: &str = "0000000000000000000000000000000000000000000000000000000000000000";
/// Lines between two looks at the request's stop.
const LINES_PER_CHECK: usize = 256;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The governance sidecar on this machine.
    sidecar: String,
    /// The folder of the chains as Python spells it, or null behind a link.
    events: Option<String>,
    /// The same folder below the vault: as this layout spells it, and then as the other one does.
    folders: Vec<String>,
    schema: String,
    /// `_EVENT_PAYLOAD_FIELDS`: what a receipt of each kind and phase may hold.
    fields: BTreeMap<String, BTreeMap<String, BTreeSet<String>>>,
    /// `_OUTCOME_FIELDS`.
    outcome: BTreeSet<String>,
    most_bytes: usize,
    most_outcomes: usize,
    /// `memory_refs.REF_PREFIXES`.
    references: Vec<String>,
}

/// One entry of the report's `issues`.
struct Issue {
    code: &'static str,
    path: String,
    detail: String,
}

fn issue(code: &'static str, path: &str, detail: impl Into<String>) -> Issue {
    Issue { code, path: path.to_owned(), detail: detail.into() }
}

/// A line that is a JSON object, and where it stands.
struct Line {
    file: usize,
    offset: usize,
    ended: bool,
    value: J,
}

/// A line whose envelope is whole.
struct Receipt {
    file: usize,
    offset: usize,
    seq: i64,
    hash: String,
    phase: String,
    event: String,
    cause: Option<String>,
    /// Its own hash, its month and its end are right.
    proved: bool,
}

/// `receipts_head`: what this machine remembers of one chain.
struct Head {
    durable: (i64, String),
    observed: (i64, String),
    locator: String,
    offset: i64,
}

/// One evidence file: `_evidence_name_key` with its name.
type Part = (String, i64, String);

fn is_hex(text: &str, length: usize) -> bool {
    text.len() == length && text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

pub fn check(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.receipts;
    let base = rules.events.as_deref().ok_or(Reason::VaultLayout)?;
    let folder = rules.folders.first().ok_or(Reason::BadFrame)?;
    let vault = Path::new(&corpus.reader.state.vault.root);
    let file = Path::new(&state.indexes.files.governance);
    let conn = if corpus.window.granted(file) {
        Some(corpus.window.opened(file)?)
    } else if present(Path::new(&rules.sidecar))? {
        return Err(Reason::IndexMissing);
    } else {
        None
    };
    let anchors = Anchors { corpus, conn };
    let mut issues = Vec::new();
    // The instance of this machine.
    let mut active = None;
    if let Some(id) = anchors.instance()? {
        if !is_hex(&id, 32) {
            issues.push(issue("invalid_instance_id", base, "receipt instance id is invalid"));
        } else {
            match anchors.head(&id)? {
                Some(head) => active = Some((id, head)),
                None => issues.push(issue("sidecar_read_error", base, "receipt sidecar is missing its active anchor")),
            }
        }
    }
    let root = Root::open(vault).map_err(|_| Reason::VaultLayout)?;
    let there = match root.look(folder) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => false,
        Ok(entry) if entry.is_dir() => true,
        _ => return Err(Reason::VaultLayout),
    };
    let mut seen = false;
    let mut strange = Vec::new();
    if there {
        let markers = &corpus.reader.state.vault.conflict_markers;
        let mut conflicts = Vec::new();
        let mut instances = Vec::new();
        let mut pending = vec![String::new()];
        while let Some(at) = pending.pop() {
            corpus.control.stop_reason().map_or(Ok(()), Err)?;
            for (name, is_folder) in entries(&root, &format!("{folder}{at}"))? {
                let folded = fold::lower(&name).ok_or(Reason::PageUnported)?;
                if markers.iter().any(|marker| folded.contains(marker.as_str())) {
                    conflicts.push(format!("{base}{at}/{name}"));
                }
                if is_folder {
                    pending.push(format!("{at}/{name}"));
                    if at.is_empty() {
                        instances.push(name);
                    }
                }
            }
        }
        // Python names them in the order of the folder, which is the machine's.
        if conflicts.len() > 1 {
            return Err(Reason::PageUnported);
        }
        issues.extend(conflicts.iter().map(|path| issue("evidence_conflict", path, "conflicted receipt evidence")));
        instances.sort();
        for id in instances {
            let place = format!("{base}/{id}");
            let mine = active.as_ref().filter(|(active, _)| *active == id);
            seen |= mine.is_some();
            if !is_hex(&id, 32) {
                issues.push(issue("invalid_instance_id", &place, "receipt instance id is invalid"));
                continue;
            }
            let chain = Chain { corpus, rules, vault, place: &place, folder: &format!("{folder}/{id}"), id: &id };
            let (receipts, parts) = chain.read(&root, &mut issues)?;
            let own;
            let head = match mine {
                Some((_, head)) => Some(head),
                None => {
                    own = anchors.head(&id)?;
                    own.as_ref()
                }
            };
            match head {
                Some(head) => chain.anchored(&receipts, &parts, head, &mut issues)?,
                None => strange.push(id.clone()),
            }
            chain.terminals(&receipts, &mut issues);
        }
    }
    if let Some((id, head)) = active.as_ref().filter(|_| !seen) {
        let place = format!("{base}/{id}");
        let chain = Chain { corpus, rules, vault, place: &place, folder: &format!("{folder}/{id}"), id };
        chain.anchored(&[], &[], head, &mut issues)?;
    }
    let mut findings: Vec<Finding> = issues
        .into_iter()
        .map(|issue| Finding {
            category: "governance_receipts",
            severity: "error",
            path: issue.path,
            detail: format!("{}: {}", issue.code, issue.detail),
            proposed_fix: Some("Run `maintain_memory` with mode `reconcile` after reviewing evidence.".to_owned()),
            ..Finding::default()
        })
        .collect();
    findings.extend(strange.into_iter().map(|id| Finding {
        category: "governance_receipts",
        severity: "warn",
        path: format!("{folder}/{id}"),
        detail: format!(
            "receipt instance {id} has no local anchor, so a consistent rewrite of it cannot be told from the original"
        ),
        proposed_fix: Some(
            "Check that this instance belongs to a machine you trust; this machine anchors only its own instance."
                .to_owned(),
        ),
        ..Finding::default()
    }));
    Ok(findings.into())
}

/// The names in a folder, each with whether it is a folder. A link among them hands the call back.
fn entries(root: &Root, folder: &str) -> Result<Vec<(String, bool)>, Reason> {
    let mut found = Vec::new();
    for entry in root.list(folder).map_err(|_| Reason::VaultLayout)? {
        let entry = entry.map_err(|_| Reason::VaultLayout)?;
        let kind = entry.file_type().map_err(|_| Reason::VaultLayout)?;
        let name = entry.file_name().into_string().map_err(|_| Reason::PageUnported)?;
        if kind.is_symlink() {
            return Err(Reason::VaultLayout);
        }
        found.push((name, kind.is_dir()));
    }
    Ok(found)
}

/// The governance sidecar, when this machine has one.
struct Anchors<'a> {
    corpus: &'a Corpus<'a>,
    conn: Option<&'a Connection>,
}

impl Anchors<'_> {
    /// `_read_sidecar_instance_id`.
    fn instance(&self) -> Result<Option<String>, Reason> {
        let Some(conn) = self.conn else { return Ok(None) };
        conn.query_row("SELECT instance_id FROM receipt_instance WHERE singleton=1", [], |row| row.get(0))
            .optional()
            .map_err(self.corpus.reader.fail(Reason::StoreError))
    }

    /// `_read_sidecar_head`.
    fn head(&self, id: &str) -> Result<Option<Head>, Reason> {
        let Some(conn) = self.conn else { return Ok(None) };
        let failed = self.corpus.reader.fail(Reason::StoreError);
        let columns: i64 = conn
            .query_row(
                "SELECT count(*) FROM pragma_table_info('receipts_head') WHERE name IN ('path','byte_offset')",
                [],
                |row| row.get(0),
            )
            .map_err(&failed)?;
        if columns != 2 {
            return Err(Reason::RowsOutdated);
        }
        conn.query_row(
            "SELECT durable_seq, durable_hash, observed_seq, observed_hash, path, byte_offset \
             FROM receipts_head WHERE instance_id=?",
            [id],
            |row| {
                Ok(Head {
                    durable: (row.get(0)?, row.get(1)?),
                    observed: (row.get(2)?, row.get(3)?),
                    locator: row.get(4)?,
                    offset: row.get(5)?,
                })
            },
        )
        .optional()
        .map_err(failed)
    }
}

/// The files of one instance.
struct Chain<'a> {
    corpus: &'a Corpus<'a>,
    rules: &'a Rules,
    vault: &'a Path,
    /// The folder on the machine, and below the vault.
    place: &'a str,
    folder: &'a str,
    id: &'a str,
}

impl Chain<'_> {
    /// `_chain_state`: the receipts whose envelope is whole, with the files that hold them.
    fn read(&self, root: &Root, issues: &mut Vec<Issue>) -> Result<(Vec<Receipt>, Vec<Part>), Reason> {
        let mut parts: Vec<Part> = Vec::new();
        let mut strange = Vec::new();
        for (name, is_folder) in entries(root, self.folder)? {
            if !is_evidence(&name) {
                continue;
            }
            match evidence(&name) {
                Some(_) if is_folder => return Err(Reason::PageUnported),
                Some((month, part)) => parts.push((month, part, name)),
                None => strange.push(format!("{}/{name}", self.place)),
            }
        }
        parts.sort();
        strange.sort();
        issues.extend(strange.iter().map(|path| issue("invalid_month_filename", path, "invalid receipt month or part")));
        let mut lines = Vec::new();
        for (file, (_, _, name)) in parts.iter().enumerate() {
            let (bytes, _) = steady_file(self.vault, &format!("{}/{name}", self.folder)).ok_or(Reason::PageUnported)?;
            self.lines(file, &bytes, &format!("{}/{name}", self.place), &mut lines, issues)?;
        }
        Ok((self.proved(lines, &parts, issues)?, parts))
    }

    /// `_read_evidence_file`.
    fn lines(
        &self, file: usize, bytes: &[u8], path: &str, lines: &mut Vec<Line>, issues: &mut Vec<Issue>,
    ) -> Result<(), Reason> {
        let mut offset = 0;
        for (at, raw) in bytes.split_inclusive(|byte| *byte == b'\n').enumerate() {
            if at % LINES_PER_CHECK == 0 {
                self.corpus.control.stop_reason().map_or(Ok(()), Err)?;
            }
            let start = offset;
            offset += raw.len();
            if raw.len() > self.rules.most_bytes {
                issues.push(issue("record_too_large", path, format!("line {}", at + 1)));
                continue;
            }
            let line = raw.strip_suffix(b"\n").unwrap_or(raw);
            let line = line.strip_suffix(b"\r").unwrap_or(line);
            // Python guesses the encoding of a line by its first bytes, and words what is wrong with it.
            let text = std::str::from_utf8(line).ok().filter(|text| !text.contains('\0') && !text.starts_with('\u{feff}'));
            let value = text.and_then(parse).ok_or(Reason::PageUnported)?;
            if !matches!(value, J::Obj(_)) {
                issues.push(issue("invalid_record", path, format!("line {}", at + 1)));
                continue;
            }
            // Python keeps its own notes under these names while it reads.
            if value.get("_path").is_some() || value.get("_offset").is_some() {
                return Err(Reason::PageUnported);
            }
            lines.push(Line { file, offset: start, ended: raw.ends_with(b"\n"), value });
        }
        if !bytes.is_empty() && !bytes.ends_with(b"\n") {
            issues.push(issue("truncated_evidence", path, "nonempty JSONL file is missing its final newline"));
        }
        Ok(())
    }

    /// `_verify_records`.
    fn proved(&self, lines: Vec<Line>, parts: &[Part], issues: &mut Vec<Issue>) -> Result<Vec<Receipt>, Reason> {
        let mut found: Vec<Receipt> = Vec::with_capacity(lines.len());
        let mut expected = GENESIS.to_owned();
        for (at, line) in lines.into_iter().enumerate() {
            if at % LINES_PER_CHECK == 0 {
                self.corpus.control.stop_reason().map_or(Ok(()), Err)?;
            }
            let (month, part, name) = &parts[line.file];
            let path = &format!("{}/{name}", self.place);
            let value = &line.value;
            let stamped = match value.get("timestamp") {
                Some(J::Str(time)) => Some(month_of(time).ok_or(Reason::PageUnported)?),
                _ => None,
            };
            let in_month = stamped == Some(month.as_str());
            if stamped.is_some() && !in_month {
                issues.push(issue("timestamp_month_mismatch", path, "record timestamp does not match evidence month"));
            }
            if let Some(fault) = self.rules.fault(value, stamped.is_some())? {
                issues.push(issue("invalid_envelope", path, fault));
                continue;
            }
            let text = |name: &str| match value.get(name) {
                Some(J::Str(text)) => Some(text.clone()),
                _ => None,
            };
            let whole = || Some((text("prev")?, text("hash")?, text("phase")?, text("event_id")?));
            let (prev, hash, phase, event) = whole().ok_or(Reason::PageUnported)?;
            let Some(J::Int(seq)) = value.get("seq") else { return Err(Reason::PageUnported) };
            if line.offset == 0 && *part != 0 && seq != part {
                issues.push(issue("invalid_part_start", path, "part starts at a different sequence"));
            }
            let before = found.last().map(|last| &parts[last.file].0);
            if before.is_some_and(|before| before != month) && prev != expected {
                issues.push(issue("broken_month_link", path, "first record does not link to prior month"));
            }
            let next = found.len() as i64 + 1;
            if *seq != next {
                issues.push(issue("sequence_break", path, format!("expected {next}")));
            }
            if prev != expected {
                issues.push(issue("broken_link", path, "prev does not match prior hash"));
            }
            let proved = own_hash(value, &prev).ok_or(Reason::PageUnported)? == hash;
            if !proved {
                issues.push(issue("hash_mismatch", path, "record hash differs"));
            }
            expected.clone_from(&hash);
            found.push(Receipt {
                file: line.file,
                offset: line.offset,
                seq: *seq,
                hash,
                phase,
                event,
                cause: text("causation_id"),
                proved: proved && in_month && line.ended,
            });
        }
        Ok(found)
    }

    /// `_anchor_issues`.
    fn anchored(&self, receipts: &[Receipt], parts: &[Part], head: &Head, issues: &mut Vec<Issue>) -> Result<(), Reason> {
        let tail = receipts.last().map_or((0, GENESIS), |last| (last.seq, last.hash.as_str()));
        let (seq, hash) = (head.durable.0, head.durable.1.as_str());
        let kept = receipts.iter().rev().find(|receipt| receipt.seq == seq).map_or(GENESIS, |receipt| &receipt.hash);
        if seq > tail.0 || kept != hash {
            issues.push(issue("durable_anchor_divergence", self.place, "durable head is not in chain"));
        }
        if seq > 0 && head.locator.is_empty() {
            issues.push(issue("locator_absent", self.place, "durable head has no usable JSONL locator"));
        } else if !self.located(receipts, parts, head)? {
            let detail = "durable locator differs from the verified JSONL record";
            issues.push(issue("locator_divergence", self.place, detail));
        }
        if (head.observed.0, head.observed.1.as_str()) != tail {
            let code = if head.observed.0 < tail.0 { "anchor_lag" } else { "truncated_tail" };
            issues.push(issue(code, self.place, "observed head differs from actual tail"));
        }
        Ok(())
    }

    /// `_scanned_locator_matches`.
    fn located(&self, receipts: &[Receipt], parts: &[Part], head: &Head) -> Result<bool, Reason> {
        let (seq, hash) = &head.durable;
        if *seq == 0 {
            return Ok(hash == GENESIS && head.locator.is_empty() && head.offset == 0);
        }
        let Some(receipt) = receipts.iter().find(|receipt| receipt.seq == *seq).filter(|receipt| receipt.hash == *hash)
        else {
            return Ok(false);
        };
        // Python's path drops an empty step and a dot.
        if head.locator.split('/').any(|step| step.is_empty() || step == ".") {
            return Err(Reason::PageUnported);
        }
        let Some((folder, name)) = head.locator.rsplit_once('/') else { return Ok(false) };
        let known = self.rules.folders.iter().any(|known| {
            folder.strip_prefix(known.as_str()).and_then(|rest| rest.strip_prefix('/')) == Some(self.id)
        });
        Ok(known && parts[receipt.file].2 == name && receipt.offset as i64 == head.offset && receipt.proved)
    }

    /// The operations that ended twice, and those that did not end.
    fn terminals(&self, receipts: &[Receipt], issues: &mut Vec<Issue>) {
        let mut ended: HashMap<&str, BTreeSet<&str>> = HashMap::new();
        let mut order = Vec::new();
        for receipt in receipts {
            if let (Some(cause), "committed" | "aborted") = (&receipt.cause, receipt.phase.as_str()) {
                let phases = ended.entry(cause).or_default();
                if phases.is_empty() {
                    order.push(cause);
                }
                phases.insert(&receipt.phase);
            }
        }
        for cause in order {
            if ended[cause.as_str()].len() > 1 {
                issues.push(issue("competing_terminals", self.place, cause.as_str()));
            }
        }
        for receipt in receipts {
            if receipt.phase == "intent" && !ended.contains_key(receipt.event.as_str()) {
                issues.push(issue("unresolved_intent", self.place, receipt.event.as_str()));
            }
        }
    }
}

/// The patterns `????-??.jsonl` and `????-??.???????????????????.jsonl`.
fn is_evidence(name: &str) -> bool {
    let Some(stem) = name.strip_suffix(".jsonl") else { return false };
    let stem: Vec<char> = stem.chars().collect();
    stem.get(4) == Some(&'-') && (stem.len() == 7 || (stem.len() == 27 && stem[7] == '.'))
}

/// `_evidence_name_key`: the month, and the first number of a part or 0.
fn evidence(name: &str) -> Option<(String, i64)> {
    let stem = name.strip_suffix(".jsonl")?;
    let digits = |text: &str| text.bytes().all(|byte| byte.is_ascii_digit());
    let (month, part) = (stem.get(..7)?, stem.get(7..)?);
    let (year, number) = (month.get(..4)?, month.get(5..)?);
    if !digits(year) || !digits(number) {
        return None;
    }
    Day::new(year.parse().ok()?, number.parse().ok()?, 1)?;
    let part = match part.strip_prefix('.') {
        None => 0,
        Some(part) if digits(part) => part.parse().ok().filter(|part| *part > 0)?,
        Some(_) => return None,
    };
    Some((month.to_owned(), part))
}

/// The month of a time as Python writes it, `YYYY-MM-DDTHH:MM:SSZ`. None for another spelling.
fn month_of(time: &str) -> Option<&str> {
    let bytes = time.as_bytes();
    let shaped = bytes.len() == 20
        && bytes.iter().enumerate().all(|(at, byte)| match at {
            4 | 7 => *byte == b'-',
            10 => *byte == b'T',
            13 | 16 => *byte == b':',
            19 => *byte == b'Z',
            _ => byte.is_ascii_digit(),
        });
    if !shaped {
        return None;
    }
    let number = |from: usize, to: usize| time[from..to].parse::<i64>().unwrap_or(i64::MAX);
    // Python writes a year of three digits without its zero.
    let whole = number(0, 4) >= 1000 && Day::new(number(0, 4), number(5, 7), number(8, 10)).is_some();
    (whole && number(11, 13) < 24 && number(14, 16) < 60 && number(17, 19) < 60).then(|| &time[..7])
}

/// `_record_hash`.
fn own_hash(value: &J, prev: &str) -> Option<String> {
    let J::Obj(entries) = value else { return None };
    let mut bytes = Vec::new();
    for at in (0..prev.len()).step_by(2) {
        bytes.push(u8::from_str_radix(prev.get(at..at + 2)?, 16).ok()?);
    }
    let rest = entries.iter().filter(|(name, _)| name != "hash").cloned().collect();
    bytes.extend(J::Obj(rest).canonical().as_bytes());
    Some(sha256::hex_digest(&bytes))
}

const ENVELOPE: [&str; 10] =
    ["schema", "event_id", "event_type", "phase", "timestamp", "instance_id", "seq", "prev", "hash", "durable"];

/// The kinds of receipt that `whole` judges.
const KINDS: [&str; 7] =
    ["disclosure", "token_mint", "token_redeem", "deletion", "recovery", "credential_block", "critical"];

fn text(value: Option<&J>) -> Option<&str> {
    match value {
        Some(J::Str(text)) => Some(text),
        _ => None,
    }
}

fn digest(value: Option<&J>) -> bool {
    text(value).is_some_and(|text| is_hex(text, 64))
}

/// `_opaque_causation_id`.
fn cause(value: Option<&J>) -> bool {
    text(value).is_some_and(|text| is_hex(text, 32) || is_hex(text, 64))
}

/// `_identifier_value`.
fn identifier(value: Option<&J>) -> bool {
    text(value).is_some_and(|text| {
        text.len() <= 256
            && text.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
            && text.bytes().all(|byte| byte.is_ascii_alphanumeric() || b"._:/-".contains(&byte))
    })
}

/// `_count`.
fn count(value: Option<&J>) -> bool {
    matches!(value, Some(J::Int(count)) if (0..=i64::from(i32::MAX)).contains(count))
}

impl Rules {
    /// `_envelope_error`. A digest with spaces in it, which Python reads past, and a number past 64 bits hand back.
    fn fault(&self, value: &J, timed: bool) -> Result<Option<&'static str>, Reason> {
        let J::Obj(entries) = value else { return Err(Reason::PageUnported) };
        if ENVELOPE.iter().any(|name| value.get(name).is_none()) {
            return Ok(Some("missing common envelope fields"));
        }
        let invalid = Ok(Some("invalid common envelope fields"));
        let (kind, phase) = (text(value.get("event_type")), text(value.get("phase")));
        if text(value.get("schema")) != Some(&self.schema) || !event_id(kind, phase, text(value.get("event_id"))) {
            return invalid;
        }
        if matches!(value.get("seq"), Some(J::Big(_))) {
            return Err(Reason::PageUnported);
        }
        let numbered = matches!(value.get("seq"), Some(J::Int(seq)) if *seq >= 1);
        if !text(value.get("instance_id")).is_some_and(|id| is_hex(id, 32)) || !numbered {
            return invalid;
        }
        let (Some(prev), Some(hash), Some(J::Bool(_))) =
            (text(value.get("prev")), text(value.get("hash")), value.get("durable"))
        else {
            return invalid;
        };
        if [prev, hash].iter().any(|text| text.contains(fold::is_space)) {
            return Err(Reason::PageUnported);
        }
        let hexadecimal = |text: &str| text.len().is_multiple_of(2) && text.bytes().all(|byte| byte.is_ascii_hexdigit());
        if !hexadecimal(prev) || !hexadecimal(hash) {
            return Ok(Some("invalid event schema"));
        }
        if prev.len() != 64 || hash.len() != 64 {
            return Ok(Some("invalid hash fields"));
        }
        let payload: BTreeMap<&str, &J> = entries
            .iter()
            .map(|(name, value)| (name.as_str(), value))
            .filter(|(name, _)| !name.starts_with('_') && !ENVELOPE.contains(name))
            .collect();
        if kind.is_some_and(|kind| self.fields.contains_key(kind) && !KINDS.contains(&kind)) {
            return Err(Reason::PageUnported);
        }
        let whole = timed && kind.zip(phase).is_some_and(|(kind, phase)| self.whole(kind, phase, &payload));
        Ok((!whole).then_some("invalid event schema"))
    }

    /// `_validate_event`.
    fn whole(&self, kind: &str, phase: &str, payload: &BTreeMap<&str, &J>) -> bool {
        let Some(allowed) = self.fields.get(kind).and_then(|phases| phases.get(phase)) else { return false };
        if payload.keys().any(|name| !allowed.contains(*name)) {
            return false;
        }
        let get = |name: &str| payload.get(name).copied();
        let every = payload.len() == allowed.len();
        let absent_or = |name: &str, test: fn(Option<&J>) -> bool| get(name).is_none() || test(get(name));
        match (kind, phase) {
            ("disclosure", _) => matches!(get("outcomes"), Some(J::Arr(outcomes))
                if outcomes.len() <= self.most_outcomes && outcomes.iter().all(|outcome| self.outcome(outcome))),
            ("token_mint" | "token_redeem", _) => {
                every && digest(get("token_id_digest")) && digest(get("bounds_fingerprint")) && cause(get("causation_id"))
            }
            ("deletion" | "recovery", _) => {
                let (Some(J::Arr(refs)), Some(J::Arr(hashes))) = (get("affected_refs"), get("content_hashes")) else {
                    return false;
                };
                every
                    && digest(get("manifest_digest"))
                    && digest(get("exact_state_digest"))
                    && !refs.is_empty()
                    && refs.len() <= self.most_outcomes
                    && refs.len() == hashes.len()
                    && hashes.iter().all(|hash| digest(Some(hash)))
                    && refs.iter().zip(hashes).all(|(reference, hash)| {
                        text(Some(reference)).is_some_and(|reference| {
                            self.reference(reference) || reference.strip_prefix("sha256:") == text(Some(hash))
                        })
                    })
                    && cause(get("causation_id"))
            }
            ("credential_block", _) => {
                count(get("count"))
                    && absent_or("redaction_count", count)
                    && ["principal", "audience", "purpose", "command"].iter().all(|name| absent_or(name, identifier))
            }
            (_, "intent") => {
                identifier(get("operation"))
                    && digest(get("prior"))
                    && digest(get("target"))
                    && absent_or("prepared", digest)
                    && (get("affected_ids").is_none() || self.identifiers(get("affected_ids")))
                    && absent_or("parent_causation_id", cause)
                    && absent_or("intent_id", identifier)
            }
            (_, "committed" | "aborted") => cause(get("causation_id")) && absent_or("outcome", identifier),
            // `fault` hands back a kind that is not named here.
            _ => false,
        }
    }

    fn identifiers(&self, value: Option<&J>) -> bool {
        matches!(value, Some(J::Arr(items))
            if items.len() <= self.most_outcomes && items.iter().all(|item| identifier(Some(item))))
    }

    /// `memory_refs.is_canonical_ref`.
    fn reference(&self, value: &str) -> bool {
        self.references.iter().any(|prefix| value.strip_prefix(prefix.as_str()).is_some_and(canonical_uuid))
    }

    /// `_canonical_memory_or_unit_ref`.
    fn unit(&self, value: &str) -> bool {
        let Some((parent, fragment)) = value.split_once('#') else { return self.reference(value) };
        let (first, last) = (fragment.bytes().next(), fragment.bytes().last());
        let ends = [first, last].iter().all(|byte| byte.is_some_and(|byte| byte.is_ascii_alphanumeric()));
        let anchor = ends && fragment.len() <= 64 && fragment.bytes().all(|byte| byte.is_ascii_alphanumeric() || byte == b'-');
        self.reference(parent) && (anchor || fragment.strip_prefix("unit-").is_some_and(|rest| is_hex(rest, 64)))
    }

    /// `_valid_outcome`.
    fn outcome(&self, value: &J) -> bool {
        let J::Obj(entries) = value else { return false };
        entries.iter().all(|(name, item)| {
            let item = Some(item);
            let one_of = |known: &[&str]| text(item).is_some_and(|text| known.contains(&text));
            self.outcome.contains(name)
                && match name.as_str() {
                    "ref" => identifier(item) || text(item).is_some_and(|text| self.unit(text)),
                    "principal" | "audience" | "purpose" | "command" | "release_grant_id" => identifier(item),
                    "size" | "redaction_count" | "count" => count(item),
                    "level" => count(item) && matches!(item, Some(J::Int(level)) if *level <= 6),
                    "decision" => one_of(&["released", "withheld", "blocked", "release_authorized"]),
                    "representation" => one_of(&["page_body", "semantic_unit_span"]),
                    "confirmation" => one_of(&["none", "requested", "confirmed", "not_required"]),
                    "scope_ids" => self.identifiers(item),
                    "scope_label_digests" => matches!(item, Some(J::Arr(digests))
                        if digests.len() <= self.most_outcomes && digests.iter().all(|one| digest(Some(one)))),
                    // Each other name of the set is a digest.
                    _ => digest(item),
                }
        })
    }
}

/// `_valid_event_id`.
fn event_id(kind: Option<&str>, phase: Option<&str>, id: Option<&str>) -> bool {
    let Some(id) = id else { return false };
    match (kind, phase) {
        (Some("critical"), Some("intent")) => is_hex(id, 64),
        (Some("critical"), Some(phase @ ("committed" | "aborted"))) => {
            id.split_once(':').is_some_and(|(intent, ended)| is_hex(intent, 64) && ended == phase)
        }
        (Some("critical"), _) => false,
        _ => is_hex(id, 32),
    }
}
