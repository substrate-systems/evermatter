//! How a registry writes its overlay. The state names the grammar and gives its closed values. Everything else in
//! `schema` is the same for each registry.
//!
//! An overlay asks its grammar for four things: what a text says, to put an entry into the document, to take one out, and
//! the text of the document. To port another grammar, add a file with those and a variant here.

mod entity_types;
mod fixed;
mod ordered;
mod taxonomy;

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::Value;

use self::entity_types::EntityTypes;
use self::taxonomy::Taxonomy;
use super::delta::{Entry, Overlay};
use super::Registry;
use crate::derive::value::V;
use crate::note::back;
use crate::protocol::Reason::{ArgsUnported, RegistrySkew};
use crate::save::Refusal;

/// The top of an overlay's document, in its own order.
pub type Document = Vec<(V, V)>;

/// What a document says.
pub struct Said {
    /// The entries of the registry that are in effect: the shipped ones first, then those of the overlay.
    pub entries: Vec<Entry>,
    /// The entries of each registry that this overlay holds, by its name and in Python's order of the registries.
    pub sharing: Vec<(String, Vec<Entry>)>,
}

#[derive(Clone, Debug)]
pub enum Grammar {
    /// `registry.FixedPackAdapter`.
    Fixed,
    /// `entity_types._Adapter`.
    EntityTypes(Box<EntityTypes>),
    /// `source_taxonomy._Adapter`.
    SourceTaxonomy(Box<Taxonomy>),
}

/// The word of the state that names a variant.
#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Word {
    Fixed,
    EntityTypes,
    SourceTaxonomy,
}

impl Grammar {
    /// The grammar that the state names, with its values.
    pub fn stated(word: Word, state: &Value) -> Result<Grammar, Refusal> {
        match word {
            Word::Fixed if state.as_object().is_some_and(|state| state.is_empty()) => Ok(Grammar::Fixed),
            Word::Fixed => Err(back(RegistrySkew)),
            Word::EntityTypes => Ok(Grammar::EntityTypes(Box::new(EntityTypes::stated(state)?))),
            Word::SourceTaxonomy => Ok(Grammar::SourceTaxonomy(Box::new(Taxonomy::stated(state)?))),
        }
    }

    /// The document of a text, or of a vault without an overlay.
    pub fn document(&self, text: Option<&str>) -> Result<Document, Refusal> {
        match self {
            Grammar::Fixed => fixed::document(text),
            Grammar::EntityTypes(_) => entity_types::document(text),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.document(text),
        }
    }

    /// What the document says. Refuses one in which Python finds a fault.
    pub fn read(&self, registry: &Registry, document: &Document) -> Result<Said, Refusal> {
        match self {
            Grammar::Fixed => fixed::read(registry, document),
            Grammar::EntityTypes(types) => types.read(registry, document),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.read(document),
        }
    }

    /// Write `entry` into the document, over the one that is in effect under its key.
    pub fn put(&self, document: &mut Document, entry: &Entry, base: Option<&Entry>) -> Result<(), Refusal> {
        match self {
            Grammar::Fixed => fixed::put(document, entry, base),
            Grammar::EntityTypes(_) => entity_types::put(document, entry, base),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.put(document, entry, base),
        }
    }

    /// Take an entry out. Where nothing counts the uses of a key, Python keeps the entry and only deprecates it, which
    /// the delta does. Where something counts them, the removal is Python's.
    pub fn remove(&self) -> Result<(), Refusal> {
        match self {
            Grammar::Fixed => Ok(()),
            Grammar::EntityTypes(_) | Grammar::SourceTaxonomy(_) => Err(back(ArgsUnported)),
        }
    }

    pub fn render(&self, document: &Document) -> Result<String, Refusal> {
        match self {
            Grammar::Fixed => fixed::render(document),
            Grammar::EntityTypes(_) => ordered::rendered(document),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.render(document),
        }
    }

    /// The attributes whose text counts as a name of the entry, for the collisions of a proposal.
    pub fn claims(&self) -> &[String] {
        match self {
            Grammar::Fixed => &[],
            Grammar::EntityTypes(types) => &types.claims,
            Grammar::SourceTaxonomy(taxonomy) => &taxonomy.claims,
        }
    }

    /// How many pages use each key, where the state says so.
    pub fn counts(&self) -> Option<&BTreeMap<String, i64>> {
        match self {
            Grammar::Fixed => None,
            Grammar::EntityTypes(types) => types.counts.as_ref(),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.counts.as_ref(),
        }
    }

    /// Whether only the owner may set the attribute.
    pub fn is_owners(&self, attribute: &str) -> bool {
        match self {
            Grammar::Fixed | Grammar::EntityTypes(_) => false,
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.is_owners(attribute),
        }
    }

    /// Whether `read` takes a text by hand as Python does, or refuses it.
    pub fn reads_any_text(&self) -> bool {
        matches!(self, Grammar::EntityTypes(_))
    }
}

/// The overlay as this module's callers hold it.
impl Overlay {
    /// Refuses an overlay that Python read otherwise in a registry beside the one of the call.
    pub fn is_as_stated(&self) -> Result<(), Refusal> {
        match &self.grammar {
            Grammar::Fixed | Grammar::EntityTypes(_) => Ok(()),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.agrees(&self.sharing),
        }
    }

    /// Refuses a restore that changes what only the owner may set.
    pub fn keeps_owner_values(&self, after: &Overlay) -> Result<(), Refusal> {
        match &self.grammar {
            Grammar::Fixed | Grammar::EntityTypes(_) => Ok(()),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.keeps_owner_values(&self.sharing, &after.sharing),
        }
    }

    pub fn render(&self) -> Result<String, Refusal> {
        self.grammar.render(&self.document)
    }
}
