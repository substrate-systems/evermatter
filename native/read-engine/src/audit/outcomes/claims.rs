//! The collections that declare which pages are theirs (`due_state.released_targets`, `structured_collections`), as the
//! routing of a save compares them with a page (`note::routing`).

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::{json, Value};

use crate::derive::unicode::Version;
use crate::json::J;
use crate::note::routing::Routing;
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::records::{Collection, Kind};
use crate::yaml::Y;

use super::recurring::{folded, Sets};
use super::{digest, Listed, Shelf, State, RECORDS};

/// The member of `claims` that says which pages belong to the collection. Each other one lists words.
pub const MATCH: &str = "match";
/// The facet of a page that holds its tags, and the field of a row that does.
pub const TAGS: &str = "tags";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The names of the lists of words, and how long a list and one of predicates may be.
    pub lists: Vec<String>,
    pub most_words: usize,
    most_values: usize,
    /// The lifecycle of a collection that takes pages.
    pub active: String,
    /// The most different values of a text field whose repeated ones count as words of the collection.
    most_derived: usize,
    /// How a page and a declaration compare, without a collection (`save_state_notes.route`).
    route: Value,
}

/// A collection that says which pages are its own.
pub struct Target<'a> {
    pub listed: &'a Listed,
    pub title: String,
    pub collection: Collection,
    /// `RoutingTarget.match`.
    pub declares: Sets,
    /// `audit._claims_signal`.
    pub signal: String,
    pub words: Vec<String>,
}

type Lists<'y> = BTreeMap<&'y str, Vec<&'y str>>;

/// The strings of one list of a declaration, which Python would not have taken in another shape.
pub fn strings(value: &Y, most: usize) -> Result<Vec<&str>, Reason> {
    let Y::Seq(items) = value else { return Err(Reason::CollectionShape) };
    if items.len() > most {
        return Err(Reason::CollectionShape);
    }
    if !items.iter().all(|item| matches!(item, Y::Str(_))) {
        return Err(Reason::CollectionShape);
    }
    Ok(items.iter().filter_map(|item| if let Y::Str(text) = item { Some(text.as_str()) } else { None }).collect())
}

/// `audit._claims_signal`: what the collection declares, in no order of the author's.
fn signal(words: &Lists, values: &Lists) -> String {
    let sorted = |lists: &Lists| {
        J::obj(lists.iter().map(|(name, items)| {
            let mut items = items.clone();
            items.sort_unstable();
            (*name, J::Arr(items.into_iter().map(J::str).collect()))
        }))
    };
    let mut text = String::new();
    J::Arr(vec![sorted(words), sorted(values)]).write_compact(&mut text, false);
    digest(&text)
}

/// The collections that a page can belong to, by the path of their manifest.
pub fn targets<'a>(shelf: &'a Shelf, state: &State, rules: &Rules) -> Result<Vec<Target<'a>>, Reason> {
    let mut found = Vec::new();
    for listed in shelf.of(RECORDS) {
        shelf.corpus.live()?;
        let Some(claims) = shelf.declared(listed, "claims")?.filter(|claims| *claims != Y::Null) else { continue };
        let Y::Map(members) = &claims else { return Err(Reason::CollectionShape) };
        let Some(declared) = claims.get(MATCH) else { continue };
        let (mut words, mut values, mut declares) = (Lists::new(), Lists::new(), Sets::new());
        for (name, list) in members.iter().filter(|(name, _)| name != MATCH) {
            if !rules.lists.contains(name) {
                return Err(Reason::CollectionShape);
            }
            words.insert(name, strings(list, rules.most_words)?);
        }
        let Y::Map(declared) = declared else { return Err(Reason::CollectionShape) };
        for (key, list) in declared {
            let items = strings(list, rules.most_values)?;
            let known = state.facets.iter().any(|facet| facet.key == *key);
            if !known || items.is_empty() || items.iter().any(|item| py_strip(item).is_empty()) {
                return Err(Reason::CollectionShape);
            }
            values.insert(key, items);
            let held = folded(&state.words, list)?;
            if !held.is_empty() {
                declares.insert(key.clone(), held);
            }
        }
        if values.is_empty() {
            return Err(Reason::CollectionShape);
        }
        // One that ended takes no page, whatever else its manifest and its rows say.
        shelf.rests_on(&listed.path);
        match shelf.declared(listed, "lifecycle")? {
            Some(Y::Str(lifecycle)) if lifecycle == rules.active => {}
            Some(Y::Str(_)) => continue,
            _ => return Err(Reason::CollectionShape),
        }
        let collection = shelf.collection(listed, RECORDS)?;
        shelf.bounded(&collection)?;
        if declares.is_empty() {
            continue;
        }
        let signal = signal(&words, &values);
        let words = state.words.terms(words.into_values().flatten()).map_err(|_| Reason::NameUnresolved)?;
        let words = words.into_iter().collect();
        found.push(Target { listed, title: shelf.title(listed)?, collection, declares, signal, words });
    }
    Ok(found)
}

/// `collection_claims.RoutingCorpus` of these collections.
pub fn routing(rules: &Rules, targets: &[Target], unicode: Version) -> Result<Routing, Reason> {
    let mut route = rules.route.clone();
    let sent = route.as_object_mut().ok_or(Reason::BadFrame)?;
    // `record_governance.declared_claims`.
    let hollow: Vec<String> = sent.get("hollow").cloned().and_then(|hollow| serde_json::from_value(hollow).ok()).ok_or(Reason::BadFrame)?;
    let counted = |collection: &Collection| {
        let counted = collection.fields.iter().filter(|(name, spec)| match spec.kind {
            Kind::Enum | Kind::String => true,
            Kind::Array => name == TAGS && spec.items.as_ref().is_some_and(|items| items.kind == Kind::String),
            _ => false,
        });
        let field = |(name, spec): &(String, crate::records::Spec)| {
            let most = (spec.kind == Kind::String).then_some(rules.most_derived);
            (name.clone(), json!({"most": most, "is_list": spec.kind == Kind::Array}))
        };
        Value::Object(counted.map(field).collect())
    };
    let target = |target: &Target| {
        let words: Vec<&String> = target.words.iter().filter(|word| !hollow.contains(word)).collect();
        json!({
            "id": target.listed.id, "path": target.listed.path, "title": target.title, "declares": target.declares,
            "claims": words, "natural_key": target.collection.natural_key, "has_whole_rows": true,
            "fields": counted(&target.collection), "method": null, "filed": {},
        })
    };
    let manifests: BTreeMap<&String, &String> =
        targets.iter().map(|target| (&target.listed.id, &target.collection.manifest_hash)).collect();
    sent.insert("targets".to_owned(), targets.iter().map(target).collect());
    sent.insert("manifests".to_owned(), json!(manifests));
    let mut routing: Routing = serde_json::from_value(route).map_err(|_| Reason::BadFrame)?;
    routing.words.unicode = Some(unicode);
    Ok(routing)
}
