//! The part of `connect_memory` that reads the graph around a page or around units (`epistemic_graph.graph_context`), and what the
//! frame says of the vault for it (`read_engine_graph_context_state.graph_context_frame_state`).

mod plan;
mod units;
mod view;
mod walk;

use std::collections::{HashMap, HashSet};

use serde::Deserialize;
use serde_json::Value;

use crate::fold;
use crate::protocol::Reason;
use crate::read;

pub use plan::Wanted;
pub use units::{From, Texts};
pub use view::View;
pub use walk::{walk, Found};

use super::context;
use super::entity::token;

/// The `graph_context` part of a request's `state`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// The files that the registries were read from: those of the `search` part, or the two are of different times.
    pub overlays: Value,
    pub relations: plan::Relations,
    pub entities: Entities,
    /// None where a registry of the units cannot be read.
    pub units: Option<crate::units::Vocabulary>,
    pub labels: plan::Labels,
    pub generation: units::Generation,
    pub traversal: plan::Traversal,
    pub candidate: Candidate,
    /// `traversal_profiles.MAX_DEPTH`, `MAX_NODES` and `MAX_EDGES`.
    pub bounds: (i64, i64, i64),
    /// `EDGE_INSPECTION_MULTIPLIER`: how many edges a walk may look at for each that it may show.
    pub inspections: usize,
    /// The most rows that one level reads.
    pub rows: usize,
    /// The log of the vault's changes.
    pub log: String,
    /// The header's fields with which a page can hold the readings of an original.
    pub readings: Vec<String>,
    pub pack: context::pack::Bounds,
    /// Whether the worker would say that its embedding matrix still loads.
    pub matrix_waits: bool,
}

/// How the graph marks what only its page's own definitions give a meaning.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Candidate {
    kind: String,
    status: String,
}

/// The entity types (`entity_types.EntityTypeRegistry`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Entities {
    fingerprint: String,
    /// The `type` keys that make a page the hub of an entity.
    hubs: HashSet<String>,
    /// A type's id by its token and by those of its aliases, by its folded folder, and by that folder's token.
    names: HashMap<String, String>,
    folders: HashMap<String, String>,
    folder_tokens: HashMap<String, String>,
    /// The family of each type.
    families: HashMap<String, String>,
}

impl Entities {
    /// The type that a text names, with its family (`EntityTypeRegistry.resolve`, `family_of`).
    fn resolve(&self, value: &str) -> Result<Option<(&str, &str)>, Reason> {
        let token = token(value);
        let id = match self.names.get(&token) {
            Some(id) => Some(id),
            None => {
                let folder = fold::casefold(read::py_strip(value)).ok_or(Reason::PageUnported)?;
                self.folders.get(&folder).or_else(|| self.folder_tokens.get(&token))
            }
        };
        Ok(id.and_then(|id| Some((id.as_str(), self.families.get(id)?.as_str()))))
    }

    /// The families that a filter names.
    pub fn families(&self, asked: &[String]) -> Result<HashSet<String>, Reason> {
        let mut families = HashSet::new();
        for asked in asked.iter().map(|asked| read::py_strip(asked)).filter(|asked| !asked.is_empty()) {
            families.insert(match self.resolve(asked)? {
                Some((_, family)) => family.to_owned(),
                None => fold::casefold(asked).ok_or(Reason::ArgsUnported)?,
            });
        }
        Ok(families)
    }
}

/// What a call asks of the graph, before the profile bounds it.
pub struct Asked {
    pub depth: i64,
    pub nodes: i64,
    pub edges: i64,
    /// The traversal profile by its name.
    pub profile: String,
    pub relations: Vec<String>,
    pub kinds: HashSet<String>,
    pub families: HashSet<String>,
}
