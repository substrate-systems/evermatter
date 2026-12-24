//! The grammar of the overlay that adds types of notes (`note_types._Adapter`): its rows are those of `fixed.rs`, and a
//! type takes what it does not say itself from its parent.
//!
//! Every place where Python finds a fault is a refusal, because Python words the finding.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;
use serde_json::Value;

use super::{fixed, Document, Said};
use crate::derive::unicode::{casefold, nfc};
use crate::derive::value::V;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::{find, Entry};
use crate::schema::Registry;

const ROLE: &str = "role";
const FOLDER: &str = "folder";
const TIME_BOUNDED: &str = "time_bounded";
const SOURCES: &str = "sources";
/// The folder in which each page of a type is a skill. Only the pack sets it, and a type below such a one takes it.
const SKILL_FOLDER: &str = "skill_folder";
/// The order in which the pack gives the attributes that a vault may set too.
const ORDER: [&str; 4] = [ROLE, FOLDER, TIME_BOUNDED, SOURCES];
/// The attributes that no type takes from its parent (`_resolved_entry`).
const OWN: [&str; 3] = [FOLDER, "index_row", "profile"];
/// The role whose types each have an area that no other one has (`note_types.compiled`).
const COMPILED: &str = "compiled";
/// The pages that the router never selects (`_path_excluded_from_compiled_destination`).
const UNROUTED_PAGES: [&str; 3] = ["hub.md", "index.md", "log.md"];

/// The closed values that `note_types` holds, and what Python counts of the entries.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NoteTypes {
    /// The roles that a vault's own type may have (`ROLES` without the one of the pack alone).
    roles: BTreeSet<String>,
    /// `SOURCES_VALUES`.
    sources: BTreeSet<String>,
    /// The folder that a value may name above the area (`NOTES_FOLDER`).
    folder_parent: String,
    /// The folders below which the router selects no page (`_SEMANTIC_UNIT_EXEMPT_PARTS`), in folded case.
    unrouted: BTreeSet<String>,
    /// The folders of the collections, in folded case, in a vault whose areas lie beside them. None in any other vault.
    layers: Option<BTreeSet<String>>,
    /// The attributes that claim a name as the label does (`contract._tokens`).
    pub claims: Vec<String>,
    /// For a proposal, how many pages each type has. None for a save, and where Python cannot count them now.
    pub counts: Option<BTreeMap<String, i64>>,
}

impl NoteTypes {
    pub fn stated(state: &Value) -> Result<NoteTypes, Refusal> {
        NoteTypes::deserialize(state).map_err(|_| back(RegistrySkew))
    }

    /// `_Adapter.parse_document`. The entries stay as the overlay has them, and the checks run over what each one takes
    /// from its parent too.
    pub fn read(&self, registry: &Registry, document: &Document) -> Result<Said, Refusal> {
        // Any other attribute has a check that is not here. The state names none.
        require(registry.attributes.iter().all(|name| ORDER.contains(&name.as_str())), RegistrySkew)?;
        let Said { mut entries, .. } = fixed::read(registry, &fixed::Rule::Plain, document)?;
        // The frame of the call loses the order of a shipped entry's attributes. Those that no answer names come last.
        let place = |name: &String| ORDER.iter().position(|held| held == name).unwrap_or(ORDER.len());
        let shipped = entries.iter_mut().filter(|entry| entry.is_shipped);
        shipped.for_each(|entry| entry.attributes.sort_by_key(|(name, _)| place(name)));

        let mut areas = BTreeSet::new();
        for entry in &entries {
            let whole = Resolved::of(entry, &entries)?;
            if !entry.is_shipped {
                self.check(&whole)?;
            }
            let Some(folder) = whole.folder()? else { continue };
            let area = casefold(&self.area(folder)?);
            // Types of any other role may share a folder.
            require(whole.role()? != Some(COMPILED) || areas.insert(area), PageUnported)?;
        }
        Ok(Said { sharing: vec![(registry.name.clone(), entries.clone())], entries })
    }

    /// `_check_attributes` and `_check_routable`. What only the pack sets is whole in a parent, which Python has judged.
    fn check(&self, whole: &Resolved) -> Result<(), Refusal> {
        let role = whole.role()?;
        require(role.is_none_or(|role| self.roles.contains(role)), PageUnported)?;
        require(matches!(whole.get(TIME_BOUNDED), None | Some(V::Bool(_))), PageUnported)?;
        let is_known = |value: &V| value.as_str().is_some_and(|value| self.sources.contains(value));
        require(whole.get(SOURCES).is_none_or(is_known), PageUnported)?;
        require(role.is_none() || matches!(whole.get(SKILL_FOLDER), None | Some(V::Null)), PageUnported)?;
        let folder = whole.folder()?;
        require(role != Some(COMPILED) || folder.is_some_and(|folder| self.is_routed(folder)), PageUnported)?;
        require(role.is_some() || folder.is_none(), PageUnported)
    }

    /// The one name below the parent folder that `folder` says, with or without that parent (`_folder_name`).
    fn area(&self, folder: &str) -> Result<String, Refusal> {
        let parts = parts(folder);
        let below = parts.strip_prefix(&[self.folder_parent.as_str()]).unwrap_or(&parts);
        match below {
            [area] if *area != ".." => Ok((*area).to_owned()),
            _ => Err(back(PageUnported)),
        }
    }

    /// `not semantic_contract.compiled_route_exempt`.
    fn is_routed(&self, folder: &str) -> bool {
        let path = folder.replace('\\', "/");
        let parts: Vec<String> = parts(&path).into_iter().map(casefold).collect();
        !parts.iter().any(|part| self.unrouted.contains(part))
            && !parts.last().is_some_and(|name| UNROUTED_PAGES.contains(&name.as_str()))
    }

    /// `_Adapter.admission`, for the types that a delta touches: refuses an area that a type of another role or a
    /// collection holds, in a vault where all of them lie side by side.
    pub fn admits(&self, entries: &[Entry], sent: &[Entry]) -> Result<(), Refusal> {
        let Some(layers) = &self.layers else { return Ok(()) };
        // (the key, the role, the name of the area)
        let mut held = Vec::new();
        for entry in entries {
            let whole = Resolved::of(entry, entries)?;
            if let Some(folder) = whole.folder()? {
                held.push((entry, whole.role()?.map(str::to_owned), casefold(&nfc(&self.area(folder)?))));
            }
        }
        let is_free = |(own, role, area): &&(&Entry, Option<String>, String)| {
            !layers.contains(area) && held.iter().all(|(other, of, taken)| other.key == own.key || taken != area || of == role)
        };
        let mut asked = held.iter().filter(|(entry, ..)| entry.is_active() && sent.iter().any(|sent| sent.key == entry.key));
        require(asked.all(|one| is_free(&one)), ArgsUnported)
    }
}

/// A type with what it takes from its parent (`_resolved_entry`).
struct Resolved<'a> {
    own: &'a Entry,
    parent: Option<&'a Entry>,
}

impl<'a> Resolved<'a> {
    /// Refuses a parent that is none: one that is not registered, not active, or has a parent itself.
    fn of(own: &'a Entry, entries: &'a [Entry]) -> Result<Resolved<'a>, Refusal> {
        let parent = own.parent.as_ref().map(|parent| find(entries, parent).ok_or_else(|| back(PageUnported))).transpose()?;
        require(parent.is_none_or(|parent| parent.parent.is_none() && parent.is_active()), PageUnported)?;
        Ok(Resolved { own, parent })
    }

    fn get(&self, name: &str) -> Option<&'a V> {
        let inherited = || self.parent.filter(|_| !OWN.contains(&name)).and_then(|parent| parent.attribute(name));
        self.own.attribute(name).or_else(inherited)
    }

    /// Python finds a role that is null no role, also over the one of a parent.
    fn role(&self) -> Result<Option<&'a str>, Refusal> {
        match self.get(ROLE) {
            None | Some(V::Null) => Ok(None),
            Some(role) => role.as_str().map(Some).ok_or_else(|| back(PageUnported)),
        }
    }

    /// Python takes a folder that is null for none in one place and for one in another. So that goes back.
    fn folder(&self) -> Result<Option<&'a str>, Refusal> {
        self.get(FOLDER).map(|folder| folder.as_str().ok_or_else(|| back(PageUnported))).transpose()
    }
}

/// `PurePosixPath(path).parts`, with the root as a part that is empty.
fn parts(path: &str) -> Vec<&str> {
    let root = path.starts_with('/').then_some("");
    root.into_iter().chain(path.split('/').filter(|part| !matches!(*part, "" | "."))).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn types() -> NoteTypes {
        let state = serde_json::json!({
            "roles": ["compiled", "source"], "sources": ["optional"], "folder_parent": "Notes", "unrouted": ["data"],
            "layers": null, "claims": ["folder"], "counts": null,
        });
        NoteTypes::stated(&state).expect("a state")
    }

    #[test]
    fn a_folder_names_one_area() {
        let area = |folder: &str| types().area(folder).ok();
        for (folder, name) in [("Tools", "Tools"), ("Notes/Tools", "Tools"), ("./Tools//", "Tools"), ("Notes/Notes", "Notes"), ("a\\b", "a\\b")] {
            assert_eq!(area(folder).as_deref(), Some(name), "{folder}");
        }
        for folder in ["", ".", "..", "Notes", "Notes/..", "/Tools", "//Tools", "notes/Tools", "Tools/Saws", "Notes/Tools/Saws"] {
            assert_eq!(area(folder), None, "{folder}");
        }
    }

    #[test]
    fn a_folder_that_the_router_passes_over() {
        for (folder, is_routed) in [("Tools", true), ("DATA", false), ("Notes/Data", false), ("data\\saws", false), ("Log.md", false), ("log", true)] {
            assert_eq!(types().is_routed(folder), is_routed, "{folder}");
        }
    }
}
