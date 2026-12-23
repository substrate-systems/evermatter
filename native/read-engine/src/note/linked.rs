//! A line of a stored note that gains relations (`observe_memory` with `assess` and relations only).
//!
//! A line has no place for a relation, so Python writes it anew at the end of the note, under a heading of its kind and
//! with the name that it had.
//!
//! A claim that has a heading already keeps every byte, and its relations stand in rows of their own. Such a call goes
//! back: the door gives the pages that a save writes their heat (`save_door.follow_saved`), and a plan has no way to
//! name a note that it leaves as it is, so the note's heat would be missing.

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::Value;

use super::args::{self, Detail, Observation, WireLink};
use super::claim::{Act, Asked, Claim};
use super::existing::{Edit, Held, Sides};
use super::names::{settled, Resolver};
use super::page::Side;
use super::relations::{self, Link, Others};
use super::terminal::{texts, Added, Note};
use super::unlinked::{answered, is_told, without};
use super::{back, clock, is_reserved, require, units, Namer, Vault, COMMAND, OPERATION};
use crate::derive::text::lines;
use crate::derive::unicode::strip;
use crate::derive::units::{Form, Unit};
use crate::edge::text::observation::{self, ROWS};
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};

const ACTION: &str = "link_observation";

/// The fields of `public_tools.EditNote` that this action takes. Another one gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wire {
    note: String,
    why: String,
    #[serde(rename = "action")]
    _action: String,
    unit: Option<String>,
    span: Option<String>,
    links: Vec<WireLink>,
    kind: Option<String>,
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
    require(wire.preview != Some(true) && is_told(&wire.why, rules), ArgsUnported)?; // a preview commits nothing
    let asked = match (wire.unit, wire.span) {
        (Some(unit), None) => Asked::Unit(strip(&unit).to_owned()),
        (None, Some(words)) => Asked::Words(words),
        _ => return Err(back(ArgsUnported)),
    };
    let (Asked::Unit(text) | Asked::Read(text) | Asked::Words(text)) = &asked;
    require(!strip(text).is_empty(), ArgsUnported)?;
    // Python refuses a line without a kind.
    let kind = args::kind(wire.kind, inputs, rules)?.ok_or_else(|| back(ArgsUnported))?;
    let reason = args::reason(wire.unlinked_reason)?;
    let links = args::links(wire.links)?;
    require(!links.is_empty(), ArgsUnported)?;

    settled(store, inputs, rules)?;
    let names = Resolver::over(store, inputs, rules)?;
    let path = names.page(&wire.note)?;
    let links = links.into_iter().map(|(label, target)| {
        // A replaced page gets a mark of its own.
        require(label != rules.replacement.relation, ArgsUnported)?;
        Ok(Link { label, path: names.target(&target)?, unit: None })
    });
    let links = links.collect::<Result<Vec<_>, Refusal>>()?;
    let held = Held::load(store, inputs, path)?;
    let before = held.page(store, &vault, &held.text)?;
    let side = Side::of(&before, rules)?;
    let mut known = units(&before)?;
    let act = Act::Assess;
    let claim = Claim { act, asked, has_tags: false, verdict: None, check_by: None, why: wire.why };
    let old = claim.find(&side, &known, &held)?;
    require(old.unit.form == Form::Compact && old.unit.relations.is_empty(), PageUnported)?;
    let words = old.words()?;
    let (anchor, unnamed) = match &old.unit.anchor {
        Some(anchor) => (anchor.clone(), None),
        None => {
            let namer = Namer { store, page: &before, note: &side, revision: held.base.revision };
            let name = namer.name(&words, None)?;
            (name.clone(), Some((name, old.references(&side)?)))
        }
    };
    require(!is_reserved(store, &side, &anchor)?, PageUnported)?;
    // The mark of a line that had a name goes with it, to the end of the block's one paragraph.
    let is_named = unnamed.is_none();
    require(!is_named || is_paragraph(&words.content), PageUnported)?;
    let content = if is_named { format!("{} ^{anchor}", words.content) } else { words.content.clone() };
    let observation = Observation { kind: Some(kind), content, ..words };

    known.retain(|unit| !std::ptr::eq(*unit, old.unit));
    let rest = without(&held.text, old.unit)?;
    let new = held.with(store, inputs, observation::added(&rest, &observation, false, &anchor, &given.day))?;
    let after = held.page(store, &vault, &new.text)?;
    let units = units(&after)?;
    let (added, others): (Vec<&Unit>, Vec<&Unit>) =
        units.iter().partition(|unit| unit.anchor.as_ref() == Some(&anchor));
    let [added] = added[..] else { return Err(back(PageUnported)) };
    require(known.iter().map(|unit| &unit.identity).eq(others.iter().map(|unit| &unit.identity)), PageUnported)?;
    require(says(added, old.unit, &observation) && added.block_names.iter().eq(is_named.then_some(&anchor)), PageUnported)?;
    let note = Side::of(&after, rules)?;
    let (mut ids, mut others) = (given.ids(), Others::new(store, inputs, rules));
    let told = (given.audience.as_str(), Some(claim.why.as_str()));
    let relations = relations::added(store, &note, &anchor, &links, &mut others, &mut ids, told)?;
    let removed = answered(&old, Note { rules, inputs, side: &side, units: &known }, &held)?;

    let note = Note { rules, inputs, side: &note, units: &units };
    let added = Added {
        step: act.step(),
        note,
        unit: added,
        suffix: None,
        dates: 0,
        warnings: &[],
        body: &new.text.body,
        before: &held.base.sha256,
        after: &after.source_hash,
    };
    let [_, second] = clock(given)?;
    let edit = Edit {
        command: COMMAND,
        operation: OPERATION,
        logged: (OPERATION, &second, format!("> Structured semantic-unit {} via observe_memory.", act.step())),
        stamp: &given.day,
        why: Some(claim.why.clone()),
        reason: reason.as_deref(),
        review: None,
        named: unnamed,
        relations: Some(relations),
        warnings: &[],
    };
    let sides = Sides { request, store, vault: &vault, held: &held, before: &before, after: &after, note };
    let leaf = |semantic| Ok(removed.clone().after(marked(added.leaf(semantic)?, &added.unit.block_names)));
    sides.plan(names.names(), edit, new.body.clone(), others, ids, leaf)
}

/// The answer with the marks of the unit's block, which stand after its place among equal units
/// (`SemanticUnit.to_dict`).
fn marked(mut leaf: J, marks: &[String]) -> J {
    if let (J::Obj(fields), false) = (&mut leaf, marks.is_empty()) {
        let unit = fields.iter_mut().find(|(key, _)| key == "unit");
        if let Some((_, J::Obj(unit))) = unit {
            let at = unit.iter().position(|(key, _)| key == "occurrence").map_or(unit.len(), |at| at + 1);
            unit.insert(at, ("block_names".to_owned(), texts(marks)));
        }
    }
    leaf
}

/// Whether a line of its own is one paragraph, and not a heading, a list or another block.
fn is_paragraph(line: &str) -> bool {
    let rest = line.trim_start_matches(|c: char| c.is_ascii_digit());
    let is_item = rest.len() < line.len() && rest.starts_with(['.', ')']);
    let opens = line.starts_with("[[") || line.starts_with(|c: char| c.is_alphanumeric());
    lines(line).len() == 1 && opens && !is_item
}

/// Whether the block says what the line said, and no more.
fn says(block: &Unit, line: &Unit, asked: &Observation) -> bool {
    let keys = |unit: &Unit| -> Vec<String> { unit.categories.iter().map(|(_, key)| key.clone()).collect() };
    block.form == Form::Rich
        && asked.kind.as_ref() == Some(&block.kind)
        && (&block.content, &block.tags, &block.context) == (&line.content, &line.tags, &line.context)
        && keys(block) == keys(line)
        && block.relations.is_empty()
        && ROWS[4..].iter().all(|row| block.metadata.get(row).is_none())
}
