//! The owner's reads of `connect_memory` (`commands.op_connect_memory`): which pages link to one, which entities have a
//! name, what the registry has for a relation, and what stands around a page. Python is the oracle. Every other operation,
//! and each shape that this port cannot decide as Python does, refuses.
//!
//! The vocabularies come in the frame (`read_engine_connect_state.connect_frame_state`), so no word of a registry is
//! held here. A request also carries the `read` and the `search` part, whose checks of the vault and of its derived
//! rows this one shares with a search.

mod candidates;
mod context;
mod entity;
mod graph;
mod inbound;
mod proximity;
mod relation;
mod structural;
mod suggest;

pub(crate) use candidates::{Candidate, FRONTMATTER_SOURCES, WIKILINK};
pub(crate) use relation::authored;
pub(crate) use structural::{Authored, Config as Graph, View, LIFT, SHARED_QUESTION, SHARED_SOURCES, SHARED_TARGET};
pub(crate) use suggest::{plain, Menu, Menus};

use std::cell::RefCell;
use std::collections::BTreeSet;
use std::ops::Deref;
use std::path::Path;
use std::time::Instant;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Map, Value};

use crate::fold;
use crate::json::J;
use crate::loose::Files;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::search;
use crate::silence::Silence;
use crate::store::{Control, Window, STORE_FILE};
use crate::yaml::{self, Y};

/// The `connect` part of a request's `state`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    /// The files that the vocabularies were read from: those of the `search` part, or the two are of different times.
    overlays: Value,
    /// `op_connect_memory`'s parameters with their defaults.
    defaults: Map<String, Value>,
    /// `relation_vocabulary.RELATION_CANDIDATE_LIMIT_MIN` and `_MAX`.
    limits: (i64, i64),
    links: inbound::Config,
    /// None when Python cannot read the registry of the entity types, or may not show it.
    entities: Option<entity::Config>,
    /// The same for the relations.
    relations: Option<relation::Config>,
}

/// A read the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    search: search::State,
    state: State,
    asked: Asked,
    deadline: Instant,
}

enum Asked {
    Inbound(inbound::Asked),
    Entity(entity::Asked),
    Relation(relation::Asked),
    /// Around a page. Its registries have a part of their own in the frame, which no other operation sends.
    Context(Box<graph::State>, context::Asked),
    Suggest(Box<suggest::Asked>),
}

/// The decisions that read no store.
pub fn admit(request: &Request, deadline: Instant) -> Result<Admitted, Reason> {
    let (read, search) = search::open(request, &["mcp"])?;
    let state = request.state.get("connect").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    if request.state.get("search").and_then(|search| search.get("overlays")) != Some(&state.overlays) {
        return Err(Reason::RegistrySkew);
    }
    let given = Given { args: request.args.as_object().ok_or(Reason::ArgsUnported)?, state: &state };
    let asked = match given.value("operation")?.as_str() {
        Some("inbound-links") => Asked::Inbound(inbound::asked(&given)?),
        Some("resolve-entity") => Asked::Entity(entity::asked(&given)?),
        Some("resolve-relation") => Asked::Relation(relation::asked(&given)?),
        // Python gives both operations one reply.
        Some("context" | "graph-context") => {
            let sent = request.state.get("graph_context").ok_or(Reason::NotPorted)?;
            let around = graph::State::deserialize(sent).map_err(|_| Reason::BadFrame)?;
            if around.overlays != state.overlays {
                return Err(Reason::RegistrySkew);
            }
            let asked = context::asked(&given)?;
            Asked::Context(Box::new(around), asked)
        }
        Some("suggest-relations") => Asked::Suggest(Box::new(suggest::asked(request, &given)?)),
        _ => return Err(Reason::NotPorted),
    };
    Ok(Admitted { read, search, state, asked, deadline })
}

/// The arguments of the call, over the defaults that Python gives them.
struct Given<'a> {
    args: &'a Map<String, Value>,
    state: &'a State,
}

impl Given<'_> {
    fn value(&self, name: &str) -> Result<&Value, Reason> {
        self.args.get(name).or_else(|| self.state.defaults.get(name)).ok_or(Reason::ArgsUnported)
    }

    /// A text or nothing.
    fn text(&self, name: &str) -> Result<Option<String>, Reason> {
        match self.value(name)? {
            Value::Null => Ok(None),
            Value::String(text) => Ok(Some(text.clone())),
            _ => Err(Reason::ArgsUnported),
        }
    }

    /// The limit that `relation_vocabulary.validate_candidate_limit` lets pass.
    fn limit(&self) -> Result<usize, Reason> {
        let (least, most) = self.state.limits;
        let limit = self.value("limit")?.as_i64().filter(|limit| (least..=most).contains(limit));
        limit.and_then(|limit| usize::try_from(limit).ok()).ok_or(Reason::ArgsUnported)
    }

    /// Every argument but `operation` and these is one that Python has, at its default.
    fn only(&self, read: &[&str]) -> Result<(), Reason> {
        let plain = |(name, value): (&String, &Value)| {
            name == "operation" || read.contains(&name.as_str()) || self.state.defaults.get(name) == Some(value)
        };
        if self.args.iter().all(plain) { Ok(()) } else { Err(Reason::ArgsUnported) }
    }
}

/// Serve the admitted read inside its window.
pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    read::custody_known(window, &admitted.read, &control)?;
    let revision = window.commit_seq;
    let sidecar = match &admitted.asked {
        Asked::Suggest(asked) => asked.vectors(admitted, window)?,
        _ => None,
    };
    window.read(Path::new(STORE_FILE))?;
    let conn = window.opened(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state: &admitted.read };
    let reader = Noting { reader, decided: RefCell::default() };
    let (reply, shown) = match &admitted.asked {
        Asked::Inbound(asked) => inbound::serve(&reader, admitted, asked)?,
        Asked::Entity(asked) => {
            overlays_held(&reader, &admitted.state.overlays)?;
            entity::serve(&reader, admitted.state.entities.as_ref().ok_or(Reason::RegistrySkew)?, asked)?
        }
        Asked::Relation(asked) => {
            let config = admitted.state.relations.as_ref().ok_or(Reason::RegistrySkew)?;
            relation::serve(&reader, admitted, config, asked)?
        }
        Asked::Context(around, asked) => context::serve(&reader, admitted, around, asked)?,
        Asked::Suggest(asked) => {
            let sidecar = sidecar.map(|name| window.opened(name)).transpose()?;
            suggest::serve(&reader, admitted, asked, sidecar)?
        }
    };
    let records = reader.records(shown)?;
    // A policy or a tombstone that landed while the pages were read would decide them anew.
    read::governance_inert(&admitted.read.vault)?;
    control.stop_reason().map_or(Ok(()), Err)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply,
        records,
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    })
}

/// A reader that notes each page whose row decides something in the reply, also one that the reply only counts or never
/// names. The door asks for the release of every such page. The note is made where the row is read, since a list made
/// where the reply is built would have to be kept equal to the reads by hand.
struct Noting<'a> {
    reader: Reader<'a>,
    decided: RefCell<BTreeSet<String>>,
}

impl<'a> Deref for Noting<'a> {
    type Target = Reader<'a>;

    fn deref(&self) -> &Reader<'a> {
        &self.reader
    }
}

impl Noting<'_> {
    fn decides(&self, path: &str) {
        self.decided.borrow_mut().insert(path.to_owned());
    }

    /// The records of the parts that the reply shows, and one without a part for each other page that was noted. A page
    /// beside the store, which can take a bare name from the page that was asked about, has no revision.
    fn records(&self, mut shown: Vec<Record>) -> Result<Vec<Record>, Reason> {
        let mut decided = self.decided.take();
        for record in &shown {
            decided.remove(&record.path);
        }
        for path in decided {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            let revision = revision(self, &path)?.unwrap_or_default();
            shown.push(Record { unit: path.clone(), path, revision, fragment: String::new(), whole: false });
        }
        Ok(shown)
    }
}

/// The store holds the overlay files that the vocabularies were read from. `search::current` asks this too, with the
/// derived rows, which not every read needs.
pub(crate) fn overlays_held(reader: &Reader, overlays: &Value) -> Result<(), Reason> {
    let overlays: Vec<(String, Option<String>)> = overlays
        .as_array()
        .and_then(|overlays| {
            let named = |overlay: &Value| Some((overlay["path"].as_str()?.to_owned(), overlay["sha256"].as_str().map(str::to_owned)));
            overlays.iter().map(named).collect()
        })
        .ok_or(Reason::BadFrame)?;
    for (path, sha256) in overlays {
        let held: Option<String> = reader
            .conn
            .prepare_cached("SELECT sha256 FROM store_pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
            .map_err(reader.fail(Reason::StoreError))?;
        if held != sha256 {
            return Err(Reason::RegistrySkew);
        }
    }
    Ok(())
}

/// A part of the reply with the page that it tells of, whose release the door decides. A page that the store does not
/// hold has no revision to name, so Python answers.
fn record(reader: &Reader, path: &str, shown: &J) -> Result<Record, Reason> {
    Ok(Record {
        path: path.to_owned(),
        unit: path.to_owned(),
        revision: revision(reader, path)?.ok_or(Reason::PageUnported)?,
        fragment: serde_json::to_string(shown).map_err(|_| Reason::StoreError)?,
        whole: false,
    })
}

fn revision(reader: &Reader, path: &str) -> Result<Option<i64>, Reason> {
    reader
        .conn
        .prepare_cached("SELECT revision FROM store_pages WHERE path = ?")
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::StoreError))
}

/// The bytes of a page (`vault.served_page_bytes`). A file that the store does not hold refuses.
fn bytes(reader: &Reader, path: &str) -> Result<Option<Vec<u8>>, Reason> {
    let held: Option<Vec<u8>> = reader
        .conn
        .prepare_cached("SELECT body FROM store_pages WHERE path = ?")
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::StoreError))?;
    if held.is_none() && read::present(&Path::new(&reader.state.vault.root).join(path))? {
        return Err(Reason::NameUnresolved);
    }
    Ok(held)
}

/// A page's header as `vault.parse_frontmatter` reads it.
enum Front {
    /// The page opens no header, or never closes it.
    None,
    Held(Y),
    /// A header that the port does not read. Python may read it, or take it for an empty one.
    Unread,
}

/// `text` has `\n` for each end of a line.
fn front(text: &str, control: &Control) -> Result<Front, Reason> {
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let Some(opened) = text.strip_prefix("---\n") else { return Ok(Front::None) };
    let empty = opened.strip_prefix('\n').unwrap_or(opened).strip_prefix("---");
    if empty.is_some_and(|rest| rest.is_empty() || rest.starts_with('\n')) {
        return Ok(Front::Held(Y::Map(Vec::new())));
    }
    let Some((header, _)) = read::split_frontmatter(text) else { return Ok(Front::None) };
    if !read::plain_text(header) {
        return Ok(Front::Unread);
    }
    match yaml::parse_while(header, &|| !control.late()) {
        Ok(front) => Ok(Front::Held(front)),
        Err(error) if error == yaml::STOPPED => Err(Reason::Deadline),
        Err(_) => Ok(Front::Unread),
    }
}

/// `entity_candidates.identity_key`: NFKC, the case fold, one space for each run of whitespace.
pub(crate) fn identity_key(text: &str) -> Result<String, Reason> {
    let folded = fold::label_key(text).ok_or(Reason::NameUnresolved)?;
    Ok(folded.split(fold::is_space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" "))
}

/// `page_ids.is_part_head`: the text has the shape of a short id without its version.
fn is_head(value: &str) -> bool {
    read::is_short_id(&format!("{value}.aaaa"))
}

/// Looks up the pages that a call names.
struct Lookup<'a> {
    reader: &'a Reader<'a>,
    deadline: Instant,
}

impl Lookup<'_> {
    /// `page_names.resolve_page`: the path of the page that `value` names, or `value` when it names none. The derived
    /// rows are whole. A name that a page has left, a name of two pages and one that a file outside the store may have
    /// stay with Python.
    fn page(&self, value: &str) -> Result<String, Reason> {
        let (reader, state) = (self.reader, self.reader.state);
        if value.is_empty() || read::py_strip(value) != value || value.chars().any(char::is_control) {
            return Err(Reason::NameUnresolved);
        }
        if let Some(id) = value.strip_prefix(&state.names.ref_prefix) {
            return if read::canonical_uuid(id) { self.owner(id) } else { Err(Reason::NameUnresolved) };
        }
        // The marks of a link make Python look up a part of the name first, and a reference has an older spelling.
        if value.contains(['[', ']', '|', '#', '\\', '{']) || value.contains("://") {
            return Err(Reason::NameUnresolved);
        }
        let prefix = state.vault.managed_prefix.as_str();
        for base in ["", prefix] {
            let stem = value.strip_suffix(".md").unwrap_or(value);
            for spelling in [format!("{base}{value}"), format!("{base}{stem}.md")] {
                if reader.stored(&spelling)? {
                    return if read::served_path(&spelling, state) { self.plain(&spelling, format!("{base}{value}")) }
                        else { Err(Reason::PageUnported) };
                }
                let file = Path::new(&state.vault.root).join(&spelling);
                if !file.is_dir() && read::present(&file)? {
                    return Err(Reason::NameUnresolved);
                }
            }
        }
        if read::is_short_id(value) {
            let owners = self.headed(value.split('.').next().unwrap_or(value))?;
            return match owners.into_iter().collect::<Vec<_>>().as_slice() {
                [path] => self.plain(path, path.clone()),
                // Python goes on to the pages without an id, by the hash of their path.
                _ => Err(Reason::NameUnresolved),
            };
        }
        let key = fold::title_key(value).ok_or(Reason::NameUnresolved)?;
        let whole: bool = reader
            .conn
            .query_row("SELECT (SELECT count(*) FROM pages) = (SELECT count(*) FROM wikilink_keys)", [], |row| row.get(0))
            .map_err(reader.fail(Reason::LinksBehind))?;
        if !whole {
            return Err(Reason::LinksBehind);
        }
        let mut titled = self.paths("SELECT path FROM wikilink_keys WHERE title_key = ?", &key)?;
        if self.shadowed(&key)? {
            return Err(Reason::NameUnresolved);
        }
        if titled.len() > 1 {
            // A corrected Source shares its title with its replacement as a rule.
            let silence = Silence::read(reader)?;
            let spoken: BTreeSet<String> = titled.iter().filter(|path| !silence.covers(path)).cloned().collect();
            // With each of them replaced the title still means them all.
            if !spoken.is_empty() {
                titled = spoken;
            }
        }
        if let Some(path) = titled.pop_first() {
            // A name that ends in `.md`, or that holds a slash, also asks for what a page has left.
            let sure = titled.is_empty() && !value.ends_with(".md") && !value.contains('/');
            return if !sure { Err(Reason::NameUnresolved) }
                else if read::served_path(&path, state) { self.plain(&path, path.clone()) }
                else { Err(Reason::PageUnported) };
        }
        let stem = value.rsplit('/').next().unwrap_or(value);
        let stem = stem.strip_suffix(".md").unwrap_or(stem);
        if !self.paths("SELECT path FROM prior_paths WHERE prior_stem = ?", stem)?.is_empty() {
            return Err(Reason::NameUnresolved);
        }
        let id = |c: char| c.is_ascii_hexdigit() || c == '-';
        if value.len() >= 32 && value.trim_start_matches("urn:").trim_start_matches("uuid:").trim_matches(['{', '}']).chars().all(id) {
            return Err(Reason::NameUnresolved);
        }
        if is_head(value) && !self.headed(value)?.is_empty() {
            return Err(Reason::NameUnresolved);
        }
        // No page has the name, so what matters is only that Python takes its spelling as it is.
        let below = value.strip_prefix(prefix).unwrap_or(value).strip_suffix(".md");
        let page = format!("{prefix}{}.md", below.unwrap_or(value.strip_prefix(prefix).unwrap_or(value)));
        let wrapper = prefix.trim_end_matches('/');
        let respelled = value.split_once('/').is_some_and(|(head, _)| {
            !wrapper.is_empty() && head != wrapper && fold::casefold(head).is_none_or(|head| Some(head) == fold::casefold(wrapper))
        });
        if respelled || !read::served_path(&page, state) {
            return Err(Reason::NameUnresolved);
        }
        self.plain(value, value.to_owned())
    }

    /// Whether a file outside the store has this title, or may have it. Where the vault is its own managed root the walk
    /// lists the stored pages too, so there it clears a title only when it met no other file.
    fn shadowed(&self, key: &str) -> Result<bool, Reason> {
        let files = Files::list(&self.reader.state.loose_rule(), self.deadline)?;
        let live = || !self.reader.control.late();
        if !files.titled(key, &live)? {
            return Ok(false);
        }
        for path in files.paths() {
            if !self.reader.stored(path)? {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// `named`, when no folder on the way to `path` is a link.
    fn plain(&self, path: &str, named: String) -> Result<String, Reason> {
        read::no_symlinks(self.reader.state, path).map(|()| named)
    }

    fn paths(&self, sql: &str, key: &str) -> Result<BTreeSet<String>, Reason> {
        let mut rows = self.reader.conn.prepare_cached(sql).map_err(self.reader.fail(Reason::LinksBehind))?;
        let paths = rows.query_map([key], |row| row.get(0)).and_then(Iterator::collect);
        paths.map_err(self.reader.fail(Reason::LinksBehind))
    }

    /// The one page that holds this id.
    fn owner(&self, id: &str) -> Result<String, Reason> {
        let mut owners = self.reader.owners(id)?.0;
        match (owners.pop_first(), owners.is_empty()) {
            (Some(path), true) if read::served_path(&path, self.reader.state) => self.plain(&path, path.clone()),
            _ => Err(Reason::NameUnresolved),
        }
    }

    /// The pages whose stored id has this head.
    fn headed(&self, head: &str) -> Result<BTreeSet<String>, Reason> {
        let (leading, end) = read::head_range(head);
        let mut pages = BTreeSet::new();
        for id in self.reader.ids_in(&leading, &end)? {
            if read::id_head(Some(&id), "") == head {
                pages.insert(self.owner(&id)?);
            }
        }
        Ok(pages)
    }
}
