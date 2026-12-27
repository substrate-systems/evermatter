//! The sealed plan of a run (`curation._validate_sealed_plan`, `CurationStore.identities`).
//!
//! Python reads a stored plan by the rules of today, and shows it in their normal form. This port takes only a plan that is
//! in that form already and whose every part it knows. Any other goes back.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read;

use super::pages::digest;
use super::run::Files;
use super::target::{self, Targets};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The folder of the runs, from the vault's root.
    pub folder: String,
    pub most_bytes: u64,
    plan_bytes: usize,
    most_steps: usize,
    derived_steps: usize,
    derived_by: Vec<String>,
    title_chars: usize,
    pub why_chars: usize,
    /// The outcomes of a receipt that record a committed step.
    pub committed: Vec<String>,
    /// Each step kind that this port reads.
    steps: BTreeMap<String, Kind>,
    edits: Edits,
}

/// What a step of one kind holds and does.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Kind {
    required: Vec<String>,
    allowed: Vec<String>,
    checks: BTreeMap<String, Check>,
    /// Who writes the step, as its evidence names it.
    pub leaf: String,
    /// The kind that reverses the step, and the one that reverses it when it corrects a pointer.
    pub undone_by: String,
    pub pointer_undone_by: String,
    /// It renames a page, rewrites pages to sealed bytes, or rewrites the links to the pages that earlier steps renamed.
    pub renames: bool,
    rewrites: bool,
    pub repoints: bool,
    pub selects_instance: bool,
    pub places: Option<Places>,
}

/// How a step gives a page its project.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Places {
    New,
    Moved,
}

/// What Python asks of one argument.
#[derive(Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Check {
    /// A text that is not blank, of at most so many characters.
    Text(usize),
    /// Such a text on one line.
    Line(usize),
    /// So many digits of a hash.
    Hash(usize),
    /// A page that a curation may name, and a sorted list of pages of any owner.
    Page,
    Pages,
    Edit,
    /// Fields for the front matter.
    Fields,
    /// One whose rule this port does not have.
    Unread,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Edits {
    kinds: BTreeMap<String, Operation>,
    differ: [String; 2],
    append_only: String,
    hash: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Operation {
    fields: BTreeMap<String, Shape>,
    written: Vec<String>,
}

/// What a field of an edit holds.
#[derive(Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Shape {
    Text,
    Flag,
    Texts,
    Any,
    OneOf(Vec<String>),
    /// At least one object with these fields.
    Items(Operation),
}

/// What a step binds at a path: its content by hash, or that nothing is there.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Bound {
    Absent,
    Content(String),
    /// A page whose bytes the step makes only when it runs.
    There,
}

/// One step with its binding.
pub struct Step<'r> {
    pub id: String,
    pub kind_name: String,
    pub kind: &'r Kind,
    pub args: J,
    /// The whole item of the manifest, and the parts of it that decide something.
    pub binding: J,
    pub path: String,
    pub destination: String,
    pub before: Vec<(String, Bound)>,
    pub after: Vec<(String, Bound)>,
    /// The paths that an earlier step writes first, each with that step.
    pub chained: BTreeMap<String, String>,
    pub pointer: bool,
}

impl Step<'_> {
    /// Whether a page of the raw captures may be a part of what the step leaves.
    pub fn append_only(&self) -> bool {
        self.kind.rewrites || self.pointer
    }
}

pub struct Plan<'r> {
    pub id: String,
    pub fingerprint: String,
    pub title: String,
    pub steps: Vec<Step<'r>>,
    pub registries: Vec<(String, String)>,
    /// What the person approved of a plan that the server derived. None for a plan that an agent wrote.
    pub derived: Option<Vec<(String, J)>>,
}

pub const UNREAD: Reason = Reason::PageUnported;

pub fn text(value: Option<&J>) -> Result<&str, Reason> {
    match value {
        Some(J::Str(text)) => Ok(text),
        _ => Err(UNREAD),
    }
}

pub fn object(value: Option<&J>) -> Result<&[(String, J)], Reason> {
    match value {
        Some(J::Obj(fields)) => Ok(fields),
        _ => Err(UNREAD),
    }
}

pub fn array(value: Option<&J>) -> Result<&[J], Reason> {
    match value {
        Some(J::Arr(items)) => Ok(items),
        _ => Err(UNREAD),
    }
}

pub fn holds(sure: bool) -> Result<(), Reason> {
    if sure { Ok(()) } else { Err(UNREAD) }
}

/// The object has exactly these keys.
pub fn exactly(value: &J, keys: &[&str]) -> Result<(), Reason> {
    let fields = object(Some(value))?;
    holds(fields.len() == keys.len() && fields.iter().all(|(key, _)| keys.contains(&key.as_str())))
}

pub fn is_hash(text: &str, digits: usize) -> bool {
    text.len() == digits && text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

/// `_require_string`.
pub fn worded(value: Option<&J>, most: usize, line: bool) -> Result<&str, Reason> {
    let text = text(value)?;
    let blank = text.trim_matches(fold::is_space).is_empty();
    holds(!blank && !(line && text.contains(['\n', '\r'])) && text.chars().count() <= most)?;
    Ok(text)
}

/// `_STEP_ID`.
pub fn is_step_id(id: &str) -> bool {
    id.len() <= 80
        && id.starts_with(|first: char| first.is_ascii_alphanumeric())
        && id.bytes().all(|byte| byte.is_ascii_alphanumeric() || b"._-".contains(&byte))
}

/// A number that is not whole has another text in another reader.
fn whole_numbers(value: &J) -> Result<(), Reason> {
    match value {
        J::Float(_) | J::Big(_) => Err(UNREAD),
        J::Arr(items) => items.iter().try_for_each(whole_numbers),
        J::Obj(fields) => fields.iter().try_for_each(|(_, value)| whole_numbers(value)),
        _ => Ok(()),
    }
}

fn without_null(value: &J) -> bool {
    match value {
        J::Null => false,
        J::Arr(items) => items.iter().all(without_null),
        J::Obj(fields) => fields.iter().all(|(_, value)| without_null(value)),
        _ => true,
    }
}

impl Operation {
    /// The edit is the one that `model_dump` gives back: each field as it is declared, and none left out that it writes.
    fn takes(&self, value: &J, differ: &[String; 2]) -> bool {
        let J::Obj(fields) = value else { return false };
        self.written.iter().all(|name| value.get(name).is_some())
            && fields.iter().all(|(name, value)| self.fields.get(name).is_some_and(|shape| shape.takes(value, differ)))
    }
}

impl Shape {
    fn takes(&self, value: &J, differ: &[String; 2]) -> bool {
        match (self, value) {
            (Shape::Text, J::Str(_)) | (Shape::Flag, J::Bool(_)) => true,
            (Shape::Any, value) => without_null(value),
            (Shape::OneOf(words), J::Str(word)) => words.contains(word),
            (Shape::Texts, J::Arr(items)) => items.iter().all(|item| matches!(item, J::Str(_))),
            (Shape::Items(fields), J::Arr(items)) => {
                let changes = |item: &J| item.get(&differ[0]) != item.get(&differ[1]);
                !items.is_empty() && items.iter().all(|item| fields.takes(item, differ) && changes(item))
            }
            _ => false,
        }
    }
}

/// What reads a plan: the rules of Python and the paths of the vault.
pub struct Reading<'a> {
    pub rules: &'a Rules,
    pub targets: &'a Targets,
    pub state: &'a read::State,
}

impl<'a> Reading<'a> {
    /// `load_plan` and `identities`. A run without a plan has no name in this vault.
    pub fn plan(&self, files: &Files, run: &str) -> Result<Plan<'a>, Reason> {
        let raw = files.json("plan.json")?.ok_or(Reason::NameUnresolved)?;
        let plan = self.sealed(raw)?;
        let anchor = files.json("identity.json")?.ok_or(UNREAD)?;
        exactly(&anchor, &["version", "plan_id", "plan_fingerprint"])?;
        holds(
            anchor.get("version") == Some(&J::Int(1))
                && text(anchor.get("plan_id"))? == plan.id
                && text(anchor.get("plan_fingerprint"))? == plan.fingerprint
                && run.ends_with(&plan.id[..12]),
        )?;
        Ok(plan)
    }

    fn sealed(&self, raw: J) -> Result<Plan<'a>, Reason> {
        whole_numbers(&raw)?;
        let id = digest(&raw);
        let J::Obj(fields) = raw else { return Err(UNREAD) };
        let mut parts: BTreeMap<String, J> = fields.into_iter().collect();
        let mut take = |name: &str| parts.remove(name);
        let (version, title, steps) = (take("version"), take("title"), take("steps"));
        let (manifest, registries) = (take("binding_manifest").ok_or(UNREAD)?, take("registry_ids").ok_or(UNREAD)?);
        let (derived, summary) = (take("derived_by"), take("approval_summary"));
        let rest = [("plan_type", take("plan_type")), ("forward_plan_id", take("forward_plan_id"))];
        // An entity's candidate, a mark of an episode, and what no plan has.
        holds(parts.is_empty() && version == Some(J::Int(1)))?;
        let title = worded(title.as_ref(), self.rules.title_chars, false)?.to_owned();
        for (_, value) in &rest {
            holds(matches!(value, None | Some(J::Str(_))))?;
        }
        if let Some(by) = &derived {
            holds(self.rules.derived_by.iter().any(|known| *by == J::str(known)))?;
        }
        holds(summary.is_none() || (derived.is_some() && matches!(summary, Some(J::Obj(_)))))?;

        let steps = steps.ok_or(UNREAD)?;
        let base = J::obj([("version", J::Int(1)), ("title", J::str(&title)), ("steps", steps.clone())]);
        let most = if derived.is_some() {
            (self.rules.derived_steps, self.rules.most_bytes as usize)
        } else {
            (self.rules.most_steps, self.rules.plan_bytes)
        };
        holds(base.canonical().len() <= most.1)?;
        let fingerprint = {
            let J::Obj(mut plan) = base else { return Err(UNREAD) };
            let sealed = [("derived_by", derived.clone()), ("approval_summary", summary.clone())].into_iter().chain(rest);
            plan.extend(sealed.filter_map(|(name, value)| Some((name.to_owned(), value?))));
            let manifest = manifest.clone();
            digest(&J::obj([("plan", J::Obj(plan)), ("binding_manifest", manifest), ("registry_ids", registries.clone())]))
        };

        let (J::Arr(steps), J::Arr(manifest)) = (steps, manifest) else { return Err(UNREAD) };
        holds(!steps.is_empty() && steps.len() <= most.0 && steps.len() == manifest.len())?;
        let paired = steps.into_iter().zip(manifest).enumerate();
        let steps = paired.map(|(at, (step, binding))| self.step(at, step, binding)).collect::<Result<Vec<_>, _>>()?;
        let ids: BTreeSet<&str> = steps.iter().map(|step| step.id.as_str()).collect();
        holds(ids.len() == steps.len())?;
        repointed_last(&steps)?;
        let registries = object(Some(&registries))?.iter();
        let registries = registries.map(|(name, value)| Ok((name.clone(), text(Some(value))?.to_owned())));
        let derived = derived.map(|_| match summary {
            Some(J::Obj(fields)) => fields,
            _ => Vec::new(),
        });
        Ok(Plan { id, fingerprint, title, steps, registries: registries.collect::<Result<_, Reason>>()?, derived })
    }

    fn step(&self, at: usize, step: J, binding: J) -> Result<Step<'a>, Reason> {
        exactly(&step, &["step_id", "kind", "args"])?;
        let id = text(step.get("step_id"))?.to_owned();
        let kind_name = text(step.get("kind"))?.to_owned();
        let kind = self.rules.steps.get(&kind_name).ok_or(UNREAD)?;
        holds(is_step_id(&id))?;
        let args = step.get("args").cloned().ok_or(UNREAD)?;
        self.arguments(kind, &args)?;

        // Python seals each item beside its step, and takes this from the item without another look.
        let same = binding.get("ordinal") == Some(&J::Int(at as i64))
            && binding.get("step_id") == step.get("step_id")
            && binding.get("kind") == step.get("kind");
        let prepared = binding.get("prepared").ok_or(UNREAD)?;
        holds(same && matches!(prepared, J::Obj(_)) && !matches!(prepared.get("episode"), Some(J::Obj(_))))?;
        let chained = match binding.get("chained") {
            None => BTreeMap::new(),
            Some(held) => object(Some(held))?
                .iter()
                .map(|(path, step)| Ok((path.clone(), text(Some(step))?.to_owned())))
                .collect::<Result<_, Reason>>()?,
        };
        Ok(Step {
            path: text(binding.get("path"))?.to_owned(),
            destination: text(binding.get("postcondition").and_then(|after| after.get("path")))?.to_owned(),
            before: bounds(binding.get("effect_before"))?,
            after: bounds(binding.get("effect_after"))?,
            pointer: prepared.get("pointer") == Some(&J::Bool(true)),
            id,
            kind_name,
            kind,
            args,
            chained,
            binding,
        })
    }

    /// `_validate_args`.
    fn arguments(&self, kind: &Kind, args: &J) -> Result<(), Reason> {
        let fields = object(Some(args))?;
        holds(kind.required.iter().all(|name| args.get(name).is_some()))?;
        for (name, value) in fields {
            holds(kind.allowed.contains(name))?;
            let Some(check) = kind.checks.get(name) else { continue };
            match check {
                Check::Text(most) => worded(Some(value), *most, false).map(drop)?,
                Check::Line(most) => worded(Some(value), *most, true).map(drop)?,
                Check::Hash(digits) => holds(is_hash(text(Some(value))?, *digits))?,
                Check::Page => {
                    let edit = args.get("operation").and_then(|edit| edit.get("kind"));
                    self.page(text(Some(value))?, edit == Some(&J::str(&self.rules.edits.append_only)))?;
                }
                Check::Pages => pages(array(Some(value))?)?,
                Check::Edit => {
                    let edits = &self.rules.edits;
                    let operation = edits.kinds.get(text(value.get("kind"))?).ok_or(UNREAD)?;
                    holds(operation.takes(value, &edits.differ) && is_hash(text(value.get(&edits.hash))?, 64))?;
                }
                Check::Fields => {
                    let fields = object(Some(value))?;
                    holds(!fields.is_empty() && fields.iter().all(|(name, _)| !name.is_empty()))?;
                }
                Check::Unread => return Err(UNREAD),
            }
        }
        Ok(())
    }

    /// The path is one that Python takes as it is.
    fn page(&self, path: &str, append_only: bool) -> Result<(), Reason> {
        holds(self.targets.path(path, append_only, self.state)? == path)
    }
}

/// The referring pages of a step: sorted, and none twice on a disk that is blind to letter case.
fn pages(named: &[J]) -> Result<(), Reason> {
    let paths = named.iter().map(|path| text(Some(path))).collect::<Result<Vec<_>, _>>()?;
    let keys = paths.iter().map(|path| fold::name_key(path).ok_or(UNREAD)).collect::<Result<BTreeSet<_>, _>>()?;
    holds(
        !paths.is_empty()
            && keys.len() == paths.len()
            && paths.windows(2).all(|pair| pair[0] < pair[1])
            && paths.iter().all(|path| target::confined(path).as_deref() == Some(*path)),
    )
}

/// The rows of an effect, each path at one hash or at nothing.
pub fn bounds(rows: Option<&J>) -> Result<Vec<(String, Bound)>, Reason> {
    let rows = array(rows)?;
    holds(!rows.is_empty())?;
    rows.iter()
        .map(|row| {
            let path = text(row.get("path"))?.to_owned();
            if row.get("absent") == Some(&J::Bool(true)) {
                exactly(row, &["path", "absent"])?;
                return Ok((path, Bound::Absent));
            }
            if row.get("exists") == Some(&J::Bool(true)) {
                exactly(row, &["path", "exists"])?;
                return Ok((path, Bound::There));
            }
            exactly(row, &["path", "content_hash"])?;
            let hash = text(row.get("content_hash"))?;
            holds(is_hash(hash, 64))?;
            Ok((path, Bound::Content(hash.to_owned())))
        })
        .collect()
}

/// `_require_repoint_placement`.
fn repointed_last(steps: &[Step]) -> Result<(), Reason> {
    let count = steps.iter().filter(|step| step.kind.repoints).count();
    let (first, last) = steps.split_at(steps.len() - count);
    if count == 0 {
        return Ok(());
    }
    holds(last.iter().all(|step| step.kind.repoints) && first.iter().any(|step| step.kind.renames))?;
    if count == 1 {
        return Ok(());
    }
    let mut named = BTreeSet::new();
    for step in last {
        for path in array(step.args.get("referrers"))? {
            holds(named.insert(fold::name_key(text(Some(path))?).ok_or(UNREAD)?))?;
        }
    }
    Ok(())
}

/// Every path of a page that a part of a reply shows, as a value or as a key.
pub fn shown(value: &J, prefix: &str, out: &mut BTreeSet<String>) {
    let mut take = |text: &str| {
        let page = text.len() > 3 && text.is_char_boundary(text.len() - 3) && text[text.len() - 3..].eq_ignore_ascii_case(".md");
        if page && text.starts_with(prefix) && !text.contains('\n') {
            out.insert(text.to_owned());
        }
    };
    match value {
        J::Str(text) => take(text),
        J::Arr(items) => items.iter().for_each(|item| shown(item, prefix, out)),
        J::Obj(fields) => {
            fields.iter().for_each(|(key, _)| take(key));
            fields.iter().for_each(|(_, value)| shown(value, prefix, out));
        }
        _ => {}
    }
}
