//! The checks of links, citations and lineage.

mod citations;
mod identities;
pub(crate) mod lineage;
mod orphans;
mod pointers;
pub(super) mod receipts;
mod relations;
pub(super) mod resolver;
mod sources;
mod wikilinks;

use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::Path;

use serde::Deserialize;

use crate::fold;
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::yaml::Y;

use super::corpus::Corpus;
use super::finding::Outcome;
use super::State;

const CATEGORIES: [&str; 13] = [
    "broken_wikilink",
    "forward_reference",
    "orphan_entity",
    "unresolved_source_citation",
    "reference_identity",
    "owner_identity",
    "source_pointer_drift",
    "source_identity_conflict",
    "source_correction_unanswered",
    "supersession_integrity",
    "relationship_orphan",
    "missing_sources",
    "derivation_double_counting",
];

/// The `links` part of the audit's state.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    types: Types,
    /// The folder of the entities below the managed root, with its slash.
    entities: String,
    /// Whether the worker keeps a graph of the vault.
    graph: bool,
    /// The origin of an edge that a name in a page's prose makes.
    mention: String,
    /// The folders below the managed root that hold captured material, each with its slash.
    captured: Vec<String>,
    /// Each spelling of a reference before its id.
    ref_prefixes: Vec<String>,
    /// The most bytes of a correction's receipt, and the most corrections that a citation follows.
    receipt_bytes: u64,
    hops: usize,
    /// The folder beside the receipts that tells of Sources taken out of the vault.
    custody: String,
    /// How the name of a protected original starts, and how the page beside another Markdown original ends.
    protected: String,
    notes_suffix: String,
    /// How a reference is written before its id, and the key of a page's id.
    ref_written: String,
    id_field: String,
    /// The state of an identity check that found a conflict, and the steps for a document that shows one DOI and for any
    /// other. A step has the values of a page between two NUL characters each.
    conflict: String,
    one_doi: String,
    other_dois: String,
    /// Whether the originals can be in a store beside the vault.
    offloaded: bool,
    /// The keys of a card that name its file, those of its descriptors, the key in a descriptor, and the descriptor that
    /// has a size.
    pointers: Vec<String>,
    descriptors: Vec<String>,
    descriptor_path: String,
    sized_descriptor: String,
    /// The folder of the Sources, one of `captured`.
    sources: String,
    /// What is said of each problem of a pointer, and the calls that repair one. None where a call has another form.
    problems: HashMap<String, String>,
    pointer_calls: Option<PointerCalls>,
    /// None where the vault has no one field that marks the owner's page.
    owner: Option<Owner>,
    /// Whether the owner may write each page that is no captured material: the vault has no read-only list.
    writable: bool,
    /// The spellings of the shipped statuses, and those of a page that is current.
    statuses: HashSet<String>,
    live: HashSet<String>,
    /// The endings of a file name and the tags that say that a page is broad on purpose.
    broad_endings: Vec<String>,
    broad_tags: HashSet<String>,
    /// How far the sources of a page are followed, and how many links in all.
    deepest: usize,
    most_edges: usize,
    /// The scheme of a stored reference, and one of a page before its id.
    stored_scheme: String,
    ref_stored: String,
    rows: Rows,
    /// The most citations that a finding lists, and the most bytes of each.
    listed_claims: usize,
    claim_bytes: usize,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct PointerCalls {
    move_back: String,
    repoint: String,
    repoint_unknown: String,
}

/// What `owner_identity.resolve` goes by.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Owner {
    /// The file of the context catalogue, its schema and the stamp of a whole one.
    file: String,
    schema: String,
    built: String,
    /// The entity types whose pages may have the mark, and the class of a page that is current.
    types: HashSet<String>,
    live: String,
    stray_fix: String,
    live_fix: String,
}

/// The keys of the page types that a predicate of `note_types` selects.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Types {
    compiled: HashSet<String>,
    raw: HashSet<String>,
    captured: HashSet<String>,
    sources_required: HashSet<String>,
}

/// What `store_meta` records when the derived rows are those of this build (`vault_store.rederive.read`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rows {
    overlay_revision_key: String,
    registry_revision_key: String,
    owner_schema_key: String,
    owner_schema: i64,
    admission_key: String,
    admission: i64,
    catalogue_schema: String,
}

/// `note_types.Basis.selects` for the type of a page.
fn selects(keys: &HashSet<String>, front: &Y) -> Result<bool, Reason> {
    let Some(Y::Str(written)) = front.get("type") else { return Ok(false) };
    Ok(keys.contains(&fold::casefold(py_strip(written)).ok_or(Reason::PageUnported)?))
}

/// A finished text of the worker with the values of a page in their places.
fn fill(template: &str, values: &HashMap<&str, String>) -> Result<String, Reason> {
    let mut text = String::new();
    for (at, piece) in template.split('\0').enumerate() {
        text.push_str(if at % 2 == 0 { piece } else { values.get(piece).ok_or(Reason::RegistrySkew)? });
    }
    Ok(text)
}

pub fn serves(category: &str) -> bool {
    CATEGORIES.contains(&category)
}

/// The files beside the store that these checks read.
pub fn sidecars<'s>(state: &'s State, wanted: &BTreeSet<String>) -> Vec<&'s Path> {
    let owner = state.links.as_ref().and_then(|rules| rules.owner.as_ref());
    owner.filter(|_| wanted.contains("owner_identity")).map(|owner| Path::new(&owner.file)).into_iter().collect()
}

pub fn check(corpus: &Corpus, state: &State, wanted: &BTreeSet<String>) -> Result<Vec<(&'static str, Outcome)>, Reason> {
    let rules = state.links.as_ref().ok_or(Reason::RegistrySkew)?;
    let asked = |name: &str| wanted.contains(name);
    let mut outcomes = Vec::new();
    // One pass finds both.
    if let Some(name) = ["broken_wikilink", "forward_reference"].into_iter().find(|name| asked(name)) {
        outcomes.push((name, wikilinks::check(corpus, wanted)?));
    }
    if asked("orphan_entity") {
        outcomes.push(("orphan_entity", orphans::check(corpus, rules)?));
    }
    if asked("unresolved_source_citation") {
        outcomes.push(("unresolved_source_citation", citations::check(corpus, rules)?));
    }
    if asked("reference_identity") {
        outcomes.push(("reference_identity", identities::references(corpus, rules)?));
    }
    if asked("owner_identity") {
        // Python says `unknown` where no one field marks a page.
        let owner = rules.owner.as_ref().ok_or(Reason::NotPorted)?;
        outcomes.push(("owner_identity", identities::owner(corpus.window.opened(Path::new(&owner.file))?, owner)?));
    }
    if asked("source_pointer_drift") {
        outcomes.push(("source_pointer_drift", pointers::check(corpus, rules)?));
    }
    if asked("source_identity_conflict") {
        outcomes.push(("source_identity_conflict", sources::conflicts(corpus, rules)?));
    }
    if asked("source_correction_unanswered") {
        outcomes.push(("source_correction_unanswered", sources::unanswered(corpus, rules)?));
    }
    if asked("supersession_integrity") {
        outcomes.push(("supersession_integrity", lineage::supersession(corpus, rules)?));
    }
    if asked("relationship_orphan") {
        outcomes.push(("relationship_orphan", relations::check(corpus, rules)?));
    }
    if asked("missing_sources") {
        outcomes.push(("missing_sources", lineage::unsourced(corpus, rules)?));
    }
    if asked("derivation_double_counting") {
        outcomes.push(("derivation_double_counting", lineage::derivation(corpus, rules)?));
    }
    Ok(outcomes)
}
