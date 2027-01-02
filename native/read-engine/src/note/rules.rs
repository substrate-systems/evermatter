//! What a save of a note takes from the vault's registries and layout, by name. Python states all of it
//! (`evermatter.save_state_notes`), so no kind, category, status, note type or relation stands in the engine.

use std::collections::{BTreeMap, BTreeSet};

use rusqlite::Connection;
use serde::Deserialize;

use super::entity::Ends;
use super::naming::Naming;
use super::page::stored;
use super::routing::Routing;
use super::require;
use crate::derive::inputs::Meaning;
use crate::derive::unicode::{casefold, strip};
use crate::protocol::Reason::{DerivationBehind, VaultLayout};
use crate::save::secrets::Secrets;
use crate::save::Refusal;
use crate::source::Census;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The vault's root, as an answer names it.
    pub vault: String,
    /// Whether the registries have no fault that changes what Python saves, add no kind, label or trait to the shipped
    /// ones, by which this engine reads a page, and need no approval that a save would have to bind.
    pub is_sound: bool,
    /// Whether the vault keeps contracts of its own for its pages.
    pub has_contracts: bool,
    /// The file that says the vault is installed.
    pub manifest: String,
    /// Each spelling of a kind that a new observation may have, by the kind it names.
    pub kinds: BTreeMap<String, String>,
    /// The kind of a dated observation whose caller names none. None where the section that would hold it may itself be
    /// a unit of a kind that the vault adds.
    pub dated_kind: Option<String>,
    pub replacement: Replacement,
    /// Each known spelling of a category, with the category it names and how.
    categories: BTreeMap<String, (String, Known)>,
    /// The spellings that the vault adds and Python alone judges (`save_state_notes._own_categories`).
    own_categories: BTreeSet<String>,
    pub relations: BTreeMap<String, Relation>,
    /// The spellings of relations to which the vault gives a meaning of its own, each with this meaning by the origin of
    /// the relation. One without any is Python's alone (`save_state_notes._own_relations`).
    pub own_relations: BTreeMap<String, BTreeMap<String, Meaning>>,
    /// The folders of the pages that a note may cite.
    pub citable: Vec<String>,
    /// The types of Entity that each relation takes. None where Python cannot read the types of the vault.
    pub entity_ends: Option<Ends>,
    /// The version of the relations' registry, as an answer names it.
    pub registry: String,
    /// The class of each lifecycle status.
    statuses: BTreeMap<String, Class>,
    types: BTreeMap<String, NoteType>,
    pub editor: Editor,
    /// The Markdown files that a caller's link may name though the store has no row for them, by path: the title, and
    /// whether the file keeps its name and its title from a new page.
    pub loose: BTreeMap<String, (Option<String>, bool)>,
    /// Whether the file of a row that Records refused has a header for which Python saves no note at all.
    pub has_torn_file: bool,
    pub routing: Routing,
    /// What an answer says of a note that no typed relation connects, and of one that states only relations which say
    /// no more than that two pages are related.
    pub untyped: Finding,
    pub generic: Finding,
    /// The advice for a note that nothing connects, as the app that asks spells the call.
    pub relate: String,
    /// What an answer says of the registry of the relations, whatever the page states.
    pub registry_findings: Vec<Finding>,
    /// The folder of the relation reviews, the one of the history entries, and the log.
    pub reviews: String,
    pub history: String,
    pub log: String,
    /// The prefix of every Entity page.
    pub entities: String,
    /// The frontmatter keys that ask for a check that this engine does not have.
    pub foreign_fields: BTreeSet<String>,
    /// The fields of a header that no save here sets, folded. None from a state that does not say.
    pub fields: Option<BTreeSet<String>>,
    /// Those of them that hold the names a page answers to, as a header spells them.
    #[serde(default)]
    pub name_fields: BTreeSet<String>,
    /// The pages that answer to a name which this call gives to its page. None from a state that was read for no such call.
    pub claimed: Option<BTreeSet<String>>,
    /// None in a vault where this engine does not work out where a new page goes.
    pub new: Option<New>,
    /// None while Python would write more of the index pages anew than the counts of a new note.
    pub listing: Option<Listing>,
    secrets: Secrets,
}

/// What places, names and describes a new page.
#[derive(Deserialize)]
pub struct New {
    /// The types that a new page may have, of those that ask for no value of their own.
    pub types: BTreeMap<String, NewType>,
    pub default_type: String,
    pub projects: BTreeSet<String>,
    pub names: Naming,
    /// The folders whose pages do not count as users of a tag, each between slashes.
    pub untagged: Vec<String>,
    /// The ids of the sources that a corrected one replaced.
    pub corrected: BTreeSet<String>,
    /// The folder of the files that bind a source to its originals.
    pub custody: String,
    /// The header field that holds a page's id.
    pub id_field: String,
    /// What an answer says of a page without a sensitivity class, as JSON.
    pub sensitivity: String,
    pub classes: crate::classes::Rules,
}

#[derive(Deserialize)]
pub struct NewType {
    folder: String,
    /// What files the pages of the type below its folder.
    pub partition: Partition,
    /// The folder of each project or domain, in a vault that files the pages by it.
    by_part: Option<BTreeMap<String, String>>,
    /// The domains that a page of the type may have. None for a type that asks for none.
    pub domains: Option<Domains>,
    /// How the index pages name the type (`Listing`).
    pub row: String,
    /// The status of a new page, and whether the log and the index name it.
    pub status: String,
    pub shows_status: bool,
    /// How the page names its projects, or None for a type without any.
    pub projects: Option<Projects>,
    /// Whether an answer says that sources are missing.
    pub needs_sources: bool,
    /// The values that a call may give in `fields`. None where it may give none.
    pub typed: Option<super::typed::Takes>,
}

impl NewType {
    /// The folder of a new page of these projects and of the domain `filed`, and the name that an index gives it below the
    /// folder of its type. None where Python would spell the folder after another one.
    pub fn folder(&self, projects: &[String], filed: Option<&str>) -> Option<(&str, Option<&str>)> {
        let Some(by_part) = &self.by_part else { return Some((&self.folder, None)) };
        let folder = match self.partition {
            Partition::None => None,
            Partition::Project => by_part.get(projects.first()?),
            Partition::Domain => by_part.get(filed?),
        }?;
        Some((folder, folder.rsplit('/').next()))
    }
}

/// `note_types.PARTITIONS`, without the medium: such a page starts with a status that waits, and Python saves it.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Partition {
    None,
    Project,
    Domain,
}

/// The domains by which a page is filed (`vocabulary_resolution.resolve_notes_domain`).
#[derive(Deserialize)]
pub struct Domains {
    /// The mark of the registry that they come from.
    snapshot: String,
    /// The folder of each one. A call that names a domain in another way gives the call back.
    places: BTreeMap<String, String>,
}

/// The fields of `vocabulary_resolution.DomainBinding`, in Python's order.
pub type Bound<'a> = [(&'static str, &'a str); 6];

impl Domains {
    pub fn bound(&self, key: &str) -> Option<Bound<'_>> {
        let (key, folder) = self.places.get_key_value(key)?;
        Some([
            ("family", "domain"),
            ("requested", key),
            ("canonical", key),
            ("destination", folder),
            ("match_kind", "exact"),
            ("snapshot", &self.snapshot),
        ])
    }
}

/// The index pages, and what in them counts a new note, by `NewType::row`.
#[derive(Deserialize)]
pub struct Listing {
    /// The hash of each index page for which this holds, and the pages that they count.
    pub pages: BTreeMap<String, String>,
    pub census: Census,
    /// The index pages of the vault, of the sources, of the entities, and of the notes where they have a folder.
    pub top: String,
    pub sources: String,
    pub entities: String,
    pub notes: Option<String>,
    /// The rows of the vault's index.
    pub rows: BTreeMap<String, Vec<String>>,
    /// The heading in the index of the notes, without its count. None for a type without one there.
    pub headings: BTreeMap<String, Option<String>>,
}

impl Listing {
    /// Refuses once an index page, or the number of the pages that they count, is no longer what Python found: its next
    /// save of a note may write other counts.
    pub fn check(&self, store: &Connection) -> Result<(), Refusal> {
        for (page, sha256) in &self.pages {
            require(stored(store, page)?.is_some_and(|held| held.base.sha256 == *sha256), VaultLayout)?;
        }
        require(self.census.stands(store)?, DerivationBehind)
    }
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Projects {
    Single,
    List,
}

/// What the editor that shows the vault makes of a link.
#[derive(Deserialize)]
pub struct Editor {
    /// The Markdown files that it lists besides the pages: a link's shortest text must not name one.
    pub others: Vec<String>,
    /// Whether it opens the managed folder as its root, although the vault is above it.
    pub is_inside: bool,
}

/// `ContractFinding` in the words of the surface that serves the call, but for the page.
#[derive(Deserialize)]
pub struct Finding {
    pub code: String,
    pub severity: String,
    pub detail: String,
    pub remediation: String,
    pub governed_element_identity: Vec<String>,
    pub resolved_rule: Vec<String>,
}

impl Finding {
    /// The order of the findings of one page (`semantic_contract._finding_sort_key`).
    pub fn rank(&self) -> (&str, &[String], &[String], &str) {
        (&self.code, &self.governed_element_identity, &self.resolved_rule, &self.detail)
    }
}

/// How a spelling names a category.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Known {
    Core,
    Alias,
    /// The vault adds it, for every page and under this one name.
    Extension,
    /// No registry holds it. It names itself, and a review may take it up.
    Open,
}

impl Known {
    pub fn name(self) -> &'static str {
        match self {
            Known::Core => "core",
            Known::Alias => "alias",
            Known::Extension => "extension",
            Known::Open => "open",
        }
    }
}

#[derive(Deserialize)]
pub struct Relation {
    pub family: String,
    /// The registry that holds it, as an answer names it: the shipped one, or the public one of the vault.
    pub instance: String,
    /// Why such a relation connects no note, whatever its ends are: when a unit states it, and when a field of the
    /// header does.
    pub unfit: Vec<String>,
    pub unfit_in_header: Vec<String>,
    /// Whether it says no more than that two pages are related.
    pub is_generic: bool,
    /// Whether a save may add it without a review of its own.
    pub is_addable: bool,
    /// Whether the header of a page can say it, in the field that names the page's sources.
    pub is_citation: bool,
    pub symmetric: bool,
    /// The roles that the pages at both ends may have, or None where any may.
    pub endpoints: Option<Endpoints>,
}

/// How a claim takes the place of another one on its page: the kind that it has when neither the caller nor the old one
/// names one, and the relation that says so.
#[derive(Deserialize)]
pub struct Replacement {
    pub kind: String,
    pub relation: String,
    /// Every relation that says so, also one that the vault adds.
    pub relations: BTreeSet<String>,
}

#[derive(Deserialize)]
pub struct Endpoints {
    pub subject: BTreeSet<String>,
    pub object: BTreeSet<String>,
}

#[derive(Deserialize)]
pub struct NoteType {
    pub role: Option<String>,
    pub is_compiled: bool,
    pub takes_units: bool,
    /// Whether a typed relation to such a page connects a note.
    pub qualifies: bool,
    /// Whether a plain link to such a page connects a note.
    pub is_connectable: bool,
    /// Whether such a page is what somebody else said or wrote, which a note cites.
    pub is_raw: bool,
    pub is_profile: bool,
}

/// `lifecycle_statuses`: what a status lets its page do.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Class {
    Live,
    /// Another page took the place of this one.
    Superseded,
    #[serde(other)]
    Other,
}

impl Rules {
    /// The category that a normalized spelling names, and how. None where only Python can say.
    pub fn category<'a>(&'a self, key: &'a str) -> Option<(&'a str, Known)> {
        match self.categories.get(key) {
            _ if self.own_categories.contains(key) => None,
            Some((name, known)) => Some((name, *known)),
            None => Some((key, Known::Open)),
        }
    }

    pub fn note_type(&self, written: &str) -> Option<&NoteType> {
        self.types.get(&casefold(strip(written)))
    }

    /// Whether `written` is a lifecycle status as the registry spells it.
    pub fn is_status(&self, written: &str) -> bool {
        self.statuses.contains_key(written)
    }

    /// The class of a page with this status. A page without one is live. None where a vocabulary of the vault decides.
    pub fn class(&self, status: Option<&str>) -> Option<Class> {
        let written = status.map(|status| casefold(strip(status))).unwrap_or_default();
        if written.is_empty() {
            return Some(Class::Live);
        }
        self.statuses.get(&token(&written)).copied()
    }

    /// Whether a note may cite the page at `path`.
    pub fn is_citable(&self, path: &str) -> bool {
        self.citable.iter().any(|folder| path.starts_with(folder.as_str()))
    }

    /// Whether `text` may hold a card number or a labelled credential, which Python takes out before it saves.
    pub fn may_hold_a_secret(&self, text: &str) -> bool {
        self.secrets.may_be_in(text)
    }
}

/// `registry.token`: the ASCII letters and digits of a word, the rest between them as one `-`.
pub fn token(written: &str) -> String {
    let words = written.split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit()));
    words.filter(|word| !word.is_empty()).collect::<Vec<_>>().join("-")
}
