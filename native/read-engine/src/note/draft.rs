//! A new note before its save: its name, its page, the pages that it cites, and what its receipt binds (`note.note` up
//! to its navigation, `semantic_writes.preflight_creation`).

use std::collections::{BTreeMap, BTreeSet, HashSet};

use rusqlite::Connection;
use serde_json::{json, Map, Value};

use super::args::{self, NewCall};
use super::created::Ground;
use super::links::{self, connecting, named_before, names_itself, shown_as, targets, written};
use super::names::{referred, settled, Resolver};
use super::naming::Named;
use super::page::{self, check, is_reviewed, stored, Side};
use super::relations::{naming, Cited, Direction, Others, Relations};
use super::review::{base64url, fingerprint};
use super::routing::Basis;
use super::rules::{New, Projects, Rules};
use super::stated::{gained, in_prose, rows, stated, Row};
use super::{back, clock, is_shared, require, tags, typed, units, Vault};
use crate::derive::inputs::{Headings, Inputs};
use crate::derive::interpret::recognised;
use crate::derive::page::Page;
use crate::derive::parse::Reading;
use crate::derive::resolve::Found;
use crate::derive::unicode::casefold;
use crate::derive::units::{scan, Form};
use crate::edge::text::sensitivity::Classes;
use crate::edge::text::{note, Body, Gain};
use crate::json::J;
use crate::model::PageRef;
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported};
use crate::save::plan::Base;
use crate::save::terminal::dashed;
use crate::save::{Given, Refusal};
use crate::sha256::hex_digest;

/// `semantic_writes._TOKEN_VERSION`.
const TOKEN_VERSION: i64 = 3;
/// The version of the receipt.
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

/// What an answer counts in the text of a new note. Python reads the text for it without the vault's own words for a
/// heading, and takes no line outside a section for relations as a relation of the note.
pub struct NamedIn {
    /// The kinds of the units with a heading, each at its first place, with how many there are.
    pub kinds: Vec<(String, i64)>,
    /// The relations of the note itself, and those of its units.
    pub related: [usize; 2],
    /// The pages that a link names, and those that one outside the relations does.
    pub targets: [usize; 2],
}

impl NamedIn {
    fn of(text: &str, inputs: &Inputs, rules: &Rules) -> Result<NamedIn, Refusal> {
        let found = scan(text, &inputs.compact_kind, inputs.max_categories).map_err(|_| back(PageUnported))?;
        let headings = Headings { written: inputs.headings.written.clone(), resolved: BTreeSet::new() };
        let mut kinds: Vec<(String, i64)> = Vec::new();
        for unit in recognised(&found, &headings).into_iter().filter(|unit| unit.form == Form::Rich) {
            let own = page::kind(unit, inputs, rules).ok_or_else(|| back(PageUnported))?;
            match kinds.iter_mut().find(|(kind, _)| kind == own) {
                Some((_, count)) => *count += 1,
                None => kinds.push((own.to_owned(), 1)),
            }
        }
        let (told, is_sound) = in_prose(&found, &headings, inputs, rules)?;
        require(is_sound, PageUnported)?;
        let told: Vec<&Row> = told.iter().filter(|row| row.is_of_unit() || row.is_listed()).collect();
        let lines: HashSet<usize> = told.iter().filter_map(|row| row.line).collect();
        let of_units = told.iter().filter(|row| row.is_of_unit()).count();
        Ok(NamedIn { kinds, related: [told.len() - of_units, of_units], targets: targets(text, &lines) })
    }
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
    let (inputs, rules, made) = (&*vault.inputs, &vault.rules, call.made);
    settled(store, inputs, rules)?;
    tags::check(store, &call.tags, new, &rules.routing.words)?;
    let mut names = Resolver::over(store, inputs, rules)?;
    let holds = |path: &str| holds_name(vault, store, path);
    // The name of some types starts with a month, which the call gives or the day of the save.
    let month = call.typed.month.as_deref().or(if made.is_dated { given.day.get(..typed::MONTH) } else { None });
    let prefix = month.map(|month| format!("{month}-")).unwrap_or_default();
    let named = new.names.free(store, names.names(), call.folder.0, &prefix, &call.title, holds)?;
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
        filed: call.typed.filed.as_ref().map(|(field, value)| (field.as_str(), value.as_str())),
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
        Ok::<_, Refusal>((body, page::read_text(stored, place, inputs)?))
    };
    let (mut body, mut reading) = read(None)?;
    let bare = Page::new(&path, place, &reading, inputs)?;
    check(&bare, rules)?;
    let (side, told) = (Side::of(&bare, rules)?, rows(&bare, rules)?.0);
    let mut others = Others::new(store, inputs, rules);
    let relating = naming(store, &path, &call.title, inputs)?;
    let stated = stated(store, (&bare, &side), &relating, names.names(), &mut others)?;
    let relations = Relations::of([].iter(), stated, &side, &mut others)?;
    let gained = gained(None, (&told, &side), names.names(), &mut others)?;
    let related = relations.connecting();
    if let Some(older) = older {
        // The header relates the note to the older page, and the answer of such a save has a place for that alone.
        require(related.1.is_empty() && !told.iter().any(Row::is_compared), PageUnported)?;
        (body, reading) = read(Some(older.link))?;
        require(reading.is_valid && reading.is_strict, PageUnported)?;
    }
    let page = Page::new(&path, place, &reading, inputs)?;
    require(place.routed && page.title == call.title, PageUnported)?;
    if let Some(older) = older {
        // Python's advice on such a name counts it as new for one question and as known for another, and the door has
        // one list for both.
        let known: Vec<String> = links::named(older.page, rules)?.into_iter().map(casefold).collect();
        for target in links::named(&page, rules)?.into_iter().filter(|target| known.contains(&casefold(target))) {
            require(names.names().resolve(target, &inputs.layout)?.is_page, PageUnported)?;
        }
    }
    let units = units(&page)?;
    require(side.id == id && !units.is_empty(), PageUnported)?;

    let (route, basis) = rules.routing.advice(store, &page, &side, &units, inputs, rules)?;
    let linked = if related.1.is_empty() { connecting(store, &page, rules, names.names())? } else { 0 };
    let is_connected = older.is_some() || !related.1.is_empty() || linked > 0;
    require(is_connected || call.reason.is_some(), PageUnported)?;
    // Python asks for no relation of a page whose tags say that it is broad, and drops the reason with a word about it.
    require(is_reviewed(&page, rules)?, PageUnported)?;
    // Python looks for the names in the text among the pages from before the save, and so asks about the note's own title.
    require(!names_itself(&page, rules, names.names())?, NameUnresolved)?;
    let bound = call.bound.map(|bound| bound.into_iter().collect::<BTreeMap<_, _>>());
    let token = json!({
        "version": TOKEN_VERSION, "writer": "note", "operation": operation, "destination": path,
        "render_date": given.day, "render_stamp": second, "registrations": [], "vocabulary_binding": bound,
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
        named_in: NamedIn::of(&text.text, inputs, rules)?,
        connecting: related,
        linked,
        told,
        gained,
        named_before: named_before(older.map(|older| older.page), &page, rules, names.names())?,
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
    require(vault.rules.is_citable(&path), PageUnported)?;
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
