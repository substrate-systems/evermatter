//! The owner's page read: MCP `read_page` (`read_memory`) of one stored page, named by its path, its
//! memory ref or its short id, rendered whole from one store snapshot (plan D1).
//!
//! Python is the oracle: `public_tools._read_page` reaches `commands.read_memory_stored`, which
//! resolves the name (`page_names.resolve_page`), reads the page (`get_page`) and names it
//! (`page_names._name_read`). Each port below cites the Python line it follows. Every shape this
//! file cannot decide exactly as Python does refuses with a named reason (plan D3): a refusal is
//! always safe, and a wrong reply never is.
//!
//! The door computes the frame's `state.read` with the worker's own functions
//! (`read_engine_client.read_frame_state`): configuration and constants, never a stage's result.

pub(crate) mod corrections;

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::fs;
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::Instant;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{Map, Value};
use unicode_normalization::UnicodeNormalization;

use crate::backlinks;
use crate::citations::Citations;
use crate::evidence;
use crate::fold;
use crate::held::{self, Root};
use crate::json::J;
use crate::loose::{self, Files, Title, Wanted};
use crate::protocol::{unported, Reason, Record, Reply, Request, Status, Timings};
use crate::read_parts;
use crate::records::Refused;
use crate::sha256;
use crate::shown::{self, Links, Shown};
use crate::silence::{self, Silence};
use crate::skill;
use crate::skill_files::{self, Stored};
use crate::store::{Control, Window, STORE_FILE};
use crate::stored_links;
use crate::units::{self, Units};
use crate::yaml::{self, Mode, Y};

mod ambiguity;
mod formats;
mod missing;
mod names;

/// The shipped note-type pack. The frame names the digest of the pack the worker loaded, so an
/// engine built from another pack refuses (`registry_skew`) rather than typing a page by a stale role.
const NOTE_TYPES_PACK: &str =
    include_str!("../../../src/evermatter/vocabulary/packs/core/note-types.yaml");

/// The note-type roles whose pages a person or an agent writes. A role is a closed attribute value that the
/// note-type registry schema declares (`note_types.SPEC.attributes`); a page with a role that no list here names, or
/// with a type that has none, adds reply fields or windows this port does not render.
const WRITTEN_ROLES: [&str; 2] = ["compiled", "entity"];

/// The roles whose pages keep a recorded text (`note_types.raw`): a read shows it as stored, with its version.
const RAW_ROLES: [&str; 2] = ["source", "evidence"];

/// The entry keys of a served type: the registry fields that change no read
/// (`note_types.SPEC.fields`). An alias is a name that only a write resolves: a read keeps the type that the page
/// states. An entry that sets another (`parent`, `status`, `replaced_by`) refuses.
const INERT_ENTRY_KEYS: [&str; 5] = ["label", "description", "attributes", "guidance", "aliases"];

/// `page_ids.HEAD_CHARS`: a short id is 7 base32 characters, a dot and 4 more (`_ID_PATTERN`).
pub const HEAD_CHARS: usize = 7;
const VERSION_CHARS: usize = 4;

/// The file and the type of a collection's manifest (`structured_collections.MANIFEST_FILENAME`).
const MANIFEST_FILE: &str = "_collection.md";
const MANIFEST_TYPE: &str = "collection";

const NANOS: i64 = 1_000_000_000;

/// The `read` part of a request's `state`, as `read_engine_client.read_frame_state` builds it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    pub(crate) surface: Surface,
    pub(crate) vault: Vault,
    pub(crate) store: StoreNames,
    pub(crate) names: Names,
    links: shown::Rules,
    skills: skill::Rules,
    pub(crate) sources: Sources,
    registry: Registry,
    /// Frontmatter keys that make a read add fields or windows this port does not render.
    refuse_keys: Vec<String>,
    /// Those of them that also change a read of the frontmatter alone.
    refuse_header_keys: Vec<String>,
    reserved: Reserved,
    scan_skip: ScanSkip,
    /// The vocabulary of a read that asks for units. Null in the frame of any other read, and where a registry cannot be
    /// read.
    units: Option<units::Vocabulary>,
    /// None where a registry cannot be read or a page selects its own.
    pub(crate) stored_links: Option<stored_links::Rules>,
    refusals: Refusals,
}

/// The refusals that this read can earn (`read_engine_refusals.page_refusals`). The engine says which one is due.
#[derive(Debug, Default, Deserialize)]
#[serde(deny_unknown_fields, default)]
struct Refusals {
    /// The continuation is none that a page gave.
    continuation: Option<Refused>,
    /// An offset into a page that is shown whole.
    offset: Option<Refused>,
}

/// What a read asks of its page (`public_tools.ReadPage`).
#[derive(Debug, PartialEq, Eq)]
enum Part {
    /// The text, from the offset that the read states: of a long one, the window there.
    Text(Option<usize>),
    /// The text, and beside it all that the page's file holds.
    Raw,
    /// The frontmatter alone.
    Header,
    /// The text, its activity log and its retained revisions.
    History,
    /// The text, and the page's units.
    Units,
    /// The unit at this address alone.
    Unit(String),
    /// The citations after a continuation that is none.
    Junk,
}

/// What a read names.
#[derive(Debug, PartialEq, Eq)]
struct Asked {
    page: String,
    part: Part,
    links: bool,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Surface {
    pub(crate) kind: String,
    /// `capabilities.shows_links_by_title()`.
    pub(crate) links_by_title: bool,
    /// `sensed_model` reports for every page with a body; the port renders no sensing.
    sensing: bool,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Vault {
    pub(crate) root: String,
    pub(crate) managed: String,
    pub(crate) managed_prefix: String,
    pub(crate) store_mode: bool,
    pub(crate) layout: String,
    /// `policy.governance_root`.
    governance: String,
    /// Whether `policy.load` found no policy: the worker's own answer over the folder and the governance store.
    /// The store's file says nothing by existing, because the receipts are in it too.
    policy_empty: bool,
    /// `policy._CONFLICT_MARKERS`, lower-case.
    conflict_markers: Vec<String>,
    access: Access,
    /// The folder of the approval ledgers, which a page read shows and a search does not (`unapproved`).
    approvals: String,
    pub(crate) custody: bool,
    /// Whether the worker's own `held_fs.acquire` succeeds for this vault. When it fails, the approval
    /// ledger reads as unavailable and Python reports an `approval` field the engine does not render.
    pub(crate) held_fs: bool,
    /// `vault.APPEND_ONLY_KB_SUBPATHS`, the folders of captured text.
    append_only: Vec<String>,
    /// `collection_store.ownership.layer_folders()`: vault-relative roots of the collection layers.
    pub(crate) layer_roots: Vec<String>,
}

/// `access.access_config_path`, the file that gives folders their tiers.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Access {
    file: String,
    /// `access.policy_file_stamp` when the worker's own load says that the file hides no page: its other tiers bound
    /// writes alone. Null when there is no file, or when it may hide a page; one that is there then refuses.
    harmless: Option<[i64; 5]>,
}

impl Access {
    /// The file is still the one that the worker loaded, or still absent.
    fn inert(&self) -> Result<(), Reason> {
        let now = match fs::metadata(&self.file) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => None,
            Err(_) => return Err(Reason::Governance),
            Ok(meta) => Some([
                meta.mtime() * 1_000_000_000 + meta.mtime_nsec(),
                meta.ctime() * 1_000_000_000 + meta.ctime_nsec(),
                meta.size() as i64,
                meta.dev() as i64,
                meta.ino() as i64,
            ]),
        };
        if now == self.harmless { Ok(()) } else { Err(Reason::Governance) }
    }
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct StoreNames {
    parser_version_key: String,
    parser_version: i64,
    deferred_index: String,
    visibility_generation_key: String,
    /// `session_emission.custody_mark_file`: the file that holds the worker's mark that it saw pending
    /// custody for this vault, so an empty generation-0 snapshot means custody was lost, not that none
    /// ever existed. The engine reads the mark inside each window. Null when this worker shares no mark.
    custody_mark: Option<String>,
    underived_cap: i64,
    /// `rederive.OWNER_SCHEMA`: the version of the derived rows that the store holds whole.
    pub(crate) owner_schema_key: String,
    /// `rederive.INBOUND_LINKS_OWNER_VERSION`: the first version whose rows hold every page's links.
    pub(crate) link_rows: i64,
    /// `picture_pointers.READ_BUDGET.links`: how many pages one read decides beside its own. The links that a reply shows
    /// have the same bound.
    pub(crate) linking_pages: usize,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Names {
    /// `vault._RESERVED_DEVICE_NAMES`, lower-case.
    device_names: Vec<String>,
    /// `memory_refs.IDENTITY_KEYS`, in the order Python reads them.
    pub identity_keys: Vec<String>,
    /// `evermatter://memory/`.
    pub(crate) ref_prefix: String,
    /// `cli_ops.remediation_for("NOT_FOUND")`, which names the tools of the surface that asked.
    pub(crate) not_found: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Registry {
    /// SHA-256 hex of the shipped note-type pack the worker loaded. A type of the vault's own is in no pack, so its
    /// pages refuse; it changes no shipped type (`note_types.Basis.resolve`).
    note_types: String,
}

/// `reserved_paths`: the exact paths and trees of every internal-state descriptor, lower-case.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Reserved {
    exact: Vec<String>,
    trees: Vec<String>,
}

/// `vault.VAULT_SCAN_SKIP_DIRS` and `VAULT_SCAN_SKIP_DIR_PREFIXES`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct ScanSkip {
    names: Vec<String>,
    prefixes: Vec<String>,
}

impl ScanSkip {
    /// Whether the scan skips a page for the name of a folder on its way. A backslash ends a name too, as in
    /// `vault.in_excluded_scan_dir`.
    fn skips(&self, path: &str) -> bool {
        let is_skipped = |part: &str| {
            self.names.iter().any(|name| name == part) || self.prefixes.iter().any(|start| part.starts_with(start))
        };
        path.split(['/', '\\']).any(is_skipped)
    }
}

/// What the caller named, by the first rule of `page_names.resolve_page` that can take it.
#[derive(Debug, PartialEq, Eq)]
enum Name {
    /// A stored page's vault-relative path, as written.
    Path(String),
    /// The id of a canonical memory ref.
    Ref(String),
    /// A short id's head.
    Head(String),
    /// A title, or the bare file name of a page.
    Bare(Wanted),
    /// A name that no path can have (`missing::no_path`).
    Nowhere,
}

/// A read the engine may serve once its window opens.
pub struct Admitted {
    state: State,
    name: Name,
    page: String,
    part: Part,
    /// Whether the reply says what links to the page and what the page links (`options.links`).
    links: bool,
    /// The files outside the store, listed for a bare name.
    loose: Option<Files>,
    deadline: Instant,
}

/// What a read looks at of the captured Sources.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Sources {
    /// `source_corrections.receipt_root`: a replaced Source has a receipt here, named by its id.
    pub(crate) corrections: String,
    /// The ends of the names of the folders that hold further pages of one original: its parts and its frames.
    pub(crate) parts: String,
    pub(crate) frames: String,
    /// `raw_protection.PREFIX`: the start of the name of a file or a folder that raw protection marks.
    pub(crate) protected_prefix: String,
    /// `preserve._EXTRACTED_HEADING`, the start of the text that a read cuts into windows.
    extracted: String,
    /// `extraction_parts.WINDOW_CHARS`.
    window: usize,
    /// `find_parts.MAX_PASSAGE_CHARS`: a window that ends at a line break shows at least this much.
    passage: usize,
    /// The marks that end the extracted text (`preserve._extraction_end`).
    ends: Vec<String>,
    /// The mark before the words that the extraction withheld.
    withheld: String,
    notes: Notes,
    readings: Readings,
    /// `ocr_facts._OCR_TEXT_PREFIX`: what follows it says whether a picture has text.
    ocr_text: String,
    /// The hosts of the links whose captions and comments a save reads (`link_providers`, the route `media-text`).
    video_hosts: Vec<String>,
}

/// What a window says of the notes behind the text (`commands._notes_beside_window`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Notes {
    /// The most characters that the first window carries of them.
    most: usize,
    cut: String,
    left_out: String,
}

/// The block of a kept picture's readings, and what a read says when it leaves the block out (`media_readings`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Readings {
    open: String,
    close: String,
    note: String,
}

/// A body that is a part of its page, and the fields that say so.
#[derive(Debug, PartialEq)]
struct Cut {
    body: String,
    fields: Vec<(String, J)>,
}

/// What ends the text on pages of an older release, by rules that this port leaves to Python.
const OLD_ENDS: [&str; 2] = ["\n## Artifact\n", "\n## Preserved notes\n"];

impl Sources {
    /// The part of the page that a read shows, or None for all of it.
    fn cut(&self, page: &Page, raw: bool, offset: Option<usize>) -> Result<Option<Cut>, Reason> {
        match raw.then(|| self.window_at(&page.body, offset)).transpose()?.flatten() {
            Some(cut) => Ok(Some(cut)),
            None => self.without_readings(page),
        }
    }

    /// `commands._window_extracted_text`: the window at an offset of a text that is longer than one, or its start.
    fn window_at(&self, body: &str, offset: Option<usize>) -> Result<Option<Cut>, Reason> {
        // Given an offset, Python cuts a transcript by another rule, however short it is. Each of its lines starts so.
        let timed = |line: &&str| {
            let line = line.trim_start_matches(fold::is_space);
            line.strip_prefix('[').is_some_and(|line| line.starts_with(char::is_numeric))
        };
        if offset.is_some() && body.lines().filter(timed).count() > 1 {
            return Err(Reason::PageUnported);
        }
        let Some(heading) = fold::heading_at(body, &self.extracted) else {
            return Ok(None);
        };
        let rest = &body[heading + self.extracted.len()..];
        if rest.chars().count() <= self.window {
            return Ok(None);
        }
        let last = |text: &str, mark: &str| text.rfind(&format!("\n{mark}\n"));
        let end = self.ends.iter().filter_map(|mark| last(rest, mark)).max();
        if end.is_none() && OLD_ENDS.iter().any(|mark| rest.contains(mark)) {
            return Err(Reason::PageUnported);
        }
        let end = end.unwrap_or(rest.len());
        let withheld = last(&rest[..(end + 1).min(rest.len())], &self.withheld);
        let text = py_strip(&rest[..withheld.unwrap_or(end)]);
        if text.chars().count() <= self.window {
            return Ok(None);
        }
        // A window could end inside an origin comment, which the worker would then not know as one.
        if !shown::origins(body).is_empty() {
            return Err(Reason::PageUnported);
        }
        let offset = offset.unwrap_or_default();
        // Python answers an offset past the end with an error.
        let (from, _) = text.char_indices().nth(offset).ok_or(Reason::ArgsUnported)?;
        let left = &text[from..];
        let full = left.char_indices().nth(self.window);
        let mut shown = &left[..full.map_or(left.len(), |(full, _)| full)];
        for mark in ["\n\n", "\n"].into_iter().filter(|_| full.is_some()) {
            if let Some(at) = shown.rfind(mark) {
                if shown[..at + mark.len()].chars().count() >= self.passage {
                    shown = &shown[..at + mark.len()];
                    break;
                }
            }
        }
        let count = |text: &str| text.chars().count() as i64;
        let (next, total) = (offset as i64 + count(shown), count(text));
        let window = J::Obj(vec![
            ("offset".to_owned(), J::Int(offset as i64)),
            ("next_offset".to_owned(), if next < total { J::Int(next) } else { J::Null }),
            ("total_chars".to_owned(), J::Int(total)),
            // A page that names further parts is refused by that key.
            ("part".to_owned(), J::Int(1)),
            ("parts".to_owned(), J::Int(1)),
        ]);
        let mut fields = vec![("body_truncated".to_owned(), J::Bool(true)), ("window".to_owned(), window)];
        fields.extend(self.notes_beside(&rest[end..], offset)?);
        Ok(Some(Cut { body: shown.to_owned(), fields }))
    }

    /// `commands._notes_beside_window`, of the page from the end of its text on.
    fn notes_beside(&self, after: &str, offset: usize) -> Result<Vec<(String, J)>, Reason> {
        let field = |name: &str, text: &str| (name.to_owned(), J::Str(text.to_owned()));
        // The first of the ends is the mark of the notes.
        let marked = self.ends.first().and_then(|mark| after.strip_prefix(&format!("\n{mark}\n")));
        let Some(notes) = marked.map(|notes| notes.trim_start_matches('\n')) else {
            return Ok(Vec::new());
        };
        let notes = py_strip(notes.strip_prefix(OLD_ENDS[1].trim_start_matches('\n')).unwrap_or(notes));
        if notes.is_empty() {
            return Ok(Vec::new());
        }
        if offset > 0 {
            return Ok(vec![field("notes_left_out", &self.notes.left_out)]);
        }
        // `preserve.cut_between_words`.
        let Some((most, next)) = notes.char_indices().nth(self.notes.most) else {
            return Ok(vec![field("notes", notes)]);
        };
        let start = &notes[..most];
        let whole = if fold::is_space(next) { most } else { start.trim_end_matches(|c| !fold::is_space(c)).len() };
        // Python cuts a script without spaces inside its run, by a table that only it holds.
        if !start[whole..].is_ascii() {
            return Err(Reason::PageUnported);
        }
        let kept = py_strip(&start[..whole]);
        Ok(vec![field("notes", if kept.is_empty() { start } else { kept }), field("notes_cut", &self.notes.cut)])
    }

    /// `commands._without_readings`: the page of a kept file without the block of its readings.
    fn without_readings(&self, page: &Page) -> Result<Option<Cut>, Reason> {
        let held = |key: &str| page.frontmatter.get(key).is_some();
        let counted = held("reading_units");
        if !(counted || held("ocr_confidence") || held("media_type")) {
            return Ok(None);
        }
        let head = &page.body[..fold::heading_at(&page.body, &self.extracted).unwrap_or(page.body.len())];
        let Readings { open, close, note } = &self.readings;
        let start = if head.starts_with(open) { Some(0) } else { head.find(&format!("\n{open}")).map(|at| at + 1) };
        let Some(start) = start else {
            // Python looks for a block that the page counts in the text too.
            return if counted { Err(Reason::PageUnported) } else { Ok(None) };
        };
        let typed = matches!(page.frontmatter.get("media_type"), Some(Y::Str(text)) if !text.is_empty());
        // The fence may close right after it opened.
        let from = start + open.len() - 1;
        let (true, Some(at)) = (counted || held("ocr_confidence") || typed, head[from..].find(close)) else {
            return Err(Reason::PageUnported);
        };
        let rest = &page.body[from + at + close.len()..];
        let body = format!("{}{}", &page.body[..start], rest.strip_prefix('\n').unwrap_or(rest));
        Ok(Some(Cut { body, fields: vec![("readings_note".to_owned(), J::str(note))] }))
    }

    /// Whether a read may say what is saved of a video beside its Source (`commands._with_video_parts`). The host
    /// anywhere in the address is enough: Python then decides whether the link names a video.
    fn may_be_video(&self, frontmatter: &Y) -> bool {
        let (Some(Y::Str(kind)), Some(Y::Str(url))) = (frontmatter.get("type"), frontmatter.get("url")) else {
            return false;
        };
        let url: String = url.chars().filter(|c| !c.is_control()).flat_map(char::to_lowercase).collect();
        kind == "source" && self.video_hosts.iter().any(|host| url.contains(host.as_str()))
    }

    /// `ocr_text_available`, which Python adds for a picture whose text was read when the reader says if it found any.
    fn ocr_told(&self, frontmatter: &Y) -> Option<(String, J)> {
        let text = |key: &str| match frontmatter.get(key) {
            Some(Y::Str(text)) => Some(text.as_str()),
            _ => None,
        };
        let untyped = matches!(frontmatter.get("media_type"), None | Some(Y::Null));
        if text("processing_state") != Some("completed") || !(untyped || text("media_type") == Some("image")) {
            return None;
        }
        let (measured, engine) = text("extracted_by")?.strip_prefix(&self.ocr_text)?.split_once(':')?;
        // `ocr_facts._is_image_ocr_engine`.
        let found = matches!(measured, "0" | "1") && engine.split('+').next() == Some("tesseract");
        found.then(|| ("ocr_text_available".to_owned(), J::Bool(measured == "1")))
    }
}

impl State {
    /// No receipt says that another page speaks for the one with `id`.
    fn current(&self, id: &str) -> Result<(), Reason> {
        let replaced = silence::identities(&self.sources.corrections, &self.vault.managed)?.contains(id);
        if replaced { Err(Reason::Replaced) } else { Ok(()) }
    }

    pub(crate) fn parser_version(&self) -> i64 {
        self.store.parser_version
    }

    pub(crate) fn loose_rule(&self) -> loose::Rule<'_> {
        loose::Rule {
            root: Path::new(&self.vault.root),
            managed: self.vault.managed_prefix.trim_end_matches('/'),
            layers: &self.vault.layer_roots,
            skipped: &self.scan_skip.names,
            append_only: &self.vault.append_only,
        }
    }
}

/// Refuse a caller that is not the vault's owner over a connector that reads everything.
pub(crate) fn owner(request: &Request) -> Result<(), Reason> {
    if !request.principal.is_owner {
        return Err(Reason::NotOwner);
    }
    if !request.principal.reads_everything() || request.digests.connector_boundary.is_none() {
        return Err(Reason::ConnectorBoundary);
    }
    Ok(())
}

/// The decisions that a page read, a search and a recall take first: the vault's owner asks, at one of these `doors`.
pub(crate) fn admit_owner(request: &Request, doors: &[&str]) -> Result<State, Reason> {
    owner(request)?;
    let state: State = request
        .state
        .get("read")
        .cloned()
        .and_then(|value| serde_json::from_value(value).ok())
        .ok_or(Reason::BadFrame)?;
    if !doors.contains(&state.surface.kind.as_str()) || state.surface.sensing {
        return Err(Reason::Surface);
    }
    Ok(state)
}

/// The decisions that read no store: who asks, what it asks, and the vault's configuration. They
/// run before the window opens, so a refused read costs no store work.
pub fn admit(request: &Request, deadline: Instant) -> Result<Admitted, Reason> {
    let state = admit_owner(request, &["mcp"])?;
    let Asked { page, part, links } = arguments(&request.args)?;
    if matches!(part, Part::Units | Part::Unit(_)) && state.units.is_none() {
        return Err(Reason::RegistrySkew);
    }
    admit_vault(&state.vault)?;
    if sha256::hex_digest(NOTE_TYPES_PACK.as_bytes()) != state.registry.note_types {
        return Err(Reason::RegistrySkew);
    }
    pack()?;
    governance_inert(&state.vault)?;
    if part == Part::History && request.state.get("history") != Some(&Value::Bool(true)) {
        return Err(Reason::HistoryUnported);
    }
    let name = names::lookup(&page, &state)?;
    let root = Path::new(&state.vault.root);
    // `page_names._named_file`: each path spelling goes first, so a file at one takes the name.
    let mut others = spellings(&page, &state);
    match &name {
        Name::Path(path) => others.truncate(others.iter().position(|other| other == path).unwrap_or(others.len())),
        Name::Ref(_) | Name::Nowhere | Name::Bare(_) => others.clear(),
        Name::Head(_) => {}
    }
    for spelling in others {
        if !root.join(&spelling).is_dir() && present(&root.join(&spelling))? {
            return Err(Reason::NameUnresolved);
        }
    }
    let loose = match &name {
        Name::Bare(_) => Some(Files::list(&state.loose_rule(), deadline)?),
        _ => None,
    };
    Ok(Admitted { state, name, page, part, links, loose, deadline })
}

/// The vault's configuration, for a list of pages that no surface decides: the decisions of `admit` that name no page.
pub(crate) fn settled(request: &Request) -> Result<State, Reason> {
    let state = request.state.get("read").cloned().and_then(|value| serde_json::from_value(value).ok());
    let state: State = state.ok_or(Reason::BadFrame)?;
    admit_vault(&state.vault)?;
    if sha256::hex_digest(NOTE_TYPES_PACK.as_bytes()) != state.registry.note_types {
        return Err(Reason::RegistrySkew);
    }
    governance_inert(&state.vault)?;
    Ok(state)
}

/// Who holds an id: how many pages, and the first of them by path as it is stored.
pub(crate) struct Held {
    pub holders: usize,
    pub page: Option<StoredPage>,
}

pub(crate) struct StoredPage {
    pub path: String,
    pub body: Vec<u8>,
    pub revision: i64,
}

/// The holders of each id in the window's snapshot (`memory_refs.paths_for_ids_read_only`, then `get_page`). A page that
/// a read by its path would refuse is refused here too.
pub(crate) fn held(window: &mut Window, state: &State, ids: &[String]) -> Result<Vec<Held>, Reason> {
    if ids.is_empty() {
        return Ok(Vec::new());
    }
    let control = window.control();
    custody_known(window, state, &control)?;
    let reader = Reader { conn: window.read(Path::new(STORE_FILE))?, control: &control, state };
    reader.parser_current()?;
    reader.backlog_readable()?;
    let stored = |path: String| {
        if !served_path(&path, state) || reader.superseded(&path)? || !reader.stored_frontmatter_lacks(&path, &state.refuse_keys)? {
            return Err(Reason::PageUnported);
        }
        no_symlinks(state, &path)?;
        let row = "SELECT body, revision FROM store_pages WHERE path = ?";
        let row = reader.conn.query_row(row, [&path], |row| Ok((row.get(0)?, row.get(1)?)));
        let (body, revision) = row.map_err(reader.fail(Reason::PageUnported))?;
        Ok(StoredPage { path, body, revision })
    };
    let one = |id: &String| {
        let (owners, _) = reader.owners(id)?;
        Ok(Held { holders: owners.len(), page: owners.into_iter().next().map(stored).transpose()? })
    };
    ids.iter().map(one).collect()
}

/// `read_page`'s arguments (`public_tools.ReadPage`): `page` with its text, with its units (`part`), for its frontmatter
/// alone (`options.frontmatter_only`), for one unit of it (`options.unit_ref`) or with its activity (`part: history`).
/// With its text it can ask for the links too (`options.links`).
/// `part: brief` stays with Python. A brief ranks the topic's pages with an index that the worker holds, and writes what
/// it showed to whom.
fn arguments(args: &Value) -> Result<Asked, Reason> {
    let args = args.as_object().ok_or(Reason::ArgsUnported)?;
    let given = |name: &str| args.get(name).filter(|value| !value.is_null());
    if given("part").and_then(Value::as_str) == Some("history") {
        let page = given("page").and_then(Value::as_str).ok_or(Reason::HistoryUnported)?;
        if given("more").is_some()
            || !args.keys().all(|key| matches!(key.as_str(), "page" | "part" | "more" | "options"))
            || given("options").is_some_and(|options| !options.as_object().is_some_and(Map::is_empty))
        {
            return Err(Reason::HistoryUnported);
        }
        return Ok(Asked { page: page.to_owned(), part: Part::History, links: false });
    }
    if let Some(key) = args.keys().find(|key| !matches!(key.as_str(), "page" | "part" | "more" | "options")) {
        return Err(unported(key));
    }
    let page = given("page").and_then(Value::as_str).ok_or(Reason::ArgsUnported)?;
    if let Some(more) = given("more") {
        // `page_citations._decode` reads a continuation as hexadecimal text, so one with another sign in it is none.
        let junk = more.as_str().is_some_and(|more| more.chars().any(|c| c.is_ascii_graphic() && !c.is_ascii_hexdigit()));
        let alone = given("options").is_none() && given("part").is_none_or(|part| part == "text");
        let asked = Asked { page: page.to_owned(), part: Part::Junk, links: false };
        return if junk && alone { Ok(asked) } else { Err(unported("more")) };
    }
    let mut asked = Part::Text(None);
    let mut links = false;
    if let Some(options) = given("options") {
        let mut options = options.as_object().ok_or(Reason::ArgsUnported)?.clone();
        if let Some(value) = options.remove("links") {
            links = value.as_bool().ok_or_else(|| unported("links"))?;
        }
        for (option, value) in &options {
            asked = match (option.as_str(), value) {
                ("unit_ref", Value::String(reference)) => Part::Unit(reference.to_owned()),
                ("frontmatter_only", Value::Bool(true)) => Part::Header,
                ("include_raw", Value::Bool(true)) => Part::Raw,
                ("frontmatter_only" | "include_raw", Value::Bool(false)) => Part::Text(None),
                ("offset", Value::Number(offset)) => {
                    let offset = offset.as_u64().and_then(|offset| usize::try_from(offset).ok());
                    Part::Text(Some(offset.ok_or(Reason::ArgsUnported)?))
                }
                (name, _) => return Err(unported(name)),
            };
        }
        if options.len() > 1 {
            return Err(unported("options"));
        }
    }
    let part = match (given("part").map(Value::as_str), asked) {
        (None | Some(Some("text")), asked) => asked,
        (Some(Some("units")), Part::Text(None)) => Part::Units,
        // Python shows the one unit, whatever part the read names beside it.
        (Some(Some("units")), Part::Unit(reference)) => Part::Unit(reference),
        (Some(Some("brief")), _) => return Err(unported("brief")),
        (Some(Some("units")), _) => return Err(unported("options")),
        _ => return Err(Reason::ArgsUnported),
    };
    if links && matches!(part, Part::Header | Part::Unit(_)) {
        return Err(unported("links"));
    }
    Ok(Asked { page: page.to_owned(), part, links })
}

fn admit_vault(vault: &Vault) -> Result<(), Reason> {
    if !vault.store_mode {
        return Err(Reason::FileMode);
    }
    if !vault.held_fs {
        return Err(Reason::HeldFs);
    }
    let root = Path::new(&vault.root);
    // The managed folder of a vault in the root layout is the vault's own folder.
    let prefix = vault.managed_prefix.strip_suffix('/').unwrap_or(&vault.managed_prefix);
    let placed = match vault.layout.as_str() {
        "nested" => prefix.is_ascii() && plain_segment(prefix),
        "root" => prefix.is_empty(),
        _ => false,
    };
    if vault.custody
        || !root.is_absolute()
        || !placed
        || Path::new(&vault.managed) != root.join(prefix)
        || !vault.layer_roots.iter().all(|layer| layer.is_ascii())
    {
        return Err(Reason::VaultLayout);
    }
    Ok(())
}

/// Whether anything exists at `path`, by its own metadata: a symlink counts. An unreadable entry refuses.
pub(crate) fn present(path: &Path) -> Result<bool, Reason> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(_) => Err(Reason::VaultLayout),
    }
}

/// The folders of the receipt log (receipts.py:271) and of the curation runs. They decide no read: the policy walk
/// enters neither (policy.py:1043), and lifecycle.py:2166 reads the log only to validate a marker in the tombstone
/// folder, which refuses here.
const RECORDS: [&str; 2] = ["events", "curation"];

/// Governance decides nothing for this vault: the worker's own loader found no policy, the folder holds only
/// plain Markdown notes (the README that `init_vault` writes) and the two records above, so no tombstone, pending
/// mutation or conflict copy exists (policy.py:1252, lifecycle.py:48), and no access file hides a page. The engine
/// reads these entries' metadata only, never their bytes.
pub(crate) fn governance_inert(vault: &Vault) -> Result<(), Reason> {
    if !vault.policy_empty {
        return Err(Reason::Governance);
    }
    let folder = Path::new(&vault.governance);
    match fs::symlink_metadata(folder) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(_) => return Err(Reason::Governance),
        Ok(metadata) if !metadata.file_type().is_dir() => return Err(Reason::Governance),
        Ok(_) => {
            for entry in fs::read_dir(folder).map_err(|_| Reason::Governance)? {
                let entry = entry.map_err(|_| Reason::Governance)?;
                let name = entry.file_name();
                let name = name.to_str().ok_or(Reason::Governance)?;
                // `file_type` does not follow a link, so a link by these names refuses below.
                if RECORDS.contains(&name) && entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                    continue;
                }
                let folded = name.to_lowercase();
                let plain_file = entry.file_type().is_ok_and(|kind| kind.is_file());
                let note = name
                    .strip_suffix(".md")
                    .is_some_and(|stem| !stem.is_empty() && stem.chars().all(name_char));
                if !plain_file
                    || !note
                    || vault
                        .conflict_markers
                        .iter()
                        .any(|marker| folded.contains(marker.as_str()))
                {
                    return Err(Reason::Governance);
                }
            }
        }
    }
    vault.access.inert()
}

/// No approval is kept for the page with `id`, so its reply shows none (`procedure_approval.ledger`). The entries are in a
/// folder of that name, which is looked at on each read. Python decides a page that has one, or a ledger that it cannot
/// open, such as one behind a mount.
fn unapproved(vault: &Vault, id: &str) -> Result<(), Reason> {
    let root = Path::new(&vault.root);
    let ledgers = Path::new(&vault.approvals).strip_prefix(root).ok().and_then(Path::to_str).ok_or(Reason::Approval)?;
    match Root::open(root).map_err(|_| Reason::Approval)?.look(&format!("{ledgers}/{id}")) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        _ => Err(Reason::Approval),
    }
}

/// The characters of the plainest names: ASCII letters, digits, space, `_` and `-`.
fn name_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, ' ' | '_' | '-')
}

/// A folder or file stem this port serves: letters, digits and the marks below, starting with an ASCII letter or
/// digit and not ending with a space (vault.py:740 drops a trailing space, so the name on disk would differ). It has
/// no dot and no mark that a link or a path reads. Python compares names in their NFKC form (`reserved_paths._fold`),
/// so a name with another form refuses.
pub(crate) fn plain_segment(segment: &str) -> bool {
    let letter = |c: char| !c.is_ascii() && c.is_alphanumeric();
    segment.chars().all(|c| name_char(c) || letter(c) || "'(),;&+\u{2013}\u{2014}".contains(c))
        && segment.starts_with(|c: char| c.is_ascii_alphanumeric())
        && !segment.ends_with(' ')
        && segment.nfkc().eq(segment.chars())
}

/// The stem of a page's file: a plain name, or several with a dot between them, as the page of a file that was kept
/// (`scan.pdf.md`). No reserved name pattern matches a page with such a name: each one needs a name that starts with a
/// dot, or that ends otherwise.
fn plain_stem(stem: &str) -> bool {
    stem.split('.').all(|part| !part.is_empty() && !part.ends_with(' ')) && plain_segment(&stem.replace('.', "-"))
}

/// Python's `str.strip()`: `str.isspace` is Rust's `char::is_whitespace` plus U+001C to U+001F.
pub(crate) fn py_strip(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
}

/// Which rule of `page_names.resolve_page` (page_names.py:509) names the page: a canonical ref, a short id, a
/// stored page's path with or without the managed root and the extension, else a title or a bare file name.
fn name_of(page: &str, state: &State) -> Result<Name, Reason> {
    if missing::no_path(page) {
        return Ok(Name::Nowhere);
    }
    if py_strip(page) != page || page.chars().any(char::is_control) {
        return Err(Reason::NameUnresolved);
    }
    if let Some(id) = page.strip_prefix(&state.names.ref_prefix) {
        return if canonical_uuid(id) {
            Ok(Name::Ref(id.to_owned()))
        } else {
            Err(Reason::NameUnresolved)
        };
    }
    if is_short_id(page) {
        return Ok(Name::Head(page[..HEAD_CHARS].to_owned()));
    }
    if page.contains('/') {
        let stored = |path: &String| path.starts_with(&state.vault.managed_prefix) && path.ends_with(".md");
        let served = |path: &String| served_path(path, state) || manifest_path(path, state);
        // Without `.md`, a name with a dot in it is that of the file that the page describes.
        let whole = |path: &String| page.ends_with(".md") || !loose::stem_of(path).contains('.');
        let named = spellings(page, state).into_iter().find(stored).filter(served).filter(whole);
        return named.map(Name::Path).ok_or(Reason::NameUnresolved);
    }
    // A link's own marks (`vault.split_wikilink_target`) make Python look up a part of the name first, and a
    // brace starts the text that it writes for a title that is no string.
    if page.contains(['[', ']', '|', '#', '\\', '{']) {
        return Err(Reason::NameUnresolved);
    }
    let title = fold::title_key(page).ok_or(Reason::NameUnresolved)?;
    // `vault.wikilink_page_key`.
    let stem = py_strip(page.strip_suffix(".md").unwrap_or(page)).to_owned();
    Ok(Name::Bare(Wanted { title, stem }))
}

/// `str(uuid.UUID(value))` == value (memory_refs.py:119): lower-case hex in the 8-4-4-4-12 form.
pub fn canonical_uuid(value: &str) -> bool {
    value.len() == 36
        && value.char_indices().all(|(at, c)| match at {
            8 | 13 | 18 | 23 => c == '-',
            _ => c.is_ascii_digit() || ('a'..='f').contains(&c),
        })
}

/// `page_ids.is_page_id`.
pub fn is_short_id(value: &str) -> bool {
    let base32 = |c: char| c.is_ascii_lowercase() || ('2'..='7').contains(&c);
    value.len() == HEAD_CHARS + 1 + VERSION_CHARS
        && value.char_indices().all(|(at, c)| {
            if at == HEAD_CHARS {
                c == '.'
            } else {
                base32(c)
            }
        })
}

/// `page_names._spellings_by_root` (page_names.py:173): each file a value names as a path.
fn spellings(raw: &str, state: &State) -> Vec<String> {
    let stem = raw.strip_suffix(".md").unwrap_or(raw);
    ["", state.vault.managed_prefix.as_str()]
        .iter()
        .flat_map(|base| [format!("{base}{raw}"), format!("{base}{stem}.md")])
        .collect()
}

/// A path this port reads: a Markdown page below the managed root whose every name is plain, which
/// no reserved name, scan skip or collection layer touches. Python answers such a path
/// from the store row as written (page_names.py:153 `resolve_reference`, reserved_paths.classify_logical).
pub(crate) fn served_path(path: &str, state: &State) -> bool {
    !path.ends_with(MANIFEST_FILE) && plain_path(path, state) && layered(path, state) == Some(false)
}

/// The manifest of a collection: the one page of a collection layer that this port reads.
fn manifest_path(path: &str, state: &State) -> bool {
    path.rsplit('/').next() == Some(MANIFEST_FILE) && plain_path(path, state) && layered(path, state) == Some(true)
}

/// Whether a path is at or below the root of a collection layer (`structured_collections._portable_path_key`). None where
/// the supported Pythons do not agree on a name.
fn layered(path: &str, state: &State) -> Option<bool> {
    let path = fold::label_key(path)?;
    for layer in &state.vault.layer_roots {
        let below = path.strip_prefix(fold::label_key(layer)?.as_str());
        if below.is_some_and(|rest| rest.is_empty() || rest.starts_with('/')) {
            return Some(true);
        }
    }
    Some(false)
}

/// A page that the store holds in a folder which recall leaves out, such as a deleted one, whose names are plain but
/// for the mark in front (`read.walk_member` in Python). It has no units.
pub(crate) fn skipped_path(path: &str, state: &State) -> bool {
    let Some(below) = path.strip_prefix(&state.vault.managed_prefix) else {
        return false;
    };
    let bare: Vec<&str> = below.split('/').map(|name| name.trim_start_matches('_')).collect();
    let bare = format!("{}{}", state.vault.managed_prefix, bare.join("/"));
    below.split('/').any(|name| skipped(name, state)) && served_path(&bare, state) && !reserved(path, below, state)
}

/// Whether the scan of a vault passes over a file or folder of this name.
fn skipped(name: &str, state: &State) -> bool {
    let skip = &state.scan_skip;
    skip.names.iter().any(|other| other == name) || skip.prefixes.iter().any(|prefix| name.starts_with(prefix.as_str()))
}

fn plain_path(path: &str, state: &State) -> bool {
    let Some(below) = path.strip_prefix(&state.vault.managed_prefix) else {
        return false;
    };
    let segments: Vec<&str> = below.split('/').collect();
    let (leaf, folders) = segments.split_last().expect("split yields one item");
    let Some(stem) = leaf.strip_suffix(".md") else {
        return false;
    };
    if !folders.iter().all(|folder| plain_segment(folder)) || !(plain_stem(stem) || *leaf == MANIFEST_FILE) {
        return false;
    }
    if segments.iter().any(|name| skipped(name, state)) {
        return false;
    }
    // A skill has this one spelling of its file name.
    if device_name(leaf, state) || (leaf.eq_ignore_ascii_case(skill::FILE) && *leaf != skill::FILE) {
        return false;
    }
    !reserved(path, below, state)
}

/// Windows reads a device name up to the first dot.
fn device_name(name: &str, state: &State) -> bool {
    state.names.device_names.contains(&name.split('.').next().unwrap_or_default().to_ascii_lowercase())
}

/// Whether Evermatter keeps its own state at `path`, which is `below` the managed root. So does a name that no fold is
/// known for.
fn reserved(path: &str, below: &str, state: &State) -> bool {
    let under = |base: &str, value: &str| {
        value == base || value.strip_prefix(base).is_some_and(|rest| rest.starts_with('/'))
    };
    let (Some(folded_below), Some(folded_path)) = (fold::name_key(below), fold::name_key(path)) else {
        return true;
    };
    state.reserved.exact.iter().chain(&state.reserved.trees).any(|entry| {
        under(entry.as_str(), &folded_below) || under(entry.as_str(), &folded_path)
    })
}

/// A file or folder name below a skill's folder that this port serves. Python lists a conflict copy of a page as a file.
fn plain_file(name: &str, state: &State) -> bool {
    plain_stem(name.trim_start_matches('_')) && !device_name(name, state) && !name.contains(".sync-conflict-")
}

/// No folder on the way to the page is a symlink (the resolver refuses one as an unsafe path).
pub(crate) fn no_symlinks(state: &State, path: &str) -> Result<(), Reason> {
    let mut at = PathBuf::from(&state.vault.root);
    for segment in path.split('/') {
        at.push(segment);
        match fs::symlink_metadata(&at) {
            Ok(metadata) if metadata.file_type().is_symlink() => return Err(Reason::VaultLayout),
            Ok(_) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(_) => return Err(Reason::VaultLayout),
        }
    }
    Ok(())
}

/// The note-type entries of the shipped pack, by key.
fn pack() -> Result<&'static Y, Reason> {
    static PACK: OnceLock<Option<Y>> = OnceLock::new();
    PACK.get_or_init(|| {
        yaml::parse(NOTE_TYPES_PACK, Mode::Pack)
            .ok()
            .and_then(|value| value.get("entries").cloned())
    })
    .as_ref()
    .ok_or(Reason::RegistrySkew)
}

/// Whether the page is raw, for a page type this port renders: none, or a shipped type with a role that it reads
/// and an entry that sets nothing that changes a read. The key is compared as written: Python folds case in some
/// readers and not in others, so any other spelling refuses.
fn raw_type(frontmatter: &Y) -> Result<bool, Reason> {
    Ok(role(frontmatter)?.is_some_and(|role| RAW_ROLES.contains(&role)))
}

/// Whether the page is a captured Source (`note_types.captured_source`), which Evidence is not.
pub(crate) fn captured_source(frontmatter: &Y) -> Result<bool, Reason> {
    Ok(role(frontmatter)? == Some(RAW_ROLES[0]))
}

/// The role of the page's type.
fn role(frontmatter: &Y) -> Result<Option<&'static str>, Reason> {
    let key = match frontmatter.get("type") {
        None | Some(Y::Null) => return Ok(None),
        Some(Y::Str(key)) => key,
        Some(_) => return Err(Reason::PageUnported),
    };
    let Some(Y::Map(entry)) = pack()?.get(key) else {
        return Err(Reason::PageUnported);
    };
    let inert = entry
        .iter()
        .all(|(name, _)| INERT_ENTRY_KEYS.contains(&name.as_str()));
    match frontmatter_role(entry) {
        Some(role) if inert && (WRITTEN_ROLES.contains(&role) || RAW_ROLES.contains(&role)) => Ok(Some(role)),
        _ => Err(Reason::PageUnported),
    }
}

fn frontmatter_role(entry: &[(String, Y)]) -> Option<&str> {
    let attributes = entry.iter().find(|(name, _)| name == "attributes")?;
    match attributes.1.get("role") {
        Some(Y::Str(role)) => Some(role),
        _ => None,
    }
}

/// A page's identity as its bytes hold it (`memory_refs.read_identity`, memory_refs.py:209).
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Identity {
    Missing,
    Valid(String),
}

/// Only canonical spellings are read: a value Python would normalise, or two that disagree, refuse.
pub(crate) fn identity(frontmatter: &Y, keys: &[String]) -> Result<Identity, Reason> {
    let mut held: Option<&str> = None;
    for key in keys {
        match frontmatter.get(key) {
            None | Some(Y::Null) => {}
            Some(Y::Str(value)) if canonical_uuid(value) => {
                if held.is_some_and(|other| other != value.as_str()) {
                    return Err(Reason::PageUnported);
                }
                held = Some(value.as_str());
            }
            Some(_) => return Err(Reason::PageUnported),
        }
    }
    Ok(held.map_or(Identity::Missing, |id| Identity::Valid(id.to_owned())))
}

/// One stored page, parsed as `find_corpus.parse_page` parses it.
pub(crate) struct Page {
    pub(crate) path: String,
    sha256: String,
    mtime: f64,
    revision: i64,
    /// Whether the page has a header. One without it reads as an empty mapping.
    headed: bool,
    /// What the file holds before its body.
    head: String,
    original: Option<String>,
    pub(crate) frontmatter: Y,
    body: String,
}

/// Characters that Python reads differently from a byte-exact reader: newline translation
/// (`markdown_lf`), a byte-order mark, line separators that `str.splitlines` breaks on, and controls.
pub(crate) fn plain_text(text: &str) -> bool {
    !text.chars().any(|c| {
        matches!(c, '\r' | '\u{feff}' | '\u{2028}' | '\u{2029}' | '\u{fffe}' | '\u{ffff}')
            || (c.is_control() && c != '\t' && c != '\n')
    })
}

/// `vault._FM_PATTERN` (vault.py:514) on text with no carriage return or byte-order mark: the
/// shortest frontmatter that a closing `---` line ends. An empty or absent header refuses.
pub(crate) fn split_frontmatter(text: &str) -> Option<(&str, &str)> {
    let after_open = text.strip_prefix("---\n")?;
    let closes = |rest: &str| rest.is_empty() || rest.starts_with('\n');
    if after_open.strip_prefix("---").is_some_and(closes) {
        return None;
    }
    let mut from = 0;
    while let Some(found) = after_open[from..].find("\n---") {
        let at = from + found;
        let rest = &after_open[at + 4..];
        if closes(rest) {
            if at == 0 {
                return None;
            }
            let body = rest.strip_prefix('\n').unwrap_or(rest);
            return Some((&after_open[..at], body.strip_prefix('\n').unwrap_or(body)));
        }
        from = at + 1;
    }
    None
}

impl Page {
    /// A page that says nothing.
    #[cfg(test)]
    pub(crate) fn empty(path: &str) -> Page {
        Page {
            path: path.to_owned(), sha256: String::new(), mtime: 0.0, revision: 1, headed: false, head: String::new(), original: None,
            frontmatter: Y::Map(Vec::new()), body: String::new(),
        }
    }

    fn parse(
        path: String,
        bytes: Vec<u8>,
        sha256: String,
        mtime: f64,
        revision: i64,
        control: &Control,
    ) -> Result<Page, Reason> {
        if sha256::hex_digest(&bytes) != sha256 {
            return Err(Reason::PageUnported);
        }
        let text = String::from_utf8(bytes).map_err(|_| Reason::PageUnported)?;
        let (text, original) = formats::markdown(text)?;
        let split = formats::header(&text);
        let headed = split.is_some();
        let (head, frontmatter, body) = if let Some((header, body)) = split {
            let head = text.strip_suffix(body).ok_or(Reason::PageUnported)?.to_owned();
            let read = if header.trim_matches([' ', '\n']).is_empty() {
                Y::Map(Vec::new())
            } else {
                yaml::parse_while(header, Mode::Frontmatter, &|| !control.late())
                    .map_err(|error| if error == yaml::STOPPED { Reason::Deadline } else { Reason::PageUnported })?
            };
            (head, read, body.to_owned())
        } else {
            (String::new(), Y::Map(Vec::new()), text)
        };
        Ok(Page {
            path,
            sha256,
            mtime,
            revision,
            headed,
            head,
            original,
            frontmatter,
            body,
        })
    }
}

/// `vault.resolve_display_title` (vault.py:1100). `skill` is the name of the skill that the page is.
pub(crate) fn display_title(
    path: &str, skill: Option<&str>, frontmatter: Option<&Y>, body: &str,
) -> Result<String, Reason> {
    match frontmatter.and_then(|frontmatter| frontmatter.get("title")) {
        None | Some(Y::Null) => {}
        Some(Y::Str(title)) => {
            let title = py_strip(title);
            if !title.is_empty() {
                return Ok(title.to_owned());
            }
        }
        // `str()` of a date, number or collection is not text this port renders.
        Some(_) => return Err(Reason::PageUnported),
    }
    if let Some(name) = skill {
        return Ok(name.to_owned());
    }
    // `_H1_PATTERN` (vault.py:140) on the body: the first "# " line with one more character.
    let heading = body
        .split('\n')
        .find(|line| line.len() > 2 && line.starts_with("# "))
        .map(|line| py_strip(&line[2..]))
        .unwrap_or_default();
    if !heading.is_empty() {
        return Ok(heading.to_owned());
    }
    let leaf = path.rsplit('/').next().unwrap_or(path);
    let extension = leaf.len().saturating_sub(3);
    let named = leaf.get(extension..).is_some_and(|end| end.eq_ignore_ascii_case(".md"));
    let stem = if named { &leaf[..extension] } else { leaf }.replace(['-', '_'], " ");
    let stem = py_strip(&stem);
    Ok(if stem.is_empty() { path.to_owned() } else { stem.to_owned() })
}

/// RFC 4648 base32, lower-case, of `raw`, cut to `chars` (`page_ids._base32`).
pub(crate) fn base32(raw: &[u8], chars: usize) -> String {
    const ALPHABET: &[u8; 32] = b"abcdefghijklmnopqrstuvwxyz234567";
    let mut out = String::new();
    let (mut buffer, mut bits) = (0u64, 0u32);
    for &byte in raw {
        buffer = (buffer << 8) | u64::from(byte);
        bits += 8;
        while bits >= 5 {
            bits -= 5;
            out.push(ALPHABET[((buffer >> bits) & 31) as usize] as char);
        }
    }
    if bits > 0 {
        out.push(ALPHABET[((buffer << (5 - bits)) & 31) as usize] as char);
    }
    out.truncate(chars);
    out
}

fn uuid_bytes(id: &str) -> Vec<u8> {
    let hex: String = id.chars().filter(|c| *c != '-').collect();
    (0..hex.len())
        .step_by(2)
        .filter_map(|at| u8::from_str_radix(&hex[at..at + 2], 16).ok())
        .collect()
}

/// `page_ids.id_head` (page_ids.py:46).
pub fn id_head(id: Option<&str>, path: &str) -> String {
    match id {
        Some(id) => base32(&uuid_bytes(id)[..5], HEAD_CHARS),
        None => base32(&sha256::digest(path.as_bytes())[..5], HEAD_CHARS),
    }
}

/// `page_ids.page_id` (page_ids.py:58): the head, a dot, and 4 base32 characters of the content hash.
pub(crate) fn page_id(id: Option<&str>, path: &str, content_hash: &str) -> String {
    let digest: Vec<u8> = (0..6)
        .step_by(2)
        .filter_map(|at| u8::from_str_radix(&content_hash[at..at + 2], 16).ok())
        .collect();
    format!("{}.{}", id_head(id, path), base32(&digest, VERSION_CHARS))
}

/// `page_ids.part_id`: the short id of a part, of its lasting identity and its present version.
pub(crate) fn part_id(identity: &str, version: &str) -> String {
    format!("{}.{}", part_head(identity), base32(&sha256::digest(version.as_bytes())[..3], VERSION_CHARS))
}

/// `page_ids.part_head`: the half of the id that lasts.
pub(crate) fn part_head(identity: &str) -> String {
    base32(&sha256::digest(identity.as_bytes())[..5], HEAD_CHARS)
}

/// The first 8 hex digits an id with this head starts with, and the first string after them
/// (`page_names._owners_for_head`, page_names.py:297, and `memory_refs.store_owners_by_prefix`).
pub fn head_range(head: &str) -> (String, String) {
    let mut value = 0u64;
    for c in format!("{head}a").chars() {
        let digit = match c {
            'a'..='z' => c as u64 - 'a' as u64,
            _ => c as u64 - '2' as u64 + 26,
        };
        value = (value << 5) | digit;
    }
    let leading = format!("{value:010x}")[..8].to_owned();
    let mut end = leading.clone();
    let last = end.pop().expect("eight digits");
    end.push(char::from_u32(last as u32 + 1).expect("a hex digit has a successor"));
    (leading, end)
}

/// Reads inside the window. A failed statement maps to the window's stop reason, else `fallback`.
pub(crate) struct Reader<'a> {
    pub(crate) conn: &'a Connection,
    pub(crate) control: &'a Control,
    pub(crate) state: &'a State,
}

impl Reader<'_> {
    pub(crate) fn fail(&self, fallback: Reason) -> impl Fn(rusqlite::Error) -> Reason + '_ {
        move |_error| self.control.stop_reason().unwrap_or(fallback)
    }

    pub(crate) fn has_table(&self, name: &str) -> Result<bool, Reason> {
        self.conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?)",
                [name],
                |row| row.get(0),
            )
            .map_err(self.fail(Reason::StoreError))
    }

    fn has_column(&self, table: &str, column: &str) -> Result<bool, Reason> {
        self.conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM pragma_table_info(?) WHERE name = ?)",
                [table, column],
                |row| row.get(0),
            )
            .map_err(self.fail(Reason::StoreError))
    }

    /// The derivation backlog is one the port reads: every waiting page records the id it claims
    /// (`derivation.claimants`, vault_store/derivation.py:197), and no more wait than
    /// `UNDERIVED_CAP`, past which Python refuses a read by id.
    pub(crate) fn backlog_readable(&self) -> Result<(), Reason> {
        if !self.has_column("store_derivation_queue", "claim")? {
            return Err(Reason::DerivationBehind);
        }
        let (waiting, unknown): (i64, i64) = self
            .conn
            .query_row(
                "SELECT count(*), count(*) FILTER (WHERE claim IS NULL) \
                 FROM store_derivation_queue WHERE operation = 'derive'",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .map_err(self.fail(Reason::StoreError))?;
        if unknown > 0 || waiting > self.state.store.underived_cap {
            return Err(Reason::DerivationBehind);
        }
        Ok(())
    }

    /// The parser whose rows the worker reads.
    pub(crate) fn parser_version(&self) -> i64 {
        self.state.store.parser_version
    }

    pub(crate) fn parser_current(&self) -> Result<(), Reason> {
        let stored: Option<String> = self
            .conn
            .query_row(
                "SELECT value FROM store_meta WHERE key = ?",
                [&self.state.store.parser_version_key],
                |row| row.get(0),
            )
            .optional()
            .map_err(self.fail(Reason::StoreError))?;
        if stored != Some(self.state.store.parser_version.to_string()) {
            return Err(Reason::RowsOutdated);
        }
        Ok(())
    }

    pub(crate) fn stored(&self, path: &str) -> Result<bool, Reason> {
        self.conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM store_pages WHERE path = ?)",
                [path],
                |row| row.get(0),
            )
            .map_err(self.fail(Reason::StoreError))
    }

    /// The stored pages below a folder, by their path relative to it.
    fn below(&self, folder: &str) -> Result<BTreeMap<String, Stored>, Reason> {
        let prefix = format!("{folder}/");
        let mut pages = self
            .conn
            .prepare("SELECT path, size, revision FROM store_pages WHERE path >= ?1 AND path < ?1 || ?2")
            .map_err(self.fail(Reason::StoreError))?;
        let found = pages
            .query_map([prefix.as_str(), "\u{10ffff}"], |row| {
                Ok((row.get::<_, String>(0)?[prefix.len()..].to_owned(), Stored { size: row.get(1)?, revision: row.get(2)? }))
            })
            .and_then(Iterator::collect)
            .map_err(self.fail(Reason::StoreError));
        found
    }

    fn pending(&self, path: &str) -> Result<bool, Reason> {
        self.conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM store_derivation_queue WHERE path = ? AND operation = 'derive')",
                [path],
                |row| row.get(0),
            )
            .map_err(self.fail(Reason::StoreError))
    }

    pub(crate) fn page(&self, path: &str) -> Result<Option<Page>, Reason> {
        let row = self
            .conn
            .query_row(
                "SELECT body, sha256, mtime_ns, revision FROM store_pages WHERE path = ?",
                [path],
                |row| {
                    Ok((
                        row.get::<_, Vec<u8>>(0)?,
                        row.get::<_, String>(1)?,
                        row.get::<_, i64>(2)?,
                        row.get::<_, i64>(3)?,
                    ))
                },
            )
            .optional()
            .map_err(self.fail(Reason::StoreError))?;
        row.map(|(body, sha256, mtime_ns, revision)| {
            // `StoredPage.mtime` (vault_store/read.py:68): whole seconds plus the nanoseconds over 1e9.
            let (seconds, nanos) = (mtime_ns.div_euclid(NANOS), mtime_ns.rem_euclid(NANOS));
            Page::parse(path.to_owned(), body, sha256, seconds as f64 + nanos as f64 / 1e9, revision, self.control)
        })
        .transpose()
    }

    /// The page at a path that a name led to.
    fn found(&self, path: &str) -> Result<Page, Reason> {
        match manifest_path(path, self.state) {
            true => self.manifest(path),
            false => self.page(path)?.ok_or(Reason::NameUnresolved),
        }
    }

    /// The manifest of a collection, which Python reads from its file: the store keeps its text only as parsed.
    fn manifest(&self, path: &str) -> Result<Page, Reason> {
        let (bytes, mtime, generation) = self.manifest_file(path)?.ok_or(Reason::NameUnresolved)?;
        let sha256 = sha256::hex_digest(&bytes);
        let page = Page::parse(path.to_owned(), bytes, sha256, mtime, generation, self.control)?;
        match page.frontmatter.get("type") {
            Some(Y::Str(kind)) if kind == MANIFEST_TYPE => Ok(page),
            _ => Err(Reason::PageUnported),
        }
    }

    /// A manifest's bytes, their time and its collection's generation. None for a path that is no collection's manifest.
    pub(crate) fn manifest_file(&self, path: &str) -> Result<Option<(Vec<u8>, f64, i64)>, Reason> {
        if !manifest_path(path, self.state) {
            return Ok(None);
        }
        let generation: Option<i64> = self
            .conn
            .query_row("SELECT generation FROM collections WHERE manifest_path = ?", [path], |row| row.get(0))
            .optional()
            .map_err(self.fail(Reason::StoreError))?;
        let Some(generation) = generation else {
            return Ok(None);
        };
        if self.stored(path)? {
            return Err(Reason::PageUnported);
        }
        let file = steady_file(Path::new(&self.state.vault.root), path).ok_or(Reason::NameUnresolved)?;
        Ok(Some((file.0, file.1, generation)))
    }

    /// The id that a waiting page's stored bytes hold, as the drain will derive it; a page the
    /// port cannot parse refuses, since Python would count whatever it holds. A page that the reference scan
    /// skips holds none, whatever its bytes say (`memory_refs.is_scanned_page`).
    fn claimed(&self, path: &str) -> Result<Option<String>, Reason> {
        // The scan also skips two kinds of scratch folder that the frame does not name; the store holds no page there.
        let page = path.starts_with(&self.state.vault.managed_prefix) && crate::derive::inputs::is_markdown(path);
        if !page || self.state.scan_skip.skips(path) {
            return Ok(None);
        }
        match self.page(path)? {
            None => Ok(None),
            Some(page) => match identity(&page.frontmatter, &self.state.names.identity_keys)? {
                Identity::Valid(id) => Ok(Some(id)),
                Identity::Missing => Ok(None),
            },
        }
    }

    /// The pages that hold `id` (`memory_refs._owners_at`, memory_refs.py:2151): each settled row,
    /// and each waiting page whose bytes hold it, whether it has a stale row or a recorded claim.
    /// It also says whether any row or claim named the id at all.
    pub(crate) fn owners(&self, id: &str) -> Result<(BTreeSet<String>, bool), Reason> {
        let mut rows = self
            .conn
            .prepare(
                "SELECT path FROM identities WHERE status = 'valid' AND exomem_id = ? \
                 UNION SELECT path FROM store_derivation_queue WHERE operation = 'derive' AND claim = ?",
            )
            .map_err(self.fail(Reason::StoreError))?;
        let named: Vec<String> = rows
            .query_map([id, id], |row| row.get::<_, String>(0))
            .and_then(Iterator::collect)
            .map_err(self.fail(Reason::StoreError))?;
        let mut owners = BTreeSet::new();
        for path in &named {
            if !self.pending(path)? {
                // A settled page's row: count it only if it still names the id.
                if self.settled_id(path)?.as_deref() == Some(id) {
                    owners.insert(path.clone());
                }
            } else if self.claimed(path)?.as_deref() == Some(id) {
                owners.insert(path.clone());
            }
        }
        Ok((owners, !named.is_empty()))
    }

    /// The pages that hold one of `ids`, each settled one by its row and each waiting one by its bytes.
    pub(crate) fn holding(&self, ids: &BTreeSet<String>) -> Result<BTreeSet<String>, Reason> {
        let listed = serde_json::to_string(ids).map_err(|_| Reason::StoreError)?;
        let mut rows = self
            .conn
            .prepare_cached(
                "WITH ids AS (SELECT value FROM json_each(?)) \
                 SELECT path FROM identities WHERE status = 'valid' AND exomem_id IN ids \
                 UNION SELECT path FROM store_derivation_queue WHERE operation = 'derive' AND claim IN ids",
            )
            .map_err(self.fail(Reason::StoreError))?;
        let named: Vec<String> = rows
            .query_map([listed], |row| row.get(0))
            .and_then(Iterator::collect)
            .map_err(self.fail(Reason::StoreError))?;
        let mut pages = BTreeSet::new();
        for path in named {
            if !self.pending(&path)? || self.claimed(&path)?.is_some_and(|id| ids.contains(&id)) {
                pages.insert(path);
            }
        }
        Ok(pages)
    }

    /// No stored page is at a path that `page` spells: Python would read that page.
    fn unspelled(&self, page: &str) -> Result<(), Reason> {
        for spelling in spellings(page, self.state) {
            if self.stored(&spelling)? {
                return Err(Reason::NameUnresolved);
            }
        }
        Ok(())
    }

    /// Every derived page is in the index of titles.
    fn titles_whole(&self) -> Result<(), Reason> {
        let whole: bool = self
            .conn
            .query_row("SELECT (SELECT count(*) FROM pages) = (SELECT count(*) FROM wikilink_keys)", [], |row| row.get(0))
            .map_err(self.fail(Reason::LinksBehind))?;
        if whole { Ok(()) } else { Err(Reason::LinksBehind) }
    }

    fn paths(&self, sql: &str, key: &str) -> Result<BTreeSet<String>, Reason> {
        let mut rows = self.conn.prepare(sql).map_err(self.fail(Reason::StoreError))?;
        let paths = rows.query_map([key], |row| row.get(0)).and_then(Iterator::collect);
        paths.map_err(self.fail(Reason::StoreError))
    }

    /// The one page whose path has the hash `head`: the short id of a page that holds no id
    /// (`memory_refs.paths_by_path_head`), by a seek of the identity rows and never through the titles.
    fn hashed(&self, head: &str) -> Result<String, Reason> {
        // A store that no writer of this release has opened yet: Python answers it.
        if !self.has_column("identities", "path_head")? {
            return Err(Reason::NameUnresolved);
        }
        // An older release leaves out the head of a row that it writes. The waiting pages are at most
        // `UNDERIVED_CAP` (`backlog_readable`), and the caller reads the id of the page found from its bytes.
        let mut pages = self.paths(
            "SELECT path FROM identities WHERE path_head = ?1 AND status <> 'valid' \
             UNION SELECT path FROM identities WHERE path_head IS NULL AND status <> 'valid' \
             UNION SELECT path FROM store_derivation_queue WHERE operation = 'derive'",
            head,
        )?;
        pages.retain(|path| id_head(None, path) == head);
        match (pages.pop_first(), pages.is_empty()) {
            (Some(path), true) => Ok(path),
            _ => Err(Reason::NameUnresolved),
        }
    }

    /// The one page with the title `page`, else the one with that file name (`page_names.resolve_page`).
    ///
    /// The index holds every page its derivation has reached; a page still waiting is judged by its bytes, as
    /// Python's corpus advances with each save. Any loose file that has the name refuses: Python would answer
    /// that file, or that the name is ambiguous.
    fn named(&self, page: &str, wanted: &Wanted, loose: &Files) -> Result<ambiguity::Match, Reason> {
        if let Some(path) = self.bare_file(page)? {
            return Ok(ambiguity::Match::One(path));
        }
        self.titles_whole()?;
        let listed = |sql: &str, key: &str| self.paths(sql, key);
        let waiting = listed("SELECT path FROM store_derivation_queue WHERE operation = ?", "derive")?;
        let mut titled = listed("SELECT path FROM wikilink_keys WHERE title_key = ?", &wanted.title)?;
        let mut filed = listed("SELECT path FROM wikilink_keys WHERE stem_key = ?", &wanted.stem)?;
        titled.retain(|path| !waiting.contains(path));
        filed.retain(|path| !waiting.contains(path));
        for path in waiting {
            let body: Option<Vec<u8>> = self
                .conn
                .query_row("SELECT body FROM store_pages WHERE path = ?", [&path], |row| row.get(0))
                .optional()
                .map_err(self.fail(Reason::StoreError))?;
            // A page that was deleted waits too, with no bytes.
            let Some(body) = body else { continue };
            match loose::title_of_bytes(&path, &body, &|| !self.control.late())? {
                Title::Key(key) if key == wanted.title => {
                    titled.insert(path.clone());
                }
                Title::Unread if loose::may_hold(&wanted.title, &path, &String::from_utf8_lossy(&body)) => {
                    return Err(Reason::DerivationBehind);
                }
                _ => {}
            }
            if loose::stem_of(&path) == wanted.stem {
                filed.insert(path);
            }
        }
        let shadowed = loose.titled(&wanted.title, &|| !self.control.late())?;
        let by_title = shadowed || !titled.is_empty();
        let (mut found, shadowed) = if by_title { (titled, shadowed) } else { (filed, loose.filed(&wanted.stem)) };
        if found.len() > 1 {
            // A replaced Source often shares its title with its successor, which the name then means.
            let silence = Silence::read(self)?;
            if found.iter().any(|path| !silence.covers(path)) {
                found.retain(|path| !silence.covers(path));
            }
        }
        // A title that ends in `.md` also names the file without it, and Python asks for that one's history first.
        let settled = !by_title || !page.ends_with(".md") || self.no_prior_stem(&wanted.stem)?;
        if shadowed || !settled {
            return Err(Reason::NameUnresolved);
        }
        self.choose(found, page, by_title)
    }

    fn settled_row(&self, path: &str) -> Result<Option<(String, Option<String>)>, Reason> {
        self.conn
            .query_row(
                "SELECT status, exomem_id FROM identities WHERE path = ?",
                [path],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()
            .map_err(self.fail(Reason::StoreError))
    }

    fn settled_id(&self, path: &str) -> Result<Option<String>, Reason> {
        self.conn
            .query_row(
                "SELECT exomem_id FROM identities WHERE path = ? AND status = 'valid'",
                [path],
                |row| row.get(0),
            )
            .optional()
            .map(Option::flatten)
            .map_err(self.fail(Reason::StoreError))
    }

    /// The ids that start with `leading` (`memory_refs.store_owners_by_prefix`, memory_refs.py:2248).
    fn ids_in(&self, leading: &str, end: &str) -> Result<BTreeSet<String>, Reason> {
        let mut statement = self
            .conn
            .prepare(
                "SELECT exomem_id, path FROM identities WHERE status = 'valid' AND exomem_id >= ?1 AND exomem_id < ?2 \
                 UNION SELECT claim, path FROM store_derivation_queue WHERE operation = 'derive' AND claim >= ?1 AND claim < ?2",
            )
            .map_err(self.fail(Reason::StoreError))?;
        let rows: Vec<(String, String)> = statement
            .query_map([leading, end], |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)))
            .and_then(Iterator::collect)
            .map_err(self.fail(Reason::StoreError))?;
        let mut found = BTreeSet::new();
        for (id, path) in rows {
            let held = if self.pending(&path)? {
                self.claimed(&path)?
            } else {
                Some(id)
            };
            if let Some(held) = held.filter(|held| held.starts_with(leading)) {
                found.insert(held);
            }
        }
        Ok(found)
    }

    /// A row of the page's own canonicity that names a superseded revision: Python then serves the
    /// true original's facts (`canonicity.true_original`, vault_store/canonicity.py:325).
    pub(crate) fn superseded(&self, path: &str) -> Result<bool, Reason> {
        if !self.has_table("store_canonicity")? {
            return Ok(false);
        }
        self.conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM store_canonicity WHERE path = ? AND superseded_revision IS NOT NULL)",
                [path],
                |row| row.get(0),
            )
            .map_err(self.fail(Reason::StoreError))
    }

    /// The stored frontmatter (`store_pages.frontmatter_json`), as Python wrote it.
    ///
    /// The store keeps none for a page that opens no header and for a header that it could not read. The first has no
    /// property. The second stays with Python.
    pub(crate) fn stored_frontmatter(&self, path: &str) -> Result<Option<Map<String, Value>>, Reason> {
        let stored: Option<(Option<String>, bool)> = self
            .conn
            .prepare_cached("SELECT frontmatter_json, CAST(substr(body, 1, 3) AS TEXT) = '---' FROM store_pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))).optional())
            .map_err(self.fail(Reason::StoreError))?;
        match stored {
            None => Ok(None),
            Some((None, false)) => Ok(Some(Map::new())),
            Some((None, true)) => Err(Reason::PageUnported),
            Some((Some(text), _)) => match serde_json::from_str(&text) {
                Ok(Value::Object(header)) => Ok(Some(header)),
                _ => Err(Reason::PageUnported),
            },
        }
    }

    /// The stored frontmatter names none of `keys`, which a port refuses.
    pub(crate) fn stored_frontmatter_lacks(&self, path: &str, keys: &[String]) -> Result<bool, Reason> {
        // The column is Python's `json.dumps`, which writes `Infinity` and `NaN`: SQLite reads them as JSON5,
        // where serde_json refuses the row and would refuse every page with a `.inf` value.
        let shape: Option<String> = self
            .conn
            .query_row(
                "SELECT CASE WHEN frontmatter_json IS NULL THEN NULL \
                 WHEN json_valid(frontmatter_json, 2) THEN json_type(frontmatter_json) ELSE 'invalid' END \
                 FROM store_pages WHERE path = ?",
                [path],
                |row| row.get(0),
            )
            .optional()
            .map_err(self.fail(Reason::StoreError))?
            .flatten();
        match shape.as_deref() {
            None => return Ok(true),
            Some("object") => {}
            Some(_) => return Ok(false),
        }
        let mut named = self
            .conn
            .prepare("SELECT j.key FROM store_pages AS p, json_each(p.frontmatter_json) AS j WHERE p.path = ?")
            .map_err(self.fail(Reason::StoreError))?;
        let named = named
            .query_map([path], |row| row.get::<_, String>(0))
            .and_then(|rows| rows.collect::<Result<Vec<_>, _>>())
            .map_err(self.fail(Reason::StoreError))?;
        Ok(!named.iter().any(|key| keys.contains(key)))
    }
}

/// The deferred index still knows which committed writes wait to be shown (pending_recall.py:779). Its generation must
/// have moved at least once. A generation of 0, or no index file yet, leaves the answer to the worker's mark of earlier
/// custody (`_accept_custody_snapshot`), which the engine reads from the mark file.
///
/// A write that waits changes no page read. Python takes the id of its page from the bytes that the page holds now
/// (`memory_refs._settled_projection`), and the reader does the same for each page whose derivation has not run.
fn custody_known(window: &mut Window, state: &State, control: &Control) -> Result<(), Reason> {
    let name = Path::new(&state.store.deferred_index);
    let generation = match window.granted(name) {
        false => Some("0".to_owned()),
        true => window
            .read(name)?
            .query_row(
                "SELECT CAST(value AS TEXT) FROM maintenance_state WHERE key = ?",
                [&state.store.visibility_generation_key],
                |row| row.get(0),
            )
            .optional()
            .map_err(|_| control.stop_reason().unwrap_or(Reason::CustodyUnknown))?,
    };
    match generation.and_then(|value| value.parse::<i64>().ok()) {
        Some(1..) => Ok(()),
        // The mark is read now, inside the window, so a custody the worker sees later is not missed.
        Some(0) if !custody_observed(window, state)? => Ok(()),
        _ => Err(Reason::CustodyUnknown),
    }
}

/// No committed write still waits to be shown by a search or a recall (the pending-recall overlay, pending_recall.py:814).
pub(crate) fn recall_settled(window: &mut Window, state: &State, control: &Control) -> Result<(), Reason> {
    let name = Path::new(&state.store.deferred_index);
    if !window.granted(name) {
        return Err(Reason::PendingWrites);
    }
    custody_known(window, state, control)?;
    let waiting: i64 = window
        .read(name)?
        .query_row("SELECT count(*) FROM pending_recall_rows WHERE state != 'retired'", [], |row| row.get(0))
        .map_err(|_| control.stop_reason().unwrap_or(Reason::PendingWrites))?;
    if waiting == 0 { Ok(()) } else { Err(Reason::PendingWrites) }
}

/// Whether the worker has seen pending custody for this vault. Without a shared mark the engine cannot
/// rule it out, so it says yes and the request is served by Python.
fn custody_observed(window: &Window, state: &State) -> Result<bool, Reason> {
    match &state.store.custody_mark {
        Some(file) => window.custody_marked(Path::new(file)),
        None => Ok(true),
    }
}

/// What the read resolved to.
enum Resolved {
    Page(Page),
    /// `REFERENCE_NOT_FOUND`: no page holds the ref's id, proven on this snapshot.
    MissingRef(String),
}

/// Serve the admitted read inside its window.
pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let state = &admitted.state;
    let control = window.control();
    custody_known(window, state, &control)?;
    let revision = window.commit_seq;
    let conn = window.read(Path::new(STORE_FILE))?;
    let reader = Reader {
        conn,
        control: &control,
        state,
    };
    reader.parser_current()?;
    reader.backlog_readable()?;
    if let Part::Unit(asked) = &admitted.part {
        units::direct(&reader, asked)?;
    }
    let named_page = !matches!(admitted.part, Part::Unit(_) | Part::Junk | Part::History);
    let resolved = match &admitted.name {
        Name::Nowhere if named_page => return missing::refusal(request, &reader, admitted, revision),
        Name::Nowhere => return Err(Reason::NameUnresolved),
        Name::Path(path) => match reader.found(path) {
            Err(Reason::NameUnresolved) if named_page => return missing::refusal(request, &reader, admitted, revision),
            found => Resolved::Page(found?),
        },
        Name::Ref(id) => {
            let (owners, named) = reader.owners(id)?;
            match (owners.len(), named) {
                (1, _) => {
                    let path = owners.into_iter().next().expect("one owner");
                    Resolved::Page(reader.found(&path)?)
                }
                (0, false) => Resolved::MissingRef(id.clone()),
                _ => return Err(Reason::NameUnresolved),
            }
        }
        Name::Bare(wanted) => {
            let files = admitted.loose.as_ref().ok_or(Reason::NameUnresolved)?;
            let path = match reader.named(py_strip(&admitted.page), wanted, files) {
                Err(Reason::NameUnresolved) if named_page => return missing::refusal(request, &reader, admitted, revision),
                Ok(ambiguity::Match::Several(error)) => return Ok(missing::refused(request, error, revision)),
                Ok(ambiguity::Match::One(path)) => path,
                Err(reason) => return Err(reason),
            };
            if !served_path(&path, state) {
                return Err(Reason::PageUnported);
            }
            Resolved::Page(reader.found(&path)?)
        }
        Name::Head(head) => {
            reader.unspelled(&admitted.page)?;
            let (leading, end) = head_range(head);
            let mut paths = BTreeSet::new();
            for id in reader.ids_in(&leading, &end)? {
                if id_head(Some(&id), "") != *head {
                    continue;
                }
                let (owners, _) = reader.owners(&id)?;
                if owners.len() != 1 {
                    return Err(Reason::NameUnresolved);
                }
                paths.extend(owners);
            }
            if let Some(path) = paths.pop_first() {
                if !paths.is_empty() {
                    return Err(Reason::NameUnresolved);
                }
                Resolved::Page(reader.found(&path)?)
            } else {
                let page = reader.found(&reader.hashed(head)?)?;
                // A page that holds an id answers to that id alone.
                if identity(&page.frontmatter, &state.names.identity_keys)? != Identity::Missing {
                    return Err(Reason::NameUnresolved);
                }
                Resolved::Page(page)
            }
        }
    };
    if admitted.part == Part::Junk {
        let refused = state.refusals.continuation.as_ref().ok_or(Reason::ArgsUnported)?;
        return Ok(missing::refused(request, refused.reply(), revision));
    }
    let history = admitted.part == Part::History;
    let page = match resolved {
        Resolved::MissingRef(_) if history => return Err(Reason::NameUnresolved),
        Resolved::MissingRef(id) => return Ok(missing_ref(request, &id, revision)),
        Resolved::Page(page) => page,
    };
    let manifest = manifest_path(&page.path, state);
    if !manifest && !served_path(&page.path, state) {
        return Err(Reason::PageUnported);
    }
    no_symlinks(state, &page.path)?;
    let raw = raw_page(&page, state)?;
    // A read of one unit reads the whole page and says nothing of its text, its file or its video
    // (`commands._read_unit_page`), so what only shapes those does not send it back.
    let one_unit = matches!(admitted.part, Part::Unit(_));
    let (page, correction) = match identity(&page.frontmatter, &state.names.identity_keys)? {
        Identity::Valid(id) if raw && !one_unit => corrections::follow(&reader, page, &id)?,
        Identity::Valid(id) => {
            state.current(&id)?;
            (page, None)
        }
        Identity::Missing => (page, None),
    };
    let held = identity(&page.frontmatter, &state.names.identity_keys)?;
    let header_only = admitted.part == Part::Header;
    if manifest && history {
        return Err(Reason::HistoryUnported);
    }
    if manifest && matches!(admitted.part, Part::Units | Part::Unit(_)) {
        return Err(Reason::PageUnported);
    }
    if !header_only && !one_unit && state.sources.may_be_video(&page.frontmatter) {
        return Err(Reason::PageUnported);
    }
    let whole = admitted.part == Part::Raw;
    let offset = if let Part::Text(offset) = admitted.part { offset } else { None };
    let cut = if header_only || whole || one_unit { None } else { state.sources.cut(&page, raw, offset)? };
    // Python releases the replaced file's own bytes before it follows the correction, so a secret in them refuses the read.
    if correction.is_some() && (whole || history || cut.is_some() || admitted.part == Part::Units) {
        return Err(Reason::Replaced);
    }
    if history && cut.is_some() {
        return Err(Reason::HistoryUnported);
    }
    let windowed = cut.as_ref().is_some_and(|cut| cut.fields.iter().any(|(name, _)| name == "window"));
    // Python answers an offset into a text that it shows whole with an error, once it has read the page.
    let unused = match &cut {
        _ if offset.is_none_or(|offset| offset == 0) => None,
        Some(_) if windowed => None,
        _ => Some(state.refusals.offset.as_ref().ok_or(Reason::ArgsUnported)?),
    };
    let ocr = state.sources.ocr_told(&page.frontmatter);
    // Python lists a page's units from the whole page and after its window (`commands.read_memory_stored`). It leaves
    // a block of readings out later, so the note of that stands after the list, which this port does not write.
    let listed_whole = matches!(admitted.part, Part::Text(_)) || (admitted.part == Part::Units && windowed);
    if cut.is_some() && !listed_whole {
        return Err(Reason::PageUnported);
    }
    let refused = if header_only { &state.refuse_header_keys } else { &state.refuse_keys };
    if refused.iter().any(|key| page.frontmatter.get(key).is_some())
        || reader.superseded(&page.path)?
        || !reader.stored_frontmatter_lacks(&page.path, refused)?
    {
        return Err(Reason::PageUnported);
    }
    let derived = !reader.pending(&page.path)?;
    if derived {
        // A derived page's identity row says what its bytes say (`memory_refs.identity_row`);
        // a row that disagrees means the two readers would name the page differently.
        let expected = match &held {
            Identity::Missing => ("missing", None),
            Identity::Valid(id) => ("valid", Some(id.as_str())),
        };
        let row = reader.settled_row(&page.path)?;
        if row.as_ref().map(|(status, id)| (status.as_str(), id.as_deref())) != Some(expected) {
            return Err(Reason::PageUnported);
        }
    }
    let reference = match held {
        Identity::Missing => None,
        Identity::Valid(id) => {
            // `MemoryRefs._store_refs` (memory_refs.py:900): a derived page's ref needs its id on no
            // other valid row, and a waiting page's ref needs it to be the id's only owner.
            let (owners, _) = reader.owners(&id)?;
            if owners.len() != 1 || !owners.contains(&page.path) || (derived && duplicated(&reader, &id)?) {
                return Err(Reason::PageUnported);
            }
            Some(id)
        }
    };
    let skill = skill_of(&page, state)?;
    if header_only {
        control.stop_reason().map_or(Ok(()), Err)?;
        let mut reply = header(request, &page, skill.as_deref(), reference.as_deref(), ocr, state, revision)?;
        if let Some(correction) = correction {
            correction.finish(&mut reply, &control, true)?;
        }
        return Ok(reply);
    }
    if let Some(id) = &reference {
        unapproved(&state.vault, id)?;
    }
    let memory_ref = memory_ref(reference.as_deref(), state);
    let units = match &state.units {
        Some(vocabulary) if matches!(admitted.part, Part::Units | Part::Unit(_)) => {
            // Python lists the units of a waiting page from its text.
            if !derived {
                return Err(Reason::DerivationBehind);
            }
            let source = units::Source {
                path: &page.path,
                sha256: &page.sha256,
                revision: page.revision,
                body: &page.body,
                parent: memory_ref.clone().unwrap_or_else(|| units::vault_ref(&page.path)),
            };
            Some(Units::read(&reader, vocabulary, source)?)
        }
        _ => None,
    };
    if let (Part::Unit(asked), Some(units)) = (&admitted.part, &units) {
        let (mut fields, found, named) = units.one(&reader, asked, &page.frontmatter)?;
        fields.extend(evidence_version(&page).filter(|_| raw && found));
        return Ok(served(request, &page, memory_ref, fields, named, false, revision));
    }
    // A part of a page says nothing of what cites it (`commands._with_cited_by`).
    let cited = match &reference {
        Some(id) if cut.is_none() => {
            let (cited, records, count) = Citations::page(conn, &control, id, correction.is_some())?;
            // Python finds a cited page in its index of the derived pages, which has a page that was just saved only later.
            if count > 0 && reader.settled_id(&page.path)?.as_deref() != Some(id) {
                return Err(Reason::DerivationBehind);
            }
            Some((cited, records))
        }
        _ => None,
    };
    let (stored_links, others) = stored_links::of(&reader, &page)?;
    // The fields stand as `page_names._name_read` (page_names.py:800) orders them. A raw page keeps the links that it was
    // captured with.
    let titled = state.surface.links_by_title && !raw;
    let body = cut.as_ref().map_or(&page.body, |cut| &cut.body);
    // The units are those of the whole page, also where the body is one window of it.
    let linked_from = if units.is_some() { &page.body } else { body };
    // Only a link asks which Sources are silent.
    let silence =
        if admitted.links || linked_from.contains("[[") { Silence::read(&reader)? } else { Silence::default() };
    let (shown, listed) = shown_text(&reader, admitted, [body, linked_from], titled, units.as_ref(), &silence)?;
    // Python takes the page's own links from its whole stored text, also where the reply shows one window of it.
    let (linked, linking) = if admitted.links {
        let (links, records) =
            backlinks::summary(&reader, &page.path, &state.vault.managed_prefix, &page.body, &silence)?;
        (Some(("links".to_owned(), links)), records)
    } else {
        (None, Vec::new())
    };
    // Python scans the whole file as it is stored, before it shows the links by title. The door scans what stands here.
    let stored = if whole && shown.body != page.body { format!("{}{}", page.head, page.body) } else { String::new() };
    control.stop_reason().map_or(Ok(()), Err)?;
    let named = memory_ref.as_ref().map(|memory_ref| ("ref".to_owned(), J::str(memory_ref)));
    let frontmatter = ("frontmatter".to_owned(), page.frontmatter.to_json());
    let mtime = ("mtime".to_owned(), J::Float(page.mtime));
    let mut fields;
    if let Some(cut) = &cut {
        fields = written_name(&page, skill.as_deref(), reference.as_deref(), state)?;
        fields.extend(stored_links);
        fields.extend([frontmatter, ("body".to_owned(), J::Str(shown.body)), mtime]);
        fields.extend(linked);
        fields.extend(named);
        fields.extend(cut.fields.iter().cloned());
    } else {
        // Python takes the title from the reply, so a heading with a link gives it as shown.
        let title = page.title(skill.as_deref(), &shown.body)?;
        let id = page_id(reference.as_deref(), &page.path, &page.sha256);
        fields = vec![("title".to_owned(), J::Str(title)), ("id".to_owned(), J::Str(id))];
        fields.extend(named);
        // The file with its links shown as in the body, which ends it.
        if whole && page.original.is_some() && shown.body != page.body {
            return Err(Reason::PageUnported);
        }
        let content = whole.then(|| ("content".to_owned(), J::Str(
            page.original.clone().unwrap_or_else(|| format!("{}{}", page.head, shown.body)))));
        fields.push(("path".to_owned(), J::str(&page.path)));
        fields.extend(stored_links);
        fields.extend([
            frontmatter,
            ("body".to_owned(), J::Str(shown.body)),
            ("content_hash".to_owned(), J::str(&page.sha256)),
            mtime,
        ]);
        fields.extend(linked);
        fields.extend(content);
    }
    let mut records = shown.records;
    records.extend(others);
    let known: HashSet<String> = records.iter().map(|record| record.path.clone()).collect();
    records.extend(linking.into_iter().filter(|record| !known.contains(&record.path)));
    // Python binds a history to the page's id. It serves a page without one with no revisions, and then withdraws the
    // version of the evidence with them (`egress.guard_tool_result`).
    let bound = !history || memory_ref.is_some();
    let history = if history {
        let history = read_parts::history(&reader, &page.path, memory_ref.as_deref())?;
        fields.push(("history".to_owned(), history.entries));
        records.extend(history.log);
        history.revisions
    } else {
        None
    };
    if cut.is_none() {
        fields.extend(evidence_version(&page).filter(|_| raw && bound));
    }
    fields.extend(history.map(|revisions| ("revision_history".to_owned(), revisions)));
    fields.extend(listed.map(|units| ("units".to_owned(), units)));
    if let Some((reply, citing)) = cited {
        fields.push(("cited_by".to_owned(), reply));
        records.extend(citing);
    }
    if skill.is_some() {
        skill::starts_on(&state.skills, &page.frontmatter)?;
        let skills = linked_skills(&reader, &page, body, &mut records)?;
        let files = folder_files(&reader, &page, &mut records)?;
        fields.push(("skill".to_owned(), skill::block(&state.skills, Some((skills, files)))));
    }
    fields.extend(ocr);
    let mut reply = served(request, &page, memory_ref, fields, records, false, revision);
    reply.records[0].fragment = stored;
    if let Some(correction) = correction {
        correction.finish(&mut reply, &control, false)?;
    }
    if let Some(refused) = unused {
        (reply.reply, reply.records) = (refused.reply(), Vec::new());
    }
    Ok(reply)
}

/// A file's bytes and `st_mtime`, when nothing changed it while it was read. Python's walk leaves out a file that has
/// another hard link, and opens none across a mount.
pub(crate) fn steady_file(root: &Path, path: &str) -> Option<(Vec<u8>, f64)> {
    let mut file = Root::open(root).ok()?.file(path, libc::O_NONBLOCK).ok()?;
    let before = file.metadata().ok().filter(|meta| meta.is_file() && meta.nlink() == 1)?;
    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes).ok()?;
    let after = file.metadata().ok()?;
    let state = |meta: &fs::Metadata| (meta.size(), meta.mtime(), meta.mtime_nsec(), meta.ctime(), meta.ctime_nsec());
    // CPython's `st_mtime` multiplies by 1e-9 where the stored page's time divides by 1e9.
    (state(&before) == state(&after)).then(|| (bytes, after.mtime() as f64 + 1e-9 * after.mtime_nsec() as f64))
}

/// Whether the page is a captured Source, which a manifest never is.
fn raw_page(page: &Page, state: &State) -> Result<bool, Reason> {
    Ok(!manifest_path(&page.path, state) && raw_type(&page.frontmatter)?)
}

/// The name of the skill that the page is.
fn skill_of(page: &Page, state: &State) -> Result<Option<String>, Reason> {
    if !skill::is_file(&page.path) {
        return Ok(None);
    }
    if !state.loose_rule().authored(&page.path) {
        return Err(Reason::PageUnported);
    }
    skill::name(&page.frontmatter)
}

/// The skills that `body`, what a read shows of a skill, links by their paths, in its order (`skill_block.linked_batch`),
/// and a record of each. Python asks its resolver for a link by title and for a page that is not there.
fn linked_skills(reader: &Reader, page: &Page, body: &str, records: &mut Vec<Record>) -> Result<Vec<J>, Reason> {
    let state = reader.state;
    let targets = shown::targets(body)?;
    let mut links: Vec<&str> = targets.iter().map(String::as_str).collect();
    links.retain(|link| skill::may_be_linked(link));
    let mut seen = BTreeSet::new();
    links.retain(|link| seen.insert(*link));
    if links.len() > state.skills.links {
        return Err(Reason::PageUnported);
    }
    let mut seen = BTreeSet::from([page.path.clone()]);
    let mut skills = Vec::new();
    for link in links {
        let path = if link.ends_with(".md") { link.to_owned() } else { format!("{link}.md") };
        if !path.starts_with(&state.vault.managed_prefix) || !served_path(&path, state) {
            return Err(Reason::PageUnported);
        }
        if !seen.insert(path.clone()) {
            continue;
        }
        no_symlinks(state, &path)?;
        let linked = reader.page(&path)?.ok_or(Reason::PageUnported)?;
        let Some(name) = skill_of(&linked, state)? else {
            continue;
        };
        skill::starts_on(&state.skills, &linked.frontmatter)?;
        let reference = match identity(&linked.frontmatter, &state.names.identity_keys)? {
            Identity::Missing => None,
            Identity::Valid(id) => {
                state.current(&id)?;
                if reader.owners(&id)?.0 != BTreeSet::from([path.clone()]) {
                    return Err(Reason::PageUnported);
                }
                memory_ref(Some(&id), state)
            }
        };
        let reference = reference.unwrap_or_else(|| path.clone());
        skills.push(J::Obj(vec![("name".to_owned(), J::Str(name)), ("ref".to_owned(), J::str(&reference))]));
        records.push(Record { unit: reference, path, revision: linked.revision, fragment: String::new(), whole: false });
    }
    Ok(skills)
}

/// The fields for the files in the folder of a skill, and a record of each, so that the worker decides their release too.
fn folder_files(reader: &Reader, page: &Page, records: &mut Vec<Record>) -> Result<Vec<(String, J)>, Reason> {
    let state = reader.state;
    let folder = page.path.rsplit_once('/').map_or("", |(folder, _)| folder);
    // The managed root holds Evermatter's own files beside the notes.
    let Some(below) = folder.strip_prefix(&state.vault.managed_prefix).filter(|below| !below.is_empty()) else {
        return Err(Reason::PageUnported);
    };
    let head = |path: &str, bytes: usize| {
        let sql = "SELECT substr(body, 1, ?2) FROM store_pages WHERE path = ?1";
        reader.conn.query_row(sql, (path, bytes as i64), |row| row.get(0)).map_err(reader.fail(Reason::StoreError))
    };
    let listed = skill_files::list(
        &state.skills.files, Path::new(&state.vault.root), &page.path, &reader.below(folder)?,
        &|name| plain_file(name, state), &head, &|| reader.control.stop_reason(),
    )?;
    for (path, revision) in listed.files {
        if reserved(&path, &format!("{below}/{}", &path[folder.len() + 1..]), state) {
            return Err(Reason::PageUnported);
        }
        if revision.is_some() {
            let id = if reader.pending(&path)? { reader.claimed(&path)? } else { reader.settled_id(&path)? };
            id.map_or(Ok(()), |id| state.current(&id))?;
        }
        // A file that is no page has no revision of its own.
        let revision = revision.unwrap_or(page.revision);
        records.push(Record { unit: path.clone(), path, revision, fragment: String::new(), whole: false });
    }
    Ok(listed.fields)
}

fn evidence_version(page: &Page) -> Option<(String, J)> {
    evidence::version(&page.frontmatter, &page.body).map(|version| ("evidence_version".to_owned(), J::Str(version)))
}

/// The body, and the units that the read asks for, with their links shown by title where Python shows them, and the
/// linked pages that decided it.
fn shown_text(
    reader: &Reader, admitted: &Admitted, [body, linked_from]: [&str; 2], titled: bool, units: Option<&Units>,
    silence: &Silence,
) -> Result<(Shown, Option<J>), Reason> {
    let state = &admitted.state;
    let listed;
    // `linked_from` holds the body and the text of every unit, so neither has a link where it has none.
    let mut links = if linked_from.contains("[[") {
        let files = match &admitted.loose {
            Some(files) => files,
            None => {
                listed = Files::list(&state.loose_rule(), admitted.deadline)?;
                &listed
            }
        };
        Some(Links::new(reader, &state.links, &state.vault.managed_prefix, files, silence)?)
    } else {
        None
    };
    let mut show = |text: &str| match &mut links {
        Some(links) => links.show(text, titled),
        None => Ok(Shown { body: text.to_owned(), records: Vec::new() }),
    };
    let mut shown = show(body)?;
    let listed = units.map(|units| {
        units.list(reader, |text| {
            let part = show(text)?;
            for record in part.records {
                if !shown.records.contains(&record) {
                    shown.records.push(record);
                }
            }
            Ok(part.body)
        })
    });
    let listed = listed.transpose()?;
    Ok((shown, listed))
}

/// Whether more than one valid row names `id`: Python then admits owners by release
/// (`_unique_admitted_owners`, memory_refs.py:2190), which the port does not decide.
fn duplicated(reader: &Reader, id: &str) -> Result<bool, Reason> {
    reader
        .conn
        .query_row(
            "SELECT count(*) > 1 FROM identities WHERE status = 'valid' AND exomem_id = ?",
            [id],
            |row| row.get(0),
        )
        .map_err(reader.fail(Reason::StoreError))
}

/// The title and the id in a reply that has no content hash. Python names the page there as it does in a write's reply, in
/// place of its path and both from the page's file (`page_names._name_write`): a skill by its name, titled or not.
fn written_name(
    page: &Page, skill: Option<&str>, reference: Option<&str>, state: &State,
) -> Result<Vec<(String, J)>, Reason> {
    if !in_step(&Path::new(&state.vault.root).join(&page.path), &page.sha256) {
        return Err(Reason::DerivationBehind);
    }
    let title = match skill {
        Some(name) => name.to_owned(),
        None => page.title(None, &page.body)?,
    };
    let id = page_id(reference, &page.path, &page.sha256);
    Ok(vec![("title".to_owned(), J::Str(title)), ("id".to_owned(), J::Str(id))])
}

/// The reply to `frontmatter_only`.
fn header(
    request: &Request,
    page: &Page,
    skill: Option<&str>,
    reference: Option<&str>,
    ocr: Option<(String, J)>,
    state: &State,
    revision: Option<i64>,
) -> Result<Reply, Reason> {
    // Python looks for the header in the page's own bytes here, and a lone carriage return ends no line of them.
    if page.original.as_deref().is_some_and(|text| text.replace("\r\n", "").contains('\r')) {
        return Err(Reason::PageUnported);
    }
    let memory_ref = memory_ref(reference, state);
    let mut fields = written_name(page, skill, reference, state)?;
    fields.extend([
        ("frontmatter".to_owned(), page.frontmatter.to_json()),
        ("has_frontmatter".to_owned(), J::Bool(page.headed)),
    ]);
    fields.extend(memory_ref.as_deref().map(|memory_ref| ("ref".to_owned(), J::str(memory_ref))));
    if skill.is_some() {
        skill::starts_on(&state.skills, &page.frontmatter)?;
        fields.push(("skill".to_owned(), skill::block(&state.skills, None)));
    }
    fields.extend(ocr);
    Ok(served(request, page, memory_ref, fields, Vec::new(), true, revision))
}

/// The page's file holds the bytes that the store holds. The store writes it a moment after it saves the page.
fn in_step(file: &Path, sha256: &str) -> bool {
    held::plain(file).is_ok_and(|bytes| bytes.is_some_and(|bytes| sha256::hex_digest(&bytes) == sha256))
}

fn memory_ref(reference: Option<&str>, state: &State) -> Option<String> {
    reference.map(|id| format!("{}{id}", state.names.ref_prefix))
}

/// The reply with what the door does for it: the release of the page and of `others`, and what Python logs.
fn served(
    request: &Request,
    page: &Page,
    memory_ref: Option<String>,
    fields: Vec<(String, J)>,
    others: Vec<Record>,
    header_only: bool,
    revision: Option<i64>,
) -> Reply {
    let mut records = vec![Record {
        path: page.path.clone(),
        unit: memory_ref.unwrap_or_else(|| page.path.clone()),
        revision: page.revision,
        fragment: String::new(),
        whole: false,
    }];
    records.extend(others);
    let include_history = fields.iter().any(|(name, _)| name == "history");
    let mut intents = read_intents(&page.path, header_only, include_history);
    if include_history {
        // The revisions read the page once more (`compiled_history.read`).
        intents.extend(read_intents(&page.path, false, false));
    }
    Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply: J::Obj(fields),
        records,
        intents,
        revision,
        timings: Timings::default(),
    }
}

fn read_intents(path: &str, header_only: bool, include_history: bool) -> Vec<J> {
    vec![
        // `query_log.log_get_call` and `working_set_heat.note_selection`.
        J::obj([
            ("kind", J::str("query_log")),
            ("tool", J::str("get")),
            ("read_path", J::str(path)),
            ("frontmatter_only", J::Bool(header_only)),
            ("include_history", J::Bool(include_history)),
        ]),
        J::obj([
            ("kind", J::str("heat")),
            ("paths", J::Arr(vec![J::str(path)])),
            ("reason", J::str("read")),
        ]),
    ]
}

/// The refusal Python answers for a ref no page holds: `memory_refs.ReferenceError`
/// (memory_refs.py:2070) as the public error renders it. The parity test reads the oracle's text,
/// so a change on either side fails it.
fn missing_ref(request: &Request, id: &str, revision: Option<i64>) -> Reply {
    Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply: J::obj([(
            "error",
            J::obj([
                ("code", J::str("REFERENCE_NOT_FOUND")),
                (
                    "message",
                    J::Str(format!(
                        "Memory id not found: {id}. Nothing was read or changed."
                    )),
                ),
            ]),
        )]),
        records: Vec::new(),
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use std::time::Duration;

    use super::*;

    /// Catches an engine that refuses every read once the vault holds a receipt, a curation run or an access file, and
    /// one that reads on beside a policy, a tombstone, a link in the place of a record, or an access file that hides
    /// a page or changed after the worker loaded it.
    #[test]
    fn only_what_decides_no_read_leaves_governance_inert() {
        let folder = std::env::temp_dir().join(format!("evermatter-governance-{}", std::process::id()));
        let mut vault = state().vault;
        vault.governance = folder.to_str().unwrap().to_owned();
        for record in RECORDS {
            fs::create_dir_all(folder.join(record).join("instance")).unwrap();
        }
        fs::write(folder.join("README.md"), "").unwrap();
        assert_eq!(governance_inert(&vault), Ok(()));
        vault.policy_empty = false;
        assert_eq!(governance_inert(&vault), Err(Reason::Governance), "a policy in the store");
        vault.policy_empty = true;
        for other in ["Events", "deletion-tombstones", "archives", "policies"] {
            fs::create_dir(folder.join(other)).unwrap();
            assert_eq!(governance_inert(&vault), Err(Reason::Governance), "{other}");
            fs::remove_dir(folder.join(other)).unwrap();
        }
        fs::remove_dir_all(folder.join("events")).unwrap();
        std::os::unix::fs::symlink("/", folder.join("events")).unwrap();
        assert_eq!(governance_inert(&vault), Err(Reason::Governance), "a link");
        fs::remove_file(folder.join("events")).unwrap();

        let tiers = folder.with_extension("yaml");
        fs::write(&tiers, "readonly: [Archive]").unwrap();
        vault.access.file = tiers.to_str().unwrap().to_owned();
        assert_eq!(governance_inert(&vault), Err(Reason::Governance), "the worker vouches for no access file");
        let meta = fs::metadata(&tiers).unwrap();
        let nanos = |seconds: i64, rest: i64| seconds * 1_000_000_000 + rest;
        let stamp = [
            nanos(meta.mtime(), meta.mtime_nsec()),
            nanos(meta.ctime(), meta.ctime_nsec()),
            meta.size() as i64,
            meta.dev() as i64,
            meta.ino() as i64,
        ];
        vault.access.harmless = Some(stamp);
        assert_eq!(governance_inert(&vault), Ok(()));
        fs::write(&tiers, "excluded: [Archive]").unwrap();
        vault.access.harmless = Some([stamp[0], stamp[1] - 1, stamp[2], stamp[3], stamp[4]]);
        assert_eq!(governance_inert(&vault), Err(Reason::Governance), "another file than the worker loaded");
        fs::remove_file(&tiers).unwrap();
        fs::remove_dir_all(&folder).unwrap();
    }

    /// Catches an engine that opens the id of a page without a stored id only once the titles are whole: the title
    /// index here lacks a page. Also one that takes a page with an id, or an unknown head, for the page asked for.
    #[test]
    fn a_path_hash_names_its_page_while_the_titles_are_behind() {
        let conn = Connection::open_in_memory().unwrap();
        let (state, control) = (state(), Control::until(Instant::now() + Duration::from_secs(60)));
        let reader = Reader { conn: &conn, control: &control, state: &state };
        conn.execute_batch(
            "CREATE TABLE pages(path); INSERT INTO pages VALUES ('Quay.md'), ('Pier.md');\
             CREATE TABLE wikilink_keys(path, title_key, stem_key);\
             CREATE TABLE store_derivation_queue(path, operation, claim);\
             INSERT INTO store_derivation_queue VALUES ('Buoy.md', 'derive', '');\
             CREATE TABLE identities(path, exomem_id, status);",
        )
        .unwrap();
        let hashed = |path| reader.hashed(&id_head(None, path));
        assert_eq!(hashed("Quay.md"), Err(Reason::NameUnresolved), "a store that no current writer has opened");
        conn.execute_batch("ALTER TABLE identities ADD COLUMN path_head").unwrap();
        for (path, status, head) in [
            ("Quay.md", "missing", Some(id_head(None, "Quay.md"))),
            ("Pier.md", "missing", None),
            ("Mole.md", "valid", Some(id_head(None, "Mole.md"))),
            ("New berth.md", "missing", Some(id_head(None, "Old berth.md"))),
        ] {
            conn.execute("INSERT INTO identities(path, status, path_head) VALUES (?, ?, ?)", (path, status, head)).unwrap();
        }
        assert_eq!(hashed("Quay.md"), Ok("Quay.md".into()));
        assert_eq!(hashed("Pier.md"), Ok("Pier.md".into()), "a row that an older release wrote");
        assert_eq!(hashed("Buoy.md"), Ok("Buoy.md".into()), "a page that waits for its rows");
        assert_eq!(hashed("Mole.md"), Err(Reason::NameUnresolved), "a page with an id of its own");
        assert_eq!(hashed("Reef.md"), Err(Reason::NameUnresolved), "no row, so Python looks further");
        assert_eq!(hashed("Old berth.md"), Err(Reason::NameUnresolved), "a row that an older release moved");
    }

    /// Catches an engine that does not look for the links of a unit whose links Python shows, or of which Python says
    /// that it cannot tell.
    #[test]
    fn a_unit_that_may_have_a_stored_link_is_looked_up() {
        let conn = Connection::open_in_memory().unwrap();
        let (state, control) = (state(), Control::until(Instant::now() + Duration::from_secs(60)));
        let reader = Reader { conn: &conn, control: &control, state: &state };
        let source = units::Source { path: "Quay.md", sha256: "now", revision: 1, body: "", parent: String::new() };
        let look = |name| units::unlinked(&reader, &source, name);
        assert_eq!(look(None), Err(Reason::UnitLinks), "a store that keeps no links");
        conn.execute_batch(
            "CREATE TABLE store_unit_ids(id, parent_path, parent_ref, anchor);\
             CREATE TABLE store_relationships(id, source_unit_id, retired_revision);\
             CREATE TABLE graph_nodes(node_key, metadata);\
             INSERT INTO store_unit_ids VALUES('1', 'Quay.md', NULL, 'linked'), ('2', 'Quay.md', NULL, 'retired');\
             INSERT INTO store_unit_ids VALUES('3', 'Pier.md', NULL, 'free');\
             INSERT INTO store_relationships VALUES('a', '1', NULL), ('b', '1', 4), ('c', '2', 4), ('d', '3', NULL);",
        )
        .unwrap();
        assert_eq!(look(Some("retired")), Err(Reason::UnitLinks), "a page that the graph does not have");
        for (hash, parser, complete, retired) in [
            ("now", 17, true, Ok(())),
            ("before", 17, true, Err(Reason::UnitLinks)),
            ("now", 16, true, Err(Reason::UnitLinks)),
            ("now", 17, false, Err(Reason::UnitLinks)),
        ] {
            let row = serde_json::json!({"structural": {
                "parent_source_hash": hash, "parser_version": parser, "structural_complete": complete}});
            conn.execute("DELETE FROM graph_nodes", []).unwrap();
            conn.execute("INSERT INTO graph_nodes VALUES('file:Quay.md', ?)", [row.to_string()]).unwrap();
            assert_eq!(look(Some("retired")), retired, "{row}");
            assert_eq!(look(Some("linked")), Err(Reason::UnitLinks), "{row}");
            assert_eq!((look(Some("free")), look(None)), (Ok(()), Ok(())), "{row}");
        }
    }

    pub(crate) fn state() -> State {
        serde_json::from_value(serde_json::json!({
            "surface": {"kind": "mcp", "links_by_title": false, "sensing": false},
            "vault": {
                "root": "/v", "managed": "/v/Knowledge Base", "managed_prefix": "Knowledge Base/",
                "store_mode": true, "layout": "nested", "governance": "/v/Knowledge Base/_Governance",
                "policy_empty": true,
                "conflict_markers": [".sync-conflict-"],
                "access": {"file": "/v/Knowledge Base/_access.yaml", "harmless": null},
                "approvals": "/v/Knowledge Base/_Approvals", "custody": false, "held_fs": true,
                "append_only": ["Sources"],
                "layer_roots": ["Knowledge Base/Records", "Knowledge Base/Masse"],
            },
            "store": {
                "parser_version_key": "vault_store_parser_version", "parser_version": 17,
                "deferred_index": ".deferred-index.sqlite",
                "visibility_generation_key": "pending_visibility_generation:v1", "custody_mark": null,
                "underived_cap": 256, "owner_schema_key": "vault_store_owner_schema", "link_rows": 1,
                "linking_pages": 200,
            },
            "names": {
                "device_names": ["con", "nul"], "identity_keys": ["exomem_id", "evermatter_id"],
                "ref_prefix": "evermatter://memory/", "not_found": "Check the path.",
            },
            "links": {"title_refused": ["#", "/"], "picture": "image", "budget": 200},
            "sources": {"corrections": "/none", "parts": ".parts", "frames": ".frames", "protected_prefix": "__raw__",
                        "extracted": "## Extracted text", "window": 5, "passage": 3,
                        "ends": ["<!-- notes -->", "<!-- artifact -->"], "withheld": "<!-- low -->",
                        "notes": {"most": 6, "cut": "Cut.", "left_out": "Has notes."},
                        "readings": {"open": "## Readings\n\n```json\n", "close": "\n```\n", "note": "Left out."},
                        "ocr_text": "ocr-v1:", "video_hosts": ["films.example"]},
            "skills": {"follow": "Follow it.", "mode": "default", "mode_change": "Set a key.", "mode_keys": ["status"],
                       "links": 20, "files": {"listed": 50, "scanned": 1000, "sniffed": 8192, "relations": ".rel"}},
            "registry": {"note_types": ""},
            "refuse_keys": ["media_type"], "refuse_header_keys": [],
            "reserved": {"exact": ["collections.sqlite"], "trees": ["face-deletion"]},
            "scan_skip": {"names": ["_trash"], "prefixes": [".exomem-batch-"]},
            "refusals": {},
        }))
        .unwrap()
    }

    /// Catches a waiting copy whose id counts although Python leaves it out.
    #[test]
    fn the_scan_skips_a_folder_that_a_backslash_ends() {
        let skip = state().scan_skip;
        for path in ["a/_trash/b.md", "a\\_trash\\b.md", "a\\_trash/b.md", "a\\.exomem-batch-1\\b.md"] {
            assert!(skip.skips(path), "{path}");
        }
        for path in ["a/trash/b.md", "a/x_trash/b.md", "a\\b.md", "a/_trash.md"] {
            assert!(!skip.skips(path), "{path}");
        }
    }

    #[test]
    fn a_vault_whose_held_filesystem_is_unavailable_is_refused_by_name() {
        let mut state = state();
        assert_eq!(admit_vault(&state.vault), Ok(()));
        state.vault.held_fs = false;
        assert_eq!(admit_vault(&state.vault), Err(Reason::HeldFs));
    }

    /// Catches a vault whose pages are looked up below another folder than the one that Python reads.
    #[test]
    fn a_vault_is_read_where_its_layout_puts_the_pages() {
        for (layout, prefix, managed, admitted) in [
            ("nested", "Knowledge Base/", "/v/Knowledge Base", true),
            ("root", "", "/v", true),
            ("root", "Knowledge Base/", "/v/Knowledge Base", false),
            ("root", "", "/v/Knowledge Base", false),
            ("nested", "", "/v", false),
            ("nested", "Knowledge Base/", "/v", false),
            ("nested", ".kept/", "/v/.kept", false),
            ("unmanaged", "", "/v", false),
        ] {
            let mut vault = state().vault;
            (vault.layout, vault.managed_prefix, vault.managed) = (layout.into(), prefix.into(), managed.into());
            assert_eq!(admit_vault(&vault).is_ok(), admitted, "{layout} {prefix} {managed}");
        }
    }

    /// Catches a path of the root layout that is looked up in the folder of the nested one, and a folder that lies outside
    /// the managed root there.
    #[test]
    fn a_path_in_a_vault_without_a_managed_folder_is_the_stored_one() {
        let mut state = state();
        (state.vault.managed_prefix, state.vault.layer_roots) = (String::new(), vec!["Records".into()]);
        for spelled in ["Insights/Retry policy.md", "Insights/Retry policy"] {
            assert_eq!(name_of(spelled, &state), Ok(Name::Path("Insights/Retry policy.md".into())), "{spelled}");
        }
        for refused in ["_Imports/a/quay.md", ".kept/quay.md", "Records/Tides/r-1.md", "_trash/quay.md", "Face-Deletion/a.md"] {
            assert_eq!(name_of(refused, &state), Err(Reason::NameUnresolved), "{refused}");
        }
    }

    #[test]
    fn only_a_stated_option_changes_what_a_read_shows() {
        let read = |args: Value| arguments(&args);
        let plain = |part| Asked { page: "a".to_owned(), part, links: false };
        for (options, part) in [
            (serde_json::json!(null), Part::Text(None)),
            (serde_json::json!({}), Part::Text(None)),
            (serde_json::json!({"frontmatter_only": false}), Part::Text(None)),
            (serde_json::json!({"frontmatter_only": true}), Part::Header),
            (serde_json::json!({"include_raw": false}), Part::Text(None)),
            (serde_json::json!({"include_raw": true}), Part::Raw),
            (serde_json::json!({"offset": 0}), Part::Text(Some(0))),
            (serde_json::json!({"offset": 40}), Part::Text(Some(40))),
        ] {
            assert_eq!(read(serde_json::json!({"page": "a", "options": options})), Ok(plain(part)));
        }
        for (options, part) in [
            (serde_json::json!({"links": true}), Part::Text(None)),
            (serde_json::json!({"links": true, "include_raw": true}), Part::Raw),
            (serde_json::json!({"links": true, "offset": 40}), Part::Text(Some(40))),
        ] {
            let asked = read(serde_json::json!({"page": "a", "options": options}));
            assert_eq!(asked, Ok(Asked { links: true, ..plain(part) }));
        }
        for (options, reason) in [
            (serde_json::json!({"include_raw": true, "frontmatter_only": false}), "args_unported_options"),
            (serde_json::json!({"frontmatter_only": "true"}), "args_unported"),
            (serde_json::json!({"frontmatter_only": true, "links": true}), "args_unported_links"),
            (serde_json::json!({"unit_ref": "u", "links": true}), "args_unported_links"),
            (serde_json::json!({"links": 1}), "args_unported_links"),
            (serde_json::json!({"for_edit": true}), "args_unported"),
            (serde_json::json!({"offset": -1}), "args_unported"),
            (serde_json::json!({"offset": 1.0}), "args_unported"),
            (serde_json::json!({"offset": true}), "args_unported"),
            (serde_json::json!("frontmatter_only"), "args_unported"),
        ] {
            let refused = read(serde_json::json!({"page": "a", "options": options})).unwrap_err();
            assert_eq!(refused.as_str(), reason, "{options}");
        }
        for (options, part) in [
            (serde_json::json!({}), Ok(Part::Units)),
            (serde_json::json!({"frontmatter_only": false}), Ok(Part::Units)),
            (serde_json::json!({"unit_ref": "u"}), Ok(Part::Unit("u".into()))),
            (serde_json::json!({"frontmatter_only": true}), Err(unported("options"))),
            (serde_json::json!({"include_raw": true}), Err(unported("options"))),
            (serde_json::json!({"offset": 0}), Err(unported("options"))),
        ] {
            let asked = read(serde_json::json!({"page": "a", "part": "units", "options": options}));
            assert_eq!(asked, part.map(plain));
        }
    }

    /// Catches a page's own continuation that the engine calls none, and a read of something else that it takes for one.
    #[test]
    fn a_continuation_is_junk_only_with_a_sign_that_no_page_writes() {
        for (more, part, junk) in [
            ("not-a-token", serde_json::json!(null), true),
            ("xx", serde_json::json!("text"), true),
            ("5b22xx", serde_json::json!("units"), false),
            ("5B 22", serde_json::json!(null), false),
            ("", serde_json::json!(null), false),
            ("5b22\u{fc}", serde_json::json!(null), false),
        ] {
            let asked = arguments(&serde_json::json!({"page": "a", "part": part, "more": more}));
            let expected = Asked { page: "a".to_owned(), part: Part::Junk, links: false };
            assert_eq!(asked, if junk { Ok(expected) } else { Err(unported("more")) }, "{more} {part}");
        }
        let history = serde_json::json!({"page": "a", "part": "history", "more": "xx"});
        assert_eq!(arguments(&history), Err(Reason::HistoryUnported));
        let options = serde_json::json!({"page": "a", "more": "xx", "options": {}});
        assert_eq!(arguments(&options), Err(unported("more")));
    }

    /// `/proc` is a mount on each Linux system, so this needs no right to make one.
    #[test]
    #[cfg(target_os = "linux")]
    fn a_manifest_and_a_ledger_behind_a_mount_are_left_to_python() {
        assert!(steady_file(Path::new("/proc"), "version").is_some());
        assert!(steady_file(Path::new("/"), "proc/version").is_none());
        let mut vault = state().vault;
        (vault.root, vault.approvals) = ("/proc".into(), "/proc/no-ledger".into());
        assert_eq!(unapproved(&vault, "none"), Ok(()));
        vault.root = "/".into();
        assert_eq!(unapproved(&vault, "none"), Err(Reason::Approval));
    }

    /// Catches a frontmatter reply with the new version's id while Python still takes the id from the old file.
    #[test]
    fn a_page_is_in_step_only_while_its_file_holds_the_stored_bytes() {
        let file = std::env::temp_dir().join(format!("evermatter-in-step-{}.md", std::process::id()));
        fs::write(&file, "# Tides\n").unwrap();
        assert!(in_step(&file, &sha256::hex_digest(b"# Tides\n")));
        assert!(!in_step(&file, &sha256::hex_digest(b"# Tides, corrected\n")));
        let link = file.with_extension("link");
        std::os::unix::fs::symlink(&file, &link).unwrap();
        assert!(!in_step(&link, &sha256::hex_digest(b"# Tides\n")), "a link");
        fs::remove_file(&link).unwrap();
        fs::remove_file(&file).unwrap();
        assert!(!in_step(&file, &sha256::hex_digest(b"# Tides\n")), "no file");
    }

    #[test]
    fn a_name_is_a_canonical_ref_a_short_id_or_a_plain_stored_path() {
        let state = state();
        let id = "181aed12-961a-4507-a291-5121428bc89e";
        assert_eq!(
            name_of(&format!("evermatter://memory/{id}"), &state),
            Ok(Name::Ref(id.into()))
        );
        assert_eq!(name_of("dano2eu.u6yb", &state), Ok(Name::Head("dano2eu".into())));
        let path = "Knowledge Base/Notes/Insights/Retry policy.md";
        assert_eq!(name_of(path, &state), Ok(Name::Path(path.into())));
        for spelled in ["Notes/Insights/Retry policy.md", "Notes/Insights/Retry policy", path.trim_end_matches(".md")] {
            assert_eq!(name_of(spelled, &state), Ok(Name::Path(path.into())));
        }
        // Catches a title's usual marks sending every read of its page to Python.
        let marked = "Knowledge Base/Notes/Caf\u{e9} \u{2014} it's (now) open, a & b; c + d.md";
        assert_eq!(name_of(marked, &state), Ok(Name::Path(marked.into())));
        // Catches a page that describes a file being left to Python for the dot in its name, and the file taken for it.
        let kept = "Knowledge Base/Evidence/Harbour/scan.v2.pdf.md";
        assert_eq!(name_of(kept, &state), Ok(Name::Path(kept.into())));
        assert_eq!(name_of("Evidence/Harbour/scan.v2.pdf.md", &state), Ok(Name::Path(kept.into())));
        for refused in [
            "Evidence/Harbour/scan.v2.pdf",
            "Knowledge Base/Notes/v1..2.md",
            "Knowledge Base/Notes/.v1.md",
            "Knowledge Base/Notes/v1..md",
            "Knowledge Base/Notes/v1 .2.md",
            "Knowledge Base/Notes.d/a.md",
            "Knowledge Base/Notes/con.pdf.md",
            "Retry policy#Limits",
            "[[Retry policy]]",
            " Knowledge Base/Notes/a.md",
            "Knowledge Base/Notes/a.MD",
            "Knowledge Base/Notes /a.md",
            "Knowledge Base/Notes/a .md",
            "Knowledge Base/_Schema/a.md",
            "Knowledge Base/Notes/Cafe\u{301}.md",
            "Knowledge Base/Notes/a\u{ff0e}b.md",
            "Knowledge Base/Notes/a#b.md",
            "Knowledge Base/Face-Deleti\u{ba}n/a.md",
            "Knowledge Base/Notes/CON.md",
            "Knowledge Base/Notes/skill.md",
            "Knowledge Base/Notes/Skill.md",
            "Knowledge Base/Face-Deletion/a.md",
            "Knowledge Base/Records/Books/a.md",
            // Catches a row's file shown as a page where its folder is spelled with other letters than in the settings.
            "Knowledge Base/Ma\u{df}e/a.md",
            "evermatter://memory/181AED12-961A-4507-A291-5121428BC89E",
            "evermatter://memory/181aed12-961a-4507-a291-5121428bc89e#unit-1",
            "exomem://memory/181aed12-961a-4507-a291-5121428bc89e",
            // Catches a skill's file named by its address and looked up as a path: Python reads the address.
            "skill://harbour-lists/references/tides.md",
            "skill://harbour-lists",
        ] {
            assert_eq!(name_of(refused, &state), Err(Reason::NameUnresolved), "{refused}");
        }
    }

    #[test]
    fn ids_follow_page_ids_for_a_page_with_and_without_its_own_id() {
        // Read from the Python oracle (page_ids.page_id) for the probe vault's two pages.
        assert_eq!(
            page_id(
                Some("181aed12-961a-4507-a291-5121428bc89e"),
                "Knowledge Base/Notes/Insights/Retry policy.md",
                "a7b01bac49d0bddbfb82274d47f5aaa9a511e00a736341162290505d52e4409a",
            ),
            "dano2eu.u6yb"
        );
        assert_eq!(
            page_id(
                None,
                "Knowledge Base/Notes/Insights/Odd scalars.md",
                "0cf0c55820807d8f9d6fa3a41e6091dc7067ef02cdf7db6598e35834fc26d8c4",
            ),
            "yisczck.btym"
        );
        let (leading, end) = head_range("dano2eu");
        assert_eq!((leading.as_str(), end.as_str()), ("181aed12", "181aed13"));
    }

    #[test]
    fn the_header_is_the_shortest_one_a_closing_fence_line_ends() {
        assert_eq!(
            split_frontmatter("---\na: 1\n---\n\n# T\n"),
            Some(("a: 1", "# T\n"))
        );
        assert_eq!(split_frontmatter("---\na: 1\n---"), Some(("a: 1", "")));
        assert_eq!(
            split_frontmatter("---\na: 1\n----\nb: 2\n---\nbody"),
            Some(("a: 1\n----\nb: 2", "body"))
        );
        for refused in ["# T\n", "---\n---\nbody", "---\n\n---\nbody", "---\na: 1\n"] {
            assert_eq!(split_frontmatter(refused), None, "{refused:?}");
        }
    }

    fn page(frontmatter: &str, body: &str, path: &str) -> Page {
        Page {
            path: path.into(),
            sha256: String::new(),
            mtime: 0.0,
            revision: 1,
            headed: true,
            head: String::new(), original: None,
            frontmatter: yaml::parse(frontmatter, Mode::Frontmatter).unwrap(),
            body: body.into(),
        }
    }

    fn title(page: Page) -> Result<String, Reason> {
        display_title(&page.path, None, Some(&page.frontmatter), &page.body)
    }

    #[test]
    fn a_title_is_the_frontmatter_title_then_the_first_heading_then_the_file_stem() {
        let path = "Knowledge Base/Notes/my-odd_name.md";
        assert_eq!(title(page("title: '  T  '", "# H\n", path)), Ok("T".into()));
        assert_eq!(title(page("title: ' '", "text\n# H  \n", path)), Ok("H".into()));
        assert_eq!(title(page("a: 1", "#  \n# H\n", path)), Ok("my odd name".into()));
        assert_eq!(title(page("a: 1", "# \n#H\n", path)), Ok("my odd name".into()));
        assert_eq!(title(page("title: 2026-01-02", "", path)), Err(Reason::PageUnported));
    }

    #[test]
    fn a_page_is_served_by_the_role_of_its_type() {
        for (served, raw) in [
            ("a: 1", false), ("type: insight", false), ("type: procedure", false), ("type:", false), ("type: entity", false),
            ("type: source", true), ("type: evidence", true),
        ] {
            assert_eq!(raw_type(&yaml::parse(served, Mode::Frontmatter).unwrap()), Ok(raw), "{served}");
        }
        for refused in ["type: collection", "type: skill", "type: Insight", "type: unknown", "type: 3"] {
            assert_eq!(
                raw_type(&yaml::parse(refused, Mode::Frontmatter).unwrap()),
                Err(Reason::PageUnported),
                "{refused}"
            );
        }
    }

    /// A reply without what is saved of the video: an agent then fetches the comments that are already there.
    #[test]
    fn a_source_of_a_video_host_is_left_to_python() {
        let sources = state().sources;
        let asked = |header: &str| sources.may_be_video(&yaml::parse(header, Mode::Frontmatter).unwrap());
        for header in ["type: source\nurl: https://films.example/a", "type: source\nurl: https://M.Films.Example/a?b=1"] {
            assert!(asked(header), "{header}");
        }
        for header in
            ["type: source\nurl: https://quay.example/a", "type: source", "type: insight\nurl: https://films.example/a"]
        {
            assert!(!asked(header), "{header}");
        }
    }

    #[test]
    fn a_long_text_shows_its_first_window_only() {
        let sources = state().sources;
        let window = |rest: &str| {
            sources.window_at(&format!("Note\n\n## Extracted text{rest}"), None).map(|cut| cut.map(|cut| cut.body))
        };
        assert_eq!(sources.window_at("A long text without the heading\n", None), Ok(None));
        assert_eq!(sources.window_at("A title with ## Extracted text in it\n", None), Ok(None));
        for (rest, shown) in [
            // Five characters fit, whatever their bytes and what follows the text on the page.
            ("\n\n\u{f6}\u{f6}\u{f6}\u{f6}\u{f6}\n", None),
            ("\n\nabcde\n<!-- artifact -->\nmore", None),
            ("\n\nabcde\n<!-- low -->\nwords\n<!-- notes -->\nmore", None),
            ("\n\n\u{f6}\u{f6}\u{f6}\u{f6}\u{f6}\u{f6}\n", Some("\u{f6}\u{f6}\u{f6}\u{f6}\u{f6}")),
            // The last end counts, as a text can hold the mark itself.
            ("\n\na\n<!-- notes -->\nb\n<!-- notes -->\nmore", Some("a\n<!-")),
            // A window ends at a break when it shows enough up to there.
            ("\n\nabc\ndef", Some("abc\n")),
            ("\n\na\nbcdef", Some("a\nbcd")),
        ] {
            assert_eq!(window(rest), Ok(shown.map(str::to_owned)), "{rest:?}");
        }
        let at = |body: &str, offset| sources.window_at(body, Some(offset)).map(|cut| cut.map(|cut| (cut.body, cut.fields)));
        let long = "\n## Extracted text\n\nabc\ndefgh";
        for (offset, shown, next) in
            [(0, "abc\n", J::Int(4)), (2, "c\ndef", J::Int(7)), (4, "defgh", J::Null), (8, "h", J::Null)]
        {
            let (body, fields) = at(long, offset).unwrap().unwrap();
            let J::Obj(window) = &fields.iter().find(|(name, _)| name == "window").unwrap().1 else { panic!() };
            assert_eq!((body.as_str(), &window[0].1, &window[1].1), (shown, &J::Int(offset as i64), &next));
        }
        assert_eq!(at(long, 9), Err(Reason::ArgsUnported));
        assert_eq!(at("\n## Extracted text\n\nabc\n", 0), Ok(None));
        // Two lines with a time make a transcript, which an offset reads by another rule.
        assert_eq!(at("[0:01] a\n[1] b\n", 0), Err(Reason::PageUnported));
        assert_eq!(at("[0:01] a, [2]\n", 0), Ok(None));
        for rest in ["\n\nabcdef\n## Preserved notes\nmore", "\n\nabcdef <!-- exomem-origin:v1 x -->"] {
            assert_eq!(window(rest), Err(Reason::PageUnported), "{rest:?}");
        }
        // The first window carries the notes behind the text, and a later one says that they are there.
        let beside = |behind: &str, offset| {
            let (_, fields) = at(&format!("\n## Extracted text\n\nabcdef\n{behind}"), offset).unwrap().unwrap();
            fields[2..].to_vec()
        };
        let field = |name: &str, text: &str| (name.to_owned(), J::Str(text.to_owned()));
        for (notes, shown, cut) in [
            ("## Preserved notes\n\nab cd\n", "ab cd", false),
            ("ab cdefgh", "ab", true),
            ("ab cde fgh", "ab cde", true),
            ("abcdefgh", "abcdef", true),
        ] {
            let mut fields = vec![field("notes", shown)];
            fields.extend(cut.then(|| field("notes_cut", "Cut.")));
            assert_eq!(beside(&format!("<!-- notes -->\n{notes}"), 0), fields, "{notes:?}");
            assert_eq!(beside(&format!("<!-- notes -->\n{notes}"), 2), [field("notes_left_out", "Has notes.")]);
        }
        for behind in ["<!-- notes -->\n\n", "<!-- artifact -->\nmore"] {
            assert!(beside(behind, 0).is_empty(), "{behind:?}");
        }
    }

    #[test]
    fn an_identity_is_read_only_in_its_canonical_spelling() {
        let keys = state().names.identity_keys;
        let id = "181aed12-961a-4507-a291-5121428bc89e";
        let read = |text: &str| identity(&yaml::parse(text, Mode::Frontmatter).unwrap(), &keys);
        assert_eq!(read(&format!("evermatter_id: {id}")), Ok(Identity::Valid(id.into())));
        assert_eq!(read(&format!("exomem_id: {id}\nevermatter_id: {id}")), Ok(Identity::Valid(id.into())));
        assert_eq!(read("exomem_id:\ntitle: T"), Ok(Identity::Missing));
        for refused in [
            format!("evermatter_id: {}", id.to_uppercase()),
            format!("evermatter_id: '{{{id}}}'"),
            format!("exomem_id: {id}\nevermatter_id: 281aed12-961a-4507-a291-5121428bc89e"),
            "evermatter_id: 7".to_owned(),
        ] {
            assert_eq!(read(&refused), Err(Reason::PageUnported), "{refused}");
        }
    }

    #[test]
    fn text_python_reads_differently_refuses() {
        assert!(plain_text("---\na: 1\n---\n\tbody\n"));
        for refused in ["a\r\n", "\u{feff}a", "a\u{2028}b", "a\u{85}b", "a\u{7}"] {
            assert!(!plain_text(refused), "{refused:?}");
        }
    }
}
