//! What a call of `connections.create_entity` asks for, in the spelling that Python would store (`link._validate`,
//! `_validate_field_values`, `_clean_tags`, `_clean_aliases`).

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::Value as Json;

use super::super::args::{clean_tags, has_plain_lines, is_plain};
use super::super::links::repr;
use super::super::rules::{New, Rules};
use super::super::{back, require};
use super::{Kind, State};
use crate::derive::unicode::strip;
use crate::derive::units::calendar_date;
use crate::edge::text::hub::Value;
use crate::edge::text::recap::scalar;
use crate::protocol::Reason::ArgsUnported;
use crate::save::Refusal;

/// The operation of the public tool that this engine takes.
pub const ASKED: &str = "connections.create_entity";
/// The one outcome that a decision on a shared name may have (`link.IDENTITY_DECISION_OUTCOMES`).
const DISTINCT: &str = "distinct";
/// How long a name of a type is at most in an answer (`vocabulary_resolution.valid_public_resolution`).
const MAX_NAME: usize = 256;

/// A call as the public tool spells it (`public_surface.spelled`). A field that this engine does not know, such as
/// `registry_scope` and `ref`, gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wire {
    operation: String,
    arguments: Arguments,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    entity_type: String,
    name: String,
    summary: String,
    slug: Option<String>,
    why_in_kb: Option<String>,
    tags: Option<Vec<String>>,
    aliases: Option<Vec<String>>,
    connections: Option<Vec<String>>,
    relations: Option<Vec<Relation>>,
    identity_decision: Option<Decision>,
    /// What the type may allow, by the names of its fields.
    affiliation: Option<String>,
    relationship: Option<String>,
    domain: Option<String>,
    language: Option<String>,
    repo: Option<String>,
    license: Option<String>,
    used_in: Option<Vec<String>>,
    decided: Option<String>,
    project: Option<String>,
    decision_status: Option<String>,
}

#[derive(Clone, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Relation {
    pub kind: String,
    pub target: String,
}

/// The caller's word that the new Entity is another thing than each page that has the name already.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Decision {
    pub outcome: String,
    pub candidate_fingerprint: String,
}

/// A new Entity, before it has a place.
pub struct Call<'a> {
    /// The type as the caller names it, and as the registry does.
    pub requested: String,
    pub kind: (&'a str, &'a Kind),
    pub name: String,
    pub slug: Option<String>,
    pub summary: String,
    pub why: Option<String>,
    pub tags: Vec<String>,
    pub aliases: Vec<String>,
    pub fields: Vec<(String, Value)>,
    pub connections: Vec<String>,
    pub relations: Vec<Relation>,
    pub decision: Option<Decision>,
}

impl Call<'_> {
    /// The value of a field that the type allows and that has one.
    pub fn field(&self, name: &str) -> Option<&str> {
        self.fields.iter().find(|(field, _)| field == name).and_then(|(_, value)| match value {
            Value::Text(text) => Some(text.as_str()),
            Value::List(_) => None,
        })
    }
}

pub fn read<'a>(args: &Json, rules: &Rules, new: &New, state: &'a State) -> Result<Call<'a>, Refusal> {
    let wire = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?;
    require(wire.operation == ASKED, ArgsUnported)?;
    let given = wire.arguments;
    let kind = state.find.resolve(&given.entity_type)?.ok_or_else(|| back(ArgsUnported))?;
    let kind = state.types.get_key_value(&kind.id).ok_or_else(|| back(ArgsUnported))?;
    require(!strip(&given.entity_type).is_empty() && given.entity_type.chars().count() <= MAX_NAME, ArgsUnported)?;
    require(is_plain(&given.entity_type, rules), ArgsUnported)?;

    // Python words its warning about the file name from the name with its blanks.
    require(strip(&given.name) == given.name, ArgsUnported)?;
    let name = given.name;
    for text in [&name, &given.summary].into_iter().chain(&given.why_in_kb) {
        require(is_plain(text, rules) && has_plain_lines(text), ArgsUnported)?;
    }
    require(!name.is_empty() && !strip(&given.summary).is_empty(), ArgsUnported)?;
    // A line of the log or of the index would hold the link of such a name, and Python writes a link anew.
    require(is_line(&name) && !name.contains("[[") && repr(&name).is_ok(), ArgsUnported)?;
    require(given.slug.as_deref().is_none_or(|slug| is_slug(slug, new.names.max_chars)), ArgsUnported)?;

    let tags = clean_tags(given.tags.unwrap_or_default(), rules)?;
    // The log has Python's own spelling of the list.
    require(tags.iter().all(|tag| is_line(tag) && repr(tag).is_ok()), ArgsUnported)?;
    let mut values: BTreeMap<&str, Value> = BTreeMap::new();
    let one = [
        ("affiliation", given.affiliation),
        ("relationship", given.relationship),
        ("domain", given.domain),
        ("language", given.language),
        ("repo", given.repo),
        ("license", given.license),
        ("decided", given.decided),
        ("project", given.project),
        ("decision_status", given.decision_status),
    ];
    values.extend(one.into_iter().filter_map(|(field, value)| Some((field, Value::Text(value?)))));
    values.extend(given.used_in.map(|items| ("used_in", Value::List(items))));
    let mut fields = Vec::new();
    // Python passes over a value that the type does not allow.
    for (field, allowed) in &kind.1.fields {
        let Some(value) = values.remove(field.as_str()) else { continue };
        let items = match &value {
            Value::Text(text) => std::slice::from_ref(text),
            Value::List(items) => items.as_slice(),
        };
        require(allowed.as_ref().is_none_or(|allowed| items.iter().all(|item| allowed.contains(item))), ArgsUnported)?;
        require(items.iter().all(|item| is_plain(item, rules) && is_line(item)), ArgsUnported)?;
        let is_written = match &value {
            // Python leaves an empty value out. It writes another one without quotes where they would change nothing: this
            // engine takes the texts of which that is sure (`link._entity_value`).
            Value::Text(text) if text.is_empty() => continue,
            Value::Text(text) => scalar(text).as_ref() == Some(text) || is_day(text),
            Value::List(items) if items.is_empty() => continue,
            Value::List(_) => true,
        };
        require(is_written, ArgsUnported)?;
        fields.push((field.clone(), value));
    }
    let call = Call {
        requested: given.entity_type,
        kind: (kind.0, kind.1),
        name,
        slug: given.slug,
        summary: given.summary,
        why: given.why_in_kb,
        tags,
        aliases: given.aliases.unwrap_or_default(),
        fields,
        connections: given.connections.unwrap_or_default(),
        relations: given.relations.unwrap_or_default(),
        decision: given.identity_decision,
    };
    require(call.field("project").is_none_or(|project| new.projects.contains(project)), ArgsUnported)?;
    require(call.decision.as_ref().is_none_or(Decision::is_sound), ArgsUnported)?;
    Ok(call)
}

impl Decision {
    /// `link._identity_decision`.
    fn is_sound(&self) -> bool {
        let print = &self.candidate_fingerprint;
        self.outcome == DISTINCT && print.len() == 64 && print.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }
}

/// Whether a value stands on one line of a page.
fn is_line(text: &str) -> bool {
    has_plain_lines(text) && !text.contains('\n')
}

fn is_day(text: &str) -> bool {
    calendar_date(Some(text)).is_some_and(|day| day.iso() == text)
}

/// `vault._EXPLICIT_SLUG_PATTERN`, within the most characters of a file name.
fn is_slug(slug: &str, most: usize) -> bool {
    let is_word = |word: &str| !word.is_empty() && word.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit());
    slug.len() <= most && slug.split('-').all(is_word)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_slug_is_words_of_small_letters_and_digits() {
        assert!(["quay", "quay-2", "7-bells"].iter().all(|slug| is_slug(slug, 10)));
        for slug in ["", "-quay", "quay-", "quay--2", "Quay", "quay 2", "kai\u{308}", "a-long-quay"] {
            assert!(!is_slug(slug, 10), "{slug}");
        }
    }

    #[test]
    fn a_day_is_written_as_the_calendar_does() {
        assert!(is_day("2026-03-10"));
        assert!(!["2026-3-10", "2026-02-30", "20260310", ""].iter().any(|day| is_day(day)));
    }

    #[test]
    fn a_decision_names_its_outcome_and_a_whole_fingerprint() {
        let sound = |outcome: &str, print: String| {
            Decision { outcome: outcome.to_owned(), candidate_fingerprint: print }.is_sound()
        };
        assert!(sound("distinct", "0a".repeat(32)));
        assert!(!sound("same", "0a".repeat(32)));
        assert!(!sound("distinct", "0A".repeat(32)));
        assert!(!sound("distinct", "0a".repeat(31)));
    }
}
