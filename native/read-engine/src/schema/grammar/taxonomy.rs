//! The grammar of an overlay that holds several open registries, each in a section of its own (`source_taxonomy`).
//!
//! A row lies over the shipped entry of its key, and what it does not say stays as shipped. A save makes only the row
//! that it touches anew. All others, also those of the other sections, are written as they were loaded. Python adds a
//! finding for each fault, and one finding keeps its save back, so a fault in any section is a refusal here.

use std::collections::{BTreeMap, HashMap, HashSet};

use serde::Deserialize;
use serde_json::Value;

use super::{ordered, Document, Said};
use crate::derive::unicode::{casefold, nfkc, strip};
use crate::derive::value::{load, Loaded, V};
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::{find, Entry, ACTIVE, DEPRECATED};
use crate::schema::{digest, value};
use crate::source::slug;

const VERSION: &str = "schema_version";
// The fields of a row that every section reads, and those that only some do (`Section::reads`).
const LABEL: &str = "label";
const FOLDER: &str = "path_label";
const DESCRIPTION: &str = "description";
const ALIASES: &str = "aliases";
const STATUS: &str = "status";
const REPLACED_BY: &str = "replaced_by";
const NEEDS_LINK: &str = "requires_url";
const EACH: [&str; 7] = [LABEL, FOLDER, DESCRIPTION, ALIASES, STATUS, REPLACED_BY, NEEDS_LINK];
const PARENT: &str = "parent";
const CLASSES: &str = "sensitivity";
/// The attribute of a shipped entry whose folder no other entry may use.
const RESERVED: &str = "reserved_path";

/// The state of the grammar (`save_state_schema._taxonomy`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Taxonomy {
    /// The name of the registry that the call changes.
    own: String,
    /// The comment lines that every save writes first.
    header: String,
    schema_version: i64,
    /// Each registry of the overlay, in Python's order of the registries.
    sections: Vec<Section>,
    max_key: usize,
    /// Names that no folder may have on some system.
    reserved_names: Vec<String>,
    /// The attributes whose text counts as a name of the entry (`contract._tokens`).
    pub claims: Vec<String>,
    /// How many pages use each key. None where nothing has counted them, or where the call does not ask.
    pub counts: Option<BTreeMap<String, i64>>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Section {
    /// The registry, and the key of the document that holds its rows.
    name: String,
    section: String,
    reads: Vec<String>,
    owner_value: Option<OwnerValue>,
    shipped: Vec<Value>,
    /// `effective_digest` of what Python read in this section.
    digest: String,
}

/// A value that only the owner's own settings tool may set, and what it may be.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct OwnerValue {
    field: String,
    values: Vec<String>,
}

impl Taxonomy {
    pub fn stated(state: &Value) -> Result<Taxonomy, Refusal> {
        Taxonomy::deserialize(state).map_err(|_| back(RegistrySkew))
    }

    /// `_Adapter.document`: the top of the document as it is, and an empty mapping for each section that is not there.
    pub fn document(&self, text: Option<&str>) -> Result<Document, Refusal> {
        let mut document = match text.map(load).transpose()? {
            None | Some(Loaded::Value { value: V::Null, .. }) => Vec::new(),
            Some(Loaded::Value { value: V::Map(document), unique: true }) => document,
            _ => return Err(back(PageUnported)),
        };
        require(document.iter().all(|(name, _)| name.as_str().is_some()), PageUnported)?;
        let place = |document: &Document, name: &str| document.iter().position(|(held, _)| held.as_str() == Some(name));
        if place(&document, VERSION).is_none() {
            document.push((V::str(VERSION), V::Int(self.schema_version)));
        }
        for Section { section, .. } in &self.sections {
            match place(&document, section).map(|at| &mut document[at].1) {
                None => document.push((V::str(section), V::Map(Vec::new()))),
                Some(V::Map(_)) => {}
                Some(held @ V::Null) => *held = V::Map(Vec::new()),
                Some(_) => return Err(back(PageUnported)),
            }
        }
        Ok(document)
    }

    /// `taxonomy_from_data(governed=True)` and `_Adapter.entries`, for every section.
    pub fn read(&self, document: &Document) -> Result<Said, Refusal> {
        let mut sharing = Vec::new();
        for section in &self.sections {
            let rows = document.iter().find(|(name, _)| name.as_str() == Some(&section.section));
            let Some((_, V::Map(rows))) = rows else { return Err(back(PageUnported)) };
            let entries = self.merged(section, rows)?;
            validate_parents(&entries)?;
            validate_names(&entries)?;
            sharing.push((section.name.clone(), entries));
        }
        let own = sharing.iter().find(|(name, _)| *name == self.own).ok_or_else(|| back(RegistrySkew))?;
        Ok(Said { entries: own.1.clone(), sharing })
    }

    /// `_merge_section`. Two rows may have keys that normalize to the same one, and the later lies over the earlier.
    fn merged(&self, section: &Section, rows: &[(V, V)]) -> Result<Vec<Entry>, Refusal> {
        let shipped: Vec<Entry> = section.shipped.iter().map(|row| Entry::shipped(&value(row)?)).collect::<Result<_, _>>()?;
        let mut entries = shipped.clone();
        for (key, row) in rows {
            let key = self.normalized(key.as_str().ok_or_else(|| back(PageUnported))?)?;
            let of_label;
            let row: &[(V, V)] = match row {
                V::Null => &[],
                V::Str(_) => {
                    of_label = [(V::str(LABEL), row.clone())];
                    &of_label
                }
                V::Map(row) => row,
                _ => return Err(back(PageUnported)),
            };
            let place = entries.iter().position(|entry| entry.key == key);
            let entry = self.entry(section, &shipped, &key, row, place.map(|at| &entries[at]))?;
            match place {
                Some(at) => entries[at] = entry,
                None => entries.push(entry),
            }
        }
        Ok(entries)
    }

    /// `_definition_from_entry` of a row over `base`.
    fn entry(
        &self, section: &Section, shipped: &[Entry], key: &str, row: &[(V, V)], base: Option<&Entry>,
    ) -> Result<Entry, Refusal> {
        let owner = section.owner_value.as_ref();
        let is_read = |name: &str| {
            EACH.contains(&name) || section.reads.iter().any(|read| read == name) || owner.is_some_and(|own| own.field == name)
        };
        require(row.iter().all(|(name, _)| name.as_str().is_some_and(is_read)), PageUnported)?;
        let get = |name: &str| row.iter().find(|(held, _)| held.as_str() == Some(name)).map(|(_, value)| value);
        // The text of a field that says something. Python takes `str()` of any other value, which is not ported.
        let text = |name: &str| match get(name) {
            None | Some(V::Null) => Ok(None),
            Some(V::Str(text)) => Ok(Some(text.as_str()).filter(|text| !text.is_empty())),
            Some(_) => Err(back(PageUnported)),
        };
        let stripped = |name: &str| Ok::<_, Refusal>(text(name)?.map(strip).filter(|text| !text.is_empty()).map(str::to_owned));
        let label = stripped(LABEL)?.or_else(|| base.map(|base| base.label.clone())).unwrap_or_else(|| derive_label(key));
        let of_base = |name: &str| base.and_then(|base| base.attribute(name));
        let folder = match (text(FOLDER)?, of_base(FOLDER)) {
            (Some(folder), _) => self.folder(folder)?,
            (None, Some(V::Str(folder))) => folder.clone(),
            (None, Some(_)) => return Err(back(RegistrySkew)),
            (None, None) => derive_folder(key),
        };
        let is_reserved = |entry: &Entry| entry.attribute(RESERVED).is_some_and(V::truthy);
        let holds = |entry: &Entry| entry.attribute(FOLDER).and_then(V::as_str).is_some_and(|held| casefold(held) == casefold(&folder));
        let owner_of_folder = shipped.iter().find(|entry| is_reserved(entry) && holds(entry));
        // Such an entry keeps its folder, and no other one takes it.
        let is_kept = match (owner_of_folder, find(shipped, key).is_some_and(is_reserved)) {
            (Some(owner), _) => owner.key == key,
            (None, is_reserved) => !is_reserved,
        };
        require(is_kept, PageUnported)?;
        let status = casefold(strip(text(STATUS)?.unwrap_or(ACTIVE)));
        require(status == ACTIVE || status == DEPRECATED, PageUnported)?;
        let mut aliases: Vec<String> = Vec::new();
        let stated = texts(get(ALIASES))?.into_iter().map(|alias| self.normalized(alias)).collect::<Result<Vec<_>, _>>()?;
        for alias in stated.iter().chain(base.iter().flat_map(|base| &base.aliases)) {
            if alias != key && !aliases.contains(alias) {
                aliases.push(alias.clone());
            }
        }
        let replaced_by = match text(REPLACED_BY)? {
            Some(next) => Some(strip(next).to_owned()).filter(|next| !next.is_empty()),
            None => base.and_then(|base| base.replaced_by.clone()),
        };
        let parent = match text(PARENT)? {
            Some(parent) => Some(self.normalized(parent)?),
            None => base.and_then(|base| base.parent.clone()),
        };
        let needs_link = match get(NEEDS_LINK) {
            None | Some(V::Null) => of_base(NEEDS_LINK).is_some_and(V::truthy),
            Some(V::Bool(needs)) => *needs,
            Some(_) => return Err(back(PageUnported)),
        };
        let mut attributes = vec![(FOLDER.to_owned(), V::Str(folder))];
        if needs_link {
            attributes.push((NEEDS_LINK.to_owned(), V::Bool(true)));
        }
        let read_here = |name: &String| {
            name == FOLDER || name == NEEDS_LINK || name == CLASSES || owner.is_some_and(|own| own.field == *name)
        };
        // What only the product says of an entry.
        attributes.extend(base.iter().flat_map(|base| &base.attributes).filter(|(name, _)| !read_here(name)).cloned());
        let classes = match get(CLASSES) {
            None => of_base(CLASSES).cloned(),
            stated => {
                let mut classes: Vec<V> = Vec::new();
                for class in texts(stated)?.into_iter().map(|class| V::str(strip(class))) {
                    if !classes.contains(&class) {
                        classes.push(class);
                    }
                }
                Some(V::Seq(classes))
            }
        };
        attributes.extend(classes.filter(V::truthy).map(|classes| (CLASSES.to_owned(), classes)));
        if let Some(OwnerValue { field, values }) = owner {
            let held = match get(field) {
                None => of_base(field).cloned(),
                Some(V::Null) => None,
                Some(V::Str(text)) if values.iter().any(|value| value == strip(text)) => Some(V::str(strip(text))),
                Some(_) => return Err(back(PageUnported)), // among them `off` without quotes, which is false
            };
            attributes.extend(held.map(|held| (field.clone(), held)));
        }
        Ok(Entry {
            key: key.to_owned(),
            label,
            description: stripped(DESCRIPTION)?.or_else(|| base.map(|base| base.description.clone())).unwrap_or_default(),
            guidance: String::new(),
            aliases,
            status,
            replaced_by,
            parent,
            attributes,
            is_shipped: base.is_some_and(|base| base.is_shipped),
        })
    }

    /// `_Adapter.put`: only what is not empty is written.
    pub fn put(&self, document: &mut Document, entry: &Entry, base: Option<&Entry>) -> Result<(), Refusal> {
        require(self.normalized(&entry.key).is_ok_and(|key| key == entry.key), ArgsUnported)?;
        let section = self.sections.iter().find(|section| section.name == self.own).ok_or_else(|| back(RegistrySkew))?;
        let mut row = vec![(LABEL, V::Str(Some(entry.label.clone()).filter(|label| !label.is_empty()).unwrap_or_else(|| derive_label(&entry.key))))];
        // Python writes any other value as it is. Reading it back is then not ported.
        match entry.attribute(FOLDER).filter(|folder| folder.truthy()) {
            None => {}
            Some(folder @ V::Str(_)) => row.push((FOLDER, folder.clone())),
            Some(_) => return Err(back(ArgsUnported)),
        }
        if !entry.description.is_empty() {
            row.push((DESCRIPTION, V::str(&entry.description)));
        }
        if !entry.aliases.is_empty() {
            row.push((ALIASES, V::Seq(entry.aliases.iter().map(V::str).collect())));
        }
        row.push((STATUS, V::str(&entry.status)));
        row.extend(entry.replaced_by.as_ref().map(|next| (REPLACED_BY, V::str(next))));
        row.extend(entry.parent.as_ref().map(|parent| (PARENT, V::str(parent))));
        match entry.attribute(NEEDS_LINK) {
            None | Some(V::Null | V::Bool(false)) => {}
            Some(V::Bool(true)) => row.push((NEEDS_LINK, V::Bool(true))),
            Some(_) => return Err(back(ArgsUnported)),
        }
        match entry.attribute(CLASSES) {
            None | Some(V::Null) => {}
            Some(V::Seq(classes)) if classes.is_empty() => {}
            Some(classes @ V::Seq(items)) if items.iter().all(|item| item.as_str().is_some()) => {
                row.push((CLASSES, classes.clone()));
            }
            Some(_) => return Err(back(ArgsUnported)),
        }
        if let Some(OwnerValue { field, .. }) = &section.owner_value {
            if let Some(held) = entry.attribute(field) {
                // Python says where the owner's value went when its entry leaves service.
                require(entry.is_active() || base.is_some_and(|base| !base.is_active()), ArgsUnported)?;
                row.push((field, held.clone()));
            }
        }
        let row = V::Map(row.into_iter().map(|(name, value)| (V::str(name), value)).collect());
        let rows = document.iter_mut().find(|(name, _)| name.as_str() == Some(&section.section));
        let Some((_, V::Map(rows))) = rows else { return Err(back(PageUnported)) };
        match rows.iter_mut().find(|(key, _)| key.as_str() == Some(&entry.key)) {
            Some((_, held)) => *held = row,
            None => rows.push((V::str(&entry.key), row)),
        }
        Ok(())
    }

    /// `_Adapter.render`: the header, which is comments alone, then the document in its own order.
    pub fn render(&self, document: &Document) -> Result<String, Refusal> {
        Ok(self.header.clone() + &ordered::rendered(document)?)
    }

    /// Whether the attribute of an entry of this registry is one that only the owner sets.
    pub fn is_owners(&self, attribute: &str) -> bool {
        let own = self.sections.iter().find(|section| section.name == self.own);
        own.and_then(|section| section.owner_value.as_ref()).is_some_and(|owner| owner.field == attribute)
    }

    /// Whether Python read the same in every section, also in those that the call does not change.
    pub fn agrees(&self, sharing: &[(String, Vec<Entry>)]) -> Result<(), Refusal> {
        for (section, (name, entries)) in self.sections.iter().zip(sharing) {
            require(digest(name, entries)? == section.digest, PageUnported)?;
        }
        Ok(())
    }

    /// Refuses a change of a value that only the owner sets. Python has a sentence for it (`_Adapter.owner_changes`).
    pub fn keeps_owner_values(&self, before: &[(String, Vec<Entry>)], after: &[(String, Vec<Entry>)]) -> Result<(), Refusal> {
        for (section, ((_, before), (_, after))) in self.sections.iter().zip(before.iter().zip(after)) {
            let Some(OwnerValue { field, .. }) = &section.owner_value else { continue };
            let held = |entries: &[Entry], key: &str| find(entries, key).and_then(|entry| entry.attribute(field)).cloned();
            let is_kept = |entry: &Entry| held(before, &entry.key) == held(after, &entry.key);
            require(before.iter().chain(after).all(is_kept), ArgsUnported)?;
        }
        Ok(())
    }

    /// `source_taxonomy.normalize`.
    fn normalized(&self, raw: &str) -> Result<String, Refusal> {
        let folded = nfkc(raw);
        let key = slug::of(strip(&folded), usize::MAX).ok_or_else(|| back(PageUnported))?;
        let is_key = key.len() <= self.max_key && key.starts_with(|first: char| first.is_ascii_lowercase());
        require(is_key && !self.reserved_names.contains(&key), PageUnported)?;
        Ok(key)
    }

    /// `_validate_path_label`.
    fn folder(&self, label: &str) -> Result<String, Refusal> {
        let folded = nfkc(label);
        let cleaned = strip(&folded).trim_matches('.');
        let is_safe = !cleaned.is_empty() && !cleaned.chars().any(|c| "<>:\"/\\|?*".contains(c) || c < ' ');
        let stem = casefold(cleaned.split('.').next().unwrap_or_default());
        require(is_safe && !self.reserved_names.contains(&stem), PageUnported)?;
        Ok(cleaned.to_owned())
    }
}

/// `_string_list`, without the values that Python makes text of.
fn texts(value: Option<&V>) -> Result<Vec<&str>, Refusal> {
    let is_blank = |text: &str| strip(text).is_empty();
    match value {
        None | Some(V::Null) => Ok(Vec::new()),
        Some(V::Str(text)) if !is_blank(text) => Ok(vec![text]),
        Some(V::Seq(items)) => {
            let texts = items.iter().map(|item| item.as_str().ok_or_else(|| back(PageUnported)));
            Ok(texts.collect::<Result<Vec<_>, _>>()?.into_iter().filter(|text| !is_blank(text)).collect())
        }
        Some(_) => Err(back(PageUnported)),
    }
}

/// `_validate_parents`: each parent is an entry, and no chain of parents comes back to its start.
fn validate_parents(entries: &[Entry]) -> Result<(), Refusal> {
    for entry in entries {
        let (mut above, mut steps) = (entry, 0);
        while let Some(parent) = &above.parent {
            above = find(entries, parent).ok_or_else(|| back(PageUnported))?;
            steps += 1;
            require(steps <= entries.len(), PageUnported)?;
        }
    }
    Ok(())
}

/// `_report_segment_collisions`, and the rule of `taxonomy_from_data` that an alias names one entry.
fn validate_names(entries: &[Entry]) -> Result<(), Refusal> {
    let mut folders = HashSet::new();
    let folder = |entry: &Entry| entry.attribute(FOLDER).and_then(V::as_str).map(casefold);
    require(entries.iter().all(|entry| folders.insert(folder(entry))), PageUnported)?;
    let mut owners: HashMap<&str, &str> = entries.iter().map(|entry| (entry.key.as_str(), entry.key.as_str())).collect();
    for entry in entries {
        for alias in &entry.aliases {
            require(*owners.entry(alias).or_insert(&entry.key) == entry.key, PageUnported)?;
        }
    }
    Ok(())
}

fn capitalized(word: &str) -> String {
    let (first, rest) = word.split_at(usize::from(!word.is_empty()));
    first.to_ascii_uppercase() + rest
}

/// `marine-biology` to `Marine biology`. A key is ASCII.
fn derive_label(key: &str) -> String {
    capitalized(&key.replace('-', " "))
}

/// `marine-biology` to `Marine Biology`.
fn derive_folder(key: &str) -> String {
    key.split('-').map(capitalized).collect::<Vec<_>>().join(" ")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_key_gives_a_label_and_a_folder() {
        assert_eq!((derive_label("marine-biology").as_str(), derive_folder("marine-biology").as_str()), ("Marine biology", "Marine Biology"));
        assert_eq!((derive_label("map").as_str(), derive_folder("map-2d").as_str()), ("Map", "Map 2d"));
    }
}
