//! The entities that already have a name (`entity_recurrence.RegistryIndex`), and the registry of their types.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde::Deserialize;

use crate::fold;
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::yaml::Y;

use super::super::super::corpus::{leaf, split_suffix, written, Corpus, Page};
use super::super::super::dates::{truthy, typed};
use super::super::super::fields::{self, entities::normal};
use super::frames::key;
use super::{known, Rules};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Registry {
    sources: Vec<fields::Source>,
    /// The folder of the entity pages, below the managed root.
    pub root: String,
    /// What `EntityTypeRegistry.resolve` finds, in this order: a type by its token, by its folder with the case folded,
    /// and by the token of its folder.
    ids: HashMap<String, String>,
    folders: HashMap<String, String>,
    spelled: HashMap<String, String>,
    /// The folders whose pages are entities, and the same as a link to one names them.
    filed: HashSet<String>,
    pub linked: HashSet<String>,
    families: HashMap<String, String>,
    /// Each noun that tells of a type, with the types and their families.
    pub cues: BTreeMap<String, Vec<(String, String)>>,
    pub fingerprint: String,
}

/// One entity (`entity_recurrence.RegistryEntry`).
pub struct Entity {
    pub path: String,
    pub title: String,
    pub identities: BTreeSet<String>,
    tokens: BTreeSet<String>,
    pub kind: String,
    pub family: String,
}

fn tokens(identity: &str) -> BTreeSet<String> {
    identity.split(' ').filter(|word| !word.is_empty()).map(str::to_owned).collect()
}

/// `str(value or "")`. The text of a list or of a mapping is not ported.
fn text(front: &Y, name: &str) -> Result<String, Reason> {
    front.get(name).filter(|value| truthy(value)).map_or(Ok(String::new()), |value| written(value).ok_or(Reason::PageUnported))
}

impl Registry {
    /// The registry's file is still the one that the worker read. The paths are pages that decide a finding.
    pub fn held(&self, corpus: &Corpus) -> Result<Vec<String>, Reason> {
        fields::held(&self.sources, corpus)
    }

    /// The entity that a page below the folder of the entities is (`entity_recurrence.registry_from_facts`).
    pub fn entity(&self, rules: &Rules, page: &Page, below: &str) -> Result<Option<Entity>, Reason> {
        let Some((folder, name)) = below.split_once('/') else { return Ok(None) };
        let fold = |text: &str| fold::casefold(text).ok_or(Reason::NameUnresolved);
        if !self.filed.contains(folder) || name.contains('/') || fold(name)? == "index.md" {
            return Ok(None);
        }
        if !typed(page.front.get("type"), &rules.hubs)? || fold(&text(&page.front, "status")?)? != rules.active {
            return Ok(None);
        }
        let kind = text(&page.front, "entity_type")?;
        let token = normal(&kind)?;
        let known_as = self.ids.get(&token);
        let kind = match known_as {
            Some(kind) => Some(kind),
            None => self.folders.get(&fold(py_strip(&kind))?).or_else(|| self.spelled.get(&token)),
        };
        let Some(kind) = kind else { return Ok(None) };
        let title = text(&page.front, "title")?;
        let title = if title.is_empty() { split_suffix(leaf(&page.path)).0 } else { &title };
        let title = py_strip(title).to_owned();
        let aliases: Vec<&str> = match page.front.get("aliases") {
            Some(Y::Str(alias)) => vec![alias],
            Some(Y::Seq(items)) => {
                items.iter().filter_map(|item| if let Y::Str(alias) = item { Some(alias.as_str()) } else { None }).collect()
            }
            _ => Vec::new(),
        };
        let mut identities = BTreeSet::new();
        for name in [title.as_str()].into_iter().chain(aliases) {
            known(rules, name)?;
            identities.insert(key(name));
        }
        identities.remove("");
        if identities.is_empty() {
            return Ok(None);
        }
        Ok(Some(Entity {
            path: page.path.clone(),
            title,
            tokens: identities.iter().flat_map(|name| tokens(name)).collect(),
            identities,
            kind: kind.clone(),
            family: self.families.get(kind).unwrap_or(kind).clone(),
        }))
    }
}

/// The entities by path.
#[derive(Default)]
pub struct Index {
    pub entities: Vec<Entity>,
}

/// The entities that share a word with a name: the first ones, each with the words, and how many there are.
pub struct Near<'i> {
    pub shown: Vec<(&'i Entity, Vec<String>)>,
    pub count: usize,
}

impl Index {
    pub fn sort(&mut self) {
        self.entities.sort_by(|left, right| left.path.cmp(&right.path));
    }

    /// The names that one entity alone has, with its page.
    pub fn anchors(&self) -> HashMap<&str, &str> {
        let mut named: HashMap<&str, Vec<&str>> = HashMap::new();
        for entity in &self.entities {
            for name in &entity.identities {
                named.entry(name).or_default().push(&entity.path);
            }
        }
        named.into_iter().filter(|(_, pages)| pages.len() == 1).map(|(name, pages)| (name, pages[0])).collect()
    }

    pub fn matches(&self, identity: &str) -> Vec<&Entity> {
        self.entities.iter().filter(|entity| entity.identities.contains(identity)).collect()
    }

    pub fn near(&self, identity: &str) -> Near<'_> {
        let wanted = tokens(identity);
        let shared = |entity: &'_ Entity| -> Vec<String> { entity.tokens.intersection(&wanted).cloned().collect() };
        let mut shown: Vec<(&Entity, Vec<String>)> =
            self.entities.iter().map(|entity| (entity, shared(entity))).filter(|(_, words)| !words.is_empty()).collect();
        let count = shown.len();
        shown.sort_by_key(|(_, words)| std::cmp::Reverse(words.len()));
        Near { shown, count }
    }
}
