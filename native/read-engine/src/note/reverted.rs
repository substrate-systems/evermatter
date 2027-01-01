//! A stored note put back as it stood before one of its changes (`edit.revert`, `compiled_history.revision`).
//!
//! The history keeps the whole text that each change replaced. Python shows an old text only if a caller may see each
//! page that it names, and that no secret is in it. It words the refusal of a revision that it does not show, so a text
//! that names a page, or that may hold a secret, gives the call back.
//!
//! Python opens the page for it as a reader does (`commands.read_memory_stored`), so the plan leaves the door a read to
//! log (`save_door.follow_saved`).

use std::path::Path;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{Map, Value};

use super::args::{self, is_plain, Detail};
use super::existing::{Archive, Edit, Held, Sides};
use super::names::{settled, Resolver};
use super::page::{note_type, stored, Side};
use super::relations::Others;
use super::review::{self, Previewed};
use super::rules::Rules;
use super::stated::{gained, rows};
use super::terminal::{object, texts, Note};
use super::unlinked::is_told;
use super::{back, clock, links, logged, require, units, Vault};
use crate::derive::page::{MEMORY, STORED_MEMORY};
use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
use crate::derive::text::is_line_end;
use crate::derive::unicode::{casefold, strip};
use crate::derive::value::V;
use crate::edge::text::edited::{self, edited};
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, PageUnported, VaultLayout};
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};
use crate::sha256::hex_digest;

const ACTION: &str = "revert";
/// How the audit rows name the save, and how its history and the log do.
const COMMAND: &str = "edit_memory";
const OPERATION: &str = "edit";
/// `compiled_history.ENTRY_VERSION`, and the operation whose entries hold the text of another page (`FOLD_OPERATION`).
const VERSION: i64 = 1;
const FOLD: &str = "episode_fold";
/// The field that each save sets.
const UPDATED: &str = "updated";
/// What stands before the name of a protected file (`raw_protection.PREFIX`).
const PROTECTED: &str = "__exomem_raw_v1__";
/// The folders of what governance withholds by path (`policy.GOVERNANCE_DIRNAME`, `lifecycle.TOMBSTONE_DIR`).
const WITHHELD: &str = "_Governance/deletion-tombstones";
/// The managed folder of the other layout, in which an older vault may still keep them (`policy.governance_root`).
const OTHER: &str = "Knowledge Base";
/// The lengths of a card number that is written as one run of digits.
const CARD: std::ops::RangeInclusive<usize> = 14..=19;
/// The digits in each group of one that is written in groups.
const GROUPS: [&[usize]; 4] = [&[4, 4, 4, 4], &[4, 4, 4, 4, 3], &[4, 6, 4], &[4, 6, 5]];

/// The fields of `public_tools.EditNote` that this action takes. Another one gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Wire {
    note: String,
    why: String,
    #[serde(rename = "action")]
    _action: String,
    revision: String,
    retire_units: Option<Vec<String>>,
    unlinked_reason: Option<String>,
    review: Option<String>,
    preview: Option<bool>,
    /// How long the reply is. The door makes the reply from the stored terminal.
    #[serde(rename = "detail")]
    _detail: Option<Detail>,
}

/// What an entry of the history says of the change that replaced its text (`edge::text::history`).
#[derive(Deserialize)]
struct Kept {
    version: i64,
    parent_ref: String,
    path: String,
    operation: String,
    before_hash: String,
    reason: Option<String>,
    prior: Prior,
    #[serde(rename = "actor")]
    _actor: Map<String, Value>,
    #[serde(rename = "affected_units")]
    _units: Vec<Map<String, Value>>,
    binding: Option<Value>,
}

#[derive(Deserialize)]
struct Prior {
    source: String,
}

/// The part of the state that says whether a policy decides who sees which page.
#[derive(Deserialize)]
struct Inputs {
    policy: Policy,
}

#[derive(Deserialize)]
struct Policy {
    scopes: Vec<Value>,
}

pub fn is_asked(args: &Value) -> bool {
    args.get("action").and_then(Value::as_str) == Some(ACTION)
}

/// What the page says after it depends on the revision that the call names, so the call is what a refusal of the page
/// names.
fn asked<T>(made: Result<T, Refusal>) -> Result<T, Refusal> {
    made.map_err(|refusal| match refusal {
        Refusal::Engine(PageUnported) => back(ArgsUnported),
        other => other,
    })
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules) = (&*vault.inputs, &vault.rules);
    let wire = Wire::deserialize(&request.args).map_err(|_| back(ArgsUnported))?;
    require(wire.preview != Some(true), ArgsUnported)?; // it commits nothing
    let why = strip(&wire.why);
    // The log writes a link in another way, and quotes each line of what it is told.
    require(is_told(&wire.why, rules) && !why.contains("[[") && !why.contains(is_line_end), ArgsUnported)?;
    let given = args::reason(wire.unlinked_reason)?;
    let preview = wire.review.map(Previewed::read).transpose()?;
    require(is_version(&wire.revision), ArgsUnported)?;

    settled(store, inputs, rules)?;
    // Python brings the index pages up to date on every edit.
    rules.listing.as_ref().ok_or_else(|| back(VaultLayout))?.check(store)?;
    let names = Resolver::over(store, inputs, rules)?;
    let held = Held::load(store, inputs, names.page(&wire.note)?)?;
    let mut times = clock(&request.given)?;
    if let Some(preview) = &preview {
        times[1] = preview.stamp(request.given.at_ns)?.to_owned();
    }
    let [_, second] = &times;

    let before = asked(held.page(store, &vault, &held.text))?;
    let was = asked(Side::of(&before, rules))?;
    let policy = request.stated::<Inputs>("inputs")?.policy;
    require(policy.scopes.is_empty() && !is_withheld(rules)?, ArgsUnported)?;
    let prior = kept(store, rules, (&held.path, &was.id), &wire.revision)?;
    let new = asked(held.with(store, inputs, edited(&prior, edited::body(&prior), second, None)))?;
    let after = asked(held.page(store, &vault, &new.text))?;
    require(before.title == after.title && keeps_fields(&held.text.fields, &new.text.fields, rules)?, ArgsUnported)?;
    // Python keeps no history of an edit that changes nothing but the time, and refuses one that changes nothing.
    let is_new = new.text.body != held.text.body || !names_of(&held.text.fields, &new.text.fields).is_empty();
    require(is_new, ArgsUnported)?;
    if asked(args::retires(wire.retire_units.as_deref(), &new.text.body))? {
        require(!links::may_name_a_unit(store, &inputs.layout, rules, &held.path)?, ArgsUnported)?;
    }

    let (note, units) = (asked(Side::of(&after, rules))?, asked(units(&after))?);
    require(was.id == note.id, ArgsUnported)?;
    // Python keeps no note without a unit. The page of an Entity may have none.
    require(!units.is_empty() || !note_type(&after, rules)?.1.is_compiled, ArgsUnported)?;
    let mut warnings = Vec::new();
    let reason = review::kept(given.as_deref(), &after, rules, &mut warnings)?;
    let note = Note { rules, inputs, side: &note, units: &units };
    let mut others = Others::new(store, inputs, rules);
    let told = [asked(rows(&before, rules))?.0, asked(rows(&after, rules))?.0];
    let sides = (Some((told[0].as_slice(), &was)), (told[1].as_slice(), note.side));
    let gained = asked(gained(sides.0, sides.1, names.names(), &mut others))?;
    let record = logged::edited(&held, &after, rules, (OPERATION, &wire.why), &times, ([&told[0], &told[1]], gained))?;
    let changed = format!("page (reverted to before {})", wire.revision);
    let told = format!("> Edit via evermatter. {why} Changed: {changed}.{record}");
    let edit = Edit {
        command: COMMAND,
        operation: OPERATION,
        logged: (OPERATION, second, told),
        stamp: second,
        why: Some(wire.why.clone()),
        reason,
        review: preview.as_ref(),
        relations: None,
        has_judged: true,
        named: None,
        warnings: &warnings,
        archive: Archive::Token(logged::edit_token(&held, &after, (OPERATION, &wire.why), second)),
        advice: &[],
    };
    let (vault, held, before, after) = (&vault, &held, &before, &after);
    let sides = Sides { request, store, vault, held, before, after, note };
    let leaf = |semantic: J, warnings: &[String]| {
        Ok(object(vec![("path", J::str(&held.path)), ("warnings", texts(warnings)), ("semantic", semantic)]))
    };
    let mut plan = asked(sides.plan(names.names(), edit, new.body.clone(), others, request.given.ids(), leaf))?;
    plan.intents.push(J::obj([("read", J::str(&held.path))]));
    Ok(plan)
}

/// Whether the text is a name that the history gives an entry (`registry_history.VERSION_RE`).
fn is_version(text: &str) -> bool {
    let form = "00000000T000000000000Z-xxxxxxxx";
    let fits = |(c, form): (char, char)| match form {
        '0' => c.is_ascii_digit(),
        'x' => matches!(c, '0'..='9' | 'a'..='f'),
        mark => c == mark,
    };
    text.len() == form.len() && text.chars().zip(form.chars()).all(fits)
}

/// The text of the page before the change that the history names so (`compiled_history._admitted_entry`).
fn kept(store: &Connection, rules: &Rules, (path, id): (&str, &str), version: &str) -> Result<String, Refusal> {
    let folder = hex_digest(format!("{STORED_MEMORY}{id}").as_bytes());
    let entry = stored(store, &format!("{}/{folder}/{version}.json", rules.history))?;
    let entry = entry.ok_or_else(|| back(ArgsUnported))?.text;
    let kept: Kept = serde_json::from_str(&entry).map_err(|_| back(ArgsUnported))?;
    let is_of = [MEMORY, STORED_MEMORY].iter().any(|scheme| kept.parent_ref.strip_prefix(scheme) == Some(id));
    let is_whole = hex_digest(kept.prior.source.as_bytes()) == kept.before_hash;
    require(kept.version == VERSION && is_of && is_whole && kept.path == path, ArgsUnported)?;
    require(kept.operation != FOLD && kept.binding.is_none() && !has_card(&entry), ArgsUnported)?;
    for text in [Some(&kept.prior.source), kept.reason.as_ref()].into_iter().flatten() {
        // Python looks for secrets in the entry as JSON.
        require(is_open(text) && is_plain(text, rules), ArgsUnported)?;
        require(is_plain(&dumps(&J::str(text), UNICODE_COMPACT), rules), ArgsUnported)?;
    }
    Ok(kept.prior.source)
}

/// Whether the text names no page and no file by a link, a reference or a path. Python resolves each of these before it
/// shows an old text, and most of them it does not show (`egress.direct_text_references_verdict`).
fn is_open(text: &str) -> bool {
    !text.contains("[[") && !text.contains(['/', '%']) && !casefold(text).contains(PROTECTED)
}

/// Whether the vault may have paths that nobody sees, because governance took their pages away.
fn is_withheld(rules: &Rules) -> Result<bool, Refusal> {
    let managed = rules.history.rsplitn(3, '/').nth(2).unwrap_or_default(); // the history is two folders below it
    for folder in [managed, OTHER] {
        match Path::new(&rules.vault).join(folder).join(WITHHELD).symlink_metadata() {
            Ok(_) => return Ok(true),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(_) => return Err(back(VaultLayout)),
        }
    }
    Ok(false)
}

/// Whether the entry may hold a card number. Hashes and ids have long runs of digits, so the check digit counts here.
fn has_card(entry: &str) -> bool {
    let is_part = |c: char| c.is_ascii_digit() || matches!(c, ' ' | '\u{a0}' | '-');
    entry.split(|c: char| !is_part(c)).any(|run| {
        let parts: Vec<&str> = run.split(|c: char| !c.is_ascii_digit()).collect();
        let is_card = |group: &[&str], lengths: &[usize]| {
            group.iter().map(|part| part.len()).eq(lengths.iter().copied()) && has_check_digit(&group.concat())
        };
        let is_grouped = GROUPS.iter().any(|lengths| parts.windows(lengths.len()).any(|group| is_card(group, lengths)));
        is_grouped || parts.iter().any(|part| CARD.contains(&part.len()) && has_check_digit(part))
    })
}

/// The check of the last digit of a card number (`capture_redaction._luhn_valid`).
fn has_check_digit(digits: &str) -> bool {
    let sum = digits.bytes().rev().enumerate().map(|(place, digit)| {
        let digit = u32::from(digit - b'0') << (place % 2);
        if digit > 9 { digit - 9 } else { digit }
    });
    sum.sum::<u32>() % 10 == 0
}

/// The fields whose values the two headers do not share, but for the time of the save.
fn names_of<'v>(old: &'v V, new: &'v V) -> Vec<&'v V> {
    let entries = |fields: &'v V| if let V::Map(entries) = fields { entries.as_slice() } else { &[] };
    let lacks = |other: &'v V, (name, value): &(V, V)| {
        !entries(other).iter().any(|(theirs, held)| theirs == name && held == value) && name.as_str() != Some(UPDATED)
    };
    let (gone, come) = (entries(old).iter().filter(|field| lacks(new, field)), entries(new).iter());
    gone.chain(come.filter(|field| lacks(old, field))).map(|(name, _)| name).collect()
}

/// Whether both headers agree on each field that Python keeps to itself, and on what the page is.
fn keeps_fields(old: &V, new: &V, rules: &Rules) -> Result<bool, Refusal> {
    let kept = rules.fields.as_ref().ok_or_else(|| back(ArgsUnported))?;
    let is_kept = |name: &V| name.as_str().is_none_or(|name| name == "status" || kept.contains(&casefold(strip(name))));
    Ok(!names_of(old, new).into_iter().any(is_kept))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a version that names another file than an entry of the page's own history.
    #[test]
    fn only_the_name_of_an_entry_is_a_version() {
        assert!(is_version("20260310T090021250000Z-0a1b2c3d"));
        for text in [
            "",
            "20260310T090021250000Z-0A1B2C3D",
            "20260310T090021250000Z-0a1b2c3d\n",
            "../../20260310T09002125Z-0a1b2c",
            "２0260310T0900212500Z-0a1b2c3d",
        ] {
            assert!(!is_version(text), "{text}");
        }
    }

    /// Catches an old text that Python would not show.
    #[test]
    fn a_text_that_names_a_page_is_not_open() {
        assert!(is_open("Two planks — 港口 #slipway ^planks"));
        for text in [
            "See [[Tide log]]",
            "In Notes/Tide log.md",
            "exomem://memory/1",
            "Tide%20log",
            "__EXOMEM_RAW_V1__a",
        ] {
            assert!(!is_open(text), "{text}");
        }
    }

    /// Catches a card number that is missed, and a hash that counts as one for its length alone.
    #[test]
    fn a_card_number_is_known_by_its_check_digit() {
        assert!(has_card("\"4111111111111111\"") && has_card("a4111-1111-1111-1111b"));
        assert!(!has_card("\"4111111111111112\"") && !has_card("2026-03-10T09:00:21.250000Z"));
        assert!(!has_card("0a1b2c3d-2222-4333-8b44-5555555"));
    }
}
