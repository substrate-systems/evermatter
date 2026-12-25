//! The procedures with approval entries, each with its page, its verdict, its latest entry and what is wrong with its
//! ledger: `procedure_approval_operation.listing`, whole.
//!
//! An entry counts only when its MAC is right. The approval key is read as `procedure_approval._read_key` reads it and
//! stays in this module: no reply, refusal or other text holds it, or anything made from it.
//!
//! The entries and the key are files, and the pages are rows of one snapshot of the store. The files must agree across
//! two reads that bracket the snapshot. A watch started before each ledger folder is read catches changes that the
//! second read could miss, such as a removed entry returning with the same bytes.
//!
//! What a registry says comes with the call (`evermatter.approvals_frame`), and the snapshot must hold the vault's own
//! vocabulary files as Python read them. Where Python raises, and where this port does not decide, the call is refused by
//! name and Python answers it.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::time::Instant;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::calendar::Day;
use crate::derive::inputs::{Headings, PARSER};
use crate::derive::interpret::recognised;
use crate::derive::page::{identity, stem};
use crate::derive::parse::{self, Grammar, Reading};
use crate::derive::pyjson::{dumps, COMPACT_SORTED};
use crate::derive::unicode::{casefold, lower, strip, Version};
use crate::derive::units::{block_label, registry_label, Form, Unit};
use crate::derive::value::V;
use crate::derive::{Derived, Refusal};
use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, canonical_uuid};
use crate::sha256::{hex, hex_digest};
use crate::store::{Window, STORE_FILE};

/// The queue of this list, which is also the kind of its reply.
const LISTING: &str = "procedure_approvals";
const SCHEMA_VERSION: i64 = 1;
const KEY_BYTES: usize = 32;
const APPROVE: &str = "approve";
const REVOKE: &str = "revoke";

/// The fields of an entry (`procedure_approval._FIELDS`) that are texts, without its MAC.
const TEXTS: [&str; 7] = ["entry_id", "ref", "version", "action", "principal", "client", "recorded_at"];

/// The `approvals` part of a request's `state`, as `approvals_frame.approvals_frame_state` builds it.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    default_limit: usize,
    max_limit: usize,
    /// The folder with one folder of entries for each ref.
    ledger: Held,
    /// The folder of the key file, and the file's name.
    key: Held,
    /// Whether the worker's own `held_fs.acquire` succeeds for the key's anchor. Python reads no key when it fails.
    key_held_fs: bool,
    key_file: String,
    /// `held_fs.PUBLISH_TEMP_PREFIX`: a file by this and 32 hex digits is a write that did not end, and no entry.
    temporary: String,
    entry_limit: usize,
    /// The start of a ref as a reply writes it, and each start that an entry may have.
    ref_prefix: String,
    ref_prefixes: Vec<String>,
    findings: Texts,
    /// None while a vocabulary of the vault is in a state that this port has no form for.
    pages: Option<Pages>,
}

/// A folder by its way from an anchor. Below the anchor, no part of the way is a link.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Held {
    anchor: String,
    folders: Vec<String>,
}

/// The kind and the text of each finding (`procedure_approval._FINDING_TEXT`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Texts {
    unavailable: (String, String),
    unreadable: (String, String),
    foreign: (String, String),
}

/// What decides whether a page may be approved (`procedure_approval.page_facts`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Pages {
    /// `semantic_index.PARSER_VERSION`.
    parser: i64,
    unicode: Version,
    compact_kind: String,
    max_categories: usize,
    managed_prefix: String,
    /// The stamp of the access file that `readonly` is from, or null without a file. The read part has one of its own.
    access: Value,
    /// The folders below the managed one that the access policy keeps from writes, and those that only grow.
    readonly: Vec<String>,
    append_only: Vec<String>,
    /// The file names and the ends of file names of pages that are broad on purpose or by rule, and their tags.
    unplaced_names: BTreeSet<String>,
    broad_ends: Vec<String>,
    broad_tags: BTreeSet<String>,
    /// The note types with the compiled role.
    compiled: BTreeSet<String>,
    /// Whether a page is live, by the token of each status that a registry holds. Any other status is live.
    statuses: BTreeMap<String, bool>,
    /// The kind that a heading opens, by both keys that Python looks a heading up by.
    written_headings: BTreeMap<String, String>,
    headings: BTreeMap<String, String>,
    /// The category that each known spelling names.
    categories: BTreeMap<String, String>,
    /// The spellings that mean something only for some projects or page types.
    scoped_headings: BTreeSet<String>,
    scoped_categories: BTreeSet<String>,
    /// The categories that make a unit a method.
    method: BTreeSet<String>,
    /// The vault's own vocabulary files that all of this was read from, each with its hash. None for one that is absent.
    vocabulary: BTreeMap<String, Option<String>>,
}

/// A list that the engine may serve once its window opens. It holds the key, so it has no `Debug`.
pub(crate) struct Admitted {
    state: read::State,
    rules: Rules,
    cap: usize,
    files: CheckedFiles,
    deadline: Instant,
}

/// The decisions before any store work. Nothing is read for a caller that is not the unrestricted owner.
pub(crate) fn admit(request: &Request, deadline: Instant) -> Result<Admitted, Reason> {
    read::owner(request)?;
    let rules: Rules = request
        .state
        .get("approvals")
        .cloned()
        .and_then(|value| serde_json::from_value(value).ok())
        .ok_or(Reason::BadFrame)?;
    let cap = limit(&request.args, &rules)?;
    let state = read::settled(request)?;
    if !rules.key_held_fs {
        return Err(Reason::HeldFs);
    }
    let read_part = request.state.get("read").and_then(|read| read.pointer("/vault/access/harmless"));
    if rules.pages.as_ref().is_some_and(|pages| Some(&pages.access) != read_part) {
        return Err(Reason::Governance); // the two parts of the frame are from two access policies
    }
    let files = CheckedFiles::read(&rules, cap, deadline)?;
    Ok(Admitted { state, rules, cap, files, deadline })
}

/// How many refs the caller asks for. Python refuses a limit that is no whole number in its range, with its own words.
fn limit(args: &Value, rules: &Rules) -> Result<usize, Reason> {
    let args = args.as_object().ok_or(Reason::ArgsUnported)?;
    let plain = args.iter().all(|(name, value)| match name.as_str() {
        "mode" => value == LISTING,
        "limit" => true,
        _ => value.is_null(),
    });
    if !plain || !args.contains_key("mode") {
        return Err(Reason::ArgsUnported);
    }
    match args.get("limit") {
        None | Some(Value::Null) => Ok(rules.default_limit),
        Some(limit) => limit
            .as_u64()
            .and_then(|limit| usize::try_from(limit).ok())
            .filter(|limit| (1..=rules.max_limit).contains(limit))
            .ok_or(Reason::ArgsUnported),
    }
}

/// Serve the list inside its window.
pub(crate) fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { state, rules, cap, files: checked, deadline } = admitted;
    let files = &checked.files;
    let control = window.control();
    let shown = files.shown(*cap);
    let held = read::held(window, state, shown)?;
    if held.iter().any(|held| held.page.is_some()) {
        let pages = rules.pages.as_ref().ok_or(Reason::RegistrySkew)?;
        pages.check(window)?;
    }
    let mut list = List::default();
    for ((id, folder), held) in shown.iter().zip(&files.folders).zip(&held) {
        control.stop_reason().map_or(Ok(()), Err)?;
        let reference = format!("{}{id}", rules.ref_prefix);
        let ledger = Ledger::of(id, folder, &files.key, rules)?;
        let page = match (&held.page, &rules.pages) {
            (Some(page), Some(pages)) => Some(Judged {
                path: &page.path,
                version: hex_digest(&page.body),
                eligible: pages.eligible(&page.path, &page.body, id)? && held.holders == 1,
                revision: page.revision,
            }),
            _ => None,
        };
        list.add(&reference, page, ledger, &rules.findings);
    }
    checked.confirm(rules, *cap, *deadline)?;
    control.stop_reason().map_or(Ok(()), Err)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply: list.reply(files.refs.len()),
        records: list.records,
        intents: Vec::new(),
        revision: window.commit_seq,
        timings: Timings::default(),
    })
}

// --- the reply -----------------------------------------------------------------------------------

/// A page that holds a ref, as far as a verdict needs it.
struct Judged<'a> {
    path: &'a str,
    version: String,
    eligible: bool,
    revision: i64,
}

#[derive(Default)]
struct List {
    rows: Vec<J>,
    findings: Vec<J>,
    approved: usize,
    stale: usize,
    unapproved: usize,
    records: Vec<Record>,
}

impl List {
    fn add(&mut self, reference: &str, page: Option<Judged>, ledger: Ledger, texts: &Texts) {
        let (verdict, entry) = verdict(page.as_ref(), &ledger);
        let count = match verdict {
            Verdict::Approved => &mut self.approved,
            Verdict::Stale => &mut self.stale,
            Verdict::Unapproved => &mut self.unapproved,
        };
        *count += 1;
        let text = |value: Option<&str>| value.map_or(J::Null, J::str);
        let mut row = vec![
            ("ref".to_owned(), J::str(reference)),
            ("path".to_owned(), text(page.as_ref().map(|page| page.path))),
            ("verdict".to_owned(), J::str(verdict.name())),
            ("page_version".to_owned(), text(page.as_ref().map(|page| page.version.as_str()))),
        ];
        if let Some(entry) = entry {
            let shown = [
                ("action", &entry.action),
                ("version", &entry.version),
                ("recorded_at", &entry.recorded_at),
                ("principal", &entry.principal),
                ("client", &entry.client),
            ];
            let shown = J::obj(shown.map(|(name, value)| (name, J::str(value))));
            row.push(("latest_entry".to_owned(), shown));
        }
        self.rows.push(J::Obj(row));
        for ((kind, message), entries) in ledger.findings(texts) {
            self.findings.push(J::obj([
                ("ref", J::str(reference)),
                ("kind", J::str(kind)),
                ("message", J::str(message)),
                ("entries", J::Arr(entries.iter().map(J::str).collect())),
            ]));
        }
        self.records.extend(page.map(|page| Record {
            path: page.path.to_owned(),
            unit: reference.to_owned(),
            revision: page.revision,
            fragment: String::new(),
            whole: false,
        }));
    }

    fn reply(&mut self, total: usize) -> J {
        let returned = self.rows.len();
        let mut outcome = "No procedure has approval entries.".to_owned();
        if total > 0 {
            let showing = if returned < total { format!(", showing {returned}") } else { String::new() };
            outcome = format!(
                "{} with approval entries{showing}: {} approved, {} stale, {} unapproved.",
                counted(total, "procedure", "procedures"), self.approved, self.stale, self.unapproved,
            );
            if !self.findings.is_empty() {
                let needing = counted(self.findings.len(), "finding needs", "findings need");
                outcome.push_str(&format!(" {needing} your attention."));
            }
        }
        J::obj([
            ("kind", J::str(LISTING)),
            ("outcome", J::Str(outcome)),
            ("returned", J::Int(returned as i64)),
            ("total", J::Int(total as i64)),
            ("truncated", J::Bool(returned < total)),
            ("approvals", J::Arr(std::mem::take(&mut self.rows))),
            ("findings", J::Arr(std::mem::take(&mut self.findings))),
        ])
    }
}

fn counted(number: usize, one: &str, many: &str) -> String {
    format!("{number} {}", if number == 1 { one } else { many })
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Verdict {
    Approved,
    Stale,
    Unapproved,
}

impl Verdict {
    fn name(self) -> &'static str {
        match self {
            Verdict::Approved => "approved",
            Verdict::Stale => "stale",
            Verdict::Unapproved => "unapproved",
        }
    }
}

/// `procedure_approval.verdict` for the owner: the verdict, and the entry that the row shows with it.
fn verdict<'l>(page: Option<&Judged>, ledger: &'l Ledger) -> (Verdict, Option<&'l Entry>) {
    let Some(page) = page.filter(|page| page.eligible) else { return (Verdict::Unapproved, None) };
    // A file that does not read could hide a revoke.
    if ledger.unavailable || !ledger.unreadable.is_empty() {
        return (Verdict::Unapproved, None);
    }
    match ledger.verified.last() {
        Some(entry) if entry.action == APPROVE && entry.version == page.version => (Verdict::Approved, Some(entry)),
        Some(entry) if entry.action == APPROVE => (Verdict::Stale, Some(entry)),
        latest => (Verdict::Unapproved, latest),
    }
}

// --- the entries of one ref ------------------------------------------------------------------------

struct Entry {
    id: String,
    version: String,
    action: String,
    principal: String,
    client: String,
    recorded_at: String,
}

/// `procedure_approval.RefLedger`.
#[derive(Default)]
struct Ledger {
    verified: Vec<Entry>,
    foreign: Vec<String>,
    unreadable: Vec<String>,
    unavailable: bool,
}

impl Ledger {
    /// The entries of the ref with this id (`ledgers`, `_classify`).
    fn of(id: &str, folder: &Folder, key: &Key, rules: &Rules) -> Result<Ledger, Reason> {
        let unavailable = Ledger { unavailable: true, ..Ledger::default() };
        let items = match folder {
            Folder::Unavailable => return Ok(unavailable),
            Folder::Items(items) if !items.is_empty() && *key == Key::Failed => return Ok(unavailable),
            Folder::Items(items) => items,
        };
        let mut ledger = Ledger::default();
        for (name, data) in items {
            let parsed = data.as_deref().map(|data| parse_entry(data, rules)).transpose()?.flatten();
            // The path of an entry names its ref and itself, and a text that says otherwise is not read.
            match parsed.filter(|(entry, reference, _)| reference == id && entry.id == *name) {
                None => ledger.unreadable.push(name.clone()),
                Some((entry, _, signed)) if key.verifies(&signed) => ledger.verified.push(entry),
                Some(_) => ledger.foreign.push(name.clone()),
            }
        }
        ledger.verified.sort_by(|a, b| (&a.recorded_at, &a.id).cmp(&(&b.recorded_at, &b.id)));
        Ok(ledger)
    }

    /// `RefLedger.findings`, in its order.
    fn findings<'a>(&'a self, texts: &'a Texts) -> impl Iterator<Item = (&'a (String, String), &'a [String])> {
        [
            (self.unavailable, &texts.unavailable, &[][..]),
            (!self.unreadable.is_empty(), &texts.unreadable, &self.unreadable[..]),
            (!self.foreign.is_empty(), &texts.foreign, &self.foreign[..]),
        ]
        .into_iter()
        .filter_map(|(holds, text, entries)| holds.then_some((text, entries)))
    }
}

/// What a MAC covers, and the MAC that the file states.
struct Signed {
    canonical: String,
    mac: String,
}

/// `_parse_entry`: the entry, the id of its ref and what is signed. None for a file that Python does not read as one.
fn parse_entry(data: &[u8], rules: &Rules) -> Result<Option<(Entry, String, Signed)>, Reason> {
    let Ok(text) = std::str::from_utf8(data) else { return Ok(None) };
    let mut document = match serde_json::from_str(text) {
        Ok(Value::Object(document)) => document,
        Ok(_) => return Ok(None),
        // Python reads some texts that are no JSON, and could find an entry in one.
        Err(error) if is_beyond_json(text, &error) => return Err(Reason::Approval),
        Err(_) => return Ok(None),
    };
    // A float is no version, though Python calls 1.0 equal to 1.
    if document.len() != TEXTS.len() + 2 || document.get("schema_version").and_then(Value::as_i64) != Some(SCHEMA_VERSION) {
        return Ok(None);
    }
    let mut take = |name: &str| match document.remove(name) {
        Some(Value::String(text)) => Some(text),
        _ => None,
    };
    let texts: Option<Vec<String>> = TEXTS.into_iter().map(&mut take).collect();
    let (Some(texts), Some(mac)) = (texts, take("mac")) else { return Ok(None) };
    let fields = TEXTS.into_iter().zip(&texts).map(|(name, text)| (name, J::str(text)));
    let canonical = dumps(&J::obj(fields.chain([("schema_version", J::Int(SCHEMA_VERSION))])), COMPACT_SORTED);
    let [id, reference, version, action, principal, client, recorded_at]: [String; 7] =
        texts.try_into().expect("one text for each name");
    let mut prefixes = rules.ref_prefixes.iter();
    let Some(reference) = prefixes.find_map(|prefix| reference.strip_prefix(prefix.as_str())).filter(|id| canonical_uuid(id))
    else {
        return Ok(None);
    };
    let known = is_hex(&id, 32)
        && is_hex(&version, 64)
        && is_hex(&mac, 64)
        && (action == APPROVE || action == REVOKE)
        && is_moment(&recorded_at)?;
    let reference = reference.to_owned();
    let entry = Entry { id, version, action, principal, client, recorded_at };
    Ok(known.then_some((entry, reference, Signed { canonical, mac })))
}

/// Whether `json.loads` may read a text that failed here: it takes `NaN` and `Infinity`, half of a surrogate pair and a
/// number of any size, and it raises in its own way where values nest too deep.
fn is_beyond_json(text: &str, error: &serde_json::Error) -> bool {
    let lower = text.to_ascii_lowercase();
    let half = lower.match_indices("\\ud").any(|(at, _)| matches!(lower.as_bytes().get(at + 3), Some(b'8'..=b'9' | b'a'..=b'f')));
    half || text.contains("NaN")
        || text.contains("Infinity")
        || error.to_string().starts_with("number out of range")
        || text.bytes().filter(|byte| matches!(byte, b'[' | b'{')).count() > 100
}

fn is_hex(text: &str, length: usize) -> bool {
    text.len() == length && text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

/// `_parse_timestamp`: exactly the form that an entry is written with, `2026-01-02T03:04:05.000006Z`.
fn is_moment(text: &str) -> Result<bool, Reason> {
    let bytes = text.as_bytes();
    let shape = b"0000-00-00T00:00:00.000000Z";
    let fits = |(byte, shape): (&u8, &u8)| if *shape == b'0' { byte.is_ascii_digit() } else { byte == shape };
    if bytes.len() != shape.len() || !bytes.iter().zip(shape).all(fits) {
        return Ok(false);
    }
    let number = |from: usize, to: usize| text[from..to].parse::<i64>().unwrap_or(-1);
    let (year, month, day) = (number(0, 4), number(5, 7), number(8, 10));
    let is_time = Day::new(year, month, day).is_some() && number(11, 13) < 24 && number(14, 16) < 60 && number(17, 19) < 60;
    // `strftime` pads such a year on some systems and not on others.
    if is_time && year < 1000 {
        return Err(Reason::Approval);
    }
    Ok(is_time)
}

// --- the key -----------------------------------------------------------------------------------------

/// The approval key. It has no `Debug`, so that no text can come to show it.
#[derive(PartialEq, Eq)]
enum Key {
    /// No ref that is shown has an entry, so Python does not look for the key either.
    Unread,
    Missing,
    /// `_read_key` raises.
    Failed,
    Held([u8; KEY_BYTES]),
}

impl Key {
    /// Whether the MAC is the one that this key makes, in the same time wherever they differ.
    fn verifies(&self, signed: &Signed) -> bool {
        let Key::Held(key) = self else { return false };
        is_same(hex(&hmac(key, signed.canonical.as_bytes())).as_bytes(), signed.mac.as_bytes())
    }
}

/// HMAC with SHA-256 (RFC 2104). The key is shorter than a block, so it is never hashed first.
fn hmac(key: &[u8; KEY_BYTES], message: &[u8]) -> [u8; 32] {
    let pad = |with: u8| {
        let mut block = [with; 64];
        block.iter_mut().zip(key).for_each(|(byte, key)| *byte ^= key);
        block
    };
    let inner = Sha256::new().chain_update(pad(0x36)).chain_update(message).finalize();
    Sha256::new().chain_update(pad(0x5c)).chain_update(inner).finalize().into()
}

/// `hmac.compare_digest`: it looks at every byte, whatever the first ones say.
fn is_same(a: &[u8], b: &[u8]) -> bool {
    let differing = a.iter().zip(b).fold(0, |differing, (a, b)| std::hint::black_box(differing | (a ^ b)));
    a.len() == b.len() && differing == 0
}

// --- the files --------------------------------------------------------------------------------------

/// The entries of one ref, or that its folder does not read.
#[derive(PartialEq, Eq)]
enum Folder {
    Unavailable,
    /// Each name with its bytes. None for one that is no plain file, is too long or does not open.
    Items(Vec<(String, Option<Vec<u8>>)>),
}

/// Everything outside the store that the list reads, from one pass.
#[derive(PartialEq, Eq)]
struct Files {
    /// The id of every ref with a folder, in order.
    refs: Vec<String>,
    /// The folders of the refs that are shown.
    folders: Vec<Folder>,
    key: Key,
}

struct CheckedFiles {
    files: Files,
    watch: held::Watch,
}

impl CheckedFiles {
    fn read(rules: &Rules, cap: usize, deadline: Instant) -> Result<Self, Reason> {
        let watch = held::Watch::open().map_err(|_| Reason::Approval)?;
        let files = Files::read(rules, cap, deadline, Some(&watch))?;
        Ok(Self { files, watch })
    }

    fn confirm(&self, rules: &Rules, cap: usize, deadline: Instant) -> Result<(), Reason> {
        if Files::read(rules, cap, deadline, None)? != self.files || !self.watch.quiet() {
            return Err(Reason::Approval);
        }
        Ok(())
    }
}

impl Files {
    fn shown(&self, cap: usize) -> &[String] {
        &self.refs[..self.refs.len().min(cap)]
    }

    fn read(rules: &Rules, cap: usize, deadline: Instant, watch: Option<&held::Watch>) -> Result<Files, Reason> {
        // Python answers a vault or a ledger that does not read with an error of its own.
        let vault = held::Folder::anchor(&rules.ledger.anchor).map_err(|_| Reason::Approval)?;
        let ledger = match vault.below(&rules.ledger.folders) {
            Ok(ledger) => ledger,
            Err(held::Failure::Missing) => return Ok(Files { refs: Vec::new(), folders: Vec::new(), key: Key::Unread }),
            Err(_) => return Err(Reason::Approval),
        };
        // The folders above it are not watched: others write there, and that says nothing about the ledger.
        watch.map_or(Ok(()), |watch| watch.folder(&ledger)).map_err(|_| Reason::Approval)?;
        let children = ledger.children().map_err(|_| Reason::Approval)?;
        let folders = children.into_iter().filter(|child| child.kind == held::Kind::Folder);
        let mut refs: Vec<String> =
            folders.filter_map(|child| child.name.into_string().ok()).filter(|name| canonical_uuid(name)).collect();
        refs.sort_unstable();
        let mut files = Files { refs, folders: Vec::new(), key: Key::Unread };
        for id in files.shown(cap).to_vec() {
            if Instant::now() >= deadline {
                return Err(Reason::Deadline);
            }
            files.folders.push(entries(&ledger, &id, rules, watch)?);
        }
        if files.folders.iter().any(|folder| matches!(folder, Folder::Items(items) if !items.is_empty())) {
            files.key = key(rules);
        }
        Ok(files)
    }
}

/// `_list_entries`. A name that goes away while its folder is read is a change, and the call is refused.
fn entries(ledger: &held::Folder, id: &str, rules: &Rules, watch: Option<&held::Watch>) -> Result<Folder, Reason> {
    let folder = match ledger.subfolder(id) {
        Ok(folder) => folder,
        Err(held::Failure::Missing) => return Err(Reason::Approval),
        Err(_) => return Ok(Folder::Unavailable),
    };
    if let Some(watch) = watch {
        watch.folder(&folder).map_err(|_| Reason::Approval)?;
    }
    let children = match folder.children() {
        Ok(children) => children,
        Err(held::Failure::Missing) => return Err(Reason::Approval),
        Err(_) => return Ok(Folder::Unavailable),
    };
    let mut items = Vec::new();
    for child in children.into_iter().filter(|child| child.kind != held::Kind::Folder) {
        // Python shows such a name with signs that no text of a reply can hold.
        let name = child.name.into_string().map_err(|_| Reason::Approval)?;
        if name.strip_prefix(rules.temporary.as_str()).is_some_and(|rest| is_hex(rest, 32)) {
            continue;
        }
        let is_plain = child.kind == held::Kind::File && child.links == 1 && !name.contains('\\');
        let data = if is_plain { folder.file(&name, rules.entry_limit).ok().map(|file| file.data) } else { None };
        items.push((name, data));
    }
    items.sort_unstable();
    Ok(Folder::Items(items))
}

/// `_read_key`: a file of exactly 32 bytes with one name, on a way without links. Python looks at neither its owner nor
/// its mode, so a key that others may read counts, and one that this process may not read has failed.
fn key(rules: &Rules) -> Key {
    let read = held::Folder::anchor(&rules.key.anchor)
        .and_then(|anchor| anchor.below(&rules.key.folders))
        .and_then(|folder| folder.file(&rules.key_file, KEY_BYTES));
    match read {
        Ok(file) if file.links == 1 => file.data.try_into().map_or(Key::Failed, Key::Held),
        Err(held::Failure::Missing) => Key::Missing,
        Ok(_) | Err(_) => Key::Failed,
    }
}

/// Files and folders by a way that no link can bend (`evermatter._held_fs_posix`).
mod held {
    use std::ffi::{CStr, CString, OsString};
    use std::fs::File;
    use std::io::{self, Read};
    use std::os::fd::{AsRawFd, FromRawFd, IntoRawFd, OwnedFd};
    use std::os::unix::ffi::OsStringExt;
    use std::os::unix::fs::MetadataExt;

    /// `_error`, as far as a reader of the ledger tells the codes apart.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub enum Failure {
        Missing,
        Refused,
    }

    impl From<io::Error> for Failure {
        fn from(error: io::Error) -> Failure {
            if error.raw_os_error() == Some(libc::ENOENT) { Failure::Missing } else { Failure::Refused }
        }
    }

    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub enum Kind {
        File,
        Folder,
        Other,
    }

    pub struct Child {
        pub name: OsString,
        pub kind: Kind,
        pub links: u64,
    }

    pub struct Bytes {
        pub data: Vec<u8>,
        pub links: u64,
    }

    pub struct Folder(OwnedFd);

    #[cfg(target_os = "linux")]
    pub struct Watch(OwnedFd);

    #[cfg(not(target_os = "linux"))]
    pub enum Watch {}

    #[cfg(target_os = "linux")]
    impl Watch {
        pub fn open() -> io::Result<Self> {
            // SAFETY: this creates a new descriptor with no pointers passed in.
            owned(unsafe { libc::inotify_init1(libc::IN_NONBLOCK | libc::IN_CLOEXEC) }).map(Self)
        }

        pub fn folder(&self, folder: &Folder) -> io::Result<()> {
            // An overlay can miss changes made through its backing filesystem.
            if !crate::listing::is_told(&folder.0) {
                return Err(io::ErrorKind::Unsupported.into());
            }
            let path = crate::held::path_of(&folder.0);
            let path = c_text(&path)?;
            let changes = libc::IN_CREATE | libc::IN_DELETE | libc::IN_MOVED_FROM | libc::IN_MOVED_TO
                | libc::IN_MOVE_SELF | libc::IN_DELETE_SELF | libc::IN_ATTRIB | libc::IN_MODIFY;
            // SAFETY: both descriptors and the terminated path live through the call.
            if unsafe { libc::inotify_add_watch(self.0.as_raw_fd(), path.as_ptr(), changes | libc::IN_ONLYDIR) } < 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        }

        pub fn quiet(&self) -> bool {
            // A full-size event fits. Any event, including overflow or a dropped watch, invalidates the read.
            let mut event = [0_u8; 4096];
            // SAFETY: the buffer lives through the call and its length bounds the write.
            let n = unsafe { libc::read(self.0.as_raw_fd(), event.as_mut_ptr().cast(), event.len()) };
            n < 0 && io::Error::last_os_error().kind() == io::ErrorKind::WouldBlock
        }
    }

    #[cfg(not(target_os = "linux"))]
    impl Watch {
        pub fn open() -> io::Result<Self> {
            Err(io::ErrorKind::Unsupported.into())
        }

        pub fn folder(&self, _: &Folder) -> io::Result<()> {
            match *self {}
        }

        pub fn quiet(&self) -> bool {
            match *self {}
        }
    }

    const FOLDER: libc::c_int = libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC | libc::O_NOFOLLOW;
    const FILE: libc::c_int = libc::O_RDONLY | libc::O_CLOEXEC | libc::O_NOFOLLOW | libc::O_NONBLOCK;

    fn owned(descriptor: libc::c_int) -> io::Result<OwnedFd> {
        if descriptor < 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: the call that gave the descriptor made it, and nothing else holds it.
        Ok(unsafe { OwnedFd::from_raw_fd(descriptor) })
    }

    fn c_text(text: &str) -> io::Result<CString> {
        CString::new(text).map_err(|_| io::Error::from_raw_os_error(libc::ELOOP))
    }

    /// One name below a folder: no link, no other file system and no way out.
    #[cfg(target_os = "linux")]
    fn open_below(folder: &OwnedFd, name: &CStr, flags: libc::c_int) -> io::Result<OwnedFd> {
        // SAFETY: an `open_how` of zeros is a valid one, and later kernels may add fields to it.
        let mut how: libc::open_how = unsafe { std::mem::zeroed() };
        how.flags = flags as u64;
        how.resolve = libc::RESOLVE_BENEATH | libc::RESOLVE_NO_SYMLINKS | libc::RESOLVE_NO_MAGICLINKS | libc::RESOLVE_NO_XDEV;
        // SAFETY: the name ends with a zero, and `how` lives through the call with its own size.
        let descriptor = unsafe {
            libc::syscall(libc::SYS_openat2, folder.as_raw_fd(), name.as_ptr(), &how, std::mem::size_of::<libc::open_how>())
        };
        owned(descriptor as libc::c_int)
    }

    #[cfg(not(target_os = "linux"))]
    fn open_below(folder: &OwnedFd, name: &CStr, flags: libc::c_int) -> io::Result<OwnedFd> {
        // SAFETY: the name ends with a zero, and the folder is open.
        let opened = owned(unsafe { libc::openat(folder.as_raw_fd(), name.as_ptr(), flags) })?;
        if stat(&opened)?.dev != stat(folder)?.dev {
            return Err(io::Error::from_raw_os_error(libc::EXDEV));
        }
        Ok(opened)
    }

    /// `StableIdentity`.
    #[derive(PartialEq, Eq)]
    struct Identity {
        dev: u64,
        ino: u64,
        kind: Kind,
        links: u64,
    }

    // The fields have other widths on other systems.
    #[allow(clippy::unnecessary_cast)]
    fn identity(found: &libc::stat) -> Identity {
        let kind = match found.st_mode & libc::S_IFMT {
            libc::S_IFREG => Kind::File,
            libc::S_IFDIR => Kind::Folder,
            _ => Kind::Other,
        };
        Identity { dev: found.st_dev as u64, ino: found.st_ino as u64, kind, links: found.st_nlink as u64 }
    }

    fn stat(open: &OwnedFd) -> io::Result<Identity> {
        // SAFETY: a `stat` of zeros is a valid one, and the call writes only to it.
        let mut found: libc::stat = unsafe { std::mem::zeroed() };
        // SAFETY: the descriptor is open, and `found` lives through the call.
        if unsafe { libc::fstat(open.as_raw_fd(), &mut found) } != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(identity(&found))
    }

    fn stat_below(folder: &OwnedFd, name: &CStr) -> io::Result<Identity> {
        // SAFETY: a `stat` of zeros is a valid one, and the call writes only to it.
        let mut found: libc::stat = unsafe { std::mem::zeroed() };
        // SAFETY: the name ends with a zero, and `found` lives through the call.
        let status = unsafe { libc::fstatat(folder.as_raw_fd(), name.as_ptr(), &mut found, libc::AT_SYMLINK_NOFOLLOW) };
        if status != 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(identity(&found))
    }

    fn clear_errno() {
        // SAFETY: each call gives the place of this thread's own error number.
        #[cfg(target_os = "linux")]
        unsafe {
            *libc::__errno_location() = 0;
        }
        #[cfg(not(target_os = "linux"))]
        unsafe {
            *libc::__error() = 0;
        }
    }

    /// The names in a folder but `.` and `..`, from an open of its own.
    fn names(folder: &OwnedFd) -> io::Result<Vec<CString>> {
        // SAFETY: the name is a constant that ends with a zero.
        let listed = owned(unsafe { libc::openat(folder.as_raw_fd(), c".".as_ptr(), FOLDER) })?;
        // SAFETY: `fdopendir` takes the descriptor over when it succeeds, and it is given back below when it does not.
        let listed = listed.into_raw_fd();
        let stream = unsafe { libc::fdopendir(listed) };
        if stream.is_null() {
            let error = io::Error::last_os_error();
            drop(owned(listed));
            return Err(error);
        }
        let mut found = Vec::new();
        let ended = loop {
            clear_errno();
            // SAFETY: the stream is open until `closedir` below.
            let entry = unsafe { libc::readdir(stream) };
            if entry.is_null() {
                let error = io::Error::last_os_error();
                break if error.raw_os_error() == Some(0) { Ok(()) } else { Err(error) };
            }
            // SAFETY: the entry holds a name that ends with a zero, and stays until the next `readdir`.
            let name = unsafe { CStr::from_ptr((*entry).d_name.as_ptr()) };
            if name != c"." && name != c".." {
                found.push(name.to_owned());
            }
        };
        // SAFETY: the stream is open, and nothing uses it after this.
        unsafe { libc::closedir(stream) };
        ended.map(|()| found)
    }

    impl Folder {
        /// The folder that a way starts from. It is no link itself; what is above it is the host's.
        pub fn anchor(path: &str) -> Result<Folder, Failure> {
            let path = c_text(path)?;
            // SAFETY: the path ends with a zero.
            Ok(Folder(owned(unsafe { libc::open(path.as_ptr(), FOLDER) })?))
        }

        pub fn subfolder(&self, name: &str) -> Result<Folder, Failure> {
            Ok(Folder(open_below(&self.0, &c_text(name)?, FOLDER)?))
        }

        pub fn below(&self, folders: &[String]) -> Result<Folder, Failure> {
            let mut at = Folder(self.0.try_clone()?);
            for name in folders {
                at = at.subfolder(name)?;
            }
            Ok(at)
        }

        /// `HeldFilesystem.children`, with the things that it leaves out as `Kind::Other`.
        pub fn children(&self) -> Result<Vec<Child>, Failure> {
            #[cfg(target_os = "linux")]
            const LOOK: libc::c_int = libc::O_PATH | libc::O_NOFOLLOW | libc::O_CLOEXEC;
            #[cfg(not(target_os = "linux"))]
            const LOOK: libc::c_int = libc::O_NOFOLLOW | libc::O_CLOEXEC;
            let mut children = Vec::new();
            for name in names(&self.0)? {
                let found = stat_below(&self.0, &name)?;
                // Python takes such a child only if it opens as what it was.
                if found.kind != Kind::Other && stat(&open_below(&self.0, &name, LOOK)?)? != found {
                    return Err(Failure::Missing);
                }
                children.push(Child { name: OsString::from_vec(name.into_bytes()), kind: found.kind, links: found.links });
            }
            Ok(children)
        }

        /// A plain file of at most `most` bytes.
        pub fn file(&self, name: &str, most: usize) -> Result<Bytes, Failure> {
            let mut file = File::from(open_below(&self.0, &c_text(name)?, FILE)?);
            let found = file.metadata()?;
            if !found.is_file() || found.len() > most as u64 {
                return Err(Failure::Refused);
            }
            let mut data = Vec::new();
            (&mut file).take(most as u64 + 1).read_to_end(&mut data)?;
            if data.len() > most { Err(Failure::Refused) } else { Ok(Bytes { data, links: found.nlink() }) }
        }
    }
}

// --- the pages --------------------------------------------------------------------------------------

/// A form that the derivation does not read stands for no answer: Python judges the page.
fn read_whole<T>(read: Derived<T>) -> Result<T, Reason> {
    read.map_err(|Refusal(_)| Reason::PageUnported)
}

/// `str(value)` of a field that must be a word of some registry. None for a list or a mapping, whose text is no word.
fn word(value: Option<&V>) -> Result<Option<String>, Reason> {
    match value {
        None | Some(V::Seq(_) | V::Map(_)) => Ok(None),
        Some(value) => read_whole(value.text()).map(Some),
    }
}

impl Pages {
    /// The engine reads units by the same rules, and the snapshot holds the vocabulary that Python stated.
    fn check(&self, window: &mut Window) -> Result<(), Reason> {
        if self.parser != PARSER {
            return Err(Reason::RegistrySkew);
        }
        let control = window.control();
        let store = window.read(Path::new(STORE_FILE))?;
        for (path, stated) in &self.vocabulary {
            let held: Option<String> = store
                .query_row("SELECT sha256 FROM store_pages WHERE path = ?", [path], |row| row.get(0))
                .optional()
                .map_err(|_| control.stop_reason().unwrap_or(Reason::StoreError))?;
            if held != *stated {
                return Err(Reason::RegistrySkew);
            }
        }
        Ok(())
    }

    /// `procedure_approval.page_facts` for the page that holds `id`, but for how many pages hold it.
    fn eligible(&self, path: &str, body: &[u8], id: &str) -> Result<bool, Reason> {
        let text = std::str::from_utf8(body).map_err(|_| Reason::PageUnported)?;
        let read_by_model = BTreeSet::new(); // it decides only the prose, which no part of this looks at
        let grammar = Grammar {
            attributes: true,
            compact_kind: &self.compact_kind,
            max_categories: self.max_categories,
            read_by_model: &read_by_model,
            unicode: self.unicode,
        };
        let reading = read_whole(parse::read(text.to_owned(), grammar))?;
        let fields = &reading.fields;
        let is_named = |name| fields.get(name).is_some_and(|value| *value != V::Null);
        // A page that names an instance of the vocabularies is judged by that one.
        if !reading.is_valid || is_named("registry_scope") || read_whole(identity(fields))?.id.as_deref() != Some(id) {
            return Err(Reason::PageUnported);
        }
        let units = reading.semantics.as_ref().ok_or(Reason::PageUnported)?;
        let note_type = word(fields.get("type"))?.unwrap_or_default();
        let is_compiled = self.compiled.contains(&casefold(strip(&note_type)));
        if !is_compiled || !self.is_placed(path, &reading)? || !self.is_live(fields.get("status")) {
            return Ok(false);
        }
        self.has_method(&units.units)
    }

    /// `activation.structurally_placed`, for a page of the store.
    fn is_placed(&self, path: &str, reading: &Reading) -> Result<bool, Reason> {
        let below = path.strip_prefix(&self.managed_prefix).ok_or(Reason::PageUnported)?;
        let name = below.rsplit('/').next().unwrap_or(below);
        // `access.tier_in`.
        let is_under = |folder: &String| {
            let folder = folder.replace('\\', "/");
            let folder = folder.trim_matches('/');
            !folder.is_empty() && below.strip_prefix(folder).is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
        };
        let head = casefold(below.split('/').next().unwrap_or(below));
        let is_kept = self.readonly.iter().any(is_under) || self.append_only.iter().any(|area| casefold(area) == head);
        let stem = lower(stem(name));
        if self.unplaced_names.contains(&casefold(name)) || is_kept || self.broad_ends.iter().any(|end| stem.ends_with(end)) {
            return Ok(false);
        }
        if let Some(V::Seq(tags)) = reading.fields.get("tags") {
            for tag in tags {
                let Some(tag) = word(Some(tag))? else { continue };
                let tag = casefold(strip(&lower(&tag)));
                if self.broad_tags.contains(tag.trim_start_matches('#')) {
                    return Ok(false);
                }
            }
        }
        Ok(true)
    }

    /// `lifecycle_statuses.Basis.classify(...).live`. A status that is absent, blank or no text is live.
    fn is_live(&self, status: Option<&V>) -> bool {
        let Some(V::Str(status)) = status else { return true };
        self.statuses.get(&token(status)).copied().unwrap_or(true)
    }

    /// Whether a unit has a category of a method (`SemanticUnit.resolved_categories`).
    fn has_method(&self, found: &crate::derive::units::Units) -> Result<bool, Reason> {
        // A kind of some projects or page types opens a unit, or none, by rules that stay with Python.
        let is_scoped = |title: &str| {
            !self.written_headings.contains_key(&block_label(title)) && self.scoped_headings.contains(&registry_label(title))
        };
        if found.headings.iter().any(|heading| is_scoped(&heading.title)) {
            return Err(Reason::PageUnported);
        }
        let headings = Headings {
            written: self.written_headings.keys().cloned().collect(),
            resolved: self.headings.keys().cloned().collect(),
        };
        let mut holds = false;
        for unit in recognised(found, &headings) {
            holds |= self.is_method(unit)?;
        }
        Ok(holds)
    }

    fn is_method(&self, unit: &Unit) -> Result<bool, Reason> {
        let mut holds = false;
        for (at, (written, _)) in unit.categories.iter().enumerate() {
            let label = registry_label(written);
            if self.scoped_categories.contains(&label) {
                return Err(Reason::PageUnported);
            }
            // A rich unit without a category row takes its title for one, and its kind where the title names none.
            let by_kind = at == 0 && unit.form == Form::Rich && unit.metadata.get("category").is_none();
            let kind = by_kind.then(|| self.kind(unit)).flatten();
            let category = self.categories.get(&label).or(kind).unwrap_or(&label);
            holds |= self.method.contains(category);
        }
        Ok(holds)
    }

    /// `semantic_blocks._resolve_block_type`.
    fn kind(&self, unit: &Unit) -> Option<&String> {
        let title = unit.title.as_deref()?;
        self.written_headings.get(&block_label(title)).or_else(|| self.headings.get(&registry_label(title)))
    }
}

/// `vocabulary.registry.token`: the ASCII letters and digits of a word, and one `-` for what stands between them.
fn token(written: &str) -> String {
    let written = casefold(strip(written));
    let words = written.split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit()));
    words.filter(|word| !word.is_empty()).collect::<Vec<_>>().join("-")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(target_os = "linux")]
    #[test]
    fn an_entry_that_leaves_and_returns_between_passes_invalidates_the_list() {
        use std::fs;

        let root = std::env::temp_dir().join(format!("approval-pass-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let folder = root.join("ledger/00000000-0000-4000-8000-000000000001");
        fs::create_dir_all(&folder).unwrap();
        let entry = folder.join("entry");
        let aside = root.join("aside/entry");
        fs::create_dir(aside.parent().unwrap()).unwrap();
        fs::write(&entry, b"{}").unwrap();
        let rules: Rules = serde_json::from_value(serde_json::json!({
            "default_limit": 1, "max_limit": 1,
            "ledger": {"anchor": root, "folders": ["ledger"]},
            "key": {"anchor": root, "folders": []}, "key_file": "key", "key_held_fs": true,
            "temporary": "tmp-", "entry_limit": 64, "ref_prefix": "", "ref_prefixes": [],
            "findings": {"unavailable": ["", ""], "unreadable": ["", ""], "foreign": ["", ""]},
            "pages": null
        }))
        .unwrap();
        let deadline = Instant::now() + std::time::Duration::from_secs(30);
        let files = CheckedFiles::read(&rules, 1, deadline).unwrap();
        assert_eq!(files.files.refs.len(), 1);
        fs::write(root.join("beside the ledger"), b"{}").unwrap();
        assert_eq!(files.confirm(&rules, 1, deadline), Ok(()), "a write above the ledger changes no entry");
        fs::rename(&entry, &aside).unwrap();
        fs::rename(&aside, &entry).unwrap();
        let result = files.confirm(&rules, 1, deadline);
        fs::remove_dir_all(root).unwrap();
        assert_eq!(result, Err(Reason::Approval));
    }

    /// RFC 4231, cases 1, 2 and 3. A key is filled with zeros up to a block, so a short one is these 32 bytes.
    #[test]
    fn the_mac_is_the_one_of_the_standard() {
        let filled = |key: &[u8]| {
            let mut whole = [0; KEY_BYTES];
            whole[..key.len()].copy_from_slice(key);
            whole
        };
        let cases: [(&[u8], &[u8], &str); 3] = [
            (&[0x0b; 20], b"Hi There", "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"),
            (b"Jefe", b"what do ya want for nothing?", "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"),
            (&[0xaa; 20], &[0xdd; 50], "773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe"),
        ];
        for (key, message, mac) in cases {
            assert_eq!(hex(&hmac(&filled(key), message)), mac);
        }
    }

    #[test]
    fn two_macs_are_the_same_only_where_every_byte_is() {
        assert!(is_same(b"abcd", b"abcd"));
        for other in ["abce", "bbcd", "abc", "abcde", ""] {
            assert!(!is_same(b"abcd", other.as_bytes()), "{other}");
        }
    }

    #[test]
    fn only_a_key_that_reads_verifies_a_mac() {
        let mac = hex(&hmac(&[0; KEY_BYTES], b"{}"));
        let signed = Signed { canonical: "{}".to_owned(), mac };
        assert!(Key::Held([0; KEY_BYTES]).verifies(&signed));
        for key in [Key::Held([1; KEY_BYTES]), Key::Missing, Key::Failed, Key::Unread] {
            assert!(!key.verifies(&signed));
        }
    }

    #[test]
    fn a_time_has_the_one_form_that_an_entry_is_written_with() {
        for (text, expected) in [
            ("2026-03-04T12:00:00.000250Z", Ok(true)),
            ("2024-02-29T23:59:59.999999Z", Ok(true)),
            ("2026-02-29T12:00:00.000250Z", Ok(false)),
            ("2026-03-04T24:00:00.000250Z", Ok(false)),
            ("2026-03-04T12:00:60.000250Z", Ok(false)),
            ("2026-03-04T12:00:00.00025Z", Ok(false)),
            ("2026-03-04T12:00:00.000250z", Ok(false)),
            ("0999-03-04T12:00:00.000250Z", Err(Reason::Approval)),
        ] {
            assert_eq!(is_moment(text), expected, "{text}");
        }
    }

    #[test]
    fn a_token_keeps_the_letters_and_digits_of_a_word() {
        for (written, expected) in [(" In dry dock ", "in-dry-dock"), ("!!", ""), ("_a__B_", "a-b"), ("архив", "")] {
            assert_eq!(token(written), expected);
        }
    }
}
