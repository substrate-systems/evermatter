//! What a call of `add_observation` or of `create_note` asks for, in the spelling that Python would store.
//!
//! A value that Python refuses, corrects with a word to the caller or moves elsewhere on the page gives the call back.

use std::collections::BTreeSet;

use serde::Deserialize;
use serde_json::Value;

use super::review::Previewed;
use super::rules::{Bound, New, NewType, Partition, Projects, Rules};
use super::typed::{self, Typed};
use super::{back, require};
use crate::derive::inputs::Inputs;
use crate::derive::unicode::{casefold, is_space, lower, nfkc, strip};
use crate::derive::{carriers, text, units};
use crate::protocol::Reason::{ArgsUnported, PageUnported, VaultLayout};
use crate::save::Refusal;

/// The public tool's arguments (`public_tools.AddObservation`). A field that this engine does not know gives the call
/// back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Wire {
    note: String,
    category: Labels,
    text: String,
    tags: Option<Vec<String>>,
    context: Option<String>,
    links: Option<Vec<WireLink>>,
    kind: Option<String>,
    verdict: Option<String>,
    anchor: Option<String>,
    as_of: Option<String>,
    until: Option<String>,
    check_by: Option<String>,
    unlinked_reason: Option<String>,
    review: Option<String>,
    preview: Option<bool>,
    /// How long the reply is. The door makes the reply from the stored terminal.
    #[serde(rename = "detail")]
    _detail: Option<Detail>,
}

#[derive(Deserialize)]
#[serde(untagged)]
pub enum Labels {
    One(String),
    Many(Vec<String>),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WireLink {
    relation: String,
    page: String,
}

pub(super) use crate::save::wire::Detail;

/// One new unit, before it has a place.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Observation {
    /// The kind of a unit with a heading of its own, or None for one line.
    pub kind: Option<String>,
    pub categories: Vec<String>,
    pub content: String,
    pub tags: Vec<String>,
    pub context: Option<String>,
    pub verdict: Option<String>,
    pub check_by: Option<String>,
    pub as_of: Option<String>,
    pub until: Option<String>,
}

pub struct Call {
    pub note: String,
    pub observation: Observation,
    /// How many dates gave the unit its kind, because the caller named none.
    pub dates: usize,
    /// The name that the caller chose for the unit.
    pub anchor: Option<String>,
    /// The label and the target of each relation of the unit, in the caller's order and without repeats.
    pub links: Vec<(String, String)>,
    /// Why the note has no relation (`unlinked_reason`).
    pub reason: Option<String>,
    pub review: Option<Previewed>,
}

/// `relation_review._MAX_REASON_POINTS`.
const MAX_REASON_POINTS: usize = 2_000;
/// `relation_review._MAX_REASON_BYTES`.
const MAX_REASON_BYTES: usize = 8_192;

pub fn read(args: &Value, inputs: &Inputs, rules: &Rules) -> Result<Call, Refusal> {
    let wire = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?;
    require(wire.preview != Some(true), ArgsUnported)?; // it commits nothing
    let categories = categories(wire.category, inputs)?;
    let (content, context) = words(&wire.text, wire.context, rules)?;
    let is_kindless = wire.kind.is_none();
    let mut kind = kind(wire.kind, inputs, rules)?;
    let (as_of, until) = days(wire.as_of, wire.until)?;
    let (verdict, check_by) = (verdict(wire.verdict, inputs)?, day(wire.check_by)?);
    let mut dates = 0;
    if is_kindless && verdict.is_none() && check_by.is_none() {
        dates = [&as_of, &until].into_iter().flatten().count();
    }
    if dates > 0 {
        // A line holds no dates. The registry says which kind does when the caller names none.
        kind = Some(rules.dated_kind.clone().ok_or_else(|| back(ArgsUnported))?);
    }
    let observation = Observation {
        categories,
        content,
        tags: tags(wire.tags.unwrap_or_default())?,
        context,
        verdict,
        check_by,
        as_of,
        until,
        kind,
    };
    if observation.kind.is_none() {
        let dated = [&observation.verdict, &observation.check_by, &observation.as_of, &observation.until];
        require(dated.iter().all(|value| value.is_none()), ArgsUnported)?;
        require(text::lines(&observation.content).len() == 1, ArgsUnported)?;
    }
    let links = links(wire.links.unwrap_or_default())?;
    let reason = reason(wire.unlinked_reason)?;
    let review = wire.review.map(Previewed::read).transpose()?;
    Ok(Call { note: wire.note, observation, dates, anchor: named(wire.anchor)?, links, reason, review })
}

/// The text of a unit, and its context.
pub fn words(text: &str, context: Option<String>, rules: &Rules) -> Result<(String, Option<String>), Refusal> {
    let content = strip(text).to_owned();
    let context = named(context)?;
    for text in context.iter().chain([&content]) {
        require(is_plain(text, rules) && !text.is_empty(), ArgsUnported)?;
    }
    Ok((content, context))
}

/// The public tool's arguments (`public_tools.CreateNote`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct WireNote {
    title: String,
    content: String,
    #[serde(rename = "type")]
    note_type: Option<String>,
    project: Option<String>,
    projects: Option<Vec<String>>,
    sources: Option<Vec<String>>,
    tags: Option<Vec<String>>,
    unlinked_reason: Option<String>,
    suggest_links: Option<bool>,
    preview: Option<bool>,
    domain: Option<String>,
    fields: Option<serde_json::Map<String, Value>>,
    sensitivity: Option<Vec<String>>,
    /// These ask for a word of the vocabulary or an earlier preview.
    #[serde(rename = "vocabulary_decision")]
    vocabulary: Option<VocabularyDecision>,
    #[serde(rename = "review")]
    review: Option<String>,
    #[serde(rename = "detail")]
    _detail: Option<Detail>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(dead_code)] // A decision for the vocabulary is applied by Python.
struct VocabularyDecision {
    evidence_fingerprint: String,
    outcome: VocabularyOutcome,
    canonical: Option<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum VocabularyOutcome {
    Reuse,
    Create,
    Defer,
}

/// A new note, before it has a place.
pub struct NewCall<'a> {
    /// The type as the registry spells it.
    pub key: &'a str,
    pub made: &'a NewType,
    /// The folder of the note, and how the index of the notes names it below the one of its type.
    pub folder: (&'a str, Option<&'a str>),
    pub title: String,
    pub content: String,
    /// The one project of a type that has one, or the list of a type that has a list.
    pub projects: Vec<String>,
    /// What Python tells the caller of a project that it took another way.
    pub warning: Option<String>,
    /// The sources as the call words them.
    pub cited: Vec<String>,
    /// The words that name the pages that the note cites.
    pub sources: Vec<String>,
    pub tags: Vec<String>,
    /// The sensitivity classes that the caller declares.
    pub classes: Vec<String>,
    /// Why the note has no relation (`unlinked_reason`).
    pub reason: Option<String>,
    /// What the call says in `fields` and `domain`.
    pub typed: Typed,
    /// What the save binds of the domain by which it files the page.
    pub bound: Option<Bound<'a>>,
}

pub fn created<'a>(args: &Value, rules: &Rules, new: &'a New) -> Result<NewCall<'a>, Refusal> {
    let wire = WireNote::deserialize(args).map_err(|_| back(ArgsUnported))?;
    require(wire.vocabulary.is_none() && wire.review.is_none(), ArgsUnported)?;
    require(wire.preview != Some(true) && wire.suggest_links != Some(true), ArgsUnported)?;
    let key = wire.note_type.as_deref().unwrap_or(&new.default_type);
    let (key, made) = new.types.get_key_value(key).ok_or_else(|| back(ArgsUnported))?;
    let title = strip(&wire.title).to_owned();
    for text in [&title, &wire.content] {
        require(is_plain(text, rules) && !strip(text).is_empty(), ArgsUnported)?;
    }
    // A line of the log or of the index would hold the link of such a title, and Python writes a link anew.
    require(!title.contains("[["), ArgsUnported)?;
    require(has_plain_lines(&wire.content), ArgsUnported)?;
    let (projects, warning) = projects(key, made, wire.project, wire.projects)?;
    require(projects.iter().all(|project| new.projects.contains(project)), ArgsUnported)?;
    let tags = clean_tags(wire.tags.unwrap_or_default(), rules)?;
    let (cited, mut sources) = (wire.sources.unwrap_or_default(), Vec::new());
    for source in &cited {
        let source = strip(source);
        let inner = source.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).unwrap_or(source);
        let word = strip(inner.split('|').next().unwrap_or_default());
        if !source.is_empty() {
            require(!word.is_empty(), ArgsUnported)?;
            sources.push(word.to_owned());
        }
    }
    let classes = new.classes.new_page(&wire.sensitivity.unwrap_or_default())?;
    let reason = reason(wire.unlinked_reason)?;
    require(reason.as_ref().is_none_or(|reason| is_plain(reason, rules)), ArgsUnported)?;
    let typed = typed::read(wire.fields, wire.domain, made.typed.as_ref(), |text| is_plain(text, rules))?;
    let filed = typed.filed.as_ref().map(|(_, value)| value.as_str());
    let bound = match (&made.domains, made.partition) {
        (Some(domains), Partition::Domain) => filed.and_then(|key| domains.bound(key)),
        _ => None,
    };
    require(bound.is_some() || made.partition != Partition::Domain, ArgsUnported)?;
    let folder = made.folder(&projects, filed).ok_or_else(|| back(VaultLayout))?;
    let content = wire.content;
    Ok(NewCall {
        key,
        made,
        folder,
        title,
        content,
        projects,
        warning,
        cited,
        sources,
        tags,
        classes,
        reason,
        typed,
        bound,
    })
}

/// Whether each line ends as the lines of a page do.
pub fn has_plain_lines(text: &str) -> bool {
    !text.contains(|c| c != '\n' && text::is_line_end(c))
}

/// The projects of a new note, and what Python says of an argument that it takes another way (`note._validate`).
fn projects(
    key: &str,
    made: &NewType,
    one: Option<String>,
    many: Option<Vec<String>>,
) -> Result<(Vec<String>, Option<String>), Refusal> {
    require(!many.as_ref().is_some_and(Vec::is_empty), ArgsUnported)?;
    require(one.is_some() || made.partition != Partition::Project, ArgsUnported)?;
    Ok(match (made.projects, one, many) {
        (_, None, None) => (Vec::new(), None),
        (Some(Projects::Single), Some(one), None) => (vec![one], None),
        (Some(Projects::List), None, Some(many)) => (many, None),
        (Some(Projects::List), Some(one), None) => {
            let told = format!("{key} takes plural `projects`; `project` was applied as projects: [{one}]");
            (vec![one], Some(told))
        }
        // Python also registers the keys that it then ignores, and a new one gives the call back.
        _ => return Err(back(ArgsUnported)),
    })
}

/// `note._clean_tags`.
pub fn clean_tags(written: Vec<String>, rules: &Rules) -> Result<Vec<String>, Refusal> {
    let mut tags = Vec::new();
    for raw in written {
        // The log lists the tags of a new note, and Python writes a link anew there.
        require(is_plain(&raw, rules) && !raw.contains("[["), ArgsUnported)?;
        let tag = lower(strip(&raw)).replace([' ', '_'], "-");
        if !tag.is_empty() && !tags.contains(&tag) {
            tags.push(tag);
        }
    }
    Ok(tags)
}

pub fn reason(written: Option<String>) -> Result<Option<String>, Refusal> {
    let reason = named(written)?;
    let fits = |reason: &String| reason.chars().count() <= MAX_REASON_POINTS && reason.len() <= MAX_REASON_BYTES;
    require(reason.as_ref().is_none_or(fits), ArgsUnported)?;
    Ok(reason)
}

/// Whether an edit may drop units (`retire_units`). Python then says which links lead nowhere
/// (`unit_references.retired_links_report`): the ones of the `text` that the edit leaves are looked for here, and the
/// caller asks `links::may_name_a_unit` for the stored ones.
pub fn retires(units: Option<&[String]>, text: &str) -> Result<bool, Refusal> {
    let Some(units) = units.filter(|units| !units.is_empty()) else { return Ok(false) };
    require(units.iter().all(|unit| !unit.is_empty()), ArgsUnported)?;
    let has_part = |link: &str| link.split("]]").next().is_some_and(|target| target.contains('#'));
    require(!text.split("[[").skip(1).any(has_part), PageUnported)?;
    Ok(true)
}

/// Whether Python stores the text as it is: it takes a secret out, reads an origin comment as attribution, and refuses a
/// new note with a NUL.
pub fn is_plain(text: &str, rules: &Rules) -> bool {
    !text.contains('\0') && !rules.may_hold_a_secret(text) && !carriers::may_carry(text)
}

/// A value that Python counts as absent when it is blank (`_resolve_governed_value` without a unit to keep it from).
fn given(value: Option<String>) -> Option<String> {
    value.filter(|value| !strip(value).is_empty())
}

/// A value without blanks around it. A blank one gives the call back.
pub fn named(value: Option<String>) -> Result<Option<String>, Refusal> {
    let value = value.map(|value| strip(&value).to_owned());
    require(value.as_ref().is_none_or(|value| !value.is_empty()), ArgsUnported)?;
    Ok(value)
}

/// `_canonical_category`: the keys of the categories, the primary one first.
pub fn categories(labels: Labels, inputs: &Inputs) -> Result<Vec<String>, Refusal> {
    let written = match labels {
        Labels::One(label) => label,
        // A comma inside one label would split it into two.
        Labels::Many(labels) if labels.iter().any(|label| label.contains(',')) => return Err(back(ArgsUnported)),
        Labels::Many(labels) => labels.join(", "),
    };
    let read = units::categories(&written, inputs.max_categories).ok_or_else(|| back(ArgsUnported))?;
    Ok(read.into_iter().map(|(_, key)| key).collect())
}

pub fn kind(written: Option<String>, inputs: &Inputs, rules: &Rules) -> Result<Option<String>, Refusal> {
    let Some(written) = named(written)? else { return Ok(None) };
    let label = units::registry_label(&written);
    if label == inputs.compact_kind {
        return Ok(None);
    }
    let kind = rules.kinds.get(&label).ok_or_else(|| back(ArgsUnported))?;
    Ok(Some(kind.clone()))
}

/// `_canonical_tags`.
pub fn tags(written: Vec<String>) -> Result<Vec<String>, Refusal> {
    let mut tags: Vec<String> = Vec::new();
    for raw in written {
        let tag = casefold(&nfkc(strip(&raw)));
        require(units::is_valid_tag(&tag), ArgsUnported)?;
        if !tags.contains(&tag) {
            tags.push(tag);
        }
    }
    Ok(tags)
}

/// One exact calendar day.
pub fn day(written: Option<String>) -> Result<Option<String>, Refusal> {
    let Some(written) = given(written) else { return Ok(None) };
    let day = units::calendar_date(Some(&written)).ok_or_else(|| back(ArgsUnported))?;
    Ok(Some(day.iso()))
}

/// The first and the last day of a claim, in their order.
pub fn days(first: Option<String>, last: Option<String>) -> Result<(Option<String>, Option<String>), Refusal> {
    let (first, last) = (day(first)?, day(last)?);
    require(first.is_none() || last.is_none() || first <= last, ArgsUnported)?;
    Ok((first, last))
}

pub fn verdict(written: Option<String>, inputs: &Inputs) -> Result<Option<String>, Refusal> {
    let known = |verdict: String| {
        let known = inputs.verdicts.get(&casefold(&nfkc(strip(&verdict))));
        known.cloned().ok_or_else(|| back(ArgsUnported))
    };
    given(written).map(known).transpose()
}

/// `_canonical_relations`. Python's token binds a relation as often as the call states it, so a repeated one gives the
/// call back.
pub fn links(written: Vec<WireLink>) -> Result<Vec<(String, String)>, Refusal> {
    let (mut links, mut seen) = (Vec::new(), BTreeSet::new());
    for link in written {
        let link = (units::registry_label(&link.relation), strip(&link.page).to_owned());
        let is_named = !link.0.is_empty() && !link.1.is_empty() && !link.1.contains(|c| is_space(c) && c != ' ');
        require(is_named, ArgsUnported)?;
        require(seen.insert(link.clone()), ArgsUnported)?;
        links.push(link);
    }
    Ok(links)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches an edit whose own text links to a line that it drops, which Python tells the caller.
    #[test]
    fn a_text_that_links_to_a_part_of_a_page_retires_no_unit() {
        let units = ["*".to_owned()];
        for text in ["See [[#^one]].", "See [[Tide log#one|it]].", "[[Tide log]] and [[Tide log#^one"] {
            assert!(retires(Some(&units), text).is_err(), "{text}");
            assert!(matches!([retires(None, text), retires(Some(&[]), text)], [Ok(false), Ok(false)]), "{text}");
        }
        assert!(matches!(retires(Some(&units), "See [[Tide log]] #harbor"), Ok(true)));
        assert!(retires(Some(&[String::new()]), "No link").is_err());
    }
}
