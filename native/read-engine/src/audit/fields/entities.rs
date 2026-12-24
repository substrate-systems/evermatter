//! The kinds and the folders of the entity pages, against the registry of the entity types
//! (`audit._check_unregistered_entity_types`).

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fmt::Write as _;

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::sha256;
use crate::yaml::Y;

use super::super::corpus::{Corpus, Page};
use super::super::finding::{Finding, Outcome};
use super::{quoted, Source};

pub const CATEGORY: &str = "entity_type_unregistered";

/// The pages that make a folder one to register, and the most names that Python tries for a folder.
const MEMBERS: usize = 3;
const ATTEMPTS: usize = 1000;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    sources: Vec<Source>,
    /// The folder of the entity pages, below the managed root.
    folder: String,
    /// What `EntityTypeRegistry.resolve` finds: the tokens of the active types, and their folders with the case folded.
    known: HashSet<String>,
    folders: HashSet<String>,
    /// The shipped type that owns a folder.
    core: HashMap<String, String>,
    /// The folders of every type, also of a retired one.
    occupied: HashSet<String>,
    /// The type that owns a token, for the check of a proposal.
    owners: HashMap<String, String>,
    /// The ids that the vault's registry has.
    extensions: HashSet<String>,
    /// The registry as a proposal repeats it, as compact JSON with its own order of keys.
    current: String,
    facets: Option<String>,
    schema_version: i64,
    /// What no name of a folder may hold, and the names that a device has.
    unsafe_chars: String,
    devices: HashSet<String>,
    hash: String,
    save: String,
}

/// An entry that Python proposes: its fields without the count of pages, and the whole registry with it. Or why none.
#[derive(Clone)]
enum Proposed {
    Entry(Vec<(String, J)>, J),
    None(String),
}

struct Entity<'p> {
    page: &'p Page,
    folder: &'p str,
    /// The folder with its case folded.
    key: String,
    /// The type of a page whose type the registry does not have.
    unknown: Option<String>,
}

/// Pages under one key, with the spelling that came first.
#[derive(Default)]
struct Folder<'p> {
    spelling: &'p str,
    count: usize,
    first: &'p str,
}

pub fn check(corpus: &Corpus, config: &Config) -> Result<Outcome, Reason> {
    let registry = super::held(&config.sources, corpus)?;
    let prefix = format!("{}{}/", corpus.reader.state.vault.managed_prefix, config.folder);
    let mut entities = Vec::new();
    // Python counts the pages of a type also where the type is known, but shows only the count of an unknown one.
    let mut types: HashMap<String, (Vec<String>, Vec<(String, Folder)>)> = HashMap::new();
    for page in corpus.pages()? {
        corpus.live()?;
        let Some((folder, _)) = page.path.strip_prefix(&prefix).and_then(|below| below.split_once('/')) else { continue };
        if folder.is_empty() {
            continue;
        }
        let key = fold::casefold(folder).ok_or(Reason::NameUnresolved)?;
        let unknown = match page.front.get("entity_type") {
            Some(Y::Str(raw)) => config.unknown(raw)?,
            _ => None,
        };
        entities.push(Entity { page, folder, key, unknown });
    }
    entities.sort_by(|left, right| left.page.path.cmp(&right.page.path));
    let mut members: BTreeMap<&str, Vec<&Entity>> = BTreeMap::new();
    for entity in &entities {
        members.entry(&entity.key).or_default().push(entity);
        if let Some(kind) = &entity.unknown {
            let (paths, folders) = types.entry(kind.clone()).or_default();
            paths.push(entity.page.path.clone());
            let at = folders.iter().position(|(key, _)| *key == entity.key).unwrap_or(folders.len());
            if at == folders.len() {
                folders.push((entity.key.clone(), Folder { spelling: entity.folder, count: 0, first: &entity.page.path }));
            }
            folders[at].1.count += 1;
        }
    }
    let mut run = Run { config, corpus, current: config.entries()?, facets: config.facets()?, cache: HashMap::new() };
    let mut findings = Vec::new();
    let mut told: HashSet<&str> = HashSet::new();
    for entity in &entities {
        corpus.live()?;
        let Some(kind) = &entity.unknown else { continue };
        let (paths, folders) = &types[kind];
        // The folder with the most pages, and of two such the first by letter.
        let (_, preferred) = folders
            .iter()
            .min_by(|left, right| right.1.count.cmp(&left.1.count).then_with(|| left.0.cmp(&right.0)))
            .expect("the type of a page has a folder");
        let proposed = run.proposed(kind, preferred.spelling, &title(&kind.replace('-', " ")))?;
        let carrier = folders.iter().find(|(key, _)| *key == entity.key).expect("the page's own folder").1.first;
        let Some(Y::Str(raw)) = entity.page.front.get("entity_type") else { continue };
        let signal = entity.page.signal_version();
        let (meta, fix) = run.meta(&proposed, paths.len(), signal, carrier, &entity.page.path)?;
        findings.push(Finding {
            category: CATEGORY,
            severity: "warn",
            path: entity.page.path.clone(),
            detail: format!("Entity type {} is not in the active entity registry.", quoted(raw)?),
            proposed_fix: Some(fix),
            paths: Vec::new(),
            meta: Some(meta),
            // Every page of the type is counted. One finding of the type names them for all.
            decided_by: if told.insert(kind) { paths.iter().chain(&registry).cloned().collect() } else { Vec::new() },
        });
    }
    for (key, members) in members {
        corpus.live()?;
        if members.len() < MEMBERS || config.folders.contains(key) || members.iter().any(|member| member.unknown.is_some()) {
            continue;
        }
        let folder = members[0].folder;
        // Python's title case of other letters is not ported.
        if !folder.is_ascii() {
            return Err(Reason::NameUnresolved);
        }
        let paths: Vec<String> = members.iter().map(|member| member.page.path.clone()).collect();
        let proposed = run.proposed(&normal(folder)?, folder, &title(folder))?;
        let (meta, fix) = run.meta(&proposed, paths.len(), signal(&paths.join("\n")), &paths[0], &paths[0])?;
        findings.push(Finding {
            category: CATEGORY,
            severity: "info",
            path: paths[0].clone(),
            detail: format!("{} entity pages live under unregistered folder {}.", paths.len(), quoted(folder)?),
            proposed_fix: Some(fix),
            paths,
            meta: Some(meta),
            decided_by: registry.clone(),
        });
    }
    findings.sort_by(|left, right| (&left.path, &left.detail).cmp(&(&right.path, &right.detail)));
    Ok(Outcome::from(findings))
}

/// `audit.content_hash` of a text, at the length that a signal has.
fn signal(text: &str) -> String {
    sha256::hex_digest(text.as_bytes())[..16].to_owned()
}

/// `entity_types.normalize_entity_token`.
pub fn normal(value: &str) -> Result<String, Reason> {
    let lower = fold::lower(read::py_strip(value)).ok_or(Reason::PageUnported)?;
    let words = lower.split(|c: char| !c.is_ascii_lowercase() && !c.is_ascii_digit()).filter(|word| !word.is_empty());
    Ok(words.collect::<Vec<_>>().join("-"))
}

/// `str.title()` of an ASCII text.
fn title(text: &str) -> String {
    let mut inside = false;
    text.chars()
        .map(|c| {
            let shown = if inside { c.to_ascii_lowercase() } else { c.to_ascii_uppercase() };
            inside = c.is_ascii_alphabetic();
            shown
        })
        .collect()
}

impl Config {
    /// The token of a type that the registry does not have.
    fn unknown(&self, raw: &str) -> Result<Option<String>, Reason> {
        let token = normal(raw)?;
        let folder = fold::casefold(read::py_strip(raw)).ok_or(Reason::PageUnported)?;
        Ok((!self.known.contains(&token) && !self.folders.contains(&folder)).then_some(token))
    }

    fn entries(&self) -> Result<Vec<(String, J)>, Reason> {
        match J::from_compact(&self.current) {
            Some(J::Obj(entries)) => Ok(entries),
            _ => Err(Reason::BadFrame),
        }
    }

    fn facets(&self) -> Result<Option<J>, Reason> {
        self.facets.as_ref().map(|facets| J::from_compact(facets).ok_or(Reason::BadFrame)).transpose()
    }

    /// `entity_types._safe_folder`.
    fn safe(&self, folder: &str) -> Result<bool, Reason> {
        let settled = fold::nfkc(folder).ok_or(Reason::NameUnresolved)?;
        let cleaned = read::py_strip(&settled);
        let device = fold::casefold(cleaned.split('.').next().unwrap_or_default()).ok_or(Reason::NameUnresolved)?;
        Ok(!cleaned.is_empty()
            && cleaned == folder
            && !cleaned.ends_with('.')
            && !self.devices.contains(&device)
            && !cleaned.contains(|c: char| u32::from(c) < 32 || self.unsafe_chars.contains(c)))
    }

    /// What `entity_types.validate_proposal` says of one new entry, in its order: each place with its words.
    fn faults(&self, kind: &str, folder: &str, label: &str) -> Result<Vec<(String, &'static str, String)>, Reason> {
        let span = format!("entity_types.{kind}");
        let mut faults = Vec::new();
        if !kind.starts_with(|c: char| c.is_ascii_lowercase()) {
            faults.push((span.clone(), "invalid_id", "must match ^[a-z][a-z0-9-]*$".to_owned()));
        }
        if let Some(owner) = self.owners.get(kind) {
            faults.push((span.clone(), "collision", format!("id collides with {}", quoted(owner)?)));
        }
        let (folder, label) = (read::py_strip(folder), read::py_strip(label));
        if !self.safe(folder)? {
            faults.push((format!("{span}.folder"), "invalid_folder", "must be one safe path segment".to_owned()));
        }
        for (field, value) in [("label", label), ("folder", folder)] {
            if let Some(owner) = self.owners.get(&normal(value)?) {
                faults.push((format!("{span}.{field}"), "collision", format!("{field} collides with {}", quoted(owner)?)));
            }
        }
        if label.is_empty() {
            faults.push((format!("{span}.label"), "missing_label", "is required".to_owned()));
        }
        faults.sort();
        Ok(faults)
    }
}

/// The proposals of one audit. A type with one source folder gets the same one each time.
struct Run<'c> {
    config: &'c Config,
    corpus: &'c Corpus<'c>,
    current: Vec<(String, J)>,
    facets: Option<J>,
    cache: HashMap<(String, String), Proposed>,
}

impl Run<'_> {
    fn proposed(&mut self, kind: &str, source: &str, label: &str) -> Result<Proposed, Reason> {
        let at = (kind.to_owned(), fold::casefold(source).ok_or(Reason::NameUnresolved)?);
        if let Some(proposed) = self.cache.get(&at) {
            return Ok(proposed.clone());
        }
        let proposed = self.derived(kind, source, label, &at.1)?;
        self.cache.insert(at, proposed.clone());
        Ok(proposed)
    }

    fn derived(&self, kind: &str, source: &str, label: &str, key: &str) -> Result<Proposed, Reason> {
        // A retired type of the vault would be replaced where it stands.
        if self.config.extensions.contains(kind) {
            return Err(Reason::PageUnported);
        }
        let parent = self.config.core.get(key);
        let mut base = title(&kind.replace('-', " "));
        if !base.ends_with(['s', 'S']) {
            base.push('s');
        }
        for attempt in 0..=ATTEMPTS {
            self.corpus.live()?;
            let folder = match attempt {
                0 => source.to_owned(),
                1 => base.clone(),
                _ => format!("{base}{attempt}"),
            };
            if self.config.occupied.contains(&fold::casefold(&folder).ok_or(Reason::NameUnresolved)?) {
                continue;
            }
            let faults = self.config.faults(kind, &folder, label)?;
            if !faults.is_empty() {
                let end = format!(".{kind}.folder");
                if faults.iter().all(|(path, ..)| path.ends_with(&end)) {
                    continue;
                }
                let faults: Vec<String> = faults.iter().map(|(path, _, detail)| format!("{path}: {detail}")).collect();
                return Ok(Proposed::None(faults.join("; ")));
            }
            let mut fields = vec![
                ("folder".to_owned(), J::Str(folder)),
                ("label".to_owned(), J::str(label)),
                ("aliases".to_owned(), J::Arr(Vec::new())),
            ];
            fields.extend(parent.map(|parent| ("parent".to_owned(), J::str(parent.as_str()))));
            let mut entry = vec![("id".to_owned(), J::str(kind))];
            entry.extend(fields.iter().cloned());
            let guidance = format!("A stable {} identity with reusable context.", label.to_lowercase());
            fields.push(("capture_guidance".to_owned(), J::Str(guidance)));
            let mut types = self.current.clone();
            types.push((kind.to_owned(), J::Obj(fields)));
            let mut proposal = vec![("schema_version", J::Int(self.config.schema_version)), ("entity_types", J::Obj(types))];
            proposal.extend(self.facets.clone().map(|facets| ("facets", facets)));
            return Ok(Proposed::Entry(entry, J::obj(proposal)));
        }
        Ok(Proposed::None("No collision-free entity folder could be derived.".to_owned()))
    }

    /// The finding's `meta` and what to do. One page of a type and folder carries the whole registry for the others.
    fn meta(&self, proposed: &Proposed, pages: usize, signal: String, carrier: &str, path: &str) -> Result<(J, String), Reason> {
        let signal = ("signal_version", J::Str(signal));
        let (entry, proposal) = match proposed {
            Proposed::None(reason) => {
                let meta = J::obj([("proposed_entry", J::Null), signal, ("reason", J::str(reason.as_str()))]);
                return Ok((meta, "Resolve the reported registry conflict or move the affected page(s).".to_owned()));
            }
            Proposed::Entry(entry, proposal) => (entry, proposal),
        };
        let mut entry = entry.clone();
        entry.push(("page_count".to_owned(), J::Int(pages as i64)));
        let mut meta = vec![("proposed_entry", J::Obj(entry)), signal];
        let mut fix = String::new();
        if carrier == path {
            meta.push(("proposal", proposal.clone()));
            meta.push(("expected_hash", J::str(self.config.hash.as_str())));
            let _ = write!(
                fix,
                "Save `meta.proposal` — the full registry with this entry merged — via `{}`. Do not save `proposed_entry` on \
                 its own; it is a description, not a registry.",
                self.config.save
            );
        } else {
            meta.push(("proposal_carrier", J::str(carrier)));
            let _ = write!(
                fix,
                "Use `meta.proposal` and `meta.expected_hash` from the carrying finding at {}. Do not save `proposed_entry` on \
                 its own; it is a description, not a registry.",
                quoted(carrier)?
            );
        }
        Ok((J::obj(meta), fix))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_title_is_the_one_of_python() {
        for (text, titled) in [("hand-tool old", "Hand-Tool Old"), ("3d-print", "3D-Print"), ("mc2x", "Mc2X"), ("", ""), ("it's OLD", "It'S Old")] {
            assert_eq!(title(text), titled, "{text}");
        }
    }
}
