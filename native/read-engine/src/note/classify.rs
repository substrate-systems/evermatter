//! What a page's classes of sensitivity become (`classify_page.classify`), as the operation `files.classify` of the
//! public tool asks for it.
//!
//! The access of a page changes with this save, and only its record beside the store can take it back. So the plan names
//! the one field that it changes and carries the record of it, and the commit takes neither without the other. A call that
//! changes nothing, or that only asks what the save would do, is answered without a save.

use std::cell::OnceCell;
use std::collections::BTreeSet;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use super::append::{is_decided, is_line_fed, page, reviewed};
use super::existing::{Archive, Edit, Held, Sides};
use super::links::{self, repr};
use super::names::{settled, Resolver};
use super::page::{check_captured, is_reviewed, note_type, stored, Side, READ_WRITE};
use super::relations::{Others, Relations};
use super::review::{self, Version};
use super::rules::Rules;
use super::stated::stated;
use super::terminal::{object, texts, Note, Route, Saved};
use super::unlinked::is_told;
use super::{back, clock, intents, is_shared, require, units, Vault};
use crate::classes::among;
use crate::derive::lineage::token;
use crate::derive::page::Page;
use crate::derive::parse;
use crate::derive::text::is_line_end;
use crate::derive::unicode::is_space;
use crate::derive::value::V;
use crate::edge::text::patched::Value as Written;
use crate::edge::text::SharedEdit;
use crate::json::J;
use crate::model::{HistoryId, PageRef};
use crate::pointer::{spliced, Declared, PointerWrite, Record, Span};
use crate::protocol::Reason::{ArgsUnported, Governance, NameUnresolved, PageUnported, VaultLayout};
use crate::read::{is_short_id, page_id};
use crate::save::plan::{Plan, Stage, Write};
use crate::save::terminal::{committed, dashed};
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

/// The reason as the record and the log keep it: its words with one space between them.
fn words(reason: &str) -> String {
    reason.split(is_space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")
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
    /// The classes that the page of this text names, or None for a page that says nothing of them. Refuses a page without a
    /// header, and a field that is no plain list of texts.
    fn of(&self, text: &str) -> Result<Option<Vec<String>>, Refusal> {
        require(parse::split(text).header.is_some(), PageUnported)?;
        let (fields, _) = parse::strict_fields(text)?.ok_or_else(|| back(PageUnported))?;
        match fields.get(&self.field) {
            None | Some(V::Null) => Ok(None),
            Some(value @ V::Seq(_)) => Ok(Some(Written::of(value).ok_or_else(|| back(PageUnported))?.texts().to_vec())),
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

/// The page that the call leaves.
struct Change {
    write: PointerWrite,
    now: Vec<String>,
    /// What the log says behind the name of the record, or None where it cannot say it as Python does. A preview writes no
    /// line, so only a save asks for it.
    told: Result<String, Refusal>,
}

/// The page as it stands, with what its field may become.
struct Found<'a> {
    path: &'a str,
    text: &'a str,
    classes: &'a Classes,
    pointers: &'a BTreeSet<String>,
    rules: &'a Rules,
}

impl Found<'_> {
    fn write(&self, made: &str, reason: &str) -> Result<PointerWrite, Refusal> {
        let declared = Declared { fields: &[&self.classes.field], ..Declared::default() };
        PointerWrite::plan(self.path, [self.text, made], declared, self.pointers, reason)
    }

    /// The page with other classes (`set_frontmatter_field.set_pointer_field`).
    fn set(&self, now: Vec<String>, why: &str) -> Result<Change, Refusal> {
        let write = self.write(&spliced(self.text, &self.classes.field, &now)?, why)?;
        let told = || {
            let old = self.classes.of(self.text)?.map(|old| shown(&old, self.rules)).transpose()?;
            let old = old.unwrap_or_else(|| "None".to_owned());
            let (why, field, new) = (said(why, self.rules)?, repr(&self.classes.field)?, shown(&now, self.rules)?);
            Ok(format!("{why} Field: {field}. Old: {old}. New: {new}."))
        };
        Ok(Change { told: told(), write, now })
    }

    /// The page as it stood before the write of this record (`set_frontmatter_field.revert_pointer_field`).
    fn reverted(&self, record: &Record, why: &str) -> Result<Change, Refusal> {
        let is_own = matches!(record.spans.as_slice(), [span] if span.key == self.classes.field);
        require(is_own && record.page == self.path, ArgsUnported)?;
        let made = record.reverted(self.text)?;
        let now = self.classes.of(&made)?.unwrap_or_default();
        // A class that the registry has lost since would leave the page with one that nobody can read.
        require(now.iter().all(|class| self.classes.held.contains(&token(class))), ArgsUnported)?;
        let write = self.write(&made, &format!("revert of pointer write {}", record.id))?;
        // Python takes the spans of the record. The page itself has to give the same ones.
        require(write.spans == record.spans.iter().map(Span::inverted).collect::<Vec<_>>(), ArgsUnported)?;
        let told = said(why, self.rules).map(|why| format!("{why} Reverted pointer write {}.", record.id));
        Ok(Change { write, now, told })
    }
}

/// A text that the log holds as it is.
fn said<'t>(text: &'t str, rules: &Rules) -> Result<&'t str, Refusal> {
    require(is_told(text, rules) && !text.contains("[[") && !text.contains(is_line_end), ArgsUnported)?;
    Ok(text)
}

/// Python's `repr` of a list of texts.
fn shown(texts: &[String], rules: &Rules) -> Result<String, Refusal> {
    let texts = texts.iter().map(|text| repr(said(text, rules)?)).collect::<Result<Vec<_>, _>>()?;
    Ok(format!("[{}]", texts.join(", ")))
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
    let previous = classes.of(&held.text)?.unwrap_or_default();
    let why = words(asked.reason.as_deref().unwrap_or_default());
    let found = Found { path: &path, text: &held.text, classes, pointers: &stated.pointers, rules };
    let change = match (&asked.sensitivity, &asked.revert_record) {
        (Some(classed), None) => {
            let now = classes.validated(classed, &previous)?;
            if now == previous {
                return Ok(Decision::Answer(object(classes.told(&path, false, &previous, &now)?)));
            }
            found.set(now, &why)?
        }
        (None, Some(id)) => {
            found.reverted(&request.pointer_writes()?.read(id)?, &why)?
        }
        _ => return Err(back(ArgsUnported)),
    };
    require(asked.is_of(&path, &held.base.sha256), ArgsUnported)?;
    let told = classes.told(&path, true, &previous, &change.now)?;
    let turn = Turn { request, store, vault: &vault, stated: &stated, change: &change };
    if asked.validate_only {
        let mut told = told;
        told.push(("validate_only", J::Bool(true)));
        told.push(("semantic", turn.previewed(path)?));
        // Python names the pages that lose a class with this one only under a policy.
        return Ok(Decision::Answer(object(told)));
    }
    Ok(Decision::Commit(Box::new(turn.saved(path, told)?)))
}

/// One change of a page, on its way to a plan.
struct Turn<'a> {
    request: &'a Request,
    store: &'a Connection,
    vault: &'a Vault,
    stated: &'a Stated,
    change: &'a Change,
}

impl Turn<'_> {
    /// The plan of the save, with its record and with the answer of `classify_page._report`.
    fn saved(&self, path: String, told: Vec<(&'static str, J)>) -> Result<Plan, Refusal> {
        // Python draws the id of the transition first.
        let mut ids = self.request.given.ids();
        ids.take()?;
        let id = ids.take()?.to_owned();
        let line = format!("> {LOGGED} via evermatter (pointer write {id}). {}", self.change.told.clone()?);
        let revert = J::obj([
            ("operation", J::str(ASKED.rsplit('.').next().unwrap_or(ASKED))),
            ("path", J::str(&path)),
            ("revert_record", J::str(&id)),
        ]);
        let leaf = |semantic: J| {
            let own = [("pointer_write", J::str(&id)), ("revert_with", revert.clone()), ("semantic", semantic)];
            Ok(object(told.iter().cloned().chain(own).collect()))
        };
        let mut plan = self.planned(path, line, leaf)?;
        let has_entry = plan.writes.iter().any(|write| matches!(write, Write::History(_)));
        let place = plan.writes.iter_mut().find(|write| matches!(write, Write::Replace { .. }));
        let place = place.ok_or_else(|| back(PageUnported))?;
        let Write::Replace { page, base, body, kept_by } = place.clone() else { return Err(back(PageUnported)) };
        // The record alone keeps the old value of a captured page, which gets no entry in its history.
        let record = Box::new(self.change.write.record(&id));
        *place = Write::Pointed { page, base, body, record, kept_by: has_entry.then_some(kept_by) };
        Ok(plan)
    }

    /// `ExistingPreflight.as_dict`: what the save would make of the page, from the plan that it would commit.
    fn previewed(&self, path: String) -> Result<J, Refusal> {
        let before = hex_digest(self.change.write.before.as_bytes());
        let semantic = OnceCell::new();
        let leaf = |made: J| {
            semantic.get_or_init(|| made);
            Ok(J::Null)
        };
        self.planned(path, String::new(), leaf)?; // nothing is written, and the answer does not name the log's line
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
            ("before_hash", J::Str(before)),
            ("after_hash", field("after_hash")?),
            ("mutated", J::Bool(false)),
            ("contract_result", field("contract_result")?),
        ]))
    }

    /// The plan of a save that brings the change to the page.
    fn planned(&self, path: String, line: String, leaf: impl Fn(J) -> Result<J, Refusal>) -> Result<Plan, Refusal> {
        if self.vault.inputs.place(self.store, &path)?.tier == READ_WRITE {
            return self.noted(path, line, leaf);
        }
        self.captured(path, line, leaf)
    }

    /// The same of a captured page. No other save changes one, so nobody reviews it and it has no history: the record of
    /// the pointer write is what the commit keeps of the old value (`compiled_history.plan_entry`).
    fn captured(&self, path: String, line: String, leaf: impl Fn(J) -> Result<J, Refusal>) -> Result<Plan, Refusal> {
        let Turn { request, store, vault, change, .. } = *self;
        let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
        let names = Resolver::over(store, inputs, rules)?;
        let held = Held::load(store, inputs, path)?;
        require(is_line_fed(&held.text.stored), PageUnported)?;
        let new = held.with(store, inputs, Some(change.write.body()))?;
        let place = inputs.place(store, &held.path)?;
        let [before, after] = [&held.text, &new.text].map(|text| {
            let page = Page::new(&held.path, place, text, inputs)?;
            check_captured(&page, rules)?;
            Ok::<_, Refusal>(page)
        });
        let (before, after) = (before?, after?);
        let (side, units) = (Side::any(&after, rules)?, units(&after)?);
        require(!is_shared(store, &side.id, &held.path)?, PageUnported)?;
        require(!is_baseline(store, &rules.manifest, &held.path, &side.id)?, PageUnported)?;
        let mut others = Others::new(store, inputs, rules);
        // It also finds each fault of a relation that the page states.
        let stated = stated(store, (&after, &side), &BTreeSet::new(), names.names(), &mut others)?;
        let relations = Relations::of([].iter(), stated, &side, &mut others)?;
        let (route, basis) = rules.routing.advice(store, &after, &units, inputs, rules)?;

        let [now, second] = clock(given)?;
        let id = dashed(given.ids().take()?)?;
        let version = |sha256| Version { path: &held.path, sha256, fingerprint: "" };
        let token = review::Transition {
            at: &now,
            now: &now,
            id: &id,
            operation: OPERATION,
            before: version(&held.base.sha256),
            after: version(&after.source_hash),
            day: &second,
            relations: None,
            release: &given.release,
        }
        .token();
        let named = |path: &str| PageRef::new(path).ok_or_else(|| back(PageUnported));
        let title = inputs.layout.relative(held.path.strip_suffix(".md").unwrap_or(&held.path));
        let logged = SharedEdit::Log { heading: format!("## [{second}] {LOGGED} | {title}"), text: line, names_trim: false };
        let writes = vec![
            Write::Shared { page: named(&rules.log)?, edits: vec![logged] },
            Write::Replace { page: named(&held.path)?, base: held.base.clone(), body: new.body.clone(), kept_by: HistoryId(id) },
        ];
        let note = Note { rules, inputs, side: &side, units: &units };
        let saved = Saved {
            operation: OPERATION,
            note,
            after: &after.source_hash,
            written: writes.iter().map(|write| write.page().as_str().to_owned()).collect(),
            standing: None,
            lifecycle: None,
            relations: &relations,
            token: &token,
        };
        let answer = |route: &Route| {
            Ok::<_, Refusal>(committed(given, ("path", J::str(&held.path)), 0, leaf(saved.semantic(route)?)?, &[route.mark()]))
        };
        let known = answer(&Route::Known(route.as_ref()))?;
        // As in a save of a note: the turn only looks whether the rows that the advice rests on still stand.
        let moved = if basis.is_empty() { J::Null } else { answer(&Route::Moved)? };
        let records = (!basis.is_empty()).then(|| Stage::Routing(basis));
        let named = links::named_before(Some(&before), &after, rules, names.names())?;
        Ok(Plan {
            operation: COMMAND.to_owned(),
            writes,
            reads: Vec::new(),
            relations: None,
            landings: Vec::new(),
            entities: rules.entities.clone(),
            meta: Vec::new(),
            records,
            derived: Some(vault.inputs.clone()),
            collection_free: true,
            governed: Some(held.path.clone()),
            intents: intents(&[], &side, named),
            finish: Box::new(move |committed| if committed.records == J::Bool(false) { moved } else { known }),
        })
    }

    /// The plan of a save that brings the change to a note.
    fn noted(&self, path: String, line: String, leaf: impl Fn(J) -> Result<J, Refusal>) -> Result<Plan, Refusal> {
        let Turn { request, store, vault, stated, change } = *self;
        let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
        let names = Resolver::over(store, inputs, rules)?;
        let held = Held::load(store, inputs, path)?;
        require(is_line_fed(&held.text.stored), PageUnported)?;
        let new = held.with(store, inputs, Some(change.write.body()))?;

        let (before, after) = (held.page(store, vault, &held.text)?, held.page(store, vault, &new.text)?);
        let (note, units) = (Side::of(&after, rules)?, units(&after)?);
        require(!units.is_empty() || !note_type(&after, rules)?.1.is_compiled, PageUnported)?;
        // As in an append: `Sides::plan` finds the decisions of a page only where its text is as a review reads it.
        let is_reviewed_so = |text: &str| reviewed(text) == text;
        let finds_all = is_reviewed_so(&held.text.stored) && is_reviewed_so(&new.text.stored);
        require(finds_all || !is_reviewed(&after, rules)? || !is_decided(store, rules, &note.id)?, PageUnported)?;
        require(!held.text.fields.has(&stated.lineage), PageUnported)?;
        require(!is_baseline(store, &rules.manifest, &held.path, &note.id)?, PageUnported)?;

        let [_, second] = clock(given)?;
        let edit = Edit {
            command: COMMAND,
            operation: OPERATION,
            logged: (LOGGED, &second, line),
            stamp: &second,
            why: None, // the record and the log keep the caller's reason
            reason: None,
            review: None,
            relations: None,
            has_judged: false,
            named: None,
            warnings: &[],
            archive: Archive::UntoldTransition,
            advice: &[],
        };
        let id = note.id.clone();
        let note = Note { rules, inputs, side: &note, units: &units };
        let sides = Sides { request, store, vault, held: &held, before: &before, after: &after, note };
        let others = Others::new(store, inputs, rules);
        let mut plan = sides.plan(names.names(), edit, new.body.clone(), others, given.ids(), |said, _| leaf(said))?;
        for write in &mut plan.writes {
            if let Write::Prepared { record, .. } = write {
                let print = review::fingerprint(&id, &reviewed(&new.text.stored));
                record.fields.insert("after_fingerprint".to_owned(), print.into());
            }
        }
        Ok(plan)
    }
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
        assert_eq!(of(""), Some(None));
        assert_eq!(of("sensitivity:\n"), Some(None));
        assert_eq!(of("sensitivity: []\n"), Some(Some(Vec::new())));
        assert_eq!(of("sensitivity:\n- tide\n- Deck Log\n"), Some(Some(list(&["tide", "Deck Log"]))));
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
