//! What an edit that sets one field in the header of a stored note stores and answers
//! (`set_frontmatter_field.set_frontmatter_field`).
//!
//! A field whose value Python works out, checks against a vocabulary or files elsewhere gives the call back.

use std::collections::BTreeSet;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{Map, Value as Json};

use super::args::{is_plain, reason, Detail};
use super::existing::{Archive, Edit, Held, Sides};
use super::links::repr;
use super::names::{settled, Resolver};
use super::page::{note_type, Side};
use super::relations::Others;
use super::review::Previewed;
use super::rules::Rules;
use super::terminal::{object, texts, Note};
use super::{back, clock, require, units, Vault};
use crate::derive::text::is_line_end;
use crate::derive::unicode::{casefold, strip};
use crate::derive::value::V;
use crate::edge::text::patched::{patched, reads_alike, Value};
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported};
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};

/// The public tool's action that sets a field.
const ACTION: &str = "set_fields";
/// How the audit rows name the save, how its history does, and how the log does.
const COMMAND: &str = "edit_memory";
const OPERATION: &str = "edit";
const LOGGED: &str = "set_frontmatter_field";
/// The field that says whether a page is current.
const STATUS: &str = "status";

/// The public tool's arguments (`public_tools.EditNote`). A field that this engine does not know gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Wire {
    note: String,
    why: String,
    #[serde(rename = "action")]
    _action: String,
    fields: Map<String, Json>,
    unlinked_reason: Option<String>,
    review: Option<String>,
    preview: Option<bool>,
    /// How long the reply is. The door makes the reply from the stored terminal.
    #[serde(rename = "detail")]
    _detail: Option<Detail>,
}

struct Call {
    note: String,
    why: String,
    field: String,
    value: Value,
    /// Why the note has no relation (`unlinked_reason`).
    reason: Option<String>,
    review: Option<Previewed>,
}

pub fn is_asked(args: &Json) -> bool {
    args.get("action").and_then(Json::as_str) == Some(ACTION)
}

fn read(args: &Json, rules: &Rules, kept: &BTreeSet<String>) -> Result<Call, Refusal> {
    let wire = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?;
    require(wire.preview != Some(true), ArgsUnported)?; // it commits nothing
    let mut given = wire.fields.into_iter();
    let (Some((field, value)), None) = (given.next(), given.next()) else { return Err(back(ArgsUnported)) };
    let value = given_value(value).ok_or_else(|| back(ArgsUnported))?;
    require(!strip(&field).is_empty() && !strip(&wire.why).is_empty(), ArgsUnported)?;
    require(rules.name_fields.contains(&field) || !kept.contains(&casefold(strip(&field))), ArgsUnported)?;
    for text in value.texts().iter().chain([&field, &wire.why]) {
        require(is_told(text, rules), ArgsUnported)?;
    }
    // Python reads a status in another spelling as the one that it means (`note_types.meant_status`).
    let is_read = field == STATUS && !matches!(&value, Value::Text(text) if rules.is_status(text));
    require(!is_read, ArgsUnported)?;
    let review = wire.review.map(Previewed::read).transpose()?;
    Ok(Call { note: wire.note, why: wire.why, field, value, reason: reason(wire.unlinked_reason)?, review })
}

fn given_value(value: Json) -> Option<Value> {
    Some(match value {
        Json::String(text) => Value::Text(text),
        Json::Bool(is) => Value::Is(is),
        Json::Number(number) => Value::Whole(number.as_i64()?),
        Json::Array(items) => {
            let text = |item| if let Json::String(text) = item { Some(text) } else { None };
            Value::Texts(items.into_iter().map(text).collect::<Option<_>>()?)
        }
        Json::Null | Json::Object(_) => return None,
    })
}

/// Whether the page and the log hold the text as it is: the log writes a link in another way and quotes each line.
fn is_told(text: &str, rules: &Rules) -> bool {
    is_plain(text, rules) && !text.contains("[[") && !text.contains(|c| c == '\t' || is_line_end(c))
}

/// Python's `repr` of a value.
fn shown(value: Option<&Value>) -> Result<String, Refusal> {
    Ok(match value {
        None => "None".to_owned(),
        Some(Value::Text(text)) => repr(text)?,
        Some(Value::Whole(number)) => number.to_string(),
        Some(Value::Is(is)) => if *is { "True" } else { "False" }.to_owned(),
        Some(Value::Texts(texts)) => {
            let texts = texts.iter().map(|text| repr(text)).collect::<Result<Vec<_>, _>>()?;
            format!("[{}]", texts.join(", "))
        }
    })
}

fn answered(value: Option<&Value>) -> J {
    match value {
        None => J::Null,
        Some(Value::Text(text)) => J::str(text),
        Some(Value::Whole(number)) => J::Int(*number),
        Some(Value::Is(is)) => J::Bool(*is),
        Some(Value::Texts(items)) => texts(items),
    }
}

/// What the page says once the field is set depends on the call, so the call is what a refusal of the page names.
fn asked<T>(made: Result<T, Refusal>) -> Result<T, Refusal> {
    made.map_err(|refusal| match refusal {
        Refusal::Engine(PageUnported) => back(ArgsUnported),
        other => other,
    })
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules) = (&*vault.inputs, &vault.rules);
    request.agrees(rules.fields.is_some(), "the state does not say which fields a save may set")?;
    let kept = rules.fields.as_ref().ok_or_else(|| back(ArgsUnported))?;
    let call = read(&request.args, rules, kept)?;
    settled(store, inputs, rules)?;
    let names = Resolver::over(store, inputs, rules)?;
    let path = names.page(&call.note)?;
    // Python finds no file at a path without its ending here, although every other edit does.
    let name = strip(&call.note);
    let is_bare = path.strip_suffix(".md").is_some_and(|bare| bare == name || bare == inputs.layout.join(name));
    require(!is_bare, NameUnresolved)?;
    let held = Held::load(store, inputs, path)?;
    if rules.name_fields.contains(&call.field) {
        // Python refuses a name that another page has, or asks the caller whether the two are distinct.
        let is_free = |pages: &BTreeSet<String>| pages.iter().all(|page| *page == held.path);
        require(rules.claimed.as_ref().is_some_and(is_free), ArgsUnported)?;
    }
    let [_, mut second] = clock(&request.given)?;
    if let Some(preview) = &call.review {
        second = preview.stamp(request.given.at_ns)?.to_owned();
    }

    require(!held.text.stored.contains('\r'), PageUnported)?;
    // A note that is not current, or that stands where no edit may change it, stays with Python.
    let before = asked(held.page(store, &vault, &held.text))?;
    asked(Side::of(&before, rules))?;
    require(reads_alike(&held.text.stored), ArgsUnported)?;
    let old = match before.field(&call.field) {
        None | Some(V::Null) => None,
        Some(old) => Some(Value::of(old).ok_or_else(|| back(ArgsUnported))?),
    };
    for text in old.iter().flat_map(Value::texts) {
        require(is_told(text, rules), ArgsUnported)?;
    }
    // Python keeps no history of an edit that changes nothing but the order of the fields and the time.
    require(!old.as_ref().is_some_and(|old| old.equals(&call.value)), ArgsUnported)?;

    let new = patched(&held.text.stored, &call.field, &call.value, &second);
    let new = asked(held.with(store, inputs, new))?;
    let after = asked(held.page(store, &vault, &new.text))?;
    let (note, units) = (asked(Side::of(&after, rules))?, units(&after)?);
    require(before.title == after.title, ArgsUnported)?;
    require(!units.is_empty() || !note_type(&after, rules)?.1.is_compiled, PageUnported)?;
    let note = Note { rules, inputs, side: &note, units: &units };
    let told = format!(
        "> {LOGGED} via evermatter. {} Field: {}. Old: {}. New: {}.",
        strip(&call.why),
        repr(&call.field)?,
        shown(old.as_ref())?,
        shown(Some(&call.value))?,
    );
    let edit = Edit {
        command: COMMAND,
        operation: OPERATION,
        logged: (LOGGED, &second, told),
        stamp: &second,
        why: None, // only the log keeps the caller's reason
        reason: call.reason.as_deref(),
        review: call.review.as_ref(),
        relations: None,
        has_judged: false,
        named: None,
        warnings: &[],
        archive: Archive::Transition,
        advice: &[],
    };
    let (vault, held, before, after) = (&vault, &held, &before, &after);
    let sides = Sides { request, store, vault, held, before, after, note };
    let leaf = |semantic: J, warnings: &[String]| {
        Ok(object(vec![
            ("path", J::str(&held.path)),
            ("field", J::str(&call.field)),
            ("old_value", answered(old.as_ref())),
            ("new_value", answered(Some(&call.value))),
            ("warnings", texts(warnings)),
            ("semantic", semantic),
        ]))
    };
    let others = Others::new(store, inputs, rules);
    sides.plan(names.names(), edit, new.body.clone(), others, request.given.ids(), leaf)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn a_value_of_another_form_is_not_taken() {
        for value in
            [json!(null), json!(1.5), json!(1.0), json!(u64::MAX), json!({"a": 1}), json!(["a", 1]), json!([["a"]])]
        {
            assert_eq!(given_value(value.clone()), None, "{value}");
        }
    }

    #[test]
    fn the_log_shows_a_value_as_python_does() {
        let show = |value: Json| shown(given_value(value).as_ref()).ok().unwrap();
        assert_eq!(shown(None).ok().unwrap(), "None");
        assert_eq!([show(json!(true)), show(json!(-3)), show(json!("it's"))], ["True", "-3", "\"it's\""]);
        assert_eq!([show(json!([])), show(json!(["a", "b\"c"]))], ["[]", "['a', 'b\"c']"]);
    }
}
