//! What a save of a note stores and answers, as one plan (`observe_memory`, `semantic_writes`).
//!
//! Python's own save is the reference. A form of the call, of the page or of the vault whose rows this engine does not
//! work out exactly gives the call back before anything is written, and so does every call that a rule of the vault
//! refuses: Python words that refusal.

mod accepted;
mod append;
pub mod args;
mod claim;
mod classify;
mod create;
mod created;
mod draft;
mod edit;
pub mod edited;
mod entity;
pub(crate) mod existing;
mod fields;
mod hub;
#[cfg(test)]
mod hostile;
mod linked;
pub(crate) mod links;
mod lifecycle;
mod logged;
pub mod names;
pub(crate) mod naming;
pub mod page;
#[cfg(test)]
mod proof;
pub(crate) mod relations;
mod reverted;
pub(crate) mod review;
pub(crate) mod routing;
pub mod rules;
pub(crate) mod stated;
mod superseded;
pub(crate) mod tags;
mod take;
pub(crate) mod terminal;
mod typed;
mod unlinked;
pub(crate) mod words;

use std::borrow::Cow;
use std::collections::HashSet;
use std::sync::Arc;

use rusqlite::{params, Connection, OptionalExtension};

use self::args::Observation;
use self::claim::{Act, Place};
use self::existing::{Archive, Edit, Held, Sides};
use self::page::{stored, Side};
use self::relations::{Earlier, Link, Others};
use self::rules::Rules;
use crate::derive::inputs::Inputs;
use crate::derive::interpret::recognised;
use crate::derive::page::{Page, STORED_MEMORY};
use crate::derive::parse::Reading;
use crate::derive::pyjson::{dumps, UNICODE_COMPACT};
use crate::derive::temporal::DateTime;
use crate::derive::units::{is_anchor, Form, Unit};
use crate::edge::text::{observation, Body};
use crate::json::J;
use crate::moves;
use crate::protocol::Reason::{self, ArgsUnported, Governance, NameUnresolved, PageUnported, VaultLayout};
use crate::save::plan::Plan;
use crate::save::{Decision, Given, Refusal, Request};
use crate::sha256::hex_digest;

/// How the history, the log and the audit rows name the save.
const OPERATION: &str = "observe";
const COMMAND: &str = "observe_memory";
/// What Python may add to the answer of this save after its commit, and this engine does not work out. The save names
/// each one, so that an answer without it cannot pass for one that had nothing to say.
///
/// The names are the answer's fields, and a structure question's kind. Python's other steps have nothing to say here:
/// a promotion is for a relation to another Entity that the text of an Entity's page gains, and that call goes back to
/// Python (`stated::gained`). A new file name follows a new title (`plan` keeps the title).
const ADVICE_SKIPPED: [&str; 6] = [
    "ownership",           // the pages that were asked are in a file beside the store
    "note_cohesion",       // so are the decisions on this question
    "capture_scope",       // the owner's settings by domain
    "vocabulary_sync",     // the relations to review, from the graph beside the store
    "vocabulary_advisory", // topic carriers, and a tag with a more used form
    "due_state",           // no field of this answer, but a count that follows the save
];

/// A refusal; a test prints where it came from.
#[track_caller]
pub fn back(reason: Reason) -> Refusal {
    #[cfg(test)]
    eprintln!("{}: {}", std::panic::Location::caller(), reason.as_str());
    Refusal::Engine(reason)
}

#[track_caller]
pub fn require(holds: bool, reason: Reason) -> Result<(), Refusal> {
    if holds {
        Ok(())
    } else {
        Err(back(reason))
    }
}

impl From<crate::derive::Refusal> for Refusal {
    /// A form of a page that the engine does not read.
    #[track_caller]
    fn from(refusal: crate::derive::Refusal) -> Refusal {
        #[cfg(test)]
        eprintln!("the engine does not derive {}", refusal.0);
        let _ = refusal;
        back(PageUnported)
    }
}

/// What the registries and the layout of the vault say, as Python states it.
pub(crate) struct Vault {
    pub(crate) inputs: Arc<Inputs>,
    pub(crate) rules: Rules,
}

impl Vault {
    /// Another caller than the owner sees only a part of the vault, and Python words its answer by that part.
    pub(crate) fn of(request: &Request, store: &Connection) -> Result<Vault, Refusal> {
        require(request.principal.unrestricted, Governance)?;
        let inputs = request.inputs()?;
        request.agrees(inputs.hold(store)?, "a page that the state was read from changed since")?;
        let mut rules: Rules = request.stated("note")?;
        rules.routing.words.unicode = Some(inputs.versions.unicode);
        request.agrees(rules.is_sound, "the vault's vocabularies have errors, or kinds, labels or traits of their own")?;
        request.agrees(!rules.has_contracts, "the vault has contracts of its own")?;
        request.agrees(rules.routing.fits(store)?, "the store's collections are not the ones of the state")?;
        require(stored(store, &rules.manifest)?.is_some(), VaultLayout)?;
        Ok(Vault { inputs: Arc::new(inputs), rules })
    }
}

pub fn add_observation(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    Ok(Decision::Commit(Box::new(observed(request, store)?)))
}

pub fn edit_note(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    Ok(Decision::Commit(Box::new(changed(request, store)?)))
}

pub fn create_note(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    Ok(Decision::Commit(Box::new(create::plan(request, store)?)))
}

pub fn supersede_note(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    Ok(Decision::Commit(Box::new(superseded::plan(request, store)?)))
}

pub fn manage_memory_file(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    if moves::is_asked(&request.args) {
        return moves::decide(request, store);
    }
    if classify::is_asked(&request.args) {
        return classify::decide(request, store);
    }
    if lifecycle::is_asked(&request.args) {
        return lifecycle::decide(request, store);
    }
    Ok(Decision::Commit(Box::new(append::plan(request, store)?)))
}

pub(crate) fn check_frame(request: &Request) -> Result<(), crate::save::wire::BadField> {
    use crate::save::wire::{check, need, read};
    use crate::save::Command::*;

    let args = &request.args;
    match request.command {
        AddObservation => check::<args::Wire>(args, "args"),
        CreateNote => check::<args::WireNote>(args, "args"),
        SupersedeNote => superseded::check_frame(args),
        ManageMemoryFile if moves::is_asked(args) || classify::is_asked(args) || lifecycle::is_asked(args) => {
            crate::save::wire::grouped(args).map(drop)
        }
        ManageMemoryFile => append::check_frame(args),
        EditNote => {
            let fields = args.as_object().ok_or("args")?;
            let action: String = read(need(fields, "args", "action")?, "args.action")?;
            match action.as_str() {
                "set_fields" => check::<fields::Wire>(args, "args"),
                "link_observation" => check::<linked::Wire>(args, "args"),
                "remove_observation" => check::<unlinked::Wire>(args, "args"),
                "fill_row" => check::<take::Wire>(args, "args"),
                "revert" => check::<reverted::Wire>(args, "args"),
                "supersede_observation" | "edit_observation" | "assess_observation" => {
                    if let Some(key) = match action.as_str() {
                        "supersede_observation" => Some("text"),
                        "edit_observation" => Some("observation"),
                        _ => None,
                    } {
                        need(fields, "args", key)?;
                    }
                    check::<claim::Wire>(args, "args")
                }
                _ => edit::check_frame(args),
            }
        }
        _ => unreachable!("a note command"),
    }
}

/// The two operations of the public command that save a page. Every other one goes back.
pub fn connect_memory(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    if accepted::is_asked(&request.args) {
        return Ok(Decision::Commit(Box::new(accepted::plan(request, store)?)));
    }
    hub::decide(request, store)
}

pub(crate) fn units<'a>(page: &Page<'a>) -> Result<Vec<&'a Unit>, Refusal> {
    units_in(page.reading, page.inputs)
}

fn units_in<'a>(reading: &'a Reading, inputs: &Inputs) -> Result<Vec<&'a Unit>, Refusal> {
    let semantics = reading.semantics.as_ref().ok_or_else(|| back(PageUnported))?;
    Ok(recognised(&semantics.units, &inputs.headings))
}

/// An edit of a stored note: of its text, or of one claim.
fn changed(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    if fields::is_asked(&request.args) {
        fields::plan(request, store)
    } else if linked::is_asked(&request.args) {
        linked::plan(request, store)
    } else if unlinked::is_asked(&request.args) {
        unlinked::plan(request, store)
    } else if take::is_asked(&request.args) {
        take::plan(request, store)
    } else if reverted::is_asked(&request.args) {
        reverted::plan(request, store)
    } else if Act::of(&request.args).is_some() {
        observed(request, store)
    } else {
        edit::plan(request, store)
    }
}

/// One unit of a stored note that is new, takes the place of an older one or gets other words.
fn observed(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
    let (mut call, claim) = match Act::of(&request.args) {
        Some(act) => claim::read(act, &request.args, inputs, rules).map(|(call, claim)| (call, Some(claim)))?,
        None => (args::read(&request.args, inputs, rules)?, None),
    };
    names::settled(store, inputs, rules)?;
    let names = names::Resolver::over(store, inputs, rules)?;
    let path = names.page(&call.note)?;
    let links = call.links.iter().map(|(label, target)| {
        // Python gives the relations of one kind their ids in the order of the ids of their ends.
        require(claim.is_none() || *label != rules.replacement.relation, ArgsUnported)?;
        let (path, unit) = stated::end(store, target, &path, names.names(), inputs)?;
        Ok(Link { label: label.clone(), path, unit })
    });
    let mut links = links.collect::<Result<Vec<_>, Refusal>>()?;
    // This engine does not write the sources of a line into the header of its page.
    let are_citations = relations::are_citations(&links, inputs, rules);
    require(claim.is_some() || call.observation.kind.is_some() || !are_citations, ArgsUnported)?;
    let mut linked = links::written(&call.observation.content, names.names(), &inputs.layout, &rules.editor)?;
    require(args::is_plain(&linked.text, rules), ArgsUnported)?;
    call.observation.content = std::mem::take(&mut linked.text);
    if let Some(context) = &call.observation.context {
        // Python keeps the links of a context as the caller spells them, and says nothing of one that leads nowhere.
        let known = links::written(context, names.names(), &inputs.layout, &rules.editor)?;
        require(known.warnings.is_empty(), NameUnresolved)?;
    }

    let held = Held::load(store, inputs, path)?;
    let before = held.page(store, &vault, &held.text)?;
    let side = Side::of(&before, rules)?;
    let namer = Namer { store, page: &before, note: &side, revision: held.base.revision };
    let mut known = self::units(&before)?;
    let old = claim.as_ref().map(|claim| Ok::<_, Refusal>((claim, claim.find(&side, &known, &held)?))).transpose()?;
    let (mut stored, mut unnamed) = (Cow::from(&held.text.stored), None);
    let (anchor, text) = match &old {
        Some((claim, old)) if claim.act != Act::Supersede => {
            let place = old.complete_words(claim, &mut call, &held.text.body, inputs, rules)?;
            require(call.observation.kind.is_some() || !are_citations, ArgsUnported)?;
            let name = match &old.unit.anchor {
                Some(anchor) => anchor.clone(),
                None => {
                    // Python names an assessed claim from the words that it has, and another one from the new words.
                    let words = if claim.act == Act::Assess { old.words()? } else { call.observation.clone() };
                    let name = namer.name(&words, None)?;
                    unnamed = Some((name.clone(), old.references(&side)?));
                    name
                }
            };
            require(!is_reserved(store, &side, &name)?, PageUnported)?;
            known.retain(|unit| !std::ptr::eq(*unit, old.unit));
            if place == Place::Same {
                (name, Some(Body::kept(stored.as_ref())))
            } else {
                let body = old.replaced(&held.text.body, &call.observation, &name, (place, call.dates > 0));
                (name, body.and_then(|body| observation::rebuilt(&stored, &body, &given.day)))
            }
        }
        _ => {
            if let Some((_, old)) = &old {
                old.complete(&mut call.observation, inputs, rules)?;
                let name = match &old.unit.anchor {
                    Some(anchor) => anchor.clone(),
                    None => {
                        let name = namer.name(&old.words()?, None)?;
                        stored = old.with_name(&held.text, &name)?.into();
                        unnamed = Some((name.clone(), old.references(&side)?));
                        name
                    }
                };
                require(!is_reserved(store, &side, &name)?, PageUnported)?;
                // Python names the claim that replaced it before.
                require(!held.is_replaced(&name, rules), ArgsUnported)?;
                let label = rules.replacement.relation.clone();
                links.push(Link { label, path: held.path.clone(), unit: Some(name) });
            }
            let anchor = namer.name(&call.observation, call.anchor.as_deref())?;
            require(unnamed.as_ref().is_none_or(|(name, _)| *name != anchor), PageUnported)?;
            let text = observation::added(&stored, &call.observation, call.dates > 0, &anchor, &given.day);
            (anchor, text)
        }
    };
    let new = held.with(store, inputs, text)?;
    let after = held.page(store, &vault, &new.text)?;
    let units = units(&after)?;
    let new_name = unnamed.as_ref().map(|(name, _)| name.as_str());
    // The names that Obsidian finds the older claim's blocks by stay with them.
    let carried: Vec<&String> = match &old {
        Some((claim, old)) if claim.act != Act::Supersede => old.unit.block_names.iter().chain([&anchor]).collect(),
        _ => Vec::new(),
    };
    let (added, suffix) = only_changed((&known, new_name), &units, &call.observation, (&anchor, &carried))?;

    let mut ids = given.ids();
    let mut others = Others::new(store, inputs, rules);
    let note = Side::of(&after, rules)?;
    // An edit that names the relations of a claim names all of them, also none.
    let names_all = claim.as_ref().is_some_and(|claim| claim.act == Act::Update && claim.has_links);
    let relations = if names_all || !links.is_empty() {
        let earlier = if names_all { Earlier::Go } else { Earlier::Never };
        let told = (given.audience.as_str(), claim.as_ref().map(|claim| claim.why.as_str()));
        relations::changed(store, &note, (&anchor, earlier), &links, &mut others, &mut ids, told)?
    } else {
        None
    };
    // Python saves nothing for a call that changes neither the page nor a relation.
    let is_moved = |change: &relations::Added| !change.change.added.is_empty() || !change.change.retired.is_empty();
    require(before.source_hash != after.source_hash || relations.as_ref().is_some_and(is_moved), ArgsUnported)?;
    linked.warnings.extend(relations.iter().flat_map(|change| change.kept.iter().cloned()));
    let reason = review::kept(call.reason.as_deref(), &after, rules, &mut linked.warnings)?;
    let step = claim.as_ref().map_or("add", |claim| claim.act.step());
    let note = terminal::Note { rules, inputs, side: &note, units: &units };
    let added = terminal::Added {
        step,
        note,
        unit: added,
        suffix,
        dates: call.dates,
        replaced: old.as_ref().filter(|(claim, _)| claim.act == Act::Supersede).map(|(_, old)| old.unit.content.as_str()),
        warnings: &linked.warnings,
        body: &new.text.body,
        before: &held.base.sha256,
        after: &after.source_hash,
        removed: old.as_ref().and_then(|(claim, old)| {
            let is_moved = claim.act == Act::Assess && old.unit.form == Form::Compact;
            is_moved.then(|| (old.unit, held.text.body.as_str(), old.name.clone()))
        }),
    };
    let [_, second] = clock(given)?;
    let archive = observed_archive(step, &held, &after, relations.as_ref().map(|added| added.digest.as_str()));
    let edit = Edit {
        command: COMMAND,
        operation: OPERATION,
        logged: (OPERATION, &second, format!("> Structured semantic-unit {step} via observe_memory.")),
        stamp: &given.day,
        why: claim.as_ref().map(|claim| claim.why.clone()),
        reason,
        review: call.review.as_ref(),
        named: unnamed,
        relations,
        has_judged: false,
        warnings: &linked.warnings,
        archive,
        advice: &[],
    };
    let (vault, held, before, after) = (&vault, &held, &before, &after);
    let sides = Sides { request, store, vault, held, before, after, note };
    sides.plan(names.names(), edit, new.body.clone(), others, ids, |semantic, _| added.leaf(semantic))
}

/// What names the log's archive for a save of one unit (`observe_memory.observe_memory`). The answer has no word of it.
fn observed_archive(step: &str, held: &Held, after: &Page, relations: Option<&str>) -> Archive {
    let hashes = [step, &held.path, &held.base.sha256, &after.source_hash];
    let token = hashes.into_iter().chain(relations).collect::<Vec<_>>().join("\0");
    Archive::Untold(format!("observe:{}", hex_digest(token.as_bytes())))
}

/// The plan's clock as Python writes it: to the microsecond, and to the second.
pub(crate) fn clock(given: &Given) -> Result<[String; 2], Refusal> {
    let now = DateTime::at(given.at_ns);
    // Python leaves out a zero fraction, and the name of a history entry or a receipt then has another form.
    require(now.micros != 0, PageUnported)?;
    Ok([now, DateTime { micros: 0, ..now }].map(|time| written(&time)))
}

/// A time in UTC as the pages and the records of a save hold it.
fn written(time: &DateTime) -> String {
    time.iso('T').replace("+00:00", "Z")
}

/// What the plan leaves to the door: the advice that Python may add to the answer and that the save goes without, which
/// is what every save of a note names and `more` of this command, the note's reference, by which the reminder after the
/// next pause names it, and the names that `links::named_before` found.
pub(crate) fn intents(more: &[&str], note: &Side, named_before: Option<Vec<String>>) -> Vec<J> {
    let names = ADVICE_SKIPPED.iter().chain(more);
    let skipped = ("advice_skipped", J::Arr(names.map(|name| J::str(*name)).collect()));
    let named = named_before.map(|names| ("named_before", terminal::texts(&names)));
    let own = ("page_ref", J::Str(note.reference(None)));
    vec![J::obj([Some(skipped), Some(own), named].into_iter().flatten())]
}

/// Whether another page than `path` has this id too.
pub(crate) fn is_shared(store: &Connection, id: &str, path: &str) -> Result<bool, Refusal> {
    let owner = "SELECT 1 FROM identities WHERE exomem_id = ? AND path != ?";
    Ok(store.query_row(owner, params![id, path], |_| Ok(())).optional()?.is_some())
}

/// Whether an earlier unit of the note had this name.
fn is_reserved(store: &Connection, note: &Side, name: &str) -> Result<bool, Refusal> {
    let old = page::reference(STORED_MEMORY, &note.id, Some(name));
    Ok(store.prepare("SELECT 1 FROM store_unit_aliases WHERE old_ref = ?")?.exists([old])?)
}

/// What names a unit of the note, as the note stands before the save.
struct Namer<'a> {
    store: &'a Connection,
    page: &'a Page<'a>,
    note: &'a Side,
    revision: i64,
}

impl Namer<'_> {
    /// The name of a unit: the caller's, or one from its words that no unit of the note has or had.
    fn name(&self, observation: &Observation, asked: Option<&str>) -> Result<String, Refusal> {
        let Namer { store, page, note, revision } = *self;
        let mut taken: HashSet<String> = units(page)?.into_iter().filter_map(|unit| unit.anchor.clone()).collect();
        let mut rows = store.prepare("SELECT anchor FROM store_unit_ids WHERE parent_path = ?")?;
        for anchor in rows.query_map([page.path], |row| row.get(0))? {
            taken.insert(anchor?);
        }
        let is_free = |name: &str| !taken.contains(name);
        let name = match asked {
            Some(name) => {
                require(is_anchor(name) && is_free(name) && !is_reserved(store, note, name)?, ArgsUnported)?;
                name.to_owned()
            }
            None => {
                let base = generated(observation, &page.inputs.compact_kind);
                let name = available(&base, is_free)?;
                if is_reserved(store, note, &name)? {
                    let digest = hex_digest(format!("{name}\0{revision}").as_bytes());
                    available(&format!("{name}-{}", &digest[..12]), is_free)?
                } else {
                    name
                }
            }
        };
        // Another tool may have given this name to a block that is no unit.
        require(!page.reading.body.contains(&format!("^{name}")), PageUnported)?;
        Ok(name)
    }
}

/// `observe_memory._generated_anchor`.
fn generated(observation: &Observation, compact_kind: &str) -> String {
    let content = J::Arr(vec![
        J::str(observation.kind.as_deref().unwrap_or(compact_kind)),
        J::Str(observation.categories.join(", ")),
        J::str(&observation.content),
        J::Arr(observation.tags.iter().map(J::str).collect()),
        observation.context.as_ref().map_or(J::Null, J::str),
        J::Arr(Vec::new()),
    ]);
    let digest = hex_digest(dumps(&content, UNICODE_COMPACT).as_bytes());
    let form = if observation.kind.is_none() { "obs" } else { "unit" };
    format!("{form}-{}", &digest[..12])
}

fn available(base: &str, is_free: impl Fn(&str) -> bool) -> Result<String, Refusal> {
    let more = (2..).map(|number| format!("{base}-{number}"));
    let mut names = std::iter::once(base.to_owned()).chain(more);
    names.find(|name| is_free(name)).filter(|name| is_anchor(name)).ok_or_else(|| back(PageUnported))
}

/// The tags and the context that a reader finds at the end of the caller's text.
pub struct Suffix<'a> {
    pub tags: &'a [String],
    pub context: Option<&'a str>,
}

/// The unit with the name `anchor`, once the page's own words give exactly it and every other unit that was there, one
/// of which may have the name `new_name` now. Where the caller's text ends as tags or a context do, the unit has them,
/// as long as the line stays as the caller wrote it.
fn only_changed<'a>(
    (before, new_name): (&[&Unit], Option<&str>),
    after: &[&'a Unit],
    asked: &Observation,
    (anchor, carried): (&str, &[&String]),
) -> Result<(&'a Unit, Option<Suffix<'a>>), Refusal> {
    let is_other = |unit: &&&Unit| unit.anchor.as_deref() != Some(anchor);
    let added = *after.iter().find(|unit| !is_other(unit)).ok_or_else(|| back(PageUnported))?;
    let is_kept = |(old, now): (&&Unit, &&Unit)| {
        let is_named = old.anchor.is_none() && now.anchor.is_some() && now.anchor.as_deref() == new_name;
        let is_equal = old.identity == now.identity || (is_named && old.identity.signature == now.identity.signature);
        old.form == now.form && is_equal
    };
    let others = [before, after].map(|units| units.iter().filter(is_other));
    let count = others.clone().map(Iterator::count);
    let [old, now] = others;
    require(count[0] == count[1] && old.zip(now).all(is_kept), PageUnported)?;
    let keys = added.categories.iter().map(|(_, key)| key);
    let is_line = asked.kind.is_none();
    let read = Observation {
        content: added.content.clone(),
        tags: added.tags.clone(),
        context: added.context.clone(),
        ..asked.clone()
    };
    let is_same_line = is_line
        && added.tags.ends_with(&asked.tags)
        && (asked.context.is_none() || added.context == asked.context)
        && observation::line(&read, anchor) == observation::line(asked, anchor);
    let words = keys.eq(&asked.categories)
        && (read == *asked || is_same_line)
        && added.relations.is_empty()
        && added.block_names.iter().all(|name| carried.contains(&name));
    let row = |key: &str| added.metadata.get(key).map(str::to_owned);
    let rows = [&asked.verdict, &asked.check_by, &asked.as_of, &asked.until];
    let form = if is_line { Form::Compact } else { Form::Rich };
    let is_kind = asked.kind.as_ref().is_none_or(|kind| *kind == added.kind);
    let has_rows = observation::ROWS[4..].iter().map(|key| row(key)).eq(rows.map(Clone::clone));
    require(words && added.form == form && is_kind && has_rows, PageUnported)?;
    let suffix = Suffix {
        tags: &added.tags[..added.tags.len() - asked.tags.len()],
        context: added.context.as_deref().filter(|_| asked.context.is_none()),
    };
    Ok((added, Some(suffix).filter(|suffix| !suffix.tags.is_empty() || suffix.context.is_some())))
}
