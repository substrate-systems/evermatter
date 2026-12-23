//! A new note before its save: its name, its page, the pages that it cites, and what its receipt binds (`note.note` up
//! to its navigation, `semantic_writes.preflight_creation`).

use std::collections::HashSet;

use rusqlite::Connection;
use serde_json::{json, Map, Value};

use super::args::{self, NewCall};
use super::created::Ground;
use super::links::{connecting, named_before, shown_as, targets, written};
use super::names::{referred, settled, Resolver};
use super::naming::Named;
use super::page::{self, check, stored, Side};
use super::relations::{naming, Cited, Direction, Others, Relations};
use super::review::{base64url, fingerprint};
use super::routing::Basis;
use super::rules::{New, Projects, Rules};
use super::stated::{gained, in_prose, rows, stated, Row};
use super::{back, clock, is_shared, require, tags, units, Vault};
use crate::derive::inputs::Inputs;
use crate::derive::page::Page;
use crate::derive::parse::{self, Reading};
use crate::derive::resolve::Found;
use crate::derive::units::scan;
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

pub struct Draft<'a> {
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
    /// What the note says of the links in its text, and what the text names.
    pub unresolved: Vec<String>,
    pub named_in: NamedIn,
    /// The relations that connect the note, with what they say of it. Without any, how many pages of the vault the text
    /// links to. A note that has neither has a reason in `call`.
    pub connecting: (&'static str, Vec<(Direction, J)>),
    pub linked: usize,
    /// The relations that the text states, and each one as the record of the save keeps it.
    pub told: Vec<Row>,
    pub gained: Vec<J>,
    /// See `links::named_before`.
    pub named_before: Option<Vec<String>>,
    /// The pages that the note cites, with what each one gains.
    pub sources: Vec<(Cited, Base, Gain)>,
    /// What the answer says of the note's citations, and of the pages that name it before it is there.
    pub rejected: Vec<J>,
    /// The collection that the note may belong to, and what that answer rests on.
    pub route: Option<J>,
    pub basis: Basis,
    /// Where the receipt of the save goes, and what it binds.
    pub receipt_path: String,
    pub fingerprint: String,
    pub token: String,
    pub sealed: String,
}

/// How many relations the text of a note states, and how many pages it names, as an answer counts them.
pub struct NamedIn {
    /// The relations of the note itself, and those of its units.
    pub related: [usize; 2],
    /// The pages that a link names, and those that one outside the relations does.
    pub targets: [usize; 2],
}

impl NamedIn {
    fn of(text: &str, inputs: &Inputs, rules: &Rules) -> Result<NamedIn, Refusal> {
        let found = scan(text, &inputs.compact_kind, inputs.max_categories).map_err(|_| back(PageUnported))?;
        let (told, is_sound) = in_prose(&found, inputs, rules)?;
        require(is_sound, PageUnported)?;
        let lines: HashSet<usize> = told.iter().filter_map(|row| row.line).collect();
        let of_units = told.iter().filter(|row| row.is_of_unit()).count();
        Ok(NamedIn { related: [told.len() - of_units, of_units], targets: targets(text, &lines) })
    }
}

pub fn draft<'a>(
    vault: &'a Vault,
    new: &'a New,
    store: &Connection,
    given: &Given,
    call: NewCall<'a>,
) -> Result<Draft<'a>, Refusal> {
    let (inputs, rules, made) = (&*vault.inputs, &vault.rules, call.made);
    settled(store, inputs, rules)?;
    tags::check(store, &call.tags, new, &rules.routing.words)?;
    let mut names = Resolver::over(store, inputs, rules)?;
    let holds = |path: &str| holds_name(vault, store, path);
    let named = new.names.free(store, names.names(), call.folder.0, &call.title, holds)?;
    let path = format!("{}/{}.md", call.folder.0, named.stem);
    names.add(&path, &call.title);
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
    let page = note::New {
        note_type: call.key,
        id: (&new.id_field, &id),
        title: &call.title,
        top: &call.typed.top,
        project: call.projects.first().filter(|_| made.projects == Some(Projects::Single)).map(String::as_str),
        status: &made.status,
        made: &second,
        lead: &call.typed.lead,
        sources: &links,
        projects: if made.projects == Some(Projects::List) { &call.projects } else { &[] },
        tail: &call.typed.tail,
        tags: &call.tags,
        supersedes: None,
        content: &text.text,
    };
    let body = page.page().ok_or_else(|| back(PageUnported))?;
    let stored = std::str::from_utf8(body.bytes()).map_err(|_| back(PageUnported))?.to_owned();
    let place = inputs.place(store, &path)?;
    let reading = parse::read(stored, inputs.grammar(place))?;
    let page = Page::new(&path, place, &reading, inputs)?;
    check(&page, rules)?;
    require(place.routed && page.title == call.title, PageUnported)?;
    let side = Side::of(&page, rules)?;
    let units = units(&page)?;
    require(side.id == id && !units.is_empty(), PageUnported)?;

    let mut others = Others::new(store, inputs, rules);
    let relating = naming(store, &path, &call.title, inputs)?;
    let stated = stated(store, (&page, &side), &relating, names.names(), &mut others)?;
    let relations = Relations::of([].iter(), stated, &side, &mut others)?;
    let told = rows(&page, rules)?.0;
    let gained = gained(&told, &side, names.names(), &mut others)?;

    let (route, basis) = rules.routing.advice(store, &page, &side, &units, rules)?;
    let related = relations.connecting();
    let linked = if related.1.is_empty() { connecting(store, &page, rules, names.names())? } else { 0 };
    require(!related.1.is_empty() || linked > 0 || call.reason.is_some(), PageUnported)?;
    let token = json!({
        "version": TOKEN_VERSION, "writer": "note", "operation": "create", "destination": path,
        "render_date": given.day, "render_stamp": second, "registrations": [], "vocabulary_binding": null,
    });
    let token = base64url(token.to_string().as_bytes());
    let fingerprint = fingerprint(&id, &reading.stored);
    let sealed = json!({
        "schema_version": RECEIPT_VERSION, "draft_id": id, "destination": path, "content_fingerprint": fingerprint,
        "draft_token_hash": hex_digest(token.as_bytes()),
    });
    Ok(Draft {
        at,
        second,
        named,
        body,
        after: page.source_hash.clone(),
        side,
        unresolved: text.warnings,
        named_in: NamedIn::of(&text.text, inputs, rules)?,
        connecting: related,
        linked,
        told,
        gained,
        named_before: named_before(None, &page, rules, names.names())?,
        rejected: relations.rejected(),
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
            Ground::Related(..) | Ground::Linked(_) => ("qualifying", None),
            Ground::Reviewed { reason, .. } => ("reviewed_none", Some(reason)),
        };
        let receipt = json!({
            "schema_version": RECEIPT_VERSION, "kind": kind, "operation": "create", "reason": reason,
            "page_identity": self.id, "page_path_at_review": self.path, "content_fingerprint": self.fingerprint,
            "draft_hash": self.sealed, "draft_token_hash": hex_digest(self.token.as_bytes()),
            "predecessor_content_hash": null, "predecessor_path": null, "provenance_server_at": self.at,
        });
        match receipt {
            Value::Object(receipt) => receipt,
            _ => unreachable!("the literal is an object"),
        }
    }
}

/// Whether the page keeps its name and its title from a new one.
fn holds_name(vault: &Vault, store: &Connection, path: &str) -> Result<bool, Refusal> {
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
    let id = page::with(store, &path, held.text.clone(), inputs, |page| page::cited(page, &vault.rules))?;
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
    Ok((Cited { path, link }, held.base, gain))
}

pub fn named_page(path: &str) -> Result<PageRef, Refusal> {
    PageRef::new(path).ok_or_else(|| back(PageUnported))
}
