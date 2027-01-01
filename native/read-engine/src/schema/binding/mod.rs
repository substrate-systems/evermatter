//! `schema_memory` of a binding (`project_binding`): a repository or a working folder is listed on a project of the registry
//! of projects, taken off it, or either is previewed.
//!
//! The registry is a page that a person writes, so the save changes one list of one entry and keeps every other byte. Python
//! words every refusal, and what this module does not read for sure goes back before anything is written.

pub mod edit;
mod nodes;
#[cfg(test)]
mod proof;
mod registry;
pub mod target;

use std::sync::Arc;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{Map, Value};

use self::edit::Edit;
use self::registry::Registry;
use self::target::Target;
use crate::json::J;
use crate::model::PageRef;
use crate::note::page::stored;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, Governance, PageUnported};
use crate::save::plan::{Plan, RegistryPage, Write};
use crate::save::terminal::committed;
use crate::save::{Decision, Refusal, Request};

const BIND: &str = "schema.bind_project";
const UNBIND: &str = "schema.unbind_project";
const PREVIEW: &str = "schema.preview_binding";
/// How the audit rows name the save.
const OPERATION: &str = "schema_memory";
/// The subject of the reply. The door gets it as the name of the saved registry too. No registry of the vocabulary has this
/// name, so the door prunes and records nothing, as Python does after a binding (`save_door._follow_registry`).
const SUBJECT: &str = "project-bindings";

/// Whether the call is one of a binding.
pub fn is_binding(args: &Value) -> bool {
    matches!(args["operation"].as_str(), Some(BIND | UNBIND | PREVIEW))
}

/// The public arguments of the grouped tool.
#[derive(Deserialize)]
struct Call {
    operation: String,
    arguments: Asked,
    /// How much of the answer the caller sees. The answer that is stored is the same.
    #[serde(default, rename = "detail")]
    _detail: Option<String>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// The arguments of the operation. Python words the refusal of any other one.
#[derive(Deserialize)]
struct Asked {
    project: Option<String>,
    target: String,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// What the door states with the call (`save_state_binding`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Stated {
    /// Whether no rule of access has to judge the registry.
    is_open: bool,
    /// The page of the registry, and the hash of what Python read there. None where the store holds none.
    page: String,
    sha256: Option<String>,
    /// The projects whose pages a topic carrier gives a topic (`vocabulary_topics.project_carried_topics`).
    /// None where Python could not read the carriers, which it then says to the caller of a bind.
    carried: Option<Vec<String>>,
    /// The prefix of every Entity page.
    entities: String,
}

/// What one bind or unbind changes (`BindingPlan`). `edit` is None when the registry already says so.
struct Bound {
    edit: Option<Edit>,
    /// Whether a bind is to a project without a domain, for which no profile is served yet.
    is_domainless: bool,
}

pub fn binding(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    let call: Call = serde_json::from_value(request.args.clone()).map_err(|_| back(ArgsUnported))?;
    let Asked { project, target, other } = call.arguments;
    require(call.other.values().chain(other.values()).all(Value::is_null), ArgsUnported)?;
    require(request.principal.unrestricted, Governance)?;
    let inputs = request.inputs()?;
    let stated: Stated = request.stated("binding")?;
    require(stated.is_open, Governance)?;
    let target = Target::parse(&target)?;
    let project = project.filter(|project| !project.is_empty());
    let project = match call.operation.as_str() {
        BIND => Some(project.ok_or_else(|| back(ArgsUnported))?),
        UNBIND => {
            require(project.is_none(), ArgsUnported)?;
            None
        }
        _ => project, // a preview without a project is one of an unbind
    };

    let page = stored(store, &stated.page)?.ok_or_else(|| back(PageUnported))?;
    // The door read the registry before another writer changed it.
    request.agrees(Some(&page.base.sha256) == stated.sha256.as_ref(), "the registry of projects changed since the state was read")?;
    request.agrees(inputs.hold(store)?, "a page that the state was read from changed since")?;
    let registry = Registry::read(&page.text)?;
    let bound = match &project {
        Some(project) => bind(&registry, &stated, project, &target)?,
        None => unbind(&registry, &target)?,
    };
    if let Some(edit) = &bound.edit {
        edit.made(&page.text)?; // a preview refuses what the save would refuse
    }
    let is_applied = call.operation != PREVIEW;
    let leaf = answer(&target, project.as_deref(), &bound, is_applied);
    let Some(edit) = bound.edit.filter(|_| is_applied) else { return Ok(Decision::Answer(leaf)) };
    let written = RegistryPage::Listing { page: named(&stated.page)?, base: page.base, edit };
    let answer = committed(&request.given, ("paths", J::Arr(Vec::new())), 0, leaf, &[]);
    Ok(Decision::Commit(Box::new(Plan {
        operation: OPERATION.to_owned(),
        writes: vec![Write::Registry(written)],
        reads: Vec::new(),
        relations: None,
        landings: Vec::new(),
        entities: stated.entities,
        meta: Vec::new(),
        records: None,
        derived: Some(Arc::new(inputs)),
        collection_free: false, // Python drops what it holds of the registries then
        governed: None,
        intents: vec![J::obj([("registry_saved", J::obj([("name", J::str(SUBJECT))]))])],
        finish: Box::new(move |_| answer),
    })))
}

fn named(path: &str) -> Result<PageRef, Refusal> {
    PageRef::new(path).ok_or_else(|| back(PageUnported))
}

/// `plan_bind`.
fn bind(registry: &Registry, stated: &Stated, project: &str, target: &Target) -> Result<Bound, Refusal> {
    require(registry.has(project), ArgsUnported)?;
    let listing = registry.listing(target.kind, &target.value)?;
    require(listing.iter().all(|other| other == project), ArgsUnported)?;
    let edit = listing.is_empty().then(|| Edit { target: target.clone(), projects: vec![project.to_owned()], is_put: true });
    let is_domainless = !registry.has_domain(project) && {
        let carried = stated.carried.as_ref().ok_or_else(|| back(PageUnported))?;
        !carried.iter().any(|carried| carried == project)
    };
    Ok(Bound { edit, is_domainless })
}

/// `plan_unbind`.
fn unbind(registry: &Registry, target: &Target) -> Result<Bound, Refusal> {
    let projects = registry.listing(target.kind, &target.value)?;
    let edit = (!projects.is_empty()).then(|| Edit { target: target.clone(), projects, is_put: false });
    Ok(Bound { edit, is_domainless: false })
}

/// `project_binding.outcome` in the reply of `commands._project_binding_operation`.
fn answer(target: &Target, project: Option<&str>, bound: &Bound, is_applied: bool) -> J {
    let noun = target.noun();
    let first = format!("T{}", &noun[1..]); // `noun` begins with the article
    let projects = bound.edit.as_ref().map_or(&[][..], |edit| &edit.projects);
    let is_changed = bound.edit.is_some();
    let mut said = match (project, is_changed) {
        (Some(project), false) => format!("{first} is already bound to project {project}."),
        (Some(project), true) => {
            format!("{} {noun} to project {project}.", if is_applied { "Bound" } else { "Would bind" })
        }
        (None, false) => format!("{first} is bound to no project."),
        (None, true) => {
            let verb = if is_applied { "Removed" } else { "Would remove" };
            format!("{verb} {noun} from project {}.", projects.join(", "))
        }
    };
    if let Some(project) = project.filter(|_| bound.is_domainless) {
        said += &format!(
            " No profile is served for it until project {project} has a domain: add `domain: <domain key>` to its entry in \
             the project registry, or give its pages a project topic carrier."
        );
    }
    J::obj([
        ("subject", J::str(SUBJECT)),
        ("operation", J::str("project_binding")),
        ("outcome", J::Str(said)),
        ("changed", J::Bool(is_changed)),
        ("applied", J::Bool(is_applied && is_changed)),
        ("target", J::obj([("kind", J::str(target.kind.as_str())), ("label", J::str(&target.label))])),
        ("projects", J::Arr(projects.iter().map(J::str).collect())),
    ])
}
