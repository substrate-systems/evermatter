//! Shape checks for saves, before they can open a store window.

use serde::{Deserialize, Deserializer};
use serde_json::{Map, Value};

use super::{Command, Request};
use crate::derive::unicode::Version;
use crate::protocol::{Ceiling, Digests, Principal};

pub(crate) type BadField = String;

/// How much of the result the caller sees. The terminal is kept whole.
#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Detail {
    Compact,
    Full,
}

pub(crate) fn read<'de, T: Deserialize<'de>>(
    value: impl Deserializer<'de>,
    parent: &str,
) -> Result<T, BadField> {
    serde_path_to_error::deserialize(value).map_err(|error| {
        let path = error.path().to_string();
        let mut field = if path == "." {
            parent.to_owned()
        } else if parent.is_empty() {
            path
        } else {
            format!("{parent}.{path}")
        };
        // Serde reports a missing key at the containing object. Keep just the key, never the input value.
        let message = error.inner().to_string();
        let named = ["missing field `", "unknown field `", "duplicate field `"]
            .iter()
            .find_map(|prefix| message.strip_prefix(*prefix))
            .and_then(|key| key.split('`').next());
        if let Some(key) = named.filter(|key| field.rsplit('.').next() != Some(*key)) {
            if !field.is_empty() {
                field.push('.');
            }
            field.push_str(key);
        }
        field
    })
}

pub(crate) fn check<T: serde::de::DeserializeOwned>(
    value: &Value,
    parent: &str,
) -> Result<(), BadField> {
    read::<T>(value, parent).map(drop)
}

// An explicit null is legal in an envelope. A worker that does not send the field did not state it.
pub(crate) fn nullable<'de, D: Deserializer<'de>, T: Deserialize<'de>>(
    de: D,
) -> Result<Option<T>, D::Error> {
    Option::deserialize(de)
}

#[derive(Deserialize)]
#[serde(remote = "Principal", deny_unknown_fields)]
pub(super) struct SavePrincipal {
    kind: String,
    is_owner: bool,
    hash: String,
    unrestricted: bool,
    #[serde(deserialize_with = "nullable")]
    ceiling: Option<Ceiling>,
}

#[derive(Deserialize)]
#[serde(remote = "Digests", deny_unknown_fields)]
pub(super) struct SaveDigests {
    #[serde(deserialize_with = "nullable")]
    due_state: Option<String>,
    #[serde(deserialize_with = "nullable")]
    governance: Option<String>,
    #[serde(deserialize_with = "nullable")]
    access: Option<String>,
    #[serde(deserialize_with = "nullable")]
    registry: Option<String>,
    #[serde(deserialize_with = "nullable")]
    connector_boundary: Option<String>,
}

/// A call of a tool whose `operation` says what its arguments are. The operation judges those itself, and gives a call
/// back to Python that asks for what it does not make.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Grouped {
    operation: String,
    #[serde(rename = "arguments")]
    _arguments: Map<String, Value>,
    #[serde(rename = "detail")]
    _detail: Option<Detail>,
}

/// The operation of a grouped call.
pub(crate) fn grouped(args: &Value) -> Result<String, BadField> {
    Ok(read::<Grouped>(args, "args")?.operation)
}

pub(super) fn arguments(request: &Request) -> Result<(), BadField> {
    use Command::*;
    match request.command {
        AddObservation | CreateNote | EditNote | SupersedeNote | ManageMemoryFile => {
            crate::note::check_frame(request)
        }
        AddRecord | EditRecord | AddPlanItem | EditPlanItem | ChangeRecords => {
            crate::record::check_frame(request)
        }
        SaveEpisode | SaveEvidence | SaveSource => crate::source::check_frame(request),
        ConnectMemory | SchemaMemory | ManagePacks => grouped(&request.args).map(drop),
        _ => Ok(()), // The core hands commands without a Rust writer back without reading their arguments.
    }
}

pub(super) fn state(request: &Request) -> Result<(), BadField> {
    use Command::*;
    // A worker with other tables is of another release. That explains any other field that does not fit, so it goes first.
    let unicode = request.state.get("inputs").and_then(|inputs| inputs["versions"]["unicode"].as_str());
    if let Some(Err(what)) = unicode.map(|stated| Version::try_from(stated.to_owned())) {
        request.skewed(format!("the state's inputs: {what}"));
        return Ok(());
    }
    // The snapshots carry registry and store keys. The parts they travel in belong to the save frame.
    let (required, optional): (&[&str], &[&str]) = match request.command {
        AddObservation | CreateNote | EditNote | SupersedeNote => (&["inputs", "note"], &[]),
        // The parts that one operation of the tool reads. The worker states a move and a delete only with that call.
        ManageMemoryFile => (&["inputs", "note"], &["classify", "move", "lifecycle"]),
        // So with a new Entity and an accepted relation.
        ConnectMemory => (&["inputs", "note"], &["hub", "accept"]),
        SchemaMemory => (&["inputs"], &["schema", "binding"]),
        ManagePacks => (&["export"], &[]),
        SaveEpisode => (&["inputs", "source"], &[]),
        SaveSource => (&["inputs", "source"], &["file"]),
        SaveEvidence => (&["inputs", "note", "source", "evidence"], &["file"]),
        AddRecord => (
            &["records", "record", "fields", "links"],
            &["fields_in_order", "create"],
        ),
        EditRecord | ChangeRecords => (&["records", "record", "fields", "links"], &[]),
        AddPlanItem | EditPlanItem => (&["records", "record", "fields", "links", "plans"], &[]),
        _ => (&[], &[]),
    };
    for (name, value) in &request.state {
        if !required.contains(&name.as_str()) && !optional.contains(&name.as_str()) {
            return Err(format!("state.{name}"));
        }
        match name.as_str() {
            "fields_in_order" => check::<Vec<String>>(value, "state.fields_in_order")?,
            "create" if value.is_null() => (),
            _ if !value.is_object() => return Err(format!("state.{name}")),
            _ => (),
        }
    }
    for name in required {
        need(&request.state, "state", name)?;
    }
    if let Some(inputs) = request.state.get("inputs") {
        request
            .prepared_inputs
            .replace(Some(read(inputs, "state.inputs")?));
    }
    if let Some(note) = request.state.get("note") {
        check::<crate::note::rules::Rules>(note, "state.note")?;
    }
    if request.state.contains_key("source") {
        crate::source::check_state(request)?;
    }
    if request.state.contains_key("records") {
        crate::record::check_state(request)?;
    }
    Ok(())
}

pub(crate) fn only(value: &Value, parent: &str, keys: &[&str]) -> Result<(), BadField> {
    let fields = value.as_object().ok_or_else(|| parent.to_owned())?;
    if let Some(key) = fields.keys().find(|key| !keys.contains(&key.as_str())) {
        return Err(format!("{parent}.{key}"));
    }
    Ok(())
}

pub(crate) fn need<'a>(
    fields: &'a Map<String, Value>,
    parent: &str,
    name: &str,
) -> Result<&'a Value, BadField> {
    fields
        .get(name)
        .filter(|value| !value.is_null())
        .ok_or_else(|| format!("{parent}.{name}"))
}
