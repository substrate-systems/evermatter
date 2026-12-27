//! A new row of a collection (`record_inputs.append`).

use rusqlite::{params, Connection};
use serde::Deserialize;
use serde_json::{Map, Value};

use super::row::Before;
use super::{
    chain, governance, is_plain, is_reason, keys, object, revise, timeline, transition, values, Named, Profile, Save,
};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape};
use crate::records::from_value;
use crate::save::terminal::dashed;
use crate::save::{Refusal, Request};

/// The public arguments of `add_record`, and of `add_plan_item`, which takes fewer.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Call {
    collection: String,
    item: Value,
    why: String,
    body: Option<String>,
    hold: Option<bool>,
    /// A refused row that this one goes on from. The call gives the fields that change.
    held: Option<String>,
    effective_at: Option<String>,
    options: Option<Options>,
    /// How much of the answer the caller sees. The answer that is stored is the same.
    #[serde(rename = "detail")]
    _detail: Option<crate::save::wire::Detail>,
    new_collection: Option<super::create::Declared>,
    sensitivity: Option<Vec<String>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(dead_code)] // The planner uses the same append path after this narrower frame is checked.
pub(super) struct PlanCall {
    collection: String,
    item: Map<String, Value>,
    why: String,
    body: Option<String>,
    detail: Option<crate::save::wire::Detail>,
}

/// The rare settings of `add_record`.
#[derive(Default, Deserialize)]
pub(super) struct Options {
    /// The fields of the item that the collection lacks and gets.
    new_fields: Option<Vec<String>>,
    item_key: Option<String>,
    expected_container_hash: Option<String>,
    references: Option<std::collections::BTreeMap<String, String>>,
    delivery: Option<Map<String, Value>>,
    /// The public tool leaves the names of the settings open, so Python judges any other one.
    #[serde(flatten)]
    more: Map<String, Value>,
}

pub fn record(request: &Request, store: &Connection) -> Result<Save, Refusal> {
    let call: Call = serde_json::from_value(request.args.clone()).map_err(|_| back(ArgsUnported))?;
    decide(request, store, call, Profile::Records)
}

pub fn plan(request: &Request, store: &Connection) -> Result<Save, Refusal> {
    let call: Call = serde_json::from_value(request.args.clone()).map_err(|_| back(ArgsUnported))?;
    require(call.hold.is_none() && call.held.is_none() && call.effective_at.is_none() && call.options.is_none(), ArgsUnported)?;
    decide(request, store, call, Profile::Planning)
}

fn decide(request: &Request, store: &Connection, call: Call, profile: Profile) -> Result<Save, Refusal> {
    let options = call.options.unwrap_or_default();
    let is_known = call.new_collection.is_none() && call.sensitivity.is_none()
        && options.item_key.is_none() && options.expected_container_hash.is_none() && options.references.is_none()
        && options.delivery.is_none() && options.more.is_empty();
    require(is_known && is_reason(&call.why), ArgsUnported)?;
    let mut named = Named::read(request, store, &call.collection, profile)?;
    let mut ids = request.given.ids();
    let sent = from_value(&call.item).ok_or_else(|| back(ArgsUnported))?;
    let revise = revise::wanted(request, store, &mut named, &mut ids, options.new_fields, &sent, &call.why, call.held.is_some())?;
    let target = &named.target;
    let held = named.held(store, call.held.as_deref(), "append")?;
    let mut given = named.fields(&sent, held.as_ref(), "item")?;
    named.rules.plans.iter().for_each(|rules| rules.complete(&mut given));
    let fields: Vec<String> = given.iter().map(|(name, _)| name.clone()).collect();
    let mut values = values::accepted(store, target, &mut named.links, given, &fields, None)?;
    let body = call.body.as_deref().or(held.as_ref().and_then(|held| held.text("body"))).unwrap_or_default().to_owned();
    require(is_plain(&body), ArgsUnported)?;

    let natural_key = target.natural_key(&values)?;
    let key = match &natural_key {
        Some(text) => keys::derived(&target.found.id, text).ok_or_else(|| back(CollectionShape))?,
        None => dashed(ids.take()?)?,
    };
    // Python answers a call for a row that is there. A row that was taken back comes back.
    let is_present: bool = store.query_row(
        "SELECT EXISTS(SELECT 1 FROM items WHERE collection_id=? AND (item_key=? OR natural_key=?))",
        params![target.found.id, key, natural_key],
        |row| row.get(0),
    )?;
    require(!is_present, ArgsUnported)?;
    let before = Before::read(store, target, &key)?;
    if let Some(rules) = &named.rules.plans {
        rules.check(store, target, &key, None, &mut values)?;
    }
    // A row that comes back also loses the fields that the call leaves out.
    let mut placed: Vec<String> = values.iter().map(|(name, _)| name.clone()).collect();
    let row = before.as_ref().map(|before| {
        let gone = before.values.iter().map(|(name, _)| name).filter(|name| !placed.contains(name)).cloned().collect::<Vec<_>>();
        placed.extend(gone);
        timeline::Before {
            conn: store, stored: &target.found.stored, row: before.row, values: &before.values, is_retracted: true,
        }
    });
    let time = timeline::place(&mut values, &placed, call.effective_at.as_deref(), request.given.at_ns, row.as_ref())?;
    // A row that comes back may keep a value that it had, which may be one that only Python stores.
    let values = values::checked(&target.found.fields, values, target.is_filed)?;
    let payload = target.payload(&key, &values, &body)?;

    let mut arguments = vec![
        ("item", sent), ("item_key", J::Null), ("expected_container_hash", J::Null), ("why", J::str(&call.why)),
        ("body", call.body.map_or(J::Null, J::Str)), ("delivery", J::Null), ("hold", J::Bool(call.hold.unwrap_or(true))),
        ("held", call.held.map_or(J::Null, J::Str)), ("sources", J::Arr(Vec::new())),
    ];
    arguments.extend(call.effective_at.map(|text| ("effective_at", J::Str(text))));
    let transition = transition(ids.take()?);
    // The last id: once Python took the page away, no row shows it.
    let held = held.map(|held| Ok::<_, Refusal>((held, ids.take()?.to_owned()))).transpose()?;
    let mut advice = named.links.notes();
    advice.extend(governance::report(&named.links.rules, target, &values)?);
    Ok(Save {
        operation: "append",
        request_hash: chain::request("append", &named.selector, object(arguments)),
        transition,
        before,
        why: call.why,
        vault: named.rules.vault,
        target: named.target,
        links: named.links,
        key, natural_key, values, body, payload, held, time, advice, revise,
    })
}
