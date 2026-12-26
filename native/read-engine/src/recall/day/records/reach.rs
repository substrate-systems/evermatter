//! The collections that a turn reaches, each by the strongest route that reaches it (`records_digest._reached`).

use std::collections::HashSet;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;

use super::super::super::parts::Draft;

/// The routes by which a turn reaches a collection, strongest first.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Route {
    ExactAlias,
    ClaimsMatch,
    Resolved,
    MethodFit,
    Partial,
    Ambiguous,
    Carried,
    Named,
    Related,
    Skills,
    Linked,
    Retrieved,
}

const ROUTES: [(Route, &str); 12] = [
    (Route::ExactAlias, "exact_alias"),
    (Route::ClaimsMatch, "claims_match"),
    (Route::Resolved, "resolved"),
    (Route::MethodFit, "method_fit"),
    (Route::Partial, "partial"),
    (Route::Ambiguous, "ambiguous"),
    (Route::Carried, "carried"),
    (Route::Named, "named"),
    (Route::Related, "related"),
    (Route::Skills, "skills"),
    (Route::Linked, "linked"),
    (Route::Retrieved, "retrieved"),
];

impl Route {
    pub fn name(self) -> &'static str {
        ROUTES[self as usize].1
    }

    fn named(name: &str) -> Option<Route> {
        ROUTES.iter().find(|(_, known)| *known == name).map(|(route, _)| *route)
    }
}

/// One collection that a turn reaches. A text that Python holds empty is none here.
#[derive(Clone, Debug, PartialEq)]
pub struct Reach {
    pub route: Route,
    pub title: String,
    pub reference: Option<String>,
    pub path: Option<String>,
    /// The lead whose links reach it.
    pub via: Option<String>,
    /// Whether that lead is an Entity page that the turn resolved, which makes the link strong.
    pub entity: bool,
}

impl Reach {
    fn new(route: Route, title: &str, reference: Option<&str>, path: Option<&str>) -> Reach {
        let held = |text: Option<&str>| text.filter(|text| !text.is_empty()).map(str::to_owned);
        Reach { route, title: title.to_owned(), reference: held(reference), path: held(path), via: None, entity: false }
    }

    pub fn strong(&self) -> bool {
        self.route <= Route::MethodFit || (self.route == Route::Linked && self.entity)
    }

    fn rank(&self) -> (bool, Route) {
        (!self.strong(), self.route)
    }

    /// The text that names the collection in a call.
    pub fn selector(&self) -> &str {
        self.path.as_deref().or(self.reference.as_deref()).unwrap_or(&self.title)
    }

    /// `_same`: one path, or one identity. Two references that name no memory count as one.
    fn same(&self, other: &Reach) -> Result<bool, Reason> {
        if self.path.is_some() && self.path == other.path {
            return Ok(true);
        }
        let (Some(left), Some(right)) = (&self.reference, &other.reference) else {
            return Ok(false);
        };
        Ok(identity(left)? == identity(right)?)
    }
}

pub fn text<'a>(item: &'a J, key: &str) -> Option<&'a str> {
    match item.get(key) {
        Some(J::Str(text)) => Some(text),
        _ => None,
    }
}

fn list<'a>(value: Option<&'a J>) -> &'a [J] {
    match value {
        Some(J::Arr(items)) => items,
        _ => &[],
    }
}

/// The items of the turn slice, which are the packet's leads.
pub fn leads(draft: &Draft) -> &[J] {
    list(draft.get("turn_slice").and_then(|slice| slice.get("items")))
}

/// `memory_refs.parse_memory_ref`. Python's parser of an identity takes some spellings that no writer makes, and a
/// reference with one is refused.
pub fn identity(reference: &str) -> Result<Option<String>, Reason> {
    let text = reference.trim_matches(fold::is_space);
    let after = |prefix: &str| {
        let head = text.get(..prefix.len())?;
        head.eq_ignore_ascii_case(prefix).then(|| &text[prefix.len()..])
    };
    let Some(rest) = after("evermatter://memory/").or_else(|| after("exomem://memory/")) else {
        return Ok(None);
    };
    if crate::read::canonical_uuid(rest) {
        return Ok(Some(rest.to_owned()));
    }
    let lower = rest.to_ascii_lowercase();
    match crate::read::canonical_uuid(&lower) {
        true => Ok(Some(lower)),
        false => Err(Reason::NotPorted),
    }
}

/// The packet's collections of these items.
fn collections<'a>(items: &'a [J]) -> impl Iterator<Item = &'a J> {
    items.iter().filter(|item| text(item, "kind") == Some("collection"))
}

/// Every collection that the packet and the links of its leads reach, the strong ones first.
pub fn reached(draft: &Draft, linked: &[(String, String)]) -> Result<Vec<Reach>, Reason> {
    if draft.get("abstained").is_some_and(|abstained| *abstained == J::Bool(true)) {
        return Ok(Vec::new());
    }
    let mut found = Vec::new();
    let slice = leads(draft);
    for item in collections(slice).filter(|item| text(item, "collection_profile") == Some("records")) {
        add(&mut found, from_lead(item))?;
    }
    let methods = draft.get("task_context").and_then(|task| task.get("methods")).and_then(|methods| methods.get("items"));
    for item in collections(list(methods)) {
        let fits = text(item, "selection").and_then(Route::named) == Some(Route::MethodFit);
        let route = if fits { Route::MethodFit } else { Route::Retrieved };
        let title = ["title", "name"].iter().find_map(|key| text(item, key).filter(|title| !title.is_empty()));
        add(&mut found, Reach::new(route, title.unwrap_or_default(), None, text(item, "source_ref")))?;
    }
    for item in collections(list(draft.get("skills").and_then(|skills| skills.get("turn_items")))) {
        let named = text(item, "ref").unwrap_or_default();
        let (reference, path) = if identity(named)?.is_some() { (Some(named), None) } else { (None, Some(named)) };
        add(&mut found, Reach::new(Route::Skills, text(item, "name").unwrap_or_default(), reference, path))?;
    }
    let entity = |item: &&J| {
        text(item, "match").and_then(Route::named) == Some(Route::Resolved) && text(item, "anchor_kind") == Some("entity")
    };
    let entities: HashSet<&str> = slice.iter().filter(entity).filter_map(|item| text(item, "ref")).collect();
    for (path, via) in linked {
        let mut reach = Reach::new(Route::Linked, folder(path), None, Some(path));
        reach.via = Some(via.clone()).filter(|via| !via.is_empty());
        reach.entity = entities.contains(via.as_str());
        add(&mut found, reach)?;
    }
    let (mut strong, weak): (Vec<_>, Vec<_>) = found.into_iter().partition(Reach::strong);
    strong.sort_by_key(Reach::rank);
    strong.extend(weak);
    Ok(strong)
}

/// `_from_lead` for an item of the turn slice.
fn from_lead(item: &J) -> Reach {
    let evidence = list(item.get("evidence"));
    let has = |route: Route| evidence.iter().any(|kind| matches!(kind, J::Str(kind) if kind == route.name()));
    let route = match text(item, "match").and_then(Route::named) {
        Some(weak @ (Route::Ambiguous | Route::Carried | Route::Named | Route::Related)) => weak,
        Some(Route::Resolved | Route::Partial) if has(Route::ExactAlias) => Route::ExactAlias,
        Some(Route::Resolved | Route::Partial) if has(Route::ClaimsMatch) => Route::ClaimsMatch,
        Some(Route::Resolved) => Route::Resolved,
        _ => Route::Partial,
    };
    Reach::new(route, text(item, "title").unwrap_or_default(), text(item, "ref"), text(item, "path"))
}

/// `_add`: a collection that is reached twice keeps its stronger route, and takes from the other what it lacks.
fn add(found: &mut Vec<Reach>, new: Reach) -> Result<(), Reason> {
    for old in found.iter_mut() {
        if !old.same(&new)? {
            continue;
        }
        let stronger = new.rank() < old.rank();
        let other = if stronger { std::mem::replace(old, new) } else { new };
        old.reference = old.reference.take().or(other.reference);
        old.path = old.path.take().or(other.path);
        old.via = old.via.take().or(other.via);
        if old.title.is_empty() {
            old.title = other.title;
        }
        return Ok(());
    }
    found.push(new);
    Ok(())
}

/// `_folder_title`: the name of the folder that holds a manifest, or the manifest's own name at the top.
pub fn folder(path: &str) -> &str {
    let (above, name) = path.rsplit_once('/').unwrap_or(("", path));
    let folder = above.rsplit('/').next().unwrap_or_default();
    match folder {
        "" => name.rsplit_once('.').map_or(name, |(stem, _)| if stem.is_empty() { name } else { stem }),
        _ => folder,
    }
}
