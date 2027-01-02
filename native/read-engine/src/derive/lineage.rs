//! What a page brings to the sensitivity of its own and other items, as `sensitivity_lineage` stores it: the names it
//! answers to, the items it claims, and the classes its header states.
//!
//! How a class spreads along the claims is one computation over every item of the store. It is no row of a page.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;

use super::edges::{normalized, FRONTMATTER};
use super::graph::{field_links, lookup_keys, references};
use super::inputs::Inputs;
use super::land::Catalogue;
use super::media;
use super::names::unquoted;
use super::page::{memory_id, Page};
use super::pyjson::{dumps, DEFAULT};
use super::resolve::{name_key, title_key, without_suffix};
use super::rows::Row;
use super::rows_page::stated_priors;
use super::scopes::UNKNOWN_CLASS;
use super::unicode::{casefold, is_space, strip};
use super::value::V;
use super::{Derived, Refusal};

/// The keys that a canonical reference and an exact path are looked up by, which no title or path spells.
const REF_KEY: &str = "\0ref:";
const PATH_KEY: &str = "\0path:";
/// `vault_store.sensitivity_lineage.TEXT_KEY`: the lead of the claims that say what the text of a page without graph
/// rows names.
pub(crate) const TEXT_KEY: &str = "\0text:";
/// What a writer of record pages leaves in a page, in its text and as a field of its header (`record_formats.record_text`).
const RECORD_MARKER: &str = "exomem-record-id:";
const RECORD_FIELDS: [&str; 3] = ["exomem_view", "evermatter_view", "collection_id"];
/// `trash_metadata.TRASH_SUBPATH`. A page there answers to the path that it was deleted from, which its placement alone tells.
const TRASH: &str = "_trash";
pub(crate) const FIELD: &str = "sensitivity";
const SCHEMES: [&str; 2] = ["exomem", "evermatter"];
const LONGEST_ROW_KEY: usize = 512;

/// What the vault's registries make of a claim and of a class.
#[derive(Deserialize)]
pub struct Rules {
    /// The spellings of the relations that carry sensitivity from the item they name, and of the ones that hold both ways.
    inherits: BTreeSet<String>,
    symmetric: BTreeSet<String>,
    /// The header fields bound to such a relation, in order.
    fields: Vec<Bound>,
    /// Every class that the vault holds.
    classes: BTreeSet<String>,
}

#[derive(Deserialize)]
struct Bound {
    name: String,
    /// Whether the claim is the named item's on this page.
    is_reverse: bool,
    is_symmetric: bool,
}

/// An edge of the graph as a claim reads it.
pub struct Stated {
    pub source: String,
    pub target: String,
    pub target_page: String,
    pub relation: String,
    pub raw_target: Option<String>,
}

/// Each lookup key with the side that claims, and the target that gave it as its author wrote it.
type Claims = BTreeMap<(String, bool), String>;

/// The rows of a page. `is_graphed` says whether the graph holds it. Its text alone says what any other page relates to
/// and names (`_text_alone`). `deleted_from` is the path that a page in the bin had, which only its side file tells.
pub fn rows(
    page: &Page,
    derived: &[Row],
    catalogue: &Catalogue,
    is_graphed: bool,
    deleted_from: Option<&str>,
) -> Derived<Vec<Row>> {
    let fields = page.reading.is_strict.then_some(&page.reading.fields);
    // A copy of such a page holds more than its text says, and only Python knows which page is a copy.
    let is_field = |name: &&str| fields.is_some_and(|fields| fields.has(name));
    if page.reading.stored.contains(RECORD_MARKER) || RECORD_FIELDS.iter().any(is_field) {
        return Err(Refusal("the text of a record"));
    }
    let rules = &page.inputs.lineage;
    let mut names = path_names(page.path, page.inputs);
    names.insert(title_key(&page.title_as_written()));
    // The table of the prior paths holds no row of a page that the reference scan does not read, such as one in the bin.
    if let Some(id) = page.identity.id.as_ref().filter(|_| page.place.identified || fields.is_some()) {
        names.insert(format!("{REF_KEY}memory:{id}"));
    }
    let stated = if fields.is_some() { stated_priors(page) } else { Vec::new() };
    let recorded = derived.iter().filter(|row| row.table == "prior_paths").filter_map(|row| row.text("prior_path"));
    for prior in recorded.chain(stated.iter().map(String::as_str)).chain(deleted_from) {
        names.extend(link_names(prior, page.inputs));
    }
    let mut claims = Claims::new();
    if let Some(fields) = fields {
        for bound in &rules.fields {
            for target in fields.get(&bound.name).map(field_links).unwrap_or_default() {
                claim(&mut claims, &target.target, bound.is_reverse, bound.is_symmetric, page.inputs)?;
            }
        }
    }
    if let Some(video) = fields.map(|fields| media::video_page(page.path, fields)).transpose()?.flatten() {
        let mut parent = Claims::new();
        claim(&mut parent, &video, false, false, page.inputs)?;
        claims.extend(parent);
    }
    let mut named = BTreeSet::new();
    if !is_graphed {
        if deleted_from.is_none() && page.inputs.layout.relative(page.path).split('/').next() == Some(TRASH) {
            return Err(Refusal("a page in the trash"));
        }
        // Python gives such a page the unknown class.
        let found = page.reading.semantics.as_ref().ok_or(Refusal("a text that does not parse"))?;
        let (related, keys) = references(found, page.inputs);
        for (relation, target) in related {
            let relation = normalized(&relation);
            if rules.inherits.contains(&relation) {
                claim(&mut claims, &target, false, rules.symmetric.contains(&relation), page.inputs)?;
            }
        }
        // The claim on no name says that this rule gave the page its rows (`_text_claims`).
        named.extend(keys.into_iter().chain([String::new()]).map(|key| format!("{TEXT_KEY}{key}")));
    }
    claims.extend(body_claims(page, derived, catalogue)?);
    claims.extend(named.into_iter().map(|key| ((key, false), String::new())));
    let own = own_classes(fields, rules);
    let label = fields.and_then(|fields| fields.get(FIELD)).filter(|_| own.contains(UNKNOWN_CLASS));
    let label = label.map(|value| Ok(dumps(&value.json()?, DEFAULT))).transpose()?;
    let mut rows = item(page.path, &page.source_hash, label, names, &own);
    rows.extend(claims.into_iter().map(|((key, is_reverse), target)| {
        Row::new(
            "sensitivity_claims",
            [
                ("stater", page.path.into()),
                ("lookup_key", key.into()),
                ("reverse", is_reverse.into()),
                ("target", target.into()),
            ],
        )
    }));
    Ok(rows)
}

/// A page of another kind than Markdown, which has no header to read.
pub fn other(path: &str, source_hash: &str, inputs: &Inputs) -> Vec<Row> {
    item(path, source_hash, None, path_names(path, inputs), &BTreeSet::new())
}

fn item(
    path: &str,
    source_hash: &str,
    label: Option<String>,
    names: BTreeSet<String>,
    own: &BTreeSet<String>,
) -> Vec<Row> {
    let mut rows = vec![Row::new(
        "sensitivity_items",
        [("key", path.into()), ("content", source_hash.into()), ("label", label.into())],
    )];
    rows.extend(names.into_iter().map(|key| {
        Row::new("sensitivity_names", [("item", path.into()), ("lookup_key", key.into()), ("prior", 0i64.into())])
    }));
    rows.extend(own.iter().map(|class| {
        Row::new(
            "sensitivity_support",
            [("item", path.into()), ("class", class.as_str().into()), ("basis", "own".into())],
        )
    }));
    rows
}

/// The names of the page's own path, and the exact path.
fn path_names(path: &str, inputs: &Inputs) -> BTreeSet<String> {
    let mut names = link_names(path, inputs);
    names.insert(format!("{PATH_KEY}{path}"));
    names
}

/// `_path_names`: the keys of every link that can name the file at a path, by the whole path or by an end of it.
///
/// Files that share an end share its key, so a citation in doubt takes the classes of each.
fn link_names(path: &str, inputs: &Inputs) -> BTreeSet<String> {
    let mut names = lookup_keys(path, inputs);
    let bare = path.strip_suffix(".md").unwrap_or(path);
    names.insert(casefold(bare.rsplit('/').next().unwrap_or(bare)));
    // The key is made of the whole path and cut afterwards: a folder that begins with a space keeps the space.
    for spelled in [link_key(path), title_key(without_suffix(path))] {
        names.extend(spelled.match_indices('/').map(|(at, _)| spelled[at + 1..].to_owned()));
        names.insert(spelled);
    }
    names
}

/// `_link_key`: what the page part of a link and a stored path are compared by.
fn link_key(text: &str) -> String {
    name_key(without_suffix(strip(text).trim_matches('/')))
}

/// `stored_relation_claims`, over the edges that the page's own derivation gives and the relationships that the store
/// records for its units.
fn body_claims(page: &Page, derived: &[Row], catalogue: &Catalogue) -> Derived<Claims> {
    let rules = &page.inputs.lineage;
    let own_key = page.inputs.layout.file_key(page.path);
    let (recorded, related) = catalogue.recorded(page.path)?;
    let text = |row: &Row, column| row.text(column).unwrap_or_default().to_owned();
    let stated: Vec<Stated> = derived
        .iter()
        .filter(|row| row.table == "graph_edges" && row.text("origin") != Some(FRONTMATTER))
        .map(|row| Stated {
            source: text(row, "src_key"),
            target: text(row, "dst_key"),
            target_page: text(row, "dst_page_key"),
            relation: text(row, if row.text("relation_type").is_some() { "relation_type" } else { "raw_relation" }),
            raw_target: row.text("raw_target").map(str::to_owned),
        })
        .collect();
    let mut claims = Claims::new();
    // Python reads the edges by an index on the raw target, and the first target that gives a key keeps it.
    let mut every: Vec<&Stated> = stated.iter().chain(&recorded).collect();
    every.sort_by(|a, b| a.raw_target.cmp(&b.raw_target));
    for edge in every {
        let relation = normalized(&edge.relation);
        let raw_target = edge.raw_target.as_deref().filter(|raw| !raw.is_empty());
        if !rules.inherits.contains(&relation) || (raw_target.is_none() && edge.target_page == own_key) {
            continue;
        }
        let is_reverse = edge.target == own_key && edge.source != own_key;
        let is_symmetric = rules.symmetric.contains(&relation);
        claim(&mut claims, raw_target.unwrap_or(&edge.target_page), is_reverse, is_symmetric, page.inputs)?;
    }
    for (relation, target) in &related {
        let relation = normalized(relation);
        if rules.inherits.contains(&relation) {
            claim(&mut claims, target, false, rules.symmetric.contains(&relation), page.inputs)?;
        }
    }
    Ok(claims)
}

/// `_claim`.
fn claim(claims: &mut Claims, target: &str, is_reverse: bool, is_symmetric: bool, inputs: &Inputs) -> Derived<()> {
    for key in claim_keys(target, inputs)? {
        if is_symmetric {
            claims.entry((key.clone(), !is_reverse)).or_insert_with(|| target.to_owned());
        }
        claims.entry((key, is_reverse)).or_insert_with(|| target.to_owned());
    }
    Ok(())
}

/// `claim_keys`.
fn claim_keys(target: &str, inputs: &Inputs) -> Derived<BTreeSet<String>> {
    let text = strip(target);
    let page = text.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).map_or(text, strip);
    let page = strip(page.split('|').next().unwrap_or(page)).split('#').next().unwrap_or_default();
    let mut keys = BTreeSet::new();
    for spelled in [page.trim_end_matches(is_space), text] {
        keys.extend(ref_key(spelled)?);
    }
    if !keys.is_empty() {
        return Ok(keys);
    }
    keys = lookup_keys(text, inputs);
    let page = page.trim_end_matches(is_space);
    let whole = link_key(page);
    // The part of a full path below the managed folder is an end that other pages may answer to.
    let is_full = inputs.layout.is_full_path(&whole);
    // A reader takes a second `.md` off as well.
    keys.extend([link_key(without_suffix(page)), whole].into_iter().filter(|key| !key.is_empty()));
    keys.retain(|key| !is_full || inputs.layout.is_full_path(key));
    Ok(keys)
}

/// `ref_key`: what a canonical reference to a page or a row is looked up by.
fn ref_key(value: &str) -> Derived<Option<String>> {
    let value = strip(value);
    let Some(rest) = SCHEMES.iter().find_map(|scheme| after(value, scheme).and_then(|rest| rest.strip_prefix("://")))
    else {
        return Ok(None);
    };
    if let Some(id) = after(rest, "memory/") {
        return Ok(memory_id(id)?.map(|id| format!("{REF_KEY}memory:{id}")));
    }
    for kind in ["record", "plan"] {
        let Some((collection, key)) = after(rest, kind).and_then(|rest| rest.strip_prefix('/')?.split_once('/')) else {
            continue;
        };
        let key = unquoted(key);
        let is_key = !key.is_empty() && key.len() <= LONGEST_ROW_KEY;
        return Ok(memory_id(collection)?.filter(|_| is_key).map(|id| format!("{REF_KEY}{kind}:{id}/{key}")));
    }
    Ok(None)
}

/// The rest of a text after a word in any letter case.
fn after<'t>(text: &'t str, word: &str) -> Option<&'t str> {
    let head = text.get(..word.len())?;
    head.eq_ignore_ascii_case(word).then(|| &text[word.len()..])
}

/// `own_classes`.
fn own_classes(fields: Option<&V>, rules: &Rules) -> BTreeSet<String> {
    let unknown = || BTreeSet::from([UNKNOWN_CLASS.to_owned()]);
    let Some(fields) = fields else { return unknown() };
    let named = match fields.get(FIELD) {
        None => return BTreeSet::new(),
        Some(V::Seq(items)) => items.iter().map(V::as_str).collect::<Option<Vec<_>>>(),
        Some(_) => None,
    };
    let Some(named) = named else { return unknown() };
    let known = |name: &str| Some(token(name)).filter(|key| rules.classes.contains(key));
    named.into_iter().map(|name| known(name).unwrap_or_else(|| UNKNOWN_CLASS.to_owned())).collect()
}

/// `vocabulary.registry.token`.
pub(crate) fn token(text: &str) -> String {
    let folded = casefold(strip(text));
    let kept = |c: char| c.is_ascii_lowercase() || c.is_ascii_digit();
    folded.split(|c| !kept(c)).filter(|part| !part.is_empty()).collect::<Vec<_>>().join("-")
}
