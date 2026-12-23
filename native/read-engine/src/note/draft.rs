//! A new note before its save: its name, its page, the pages that it cites, and what its receipt binds (`note.note` up
//! to its navigation, `semantic_writes.preflight_creation`).

use rusqlite::Connection;
use serde_json::{json, Map, Value};

use super::args::{self, NewCall};
use super::created::Ground;
use super::links::{self, connecting, named_before, shown_as, targets, written};
use super::names::{referred, settled, Resolver};
use super::naming::Named;
use super::page::{self, check, stored, Side};
use super::relations::{citing, naming, Cited, Citing};
use super::review::{base64url, fingerprint};
use super::routing::Basis;
use super::rules::{New, Projects};
use super::{back, clock, is_shared, require, tags, units, Vault};
use crate::derive::page::Page;
use crate::derive::parse::{self, Reading};
use crate::derive::resolve::Found;
use crate::derive::unicode::casefold;
use crate::edge::text::sensitivity::Classes;
use crate::edge::text::{note, Body, Gain};
use crate::json::J;
use crate::model::PageRef;
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported};
use crate::save::plan::Base;
use crate::save::terminal::dashed;
use crate::save::{Given, Refusal};
use crate::sha256::hex_digest;

/// `creation_draft._TOKEN_VERSION`, and the version of the receipt.
const TOKEN_VERSION: i64 = 3;
const RECEIPT_VERSION: i64 = 2;
/// The endings of the page beside an original file, of which a source may be either.
const COMPANIONS: [&str; 2] = ["-notes.md", ".md.md"];

/// The page whose place the new note takes.
#[derive(Clone, Copy)]
pub struct Older<'a> {
    pub page: &'a Page<'a>,
    /// The text of the link to it, which the note's header holds.
    pub link: &'a str,
}

pub struct Draft<'a> {
    /// What the save does, as its receipt says.
    operation: &'static str,
    /// The path and the hash of the page whose place the note takes.
    predecessor: Option<[String; 2]>,
    pub call: NewCall<'a>,
    /// The time of the save, and the same to the second.
    pub at: String,
    pub second: String,
    pub named: Named,
    pub path: String,
    pub id: String,
    pub body: Body,
    pub reading: Reading,
    /// The hash of the page.
    pub after: String,
    pub side: Side,
    /// What the note says of the links in its text, and how many pages the text names.
    pub unresolved: Vec<String>,
    pub targets: usize,
    /// How many pages of the vault the text links to. A note that links to none has a reason in `call`.
    pub linked: usize,
    /// See `links::named_before`.
    pub named_before: Option<Vec<String>>,
    /// The pages that the note cites, with what each one gains.
    pub sources: Vec<(Cited, Base, Gain)>,
    /// The pages that cite the note before it is there.
    pub citing: Vec<Citing>,
    /// The collection that the note may belong to, and what that answer rests on.
    pub route: Option<J>,
    pub basis: Basis,
    /// Where the receipt of the save goes, and what it binds.
    pub receipt_path: String,
    pub fingerprint: String,
    pub token: String,
    pub sealed: String,
}

pub fn draft<'a>(
    vault: &'a Vault,
    new: &'a New,
    store: &Connection,
    given: &Given,
    call: NewCall<'a>,
    operation: &'static str,
    older: Option<Older>,
) -> Result<Draft<'a>, Refusal> {
    let (inputs, rules, made) = (&*vault.inputs, &*vault.rules, call.made);
    settled(store, inputs, rules)?;
    tags::check(store, &call.tags, new, &rules.routing.words)?;
    let mut names = Resolver::over(store, inputs, rules)?;
    let holds = |path: &str| holds_name(vault, store, path);
    let named = new.names.free(store, names.names(), call.folder.0, &call.title, holds)?;
    let path = format!("{}/{}.md", call.folder.0, named.stem);
    names.add(&path, &call.title);
    if let Some(older) = older {
        // Beside the new note the link must still lead to the older page alone.
        let found = names.names().find(older.link, &inputs.layout)?;
        let is_it = matches!(found, Found::Pages(_, paths) if paths.as_slice() == [older.page.path]);
        require(is_it && !older.link.contains(['"', '\\']), PageUnported)?;
    }
    let mut sources = Vec::new();
    for source in &call.sources {
        let found = source_page(store, vault, new, &names, source, &path)?;
        if !sources.iter().any(|(known, ..): &(Cited, _, _)| known.path == found.0.path) {
            sources.push(found);
        }
    }
    let text = written(&call.content, names.names(), &inputs.layout, &rules.editor)?;
    require(args::is_plain(&text.text, rules), ArgsUnported)?;

    let [at, second] = clock(given)?;
    let id = dashed(given.ids().take()?)?;
    let links: Vec<String> = sources.iter().map(|(cited, ..)| cited.link.clone()).collect();
    let words = |supersedes| note::New {
        note_type: call.key,
        id: (&new.id_field, &id),
        title: &call.title,
        top: &call.typed.top,
        classes: Classes { field: &new.classes.field, names: &call.classes },
        project: call.projects.first().filter(|_| made.projects == Some(Projects::Single)).map(String::as_str),
        status: &made.status,
        made: &second,
        lead: &call.typed.lead,
        sources: &links,
        projects: if made.projects == Some(Projects::List) { &call.projects } else { &[] },
        tail: &call.typed.tail,
        tags: &call.tags,
        supersedes,
        content: &text.text,
    };
    let place = inputs.place(store, &path)?;
    let read = |supersedes| {
        let body = words(supersedes).page().ok_or_else(|| back(PageUnported))?;
        let stored = std::str::from_utf8(body.bytes()).map_err(|_| back(PageUnported))?.to_owned();
        Ok::<_, Refusal>((body, parse::read(stored, inputs.grammar(place))?))
    };
    let (mut body, mut reading) = read(None)?;
    check(&Page::new(&path, place, &reading, inputs)?, rules)?;
    if let Some(older) = older {
        // The one relation of its header, which `check` takes from no page.
        (body, reading) = read(Some(older.link))?;
        require(reading.is_valid && reading.is_strict, PageUnported)?;
    }
    let page = Page::new(&path, place, &reading, inputs)?;
    require(place.routed && page.title == call.title, PageUnported)?;
    let side = Side::of(&page, rules)?;
    if let Some(older) = older {
        // Python's advice on such a name counts it as new for one question and as known for another, and the door has
        // one list for both.
        let known: Vec<String> = links::named(older.page)?.into_iter().map(casefold).collect();
        for target in links::named(&page)?.into_iter().filter(|target| known.contains(&casefold(target))) {
            require(names.names().resolve(target, &inputs.layout)?.is_page, PageUnported)?;
        }
    }
    let units = units(&page)?;
    require(side.id == id && !units.is_empty(), PageUnported)?;

    let (route, basis) = rules.routing.advice(store, &page, &side, &units, rules)?;
    let linked = connecting(store, &page, rules, names.names())?;
    require(older.is_some() || linked > 0 || call.reason.is_some(), PageUnported)?;
    let token = json!({
        "version": TOKEN_VERSION, "writer": "note", "operation": operation, "destination": path,
        "render_date": given.day, "render_stamp": second, "registrations": [], "vocabulary_binding": null,
    });
    let token = base64url(token.to_string().as_bytes());
    let fingerprint = fingerprint(&id, &reading.stored);
    let sealed = json!({
        "schema_version": RECEIPT_VERSION, "draft_id": id, "destination": path, "content_fingerprint": fingerprint,
        "draft_token_hash": hex_digest(token.as_bytes()),
    });
    Ok(Draft {
        operation,
        predecessor: older.map(|older| [older.page.path.to_owned(), older.page.source_hash.clone()]),
        at,
        second,
        named,
        body,
        after: page.source_hash.clone(),
        side,
        unresolved: text.warnings,
        targets: targets(&text.text),
        linked,
        named_before: named_before(older.map(|older| older.page), &page, names.names())?,
        citing: citing(store, &naming(store, &path, &call.title, inputs)?, &path, names.names(), inputs, rules)?,
        sources,
        route,
        basis,
        receipt_path: format!("{}/{id}.json", rules.reviews),
        fingerprint,
        token,
        sealed: hex_digest(sealed.to_string().as_bytes()),
        call,
        path,
        id,
        reading,
    })
}

impl Draft<'_> {
    /// The receipt that the note's creation leaves, without the digest that only the turn knows.
    pub fn receipt(&self, ground: &Ground) -> Map<String, Value> {
        let (kind, reason) = match ground {
            Ground::Linked(_) => ("qualifying", None),
            Ground::Reviewed { reason, .. } => ("reviewed_none", Some(reason)),
        };
        let [path, hash] = [0, 1].map(|at| self.predecessor.as_ref().map(|older| &older[at]));
        let receipt = json!({
            "schema_version": RECEIPT_VERSION, "kind": kind, "operation": self.operation, "reason": reason,
            "page_identity": self.id, "page_path_at_review": self.path, "content_fingerprint": self.fingerprint,
            "draft_hash": self.sealed, "draft_token_hash": hex_digest(self.token.as_bytes()),
            "predecessor_content_hash": hash, "predecessor_path": path, "provenance_server_at": self.at,
        });
        match receipt {
            Value::Object(receipt) => receipt,
            _ => unreachable!("the literal is an object"),
        }
    }
}

/// Whether the page keeps its name and its title from a new one.
pub fn holds_name(vault: &Vault, store: &Connection, path: &str) -> Result<bool, Refusal> {
    match vault.rules.loose.get(path) {
        Some((_, holds)) => Ok(*holds),
        None => Ok(vault.inputs.place(store, path)?.holds_name),
    }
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

pub fn named_page(path: &str) -> Result<PageRef, Refusal> {
    PageRef::new(path).ok_or_else(|| back(PageUnported))
}
