//! What a save of a new note stores and answers (`note.note`, `semantic_writes`).

use rusqlite::Connection;

use super::args;
use super::created::{Ground, Saved};
use super::draft::{draft, named_page, Draft};
use super::links::repr;
use super::logged::Record;
use super::page::stored;
use super::terminal::{texts, Note, Route};
use super::{back, intents, require, units_in, Vault};
use crate::edge::text::prepared::Prepared;
use crate::edge::text::SharedEdit;
use crate::json::J;
use crate::protocol::Reason::VaultLayout;
use crate::save::plan::{Plan, Stage, Write};
use crate::save::rotation::rotate;
use crate::save::{Refusal, Request};
use crate::source::keeps_links;

/// How the audit rows name the save, and how the log does.
const COMMAND: &str = "remember";
const LOGGED: &str = "note";
/// What the receipt says that the save does.
const CREATE: &str = "create";
/// What Python may add to the answer of this save besides what it adds to every save of a note: the pages that say
/// nearly the same or that share its sources, which it finds after the commit.
pub(super) const ADVICE_SKIPPED: [&str; 2] = ["near_duplicate", "overlap"];
/// What an index page says of the vault as a whole.
const ACTIVITY: &str = "## Recent activity";
const COUNTS: &str = "## Counts";

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
    let new = rules.new.as_ref().ok_or_else(|| back(VaultLayout))?;
    let draft = draft(&vault, new, store, given, args::created(&request.args, rules, new)?, CREATE, None)?;
    let units = units_in(&draft.reading, inputs)?;
    let (signal, facts) = &draft.connecting;
    let ground = match &draft.call.reason {
        _ if !facts.is_empty() => Ground::Related(*signal, facts),
        Some(reason) if draft.linked == 0 => Ground::Reviewed { reason, receipt: &draft.receipt_path },
        _ => Ground::Linked(draft.linked),
    };

    let record = Record {
        token: &draft.token,
        kind: "creation",
        path: &draft.path,
        before: None,
        predecessor: None,
        after: &draft.after,
        at: &draft.at,
        placement: Some("type_default"),
    };
    let block = record.block([&[], &draft.told], draft.gained.clone());
    let mut writes = activity(store, &vault, &draft, &given.day, block)?;
    let rotated = rotate(store, inputs, &mut writes, &rules.log, Some(&draft.token))?;
    let receipt = draft.receipt(&ground);
    let (mut cited, mut gains) = (Vec::new(), Vec::new());
    for (source, base, gain) in draft.sources {
        gains.push(Write::Anchors { page: named_page(&source.path)?, base, gains: vec![gain] });
        cited.push(source);
    }
    gains.sort_by(|one, other| one.page().as_str().cmp(other.page().as_str()));
    writes.extend(gains);
    let covers = writes.iter().map(|write| write.page().clone()).collect();
    let record = Prepared::new(receipt, covers);
    writes.insert(0, Write::Prepared { page: named_page(&draft.receipt_path)?, base: None, record });
    writes.push(Write::Create { page: named_page(&draft.path)?, plain: draft.plain, body: draft.body });

    let sensitivity = match draft.call.classes.as_slice() {
        [] => J::from_compact(&new.sensitivity).ok_or_else(|| back(VaultLayout))?,
        classes => new.classes.report(classes)?,
    };
    let written: Vec<String> = writes.iter().map(|write| write.page().as_str().to_owned()).collect();
    let (call, side, named) = (&draft.call, &draft.side, draft.named);
    let saved = Saved {
        given,
        note: Note { rules, inputs, side, units: &units },
        slug: &named.slug,
        made: call.made,
        warnings: call.warning.iter().chain(&named.warning).cloned().collect(),
        unresolved: &draft.unresolved,
        named_in: &draft.named_in,
        cited: &cited,
        rejected: draft.rejected,
        ground,
        has_reason: call.reason.is_some(),
        fingerprint: &draft.fingerprint,
        sealed: &draft.sealed,
        after: &draft.after,
        written: &written,
        sensitivity: &sensitivity,
        bound: call.bound,
        rotated,
    };
    let basis = draft.basis;
    let answer = saved.terminal(&Route::Known(draft.route.as_ref()))?;
    let moved = if basis.is_empty() { J::Null } else { saved.terminal(&Route::Moved)? };
    let mut intents = intents(&ADVICE_SKIPPED, side, draft.named_before);
    // Python's log of the writes names this save and its sources in words of its own.
    let logged = J::obj([("tool", J::str(LOGGED)), ("cited_sources", texts(&call.cited))]);
    intents.push(J::obj([("logged", logged)]));
    let entities = rules.entities.clone();
    Ok(Plan {
        operation: COMMAND.to_owned(),
        writes,
        reads: Vec::new(),
        relations: None,
        landings: Vec::new(),
        entities,
        meta: Vec::new(),
        records: Some(Stage::Routing(basis)),
        derived: Some(vault.inputs.clone()),
        collection_free: true,
        governed: Some(side.path.clone()),
        intents,
        finish: Box::new(move |committed| if committed.records == J::Bool(false) { moved } else { answer }),
    })
}

/// The lines of the index pages and of the log, which has the `record` of the save below its line
/// (`note._plan_navigation`). Python writes the index of the sources and of the entities as they were.
pub(super) fn activity(
    store: &Connection,
    vault: &Vault,
    draft: &Draft,
    day: &str,
    record: String,
) -> Result<Vec<Write>, Refusal> {
    let (inputs, rules, call, second) = (&*vault.inputs, &vault.rules, &draft.call, &draft.second);
    let (made, title, cited) = (call.made, &call.title, draft.sources.len());
    let listing = rules.listing.as_ref().ok_or_else(|| back(VaultLayout))?;
    // One more is right only while the pages are as many as Python found.
    listing.check(store)?;
    for page in listing.pages.keys() {
        keeps_links(store, inputs, rules.editor.is_inside, page)?;
    }
    require([&listing.sources, &listing.entities].iter().all(|page| listing.pages.contains_key(*page)), VaultLayout)?;
    require(stored(store, &rules.log)?.is_some(), VaultLayout)?;
    let bare = format!("{}/{}", call.folder.0, draft.named.stem);
    let name = inputs.layout.relative(&bare);
    let status = made.shows_status.then_some(&made.status);
    let mut what = vec![call.key.to_owned()];
    what.extend((!call.projects.is_empty()).then(|| call.projects.join("+")));
    what.extend(call.typed.listed.iter().cloned());
    what.extend(call.typed.filed.iter().map(|(_, value)| value.clone()));
    what.extend(status.cloned());
    what.push("mobile via evermatter".to_owned());
    let line = format!("- {day} — `{name}` ({}) — \"{title}\"", what.join(", "));
    let scope = match &call.typed.filed {
        Some((field, value)) => format!("{field}={value}"),
        None if call.projects.is_empty() => "cross-cutting".to_owned(),
        None => call.projects.join("+"),
    };
    let logged = &call.typed.logged;
    let mut text =
        format!("> Mobile compile via evermatter. note_type={}. scope={scope}. \"{title}\".{logged}", call.key);
    if let Some(status) = status {
        text.push_str(&format!(" status={status}."));
    }
    if !call.tags.is_empty() {
        let tags = call.tags.iter().map(|tag| repr(tag)).collect::<Result<Vec<_>, _>>()?;
        text.push_str(&format!(" tags: [{}].", tags.join(", ")));
    }
    if cited > 0 {
        text.push_str(&format!(" sources: {cited} cited."));
    }
    text.push_str(&record);
    let mut top = vec![SharedEdit::Recent { section: ACTIVITY.to_owned(), line }];
    let rows = listing.rows.get(&made.row).ok_or_else(|| back(VaultLayout))?;
    top.extend(rows.iter().map(|row| SharedEdit::Count { section: COUNTS.to_owned(), row: row.clone() }));
    let log = SharedEdit::Log { heading: format!("## [{second}] {LOGGED} | {name}"), text, names_trim: false };
    let mut pages = vec![(&listing.top, top), (&listing.sources, vec![])];
    if let Some(notes) = &listing.notes {
        let heading = listing.headings.get(&made.row).ok_or_else(|| back(VaultLayout))?;
        let row = call.folder.1.map(str::to_owned);
        let count = heading.iter().map(|heading| SharedEdit::Heading { heading: heading.clone(), row: row.clone() });
        pages.push((notes, count.collect()));
    }
    pages.extend([(&listing.entities, vec![]), (&rules.log, vec![log])]);
    pages.into_iter().map(|(page, edits)| Ok(Write::Shared { page: named_page(page)?, edits })).collect()
}
