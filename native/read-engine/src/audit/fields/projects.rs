//! The projects that a page names, against the registry of the projects.

use std::collections::BTreeSet;

use serde::Deserialize;

use crate::protocol::Reason;
use crate::read;
use crate::yaml::Y;

use super::super::corpus::Corpus;
use super::super::finding::{Finding, Outcome};
use super::{header, quoted, Source};

pub const UNREGISTERED: &str = "unregistered_project_key";
pub const BINDING: &str = "project_binding";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub sources: Vec<Source>,
    keys: BTreeSet<String>,
    /// The projects that a page of a tenant can name.
    pub tenant_scoped: BTreeSet<String>,
    /// A line for each value that two projects list, and what to do about it.
    bindings: Vec<String>,
    binding_fix: String,
}

/// `audit._check_project_bindings`.
pub fn bindings(corpus: &Corpus, config: &Config) -> Result<Outcome, Reason> {
    super::held(&config.sources, corpus)?;
    let source = config.sources.first().ok_or(Reason::BadFrame)?;
    let finding = |detail: &String| Finding {
        category: BINDING,
        severity: "warn",
        path: source.path.clone(),
        detail: detail.clone(),
        proposed_fix: Some(config.binding_fix.clone()),
        paths: Vec::new(),
        meta: None,
        decided_by: Vec::new(),
    };
    Ok(Outcome::from(config.bindings.iter().map(finding).collect::<Vec<_>>()))
}

/// `audit._check_unregistered_project_keys`.
pub fn unregistered(corpus: &Corpus, config: &Config) -> Result<Outcome, Reason> {
    let decided_by = super::held(&config.sources, corpus)?;
    let mut findings = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        let mut one = BTreeSet::new();
        names(page.front.get("project"), &mut one)?;
        let mut all = one.clone();
        names(page.front.get("projects"), &mut all)?;
        for key in all.iter().filter(|key| !config.keys.contains(*key)) {
            let field = if one.contains(key) { "project" } else { "projects" };
            let key = quoted(key)?;
            findings.push(Finding {
                category: UNREGISTERED,
                severity: "warn",
                path: page.path.clone(),
                detail: format!(
                    "`{field}: {key}` not in _Schema/project-keys.yaml registry. Drift from a pre-guard write or a Tier 2 \
                     escape-hatch path."
                ),
                proposed_fix: Some(format!(
                    "If {key} is a typo, fix the frontmatter via `set_frontmatter_field` (the typo guard will surface the \
                     intended key). If it's a real new key, hand-add it to _Schema/project-keys.yaml."
                )),
                paths: Vec::new(),
                meta: None,
                decided_by: decided_by.clone(),
            });
        }
    }
    Ok(Outcome::from(findings))
}

/// `project_membership._names`: the trimmed names that a value holds, at any depth of lists.
pub fn names(value: Option<&Y>, out: &mut BTreeSet<String>) -> Result<(), Reason> {
    match value {
        None | Some(Y::Null | Y::Bool(_) | Y::Map(_) | Y::Int(0)) => {}
        Some(Y::Float(number)) if *number == 0.0 => {}
        Some(Y::Seq(items)) => {
            for item in items {
                names(Some(item), out)?;
            }
        }
        Some(value) => {
            let name = header::text_of(value)?;
            let name = read::py_strip(&name);
            if !name.is_empty() {
                out.insert(name.to_owned());
            }
        }
    }
    Ok(())
}
