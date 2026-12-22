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

use std::collections::BTreeSet;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::sha256;
use crate::store::{Control, Window, STORE_FILE};
use crate::yaml::{self, Mode, Y};

/// The shipped note-type pack. The frame names the digest of the pack the worker loaded, so an
/// engine built from another pack refuses (`registry_skew`) rather than typing a page by a stale role.
const NOTE_TYPES_PACK: &str =
    include_str!("../../../src/evermatter/vocabulary/packs/core/note-types.yaml");

/// The note-type role whose pages this port serves. A role is a closed attribute value that the
/// note-type registry schema declares (`note_types.SPEC.attributes`); every other role, and a typed
/// page whose type has none, adds reply fields or windows this port does not render.
const SERVED_ROLE: &str = "compiled";

/// The entry keys of a served type: the registry fields that change no read
/// (`note_types.SPEC.fields`). An entry that sets another (`parent`, `status`, `replaced_by`) refuses.
const INERT_ENTRY_KEYS: [&str; 4] = ["label", "description", "attributes", "guidance"];

/// `page_ids._ID_PATTERN` and `HEAD_CHARS`: a short id is 7 base32 characters, a dot and 4 more.
const HEAD_CHARS: usize = 7;
const VERSION_CHARS: usize = 4;

/// The `read` part of a request's `state`, as `read_engine_client.read_frame_state` builds it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    surface: Surface,
    vault: Vault,
    store: StoreNames,
    names: Names,
    registry: Registry,
    /// Frontmatter keys that make a read add fields or windows this port does not render.
    refuse_keys: Vec<String>,
    reserved: Reserved,
    scan_skip: ScanSkip,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Surface {
    kind: String,
    /// `capabilities.shows_links_by_title()`. It rewrites wikilinks only, and a page with one refuses.
    #[allow(dead_code)]
    links_by_title: bool,
    /// `sensed_model` reports for every page with a body; the port renders no sensing.
    sensing: bool,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Vault {
    root: String,
    managed: String,
    managed_prefix: String,
    store_mode: bool,
    layout: String,
    /// `policy.governance_root`.
    governance: String,
    /// `policy._CONFLICT_MARKERS`, lower-case.
    conflict_markers: Vec<String>,
    /// Files and folders whose presence means a governance, access or approval input exists.
    absent: Vec<String>,
    custody: bool,
    /// Whether the worker's own `held_fs.acquire` succeeds for this vault. When it fails, the approval
    /// ledger reads as unavailable and Python reports an `approval` field the engine does not render.
    held_fs: bool,
    /// `collection_store.ownership.layer_folders()`: vault-relative roots of the collection layers.
    layer_roots: Vec<String>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct StoreNames {
    parser_version_key: String,
    parser_version: i64,
    deferred_index: String,
    visibility_generation_key: String,
    /// `session_emission.custody_mark_file`: the file that holds the worker's mark that it saw pending
    /// custody for this vault, so an empty generation-0 snapshot means custody was lost, not that none
    /// ever existed. The engine reads the mark inside each window. Null when this worker shares no mark.
    custody_mark: Option<String>,
    underived_cap: i64,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Names {
    /// `vault._RESERVED_DEVICE_NAMES`, lower-case.
    device_names: Vec<String>,
    /// `memory_refs.IDENTITY_KEYS`, in the order Python reads them.
    identity_keys: Vec<String>,
    /// `evermatter://memory/`.
    ref_prefix: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Registry {
    /// SHA-256 hex of the shipped note-type pack the worker loaded.
    note_types: String,
    /// The vault-relative note-type overlay (`note_types.overlay_path`); a vault with one refuses.
    note_types_overlay: String,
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

/// What the caller named, by the first rule of `page_names.resolve_page` that can take it.
#[derive(Debug, PartialEq, Eq)]
enum Name {
    /// A stored page's vault-relative path, as written.
    Path(String),
    /// The id of a canonical memory ref.
    Ref(String),
    /// A short id's head.
    Head(String),
}

/// A read the engine may serve once its window opens.
pub struct Admitted {
    state: State,
    name: Name,
    page: String,
}

/// The decisions that read no store: who asks, what it asks, and the vault's configuration. They
/// run before the window opens, so a refused read costs no store work.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    if !request.principal.is_owner {
        return Err(Reason::NotOwner);
    }
    if !request.principal.reads_everything() || request.digests.connector_boundary.is_none() {
        return Err(Reason::ConnectorBoundary);
    }
    let state: State = request
        .state
        .get("read")
        .cloned()
        .and_then(|value| serde_json::from_value(value).ok())
        .ok_or(Reason::BadFrame)?;
    if state.surface.kind != "mcp" || state.surface.sensing {
        return Err(Reason::Surface);
    }
    let page = page_argument(&request.args)?;
    admit_vault(&state.vault)?;
    if sha256::hex_digest(NOTE_TYPES_PACK.as_bytes()) != state.registry.note_types {
        return Err(Reason::RegistrySkew);
    }
    pack()?;
    governance_inert(&state.vault)?;
    if present(&Path::new(&state.vault.root).join(&state.registry.note_types_overlay))? {
        return Err(Reason::RegistrySkew);
    }
    let name = name_of(&page, &state)?;
    if let Name::Head(_) = name {
        // `page_names._named_file` (page_names.py:184) tries each path spelling first; a file there wins.
        for spelling in spellings(&page, &state) {
            if present(&Path::new(&state.vault.root).join(&spelling))? {
                return Err(Reason::NameUnresolved);
            }
        }
    }
    Ok(Admitted { state, name, page })
}

/// `read_page`'s arguments (`public_tools.ReadPage`): `page`, and `part` text at most.
fn page_argument(args: &Value) -> Result<String, Reason> {
    let args = args.as_object().ok_or(Reason::ArgsUnported)?;
    for (key, value) in args {
        let plain = match key.as_str() {
            "page" => value.is_string(),
            "part" => value.is_null() || value.as_str() == Some("text"),
            "more" | "options" => value.is_null(),
            _ => false,
        };
        if !plain {
            return Err(Reason::ArgsUnported);
        }
    }
    args.get("page")
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or(Reason::ArgsUnported)
}

fn admit_vault(vault: &Vault) -> Result<(), Reason> {
    if !vault.store_mode {
        return Err(Reason::FileMode);
    }
    if !vault.held_fs {
        return Err(Reason::HeldFs);
    }
    let root = Path::new(&vault.root);
    let prefix = vault.managed_prefix.strip_suffix('/').unwrap_or_default();
    let consistent = root.is_absolute()
        && !prefix.is_empty()
        && plain_segment(prefix)
        && Path::new(&vault.managed) == root.join(prefix);
    if vault.layout != "nested"
        || vault.custody
        || !consistent
        || !vault.layer_roots.iter().all(|layer| layer.is_ascii())
    {
        return Err(Reason::VaultLayout);
    }
    Ok(())
}

/// Whether anything exists at `path`, by its own metadata: a symlink counts. An unreadable entry refuses.
fn present(path: &Path) -> Result<bool, Reason> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(_) => Err(Reason::VaultLayout),
    }
}

/// Governance decides nothing for this vault: its folder holds only plain Markdown notes (the
/// README that `init_vault` writes), so no policy, tombstone, pending mutation or conflict copy
/// exists (policy.py:1252, lifecycle.py:48), and no access file, approval ledger or governance
/// sidecar exists either. The engine reads these entries' metadata only, never their bytes.
fn governance_inert(vault: &Vault) -> Result<(), Reason> {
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
    for path in &vault.absent {
        match fs::symlink_metadata(path) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            _ => return Err(Reason::Governance),
        }
    }
    Ok(())
}

/// The characters of a name this port reads: ASCII letters, digits, space, `_` and `-`. A name in
/// them needs no case folding or Unicode normalisation to compare as Python compares it.
fn name_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, ' ' | '_' | '-')
}

/// A folder or file stem this port serves: `name_char`s only, starting with a letter or digit and not
/// ending with a space (vault.py:740 drops a trailing space, so the name on disk would differ).
fn plain_segment(segment: &str) -> bool {
    segment.chars().all(name_char)
        && segment.starts_with(|c: char| c.is_ascii_alphanumeric())
        && !segment.ends_with(' ')
}

/// Python's `str.strip()`: `str.isspace` is Rust's `char::is_whitespace` plus U+001C to U+001F.
fn py_strip(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
}

/// Which rule of `page_names.resolve_page` (page_names.py:452) names the page. A value that is no
/// canonical ref, no short id and no stored page path this port serves is a title or a stem, which
/// the store-mode resolver also matches against loose files outside the store: refused.
fn name_of(page: &str, state: &State) -> Result<Name, Reason> {
    if page.is_empty() || py_strip(page) != page || page.chars().any(char::is_control) {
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
    if served_path(page, state) {
        return Ok(Name::Path(page.to_owned()));
    }
    Err(Reason::NameUnresolved)
}

/// `str(uuid.UUID(value))` == value (memory_refs.py:119): lower-case hex in the 8-4-4-4-12 form.
fn canonical_uuid(value: &str) -> bool {
    value.len() == 36
        && value.char_indices().all(|(at, c)| match at {
            8 | 13 | 18 | 23 => c == '-',
            _ => c.is_ascii_digit() || ('a'..='f').contains(&c),
        })
}

/// `page_ids.is_page_id`.
fn is_short_id(value: &str) -> bool {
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
/// no reserved name, scan skip, collection layer or skill rule touches. Python answers such a path
/// from the store row as written (page_names.py:153 `resolve_reference`, reserved_paths.classify_logical).
fn served_path(path: &str, state: &State) -> bool {
    let Some(below) = path.strip_prefix(&state.vault.managed_prefix) else {
        return false;
    };
    let segments: Vec<&str> = below.split('/').collect();
    let (leaf, folders) = segments.split_last().expect("split yields one item");
    let Some(stem) = leaf.strip_suffix(".md") else {
        return false;
    };
    if !folders.iter().chain([&stem]).all(|segment| plain_segment(segment)) {
        return false;
    }
    let skipped = |segment: &&str| {
        state.scan_skip.names.iter().any(|name| name == segment)
            || state
                .scan_skip
                .prefixes
                .iter()
                .any(|prefix| segment.starts_with(prefix.as_str()))
    };
    if segments.iter().any(skipped) {
        return false;
    }
    let stem_folded = stem.to_ascii_lowercase();
    if state.names.device_names.contains(&stem_folded) || leaf.eq_ignore_ascii_case("SKILL.md") {
        return false;
    }
    let under = |base: &str, value: &str| {
        value == base || value.strip_prefix(base).is_some_and(|rest| rest.starts_with('/'))
    };
    let folded_below = below.to_ascii_lowercase();
    let folded_path = path.to_ascii_lowercase();
    let reserved = state.reserved.exact.iter().chain(&state.reserved.trees).any(|entry| {
        under(entry.as_str(), &folded_below) || under(entry.as_str(), &folded_path)
    });
    let layered = state
        .vault
        .layer_roots
        .iter()
        .any(|layer| under(layer.to_ascii_lowercase().as_str(), &folded_path));
    !reserved && !layered
}

/// No folder on the way to the page is a symlink (the resolver refuses one as an unsafe path).
fn no_symlinks(state: &State, path: &str) -> Result<(), Reason> {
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

/// A page type this port renders: none, or a shipped type whose role is `compiled` and whose entry
/// sets nothing that changes a read. The key is compared as written: Python folds case in some
/// readers and not in others, so any other spelling refuses.
fn served_type(frontmatter: &Y) -> Result<(), Reason> {
    let key = match frontmatter.get("type") {
        None | Some(Y::Null) => return Ok(()),
        Some(Y::Str(key)) => key,
        Some(_) => return Err(Reason::PageUnported),
    };
    let Some(Y::Map(entry)) = pack()?.get(key) else {
        return Err(Reason::PageUnported);
    };
    let inert = entry
        .iter()
        .all(|(name, _)| INERT_ENTRY_KEYS.contains(&name.as_str()));
    let role = frontmatter_role(entry);
    if inert && role == Some(SERVED_ROLE) {
        Ok(())
    } else {
        Err(Reason::PageUnported)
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
enum Identity {
    Missing,
    Valid(String),
}

/// Only canonical spellings are read: a value Python would normalise, or two that disagree, refuse.
fn identity(frontmatter: &Y, keys: &[String]) -> Result<Identity, Reason> {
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
struct Page {
    path: String,
    sha256: String,
    mtime_ns: i64,
    revision: i64,
    frontmatter: Y,
    body: String,
}

/// Characters that Python reads differently from a byte-exact reader: newline translation
/// (`markdown_lf`), a byte-order mark, line separators that `str.splitlines` breaks on, and controls.
fn plain_text(text: &str) -> bool {
    !text.chars().any(|c| {
        matches!(c, '\r' | '\u{feff}' | '\u{2028}' | '\u{2029}' | '\u{fffe}' | '\u{ffff}')
            || (c.is_control() && c != '\t' && c != '\n')
    }) && !text.contains("[[")
        && !text.contains("<!--")
}

/// `vault._FM_PATTERN` (vault.py:514) on text with no carriage return or byte-order mark: the
/// shortest frontmatter that a closing `---` line ends. An empty or absent header refuses.
fn split_frontmatter(text: &str) -> Option<(&str, &str)> {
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
    fn parse(
        path: String,
        bytes: Vec<u8>,
        sha256: String,
        mtime_ns: i64,
        revision: i64,
        state: &State,
    ) -> Result<Page, Reason> {
        if sha256::hex_digest(&bytes) != sha256 {
            return Err(Reason::PageUnported);
        }
        let text = String::from_utf8(bytes).map_err(|_| Reason::PageUnported)?;
        if !plain_text(&text) {
            return Err(Reason::PageUnported);
        }
        let (header, body) = split_frontmatter(&text).ok_or(Reason::PageUnported)?;
        let frontmatter = yaml::parse(header, Mode::Frontmatter).map_err(|_| Reason::PageUnported)?;
        if state
            .refuse_keys
            .iter()
            .any(|key| frontmatter.get(key).is_some())
        {
            return Err(Reason::PageUnported);
        }
        let body = body.to_owned();
        Ok(Page {
            path,
            sha256,
            mtime_ns,
            revision,
            frontmatter,
            body,
        })
    }

    /// `vault.resolve_display_title` (vault.py:1100) for a page that is no skill.
    fn title(&self) -> Result<String, Reason> {
        match self.frontmatter.get("title") {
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
        // `_H1_PATTERN` (vault.py:140) on the body: the first "# " line with one more character.
        let heading = self
            .body
            .split('\n')
            .find(|line| line.len() > 2 && line.starts_with("# "))
            .map(|line| py_strip(&line[2..]))
            .unwrap_or_default();
        if !heading.is_empty() {
            return Ok(heading.to_owned());
        }
        let leaf = self.path.rsplit('/').next().unwrap_or(&self.path);
        let stem = leaf.strip_suffix(".md").unwrap_or(leaf).replace(['-', '_'], " ");
        let stem = py_strip(&stem);
        Ok(if stem.is_empty() { self.path.clone() } else { stem.to_owned() })
    }

    /// `StoredPage.mtime` (vault_store/read.py:68): whole seconds plus the nanoseconds over 1e9.
    fn mtime(&self) -> f64 {
        let seconds = self.mtime_ns.div_euclid(1_000_000_000);
        let nanos = self.mtime_ns.rem_euclid(1_000_000_000);
        seconds as f64 + nanos as f64 / 1e9
    }
}

/// RFC 4648 base32, lower-case, of `raw`, cut to `chars` (`page_ids._base32`).
fn base32(raw: &[u8], chars: usize) -> String {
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
fn id_head(id: Option<&str>, path: &str) -> String {
    match id {
        Some(id) => base32(&uuid_bytes(id)[..5], HEAD_CHARS),
        None => base32(&sha256::digest(path.as_bytes())[..5], HEAD_CHARS),
    }
}

/// `page_ids.page_id` (page_ids.py:58): the head, a dot, and 4 base32 characters of the content hash.
fn page_id(id: Option<&str>, path: &str, content_hash: &str) -> String {
    let digest: Vec<u8> = (0..6)
        .step_by(2)
        .filter_map(|at| u8::from_str_radix(&content_hash[at..at + 2], 16).ok())
        .collect();
    format!("{}.{}", id_head(id, path), base32(&digest, VERSION_CHARS))
}

/// The first 8 hex digits an id with this head starts with, and the first string after them
/// (`page_names._owners_for_head`, page_names.py:297, and `memory_refs.store_owners_by_prefix`).
fn head_range(head: &str) -> (String, String) {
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
struct Reader<'a> {
    conn: &'a Connection,
    control: &'a Control,
    state: &'a State,
}

impl Reader<'_> {
    fn fail(&self, fallback: Reason) -> impl Fn(rusqlite::Error) -> Reason + '_ {
        move |_error| self.control.stop_reason().unwrap_or(fallback)
    }

    fn has_table(&self, name: &str) -> Result<bool, Reason> {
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
    fn backlog_readable(&self) -> Result<(), Reason> {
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

    fn parser_current(&self) -> Result<(), Reason> {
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
            return Err(Reason::DerivationBehind);
        }
        Ok(())
    }

    fn stored(&self, path: &str) -> Result<bool, Reason> {
        self.conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM store_pages WHERE path = ?)",
                [path],
                |row| row.get(0),
            )
            .map_err(self.fail(Reason::StoreError))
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

    fn page(&self, path: &str) -> Result<Option<Page>, Reason> {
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
            Page::parse(path.to_owned(), body, sha256, mtime_ns, revision, self.state)
        })
        .transpose()
    }

    /// The id that a waiting page's stored bytes hold, as the drain will derive it; a page the
    /// port cannot parse refuses, since Python would count whatever it holds.
    fn claimed(&self, path: &str) -> Result<Option<String>, Reason> {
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
    fn owners(&self, id: &str) -> Result<(BTreeSet<String>, bool), Reason> {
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
    fn superseded(&self, path: &str) -> Result<bool, Reason> {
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

    /// The stored frontmatter (`store_pages.frontmatter_json`) names no key the port refuses.
    fn stored_frontmatter_plain(&self, path: &str) -> Result<bool, Reason> {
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
        let mut keys = self
            .conn
            .prepare("SELECT j.key FROM store_pages AS p, json_each(p.frontmatter_json) AS j WHERE p.path = ?")
            .map_err(self.fail(Reason::StoreError))?;
        let keys = keys
            .query_map([path], |row| row.get::<_, String>(0))
            .and_then(|rows| rows.collect::<Result<Vec<_>, _>>())
            .map_err(self.fail(Reason::StoreError))?;
        Ok(!keys.iter().any(|key| self.state.refuse_keys.contains(key)))
    }

    /// Whether any current collection manifest exists: its link fields could cite the page
    /// (`reference_index.link_fields`, collection_store/reference_index.py:359), which the port does not read.
    fn may_be_cited(&self) -> Result<bool, Reason> {
        if !self.has_table("collections")? || !self.has_table("collection_manifests")? {
            return Ok(true);
        }
        self.conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM collections c JOIN collection_manifests m \
                 ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version)",
                [],
                |row| row.get(0),
            )
            .map_err(self.fail(Reason::StoreError))
    }
}

/// The deferred index proves that no committed write still waits to be shown (the pending-recall
/// overlay, pending_recall.py:814). Its generation must have moved at least once: a generation of 0
/// leaves the answer to the worker's mark of earlier custody, which the engine reads from the mark file.
fn recall_settled(window: &mut Window, state: &State, control: &Control) -> Result<(), Reason> {
    let name = Path::new(&state.store.deferred_index);
    if !window.granted(name) {
        return Err(Reason::DerivationBehind);
    }
    let conn = window.read(name)?;
    let fail = |_error: rusqlite::Error| control.stop_reason().unwrap_or(Reason::DerivationBehind);
    let generation: Option<String> = conn
        .query_row(
            "SELECT CAST(value AS TEXT) FROM maintenance_state WHERE key = ?",
            [&state.store.visibility_generation_key],
            |row| row.get(0),
        )
        .optional()
        .map_err(fail)?;
    // pending_recall._accept_custody_snapshot: a generation of 0 with nothing pending is compatible only
    // while the worker never observed custody; an unreadable generation raises there (warming).
    let waiting: i64 = conn
        .query_row(
            "SELECT count(*) FROM pending_recall_rows WHERE state != 'retired'",
            [],
            |row| row.get(0),
        )
        .map_err(fail)?;
    let accepted = match generation.and_then(|value| value.parse::<i64>().ok()) {
        // The mark is read now, inside the window, so a custody the worker sees later is not missed.
        Some(0) => !custody_observed(window, state)?,
        Some(value) => value > 0,
        None => false,
    };
    if !accepted || waiting != 0 {
        return Err(Reason::DerivationBehind);
    }
    Ok(())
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
    recall_settled(window, state, &control)?;
    let revision = window.revision;
    let conn = window.read(Path::new(STORE_FILE))?;
    let reader = Reader {
        conn,
        control: &control,
        state,
    };
    reader.parser_current()?;
    reader.backlog_readable()?;
    if reader.stored(&state.registry.note_types_overlay)? {
        return Err(Reason::RegistrySkew);
    }
    let resolved = match &admitted.name {
        Name::Path(path) => Resolved::Page(reader.page(path)?.ok_or(Reason::NameUnresolved)?),
        Name::Ref(id) => {
            let (owners, named) = reader.owners(id)?;
            match (owners.len(), named) {
                (1, _) => {
                    let path = owners.into_iter().next().expect("one owner");
                    Resolved::Page(reader.page(&path)?.ok_or(Reason::NameUnresolved)?)
                }
                (0, false) => Resolved::MissingRef(id.clone()),
                _ => return Err(Reason::NameUnresolved),
            }
        }
        Name::Head(head) => {
            for spelling in spellings(&admitted.page, state) {
                if reader.stored(&spelling)? {
                    return Err(Reason::NameUnresolved);
                }
            }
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
            if paths.len() != 1 {
                // None holds the head: Python then tries pages without an id, by their path hash, in the broad resolver.
                return Err(Reason::NameUnresolved);
            }
            let path = paths.into_iter().next().expect("one path");
            Resolved::Page(reader.page(&path)?.ok_or(Reason::NameUnresolved)?)
        }
    };
    let page = match resolved {
        Resolved::MissingRef(id) => return Ok(missing_ref(request, &id, revision)),
        Resolved::Page(page) => page,
    };
    if !served_path(&page.path, state) {
        return Err(Reason::PageUnported);
    }
    no_symlinks(state, &page.path)?;
    served_type(&page.frontmatter)?;
    if reader.superseded(&page.path)? || !reader.stored_frontmatter_plain(&page.path)? {
        return Err(Reason::PageUnported);
    }
    let held = identity(&page.frontmatter, &state.names.identity_keys)?;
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
    if reference.is_some() && reader.may_be_cited()? {
        return Err(Reason::Citations);
    }
    control.stop_reason().map_or(Ok(()), Err)?;
    Ok(render(request, &page, reference.as_deref(), state, revision)?)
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

/// The served reply, ordered as `page_names._name_read` (page_names.py:800) orders it.
fn render(
    request: &Request,
    page: &Page,
    reference: Option<&str>,
    state: &State,
    revision: Option<i64>,
) -> Result<Reply, Reason> {
    let title = page.title()?;
    let id = page_id(reference, &page.path, &page.sha256);
    let memory_ref = reference.map(|id| format!("{}{id}", state.names.ref_prefix));
    let mut fields = vec![("title".to_owned(), J::Str(title)), ("id".to_owned(), J::Str(id))];
    if let Some(memory_ref) = &memory_ref {
        fields.push(("ref".to_owned(), J::str(memory_ref)));
    }
    fields.extend([
        ("path".to_owned(), J::str(&page.path)),
        ("frontmatter".to_owned(), page.frontmatter.to_json()),
        ("body".to_owned(), J::str(&page.body)),
        ("content_hash".to_owned(), J::str(&page.sha256)),
        ("mtime".to_owned(), J::Float(page.mtime())),
    ]);
    if memory_ref.is_some() {
        // `page_citations._empty` (page_citations.py:182): no manifest declares a link field.
        fields.push((
            "cited_by".to_owned(),
            J::obj([
                ("state", J::str("ready")),
                ("items", J::Arr(Vec::new())),
                ("count", J::Int(0)),
                ("count_complete", J::Bool(true)),
                ("more", J::Null),
            ]),
        ));
    }
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply: J::Obj(fields),
        records: vec![Record {
            path: page.path.clone(),
            unit: memory_ref.unwrap_or_else(|| page.path.clone()),
            revision: page.revision,
            fragment: String::new(),
        }],
        intents: vec![
            // `query_log.log_get_call` and `working_set_heat.note_selection` (commands.py:5089-5094).
            J::obj([
                ("kind", J::str("query_log")),
                ("tool", J::str("get")),
                ("read_path", J::str(&page.path)),
                ("frontmatter_only", J::Bool(false)),
                ("include_history", J::Bool(false)),
            ]),
            J::obj([
                ("kind", J::str("heat")),
                ("paths", J::Arr(vec![J::str(&page.path)])),
                ("reason", J::str("read")),
            ]),
        ],
        revision,
        timings: Timings::default(),
    })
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
mod tests {
    use super::*;

    fn state() -> State {
        serde_json::from_value(serde_json::json!({
            "surface": {"kind": "mcp", "links_by_title": false, "sensing": false},
            "vault": {
                "root": "/v", "managed": "/v/Knowledge Base", "managed_prefix": "Knowledge Base/",
                "store_mode": true, "layout": "nested", "governance": "/v/Knowledge Base/_Governance",
                "conflict_markers": [".sync-conflict-"], "absent": [], "custody": false, "held_fs": true,
                "layer_roots": ["Knowledge Base/Records"],
            },
            "store": {
                "parser_version_key": "vault_store_parser_version", "parser_version": 17,
                "deferred_index": ".deferred-index.sqlite",
                "visibility_generation_key": "pending_visibility_generation:v1", "custody_mark": null,
                "underived_cap": 256,
            },
            "names": {
                "device_names": ["con", "nul"], "identity_keys": ["exomem_id", "evermatter_id"],
                "ref_prefix": "evermatter://memory/",
            },
            "registry": {"note_types": "", "note_types_overlay": "Knowledge Base/_Schema/note-types.yaml"},
            "refuse_keys": ["media_type"],
            "reserved": {"exact": ["collections.sqlite"], "trees": ["face-deletion"]},
            "scan_skip": {"names": ["_trash"], "prefixes": [".exomem-batch-"]},
        }))
        .unwrap()
    }

    #[test]
    fn a_vault_whose_held_filesystem_is_unavailable_is_refused_by_name() {
        let mut state = state();
        assert_eq!(admit_vault(&state.vault), Ok(()));
        state.vault.held_fs = false;
        assert_eq!(admit_vault(&state.vault), Err(Reason::HeldFs));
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
        for refused in [
            "Retry policy",
            "Notes/Insights/Retry policy.md",
            " Knowledge Base/Notes/a.md",
            "Knowledge Base/Notes/a.MD",
            "Knowledge Base/Notes /a.md",
            "Knowledge Base/Notes/a .md",
            "Knowledge Base/_Schema/a.md",
            "Knowledge Base/Notes/v1.2.md",
            "Knowledge Base/Notes/Caf\u{e9}.md",
            "Knowledge Base/Notes/CON.md",
            "Knowledge Base/Notes/skill.md",
            "Knowledge Base/Face-Deletion/a.md",
            "Knowledge Base/Records/Books/a.md",
            "evermatter://memory/181AED12-961A-4507-A291-5121428BC89E",
            "evermatter://memory/181aed12-961a-4507-a291-5121428bc89e#unit-1",
            "exomem://memory/181aed12-961a-4507-a291-5121428bc89e",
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
            mtime_ns: 1_797_874_478_403_852_000,
            revision: 1,
            frontmatter: yaml::parse(frontmatter, Mode::Frontmatter).unwrap(),
            body: body.into(),
        }
    }

    #[test]
    fn a_title_is_the_frontmatter_title_then_the_first_heading_then_the_file_stem() {
        let path = "Knowledge Base/Notes/my-odd_name.md";
        assert_eq!(page("title: '  T  '", "# H\n", path).title(), Ok("T".into()));
        assert_eq!(page("title: ' '", "text\n# H  \n", path).title(), Ok("H".into()));
        assert_eq!(page("a: 1", "#  \n# H\n", path).title(), Ok("my odd name".into()));
        assert_eq!(page("a: 1", "# \n#H\n", path).title(), Ok("my odd name".into()));
        assert_eq!(page("title: 2026-01-02", "", path).title(), Err(Reason::PageUnported));
    }

    #[test]
    fn only_untyped_and_compiled_role_pages_are_served() {
        for served in ["a: 1", "type: insight", "type: procedure", "type:"] {
            assert_eq!(served_type(&yaml::parse(served, Mode::Frontmatter).unwrap()), Ok(()), "{served}");
        }
        for refused in ["type: source", "type: skill", "type: Insight", "type: unknown", "type: 3"] {
            assert_eq!(
                served_type(&yaml::parse(refused, Mode::Frontmatter).unwrap()),
                Err(Reason::PageUnported),
                "{refused}"
            );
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
        for refused in ["a\r\n", "\u{feff}a", "a\u{2028}b", "a\u{85}b", "[[Link]]", "<!-- x -->", "a\u{7}"] {
            assert!(!plain_text(refused), "{refused:?}");
        }
    }
}
