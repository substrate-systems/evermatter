//! A claim of a stored note that gains relations (`observe_memory` with `assess` and relations only).
//!
//! A line stays a line, and only gets a name when it has none. Under another kind than its own Python writes it anew at the
//! end of the note, below a heading of that kind and with the name that it had. A claim that has a heading already keeps
//! every byte. The relations are rows beside the text.

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::Value;

use super::args::{self, Detail, Observation, WireLink};
use super::claim::{Act, Asked, Claim};
use super::existing::{Edit, Held, Sides};
use super::names::{settled, Resolver};
use super::page::Side;
use super::relations::{self, Earlier, Link, Others};
use super::terminal::{Added, Note};
use super::unlinked::{is_told, without};
use super::{back, clock, is_reserved, observed_archive, require, stated, units, Namer, Vault, COMMAND, OPERATION};
use crate::derive::parse::split;
use crate::derive::text::lines;
use crate::derive::unicode::strip;
use crate::derive::units::{Form, Unit};
use crate::edge::text::observation::{self, ROWS};
use crate::edge::text::Body;
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};

const ACTION: &str = "link_observation";

/// The fields of `public_tools.EditNote` that this action takes. Another one gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Wire {
    note: String,
    why: String,
    #[serde(rename = "action")]
    _action: String,
    unit: Option<String>,
    span: Option<String>,
    links: Vec<WireLink>,
    kind: Option<String>,
    unlinked_reason: Option<String>,
    /// Python judges a review of this action.
    review: Option<String>,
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
    let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
    let wire = Wire::deserialize(&request.args).map_err(|_| back(ArgsUnported))?;
    // A preview commits nothing.
    require(wire.preview != Some(true) && wire.review.is_none() && is_told(&wire.why, rules), ArgsUnported)?;
    let asked = match (wire.unit, wire.span) {
        (Some(unit), None) => Asked::Unit(strip(&unit).to_owned()),
        (None, Some(words)) => Asked::Words(words),
        _ => return Err(back(ArgsUnported)),
    };
    let (Asked::Unit(text) | Asked::Read(text) | Asked::Words(text)) = &asked;
    require(!strip(text).is_empty(), ArgsUnported)?;
    let (names_kind, kind) = (wire.kind.is_some(), args::kind(wire.kind, inputs, rules)?);
    let reason = args::reason(wire.unlinked_reason)?;
    let links = args::links(wire.links)?;
    require(!links.is_empty(), ArgsUnported)?;

    settled(store, inputs, rules)?;
    let names = Resolver::over(store, inputs, rules)?;
    let path = names.page(&wire.note)?;
    let links = links.into_iter().map(|(label, target)| {
        // A replaced page gets a mark of its own.
        require(label != rules.replacement.relation, ArgsUnported)?;
        let (path, unit) = stated::end(store, &target, &path, names.names(), inputs)?;
        Ok(Link { label, path, unit })
    });
    let links = links.collect::<Result<Vec<_>, Refusal>>()?;
    let held = Held::load(store, inputs, path)?;
    let before = held.page(store, &vault, &held.text)?;
    let side = Side::of(&before, rules)?;
    let mut known = units(&before)?;
    let act = Act::Assess;
    let claim = Claim::plain(act, asked, wire.why);
    let old = claim.find(&side, &known, &held)?;
    require(old.unit.relations.is_empty(), PageUnported)?;
    let has_heading = old.unit.form == Form::Rich;
    let (anchor, unnamed) = match &old.unit.anchor {
        Some(anchor) => (anchor.clone(), None),
        None => {
            // Python writes the name below the heading, and the page then changes.
            require(!has_heading, PageUnported)?;
            let words = old.words()?;
            let namer = Namer { store, page: &before, note: &side, revision: held.base.revision };
            let name = namer.name(&words, None)?;
            (name.clone(), Some((name, old.references(&side)?)))
        }
    };
    require(!is_reserved(store, &side, &anchor)?, PageUnported)?;
    let mut moved = None;
    let text = if has_heading {
        // Such a claim keeps its kind, and Python refuses another one.
        require(!names_kind || kind.as_ref() == Some(&old.unit.kind), ArgsUnported)?;
        Some(Body::kept(held.text.stored.as_str()))
    } else if kind.is_none() {
        // This engine does not write the sources of a line into the header of its page.
        require(!relations::are_citations(&links, inputs, rules), ArgsUnported)?;
        match &unnamed {
            None => Some(Body::kept(held.text.stored.as_str())),
            Some((name, _)) => {
                let named = old.with_name(&held.text, name)?;
                observation::rebuilt(&held.text.stored, split(&named).body, &given.day)
            }
        }
    } else {
        let words = old.words()?;
        // The mark of a line that had a name goes with it, to the end of the block's one paragraph.
        let is_named = unnamed.is_none();
        require(!is_named || is_paragraph(&words.content), PageUnported)?;
        let content = if is_named { format!("{} ^{anchor}", words.content) } else { words.content.clone() };
        let claim = moved.insert(Observation { kind, content, ..words });
        observation::added(&without(&held.text, old.unit)?, claim, false, &anchor, &given.day)
    };
    let new = held.with(store, inputs, text)?;
    let after = held.page(store, &vault, &new.text)?;
    let units = units(&after)?;
    known.retain(|unit| !std::ptr::eq(*unit, old.unit));
    let (added, others): (Vec<&Unit>, Vec<&Unit>) =
        units.iter().partition(|unit| unit.anchor.as_ref() == Some(&anchor));
    let [added] = added[..] else { return Err(back(PageUnported)) };
    require(known.iter().map(|unit| &unit.identity).eq(others.iter().map(|unit| &unit.identity)), PageUnported)?;
    if let Some(moved) = &moved {
        require(says(added, old.unit, moved), PageUnported)?;
        require(added.block_names.iter().eq(unnamed.is_none().then_some(&anchor)), PageUnported)?;
    } else if !has_heading {
        require(added.form == Form::Compact && has_words(added, old.unit), PageUnported)?;
    }
    let note = Side::of(&after, rules)?;
    let (mut ids, mut others) = (given.ids(), Others::new(store, inputs, rules));
    let told = (given.audience.as_str(), Some(claim.why.as_str()));
    let relations = relations::changed(store, &note, (&anchor, Earlier::Stay), &links, &mut others, &mut ids, told)?;
    // Python saves nothing for a claim that has all of them.
    let is_written = moved.is_some() || unnamed.is_some();
    let relations = relations.filter(|gained| is_written || !gained.edges.is_empty()).ok_or_else(|| back(ArgsUnported))?;

    let note = Note { rules, inputs, side: &note, units: &units };
    let added = Added {
        step: act.step(),
        note,
        unit: added,
        suffix: None,
        dates: 0,
        replaced: None,
        warnings: &[],
        body: &new.text.body,
        before: &held.base.sha256,
        after: &after.source_hash,
        removed: moved.is_some().then(|| (old.unit, held.text.body.as_str(), old.name.clone())),
    };
    let [_, second] = clock(given)?;
    let archive = observed_archive(act.step(), &held, &after, Some(&relations.digest));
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
        has_judged: false,
        warnings: &[],
        archive,
        advice: &[],
    };
    let sides = Sides { request, store, vault: &vault, held: &held, before: &before, after: &after, note };
    sides.plan(names.names(), edit, new.body.clone(), others, ids, |semantic, _| added.leaf(semantic))
}

/// Whether a line of its own is one paragraph, and not a heading, a list or another block.
fn is_paragraph(line: &str) -> bool {
    let rest = line.trim_start_matches(|c: char| c.is_ascii_digit());
    let is_item = rest.len() < line.len() && rest.starts_with(['.', ')']);
    let opens = line.starts_with("[[") || line.starts_with(|c: char| c.is_alphanumeric());
    lines(line).len() == 1 && opens && !is_item
}

/// Whether the unit has the words of the line.
fn has_words(unit: &Unit, line: &Unit) -> bool {
    let keys = |unit: &Unit| -> Vec<String> { unit.categories.iter().map(|(_, key)| key.clone()).collect() };
    (&unit.content, &unit.tags, &unit.context) == (&line.content, &line.tags, &line.context) && keys(unit) == keys(line)
}

/// Whether the block says what the line said, and no more.
fn says(block: &Unit, line: &Unit, asked: &Observation) -> bool {
    block.form == Form::Rich
        && asked.kind.as_ref() == Some(&block.kind)
        && has_words(block, line)
        && block.relations.is_empty()
        && ROWS[4..].iter().all(|row| block.metadata.get(row).is_none())
}
