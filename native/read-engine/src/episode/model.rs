//! The state of an episode and each event that changes it (`episode_model`), without any file or clock.
//!
//! Python replays the whole history of an episode through this model on each read, so an event with a right hash that the
//! model forbids makes the history invalid. Each function here makes the checks of the Python function of its name. Where
//! this port is not sure that Python takes a value as it is, it says `Unported`. The caller then leaves the call to
//! Python, as it does for a history that Python rejects.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::read::{canonical_uuid, py_strip};
use crate::sha256;

/// Why a history gives no state.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Fault {
    /// Python rejects the history.
    Invalid,
    /// Python may take the value, and this port does not know as what.
    Unported,
    /// The time of the call is over.
    Stopped,
}

type Checked<T> = Result<T, Fault>;

/// The most characters of a reference and of the other bounded texts without a limit of their own.
const TEXT_CHARS: usize = 2048;
/// The most characters of the key of a candidate, of a leaf and of a material.
const KEY_CHARS: usize = 160;
const EPISODE_KEY_CHARS: usize = 512;
const REASON_CHARS: usize = 1000;
const TITLE_CHARS: usize = 500;
const EXCERPT_BYTES: usize = 8192;
const CANDIDATES: usize = 64;
const ALTERNATIVES: usize = 8;
const LEAVES: usize = 16;

/// The closed tables and the limits of Python's model (`read_engine_episode_state._rules`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    pub limits: Limits,
    evidence_scheme: String,
    locator_kind: String,
    /// `memory_refs.REF_PREFIXES`: what a canonical reference to a page starts with, in each scheme.
    pub ref_prefixes: Vec<String>,
    completeness: Vec<String>,
    representations: Vec<String>,
    routes: BTreeMap<String, Route>,
    dispositions: BTreeMap<String, Disposition>,
    pub steps: BTreeMap<String, Step>,
    operations: BTreeMap<String, BTreeMap<String, Field>>,
    observation: BTreeSet<String>,
    /// The edit that may name an append-only page.
    append_only_operation: String,
    trees: Trees,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Limits {
    state_bytes: usize,
    plan_bytes: usize,
    title_chars: usize,
    input_revisions: usize,
    about: usize,
    attestations: usize,
    effect_history: usize,
    attempts: i64,
    material_bytes: usize,
    material_items: usize,
    material_rows: usize,
    parsed_rows: i64,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Route {
    /// The kinds of step that a leaf of this route may be.
    kinds: BTreeSet<String>,
    /// The route takes no leaf.
    no_effect: bool,
    /// Its candidate stays pending, for no writer has it yet.
    adapter_pending: bool,
    optional_leaf: bool,
    /// Whether a candidate of this route can be routed at all.
    captures: bool,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Disposition {
    routed: bool,
    /// The candidate stays pending, whatever its leaves are.
    pending: bool,
}

/// One kind of step: its arguments, and what `curation._validate_args` asks of each.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Step {
    fields: BTreeSet<String>,
    required: Vec<String>,
    checks: Vec<Check>,
    /// The step writes a row of a collection.
    pub collection: bool,
    planning: bool,
    /// The name that a witness gives the writer of the step.
    pub leaf_identity: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Check {
    field: String,
    rule: Rule,
    #[serde(default)]
    most: usize,
    /// The text must be one line.
    #[serde(default)]
    line: bool,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Rule {
    /// A text that is not blank.
    Text,
    String,
    Object,
    Hash64,
    Hash24,
    /// A page that no other owner governs.
    Path,
    Operation,
    Observation,
}

/// A field of an edit operation, as its pydantic model takes it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Field {
    rule: Shape,
    nullable: bool,
    required: bool,
    default: J,
    #[serde(default)]
    choices: Vec<String>,
    #[serde(default)]
    items: BTreeMap<String, Field>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Shape {
    String,
    Flag,
    Any,
    Choice,
    Strings,
    Items,
}

/// The trees that a step may not write (`curation.normalize_target_path`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Trees {
    /// The managed root and a slash, or nothing where the vault is its own.
    prefix: String,
    root: bool,
    /// The first names that lie outside the managed root of such a vault.
    outside: BTreeSet<String>,
    protected: BTreeSet<String>,
    append_only: BTreeSet<String>,
    typed: String,
    trash: String,
}

fn invalid<T>() -> Checked<T> {
    Err(Fault::Invalid)
}

/// The end of a check that Python answers with an error.
fn must(holds: bool) -> Checked<()> {
    if holds { Ok(()) } else { invalid() }
}

/// `episode_model._hash`: a label and the values below it. The labels keep the old name of the product, since what is
/// stored was made with them.
pub fn hash(label: &str, values: impl IntoIterator<Item = J>) -> String {
    let all = std::iter::once(J::str(label)).chain(values).collect();
    digest(&J::Arr(all))
}

/// `curation._digest`.
pub fn digest(value: &J) -> String {
    sha256::hex_digest(value.canonical().as_bytes())
}

pub fn is_hex(text: &str, length: usize) -> bool {
    text.len() == length && text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

fn hash64(value: Option<&J>) -> Checked<&str> {
    match value {
        Some(J::Str(text)) if is_hex(text, 64) => Ok(text),
        _ => invalid(),
    }
}

/// `episode_model._string`.
fn text(value: Option<&J>, most: usize) -> Checked<&str> {
    match value {
        Some(J::Str(text)) if !py_strip(text).is_empty() && text.chars().count() <= most => Ok(text),
        _ => invalid(),
    }
}

pub fn fields(value: &J) -> Checked<&[(String, J)]> {
    match value {
        J::Obj(entries) => Ok(entries),
        _ => invalid(),
    }
}

pub fn items(value: Option<&J>) -> Checked<&[J]> {
    match value {
        Some(J::Arr(items)) => Ok(items),
        _ => invalid(),
    }
}

/// `value` is an object that has each field of `required` and no field outside `required` and `optional`.
pub fn shaped(value: &J, required: &[&str], optional: &[&str]) -> Checked<()> {
    let entries = fields(value)?;
    must(entries.iter().all(|(key, _)| required.contains(&key.as_str()) || optional.contains(&key.as_str())))?;
    must(required.iter().all(|key| value.get(key).is_some()))
}

/// A field that may be missing or null.
fn given<'a>(value: &'a J, key: &str) -> Option<&'a J> {
    value.get(key).filter(|value| **value != J::Null)
}

/// An `int` of Python's that is not a `bool`. One outside 64 bits is Python's.
pub fn whole(value: Option<&J>) -> Checked<i64> {
    match value {
        Some(J::Int(number)) => Ok(*number),
        Some(J::Big(_)) => Err(Fault::Unported),
        _ => invalid(),
    }
}

fn optional(value: &Option<String>) -> J {
    value.as_ref().map_or(J::Null, J::str)
}

fn number(value: Option<i64>) -> J {
    value.map_or(J::Null, J::Int)
}

fn strings(values: &[String]) -> J {
    J::Arr(values.iter().map(J::str).collect())
}

pub fn episode_id(key: &str) -> Checked<String> {
    text(Some(&J::str(key)), EPISODE_KEY_CHARS)?;
    Ok(hash("exomem-episode-v1", [J::str(key)]))
}

fn candidate_id(episode: &str, key: &str) -> String {
    hash("exomem-episode-candidate-v1", [J::str(episode), J::str(key)])
}

fn leaf_id(candidate: &str, key: &str) -> String {
    hash("exomem-episode-leaf-v1", [J::str(candidate), J::str(key)])
}

fn effect(kind: &str, args: &J) -> String {
    hash("exomem-episode-effect-v1", [J::str(kind), args.clone()])
}

/// `curation.operation_id`.
fn operation_id(plan: &str, ordinal: i64, step: &str) -> String {
    hash("exomem-curation-operation-v1", [J::str(plan), J::Int(ordinal), J::str(step)])
}

/// `retained_inputs.parse_reference`: the canonical reference to a page, and whether a unit of it follows.
fn reference<'a>(value: Option<&'a J>, rules: &Rules) -> Checked<(&'a str, bool)> {
    let whole = text(value, TEXT_CHARS)?;
    let (parent, unit) = match whole.split_once('#') {
        None => (whole, false),
        Some((parent, unit)) => {
            must(!unit.is_empty() && !unit.contains('#'))?;
            (parent, true)
        }
    };
    must(page_of(parent, &rules.ref_prefixes).is_some())?;
    Ok((parent, unit))
}

/// `memory_refs.canonical_id`: the id of the page that a canonical reference names.
pub fn page_of<'a>(reference: &'a str, prefixes: &[String]) -> Option<&'a str> {
    prefixes.iter().find_map(|prefix| reference.strip_prefix(prefix.as_str())).filter(|id| canonical_uuid(id))
}

// --- The materials of an input (`episode_materials.normalize`, for a sealed envelope) -------------------------------

fn short(value: Option<&J>, most: usize) -> Checked<()> {
    match value {
        None => Ok(()),
        Some(J::Str(text)) => must((1..=most).contains(&text.chars().count())),
        Some(_) => invalid(),
    }
}

/// A count or an offset. Python's schema takes `1.0` for a whole number, and its later checks see to most of them.
fn least(value: Option<&J>, least: i64) -> Checked<i64> {
    match value {
        Some(J::Float(_)) => Err(Fault::Unported),
        value => whole(value).and_then(|number| must(number >= least).map(|()| number)),
    }
}

fn sorted(mut entries: Vec<(String, J)>) -> J {
    entries.sort_by(|left, right| left.0.cmp(&right.0));
    J::Obj(entries)
}

fn replaced(value: &J, key: &str, new: J) -> J {
    let J::Obj(entries) = value else { return value.clone() };
    let mut entries: Vec<_> = entries.iter().filter(|(name, _)| name != key).cloned().collect();
    entries.push((key.to_owned(), new));
    sorted(entries)
}

fn materials(value: &J, rules: &Rules) -> Checked<J> {
    let limits = &rules.limits;
    must(value.canonical().len() <= limits.material_bytes)?;
    shaped(value, &["version", "items"], &[])?;
    must(whole(value.get("version"))? == 1)?;
    let given = items(value.get("items"))?;
    must(given.len() <= limits.material_items)?;
    let mut keyed = BTreeMap::new();
    for item in given {
        let key = text(item.get("key"), KEY_CHARS)?;
        must(keyed.insert(key.to_owned(), material(item, rules)?).is_none())?;
    }
    Ok(replaced(value, "items", J::Arr(keyed.into_values().collect())))
}

fn material(item: &J, rules: &Rules) -> Checked<J> {
    shaped(item, &["key"], &["producer", "producer_version", "original", "reading", "locator"])?;
    short(item.get("producer"), 256)?;
    short(item.get("producer_version"), KEY_CHARS)?;
    let (original, reading) = (item.get("original"), item.get("reading"));
    must(original.is_some() || reading.is_some())?;
    if let Some(original) = original {
        shaped(original, &["reference", "sha256", "size"], &[])?;
        must(!reference(original.get("reference"), rules)?.1)?;
        hash64(original.get("sha256"))?;
        least(original.get("size"), 0)?;
    }
    if let Some(reading) = reading {
        shaped(reading, &["reference", "version"], &["unit_fingerprint", "span"])?;
        let (_, unit) = reference(reading.get("reference"), rules)?;
        hash64(reading.get("version"))?;
        must(unit == reading.get("unit_fingerprint").is_some() && unit == reading.get("span").is_some())?;
        if let Some(span) = reading.get("span") {
            hash64(reading.get("unit_fingerprint"))?;
            shaped(span, &["start_offset", "end_offset"], &[])?;
            must(least(span.get("start_offset"), 0)? < least(span.get("end_offset"), 1)?)?;
        }
    }
    let Some(locator) = item.get("locator") else { return Ok(item.clone()) };
    let original = original.ok_or(Fault::Invalid)?;
    shaped(locator, &["kind", "record_path", "row_indices", "sha256", "size", "record_kind"], &[])?;
    must(locator.get("kind") == Some(&J::str(&rules.locator_kind)))?;
    short(given(locator, "record_path"), TEXT_CHARS)?;
    short(locator.get("record_kind"), 80)?;
    hash64(locator.get("sha256"))?;
    least(locator.get("size"), 0)?;
    must(["sha256", "size"].iter().all(|field| locator.get(field) == original.get(field)))?;
    let rows = items(locator.get("row_indices"))?;
    must((1..=rules.limits.material_rows).contains(&rows.len()))?;
    let mut held = BTreeSet::new();
    for row in rows {
        let row = least(Some(row), 0)?;
        must(row < rules.limits.parsed_rows && held.insert(row))?;
    }
    let rows = J::Arr(held.into_iter().map(J::Int).collect());
    Ok(replaced(item, "locator", replaced(locator, "row_indices", rows)))
}

// --- The input ------------------------------------------------------------------------------------------------------

/// What one revision of the input was (`episode_model._evidence`).
#[derive(Clone, Debug, PartialEq)]
pub struct Evidence {
    pub reference: Option<String>,
    excerpt: Option<String>,
    digest: Option<String>,
    version_scheme: Option<String>,
    about: Vec<String>,
    /// The normalized envelope, when this revision brought one.
    pub materials: Option<J>,
}

impl Evidence {
    fn read(raw: &J, rules: &Rules) -> Checked<Evidence> {
        shaped(raw, &[], &["reference", "excerpt", "digest", "about", "version_scheme", "materials"])?;
        let reference = given(raw, "reference").map(|value| text(Some(value), TEXT_CHARS)).transpose()?;
        let excerpt = match given(raw, "excerpt") {
            None => None,
            Some(J::Str(text)) if (1..=EXCERPT_BYTES).contains(&text.len()) => Some(text.clone()),
            Some(_) => return invalid(),
        };
        let digest = given(raw, "digest").map(|value| hash64(Some(value))).transpose()?;
        if let Some(scheme) = raw.get("version_scheme") {
            must(*scheme == J::str(&rules.evidence_scheme) && reference.is_some() && digest.is_some())?;
        }
        let mut about = Vec::new();
        if let Some(refs) = given(raw, "about") {
            for one in items(Some(refs))? {
                short(Some(one), TEXT_CHARS)?;
                let J::Str(one) = one else { return invalid() };
                must(!about.contains(one))?;
                about.push(one.clone());
            }
            must(about.len() <= rules.limits.about)?;
        }
        must(reference.is_some() || excerpt.is_some() || digest.is_some())?;
        Ok(Evidence {
            reference: reference.map(str::to_owned),
            excerpt,
            digest: digest.map(str::to_owned),
            version_scheme: raw.get("version_scheme").map(|_| rules.evidence_scheme.clone()),
            about,
            materials: raw.get("materials").map(|value| materials(value, rules)).transpose()?,
        })
    }

    /// Whether the input can be read again: it is more than a digest.
    pub fn recoverable(&self) -> bool {
        self.reference.is_some() || self.excerpt.is_some()
    }

    fn json(&self) -> J {
        let mut entries = vec![("recovery", J::str(recovery(self.recoverable())))];
        let texts = [
            ("reference", &self.reference),
            ("excerpt", &self.excerpt),
            ("digest", &self.digest),
            ("version_scheme", &self.version_scheme),
        ];
        entries.extend(texts.into_iter().filter_map(|(key, value)| Some((key, J::str(value.as_ref()?)))));
        if !self.about.is_empty() {
            entries.push(("about", strings(&self.about)));
        }
        entries.extend(self.materials.clone().map(|materials| ("materials", materials)));
        J::obj(entries)
    }
}

/// The class that a revision is recorded under.
pub fn recovery(recoverable: bool) -> &'static str {
    if recoverable { "available" } else { "unavailable" }
}

// --- The steps of a plan (`curation.validate_forward_plan`) ---------------------------------------------------------

/// The plan of one step that a leaf is bound to, as Python normalizes it.
#[derive(Clone, Debug, PartialEq)]
pub struct Plan {
    title: String,
    pub step: PlanStep,
}

#[derive(Clone, Debug, PartialEq)]
pub struct PlanStep {
    pub id: String,
    pub kind: String,
    args: J,
}

impl Plan {
    fn json(&self) -> Vec<(&'static str, J)> {
        let step = &self.step;
        vec![
            ("version", J::Int(1)),
            ("title", J::str(&self.title)),
            ("steps", J::Arr(vec![J::obj([
                ("step_id", J::str(&step.id)),
                ("kind", J::str(&step.kind)),
                ("args", step.args.clone()),
            ])])),
        ]
    }
}

/// `curation._require_string`.
fn line(value: Option<&J>, most: usize, one_line: bool) -> Checked<&str> {
    let text = text(value, most)?;
    must(!one_line || !text.contains(['\n', '\r']))?;
    Ok(text)
}

/// The step ids that `curation._STEP_ID` takes.
fn is_step_id(text: &str) -> bool {
    text.len() <= 80
        && text.starts_with(|c: char| c.is_ascii_alphanumeric())
        && text.bytes().all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
}

/// `value` with each key of `known` and no other, else Python's error.
fn known(value: &J, known: &BTreeSet<String>) -> Checked<()> {
    must(fields(value)?.iter().all(|(key, _)| known.contains(key)))
}

impl Rules {
    /// The sealed plan of one leaf. Python also takes a plan of more steps, which no episode seals.
    fn plan(&self, raw: &J) -> Checked<Plan> {
        shaped(raw, &["version", "title", "steps"], &["entity_candidate"])?;
        if raw.get("entity_candidate").is_some() {
            return Err(Fault::Unported);
        }
        must(whole(raw.get("version"))? == 1)?;
        let title = line(raw.get("title"), self.limits.title_chars, false)?;
        let [step] = items(raw.get("steps"))? else { return Err(Fault::Unported) };
        shaped(step, &["step_id", "kind", "args"], &[])?;
        let id = line(step.get("step_id"), 80, false)?;
        must(is_step_id(id))?;
        let Some(J::Str(kind)) = step.get("kind") else { return invalid() };
        let args = self.args(kind, step.get("args").unwrap_or(&J::Null))?;
        let step = PlanStep { id: id.to_owned(), kind: kind.clone(), args };
        let plan = Plan { title: title.to_owned(), step };
        must(J::obj(plan.json()).canonical().len() <= self.limits.plan_bytes)?;
        Ok(plan)
    }

    /// `curation._validate_args`.
    fn args(&self, kind: &str, raw: &J) -> Checked<J> {
        let step = self.steps.get(kind).ok_or(Fault::Unported)?;
        known(raw, &step.fields)?;
        must(step.required.iter().all(|field| raw.get(field).is_some()))?;
        let mut args = raw.clone();
        for check in &step.checks {
            let Some(value) = raw.get(&check.field) else { continue };
            match check.rule {
                Rule::Text => drop(line(Some(value), check.most, check.line)?),
                Rule::String => must(matches!(value, J::Str(_)))?,
                Rule::Object => drop(fields(value)?),
                Rule::Hash64 => drop(hash64(Some(value))?),
                Rule::Hash24 => must(matches!(value, J::Str(text) if is_hex(text, 24)))?,
                Rule::Path => {
                    let operation = raw.get("operation").and_then(|operation| operation.get("kind"));
                    let append_only = operation == Some(&J::str(&self.append_only_operation));
                    args = replaced(&args, &check.field, J::Str(self.target(value, append_only)?));
                }
                Rule::Operation => args = replaced(&args, &check.field, self.operation(value)?),
                Rule::Observation => args = replaced(&args, &check.field, self.observed(value)?),
            }
        }
        Ok(args)
    }

    /// `curation.normalize_target_path`: a path below the managed root that no other owner governs.
    pub fn target(&self, value: &J, append_only: bool) -> Checked<String> {
        let trees = &self.trees;
        let raw = line(Some(value), self.limits.plan_bytes, false)?.replace('\\', "/");
        let raw = py_strip(&raw).trim_start_matches('/');
        let plain = |name: &str| !matches!(name, "" | "." | "..");
        must(!raw.contains('\0') && raw.split('/').all(plain))?;
        let relative = raw.strip_prefix(trees.prefix.as_str()).ok_or(Fault::Invalid)?;
        let mut names = Vec::new();
        for name in relative.split('/') {
            let folded = fold::label_key(name).ok_or(Fault::Unported)?;
            names.push(py_strip(&folded).trim_end_matches(['.', ' ']).to_owned());
        }
        let first = relative.split('/').next().unwrap_or_default();
        must(!trees.root || !(first.starts_with('.') || trees.outside.contains(first)))?;
        let first = &names[0];
        must(!trees.protected.contains(first) || (append_only && trees.append_only.contains(first)))?;
        must(!names.join("/").replace('_', "-").starts_with(&trees.typed) && *first != trees.trash)?;
        Ok(raw.to_owned())
    }

    fn operation(&self, raw: &J) -> Checked<J> {
        fields(raw)?;
        let Some(J::Str(kind)) = raw.get("kind") else { return invalid() };
        let operation = modelled(raw, self.operations.get(kind).ok_or(Fault::Unported)?)?;
        hash64(operation.get("expected_hash"))?;
        Ok(operation)
    }

    fn observed(&self, raw: &J) -> Checked<J> {
        known(raw, &self.observation)?;
        for field in ["unit_ref", "expected_fingerprint", "expected_hash", "category", "content"] {
            line(raw.get(field), self.limits.plan_bytes, false)?;
        }
        match raw.get("target_fingerprints") {
            None => Ok(replaced(raw, "target_fingerprints", J::Obj(Vec::new()))),
            Some(given) => fields(given).map(|_| raw.clone()),
        }
    }
}

/// The dump of a pydantic model with its defaults and without its nulls. A value that pydantic would turn into another
/// one, such as a text into a flag, is Python's.
fn modelled(raw: &J, shape: &BTreeMap<String, Field>) -> Checked<J> {
    must(fields(raw)?.iter().all(|(key, _)| shape.contains_key(key)))?;
    let mut dumped = Vec::new();
    for (name, field) in shape {
        let value = match raw.get(name) {
            None if field.required => return invalid(),
            None => field.default.clone(),
            Some(J::Null) if field.nullable || matches!(field.rule, Shape::Any) => J::Null,
            Some(value) => match (&field.rule, value) {
                (Shape::String, J::Str(_)) | (Shape::Flag, J::Bool(_)) | (Shape::Any, _) => value.clone(),
                (Shape::Choice, J::Str(text)) if field.choices.contains(text) => value.clone(),
                (Shape::Strings, J::Arr(items)) if items.iter().all(|item| matches!(item, J::Str(_))) => value.clone(),
                (Shape::Items, J::Arr(items)) if !items.is_empty() => {
                    let items = items.iter().map(|item| modelled(item, &field.items)).collect::<Checked<Vec<_>>>()?;
                    // `BatchReplaceItem.reject_no_op`.
                    must(items.iter().all(|item| item.get("old_string") != item.get("new_string")))?;
                    J::Arr(items)
                }
                _ => return Err(Fault::Unported),
            },
        };
        if value != J::Null {
            dumped.push((name.clone(), value));
        }
    }
    Ok(J::Obj(dumped))
}

// --- The state ------------------------------------------------------------------------------------------------------

/// `episode_model.start_episode` and what the events make of it.
#[derive(Clone, Debug)]
pub struct State {
    pub episode_id: String,
    pub inputs: Vec<Evidence>,
    pub candidates: Vec<Candidate>,
    /// The snapshots that a review before the commits attested, each with its input revision.
    precommits: Vec<(i64, String)>,
    pub postcommits: Vec<Postcommit>,
    pub current_precommit: Option<(i64, String)>,
    pub reviewed_through: Option<i64>,
    pub covered_through: Option<i64>,
    pending: Vec<String>,
    pub complete: bool,
}

#[derive(Clone, Debug)]
pub struct Postcommit {
    pub input_revision: i64,
    pub leaf_ids: Vec<String>,
    pub pending: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct Candidate {
    pub id: String,
    pub key: String,
    pub proposal_revision: i64,
    pub proposal: Option<Proposal>,
    pub disposition: Option<Decision>,
    pub leaves: Vec<Leaf>,
}

#[derive(Clone, Debug)]
pub struct Decision {
    pub value: String,
    reason: String,
    pub input_revision: i64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Proposal {
    pub route: String,
    /// The proposal as Python normalizes it.
    whole: J,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Outcome {
    Pending,
    Uncertain,
    Committed,
    ProvenUncommitted,
}

impl Outcome {
    pub fn as_str(self) -> &'static str {
        match self {
            Outcome::Pending => "pending",
            Outcome::Uncertain => "uncertain",
            Outcome::Committed => "committed",
            Outcome::ProvenUncommitted => "proven_uncommitted",
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Leaf {
    /// The material that the leaf rests on.
    pub support: Option<J>,
    pub id: String,
    pub key: String,
    pub effect_revision: i64,
    pub kind: String,
    args: J,
    pub effect_digest: String,
    pub binding: Option<Binding>,
    pub outcome: Outcome,
    pub attempts: i64,
    attempt_history: Vec<Attempt>,
    pub proof: Option<Proof>,
    pub history: Vec<Past>,
    invocation_id: Option<String>,
}

/// An effect that a later revision of the leaf replaced.
#[derive(Clone, Debug, PartialEq)]
pub struct Past {
    support: Option<J>,
    effect_revision: i64,
    effect_digest: String,
    binding: Option<Binding>,
    outcome: Outcome,
    pub attempts: i64,
    attempt_history: Vec<Attempt>,
    proof: Option<Proof>,
    invocation_id: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
struct Attempt {
    attempt: i64,
    outcome: Outcome,
    proof: Option<Proof>,
    invocation_id: Option<String>,
}

/// The sealed plan that a leaf runs by (`episode_model._binding`).
#[derive(Clone, Debug, PartialEq)]
pub struct Binding {
    pub run_id: String,
    pub plan_id: String,
    pub plan_fingerprint: String,
    pub ordinal: i64,
    pub step_id: String,
    pub operation_id: String,
    preimage_digest: String,
}

/// What proves how a leaf ended.
#[derive(Clone, Debug, PartialEq)]
pub struct Proof {
    pub receipt_digest: String,
    pub result_digest: Option<String>,
    pub readback_digest: Option<String>,
    pub operation_id: String,
}

/// `episode_model.VerifiedLeafOutcome`.
#[derive(Clone, Debug)]
struct Observation {
    effect_digest: String,
    outcome: Outcome,
    proof: Proof,
}

impl State {
    /// `start_episode`.
    pub fn start(key: &str, evidence: &J, rules: &Rules) -> Checked<State> {
        Ok(State {
            inputs: vec![Evidence::read(evidence, rules)?],
            episode_id: episode_id(key)?,
            candidates: Vec::new(),
            precommits: Vec::new(),
            postcommits: Vec::new(),
            current_precommit: None,
            reviewed_through: None,
            covered_through: None,
            pending: Vec::new(),
            complete: false,
        })
    }

    /// The revision of the last input. The revisions count from one.
    pub fn current(&self) -> i64 {
        self.inputs.len() as i64
    }

    pub fn latest(&self) -> &Evidence {
        &self.inputs[self.inputs.len() - 1]
    }

    /// `material_binding`: the last envelope of materials, with the revision that brought it.
    pub fn materials(&self) -> Option<(i64, &J)> {
        let brought = |(at, input): (usize, &'_ Evidence)| input.materials.is_some().then_some(at);
        let at = self.inputs.iter().enumerate().rev().find_map(brought)?;
        Some((at as i64 + 1, self.inputs[at].materials.as_ref()?))
    }

    /// Python copies the state before and after each event, and a copy over the limit is an error.
    pub fn bounded(&self, rules: &Rules) -> Checked<()> {
        must(self.json().canonical().len() <= rules.limits.state_bytes)
    }

    fn invalidate(&mut self, rules: &Rules) -> Checked<()> {
        self.current_precommit = None;
        self.covered_through = None;
        self.reviewed_through = None;
        self.complete = false;
        self.pending = self.pending(rules)?;
        Ok(())
    }

    /// `_pending`: the candidates and the leaves that still wait, by their ids.
    pub fn pending(&self, rules: &Rules) -> Checked<Vec<String>> {
        let mut waiting = Vec::new();
        for candidate in &self.candidates {
            let Some(decision) = &candidate.disposition else {
                waiting.push(candidate.id.clone());
                continue;
            };
            let disposition = rules.dispositions.get(&decision.value).ok_or(Fault::Invalid)?;
            if !disposition.routed {
                if disposition.pending {
                    waiting.push(candidate.id.clone());
                }
                continue;
            }
            // A routed candidate loses its disposition with its proposal, so it has one.
            let proposal = candidate.proposal.as_ref().ok_or(Fault::Invalid)?;
            if rules.route(&proposal.route)?.adapter_pending || candidate.leaves.is_empty() {
                waiting.push(candidate.id.clone());
            } else {
                let open = candidate.leaves.iter().filter(|leaf| leaf.outcome != Outcome::Committed);
                waiting.extend(open.map(|leaf| leaf.id.clone()));
            }
        }
        waiting.sort();
        Ok(waiting)
    }

    fn candidate(&mut self, id: &J) -> Checked<&mut Candidate> {
        let J::Str(id) = id else { return invalid() };
        self.candidates.iter_mut().find(|candidate| candidate.id == *id).ok_or(Fault::Invalid)
    }

    /// `_owned`.
    fn owned(&mut self, candidate: &J, leaf: &J) -> Checked<&mut Leaf> {
        let J::Str(id) = leaf else { return invalid() };
        self.candidate(candidate)?.leaves.iter_mut().find(|leaf| leaf.id == *id).ok_or(Fault::Invalid)
    }

    pub fn append_input_revision(&mut self, evidence: &J, rules: &Rules) -> Checked<()> {
        let evidence = Evidence::read(evidence, rules)?;
        let bare = |evidence: &Evidence| Evidence { materials: None, ..evidence.clone() };
        let inherited = self.materials().map(|(_, materials)| materials);
        let same_materials = evidence.materials.is_none() || evidence.materials.as_ref() == inherited;
        must(bare(self.latest()) != bare(&evidence) || !same_materials)?;
        must(self.inputs.len() < rules.limits.input_revisions)?;
        self.inputs.push(evidence);
        self.invalidate(rules)
    }

    pub fn declare_candidate(&mut self, key: &J, rules: &Rules) -> Checked<()> {
        let key = text(Some(key), KEY_CHARS)?;
        let id = candidate_id(&self.episode_id, key);
        must(self.candidates.iter().all(|candidate| candidate.id != id) && self.candidates.len() < CANDIDATES)?;
        let at = self.candidates.partition_point(|candidate| candidate.id < id);
        self.candidates.insert(at, Candidate {
            id,
            key: key.to_owned(),
            proposal_revision: 0,
            proposal: None,
            disposition: None,
            leaves: Vec::new(),
        });
        self.invalidate(rules)
    }

    pub fn set_disposition(&mut self, candidate: &J, disposition: &J, reason: &J, rules: &Rules) -> Checked<()> {
        let current = self.current();
        let candidate = self.candidate(candidate)?;
        let J::Str(value) = disposition else { return invalid() };
        let known = rules.dispositions.get(value).ok_or(Fault::Invalid)?;
        must(candidate.leaves.iter().all(|leaf| leaf.outcome != Outcome::Uncertain))?;
        if known.routed {
            let route = rules.route(&candidate.proposal.as_ref().ok_or(Fault::Invalid)?.route)?;
            must(route.captures)?;
            must(!candidate.leaves.is_empty() || route.adapter_pending || route.optional_leaf)?;
        }
        candidate.disposition = Some(Decision {
            value: value.clone(),
            reason: text(Some(reason), REASON_CHARS)?.to_owned(),
            input_revision: current,
        });
        self.invalidate(rules)
    }

    pub fn revise_proposal(&mut self, candidate: &J, proposal: &J, rules: &Rules) -> Checked<()> {
        let prior = self.candidate(candidate)?.clone();
        must(prior.leaves.iter().all(|leaf| leaf.outcome != Outcome::Uncertain))?;
        let (proposal, mut leaves) = rules.proposal(proposal, &prior.id)?;
        for old in &prior.leaves {
            let new = leaves.iter().find(|leaf| leaf.id == old.id);
            let kept = new.is_some_and(|new| new.effect_digest == old.effect_digest);
            must(old.outcome != Outcome::Committed || kept)?;
            must(new.is_some() || !(old.attempts > 0 || old.history.iter().any(|past| past.attempts > 0)))?;
        }
        for leaf in &mut leaves {
            match prior.leaves.iter().find(|old| old.id == leaf.id) {
                None => must(leaf.effect_revision == 1)?,
                Some(old) => leaf.follow(old, rules)?,
            }
            // Python looks at every leaf that the state holds, the ones that this proposal replaces among them.
            let other = self.candidates.iter().flat_map(|candidate| &candidate.leaves).filter(|other| other.id != leaf.id);
            for other in other {
                let past = other.history.iter().any(|past| past.effect_digest == leaf.effect_digest);
                must(other.effect_digest != leaf.effect_digest && !past)?;
            }
        }
        must(prior.proposal.as_ref() != Some(&proposal) || prior.leaves != leaves)?;
        let candidate = self.candidate(candidate)?;
        candidate.proposal_revision += 1;
        candidate.proposal = Some(proposal);
        candidate.leaves = leaves;
        candidate.disposition = None;
        self.invalidate(rules)
    }

    pub fn bind_curation_leaf(&mut self, args: &J, sealed: &J, rules: &Rules) -> Checked<()> {
        let (candidate, leaf) = (arg(args, "candidate")?, arg(args, "leaf")?);
        let item = self.owned(candidate, leaf)?;
        must(item.attempts == 0)?;
        let binding = item.bound(args, sealed, rules)?;
        let previous = item.binding.replace(binding.clone());
        if previous.is_some_and(|previous| previous.preimage_digest != binding.preimage_digest) {
            self.candidate(candidate)?.disposition = None;
        }
        self.invalidate(rules)
    }

    pub fn mark_attempt_started(&mut self, candidate: &J, leaf: &J, rules: &Rules) -> Checked<()> {
        must(self.current_precommit.is_some())?;
        let owner = self.candidate(candidate)?;
        let decision = owner.disposition.as_ref().ok_or(Fault::Invalid)?;
        must(rules.routed(&decision.value)?)?;
        must(!rules.route(&owner.proposal.as_ref().ok_or(Fault::Invalid)?.route)?.no_effect)?;
        self.owned(candidate, leaf)?.start(None, rules)
    }

    pub fn mark_curation_invocation(&mut self, candidate: &J, leaf: &J, rules: &Rules) -> Checked<()> {
        let episode = self.episode_id.clone();
        self.owned(candidate, leaf)?.start(Some(&episode), rules)
    }

    pub fn reconcile_leaf(&mut self, args: &J, outcome: &J) -> Checked<()> {
        let (candidate, leaf) = (arg(args, "candidate")?, arg(args, "leaf")?);
        let seen = Observation::read(outcome, candidate, leaf)?;
        let item = self.owned(candidate, leaf)?;
        let operation = &item.binding.as_ref().ok_or(Fault::Invalid)?.operation_id;
        must(item.outcome == Outcome::Uncertain)?;
        must(*operation == seen.proof.operation_id && item.effect_digest == seen.effect_digest)?;
        item.outcome = seen.outcome;
        item.proof = Some(seen.proof.clone());
        let last = item.attempt_history.last_mut().ok_or(Fault::Invalid)?;
        (last.attempt, last.outcome, last.proof) = (item.attempts, seen.outcome, Some(seen.proof));
        Ok(())
    }

    pub fn attest_precommit(&mut self, input_revision: i64, rules: &Rules) -> Checked<()> {
        must(input_revision == self.current() && self.latest().recoverable())?;
        must(self.precommits.len() < rules.limits.attestations)?;
        for candidate in &self.candidates {
            let decision = candidate.disposition.as_ref().ok_or(Fault::Invalid)?;
            must(decision.input_revision == input_revision)?;
            must(!rules.routed(&decision.value)? || candidate.leaves.iter().all(|leaf| leaf.binding.is_some()))?;
        }
        let candidates = J::Arr(self.candidates.iter().map(Candidate::json).collect());
        let attested = (input_revision, hash("exomem-episode-precommit-v1", [J::Int(input_revision), candidates]));
        self.precommits.push(attested.clone());
        self.current_precommit = Some(attested);
        self.pending = self.pending(rules)?;
        Ok(())
    }

    pub fn attest_postcommit(&mut self, input_revision: i64, leaf_ids: &J, rules: &Rules) -> Checked<()> {
        must(input_revision == self.current() && self.current_precommit.is_some())?;
        let mut attested = BTreeSet::new();
        for id in items(Some(leaf_ids))? {
            let J::Str(id) = id else { return invalid() };
            must(attested.insert(id.clone()))?;
        }
        let committed: Vec<&Leaf> = self.leaves().filter(|leaf| leaf.outcome == Outcome::Committed).collect();
        must(attested == committed.iter().map(|leaf| leaf.id.clone()).collect())?;
        must(self.postcommits.len() < rules.limits.attestations)?;
        let filled = |digest: &Option<String>| digest.as_ref().is_some_and(|digest| !digest.is_empty());
        let proven = |proof: &Proof| filled(&proof.result_digest) && filled(&proof.readback_digest);
        must(committed.iter().all(|leaf| leaf.proof.as_ref().is_some_and(proven)))?;
        let pending = self.pending(rules)?;
        self.complete = pending.is_empty();
        if self.complete {
            self.covered_through = Some(input_revision);
        }
        self.reviewed_through = Some(input_revision);
        self.pending = pending.clone();
        self.postcommits.push(Postcommit { input_revision, leaf_ids: attested.into_iter().collect(), pending });
        Ok(())
    }

    pub fn leaves(&self) -> impl Iterator<Item = &Leaf> {
        self.candidates.iter().flat_map(|candidate| &candidate.leaves)
    }

    /// The state as Python holds it. Its size is bounded, and an attestation takes the hash of its candidates.
    pub fn json(&self) -> J {
        let attested = |(input_revision, snapshot): &(i64, String)| {
            J::obj([("input_revision", J::Int(*input_revision)), ("snapshot", J::str(snapshot))])
        };
        let revision = |(at, evidence): (usize, &Evidence)| {
            J::obj([
                ("revision", J::Int(at as i64 + 1)),
                ("evidence", evidence.json()),
                ("recovery", J::str(recovery(evidence.recoverable()))),
            ])
        };
        let postcommit = |review: &Postcommit| {
            J::obj([
                ("input_revision", J::Int(review.input_revision)),
                ("leaf_ids", strings(&review.leaf_ids)),
                ("pending", strings(&review.pending)),
            ])
        };
        J::obj([
            ("version", J::Int(1)),
            ("episode_id", J::str(&self.episode_id)),
            ("input_revisions", J::Arr(self.inputs.iter().enumerate().map(revision).collect())),
            ("candidates", J::Arr(self.candidates.iter().map(Candidate::json).collect())),
            ("precommit_attestations", J::Arr(self.precommits.iter().map(attested).collect())),
            ("postcommit_attestations", J::Arr(self.postcommits.iter().map(postcommit).collect())),
            ("current_precommit", self.current_precommit.as_ref().map_or(J::Null, attested)),
            ("reviewed_through_input_revision", number(self.reviewed_through)),
            ("covered_through_input_revision", number(self.covered_through)),
            ("pending_leaf_ids", strings(&self.pending)),
            ("complete", J::Bool(self.complete)),
        ])
    }
}

/// An argument of an event. The caller has checked that the event has each argument of its action and no other.
pub fn arg<'a>(args: &'a J, name: &str) -> Checked<&'a J> {
    args.get(name).ok_or(Fault::Invalid)
}

impl Rules {
    /// Whether a candidate with this disposition is to be carried out.
    pub fn routed(&self, disposition: &str) -> Checked<bool> {
        self.dispositions.get(disposition).map(|known| known.routed).ok_or(Fault::Invalid)
    }

    fn route(&self, name: &str) -> Checked<&Route> {
        self.routes.get(name).ok_or(Fault::Invalid)
    }

    /// `episode_model._proposal`.
    fn proposal(&self, raw: &J, candidate: &str) -> Checked<(Proposal, Vec<Leaf>)> {
        shaped(raw, &["route", "evidence", "alternatives", "reason", "leaves"], &["target", "title"])?;
        let Some(J::Str(name)) = raw.get("route") else { return invalid() };
        let route = self.route(name)?;
        let evidence = arg(raw, "evidence")?;
        must(matches!(evidence, J::Str(text) if self.completeness.contains(text)))?;
        must(given(raw, "target").is_some() || given(raw, "title").is_some())?;
        let alternatives = items(raw.get("alternatives"))?;
        must(alternatives.len() <= ALTERNATIVES)?;
        for item in alternatives {
            shaped(item, &["target", "scope", "version"], &[])?;
            for (_, value) in fields(item)? {
                text(Some(value), TEXT_CHARS)?;
            }
        }
        let spelled: Vec<String> = alternatives.iter().map(J::canonical).collect();
        must(spelled.is_sorted())?;
        let given_leaves = items(raw.get("leaves"))?;
        must(given_leaves.len() <= LEAVES)?;
        must(!route.no_effect || given_leaves.is_empty())?;
        must(route.no_effect || route.optional_leaf || !given_leaves.is_empty())?;
        let mut leaves = given_leaves.iter().map(|leaf| self.leaf(leaf, candidate)).collect::<Checked<Vec<_>>>()?;
        leaves.sort_by(|left, right| left.id.cmp(&right.id));
        must(leaves.iter().all(|leaf| route.kinds.contains(&leaf.kind)))?;
        must(leaves.windows(2).all(|pair| pair[0].id != pair[1].id))?;
        must(leaves.iter().map(|leaf| &leaf.effect_digest).collect::<BTreeSet<_>>().len() == leaves.len())?;
        let mut whole = vec![
            ("route", J::str(name)),
            ("alternatives", J::Arr(alternatives.to_vec())),
            ("evidence", evidence.clone()),
            ("reason", J::str(text(raw.get("reason"), REASON_CHARS)?)),
        ];
        for (key, most) in [("target", TEXT_CHARS), ("title", TITLE_CHARS)] {
            if let Some(value) = given(raw, key) {
                whole.push((key, J::str(text(Some(value), most)?)));
            }
        }
        Ok((Proposal { route: name.clone(), whole: J::obj(whole) }, leaves))
    }

    /// `episode_model._leaf`.
    fn leaf(&self, raw: &J, candidate: &str) -> Checked<Leaf> {
        shaped(raw, &["leaf_key", "effect_revision", "kind", "args"], &["support", "source_intent"])?;
        let effect_revision = whole(raw.get("effect_revision"))?;
        must(effect_revision >= 1)?;
        let Some(J::Str(kind)) = raw.get("kind") else { return invalid() };
        let args = self.args(kind, arg(raw, "args")?)?;
        let whole_plan = PlanStep { id: "leaf".to_owned(), kind: kind.clone(), args: args.clone() };
        let whole_plan = Plan { title: "episode leaf".to_owned(), step: whole_plan };
        must(J::obj(whole_plan.json()).canonical().len() <= self.limits.plan_bytes)?;
        let key = text(raw.get("leaf_key"), KEY_CHARS)?;
        if given(raw, "source_intent").is_some() {
            must(self.steps.get(kind).is_some_and(|step| step.planning))?;
            return Err(Fault::Unported);
        }
        let support = given(raw, "support");
        if let Some(support) = support {
            let revisions = ["binding_input_revision", "reviewed_input_revision"];
            shaped(support, &[revisions[0], revisions[1], "material_key", "representation"], &[])?;
            must(matches!(support.get("representation"), Some(J::Str(text)) if self.representations.contains(text)))?;
            for field in revisions {
                must(whole(support.get(field))? >= 1)?;
            }
            text(support.get("material_key"), KEY_CHARS)?;
        }
        Ok(Leaf {
            support: support.cloned(),
            id: leaf_id(candidate, key),
            key: key.to_owned(),
            effect_revision,
            kind: kind.clone(),
            effect_digest: effect(kind, &args),
            args,
            binding: None,
            outcome: Outcome::Pending,
            attempts: 0,
            attempt_history: Vec::new(),
            proof: None,
            history: Vec::new(),
            invocation_id: None,
        })
    }
}

impl Leaf {
    /// Take over what the leaf `old` of the same id went through (`revise_proposal`).
    fn follow(&mut self, old: &Leaf, rules: &Rules) -> Checked<()> {
        let supported_anew = old.support != self.support;
        must(old.attempts == 0 || !supported_anew)?;
        if old.effect_digest != self.effect_digest {
            must(!old.history.iter().any(|past| past.attempts > 0 && past.effect_digest == self.effect_digest))?;
            must(Some(self.effect_revision) == old.effect_revision.checked_add(1))?;
            must(old.outcome != Outcome::Committed && old.history.len() < rules.limits.effect_history)?;
            self.history = old.history.clone();
            self.history.push(Past {
                support: old.support.clone(),
                effect_revision: old.effect_revision,
                effect_digest: old.effect_digest.clone(),
                binding: old.binding.clone(),
                outcome: old.outcome,
                attempts: old.attempts,
                attempt_history: old.attempt_history.clone(),
                proof: old.proof.clone(),
                invocation_id: old.invocation_id.clone(),
            });
            return Ok(());
        }
        must(self.effect_revision == old.effect_revision)?;
        *self = Leaf { support: self.support.take(), ..old.clone() };
        if old.attempts == 0 && supported_anew {
            self.binding = None;
        }
        Ok(())
    }

    /// `_binding`: the plan is the one that the ids name, and its step is this leaf's effect.
    pub fn bound(&self, args: &J, sealed: &J, rules: &Rules) -> Checked<Binding> {
        let sealed = rules.sealed(sealed)?;
        let step = &sealed.plan.step;
        must(args.get("plan_id") == Some(&J::str(&sealed.id)))?;
        must(args.get("plan_fingerprint") == Some(&J::str(&sealed.fingerprint)))?;
        let Some(J::Str(run_id)) = args.get("run_id") else { return invalid() };
        let day = run_id.strip_prefix("cur-").and_then(|rest| rest.strip_suffix(&sealed.id[..12]));
        let day = day.and_then(|day| day.strip_suffix('-')).ok_or(Fault::Invalid)?;
        must(day.len() == 8 && day.bytes().all(|byte| byte.is_ascii_digit()))?;
        must(whole(args.get("ordinal"))? == 0)?;
        must(step.kind == self.kind && effect(&step.kind, &step.args) == self.effect_digest)?;
        // No leaf with an intent is ported, and Python compares the two.
        must(sealed.prepared("source_intent")?.is_none())?;
        let support = match sealed.prepared("episode")? {
            None => None,
            Some(episode) => fields(episode).map(|_| given(episode, "support"))?,
        };
        must(support == self.support.as_ref())?;
        Ok(Binding {
            run_id: run_id.clone(),
            operation_id: operation_id(&sealed.id, 0, &step.id),
            step_id: step.id.clone(),
            preimage_digest: sealed.preimage()?,
            plan_id: sealed.id,
            plan_fingerprint: sealed.fingerprint,
            ordinal: 0,
        })
    }

    /// `_start_bound_attempt`, and what `mark_curation_invocation` adds to it for `episode`.
    fn start(&mut self, episode: Option<&str>, rules: &Rules) -> Checked<()> {
        let binding = self.binding.as_ref().ok_or(Fault::Invalid)?;
        must(matches!(self.outcome, Outcome::Pending | Outcome::ProvenUncommitted))?;
        must(self.attempts < rules.limits.attempts)?;
        self.attempts += 1;
        let invocation = episode.map(|episode| {
            let named = [episode, &self.id, &self.effect_digest, &binding.operation_id];
            let named = named.into_iter().map(J::str).chain([J::Int(self.attempts)]);
            hash("exomem-episode-invocation-v1", named)
        });
        (self.outcome, self.proof) = (Outcome::Uncertain, None);
        if invocation.is_some() {
            self.invocation_id.clone_from(&invocation);
        }
        let started = Attempt { attempt: self.attempts, outcome: self.outcome, proof: None, invocation_id: invocation };
        self.attempt_history.push(started);
        Ok(())
    }

    fn json(&self) -> J {
        let mut entries = vec![
            ("leaf_id", J::str(&self.id)),
            ("leaf_key", J::str(&self.key)),
            ("effect_revision", J::Int(self.effect_revision)),
            ("kind", J::str(&self.kind)),
            ("args", self.args.clone()),
            ("effect_digest", J::str(&self.effect_digest)),
            ("effect_history", J::Arr(self.history.iter().map(Past::json).collect())),
        ];
        entries.extend(ended(&self.binding, self.outcome, self.attempts, &self.attempt_history, &self.proof));
        entries.extend(held(&self.support, &self.invocation_id));
        J::obj(entries)
    }
}

/// The fields that a leaf and an effect of its past share.
fn ended<'a>(
    binding: &Option<Binding>, outcome: Outcome, attempts: i64, history: &[Attempt], proof: &Option<Proof>,
) -> [(&'a str, J); 5] {
    [
        ("binding", binding.as_ref().map_or(J::Null, Binding::json)),
        ("outcome", J::str(outcome.as_str())),
        ("attempts", J::Int(attempts)),
        ("attempt_history", J::Arr(history.iter().map(Attempt::json).collect())),
        ("outcome_proof", proof.as_ref().map_or(J::Null, Proof::json)),
    ]
}

/// The fields that only some leaves have.
fn held<'a>(support: &Option<J>, invocation: &Option<String>) -> impl Iterator<Item = (&'a str, J)> {
    let support = support.clone().map(|support| ("support", support));
    support.into_iter().chain(invocation.as_ref().map(|invocation| ("invocation_id", J::str(invocation))))
}

impl Past {
    fn json(&self) -> J {
        let mut entries = vec![
            ("effect_revision", J::Int(self.effect_revision)),
            ("effect_digest", J::str(&self.effect_digest)),
        ];
        entries.extend(ended(&self.binding, self.outcome, self.attempts, &self.attempt_history, &self.proof));
        entries.extend(held(&self.support, &self.invocation_id));
        J::obj(entries)
    }
}

impl Attempt {
    fn json(&self) -> J {
        let mut entries = vec![
            ("attempt", J::Int(self.attempt)),
            ("outcome", J::str(self.outcome.as_str())),
            ("outcome_proof", self.proof.as_ref().map_or(J::Null, Proof::json)),
        ];
        entries.extend(held(&None, &self.invocation_id));
        J::obj(entries)
    }
}

impl Binding {
    fn json(&self) -> J {
        J::obj([
            ("run_id", J::str(&self.run_id)),
            ("plan_id", J::str(&self.plan_id)),
            ("plan_fingerprint", J::str(&self.plan_fingerprint)),
            ("ordinal", J::Int(self.ordinal)),
            ("step_id", J::str(&self.step_id)),
            ("operation_id", J::str(&self.operation_id)),
            ("preimage_digest", J::str(&self.preimage_digest)),
        ])
    }

    /// The arguments of the event that bound the leaf.
    pub fn args(&self) -> J {
        J::obj([
            ("run_id", J::str(&self.run_id)),
            ("plan_id", J::str(&self.plan_id)),
            ("plan_fingerprint", J::str(&self.plan_fingerprint)),
            ("ordinal", J::Int(self.ordinal)),
        ])
    }
}

impl Proof {
    fn json(&self) -> J {
        J::obj([
            ("receipt_digest", J::str(&self.receipt_digest)),
            ("result_digest", optional(&self.result_digest)),
            ("readback_digest", optional(&self.readback_digest)),
            ("operation_id", J::str(&self.operation_id)),
        ])
    }
}

impl Candidate {
    fn json(&self) -> J {
        let disposition = self.disposition.as_ref().map_or(J::Null, |decision| {
            J::obj([
                ("value", J::str(&decision.value)),
                ("reason", J::str(&decision.reason)),
                ("input_revision", J::Int(decision.input_revision)),
            ])
        });
        J::obj([
            ("candidate_id", J::str(&self.id)),
            ("candidate_key", J::str(&self.key)),
            ("proposal_revision", J::Int(self.proposal_revision)),
            ("proposal", self.proposal.as_ref().map_or(J::Null, |proposal| proposal.whole.clone())),
            ("disposition", disposition),
            ("leaves", J::Arr(self.leaves.iter().map(Leaf::json).collect())),
        ])
    }
}

impl Observation {
    /// The outcome of an event, which must be of the leaf that the event names.
    fn read(raw: &J, candidate: &J, leaf: &J) -> Checked<Observation> {
        let required = ["candidate_id", "leaf_id", "operation_id", "effect_digest", "outcome", "receipt_digest"];
        shaped(raw, &required, &["result_digest", "readback_digest"])?;
        must(raw.get("candidate_id") == Some(candidate) && raw.get("leaf_id") == Some(leaf))?;
        let outcome = match raw.get("outcome") {
            Some(J::Str(outcome)) if outcome == Outcome::Committed.as_str() => Outcome::Committed,
            Some(J::Str(outcome)) if outcome == Outcome::ProvenUncommitted.as_str() => Outcome::ProvenUncommitted,
            _ => return invalid(),
        };
        // Python checks these two for a commit alone, and keeps whatever stands there for the other outcome.
        let proof = |field| match given(raw, field) {
            None if outcome == Outcome::Committed => invalid(),
            None => Ok(None),
            Some(value) => hash64(Some(value)).map(|digest| Some(digest.to_owned())).map_err(|_| Fault::Unported),
        };
        let named = |field| match raw.get(field) {
            Some(J::Str(text)) => Ok(text.clone()),
            _ => invalid(),
        };
        Ok(Observation {
            effect_digest: named("effect_digest")?,
            outcome,
            proof: Proof {
                receipt_digest: hash64(raw.get("receipt_digest"))?.to_owned(),
                result_digest: proof("result_digest")?,
                readback_digest: proof("readback_digest")?,
                operation_id: named("operation_id")?,
            },
        })
    }
}

/// A sealed plan of one step, with the ids that its content gives.
pub struct Sealed {
    pub plan: Plan,
    pub id: String,
    pub fingerprint: String,
    pub manifest: Vec<J>,
    /// Whether the plan carries the mark of a run that an episode started.
    pub marked: bool,
}

impl Rules {
    pub fn sealed(&self, raw: &J) -> Checked<Sealed> {
        let (forward, mark) = (["version", "title", "steps"], "episode_invocation_version");
        // Python keeps the other fields of a sealed plan out of its ids. No plan of an episode has one.
        shaped(raw, &["version", "title", "steps", "binding_manifest", "registry_ids"], &[mark])
            .map_err(|_| Fault::Unported)?;
        let bare = fields(raw)?.iter().filter(|(key, _)| forward.contains(&key.as_str())).cloned().collect();
        let plan = self.plan(&J::Obj(bare))?;
        let manifest = items(raw.get("binding_manifest"))?.to_vec();
        must(manifest.iter().all(|item| fields(item).is_ok()))?;
        let registries = arg(raw, "registry_ids")?.clone();
        must(fields(&registries)?.iter().all(|(_, value)| matches!(value, J::Str(_))))?;
        let mut whole_plan = plan.json();
        if let Some(marker) = raw.get(mark) {
            must(whole(Some(marker))? == 1)?;
            whole_plan.push((mark, J::Int(1)));
        }
        let fingerprint = digest(&J::obj([
            ("plan", J::obj(whole_plan.clone())),
            ("binding_manifest", J::Arr(manifest.clone())),
            ("registry_ids", registries.clone()),
        ]));
        whole_plan.extend([("binding_manifest", J::Arr(manifest.clone())), ("registry_ids", registries)]);
        let id = digest(&J::obj(whole_plan));
        Ok(Sealed { plan, id, fingerprint, manifest, marked: raw.get(mark).is_some() })
    }
}

impl Sealed {
    /// A field of what the step was prepared with, when it is there and not null.
    pub fn prepared(&self, field: &str) -> Checked<Option<&J>> {
        match self.manifest.first().and_then(|item| item.get("prepared")) {
            None => Ok(None),
            Some(prepared) => fields(prepared).map(|_| given(prepared, field)),
        }
    }

    /// `_preimage`: what the vault held when the plan was prepared.
    fn preimage(&self) -> Checked<String> {
        let part = |item: &J, field: &str| item.get(field).cloned().unwrap_or(J::Null);
        let read = |item: &J| J::Arr(["path", "before_hash", "effect_before"].map(|field| part(item, field)).to_vec());
        Ok(hash("exomem-episode-preimage-v1", [J::Arr(self.manifest.iter().map(read).collect())]))
    }
}
