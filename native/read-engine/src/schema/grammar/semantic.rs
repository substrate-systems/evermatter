//! The grammar of the file of the semantic language (`semantic_language_registry`): the categories, the kinds and the
//! registries of labels, each in a section of its own.
//!
//! A shipped entry takes only what the vault adds to it: traits (a category) or labels (the others). Every other row is an
//! entry of the vault, which a save makes anew. The rest of the document is written as it was loaded, with sorted keys.
//! Python reads the whole file for each registry, and each place where it adds a finding is a refusal here.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde::Deserialize;
use serde_json::Value;

use super::{Document, Said};
use crate::derive::unicode::{casefold, class, is_digit, is_letter, is_mark, is_space, nfkc, strip, Class};
use crate::derive::units::{is_py_digit, registry_label};
use crate::derive::value::{load, Loaded, V};
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported, RegistrySkew};
use crate::save::Refusal;
use crate::schema::delta::{find, strings, Entry, ACTIVE, DEPRECATED};
use crate::schema::{digest, value};

const VERSION: &str = "schema_version";
/// The sections that a save writes also when they hold nothing.
const CATEGORIES: &str = "categories";
const KINDS: &str = "kinds";
// The fields of a row.
const DESCRIPTION: &str = "description";
const ALIASES: &str = "aliases";
const STATUS: &str = "status";
const REPLACED_BY: &str = "replaced_by";
const SCOPE: &str = "scope";
const TRAITS: &str = "traits";
const TEACH: &str = "teach";
const SKILL: &str = "skill";
const LABELS: &str = "labels";
const HEADINGS: &str = "heading_aliases";
const MEMBERS: &str = "members";
const DISPLAY: &str = "display";
/// `_DEFINITION_FIELDS`, and what a category and a kind read beside them.
const EACH: [&str; 5] = [DESCRIPTION, ALIASES, STATUS, REPLACED_BY, SCOPE];
const OF_CATEGORY: [&str; 3] = [TRAITS, TEACH, SKILL];
/// In the order in which `_KindAdapter.put` writes them. `scope` stands between the last two.
const OF_KIND: [&str; 3] = [HEADINGS, LABELS, TRAITS];
const OF_LABEL: [&str; 3] = [LABELS, DESCRIPTION, STATUS];
const OF_GROUP: [&str; 2] = [MEMBERS, DISPLAY];
/// The parts of a scope, and the lists of a group (`semantic_labels.MEMBER_LISTS`), in Python's order.
const PROJECTS: &str = "projects";
const PAGE_TYPES: &str = "page_types";
const FAMILIES: &str = "families";
const UNIT_KEYS: &str = "keys";
const LISTS: [&str; 3] = [FAMILIES, KINDS, UNIT_KEYS];
/// `_valid_label`.
const MAX_NAME: usize = 64;
/// `semantic_labels._JOINERS`.
const JOINERS: [char; 2] = ['\u{200c}', '\u{200d}'];

/// The state of the grammar (`save_state_schema._language`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Language {
    /// The name of the registry that the call changes.
    own: String,
    schema_version: i64,
    /// Each registry of the file, in Python's order of the registries.
    sections: Vec<Section>,
    traits: BTreeSet<String>,
    /// Those that no kind of a vault has.
    shipped_only_traits: BTreeSet<String>,
    max_teach: usize,
    max_skill: usize,
    /// The longest key of a label registry, and the longest label.
    max_spelling: usize,
    /// The other spellings of a heading of a shipped kind, and that kind.
    heading_aliases: BTreeMap<String, String>,
    /// The shipped kinds that no heading names.
    compact_kinds: BTreeSet<String>,
    /// The heading that belongs to the relations of a page.
    reserved_heading: String,
    /// The names that a group may list, and the one that stands for every kind.
    families: BTreeSet<String>,
    unit_keys: BTreeSet<String>,
    every_kind: String,
    display: BTreeSet<String>,
    /// Whether this registry deprecates an entry only for another one.
    pub needs_replacement: bool,
    /// How many units use each key. None where nothing has counted them, or where the call does not ask.
    pub counts: Option<BTreeMap<String, i64>>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Section {
    /// The registry, and the key of the document that holds its rows.
    name: String,
    section: String,
    holds: Holds,
    /// Whether a label stands where a row may also state a probability.
    beside_probabilities: bool,
    /// Whether an entry groups others (`LabelRegistry.has_members`).
    has_members: bool,
    shipped: Vec<Value>,
    /// `effective_digest` of what Python read in this section.
    digest: String,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Holds {
    Categories,
    Kinds,
    Labels,
}

/// Labels by their language, sorted.
type Labels = Vec<(String, String)>;

/// `CategoryDefinition` and `KindDefinition` of the vault. The fields that one of them lacks are empty.
#[derive(Clone, Debug, PartialEq)]
struct Definition {
    description: String,
    aliases: Vec<String>,
    headings: Vec<String>,
    projects: BTreeSet<String>,
    page_types: BTreeSet<String>,
    status: String,
    replaced_by: Option<String>,
    traits: BTreeSet<String>,
    teach: Option<String>,
    skill: Option<String>,
    labels: Labels,
}

impl Definition {
    fn is_active(&self) -> bool {
        self.status == ACTIVE
    }
}

/// `semantic_labels.LabelDefinition` as the vault wrote it.
#[derive(Clone, Debug, PartialEq)]
struct Label {
    labels: Labels,
    description: String,
    members: Vec<(String, Vec<String>)>,
    display: Vec<String>,
    status: String,
}

/// What the vault wrote, without the shipped entries, in the order of the file.
struct Written {
    /// The traits that it adds to a shipped category, and the labels that it gives a shipped kind.
    added_traits: Vec<(String, BTreeSet<String>)>,
    added_labels: Vec<(String, Labels)>,
    categories: Vec<(String, Definition)>,
    kinds: Vec<(String, Definition)>,
    /// The rows of each registry of labels, by its section.
    labels: BTreeMap<String, BTreeMap<String, Label>>,
}

/// The shipped entries of each section, in the order of the sections.
struct Shipped(Vec<Vec<Entry>>);

impl Language {
    pub fn stated(state: &Value) -> Result<Language, Refusal> {
        Language::deserialize(state).map_err(|_| back(RegistrySkew))
    }

    /// `_CategoryAdapter.document` of a text without a finding, so nothing that is there is replaced.
    pub fn document(&self, text: Option<&str>) -> Result<Document, Refusal> {
        let mut document = match text.map(load).transpose()? {
            None => vec![(V::str(VERSION), V::Int(self.schema_version))],
            Some(Loaded::Value { value: V::Map(document), unique: true }) => document,
            Some(_) => return Err(back(PageUnported)),
        };
        for section in [CATEGORIES, KINDS] {
            if part(&document, section).is_none() {
                document.push((V::str(section), V::Map(Vec::new())));
            }
        }
        Ok(document)
    }

    /// `_parse_registry_data`, and `entries` of each registry.
    pub fn read(&self, document: &Document) -> Result<Said, Refusal> {
        let shipped = self.shipped()?;
        let written = self.written(document, &shipped)?;
        let entries = |(section, shipped): (&Section, &Vec<Entry>)| match section.holds {
            Holds::Categories => category_entries(shipped, &written),
            Holds::Kinds => kind_entries(shipped, &written),
            Holds::Labels => label_entries(shipped, written.labels.get(&section.section)),
        };
        let each = self.sections.iter().zip(&shipped.0);
        let sharing: Vec<_> = each.map(|each| (each.0.name.clone(), entries(each))).collect();
        let own = sharing.iter().find(|(name, _)| *name == self.own).ok_or_else(|| back(RegistrySkew))?;
        Ok(Said { entries: own.1.clone(), sharing })
    }

    /// `normalize_key` of the registry that the call names.
    pub fn is_key(&self, key: &str) -> bool {
        match self.own().map(|(_, section)| section.holds) {
            Ok(Holds::Categories | Holds::Kinds) => is_name(key),
            Ok(Holds::Labels) => self.is_label_key(key),
            Err(_) => false,
        }
    }

    /// Whether Python read the same in every section, also in those that the call does not change.
    pub fn agrees(&self, sharing: &[(String, Vec<Entry>)]) -> Result<(), Refusal> {
        for (section, (name, entries)) in self.sections.iter().zip(sharing) {
            require(digest(name, entries)? == section.digest, PageUnported)?;
        }
        Ok(())
    }

    fn own(&self) -> Result<(usize, &Section), Refusal> {
        let own = self.sections.iter().enumerate().find(|(_, section)| section.name == self.own);
        own.ok_or_else(|| back(RegistrySkew))
    }

    fn shipped(&self) -> Result<Shipped, Refusal> {
        let section = |section: &Section| {
            let entry = |row: &Value| Ok(in_order(Entry::shipped_in_order(&value(row)?)?, section.holds));
            section.shipped.iter().map(entry).collect::<Result<Vec<Entry>, Refusal>>()
        };
        Ok(Shipped(self.sections.iter().map(section).collect::<Result<_, _>>()?))
    }

    /// The shipped entries of the one section that holds categories or kinds.
    fn of<'a>(&self, shipped: &'a Shipped, holds: Holds) -> Result<&'a [Entry], Refusal> {
        let place = self.sections.iter().position(|section| section.holds == holds).ok_or_else(|| back(RegistrySkew))?;
        Ok(&shipped.0[place])
    }

    /// `semantic_labels.KEY_RE`. Python also takes a line end after the key.
    fn is_label_key(&self, key: &str) -> bool {
        key.len() <= self.max_spelling
            && key.starts_with(|first: char| first.is_ascii_lowercase())
            && key.bytes().all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'_'))
    }

    fn written(&self, document: &Document, shipped: &Shipped) -> Result<Written, Refusal> {
        let is_section = |name: &str| self.sections.iter().any(|section| section.section == name);
        let is_known = |name: &V| name.as_str().is_some_and(|name| name == VERSION || is_section(name));
        require(document.iter().all(|(name, _)| is_known(name)), PageUnported)?;
        require(part(document, VERSION) == Some(&V::Int(self.schema_version)), PageUnported)?;

        let mut labels = BTreeMap::new();
        for (section, shipped) in self.sections.iter().zip(&shipped.0) {
            if section.holds == Holds::Labels {
                labels.insert(section.section.clone(), self.label_rows(section, shipped, rows(document, &section.section)?)?);
            }
        }
        let (mut added_traits, mut categories) = (Vec::new(), Vec::new());
        let of_product = self.of(shipped, Holds::Categories)?;
        for (key, row) in rows(document, CATEGORIES)? {
            let (key, fields) = (text(key)?, below(row)?);
            if find(of_product, key).is_some() {
                // Any other field of such a row shadows the product's, which Python says.
                let [(name, traits)] = fields else { return Err(back(PageUnported)) };
                require(name.as_str() == Some(TRAITS), PageUnported)?;
                added_traits.push((key.to_owned(), self.known_traits(Some(traits))?));
            } else {
                categories.push((key.to_owned(), self.definition(key, row, Holds::Categories)?));
            }
        }
        let (mut added_labels, mut kinds) = (Vec::new(), Vec::new());
        let of_product = self.of(shipped, Holds::Kinds)?;
        for (key, row) in rows(document, KINDS)? {
            let (key, fields) = (text(key)?, below(row)?);
            if find(of_product, key).is_some() {
                let [(name, labels)] = fields else { return Err(back(PageUnported)) };
                require(name.as_str() == Some(LABELS), PageUnported)?;
                added_labels.push((key.to_owned(), self.labels(Some(labels))?));
            } else {
                kinds.push((key.to_owned(), self.definition(key, row, Holds::Kinds)?));
            }
        }
        let written = Written { added_traits, added_labels, categories, kinds, labels };
        self.check_categories(&written, self.of(shipped, Holds::Categories)?)?;
        self.check_kinds(&written, self.of(shipped, Holds::Kinds)?)?;
        self.check_members(&written, shipped)?;
        Ok(written)
    }

    /// One entry of `_parse_definitions`.
    fn definition(&self, key: &str, row: &V, holds: Holds) -> Result<Definition, Refusal> {
        let own: &[&str] = if holds == Holds::Kinds { &OF_KIND } else { &OF_CATEGORY };
        let is_field = |name: &V| name.as_str().is_some_and(|name| EACH.contains(&name) || own.contains(&name));
        require(is_name(key) && below(row)?.iter().all(|(name, _)| is_field(name)), PageUnported)?;
        let list = |of: &V, name: &str| match of.get(name) {
            None => Ok(Vec::new()),
            Some(given) => distinct(given),
        };
        let normalized = |name: &str| Ok::<_, Refusal>(list(row, name)?.iter().map(|alias| registry_label(alias)).collect());
        let nothing = V::Map(Vec::new());
        let scope = row.get(SCOPE).unwrap_or(&nothing);
        let is_part = |name: &V| matches!(name.as_str(), Some(PROJECTS | PAGE_TYPES));
        require(below(scope)?.iter().all(|(name, _)| is_part(name)), PageUnported)?;
        let traits = self.known_traits(row.get(TRAITS))?;
        require(holds == Holds::Categories || traits.is_disjoint(&self.shipped_only_traits), PageUnported)?;
        Ok(Definition {
            description: described(row)?,
            aliases: normalized(ALIASES)?,
            headings: normalized(HEADINGS)?,
            projects: list(scope, PROJECTS)?.into_iter().collect(),
            page_types: list(scope, PAGE_TYPES)?.into_iter().collect(),
            status: status(row)?,
            replaced_by: match row.get(REPLACED_BY) {
                None | Some(V::Null) => None,
                Some(V::Str(next)) if next.is_empty() => None,
                Some(next) => {
                    let next = strip(text(next)?);
                    require(!next.is_empty(), PageUnported)?; // Python keeps an empty text here
                    Some(next.to_owned())
                }
            },
            traits,
            teach: line(row.get(TEACH), self.max_teach)?,
            skill: line(row.get(SKILL), self.max_skill)?,
            labels: self.labels(row.get(LABELS))?,
        })
    }

    /// `_traits`.
    fn known_traits(&self, given: Option<&V>) -> Result<BTreeSet<String>, Refusal> {
        let traits: BTreeSet<String> = given.map(distinct).transpose()?.unwrap_or_default().into_iter().collect();
        require(traits.is_subset(&self.traits), PageUnported)?;
        Ok(traits)
    }

    /// `semantic_labels.read_labels`.
    fn labels(&self, given: Option<&V>) -> Result<Labels, Refusal> {
        let mut labels = BTreeMap::new();
        for (language, label) in given.map(below).transpose()?.unwrap_or_default() {
            let (language, label) = (casefold(text(language)?), text(label)?);
            let length = strip(label).chars().count();
            require(is_language(&language) && !label.contains('\n') && (1..=self.max_spelling).contains(&length), PageUnported)?;
            require(labels.insert(language, strip(label).to_owned()).is_none(), PageUnported)?;
        }
        Ok(labels.into_iter().collect())
    }

    /// `_parse_label_entries`.
    fn label_rows(&self, section: &Section, shipped: &[Entry], rows: &[(V, V)]) -> Result<BTreeMap<String, Label>, Refusal> {
        let is_field = |name: &V| {
            name.as_str().is_some_and(|name| OF_LABEL.contains(&name) || section.has_members && OF_GROUP.contains(&name))
        };
        let mut found = BTreeMap::new();
        for (key, row) in rows {
            let key = text(key)?;
            require(below(row)?.iter().all(|(name, _)| is_field(name)), PageUnported)?;
            let (members, display) = (self.members(row.get(MEMBERS))?, self.behaviours(row.get(DISPLAY))?);
            let mut label =
                Label { labels: self.labels(row.get(LABELS))?, description: String::new(), members, display, status: status(row)? };
            if find(shipped, key).is_some() {
                // Python ignores a row that says more of a shipped entry, and tells so.
                let is_bare = match row.get(DESCRIPTION) {
                    None | Some(V::Null) => true,
                    Some(V::Str(text)) => strip(text).is_empty(),
                    Some(_) => false,
                };
                let is_empty = label.members.is_empty() && label.display.is_empty() && label.status == ACTIVE;
                require(is_bare && is_empty, PageUnported)?;
            } else {
                require(self.is_label_key(key) && section.has_members != label.members.is_empty(), PageUnported)?;
                label.description = described(row)?;
            }
            found.insert(key.to_owned(), label);
        }
        self.check_spellings(section, shipped, &found)?;
        Ok(found)
    }

    /// `semantic_labels.read_members`. Which names exist is `check_members`.
    fn members(&self, given: Option<&V>) -> Result<Vec<(String, Vec<String>)>, Refusal> {
        let Some(given) = given else { return Ok(Vec::new()) };
        require(below(given)?.iter().all(|(name, _)| name.as_str().is_some_and(|name| LISTS.contains(&name))), PageUnported)?;
        let mut lists = Vec::new();
        for name in LISTS {
            let Some(values) = given.get(name) else { continue };
            let V::Seq(values) = values else { return Err(back(PageUnported)) };
            let mut list: Vec<String> = Vec::new();
            for value in values {
                let value = text(value)?;
                require(self.is_name_of_list(value) || name == KINDS && value == self.every_kind, PageUnported)?;
                if !list.iter().any(|held| held == value) {
                    list.push(value.to_owned());
                }
            }
            require(!list.is_empty(), PageUnported)?;
            lists.push((name.to_owned(), list));
        }
        Ok(lists)
    }

    /// `KEY_RE` alone, without the bound of a key.
    fn is_name_of_list(&self, name: &str) -> bool {
        name.starts_with(|first: char| first.is_ascii_lowercase())
            && name.bytes().all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9' | b'_'))
    }

    /// `semantic_labels.read_display`.
    fn behaviours(&self, given: Option<&V>) -> Result<Vec<String>, Refusal> {
        let Some(given) = given else { return Ok(Vec::new()) };
        let V::Seq(values) = given else { return Err(back(PageUnported)) };
        let mut display: Vec<String> = Vec::new();
        for value in values {
            let value = text(value)?;
            require(self.display.contains(value), PageUnported)?;
            if !display.iter().any(|held| held == value) {
                display.push(value.to_owned());
            }
        }
        Ok(display)
    }

    /// `_check_label_spellings`.
    fn check_spellings(&self, section: &Section, shipped: &[Entry], rows: &BTreeMap<String, Label>) -> Result<(), Refusal> {
        let fold = |spelling: &str| casefold(&nfkc(strip(spelling)));
        let mut owners: HashMap<String, &str> = HashMap::new();
        for entry in shipped {
            let written = rows.get(&entry.key).map(|row| row.labels.as_slice()).unwrap_or_default();
            owners.insert(fold(&entry.key), &entry.key);
            owners.extend(kept_labels(entry, written).map(|label| (fold(label), entry.key.as_str())));
        }
        for (key, row) in rows {
            let own = find(shipped, key).is_none().then_some(key);
            for spelling in own.into_iter().chain(row.labels.iter().map(|(_, label)| label)) {
                require(!section.beside_probabilities || !is_like_a_number(spelling), PageUnported)?;
                require(*owners.entry(fold(spelling)).or_insert(key) == key, PageUnported)?;
            }
        }
        Ok(())
    }

    /// `_build_aliases`, `_validate_replacements` and `_core_category_shadow_findings` of the categories.
    fn check_categories(&self, written: &Written, shipped: &[Entry]) -> Result<(), Refusal> {
        let of_product: HashSet<&str> =
            shipped.iter().flat_map(|entry| [&entry.key].into_iter().chain(&entry.aliases)).map(String::as_str).collect();
        require(written.categories.iter().all(|(key, _)| !of_product.contains(key.as_str())), PageUnported)?;
        check_aliases(&written.categories, &of_product)?;
        check_replacements(&written.categories, shipped)
    }

    /// The same of the kinds, `_build_heading_aliases` and `_check_kind_labels`.
    fn check_kinds(&self, written: &Written, shipped: &[Entry]) -> Result<(), Refusal> {
        let of_product: HashSet<&str> =
            shipped.iter().map(|entry| &entry.key).chain(self.heading_aliases.keys()).map(String::as_str).collect();
        require(written.kinds.iter().all(|(key, _)| !of_product.contains(key.as_str())), PageUnported)?;
        let mut aliases = check_aliases(&written.kinds, &of_product)?;
        for (key, kind) in &written.kinds {
            for heading in &kind.headings {
                let is_taken = of_product.contains(heading.as_str()) || has_key(&written.kinds, heading);
                require(is_name(heading) && !is_taken, PageUnported)?;
                require(*aliases.entry(heading).or_insert(key) == key, PageUnported)?;
            }
        }
        check_replacements(&written.kinds, &[])?;

        let mut owners: HashMap<String, &str> = HashMap::new();
        for entry in shipped {
            let added = labels_of(&written.added_labels, &entry.key);
            owners.insert(registry_label(&entry.key), &entry.key);
            owners.extend(kept_labels(entry, added).map(|label| (registry_label(label), entry.key.as_str())));
        }
        owners.extend(self.heading_aliases.iter().map(|(alias, kind)| (alias.clone(), kind.as_str())));
        for (key, kind) in &written.kinds {
            for spelling in [key].into_iter().chain(&kind.aliases).chain(&kind.headings) {
                owners.entry(spelling.clone()).or_insert(key);
            }
        }
        for (key, label) in kind_labels(written) {
            let form = registry_label(label);
            require(is_heading(&form) && *owners.entry(form).or_insert(key) == key, PageUnported)?;
        }
        Ok(())
    }

    /// `_check_dimension_members`.
    fn check_members(&self, written: &Written, shipped: &Shipped) -> Result<(), Refusal> {
        let of_product = self.of(shipped, Holds::Kinds)?;
        let is_kind = |name: &str| *name == self.every_kind || find(of_product, name).is_some() || has_key(&written.kinds, name);
        let exists = |list: &str, name: &String| match list {
            FAMILIES => self.families.contains(name),
            UNIT_KEYS => self.unit_keys.contains(name),
            _ => is_kind(name),
        };
        let mut lists = written.labels.values().flat_map(BTreeMap::values).flat_map(|label| &label.members);
        require(lists.all(|(list, names)| names.iter().all(|name| exists(list, name))), PageUnported)
    }

    /// `put` of the three adapters.
    pub fn put(&self, document: &mut Document, entry: &Entry) -> Result<(), Refusal> {
        let (place, section) = self.own()?;
        let shipped = self.shipped()?;
        let row = match (find(&shipped.0[place], &entry.key), section.holds) {
            (Some(shipped), Holds::Categories) => added_traits(entry, shipped)?,
            (Some(shipped), Holds::Kinds | Holds::Labels) => added_labels(entry, shipped)?,
            (None, Holds::Categories) => Some(category_row(entry)?),
            (None, Holds::Kinds) => Some(kind_row(entry)),
            (None, Holds::Labels) => Some(label_row(entry)?),
        };
        let at = match document.iter().position(|(name, _)| name.as_str() == Some(&section.section)) {
            Some(at) => at,
            None => {
                document.push((V::str(&section.section), V::Map(Vec::new())));
                document.len() - 1
            }
        };
        let V::Map(rows) = &mut document[at].1 else { return Err(back(PageUnported)) };
        match (rows.iter().position(|(key, _)| key.as_str() == Some(&entry.key)), row) {
            (Some(held), Some(row)) => rows[held].1 = V::Map(row),
            (None, Some(row)) => rows.push((V::str(&entry.key), V::Map(row))),
            (Some(held), None) => drop(rows.remove(held)),
            (None, None) => {}
        }
        // `_tidy`: a section of labels that holds nothing goes.
        if section.holds == Holds::Labels && rows.is_empty() {
            document.remove(at);
        }
        Ok(())
    }

    /// `_KindAdapter.continuity`: a kind keeps every spelling that it had, and takes none that belongs to the relations.
    pub fn keeps_spellings(&self, before: &[Entry], after: &[Entry], document: &Document) -> Result<(), Refusal> {
        if self.own()?.1.holds != Holds::Kinds {
            return Ok(());
        }
        require(!self.takes_reserved(&self.written(document, &self.shipped()?)?), ArgsUnported)?;
        let held = |entry: &Entry, name: &str| match entry.attribute(name) {
            Some(V::Seq(items)) => items.iter().map(|item| (V::Null, item.clone())).collect(),
            Some(V::Map(entries)) => entries.clone(),
            _ => Vec::new(),
        };
        let keeps = |was: &Entry| {
            let Some(now) = find(after, &was.key) else { return false };
            was.aliases.iter().all(|alias| now.aliases.contains(alias))
                && [HEADINGS, LABELS].iter().all(|name| {
                    let now = held(now, name);
                    held(was, name).iter().all(|spelling| now.contains(spelling))
                })
        };
        require(before.iter().all(keeps), ArgsUnported)
    }

    /// `overlay_heading_change`: only what a heading means may differ without a change of a derived row. A heading that the
    /// text gives to another kind is one that Python shows to the owner first (`kind_takeover`).
    pub fn changes_rows(&self, before: &Document, text: &str) -> Result<bool, Refusal> {
        let shipped = self.shipped()?;
        let before = self.written(before, &shipped)?;
        let after = self.written(&self.document(Some(text))?, &shipped)?;
        require(!self.takes_reserved(&after), ArgsUnported)?;
        let kinds = self.of(&shipped, Holds::Kinds)?;
        require(!self.takes_over(kinds, &before, &after), ArgsUnported)?;
        Ok(beside_headings(&before) != beside_headings(&after))
    }

    /// `_reserved_heading_findings`.
    fn takes_reserved(&self, written: &Written) -> bool {
        let labels = kind_labels(written).map(|(_, label)| label);
        let spellings = written.kinds.iter().flat_map(|(key, kind)| [key].into_iter().chain(&kind.aliases).chain(&kind.headings));
        spellings.chain(labels).any(|spelling| registry_label(spelling) == self.reserved_heading)
    }

    /// `kind_takeover.added_spellings`: whether a heading captures more than before.
    fn takes_over(&self, shipped: &[Entry], before: &Written, after: &Written) -> bool {
        let (before, now) = (Headings::new(self, shipped, before), Headings::new(self, shipped, after));
        let own = after.kinds.iter().flat_map(|(key, kind)| [key].into_iter().chain(&kind.aliases).chain(&kind.headings));
        let mut spellings = own.chain(kind_labels(after).map(|(_, label)| label));
        let is_wider = |was: &BTreeSet<String>, now: &BTreeSet<String>| !was.is_empty() && (now.is_empty() || !now.is_subset(was));
        spellings.any(|spelling| {
            let form = registry_label(spelling);
            match (before.captured(&form), now.captured(&form)) {
                (_, None) => false,
                (None, Some(_)) => true,
                (Some(was), Some(now)) => {
                    was.key != now.key
                        || !now.traits.is_subset(&was.traits)
                        || is_wider(&was.projects, &now.projects)
                        || is_wider(&was.page_types, &now.page_types)
                }
            }
        })
    }
}

/// How a registry resolves a heading (`SemanticLanguageRegistry.resolve_heading`).
struct Headings<'a> {
    language: &'a Language,
    shipped: &'a [Entry],
    written: &'a Written,
    /// The kind of each label and of each other spelling of a heading.
    labels: HashMap<String, &'a str>,
    aliases: HashMap<&'a str, &'a str>,
}

struct Captured {
    key: String,
    traits: BTreeSet<String>,
    projects: BTreeSet<String>,
    page_types: BTreeSet<String>,
}

impl<'a> Headings<'a> {
    fn new(language: &'a Language, shipped: &'a [Entry], written: &'a Written) -> Headings<'a> {
        let mut labels = HashMap::new();
        for entry in shipped {
            let added = labels_of(&written.added_labels, &entry.key);
            for label in kept_labels(entry, added).chain(added.iter().map(|(_, label)| label.as_str())) {
                labels.entry(registry_label(label)).or_insert(entry.key.as_str());
            }
        }
        let mut aliases = HashMap::new();
        for (key, kind) in &written.kinds {
            for (_, label) in &kind.labels {
                labels.entry(registry_label(label)).or_insert(key);
            }
            aliases.extend([key].into_iter().chain(&kind.headings).map(|heading| (heading.as_str(), key.as_str())));
        }
        Headings { language, shipped, written, labels, aliases }
    }

    /// `captured_by`: the kind whose units a section under this heading holds.
    fn captured(&self, form: &str) -> Option<Captured> {
        let of_product = |key: &str| {
            let entry = find(self.shipped, key).filter(|_| !self.language.compact_kinds.contains(key))?;
            let traits = match entry.attribute(TRAITS) {
                Some(V::Seq(traits)) => traits.iter().filter_map(V::as_str).map(str::to_owned).collect(),
                _ => BTreeSet::new(),
            };
            Some(Captured { key: key.to_owned(), traits, projects: BTreeSet::new(), page_types: BTreeSet::new() })
        };
        let labelled = self.labels.get(form).copied();
        let canonical = self.language.heading_aliases.get(form).map_or(form, String::as_str);
        if let Some(captured) = of_product(canonical).or_else(|| of_product(labelled?)) {
            return Some(captured);
        }
        let key = self.aliases.get(form).copied().or(labelled).unwrap_or(form);
        let (_, kind) = self.written.kinds.iter().find(|(held, _)| held == key)?;
        // A kind that left without another in its place captures nothing.
        (kind.is_active() || kind.replaced_by.is_some()).then(|| Captured {
            key: key.to_owned(),
            traits: kind.traits.clone(),
            projects: kind.projects.clone(),
            page_types: kind.page_types.clone(),
        })
    }
}

type Beside<'a> =
    (BTreeMap<&'a str, &'a BTreeSet<String>>, BTreeMap<&'a str, &'a Definition>, Vec<(&'a String, &'a BTreeMap<String, Label>)>);

/// `_beside_headings` of what the vault wrote. A section without a row says what a missing one says.
fn beside_headings(written: &Written) -> Beside<'_> {
    (
        written.added_traits.iter().map(|(key, traits)| (key.as_str(), traits)).collect(),
        written.categories.iter().map(|(key, category)| (key.as_str(), category)).collect(),
        written.labels.iter().filter(|(_, rows)| !rows.is_empty()).collect(),
    )
}

/// `_CategoryAdapter.entries`.
fn category_entries(shipped: &[Entry], written: &Written) -> Vec<Entry> {
    let of_product = shipped.iter().map(|entry| {
        let Some((_, added)) = written.added_traits.iter().find(|(key, _)| *key == entry.key) else { return entry.clone() };
        let traits = texts(entry.attribute(TRAITS)).chain(added.iter().map(String::as_str)).collect::<BTreeSet<_>>();
        with(entry, Holds::Categories, TRAITS, (!traits.is_empty()).then(|| list(traits)))
    });
    let of_vault = written.categories.iter().map(|(key, category)| {
        let line = |line: &Option<String>| line.as_ref().map(V::str);
        entry(key, category, Holds::Categories, vec![(TEACH, line(&category.teach)), (SKILL, line(&category.skill))])
    });
    of_product.chain(of_vault).collect()
}

/// `_KindAdapter.entries`.
fn kind_entries(shipped: &[Entry], written: &Written) -> Vec<Entry> {
    let of_product = shipped.iter().map(|entry| relabelled(entry, Holds::Kinds, labels_of(&written.added_labels, &entry.key)));
    let of_vault = written.kinds.iter().map(|(key, kind)| {
        let headings: Vec<&str> = sorted(kind.headings.iter().map(String::as_str));
        let headings = (!headings.is_empty()).then(|| list(headings));
        entry(key, kind, Holds::Kinds, vec![(LABELS, labelled(&kind.labels)), (HEADINGS, headings)])
    });
    of_product.chain(of_vault).collect()
}

/// `_LabelRegistryAdapter.entries`, by their key.
fn label_entries(shipped: &[Entry], rows: Option<&BTreeMap<String, Label>>) -> Vec<Entry> {
    let nothing = BTreeMap::new();
    let rows = rows.unwrap_or(&nothing);
    let added = |key: &String| rows.get(key).map(|row| row.labels.as_slice()).unwrap_or_default();
    let of_product = shipped.iter().map(|entry| relabelled(entry, Holds::Labels, added(&entry.key)));
    let of_vault = rows.iter().filter(|(key, _)| find(shipped, key).is_none()).map(|(key, row)| {
        let members = row.members.iter().map(|(name, names)| (V::str(name), list(names.iter().map(String::as_str))));
        let attributes = [
            (LABELS, labelled(&row.labels)),
            (MEMBERS, (!row.members.is_empty()).then(|| V::Map(members.collect()))),
            (DISPLAY, (!row.display.is_empty()).then(|| list(row.display.iter().map(String::as_str)))),
        ];
        Entry {
            key: key.clone(),
            label: String::new(),
            description: row.description.clone(),
            guidance: String::new(),
            aliases: Vec::new(),
            status: row.status.clone(),
            replaced_by: None,
            parent: None,
            attributes: attributes.into_iter().filter_map(|(name, value)| Some((name.to_owned(), value?))).collect(),
            is_shipped: false,
        }
    });
    let mut entries: Vec<Entry> = of_product.chain(of_vault).collect();
    entries.sort_by(|one, two| one.key.cmp(&two.key));
    entries
}

/// The entry of a category or a kind of the vault. `own` holds the attributes that only one of the two has.
fn entry(key: &str, definition: &Definition, holds: Holds, own: Vec<(&str, Option<V>)>) -> Entry {
    let parts = [(PROJECTS, &definition.projects), (PAGE_TYPES, &definition.page_types)];
    let parts = parts.into_iter().filter(|(_, names)| !names.is_empty());
    let scope: Vec<(V, V)> = parts.map(|(name, names)| (V::str(name), list(names.iter().map(String::as_str)))).collect();
    let traits = (!definition.traits.is_empty()).then(|| list(definition.traits.iter().map(String::as_str)));
    let shared = [(SCOPE, (!scope.is_empty()).then_some(V::Map(scope))), (TRAITS, traits)];
    let attributes = shared.into_iter().chain(own).filter_map(|(name, value)| Some((name.to_owned(), value?)));
    let entry = Entry {
        key: key.to_owned(),
        label: String::new(),
        description: definition.description.clone(),
        guidance: String::new(),
        aliases: definition.aliases.clone(),
        status: definition.status.clone(),
        replaced_by: definition.replaced_by.clone(),
        parent: None,
        attributes: attributes.collect(),
        is_shipped: false,
    };
    in_order(entry, holds)
}

/// The entry with its attributes, and the keys below them, in the order in which `entries` gives them. The frame of the call
/// sorts the keys.
fn in_order(mut entry: Entry, holds: Holds) -> Entry {
    let order: &[&str] = match holds {
        Holds::Categories => &[SCOPE, TRAITS, TEACH, SKILL],
        Holds::Kinds => &[TRAITS, LABELS, HEADINGS, SCOPE],
        Holds::Labels => &[LABELS, MEMBERS, DISPLAY],
    };
    let place = |order: &[&str], name: &str| order.iter().position(|held| *held == name).unwrap_or(order.len());
    entry.attributes.sort_by_key(|(name, _)| place(order, name));
    for (name, value) in &mut entry.attributes {
        if let (MEMBERS, V::Map(lists)) = (name.as_str(), value) {
            lists.sort_by_key(|(name, _)| place(&LISTS, name.as_str().unwrap_or_default()));
        }
    }
    entry
}

/// The entry with another value of one attribute, or without it.
fn with(entry: &Entry, holds: Holds, name: &str, value: Option<V>) -> Entry {
    let mut entry = entry.clone();
    entry.attributes.retain(|(held, _)| held != name);
    entry.attributes.extend(value.map(|value| (name.to_owned(), value)));
    in_order(entry, holds)
}

/// A shipped entry with the labels that the vault gives it, each in the place of the one in its language.
fn relabelled(entry: &Entry, holds: Holds, added: &[(String, String)]) -> Entry {
    if added.is_empty() {
        return entry.clone();
    }
    let of_product = shipped_labels(entry).filter(|(language, _)| added.iter().all(|(held, _)| held != language));
    let labels = of_product.map(|(language, label)| (language.to_owned(), label.to_owned())).chain(added.iter().cloned());
    with(entry, holds, LABELS, labelled(&sorted(labels)))
}

fn shipped_labels(entry: &Entry) -> impl Iterator<Item = (&str, &str)> {
    let labels = match entry.attribute(LABELS) {
        Some(V::Map(labels)) => labels.as_slice(),
        _ => &[],
    };
    labels.iter().filter_map(|(language, label)| Some((language.as_str()?, label.as_str()?)))
}

/// The shipped labels in whose languages the vault wrote none.
fn kept_labels<'a>(entry: &'a Entry, written: &'a [(String, String)]) -> impl Iterator<Item = &'a str> {
    let is_kept = |(language, _): &(&str, &str)| written.iter().all(|(held, _)| held != language);
    shipped_labels(entry).filter(is_kept).map(|(_, label)| label)
}

/// The labels that the vault wrote for this shipped kind.
fn labels_of<'a>(added: &'a [(String, Labels)], key: &str) -> &'a [(String, String)] {
    added.iter().find(|(held, _)| held == key).map(|(_, labels)| labels.as_slice()).unwrap_or_default()
}

/// Every label of a kind that the vault wrote, with the kind.
fn kind_labels(written: &Written) -> impl Iterator<Item = (&String, &String)> {
    let of_vault = written.kinds.iter().map(|(key, kind)| (key, &kind.labels));
    let of_product = written.added_labels.iter().map(|(key, labels)| (key, labels));
    of_product.chain(of_vault).flat_map(|(key, labels)| labels.iter().map(move |(_, label)| (key, label)))
}

type Row = Vec<(V, V)>;

fn row_of(fields: impl IntoIterator<Item = (&'static str, V)>) -> Row {
    fields.into_iter().map(|(name, value)| (V::str(name), value)).collect()
}

/// `_put_core_traits`: the traits that the save adds to a shipped category, or None for a row that goes.
fn added_traits(entry: &Entry, shipped: &Entry) -> Result<Option<Row>, Refusal> {
    let given = match entry.attribute(TRAITS) {
        Some(V::Seq(traits)) => traits.iter().map(text).collect::<Result<BTreeSet<_>, _>>()?,
        value if value.is_none_or(|value| !value.truthy()) => BTreeSet::new(),
        _ => return Err(back(ArgsUnported)),
    };
    let own: BTreeSet<&str> = texts(shipped.attribute(TRAITS)).collect();
    let is_null = |name: &str| matches!(entry.attribute(name), None | Some(V::Null));
    let keeps_texts = has_texts_of(entry, shipped) && own.is_subset(&given);
    let keeps_teach = is_null(TEACH) || entry.attribute(TEACH) == shipped.attribute(TEACH);
    let has_scope = entry.attribute(SCOPE).is_some_and(V::truthy);
    require(keeps_texts && keeps_teach && !has_scope && is_null(SKILL), ArgsUnported)?;
    let added: Vec<&str> = given.difference(&own).copied().collect();
    Ok((!added.is_empty()).then(|| row_of([(TRAITS, list(added))])))
}

/// `_fixed_for_pack` and `_written_labels`: the labels that differ from the shipped ones, or None for a row that goes.
fn added_labels(entry: &Entry, shipped: &Entry) -> Result<Option<Row>, Refusal> {
    let names = entry.attributes.iter().chain(&shipped.attributes).map(|(name, _)| name).filter(|name| *name != LABELS);
    let held = |entry: &Entry, name: &str| entry.attribute(name).map_or(V::Null, unordered);
    let mut names = names.map(|name| held(entry, name) == held(shipped, name));
    require(has_texts_of(entry, shipped) && names.all(|is_same| is_same), ArgsUnported)?;
    let labels = match entry.attribute(LABELS) {
        Some(V::Map(labels)) => labels,
        value if value.is_none_or(|value| !value.truthy()) => return Ok(None),
        _ => return Err(back(ArgsUnported)),
    };
    let is_shipped = |(language, label): &(V, V)| shipped_labels(shipped).any(|(held, text)| {
        language.as_str() == Some(held) && label.as_str() == Some(text)
    });
    let added: Vec<(V, V)> = labels.iter().filter(|label| !is_shipped(label)).cloned().collect();
    Ok((!added.is_empty()).then(|| row_of([(LABELS, V::Map(added))])))
}

/// Whether the two differ in their attributes alone.
fn has_texts_of(entry: &Entry, shipped: &Entry) -> bool {
    let aliases = |entry: &Entry| entry.aliases.iter().cloned().collect::<BTreeSet<String>>();
    entry.description == shipped.description
        && entry.status == shipped.status
        && entry.replaced_by == shipped.replaced_by
        && aliases(entry) == aliases(shipped)
}

/// The first fields of a category or a kind of the vault.
fn first_fields(entry: &Entry) -> Row {
    let mut row = row_of([(DESCRIPTION, V::str(&entry.description))]);
    if !entry.aliases.is_empty() {
        let aliases: Vec<String> = sorted(entry.aliases.iter().map(|alias| registry_label(alias)));
        row.extend(row_of([(ALIASES, list(aliases.iter().map(String::as_str)))]));
    }
    if !entry.is_active() {
        row.extend(row_of([(STATUS, V::str(&entry.status))]));
    }
    row.extend(row_of(entry.replaced_by.iter().map(|next| (REPLACED_BY, V::str(next)))));
    row
}

/// `_CategoryAdapter.put`.
fn category_row(entry: &Entry) -> Result<Row, Refusal> {
    let mut row = first_fields(entry);
    let given = |name: &str| entry.attribute(name).filter(|value| value.truthy());
    if let Some(scope) = given(SCOPE) {
        let V::Map(parts) = scope else { return Err(back(ArgsUnported)) };
        let part = |(name, values): &(V, V)| Ok((name.clone(), sorted_list(values).ok_or_else(|| back(ArgsUnported))?));
        row.extend(row_of([(SCOPE, V::Map(parts.iter().map(part).collect::<Result<_, Refusal>>()?))]));
    }
    if let Some(traits) = given(TRAITS) {
        row.extend(row_of([(TRAITS, sorted_list(traits).ok_or_else(|| back(ArgsUnported))?)]));
    }
    match entry.attribute(TEACH) {
        None | Some(V::Null) => {}
        Some(V::Str(teach)) if teach.is_empty() => {}
        Some(teach) => row.extend(row_of([(TEACH, teach.clone())])),
    }
    // Which skills the caller may see is Python's to say.
    require(given(SKILL).is_none(), ArgsUnported)?;
    Ok(row)
}

/// `_KindAdapter.put`. A malformed value is written as it was given, and the reader then refuses it.
fn kind_row(entry: &Entry) -> Row {
    let mut row = first_fields(entry);
    for name in OF_KIND.into_iter().chain([SCOPE]) {
        let Some(value) = entry.attribute(name) else { continue };
        let value = match (name, value) {
            (LABELS, value) => value.clone(),
            (SCOPE, V::Map(parts)) => {
                let part = |(name, values): &(V, V)| (name.clone(), sorted_list(values).unwrap_or_else(|| values.clone()));
                V::Map(parts.iter().map(part).collect())
            }
            (_, value) => sorted_list(value).unwrap_or_else(|| value.clone()),
        };
        row.extend(row_of([(name, value)]));
    }
    row
}

/// `_LabelRegistryAdapter.put`.
fn label_row(entry: &Entry) -> Result<Row, Refusal> {
    require(entry.replaced_by.is_none(), ArgsUnported)?;
    let mut row = row_of([(DESCRIPTION, V::str(&entry.description))]);
    if !entry.is_active() {
        row.extend(row_of([(STATUS, V::str(&entry.status))]));
    }
    let given = |name: &'static str| Some((name, entry.attribute(name).filter(|value| value.truthy())?.clone()));
    row.extend(row_of([LABELS, MEMBERS, DISPLAY].into_iter().filter_map(given)));
    Ok(row)
}

/// The texts of a list in their order, or None for another value.
fn sorted_list(value: &V) -> Option<V> {
    let V::Seq(items) = value else { return None };
    Some(list(sorted(items.iter().map(V::as_str).collect::<Option<Vec<_>>>()?)))
}

fn sorted<T: Ord>(items: impl IntoIterator<Item = T>) -> Vec<T> {
    let mut items: Vec<T> = items.into_iter().collect();
    items.sort();
    items
}

/// The value with the keys of its mappings in one order, since Python finds two equal whatever theirs is.
fn unordered(value: &V) -> V {
    match value {
        V::Map(entries) => {
            let mut entries: Vec<(V, V)> = entries.iter().map(|(name, value)| (name.clone(), unordered(value))).collect();
            entries.sort_by(|(one, _), (two, _)| one.as_str().cmp(&two.as_str()));
            V::Map(entries)
        }
        other => other.clone(),
    }
}

fn list<'a>(texts: impl IntoIterator<Item = &'a str>) -> V {
    V::Seq(texts.into_iter().map(V::str).collect())
}

fn labelled(labels: &[(String, String)]) -> Option<V> {
    (!labels.is_empty()).then(|| V::Map(labels.iter().map(|(language, label)| (V::str(language), V::str(label))).collect()))
}

fn texts(value: Option<&V>) -> impl Iterator<Item = &str> {
    let items = match value {
        Some(V::Seq(items)) => items.as_slice(),
        _ => &[],
    };
    items.iter().filter_map(V::as_str)
}

fn part<'a>(document: &'a Document, name: &str) -> Option<&'a V> {
    document.iter().find(|(held, _)| held.as_str() == Some(name)).map(|(_, value)| value)
}

fn rows<'a>(document: &'a Document, section: &str) -> Result<&'a [(V, V)], Refusal> {
    part(document, section).map_or(Ok(&[]), below)
}

fn below(value: &V) -> Result<&[(V, V)], Refusal> {
    let V::Map(entries) = value else { return Err(back(PageUnported)) };
    Ok(entries)
}

fn text(value: &V) -> Result<&str, Refusal> {
    value.as_str().ok_or_else(|| back(PageUnported))
}

/// `_strings`: each text once, without the space at its ends.
fn distinct(given: &V) -> Result<Vec<String>, Refusal> {
    let mut seen = HashSet::new();
    let texts = strings(given).map_err(|_| back(PageUnported))?;
    Ok(texts.into_iter().filter(|text| seen.insert(text.clone())).collect())
}

fn described(row: &V) -> Result<String, Refusal> {
    let description = strip(row.get(DESCRIPTION).map_or(Ok(""), text)?);
    require(!description.is_empty(), PageUnported)?;
    Ok(description.to_owned())
}

fn status(row: &V) -> Result<String, Refusal> {
    let status = row.get(STATUS).map_or(Ok(ACTIVE), text)?;
    require(status == ACTIVE || status == DEPRECATED, PageUnported)?;
    Ok(status.to_owned())
}

/// `_category_line`.
fn line(given: Option<&V>, most: usize) -> Result<Option<String>, Refusal> {
    let given = match given {
        None | Some(V::Null) => return Ok(None),
        Some(given) => strip(text(given)?),
    };
    require(!given.contains('\n') && (1..=most).contains(&given.chars().count()), PageUnported)?;
    Ok(Some(given.to_owned()))
}

fn has_key(definitions: &[(String, Definition)], key: &str) -> bool {
    definitions.iter().any(|(held, _)| held == key)
}

/// `_build_aliases`: the owner of each alias. None of them is a key, or a name of the product.
fn check_aliases<'a>(
    definitions: &'a [(String, Definition)], of_product: &HashSet<&str>,
) -> Result<HashMap<&'a String, &'a String>, Refusal> {
    let mut owners = HashMap::new();
    for (key, definition) in definitions {
        for alias in &definition.aliases {
            let is_taken = of_product.contains(alias.as_str()) || has_key(definitions, alias);
            require(is_name(alias) && !is_taken && *owners.entry(alias).or_insert(key) == key, PageUnported)?;
        }
    }
    Ok(owners)
}

/// `_validate_replacements`: only a deprecated entry names another, which is active. No cycle passes that.
fn check_replacements(definitions: &[(String, Definition)], shipped: &[Entry]) -> Result<(), Refusal> {
    let is_active = |next: &str| {
        let of_vault = definitions.iter().find(|(key, _)| key == next);
        find(shipped, next).is_some() || of_vault.is_some_and(|(_, definition)| definition.is_active())
    };
    let is_sound = |definition: &Definition| {
        definition.replaced_by.as_ref().is_none_or(|next| !definition.is_active() && registry_label(next) == *next && is_active(next))
    };
    require(definitions.iter().all(|(_, definition)| is_sound(definition)), PageUnported)
}

/// `_valid_label` of a text that `normalize_label` leaves as it is.
fn is_name(name: &str) -> bool {
    name.starts_with(is_letter)
        && name.chars().count() <= MAX_NAME
        && name.chars().all(|c| is_letter(c) || is_py_digit(c) || c == '_')
        && registry_label(name) == name
}

/// `semantic_labels.LANGUAGE_TAG_RE`.
fn is_language(tag: &str) -> bool {
    let mut parts = tag.split('-');
    parts.next().is_some_and(|first| (2..=3).contains(&first.len()) && first.bytes().all(|b| b.is_ascii_lowercase()))
        && parts.all(|part| (2..=8).contains(&part.len()) && part.bytes().all(|b| matches!(b, b'a'..=b'z' | b'0'..=b'9')))
}

/// Whether the text might be a number or a share of a hundred. Python takes one that is no probability, such as `12`.
fn is_like_a_number(text: &str) -> bool {
    text.contains(is_digit) && text.chars().all(|c| is_digit(c) || is_space(c) || "+-.eE%".contains(c))
}

/// `semantic_labels.heading_label_problem` finds none.
fn is_heading(form: &str) -> bool {
    let is_word = |c: char| is_letter(c) || is_mark(c) || is_digit(c) || class(c) == Class::Number;
    let form: Vec<char> = form.chars().collect();
    let is_at_home = |(at, c): (usize, &char)| {
        let is_inside = at > 0 && at + 1 < form.len();
        is_word(*c) && (at > 0 || !is_mark(*c))
            || *c == '_' && at > 0
            || JOINERS.contains(c) && is_inside && is_word(form[at - 1]) && is_word(form[at + 1])
    };
    form.iter().any(|c| is_letter(*c)) && form.iter().enumerate().all(is_at_home)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_label_that_may_be_a_heading() {
        for form in ["splice", "2_bends", "höfen", "港口", "می\u{200c}خواهم", "½_cask", "a\u{301}"] {
            assert!(is_heading(form), "{form}");
        }
        for form in ["", "12", "_splice", "\u{301}a", "a-b", "a\u{200c}", "a\u{200c}_b", "rope!", "½"] {
            assert!(!is_heading(form), "{form}");
        }
    }

    #[test]
    fn the_tag_of_a_language() {
        assert!(["en", "fi", "pt-br", "zh-hant-tw", "sl-1994"].into_iter().all(is_language));
        assert!(["", "e", "engl", "EN", "en-", "en-b", "en_gb", "en-123456789", "1a"].into_iter().all(|tag| !is_language(tag)));
    }

    #[test]
    fn a_label_that_may_be_a_probability() {
        assert!(["0.7", "12", "70 %", "1e-3", ".5"].into_iter().all(is_like_a_number));
        assert!(["seven", "e", "%", "7 of 10"].into_iter().all(|text| !is_like_a_number(text)));
    }
}
