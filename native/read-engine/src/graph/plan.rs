//! What a relation means and which relations a walk follows: the relation registry (`relation_registry.resolve`), a
//! traversal profile (`traversal_profiles`) and the relations that a call asks for (`relation_query_plan`).

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::search::words;
use crate::units::label;

/// The relation registry of the vault.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Relations {
    pub core_version: i64,
    pub extension_hash: String,
    /// The key that each other spelling stands for.
    aliases: HashMap<String, String>,
    /// What a page can write before the key of a shipped relation.
    core_prefix: String,
    definitions: HashMap<String, Definition>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Definition {
    pub family: String,
    pub parent: Option<String>,
    pub core: bool,
    status: String,
    pub replaced_by: Option<String>,
    /// The relation at the end of its replacements.
    last: Option<String>,
    pub label: String,
    projects: HashSet<String>,
    page_types: HashSet<String>,
    source_kinds: HashSet<String>,
    target_kinds: HashSet<String>,
    origins: HashSet<String>,
    /// The relations that this one replaces, however many steps ago.
    predecessors: BTreeSet<String>,
}

/// What a call may name a category or a kind of units by (`unit_query_plan`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Labels {
    /// The category and the kind that each known label names. Any other label names itself.
    categories: HashMap<String, String>,
    kinds: HashMap<String, String>,
}

/// The units that a call asks for.
pub struct Wanted {
    categories: HashSet<String>,
    kinds: HashSet<String>,
}

impl Wanted {
    /// None for a call that names neither.
    pub fn of(labels: &Labels, categories: &[String], kinds: &[String]) -> Result<Option<Wanted>, Reason> {
        let read = |asked: &[String], known: &HashMap<String, String>| -> Result<HashSet<String>, Reason> {
            let named = asked.iter().map(|asked| {
                let label = label(asked).map_err(|_| Reason::ArgsUnported)?;
                Ok(known.get(&label).cloned().unwrap_or(label))
            });
            named.collect()
        };
        let wanted = Wanted { categories: read(categories, &labels.categories)?, kinds: read(kinds, &labels.kinds)? };
        Ok((!wanted.categories.is_empty() || !wanted.kinds.is_empty()).then_some(wanted))
    }

    /// Whether a unit has one of the categories, and one of the kinds. An empty set asks for nothing.
    pub fn takes<'t>(&self, mut categories: impl Iterator<Item = &'t str>, kind: &str) -> bool {
        (self.categories.is_empty() || categories.any(|category| self.categories.contains(category)))
            && (self.kinds.is_empty() || self.kinds.contains(kind))
    }
}

/// Where a relation is written, as the definitions bound it.
pub struct Place<'a> {
    /// The type of the page, asked only of a definition that names types.
    pub page_type: &'a dyn Fn() -> Result<Option<String>, Reason>,
    pub source_kind: Option<&'a str>,
    pub target_kind: Option<&'a str>,
    pub origin: &'a str,
}

/// `RelationResolution`.
pub struct Resolution<'a> {
    pub key: Option<&'a str>,
    pub definition: Option<&'a Definition>,
    pub status: &'static str,
}

/// What `RelationRegistry.resolve` says of a relation that no definition has, and of one outside its definition's scope.
pub const UNREGISTERED: &str = "unregistered";
const SCOPE_VIOLATION: &str = "scope_violation";

/// `relation_registry.traversable_resolution_status`.
pub fn traversable(status: &str) -> bool {
    matches!(status, "core" | "alias" | "extension" | "deprecated")
}

impl Relations {
    pub fn definition(&self, key: &str) -> Option<&Definition> {
        self.definitions.get(key)
    }

    /// Whether the text is itself a key or an alias.
    pub fn names(&self, raw: &str) -> bool {
        self.definitions.contains_key(raw) || self.aliases.contains_key(raw)
    }

    /// The registered relation that `raw` names, and whether another spelling than its key did.
    fn canonical(&self, raw: &str) -> Result<Option<(&str, &Definition, bool)>, Reason> {
        let label = normalized(raw)?;
        let key = self.aliases.get(&label).unwrap_or(&label);
        if let Some((key, definition)) = self.definitions.get_key_value(key) {
            return Ok(Some((key, definition, *key != label)));
        }
        let explicit = label.strip_prefix(&self.core_prefix).and_then(|key| self.definitions.get_key_value(key));
        Ok(explicit.filter(|(_, definition)| definition.core).map(|(key, definition)| (key.as_str(), definition, false)))
    }

    /// `RelationRegistry.resolve` of what a page wrote at `place`.
    pub fn resolve(&self, raw: &str, place: &Place) -> Result<Resolution<'_>, Reason> {
        let Some((key, definition, alias)) = self.canonical(raw)? else {
            return Ok(Resolution { key: None, definition: None, status: UNREGISTERED });
        };
        // The home of a page among the projects is not ported.
        if !definition.projects.is_empty() {
            return Err(Reason::PageUnported);
        }
        let page_type = if definition.page_types.is_empty() { None } else { (place.page_type)()? };
        let outside = |allowed: &HashSet<String>, actual: Option<&str>| {
            !allowed.is_empty() && actual.is_some_and(|actual| !allowed.contains(actual))
        };
        let status = if outside(&definition.page_types, page_type.as_deref())
            || outside(&definition.source_kinds, place.source_kind)
            || outside(&definition.target_kinds, place.target_kind)
            || outside(&definition.origins, Some(place.origin))
        {
            SCOPE_VIOLATION
        } else if definition.status == "deprecated" {
            "deprecated"
        } else if alias {
            "alias"
        } else if definition.core {
            "core"
        } else {
            "extension"
        };
        Ok(Resolution { key: Some(key), definition: Some(definition), status })
    }
}

/// `relation_registry.normalize_relation`. Text that lowers here otherwise than in the worker refuses.
fn normalized(raw: &str) -> Result<String, Reason> {
    if !words::portable(raw) {
        return Err(Reason::PageUnported);
    }
    let lower = raw.trim_matches(fold::is_space).to_lowercase();
    let mut label = String::new();
    let mut gap = false;
    for c in lower.trim_end_matches(':').chars() {
        let separates = fold::is_space(c) || c == '-';
        if !separates {
            label.push(c);
        } else if !gap {
            label.push('_');
        }
        gap = separates;
    }
    Ok(label)
}

/// The traversal profiles of the vault.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Traversal {
    /// The vault's own file of profiles, and the hash of the bytes that the worker read there.
    pub path: String,
    pub sha256: Option<String>,
    /// What a reply says of the file.
    pub hash: String,
    /// The profile of a call that names none.
    pub default: String,
    pub profiles: BTreeMap<String, Profile>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Profile {
    /// What a reply says of it, as a text.
    pub shown: String,
    pub families: BTreeSet<String>,
    relations: HashSet<String>,
    excluded: HashSet<String>,
    pub direction: Direction,
    /// Relations and families, the ones to follow first at the front.
    priority: Vec<String>,
    /// Whether it follows a relation that refines a shipped one.
    extensions: bool,
    /// The depth, the nodes and the edges.
    pub bounds: (i64, i64, i64),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Direction {
    Both,
    Outgoing,
    Incoming,
}

impl Profile {
    /// `traversal_profiles.relation_allowed`.
    pub fn allows(&self, key: &str, definition: &Definition) -> bool {
        if self.excluded.contains(key) {
            return false;
        }
        self.relations.contains(key)
            || ((definition.parent.is_none() || self.extensions) && self.families.contains(&definition.family))
    }

    /// The first part of `epistemic_graph._edge_priority`.
    pub fn place(&self, relation: &str, definition: Option<&Definition>) -> usize {
        let named = |wanted: &str| self.priority.iter().position(|item| item == wanted);
        let of_definition = definition.into_iter().flat_map(|held| [Some(&held.family), held.parent.as_ref()]).flatten();
        of_definition.map(String::as_str).chain([relation]).filter_map(named).min().unwrap_or(self.priority.len())
    }
}

/// The relations that a call asks for (`RelationQueryPlan`).
pub struct Plan {
    requested: Vec<String>,
    resolved: Vec<String>,
    exact: BTreeSet<String>,
    replacements: BTreeSet<String>,
    findings: Vec<J>,
    /// What each requested text names, of those that name anything, with what that one replaces.
    named: Vec<(String, String, BTreeSet<String>)>,
}

impl Plan {
    pub fn of(relations: &Relations, asked: &[String]) -> Result<Plan, Reason> {
        let mut plan = Plan {
            requested: Vec::new(), resolved: Vec::new(), exact: BTreeSet::new(), replacements: BTreeSet::new(),
            findings: Vec::new(), named: Vec::new(),
        };
        for raw in asked.iter().filter(|raw| !raw.is_empty()) {
            if plan.requested.contains(raw) {
                continue;
            }
            plan.requested.push(raw.clone());
            let Some((key, definition, _)) = relations.canonical(raw)? else { continue };
            plan.named.push((raw.clone(), key.to_owned(), definition.predecessors.clone()));
            if !plan.resolved.iter().any(|known| known == key) {
                plan.resolved.push(key.to_owned());
            }
            plan.exact.insert(key.to_owned());
            if definition.status == "active" {
                plan.replacements.extend(definition.predecessors.iter().cloned());
            } else if definition.status == "deprecated" {
                let mut finding = vec![("code", J::str("relation_deprecated")), ("relation", J::str(key))];
                let given = [("replaced_by", &definition.replaced_by), ("terminal_replacement", &definition.last)];
                finding.extend(given.into_iter().filter_map(|(name, of)| Some((name, J::str(of.as_ref()?)))));
                plan.findings.push(J::obj(finding));
            }
        }
        plan.replacements.retain(|key| !plan.exact.contains(key));
        Ok(plan)
    }

    pub fn matches(&self, key: &str, parent: Option<&str>) -> bool {
        self.exact.contains(key) || self.replacements.contains(key) || parent.is_some_and(|key| self.exact.contains(key))
    }

    /// How an edge meets the call (`_relation_diagnostics`).
    pub fn diagnostics(&self, relation: &str, parent: Option<&str>) -> Vec<(String, J)> {
        let parent = parent.unwrap_or_default();
        let (via, key) = if self.exact.contains(relation) {
            ("relation_type", relation)
        } else if self.replacements.contains(relation) {
            ("replacement", relation)
        } else if self.exact.contains(parent) {
            ("parent_relation", parent)
        } else {
            return Vec::new();
        };
        let mut shown = vec![("matched_via".to_owned(), J::str(via))];
        let asked = self.named.iter().find(|(_, resolved, predecessors)| {
            if via == "replacement" { predecessors.contains(key) } else { resolved == key }
        });
        if let Some((requested, resolved, _)) = asked {
            shown.push(("requested_relation".to_owned(), J::str(requested)));
            shown.push(("resolved_relation".to_owned(), J::str(resolved)));
        }
        shown
    }

    /// What the reply's `registry` says of the call's relations.
    pub fn shown(&self) -> [(&'static str, J); 3] {
        let texts = |of: &[String]| J::Arr(of.iter().map(J::str).collect());
        [
            ("requested_relations", texts(&self.requested)),
            ("resolved_relations", texts(&self.resolved)),
            ("relation_findings", J::Arr(self.findings.clone())),
        ]
    }
}
