//! A change of a row that is there (`record_inputs.update`).

use rusqlite::{params, Connection};
use serde::Deserialize;
use serde_json::{Map, Value};

use super::row::{Before, Present};
use super::{
    chain, is_plain, is_reason, object, plan, revise, timeline, transition, values, Held, Named, Profile, Save, Target,
    MAX_ROWS,
};
use crate::json::J;
use crate::links;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape};
use crate::read;
use crate::records::from_value;
use crate::save::{Refusal, Request};

/// The reference of a page as a store keeps it (`memory_refs.memory_ref`, `context_refs.stored`).
const PAGE: &str = "exomem://memory/";

/// The public arguments of `edit_record`.
#[derive(Deserialize)]
struct Call {
    collection: String,
    /// The id of the row, which names its version too (`page_ids.part_id`).
    record: String,
    changes: Value,
    why: String,
    /// A refused change that this one goes on from. The call gives the fields that change.
    held: Option<String>,
    effective_at: Option<String>,
    options: Option<Options>,
    /// How much of the answer the caller sees. The answer that is stored is the same.
    #[serde(default, rename = "detail")]
    _detail: Option<String>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// The rare settings of `edit_record`.
#[derive(Default, Deserialize)]
struct Options {
    /// The write whose values this one replaces, by its transition id.
    corrects: Option<String>,
    /// The fields of the changes that the collection lacks and gets.
    new_fields: Option<Vec<String>>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// The public arguments of `edit_plan_item`. A call that gives a status gives nothing else to change.
#[derive(Deserialize)]
struct PlanCall {
    collection: String,
    plan_item: String,
    why: String,
    changes: Option<Value>,
    status: Option<String>,
    body: Option<String>,
    #[serde(default, rename = "detail")]
    _detail: Option<String>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// What either call changes.
struct Change {
    profile: Profile,
    operation: &'static str,
    collection: String,
    row: String,
    /// The changes as the writer hears them.
    sent: J,
    body: Option<String>,
    why: String,
    held: Option<String>,
    effective_at: Option<String>,
    corrects: Option<String>,
    new_fields: Option<Vec<String>>,
}

pub fn record(request: &Request, store: &Connection) -> Result<Save, Refusal> {
    let call: Call = serde_json::from_value(request.args.clone()).map_err(|_| back(ArgsUnported))?;
    let options = call.options.unwrap_or_default();
    require(call.other.values().chain(options.other.values()).all(Value::is_null), ArgsUnported)?;
    let change = Change {
        profile: Profile::Records,
        operation: "update",
        sent: from_value(&call.changes).ok_or_else(|| back(ArgsUnported))?,
        collection: call.collection, row: call.record, body: None, why: call.why, held: call.held,
        effective_at: call.effective_at, corrects: options.corrects, new_fields: options.new_fields,
    };
    decide(request, store, change)
}

pub fn plan(request: &Request, store: &Connection) -> Result<Save, Refusal> {
    let call: PlanCall = serde_json::from_value(request.args.clone()).map_err(|_| back(ArgsUnported))?;
    require(call.other.values().all(Value::is_null), ArgsUnported)?;
    require(call.status.is_some() != (call.changes.is_some() || call.body.is_some()), ArgsUnported)?;
    let (operation, sent) = match (call.status, call.changes) {
        (Some(status), _) => ("triage", J::Obj(vec![(plan::STATUS.to_owned(), J::Str(status))])),
        (None, Some(changes)) => ("update", from_value(&changes).ok_or_else(|| back(ArgsUnported))?),
        (None, None) => ("update", J::Obj(Vec::new())),
    };
    let change = Change {
        profile: Profile::Planning, collection: call.collection, row: call.plan_item, body: call.body, why: call.why,
        held: None, effective_at: None, corrects: None, new_fields: None, operation, sent,
    };
    decide(request, store, change)
}

fn decide(request: &Request, store: &Connection, call: Change) -> Result<Save, Refusal> {
    require(is_reason(&call.why), ArgsUnported)?;
    let mut named = Named::read(request, store, &call.collection, call.profile)?;
    let mut ids = request.given.ids();
    let mut revise = revise::wanted(request, store, &mut named, &mut ids, call.new_fields, &call.sent, &call.why, call.held.is_some())?;
    let target = &named.target;
    let held = named.held(store, call.held.as_deref(), "update")?;
    let changed = named.fields(&call.sent, held.as_ref(), "changes")?;
    // A correction may say a time alone.
    require(!changed.is_empty() || call.body.is_some() || call.corrects.is_some(), ArgsUnported)?;
    // A plan drops a field that a change takes away, so a name that the collection lacks would go with it unseen.
    let is_declared = |name: &str| target.found.fields.iter().any(|(field, _)| field == name);
    require(changed.iter().all(|(name, _)| is_declared(name)), ArgsUnported)?;
    // Python looks up a link each time that a call names it, also one that the row holds already: it may name a page by
    // now, and the answer warns when it does not.
    let is_link = |name: &str| target.found.fields.iter().any(|(field, spec)| field == name && spec.links());
    require(changed.iter().all(|(name, value)| !is_link(name) || is_settled(value)), CollectionShape)?;
    let bound = bound(store, target, &call.row)?;
    let before = Before::read(store, target, &bound.key)?.ok_or_else(|| back(CollectionShape))?;
    // What an older tool refused may be a change of another row, of a body, or of fields that it takes away.
    let is_this = |held: &Held| held.text("item_key") == Some(&before.key) && held.text("body").is_none() && held.keeps_all();
    require(held.as_ref().is_none_or(is_this), ArgsUnported)?;

    let mut values = before.values.clone();
    for (name, value) in &changed {
        match values.iter_mut().find(|(field, _)| field == name) {
            Some((_, held)) => *held = value.clone(),
            None => values.push((name.clone(), value.clone())),
        }
    }
    if named.rules.plans.is_some() {
        // A plan keeps no field that a change takes away.
        values.retain(|(name, value)| *value != J::Null || !changed.iter().any(|(changed, _)| changed == name));
    }
    let mut values = values::accepted(&target.found.fields, values, Some(&before.values))?;
    let mut advice = Vec::new();
    if let Some(rules) = &named.rules.plans {
        require(call.operation != "triage" || plan::is_active(&before.values), ArgsUnported)?;
        rules.check(store, target, &before.key, Some(&before.values), &mut values)?;
        advice = rules.advice(target, &before.values, &values);
    }
    let body = call.body.clone().unwrap_or_else(|| before.body.clone());
    require(is_plain(&body), ArgsUnported)?;
    // Python refuses a change of a plan that changes nothing.
    let is_same = || body == before.body && is_equal(&J::Obj(values.clone()), &J::Obj(before.values.clone()));
    require(call.profile == Profile::Records || !is_same(), ArgsUnported)?;
    let fields: Vec<String> = changed.iter().map(|(name, _)| name.clone()).collect();
    let row = timeline::Before { conn: store, stored: &target.found.stored, row: before.row, values: &before.values, is_retracted: false };
    let (stated, now) = (call.effective_at.as_deref(), request.given.at_ns);
    let time = match &call.corrects {
        Some(corrected) => timeline::correct(&mut values, &fields, stated, now, &row, corrected)?,
        None => timeline::place(&mut values, &fields, stated, now, Some(&row))?,
    };

    let payload = target.payload(&before.key, &values, &body)?;
    let natural_key = target.natural_key(&values)?;
    let is_taken: bool = store.query_row(
        "SELECT EXISTS(SELECT 1 FROM item_rows WHERE collection_id=? AND natural_key=? AND item_key!=?)",
        params![target.found.id, natural_key, before.key],
        |row| row.get(0),
    )?;
    require(!is_taken, ArgsUnported)?;

    let version = chain::item(&target.found.id, &before.key, before.version, &before.payload);
    let mut arguments = vec![
        ("item_key", J::str(&before.key)), ("expected_container_hash", J::str(&target.found.snapshot)),
        ("expected_item_version", J::Str(version)), ("why", J::str(&call.why)), ("operation", J::str(call.operation)),
        ("delete_fields", J::Arr(Vec::new())), ("body", call.body.map_or(J::Null, J::Str)),
        ("refresh_presentation", J::Bool(false)), ("hold", J::Bool(true)),
        ("held", call.held.map_or(J::Null, J::Str)), ("sources", J::Arr(Vec::new())), ("changes", call.sent),
    ];
    arguments.extend(call.effective_at.map(|text| ("effective_at", J::Str(text))));
    arguments.extend(call.corrects.map(|text| ("corrects", J::Str(text))));
    let arguments = object(arguments);
    revise.iter_mut().for_each(|revision| revision.guard(call.operation, &named.selector, &arguments));
    let transition = transition(ids.take()?);
    // The last id: once Python took the page away, no row shows it.
    let held = held.map(|held| Ok::<_, Refusal>((held, ids.take()?.to_owned()))).transpose()?;
    Ok(Save {
        operation: call.operation,
        request_hash: chain::request(call.operation, &named.selector, arguments),
        transition,
        key: before.key.clone(),
        before: Some(before),
        why: call.why,
        vault: named.rules.vault,
        target: named.target,
        natural_key, values, body, payload, held, time, advice, revise,
    })
}

/// Whether Python takes one value for the other: a number for each number of its size, whatever its type, and a reference
/// for the same one in the other scheme (`==`, below `context_refs.stored_values`).
fn is_equal(one: &J, other: &J) -> bool {
    let whole = |value: &J| match value {
        J::Bool(value) => Some(i64::from(*value)),
        J::Int(value) => Some(*value),
        J::Float(value) if value.fract() == 0.0 && value.abs() < 9e18 => Some(*value as i64),
        _ => None,
    };
    match (one, other) {
        (J::Str(one), J::Str(other)) => links::emitted(one) == links::emitted(other),
        (J::Arr(one), J::Arr(other)) => one.len() == other.len() && one.iter().zip(other).all(|(one, other)| is_equal(one, other)),
        (J::Obj(entries), J::Obj(others)) => {
            let is_in_other = |(name, value): &(String, J)| other.get(name).is_some_and(|other| is_equal(value, other));
            entries.len() == others.len() && entries.iter().all(is_in_other)
        }
        _ => whole(one).zip(whole(other)).map_or(one == other, |(one, other)| one == other),
    }
}

/// Whether Python keeps each link of the value as it is, whatever pages there are: each is the stored reference of a page.
fn is_settled(value: &J) -> bool {
    match value {
        J::Str(text) => text.strip_prefix(PAGE).is_some_and(read::canonical_uuid),
        J::Arr(items) => items.iter().all(is_settled),
        value => *value == J::Null,
    }
}

/// The row that an id names, at the version that it names (`collection_refs.bound_row`). Python words the answer to an
/// id that is stale, or that names no row or more than one.
pub fn bound(store: &Connection, target: &Target, id: &str) -> Result<Present, Refusal> {
    let (head, _) = id.split_once('.').ok_or_else(|| back(ArgsUnported))?;
    let mut keys = store.prepare("SELECT item_key FROM item_rows WHERE collection_id=?")?;
    let mut keys = keys.query([&target.found.id])?;
    let (mut found, mut rows) = (Vec::new(), 0);
    while let Some(row) = keys.next()? {
        rows += 1;
        require(rows <= MAX_ROWS, CollectionShape)?;
        let key = row.get_ref(0)?.as_str().map_err(rusqlite::Error::from)?;
        if read::part_head(key) == head {
            found.push(key.to_owned());
        }
    }
    let [key] = found.as_slice() else { return Err(back(ArgsUnported)) };
    let present = Present::read(store, target, key)?.ok_or_else(|| back(ArgsUnported))?;
    let version = chain::item(&target.found.id, key, present.version, &present.payload);
    require(read::part_id(key, &version) == id, ArgsUnported)?;
    Ok(present)
}
