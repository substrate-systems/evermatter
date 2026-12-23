//! What a collection's manifest declares, as the parts that read its rows need it. Python drops a declaration that its
//! parser refuses and goes on; this reading refuses the recall instead, because it does not decide every such case.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};

use serde::Deserialize;
use serde_json::Value;

use crate::fold::is_space;
use crate::protocol::Reason;
use crate::read;
use crate::records::field_order;
use crate::yaml::{self, Mode, Y};

use super::agenda::rows::FollowUp;
use super::subject::claims;

/// `collection_profiles.PLANNING_PROFILE`.
const PLANNING: &str = "planning";
const RECORDS: &str = "records";
/// `structured_collections._DATED_DATE_TYPES`, `_DATED_STATE_TYPES` and `_FOLLOW_UP_NOTE_TYPES`.
const DATES: &[&str] = &["date", "datetime"];
const STATES: &[&str] = &["enum", "string"];
const NOTES: &[&str] = &["string"];
/// `_SUBJECT_MEASURE_TYPES`, `_SUBJECT_STATE_TYPES` and `NON_LINK_SCALAR_TYPES`.
const MEASURES: &[&str] = &["integer", "number"];
const GROUPS: &[&str] = &["enum", "string", "boolean", "integer"];
pub const SCALARS: &[&str] = &["string", "integer", "number", "boolean", "date", "datetime", "enum"];
/// `DEFAULT_SUBJECT_RECENT`, `MAX_SUBJECT_RECENT` and `MAX_SUBJECT_SHOW`.
const RECENT: i64 = 3;
const MOST_RECENT: i64 = 10;
const MOST_SHOWN: usize = 4;
/// `MAX_CAPTURE_METHOD_CHARS`.
const MOST_METHOD: usize = 512;

#[derive(Deserialize)]
struct Schema {
    fields: BTreeMap<String, Field>,
    #[serde(default)]
    natural_key: Vec<String>,
}

/// A declared field, as far as a declaration that names it is checked.
#[derive(Deserialize)]
struct Field {
    #[serde(rename = "type")]
    kind: String,
    #[serde(default, rename = "enum")]
    choices: Option<Vec<Value>>,
    #[serde(default)]
    items: Option<Box<Field>>,
    #[serde(default)]
    references: Option<Value>,
    #[serde(default)]
    unit: Option<String>,
    #[serde(default)]
    description: Option<String>,
}

impl Field {
    /// `structured_collections._link_spec`: a link, or a list of links.
    fn links(&self) -> bool {
        self.kind == "link" || self.kind == "array" && self.items.as_ref().is_some_and(|items| items.links())
    }
}

/// A declared field, as a block that shows rows reads it.
#[derive(Clone, Debug, PartialEq)]
pub struct Column {
    pub name: String,
    pub kind: String,
    /// Its values name rows of another collection.
    pub references: bool,
    /// The key of the unit that its numbers have.
    pub unit: Option<String>,
    pub description: Option<String>,
}

impl Column {
    /// Whether the field holds one plain value.
    pub fn plain(&self) -> bool {
        SCALARS.contains(&self.kind.as_str()) && !self.references
    }

    pub fn dated(&self) -> bool {
        DATES.contains(&self.kind.as_str()) && !self.references
    }

    /// Whether its values are calendar dates.
    pub fn day(&self) -> bool {
        self.kind == "date" && !self.references
    }
}

/// `structured_collections.SubjectDeclaration`: how the rows that cite a page add up for it.
#[derive(Clone, Debug, PartialEq)]
pub struct Subject {
    pub field: String,
    pub measure: String,
    pub state: Option<String>,
    pub order: Option<String>,
    pub show: Vec<String>,
    pub recent: i64,
}

/// `structured_collections.DatedDeclaration`.
#[derive(Debug, Default)]
pub struct Dates {
    pub starts: Option<String>,
    pub ends: Option<String>,
    pub due: Option<String>,
    pub closed: Vec<String>,
    pub label: Option<String>,
}

#[derive(Debug)]
pub struct Manifest {
    pub title: String,
    pub planning: bool,
    pub records: bool,
    /// The rows are outside the store.
    pub derived: bool,
    pub natural_key: Vec<String>,
    /// The names of the declared fields.
    pub fields: Vec<String>,
    pub dated: Option<Dates>,
    pub follow_up: Option<FollowUp>,
    /// The declared fields in their written order. None where this reading is not sure of it.
    pub columns: Option<Vec<Column>>,
    /// None where Python may refuse the declaration or read it otherwise.
    pub subject: Option<Option<Subject>>,
    /// Whether a saved view is a SQL statement. None where this reading does not decide it.
    pub sql_views: Option<bool>,
    /// The words of the declared claims. None where this reading is not sure of them.
    pub claims: Option<HashSet<String>>,
    /// The page that `capture.method` names. None where Python may refuse the declaration.
    pub method: Option<Option<String>>,
}

/// The manifests that a recall has read, by their hash. A manifest's text never changes under its hash.
static HELD: LazyLock<Mutex<HashMap<String, Arc<Manifest>>>> = LazyLock::new(Mutex::default);
/// `date_index._NEEDS_INDEX_HELD`.
const MOST_HELD: usize = 4096;

impl Manifest {
    /// The manifest of `hash`, from what is held or from the text and the schema that `read` gives.
    pub fn held(hash: &str, read: impl FnOnce() -> Result<(String, String), Reason>) -> Result<Arc<Manifest>, Reason> {
        if let Some(manifest) = HELD.lock().unwrap_or_else(PoisonError::into_inner).get(hash) {
            return Ok(manifest.clone());
        }
        let (text, schema) = read()?;
        let manifest = Arc::new(Manifest::parse(&text, &schema).ok_or(Reason::CollectionShape)?);
        let mut held = HELD.lock().unwrap_or_else(PoisonError::into_inner);
        if held.len() >= MOST_HELD {
            held.clear();
        }
        held.insert(hash.to_owned(), manifest.clone());
        Ok(manifest)
    }

    /// None for a manifest that this reading cannot be sure of.
    fn parse(text: &str, schema: &str) -> Option<Manifest> {
        let schema: Schema = serde_json::from_str(schema).ok()?;
        let header = Header::of(text)?;
        let Some(Y::Str(title)) = header.value("title")? else {
            return None;
        };
        let profile = header.value("semantic_profile")?;
        let is = |name: &str| matches!(&profile, Some(Y::Str(profile)) if profile == name);
        let (planning, records) = (is(PLANNING), is(RECORDS));
        let derived = matches!(header.value("derived")?, Some(Y::Bool(true)));
        let dated = header.value("dated")?;
        let follow_up = header.value("follow_up")?;
        let some = |value: &Option<Y>| value.clone().filter(|value| *value != Y::Null);
        let declared = some(&dated).map_or(Some(None), |value| dates(&value, &schema).map(Some))?;
        let follow_up = some(&follow_up).map_or(Some(None), |value| follow(&value, &schema, planning).map(Some))?;
        if derived && (declared.is_some() || follow_up.is_some()) {
            return None;
        }
        let columns = field_order(text).filter(|order| {
            order.len() == schema.fields.len() && order.iter().all(|name| schema.fields.contains_key(name))
        });
        let column = |name: String| {
            let field = &schema.fields[&name];
            let (kind, references) = (field.kind.clone(), field.references.is_some());
            let (unit, description) = (field.unit.clone(), field.description.clone());
            Column { name, kind, references, unit, description }
        };
        Some(Manifest {
            columns: columns.map(|order| order.into_iter().map(column).collect()),
            subject: header.value("subject").and_then(|value| match value {
                None | Some(Y::Null) => Some(None),
                Some(value) => (records && !derived).then(|| subject(&value, &schema))?.map(Some),
            }),
            sql_views: header.value("views").and_then(|value| sql_views(value.as_ref())),
            claims: header.value("claims").and_then(|value| claims::declared(value.as_ref())),
            method: header.value("capture").and_then(|value| method(value.as_ref())),
            title,
            planning,
            records,
            derived,
            natural_key: schema.natural_key,
            fields: schema.fields.into_keys().collect(),
            dated: declared,
            follow_up,
        })
    }

    /// Whether the dates of a plan give its rows neither a start nor a due date (`date_index.effective` and
    /// `agenda.undated`).
    pub fn undated(&self, window_start: &str) -> bool {
        // A plan that declares neither end of a window has the default one.
        let window = |dated: &Dates| dated.starts.is_some() || dated.ends.is_none() && self.declares(window_start);
        match &self.dated {
            None => !self.declares(window_start),
            Some(dated) => dated.due.is_none() && !window(dated),
        }
    }

    pub fn declares(&self, field: &str) -> bool {
        self.fields.iter().any(|name| name == field)
    }
}

/// The top-level keys of a manifest's header, each with its own lines.
struct Header<'a>(Vec<(String, Vec<&'a str>)>);

impl<'a> Header<'a> {
    fn of(manifest: &'a str) -> Option<Header<'a>> {
        let (header, _) = read::split_frontmatter(manifest)?;
        let mut keys: Vec<(String, Vec<&str>)> = Vec::new();
        for line in yaml::lines(header)? {
            // Any other line opens the next key.
            if !line.trim().is_empty() && !line.starts_with([' ', '\t', '#', '-']) {
                let key = yaml::split_key(line).ok()?.0;
                if keys.iter().any(|(known, _)| *known == key) {
                    return None;
                }
                keys.push((key, Vec::new()));
            }
            if let Some((_, lines)) = keys.last_mut() {
                lines.push(line);
            }
        }
        Some(Header(keys))
    }

    /// `Some(None)` where the header lacks the key, and none where its value is one that the port does not read.
    fn value(&self, wanted: &str) -> Option<Option<Y>> {
        let Some((_, lines)) = self.0.iter().find(|(key, _)| key == wanted) else {
            return Some(None);
        };
        yaml::parse(&lines.join("\n"), Mode::Frontmatter).ok()?.get(wanted).cloned().map(Some)
    }
}

impl Schema {
    /// The field that a declaration names for a role: a declared one of one of `kinds`.
    fn role(&self, value: Option<&Y>, kinds: &[&str]) -> Option<Option<String>> {
        match value {
            None | Some(Y::Null) => Some(None),
            Some(Y::Str(name)) => {
                self.fields.get(name).filter(|field| kinds.contains(&field.kind.as_str())).map(|_| Some(name.clone()))
            }
            Some(_) => None,
        }
    }

    /// A list of distinct values that a declaration gives for the field `name`.
    fn values(&self, value: &Y, name: Option<&String>) -> Option<Vec<String>> {
        let Y::Seq(items) = value else {
            return None;
        };
        let field = name.and_then(|name| self.fields.get(name));
        let choices = field.and_then(|field| field.choices.as_ref()).filter(|choices| !choices.is_empty());
        let mut found: Vec<String> = Vec::new();
        for item in items {
            let Y::Str(text) = item else {
                return None;
            };
            let chosen = choices.is_none_or(|choices| choices.iter().any(|choice| choice.as_str() == Some(text)));
            if text.is_empty() || found.contains(text) || !chosen {
                return None;
            }
            found.push(text.clone());
        }
        (field.is_some() || found.is_empty()).then_some(found)
    }
}

/// The value of each named key, and none when the declaration has another one.
fn members<'a, const N: usize>(value: &'a Y, names: [&str; N]) -> Option<[Option<&'a Y>; N]> {
    let Y::Map(entries) = value else {
        return None;
    };
    entries.iter().all(|(key, _)| names.contains(&key.as_str())).then(|| names.map(|name| value.get(name)))
}

/// `structured_collections.parse_dated`.
fn dates(value: &Y, schema: &Schema) -> Option<Dates> {
    let [starts, ends, due, state, closed, label] =
        members(value, ["starts", "ends", "due", "state", "closed_states", "label"])?;
    let state = schema.role(state, STATES)?;
    let dates = Dates {
        starts: schema.role(starts, DATES)?,
        ends: schema.role(ends, DATES)?,
        due: schema.role(due, DATES)?,
        closed: closed.map_or(Some(Vec::new()), |closed| schema.values(closed, state.as_ref()))?,
        label: schema.role(label, STATES)?,
    };
    (dates.starts.is_some() || dates.due.is_some()).then_some(dates)
}

/// `structured_collections.parse_subject`.
fn subject(value: &Y, schema: &Schema) -> Option<Subject> {
    let [field, measure, state, order, show, recent] =
        members(value, ["field", "measure", "state", "order", "show", "recent"])?;
    let Some(Y::Str(field)) = field else {
        return None;
    };
    schema.fields.get(field).filter(|field| field.links())?;
    let mut shown: Vec<String> = Vec::new();
    match show {
        None => {}
        Some(Y::Seq(names)) => {
            for name in names {
                shown.push(schema.role(Some(name), SCALARS)??);
            }
        }
        Some(_) => return None,
    }
    let distinct = shown.iter().enumerate().all(|(at, name)| !shown[..at].contains(name));
    let recent = match recent {
        None => RECENT,
        Some(Y::Int(recent)) => *recent,
        Some(_) => return None,
    };
    let sound = distinct && shown.len() <= MOST_SHOWN && (0..=MOST_RECENT).contains(&recent);
    let subject = Subject {
        field: field.clone(),
        measure: schema.role(measure, MEASURES)??,
        state: schema.role(state, GROUPS)?,
        order: schema.role(order, DATES)?,
        show: shown,
        recent,
    };
    sound.then_some(subject)
}

/// Whether a manifest's `views` holds a SQL statement (`sql_views.is_sql_view`).
fn sql_views(value: Option<&Y>) -> Option<bool> {
    match value {
        None | Some(Y::Null) => Some(false),
        Some(Y::Map(views)) => Some(views.iter().any(|(_, view)| view.get("sql").is_some())),
        Some(_) => None,
    }
}

/// `structured_collections.parse_capture`.
fn method(value: Option<&Y>) -> Option<Option<String>> {
    let Some(value) = value.filter(|value| **value != Y::Null) else {
        return Some(None);
    };
    let [Some(Y::Str(method))] = members(value, ["method"])? else {
        return None;
    };
    let named = method.trim_matches(is_space);
    (!named.is_empty() && method.chars().count() <= MOST_METHOD).then(|| Some(named.to_owned()))
}

/// `structured_collections.parse_follow_up`.
fn follow(value: &Y, schema: &Schema, planning: bool) -> Option<FollowUp> {
    let [owner, until, note, whose, default] =
        members(value, ["owner", "deferred_until", "deferral_note", "vault_owner", "vault_owner_default"])?;
    let owner = schema.role(owner, STATES)?;
    let some = |value: Option<&'_ Y>| value.is_some_and(|value| *value != Y::Null);
    if !planning && (some(whose) || some(default)) {
        return None;
    }
    let vault_owner = match whose {
        None | Some(Y::Null) => None,
        Some(whose) => Some(schema.values(whose, owner.as_ref())?),
    };
    let vault_owner_default = match default {
        None => false,
        Some(Y::Bool(default)) => *default,
        Some(_) => return None,
    };
    let nobody = vault_owner.as_ref().is_some_and(Vec::is_empty);
    let deferred_until = schema.role(until, DATES)?;
    let deferral_note = schema.role(note, NOTES)?;
    let sound = !(nobody && vault_owner_default)
        && (owner.is_some() || vault_owner_default || nobody)
        && (deferral_note.is_none() || deferred_until.is_some());
    sound.then_some(FollowUp { owner, deferred_until, deferral_note, vault_owner, vault_owner_default })
}

#[cfg(test)]
mod tests {
    use super::*;

    const SCHEMA: &str = r#"{"fields":{"name":{"type":"string"},"held_on":{"type":"date"},"who":{"type":"string"},
        "stage":{"type":"enum","enum":["new","shut"]},"size":{"type":"number"}},"natural_key":["name"]}"#;

    fn parse(header: &str) -> Option<Manifest> {
        Manifest::parse(&format!("---\ntitle: Harbour works\n{header}---\n\nText.\n"), SCHEMA)
    }

    /// Catches a declaration that Python drops and that this reading would follow.
    #[test]
    fn a_declaration_that_python_refuses_is_refused() {
        let found = parse("dated:\n  starts: held_on\n  state: stage\n  closed_states: [shut]\n  label: name\n").unwrap();
        let dated = found.dated.unwrap();
        assert_eq!((dated.starts.as_deref(), dated.closed), (Some("held_on"), vec!["shut".to_owned()]));
        assert!(!found.planning && !found.derived && found.natural_key == ["name"]);
        for refused in [
            "dated:\n  starts: size\n",
            "dated:\n  starts: later\n",
            "dated:\n  ends: held_on\n",
            "dated:\n  starts: held_on\n  closed_states: [shut]\n",
            "dated:\n  starts: held_on\n  state: stage\n  closed_states: [gone]\n",
            "dated:\n  starts: held_on\n  begins: held_on\n",
            "dated: [held_on]\n",
            "derived: true\ndated:\n  starts: held_on\n",
            "follow_up:\n  owner: who\n  vault_owner_default: true\n",
            "semantic_profile: planning\nfollow_up:\n  vault_owner: [me]\n",
            "semantic_profile: planning\nfollow_up:\n  vault_owner: []\n  vault_owner_default: true\n",
            "semantic_profile: planning\nfollow_up:\n  owner: who\n  deferral_note: name\n",
        ] {
            assert!(parse(refused).is_none(), "{refused}");
        }
    }

    #[test]
    fn a_plan_says_whose_its_rows_are() {
        let plan = parse("semantic_profile: planning\nfollow_up: {owner: who, vault_owner: [me, us]}\n").unwrap();
        let follow_up = plan.follow_up.unwrap();
        assert_eq!(follow_up.vault_owner.unwrap(), ["me", "us"]);
        assert!(plan.planning && plan.dated.is_none());
        assert!(parse("dated: null\n").unwrap().dated.is_none());
    }
}
