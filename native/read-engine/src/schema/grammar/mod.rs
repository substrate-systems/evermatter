//! How a registry writes its overlay. The state names the grammar and gives its closed values. Everything else in
//! `schema` is the same for each registry.
//!
//! An overlay asks its grammar for four things: what a text says, to put an entry into the document, to take one out, and
//! the text of the document. To port another grammar, add a file with those and a variant here.

mod carriers;
mod entity_types;
mod fixed;
mod formats;
mod homes;
mod narrowed;
mod note_types;
mod ordered;
mod page_fields;
mod planning;
mod relations;
mod roles;
mod semantic;
mod statuses;
mod taxonomy;
mod topics;

use std::collections::BTreeMap;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::Value;

use self::entity_types::EntityTypes;
use self::fixed::Rule;
use self::formats::SourceFormats;
use self::narrowed::Narrowed;
use self::note_types::NoteTypes;
use self::page_fields::PageFields;
use self::planning::Planning;
use self::relations::Relations;
use self::roles::Roles;
use self::semantic::Language;
use self::statuses::Statuses;
use self::taxonomy::Taxonomy;
use super::delta::{self, find, Entry, Overlay};
use super::Registry;
use crate::derive::value::V;
use crate::json::J;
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
    /// `registry.FixedPackAdapter`, with the check that some registries add to it.
    Fixed(Rule),
    /// `entity_types._Adapter`.
    EntityTypes(Box<EntityTypes>),
    /// `note_types._Adapter`.
    NoteTypes(Box<NoteTypes>),
    /// `source_taxonomy._Adapter`.
    SourceTaxonomy(Box<Taxonomy>),
    /// `relation_registry._Adapter`.
    Relations(Box<Relations>),
    /// `semantic_language_registry._CategoryAdapter` and the adapters of the other sections of its file.
    SemanticLanguage(Box<Language>),
    /// `planning_values._Adapter`.
    PlanningValues(Box<Planning>),
    /// `lifecycle_statuses._Adapter`.
    Statuses(Box<Statuses>),
    /// `page_fields._Adapter`.
    PageFields(Box<PageFields>),
    /// `source_formats._Adapter`.
    SourceFormats(Box<SourceFormats>),
    /// `relationship_roles._Adapter`.
    RelationshipRoles(Box<Roles>),
}

/// The word of the state that names a variant.
#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Word {
    Fixed,
    EntityTypes,
    NoteTypes,
    SourceTaxonomy,
    Relations,
    SemanticLanguage,
    PlanningValues,
    Statuses,
    Homes,
    TopicCarriers,
    VocabularyTopics,
    PageFields,
    SourceFormats,
    RelationshipRoles,
}

impl Word {
    /// Whether the grammar knows the order of a mapping's keys, wherever Python shows one.
    pub fn orders_mappings(self) -> bool {
        matches!(self, Word::SemanticLanguage | Word::PageFields | Word::SourceFormats | Word::RelationshipRoles)
    }

    /// Whether an attribute may be a mapping of words, whose order only an answer to a proposal shows.
    pub fn holds_words(self) -> bool {
        matches!(self, Word::TopicCarriers)
    }
}

impl Grammar {
    /// The grammar that the state names, with its values.
    pub fn stated(word: Word, state: &Value) -> Result<Grammar, Refusal> {
        match word {
            Word::Fixed if state.as_object().is_some_and(|state| state.is_empty()) => Ok(Grammar::Fixed(Rule::Plain)),
            Word::Fixed => Err(back(RegistrySkew)),
            Word::EntityTypes => Ok(Grammar::EntityTypes(Box::new(EntityTypes::stated(state)?))),
            Word::NoteTypes => Ok(Grammar::NoteTypes(Box::new(NoteTypes::stated(state)?))),
            Word::SourceTaxonomy => Ok(Grammar::SourceTaxonomy(Box::new(Taxonomy::stated(state)?))),
            Word::Relations => Ok(Grammar::Relations(Box::new(Relations::stated(state)?))),
            Word::SemanticLanguage => Ok(Grammar::SemanticLanguage(Box::new(Language::stated(state)?))),
            Word::PlanningValues => Ok(Grammar::PlanningValues(Box::new(Planning::stated(state)?))),
            Word::Statuses => Ok(Grammar::Statuses(Box::new(Statuses::stated(state)?))),
            Word::Homes => Ok(Grammar::Fixed(Rule::Homes(stated(state)?))),
            Word::TopicCarriers => Ok(Grammar::Fixed(Rule::Carriers(stated(state)?))),
            Word::VocabularyTopics => Ok(Grammar::Fixed(Rule::Topics(stated(state)?))),
            Word::PageFields => Ok(Grammar::PageFields(Box::new(PageFields::stated(state)?))),
            Word::SourceFormats => Ok(Grammar::SourceFormats(Box::new(SourceFormats::stated(state)?))),
            Word::RelationshipRoles => Ok(Grammar::RelationshipRoles(Box::new(Roles::stated(state)?))),
        }
    }

    /// The document of a text, or of a vault without an overlay.
    pub fn document(&self, text: Option<&str>) -> Result<Document, Refusal> {
        match self {
            // These write their rows alike.
            Grammar::Fixed(_) | Grammar::NoteTypes(_) | Grammar::Statuses(_) => fixed::document(text),
            Grammar::PageFields(_) | Grammar::SourceFormats(_) | Grammar::RelationshipRoles(_) => fixed::document(text),
            Grammar::EntityTypes(_) => entity_types::document(text),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.document(text),
            Grammar::Relations(_) => relations::document(text),
            Grammar::SemanticLanguage(language) => language.document(text),
            Grammar::PlanningValues(_) => planning::document(text),
        }
    }

    /// What the document says. Refuses one in which Python finds a fault.
    pub fn read(&self, registry: &Registry, document: &Document) -> Result<Said, Refusal> {
        match self {
            Grammar::Fixed(rule) => fixed::read(registry, rule, document),
            Grammar::EntityTypes(types) => types.read(registry, document),
            Grammar::NoteTypes(types) => types.read(registry, document),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.read(document),
            Grammar::Relations(relations) => relations.read(registry, document),
            Grammar::SemanticLanguage(language) => language.read(document),
            Grammar::PlanningValues(planning) => planning.read(registry, document),
            Grammar::Statuses(statuses) => statuses.read(registry, document),
            Grammar::PageFields(fields) => fields.read(registry, document),
            Grammar::SourceFormats(formats) => formats.read(registry, document),
            Grammar::RelationshipRoles(roles) => roles.read(registry, document),
        }
    }

    /// Write `entry` into the document, over the one that is in effect under its key.
    pub fn put(&self, document: &mut Document, entry: &Entry, base: Option<&Entry>) -> Result<(), Refusal> {
        match self {
            Grammar::Fixed(_) | Grammar::NoteTypes(_) | Grammar::PlanningValues(_) | Grammar::Statuses(_) => fixed::put(document, entry, base),
            Grammar::EntityTypes(_) => entity_types::put(document, entry, base),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.put(document, entry, base),
            Grammar::Relations(_) => relations::put(document, entry, base),
            Grammar::SemanticLanguage(language) => language.put(document, entry),
            Grammar::PageFields(fields) => fields.put(document, entry),
            Grammar::SourceFormats(formats) => formats.put(document, entry),
            Grammar::RelationshipRoles(roles) => roles.put(document, entry),
        }
    }

    /// Take an entry out. Where nothing counts the uses of a key, Python keeps the entry and only deprecates it, which
    /// the delta does. Where something counts them, the removal is Python's.
    pub fn remove(&self) -> Result<(), Refusal> {
        match self {
            Grammar::Fixed(Rule::Plain) => Ok(()),
            _ => Err(back(ArgsUnported)),
        }
    }

    pub fn render(&self, document: &Document) -> Result<String, Refusal> {
        match self {
            Grammar::Fixed(_) | Grammar::NoteTypes(_) | Grammar::Statuses(_) | Grammar::SemanticLanguage(_) => fixed::render(document),
            Grammar::PageFields(_) | Grammar::SourceFormats(_) | Grammar::RelationshipRoles(_) => fixed::render(document),
            Grammar::EntityTypes(_) | Grammar::PlanningValues(_) | Grammar::Relations(_) => ordered::rendered(document),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.render(document),
        }
    }

    /// The attributes whose text counts as a name of the entry, for the collisions of a proposal.
    pub fn claims(&self) -> &[String] {
        match self {
            Grammar::Fixed(rule) => rule.claims(),
            Grammar::EntityTypes(types) => &types.claims,
            Grammar::NoteTypes(types) => &types.claims,
            Grammar::SourceTaxonomy(taxonomy) => &taxonomy.claims,
            Grammar::Relations(relations) => &relations.claims,
            _ => &[],
        }
    }

    /// Whether the key is the one that the adapter's `normalize_key` makes of it.
    pub fn is_key(&self, key: &str) -> bool {
        match self {
            Grammar::PlanningValues(planning) => planning.is_key(key),
            Grammar::Relations(_) => relations::is_key(key),
            Grammar::SemanticLanguage(language) => language.is_key(key),
            _ => delta::is_key(key),
        }
    }

    /// Whether `deprecate` has to name a replacement (`RegistrySpec.replacement_required`).
    pub fn needs_replacement(&self) -> bool {
        match self {
            Grammar::Relations(relations) => relations.needs_replacement,
            Grammar::Statuses(statuses) => statuses.replacement_required,
            Grammar::SemanticLanguage(language) => language.needs_replacement,
            _ => false,
        }
    }

    /// Refuses a proposal in which the adapter finds more than its text says (`continuity`, `admission`,
    /// `save_findings`). `sent` are the entries that it touches, as it sent them.
    pub fn admits(&self, before: &[Entry], sent: &[Entry], after: &[Entry]) -> Result<(), Refusal> {
        match self {
            Grammar::Fixed(rule) => rule.admits(after, sent),
            Grammar::NoteTypes(types) => types.admits(after, sent),
            Grammar::Relations(relations) => relations.admits(before, sent, after),
            _ => Ok(()),
        }
    }

    /// What a proposal says that an entry takes from `parent`, where the adapter has a rule of its own for it.
    pub fn inherits(&self, parent: &Entry, taken: &mut Vec<(String, J)>) -> Result<(), Refusal> {
        match self {
            Grammar::Relations(relations) => relations.inherits(parent, taken),
            _ => Ok(()),
        }
    }

    /// How many pages use each key, where the state says so.
    pub fn counts(&self) -> Option<&BTreeMap<String, i64>> {
        match self {
            Grammar::Fixed(rule) => rule.counts(),
            Grammar::PlanningValues(_) | Grammar::Statuses(_) => None,
            Grammar::PageFields(_) | Grammar::SourceFormats(_) | Grammar::RelationshipRoles(_) => None,
            Grammar::EntityTypes(types) => types.counts.as_ref(),
            Grammar::NoteTypes(types) => types.counts.as_ref(),
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.counts.as_ref(),
            Grammar::Relations(relations) => relations.counts.as_ref(),
            Grammar::SemanticLanguage(language) => language.counts.as_ref(),
        }
    }

    /// Whether only the owner may set the attribute.
    pub fn is_owners(&self, attribute: &str) -> bool {
        match self {
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.is_owners(attribute),
            _ => false,
        }
    }

    /// Whether `read` takes a text by hand as Python does, or refuses it. Python reads the relations with another parser
    /// than the one that the engine shares with it, and the two do not refuse the same texts.
    pub fn reads_any_text(&self) -> bool {
        !matches!(self, Grammar::Fixed(_) | Grammar::SourceTaxonomy(_) | Grammar::Relations(_))
    }

    /// Whether the names of a proposal compare by letters that differ between the versions of Unicode.
    pub fn folds_names(&self) -> bool {
        matches!(self, Grammar::SemanticLanguage(_))
    }

    /// What the grammar shares with the others whose overlay may touch a shipped entry.
    fn narrowed(&self) -> Option<&Narrowed> {
        match self {
            Grammar::PageFields(fields) => Some(&fields.narrowed),
            Grammar::SourceFormats(formats) => Some(&formats.narrowed),
            Grammar::RelationshipRoles(roles) => Some(&roles.narrowed),
            _ => None,
        }
    }

    /// The row of the call, whose attributes stand in the caller's order, with what lies below them in that order too.
    pub fn ordered(&self, row: V) -> Result<V, Refusal> {
        match self.narrowed() {
            None => Ok(row),
            Some(narrowed) => narrowed.ordered(row),
        }
    }

    /// Whether a row is judged beside those before it. The text of a save has the rows by their keys, and so in another
    /// order than the document may have.
    pub fn hangs_on_order(&self) -> bool {
        matches!(self, Grammar::RelationshipRoles(_))
    }

    /// Whether the rows of a page may read the registry (`RegistrySpec.page_input`).
    pub fn feeds_rows(&self) -> bool {
        !matches!(self, Grammar::Fixed(Rule::Topics(_)))
    }

    /// Refuses a save where a page that the state was read from has changed, beside those that `Inputs::hold` knows.
    pub fn stands(&self, store: &Connection) -> Result<(), Refusal> {
        match self {
            Grammar::Fixed(Rule::Carriers(carriers)) => carriers.stands(store),
            _ => Ok(()),
        }
    }
}

/// The closed values of a rule.
fn stated<T: serde::de::DeserializeOwned>(state: &Value) -> Result<Box<T>, Refusal> {
    T::deserialize(state).map(Box::new).map_err(|_| back(RegistrySkew))
}

/// The overlay as this module's callers hold it.
impl Overlay {
    /// Refuses an overlay that Python read otherwise in a registry beside the one of the call.
    pub fn is_as_stated(&self) -> Result<(), Refusal> {
        match &self.grammar {
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.agrees(&self.sharing),
            Grammar::SemanticLanguage(language) => language.agrees(&self.sharing),
            _ => Ok(()),
        }
    }

    /// Refuses a restore that changes what only the owner may set.
    pub fn keeps_owner_values(&self, after: &Overlay) -> Result<(), Refusal> {
        match &self.grammar {
            Grammar::SourceTaxonomy(taxonomy) => taxonomy.keeps_owner_values(&self.sharing, &after.sharing),
            _ => Ok(()),
        }
    }

    /// Refuses a proposal that takes a spelling from an entry which has to keep it (`_KindAdapter.continuity`).
    pub fn keeps_spellings(&self, after: &Overlay) -> Result<(), Refusal> {
        match &self.grammar {
            Grammar::SemanticLanguage(language) => language.keeps_spellings(&self.entries, &after.entries, &after.document),
            _ => Ok(()),
        }
    }

    /// Whether the commit of `text` over this overlay changes what a derived row reads (`rederive.changes_rows`). None
    /// where `Saving::plan` has the rule. Refuses a text that the owner has to review first.
    pub fn changes_rows(&self, text: &str) -> Result<Option<bool>, Refusal> {
        match &self.grammar {
            Grammar::SemanticLanguage(language) => language.changes_rows(&self.document, text).map(Some),
            _ => Ok(None),
        }
    }

    /// Refuses a restore after which Python would tell something about an entry that it changes. Python looks only at what
    /// a registry says of others then (`cross_registry`).
    pub fn admits_restored(&self, before: &Overlay) -> Result<(), Refusal> {
        let Grammar::Fixed(Rule::Topics(_)) = &self.grammar else { return Ok(()) };
        let is_changed = |entry: &&Entry| find(&before.entries, &entry.key).is_none_or(|held| !held.equals(entry));
        let changed: Vec<Entry> = self.entries.iter().filter(is_changed).cloned().collect();
        self.grammar.admits(&before.entries, &changed, &self.entries)
    }

    pub fn render(&self) -> Result<String, Refusal> {
        self.grammar.render(&self.document)
    }
}
