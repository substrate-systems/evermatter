//! `connect_memory`'s operations `context` and `graph-context` (`memory_context.assemble_context`) for a page, or for the
//! units that a call names by an address, a category or a kind: the page itself, what a pack quotes of it, its graph, its
//! provenance, its lifecycle and its history. Both give one reply.
//!
//! A query alone, which a search answers first, is not ported, nor is a reply with the text of two pages, whose pack
//! compares their vectors.

mod documents;
mod merge;
pub mod pack;

use std::collections::BTreeMap;

use serde_json::Value;

use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::Reader;
use crate::search;

use super::graph::{self, From, Texts, View, Wanted};
use super::{overlays_held, record, Admitted, Given, Lookup, Noting};

pub struct Asked {
    /// Given wherever no unit is asked for.
    path: Option<String>,
    /// Shown beside the path, which wins. Beside a category or a kind it is a text that a unit has.
    query: Option<String>,
    unit: Option<String>,
    categories: Vec<String>,
    unit_kinds: Vec<String>,
    /// How many pages the reply may show whole.
    limit: usize,
    relations: Vec<String>,
    kinds: Vec<String>,
    family: Option<String>,
    profile: Option<String>,
    depth: i64,
    nodes: i64,
    edges: i64,
    characters: usize,
}

/// What a call may give, beyond which `assemble_context` takes the nearest value.
const DEPTH: (i64, i64) = (0, 5);
const NODES: (i64, i64) = (1, 200);
const EDGES: (i64, i64) = (0, 400);
const CHARACTERS: (i64, i64) = (500, 6000);
const PAGES: (i64, i64) = (1, 10);
/// The profile of a call that names none.
const PROFILE: &str = "all";

pub fn asked(given: &Given) -> Result<Asked, Reason> {
    given.only(&[
        "path", "query", "unit_ref", "categories", "kinds", "depth", "relation_types", "node_types", "max_nodes", "max_edges",
        "traversal_profile", "limit", "max_body_chars", "entity_family",
    ])?;
    let number = |name: &str, (least, most): (i64, i64)| {
        given.value(name)?.as_i64().map(|number| number.clamp(least, most)).ok_or(Reason::ArgsUnported)
    };
    let texts = |name: &str| match given.value(name)? {
        Value::Null => Ok(Vec::new()),
        Value::Array(items) => items
            .iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect::<Option<Vec<_>>>()
            .ok_or(Reason::ArgsUnported),
        _ => Err(Reason::ArgsUnported),
    };
    let path = given.text("path")?;
    let unit = given.text("unit_ref")?;
    let (categories, unit_kinds) = (texts("categories")?, texts("kinds")?);
    if path.as_deref().unwrap_or_default().is_empty() && unit.is_none() && categories.is_empty() && unit_kinds.is_empty() {
        return Err(Reason::NotPorted);
    }
    Ok(Asked {
        path,
        query: given.text("query")?,
        unit,
        categories,
        unit_kinds,
        limit: number("limit", PAGES)? as usize,
        relations: texts("relation_types")?,
        kinds: texts("node_types")?,
        family: given.text("entity_family")?.filter(|family| !family.is_empty()),
        profile: given.text("traversal_profile")?.filter(|profile| !profile.is_empty()),
        depth: number("depth", DEPTH)?,
        nodes: number("max_nodes", NODES)?,
        edges: number("max_edges", EDGES)?,
        characters: number("max_body_chars", CHARACTERS)? as usize,
    })
}

pub fn serve(reader: &Noting, admitted: &Admitted, state: &graph::State, asked: &Asked) -> Result<(J, Vec<Record>), Reason> {
    search::whole(reader, &admitted.search)?;
    overlays_held(reader, &state.overlays)?;
    profiles_held(reader, state)?;
    let pages = admitted.search.pages(reader);
    let named = asked.path.as_ref().filter(|path| !path.is_empty());
    let path = named.map(|path| speaking(reader, admitted, path)).transpose()?;
    let wanted = Wanted::of(&state.labels, &asked.categories, &asked.unit_kinds)?;
    let from = match (&asked.unit, &wanted, &path) {
        (Some(address), wanted, page) => From::Unit { address, page: page.as_deref(), wanted: wanted.as_ref() },
        (None, Some(wanted), page) => {
            let text = asked.query.as_deref().filter(|text| !text.is_empty());
            // SQLite would end the text at this character.
            if text.is_some_and(|text| text.contains('\0')) {
                return Err(Reason::ArgsUnported);
            }
            From::Units { page: page.as_deref(), text, wanted }
        }
        (None, None, Some(page)) => From::Page(page),
        (None, None, None) => return Err(Reason::NotPorted),
    };

    let texts = Texts::default();
    let view = View::new(reader, &pages, &admitted.search, state, &texts);
    let families: Vec<String> = asked.family.iter().cloned().collect();
    let found = graph::walk(&view, &from, &graph::Asked {
        depth: asked.depth,
        nodes: asked.nodes,
        edges: asked.edges,
        profile: asked.profile.clone().unwrap_or_else(|| PROFILE.to_owned()),
        relations: asked.relations.clone(),
        kinds: asked.kinds.iter().cloned().collect(),
        families: state.entities.families(&families)?,
    })?;
    // The page itself, or the page of the units.
    let page = match from {
        From::Page(page) => Some(page.to_owned()),
        _ => {
            let mut of_units = found.seed_pages.clone();
            of_units.truncate(asked.limit);
            if of_units.len() > 1 {
                return Err(Reason::NotPorted);
            }
            of_units.pop()
        }
    };
    let document = page.as_ref().map(|page| documents::Document::read(&view, page)).transpose()?;
    let pack = pack::assemble(reader, &view, &admitted.state.links, document.as_ref(), asked.nodes as usize)?;
    // The page of the call, where no unit of it is found.
    let alone = path.as_ref().filter(|_| page.is_none()).map(|path| documents::Document::read(&view, path)).transpose()?;

    let mut truncation = pack.truncation;
    let shown = document.as_ref().map(|document| document.shown(asked.characters));
    let (shown, cut) = shown.unzip();
    truncation.extend(cut.flatten());
    truncation.extend(found.truncation.iter().cloned());
    let (graph, named) = if matches!(from, From::Page(_)) { merge::merged(found) } else { merge::plain(found) };
    let mut told: BTreeMap<String, Vec<J>> = named;
    for (neighbour, shown) in pack.neighbours {
        told.entry(neighbour).or_default().extend(shown);
    }
    let mut seed = vec![
        // An empty path names no page, and Python repeats it.
        ("path", path.as_ref().or(asked.path.as_ref()).map_or(J::Null, J::str)),
        ("query", asked.query.as_ref().map_or(J::Null, J::str)),
    ];
    if path.is_some() {
        let reference = document.as_ref().or(alone.as_ref()).and_then(|document| document.reference.as_ref());
        seed.push(("ref", reference.map_or(J::Null, J::str)));
    }
    seed.extend(asked.unit.as_ref().map(|unit| ("unit_ref", J::str(unit))));
    for (name, given) in [("categories", &asked.categories), ("kinds", &asked.unit_kinds)] {
        if !given.is_empty() {
            seed.push((name, J::Arr(given.iter().map(J::str).collect())));
        }
    }
    let by_page = |held: Option<J>| J::Obj(page.iter().cloned().zip(held).collect());
    let some = |held: Vec<J>| (!held.is_empty()).then_some(J::Arr(held));
    let list = |held: Option<J>| J::Arr(held.into_iter().collect());
    let of_document = |read: &dyn Fn(&documents::Document) -> Result<J, Reason>| document.as_ref().map(read).transpose();
    let history = document.as_ref().map(|document| document.history(&view)).transpose()?.unwrap_or_default();
    let reply = J::obj([
        ("available", J::Bool(document.is_some())),
        ("seed", J::obj(seed)),
        ("documents", list(shown)),
        ("claims", by_page(pack.claims)),
        ("semantic_blocks", by_page(some(pack.blocks))),
        ("graph", graph),
        ("provenance", list(of_document(&documents::Document::provenance)?)),
        ("supersession", list(of_document(&documents::Document::supersession)?)),
        ("history", by_page(some(history))),
        ("neighborhood", J::Arr(pack.neighbourhood)),
        ("contradictions", J::obj([("superseded", J::Arr(Vec::new())), ("tension", J::Arr(Vec::new()))])),
        ("truncation", J::Arr(merge::once(truncation.into_iter().map(J::Str)))),
    ]);
    // The door decides on each page that the reply names or counts. An edge can lead to a page that the vault lacks.
    let mut whole = false;
    for page in path.iter().chain(&page) {
        told.entry(page.clone()).or_default().push(reply.clone());
        whole = true;
    }
    // A unit that is not found names no page. The page that lacks it stands for the reply then.
    if !whole {
        told.values_mut().next().ok_or(Reason::NameUnresolved)?.push(reply.clone());
    }
    let mut records = Vec::new();
    for (page, shown) in told {
        if !shown.is_empty() || reader.stored(&page)? {
            let counted = shown.is_empty();
            let mut record = record(reader, &page, &J::Arr(shown))?;
            if counted {
                // The reply has no part that is of this page.
                record.fragment.clear();
            }
            records.push(record);
        }
    }
    Ok((reply, records))
}

/// The page that a call names, which speaks for itself.
fn speaking(reader: &Reader, admitted: &Admitted, name: &str) -> Result<String, Reason> {
    let pages = admitted.search.pages(reader);
    let mut path = Lookup { reader, deadline: admitted.deadline }.page(name)?;
    // A path may come without its ending, which a page read adds. A name with a dot in it has one for Python
    // (`get_page.missing_path_for`), which then finds no file.
    if !path.ends_with(".md") {
        if path.rsplit('/').next().is_some_and(|name| name.contains('.')) {
            return Err(Reason::NameUnresolved);
        }
        path.push_str(".md");
    }
    // A name that no page has comes back as it is, and Python refuses it with its own words.
    if !reader.stored(&path)? {
        return Err(Reason::NameUnresolved);
    }
    // Python goes on to the page that speaks for a replaced one.
    if !pages.speaks(&path)? {
        return Err(Reason::Replaced);
    }
    if !pages.recalled(&path)? || pages.in_layer(&path)? {
        return Err(Reason::PageUnported);
    }
    Ok(path)
}

/// The store holds the file of the traversal profiles that the worker read, or there is none.
fn profiles_held(reader: &Reader, state: &graph::State) -> Result<(), Reason> {
    let file = &state.traversal;
    let held = super::bytes(reader, &file.path).map_err(|_| Reason::RegistrySkew)?;
    if held.map(|held| crate::sha256::hex_digest(&held)) == file.sha256 { Ok(()) } else { Err(Reason::RegistrySkew) }
}
