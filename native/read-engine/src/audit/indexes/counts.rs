//! The counts that the index page states against the pages that the vault holds (`audit._check_index_drift`).

use std::collections::{BTreeMap, BTreeSet};
use std::io;
use std::path::Path;

use regex::Regex;
use serde::Deserialize;

use super::Frame;
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::dataset::rows::repr;
use crate::fold;
use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{self, py_strip};

/// Python converts no whole number of more digits (`sys.get_int_max_str_digits`).
const MOST_DIGITS: usize = 4300;
const MARKDOWN: &str = ".md";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The index page, and the leaf name that no count takes.
    page: String,
    leaf: String,
    /// `_COUNTS_ROW_PATTERN`.
    row: String,
    /// The labels of the pattern in lower case, as its rows name the sources, the notes and the entities.
    labels: [String; 3],
    /// The folders below the vault that hold them. The empty one is the vault itself.
    sources: String,
    notes: String,
    entities: String,
    /// `_compiled_areas_only`: the folders that alone hold compiled pages where `notes` holds every area.
    only: Option<Vec<String>>,
    /// `_notes_owners`: the segments of each folder and the token of its row.
    owners: Vec<(Vec<String>, String)>,
    /// `EntityTypeRegistry.by_folder`: the id of the type by the folder's key.
    types: BTreeMap<String, String>,
    /// `vault.is_scan_skipped_runtime_name`.
    skipped_prefixes: Vec<String>,
    probe: String,
    /// The vault keeps no top-level entry out of the store.
    whole: bool,
}

/// The pages directly in each folder below one directory (`_stored_index_folders`).
type Folders = BTreeMap<String, Vec<String>>;

pub fn check(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.counts;
    let vault = &corpus.reader.state.vault;
    let Some((text, revision)) = text(corpus, &rules.page)? else { return Ok(Outcome::default()) };
    let _ = revision;
    let declared = declared(&text, rules)?;
    if declared.is_empty() {
        return Ok(Outcome::default());
    }
    if !rules.whole {
        return Err(Reason::VaultLayout);
    }
    let root = Root::open(Path::new(&vault.root)).map_err(|_| Reason::VaultLayout)?;
    let folders = |directory: &str, only: Option<&[String]>| folders(corpus, state, &root, directory, only);
    let actual = [
        rules.count_sources(&folders(&rules.sources, None)?)?,
        rules.count_notes(&folders(&rules.notes, rules.only.as_deref())?)?,
        rules.count_types(&folders(&rules.entities, None)?)?,
    ];
    let mut findings = Vec::new();
    for (key, count) in declared {
        let (label, row) = key.split_once(':').map_or((key.as_str(), None), |(label, row)| (label, Some(row)));
        let at = rules.labels.iter().position(|known| known == label).ok_or(Reason::BadFrame)?;
        let pages = match row {
            None => Some(actual[at].values().flatten().cloned().collect::<Vec<String>>()),
            // Only the total of the sources is known.
            Some(_) if at == 0 => None,
            Some(row) => actual[at].get(row).cloned(),
        };
        let shown = repr(&J::str(key.as_str()))?;
        let (detail, fix) = match &pages {
            None => (
                format!("Counts row {shown} declared {count} but the on-disk folder doesn't exist"),
                "Remove the row or create the missing folder.",
            ),
            Some(pages) if pages.len().to_string() == count => continue,
            Some(pages) => (
                format!("Counts row {shown} declared {count}, actual is {}", pages.len()),
                "Update the Counts line manually (or run an `audit --fix` once auto-fix is supported).",
            ),
        };
        findings.push(Finding {
            category: "index_drift",
            severity: "warn",
            path: rules.page.clone(),
            detail,
            proposed_fix: Some(fix.to_owned()),
            decided_by: pages.unwrap_or_default(),
            ..Finding::default()
        });
    }
    Ok(findings.into())
}

/// The exact text of the stored index page. None where the vault has none.
fn text(corpus: &Corpus, path: &str) -> Result<Option<(String, i64)>, Reason> {
    if let Some((body, revision)) = corpus.loader.row(path)? {
        return String::from_utf8(body).map(|text| Some((text, revision))).map_err(|_| Reason::PageUnported);
    }
    let root = Path::new(&corpus.reader.state.vault.root);
    if read::present(&root.join(path))? { Err(Reason::PageUnported) } else { Ok(None) }
}

/// The rows of the page: each key where it first stands, with the last count that it has.
fn declared(text: &str, rules: &Rules) -> Result<Vec<(String, String)>, Reason> {
    // Python's classes of characters and those of `regex` differ in these separators.
    if text.contains(['\u{1c}', '\u{1d}', '\u{1e}', '\u{1f}']) {
        return Err(Reason::PageUnported);
    }
    // The last word boundary is decided here, for the two disagree on what a word character is.
    let row = rules.row.strip_suffix("\\b").ok_or(Reason::BadFrame)?;
    let row = Regex::new(&format!("(?m){row}")).map_err(|_| Reason::BadFrame)?;
    let mut found: Vec<(String, String)> = Vec::new();
    let mut from = 0;
    while let Some(groups) = row.captures_at(text, from) {
        let (whole, digits) = (groups.get(0).expect("the match"), groups.get(3).ok_or(Reason::BadFrame)?);
        let next = text[whole.end()..].chars().next();
        let ends = match next {
            Some(next) if next.is_ascii() => !next.is_ascii_alphanumeric() && next != '_',
            // The general punctuation and the spaces are in no word. Python decides a row with any other character.
            Some(next) => {
                let plain = fold::is_space(next) || ('\u{2010}'..='\u{2027}').contains(&next);
                if plain { true } else { return Err(Reason::PageUnported) }
            }
            None => true,
        };
        if !ends {
            let start = whole.start();
            from = start + text[start..].chars().next().map_or(1, char::len_utf8);
            continue;
        }
        from = whole.end();
        let digits = digits.as_str();
        if !digits.bytes().all(|byte| byte.is_ascii_digit()) || digits.len() > MOST_DIGITS {
            return Err(Reason::PageUnported);
        }
        let count = match digits.trim_start_matches('0') {
            "" => "0",
            count => count,
        };
        let label = groups.get(1).ok_or(Reason::BadFrame)?.as_str().to_ascii_lowercase();
        let row = fold::lower(py_strip(groups.get(2).map_or("", |row| row.as_str()))).ok_or(Reason::PageUnported)?;
        let key = if row.is_empty() { label } else { format!("{label}:{row}") };
        match found.iter_mut().find(|(known, _)| *known == key) {
            Some((_, held)) => *held = count.to_owned(),
            None => found.push((key, count.to_owned())),
        }
    }
    Ok(found)
}

/// The loose entries below one folder (`_loose_index_entries`): the folders, and the names like a page's that the store
/// owns no page by. Both are relative to the vault.
pub(super) fn loose(corpus: &Corpus, state: &Frame, root: &Root, folder: &str) -> Result<(Vec<String>, BTreeSet<String>), Reason> {
    let (mut folders, mut pages) = (Vec::new(), BTreeSet::new());
    let mut pending = vec![folder.to_owned()];
    while let Some(at) = pending.pop() {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let entries = match root.list(&at) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
            entries => entries.map_err(|_| Reason::VaultLayout)?,
        };
        for entry in entries {
            let entry = entry.map_err(|_| Reason::VaultLayout)?;
            let name = entry.file_name().into_string().map_err(|_| Reason::NameUnresolved)?;
            let path = format!("{at}/{name}");
            if owned(corpus, state, &path)? {
                continue;
            }
            if name.ends_with(MARKDOWN) && name != state.indexes.counts.leaf {
                pages.insert(path.clone());
            }
            if entry.file_type().map_err(|_| Reason::VaultLayout)?.is_dir() {
                folders.push(path.clone());
                pending.push(path);
            }
        }
    }
    Ok((folders, pages))
}

/// `ownership.page_classifier` for a path in a folder of pages.
pub(super) fn owned(corpus: &Corpus, state: &Frame, path: &str) -> Result<bool, Reason> {
    let read = corpus.reader.state;
    let below = path.strip_prefix(&read.vault.managed_prefix).ok_or(Reason::VaultLayout)?;
    let leaf = below.rsplit('/').next().unwrap_or(below);
    if below.split('/').any(|part| part.starts_with('.')) || leaf.contains(".sync-conflict-") {
        return Ok(false);
    }
    if read::layered(path, read).ok_or(Reason::NameUnresolved)? {
        return Ok(false);
    }
    let rules = &state.common.walk;
    if rules.blocked(below, &rules.patterns()?)? {
        // The registry's own attribute names the families that the store holds pages of.
        return Err(Reason::NameUnresolved);
    }
    Ok(path.to_ascii_lowercase().ends_with(MARKDOWN))
}

fn folders(
    corpus: &Corpus,
    state: &Frame,
    root: &Root,
    directory: &str,
    only: Option<&[String]>,
) -> Result<Folders, Reason> {
    let base = if directory.is_empty() { String::new() } else { format!("{directory}/") };
    let slices: Vec<String> = match only {
        None if directory.is_empty() => return Err(Reason::VaultLayout),
        None => vec![directory.to_owned()],
        Some(names) => names.iter().map(|name| format!("{base}{name}")).collect(),
    };
    let relative = |path: &str| path.strip_prefix(&base).map(str::to_owned).ok_or(Reason::VaultLayout);
    let mut counts = Folders::new();
    let mut loose_pages = BTreeSet::new();
    for slice in &slices {
        let (found, pages) = loose(corpus, state, root, slice)?;
        for folder in found {
            counts.entry(relative(&folder)?).or_default();
        }
        loose_pages.extend(pages);
        if only.is_some() {
            match root.look(slice) {
                Ok(found) if found.is_dir() => {
                    counts.entry(relative(slice)?).or_default();
                }
                Ok(found) if found.is_symlink() => return Err(Reason::VaultLayout),
                Ok(_) => {}
                Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                Err(_) => return Err(Reason::VaultLayout),
            }
        }
    }
    let failed = corpus.reader.fail(Reason::StoreError);
    let mut stored = corpus
        .reader
        .conn
        .prepare_cached("SELECT path FROM store_pages WHERE path >= ?1 || '/' AND path < ?1 || '0'")
        .map_err(&failed)?;
    let mut held = BTreeSet::new();
    for slice in &slices {
        let rows = stored.query_map([slice], |row| row.get::<_, String>(0)).map_err(&failed)?;
        for path in rows {
            let path = path.map_err(&failed)?;
            let (parent, leaf) = path.rsplit_once('/').ok_or(Reason::StoreError)?;
            let parent = if parent == directory { String::new() } else { relative(parent)? };
            let pages = counts.entry(parent).or_default();
            if leaf.to_ascii_lowercase().ends_with(MARKDOWN) && leaf != state.indexes.counts.leaf && held.insert(path.clone()) {
                pages.push(path);
            }
        }
    }
    for folder in counts.keys().cloned().collect::<Vec<_>>() {
        let mut at = folder.as_str();
        while let Some((parent, _)) = at.rsplit_once('/') {
            counts.entry(parent.to_owned()).or_default();
            at = parent;
        }
    }
    // A folder that is named like a page counts as one, also where only the store has it.
    let named = counts.keys().filter(|folder| {
        folder.ends_with(MARKDOWN) && folder.rsplit('/').next() != Some(state.indexes.counts.leaf.as_str())
    });
    loose_pages.extend(named.map(|folder| format!("{base}{folder}")));
    for page in loose_pages {
        if !held.contains(&page) {
            let below = relative(&page)?;
            let parent = below.rsplit_once('/').map_or("", |(parent, _)| parent).to_owned();
            counts.entry(parent).or_default().push(page);
        }
    }
    Ok(counts)
}

impl Rules {
    /// Whether the managed folder leaves nothing at its top to another owner.
    pub(super) fn whole(&self) -> bool {
        self.whole
    }

    /// `held_fs.PROBE_ENTRY_RE`.
    pub(super) fn probe(&self) -> Result<Regex, Reason> {
        Regex::new(&format!("\\A(?:{})\\z", self.probe)).map_err(|_| Reason::BadFrame)
    }

    fn count_sources(&self, folders: &Folders) -> Result<Folders, Reason> {
        let probe = self.probe()?;
        let runtime = |name: &str| {
            self.skipped_prefixes.iter().any(|prefix| name.starts_with(prefix)) || probe.is_match(name)
        };
        let mut counted = Folders::new();
        for name in folders.keys() {
            if !name.is_empty() && !name.contains('/') && !name.starts_with('_') && !runtime(name) {
                counted.insert(name.clone(), Vec::new());
            }
        }
        for (folder, pages) in folders {
            let (first, nested) = folder.split_once('/').unwrap_or((folder, ""));
            if let Some(held) = counted.get_mut(first) {
                if !nested.split('/').any(|part| part.starts_with('_')) {
                    held.extend(pages.iter().cloned());
                }
            }
        }
        Ok(counted)
    }

    fn count_notes(&self, folders: &Folders) -> Result<Folders, Reason> {
        let fold = |parts: &mut dyn Iterator<Item = &str>| -> Result<Vec<String>, Reason> {
            parts.map(|part| fold::casefold(part).ok_or(Reason::NameUnresolved)).collect()
        };
        let mut owners = Vec::new();
        for (parts, token) in &self.owners {
            if folders.contains_key(&parts.join("/")) {
                owners.push((fold(&mut parts.iter().map(String::as_str))?, token));
            }
        }
        let mut counted: Folders = owners.iter().map(|(_, token)| ((*token).clone(), Vec::new())).collect();
        for (folder, pages) in folders.iter().filter(|(_, pages)| !pages.is_empty()) {
            let parts = fold(&mut folder.split('/'))?;
            let mut best: Option<&(Vec<String>, &String)> = None;
            for owner in owners.iter().filter(|(own, _)| parts.starts_with(own)) {
                if best.is_none_or(|best| owner.0.len() > best.0.len()) {
                    best = Some(owner);
                }
            }
            if let Some(held) = best.and_then(|(_, token)| counted.get_mut(*token)) {
                held.extend(pages.iter().cloned());
            }
        }
        Ok(counted)
    }

    fn count_types(&self, folders: &Folders) -> Result<Folders, Reason> {
        let mut counted = Folders::new();
        for (folder, pages) in folders {
            let (first, nested) = folder.split_once('/').map_or((folder.as_str(), false), |(first, _)| (first, true));
            let key = fold::casefold(first).ok_or(Reason::NameUnresolved)?;
            let Some(id) = self.types.get(&key) else { continue };
            if (!pages.is_empty() || !nested) && !folder.split('/').any(|part| part.starts_with('_')) {
                counted.entry(id.clone()).or_default().extend(pages.iter().cloned());
            }
        }
        Ok(counted)
    }
}
