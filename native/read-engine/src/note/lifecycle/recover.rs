//! What the recovery of a page from the bin stores and answers (`recover_from_trash._recover_in_store`): the page stands
//! where its side file says that it came from, with the bytes, the id and the dates that it had.
//!
//! Python stores the review of a live compiled note in a commit of its own before the one that moves the note
//! (`semantic_writes.commit_recovery`). This engine makes one commit, so such a note goes back to Python.

use std::collections::BTreeSet;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use super::super::append::page as stored_at;
use super::super::links::repr;
use super::super::names::settled;
use super::super::naming::{beside, named};
use super::super::page::{check, is_reviewed, note_type, read_text, relates, stored, Side, VALID};
use super::super::relations::{Others, Relations};
use super::super::stated::rows;
use super::super::terminal::{none, object, texts, Note, Route, Saved};
use super::super::{back, require, units, Vault};
use super::{arguments, is_ordinary, logged, moving, page, report, unheld, vault, Stated};
use crate::derive::carriers;
use crate::derive::page::Page;
use crate::derive::unicode::{casefold, nfkc, strip};
use crate::edge::text::relocated::Relocated;
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported, VaultLayout};
use crate::save::bin::{SideFile, Way};
use crate::save::plan::{Base, Plan, Write};
use crate::save::terminal::committed;
use crate::save::{Refusal, Request};

/// How the log and the answer name the save.
const LOGGED: &str = "recover_from_trash";
const OPERATION: &str = "recover";
/// The bounds that an answer names (`semantic_writes._FEEDBACK_BYTE_BUDGET`).
const MAX_ANSWER_BYTES: i64 = 120 * 1024;

/// The call, without a field that asks for a tree that another tool edits.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    trash_path: Option<String>,
    path: Option<String>,
    restore_path: Option<String>,
}

impl Arguments {
    /// The entry of the bin: the first of the two fields that says anything.
    fn entry(&self) -> Result<&str, Refusal> {
        let given = [&self.trash_path, &self.path].into_iter().flatten().find(|path| !path.is_empty());
        given.map(String::as_str).ok_or_else(|| back(ArgsUnported))
    }

    /// Where the caller wants the page, if the call says so.
    fn chosen(&self) -> Option<&str> {
        self.restore_path.as_deref().map(strip).filter(|path| !path.is_empty())
    }
}

/// What Python found for this call.
#[derive(Deserialize)]
struct Asked {
    /// The entry, by the path that Python resolved, and the place that the page goes back to.
    path: String,
    restored: String,
    /// The text that Python judged, by its hash.
    sha256: String,
    side: Beside,
}

/// The side file as it stands on the disk, and what the store has recorded of it.
#[derive(Deserialize)]
struct Beside {
    path: String,
    text: String,
    base: (i64, String),
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = vault(request, store)?;
    let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
    let call: Arguments = arguments(&request.args)?;
    settled(store, inputs, rules)?;
    let entry = stored_at(store, inputs, rules, call.entry()?)?;
    let stated: Stated<Asked> = request.stated("lifecycle")?;
    require(entry.starts_with(&stated.folder), PageUnported)?;
    unheld(store, &entry)?;
    let asked = stated.asked.as_ref().ok_or_else(|| back(PageUnported))?;
    let restored = asked.restored.as_str();
    require(asked.path == entry && nfkc(restored) == restored, NameUnresolved)?;
    require(!restored.starts_with(&stated.folder) && !inputs.loose_files.contains(restored), PageUnported)?;
    unheld(store, restored)?;
    is_ordinary(&vault, store, restored, &stated.tier)?;
    let side: J = serde_json::from_str(&asked.side.text).map_err(|_| Refusal::SideFile)?;
    let Some(J::Str(home)) = side.get("original_path") else { return Err(Refusal::SideFile) };
    match call.chosen() {
        Some(chosen) => {
            let layout = &inputs.layout;
            let chosen = if layout.is_full_path(chosen) { chosen.to_owned() } else { layout.join(chosen) };
            require(chosen == restored, ArgsUnported)?;
        }
        // Python gives the page a number where another one holds its name.
        None if home != restored => return Err(Refusal::SideFile),
        None if stated.is_vault_wide => free(store, &stated.folder, restored)?,
        None => {}
    }
    let held = stored(store, &entry)?.ok_or_else(|| back(NameUnresolved))?;
    if held.base.sha256 != asked.sha256 {
        return Err(Refusal::Conflict);
    }
    let (owner, contract) = judged(store, &vault, &held.text, (&entry, restored), &held.base.sha256)?;

    let day = stated.now.get(..10).ok_or_else(|| back(VaultLayout))?;
    let told = format!(
        "Recovered {} \u{2192} {} via evermatter Tier 2. kind=file.", repr(&entry)?, repr(restored)?
    );
    let (revision, sha256) = asked.side.base.clone();
    let side = SideFile {
        bin: stated.bin(),
        page: page(&asked.side.path)?,
        text: asked.side.text.clone(),
        claims: stated.claims.clone(),
        way: Way::Dropped { base: Base { revision, sha256 }, home: Some(page(home)?) },
    };
    let writes = vec![
        logged(&vault, store, day, LOGGED, restored, &told)?,
        Write::Moved {
            from: page(&entry)?,
            base: held.base,
            to: page(restored)?,
            linked_from: None,
            text: Relocated::default(),
            side: Some(side),
        },
    ];
    let count = |names: &[&str]| J::obj(names.iter().map(|name| (*name, J::Int(0))));
    let leaf = object(vec![
        ("trash_path", J::str(&entry)),
        ("restored_path", J::str(restored)),
        ("kind", J::str("file")),
        ("warnings", none()),
        ("semantic", J::obj([
            ("operation", J::str(OPERATION)),
            ("mutated", J::Bool(true)),
            ("restored_paths", texts(&[restored.to_owned()])),
            ("contract_results", J::obj([(owner.as_str(), contract)])),
            ("relation_review_requests", none()),
            ("lifecycle_states", J::Obj(Vec::new())),
            ("omitted_counts", count(&[
                "restored_paths", "contract_results", "lifecycle_states", "relation_review_requests",
            ])),
            ("truncation", J::obj([
                ("byte_budget", J::Int(MAX_ANSWER_BYTES)), ("budget_items_omitted", J::Int(0)),
            ])),
        ])),
        ("index", report("upsert", restored)),
    ]);
    let answer = committed(given, ("path", J::str(restored)), 0, leaf, &[]);
    let intent = J::obj([("unbinned", J::str(restored)), ("beside", J::str(&asked.side.path))]);
    Ok(moving(&vault, writes, Vec::new(), None, intent, answer))
}

/// Refuses a place whose name another page has, in a vault where a name is one page's (`_vault_unique_page`).
fn free(store: &Connection, bin: &str, path: &str) -> Result<(), Refusal> {
    let (folder, name) = path.rsplit_once('/').ok_or_else(|| back(PageUnported))?;
    let others = named(store, name.strip_suffix(".md").unwrap_or(name))?;
    require(others.iter().all(|other| other.starts_with(bin)), NameUnresolved)?;
    require(!beside(store, folder)?.contains(&casefold(&nfkc(name))), NameUnresolved)
}

/// The name that the answer gives the page, and what Python's contract says of it (`semantic_writes.preflight_recovery`).
/// Refuses a page on which it reports a fault, and one that has a review.
fn judged(
    store: &Connection, vault: &Vault, text: &str, (entry, path): (&str, &str), sha256: &str,
) -> Result<(String, J), Refusal> {
    let (inputs, rules) = (&*vault.inputs, &vault.rules);
    let place = inputs.place(store, path)?;
    let reading = read_text(text.to_owned(), place, inputs)?;
    let page = Page::new(path, place, &reading, inputs)?;
    // Python reports a second page with the id of this one.
    let id = page.identity.id.clone().filter(|_| page.identity.status == VALID);
    require(id.is_some() || !page.identity.present, PageUnported)?;
    let twin = "SELECT 1 FROM identities WHERE exomem_id = ?1 AND path NOT IN (?2, ?3)";
    let twin = store.query_row(twin, [id.as_deref(), Some(entry), Some(path)], |_| Ok(())).optional()?;
    require(id.is_none() || twin.is_none(), PageUnported)?;
    require(!page.field("stance").is_some(), PageUnported)?;
    if page.field("type").is_none() {
        return Ok((id.unwrap_or_else(|| path.to_owned()), plain(vault, &page)?));
    }
    check(&page, rules)?;
    require(!is_reviewed(&page, rules)?, PageUnported)?;
    let (side, units) = (Side::of(&page, rules)?, units(&page)?);
    require(!units.is_empty() || !note_type(&page, rules)?.1.is_compiled, PageUnported)?;
    let (stated, is_sound) = rows(&page, rules)?;
    require(is_sound, PageUnported)?;
    for row in &stated {
        row.meaning(inputs, rules)?;
    }
    let relations = Relations::of([].iter(), Vec::new(), &side, &mut Others::new(store, inputs, rules))?;
    let saved = Saved {
        operation: OPERATION,
        note: Note { rules, inputs, side: &side, units: &units },
        after: sha256,
        written: Vec::new(),
        standing: None,
        relations: &relations,
        token: "",
    };
    let J::Obj(fields) = saved.semantic(&Route::Known(None))? else { return Err(back(PageUnported)) };
    let contract = fields.into_iter().find(|(name, _)| name == "contract_result").map(|(_, contract)| contract);
    Ok((side.id.clone(), contract.ok_or_else(|| back(PageUnported))?))
}

/// The contract of a page without a type and without a unit, which has nothing to say.
fn plain(vault: &Vault, page: &Page) -> Result<J, Refusal> {
    let reading = page.reading;
    let units = match &reading.semantics {
        Some(found) => units(page)?.len() + found.units.headings.iter().filter(|each| !each.relations.is_empty()).count(),
        None => 0,
    };
    let is_plain = units == 0 && (reading.semantics.is_none() || !relates(page));
    let is_read = reading.is_valid && reading.is_strict && !carriers::may_carry(&reading.stored) && page.skill.is_none();
    let fields: BTreeSet<&String> = page.inputs.relations.fields.iter().map(|(field, ..)| field).collect();
    let is_alone = fields.iter().all(|field| page.field(field).is_none());
    require(is_plain && is_read && is_alone && !page.place.routed, PageUnported)?;
    require(vault.rules.registry_findings.is_empty(), PageUnported)?;
    let empty = || J::Obj(Vec::new());
    Ok(object(vec![
        ("mode", J::str("precommit")),
        ("operation", J::str(OPERATION)),
        ("findings", none()),
        ("errors", none()),
        ("warnings", none()),
        ("blocking_findings", none()),
        ("should_block", J::Bool(false)),
        ("semantic_unit_count", J::Int(0)),
        ("compact_unit_count", J::Int(0)),
        ("rich_unit_count", J::Int(0)),
        ("kind_counts", empty()),
        ("category_counts", empty()),
        ("category_feedback", none()),
        ("category_feedback_omitted", J::Int(0)),
        ("relation_disposition", J::Null),
        ("actions", none()),
        ("omitted_counts", empty()),
        ("truncation", J::obj([
            ("byte_budget", J::Int(MAX_ANSWER_BYTES)),
            ("strings_truncated", J::Int(0)),
            ("string_bytes_omitted", J::Int(0)),
            ("nested_items_omitted", J::Int(0)),
            ("budget_items_omitted", J::Int(0)),
        ])),
    ]))
}
