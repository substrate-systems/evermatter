//! The reads of a curation (`commands.op_maintain_memory` in the mode `curation`): the pages for a plan, and what became
//! of a run. The engine writes nothing. What Python answers with an error of its own words goes back to it.

use std::collections::BTreeSet;
use std::path::Path;

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::held::Root;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::review::page::Loader;
use crate::review::request::{admit_vault, served, DOORS};
use crate::store::{Window, STORE_FILE};

mod pages;
mod plan;
mod preview;
mod question;
mod run;
mod status;
mod target;
mod work_item;

/// The `curation` part of a request's `state`, as `read_engine_curation_state.curation_frame_state` builds it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// The arguments of the operation that are not null by default.
    defaults: Map<String, Value>,
    preview: preview::Rules,
    registries: pages::Registries,
    runs: plan::Rules,
    targets: target::Targets,
    work_item: work_item::Rules,
}

pub struct Admitted {
    read: read::State,
    state: State,
    asked: Asked,
}

enum Asked {
    WorkItem(Vec<String>),
    Status(String),
    Preview(String),
}

/// The decisions that read no store.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &DOORS)?;
    admit_vault(&read)?;
    let state = request.state.get("curation").and_then(|sent| State::deserialize(sent).ok()).ok_or(Reason::BadFrame)?;
    let args = request.args.as_object().ok_or(Reason::ArgsUnported)?;
    if args.get("mode").and_then(Value::as_str) != Some("curation") {
        return Err(Reason::ArgsUnported);
    }
    // Every argument that the action does not read is at its default.
    let only = |used: &[&str]| {
        let plain = |(name, value): (&String, &Value)| {
            value.is_null()
                || ["mode", "curation_action"].contains(&name.as_str())
                || used.contains(&name.as_str())
                || state.defaults.get(name) == Some(value)
        };
        if args.iter().all(plain) { Ok(()) } else { Err(Reason::ArgsUnported) }
    };
    let asked = match args.get("curation_action").and_then(Value::as_str) {
        Some("work-item") => {
            only(&["refs", "paths"])?;
            Asked::WorkItem(work_item::asked(request, &state.work_item)?)
        }
        Some("status") => {
            only(&["run_id"])?;
            Asked::Status(run_of(args)?)
        }
        Some("preview") => {
            only(&["run_id"])?;
            Asked::Preview(run_of(args)?)
        }
        _ => return Err(Reason::ArgsUnported),
    };
    Ok(Admitted { read, state, asked })
}

/// The run that the caller names. Python words the refusal of a name that no run can have.
fn run_of(args: &Map<String, Value>) -> Result<String, Reason> {
    let run = args.get("run_id").and_then(Value::as_str).filter(|run| run::is_run_id(run));
    run.map(str::to_owned).ok_or(Reason::ArgsUnported)
}

/// Serve the admitted read inside its window.
pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { read: vault, state, asked } = admitted;
    let control = window.control();
    read::custody_known(window, vault, &control)?;
    let revision = window.commit_seq;
    let reader = Reader { conn: window.read(Path::new(STORE_FILE))?, control: &control, state: vault };
    let root = Root::open(Path::new(&vault.vault.root)).map_err(|_| Reason::VaultLayout)?;
    let reading = plan::Reading { rules: &state.runs, targets: &state.targets, state: vault };
    // The files of the run come first, and are looked at again when everything else was read.
    let run = match asked {
        Asked::WorkItem(_) => None,
        Asked::Status(run) | Asked::Preview(run) => {
            let files = run::Files::new(&root, &state.runs.folder, run, state.runs.most_bytes);
            let plan = reading.plan(&files, run)?;
            Some((files, plan))
        }
    };
    let status = match (asked, &run) {
        (Asked::Status(run), Some((files, plan))) => {
            Some(status::Status { reading: &reading, files, run }.reply(plan)?)
        }
        _ => None,
    };
    let loader = Loader::new(&reader, &control)?;
    let pages = pages::Pages::new(&loader, &root);
    let reply = match (asked, status, &run) {
        (Asked::WorkItem(names), ..) => work_item::reply(&pages, state, names)?,
        (_, Some(status), _) => status,
        (Asked::Preview(run), _, Some((_, plan))) => preview::reply(&pages, state, run, plan)?,
        _ => return Err(Reason::BadFrame),
    };
    if let Some((files, plan)) = &run {
        // Every page of the plan, and those that a receipt names.
        let mut named = BTreeSet::new();
        for step in &plan.steps {
            plan::shown(&step.args, &vault.vault.managed_prefix, &mut named);
            plan::shown(&step.binding, &vault.vault.managed_prefix, &mut named);
        }
        plan::shown(&reply, &vault.vault.managed_prefix, &mut named);
        pages.named(named)?;
        files.unchanged()?;
    }
    control.stop_reason().map_or(Ok(()), Err)?;
    // A rule that came while the pages were read can hide one of them.
    read::governance_inert(&vault.vault)?;
    Ok(served(request, reply, pages.records(), revision))
}
