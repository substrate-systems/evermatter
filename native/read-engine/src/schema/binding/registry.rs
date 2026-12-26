//! The registry of projects as Python reads it (`project_keys._registry_from_data`).

use super::nodes::{compose, Kind as Form, Node};
use super::target::Kind;
use crate::derive::unicode::strip;
use crate::derive::value::{load, Loaded, V};
use crate::note::{back, require};
use crate::protocol::Reason::PageUnported;
use crate::save::Refusal;

/// The key of the page that holds the entries.
const PROJECTS: &str = "projects";
/// The field of an entry that names its topics.
const DOMAIN: &str = "domain";

/// The page read once, with the place of each node.
pub struct Registry {
    root: Node,
    data: V,
}

impl Registry {
    /// Python words the fault of a page that it cannot read, and of one without a project.
    pub fn read(text: &str) -> Result<Registry, Refusal> {
        let root = compose(text)?;
        let Loaded::Value { value: data, unique: true } = load(text)? else { return Err(back(PageUnported)) };
        require(is_alike(&root, &data), PageUnported)?;
        let registry = Registry { root, data };
        require(registry.projects().next().is_some(), PageUnported)?;
        Ok(registry)
    }

    /// The registered projects with their entries, in the order of the page. A key that YAML reads as something else than
    /// text is none, and an entry is a mapping, or a text that names the folder alone.
    pub fn projects(&self) -> impl Iterator<Item = (&str, &V)> {
        let entries = match self.data.get(PROJECTS) {
            Some(V::Map(entries)) => entries.as_slice(),
            _ => &[],
        };
        entries.iter().filter_map(|(key, entry)| match (key, entry) {
            (V::Str(key), V::Map(_) | V::Str(_)) => Some((key.as_str(), entry)),
            _ => None,
        })
    }

    pub fn has(&self, project: &str) -> bool {
        self.projects().any(|(key, _)| key == project)
    }

    /// The values that the project lists, each once.
    pub fn listed(&self, project: &str, kind: Kind) -> Result<Vec<String>, Refusal> {
        let entry = self.projects().find(|(key, _)| *key == project).map(|(_, entry)| entry);
        let mut values = Vec::new();
        for written in texts(entry.and_then(|entry| entry.get(kind.field()))) {
            if let Some(value) = kind.declared(written)?.filter(|value| !values.contains(value)) {
                values.push(value);
            }
        }
        Ok(values)
    }

    /// The projects that list the value (`binding_listings`).
    pub fn listing(&self, kind: Kind, value: &str) -> Result<Vec<String>, Refusal> {
        let mut projects = Vec::new();
        for (project, _) in self.projects() {
            if self.listed(project, kind)?.iter().any(|listed| listed == value) {
                projects.push(project.to_owned());
            }
        }
        Ok(projects)
    }

    /// Whether the entry names a domain (`_declared_domains`).
    pub fn has_domain(&self, project: &str) -> bool {
        let entry = self.projects().find(|(key, _)| *key == project).map(|(_, entry)| entry);
        texts(entry.and_then(|entry| entry.get(DOMAIN))).any(|name| !strip(name).is_empty())
    }

    /// `_written`: the texts of the project's list as they stand there, for a list or a single value.
    pub fn written(&self, project: &str, kind: Kind) -> Vec<&str> {
        let entry = self.projects().find(|(key, _)| *key == project).map(|(_, entry)| entry);
        texts(entry.and_then(|entry| entry.get(kind.field()))).collect()
    }

    /// `_entry`: the block mapping of the project. Python words the refusal of a short or an inline entry.
    pub fn entry(&self, project: &str) -> Result<&Node, Refusal> {
        let entry = self.root.pair(PROJECTS).and_then(|(_, projects)| projects.pair(project)).map(|(_, entry)| entry);
        entry.filter(|entry| matches!(entry.form(), Some(false))).ok_or_else(|| back(PageUnported))
    }

    /// Whether `after` says the same as this registry but for the list `field` of the entries of `projects`.
    pub fn equals_but(&self, after: &Registry, projects: &[String], field: &str) -> bool {
        self.without(projects, field) == after.without(projects, field)
    }

    fn without(&self, projects: &[String], field: &str) -> V {
        let mut data = self.data.clone();
        let V::Map(top) = &mut data else { return data };
        for (_, entries) in top.iter_mut().filter(|(key, _)| key.as_str() == Some(PROJECTS)) {
            let V::Map(entries) = entries else { continue };
            for (key, entry) in entries {
                if let (V::Str(key), V::Map(fields)) = (key, entry) {
                    if projects.contains(key) {
                        fields.retain(|(name, _)| name.as_str() != Some(field));
                    }
                }
            }
        }
        data
    }
}

impl Node {
    /// Whether a mapping stands in brackets. None for another node.
    fn form(&self) -> Option<bool> {
        match self.kind {
            Form::Map { is_flow, .. } => Some(is_flow),
            _ => None,
        }
    }
}

/// The texts of a list or of a single value. Everything else in it is left out.
fn texts(value: Option<&V>) -> impl Iterator<Item = &str> {
    let items = match value {
        Some(V::Seq(items)) => items.as_slice(),
        Some(single) => std::slice::from_ref(single),
        None => &[],
    };
    items.iter().filter_map(V::as_str)
}

/// Whether the node with its place is the value that libyaml read.
fn is_alike(node: &Node, value: &V) -> bool {
    match (&node.kind, value) {
        (Form::Scalar { text, .. }, V::Str(held)) => text == held,
        (Form::Scalar { is_plain, .. }, V::Null | V::Bool(_) | V::Int(_) | V::Float(_) | V::Date(_) | V::DateTime(_)) => {
            *is_plain
        }
        (Form::List { items, .. }, V::Seq(held)) => {
            items.len() == held.len() && items.iter().zip(held).all(|(item, held)| is_alike(item, held))
        }
        (Form::Map { pairs, .. }, V::Map(held)) => {
            let is_same = |(pair, held): (&(Node, Node), &(V, V))| is_alike(&pair.0, &held.0) && is_alike(&pair.1, &held.1);
            pairs.len() == held.len() && pairs.iter().zip(held).all(is_same)
        }
        _ => false,
    }
}
