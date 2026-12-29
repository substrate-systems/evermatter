//! What a save of a new Entity stores and answers (`link.link`, `semantic_writes.preflight_creation`), as the operation
//! `connections.create_entity` of the public tool asks for it.
//!
//! The harm to prevent is two pages for one thing. So a name that another page has goes back to Python, unless the
//! caller decided on exactly the pages that have it. The transaction asks for the plan again once another writer
//! changed the store, so every question here is asked again under its lock.

mod call;
mod entity;
mod names;

use std::collections::{BTreeMap, BTreeSet};

use rusqlite::Connection;
use serde::Deserialize;

use self::call::Call;
use self::names::Checked;
use super::args::is_plain;
use super::draft::{holds_name, named_page};
use super::links::{self, repr, shown_as, written};
use super::names::{referred, settled, Resolver};
use super::naming::{beside, Named, Naming};
use super::page::{self, stored, Side};
use super::relations::Others;
use super::rules::{Listing, Rules};
use super::stated::{gained, rows, Row};
use super::terminal::{none, object, texts, Note, Route};
use super::{back, clock, intents, require, tags, units, Vault};
use crate::derive::inputs::Inputs;
use crate::derive::page::Page;
use crate::derive::resolve::{Found, Names};
use crate::derive::unicode::{casefold, nfkc, strip};
use crate::edge::text::hub::Hub;
use crate::edge::text::SharedEdit;
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, Governance, NameUnresolved, PageUnported, VaultLayout};
use crate::read::{self, Reader};
use crate::save::plan::{Plan, Stage, Write};
use crate::save::terminal::{committed, dashed};
use crate::save::{Decision, Refusal, Request};
use crate::source::keeps_links;

/// How the audit rows name the save, and how the log and the token do.
const COMMAND: &str = "connect_memory";
const LOGGED: &str = "link";
const CREATE: &str = "create";
/// What an index page says of the vault as a whole.
const ACTIVITY: &str = "## Recent activity";
const COUNTS: &str = "## Counts";
/// The fields that a line of the index or of the log repeats.
const DOMAIN: &str = "domain";
const PROJECT: &str = "project";
const DECIDED: &str = "decision_status";
const AFFILIATION: &str = "affiliation";

/// What the save takes from the vault (`evermatter.save_state_hub`).
#[derive(Deserialize)]
struct State {
    /// How `resolve-entity` finds the Entities of a name, and what its reader goes by.
    find: entity::Config,
    read: read::State,
    /// The active types, by their ids.
    types: BTreeMap<String, Kind>,
    /// The fingerprint of the registry of the types, as an answer names it.
    snapshot: String,
    /// How many aliases a new Entity has at most, and how many characters each one.
    aliases: usize,
    alias_chars: usize,
    /// The file of the index in which Python looks up who answers to an alias.
    names_index: String,
    /// What an answer says of an affiliation that is text: without a relation on the page, and with one.
    affiliation: [Told; 2],
}

#[derive(Deserialize)]
struct Kind {
    /// The folder of its pages below the one of the Entities, and the whole path.
    folder: String,
    place: String,
    /// The fields that its page may have, in their order, with the values that each one takes. None where any does.
    fields: Vec<(String, Option<Vec<String>>)>,
    /// The rows of the vault's index that count its pages, and the row in the index of the Entities without its count.
    rows: Vec<String>,
    row: String,
}

#[derive(Deserialize)]
struct Told {
    outcome: String,
    /// What to do next, before, between and after the name of the page.
    next: Vec<String>,
}

pub fn decide(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
    require(inputs.policy.scopes.is_empty(), Governance)?;
    let state: State = request.stated("hub")?;
    let new = rules.new.as_ref().ok_or_else(|| back(VaultLayout))?;
    let listing = rules.listing.as_ref().ok_or_else(|| back(VaultLayout))?;
    let mut call = call::read(&request.args, rules, new, &state)?;
    let (id, kind) = call.kind;
    settled(store, inputs, rules)?;
    tags::check(store, &call.tags, new, &rules.routing.words)?;
    call.aliases = names::aliases(&call.name, &call.aliases, &state)?;
    require(call.aliases.iter().all(|alias| is_plain(alias, rules)), ArgsUnported)?;

    let control = request.control();
    let reader = Reader { conn: store, control: &control, state: &state.read };
    let mut known = Resolver::over(store, inputs, rules)?;
    let decided = match names::check(store, &reader, &state, &call, known.names())? {
        Checked::Asked(answer) => return Ok(Decision::Answer(answer)),
        Checked::Free => None,
        Checked::Distinct(from) => Some(from),
    };
    let named = place(&vault, store, &new.names, &known, &call)?;
    let path = format!("{}/{}.md", kind.place, named.stem);
    require(stored(store, &path)?.is_none(), NameUnresolved)?;
    known.add(&path, &call.name);

    let names = known.names();
    let mut warnings: Vec<String> = named.warning.iter().cloned().collect();
    let mut linked = Linked { store, vault: &vault, names, warnings: Vec::new() };
    let mut mentions = Vec::new();
    for target in &call.connections {
        let Some(link) = linked.to(target)? else { continue };
        // Python leaves out a plain link between two Entities, and tells the caller what to write in its place.
        require(!link.path.as_deref().is_some_and(|path| is_entity(&vault, store, path).unwrap_or(true)), ArgsUnported)?;
        if !mentions.contains(&link.shown) {
            mentions.push(link.shown);
        }
    }
    let mut relations: Vec<(String, String)> = Vec::new();
    for relation in &call.relations {
        let link = linked.to(&relation.target)?.ok_or_else(|| back(ArgsUnported))?;
        let pair = (strip(&relation.kind).to_owned(), link.shown);
        require(is_key(&pair.0), ArgsUnported)?;
        if !relations.contains(&pair) {
            relations.push(pair);
        }
    }
    warnings.append(&mut linked.warnings);
    let mut text = |text: &str| {
        let mut text = written(text, names, &inputs.layout, &rules.editor)?;
        require(is_plain(&text.text, rules), ArgsUnported)?;
        warnings.append(&mut text.warnings);
        Ok::<_, Refusal>(text.text)
    };
    let summary = text(&call.summary)?;
    let why = call.why.as_deref().filter(|why| !why.is_empty()).map(&mut text).transpose()?;

    let [_, second] = clock(given)?;
    let own = dashed(given.ids().take()?)?;
    let words = Hub {
        id: (&new.id_field, &own),
        kind: id,
        name: &call.name,
        made: &second,
        aliases: &call.aliases,
        fields: &call.fields,
        tags: &call.tags,
        summary: &summary,
        why: why.as_deref(),
        mentions: &mentions,
        relations: &relations,
    };
    let body = words.page().ok_or_else(|| back(ArgsUnported))?;
    let place = inputs.place(store, &path)?;
    let shown = std::str::from_utf8(body.bytes()).map_err(|_| back(PageUnported))?.to_owned();
    let reading = page::read_text(shown, place, inputs)?;
    require(reading.is_valid && reading.is_strict, PageUnported)?;
    let page = Page::new(&path, place, &reading, inputs)?;
    require(page.title == call.name, PageUnported)?;
    let side = Side::of(&page, rules)?;
    let units = units(&page)?;
    // Python judges a claim on the page of an Entity by rules that this engine does not have.
    require(side.id == own && side.kind.is_entity() && units.is_empty(), PageUnported)?;
    let (told, is_sound) = rows(&page, rules)?;
    // Nothing but the caller's relations may relate the page, and no text before them may hide one.
    require(is_sound && told.len() == relations.len() && told.iter().all(Row::is_listed), ArgsUnported)?;
    let mut others = Others::new(store, inputs, rules);
    let gained = gained(None, (&told, &side), names, &mut others)?;
    // A relation that Python passes over leads to a page that is not there.
    require(gained.len() == relations.len(), NameUnresolved)?;

    let (route, basis) = rules.routing.advice(store, &page, &units, inputs, rules)?;
    require(route.is_none(), PageUnported)?;
    let after = page.source_hash.clone();
    let mut writes = activity(store, &vault, listing, &call, &path, &given.day, &second)?;
    let plain = named.plain.as_ref().map(|stem| named_page(&format!("{}/{stem}.md", kind.place))).transpose()?;
    writes.push(Write::Create { page: named_page(&path)?, plain, body });
    let paths: Vec<String> = writes.iter().map(|write| write.page().as_str().to_owned()).collect();

    let note = Note { rules, inputs, side: &side, units: &units };
    let mut contract = note.contract(CREATE, none(), none())?;
    contract.extend([("relation_disposition", J::Null), ("actions", none())]);
    contract.extend(note.feedback()?);
    let creation = object(vec![
        ("applicability", J::str("structural")),
        ("mutated", J::Bool(true)),
        ("written_paths", texts(&paths)),
        ("contract_result", object(contract)),
        ("creation", J::Null),
        ("_relation_advisory_context", note.registry()),
        ("after_hash", J::str(&after)),
    ]);
    let mut leaf = vec![
        ("path", J::str(&path)),
        ("ref", J::Str(side.reference(None))),
        ("warnings", texts(&warnings)),
    ];
    leaf.extend(call.slug.as_ref().map(|slug| ("slug", J::str(slug))));
    leaf.push(("creation", creation));
    if let (Some(from), Some(decision)) = (&decided, &call.decision) {
        leaf.push(("identity_decision", object(vec![
            ("outcome", J::str(&decision.outcome)),
            ("candidate_fingerprint", J::str(&decision.candidate_fingerprint)),
            ("distinct_from", texts(from)),
        ])));
    }
    leaf.push(("vocabulary_resolution", resolution(&call, &state)));
    if call.field(AFFILIATION).is_some_and(|text| !strip(text).is_empty()) {
        let told = &state.affiliation[usize::from(!relations.is_empty())];
        leaf.push(("affiliation_as_text", J::Bool(true)));
        leaf.push(("outcome", J::str(&told.outcome)));
        leaf.push(("next_action", J::Str(told.next.join(&call.name))));
    }
    let leaf = object(leaf);
    let answer = |route: Route| committed(given, ("path", J::str(&path)), warnings.len(), leaf.clone(), &[route.mark()]);
    let (known_route, moved) = (answer(Route::Known(None)), answer(Route::Moved));

    let mut left = intents(&[], &side, links::named_before(None, &page, rules, names)?);
    left.push(J::obj([("promoted", promoted(&side, &after, &gained, &mut others)?)]));
    let entities = rules.entities.clone();
    Ok(Decision::Commit(Box::new(Plan {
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
        governed: Some(path.clone()),
        intents: left,
        finish: Box::new(move |committed| if committed.records == J::Bool(false) { moved } else { known_route }),
    })))
}

/// The file name of the page. In the folder of its type a name that is taken, also in another case or another Unicode
/// form, or that a page left there, gives the call back. A name that is taken elsewhere gets a number.
fn place(
    vault: &Vault,
    store: &Connection,
    naming: &Naming,
    names: &Resolver,
    call: &Call,
) -> Result<Named, Refusal> {
    let folder = &call.kind.1.place;
    let planned = match &call.slug {
        Some(slug) => slug.clone(),
        None => naming.fitted(&naming.corrected(&call.name), 1).ok_or_else(|| back(ArgsUnported))?.0,
    };
    let is_taken = beside(store, folder)?.contains(&casefold(&nfkc(&format!("{planned}.md"))));
    require(!is_taken, NameUnresolved)?;
    if call.slug.is_some() {
        require(naming.is_plain(&planned), ArgsUnported)?;
        return Ok(Named { stem: planned.clone(), plain: None, slug: planned, warning: None });
    }
    naming.free(store, names.names(), folder, "", &call.name, |path| holds_name(vault, store, path))
}

/// A link that the caller asks for, as the page writes it.
struct Link {
    shown: String,
    /// The page that it leads to. None for a name that no page has yet.
    path: Option<String>,
}

struct Linked<'a, 'n> {
    store: &'a Connection,
    vault: &'a Vault,
    names: &'a Names<'n>,
    /// What Python tells the caller of each link that leads nowhere.
    warnings: Vec<String>,
}

impl Linked<'_, '_> {
    /// `link._normalize_connections` of one target. None for a blank one.
    fn to(&mut self, target: &str) -> Result<Option<Link>, Refusal> {
        let (inputs, rules) = (&*self.vault.inputs, &self.vault.rules);
        let target = strip(target);
        if target.is_empty() {
            return Ok(None);
        }
        let name = target.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).unwrap_or(target);
        let is_bare = strip(name) == name && !name.is_empty() && is_plain(name, rules);
        require(is_bare && !name.contains(['[', ']', '|', '#', '\\', '`']), ArgsUnported)?;
        require(!name.contains(char::is_control) && referred(self.store, name)?.is_none(), ArgsUnported)?;
        match self.names.find(name, &inputs.layout)? {
            Found::Pages(_, paths) => {
                let [path] = paths.as_slice() else { return Err(back(NameUnresolved)) };
                let shown = shown_as(path, self.names, &inputs.layout, &rules.editor)?;
                Ok(Some(Link { shown, path: Some(path.clone()) }))
            }
            Found::Nothing(key) => {
                // Python takes the ending off such a name, and the blanks and slashes around it.
                require(key == name, NameUnresolved)?;
                let warning = format!("wikilink {} does not resolve to any file in the vault", repr(name)?);
                if !self.warnings.contains(&warning) {
                    self.warnings.push(warning);
                }
                Ok(Some(Link { shown: name.to_owned(), path: None }))
            }
        }
    }
}

/// Whether the page has the role of an Entity (`link._entity_pages`).
fn is_entity(vault: &Vault, store: &Connection, path: &str) -> Result<bool, Refusal> {
    let held = stored(store, path)?.ok_or_else(|| back(NameUnresolved))?;
    page::with(store, path, held.text, &vault.inputs, |page| Ok(Side::any(page, &vault.rules)?.kind.is_entity()))
}

/// Whether a text has the form of a relation's key.
fn is_key(text: &str) -> bool {
    text.starts_with(|c: char| c.is_ascii_lowercase())
        && text.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

/// `vocabulary_resolution.entity_type_record`.
fn resolution(call: &Call, state: &State) -> J {
    let (id, kind) = call.kind;
    let how = if strip(&call.requested) == id {
        "exact"
    } else if entity::token(&call.requested) == id {
        "normalized"
    } else {
        "alias"
    };
    object(vec![
        ("family", J::str("entity_type")),
        ("requested", J::str(&call.requested)),
        ("canonical", J::str(id)),
        ("destination", J::str(&kind.folder)),
        ("match_kind", J::str(how)),
        ("snapshot", J::str(&state.snapshot)),
    ])
}

/// What Python keeps of an Entity that is new, and of each relation of it to another one (`promotions`), so that a
/// person finds what was made of a conversation. The door writes it.
fn promoted(side: &Side, after: &str, gained: &[J], others: &mut Others) -> Result<J, Refusal> {
    let own = side.reference(None);
    let kept = |kind, subjects| J::obj([("kind", J::str(kind)), ("subjects", J::Arr(subjects))]);
    let entity = J::obj([("path", J::str(&side.path)), ("ref", J::str(&own))]);
    let mut kinds = vec![kept("entity", vec![entity])];
    let mut edges = BTreeSet::new();
    for edge in gained {
        let text = |name: &str| match edge {
            J::Obj(fields) => fields.iter().find(|(key, _)| key == name).and_then(|(_, value)| match value {
                J::Str(text) => Some(text.clone()),
                _ => None,
            }),
            _ => None,
        };
        let named = |name| text(name).ok_or_else(|| back(PageUnported));
        edges.insert((named("relation")?, named("target_path")?));
    }
    let mut subjects = Vec::new();
    for (relation, target) in edges {
        let other = &others.read(&target)?.0;
        if !other.kind.is_entity() {
            continue;
        }
        subjects.push(J::obj([
            ("subject", J::str(&side.path)),
            ("predicate", J::Str(relation)),
            ("target", J::str(&target)),
            ("source_ref", J::str(&own)),
            ("target_ref", J::Str(other.reference(None))),
            ("introduction", J::obj([
                ("source_ref", J::str(&own)),
                ("after_hash", J::str(after)),
                ("creation_ref", J::str(&own)),
            ])),
        ]));
    }
    if !subjects.is_empty() {
        kinds.push(kept("edge", subjects));
    }
    Ok(J::Arr(kinds))
}

/// The lines of the index pages and of the log (`link._activity_summary`, `link._log_entry_body`). Python writes the
/// other index pages as they were.
fn activity(
    store: &Connection,
    vault: &Vault,
    listing: &Listing,
    call: &Call,
    path: &str,
    day: &str,
    second: &str,
) -> Result<Vec<Write>, Refusal> {
    let (inputs, rules, (id, kind)): (&Inputs, &Rules, _) = (&vault.inputs, &vault.rules, call.kind);
    // One more is right only while the pages are as many as Python found.
    listing.check(store)?;
    for page in listing.pages.keys() {
        keeps_links(store, inputs, rules.editor.is_inside, page)?;
    }
    require([&listing.sources, &listing.entities].iter().all(|page| listing.pages.contains_key(*page)), VaultLayout)?;
    require(stored(store, &rules.log)?.is_some(), VaultLayout)?;
    let name = inputs.layout.relative(path.strip_suffix(".md").unwrap_or(path));
    let mut what = vec![id];
    what.extend([DOMAIN, PROJECT].iter().filter_map(|field| call.field(field)));
    what.push("mobile via evermatter");
    let line = format!("- {day} — `{name}` ({}) — \"{}\"", what.join(", "), call.name);
    let mut text = format!("> Mobile link via evermatter. entity_type={id}. \"{}\".", call.name);
    for field in [DOMAIN, PROJECT, DECIDED] {
        if let Some(value) = call.field(field) {
            text.push_str(&format!(" {field}={value}."));
        }
    }
    if !call.tags.is_empty() {
        let tags = call.tags.iter().map(|tag| repr(tag)).collect::<Result<Vec<_>, _>>()?;
        text.push_str(&format!(" tags: [{}].", tags.join(", ")));
    }
    let mut top = vec![SharedEdit::Recent { section: ACTIVITY.to_owned(), line }];
    top.extend(kind.rows.iter().map(|row| SharedEdit::Count { section: COUNTS.to_owned(), row: row.clone() }));
    let count = SharedEdit::Heading { heading: kind.row.clone(), row: None };
    let log = SharedEdit::Log { heading: format!("## [{second}] {LOGGED} | {name}"), text, names_trim: false };
    let mut pages = vec![(&listing.top, top), (&listing.sources, vec![])];
    pages.extend(listing.notes.iter().map(|notes| (notes, vec![])));
    pages.extend([(&listing.entities, vec![count]), (&rules.log, vec![log])]);
    pages.into_iter().map(|(page, edits)| Ok(Write::Shared { page: named_page(page)?, edits })).collect()
}
