//! What a save of a new note stores and answers (`note.note`, `semantic_writes`), for the types that ask for no value
//! of their own.

use rusqlite::Connection;
use serde_json::{json, Map, Value};

use super::args::{self, NewCall};
use super::created::{Ground, Saved};
use super::links::{connecting, named_before, repr, shown_as, targets, written};
use super::logged::Record;
use super::names::{referred, settled, Resolver};
use super::naming::named;
use super::page::{self, check, stored, Side};
use super::relations::{citations, Cited, Said};
use super::review::{base64url, fingerprint};
use super::rules::{New, Projects};
use super::tags;
use super::terminal::{texts, Note, Route};
use super::{back, clock, intents, is_shared, require, units, Vault};
use crate::derive::page::Page;
use crate::derive::parse;
use crate::derive::resolve::Found;
use crate::edge::text::prepared::Prepared;
use crate::edge::text::{note, Gain, SharedEdit};
use crate::json::J;
use crate::model::PageRef;
use crate::protocol::Reason::{ArgsUnported, DerivationBehind, NameUnresolved, PageUnported, VaultLayout};
use crate::save::plan::{Base, Plan, Write};
use crate::save::terminal::dashed;
use crate::save::{Refusal, Request};
use crate::sha256::hex_digest;
use crate::source::keeps_links;

/// How the audit rows name the save, and how the log does.
const COMMAND: &str = "remember";
const LOGGED: &str = "note";
/// What Python may add to the answer of this save besides what it adds to every save of a note: the pages that say
/// nearly the same or that share its sources, which it finds after the commit.
const ADVICE_SKIPPED: [&str; 2] = ["near_duplicate", "overlap"];
/// What an index page says of the vault as a whole.
const ACTIVITY: &str = "## Recent activity";
const COUNTS: &str = "## Counts";
/// `creation_draft._TOKEN_VERSION`, and the version of the receipt.
const TOKEN_VERSION: i64 = 3;
const RECEIPT_VERSION: i64 = 2;
/// The endings of the page beside an original file, of which a source may be either.
const COMPANIONS: [&str; 2] = ["-notes.md", ".md.md"];

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules, given) = (&*vault.inputs, &*vault.rules, &request.given);
    let new = rules.new.as_ref().ok_or_else(|| back(VaultLayout))?;
    let call = args::created(&request.args, rules, new)?;
    let made = call.made;
    settled(store, inputs, rules)?;
    tags::check(store, &call.tags, new, &rules.routing.words)?;
    let mut names = Resolver::over(store, inputs, rules)?;
    let holds = |path: &str| holds_name(&vault, store, path);
    let named = new.names.free(store, names.names(), call.folder.0, &call.title, holds)?;
    let bare = format!("{}/{}", call.folder.0, named.stem);
    let path = format!("{bare}.md");
    names.add(&path, &call.title);
    let mut sources = Vec::new();
    for source in &call.sources {
        let found = source_page(store, &vault, new, &names, source, &path)?;
        if !sources.iter().any(|(known, ..): &(Cited, _, _)| known.path == found.0.path) {
            sources.push(found);
        }
    }
    let linked = written(&call.content, names.names(), &inputs.layout, &rules.editor)?;
    require(args::is_plain(&linked.text, rules), ArgsUnported)?;

    let [at, second] = clock(given)?;
    let id = dashed(given.ids().take()?)?;
    let links: Vec<String> = sources.iter().map(|(cited, ..)| cited.link.clone()).collect();
    let text = note::New {
        note_type: call.key,
        id: (&new.id_field, &id),
        title: &call.title,
        project: call.projects.first().filter(|_| made.projects == Some(Projects::Single)).map(String::as_str),
        status: &made.status,
        made: &second,
        sources: &links,
        projects: if made.projects == Some(Projects::List) { &call.projects } else { &[] },
        tags: &call.tags,
        content: &linked.text,
    };
    let body = text.page().ok_or_else(|| back(PageUnported))?;
    let text = std::str::from_utf8(body.bytes()).map_err(|_| back(PageUnported))?.to_owned();
    let place = inputs.place(store, &path)?;
    let reading = parse::read(text, inputs.grammar(place))?;
    let page = Page::new(&path, place, &reading, inputs)?;
    check(&page, rules)?;
    require(place.routed && page.title == call.title, PageUnported)?;
    let side = Side::of(&page, rules)?;
    let units = units(&page)?;
    require(side.id == id && !units.is_empty(), PageUnported)?;

    let (route, basis) = rules.routing.advice(store, &page, &side, &units, rules)?;
    let receipt = format!("{}/{id}.json", rules.reviews);
    let ground = match (connecting(store, &page, rules, names.names())?, &call.reason) {
        (0, Some(reason)) => Ground::Reviewed { reason, receipt: &receipt },
        (0, None) => return Err(back(PageUnported)),
        (pages, _) => Ground::Linked(pages),
    };
    let after = &page.source_hash;
    let token = json!({
        "version": TOKEN_VERSION, "writer": "note", "operation": "create", "destination": path,
        "render_date": given.day, "render_stamp": second, "registrations": [], "vocabulary_binding": null,
    });
    let token = base64url(token.to_string().as_bytes());
    let fingerprint = fingerprint(&id, &reading.stored);
    let draft = json!({
        "schema_version": RECEIPT_VERSION, "draft_id": id, "destination": path, "content_fingerprint": fingerprint,
        "draft_token_hash": hex_digest(token.as_bytes()),
    });
    let sealed = hex_digest(draft.to_string().as_bytes());
    let draft = Draft { id: &id, path: &path, fingerprint: &fingerprint, token: &token, sealed };

    let record = Record {
        token: draft.token,
        kind: "creation",
        path: draft.path,
        before: None,
        after,
        at: &at,
        placement: Some("type_default"),
    };
    let logged = Logged { bare: &bare, day: &given.day, second: &second, record: record.block() };
    let mut writes = activity(store, &vault, &call, sources.len(), logged)?;
    let (mut cited, mut gains) = (Vec::new(), Vec::new());
    for (source, base, gain) in sources {
        gains.push(Write::Anchors { page: named_page(&source.path)?, base, gains: vec![gain] });
        cited.push(source);
    }
    gains.sort_by(|one, other| one.page().as_str().cmp(other.page().as_str()));
    writes.extend(gains);
    let covers = writes.iter().map(|write| write.page().clone()).collect();
    let record = Prepared::new(draft.receipt(&ground, &at), covers);
    writes.insert(0, Write::Prepared { page: named_page(&receipt)?, base: None, record });
    writes.push(Write::Create { page: named_page(&path)?, body });

    let sensitivity = J::from_compact(&new.sensitivity).ok_or_else(|| back(VaultLayout))?;
    let written: Vec<String> = writes.iter().map(|write| write.page().as_str().to_owned()).collect();
    let saved = Saved {
        given,
        note: Note { rules, inputs, side: &side, units: &units },
        slug: &named.slug,
        made,
        warnings: call.warning.iter().chain(&named.warning).cloned().collect(),
        unresolved: &linked.warnings,
        targets: targets(&linked.text),
        cited: &cited,
        rejected: citations(&cited, &side, inputs, rules)?.iter().filter_map(Said::rejection).collect(),
        ground,
        has_reason: call.reason.is_some(),
        fingerprint: &fingerprint,
        sealed: &draft.sealed,
        after,
        written: &written,
        sensitivity: &sensitivity,
    };
    let answer = saved.terminal(&Route::Known(route.as_ref()))?;
    let moved = if basis.is_empty() { J::Null } else { saved.terminal(&Route::Moved)? };
    let mut intents = intents(&ADVICE_SKIPPED, named_before(None, &page, names.names())?);
    // Python's log of the writes names this save and its sources in words of its own.
    let logged = J::obj([("tool", J::str(LOGGED)), ("cited_sources", texts(&call.cited))]);
    intents.push(J::obj([("logged", logged)]));
    let (stated, entities, stem) = (vault.clone(), rules.entities.clone(), named.stem);
    let is_vault_wide = new.names.is_vault_wide;
    Ok(Plan {
        operation: COMMAND.to_owned(),
        writes,
        reads: Vec::new(),
        relations: None,
        landings: Vec::new(),
        entities,
        meta: Vec::new(),
        records: Some(Box::new(move |store, _| {
            // Another save may have taken the name since.
            let rivals = if is_vault_wide { self::named(store, &stem)? } else { Vec::new() };
            for path in rivals {
                if holds_name(&stated, store, &path)? {
                    return Err(Refusal::Conflict);
                }
            }
            Ok(J::Bool(basis.stands(store)?))
        })),
        derived: Some(vault.inputs.clone()),
        collection_free: true,
        intents,
        finish: Box::new(move |committed| if committed.records == J::Bool(false) { moved } else { answer }),
    })
}

/// Whether the page keeps its name and its title from a new one.
fn holds_name(vault: &Vault, store: &Connection, path: &str) -> Result<bool, Refusal> {
    match vault.rules.loose.get(path) {
        Some((_, holds)) => Ok(*holds),
        None => Ok(vault.inputs.place(store, path)?.holds_name),
    }
}

fn named_page(path: &str) -> Result<PageRef, Refusal> {
    PageRef::new(path).ok_or_else(|| back(PageUnported))
}

/// The page that the note at `own` draws from, with what that page gains (`source_closure._resolve_one`). Gives the
/// call back where Python would go on to another page, or bind the original of this one.
fn source_page(
    store: &Connection,
    vault: &Vault,
    new: &New,
    names: &Resolver,
    word: &str,
    own: &str,
) -> Result<(Cited, Base, Gain), Refusal> {
    let (inputs, names, by_id) = (&*vault.inputs, names.names(), referred(store, word)?);
    let one = |word: &str| match names.find(word, &inputs.layout)? {
        Found::Pages(_, mut paths) if paths.len() == 1 => Ok(paths.remove(0)),
        _ => Err(back(NameUnresolved)),
    };
    let path = match by_id {
        Some((path, _)) => path,
        None => {
            require(!word.contains(['#', '[', ']']), NameUnresolved)?;
            one(word)?
        }
    };
    let held = stored(store, &path)?.ok_or_else(|| back(NameUnresolved))?;
    let stem = path.strip_suffix(".md").ok_or_else(|| back(PageUnported))?;
    require(new.citable.iter().any(|folder| path.starts_with(folder.as_str())), PageUnported)?;
    let (note_type, id) = page::with(store, &path, held.text.clone(), inputs, |page| page::cited(page, &vault.rules))?;
    require(!is_shared(store, &id, &path)? && !new.corrected.contains(&id), PageUnported)?;
    require(stored(store, &format!("{}/{id}.json", new.custody))?.is_none(), PageUnported)?;
    for ending in COMPANIONS {
        require(stored(store, &format!("{stem}{ending}"))?.is_none(), PageUnported)?;
    }
    let editor = &vault.rules.editor;
    let link = shown_as(&path, names, &inputs.layout, editor)?;
    require(!link.contains(['"', '\\']) && one(&link)? == path, PageUnported)?;
    let citing = inputs.layout.linked(own, editor.is_inside);
    let gain = note::cited(&held.text, citing).ok_or_else(|| back(PageUnported))?;
    Ok((Cited { path, link, note_type, id }, held.base, gain))
}

/// What the log and the index say of the save, but for the words of the call.
struct Logged<'a> {
    /// The path of the note without its ending.
    bare: &'a str,
    day: &'a str,
    second: &'a str,
    /// The record below the line in the log.
    record: String,
}

/// The lines of the index pages and of the log (`note._plan_navigation`). Python writes the index of the sources and of
/// the entities as they were.
fn activity(
    store: &Connection,
    vault: &Vault,
    call: &NewCall,
    cited: usize,
    logged: Logged,
) -> Result<Vec<Write>, Refusal> {
    let (inputs, rules, made, title) = (&*vault.inputs, &*vault.rules, call.made, &call.title);
    let listing = rules.listing.as_ref().ok_or_else(|| back(VaultLayout))?;
    for (page, sha256) in &listing.pages {
        require(stored(store, page)?.is_some_and(|held| held.base.sha256 == *sha256), VaultLayout)?;
        keeps_links(store, inputs, rules.editor.is_inside, page)?;
    }
    // One more is right only while the pages are as many as Python found.
    require(listing.census.stands(store)?, DerivationBehind)?;
    require([&listing.sources, &listing.entities].iter().all(|page| listing.pages.contains_key(*page)), VaultLayout)?;
    require(stored(store, &rules.log)?.is_some(), VaultLayout)?;
    let Logged { bare, day, second, record } = logged;
    let name = inputs.layout.relative(bare);
    let status = made.shows_status.then_some(&made.status);
    let mut what = vec![call.key.to_owned()];
    what.extend((!call.projects.is_empty()).then(|| call.projects.join("+")));
    what.extend(status.cloned());
    what.push("mobile via evermatter".to_owned());
    let line = format!("- {day} — `{name}` ({}) — \"{title}\"", what.join(", "));
    let scope = if call.projects.is_empty() { "cross-cutting".to_owned() } else { call.projects.join("+") };
    let mut text =
        format!("> Mobile compile via evermatter. note_type={}. scope={scope}. \"{title}\".", call.key);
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

/// The note before its save, as its receipt binds it (`creation_draft`).
struct Draft<'a> {
    id: &'a str,
    path: &'a str,
    fingerprint: &'a str,
    token: &'a str,
    sealed: String,
}

impl Draft<'_> {
    /// The receipt that the note's creation leaves, without the digest that only the turn knows.
    fn receipt(&self, ground: &Ground, at: &str) -> Map<String, Value> {
        let (kind, reason) = match ground {
            Ground::Linked(_) => ("qualifying", None),
            Ground::Reviewed { reason, .. } => ("reviewed_none", Some(reason)),
        };
        let receipt = json!({
            "schema_version": RECEIPT_VERSION, "kind": kind, "operation": "create", "reason": reason,
            "page_identity": self.id, "page_path_at_review": self.path, "content_fingerprint": self.fingerprint,
            "draft_hash": self.sealed, "draft_token_hash": hex_digest(self.token.as_bytes()),
            "predecessor_content_hash": null, "predecessor_path": null, "provenance_server_at": at,
        });
        match receipt {
            Value::Object(receipt) => receipt,
            _ => unreachable!("the literal is an object"),
        }
    }
}
