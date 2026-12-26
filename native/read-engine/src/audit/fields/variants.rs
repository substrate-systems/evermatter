//! Sibling names that one portable filesystem would hold as a single entry (`audit._check_path_variants`).
//!
//! Python reads the names that an export carries. What an export leaves out matters only for a name that is like
//! another one, so only such a name is asked for it, and where the rules here cannot say, the call goes back.

use std::collections::{HashMap, HashSet};
use std::path::Path;

use serde::Deserialize;
use unicode_properties::{GeneralCategory as Category, GeneralCategoryGroup as Group, UnicodeGeneralCategory};

use crate::fold;
use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;

use super::super::corpus::Corpus;
use super::super::finding::{Finding, Outcome};
use super::super::Common;
use super::quoted;

pub const CATEGORY: &str = "path_variants";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// The folder of the Sources, whose folders Python names by their exact label.
    sources: String,
    /// The call that shows the merge.
    preview: String,
    export: Export,
}

/// What an export leaves out, by names with their case folded (`vault_portability.classify_artifact`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Export {
    /// Names of the first part of a path, of any part, and of the last one.
    tops: HashSet<String>,
    parts: HashSet<String>,
    names: HashSet<String>,
    /// The end of any part, and the start and the end of the last one.
    part_ends: Vec<String>,
    starts: Vec<String>,
    ends: Vec<String>,
    /// A start and an end that the last part must have together.
    framed: Vec<(String, String)>,
    /// The first part, and the end of a part, under which an export keeps some hidden files.
    hidden_tops: HashSet<String>,
    hidden_ends: Vec<String>,
}

struct Folder {
    path: String,
    folders: Vec<String>,
    files: Vec<String>,
    /// The place behind the last folder below this one.
    end: usize,
}

impl Folder {
    fn below(&self, name: &str) -> String {
        if self.path.is_empty() { name.to_owned() } else { format!("{}/{name}", self.path) }
    }
}

pub fn check(corpus: &Corpus, common: &Common, config: &Config) -> Result<Outcome, Reason> {
    let tree = walk(corpus)?;
    let places: HashMap<&str, usize> = tree.iter().enumerate().map(|(at, folder)| (folder.path.as_str(), at)).collect();
    let exported = Exported { corpus, common, config, tree: &tree, places };
    let mut findings = Vec::new();
    for folder in &tree {
        corpus.live()?;
        found(&exported, folder, &mut findings)?;
    }
    Ok(Outcome::from(findings))
}

/// `os.walk` with each folder's own folders in order, over the whole vault.
fn walk(corpus: &Corpus) -> Result<Vec<Folder>, Reason> {
    let root = Root::open(Path::new(&corpus.reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?;
    let mut tree: Vec<Folder> = Vec::new();
    // Each folder that is open, and which of its folders comes next.
    let mut open: Vec<(usize, usize)> = Vec::new();
    let mut next = Some(String::new());
    loop {
        if let Some(path) = next.take() {
            corpus.live()?;
            open.push((tree.len(), 0));
            tree.push(listed(&root, path)?);
        }
        let Some((at, turn)) = open.last_mut() else { return Ok(tree) };
        let at = *at;
        if let Some(name) = tree[at].folders.get(*turn) {
            *turn += 1;
            next = Some(tree[at].below(name));
        } else {
            tree[at].end = tree.len();
            open.pop();
        }
    }
}

fn listed(root: &Root, path: String) -> Result<Folder, Reason> {
    // Python leaves out a folder that it cannot list, which the next moment may change.
    let entries = root.list(if path.is_empty() { "." } else { &path }).map_err(|_| Reason::VaultLayout)?;
    let (mut folders, mut files) = (Vec::new(), Vec::new());
    for entry in entries {
        let entry = entry.map_err(|_| Reason::VaultLayout)?;
        let kind = entry.file_type().map_err(|_| Reason::VaultLayout)?;
        // Python follows a link to say whether it is a folder.
        if kind.is_symlink() {
            return Err(Reason::VaultLayout);
        }
        let name = entry.file_name().into_string().map_err(|_| Reason::NameUnresolved)?;
        if kind.is_dir() { &mut folders } else { &mut files }.push(name);
    }
    folders.sort();
    Ok(Folder { path, folders, files, end: 0 })
}

/// The groups of like names, each by the place where its key came first.
fn groups<'n>(names: &[&'n str], key: impl Fn(&str) -> Result<String, Reason>) -> Result<Vec<(String, Vec<&'n str>)>, Reason> {
    let mut places: HashMap<String, usize> = HashMap::new();
    let mut groups: Vec<(String, Vec<&str>)> = Vec::new();
    for name in names {
        let key = key(name)?;
        let at = *places.entry(key.clone()).or_insert(groups.len());
        if at == groups.len() {
            groups.push((key, Vec::new()));
        }
        groups[at].1.push(name);
    }
    Ok(groups)
}

fn found(exported: &Exported, folder: &Folder, findings: &mut Vec<Finding>) -> Result<(), Reason> {
    let all: Vec<&str> = folder.folders.iter().chain(&folder.files).map(String::as_str).collect();
    let mut like: Vec<&str> = Vec::new();
    for key in [case_key, separator_key, loose_key] {
        like.extend(groups(&all, key)?.into_iter().filter(|(_, group)| group.len() > 1).flat_map(|(_, group)| group));
    }
    like.sort_unstable();
    like.dedup();
    // A name that is like no other one makes no finding and changes no order.
    let is_folder: HashSet<&str> = folder.folders.iter().map(String::as_str).collect();
    let mut names = Vec::new();
    let mut witnesses: HashMap<&str, String> = HashMap::new();
    for name in like {
        let path = folder.below(name);
        let witness = if is_folder.contains(name) { exported.held(&path)? } else { exported.keeps(&path)?.then_some(path) };
        if let Some(witness) = witness {
            names.push(name);
            witnesses.insert(name, witness);
        }
    }
    let defects = defects(exported, folder, &names, &is_folder)?;
    let finding = |severity: &'static str, group: &[&str], detail: String, fix: String, class: &str| Finding {
        category: CATEGORY,
        severity,
        path: folder.below(group[0]),
        detail,
        proposed_fix: Some(fix),
        paths: group.iter().map(|name| folder.below(name)).collect(),
        meta: Some(J::obj([("class", J::str(class))])),
        // A folder counts for the file that an export keeps in it.
        decided_by: group.iter().map(|name| witnesses[name].clone()).collect(),
    };
    for group in &defects {
        let cases: HashSet<String> = group.iter().map(|name| case_key(name)).collect::<Result<_, _>>()?;
        let how = if cases.len() == 1 {
            "collide after NFC and casefold: "
        } else if cases.len() < group.len() {
            "differ by separators and include names that collide after NFC and casefold: "
        } else {
            "differ only by separators: "
        };
        let fix = if group.iter().all(|name| is_folder.contains(name)) {
            format!("preview the merge with {}; nothing is merged until its plan is applied", exported.config.preview)
        } else {
            "rename one of these by hand; only folders are merged".to_owned()
        };
        findings.push(finding("error", group, format!("{} sibling names {how}{}", group.len(), named(group)?), fix, "defect"));
    }
    let defect: HashSet<&str> = defects.iter().flatten().copied().collect();
    for (key, group) in groups(&names, loose_key)? {
        if key.is_empty() || group.len() < 2 || group.iter().all(|name| defect.contains(name)) {
            continue;
        }
        let detail =
            format!("{} sibling names differ only by compatibility form or punctuation: {}", group.len(), named(&group)?);
        let fix = "judge by hand whether these are one name; nothing is merged".to_owned();
        findings.push(finding("info", &group, detail, fix, "candidate"));
    }
    Ok(())
}

fn named(group: &[&str]) -> Result<String, Reason> {
    Ok(group.iter().map(|name| quoted(name)).collect::<Result<Vec<_>, _>>()?.join(", "))
}

/// `path_variants.sibling_groups`.
fn defects<'n>(
    exported: &Exported,
    folder: &Folder,
    names: &[&'n str],
    is_folder: &HashSet<&str>,
) -> Result<Vec<Vec<&'n str>>, Reason> {
    let cases = groups(names, case_key)?;
    let firsts: Vec<&str> = cases.iter().map(|(_, group)| group[0]).collect();
    let by_first: HashMap<&str, &Vec<&str>> = cases.iter().map(|(_, group)| (group[0], group)).collect();
    let separators = exported.separators(&folder.path);
    let mut found = Vec::new();
    for (key, firsts) in groups(&firsts, separator_key)? {
        let mut joined = Vec::new();
        for first in &firsts {
            let group = by_first[first];
            if separators && !key.is_empty() && firsts.len() > 1 && group.iter().all(|name| is_folder.contains(name)) {
                joined.extend(group.iter().copied());
            } else if group.len() > 1 {
                found.push(group.clone());
            }
        }
        if joined.len() > 1 {
            found.push(joined);
        }
    }
    Ok(found)
}

/// `held_fs.vault_name_key`.
fn case_key(name: &str) -> Result<String, Reason> {
    fold::name_key(name).ok_or(Reason::NameUnresolved)
}

/// The same after NFKC, with letters and digits only.
fn loose_key(name: &str) -> Result<String, Reason> {
    let key = fold::label_key(name).ok_or(Reason::NameUnresolved)?;
    Ok(key.chars().filter(|c| lettered(*c)).collect())
}

/// `str.isalnum` of one character.
fn lettered(c: char) -> bool {
    if c.is_ascii() { c.is_ascii_alphanumeric() } else { matches!(c.general_category_group(), Group::Letter | Group::Number) }
}

/// `vault.folder_lookalike_key`.
fn separator_key(name: &str) -> Result<String, Reason> {
    let key = case_key(name)?;
    let connects = |c: char| c.general_category() == Category::ConnectorPunctuation;
    let start = key.find(|c| !connects(c)).unwrap_or(key.len());
    let mut kept = key[..start].to_owned();
    let mut separated = false;
    for c in key[start..].chars() {
        if matches!(
            c.general_category(),
            Category::SpaceSeparator | Category::DashPunctuation | Category::ConnectorPunctuation
        ) {
            separated = true;
            continue;
        }
        if std::mem::take(&mut separated) && digit(c)? && kept.chars().next_back().map_or(Ok(false), digit)? {
            kept.push('-');
        }
        kept.push(c);
    }
    Ok(kept)
}

/// `str.isdigit` of one character. Some other numbers are digits to Python too, by a table that this port lacks.
fn digit(c: char) -> Result<bool, Reason> {
    match c.general_category() {
        Category::DecimalNumber => Ok(true),
        Category::OtherNumber => Err(Reason::NameUnresolved),
        _ => Ok(false),
    }
}

/// Whether a file below the folder of the corrections has a name that the correction itself gives.
fn names_receipt(name: &str) -> bool {
    let plain = |c: char| c.is_ascii_digit() || c == '-' || ('a'..='f').contains(&c);
    name.strip_suffix(".json").is_some_and(|stem| !stem.is_empty() && stem.chars().all(plain))
}

struct Exported<'c> {
    corpus: &'c Corpus<'c>,
    common: &'c Common,
    config: &'c Config,
    tree: &'c [Folder],
    places: HashMap<&'c str, usize>,
}

impl Exported<'_> {
    /// `vault.separator_rule_applies`.
    fn separators(&self, parent: &str) -> bool {
        let sources = &self.config.sources;
        let root = self.corpus.reader.state.vault.managed_prefix.trim_end_matches('/');
        !parent.is_empty()
            && parent != root
            && parent != sources
            && !parent.strip_prefix(sources.as_str()).is_some_and(|rest| rest.starts_with('/'))
    }

    /// The first file below the folder that an export keeps.
    fn held(&self, path: &str) -> Result<Option<String>, Reason> {
        let at = self.places[path];
        let mut unsure = None;
        for folder in &self.tree[at..self.tree[at].end] {
            self.corpus.live()?;
            for file in &folder.files {
                let file = folder.below(file);
                match self.keeps(&file) {
                    Ok(true) => return Ok(Some(file)),
                    Ok(false) => {}
                    // One file that is kept decides it, whatever the others are.
                    Err(reason) => unsure = Some(reason),
                }
            }
        }
        unsure.map_or(Ok(None), Err)
    }

    /// Whether an export keeps the file, or a refusal where only Python's own rules can say.
    fn keeps(&self, path: &str) -> Result<bool, Reason> {
        let (vault, rules) = (&self.corpus.reader.state.vault, &self.config.export);
        // Python fails on these names, and writes the first one with a drive's letter as one.
        let drive = path.as_bytes().get(1) == Some(&b':') && path.starts_with(|c: char| c.is_ascii_alphabetic());
        if path.contains('\\') || drive {
            return Err(Reason::NameUnresolved);
        }
        let key = fold::name_key(path).ok_or(Reason::NameUnresolved)?;
        let parts: Vec<&str> = key.split('/').collect();
        let name = parts[parts.len() - 1];
        let managed = path.strip_prefix(vault.managed_prefix.as_str());
        if managed.is_none() {
            let root = fold::name_key(vault.managed_prefix.trim_end_matches('/')).ok_or(Reason::NameUnresolved)?;
            if parts[0] == root {
                return Err(Reason::NameUnresolved);
            }
        }
        // An export keeps the receipt of each corrected Source, although the registry reserves its folder.
        let receipts = self.corpus.reader.state.sources.corrections.strip_prefix(vault.root.as_str());
        let receipts = receipts.ok_or(Reason::VaultLayout)?.trim_start_matches('/');
        if path.strip_prefix(receipts).and_then(|rest| rest.strip_prefix('/')).is_some_and(names_receipt) {
            return Ok(true);
        }
        if parts.iter().any(|part| part.starts_with('.')) {
            // The managed root keeps some hidden files by rules of their own.
            let ends = |part: &&str| rules.hidden_ends.iter().any(|end| part.ends_with(end.as_str()));
            let ruled = managed.is_some() || rules.hidden_tops.contains(parts[0]) || parts.iter().any(ends);
            return if ruled { Err(Reason::PageUnported) } else { Ok(false) };
        }
        if let Some(below) = managed {
            let walk = &self.common.walk;
            if walk.blocked(below, &walk.patterns()?)? {
                return Err(Reason::PageUnported);
            }
        }
        let framed = |(start, end): &(String, String)| name.starts_with(start.as_str()) && name.ends_with(end.as_str());
        Ok(!(rules.tops.contains(parts[0])
            || parts.iter().any(|part| rules.parts.contains(*part))
            || parts.iter().any(|part| rules.part_ends.iter().any(|end| part.ends_with(end.as_str())))
            || rules.names.contains(name)
            || rules.starts.iter().any(|start| name.starts_with(start.as_str()))
            || rules.ends.iter().any(|end| name.ends_with(end.as_str()))
            || rules.framed.iter().any(framed)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The expected keys are those of `vault.folder_lookalike_key`.
    #[test]
    fn a_folder_is_keyed_as_python_keys_it() {
        for (name, key) in [
            ("Garden Tools", "gardentools"),
            ("garden_-\u{2013}tools", "gardentools"),
            ("_Schema", "_schema"),
            ("__a_b", "__ab"),
            ("Week 1-2", "week1-2"),
            ("Week 12", "week12"),
            ("1 _ a", "1a"),
            ("C++", "c++"),
            ("_-_", "_"),
            ("- 1", "1"),
            ("\u{0661} \u{0662}", "\u{0661}-\u{0662}"),
        ] {
            assert_eq!(separator_key(name).as_deref(), Ok(key), "{name}");
        }
        assert_eq!(separator_key("a 1-\u{b2}"), Err(Reason::NameUnresolved));
        assert_eq!(loose_key("\u{ff21}pple (1)!").as_deref(), Ok("apple1"));
    }

    #[test]
    fn only_the_name_that_a_correction_gives_is_a_receipt() {
        assert!(names_receipt("0f8fad5b-d9cb-469f-a165-708677289506.json"));
        for name in ["0F8FAD5B.json", ".json", ".0f.json", "0f.json.tmp", "a/0f.json", "note.json", "0f.txt"] {
            assert!(!names_receipt(name), "{name}");
        }
    }
}
