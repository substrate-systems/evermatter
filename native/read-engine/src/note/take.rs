//! One open row of a note filled in (`set_take.set_take`): the edit of one line that the engine finds by its words.

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::Value;

use super::args::{self, has_plain_lines, is_plain, Detail};
use super::edit::{Pair, Writer, NEW_BODY};
use super::existing::{Archive, Edit, Held, Sides};
use super::names::{settled, Resolver};
use super::page::{stored, Side};
use super::relations::Others;
use super::rules::Rules;
use super::stated::rows;
use super::terminal::{object, texts, Note};
use super::unlinked::is_told;
use super::{back, clock, logged, require, units, Vault};
use crate::derive::text::is_line_end;
use crate::derive::unicode::strip;
use crate::edge::text::edited::{self, edited};
use crate::edge::text::take::filled;
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, DerivationBehind, PageUnported, VaultLayout};
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};

const ACTION: &str = "fill_row";
/// How the audit rows name the save, and how its history and the log do.
const COMMAND: &str = "edit_memory";
const OPERATION: &str = "edit";

/// The fields of `public_tools.EditNote` that this action takes. Another one gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Wire {
    note: String,
    why: String,
    #[serde(rename = "action")]
    _action: String,
    row: String,
    take: String,
    overwrite: Option<bool>,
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
    let (inputs, rules) = (&*vault.inputs, &vault.rules);
    let wire = Wire::deserialize(&request.args).map_err(|_| back(ArgsUnported))?;
    require(wire.preview != Some(true) && wire.review.is_none(), ArgsUnported)?; // it commits nothing
    let (why, value) = (strip(&wire.why), strip(&wire.take));
    // The log writes a link in another way, and quotes each line of what it is told.
    require(is_told(&wire.why, rules) && !why.contains("[[") && !why.contains(is_line_end), ArgsUnported)?;
    require(!strip(&wire.row).is_empty() && !value.is_empty() && !value.contains(is_line_end), ArgsUnported)?;
    let reason = args::reason(wire.unlinked_reason)?;
    settled(store, inputs, rules)?;
    stands(store, rules)?;
    let names = Resolver::over(store, inputs, rules)?;
    let held = Held::load(store, inputs, names.page(&wire.note)?)?;
    let body = edited::body(&held.text.stored);
    // Python tells the caller which rows match, or that none does.
    let found = filled(body, &wire.row, value, wire.overwrite == Some(true));
    let (old_text, new_text) = found.ok_or_else(|| back(ArgsUnported))?;
    require(is_plain(&new_text, rules) && has_plain_lines(&new_text), ArgsUnported)?;
    let row = new_text.clone();
    let writer = Writer { store, rules, inputs, names: names.names() };
    let (body, warnings) = writer.replaced(body, &Pair { old_text, new_text, replace_all: None })?;
    let times = clock(&request.given)?;
    let [_, second] = &times;
    let new = held.with(store, inputs, edited(&held.text.stored, &body, second, None))?;
    require(new.text.body != held.text.body, PageUnported)?; // such an edit has no entry in the history

    let (before, after) = (held.page(store, &vault, &held.text)?, held.page(store, &vault, &new.text)?);
    let (note, units) = (Side::of(&after, rules)?, units(&after)?);
    require(!units.is_empty(), PageUnported)?; // Python keeps no note without a unit
    let note = Note { rules, inputs, side: &note, units: &units };
    let told = [rows(&before, rules)?.0, rows(&after, rules)?.0];
    let told = ([&*told[0], &told[1]], Vec::new());
    let record = logged::edited(&held, &after, rules, (OPERATION, &wire.why), &times, told)?;
    let told = format!("> Edit via evermatter. {why} Changed: body (surgical).{record}");
    let edit = Edit {
        command: COMMAND,
        operation: OPERATION,
        logged: (OPERATION, second, told),
        stamp: second,
        why: Some(wire.why.clone()),
        reason: reason.as_deref(),
        review: None,
        relations: None,
        has_judged: false,
        named: None,
        warnings: &warnings,
        archive: Archive::Token(logged::edit_token(&held, &after, (OPERATION, &wire.why), second)),
        advice: &NEW_BODY,
    };
    let sides = Sides { request, store, vault: &vault, held: &held, before: &before, after: &after, note };
    let leaf = |semantic: J, warnings: &[String]| {
        let path = J::str(&held.path);
        Ok(object(vec![("path", path), ("row", J::str(&row)), ("warnings", texts(warnings)), ("semantic", semantic)]))
    };
    let others = Others::new(store, inputs, rules);
    sides.plan(names.names(), edit, new.body.clone(), others, request.given.ids(), leaf)
}

/// Refuses where Python would bring an index page up to date with this edit: one of them changed, or the pages that
/// they count did.
fn stands(store: &Connection, rules: &Rules) -> Result<(), Refusal> {
    let listing = rules.listing.as_ref().ok_or_else(|| back(VaultLayout))?;
    for (page, sha256) in &listing.pages {
        require(stored(store, page)?.is_some_and(|held| held.base.sha256 == *sha256), VaultLayout)?;
    }
    require(listing.census.stands(store)?, DerivationBehind)
}
