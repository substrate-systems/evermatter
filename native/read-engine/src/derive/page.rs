//! Stage two's page: a reference to what holds a reading, with the facts that only a holder gives it.

use std::collections::BTreeSet;

use super::inputs::{Inputs, Place};
use super::parse::{declared_title, first_heading, Reading};
use super::pyjson::{dumps, UNICODE_COMPACT_SORTED};
use super::temporal;
use super::unicode::{require_assigned, split_space, strip};
use super::value::V;
use super::{Derived, Refusal};
use crate::json::J;
use crate::sha256::hex_digest;

const IDENTITY_KEYS: [&str; 2] = ["exomem_id", "evermatter_id"];
pub const STORED_MEMORY: &str = "exomem://memory/";
pub const MEMORY: &str = "evermatter://memory/";
/// `lexstore.UNDATED`.
pub const UNDATED: &str = "0000-00-00";

pub struct Page<'a> {
    pub path: &'a str,
    pub place: &'a Place,
    pub reading: &'a Reading,
    pub inputs: &'a Inputs,
    pub title: String,
    /// The title that the header gives, or the name of its skill.
    declared: Option<String>,
    pub identity: Identity,
    /// The identity by which its units name the page.
    parent: Identity,
    pub source_hash: String,
    /// The skill whose page this is, by the name its header gives.
    pub skill: Option<String>,
}

/// `NoteIdentity`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Identity {
    pub status: &'static str,
    /// Whether the header has an identity key, with or without a value.
    pub present: bool,
    pub id: Option<String>,
    pub raw: Option<String>,
}

impl<'a> Page<'a> {
    pub fn new(path: &'a str, place: &'a Place, reading: &'a Reading, inputs: &'a Inputs) -> Derived<Page<'a>> {
        require_assigned(inputs.versions.unicode, path)?;
        let fields = &reading.fields;
        if fields.has("part_of") {
            return Err(Refusal("a part of an extraction"));
        }
        let is_captured = fields.get("type").and_then(V::as_str).is_some_and(|name| inputs.note_types.is_captured_source(name));
        if is_captured && fields.has("declared_passages") {
            return Err(Refusal("a page that declares its passages"));
        }
        let skill = place.skill.then(|| skill_name(fields)).flatten().transpose()?;
        let declared = declared_title(fields, place.lane.is_none())?.or_else(|| skill.clone());
        let title = declared.clone().or_else(|| reading.first_heading.clone()).unwrap_or_else(|| title_of_path(path));
        Ok(Page {
            path,
            place,
            reading,
            inputs,
            title,
            declared,
            identity: identity(fields)?,
            parent: identity(reading.stored_fields())?,
            source_hash: hex_digest(reading.stored.as_bytes()),
            skill,
        })
    }

    /// `resolve_display_title` of the whole text: the title with the heading as it stands, attribution and all.
    pub fn title_as_written(&self) -> String {
        let heading = || first_heading(&self.reading.body);
        self.declared.clone().or_else(heading).unwrap_or_else(|| title_of_path(self.path))
    }

    /// A page that recall policy keeps out, or that stands in no searched folder, has no catalogue rows.
    pub fn has_catalogue_rows(&self) -> bool {
        self.place.has_catalogue_rows()
    }

    pub fn field(&self, name: &str) -> Option<&V> {
        self.reading.fields.get(name)
    }

    /// `str(value) if value else None`.
    pub fn text_field(&self, name: &str) -> Derived<Option<String>> {
        V::text_if_truthy(self.field(name))
    }

    /// `ParsedPage.updated`.
    pub fn updated(&self) -> Derived<String> {
        let recorded = ["updated", "captured"].into_iter().filter_map(|key| self.field(key)).find(|v| v.truthy());
        let Some(recorded) = recorded else { return Ok(String::new()) };
        Ok(match temporal::parse(Some(recorded))? {
            Some(moment) => temporal::stamp(&moment),
            None => recorded.text()?,
        })
    }

    /// `SemanticParentIndexState.parent_ref`, as rows store it.
    pub fn stored_parent_ref(&self) -> Option<String> {
        stored_ref(&self.parent)
    }

    pub fn parent_ref(&self) -> Option<String> {
        self.parent.id.as_ref().map(|id| format!("{MEMORY}{id}"))
    }

    /// `semantic_index.parent_generation`.
    pub fn generation(&self) -> String {
        let facts = &self.inputs.generation;
        let payload = J::obj([
            ("schema", J::str(&facts.schema)),
            ("identity", J::Str(self.stored_parent_ref().unwrap_or_else(|| format!("path:{}", self.path)))),
            ("language_registry_hash", J::str(&facts.language_registry)),
            ("parent_source_hash", J::str(&self.source_hash)),
            ("parser_version", J::Int(self.inputs.versions.parser)),
            ("relation_registry_hash", J::str(&facts.relation_registry)),
        ]);
        hex_digest(dumps(&payload, UNICODE_COMPACT_SORTED).as_bytes())
    }

    /// `project_membership.single_project`: the one name that the first field with any gives.
    pub fn single_project(&self) -> Derived<Option<String>> {
        for value in ["project", "projects"].into_iter().filter_map(|key| self.field(key)) {
            let mut names = BTreeSet::new();
            project_names(value, &mut names)?;
            if !names.is_empty() {
                return Ok(names.pop_first().filter(|_| names.is_empty()));
            }
        }
        Ok(None)
    }

    /// `project_membership.page_projects`: the names that `project` and `projects` give.
    pub fn projects(&self) -> Derived<BTreeSet<String>> {
        let mut names = BTreeSet::new();
        for value in ["project", "projects"].into_iter().filter_map(|key| self.field(key)) {
            project_names(value, &mut names)?;
        }
        Ok(names)
    }
}

pub fn stored_ref(identity: &Identity) -> Option<String> {
    identity.id.as_ref().map(|id| format!("{STORED_MEMORY}{id}"))
}

fn project_names(value: &V, names: &mut BTreeSet<String>) -> Derived<()> {
    match value {
        V::Str(name) => {
            names.extend(Some(strip(name)).filter(|name| !name.is_empty()).map(str::to_owned));
        }
        V::Seq(items) => {
            for item in items {
                project_names(item, names)?;
            }
        }
        V::Bool(_) | V::Map(_) => {}
        value if value.truthy() => project_names(&V::Str(value.text()?), names)?,
        _ => {}
    }
    Ok(())
}

/// `vault_skills.recognise(...).name`.
fn skill_name(fields: &V) -> Option<Derived<String>> {
    let (Some(V::Str(name)), Some(V::Str(description))) = (fields.get("name"), fields.get("description")) else {
        return None;
    };
    if strip(description).is_empty() {
        return None;
    }
    if name.contains("[[") {
        return Some(Err(Refusal("a link in a skill's name")));
    }
    Some(split_space(name).collect::<Vec<_>>().join(" ")).filter(|name| !name.is_empty()).map(Ok)
}

/// `PurePosixPath(path).stem`.
pub fn stem(path: &str) -> &str {
    let name = path.rsplit('/').next().unwrap_or(path);
    match name.rfind('.') {
        Some(at) if at > 0 && at + 1 < name.len() => &name[..at],
        _ => name,
    }
}

/// The file's stem with its separators as spaces.
fn title_of_path(path: &str) -> String {
    let title = strip(&stem(path).replace(['-', '_'], " ")).to_owned();
    if title.is_empty() {
        path.to_owned()
    } else {
        title
    }
}

/// `memory_refs.read_identity`.
pub fn identity(fields: &V) -> Derived<Identity> {
    let mut held = Vec::new();
    for value in IDENTITY_KEYS.into_iter().filter_map(|key| fields.get(key).map(|value| (key, value))) {
        if *value.1 != V::Null {
            let text = value.1.text()?;
            let id = if value.1.truthy() { memory_id(&text)? } else { None };
            held.push((value.0, text, id));
        }
    }
    let present = IDENTITY_KEYS.into_iter().any(|key| fields.has(key));
    let found = |status, id, raw| Ok(Identity { status, present, id, raw });
    match held.as_slice() {
        [] => found("missing", None, None),
        [(_, a, first), (_, b, second)]
            if first != second || (first.is_none() && strip(a) != strip(b)) =>
        {
            let both = held.iter().map(|(key, text, _)| format!("{key}: {text}")).collect::<Vec<_>>().join(", ");
            found("conflict", None, Some(both))
        }
        [(_, text, None), ..] => found("malformed", None, Some(text.clone())),
        [(_, text, Some(id)), ..] => found("valid", Some(id.clone()), Some(text.clone())),
    }
}

/// `normalize_id`: `str(uuid.UUID(text))`.
pub fn memory_id(text: &str) -> Derived<Option<String>> {
    let text = strip(text).replace("urn:", "").replace("uuid:", "");
    let digits = text.trim_matches(['{', '}']).replace('-', "");
    if digits.chars().count() != 32 {
        return Ok(None);
    }
    if !digits.bytes().all(|b| b.is_ascii_hexdigit()) {
        // `int(text, 16)` also reads digits of other scripts, underscores, a sign, a space and the mark for hex.
        let odd = |c: char| !c.is_ascii() || matches!(c, '_' | '+') || c.is_ascii_whitespace();
        let is_marked = digits.starts_with("0x") || digits.starts_with("0X");
        let unread = Refusal("an unusual digit in an identity");
        return if is_marked || digits.contains(odd) { Err(unread) } else { Ok(None) };
    }
    let digits = digits.to_ascii_lowercase();
    Ok(Some([&digits[..8], &digits[8..12], &digits[12..16], &digits[16..20], &digits[20..]].join("-")))
}
