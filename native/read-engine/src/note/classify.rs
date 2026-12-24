//! What a page's classes of sensitivity become (`classify_page.classify`), as the operation `files.classify` of the
//! public tool asks for it.
//!
//! The access of a page changes with this save, and only its record beside the store can take it back. The worker's
//! grant names no folder for that record and its door sees no plan before the commit, so this engine makes no such save:
//! it checks the call, answers one that changes nothing and one that only asks what the save would do, and gives every
//! other one back before anything is written.

use std::cell::OnceCell;
use std::collections::BTreeSet;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use super::append::{is_decided, is_line_fed, page, reviewed};
use super::existing::{Edit, Held, Sides};
use super::names::{settled, Resolver};
use super::page::{is_reviewed, note_type, stored, Side};
use super::relations::Others;
use super::terminal::{object, texts, Note};
use super::{back, clock, require, units, Vault};
use crate::classes::among;
use crate::derive::lineage::token;
use crate::derive::parse;
use crate::derive::unicode::is_space;
use crate::derive::value::V;
use crate::edge::text::patched::Value as Written;
use crate::json::J;
use crate::pointer::{spliced, Declared, PointerWrite};
use crate::protocol::Reason::{ArgsUnported, Governance, NameUnresolved, PageUnported, VaultLayout};
use crate::read::{is_short_id, page_id};
use crate::save::{Decision, Refusal, Request};
use crate::sha256::hex_digest;

/// The operation of the public tool that this module takes.
const ASKED: &str = "files.classify";
/// How the audit rows name the save, how its history and its answer do, and how the log does.
const COMMAND: &str = "manage_memory_file";
const OPERATION: &str = "edit";
const LOGGED: &str = "set_frontmatter_field";

/// A call as the public tool spells it (`public_surface.spelled`). A field that this engine does not know gives the call
/// back, and so does each one that belongs to another operation.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wire {
    #[serde(rename = "operation")]
    _operation: String,
    arguments: Arguments,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    path: String,
    reason: Option<String>,
    sensitivity: Option<Vec<String>>,
    revert_record: Option<String>,
    expected_hash: Option<String>,
    #[serde(default)]
    validate_only: bool,
}

impl Arguments {
    /// The call, which gives a reason and either the new classes or the record that is taken back.
    fn of(args: &Value) -> Result<Arguments, Refusal> {
        let asked = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?.arguments;
        let has_reason = asked.reason.as_deref().is_some_and(|reason| !reason.chars().all(is_space));
        require(has_reason && asked.sensitivity.is_some() != asked.revert_record.is_some(), ArgsUnported)?;
        Ok(asked)
    }

    /// Whether the caller means the page as it stands, by its hash or by its short id (`page_ids.guard_matches`).
    fn is_of(&self, path: &str, sha256: &str) -> bool {
        let version = |id: &str| id.split_once('.').map(|(_, version)| version.to_owned());
        match self.expected_hash.as_deref() {
            None | Some("") => true,
            Some(id) if is_short_id(id) => version(id) == version(&page_id(None, path, sha256)),
            Some(hash) => hash == sha256,
        }
    }
}

/// Whether the call asks for the classes of a page.
pub fn is_asked(args: &Value) -> bool {
    args["operation"] == ASKED
}

/// What Python states for this operation (`evermatter.save_state_classify`).
#[derive(Deserialize)]
struct Stated {
    /// None in a vault with a policy.
    classes: Option<Classes>,
    /// The tiers of the pages whose classes Python tells and changes: those of notes and of captures.
    tiers: BTreeSet<String>,
    /// The fields of a header that only this operation writes on a captured page.
    pointers: BTreeSet<String>,
    /// The field that lists the paths which a page has left.
    lineage: String,
}

/// What the vault's registry says of the classes (`evermatter.save_state_classes`).
#[derive(Deserialize)]
struct Classes {
    /// The header field that holds a page's classes.
    field: String,
    /// The classes that a page may get, and all that it may still have.
    active: BTreeSet<String>,
    held: BTreeSet<String>,
    /// How an answer says that the page names its classes.
    declared: String,
    /// The answer about a page without a class, as JSON.
    unclassified: String,
}

impl Classes {
    /// The classes that the page of this text names. Refuses a page without a header, and a field that is no plain list
    /// of texts.
    fn of(&self, text: &str) -> Result<Vec<String>, Refusal> {
        require(parse::split(text).header.is_some(), PageUnported)?;
        let (fields, _) = parse::strict_fields(text)?.ok_or_else(|| back(PageUnported))?;
        match fields.get(&self.field) {
            None | Some(V::Null) => Ok(Vec::new()),
            Some(value @ V::Seq(_)) => Ok(Written::of(value).ok_or_else(|| back(PageUnported))?.texts().to_vec()),
            Some(_) => Err(back(PageUnported)),
        }
    }

    /// `sensitivity_classes.validated`: the classes in the registry's spelling and the caller's order, each once. A
    /// class that is not in force stays on a page that has it, and comes to no other.
    fn validated(&self, asked: &[String], previous: &[String]) -> Result<Vec<String>, Refusal> {
        let own: BTreeSet<String> = previous.iter().map(|class| token(class)).collect();
        let permitted = self.active.iter().chain(self.held.intersection(&own)).cloned().collect();
        among(&permitted, asked)
    }

    /// `sensitivity_classes.report` of a page with these classes.
    fn report(&self, classes: &[String]) -> Result<J, Refusal> {
        let Some(J::Obj(mut said)) = J::from_compact(&self.unclassified) else { return Err(back(VaultLayout)) };
        if !classes.is_empty() {
            for (name, value) in [("classes", texts(classes)), ("basis", J::str(&self.declared))] {
                let place = said.iter_mut().find(|(field, _)| field == name).ok_or_else(|| back(VaultLayout))?;
                place.1 = value;
            }
        }
        Ok(J::Obj(said))
    }

    /// The first part of `classify_page._report`.
    fn told(
        &self, path: &str, is_changed: bool, previous: &[String], now: &[String],
    ) -> Result<Vec<(&'static str, J)>, Refusal> {
        Ok(vec![
            ("path", J::str(path)),
            ("changed", J::Bool(is_changed)),
            ("previous_classes", texts(previous)),
            ("sensitivity", self.report(now)?),
        ])
    }
}

/// Whether a change from outside waits at the page. No save lands there, and Python tells the caller.
fn is_held(store: &Connection, path: &str) -> Result<bool, Refusal> {
    Ok(store.query_row("SELECT 1 FROM store_held WHERE path = ?", [path], |_| Ok(())).optional()?.is_some())
}

pub fn decide(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules) = (&*vault.inputs, &vault.rules);
    require(inputs.policy.scopes.is_empty(), Governance)?; // an access policy: Python makes the save
    let stated: Stated = request.stated("classify")?;
    let classes = stated.classes.as_ref().ok_or_else(|| back(Governance))?;
    let asked = Arguments::of(&request.args)?;
    settled(store, inputs, rules)?;
    let path = page(store, inputs, rules, &asked.path)?;
    if is_held(store, &path)? {
        return Err(Refusal::PathHeld);
    }
    require(stated.tiers.contains(&inputs.place(store, &path)?.tier), PageUnported)?;
    let held = stored(store, &path)?.ok_or_else(|| back(NameUnresolved))?;
    let previous = classes.of(&held.text)?;
    // The record that is taken back stands in a folder that this engine cannot read.
    let now = classes.validated(asked.sensitivity.as_deref().ok_or_else(|| back(ArgsUnported))?, &previous)?;
    if now == previous {
        return Ok(Decision::Answer(object(classes.told(&path, false, &previous, &now)?)));
    }
    // Without its record nobody could take the change back.
    require(asked.validate_only, ArgsUnported)?;
    let mut told = classes.told(&path, true, &previous, &now)?;
    told.push(("validate_only", J::Bool(true)));
    told.push(("semantic", previewed(request, store, &vault, &stated, &asked, path, (&classes.field, &now))?));
    // Python names the pages that lose a class with this one only under a policy.
    Ok(Decision::Answer(object(told)))
}

/// `ExistingPreflight.as_dict`: what the save would make of the page, from the plan that it would commit.
fn previewed(
    request: &Request,
    store: &Connection,
    vault: &Vault,
    stated: &Stated,
    asked: &Arguments,
    path: String,
    (field, now): (&str, &[String]),
) -> Result<J, Refusal> {
    let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
    let names = Resolver::over(store, inputs, rules)?;
    let held = Held::load(store, inputs, path)?;
    require(is_line_fed(&held.text.stored), PageUnported)?;
    require(asked.is_of(&held.path, &held.base.sha256), ArgsUnported)?;
    let reason = asked.reason.as_deref().unwrap_or_default();
    let declared = Declared { fields: &[field], ..Declared::default() };
    let made = spliced(&held.text.stored, field, now)?;
    let write = PointerWrite::plan(&held.path, [&held.text.stored, &made], declared, &stated.pointers, reason)?;
    let new = held.with(store, inputs, Some(write.body()))?;

    let (before, after) = (held.page(store, vault, &held.text)?, held.page(store, vault, &new.text)?);
    let (note, units) = (Side::of(&after, rules)?, units(&after)?);
    require(!units.is_empty() || !note_type(&after, rules)?.1.is_compiled, PageUnported)?;
    // As in an append: `Sides::plan` finds the decisions of a page only where its text is as a review reads it.
    let is_reviewed_so = |text: &str| reviewed(text) == text;
    let finds_all = is_reviewed_so(&held.text.stored) && is_reviewed_so(&new.text.stored);
    require(finds_all || !is_reviewed(&after, rules)? || !is_decided(store, rules, &note.id)?, PageUnported)?;
    require(!held.text.fields.has(&stated.lineage) && !is_baseline(store, &rules.manifest, &held.path, &note.id)?, PageUnported)?;

    let [_, second] = clock(given)?;
    let edit = Edit {
        command: COMMAND,
        operation: OPERATION,
        logged: (LOGGED, &second, String::new()), // nothing is written, and the answer does not name the log's line
        stamp: &second,
        why: None,
        reason: None,
        review: None,
        relations: None,
        has_judged: false,
        named: None,
        warnings: &[],
        advice: &[],
    };
    let note = Note { rules, inputs, side: &note, units: &units };
    let sides = Sides { request, store, vault, held: &held, before: &before, after: &after, note };
    let semantic = OnceCell::new();
    let leaf = |made: J| {
        semantic.get_or_init(|| made);
        Ok(J::Null)
    };
    sides.plan(names.names(), edit, new.body.clone(), Others::new(store, inputs, rules), given.ids(), leaf)?;
    let semantic: J = semantic.into_inner().ok_or_else(|| back(PageUnported))?;
    let field = |name: &str| semantic.get(name).cloned().ok_or_else(|| back(PageUnported));
    let J::Str(token) = field("transition_token")? else { return Err(back(PageUnported)) };
    let bound = J::Str(hex_digest(token.as_bytes()));
    Ok(object(vec![
        ("applicability", field("applicability")?),
        ("operation", field("operation")?),
        ("path", field("path")?),
        ("grandfathered", J::Bool(false)),
        ("transition_token", J::Str(token)),
        ("transition_hash", bound.clone()),
        ("relation_review_hash", bound),
        ("before_hash", J::str(&held.base.sha256)),
        ("after_hash", field("after_hash")?),
        ("mutated", J::Bool(false)),
        ("contract_result", field("contract_result")?),
    ]))
}

/// Whether the vault's activation names this page, by its id or by its path. Its older faults are then judged by other
/// rules (`activation_manifest.is_grandfathered`).
fn is_baseline(store: &Connection, manifest: &str, path: &str, id: &str) -> Result<bool, Refusal> {
    fn names(value: &V, own: &[&str]) -> bool {
        match value {
            V::Seq(items) => items.iter().any(|item| names(item, own)),
            V::Map(fields) => fields.iter().any(|(_, value)| names(value, own)),
            text => text.as_str().is_some_and(|text| own.contains(&text)),
        }
    }
    let manifest = stored(store, manifest)?.ok_or_else(|| back(VaultLayout))?.text;
    // A file of YAML alone, which reads as the header of a page does.
    let page = format!("---\n{}\n---\n", manifest.trim_start_matches("---\n").trim_end_matches('\n'));
    let (manifest, _) = parse::strict_fields(&page)?.ok_or_else(|| back(VaultLayout))?;
    Ok(names(&manifest, &[path, id]))
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn classes() -> Classes {
        serde_json::from_value(json!({
            "field": "sensitivity", "active": ["tide", "deck-log"], "held": ["tide", "deck-log", "old-berth"],
            "declared": "declared", "unclassified": r#"{"classes":[],"basis":"none","disclosure":{"governance":"off"}}"#,
        }))
        .unwrap()
    }

    fn list(classes: &[&str]) -> Vec<String> {
        classes.iter().map(|class| (*class).to_owned()).collect()
    }

    /// Catches a class that a page gets though it is out of force, or loses though the caller names it.
    #[test]
    fn a_page_gets_the_classes_in_force_and_keeps_an_old_one_that_it_has() {
        let of = |asked: &[&str], previous: &[&str]| classes().validated(&list(asked), &list(previous)).ok();
        assert_eq!(of(&["Deck Log", "tide", "deck_log"], &[]), Some(list(&["deck-log", "tide"])));
        assert_eq!(of(&["tide", "old-berth"], &["Old berth"]), Some(list(&["tide", "old-berth"])));
        assert_eq!(of(&["old-berth"], &["tide"]), None);
        assert_eq!(of(&["berth"], &["berth"]), None, "a class of no registry");
        assert_eq!(of(&["tide", ""], &[]), None);
        assert_eq!(of(&[], &["tide"]), Some(Vec::new()));
    }

    #[test]
    fn the_classes_of_a_page_are_a_plain_list_or_the_page_goes_back() {
        let of = |header: &str| classes().of(&format!("---\ntype: note\n{header}---\n\n# Quay\n")).ok();
        assert_eq!(of(""), Some(Vec::new()));
        assert_eq!(of("sensitivity:\n"), Some(Vec::new()));
        assert_eq!(of("sensitivity: []\n"), Some(Vec::new()));
        assert_eq!(of("sensitivity:\n- tide\n- Deck Log\n"), Some(list(&["tide", "Deck Log"])));
        for other in ["sensitivity: tide\n", "sensitivity: [1]\n", "sensitivity: {a: b}\n", "sensitivity: [\n", "a: 1\na: 2\n"] {
            assert_eq!(of(other), None, "{other}");
        }
        assert!(classes().of("# Quay\n").is_err());
    }

    /// Catches an argument that the engine passes over without a word.
    #[test]
    fn a_call_with_anything_else_goes_back() {
        let of = |change: Value| {
            let mut args = json!({"operation": ASKED, "arguments": {"path": "Quay.md", "reason": "So.", "sensitivity": []}});
            args["arguments"].as_object_mut().unwrap().extend(change.as_object().unwrap().clone());
            assert!(is_asked(&args));
            Arguments::of(&args).is_ok()
        };
        assert!(of(json!({})) && of(json!({"validate_only": true, "expected_hash": "a"})));
        assert!(of(json!({"sensitivity": null, "revert_record": "0a"})));
        for change in [
            json!({"reason": null}), json!({"reason": " \n\u{a0}"}), json!({"sensitivity": null}), json!({"revert_record": "0a"}),
            json!({"sensitivity": "tide"}), json!({"sensitivity": [1]}), json!({"content": "Oar"}), json!({"path": null}),
        ] {
            assert!(!of(change.clone()), "{change}");
        }
        assert!(!is_asked(&json!({"operation": "files.append"})));
    }

    #[test]
    fn a_page_that_moved_on_is_another_one() {
        let hash = hex_digest(b"Quay");
        let of = |expected: Option<&str>| {
            let args = json!({"operation": ASKED, "arguments": {
                "path": "Quay.md", "reason": "So.", "sensitivity": [], "expected_hash": expected}});
            Arguments::of(&args).unwrap().is_of("Quay.md", &hash)
        };
        let id = page_id(None, "Another.md", &hash);
        assert!(of(None) && of(Some("")) && of(Some(&hash)) && of(Some(&id)));
        assert!(!of(Some(&hex_digest(b"Oar"))) && !of(Some(&page_id(None, "Quay.md", &hex_digest(b"Oar")))) && !of(Some("Quay")));
    }
}
