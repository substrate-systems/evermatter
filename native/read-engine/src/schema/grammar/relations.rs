//! The grammar of the overlay that adds types of relations (`relation_registry._Adapter`): each row refines one shipped
//! relation, its parent. A row that is there keeps its text, and only a few of its fields may move.
//!
//! Python reads the saved overlay more mildly than a proposal: a fault that a saved row carries is then a warning. Every
//! fault is a refusal here, whatever its weight, so the two readings are one.

use std::collections::{BTreeMap, BTreeSet, HashSet};

use serde::Deserialize;
use serde_json::Value;

use super::{Document, Said};
use crate::derive::edges::normalized;
use crate::derive::unicode::strip;
use crate::derive::value::{load, Loaded, V};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::{find, strings, Entry, ACTIVE, DEPRECATED};
use crate::schema::{value, Registry};

const VERSION: &str = "schema_version";
/// The part of the document that holds the rows by their key.
const ROWS: &str = "extensions";
// The fields of a row that are no attribute of the entry.
const PARENT: &str = "parent";
const DESCRIPTION: &str = "description";
const LABEL: &str = "label";
const ALIASES: &str = "aliases";
const STATUS: &str = "status";
const REPLACED_BY: &str = "replaced_by";
// The attributes. All but the last three stand in a row under the same name.
const FAMILY: &str = "family";
const DIRECTION: &str = "direction";
const INVERSE: &str = "inverse";
const ORIGINS: &str = "origins";
const SOURCES: &str = "source_kinds";
const TARGETS: &str = "target_kinds";
const ENDPOINTS: &str = "endpoints";
const ROLE: &str = "presentation_role";
const SCOPE: &str = "scope";
const BEHAVIOURS: &str = "behaviours";
/// `_STORED_BEHAVIOURS`: how a row names them.
const STORED_BEHAVIOURS: &str = "declared_behaviours";
/// What only a shipped entry has (`RelationDefinition.generic`, `RelationDefinition.frontmatter_fields`).
const GENERIC: &str = "generic";
const BINDINGS: &str = "frontmatter_fields";
/// `_DEFINITION_FIELDS`.
const FIELDS: [&str; 16] = [
    PARENT, DESCRIPTION, LABEL, ALIASES, STATUS, REPLACED_BY, FAMILY, DIRECTION, INVERSE, ORIGINS, SOURCES, TARGETS, ENDPOINTS,
    ROLE, SCOPE, STORED_BEHAVIOURS,
];
/// `_ATTRIBUTE_FIELDS`: the order in which `put` writes the attributes of a new row. The scope follows them.
const WRITTEN: [&str; 9] = [FAMILY, DIRECTION, INVERSE, ORIGINS, SOURCES, TARGETS, ENDPOINTS, BEHAVIOURS, ROLE];
/// The order in which `_Adapter.entries` gives the attributes of an entry.
const ORDER: [&str; 12] =
    [FAMILY, DIRECTION, ORIGINS, INVERSE, ROLE, GENERIC, SOURCES, TARGETS, ENDPOINTS, BEHAVIOURS, BINDINGS, SCOPE];
/// The two parts of a scope, in the order of an entry.
const SCOPES: [&str; 2] = ["projects", "page_types"];
/// `relation_endpoints.SIDES`, and how a token of a side begins.
const SIDES: [&str; 2] = ["subject", "object"];
const ENTITY: &str = "entity";
const NOTE_ROLE: &str = "role";

/// The closed values that `relation_registry` holds, and what Python counts of the entries.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Relations {
    directions: BTreeSet<String>,
    /// The direction that a new relation may take from its parent without a notice.
    plain_direction: String,
    origins: BTreeSet<String>,
    /// The origins of a row that says none.
    plain_origins: Vec<String>,
    behaviours: BTreeSet<String>,
    /// The behaviour that no relation takes from its parent.
    not_inherited: String,
    /// The roles of notes that an endpoint may name (`note_types.ROLES`).
    roles: BTreeSet<String>,
    /// How the explicit spelling of a shipped relation begins.
    shipped_prefix: String,
    /// Whether every deprecation but one by a removal names a replacement (`RegistrySpec.replacement_required`).
    pub needs_replacement: bool,
    /// The attributes that claim a name as the label does (`contract._tokens`).
    pub claims: Vec<String>,
    /// For a proposal, how many edges each relation has. None for a save, and where Python cannot count them now.
    pub counts: Option<BTreeMap<String, i64>>,
}

/// `_Adapter.document`. A document without a version has a finding, so Python's `setdefault` of it is never reached.
pub fn document(text: Option<&str>) -> Result<Document, Refusal> {
    let Some(text) = text else {
        return Ok(vec![(V::str(VERSION), V::Int(1)), (V::str(ROWS), V::Map(Vec::new()))]);
    };
    let Loaded::Value { value: V::Map(mut document), unique: true } = load(text)? else { return Err(back(PageUnported)) };
    require(document.iter().all(|(name, _)| matches!(name.as_str(), Some(VERSION | ROWS))), PageUnported)?;
    match document.iter_mut().find(|(name, _)| name.as_str() == Some(ROWS)) {
        Some((_, V::Map(_))) => {}
        Some((_, rows)) => {
            require(!rows.truthy(), PageUnported)?;
            *rows = V::Map(Vec::new());
        }
        None => document.push((V::str(ROWS), V::Map(Vec::new()))),
    }
    // Python also reads `true` and `1.0` as the version one.
    require(document.iter().any(|(name, value)| name.as_str() == Some(VERSION) && *value == V::Int(1)), PageUnported)?;
    Ok(document)
}

/// `_Adapter.put`.
pub fn put(document: &mut Document, entry: &Entry, base: Option<&Entry>) -> Result<(), Refusal> {
    require(base.is_none_or(|base| !base.is_shipped), ArgsUnported)?;
    let Some((_, V::Map(rows))) = document.iter_mut().find(|(name, _)| name.as_str() == Some(ROWS)) else {
        return Err(back(PageUnported));
    };
    let mut aliases: Vec<V> = Vec::new();
    for alias in entry.aliases.iter().map(|alias| V::Str(normalized(alias))) {
        if !aliases.contains(&alias) {
            aliases.push(alias);
        }
    }
    let label = (!entry.label.is_empty()).then(|| (LABEL, V::str(&entry.label)));
    let next = entry.replaced_by.as_ref().map(|next| (REPLACED_BY, V::str(next)));
    if base.is_some() {
        // What the entry means is as it was, so the rest of the row stays as it stands.
        let Some((_, V::Map(row))) = rows.iter_mut().find(|(key, _)| key.as_str() == Some(&entry.key)) else {
            return Err(back(PageUnported));
        };
        let role = entry.attribute(ROLE).map(|role| (ROLE, role.clone()));
        let moved = [(ALIASES, V::Seq(aliases)), (STATUS, V::str(&entry.status))].into_iter().chain(next).chain(role).chain(label);
        moved.for_each(|(name, value)| set(row, name, value));
        return Ok(());
    }
    let mut row = vec![
        (PARENT, entry.parent.as_ref().map_or(V::Null, V::str)),
        (DESCRIPTION, V::str(&entry.description)),
    ];
    row.extend(label);
    for name in WRITTEN {
        let says_something = |value: &&V| match value {
            V::Null => false,
            V::Str(text) => !text.is_empty(),
            V::Seq(items) => !items.is_empty(),
            _ => true,
        };
        if let Some(value) = entry.attribute(name).filter(says_something) {
            row.push((if name == BEHAVIOURS { STORED_BEHAVIOURS } else { name }, value.clone()));
        }
    }
    match entry.attribute(SCOPE) {
        None => {}
        Some(scope @ V::Map(_)) => row.push((SCOPE, scope.clone())),
        Some(_) => return Err(back(ArgsUnported)), // Python fails on it, or makes a mapping of a list of pairs
    }
    row.extend([(ALIASES, V::Seq(aliases)), (STATUS, V::str(&entry.status))]);
    row.extend(next);
    rows.push((V::str(&entry.key), V::Map(row.into_iter().map(|(name, value)| (V::str(name), value)).collect())));
    Ok(())
}

/// Sets a field as Python's `dict` does: a new one comes last, and an old one keeps its place.
fn set(fields: &mut Vec<(V, V)>, name: &str, value: V) {
    match fields.iter_mut().find(|(held, _)| held.as_str() == Some(name)) {
        Some((_, held)) => *held = value,
        None => fields.push((V::str(name), value)),
    }
}

/// `_KEY_RE`. `_Adapter.normalize_key` leaves such a key as it is, and gives no other one.
pub fn is_key(key: &str) -> bool {
    key.split_once('.').is_some_and(|(space, name)| is_kind(space) && is_kind(name))
}

/// `_KIND_RE`.
fn is_kind(text: &str) -> bool {
    is_word(text, "_")
}

/// `_LABEL_RE`.
fn is_label(text: &str) -> bool {
    is_word(text, "_.-")
}

/// A letter, then letters, digits and `marks`, all of them ASCII and small.
fn is_word(text: &str, marks: &str) -> bool {
    text.starts_with(|first: char| first.is_ascii_lowercase())
        && text.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || marks.contains(c))
}

/// `_optional`. An empty text that Python keeps is one that it tells from none.
fn optional(row: &V, name: &str) -> Result<Option<String>, Refusal> {
    let text = match row.get(name) {
        None | Some(V::Null) => return Ok(None),
        Some(V::Str(text)) if text.is_empty() => return Ok(None),
        Some(value) => strip(&value.text()?).to_owned(),
    };
    require(!text.is_empty(), PageUnported)?;
    Ok(Some(text))
}

/// `_strings` of a field that says something: each text once, in its own order.
fn listed(given: Option<&V>) -> Result<Vec<String>, Refusal> {
    let Some(given) = given.filter(|given| given.truthy()) else { return Ok(Vec::new()) };
    let mut texts = Vec::new();
    for text in strings(given).map_err(|_| back(PageUnported))? {
        if !texts.contains(&text) {
            texts.push(text);
        }
    }
    Ok(texts)
}

/// `sorted`: by code points, as the bytes of the texts compare.
fn sorted(mut texts: Vec<String>) -> V {
    texts.sort_unstable();
    V::Seq(texts.into_iter().map(V::Str).collect())
}

fn attribute(name: &str, value: V) -> (String, V) {
    (name.to_owned(), value)
}

impl Relations {
    pub fn stated(state: &Value) -> Result<Relations, Refusal> {
        Relations::deserialize(state).map_err(|_| back(RegistrySkew))
    }

    /// `_Adapter.parse_document` and `_Adapter.entries`.
    pub fn read(&self, registry: &Registry, document: &Document) -> Result<Said, Refusal> {
        let Some((_, V::Map(rows))) = document.iter().find(|(name, _)| name.as_str() == Some(ROWS)) else {
            return Err(back(PageUnported));
        };
        let shipped = registry.shipped.iter().map(|row| shipped(&value(row)?)).collect::<Result<Vec<_>, _>>()?;
        // The names that are taken: each key, the explicit spelling of a shipped one, and each alias.
        let mut taken: HashSet<String> = shipped.iter().map(|entry| entry.key.clone()).collect();
        taken.extend(shipped.iter().map(|entry| format!("{}{}", self.shipped_prefix, entry.key)));
        let mut entries = shipped.clone();
        for (key, row) in rows {
            let key = key.as_str().filter(|key| is_key(key)).ok_or_else(|| back(PageUnported))?;
            require(taken.insert(key.to_owned()), PageUnported)?;
            entries.push(self.entry(&shipped, key, row)?);
        }
        let own = &entries[shipped.len()..];
        for entry in own {
            let is_free = |alias: &String| is_label(alias) && taken.insert(alias.clone());
            require(entry.aliases.iter().all(is_free), PageUnported)?;
        }
        for entry in own {
            // A label is a name by which the entry is found.
            require(entry.label.is_empty() || entry.aliases.contains(&entry.label), PageUnported)?;
            let inverse = entry.attribute(INVERSE).and_then(V::as_str);
            for other in [inverse, entry.replaced_by.as_deref()].into_iter().flatten() {
                require(other != entry.key && find(&entries, other).is_some(), PageUnported)?;
            }
            // Where the chain of replacements ends is judged as for every registry (`delta::validate_replacements`).
            let is_replaced = entry.replaced_by.is_some();
            let may_have_none = || entry.parent.as_deref().and_then(|parent| find(&shipped, parent)).is_some_and(is_generic);
            require(if entry.is_active() { !is_replaced } else { is_replaced || may_have_none() }, PageUnported)?;
            require(!is_in_a_ring(entry, own), PageUnported)?;
        }
        Ok(Said { sharing: vec![(registry.name.clone(), entries.clone())], entries })
    }

    /// The definition that `_parse_extension_data` makes of one row.
    fn entry(&self, shipped: &[Entry], key: &str, row: &V) -> Result<Entry, Refusal> {
        let V::Map(fields) = row else { return Err(back(PageUnported)) };
        require(fields.iter().all(|(name, _)| name.as_str().is_some_and(|name| FIELDS.contains(&name))), PageUnported)?;
        let parent = row.get(PARENT).and_then(V::as_str).and_then(|parent| find(shipped, parent));
        let parent = parent.ok_or_else(|| back(PageUnported))?;
        let of_parent = |name: &str| parent.attribute(name).and_then(V::as_str).ok_or_else(|| back(RegistrySkew));
        let text = |name: &str| V::text_if_truthy(row.get(name));

        let description = strip(&text(DESCRIPTION)?.unwrap_or_default()).to_owned();
        let family = text(FAMILY)?.map_or_else(|| of_parent(FAMILY).map(str::to_owned), Ok)?;
        let direction = text(DIRECTION)?.map_or_else(|| of_parent(DIRECTION).map(str::to_owned), Ok)?;
        let status = text(STATUS)?.unwrap_or_else(|| ACTIVE.to_owned());
        require(!description.is_empty() && family == of_parent(FAMILY)? && self.directions.contains(&direction), PageUnported)?;
        require(status == ACTIVE || status == DEPRECATED, PageUnported)?;
        let origins = match row.get(ORIGINS).filter(|origins| origins.truthy()) {
            None => self.plain_origins.clone(),
            given => listed(given)?,
        };
        require(!origins.is_empty() && origins.iter().all(|origin| self.origins.contains(origin)), PageUnported)?;
        let role = match row.get(ROLE) {
            None | Some(V::Null) => None,
            Some(V::Str(role)) if is_kind(role) => Some(V::str(role)),
            Some(_) => return Err(back(PageUnported)),
        };
        let label = match row.get(LABEL) {
            None | Some(V::Null) => String::new(),
            Some(V::Str(label)) => Some(normalized(label)).filter(|label| is_label(label)).ok_or_else(|| back(PageUnported))?,
            Some(_) => return Err(back(PageUnported)),
        };
        let behaviours = match row.get(STORED_BEHAVIOURS) {
            None => BTreeSet::new(),
            Some(V::Seq(items)) => {
                let known = |item: &V| item.as_str().filter(|name| self.behaviours.contains(*name)).map(str::to_owned);
                items.iter().map(known).collect::<Option<BTreeSet<String>>>().ok_or_else(|| back(PageUnported))?
            }
            Some(_) => return Err(back(PageUnported)),
        };

        // In the order of `ORDER`.
        let mut attributes = vec![
            attribute(FAMILY, V::Str(family)), attribute(DIRECTION, V::Str(direction)), attribute(ORIGINS, sorted(origins)),
        ];
        attributes.extend(optional(row, INVERSE)?.map(|inverse| attribute(INVERSE, V::Str(inverse))));
        attributes.extend(role.map(|role| attribute(ROLE, role)));
        for name in [SOURCES, TARGETS] {
            let kinds = listed(row.get(name))?;
            require(kinds.iter().all(|kind| is_kind(kind)), PageUnported)?;
            attributes.extend((!kinds.is_empty()).then(|| attribute(name, sorted(kinds))));
        }
        attributes.extend(self.endpoints(row.get(ENDPOINTS))?.map(|endpoints| attribute(ENDPOINTS, endpoints)));
        attributes.extend((!behaviours.is_empty()).then(|| attribute(BEHAVIOURS, sorted(behaviours.into_iter().collect()))));
        attributes.extend(scope(row.get(SCOPE))?.map(|scope| attribute(SCOPE, scope)));
        Ok(Entry {
            key: key.to_owned(),
            label,
            description,
            guidance: String::new(),
            aliases: listed(row.get(ALIASES))?.iter().map(|alias| normalized(alias)).collect(),
            status,
            replaced_by: optional(row, REPLACED_BY)?,
            parent: Some(parent.key.clone()),
            attributes,
            is_shipped: false,
        })
    }

    /// `relation_endpoints.parse`.
    fn endpoints(&self, given: Option<&V>) -> Result<Option<V>, Refusal> {
        let sides = match given {
            None | Some(V::Null) => return Ok(None),
            Some(V::Map(sides)) => sides,
            Some(_) => return Err(back(PageUnported)),
        };
        require(sides.iter().all(|(name, _)| name.as_str().is_some_and(|name| SIDES.contains(&name))), PageUnported)?;
        let is_token = |token: &str| match token.split_once(':') {
            Some((NOTE_ROLE, name)) => self.roles.contains(name),
            Some((ENTITY, name)) => !name.is_empty(),
            _ => false,
        };
        let side = |name: &str| {
            let Some(V::Seq(items)) = given.and_then(|given| given.get(name)) else { return Err(back(PageUnported)) };
            let mut tokens: Vec<V> = Vec::new();
            for item in items {
                let token = item.as_str().map(strip).filter(|token| is_token(token)).ok_or_else(|| back(PageUnported))?;
                if !tokens.iter().any(|held| held.as_str() == Some(token)) {
                    tokens.push(V::str(token));
                }
            }
            require(!tokens.is_empty(), PageUnported)?;
            Ok((V::str(name), V::Seq(tokens)))
        };
        Ok(Some(V::Map(SIDES.into_iter().map(side).collect::<Result<_, Refusal>>()?)))
    }

    /// Refuses what Python asks beside the reading of the proposal's text. `sent` are the entries that the proposal
    /// touches, as it sent them, and `after` is what is then in effect.
    pub fn admits(&self, before: &[Entry], sent: &[Entry], after: &[Entry]) -> Result<(), Refusal> {
        for sent in sent {
            let new = find(after, &sent.key).ok_or_else(|| back(ArgsUnported))?;
            // `endpoint_findings` asks the types of Entities.
            require(new.attribute(ENDPOINTS).is_none(), ArgsUnported)?;
            // `inherited_direction_findings`: Python tells of a direction that the proposal did not say.
            let is_told = find(before, &sent.key).is_none() && sent.attribute(DIRECTION).is_none();
            let is_plain = new.attribute(DIRECTION).and_then(V::as_str) == Some(&self.plain_direction);
            require(is_plain || !is_told, ArgsUnported)?;
        }
        // `_semantic_continuity_findings`.
        let keeps = |old: &Entry| {
            find(after, &old.key).is_some_and(|new| {
                let moves = |name: &str| name == ROLE;
                let meaning = |entry: &Entry| -> Vec<(String, V)> {
                    entry.attributes.iter().filter(|(name, _)| !moves(name)).cloned().collect()
                };
                old.parent == new.parent
                    && old.description == new.description
                    && meaning(old) == meaning(new)
                    && old.aliases.iter().all(|alias| new.aliases.contains(alias))
                    && (old.is_active() || !new.is_active() && old.replaced_by == new.replaced_by)
            })
        };
        require(before.iter().all(keeps), ArgsUnported)
    }

    /// What `contract._inherited` says of the behaviours: those of the parent, whatever the entry declares itself
    /// (`RelationRegistry.inherited_behaviours`).
    pub fn inherits(&self, parent: &Entry, taken: &mut Vec<(String, J)>) -> Result<(), Refusal> {
        taken.retain(|(name, _)| name != BEHAVIOURS);
        if let Some(V::Seq(held)) = parent.attribute(BEHAVIOURS) {
            let held: Vec<V> = held.iter().filter(|name| name.as_str() != Some(&self.not_inherited)).cloned().collect();
            if !held.is_empty() {
                taken.push((BEHAVIOURS.to_owned(), V::Seq(held).json()?));
            }
        }
        Ok(())
    }
}

/// Whether the entry says only that two pages are connected.
fn is_generic(entry: &Entry) -> bool {
    entry.attribute(GENERIC).is_some_and(V::truthy)
}

/// Whether the inverses lead from `entry` back to it past another one. Two that are each other's inverse are sound.
fn is_in_a_ring(entry: &Entry, own: &[Entry]) -> bool {
    let next = |entry: &Entry| entry.attribute(INVERSE).and_then(V::as_str).and_then(|inverse| find(own, inverse));
    let mut at = next(entry);
    for steps in 1..=own.len() {
        match at {
            None => return false,
            Some(other) if other.key == entry.key => return steps > 2,
            Some(other) => at = next(other),
        }
    }
    false // a ring that others stand in, which they say themselves
}

/// The scope of a row, in the order of an entry. None for one that names nothing.
fn scope(given: Option<&V>) -> Result<Option<V>, Refusal> {
    let Some(given) = given.filter(|given| given.truthy()) else { return Ok(None) };
    let V::Map(parts) = given else { return Err(back(PageUnported)) };
    require(parts.iter().all(|(name, _)| name.as_str().is_some_and(|name| SCOPES.contains(&name))), PageUnported)?;
    let mut held = Vec::new();
    for name in SCOPES {
        let names = listed(given.get(name))?;
        if !names.is_empty() {
            held.push((V::str(name), sorted(names)));
        }
    }
    Ok((!held.is_empty()).then_some(V::Map(held)))
}

/// A shipped entry of the state, whose attributes that are mappings the generic reading does not take.
fn shipped(row: &V) -> Result<Entry, Refusal> {
    let V::Map(fields) = row else { return Err(back(RegistrySkew)) };
    let mut fields = fields.clone();
    let mut mappings = Vec::new();
    if let Some((_, V::Map(attributes))) = fields.iter_mut().find(|(name, _)| name.as_str() == Some("attributes")) {
        attributes.retain(|(name, value)| match (name.as_str(), value) {
            (Some(name @ (ENDPOINTS | BINDINGS)), V::Map(parts)) => {
                // The frame of the call sorts the names of a mapping.
                let place = |name: &V| SIDES.iter().position(|side| name.as_str() == Some(side));
                let mut parts = parts.clone();
                parts.sort_by_key(|(name, _)| place(name));
                mappings.push(attribute(name, V::Map(parts)));
                false
            }
            _ => true,
        });
    }
    let mut entry = Entry::shipped(&V::Map(fields))?;
    entry.attributes.extend(mappings);
    let place = |name: &str| ORDER.iter().position(|held| *held == name).unwrap_or(ORDER.len());
    entry.attributes.sort_by_key(|(name, _)| place(name));
    Ok(entry)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_key_has_two_parts() {
        assert!(["shed.cuts", "a.b_2", "s_1.x"].iter().all(|key| is_key(key)));
        assert!(!["cuts", "shed.", ".cuts", "shed.cuts.wood", "Shed.cuts", "shed.2x", "shed.cut-s", "shed.cuts\n", ""].iter().any(|key| is_key(key)));
    }

    fn relation(key: &str, inverse: &str) -> Entry {
        let row = V::Map(vec![(V::str("key"), V::str(key))]);
        Entry { attributes: vec![attribute(INVERSE, V::str(inverse))], ..Entry::shipped(&row).expect("an entry") }
    }

    #[test]
    fn only_a_pair_may_be_each_others_inverse() {
        let pair = [relation("a.b", "a.c"), relation("a.c", "a.b"), relation("a.d", "a.b"), relation("a.e", "uses")];
        assert!(!pair.iter().any(|entry| is_in_a_ring(entry, &pair)));
        let ring = [relation("a.b", "a.c"), relation("a.c", "a.d"), relation("a.d", "a.b")];
        assert!(ring.iter().all(|entry| is_in_a_ring(entry, &ring)));
    }
}
