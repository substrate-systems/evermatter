//! The grammar of the overlay that adds types of Entities (`entity_types._Adapter`): a row has fields of its own, and the
//! text keeps the order of its keys.
//!
//! Every place where Python finds a fault is a refusal, because Python words the finding.

use std::collections::{BTreeMap, BTreeSet, HashSet};

use serde::Deserialize;
use serde_json::Value;

use super::{Document, Said};
use crate::derive::unicode::{casefold, lower, nfkc, strip};
use crate::derive::value::{load, Loaded, V};
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::{find, strings, Entry, ACTIVE, DEPRECATED};
use crate::schema::Registry;

const VERSION: &str = "schema_version";
/// The part of the document that holds the rows by their key.
const ROWS: &str = "entity_types";
const FACETS: &str = "facets";
/// The fields of a row that are no list of the overlay.
const FOLDER: &str = "folder";
const GUIDANCE: &str = "capture_guidance";
const PARENT: &str = "parent";
const REPLACED_BY: &str = "replaced_by";
const SELF_IDENTITY: &str = "self_identity";
const CUES: &str = "cue_nouns";
const OPTIONAL: &str = "optional_frontmatter";
const SECTIONS: &str = "claim_sections";
const VALUES: &str = "frontmatter_values";
/// `_OVERLAY_ATTRIBUTES`, in the order in which `put` writes them.
const LISTS: [&str; 4] = [CUES, OPTIONAL, SECTIONS, VALUES];
/// The order in which `_Adapter.entries` gives the attributes of an entry.
const ORDER: [&str; 6] = [FOLDER, OPTIONAL, CUES, SELF_IDENTITY, SECTIONS, VALUES];
/// `allowed_fields` of `_parse_extension_data` beside those.
const FIELDS: [&str; 8] = [FOLDER, "label", "aliases", GUIDANCE, PARENT, "status", REPLACED_BY, SELF_IDENTITY];
/// `_FACET_NAME_RE`.
const MAX_FACET_NAME: usize = 40;

/// The closed values that `entity_types` holds, and what Python counts of the entries.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EntityTypes {
    /// The fields of a page's header that a type may name (`SUPPORTED_OPTIONAL_FRONTMATTER`).
    optional_fields: BTreeSet<String>,
    /// The characters and the names that no folder has (`_safe_folder`).
    unsafe_characters: String,
    unsafe_names: BTreeSet<String>,
    facets: Facets,
    /// The attributes that claim a name as the label does (`contract._tokens`).
    pub claims: Vec<String>,
    /// For a proposal, how many pages each type has. None for a save, and where Python cannot count them now.
    pub counts: Option<BTreeMap<String, i64>>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Facets {
    most: usize,
    /// The names that no facet has, and how a reserved one begins (`_reserved_facet_name`).
    reserved: BTreeSet<String>,
    reserved_prefix: String,
    cardinalities: BTreeSet<String>,
    kinds: BTreeSet<String>,
}

/// `_Adapter.document`. A document without a version has a finding, so Python's `setdefault` of it is never reached.
pub fn document(text: Option<&str>) -> Result<Document, Refusal> {
    let Some(text) = text else {
        return Ok(vec![(V::str(VERSION), V::Int(1)), (V::str(ROWS), V::Map(Vec::new()))]);
    };
    let Loaded::Value { value: V::Map(mut document), unique: true } = load(text)? else { return Err(back(PageUnported)) };
    let is_part = |name: &V| matches!(name.as_str(), Some(VERSION | ROWS | FACETS));
    require(document.iter().all(|(name, _)| is_part(name)), PageUnported)?;
    match document.iter_mut().find(|(name, _)| name.as_str() == Some(ROWS)) {
        Some((_, V::Map(_))) => {}
        Some((_, rows)) => {
            require(!rows.truthy(), PageUnported)?;
            *rows = V::Map(Vec::new());
        }
        None => document.push((V::str(ROWS), V::Map(Vec::new()))),
    }
    // Python also reads `true` and `1.0` as the version one.
    require(part(&document, VERSION) == Some(&V::Int(1)), PageUnported)?;
    Ok(document)
}

fn part<'a>(document: &'a Document, name: &str) -> Option<&'a V> {
    document.iter().find(|(held, _)| held.as_str() == Some(name)).map(|(_, value)| value)
}

/// `_Adapter.put`.
pub fn put(document: &mut Document, entry: &Entry, base: Option<&Entry>) -> Result<(), Refusal> {
    require(base.is_none_or(|base| !base.is_shipped), ArgsUnported)?;
    let lists = LISTS.iter().filter_map(|name| Some((*name, plain(entry.attribute(name)?))));
    let mut fields = vec![
        ("label", V::str(&entry.label)),
        ("aliases", V::Seq(entry.aliases.iter().map(V::str).collect())),
        (GUIDANCE, V::str(&entry.guidance)),
    ];
    for (name, list) in lists {
        fields.push((name, list?));
    }
    let Some((_, V::Map(rows))) = document.iter_mut().find(|(name, _)| name.as_str() == Some(ROWS)) else {
        return Err(back(PageUnported));
    };
    let is_there = rows.iter().any(|(key, _)| key.as_str() == Some(&entry.key));
    if !is_there {
        fields.insert(0, (FOLDER, entry.attribute(FOLDER).cloned().unwrap_or(V::Null)));
        if let Some(parent) = &entry.parent {
            fields.push((PARENT, V::str(parent)));
        }
        rows.push((V::str(&entry.key), V::Map(Vec::new())));
    }
    fields.push(("status", V::str(&entry.status)));
    if let Some(next) = &entry.replaced_by {
        fields.push((REPLACED_BY, V::str(next)));
    }
    let row = below_key(rows, &entry.key)?;
    for (name, value) in fields {
        set(row, name, value);
    }
    if entry.attribute(SELF_IDENTITY) == Some(&V::Bool(true)) {
        set(row, SELF_IDENTITY, V::Bool(true));
    } else {
        row.retain(|(name, _)| name.as_str() != Some(SELF_IDENTITY));
    }
    Ok(())
}

/// Sets a field as Python's `dict` does: a new one comes last, and an old one keeps its place.
fn set(fields: &mut Vec<(V, V)>, name: &str, value: V) {
    match fields.iter_mut().find(|(held, _)| held.as_str() == Some(name)) {
        Some((_, held)) => *held = value,
        None => fields.push((V::str(name), value)),
    }
}

fn below_key<'a>(rows: &'a mut [(V, V)], key: &str) -> Result<&'a mut Vec<(V, V)>, Refusal> {
    match rows.iter_mut().find(|(name, _)| name.as_str() == Some(key)) {
        Some((_, V::Map(row))) => Ok(row),
        _ => Err(back(PageUnported)),
    }
}

/// `_plain_attribute`. Python makes a list of the letters of a text, and a list that is no list then has a finding.
fn plain(value: &V) -> Result<V, Refusal> {
    let list = |value: &V| match value {
        V::Null => Ok(V::Seq(Vec::new())),
        V::Seq(_) => Ok(value.clone()),
        _ => Err(back(ArgsUnported)),
    };
    match value {
        V::Map(fields) => {
            Ok(V::Map(fields.iter().map(|(name, values)| Ok((name.clone(), list(values)?))).collect::<Result<_, Refusal>>()?))
        }
        _ => list(value),
    }
}

/// `_normalized`: what two names share that Python takes for one. It folds by `lower`, and `registry.token` by `casefold`.
fn normalized(text: &str) -> String {
    let lowered = lower(strip(text));
    let words = lowered.split(|c: char| !c.is_ascii_lowercase() && !c.is_ascii_digit());
    words.filter(|word| !word.is_empty()).collect::<Vec<_>>().join("-")
}

/// `_ID_RE`.
fn is_id(key: &str) -> bool {
    key.starts_with(|first: char| first.is_ascii_lowercase())
        && key.bytes().all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'-'))
}

/// `str(value or "").strip()`.
fn text(row: &V, name: &str) -> Result<String, Refusal> {
    Ok(V::text_if_truthy(row.get(name))?.map(|text| strip(&text).to_owned()).unwrap_or_default())
}

/// `_optional`. An empty text that Python keeps names no entry, which it then says.
fn optional(row: &V, name: &str) -> Result<Option<String>, Refusal> {
    match row.get(name) {
        None | Some(V::Null) => Ok(None),
        Some(V::Str(text)) if text.is_empty() => Ok(None),
        Some(value) => {
            let text = strip(&value.text()?).to_owned();
            require(!text.is_empty(), PageUnported)?;
            Ok(Some(text))
        }
    }
}

/// `dict.fromkeys`.
fn distinct(texts: Vec<String>) -> Vec<String> {
    let mut seen = HashSet::new();
    texts.into_iter().filter(|text| seen.insert(text.clone())).collect()
}

fn list(texts: &[String]) -> V {
    V::Seq(texts.iter().map(V::str).collect())
}

/// The names that are taken: the id, the label, the folder and the aliases of every type before.
struct Taken {
    names: HashSet<String>,
    folders: HashSet<String>,
}

impl EntityTypes {
    pub fn stated(state: &Value) -> Result<EntityTypes, Refusal> {
        EntityTypes::deserialize(state).map_err(|_| back(RegistrySkew))
    }

    /// `_Adapter.parse_document`.
    pub fn read(&self, registry: &Registry, document: &Document) -> Result<Said, Refusal> {
        let entries = self.entries(&registry.shipped()?, document)?;
        Ok(Said { sharing: vec![(registry.name.clone(), entries.clone())], entries })
    }

    /// `_parse_extension_data` and `_Adapter.entries`.
    fn entries(&self, shipped: &[Entry], document: &Document) -> Result<Vec<Entry>, Refusal> {
        let Some(V::Map(rows)) = part(document, ROWS) else { return Err(back(PageUnported)) };
        let mut taken = Taken { names: HashSet::new(), folders: HashSet::new() };
        for entry in shipped {
            let folder = entry.attribute(FOLDER).and_then(V::as_str).ok_or_else(|| back(PageUnported))?;
            taken.folders.insert(casefold(folder));
            let names = [entry.key.as_str(), &entry.label, folder];
            taken.names.extend(names.into_iter().chain(entry.aliases.iter().map(String::as_str)).map(normalized));
        }
        let mut entries = shipped.to_vec();
        // The frame of the call loses the order of a shipped entry's attributes. Those that no entry inherits come last.
        let place = |name: &String| ORDER.iter().position(|held| held == name).unwrap_or(ORDER.len());
        entries.iter_mut().for_each(|entry| entry.attributes.sort_by_key(|(name, _)| place(name)));
        for (key, row) in rows {
            let key = key.as_str().filter(|key| is_id(key)).ok_or_else(|| back(PageUnported))?;
            entries.push(self.entry(key, row, &mut taken)?);
        }
        for entry in &entries[shipped.len()..] {
            if let Some(parent) = &entry.parent {
                let root = find(&entries, parent).ok_or_else(|| back(PageUnported))?;
                let is_root = root.is_shipped || root.key != entry.key && root.parent.is_none() && root.is_active();
                require(is_root, PageUnported)?;
            }
            let is_known = |next: &String| find(&entries, next).is_some();
            require(entry.replaced_by.as_ref().is_none_or(is_known), PageUnported)?;
        }
        self.check_facets(part(document, FACETS), &entries)?;
        Ok(entries)
    }

    /// One type of the vault.
    fn entry(&self, key: &str, row: &V, taken: &mut Taken) -> Result<Entry, Refusal> {
        let V::Map(fields) = row else { return Err(back(PageUnported)) };
        let is_field = |name: &V| name.as_str().is_some_and(|name| FIELDS.contains(&name) || LISTS.contains(&name));
        require(fields.iter().all(|(name, _)| is_field(name)), PageUnported)?;
        let listed = |name: &str| row.get(name).map_or(Ok(Vec::new()), strings);

        let (folder, label, guidance) = (text(row, FOLDER)?, text(row, "label")?, text(row, GUIDANCE)?);
        require(!label.is_empty() && !guidance.is_empty() && self.is_safe(&folder), PageUnported)?;
        let aliases = strings(row.get("aliases").ok_or_else(|| back(PageUnported))?)?;
        let own = [normalized(key), normalized(&label), normalized(&folder)];
        let mut names: HashSet<String> = own.into_iter().filter(|name| !name.is_empty()).collect();
        for alias in &aliases {
            let name = normalized(alias);
            require(!name.is_empty() && names.insert(name), PageUnported)?;
        }
        require(taken.names.is_disjoint(&names) && taken.folders.insert(casefold(&folder)), PageUnported)?;
        taken.names.extend(names);

        let optional_fields = distinct(listed(OPTIONAL)?);
        require(optional_fields.iter().all(|name| self.optional_fields.contains(name)), PageUnported)?;
        let sections = distinct(listed(SECTIONS)?.iter().map(|section| lower(section)).collect());
        let cues = row.get(CUES).map(strings).transpose()?.map(distinct).unwrap_or_default();
        let status = casefold(strip(&V::text_if_truthy(row.get("status"))?.unwrap_or_else(|| ACTIVE.to_owned())));
        require(status == ACTIVE || status == DEPRECATED, PageUnported)?;
        let has_mark = match row.get(SELF_IDENTITY) {
            None => false,
            Some(V::Bool(value)) => *value,
            Some(_) => return Err(back(PageUnported)),
        };

        // In the order of `ORDER`.
        let mut attributes = vec![(FOLDER, V::Str(folder))];
        if !optional_fields.is_empty() {
            attributes.push((OPTIONAL, list(&optional_fields)));
        }
        // The nouns are the aliases unless a row says others.
        if !cues.is_empty() && cues != aliases {
            attributes.push((CUES, list(&cues)));
        }
        if has_mark {
            attributes.push((SELF_IDENTITY, V::Bool(true)));
        }
        if !sections.is_empty() {
            attributes.push((SECTIONS, list(&sections)));
        }
        let values = values(row.get(VALUES), &optional_fields)?;
        if !values.is_empty() {
            attributes.push((VALUES, V::Map(values)));
        }
        Ok(Entry {
            key: key.to_owned(),
            label,
            description: String::new(),
            guidance,
            aliases,
            status,
            replaced_by: optional(row, REPLACED_BY)?,
            parent: optional(row, PARENT)?,
            attributes: attributes.into_iter().map(|(name, value)| (name.to_owned(), value)).collect(),
            is_shipped: false,
        })
    }

    /// `_safe_folder` of a text without space at its ends.
    fn is_safe(&self, folder: &str) -> bool {
        let is_kept = |c: char| self.unsafe_characters.contains(c) || c < ' ';
        let device = casefold(folder.split('.').next().unwrap_or_default());
        strip(&nfkc(folder)) == folder
            && !folder.is_empty()
            && !folder.ends_with('.')
            && !self.unsafe_names.contains(&device)
            && !folder.contains(is_kept)
    }

    /// `_parse_facets`. A save carries this part on as it is, and none of the entries reads it.
    fn check_facets(&self, given: Option<&V>, entries: &[Entry]) -> Result<(), Refusal> {
        let Some(given) = given.filter(|given| !matches!(given, V::Null)) else { return Ok(()) };
        let Facets { most, reserved, reserved_prefix, cardinalities, kinds } = &self.facets;
        let V::Map(types) = given else { return Err(back(PageUnported)) };
        let is_facet = |(name, facet): &(V, V)| {
            let is_named = name.as_str().is_some_and(|name| {
                is_facet_name(name) && !reserved.contains(name) && !name.starts_with(reserved_prefix)
            });
            let V::Map(parts) = facet else { return false };
            is_named
                && parts.iter().all(|(part, value)| match (part.as_str(), value.as_str()) {
                    (Some("cardinality"), Some(value)) => cardinalities.contains(value),
                    (Some("value"), Some(value)) => kinds.contains(value),
                    _ => false,
                })
        };
        for (name, facets) in types {
            let is_active = name.as_str().and_then(|name| find(entries, name)).is_some_and(Entry::is_active);
            let V::Map(facets) = facets else { return Err(back(PageUnported)) };
            require(is_active && (1..=*most).contains(&facets.len()) && facets.iter().all(is_facet), PageUnported)?;
        }
        Ok(())
    }
}

fn is_facet_name(name: &str) -> bool {
    name.len() <= MAX_FACET_NAME
        && name.starts_with(|first: char| first.is_ascii_lowercase())
        && name.bytes().all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'_'))
}

/// `_parse_frontmatter_values`.
fn values(given: Option<&V>, optional_fields: &[String]) -> Result<Vec<(V, V)>, Refusal> {
    let fields = match given {
        None | Some(V::Null) => return Ok(Vec::new()),
        Some(V::Map(fields)) => fields,
        Some(_) => return Err(back(PageUnported)),
    };
    let field = |(name, values): &(V, V)| {
        let is_listed = |name: &str| optional_fields.iter().any(|field| field == name);
        require(name.as_str().is_some_and(is_listed), PageUnported)?;
        let values = distinct(strings(values)?);
        require(!values.is_empty() && !values.iter().any(|value| value.contains(['\n', '\r'])), PageUnported)?;
        Ok((name.clone(), list(&values)))
    };
    fields.iter().map(field).collect()
}
