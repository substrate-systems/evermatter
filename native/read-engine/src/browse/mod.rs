//! `browse_memory` for the vault's owner: one folder in pages (`list`), or the shape of a folder (`overview`).
//!
//! The reply joins the pages of the store with the files that the store does not own. Python is the oracle
//! (`commands.op_browse_memory`). The names, the limits and the layout come in `state.browse`, and whatever Python
//! may answer in another way, or as an error, leaves the request to Python.

pub(crate) mod history;
mod layer;
pub(crate) mod list;
mod overview;
pub(crate) mod walk;

use std::path::{Path, PathBuf};

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use crate::calendar::Day;
use crate::collection::proof;
use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status};
use crate::read;
use crate::store::{Control, Window, STORE_FILE};
use crate::yaml;
use layer::Layer;
use walk::{Rules, Tree, UNSEEN};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct State {
    pub(crate) layout: Layout,
    families: Vec<Family>,
    names: Names,
    pub(crate) release: Release,
    pub(crate) private_names: bool,
    list: list::Limits,
    days: Days,
    overview: overview::Limits,
    /// `mutation_terminal.CONTROL_OPERATIONS`.
    controls: Vec<String>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Layout {
    pub(crate) kind: String,
    /// The folder that holds the managed root in the nested layout.
    wrapper: String,
    /// The folders at the top that the root layout does not manage.
    outside: Vec<String>,
}

impl Layout {
    fn root(&self) -> bool {
        self.kind == "root"
    }

    /// `kbdir.managed_root_key`.
    pub(crate) fn managed(&self) -> &str {
        if self.root() { "" } else { &self.wrapper }
    }
}

/// One descriptor of `reserved_paths.internal_state_registry`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Family {
    stored: bool,
    replica: bool,
    exact: Vec<String>,
    trees: Vec<String>,
    patterns: Vec<String>,
    tree_patterns: Vec<String>,
    leaf_patterns: Vec<String>,
    component_patterns: Vec<String>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Names {
    governance: String,
    overlay: String,
    conflict_copy: String,
    attachments: String,
    raw: String,
    payload: String,
    claim: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Release {
    pub(crate) whole: bool,
    pub(crate) asks: bool,
    tables_open: bool,
    pub(crate) pending_key: String,
    /// The collections of the store, while the overview asks (`ownership.current`). Null where Python cannot tell.
    owned: Option<Vec<layer::Entry>>,
}

/// The process's own zone (`datetime.fromtimestamp`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Days {
    /// `[from, offset]` in seconds, by the Unix time that each offset starts to hold from.
    offsets: Vec<(i64, i64)>,
    until: i64,
}

/// The whole second of a time, with the fraction rounded to microseconds first as `datetime` does.
fn whole_second(time: f64) -> i64 {
    let whole = time.trunc();
    let carried = ((time - whole) * 1e6).round_ties_even() >= 1e6;
    whole as i64 + i64::from(carried)
}

fn day_at(second: i64) -> Option<String> {
    const EPOCH: i64 = 719_163;
    Day::from_ordinal(EPOCH + second.div_euclid(86_400)).map(Day::iso)
}

impl Days {
    /// `datetime.fromtimestamp(time).date().isoformat()`.
    fn local(&self, time: f64) -> Result<String, Reason> {
        let second = whole_second(time);
        let known = self.offsets.partition_point(|(from, _)| *from <= second);
        if known == 0 || second >= self.until {
            return Err(Reason::PageUnported);
        }
        day_at(second + self.offsets[known - 1].1).ok_or(Reason::PageUnported)
    }
}

/// `datetime.fromtimestamp(time, tz=UTC).date().isoformat()`.
fn utc_day(time: f64) -> Result<String, Reason> {
    if time < 0.0 {
        return Err(Reason::PageUnported);
    }
    day_at(whole_second(time)).ok_or(Reason::PageUnported)
}

pub struct Admitted {
    state: State,
    vault: read::Vault,
    root: PathBuf,
    work: Work,
}

enum Work {
    List(list::Args),
    Overview(overview::Args),
}

/// The arguments of `op_browse_memory`. An argument of another type is Python's to judge.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Args {
    path: Option<String>,
    mode: Option<String>,
    max_depth: Option<i64>,
    #[serde(default)]
    include_hidden: bool,
    samples: Option<i64>,
    #[serde(default)]
    recursive: bool,
    limit: Option<i64>,
    cursor: Option<String>,
}

fn arguments(args: &Value) -> Result<Args, Reason> {
    // None is no value of these in Python, and it would read as one left out here.
    let nulls = ["mode", "max_depth", "samples"];
    if nulls.iter().any(|name| args.get(name).is_some_and(Value::is_null)) {
        return Err(Reason::ArgsUnported);
    }
    Args::deserialize(args).map_err(|_| Reason::ArgsUnported)
}

pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let owner = read::admit_owner(request, &["mcp"])?;
    let args = arguments(&request.args)?;
    let state: State = request
        .state
        .get("browse")
        .and_then(|value| State::deserialize(value).ok())
        .ok_or(Reason::BadFrame)?;
    let vault = &owner.vault;
    if !vault.store_mode {
        return Err(Reason::FileMode);
    }
    if !vault.held_fs {
        return Err(Reason::HeldFs);
    }
    let root = PathBuf::from(&vault.root);
    let laid_out = match state.layout.kind.as_str() {
        "nested" => Path::new(&vault.managed) == root.join(&state.layout.wrapper),
        "root" => Path::new(&vault.managed) == root,
        _ => false,
    };
    if vault.custody || !root.is_absolute() || !laid_out {
        return Err(Reason::VaultLayout);
    }
    if !state.release.whole {
        return Err(Reason::NotOwner);
    }
    if state.private_names {
        return Err(Reason::Surface);
    }
    read::governance_inert(vault)?;
    let work = match args.mode.as_deref() {
        Some("list") => Work::List(list::Args::of(&args, &state)?),
        None | Some("overview") => Work::Overview(overview::Args::of(&args, &state)?),
        Some(_) => return Err(Reason::ArgsUnported),
    };
    Ok(Admitted { state, vault: owner.vault, root, work })
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    let store = proof::identity(request);
    let conn = window.read(Path::new(STORE_FILE))?;
    let vault = Vault::open(&admitted.state, &admitted.vault.layer_roots, &admitted.root, conn, &control, &store)?;
    match &admitted.work {
        Work::List(args) => vault.settled(&args.folder, args.recursive)?,
        Work::Overview(args) => vault.settled(&args.folder, true)?,
    }
    let (reply, mut records) = match &admitted.work {
        Work::List(args) => list::serve(&vault, args)?,
        Work::Overview(args) => overview::serve(&vault, args)?,
    };
    vault.decided(&mut records);
    // A tombstone or a policy that landed while the files were read would decide them anew.
    read::governance_inert(&admitted.vault)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents: Vec::new(),
        revision: window.commit_seq,
        timings: Default::default(),
    })
}

/// Whether the store holds a collection. One that is being created or moved leaves the request to Python.
pub(crate) fn collections(conn: &Connection, pending: &str, control: &Control) -> Result<bool, Reason> {
    let fail = |_| control.stop_reason().unwrap_or(Reason::StoreError);
    let waiting: bool = conn
        .query_row("SELECT EXISTS(SELECT 1 FROM store_meta WHERE key = ?)", [pending], |row| row.get(0))
        .map_err(fail)?;
    if waiting {
        return Err(Reason::CollectionPending);
    }
    conn.query_row("SELECT EXISTS(SELECT 1 FROM collections)", [], |row| row.get(0)).map_err(fail)
}

/// A page's row, without its text.
#[derive(Clone, Debug)]
struct Row {
    path: String,
    size: i64,
    mtime_ns: i64,
    revision: i64,
}

/// The end of a range of paths that start with a prefix.
fn past(prefix: &str) -> String {
    format!("{prefix}\u{10ffff}")
}

fn prefix(folder: &str) -> String {
    if folder.is_empty() { String::new() } else { format!("{folder}/") }
}

pub(crate) struct Vault<'a> {
    pub(crate) state: &'a State,
    pub(crate) conn: &'a Connection,
    pub(crate) tree: Tree<'a>,
    pub(crate) rules: Rules<'a>,
    layer: Layer<'a>,
    pub(crate) collections: bool,
}

impl<'a> Vault<'a> {
    /// The vault as this snapshot has it. Refuses where Python cannot tell whose the files of its collections are.
    pub(crate) fn open(
        state: &'a State,
        layer_roots: &[String],
        root: &Path,
        conn: &'a Connection,
        control: &'a Control,
        store: &'a proof::Identity,
    ) -> Result<Vault<'a>, Reason> {
        let release = &state.release;
        let owned = release.owned.as_deref();
        if release.asks && owned.is_none() {
            return Err(Reason::CollectionPending);
        }
        let vault = Vault {
            state,
            conn,
            tree: Tree::open(root, control)?,
            rules: Rules::new(state, layer_roots)?,
            layer: Layer::new(conn, control, owned.unwrap_or_default(), &state.controls, store)?,
            // Python asks for the release of each file where the store may route one.
            collections: collections(conn, &release.pending_key, control)? || release.asks,
        };
        if release.asks {
            vault.layer.agrees()?;
        }
        Ok(vault)
    }
}

impl Vault<'_> {
    /// Every file of a collection that a walk of the folder can meet is published (`Layer::settled`).
    pub(crate) fn settled(&self, folder: &str, deep: bool) -> Result<(), Reason> {
        if self.state.release.asks { self.layer.settled(folder, deep) } else { Ok(()) }
    }

    /// A file that decided a part of the reply counts, whether the reply names it or not.
    pub(crate) fn decided(&self, records: &mut Vec<Record>) {
        let more = self.layer.records(records);
        records.extend(more);
    }

    pub(crate) fn fail(&self, _error: rusqlite::Error) -> Reason {
        self.tree.check().err().unwrap_or(Reason::StoreError)
    }

    /// `read.holds_folder`.
    fn holds(&self, folder: &str) -> Result<bool, Reason> {
        let from = prefix(folder);
        self.conn
            .prepare_cached("SELECT EXISTS(SELECT 1 FROM store_pages WHERE path >= ? AND path < ?)")
            .and_then(|mut found| found.query_row([&from, &past(&from)], |row| row.get(0)))
            .map_err(|error| self.fail(error))
    }

    fn row(&self, path: &str) -> Result<Option<Row>, Reason> {
        self.conn
            .prepare_cached("SELECT path, size, mtime_ns, revision FROM store_pages WHERE path = ?")
            .and_then(|mut found| found.query_row([path], Row::of).optional())
            .map_err(|error| self.fail(error))
    }

    /// The rows below a folder, in the order of their paths.
    fn rows(&self, folder: &str) -> Result<Vec<Row>, Reason> {
        let from = prefix(folder);
        self.conn
            .prepare_cached(
                "SELECT path, size, mtime_ns, revision FROM store_pages WHERE path >= ? AND path < ? ORDER BY path",
            )
            .and_then(|mut found| found.query_map([&from, &past(&from)], Row::of)?.collect())
            .map_err(|error| self.fail(error))
    }

    pub(crate) fn body(&self, path: &str) -> Result<Vec<u8>, Reason> {
        self.tree.check()?;
        self.conn
            .prepare_cached("SELECT body FROM store_pages WHERE path = ?")
            .and_then(|mut found| found.query_row([path], |row| row.get(0)))
            .map_err(|error| self.fail(error))
    }

    /// The folder that a call names stands where Python looks for it, and holds what Python reads: a folder of the
    /// disk that its path spells, or one that the store alone holds. Any other is an error that Python words.
    fn target(&self, folder: &str) -> Result<(), Reason> {
        self.rules.folder(folder)?;
        if folder.is_empty() {
            return Ok(());
        }
        let stored = self.holds(folder)?;
        if self.rules.look(folder)?.page {
            // At a page's path the store decides what there is.
            let binary: bool = self
                .conn
                .query_row("SELECT EXISTS(SELECT 1 FROM store_binaries WHERE path = ?)", [folder], |row| row.get(0))
                .map_err(|error| self.fail(error))?;
            if !stored || binary || self.row(folder)?.is_some() {
                return Err(UNSEEN);
            }
        }
        match self.tree.folder(folder)? {
            Some(_) if self.tree.spelled(folder)? => Ok(()),
            None if stored => Ok(()),
            _ => Err(UNSEEN),
        }
    }

    /// Whether the port can say that Python reports a name that it leaves out: `browse_omission_visibility` hides one
    /// that a container, a registry table, a RAW original or a collection may own.
    fn reported(&self, path: &str) -> Result<(), Reason> {
        let normal = crate::fold::nfkc(path).ok_or(UNSEEN)?;
        if self.guarded(path)? || self.payload(&normal) || path.to_ascii_lowercase().ends_with(".yaml") {
            return Err(Reason::Governance);
        }
        if self.rules.layered(path)? { Err(Reason::CollectionShape) } else { Ok(()) }
    }

    /// `document_containers.in_payload_tree` for a path in its NFKC spelling.
    fn payload(&self, normal: &str) -> bool {
        normal.split(['/', '\\']).any(|part| part.to_lowercase().ends_with(&self.state.names.payload))
    }

    /// `raw_protection.marked`, which reads the escapes of a URL too.
    pub(crate) fn guarded(&self, path: &str) -> Result<bool, Reason> {
        let mut plain = Vec::new();
        let mut rest = path.as_bytes();
        while let Some((byte, after)) = rest.split_first() {
            let hex = after.get(..2).filter(|_| *byte == b'%').and_then(|pair| std::str::from_utf8(pair).ok());
            match hex.and_then(|pair| u8::from_str_radix(pair, 16).ok()) {
                Some(value) => {
                    plain.push(value);
                    rest = &after[2..];
                }
                None => {
                    plain.push(*byte);
                    rest = after;
                }
            }
        }
        let plain = String::from_utf8_lossy(&plain).to_lowercase();
        Ok(plain.contains(&self.state.names.raw))
    }

    /// Python releases this file to the owner under an empty policy (`egress._decide_path`). `text` is the file's own
    /// when it is a Markdown page. A file that depends on another page, or that this port cannot tell, refuses.
    pub(crate) fn released(&self, path: &str, text: Option<&[u8]>) -> Result<(), Reason> {
        debug_assert_eq!(text.is_some(), walk::markdown(path));
        if self.guarded(path)? || self.payload(&crate::fold::nfkc(path).ok_or(UNSEEN)?) {
            return Err(Reason::Governance);
        }
        if !self.state.release.tables_open && path.to_ascii_lowercase().ends_with(".yaml") {
            return Err(Reason::Governance);
        }
        // Python shows a file of a collection only while its bytes are the store's current render of the collection.
        if self.collections && self.rules.layered(path)? {
            if !self.state.release.asks {
                return Err(Reason::CollectionShape);
            }
            self.layer.owns(path, text)?;
        }
        if let Some(text) = text {
            unclaimed(text, &self.state.names.claim)?;
        }
        self.companion(path, text.is_some())
    }

    /// The page that may bind a file to a container makes no claim. Python looks for that page under the spelling that
    /// it opens the whole path by (`document_containers.parent_binding_for_path`), and not beside the file as written.
    /// Where the two differ, any page there refuses.
    fn companion(&self, path: &str, read: bool) -> Result<(), Reason> {
        let opened = self.rules.opened(path)?;
        let page = if walk::markdown(&opened) { opened.clone() } else { format!("{opened}.md") };
        // Python finds a name that it keeps as written by the names on the disk, in any spelling.
        if self.rules.kept_as_written(&page)? && self.tree.twinned(&page, |name| self.rules.name_key(name))? {
            return Err(UNSEEN);
        }
        // The caller read this very page.
        if read && page == path {
            return Ok(());
        }
        match self.held(&page)? {
            Some(_) if opened != path => Err(UNSEEN),
            Some(bytes) => unclaimed(&bytes, &self.state.names.claim),
            None => Ok(()),
        }
    }

    /// The bytes of a page, from the store where that alone says whether there is one.
    pub(crate) fn held(&self, page: &str) -> Result<Option<Vec<u8>>, Reason> {
        if self.rules.look(page)?.page {
            return if self.row(page)?.is_some() { self.body(page).map(Some) } else { Ok(None) };
        }
        let (folder, name) = page.rsplit_once('/').unwrap_or(("", page));
        let Some(folder) = self.tree.folder(folder)? else { return Ok(None) };
        let Some(seen) = self.tree.entry(&folder, name)? else { return Ok(None) };
        self.tree.file(&folder, name, &seen, true).map(Some)
    }
}

/// The header of a page binds neither the page nor the file beside it to a container. `claim` is the key that does.
pub(crate) fn unclaimed(bytes: &[u8], claim: &str) -> Result<(), Reason> {
    let text = String::from_utf8_lossy(bytes);
    let Some(header) = header(&text) else { return Ok(()) };
    if header.contains(claim) {
        return Err(Reason::Governance);
    }
    // An escape in a quoted key can spell the claim in another way.
    if header.contains('\\') {
        let keys = match yaml::parse(&plain_header(header)?) {
            Ok(yaml::Y::Map(entries)) => entries,
            Ok(_) => Vec::new(),
            Err(_) => return Err(Reason::PageUnported),
        };
        if keys.iter().any(|(key, _)| *key == claim) {
            return Err(Reason::Governance);
        }
    }
    Ok(())
}

impl Row {
    fn of(row: &rusqlite::Row) -> rusqlite::Result<Row> {
        Ok(Row { path: row.get(0)?, size: row.get(1)?, mtime_ns: row.get(2)?, revision: row.get(3)? })
    }
}

/// The text between the fences of a page's header (`vault._FM_PATTERN`), or None when the page has none.
fn header(text: &str) -> Option<&str> {
    let text = text.strip_prefix('\u{feff}').unwrap_or(text).strip_prefix("---")?;
    let line = |text: &str| if text.starts_with("\r\n") { Some(2) } else { text.starts_with('\n').then_some(1) };
    let text = &text[line(text)?..];
    let closes = |at: usize| {
        text[at..].strip_prefix("---").is_some_and(|rest| rest.is_empty() || line(rest).is_some())
    };
    if closes(0) {
        return Some("");
    }
    let found = text.match_indices('\n').find(|(at, _)| closes(at + 1))?.0;
    Some(text[..found].strip_suffix('\r').unwrap_or(&text[..found]))
}

/// A header with the line ends that the YAML port reads. Python's reader stops at characters that the port may pass.
fn plain_header(header: &str) -> Result<String, Reason> {
    let text = header.replace("\r\n", "\n");
    if read::plain_text(&text) { Ok(text) } else { Err(Reason::PageUnported) }
}

/// The record of a file that the reply names. A file beside the store has no revision.
pub(crate) fn record(path: &str, revision: Option<i64>, fragment: &J) -> Result<Record, Reason> {
    Ok(Record {
        path: path.to_owned(),
        unit: path.to_owned(),
        revision: revision.unwrap_or_default(),
        fragment: serde_json::to_string(fragment).map_err(|_| Reason::StoreError)?,
        whole: false,
    })
}
