//! One unit of a stored note taken away (`observe_memory` with `remove`).
//!
//! The section that held the unit keeps its heading, and the relations of the unit are retired in the same commit. A
//! unit that a link may name goes back: Python tells the caller which pages now link to nothing.

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::Value;

use super::args::{self, has_plain_lines, is_plain, Detail};
use super::claim::{byte, Act, Asked, Claim, Old};
use super::existing::{Edit, Held, Sides};
use super::names::{settled, waiting, Resolver};
use super::page::{fingerprint, reference, Side};
use super::relations::{known, Added as Change, Edge, Others, COMPACT};
use super::rules::Rules;
use super::terminal::{Added, Note};
use super::{back, clock, require, units, Namer, Vault, COMMAND, OPERATION};
use crate::derive::page::{MEMORY, STORED_MEMORY};
use crate::derive::parse::Reading;
use crate::derive::pyjson::dumps;
use crate::derive::unicode::strip;
use crate::derive::units::{Form, Unit};
use crate::edge::text::observation::{self, LEVEL};
use crate::json::J;
use crate::model::{RelationChange, RelationId, Retirement};
use crate::protocol::Reason::{ArgsUnported, DerivationBehind, PageUnported};
use crate::read::part_id;
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};
use crate::sha256::hex_digest;

const ACTION: &str = "remove_observation";
/// How the log and the answer name it.
const STEP: &str = "remove";

/// The fields of `public_tools.EditNote` that this action takes. Another one gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wire {
    note: String,
    why: String,
    #[serde(rename = "action")]
    _action: String,
    observation: String,
    /// The store's revision of the page that the caller read.
    expected_revision: Option<i64>,
    unlinked_reason: Option<String>,
    preview: Option<bool>,
    /// How long the reply is. The door makes the reply from the stored terminal.
    #[serde(rename = "detail")]
    _detail: Option<Detail>,
}

pub fn is_asked(args: &Value) -> bool {
    args.get("action").and_then(Value::as_str) == Some(ACTION)
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules, given) = (&*vault.inputs, &*vault.rules, &request.given);
    let wire = Wire::deserialize(&request.args).map_err(|_| back(ArgsUnported))?;
    require(wire.preview != Some(true) && is_told(&wire.why, rules), ArgsUnported)?; // there is no preview
    require(!strip(&wire.observation).is_empty(), ArgsUnported)?;
    let reason = args::reason(wire.unlinked_reason)?;

    settled(store, inputs, rules)?;
    let names = Resolver::over(store, inputs, rules)?;
    let held = Held::load(store, inputs, names.page(&wire.note)?)?;
    require(wire.expected_revision.is_none_or(|revision| revision == held.base.revision), ArgsUnported)?;
    require(!is_linked(store, &held.path, rules)?, PageUnported)?;
    let before = held.page(store, &vault, &held.text)?;
    let side = Side::of(&before, rules)?;
    let all = units(&before)?;
    let asked = Asked::Read(wire.observation);
    let claim = Claim { act: Act::Update, asked, has_tags: false, verdict: None, check_by: None, why: wire.why };
    let old = claim.find(&side, &all, &held)?;
    let unit = old.unit;
    require(unit.relations.is_empty() && unit.block_names.is_empty(), PageUnported)?;
    require(unit.form == Form::Compact || unit.level == Some(LEVEL), PageUnported)?;
    // A unit without a name gets one all the same: what a reader called it leads there, and to no other unit.
    let unnamed = match &unit.anchor {
        Some(_) => None,
        None => {
            let namer = Namer { store, page: &before, note: &side, revision: held.base.revision };
            Some((namer.name(&old.words()?, None)?, old.references(&side)?))
        }
    };
    let (gone, kept) = parted(&held.edges, &held.path, unit.anchor.as_deref());
    // The history also names a unit that nothing replaces any more.
    let is_replacement = |edge: &Edge| edge.source.0 == edge.target.0 && edge.target.1.is_some();
    require(!gone.iter().any(is_replacement), PageUnported)?;
    let relations = retired(store, &side, unit, gone, (&given.audience, &claim.why))?;
    // The note without the relations that go with the unit.
    let held = Held { edges: kept, ..Held::load(store, inputs, held.path.clone())? };

    let rest = without(&held.text, unit)?;
    let body = &rest[held.text.stored.len() - held.text.body.len()..];
    let new = held.with(store, inputs, observation::rebuilt(&held.text.stored, body, &given.day))?;
    let after = held.page(store, &vault, &new.text)?;
    let left = units(&after)?;
    // Python refuses to leave a note without any unit.
    require(!left.is_empty(), PageUnported)?;
    let others = all.iter().filter(|other| !std::ptr::eq(**other, unit));
    require(others.map(|unit| &unit.identity).eq(left.iter().map(|unit| &unit.identity)), PageUnported)?;
    let removed = answered(&old, Note { rules, inputs, side: &side, units: &all }, &held)?;
    let note = Side::of(&after, rules)?;
    let [_, second] = clock(given)?;
    let edit = Edit {
        command: COMMAND,
        operation: OPERATION,
        logged: (OPERATION, &second, format!("> Structured semantic-unit {STEP} via observe_memory.")),
        stamp: &given.day,
        why: Some(claim.why.clone()),
        reason: reason.as_deref(),
        review: None,
        named: unnamed,
        relations,
        warnings: &[],
    };
    let note = Note { rules, inputs, side: &note, units: &left };
    let sides = Sides { request, store, vault: &vault, held: &held, before: &before, after: &after, note };
    let leaf = |semantic| {
        let leaf = J::obj([
            ("operation", J::str(STEP)),
            ("path", J::str(&held.path)),
            ("mutated", J::Bool(true)),
            ("before_hash", J::str(&held.base.sha256)),
            ("after_hash", J::str(&after.source_hash)),
            ("semantic", semantic),
        ]);
        Ok(removed.clone().after(leaf))
    };
    sides.plan(names.names(), edit, new.body.clone(), Others::new(store, inputs, rules), given.ids(), leaf)
}

/// Whether the call says why, in words that Python stores as they are.
pub fn is_told(why: &str, rules: &Rules) -> bool {
    is_plain(why, rules) && has_plain_lines(why) && !strip(why).is_empty()
}

/// Whether a link may name a unit of the page (`unit_references.visible_referrers`).
fn is_linked(store: &Connection, path: &str, rules: &Rules) -> Result<bool, Refusal> {
    require(waiting(store, rules)?.is_empty(), DerivationBehind)?;
    let link = "SELECT 1 FROM graph_unit_links WHERE fragment != '' AND ?1 IN (target_path, source_path)";
    Ok(store.prepare(link)?.exists([path])?)
}

/// The relations of the note's unit with this name, and those of the rest of the note.
fn parted(edges: &[Edge], path: &str, anchor: Option<&str>) -> (Vec<Edge>, Vec<Edge>) {
    let is_it = |page: &str, name: Option<&str>| page == path && name.is_some() && name == anchor;
    edges.iter().cloned().partition(|Edge { source, target, .. }| {
        is_it(&source.0, Some(&source.1)) || is_it(&target.0, target.1.as_deref())
    })
}

/// `unit_edges.plan_retire`.
fn retired(
    store: &Connection,
    note: &Side,
    unit: &Unit,
    gone: Vec<Edge>,
    (actor, why): (&str, &str),
) -> Result<Option<Change>, Refusal> {
    let Some(anchor) = unit.anchor.as_deref().filter(|_| !gone.is_empty()) else { return Ok(None) };
    require(known(store, note, anchor)?.is_some(), PageUnported)?;
    let mut ids: Vec<String> = gone.into_iter().map(|edge| edge.id).collect();
    ids.sort();
    let digest = hex_digest(dumps(&J::Arr(ids.iter().map(J::str).collect()), COMPACT).as_bytes());
    let change = RelationChange {
        actor: actor.to_owned(),
        reason: Some(why.to_owned()),
        retired: ids.into_iter().map(|id| Retirement { id: RelationId(id), successor: None }).collect(),
        seen_at: store.query_row("SELECT revision FROM store_mode WHERE id = 1", [], |row| row.get(0))?,
        ..RelationChange::default()
    };
    Ok(Some(Change { change, edges: Vec::new(), reads: Vec::new(), digest }))
}

/// The page without the unit and without the line break after it (`_remove_unit`). Refuses a page where the header
/// that Python puts back depends on what is taken away.
pub fn without(text: &Reading, unit: &Unit) -> Result<String, Refusal> {
    let header = text.stored.strip_suffix(text.body.as_str()).ok_or_else(|| back(PageUnported))?;
    let (start, end) = (byte(&text.body, unit.span.start), byte(&text.body, unit.span.end));
    let rest = text.body[end..].strip_prefix('\n').unwrap_or(&text.body[end..]);
    let rest = format!("{header}{}{rest}", &text.body[..start]);
    let has_rule = |stored: &str| stored.contains("\n---\n\n");
    require(has_rule(&rest) == has_rule(&text.stored), PageUnported)?;
    Ok(rest)
}

/// What the answer says of a unit that is no longer where it was.
#[derive(Clone)]
pub struct Removed([(&'static str, J); 3]);

impl Removed {
    /// The answer `leaf` with it.
    pub fn after(self, leaf: J) -> J {
        let J::Obj(mut fields) = leaf else { return leaf };
        fields.extend(self.0.map(|(key, value)| (key.to_owned(), value)));
        J::Obj(fields)
    }
}

/// `note` is the note as it was.
pub fn answered(old: &Old, note: Note, held: &Held) -> Result<Removed, Refusal> {
    let reads = Added {
        step: STEP,
        note,
        unit: old.unit,
        suffix: None,
        dates: 0,
        warnings: &[],
        body: &held.text.body,
        before: &held.base.sha256,
        after: &held.base.sha256,
    };
    let of = |scheme| reference(scheme, &note.side.id, Some(&old.name));
    let own = of(MEMORY);
    let J::Obj(mut fields) = reads.unit()? else { return Err(back(PageUnported)) };
    for (key, value) in &mut fields {
        match key.as_str() {
            "unit_ref" => *value = J::str(&own),
            // Its place among the units of the same words (`page::fingerprint` takes the last one's print).
            "occurrence" if old.unit.anchor.is_none() => *value = J::Int(old.unit.identity.fingerprints.len() as i64),
            _ => {}
        }
    }
    let unit = J::Obj(fields);
    let id = part_id(&of(STORED_MEMORY), fingerprint(old.unit)?);
    Ok(Removed([("removed_unit_ref", J::str(&own)), ("removed_unit_id", J::Str(id)), ("removed_unit", unit)]))
}
