//! `compile_proposal.py`: the scaffold of one note from captured Sources, with the pages that it could link.

use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::Read;
use std::path::Path;
use std::sync::LazyLock;

use regex::Regex;
use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::{Map, Value};

use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::{self, Identity};
use crate::search::links::{Found, Links};
use crate::search::query::space;
use crate::search::{calendar_day, words, Snapshot};
use crate::yaml::{self, Y};

use super::coverage::Source;
use super::related::{self, canon, Draft};
use super::State;

/// What the title of a captured Source starts with (`_suggest_title`).
const SOURCE_MARK: &str = "Source: ";
/// How many pages `propose_compilation` looks for, and how many it names.
const NEIGHBOURS: i64 = 6;
const CONNECTIONS: usize = 5;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// The type of the note, unless most Sources are of a kind that leans to another one (`_suggest_note_type`).
    note_type: String,
    leaning: HashMap<String, String>,
    /// The scaffold of each of these types, before the title and after it (`_render_outline`).
    outlines: HashMap<String, [String; 2]>,
    /// `_suggest_title`: without a title, the text around two of them, and what stands for the others.
    untitled: String,
    pair: [String; 3],
    more: String,
    excerpt_chars: usize,
    scaffold_chars: usize,
    least_chars: usize,
    /// The prefixes of a reference to a page's id, in either scheme.
    ref_prefixes: Vec<String>,
    /// `source_corrections`: the size of a receipt and how many corrections are followed.
    receipt_bytes: u64,
    hops: usize,
    /// The mark in a name that keeps the page of a protected original apart, and the end of the name of a page beside a
    /// Markdown original.
    protected: String,
    notes_suffix: String,
}

pub struct Asked {
    sources: Vec<String>,
    title: Option<String>,
}

impl Asked {
    pub fn read(args: &Map<String, Value>) -> Result<Asked, Reason> {
        super::only(args, &["sources", "suggested_title"])?;
        let sources = args.get("sources").and_then(Value::as_array).filter(|sources| !sources.is_empty());
        let text = |source: &Value| source.as_str().map(str::to_owned).ok_or(Reason::ArgsUnported);
        let sources = sources.ok_or(Reason::ArgsUnported)?.iter().map(text).collect::<Result<_, _>>()?;
        Ok(Asked { sources, title: super::text(args, "suggested_title")?.filter(|title| !title.is_empty()) })
    }
}

/// A Source that was found, on the page that speaks for it now.
struct Held {
    path: String,
    title: String,
    front: Y,
    body: String,
    revision: i64,
}

impl Held {
    /// The path as the reply names it.
    fn name(&self) -> &str {
        self.path.strip_suffix(".md").unwrap_or(&self.path)
    }
}

pub fn propose(from: &Snapshot, state: &State, asked: &Asked) -> Result<(J, Vec<Record>), Reason> {
    let config = &state.compilation;
    let mut warnings = Vec::new();
    let mut held = Vec::new();
    for source in &asked.sources {
        match locate(from, config, source)? {
            Some(source) => held.push(source),
            None => warnings.push(format!("source unavailable, skipped: {source}")),
        }
    }
    if held.is_empty() {
        return Err(Reason::ArgsUnported);
    }
    let title = asked.title.clone().unwrap_or_else(|| config.title(held.iter().map(|source| source.title.as_str())));
    let kinds: Vec<&str> = held.iter().filter_map(|source| written(&source.front, "source_type")).collect();
    let note_type = config.note_type(&kinds);
    let body = held.iter().map(|source| source.body.as_str()).collect::<Vec<_>>().join("\n\n");
    let prefix = from.reader.state.vault.managed_prefix.as_str();
    let cited: HashSet<String> = held.iter().map(|source| canon(source.name(), prefix)).collect();
    let draft = Draft { title: &title, prose: &body, path: None, limit: NEIGHBOURS, vault: false };
    let mut connections = Vec::new();
    let mut records = Vec::new();
    for related::Related { page, .. } in related::suggest(from, &state.related, &draft, |_| Ok(cited))? {
        let captured = page.page_type.as_deref().map_or(Ok(false), |kind| from.search.captures(kind))?;
        // A page that is left out for its type leaves a trace too: the ones after it move up.
        if !captured && connections.len() < CONNECTIONS {
            let shown = J::str(&page.path);
            records.push(super::record(&page.path, page.revision, &shown)?);
            connections.push(shown);
        }
    }
    let [before, after] = config.outlines.get(note_type).ok_or(Reason::RegistrySkew)?;
    let names: Vec<&str> = held.iter().map(Held::name).collect();
    let excerpts = excerpts(state, &held, &mut warnings, &mut records)?;
    let reply = J::obj([
        ("suggested_note_type", J::str(note_type)),
        ("suggested_title", J::str(&title)),
        ("suggested_sources", J::Arr(names.iter().map(|name| J::str(*name)).collect())),
        ("suggested_connections", J::Arr(connections)),
        ("outline_scope", J::str("optional_single_destination")),
        ("candidate_status", J::str("unreviewed")),
        ("outline_markdown", J::Str(format!("{before}{title}{after}"))),
        ("semantic_compilation", state.coverage.guidance(&names)),
        ("source_excerpts", J::Arr(excerpts)),
        ("warnings", J::Arr(warnings.into_iter().map(J::Str).collect())),
    ]);
    Ok((reply, records))
}

/// `_source_excerpts`: each Source with its opening, as far as the bound that they share pays for it.
fn excerpts(
    state: &State,
    held: &[Held],
    warnings: &mut Vec<String>,
    records: &mut Vec<Record>,
) -> Result<Vec<J>, Reason> {
    let config = &state.compilation;
    let funded = held.len().min(config.scaffold_chars / config.least_chars.max(1));
    let mut left = config.scaffold_chars;
    let mut items = Vec::new();
    for (at, source) in held.iter().enumerate() {
        let share = (at < funded).then(|| config.excerpt_chars.min(left / (funded - at)));
        let Held { path, title, front, body, revision } = source;
        let described = state.coverage.describe(&Source { path, title, front, body }, share)?;
        left = left.saturating_sub(described.taken);
        let mut item = vec![("path".to_owned(), J::str(source.name()))];
        item.extend(described.shown);
        let item = J::Obj(item);
        records.push(super::record(path, *revision, &item)?);
        items.push(item);
    }
    if funded < held.len() {
        warnings.push(format!(
            "excerpt omitted for {} source(s): the scaffold's total excerpt bound is {} characters; \
             compile fewer sources at once",
            held.len() - funded,
            config.scaffold_chars
        ));
    }
    Ok(items)
}

impl Config {
    /// `_suggest_title`.
    fn title<'t>(&self, titles: impl Iterator<Item = &'t str>) -> String {
        let bare = |title: &'t str| title.strip_prefix(SOURCE_MARK).unwrap_or(title).trim_matches(space);
        let titles: Vec<&str> = titles.filter(|title| !title.is_empty()).map(bare).collect();
        match titles.as_slice() {
            [] => self.untitled.clone(),
            [title] => (*title).to_owned(),
            [first, second, others @ ..] => {
                let [before, between, after] = &self.pair;
                let more = if others.is_empty() { "" } else { self.more.as_str() };
                format!("{before}{first}{between}{second}{after}{more}")
            }
        }
    }

    /// `_suggest_note_type`: at least half of the written kinds decide.
    fn note_type(&self, kinds: &[&str]) -> &str {
        let leads = |kind: &str| kinds.iter().filter(|held| **held == kind).count() >= kinds.len().div_ceil(2);
        let leaning = self.leaning.iter().find(|(kind, _)| !kinds.is_empty() && leads(kind));
        leaning.map_or(&self.note_type, |(_, note_type)| note_type)
    }

    /// `memory_refs.canonical_id`.
    fn named_id<'v>(&self, reference: &'v str) -> Option<&'v str> {
        let id = self.ref_prefixes.iter().find_map(|prefix| reference.strip_prefix(prefix.as_str()))?;
        read::canonical_uuid(id).then_some(id)
    }

    /// Whether a page beside the Markdown file at `path` makes Python compare the two (`_require_canonical_page`), or
    /// whether the name is one of a protected original, whose rules are not ported.
    fn paired(&self, root: &Path, path: &str) -> Result<bool, Reason> {
        if path.contains('%') || path.to_lowercase().contains(&self.protected) {
            return Err(Reason::PageUnported);
        }
        let bare = path.strip_suffix(".md").unwrap_or(path);
        for beside in [format!("{bare}{}", self.notes_suffix), format!("{path}.md")] {
            if read::present(&root.join(beside))? {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// The id and the path of the page that replaced the Source with this `id`, when it has a receipt
    /// (`source_corrections._receipt`). A receipt that Python may not accept refuses.
    fn successor(&self, receipts: &str, id: &str) -> Result<Option<(String, String)>, Reason> {
        static TIME: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})T([01][0-9]|2[0-3])(:[0-5][0-9]){2}(\.[0-9]{3}|\.[0-9]{6})?(Z|[+-](0[0-9]|1[0-4]):[0-5][0-9])?$")
                .expect("a constant pattern")
        });
        let file = Path::new(receipts).join(format!("{id}.json"));
        if !read::present(&file)? {
            return Ok(None);
        }
        let plain = std::fs::symlink_metadata(&file).is_ok_and(|found| found.is_file());
        let mut raw = Vec::new();
        let read = File::open(&file).and_then(|file| file.take(self.receipt_bytes + 1).read_to_end(&mut raw));
        if !plain || read.is_err() || raw.len() as u64 > self.receipt_bytes {
            return Err(Reason::Replaced);
        }
        let receipt: Receipt = serde_json::from_slice(&raw).map_err(|_| Reason::Replaced)?;
        let hash = receipt.expected_hash.len() == 64
            && receipt.expected_hash.bytes().all(|digit| digit.is_ascii_digit() || (b'a'..=b'f').contains(&digit));
        let reason = !receipt.reason.trim_matches(space).is_empty() && receipt.reason.chars().count() <= 2048;
        let day = TIME.captures(&receipt.timestamp).and_then(|found| calendar_day(found.get(1)?.as_str()));
        if receipt.version != 1 || self.named_id(&receipt.old_ref) != Some(id) || !hash || !reason || day.is_none() {
            return Err(Reason::Replaced);
        }
        let new = self.named_id(&receipt.new_ref).ok_or(Reason::Replaced)?;
        Ok(Some((new.to_owned(), receipt.new_path)))
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Receipt {
    version: i64,
    old_ref: String,
    new_ref: String,
    new_path: String,
    expected_hash: String,
    reason: String,
    timestamp: String,
}

/// A front matter value that is text.
fn written<'y>(front: &'y Y, key: &str) -> Option<&'y str> {
    match front.get(key) {
        Some(Y::Str(text)) => Some(text),
        _ => None,
    }
}

/// The page that speaks for the source that the caller names, or none when Python skips it because no page has the name.
fn locate(from: &Snapshot, config: &Config, source: &str) -> Result<Option<Held>, Reason> {
    let inner = source.strip_prefix("[[").and_then(|inner| inner.strip_suffix("]]")).unwrap_or(source);
    let name = inner.split('|').next().unwrap_or(inner).trim_matches(space);
    // A heading stays in the name that Python looks for, and a reference names a page by its id: neither is ported.
    if source.trim_matches(space) != source || name.contains(['#', '[', ']', '\\']) || name.contains("://") || !words::portable(name) {
        return Err(Reason::NameUnresolved);
    }
    let links = Links::new(from.reader, from.pages.silence()?, from.pages.behind()?, from.pages.passages).with_files();
    let path = match links.resolve(name)? {
        Found::One(page) => page.path,
        Found::Unsure(pages) if !pages.is_empty() => return Err(Reason::NameUnresolved),
        // No page has the name, or several have it.
        Found::Nothing | Found::Unsure(_) => {
            return if nowhere(from, &links, name)? { Ok(None) } else { Err(Reason::NameUnresolved) };
        }
    };
    let (path, front) = current(from, config, path)?;
    let page = from.pages.page(&path)?;
    let stored = from.pages.stored(&path, &page)?;
    if stored.attributed || !from.pages.recalled(&path)? {
        return Err(Reason::PageUnported);
    }
    Ok(Some(Held { path, title: page.title.clone(), front, body: stored.body, revision: stored.revision }))
}

/// Whether nothing is at the paths that a name spells: no page, no file outside the store and no row of a collection.
fn nowhere(from: &Snapshot, links: &Links, name: &str) -> Result<bool, Reason> {
    let vault = &from.reader.state.vault;
    let key = name.strip_suffix(".md").unwrap_or(name).trim_matches(space).trim_matches('/');
    // Python takes a name that still ends in `.md` for the whole path of a page.
    let whole = key.is_empty() || key.ends_with(".md");
    if whole || !key.split('/').all(|part| !part.is_empty() && read::plain_segment(part)) {
        return Ok(false);
    }
    for path in [format!("{key}.md"), format!("{}{key}.md", vault.managed_prefix)] {
        let at = Path::new(&vault.root).join(&path);
        if from.reader.stored(&path)? || read::present(&at)? || spelled_otherwise(&at)? {
            return Ok(false);
        }
    }
    Ok(!key.contains('/') || !links.retired(key)?)
}

/// Whether the folder of a path holds the path's name in other letters: decomposed as a Mac writes them, or as signs that
/// stand for them. Python finds the file by any of them (`reserved_paths.resolve_physical_relative`).
pub(crate) fn spelled_otherwise(path: &Path) -> Result<bool, Reason> {
    let folder = path.parent().ok_or(Reason::VaultLayout)?;
    let entries = match std::fs::read_dir(folder) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        entries => entries.map_err(|_| Reason::VaultLayout)?,
    };
    for entry in entries {
        let name = entry.map_err(|_| Reason::VaultLayout)?.file_name();
        let name = name.to_str().and_then(fold::nfkc).ok_or(Reason::NameUnresolved)?;
        if path.file_name().is_some_and(|own| own == name.as_str()) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// `source_corrections.resolve_current`: the page itself, or the last one of the pages that replaced it, with its front
/// matter. Every step that Python would refuse refuses here, and so does a name with a doubled ending.
fn current(from: &Snapshot, config: &Config, path: String) -> Result<(String, Y), Reason> {
    let state = from.reader.state;
    let root = Path::new(&state.vault.root);
    let mut path = path;
    // The id that the next page must hold, and the one that it must say it replaces.
    let mut expected: Option<(String, String)> = None;
    let mut seen = HashSet::new();
    for _ in 0..=config.hops {
        if related::doubled(&path) {
            return Err(Reason::NameUnresolved);
        }
        if !related::plain(from, &path)? {
            return Err(Reason::PageUnported);
        }
        let front = header(from, &path)?;
        let id = match read::identity(&front, &state.names.identity_keys)? {
            Identity::Valid(id) => Some(id),
            Identity::Missing => None,
        };
        if let Some((own, replaced)) = &expected {
            let names = written(&front, "supersedes").and_then(|reference| config.named_id(reference));
            if id.as_ref() != Some(own) || names != Some(replaced) {
                return Err(Reason::Replaced);
            }
        }
        let captured = match front.get("type") {
            Some(Y::Str(kind)) => from.search.captures(kind)?,
            _ => false,
        };
        let Some(id) = id.filter(|_| captured) else {
            return if expected.is_none() { Ok((path, front)) } else { Err(Reason::Replaced) };
        };
        if config.paired(root, &path)? {
            return Err(Reason::PageUnported);
        }
        if !seen.insert(id.clone()) {
            return Err(Reason::Replaced);
        }
        let Some((new, at)) = config.successor(&state.sources.corrections, &id)? else { return Ok((path, front)) };
        path = if at.ends_with(".md") { at } else { format!("{at}.md") };
        expected = Some((new, id));
    }
    Err(Reason::Replaced)
}

/// The front matter of a stored page, also of a replaced one, which no other reader of the engine opens.
fn header(from: &Snapshot, path: &str) -> Result<Y, Reason> {
    let reader = from.reader;
    from.pages.lacks_refused_keys(path)?;
    if reader.superseded(path)? {
        return Err(Reason::PageUnported);
    }
    let bytes: Option<Vec<u8>> = reader
        .conn
        .prepare_cached("SELECT body FROM store_pages WHERE path = ?")
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::StoreError))?;
    let text = bytes.and_then(|bytes| String::from_utf8(bytes).ok()).ok_or(Reason::PageUnported)?;
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    match read::split_frontmatter(&text) {
        Some((front, _)) => yaml::parse(front).map_err(|_| Reason::PageUnported),
        None if text.starts_with("---") || text.starts_with('\u{feff}') => Err(Reason::PageUnported),
        None => Ok(Y::Map(Vec::new())),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A Source that Python finds must not be called unavailable because the disk spells its name in another way.
    #[test]
    fn a_name_in_other_letters_is_the_same_name() {
        let root = std::env::temp_dir().join(format!("evermatter-spelled-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        for name in ["Pine\u{301} tag.md", "\u{fb01}eld guide.md", "Rope log.md"] {
            std::fs::write(root.join(name), "x").unwrap();
        }
        for name in ["Pin\u{e9} tag.md", "field guide.md", "Rope log.md"] {
            assert_eq!(spelled_otherwise(&root.join(name)), Ok(true), "{name}");
        }
        for name in ["Pine tag.md", "rope log.md", "lost/Rope log.md"] {
            assert_eq!(spelled_otherwise(&root.join(name)), Ok(false), "{name}");
        }
        std::fs::remove_dir_all(&root).unwrap();
    }
}
