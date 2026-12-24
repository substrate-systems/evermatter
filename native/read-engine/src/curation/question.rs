//! The one question that a preview asks: whether each page that the plan gives a project belongs there
//! (`ownership_review.preview_question`). The engine names the steps, and never says what a page is about.

use std::collections::BTreeSet;

use serde::Deserialize;

use crate::audit::fields::projects;
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::review::decisions::{self, Ledger};
use crate::review::page::Text;
use crate::yaml::Y;

use super::pages::Pages;
use super::plan::{text, Places, Plan, UNREAD};
use super::State;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The family whose disposition can keep the question back.
    category: String,
    kind: String,
    /// How many steps the question names before it counts the rest.
    named_steps: usize,
    /// The question up to the names of the steps, and after them.
    before: String,
    after: String,
    /// The folded names of the pages that navigate, and the tags of a page of breadth: neither has one home.
    navigation: BTreeSet<String>,
    breadth: BTreeSet<String>,
    decisions: decisions::Config,
}

pub fn asked(pages: &Pages, state: &State, rules: &Rules, plan: &Plan) -> Result<Option<J>, Reason> {
    if !plan.steps.iter().any(|step| step.kind.places.is_some()) {
        return Ok(None);
    }
    if Ledger::read(&rules.decisions)?.dispositions()?.contains_key(&rules.category) {
        return Ok(None);
    }
    let compiled = |kind: Option<&str>| -> Result<bool, Reason> {
        let Some(kind) = kind else { return Ok(false) };
        let key = fold::casefold(read::py_strip(kind)).ok_or(UNREAD)?;
        Ok(state.registries.compiled.contains(&key))
    };
    let mut placed: Vec<(&str, String)> = Vec::new();
    for step in &plan.steps {
        let project = match step.kind.places {
            None => None,
            Some(Places::New) => {
                let sure = match step.args.get("note_type") {
                    None | Some(J::Null) => true,
                    Some(J::Str(kind)) => compiled(Some(kind))?,
                    Some(_) => return Err(UNREAD),
                };
                if sure { home(&of(&step.args)?)? } else { None }
            }
            Some(Places::Moved) => {
                let path = text(step.args.get("old_path"))?;
                let Some(bytes) = pages.on_disk(path, state.runs.most_bytes)? else { continue };
                let page = Text::of(bytes, 0).ok_or(UNREAD)?;
                let front = decisions::front_of(page.front.as_deref())?;
                let kind = match front.get("type") {
                    Some(Y::Str(kind)) => Some(kind.as_str()),
                    _ => None,
                };
                if !compiled(kind)? || !rules.asks_about(path, &front)? {
                    continue;
                }
                let fields = step.args.get("fields").map(of).transpose()?;
                let reassigns = |fields: &Y| fields.get("project").is_some() || fields.get("projects").is_some();
                home(fields.as_ref().filter(|fields| reassigns(fields)).unwrap_or(&front))?
            }
        };
        placed.extend(project.map(|project| (step.id.as_str(), project)));
    }
    if placed.is_empty() {
        return Ok(None);
    }
    let named: Vec<String> = placed.iter().take(rules.named_steps).map(|(id, project)| format!("{id} ({project})")).collect();
    let mut named = named.join(", ");
    if placed.len() > rules.named_steps {
        named += &format!(", and {} more", placed.len() - rules.named_steps);
    }
    let steps = placed.into_iter().map(|(id, project)| J::obj([("step_id", J::str(id)), ("project", J::Str(project))]));
    Ok(Some(J::obj([
        ("kind", J::str(&rules.kind)),
        ("steps", J::Arr(steps.collect())),
        ("question", J::Str(format!("{}{named}{}", rules.before, rules.after))),
    ])))
}

impl Rules {
    /// `note_cohesion.is_candidate`, for a page whose type is a compiled one.
    fn asks_about(&self, path: &str, front: &Y) -> Result<bool, Reason> {
        let name = path.rsplit('/').next().unwrap_or(path);
        if self.navigation.contains(&fold::casefold(name).ok_or(UNREAD)?) {
            return Ok(false);
        }
        let one;
        let tags = match front.get("tags") {
            Some(tag @ Y::Str(_)) => {
                one = [tag.clone()];
                &one[..]
            }
            Some(Y::Seq(tags)) => tags,
            _ => return Ok(true),
        };
        for tag in tags {
            let Y::Str(tag) = tag else { return Err(UNREAD) };
            let tag = fold::casefold(read::py_strip(tag)).ok_or(UNREAD)?;
            if self.breadth.contains(tag.trim_start_matches('#')) {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

/// `ownership_review.project_key`: the one project that the fields name, or none where they name several.
fn home(fields: &Y) -> Result<Option<String>, Reason> {
    let mut names = BTreeSet::new();
    projects::names(fields.get("project"), &mut names)?;
    projects::names(fields.get("projects"), &mut names)?;
    Ok(if names.len() == 1 { names.pop_first() } else { None })
}

/// The arguments of a step as the front matter would hold them.
fn of(value: &J) -> Result<Y, Reason> {
    Ok(match value {
        J::Null => Y::Null,
        J::Bool(value) => Y::Bool(*value),
        J::Int(value) => Y::Int(*value),
        J::Str(value) => Y::Str(value.clone()),
        J::Arr(items) => Y::Seq(items.iter().map(of).collect::<Result<_, _>>()?),
        J::Obj(fields) => Y::Map(fields.iter().map(|(name, value)| Ok((name.clone(), of(value)?))).collect::<Result<_, Reason>>()?),
        J::Big(_) | J::Float(_) => return Err(UNREAD),
    })
}
