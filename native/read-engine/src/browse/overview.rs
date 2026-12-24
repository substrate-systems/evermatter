//! `browse_memory` in the mode `overview`: the counts, the tree, the junk and the links below a folder
//! (`overview.py` over `vault_store/directory.py`).
//!
//! The walk reads the text of each page once, one page at a time, and keeps counts alone.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use regex::Regex;
use serde::Deserialize;

use super::walk::{join, markdown, stored_seconds, Class, Folder, Kind, Look, Stat, UNSEEN};
use super::{prefix, record, utc_day, Row, State, Vault};
use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Record};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Limits {
    scope_note: String,
    max_depth: i64,
    samples: i64,
    breadth: usize,
    junk: usize,
    top_files: usize,
    patterns: usize,
    read_cap: i64,
    skip_always: Vec<String>,
    skip_default: Vec<String>,
    conflict_tokens: Vec<String>,
}

pub struct Args {
    pub folder: String,
    max_depth: i64,
    hidden: bool,
    samples: usize,
}

impl Args {
    pub fn of(args: &super::Args, state: &State) -> Result<Args, Reason> {
        // A page of a listing is no part of an overview (`INVALID_MODE`).
        if args.limit.is_some() || args.cursor.is_some() {
            return Err(Reason::ArgsUnported);
        }
        let path = args.path.as_deref().unwrap_or_default().replace('\\', "/");
        let folder = path.trim_matches('/');
        Ok(Args {
            folder: if folder == "." { String::new() } else { folder.to_owned() },
            max_depth: args.max_depth.unwrap_or(state.overview.max_depth),
            hidden: args.include_hidden,
            samples: usize::try_from(args.samples.unwrap_or(state.overview.samples).max(0)).unwrap_or(usize::MAX),
        })
    }

    /// `overview._skips_directory`.
    fn skips(&self, name: &str, limits: &Limits) -> bool {
        let named = |names: &[String]| names.iter().any(|skipped| skipped == name);
        named(&limits.skip_always) || (!self.hidden && (name.starts_with('.') || named(&limits.skip_default)))
    }
}

/// The first `cap` of many values in their order, and how many there were.
struct First<T> {
    cap: usize,
    count: i64,
    held: BTreeSet<T>,
}

impl<T: Ord> First<T> {
    fn new(cap: usize) -> First<T> {
        First { cap, count: 0, held: BTreeSet::new() }
    }

    fn add(&mut self, value: T) {
        self.count += 1;
        self.held.insert(value);
        if self.held.len() > self.cap {
            self.held.pop_last();
        }
    }
}

/// The numbers of a folder that its parents add up.
#[derive(Clone, Copy, Default)]
struct Counts {
    files: i64,
    markdown: i64,
    binary: i64,
    with_header: i64,
    read: i64,
    wikilinks: i64,
    links: i64,
}

impl Counts {
    fn add(&mut self, other: Counts) {
        self.files += other.files;
        self.markdown += other.markdown;
        self.binary += other.binary;
        self.with_header += other.with_header;
        self.read += other.read;
        self.wikilinks += other.wikilinks;
        self.links += other.links;
    }
}

/// `overview._DirStat`. Every path here is below the folder that the call names.
#[derive(Default)]
struct Dir {
    depth: i64,
    direct: i64,
    all: Counts,
    children: Vec<String>,
    samples: Vec<String>,
    patterns: Vec<(String, i64)>,
}

/// The children of each folder that the store holds.
#[derive(Default)]
struct Held {
    folders: BTreeSet<String>,
    pages: BTreeMap<String, Row>,
}

fn held(vault: &Vault, folder: &str) -> Result<HashMap<String, Held>, Reason> {
    let mut found: HashMap<String, Held> = HashMap::new();
    for (at, row) in vault.rows(folder)?.into_iter().enumerate() {
        if at % 256 == 0 {
            vault.tree.check()?;
        }
        let (mut parent, name) = row.path.rsplit_once('/').unwrap_or(("", &row.path));
        let (name, mut within) = (name.to_owned(), parent.to_owned());
        while parent.len() > folder.len() {
            let (above, child) = parent.rsplit_once('/').unwrap_or(("", parent));
            if !found.entry(above.to_owned()).or_default().folders.insert(child.to_owned()) {
                break;
            }
            parent = above;
        }
        found.entry(std::mem::take(&mut within)).or_default().pages.insert(name, row);
    }
    if found.values().any(|held| held.folders.iter().any(|name| held.pages.contains_key(name))) {
        return Err(UNSEEN);
    }
    Ok(found)
}

/// How many times `\[\[[^\]]+\]\]` matches.
fn wikilinks(text: &[u8]) -> i64 {
    let (mut at, mut count) = (0, 0);
    while let Some(open) = text[at..].windows(2).position(|pair| pair == b"[[").map(|found| at + found) {
        let Some(close) = text[open + 2..].iter().position(|byte| *byte == b']').map(|found| open + 2 + found) else {
            break;
        };
        at = if close == open + 2 {
            open + 1
        } else if text.get(close + 1) == Some(&b']') {
            count += 1;
            close + 2
        } else {
            // Every opening before this bracket meets the same bracket.
            close
        };
    }
    count
}

/// How many times `(?<!\[)\[[^\]\[]*\]\([^)]+\)` matches.
fn links(text: &[u8]) -> i64 {
    let (mut at, mut count) = (0, 0);
    while let Some(open) = text[at..].iter().position(|byte| *byte == b'[').map(|found| at + found) {
        if open > 0 && text[open - 1] == b'[' {
            at = open + 1;
            continue;
        }
        let Some(end) = text[open + 1..].iter().position(|byte| matches!(byte, b'[' | b']')) else { break };
        let end = open + 1 + end;
        if text[end] == b'[' {
            at = end;
            continue;
        }
        at = end + 1;
        if text.get(end + 1) == Some(&b'(') && text.get(end + 2).is_some_and(|byte| *byte != b')') {
            let Some(close) = text[end + 2..].iter().position(|byte| *byte == b')') else { break };
            count += 1;
            at = end + 2 + close + 1;
        }
    }
    count
}

/// `text.lstrip("\ufeff").startswith("---")`.
fn starts_a_header(mut text: &[u8]) -> bool {
    while let Some(rest) = text.strip_prefix(b"\xef\xbb\xbf") {
        text = rest;
    }
    text.starts_with(b"---")
}

/// `round(100 * part / whole, 1)`.
fn percent(part: i64, whole: i64) -> Result<J, Reason> {
    // The formatter rounds the exact value of the float, and a tie to even, as Python's `round` does.
    let shown = format!("{:.1}", (100 * part) as f64 / whole as f64);
    shown.parse().map(J::Float).map_err(|_| Reason::PageUnported)
}

struct Names {
    conflict: Regex,
    digit: Regex,
}

/// All that the walk finds.
struct Report {
    dirs: BTreeMap<String, Dir>,
    skipped: BTreeSet<String>,
    unsafe_names: bool,
    oversized: i64,
    bytes: i64,
    deepest: i64,
    empty: First<String>,
    conflicts: First<String>,
    /// By size from the largest, and then by path.
    largest: First<(i64, String)>,
    /// By time. No time here is negative, so the bits of a time sort as the time does.
    oldest: First<(u64, String)>,
}

/// One entry of a folder that is no folder itself.
enum Leaf {
    Stored(Row),
    Disk(Stat),
}

struct Walk<'a> {
    vault: &'a Vault<'a>,
    args: &'a Args,
    names: Names,
    report: Report,
}

impl Walk<'_> {
    fn limits(&self) -> &Limits {
        &self.vault.state.overview
    }

    /// A name that Python leaves out with a warning. A name that it leaves out in silence passes.
    fn left_out(&mut self, path: &str, look: Look) -> Result<(), Reason> {
        if matches!(look.class, Class::Unsafe | Class::Refused) && !self.report.unsafe_names {
            self.vault.reported(path)?;
            self.report.unsafe_names = true;
        }
        Ok(())
    }

    /// Count one folder, and return the names of the folders below it that the walk enters.
    fn folder(&mut self, within: &str, held: Held) -> Result<Vec<String>, Reason> {
        let vault = self.vault;
        let path = match (self.args.folder.as_str(), within) {
            (folder, "") => folder.to_owned(),
            (folder, within) => join(folder, within),
        };
        let disk = vault.tree.folder(&path)?;
        if disk.is_none() && held.folders.is_empty() && held.pages.is_empty() {
            return Err(UNSEEN);
        }
        let mut folders: BTreeMap<String, Look> = BTreeMap::new();
        let mut leaves: BTreeMap<String, (Leaf, Look)> = BTreeMap::new();
        if let Some(disk) = &disk {
            let stored = |name: &str| held.folders.contains(name) || held.pages.contains_key(name);
            for (name, stat) in vault.tree.children(disk, stored)? {
                let look = vault.rules.look(&join(&path, &name))?;
                if look.page {
                    continue;
                }
                if stat.kind == Some(Kind::Folder) {
                    folders.insert(name, look);
                } else {
                    leaves.insert(name, (Leaf::Disk(stat), look));
                }
            }
        }
        for name in held.folders {
            let look = vault.rules.look(&join(&path, &name))?;
            folders.insert(name, look);
        }
        for (name, row) in held.pages {
            let look = vault.rules.look(&row.path)?;
            leaves.insert(name, (Leaf::Stored(row), look));
        }

        let mut entered = Vec::new();
        for (name, look) in folders {
            if name == vault.state.names.governance {
                continue;
            }
            if self.args.skips(&name, self.limits()) {
                self.report.skipped.insert(name);
            } else if look.class == Class::Ordinary {
                entered.push(name);
            } else {
                self.left_out(&join(&path, &name), look)?;
            }
        }
        let depth = if within.is_empty() { 0 } else { within.matches('/').count() as i64 + 1 };
        self.report.deepest = self.report.deepest.max(depth);
        let mut dir = Dir { depth, children: entered.iter().map(|name| join(within, name)).collect(), ..Dir::default() };
        self.leaves(&path, within, disk.as_ref(), &leaves, &mut dir)?;
        self.report.dirs.insert(within.to_owned(), dir);
        Ok(entered)
    }

    fn leaves(
        &mut self,
        path: &str,
        within: &str,
        disk: Option<&Folder>,
        leaves: &BTreeMap<String, (Leaf, Look)>,
        dir: &mut Dir,
    ) -> Result<(), Reason> {
        let mut patterns: BTreeMap<String, i64> = BTreeMap::new();
        for (name, (leaf, look)) in leaves {
            self.vault.tree.check()?;
            if !self.args.hidden && name.starts_with('.') {
                continue;
            }
            let full = join(path, name);
            let regular = match leaf {
                Leaf::Stored(_) => true,
                Leaf::Disk(stat) => stat.kind == Some(Kind::File) && stat.links == 1,
            };
            if look.class != Class::Ordinary {
                if regular {
                    self.left_out(&full, *look)?;
                }
                continue;
            }
            if !regular {
                if self.vault.state.release.asks {
                    // Python asks for its release first, and a folder that holds only such entries may then vanish.
                    return Err(UNSEEN);
                }
                continue;
            }
            self.count(&full, join(within, name), disk, leaf, dir)?;
            if dir.samples.len() < self.args.samples {
                dir.samples.push(name.clone());
            }
            *patterns.entry(self.names.digit.replace_all(name, "N").into_owned()).or_default() += 1;
            let original = self.names.conflict.captures(name).map(|parts| format!("{}{}", &parts["base"], &parts["ext"]));
            let lower = fold::lower(name).ok_or(UNSEEN)?;
            if original.is_some_and(|original| leaves.contains_key(&original))
                || self.limits().conflict_tokens.iter().any(|token| lower.contains(token.as_str()))
            {
                self.report.conflicts.add(join(within, name));
            }
        }
        let mut ranked: Vec<(String, i64)> = patterns.into_iter().filter(|(_, count)| *count >= 2).collect();
        ranked.sort_by(|left, right| right.1.cmp(&left.1).then_with(|| left.0.cmp(&right.0)));
        ranked.truncate(self.limits().patterns);
        dir.patterns = ranked;
        Ok(())
    }

    fn count(
        &mut self,
        path: &str,
        shown: String,
        disk: Option<&Folder>,
        leaf: &Leaf,
        dir: &mut Dir,
    ) -> Result<(), Reason> {
        let vault = self.vault;
        let asks = vault.state.release.asks;
        if asks && vault.rules.governance(path)? {
            return Err(Reason::Governance);
        }
        let (size, time) = match leaf {
            Leaf::Stored(row) => (row.size, stored_seconds(row.mtime_ns)),
            Leaf::Disk(stat) => (stat.size, stat.seconds()),
        };
        if time < 0.0 {
            return Err(Reason::PageUnported);
        }
        let page = markdown(path);
        let small = size <= self.limits().read_cap;
        let text = if page && (small || asks) {
            Some(match leaf {
                Leaf::Stored(_) => vault.body(path)?,
                Leaf::Disk(stat) => {
                    let name = path.rsplit('/').next().unwrap_or_default();
                    vault.tree.file(disk.ok_or(UNSEEN)?, name, stat, true)?
                }
            })
        } else {
            None
        };
        if asks {
            vault.released(path, text.as_deref())?;
        }
        if text.as_ref().is_some_and(|text| text.len() as i64 != size) {
            return Err(Reason::StoreError);
        }
        dir.direct += 1;
        dir.all.files += 1;
        self.report.bytes += size;
        if size == 0 {
            self.report.empty.add(shown.clone());
        }
        self.report.largest.add((-size, shown.clone()));
        self.report.oldest.add((time.to_bits(), shown));
        if !page {
            dir.all.binary += 1;
            return Ok(());
        }
        dir.all.markdown += 1;
        match text.filter(|_| small) {
            Some(text) => {
                dir.all.read += 1;
                dir.all.with_header += i64::from(starts_a_header(&text));
                dir.all.wikilinks += wikilinks(&text);
                dir.all.links += links(&text);
            }
            None => self.report.oversized += 1,
        }
        Ok(())
    }
}

/// The folders that the tree shows, each with the number of its children that it leaves out (`_select`).
fn select(vault: &Vault, args: &Args, dirs: &BTreeMap<String, Dir>) -> BTreeMap<String, i64> {
    let mut shown = BTreeMap::new();
    let mut waiting = vec![""];
    while let Some(path) = waiting.pop() {
        let dir = &dirs[path];
        let mut children: Vec<&str> = dir.children.iter().map(String::as_str).collect();
        if dir.depth >= args.max_depth {
            shown.insert(path.to_owned(), children.len() as i64);
            continue;
        }
        let files = |child: &str| dirs[child].all.files;
        if vault.state.release.asks {
            children.retain(|child| files(child) > 0);
        }
        children.sort_by(|left, right| files(right).cmp(&files(left)).then_with(|| left.cmp(right)));
        let kept = children.len().min(vault.state.overview.breadth);
        shown.insert(path.to_owned(), (children.len() - kept) as i64);
        waiting.extend(&children[..kept]);
    }
    shown
}

pub fn serve(vault: &Vault, args: &Args) -> Result<(J, Vec<Record>), Reason> {
    let limits = &vault.state.overview;
    vault.target(&args.folder)?;
    let mut stored = held(vault, &args.folder)?;
    let compiled = |pattern| Regex::new(pattern).map_err(|_| Reason::StoreError);
    let mut walk = Walk {
        vault,
        args,
        names: Names { conflict: compiled(r"^(?P<base>.+) \d+(?P<ext>\.[^.]+)$")?, digit: compiled(r"\d")? },
        report: Report {
            dirs: BTreeMap::new(),
            skipped: BTreeSet::new(),
            unsafe_names: false,
            oversized: 0,
            bytes: 0,
            deepest: 0,
            empty: First::new(limits.junk),
            conflicts: First::new(limits.junk),
            largest: First::new(limits.top_files),
            oldest: First::new(limits.top_files),
        },
    };
    let mut waiting = vec![String::new()];
    while let Some(within) = waiting.pop() {
        let path = if within.is_empty() { args.folder.clone() } else { join(&args.folder, &within) };
        let entered = walk.folder(&within, stored.remove(&path).unwrap_or_default())?;
        waiting.extend(entered.iter().map(|name| join(&within, name)));
    }
    let mut report = walk.report;

    let mut order: Vec<(i64, String)> = report.dirs.iter().map(|(path, dir)| (-dir.depth, path.clone())).collect();
    order.sort();
    for (_, path) in order.iter().filter(|(_, path)| !path.is_empty()) {
        let below = report.dirs[path].all;
        let parent = path.rsplit_once('/').map_or("", |(parent, _)| parent);
        report.dirs.get_mut(parent).ok_or(Reason::StoreError)?.all.add(below);
    }
    let all = report.dirs[""].all;
    if vault.state.release.asks && !args.folder.is_empty() && all.files == 0 && !report.unsafe_names {
        // Python answers for such a folder as for one that is missing.
        return Err(UNSEEN);
    }

    let mut named: BTreeSet<String> = BTreeSet::new();
    let mut tree = Vec::new();
    for (path, omitted) in select(vault, args, &report.dirs) {
        let dir = &report.dirs[&path];
        named.extend(dir.samples.iter().map(|name| join(&path, name)));
        let patterns = dir.patterns.iter().map(|(pattern, count)| {
            J::obj([("pattern", J::str(pattern.as_str())), ("count", J::Int(*count))])
        });
        let share = if dir.all.read == 0 { J::Null } else { percent(dir.all.with_header, dir.all.read)? };
        tree.push(J::obj([
            ("path", J::str(path.as_str())),
            ("depth", J::Int(dir.depth)),
            ("files_direct", J::Int(dir.direct)),
            ("files_recursive", J::Int(dir.all.files)),
            ("markdown", J::Int(dir.all.markdown)),
            ("binary", J::Int(dir.all.binary)),
            ("frontmatter_pct", share),
            ("wikilinks", J::Int(dir.all.wikilinks)),
            ("md_links", J::Int(dir.all.links)),
            ("name_patterns", J::Arr(patterns.collect())),
            ("sample_names", J::Arr(dir.samples.iter().map(|name| J::str(name.as_str())).collect())),
            ("children_omitted", J::Int(omitted)),
        ]));
    }

    let managed = vault.state.layout.managed();
    let present = managed.is_empty() || vault.holds(managed)? || vault.tree.folder(managed)?.is_some();
    let mut kb = vec![("present".to_owned(), J::Bool(present))];
    if present {
        kb.push(("path".to_owned(), J::str(if managed.is_empty() { "." } else { managed })));
        if args.folder.is_empty() {
            kb.push(("files".to_owned(), J::Int(report.dirs.get(managed).map_or(0, |dir| dir.all.files))));
        }
    }

    let paths = |paths: &BTreeSet<String>| J::Arr(paths.iter().map(|path| J::str(path.as_str())).collect());
    named.extend(report.empty.held.iter().chain(&report.conflicts.held).cloned());
    let mut largest = Vec::new();
    for (size, path) in &report.largest.held {
        named.insert(path.clone());
        largest.push(J::obj([("path", J::str(path.as_str())), ("bytes", J::Int(-size))]));
    }
    let mut oldest = Vec::new();
    for (time, path) in &report.oldest.held {
        named.insert(path.clone());
        oldest.push(J::obj([("path", J::str(path.as_str())), ("modified", J::Str(utc_day(f64::from_bits(*time))?))]));
    }
    let warning = "Some names must be renamed before Evermatter can read them. The overview is partial.";
    let warnings = if report.unsafe_names { vec![J::str(warning)] } else { Vec::new() };
    let reply = J::obj([
        ("scope_note", J::str(limits.scope_note.as_str())),
        ("root", J::str(args.folder.as_str())),
        ("totals", J::obj([
            ("files", J::Int(all.files)),
            ("dirs", J::Int(report.dirs.len() as i64 - 1)),
            ("markdown", J::Int(all.markdown)),
            ("binary", J::Int(all.binary)),
            ("bytes", J::Int(report.bytes)),
            ("max_depth_seen", J::Int(report.deepest)),
        ])),
        ("kb", J::Obj(kb)),
        ("tree", J::Arr(tree)),
        ("junk", J::obj([
            ("zero_byte", paths(&report.empty.held)),
            ("sync_conflicts", paths(&report.conflicts.held)),
            ("counts", J::obj([
                ("zero_byte", J::Int(report.empty.count)),
                ("sync_conflicts", J::Int(report.conflicts.count)),
            ])),
        ])),
        ("largest", J::Arr(largest)),
        ("oldest_unmodified", J::Arr(oldest)),
        ("skipped", J::obj([
            ("dirs", paths(&report.skipped)),
            ("oversized_files", J::Int(report.oversized)),
        ])),
        ("warnings", J::Arr(warnings)),
    ]);
    let mut records = Vec::with_capacity(named.len());
    for path in named {
        let full = format!("{}{path}", prefix(&args.folder));
        let revision = vault.row(&full)?.map(|row| row.revision);
        records.push(record(&full, revision, &J::str(path.as_str()))?);
    }
    Ok((reply, records))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn links_count_as_pythons_patterns_count_them() {
        // Each count is what `len(re.findall(...))` gives for the two patterns of `overview.py`.
        for (text, wiki, plain) in [
            ("[[a]] [[b|c]]", 2, 0),
            ("[[[a]]", 1, 0),
            ("[[a] [[b]]", 1, 0),
            ("[[]] [[]a]]", 0, 0),
            ("[[a\nb]]", 1, 0),
            ("[[a", 0, 0),
            ("[a](b) [](c) [d]()", 0, 2),
            ("[[a](b)", 0, 0),
            ("[x [a](b)", 0, 1),
            ("[a](b\nc) [d](e", 0, 1),
            ("![a](b)[c](d)", 0, 2),
            ("[[a]](b) [[c](d)]]", 1, 0),
            ("[d]() [a](b)", 0, 1),
        ] {
            assert_eq!((wikilinks(text.as_bytes()), links(text.as_bytes())), (wiki, plain), "{text}");
        }
    }

    #[test]
    fn a_share_rounds_the_float_and_not_the_fraction() {
        // `round(100 * part / whole, 1)` in Python.
        for (part, whole, shown) in [(1, 3, 33.3), (1, 16, 6.2), (3, 16, 18.8), (7, 16, 43.8), (1, 1, 100.0), (0, 5, 0.0), (1, 2000, 0.1)] {
            assert_eq!(percent(part, whole), Ok(J::Float(shown)), "{part}/{whole}");
        }
    }
}
