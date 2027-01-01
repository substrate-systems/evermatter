//! A text that the caller wants kept as a file of its own, with a page beside it (`commands.op_preserve`).
//!
//! The file has the text's exact bytes. Whatever Python would change, refuse or find taken goes back to it.

use std::collections::{BTreeMap, BTreeSet};
use std::ffi::CString;
use std::io::ErrorKind;
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use rusqlite::{Connection, OpenFlags, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use super::rules::Rules;
use super::{evidence_filed, evidence_page, filed, keeps_links, listed, listing, named_page, ACTIVITY, SOURCES};
use crate::derive::carriers;
use crate::derive::inputs::Inputs;
use crate::derive::page::MEMORY;
use crate::derive::temporal::DateTime;
use crate::derive::unicode::{casefold, class, is_alnum, lower, nfc, strip, Class};
use crate::edge::text::evidence::{original, Inspected, Sidecar};
use crate::edge::text::{shared, SharedEdit};
use crate::json::J;
use crate::note::page::stored;
use crate::note::routing::Routing;
use crate::note::{back, require};
use crate::protocol::Reason::{
    ArgsUnported, DerivationBehind, Governance, PageUnported, StoreError, Surface, VaultLayout,
};
use crate::save::plan::{Bytes, Plan, Write};
use crate::save::rotation::rotate;
use crate::save::secrets::Secrets;
use crate::save::terminal::{committed, dashed};
use crate::save::{Refusal, Request};
use crate::sha256::hex_digest;

/// How the audit rows name the save.
const COMMAND: &str = "preserve_evidence";
/// The most bytes of a folder's or a file's name, and what the page's name adds to the file's.
const NAME: usize = 255;
const PAGE: &str = ".md";
/// What no name may hold (`preserve._INVALID_PATH_CHARS`), beside the control characters.
const INVALID: [char; 9] = ['<', '>', ':', '"', '/', '\\', '|', '?', '*'];
/// Free space that is left to the saves of others, which may take it between this look and the commit.
const SPARE: u64 = 64 << 20;

/// The public tool's arguments (`public_tools.SaveEvidence`). A field that this engine does not know gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Wire<T = String> {
    scope: String,
    category: String,
    pub(super) name: T,
    text: T,
    pub(super) description: Option<String>,
    title: Option<String>,
    domain: Option<String>,
    files: Option<Vec<super::filed::Handle>>,
    upload: Option<super::UploadFile>,
    sensitivity: Option<Vec<String>>,
    options: Option<serde_json::Map<String, Value>>,
    /// How long the reply is. The door makes the reply from the stored terminal.
    #[serde(rename = "detail")]
    _detail: Option<crate::save::wire::Detail>,
}

/// What Python states of the vault's originals (`evermatter.save_state_evidence`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Tree {
    /// Whether an original is a plain file here, and its page has no class of its own.
    pub(super) is_sound: bool,
    pub(super) vault: PathBuf,
    pub(super) stage: PathBuf,
    /// The free space below which Python refuses an original, and the file that says how much of it uploads still take.
    floor: Option<u64>,
    credits: PathBuf,
    /// The folder of the originals, the name that a page gives it, and what it calls one of them.
    tree: String,
    tree_name: String,
    label: String,
    tag: String,
    /// The kind of source of a page that nobody gave one, and the kinds that give their pages no class.
    kind: String,
    pub(super) plain_kinds: BTreeSet<String>,
    title_mark: (String, String),
    /// The endings that the engine takes, each with its media kind and its content type.
    endings: BTreeMap<String, (Option<String>, Option<String>)>,
    /// The keys that a page's topics may name as they stand.
    domains: BTreeSet<String>,
    /// The names that some systems keep for devices.
    devices: BTreeSet<String>,
    /// How the answer says that nobody gave the page a class, and who reads it. None where a policy says that.
    basis: String,
    disclosure: Option<Vec<(String, String)>>,
}

/// The part of the notes' rules that this save uses.
#[derive(Deserialize)]
struct Routed {
    routing: Routing,
}

/// What a save of an original is planned from, once the store is the one that it was read from.
pub(super) struct Vault {
    inputs: Inputs,
    pub(super) rules: Rules,
    pub(super) tree: Tree,
}

/// The file that the save keeps, wherever its bytes are.
pub(super) struct Original<'a> {
    pub(super) sha256: &'a str,
    pub(super) size: u64,
    pub(super) media: Option<&'a str>,
    pub(super) preview_requested_sha256: Option<&'a str>,
    /// The kind of source that its page names.
    pub(super) kind: &'a str,
    pub(super) inspected: Option<&'a Inspected>,
    /// Whether a later worker reads its text, and its page says so.
    pub(super) is_pending: bool,
    pub(super) bytes: Bytes,
}

/// What the save writes, and the names that its answer gives.
pub(super) struct Kept {
    pub(super) writes: Vec<Write>,
    pub(super) path: String,
    pub(super) page: String,
    /// The page's id.
    pub(super) id: String,
    /// What Python's text door says of the collections. Its file door does not ask.
    routed: Option<J>,
}

pub fn evidence(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    if filed::is_asked(request) {
        return evidence_filed::plan(request, store);
    }
    let vault = open(request, store)?;
    let wire = read(&request.args, &vault.rules.secrets, &vault.tree)?;
    let (media, content_type) = &vault.tree.endings[&ending(&wire.name)];
    let (sha256, size) = (hex_digest(wire.text.as_bytes()), wire.text.len() as u64);
    let file = Original {
        sha256: &sha256,
        size,
        media: media.as_deref(),
        preview_requested_sha256: None,
        kind: &vault.tree.kind,
        inspected: None,
        is_pending: false,
        bytes: Bytes::Here(original(&wire.text)),
    };
    let kept = keep(request, store, &vault, &wire, file)?;

    let text = |text: &str| J::str(text);
    let mut leaf = vec![
        ("path", text(&kept.path)),
        ("stored_path", text(&kept.path)),
        ("sidecar_path", text(&kept.page)),
        ("ref", J::Str(format!("{MEMORY}{}", kept.id))),
        ("state", text("stored")),
        ("outcome", text("stored")),
        ("warnings", J::Arr(Vec::new())),
        ("size", J::Int(size as i64)),
        ("hash", text(&sha256)),
        ("hash_algorithm", text("sha256")),
        ("media_id", J::Str(format!("sha256:{sha256}"))),
        ("content_type", content_type.as_deref().map_or(J::Null, J::str)),
        ("sensitivity", vault.tree.sensitivity()?),
    ];
    leaf.extend(kept.routed.map(|route| ("records_routing", route)));
    let answer = committed(&request.given, ("path", text(&kept.path)), 0, J::obj(leaf), &[]);
    Ok(vault.plan(COMMAND, kept.writes, kept.page, answer))
}

/// What every save of an original asks first of the call and the store.
pub(super) fn open(request: &Request, store: &Connection) -> Result<Vault, Refusal> {
    // Another caller has a ceiling and an answer of its own.
    require(request.principal.unrestricted, Governance)?;
    let inputs = request.inputs()?;
    request.agrees(inputs.hold(store)?, "a page that the state was read from changed since")?;
    let (rules, tree): (Rules, Tree) = (request.stated("source")?, request.stated("evidence")?);
    request.agrees(tree.is_sound, "the vault does more with an original than keep it")?;
    tree.sensitivity()?;
    require(stored(store, &rules.manifest)?.is_some(), VaultLayout)?;
    Ok(Vault { inputs, rules, tree })
}

impl Tree {
    /// What the answer says of the page's classes.
    pub(super) fn sensitivity(&self) -> Result<J, Refusal> {
        let disclosure = self.disclosure.as_ref().ok_or_else(|| back(Governance))?;
        Ok(J::obj([
            ("classes", J::Arr(Vec::new())),
            ("basis", J::str(&self.basis)),
            ("disclosure", J::obj(disclosure.iter().map(|(name, value)| (name.as_str(), J::str(value))))),
        ]))
    }
}

impl Vault {
    /// `page` is the page of the kept file, whose one save Python counts and whose due items it refreshes.
    pub(super) fn plan(self, operation: &str, writes: Vec<Write>, page: String, answer: J) -> Plan {
        Plan {
            operation: operation.to_owned(),
            writes,
            reads: Vec::new(),
            relations: None,
            landings: Vec::new(),
            entities: self.rules.entities.clone(),
            meta: Vec::new(),
            records: None,
            derived: Some(Arc::new(self.inputs)),
            collection_free: true,
            governed: Some(page),
            intents: Vec::new(),
            finish: Box::new(move |_| answer),
        }
    }
}

/// The file, its page and the lines of the vault's index and log, once Python would keep the file under this name.
pub(super) fn keep(
    request: &Request,
    store: &Connection,
    vault: &Vault,
    wire: &Wire,
    file: Original,
) -> Result<Kept, Refusal> {
    let Vault { inputs, rules, tree } = vault;
    let given = &request.given;
    let description = wire.description.as_deref().map(strip).filter(|text| !text.is_empty());
    let title = evidence_page::title(wire.title.as_deref(), description)?;
    // The title is one line, and may be cut. Either can make a credential of what was none in the text of the call.
    require(!title.as_deref().is_some_and(|title| rules.secrets.may_be_in(title)), ArgsUnported)?;
    let folder = format!("{}/{}/{}", tree.tree, wire.scope, wire.category);
    let path = format!("{folder}/{}", wire.name);
    let page = format!("{path}{PAGE}");
    is_free(store, tree, wire, &path, inputs)?;
    is_new(store, tree, file.sha256)?;
    has_room(tree, file.size)?;

    let family = [&wire.scope, &wire.category].map(|name| lower(name).replace(' ', "-"));
    let tags: Vec<String> = [tree.tag.clone()].into_iter().chain(family).collect();
    let is_text = matches!(file.bytes, Bytes::Here(_));
    let routed = if is_text { routed(request, store, inputs, tree, &wire.name, &tags, description)? } else { None };
    let id = dashed(given.ids().take()?)?;
    let now = DateTime { micros: 0, ..DateTime::at(given.at_ns) };
    let second = now.iso('T').replace("+00:00", "Z");
    let sidecar = Sidecar {
        id: (&rules.id_field, &id),
        title: title.as_deref(),
        title_mark: (&tree.title_mark.0, &tree.title_mark.1),
        label: &tree.label,
        kind: file.kind,
        captured: &second,
        topics: wire.domain.as_slice(),
        folders: [&tree.tree_name, &wire.scope, &wire.category],
        tags: &tags,
        description,
        name: &wire.name,
        path: &path,
        sha256: file.sha256,
        size: file.size,
        media: file.media,
        preview_requested_sha256: file.preview_requested_sha256,
        inspected: file.inspected,
        is_pending: file.is_pending,
    };
    let body = sidecar.page().ok_or_else(|| back(PageUnported))?;
    let mut writes = vec![Write::Create { page: named_page(&page)?, plain: None, body }];
    writes.extend(activity(store, inputs, rules, wire, &path, description, (&given.day, &second))?);
    rotate(store, inputs, &mut writes, &rules.log, None)?;
    // Python's batch keeps its pages first.
    writes.push(Write::Original {
        page: named_page(&path)?,
        stage: tree.stage.clone(),
        bytes: file.bytes,
        sha256: file.sha256.to_owned(),
        size: file.size,
    });
    Ok(Kept { writes, path, page, id, routed })
}

/// The call of a text, once Python would keep every word of it as it stands.
fn read(args: &Value, secrets: &Secrets, tree: &Tree) -> Result<Wire, Refusal> {
    let wire = said(args, secrets, tree)?;
    require(tree.endings.contains_key(&ending(&wire.name)), ArgsUnported)?;
    Ok(wire)
}

/// The call of a text or a file, once Python would keep its words and its names as they stand.
pub(super) fn said(args: &Value, secrets: &Secrets, tree: &Tree) -> Result<Wire, Refusal> {
    let wire = Wire::<String>::deserialize(args).map_err(|_| back(ArgsUnported))?;
    let is_bare = wire.files.is_none() && wire.upload.is_none() && wire.sensitivity.is_none() && wire.options.is_none();
    require(is_bare && !wire.text.is_empty(), ArgsUnported)?;
    let is_kept = |name: &String| {
        let device = lower(name.split('.').next().unwrap_or_default());
        is_name(name) && !name.ends_with('.') && !tree.devices.contains(&device)
    };
    require([&wire.scope, &wire.category, &wire.name].into_iter().all(is_kept), ArgsUnported)?;
    let is_file = wire.name.len() + PAGE.len() <= NAME;
    require(is_file && wire.domain.as_ref().is_none_or(|key| tree.domains.contains(key)), ArgsUnported)?;
    let said = [&wire.title, &wire.description];
    for text in said.into_iter().flatten() {
        require(is_plain(text), ArgsUnported)?;
    }
    let is_clean = |text: &String| !secrets.may_be_in(text);
    require(is_clean(&wire.text) && said.into_iter().flatten().all(is_clean), ArgsUnported)?;
    Ok(wire)
}

/// Whether a page may hold `text`. Python reads an origin comment as attribution, and links lead to pages that the answer
/// would name. A mark that parts lines for Python and not here would part the log's entry.
pub(super) fn is_plain(text: &str) -> bool {
    let is_odd = |c: char| c.is_control() && c != '\n' && c != '\t' || matches!(c, '\u{2028}' | '\u{2029}');
    !text.contains(is_odd) && !text.contains("[[") && !carriers::may_carry(text)
}

/// Whether `name` names a folder or a file as it stands, in a tree that is nobody else's. A mark at the start or an
/// escape may lead into a reserved one.
fn is_name(name: &str) -> bool {
    let is_plain = |c: char| {
        let is_seen = !c.is_control() && (c.is_ascii() || !matches!(class(c), Class::Unassigned) && !is_hidden(c));
        is_seen && !INVALID.contains(&c) && c != '%'
    };
    !name.is_empty()
        && name.len() <= NAME
        && strip(name) == name
        && !name.starts_with(['_', '.'])
        && !name.contains(".sync-conflict-")
        && !name.contains("[[")
        && name.chars().all(is_plain)
}

/// A character of a class outside letters, marks, numbers and symbols that may be a format or a private one. The common
/// punctuation of Unicode is none.
pub(super) fn is_hidden(c: char) -> bool {
    let is_latin = matches!(c, '\u{a1}'..='\u{ac}' | '\u{ae}'..='\u{bf}');
    let is_general = matches!(c, '\u{2010}'..='\u{2027}' | '\u{2030}'..='\u{205e}');
    let is_wide = matches!(c, '\u{3001}'..='\u{3003}' | '\u{3008}'..='\u{3011}' | '\u{3014}'..='\u{301f}');
    let is_full_width = matches!(c, '\u{ff01}'..='\u{ff0f}');
    class(c) == Class::Other && !(is_latin || is_general || is_wide || is_full_width)
}

/// The ending of a file's name with its dot, in lower case. Empty where it has none.
pub(super) fn ending(name: &str) -> String {
    name.rfind('.').filter(|at| *at > 0).map(|at| lower(&name[at..])).unwrap_or_default()
}

/// Refuses a save whose folders or file have another spelling here, and one whose names are taken.
fn is_free(store: &Connection, tree: &Tree, wire: &Wire, path: &str, inputs: &Inputs) -> Result<(), Refusal> {
    let folder = is_single(store, tree, wire)?;
    let page = format!("{}{PAGE}", wire.name);
    for other in beside(store, &tree.vault, &folder)? {
        require(other != wire.name && other != page, PageUnported)?;
        if [&wire.name, &page].iter().any(|name| spelled(name) == spelled(&other)) {
            return Err(Refusal::CaseTwin);
        }
    }
    require(!inputs.loose_files.contains(&format!("{path}{PAGE}")), PageUnported)?;
    // A page that moved keeps its old name, and that of its file.
    let bare = |path: &str| spelled(path.strip_suffix(PAGE).unwrap_or(path));
    let mut left = store.prepare("SELECT prior_path FROM prior_paths")?;
    for prior in left.query_map([], |row| row.get::<_, String>(0))? {
        require(bare(&prior?) != bare(path), PageUnported)?;
    }
    Ok(())
}

/// The folder of the save, once no folder on the way to it from the top of the vault has a twin
/// (`vault.folder_split_warnings`).
fn is_single(store: &Connection, tree: &Tree, wire: &Wire) -> Result<String, Refusal> {
    // A name without what parts its words: a folder that differs from another one only by that is taken for it. That
    // holds in the tree alone (`vault.separator_rule_applies`).
    let words = |name: &str| spelled(name).chars().filter(|c| is_alnum(*c)).collect::<String>();
    let own = tree.tree.split('/').map(|name| (name, false));
    let mut folder = String::new();
    for (name, is_in_tree) in own.chain([(wire.scope.as_str(), true), (wire.category.as_str(), true)]) {
        let is_twin = |other: &String| {
            other != name && (spelled(other) == spelled(name) || is_in_tree && words(other) == words(name))
        };
        if beside(store, &tree.vault, &folder)?.iter().any(is_twin) {
            return Err(Refusal::CaseTwin);
        }
        folder = if folder.is_empty() { name.to_owned() } else { format!("{folder}/{name}") };
    }
    Ok(folder)
}

/// `vault_name_key`.
fn spelled(name: &str) -> String {
    casefold(&nfc(name))
}

/// The paths of a table from one on. No bound that may be absent: SQLite would then read the whole index.
fn from(table: &str) -> String {
    format!("SELECT path FROM {table} WHERE path >= ?1 ORDER BY path")
}

/// The names in a folder, in the store and on the disk. A stored page may have no file yet, and a folder with only
/// other files has no page. Of a folder in it only the first path is read.
pub(super) fn beside(store: &Connection, vault: &Path, folder: &str) -> Result<BTreeSet<String>, Refusal> {
    let below = if folder.is_empty() { String::new() } else { format!("{folder}/") };
    let mut found = BTreeSet::new();
    for table in ["store_pages", "store_binaries"] {
        let mut paths = store.prepare(&from(table))?;
        let mut next = Some(below.clone());
        while let Some(start) = next.take() {
            let mut rows = paths.query([start])?;
            while let Some(row) = rows.next()? {
                let path: String = row.get(0)?;
                let Some(rest) = path.strip_prefix(&below) else {
                    break;
                };
                let (name, is_folder) = rest.split_once('/').map_or((rest, false), |(name, _)| (name, true));
                found.insert(name.to_owned());
                if is_folder {
                    // `0` follows `/`, so this is the first path that is not in the folder.
                    next = Some(format!("{below}{name}0"));
                    break;
                }
            }
        }
    }
    let listed = match std::fs::read_dir(vault.join(folder)) {
        Ok(listed) => listed,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(found),
        Err(_) => return Err(back(PageUnported)), // no folder, or one that nobody can read
    };
    for entry in listed {
        let name = entry.map_err(|_| back(StoreError))?.file_name();
        found.insert(name.into_string().map_err(|_| back(PageUnported))?);
    }
    Ok(found)
}

/// Refuses bytes that a page or a file of the vault has already: Python then adds the family to that page, or finds that
/// the caller may not know of it.
pub(super) fn is_new(store: &Connection, tree: &Tree, sha256: &str) -> Result<(), Refusal> {
    let is_there = |sql: &str, value: &str| store.query_row(sql, [value], |_| Ok(())).optional();
    let held = "SELECT 1 WHERE EXISTS (SELECT 1 FROM pages WHERE payload_hash = ?1) \
                OR EXISTS (SELECT 1 FROM store_binaries WHERE sha256 = ?1)";
    require(is_there(held, sha256)?.is_none(), ArgsUnported)?;
    // A page whose rows are still to come may have them.
    let owed = "SELECT 1 FROM store_derivation_queue WHERE path > ?1 || '/' AND path < ?1 || '0'";
    require(is_there(owed, &tree.tree)?.is_none(), DerivationBehind)
}

/// Refuses a file for which the volume may lack the room that Python leaves free (`media_capacity.upload_room`).
pub(super) fn has_room(tree: &Tree, size: u64) -> Result<(), Refusal> {
    let Some(floor) = tree.floor else {
        return Ok(());
    };
    // First what others were promised: a checkpoint between the two looks then counts twice, and never not at all.
    let (credit, growth) = if tree.credits.exists() { promised(&tree.credits)? } else { (0, 0) };
    let path = CString::new(tree.vault.as_os_str().as_bytes()).map_err(|_| back(StoreError))?;
    // SAFETY: an all-zero `statvfs` is a valid value, and the call fills it from a path that lives through it.
    let mut volume: libc::statvfs = unsafe { std::mem::zeroed() };
    // SAFETY: as above.
    require(unsafe { libc::statvfs(path.as_ptr(), &mut volume) } == 0, StoreError)?;
    #[allow(clippy::unnecessary_cast)] // another system has other widths
    let (blocks, fragment, block) = (volume.f_bavail as u64, volume.f_frsize as u64, volume.f_bsize as u64);
    let unit = if fragment == 0 { block } else { fragment }.max(1);
    let growth = growth.div_ceil(unit).saturating_mul(unit);
    let needed =
        [credit, growth, size.saturating_mul(2), SPARE].iter().fold(floor, |sum, part| sum.saturating_add(*part));
    // A full volume is no fault of the store. It is a vault that this engine does not save to.
    require(blocks.saturating_mul(fragment) >= needed, VaultLayout)
}

/// What the ledger of the uploads keeps free: the copies of the uploads under way, and what the database has still to
/// grow at its next checkpoint (`media_capacity._store_pages`).
fn promised(credits: &Path) -> Result<(u64, u64), Refusal> {
    let credits = Connection::open_with_flags(credits, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let count = |bytes: i64| u64::try_from(bytes).unwrap_or(0);
    let credit = count(credits.query_row("SELECT COALESCE(SUM(peak), 0) FROM credit_total", [], |row| row.get(0))?);
    // An old ledger gets this table with its next reservation.
    let has_pages = "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'store_pages'";
    if credits.query_row(has_pages, [], |_| Ok(())).optional()?.is_none() {
        return Ok((credit, 0));
    }
    let pages = "SELECT database_path, target_bytes FROM store_pages WHERE id = 1";
    let kept = credits.query_row(pages, [], |row| Ok((row.get::<_, String>(0)?, row.get(1)?))).optional()?;
    let Some((database, target)) = kept else {
        return Ok((credit, 0));
    };
    let size = match std::fs::metadata(database) {
        Ok(file) => file.len(),
        Err(error) if error.kind() == ErrorKind::NotFound => 0,
        Err(_) => return Err(back(StoreError)),
    };
    Ok((credit, count(target).saturating_sub(size)))
}

/// The collection of Records that the page belongs to in part (`semantic_writes._records_routing_from_terms`).
///
/// Python also keeps the page as an open question of a collection that it belongs to, so where one is weighed at all,
/// the save is Python's.
fn routed(
    request: &Request,
    store: &Connection,
    inputs: &Inputs,
    tree: &Tree,
    name: &str,
    tags: &[String],
    description: Option<&str>,
) -> Result<Option<J>, Refusal> {
    let mut routing = request.stated::<Routed>("note")?.routing;
    routing.words.unicode = Some(inputs.versions.unicode);
    request.agrees(routing.fits(store)?, "the store's collections are not the ones of the state")?;
    let title = format!("{}: {name}", tree.label);
    let written = [title.as_str()].into_iter().chain(tags.iter().map(String::as_str)).chain(description);
    let (found, basis) =
        routing.find(store, written, [("type", vec!["source".to_owned()]), ("tags", tags.to_vec())])?;
    require(found.is_none() && basis.is_empty(), Surface)?;
    Ok(None)
}

/// The lines of the vault's index and of the log. Python counts the listed pages with each save, and a count that is
/// behind is its own to put right.
fn activity(
    store: &Connection,
    inputs: &Inputs,
    rules: &Rules,
    wire: &Wire,
    path: &str,
    description: Option<&str>,
    (day, second): (&str, &str),
) -> Result<Vec<Write>, Refusal> {
    let Wire { scope, category, name, .. } = wire;
    for page in [&rules.sources_index, &rules.index, &rules.log] {
        keeps_links(store, inputs, rules.is_inside, page)?;
    }
    let read = |page| Ok::<_, Refusal>(stored(store, page)?.ok_or_else(|| back(VaultLayout))?.text);
    let counts = listing::sources(store, &rules.sources, &rules.on_disk, &rules.scratch, &inputs.loose_files)?;
    let (index, sources) = (read(&rules.index)?, read(&rules.sources_index)?);
    let is_same = |text: &str, edit| {
        Ok::<_, Refusal>(shared::apply(&[edit], text.as_bytes(), &mut None)?.bytes() == text.as_bytes())
    };
    let is_in_step = if counts.is_empty() {
        let none = SharedEdit::Counted { row: SOURCES.to_owned(), value: "0".to_owned() };
        is_same(&index, none)? && !sources.contains("\n- ")
    } else {
        let (folders, counted) = listed(rules, &counts)?;
        is_same(&sources, folders)? && is_same(&index, counted)?
    };
    require(is_in_step && rules.listed.stands(store, &index)?, DerivationBehind)?;
    let line =
        format!("- {day} — `{}` (evidence, {scope}/{category}, mobile via evermatter)", inputs.layout.relative(path));
    let mut text = format!("> Mobile preserve via evermatter. scope={scope}, category={category}, filename={name}.");
    if let Some(description) = description {
        text.push_str(&format!(" Description: {}", evidence_page::logged(description)));
    }
    let top = SharedEdit::Recent { section: ACTIVITY.to_owned(), line };
    let log = SharedEdit::Log {
        heading: format!("## [{second}] preserve | {}", inputs.layout.relative(path)),
        text,
        names_trim: false,
    };
    [(&rules.index, top), (&rules.log, log)]
        .into_iter()
        .map(|(page, edit)| Ok(Write::Shared { page: named_page(page)?, edits: vec![edit] }))
        .collect()
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn tree(vault: &Path) -> Tree {
        serde_json::from_value(json!({
            "is_sound": true, "vault": vault, "stage": vault, "floor": null, "credits": vault.join("none"),
            "tree": "Kept", "tree_name": "Kept", "label": "Kept", "tag": "kept", "kind": "other",
            "title_mark": ["a", "b"], "endings": {".txt": ["text", "text/plain"]}, "domains": ["tides"],
            "plain_kinds": [], "devices": ["con"], "basis": "none", "disclosure": [],
        }))
        .unwrap()
    }

    fn asked(fields: Value) -> Result<Wire, Refusal> {
        let mut args =
            json!({"scope": "Harbor watch", "category": "Lamp logs", "name": "wicks.txt", "text": "Nine\r\n"});
        args.as_object_mut().unwrap().extend(fields.as_object().unwrap().clone());
        reads(&args)
    }

    fn reads(args: &Value) -> Result<Wire, Refusal> {
        read(args, &Default::default(), &tree(Path::new("/none")))
    }

    /// Python cleans, refuses or keeps these elsewhere. A core that saved one would leave a file that Python never makes.
    #[test]
    fn a_call_that_python_does_not_take_as_it_stands_goes_back() {
        for refused in [
            json!({"files": []}),
            json!({"upload": {}}),
            json!({"options": {}}),
            json!({"sensitivity": []}),
            json!({"unheard": 1}),
            json!({"text": ""}),
            json!({"domain": "Tides"}),
            json!({"description": "see [[Tide log]]"}),
            json!({"description": "one\rtwo"}),
            json!({"description": "one\u{2028}two"}),
            json!({"title": "one\u{0}"}),
        ] {
            assert!(asked(refused.clone()).is_err(), "{refused}");
        }
        for name in [
            "wicks",
            ".txt",
            "wicks.md",
            "wicks.csv",
            " wicks.txt",
            "wicks.txt ",
            "a/wicks.txt",
            "wicks?.txt",
            "a\u{7}.txt",
            "a\u{200b}.txt",
            "a\u{202e}.txt",
            "_wicks.txt",
            "wick%5F.txt",
            "a.sync-conflict-1.txt", "con.txt",
            "[[a]].txt",
        ] {
            assert!(asked(json!({"name": name})).is_err(), "{name:?}");
        }
        let long = format!("{}.txt", "w".repeat(249));
        assert!(asked(json!({"name": long})).is_err(), "the page's name would be too long");
        for folder in ["", ".", "..", "con", "Con.old", "Harbor.", "a/b", "_Schema", " harbor"] {
            assert!(asked(json!({"scope": folder})).is_err(), "{folder:?}");
            assert!(asked(json!({"category": folder})).is_err(), "{folder:?}");
        }
        for kept in
            [json!({"name": "Tide — 港口.TXT"}), json!({"domain": "tides"}), json!({"text": "\n", "detail": "full"})]
        {
            assert!(asked(kept.clone()).is_ok(), "{kept}");
        }
    }

    fn store(pages: &[&str], files: &[&str]) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        let tables = "CREATE TABLE store_pages(path TEXT PRIMARY KEY, body BLOB) STRICT;
                      CREATE TABLE store_binaries(path TEXT PRIMARY KEY, sha256 TEXT) STRICT;
                      CREATE TABLE pages(path TEXT, payload_hash TEXT); CREATE TABLE store_derivation_queue(path TEXT);";
        store.execute_batch(tables).unwrap();
        for page in pages {
            store.execute("INSERT INTO store_pages(path) VALUES (?1)", [page]).unwrap();
        }
        for file in files {
            store.execute("INSERT INTO store_binaries VALUES (?1, 'digest of ' || ?1)", [file]).unwrap();
        }
        store
    }

    /// A folder that only the disk or only the store knows must be found, or a second spelling of it comes to be.
    #[test]
    fn the_names_beside_come_from_the_store_and_the_disk() {
        let disk = std::env::temp_dir().join(format!("evidence-names-{}", std::process::id()));
        std::fs::create_dir_all(disk.join("Kept/On disk")).unwrap();
        let store = store(&["Kept/Harbor/a.md", "Kept/b.md", "Keptsake/c.md", "Kept.md"], &["Kept/Files/d/e.txt"]);
        let names = |folder| beside(&store, &disk, folder).unwrap().into_iter().collect::<Vec<_>>();
        assert_eq!(names("Kept"), ["Files", "Harbor", "On disk", "b.md"]);
        assert_eq!(names("Kept/Files"), ["d"]);
        assert_eq!(names("Kept/None"), [""; 0]);
        assert_eq!(names(""), ["Kept", "Kept.md", "Keptsake"]);
        std::fs::remove_dir_all(&disk).unwrap();
    }

    /// Names that sort around the `/` of a folder. A step over the folder that goes too far loses one of them, and the
    /// file with it is overwritten or gets a twin.
    #[test]
    fn a_step_over_a_folder_loses_no_name_beside_it() {
        let pages =
            ["Kept/a b/1.md", "Kept/a.md", "Kept/a/1.md", "Kept/a/b/2.md", "Kept/a/z.md", "Kept/a0.md", "Kept/b.md"];
        let store = store(&pages, &["Kept/a-b/1.txt", "Kept/a/1.txt", "Kept/a0", "Kept/a0b/1.txt", "Kept0"]);
        let names = |folder| beside(&store, Path::new("/none"), folder).unwrap().into_iter().collect::<Vec<_>>();
        assert_eq!(names("Kept"), ["a", "a b", "a-b", "a.md", "a0", "a0.md", "a0b", "b.md"]);
        assert_eq!(names("Kept/a"), ["1.md", "1.txt", "b", "z.md"]);
        assert_eq!(names(""), ["Kept", "Kept0"]);
    }

    /// Each save asks this of both tables for each folder on its way: a scan would read every path of the vault.
    #[test]
    fn the_names_beside_are_searched_in_the_index() {
        let store = store(&[], &[]);
        for table in ["store_pages", "store_binaries"] {
            let plan = format!("EXPLAIN QUERY PLAN {}", from(table));
            let mut steps = store.prepare(&plan).unwrap();
            let steps: Vec<String> = steps.query_map([""], |row| row.get(3)).unwrap().map(Result::unwrap).collect();
            let is_search = |step: &String| step.starts_with("SEARCH") && step.contains("COVERING INDEX");
            assert!(steps.len() == 1 && steps.iter().all(is_search), "{steps:?}");
        }
    }

    /// Python's answer warns of a folder that has a twin, from the top of the vault on.
    #[test]
    fn a_twin_of_any_folder_on_the_way_goes_back() {
        let wire = asked(json!({})).unwrap();
        let mut tree = tree(Path::new("/none"));
        tree.tree = "Harbor café/Kept".to_owned();
        let single = |page: &str| is_single(&store(&[page], &[]), &tree, &wire);
        for twin in [
            "harbor café/a.md",
            "Harbor cafe\u{301}/a.md",
            "Harbor café/kept/a.md",
            "Harbor café/Kept/Harbor Watch/a.md",
            "Harbor café/Kept/Harbor-watch/a.md",
            "Harbor café/Kept/Harbor watch/lamp_logs/a.md",
        ] {
            assert_eq!(single(twin), Err(Refusal::CaseTwin), "{twin}");
        }
        // Above the tree Python takes a folder by its exact words.
        for other in
            ["Harbor-café/a.md", "Harborcafé/a.md", "Harbor café/Kept-/a.md", "Harbor café/Kept/Harbor watch/a.md"]
        {
            assert_eq!(single(other).as_deref(), Ok("Harbor café/Kept/Harbor watch/Lamp logs"), "{other}");
        }
    }

    /// Python adds the family to the page that has the bytes. A second copy would be one that no later reader can tell
    /// from the first.
    #[test]
    fn bytes_that_the_vault_holds_go_back() {
        let tree = tree(Path::new("/none"));
        let store = store(&[], &["Kept/a.txt"]);
        assert_eq!(is_new(&store, &tree, "digest of Kept/a.txt"), Err(back(ArgsUnported)));
        assert_eq!(is_new(&store, &tree, "other"), Ok(()));
        store.execute("INSERT INTO pages VALUES ('Kept/b.txt.md', 'page')", []).unwrap();
        assert_eq!(is_new(&store, &tree, "page"), Err(back(ArgsUnported)));
        store.execute("INSERT INTO store_derivation_queue VALUES ('Notes/c.md')", []).unwrap();
        assert_eq!(is_new(&store, &tree, "other"), Ok(()));
        store.execute("INSERT INTO store_derivation_queue VALUES ('Kept/c.txt.md')", []).unwrap();
        assert_eq!(is_new(&store, &tree, "other"), Err(back(DerivationBehind)));
    }

    #[test]
    fn a_volume_without_the_room_that_python_leaves_free_goes_back() {
        let mut tree = tree(&std::env::temp_dir());
        assert_eq!(has_room(&tree, u64::MAX), Ok(()), "a vault without a floor");
        tree.floor = Some(0);
        assert_eq!(has_room(&tree, u64::MAX), Err(back(VaultLayout)));
        tree.floor = Some(1 << 60);
        assert_eq!(has_room(&tree, 1), Err(back(VaultLayout)));
        assert_ne!(VaultLayout.status(), crate::protocol::Status::Error, "a full volume is no fault of the store");
    }

    /// The ledger keeps the size that the database is to have. Counted whole it would send every save back for good.
    #[test]
    fn only_what_the_database_has_still_to_grow_is_kept_free() {
        let folder = std::env::temp_dir().join(format!("evidence-room-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let (ledger, database) = (folder.join("ledger"), folder.join("database"));
        let credits = Connection::open(&ledger).unwrap();
        credits.execute_batch("CREATE TABLE credit_total(peak INTEGER); INSERT INTO credit_total VALUES (7)").unwrap();
        assert_eq!(promised(&ledger), Ok((7, 0)), "an old ledger");
        let pages = "CREATE TABLE store_pages(id INTEGER, database_path TEXT, target_bytes INTEGER)";
        credits.execute_batch(pages).unwrap();
        assert_eq!(promised(&ledger), Ok((7, 0)), "a ledger without a target");
        credits.execute("INSERT INTO store_pages VALUES (1, ?1, 5000)", [database.to_str().unwrap()]).unwrap();
        assert_eq!(promised(&ledger), Ok((7, 5000)), "a database that is not there");
        std::fs::write(&database, [0; 4000]).unwrap();
        assert_eq!(promised(&ledger), Ok((7, 1000)));
        std::fs::write(&database, [0; 6000]).unwrap();
        assert_eq!(promised(&ledger), Ok((7, 0)));

        // A target beyond any volume, of which all but a part has been grown into.
        let mut tree = tree(&folder);
        (tree.floor, tree.credits) = (Some(0), ledger);
        std::fs::File::create(&database).unwrap().set_len(1 << 42).unwrap();
        credits.execute("UPDATE store_pages SET target_bytes = ?1", [(1_i64 << 42) + 1]).unwrap();
        assert_eq!(has_room(&tree, 1), Ok(()));
        std::fs::write(&database, []).unwrap();
        assert_eq!(has_room(&tree, 1), Err(back(VaultLayout)));
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
