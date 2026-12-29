//! A move of one Markdown page, with the pages that link to it or name it (`commands.op_move_file`,
//! `move_file._move_file_local`), as the operation `files.move` of the public tool asks for it.
//!
//! The engine words no refusal: whatever Python would refuse, and every page whose rows it does not work out exactly,
//! gives the call back before anything is written. So does a move that a page of captured text has a part in, one with
//! more linking pages than a save derives (`save::derived::DEPENDENTS`), and one beside a file that the store has not
//! read, where that file holds the name of the page.

mod after;
mod judged;
mod links;
mod place;

use std::collections::BTreeSet;
use std::fs;
use std::path::Path;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::Value;

use self::judged::{Changed, Judged, Question, OPERATION};
use self::links::{bare, last, Ends};
use crate::derive::parse;
use crate::derive::unicode::casefold;
use crate::edge::text::relocated::{Entry, Relocated};
use crate::edge::text::SharedEdit;
use crate::json::J;
use crate::model::PageRef;
use crate::note::existing::Held;
use crate::note::links::repr;
use crate::note::names::settled;
use crate::note::page::{stored, Side};
use crate::note::terminal::texts;
use crate::note::{back, intents, require, Vault};
use crate::protocol::Reason::{ArgsUnported, Citations, Governance, PageUnported, VaultLayout};
use crate::read::plain_text;
use crate::save::derived::{DEPENDENTS, EXCLUDED, READONLY};
use crate::save::plan::{Plan, Write};
use crate::save::terminal::committed;
use crate::save::{Decision, Refusal, Request};

/// The operation of the public tool that this module takes.
const ASKED: &str = "files.move";
/// How the audit rows name the save, and how the log does.
const COMMAND: &str = "manage_memory_file";
const LOGGED: &str = "move_file";
/// The list that a capture writes anew, also in a folder of captured pages.
const INDEX: &str = "index.md";
/// The largest file beside the store that is read for the name of the page.
const MOST_BESIDE_BYTES: u64 = 1 << 20;

/// A call as the public tool spells it. A field that this engine does not know gives the call back, and so does each one
/// that belongs to another operation.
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
    old_path: String,
    new_path: String,
    #[serde(default = "yes")]
    update_wikilinks: bool,
    /// It counts for a page in another tool's tree, and a vault with one goes back.
    #[serde(default, rename = "allow_curated")]
    _allow_curated: bool,
    /// It binds the captured pages that the move changes, and the engine makes no such move. Python then takes any.
    #[serde(default, rename = "preview_digest")]
    _preview_digest: Option<String>,
}

fn yes() -> bool {
    true
}

/// What Python states for this operation (`evermatter.save_state_move`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Stated {
    /// Those of the two paths of the call at which a page may stand. Any other place has an owner of its own.
    ends: Vec<String>,
    /// Whether the worker's catalogue finds a part of a word.
    searchable: bool,
    /// The header fields of which the page of an original that may be kept away from its path has one.
    original_fields: Vec<String>,
    /// The ending of the page that stands for a kept Markdown file.
    notes_suffix: String,
    /// What a part of the path of protected bytes starts with.
    protected: String,
    /// The names that a system keeps for its devices.
    devices: BTreeSet<String>,
    /// The trees of other tools.
    closed: BTreeSet<String>,
    /// The Markdown files that no row of the store speaks for.
    beside: Vec<String>,
}

impl Stated {
    fn is_device(&self, name: &str) -> bool {
        self.devices.contains(casefold(name.split('.').next().unwrap_or(name)).trim())
    }
}

/// Whether the call asks for the move of a page.
pub fn is_asked(args: &Value) -> bool {
    args["operation"] == ASKED
}

/// What the move does to the pages that link to its page or name it.
#[derive(Default)]
struct Followed {
    /// Each page that the store counts a link of.
    linked_from: BTreeSet<PageRef>,
    writes: Vec<Write>,
    changed: Vec<Changed>,
    links: usize,
    mentions: usize,
    /// The captured pages that go on naming the old path.
    kept: usize,
}

pub fn decide(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    let asked = Wire::deserialize(&request.args).map_err(|_| back(ArgsUnported))?.arguments;
    let vault = Vault::of(request, store)?;
    let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
    require(inputs.policy.scopes.is_empty(), Governance)?;
    let stated: Stated = request.stated("move")?;
    require(stated.closed.is_empty(), VaultLayout)?;
    settled(store, inputs, rules)?;
    let root = Path::new(&rules.vault);
    let from = place::source(store, inputs, &asked.old_path)?;
    // Python refuses to take a page out of a protected folder too. The commit asks it for each page that the move writes.
    require(inputs.place(store, &from)?.tier != READONLY, PageUnported)?;
    let to = place::destination(store, inputs, &stated, root, &asked.new_path, &from)?;
    for path in [&from, &to] {
        require(stated.ends.contains(path), PageUnported)?;
        place::alone(store, &stated, root, path)?;
    }

    let held = Held::load(store, inputs, from)?;
    // Its original would move with it, and no look at the path beside the page finds that one.
    require(!stated.original_fields.iter().any(|field| held.text.fields.has(field)), PageUnported)?;
    let from = held.path.as_str();
    let page = held.page(store, &vault, &held.text)?;
    let id_of = Side::of(&page, rules)?;
    let is_titled = parse::declared_title(&held.text.fields, false)?.is_some()
        || parse::first_heading(&held.text.body).is_some();
    let ends = Ends::of(&inputs.layout, from, &to);
    // A page without a title of its own has that of its file.
    require(is_titled || !ends.is_renamed(), PageUnported)?;
    require(plain_text(&held.text.stored), PageUnported)?;

    let named = |path: &str| PageRef::new(path).ok_or_else(|| back(PageUnported));
    let (old, new) = (named(from)?, named(&to)?);
    let own = if asked.update_wikilinks { ends.links(&held.text.stored)? } else { Vec::new() };
    let own_links = own.len();
    let text = Relocated { links: own, entry: Some(Entry { operation: None }) };
    let made = text.text(held.text.stored.as_bytes(), &old, &new).ok_or_else(|| back(PageUnported))?;
    let made = String::from_utf8(made.bytes().to_vec()).map_err(|_| back(PageUnported))?;

    let followed = if asked.update_wikilinks {
        beside(root, &stated, last(bare(from)))?;
        follow(store, &vault, &stated, &ends)?
    } else {
        Followed::default()
    };
    let mut changed = followed.changed;
    changed.push(Changed { before: from.to_owned(), after: to.clone(), text: made, is_relinked: false });
    let touched: Vec<String> = followed.writes.iter().map(|write| write.page().as_str().to_owned()).collect();
    let covers: Vec<PageRef> = followed.writes.iter().map(|write| write.page().clone()).chain([new.clone()]).collect();
    let question = Question { request, store, vault: &vault, from, to: &to, title: &page.title };
    let judged = question.judged(&changed, &covers)?;

    let links = followed.links + own_links;
    let mut files = touched.clone();
    files.extend((own_links > 0).then(|| from.to_owned()));
    let mut told = format!(
        "Moved {} \u{2192} {} via evermatter Tier 2. wikilinks_updated={links} across {} file(s).",
        repr(from)?, repr(&to)?, files.len());
    if followed.mentions > 0 {
        told.push_str(&format!(" path_mentions_updated={}.", followed.mentions));
    }
    let heading = format!("## [{}] {LOGGED} | {}", given.day, bare(inputs.layout.relative(&to)));
    // Python writes no entry that stands there already, as after the same move twice on one day.
    let log = stored(store, &rules.log)?.ok_or_else(|| back(PageUnported))?;
    require(!log.text.contains(&format!("{heading}\n\n> {told}\n")), PageUnported)?;
    let warnings: Vec<String> = (followed.kept > 0).then(|| format!(
        "{} append-only page(s) cite the old path in prose and keep it; \
         a Source's own pointer is repaired with reclassify_source and artifact_path", followed.kept,
    )).into_iter().collect();

    let leaf = J::obj([
        ("old_path", J::str(from)),
        ("new_path", J::str(&to)),
        ("wikilinks_updated", J::Int(links as i64)),
        ("path_mentions_updated", J::Int(followed.mentions as i64)),
        ("files_touched", texts(&files)),
        ("warnings", texts(&warnings)),
        ("semantic", semantic(from, &to, &judged)),
        ("index", index(from, [to.clone()].into_iter().chain(touched).collect())),
    ]);
    let paths = J::Arr(vec![J::str(from), J::str(&to)]);
    let terminal = committed(given, ("paths", paths), warnings.len(), leaf, &[]);

    let (mut writes, mut reads) = (Vec::new(), Vec::new());
    for page in judged {
        writes.extend(page.writes);
        reads.extend(page.reads);
    }
    writes.extend(followed.writes);
    let log = SharedEdit::Log { heading, text: format!("> {told}"), names_trim: false };
    writes.push(Write::Shared { page: named(&rules.log)?, edits: vec![log] });
    let linked_from = asked.update_wikilinks.then_some(followed.linked_from);
    writes.push(Write::Moved { from: old, base: held.base.clone(), to: new, linked_from, text, side: None });
    Ok(Decision::Commit(Box::new(Plan {
        operation: COMMAND.to_owned(),
        writes,
        reads,
        relations: None,
        landings: Vec::new(),
        entities: rules.entities.clone(),
        meta: Vec::new(),
        records: None,
        derived: Some(vault.inputs.clone()),
        collection_free: true,
        governed: None, // Python counts no move
        intents: intents(&[], &id_of, None),
        finish: Box::new(move |_| terminal),
    })))
}

/// Refuses a move beside a file that holds the name of the page and that the store has not read
/// (`vault_store.targets.inbound_links`).
fn beside(root: &Path, stated: &Stated, name: &str) -> Result<(), Refusal> {
    for path in &stated.beside {
        let path = root.join(path);
        let size = fs::symlink_metadata(&path).ok().filter(|file| file.is_file()).map(|file| file.len());
        require(size.is_some_and(|size| size <= MOST_BESIDE_BYTES), VaultLayout)?;
        let text = fs::read(&path).map_err(|_| back(VaultLayout))?;
        require(!name.is_empty() && !links::may_name(&String::from_utf8_lossy(&text), name), PageUnported)?;
    }
    Ok(())
}

/// Every page that the move changes beside its own, by path.
fn follow(store: &Connection, vault: &Vault, stated: &Stated, ends: &Ends) -> Result<Followed, Refusal> {
    let linking = links::linking(store, ends)?;
    let mut pages = links::naming(store, ends, stated, DEPENDENTS)?;
    pages.extend(linking.iter().cloned());
    require(pages.len() <= DEPENDENTS, Citations)?;
    let mut followed = Followed::default();
    for path in &linking {
        followed.linked_from.insert(PageRef::new(path).ok_or_else(|| back(PageUnported))?);
    }
    for path in pages {
        let place = vault.inputs.place(store, &path)?;
        // Python leaves the page as it is, and names it to nobody.
        require(place.tier != EXCLUDED, PageUnported)?;
        let page = stored(store, &path)?.ok_or_else(|| back(PageUnported))?;
        // Line ends and marks that Python may read otherwise.
        require(plain_text(&page.text), PageUnported)?;
        let change = ends.followed(&page.text)?;
        if !change.mentions.is_empty() {
            links::no_longer_name(Path::new(&vault.rules.vault), ends.from)?;
        }
        let is_captured = place.lane.is_some() && last(&path) != INDEX;
        if is_captured {
            // Python writes a link of such a page through a gate of its own.
            require(change.links.is_empty(), Citations)?;
            followed.kept += usize::from(!change.mentions.is_empty());
            continue;
        }
        if change.links.is_empty() && change.mentions.is_empty() {
            continue;
        }
        let [from, to, own] = [ends.from, ends.to, &path].map(PageRef::new);
        let (Some(from), Some(to), Some(own)) = (from, to, own) else { return Err(back(PageUnported)) };
        let text = change.text(page.text.as_bytes(), &from, &to).ok_or_else(|| back(PageUnported))?;
        let text = String::from_utf8(text.bytes().to_vec()).map_err(|_| back(PageUnported))?;
        followed.links += change.links.len();
        followed.mentions += change.mentions.len();
        let is_relinked = !change.links.is_empty() && change.mentions.is_empty();
        followed.changed.push(Changed { before: path.clone(), after: path, text, is_relinked });
        followed.writes.push(Write::Relinked { page: own, base: page.base, text: change });
    }
    Ok(followed)
}

/// `semantic_writes.MoveCommit.as_dict`.
fn semantic(from: &str, to: &str, judged: &[Judged]) -> J {
    let results = judged.iter().map(|page| (page.id.clone(), page.contract.clone())).collect();
    let states = judged.iter().filter_map(|page| {
        let state = if page.replaces? { "replace_committed" } else { "new" };
        Some((page.id.clone(), J::str(state)))
    });
    J::obj([
        ("operation", J::str(OPERATION)),
        ("old_path", J::str(from)),
        ("new_path", J::str(to)),
        ("affected_paths", J::Arr(judged.iter().map(|page| J::str(&page.path)).collect())),
        ("mutated", J::Bool(true)),
        ("contract_results", J::Obj(results)),
        ("lifecycle_states", J::Obj(states.collect())),
    ])
}

/// The report on the rows of the pages, which the commit holds (`vault_store.batch.row_report`).
fn index(from: &str, written: Vec<String>) -> J {
    let report = |operation: &str, paths: J| {
        let derived = ["memory_refs", "lexstore", "epistemic_graph"].map(|component| J::obj([
            ("component", J::str(component)), ("outcome", J::str("completed")), ("code", J::str("store_derivation")),
        ]));
        J::obj([
            ("operation", J::str(operation)),
            ("requested_paths", paths.clone()),
            ("eligible_paths", paths),
            ("paths_truncated", J::Bool(false)),
            ("components", J::Arr(derived.into())),
            ("reconcile_required", J::Bool(false)),
            ("reconcile_guidance", J::Null),
        ])
    };
    J::obj([
        ("operation", J::str(OPERATION)),
        ("upsert_reports", J::Arr(vec![report("upsert", texts(&written))])),
        ("delete_report", report("delete", J::Arr(vec![J::str(from)]))),
        ("reconcile_required", J::Bool(false)),
        ("reconcile_guidance", J::Null),
    ])
}
