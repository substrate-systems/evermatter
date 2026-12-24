//! What `vocabulary_topics._check`, `parse_document` and `save_findings` ask of a tie: an entry of another registry that
//! no other tie names, and topics, all of which the vault knows.

use std::collections::{BTreeMap, BTreeSet, HashSet};

use serde::Deserialize;

use super::fixed::named;
use crate::derive::unicode::strip;
use crate::derive::value::V;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::Refusal;
use crate::schema::delta::Entry;

// The attributes that `vocabulary_topics.SPEC` fixes.
const REGISTRY: &str = "registry";
const KEY: &str = "key";
const TOPICS: &str = "topics";

/// The state of the grammar (`save_state_schema._topics`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Topics {
    /// The registries that a tie may name.
    registries: BTreeSet<String>,
    /// `vocabulary_topics.MAX_KEY_CHARS`.
    max_key: usize,
    /// The domains that a topic may name.
    domains: BTreeSet<String>,
    /// The keys that lead to an active entry, of each registry that the call may mean.
    live: BTreeMap<String, BTreeSet<String>>,
    pub counts: Option<BTreeMap<String, i64>>,
}

impl Topics {
    pub fn check(&self, entries: &[Entry]) -> Result<(), Refusal> {
        let mut seen = HashSet::new();
        for entry in entries {
            require(!named(entry, TOPICS)?.is_empty(), PageUnported)?;
            require(seen.insert(self.tied(entry)?), PageUnported)?;
        }
        Ok(())
    }

    /// `vocabulary_topics._tied`.
    fn tied<'a>(&self, entry: &'a Entry) -> Result<(&'a str, &'a str), Refusal> {
        let text = |name: &str| entry.attribute(name).and_then(V::as_str).ok_or_else(|| back(PageUnported));
        let (registry, key) = (text(REGISTRY)?, text(KEY)?);
        require(self.registries.contains(registry), PageUnported)?;
        require(!key.is_empty() && strip(key) == key && key.chars().count() <= self.max_key, PageUnported)?;
        Ok((registry, key))
    }

    /// `vocabulary_topics._Adapter.save_findings`, which looks at a tie out of service too.
    pub fn admits(&self, entry: &Entry) -> Result<(), Refusal> {
        let (registry, key) = self.tied(entry)?;
        require(named(entry, TOPICS)?.iter().all(|topic| self.domains.contains(*topic)), ArgsUnported)?;
        require(self.live.get(registry).is_some_and(|live| live.contains(key)), ArgsUnported)
    }
}
