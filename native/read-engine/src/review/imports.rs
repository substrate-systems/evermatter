//! What the imports of the vault propose, for the owner to decide on (`review_memory` in the mode `adoption`,
//! `adoption_proposals.build_queue`).
//!
//! A run is a folder of files beside the store: `run.json` with a journal of what changed since, and the proposals that an
//! agent made for it. The window of the store does not hold them still. So each file is read once and looked at again
//! after the last read, and a call during which one of them changed goes back. A run that Python cannot read is skipped,
//! as Python skips it. What Python answers with an error, and JSON that Python alone reads, goes back.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs::{File, Metadata};
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use serde::Deserialize;
use serde_json::Value;

use crate::calendar::{self, Day};
use crate::fold;
use crate::held::Root;
use crate::json::J;
use crate::links;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::sha256;
use crate::store::{Control, Window, STORE_FILE};

use super::decisions::{self, Signal, STATES};
use super::dispositions::revision;
use super::item::stored::{self, Mark};
use super::page;
use super::request::{admit_vault, served, Args, State, DOORS};

/// The `imports` part of `state.review` (`read_engine_review_state._imports`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The folder of the runs below the managed root, and the names of the three files of a run.
    folder: String,
    run: String,
    journal: String,
    proposals: String,
    /// What the reference of a run, of a path and of a Source starts with.
    reference: String,
    vault: String,
    source: String,
    /// The namespace of the references whose item keeps its whole reference as its id.
    held: String,
    /// The phase of a run that the list leaves out.
    cancelled: String,
    /// The states of a proposal that the queue counts and never shows.
    invalid: String,
    applied: String,
    kinds: Vec<Kind>,
    default_limit: i64,
    today: String,
    decisions: decisions::Config,
}

/// What a proposal of one kind is about (`_refs_for`): the first of these three that the kind has.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Kind {
    name: String,
    /// The field that lists Sources. A proposal that lists none is named by the next rule.
    sources: Option<String>,
    /// A folder, and the field whose text stands below it.
    named: Option<(String, String)>,
    /// The fields that each hold a path. The first is the target.
    paths: Vec<String>,
}

pub struct Admitted {
    read: read::State,
    rules: Rules,
    /// The one run that the caller names.
    run: Option<String>,
    state: String,
    /// None for a list without an end.
    limit: Option<usize>,
    today: Day,
}

pub fn admit(request: &Request, args: &Args) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &DOORS)?;
    let rules = State::of(request)?.imports.ok_or(Reason::NotPorted)?;
    admit_vault(&read)?;
    args.only(&["state", "limit", "ref"])?;
    // Python shows every state for a null, and only the open ones where the caller names none.
    if request.args.get("state").is_some_and(Value::is_null) {
        return Err(Reason::ArgsUnported);
    }
    let run = args.text("ref")?.and_then(|asked| rules.asked(asked)).map(str::to_owned);
    if run.as_deref().is_some_and(|run| !plain(run) || run.contains('/')) {
        return Err(Reason::NameUnresolved);
    }
    let state = args.text("state")?.unwrap_or(STATES[0]).to_owned();
    let limit = args.number("limit")?.unwrap_or(rules.default_limit);
    let limit = usize::try_from(limit).ok().filter(|limit| *limit > 0);
    let today = calendar::iso_date(&rules.today).ok_or(Reason::BadFrame)?;
    Ok(Admitted { read, rules, run, state, limit, today })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { read, rules, run, state, limit, today } = admitted;
    let control = window.control();
    read::custody_known(window, read, &control)?;
    window.read(Path::new(STORE_FILE))?;
    let window: &Window = window;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state: read };
    let (ledger, mark) = stored::ledger(&rules.decisions)?;
    let root = Root::open(Path::new(&read.vault.root)).map_err(|_| Reason::VaultLayout)?;
    let files = Files { root, control: &control, seen: BTreeMap::new(), listed: None };
    let base = format!("{}{}", read.vault.managed_prefix, rules.folder);
    let mut runs = Runs { files, rules, base, loaded: HashMap::new() };
    let ids = match run {
        Some(run) => vec![run.clone()],
        None => runs.ids()?,
    };

    let mut hashes = HashMap::new();
    let mut named = BTreeSet::new();
    let (mut decided, mut invalid, mut applied, mut total) = (0, 0, 0, 0);
    let (mut groups, mut items) = (Vec::new(), Vec::new());
    for id in ids {
        if let Loaded::Unreadable = runs.load(&id)? {
            continue;
        }
        let mut shown = Vec::new();
        for proposal in runs.proposals(&id)? {
            control.stop_reason().map_or(Ok(()), Err)?;
            let proposal = Proposal::of(proposal)?;
            if proposal.stands(&rules.invalid) {
                invalid += 1;
                continue;
            }
            if proposal.stands(&rules.applied) {
                applied += 1;
                continue;
            }
            total += 1;
            let fingerprint = proposal.fingerprint(rules, &mut runs.files, &mut hashes)?;
            let (stance, _) = ledger.state(&text(proposal.get("review_id"))?, &fingerprint, *today)?;
            if state == STATES[0] && stance != STATES[0] {
                decided += 1;
                continue;
            }
            if (state == STATES[1] || state == STATES[2]) && stance != state {
                continue;
            }
            // The limit is one budget over all runs. What it cuts is still counted.
            if limit.is_none_or(|limit| items.len() + shown.len() < limit) {
                mentioned(proposal.get("contract_findings"), &mut named, &reader, &runs.files.root)?;
                shown.push(proposal.view(fingerprint, stance));
            }
        }
        if !shown.is_empty() {
            // Python asks the run for its fields only here, and one that is no mapping has none to ask.
            let Loaded::Run(run) = runs.load(&id)? else { return Err(Reason::PageUnported) };
            let field = |name: &str| run.fields.get(name).cloned().unwrap_or(J::Null);
            groups.push(J::obj([
                ("run_id", J::Str(id)),
                ("run_ref", field(RUN_REF)),
                ("phase", field(PHASE)),
                ("items", J::Arr(shown.clone())),
            ]));
            items.extend(shown);
        }
    }
    let count = J::Int(items.len() as i64);
    let mut reply = J::obj([
        ("mode", J::str("adoption")),
        ("mutated", J::Bool(false)),
        ("runs", J::Arr(groups)),
        ("items", J::Arr(items)),
        ("shown", count),
        ("total", J::Int(total)),
        ("filtered", J::obj([("decided", J::Int(decided)), ("invalid", J::Int(invalid)), ("applied", J::Int(applied))])),
    ]);
    marked(&mut reply, &rules.held);
    // A bound page that is there decides whether a decision still holds, also for an item that is not shown.
    named.extend(hashes.into_keys().filter(|path| runs.files.seen.get(path).is_some_and(Option::is_some)));
    let records = named.iter().map(|path| Ok(page::record(path, revision(&reader, path)?)));
    let records = records.collect::<Result<Vec<_>, Reason>>()?;
    runs.files.unchanged()?;
    stored::unchanged(&rules.decisions, mark)?;
    control.stop_reason().map_or(Ok(()), Err)?;
    // A rule that came while the files were read can hide one of the pages.
    read::governance_inert(&read.vault)?;
    Ok(served(request, reply, records, window.commit_seq))
}

/// A path below the vault that Python opens as it is written.
fn plain(path: &str) -> bool {
    !path.contains('\0') && path.split('/').all(|part| !matches!(part, "" | "." | ".."))
}

/// Python's truth of a value.
fn truthy(value: &J) -> bool {
    match value {
        J::Obj(entries) => !entries.is_empty(),
        value => !matches!(Shape::of(value), Shape::Falsy),
    }
}

/// `value or {}` for a value that Python then asks as a mapping.
fn mapping(value: &J) -> Result<&[(String, J)], Reason> {
    match value {
        J::Obj(entries) => Ok(entries),
        value if truthy(value) => Err(Reason::PageUnported),
        _ => Ok(&[]),
    }
}

/// `str(value or "")`, for a value that is a text. Python spells any other in its own way.
fn text(value: &J) -> Result<String, Reason> {
    match value {
        J::Str(text) => Ok(text.clone()),
        value if truthy(value) => Err(Reason::PageUnported),
        _ => Ok(String::new()),
    }
}

/// The value of a key, and null for one that is not there, as `dict.get` gives it.
fn get<'a>(entries: &'a [(String, J)], name: &str) -> &'a J {
    entries.iter().find(|(key, _)| key == name).map_or(&J::Null, |(_, value)| value)
}

/// The entries as a Python dict takes them: a key keeps its first place and has its last value.
fn dict(entries: impl IntoIterator<Item = (String, J)>) -> Vec<(String, J)> {
    let mut places: HashMap<String, usize> = HashMap::new();
    let mut held: Vec<(String, J)> = Vec::new();
    for (key, value) in entries {
        match places.get(&key) {
            Some(place) => held[*place].1 = value,
            None => {
                places.insert(key.clone(), held.len());
                held.push((key, value));
            }
        }
    }
    held
}

impl Rules {
    /// The run that a reference names (`context_refs.parse_ref`, and then its last segment). None for a reference of
    /// another kind, with which Python lists every run.
    fn asked<'a>(&self, asked: &'a str) -> Option<&'a str> {
        let run = after(asked, links::unschemed(&self.reference)?)?;
        run.rsplit('/').next().filter(|run| !run.is_empty())
    }

    /// `context_refs.vault_ref`.
    fn vault_ref(&self, path: &str) -> String {
        format!("{}{}", self.vault, encoded(path))
    }

    /// `context_refs.source_ref`.
    fn source_ref(&self, path: &str) -> String {
        let path = clean(path);
        let at = path.len().saturating_sub(3);
        let bare = if path.as_bytes()[at..].eq_ignore_ascii_case(b".md") { &path[..at] } else { &path };
        format!("{}{}", self.source, encoded(bare))
    }

    /// `_refs_for`: what a proposal is about, and what it relates.
    fn refs(&self, kind: &str, payload: &[(String, J)]) -> Result<(String, Vec<String>), Reason> {
        let Some(rule) = self.kinds.iter().find(|rule| rule.name == kind) else {
            return Ok((self.vault_ref(kind), Vec::new()));
        };
        let mut refs = Vec::new();
        if let Some(listed) = &rule.sources {
            match get(payload, listed) {
                J::Arr(sources) => {
                    for source in sources {
                        refs.push(self.source_ref(&clean(&text(source)?)));
                    }
                }
                // Python takes a text apart into its letters.
                value if truthy(value) => return Err(Reason::PageUnported),
                _ => {}
            }
        }
        if let (true, Some((folder, field))) = (refs.is_empty(), &rule.named) {
            let name = match payload.iter().find(|(key, _)| key == field) {
                None => "",
                Some((_, J::Str(name))) => name,
                Some(_) => return Err(Reason::PageUnported),
            };
            refs.push(self.vault_ref(&format!("{folder}{name}")));
        }
        for field in &rule.paths {
            refs.push(self.vault_ref(&clean(&text(get(payload, field))?)));
        }
        if refs.is_empty() {
            return Err(Reason::BadFrame);
        }
        Ok((refs.remove(0), refs))
    }
}

/// What follows a namespace in a reference of either scheme, whose letters may have any case.
fn after<'a>(reference: &'a str, namespace: &str) -> Option<&'a str> {
    let (head, rest) = links::unschemed(reference)?.split_at_checked(namespace.len())?;
    head.eq_ignore_ascii_case(namespace).then_some(rest)
}

/// `_clean`, which `context_refs` has too.
fn clean(path: &str) -> String {
    path.replace('\\', "/").trim_matches(fold::is_space).trim_start_matches('/').to_owned()
}

/// `context_refs._encode`.
fn encoded(path: &str) -> String {
    clean(path).split('/').map(links::quoted).collect::<Vec<_>>().join("/")
}

/// `review_ids.mark_items`: the short id of each item, at any depth.
fn marked(value: &mut J, held: &str) {
    match value {
        J::Arr(items) => items.iter_mut().for_each(|item| marked(item, held)),
        J::Obj(entries) => {
            if let (J::Str(reference), J::Str(version)) = (get(entries, "ref"), get(entries, "fingerprint")) {
                let id = match after(reference, held) {
                    Some(_) => format!("{reference}#{version}"),
                    None => read::part_id(&links::stored(reference), version),
                };
                *entries = dict(std::mem::take(entries).into_iter().chain([("id".to_owned(), J::Str(id))]));
            }
            entries.iter_mut().for_each(|(_, value)| marked(value, held));
        }
        _ => {}
    }
}

/// The most names that are looked up for the findings of one item.
const MOST_NAMES: usize = 4096;

/// The pages that the findings of an item name: a path that stands alone, and each that the store or the vault has among
/// the words of a text.
fn mentioned(findings: &J, named: &mut BTreeSet<String>, reader: &Reader, root: &Root) -> Result<(), Reason> {
    let mut texts = Vec::new();
    let mut open = vec![findings];
    while let Some(value) = open.pop() {
        match value {
            J::Str(text) => texts.push(text.as_str()),
            J::Arr(items) => open.extend(items),
            J::Obj(entries) => {
                if let J::Str(path) = get(entries, "path") {
                    if plain(path) && path.ends_with(".md") {
                        named.insert(path.clone());
                    }
                }
                open.extend(entries.iter().map(|(_, value)| value));
            }
            _ => {}
        }
    }
    let mut left = MOST_NAMES;
    for text in texts {
        for name in names(text, &mut left)? {
            if !named.contains(&name) && (reader.stored(&name)? || root.look(&name).is_ok_and(|found| found.is_file())) {
                named.insert(name);
            }
        }
    }
    Ok(())
}

/// Each part of a text that can be the path of a page. A path holds spaces, so it can start at every word.
fn names(text: &str, left: &mut usize) -> Result<BTreeSet<String>, Reason> {
    let parts = |c: char| fold::is_space(c) || "\"'`([{<,;:=|".contains(c);
    let starts: Vec<usize> = [0].into_iter().chain(text.char_indices().filter(|(_, c)| parts(*c)).map(|(at, c)| at + c.len_utf8())).collect();
    let mut found = BTreeSet::new();
    let mut take = |name: String| {
        *left = left.checked_sub(1).ok_or(Reason::PageUnported)?;
        if plain(&name) {
            found.insert(name);
        }
        Ok(())
    };
    for (at, end) in text.match_indices(".md") {
        let end = at + end.len();
        if text[end..].starts_with(char::is_alphanumeric) {
            continue;
        }
        for start in starts.iter().take_while(|start| **start < at) {
            take(text[*start..end].to_owned())?;
        }
    }
    for (at, open) in text.match_indices("[[") {
        let link = &text[at + open.len()..];
        if let Some(end) = link.find(['|', '#', ']']) {
            take(format!("{}.md", link[..end].trim_matches(fold::is_space)))?;
        }
    }
    Ok(found)
}

/// One proposal, as its file holds it.
struct Proposal(Vec<(String, J)>);

impl Proposal {
    fn of(value: J) -> Result<Proposal, Reason> {
        if let J::Obj(entries) = value { Ok(Proposal(entries)) } else { Err(Reason::PageUnported) }
    }

    fn get(&self, name: &str) -> &J {
        get(&self.0, name)
    }

    fn stands(&self, status: &str) -> bool {
        matches!(self.get("status"), J::Str(held) if held == status)
    }

    /// `_recompute_fingerprint`: the version of the proposal as its pages are now, by which a decision holds.
    fn fingerprint(&self, rules: &Rules, files: &mut Files, hashes: &mut HashMap<String, Option<String>>) -> Result<String, Reason> {
        let payload = mapping(self.get("payload"))?;
        let kind = text(self.get("kind"))?;
        let bound = mapping(self.get("bindings"))?;
        let mut live = Vec::new();
        for (path, _) in mapping(get(bound, "sources"))? {
            if !hashes.contains_key(path) {
                hashes.insert(path.clone(), files.hash(path)?);
            }
            if let Some(hash) = &hashes[path] {
                live.push((path.clone(), J::str(hash)));
            }
        }
        let run = bound.iter().find(|(key, _)| key == "run_fingerprint").map_or(J::str(""), |(_, value)| value.clone());
        let bindings = J::obj([("run_fingerprint", run), ("sources", J::Obj(live))]);
        let (target, related) = rules.refs(&kind, payload)?;
        let version = decisions::worded(&format!("{}|{}", J::Obj(payload.to_vec()).canonical(), bindings.canonical()));
        let signal = Signal { category: kind.clone(), version, related: Vec::new() };
        Ok(decisions::fingerprint(&target, &[kind], vec![signal], &related))
    }

    /// `_item_view`.
    fn view(&self, fingerprint: String, state: &str) -> J {
        let held = |name: &str| self.get(name).clone();
        let payload = mapping(self.get("payload")).unwrap_or_default();
        let title = Some(get(payload, "title")).filter(|title| truthy(title)).unwrap_or_else(|| get(payload, "name"));
        let findings = Some(held("contract_findings")).filter(truthy).unwrap_or(J::Arr(Vec::new()));
        J::obj([
            ("proposal_id", held("proposal_id")),
            ("review_id", held("review_id")),
            ("ref", held("ref")),
            ("fingerprint", J::Str(fingerprint)),
            ("kind", held("kind")),
            ("why", held("why")),
            ("title", title.clone()),
            ("status", held("status")),
            ("contract_findings", findings),
            ("submitted_at", held("submitted_at")),
            ("state", J::str(state)),
        ])
    }
}

// --- The files ------------------------------------------------------------------------------------

/// The entries of a folder by name, and whether each is a folder. None where the folder is not there.
type Listing = Option<BTreeMap<String, bool>>;

/// The files that one call reads, from the root of the vault, and how each was when it was read.
struct Files<'a> {
    root: Root,
    control: &'a Control,
    seen: BTreeMap<String, Option<Mark>>,
    listed: Option<(String, Listing)>,
}

/// A file that tells its versions apart: a plain one with one name.
fn mark_of(found: &Metadata) -> Result<Mark, Reason> {
    if !found.is_file() || found.nlink() != 1 {
        return Err(Reason::PageUnported);
    }
    let [device, node, size] = [found.dev(), found.ino(), found.size()].map(|number| number as i64);
    Ok([device, node, size, found.mtime(), found.mtime_nsec(), found.ctime(), found.ctime_nsec()])
}

/// None for a file that is not there. A link or a mount on the way goes back, and so does what Python may not read.
fn there<T>(found: io::Result<T>) -> Result<Option<T>, Reason> {
    match found {
        Ok(found) => Ok(Some(found)),
        Err(error) => match error.raw_os_error() {
            Some(libc::ENOENT | libc::ENOTDIR) => Ok(None),
            Some(libc::EXDEV | libc::ELOOP) => Err(Reason::VaultLayout),
            _ => Err(Reason::PageUnported),
        },
    }
}

impl<'a> Files<'a> {
    fn open(&mut self, path: &str) -> Result<Option<File>, Reason> {
        let file = there(self.root.file(path, libc::O_NONBLOCK))?;
        let mark = match &file {
            Some(file) => Some(mark_of(&file.metadata().map_err(|_| Reason::PageUnported)?)?),
            None => None,
        };
        match self.seen.insert(path.to_owned(), mark) {
            Some(before) if before != mark => Err(Reason::PageUnported),
            _ => Ok(file),
        }
    }

    fn bytes(&mut self, path: &str) -> Result<Option<Vec<u8>>, Reason> {
        let Some(mut file) = self.open(path)? else { return Ok(None) };
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes).map_err(|_| Reason::PageUnported)?;
        Ok(Some(bytes))
    }

    /// The JSON of a file, read piece by piece. None where no file is.
    fn scan(&mut self, path: &str) -> Result<Option<Scan<'a, File>>, Reason> {
        let control = self.control;
        Ok(self.open(path)?.map(|file| Scan::new(file, Some(control))))
    }

    /// `_hash_file`: the hash of a page's own bytes, line ends and mark included. None for a page that is not there, and
    /// for one that is no UTF-8.
    fn hash(&mut self, path: &str) -> Result<Option<String>, Reason> {
        if !plain(path) || clean(path) != path {
            return Err(Reason::NameUnresolved);
        }
        self.control.stop_reason().map_or(Ok(()), Err)?;
        let Some(bytes) = self.bytes(path)? else { return Ok(None) };
        Ok(std::str::from_utf8(&bytes).is_ok().then(|| sha256::hex_digest(&bytes)))
    }

    fn entries(&self, folder: &str) -> Result<Listing, Reason> {
        let Some(entries) = there(self.root.list(folder)).and_then(|found| match found {
            // Python fails on a file in the place of the folder.
            None if there(self.root.look(folder))?.is_some() => Err(Reason::PageUnported),
            found => Ok(found),
        })?
        else {
            return Ok(None);
        };
        let mut held = BTreeMap::new();
        for entry in entries {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            let name = entry.map_err(|_| Reason::PageUnported)?.file_name().into_string().map_err(|_| Reason::NameUnresolved)?;
            let found = there(self.root.look(&format!("{folder}/{name}")))?.ok_or(Reason::PageUnported)?;
            if found.is_symlink() {
                return Err(Reason::VaultLayout);
            }
            held.insert(name, found.is_dir());
        }
        Ok(Some(held))
    }

    /// The names of the folders in `folder`, by code point.
    fn folders(&mut self, folder: &str) -> Result<Vec<String>, Reason> {
        let listing = self.entries(folder)?;
        let names = listing.iter().flatten().filter(|(_, is_folder)| **is_folder).map(|(name, _)| name.clone()).collect();
        self.listed = Some((folder.to_owned(), listing));
        Ok(names)
    }

    /// Every file is still the one that was read, none came to a place where none was, and no run came or went.
    fn unchanged(&self) -> Result<(), Reason> {
        for (path, before) in &self.seen {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            let now = there(self.root.look(path))?.map(|found| mark_of(&found)).transpose()?;
            if now != *before {
                return Err(Reason::PageUnported);
            }
        }
        match &self.listed {
            Some((folder, before)) if self.entries(folder)? != *before => Err(Reason::PageUnported),
            _ => Ok(()),
        }
    }
}

// --- The runs -------------------------------------------------------------------------------------

const RUN_ID: &str = "run_id";
const RUN_REF: &str = "run_ref";
const PHASE: &str = "phase";
const CREATED: &str = "created";
const GENERATION: &str = "generation";
/// The fields of a run that are kept as they stand.
const FIELDS: [&str; 5] = [RUN_ID, RUN_REF, PHASE, CREATED, GENERATION];
/// The fields that a row of the list counts, of which only the shape is kept.
const OUTCOMES: &str = "outcomes";
const SELECTION: &str = "selection";
const PATHS: &str = "paths";
const INVENTORY: &str = "inventory";

/// What `_compact_row` and `_folded` ask of a value.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Shape {
    /// Null, false, zero, an empty text or an empty list.
    Falsy,
    /// True, or a number: it has no length.
    Bare,
    /// A text or a list.
    Sized,
    /// A mapping, also an empty one.
    Map,
}

impl Shape {
    fn of(value: &J) -> Shape {
        let sized = |empty: bool| if empty { Shape::Falsy } else { Shape::Sized };
        match value {
            J::Null | J::Bool(false) | J::Int(0) => Shape::Falsy,
            J::Float(number) if *number == 0.0 => Shape::Falsy,
            J::Bool(_) | J::Int(_) | J::Big(_) | J::Float(_) => Shape::Bare,
            J::Str(text) => sized(text.is_empty()),
            J::Arr(items) => sized(items.is_empty()),
            J::Obj(_) => Shape::Map,
        }
    }
}

/// A run with its journal. It grows with the number of its own fields, and with no list or mapping in them.
#[derive(Debug)]
struct Run {
    fields: HashMap<String, J>,
    shapes: HashMap<String, Shape>,
    /// The outcomes that are no mapping. A row with one cannot be counted.
    odd: HashSet<String>,
    /// What the selection lists.
    paths: Shape,
}

#[derive(Debug)]
enum Loaded {
    /// No run that Python can read.
    Unreadable,
    /// JSON that is no mapping. Python lists no such run, and serves the proposals of one that is named.
    Other,
    Run(Box<Run>),
}

impl Run {
    fn new() -> Run {
        Run { fields: HashMap::new(), shapes: HashMap::new(), odd: HashSet::new(), paths: Shape::Falsy }
    }

    /// `run.json`. None for JSON that is no mapping.
    fn read<R: Read>(mut scan: Scan<R>) -> Scanned<Option<Run>> {
        scan.space()?;
        if scan.peek()? != Some(b'{') {
            scan.shape(0, &mut |_, _| ())?;
            scan.end()?;
            return Ok(None);
        }
        let mut run = Run::new();
        scan.object(0, |scan, key| {
            if FIELDS.contains(&key.as_str()) {
                let value = scan.whole(1)?;
                run.fields.insert(key, value);
            } else {
                run.remove(&key);
                let shape = scan.shape(1, &mut |name, shape| run.note(&key, name, shape))?;
                run.shapes.insert(key, shape);
            }
            Ok(())
        })?;
        scan.end()?;
        Ok(Some(run))
    }

    /// An entry of the mapping at `key`.
    fn note(&mut self, key: &str, name: String, shape: Shape) {
        if key == OUTCOMES {
            if shape == Shape::Map {
                self.odd.remove(&name);
            } else {
                self.odd.insert(name);
            }
        } else if key == SELECTION && name == PATHS {
            self.paths = shape;
        }
    }

    fn remove(&mut self, key: &str) {
        self.fields.remove(key);
        self.shapes.remove(key);
        if key == OUTCOMES {
            self.odd.clear();
        } else if key == SELECTION {
            self.paths = Shape::Falsy;
        }
    }

    fn set(&mut self, key: &str, value: &J) {
        self.remove(key);
        if FIELDS.contains(&key) {
            self.fields.insert(key.to_owned(), value.clone());
            return;
        }
        self.shapes.insert(key.to_owned(), Shape::of(value));
        self.update(key, value);
    }

    fn update(&mut self, key: &str, changed: &J) {
        let J::Obj(changed) = changed else { return };
        if let Some(J::Obj(held)) = self.fields.get_mut(key) {
            *held = dict(std::mem::take(held).into_iter().chain(changed.iter().cloned()));
        }
        for (name, value) in changed {
            self.note(key, name.clone(), Shape::of(value));
        }
    }

    fn is_map(&self, key: &str) -> bool {
        self.shapes.get(key) == Some(&Shape::Map) || matches!(self.fields.get(key), Some(J::Obj(_)))
    }

    /// `_folded`: the run with what its journal says. False for a journal that is none, which makes the run unreadable.
    fn fold(&mut self, journal: &J) -> Result<bool, Reason> {
        if *journal == J::Null {
            return Ok(true);
        }
        let part = |name: &str| journal.get(name).unwrap_or(&J::Null);
        let (J::Obj(replaced), J::Obj(entries), J::Obj(dropped), J::Arr(removed)) =
            (part("replaced"), part("entries"), part("dropped"), part("removed"))
        else {
            return Ok(false);
        };
        match part(GENERATION) {
            J::Null => return Ok(true),
            J::Str(_) if self.fields.get(GENERATION) == journal.get(GENERATION) => {}
            J::Str(_) => return Ok(true),
            // Python finds two numbers equal that are written in two ways.
            _ => return Err(Reason::PageUnported),
        }
        let name = |value: &J| if let J::Str(name) = value { Ok(name.clone()) } else { Err(Reason::PageUnported) };
        for key in removed {
            self.remove(&name(key)?);
        }
        for (key, changed) in entries {
            if !self.is_map(key) || !matches!(changed, J::Obj(_)) {
                return Ok(false);
            }
            self.update(key, changed);
        }
        for (key, gone) in dropped {
            if !self.is_map(key) {
                continue;
            }
            let J::Arr(gone) = gone else { return Err(Reason::PageUnported) };
            let gone = gone.iter().map(name).collect::<Result<HashSet<String>, Reason>>()?;
            if let Some(J::Obj(held)) = self.fields.get_mut(key) {
                held.retain(|(name, _)| !gone.contains(name));
            }
            for name in gone {
                if key == OUTCOMES {
                    self.odd.remove(&name);
                } else {
                    self.note(key, name, Shape::Falsy);
                }
            }
        }
        for (key, value) in replaced {
            self.set(key, value);
        }
        Ok(true)
    }

    /// Whether `_compact_row` makes a row of the run.
    fn counted(&self) -> bool {
        let shape = |key: &str| self.shapes.get(key).copied().unwrap_or(Shape::Falsy);
        let outcomes = match shape(OUTCOMES) {
            Shape::Falsy => true,
            Shape::Map => self.odd.is_empty(),
            _ => false,
        };
        let selection = match shape(SELECTION) {
            Shape::Falsy => true,
            Shape::Map => self.paths != Shape::Bare,
            _ => false,
        };
        outcomes && selection && shape(INVENTORY) != Shape::Bare
    }
}

/// `AdoptionRunStore`, as far as the queue reads it.
struct Runs<'a> {
    files: Files<'a>,
    rules: &'a Rules,
    /// The folder of the runs, from the root of the vault.
    base: String,
    loaded: HashMap<String, Loaded>,
}

impl Runs<'_> {
    /// `_run_ids`: the runs of the list, the newest first. A run names itself, whatever its folder is called.
    fn ids(&mut self) -> Result<Vec<String>, Reason> {
        let mut rows = Vec::new();
        for folder in self.files.folders(&self.base)? {
            let cancelled = &self.rules.cancelled;
            let Loaded::Run(run) = self.load(&folder)? else { continue };
            if !run.counted() {
                continue;
            }
            let field = |name: &str| run.fields.get(name).unwrap_or(&J::Null);
            let created = if let J::Str(created) = field(CREATED) { created.clone() } else { String::new() };
            // Python finds no folder for a name that is no text.
            if let (J::Str(id), true) = (field(RUN_ID), *field(PHASE) != J::str(cancelled)) {
                if !id.is_empty() {
                    rows.push((created, id.clone()));
                }
            }
        }
        rows.sort_by(|a, b| b.0.cmp(&a.0));
        let ids: Vec<String> = rows.into_iter().map(|(_, id)| id).collect();
        if ids.iter().all(|id| plain(id) && !id.contains('/')) { Ok(ids) } else { Err(Reason::NameUnresolved) }
    }

    /// The run in the folder `id` (`_read_run_files` and `_folded`), which is read once.
    fn load(&mut self, id: &str) -> Result<&Loaded, Reason> {
        if !self.loaded.contains_key(id) {
            let loaded = self.read(id)?;
            self.loaded.insert(id.to_owned(), loaded);
        }
        Ok(&self.loaded[id])
    }

    fn read(&mut self, id: &str) -> Result<Loaded, Reason> {
        let Some(scan) = self.files.scan(&format!("{}/{id}/{}", self.base, self.rules.run))? else {
            return Ok(Loaded::Unreadable);
        };
        let Some(run) = known(Run::read(scan))? else { return Ok(Loaded::Unreadable) };
        let journal = match self.files.scan(&format!("{}/{id}/{}", self.base, self.rules.journal))? {
            None => J::Null,
            Some(scan) => match known(scan.document())? {
                Some(journal) => journal,
                None => return Ok(Loaded::Unreadable),
            },
        };
        let Some(mut run) = run else { return Ok(Loaded::Other) };
        Ok(if run.fold(&journal)? { Loaded::Run(Box::new(run)) } else { Loaded::Unreadable })
    }

    /// The proposals of a run (`load_proposals`). A file that holds no JSON holds none.
    fn proposals(&mut self, id: &str) -> Result<Vec<J>, Reason> {
        let Some(bytes) = self.files.bytes(&format!("{}/{id}/{}", self.base, self.rules.proposals))? else {
            return Ok(Vec::new());
        };
        // Python fails on a file that is no text.
        std::str::from_utf8(&bytes).map_err(|_| Reason::PageUnported)?;
        match known(Scan::new(&bytes[..], Some(self.files.control)).document())? {
            None => Ok(Vec::new()),
            Some(J::Obj(mut held)) => match held.iter_mut().find(|(key, _)| key == "proposals") {
                Some((_, J::Arr(proposals))) => Ok(std::mem::take(proposals)),
                Some((_, value)) if truthy(value) => Err(Reason::PageUnported),
                _ => Ok(Vec::new()),
            },
            Some(_) => Err(Reason::PageUnported),
        }
    }
}

// --- JSON as Python reads it ----------------------------------------------------------------------

/// Why a text gave no value.
#[derive(Debug, PartialEq)]
enum Fault {
    /// Python's parser fails on it too.
    Broken,
    /// Python reads it, or this port does not know.
    Back(Reason),
}

type Scanned<T> = Result<T, Fault>;

/// What Python makes of a text: a value, or none where its parser fails.
fn known<T>(scanned: Scanned<T>) -> Result<Option<T>, Reason> {
    match scanned {
        Ok(value) => Ok(Some(value)),
        Err(Fault::Broken) => Ok(None),
        Err(Fault::Back(reason)) => Err(reason),
    }
}

const ODD: Fault = Fault::Back(Reason::PageUnported);
/// Python gives up on JSON that is nested deeper than its own stack, which no release fixes.
const MOST_DEPTH: usize = 200;
/// Python makes no whole number of more digits than this (`sys.get_int_max_str_digits`).
const MOST_DIGITS: usize = 4300;
const PIECE: usize = 64 * 1024;

/// A reader of `json.loads` that holds one piece of the text at a time. `serde_json` gives one error for a text that is
/// broken and for one that Python alone reads, such as `NaN` or half of a character pair, and the two differ here: the
/// first run is skipped, and with the second the call goes back.
struct Scan<'a, R> {
    input: R,
    control: Option<&'a Control>,
    piece: Vec<u8>,
    at: usize,
    end: usize,
    /// The text or the number that was read last.
    text: Vec<u8>,
}

impl<'a, R: Read> Scan<'a, R> {
    fn new(input: R, control: Option<&'a Control>) -> Scan<'a, R> {
        Scan { input, control, piece: vec![0; PIECE], at: 0, end: 0, text: Vec::new() }
    }

    fn peek(&mut self) -> Scanned<Option<u8>> {
        if self.at == self.end {
            if let Some(reason) = self.control.and_then(Control::stop_reason) {
                return Err(Fault::Back(reason));
            }
            self.at = 0;
            self.end = loop {
                match self.input.read(&mut self.piece) {
                    Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                    read => break read.map_err(|_| ODD)?,
                }
            };
        }
        Ok((self.at < self.end).then(|| self.piece[self.at]))
    }

    fn next(&mut self) -> Scanned<u8> {
        let byte = self.peek()?.ok_or(Fault::Broken)?;
        self.at += 1;
        Ok(byte)
    }

    fn space(&mut self) -> Scanned<()> {
        while let Some(b' ' | b'\t' | b'\n' | b'\r') = self.peek()? {
            self.at += 1;
        }
        Ok(())
    }

    fn word(&mut self, word: &str) -> Scanned<()> {
        for byte in word.bytes() {
            if self.next()? != byte {
                return Err(Fault::Broken);
            }
        }
        Ok(())
    }

    /// Nothing but space follows the value.
    fn end(&mut self) -> Scanned<()> {
        self.space()?;
        if self.peek()?.is_none() { Ok(()) } else { Err(Fault::Broken) }
    }

    fn document(mut self) -> Scanned<J> {
        let value = self.whole(0)?;
        self.end()?;
        Ok(value)
    }

    /// The value that comes next.
    fn whole(&mut self, depth: usize) -> Scanned<J> {
        self.space()?;
        match self.peek()?.ok_or(Fault::Broken)? {
            b'{' => {
                let mut entries = Vec::new();
                self.object(depth, |scan, key| {
                    entries.push((key, scan.whole(depth + 1)?));
                    Ok(())
                })?;
                Ok(J::Obj(dict(entries)))
            }
            b'[' => {
                let mut items = Vec::new();
                self.array(depth, |scan| {
                    items.push(scan.whole(depth + 1)?);
                    Ok(())
                })?;
                Ok(J::Arr(items))
            }
            b'"' => self.string().map(J::Str),
            b't' => self.word("true").map(|()| J::Bool(true)),
            b'f' => self.word("false").map(|()| J::Bool(false)),
            b'n' => self.word("null").map(|()| J::Null),
            _ => {
                let whole = self.number()?;
                let text = std::str::from_utf8(&self.text).map_err(|_| Fault::Broken)?;
                if whole {
                    return text.parse().map(J::Int).map_err(|_| ODD);
                }
                text.parse().ok().filter(|number: &f64| number.is_finite()).map(J::Float).ok_or(ODD)
            }
        }
    }

    /// The shape of the value that comes next, whose entries `note` gets when it is a mapping. The value itself is read as
    /// strictly as any other, and is not kept.
    fn shape(&mut self, depth: usize, note: &mut dyn FnMut(String, Shape)) -> Scanned<Shape> {
        self.space()?;
        match self.peek()?.ok_or(Fault::Broken)? {
            b'{' => {
                self.object(depth, |scan, key| {
                    let shape = scan.shape(depth + 1, &mut |_, _| ())?;
                    note(key, shape);
                    Ok(())
                })?;
                Ok(Shape::Map)
            }
            b'[' => {
                let mut shape = Shape::Falsy;
                self.array(depth, |scan| {
                    shape = Shape::Sized;
                    scan.shape(depth + 1, &mut |_, _| ()).map(|_| ())
                })?;
                Ok(shape)
            }
            b'"' => self.string().map(|text| if text.is_empty() { Shape::Falsy } else { Shape::Sized }),
            b't' => self.word("true").map(|()| Shape::Bare),
            b'f' => self.word("false").map(|()| Shape::Falsy),
            b'n' => self.word("null").map(|()| Shape::Falsy),
            _ => {
                self.number()?;
                let text = std::str::from_utf8(&self.text).map_err(|_| Fault::Broken)?;
                let number: f64 = text.parse().map_err(|_| ODD)?;
                Ok(if number == 0.0 { Shape::Falsy } else { Shape::Bare })
            }
        }
    }

    fn object(&mut self, depth: usize, mut entry: impl FnMut(&mut Self, String) -> Scanned<()>) -> Scanned<()> {
        self.list(depth, b'}', |scan| {
            if scan.peek()? != Some(b'"') {
                return Err(Fault::Broken);
            }
            let key = scan.string()?;
            scan.space()?;
            if scan.next()? != b':' {
                return Err(Fault::Broken);
            }
            entry(scan, key)
        })
    }

    fn array(&mut self, depth: usize, item: impl FnMut(&mut Self) -> Scanned<()>) -> Scanned<()> {
        self.list(depth, b']', item)
    }

    /// What stands between the bracket that comes next and `close`.
    fn list(&mut self, depth: usize, close: u8, mut item: impl FnMut(&mut Self) -> Scanned<()>) -> Scanned<()> {
        if depth > MOST_DEPTH {
            return Err(ODD);
        }
        self.at += 1;
        self.space()?;
        if self.peek()? == Some(close) {
            self.at += 1;
            return Ok(());
        }
        loop {
            self.space()?;
            item(self)?;
            self.space()?;
            match self.next()? {
                b',' => {}
                byte if byte == close => return Ok(()),
                _ => return Err(Fault::Broken),
            }
        }
    }

    /// Read a number into `text`. True for a whole one.
    fn number(&mut self) -> Scanned<bool> {
        self.text.clear();
        let signed = self.peek()? == Some(b'-');
        if signed {
            self.keep()?;
        }
        match self.peek()? {
            Some(b'0') => self.keep()?,
            Some(b'1'..=b'9') => self.digits()?,
            Some(b'I') => return self.word("Infinity").and(Err(ODD)),
            Some(b'N') if !signed => return self.word("NaN").and(Err(ODD)),
            _ => return Err(Fault::Broken),
        }
        let mut whole = true;
        if self.peek()? == Some(b'.') {
            whole = false;
            self.keep()?;
            self.digits()?;
        }
        if let Some(b'e' | b'E') = self.peek()? {
            whole = false;
            self.keep()?;
            if let Some(b'+' | b'-') = self.peek()? {
                self.keep()?;
            }
            self.digits()?;
        }
        if whole && self.text.len() > MOST_DIGITS { Err(ODD) } else { Ok(whole) }
    }

    fn keep(&mut self) -> Scanned<()> {
        let byte = self.next()?;
        self.text.push(byte);
        Ok(())
    }

    /// One digit or more.
    fn digits(&mut self) -> Scanned<()> {
        let before = self.text.len();
        while self.peek()?.is_some_and(|byte| byte.is_ascii_digit()) {
            self.keep()?;
        }
        if self.text.len() > before { Ok(()) } else { Err(Fault::Broken) }
    }

    fn string(&mut self) -> Scanned<String> {
        self.at += 1;
        self.text.clear();
        loop {
            self.peek()?.ok_or(Fault::Broken)?;
            let rest = &self.piece[self.at..self.end];
            let plain = rest.iter().position(|byte| matches!(byte, b'"' | b'\\' | 0..=0x1f)).unwrap_or(rest.len());
            self.text.extend_from_slice(&rest[..plain]);
            self.at += plain;
            if self.at == self.end {
                continue;
            }
            match self.next()? {
                b'"' => return String::from_utf8(std::mem::take(&mut self.text)).map_err(|_| Fault::Broken),
                b'\\' => {
                    let character = self.escaped()?;
                    self.text.extend_from_slice(character.encode_utf8(&mut [0; 4]).as_bytes());
                }
                _ => return Err(Fault::Broken),
            }
        }
    }

    fn escaped(&mut self) -> Scanned<char> {
        Ok(match self.next()? {
            b'u' => {
                let first = self.unit()?;
                let mut units = vec![first];
                if (0xd800..0xdc00).contains(&first) {
                    // Python keeps half of a pair, which no UTF-8 holds.
                    if self.next()? != b'\\' || self.next()? != b'u' {
                        return Err(ODD);
                    }
                    units.push(self.unit()?);
                }
                return char::decode_utf16(units).next().and_then(Result::ok).ok_or(ODD);
            }
            b'b' => '\u{8}',
            b'f' => '\u{c}',
            b'n' => '\n',
            b'r' => '\r',
            b't' => '\t',
            byte @ (b'"' | b'\\' | b'/') => char::from(byte),
            _ => return Err(Fault::Broken),
        })
    }

    fn unit(&mut self) -> Scanned<u16> {
        let mut unit = 0;
        for _ in 0..4 {
            let digit = char::from(self.next()?).to_digit(16).ok_or(Fault::Broken)?;
            unit = unit << 4 | digit as u16;
        }
        Ok(unit)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(text: &[u8]) -> Scanned<J> {
        Scan::new(text, None).document()
    }

    fn run(text: &str) -> Run {
        Run::read(Scan::new(text.as_bytes(), None)).unwrap().unwrap()
    }

    /// A broken file that goes back stops the whole review, and one that Python reads must not be skipped.
    #[test]
    fn a_text_is_broken_only_where_pythons_parser_fails() {
        let broken: [&[u8]; 30] = [
            b"", b" ", b"{", b"[1,]", b"{\"a\":1,}", b"[1 2]", b"{\"a\" 1}", b"{a:1}", b"01", b"-", b"1.", b".5", b"1e", b"+1", b"1 2", b"nul", b"Nan",
            b"-NaN", b"\"a", b"\"a\nb\"", b"\"\\x\"", b"\"\\u12g4\"", b"\"\\u12", b"\"\xff\"", b"\xef\xbb\xbf1", b"\x0c1", b"[1]]", b"'a'", b"tru", b"\"\\",
        ];
        for text in broken {
            assert_eq!(read(text), Err(Fault::Broken), "{}", String::from_utf8_lossy(text));
            assert!(Run::read(Scan::new(text, None)).is_err_and(|fault| fault == Fault::Broken), "{}", String::from_utf8_lossy(text));
        }
        for text in ["NaN", "[Infinity]", "-Infinity", "9223372036854775808", "1e999", r#""\ud800""#, r#""\udc00""#, r#""\ud800A""#, r#""\ud800\n""#] {
            assert_eq!(read(text.as_bytes()), Err(ODD), "{text}");
        }
        let deep = |depth: usize| "[".repeat(depth) + &"]".repeat(depth);
        assert!(read(deep(MOST_DEPTH).as_bytes()).is_ok());
        assert_eq!(read(deep(MOST_DEPTH + 2).as_bytes()), Err(ODD));
        assert_eq!(read("1".repeat(MOST_DIGITS + 1).as_bytes()), Err(ODD));
    }

    #[test]
    fn a_value_is_the_one_that_python_reads() {
        let same = |text: &str, canonical: &str| assert_eq!(read(text.as_bytes()).unwrap().canonical(), canonical, "{text}");
        same(" { \"b\" : [ ] , \"a\":\r\n{\"c\":null,\"c\":-0} } ", r#"{"a":{"c":0},"b":[]}"#);
        same(r#""\u00e9\ud83d\udc1a\/\b\f\u0000\u007f""#, &format!("{}\u{7f}\"", r#""é🐚/\b\f\u0000"#));
        same("[1.0,-0.0,1E5,1e-05,9223372036854775807]", "[1.0,-0.0,100000.0,1e-05,9223372036854775807]");
        let twice = read(br#"{"a":1,"b":2,"a":3}"#).unwrap();
        assert_eq!(twice, J::obj([("a", J::Int(3)), ("b", J::Int(2))]));
    }

    /// A text that lies across two pieces is one text.
    #[test]
    fn the_pieces_of_a_text_are_joined() {
        for length in PIECE - 9..PIECE + 3 {
            let text = "x".repeat(length) + "\u{e9}\\\"";
            assert_eq!(read(format!("\"{text}{}\"", r"\ud83d\udc1a").as_bytes()), Ok(J::Str("x".repeat(length) + "\u{e9}\"\u{1f41a}")));
        }
    }

    #[test]
    fn a_run_that_python_cannot_count_is_no_row() {
        for text in [
            "{}",
            r#"{"outcomes":[],"inventory":null,"selection":0}"#,
            r#"{"outcomes":{"a":{}},"inventory":{"a":1},"selection":{"paths":"x"}}"#,
            r#"{"outcomes":{"a":1,"a":{}}}"#,
            r#"{"outcomes":{"a":1},"outcomes":{}}"#,
            r#"{"inventory":0.0,"selection":{"paths":false}}"#,
        ] {
            assert!(run(text).counted(), "{text}");
        }
        for text in [
            r#"{"outcomes":[1]}"#,
            r#"{"outcomes":{"a":[]}}"#,
            r#"{"inventory":true}"#,
            r#"{"inventory":1e-300}"#,
            r#"{"selection":["a"]}"#,
            r#"{"selection":{"paths":7}}"#,
        ] {
            assert!(!run(text).counted(), "{text}");
        }
    }

    fn folded(saved: &str, changes: &str) -> Result<Option<Run>, Reason> {
        let mut run = run(saved);
        let whole = run.fold(&read(changes.as_bytes()).unwrap())?;
        Ok(whole.then_some(run))
    }

    #[test]
    fn a_journal_changes_the_run_of_its_own_generation_alone() {
        let saved = r#"{"generation":"g","phase":"applying","run_ref":{"a":1,"b":2},"outcomes":{"x":{},"y":1},"plan":{}}"#;
        let journal = |generation: &str, removed: &str, entries: &str, dropped: &str, replaced: &str| {
            folded(saved, &format!(r#"{{"generation":{generation},"removed":{removed},"entries":{entries},"dropped":{dropped},"replaced":{replaced}}}"#))
        };
        let phase = |run: Result<Option<Run>, Reason>| run.unwrap().unwrap().fields[PHASE].clone();
        for (generation, expected) in [("\"g\"", "applied"), ("\"h\"", "applying"), ("null", "applying")] {
            assert_eq!(phase(journal(generation, "[]", "{}", "{}", r#"{"phase":"applied"}"#)), J::str(expected));
        }
        let run = journal("\"g\"", r#"["plan"]"#, r#"{"run_ref":{"c":3,"a":4},"outcomes":{"x":2}}"#, r#"{"run_ref":["b"],"plan":["z"],"outcomes":["y"]}"#, "{}");
        let run = run.unwrap().unwrap();
        assert_eq!(run.fields[RUN_REF], J::obj([("a", J::Int(4)), ("c", J::Int(3))]));
        assert_eq!((run.odd.iter().collect::<Vec<_>>(), run.counted()), (vec![&"x".to_owned()], false));
        // What is removed first is no mapping any more, and neither is a text.
        assert!(journal("\"g\"", r#"["plan"]"#, r#"{"plan":{}}"#, "{}", "{}").unwrap().is_none());
        assert!(journal("\"g\"", "[]", r#"{"phase":{}}"#, "{}", "{}").unwrap().is_none());
        assert!(journal("\"g\"", "{}", "{}", "{}", "{}").unwrap().is_none());
        assert_eq!(journal("7", "[]", "{}", "{}", "{}").unwrap_err(), Reason::PageUnported);
        assert_eq!(journal("\"g\"", "[[]]", "{}", "{}", "{}").unwrap_err(), Reason::PageUnported);
        assert!(folded(saved, "null").unwrap().is_some() && folded(saved, "[]").unwrap().is_none());
    }

    #[test]
    fn a_path_is_found_among_the_words_of_a_text() {
        let found = |text: &str| names(text, &mut 100).unwrap();
        let told = found("it is already set on Shelf/Oak table.md, Shelf/Elm.md, and [[Shelf/Ash|the ash]] can");
        for path in ["Shelf/Oak table.md", "Shelf/Elm.md", "Shelf/Ash.md"] {
            assert!(told.contains(path), "{path}: {told:?}");
        }
        assert!(found("no page, ../a.md or a.mdx").iter().all(|name| !name.starts_with("..") && name != "a.mdx"));
        assert_eq!(names("a a a a.md", &mut 2), Err(Reason::PageUnported));
    }
}
