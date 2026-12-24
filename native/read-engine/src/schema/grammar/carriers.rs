//! What `topic_carriers._check` and `topic_carriers._Adapter.admission` ask of a carrier: a kind and a match that no
//! other one has, and topics that the vault knows.

use std::collections::{BTreeMap, BTreeSet, HashSet};

use rusqlite::{params, Connection};
use serde::Deserialize;

use super::fixed::{named, parts};
use crate::derive::unicode::{casefold, strip};
use crate::derive::value::V;
use crate::note::tags::written;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::Entry;

// The attributes that `topic_carriers.SPEC` fixes.
const KIND: &str = "kind";
const MATCH: &str = "match";
const TOPICS: &str = "topics";
const ORIGIN: &str = "origin";
const REJECTED: &str = "rejected";

/// The state of the grammar (`save_state_schema._carriers`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Carriers {
    kinds: Kinds,
    origins: Vec<String>,
    /// `topic_carriers.MAX_MATCH_CHARS`.
    max_match: usize,
    /// How a folder is read where the folders have no parent. None where it is read as it is written.
    selector: Option<Selector>,
    /// The domains that a topic may name.
    domains: BTreeSet<String>,
    /// The projects that the call may mean, each with the domains that a person gave it.
    projects: BTreeMap<String, Vec<String>>,
    /// The folders that the call may mean and that may carry a topic, each with a page in it.
    folders: BTreeMap<String, String>,
    /// The last row of the audit trail that those pages are as new as. None for a store without one.
    as_of: Option<i64>,
    pub counts: Option<BTreeMap<String, i64>>,
}

/// The words of the attribute for the three things that a carrier may match.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Kinds {
    project: String,
    folder: String,
    tag: String,
}

/// `layout.translate_path` to the layout in which the areas lie at the top.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Selector {
    /// The folder around all pages with its slash, and the one around the areas, as a person may have written them.
    wrapper: String,
    parent: String,
    areas: BTreeSet<String>,
}

impl Carriers {
    pub fn check(&self, entries: &[Entry]) -> Result<(), Refusal> {
        let mut seen = HashSet::new();
        for entry in entries {
            let (kind, matched) = self.matched(entry)?;
            let (topics, rejected) = (named(entry, TOPICS)?, named(entry, REJECTED)?);
            self.origin(entry, &topics)?;
            require(topics.iter().all(|topic| !rejected.contains(topic)), PageUnported)?;
            require(seen.insert((kind, self.identity(kind, matched))), PageUnported)?;
        }
        Ok(())
    }

    /// `topic_carriers._match`.
    fn matched<'a>(&self, entry: &'a Entry) -> Result<(&'a str, &'a str), Refusal> {
        let text = |name: &str| entry.attribute(name).and_then(V::as_str).ok_or_else(|| back(PageUnported));
        let (kind, matched) = (text(KIND)?, text(MATCH)?);
        require(!matched.is_empty() && matched.chars().count() <= self.max_match, PageUnported)?;
        if kind == self.kinds.tag {
            // `topic_carriers.tag_form`.
            let form = casefold(&written(strip(matched).trim_start_matches('#')));
            require(form == matched, PageUnported)?;
        } else if kind == self.kinds.folder {
            parts(matched)?;
        } else {
            require(kind == self.kinds.project, PageUnported)?;
        }
        Ok((kind, matched))
    }

    /// `topic_carriers._origin`: a word for each topic and for nothing else.
    fn origin(&self, entry: &Entry, topics: &[&str]) -> Result<(), Refusal> {
        let given = match entry.attribute(ORIGIN) {
            None => &[][..],
            Some(V::Map(given)) => given,
            Some(_) => return Err(back(PageUnported)),
        };
        let is_known = |(topic, origin): &(V, V)| {
            topic.as_str().is_some_and(|topic| topics.contains(&topic))
                && origin.as_str().is_some_and(|origin| self.origins.iter().any(|known| known == origin))
        };
        let is_given = |topic: &&str| given.iter().any(|(name, _)| name.as_str() == Some(topic));
        require(given.iter().all(is_known) && topics.iter().all(is_given), PageUnported)
    }

    /// The second part of `topic_carriers.identity_of`.
    fn identity(&self, kind: &str, matched: &str) -> String {
        if kind == self.kinds.project {
            return matched.to_owned();
        }
        let selector = self.selector.as_ref().filter(|_| kind == self.kinds.folder);
        casefold(selector.map_or(matched, |selector| selector.read(matched)))
    }

    /// `topic_carriers._Adapter.admission`.
    pub fn admits(&self, entry: &Entry) -> Result<(), Refusal> {
        if !entry.is_active() {
            return Ok(());
        }
        let (kind, matched) = self.matched(entry)?;
        let topics = named(entry, TOPICS)?;
        require(topics.iter().all(|topic| self.domains.contains(*topic)), ArgsUnported)?;
        if kind == self.kinds.project {
            let declared = self.projects.get(matched).ok_or_else(|| back(ArgsUnported))?;
            require(topics.iter().all(|topic| declared.iter().all(|held| held != topic)), ArgsUnported)?;
        }
        require(kind != self.kinds.folder || self.folders.contains_key(matched), ArgsUnported)
    }

    /// Refuses a save where a folder may have lost the page by which Python found that it is not empty.
    pub fn stands(&self, store: &Connection) -> Result<(), Refusal> {
        for page in self.folders.values() {
            let is_there = store.prepare("SELECT 1 FROM store_pages WHERE path = ?1")?.exists([page])?;
            let is_moved = match self.as_of {
                None => false,
                Some(as_of) => {
                    let later = "SELECT 1 FROM store_audit WHERE seq > ?1 AND (path = ?2 OR from_path = ?2)";
                    store.prepare(later)?.exists(params![as_of, page])?
                }
            };
            if !is_there || is_moved {
                return Err(back(RegistrySkew));
            }
        }
        Ok(())
    }
}

impl Selector {
    fn read<'a>(&self, folder: &'a str) -> &'a str {
        let rest = folder.strip_prefix(self.wrapper.as_str()).unwrap_or(folder);
        match rest.split_once('/') {
            Some((head, tail)) if head == self.parent => {
                let area = tail.split_once('/').map_or(tail, |(area, _)| area);
                if self.areas.contains(area) { tail } else { rest }
            }
            _ => rest,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Selector;

    #[test]
    fn a_folder_is_read_as_the_layout_without_parents_has_it() {
        let selector = Selector { wrapper: "Shed/".into(), parent: "Pages".into(), areas: ["Tools".to_owned()].into() };
        let read = [
            ("Pages/Tools/Saws", "Tools/Saws"), ("Shed/Pages/Tools", "Tools"), ("Pages/tools", "Pages/tools"), ("Shed/Tools", "Tools"),
            ("Pages/Books", "Pages/Books"), ("Pages", "Pages"), ("Shed", "Shed"), ("Tools/Pages/Tools", "Tools/Pages/Tools"),
        ];
        for (written, read) in read {
            assert_eq!(selector.read(written), read, "{written}");
        }
    }
}
