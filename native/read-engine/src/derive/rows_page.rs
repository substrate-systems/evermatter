//! The rows that name a page to others: its identity, its former paths, the links it writes, its block names and the
//! facts that admission reads.

use std::collections::{BTreeSet, HashMap, HashSet};

use super::inputs::Place;
use super::interpret::recognised;
use super::land::Catalogue;
use super::page::{stem, stored_ref, Page};
use super::parse::{self, split, Reading, Split};
use super::pyjson::{dumps, COMPACT_SORTED};
use super::rows::{Cell, Row};
use super::scopes::Inherited;
use super::unicode::{lower, strip};
use super::value::V;
use super::{inputs, media, scopes, Derived};
use crate::json::J;
use crate::read::id_head;
use crate::sha256::hex_digest;

pub fn rows(page: &Page) -> Derived<Vec<Row>> {
    let mut rows = Vec::new();
    if page.has_catalogue_rows() {
        block_names(page, &mut rows);
    }
    if page.place.owned {
        let subject = Subject::new(page)?.json(page);
        let is_simple = matches!(Basis::of(page)?, Basis::Own);
        rows.push(admission_row(page.path, page.source_hash.clone(), page.inputs, is_simple, &subject));
    }
    if page.place.identified {
        rows.push(Row::new(
            "identities",
            [
                ("path", page.path.into()),
                ("exomem_id", page.identity.id.clone().into()),
                ("raw_id", page.identity.raw.clone().unwrap_or_default().into()),
                ("source_hash", page.source_hash.as_str().into()),
                ("status", page.identity.status.into()),
                ("path_head", id_head(None, page.path).into()),
            ],
        ));
        prior_paths(page, &mut rows);
    }
    if page.place.walked {
        inbound(page.path, page.reading, &mut rows)?;
    }
    Ok(rows)
}

/// The admission row of an owned file that has no text to read.
pub fn unread(path: &str, place: &Place, source_hash: String, inputs: &inputs::Inputs) -> Option<Row> {
    place.owned.then(|| admission_row(path, source_hash, inputs, false, &J::Null))
}

/// `block_names.replace_page`: the names of the units that the shipped vocabulary recognises.
fn block_names(page: &Page, rows: &mut Vec<Row>) {
    let Some(semantics) = &page.reading.semantics else { return };
    let mut named: Vec<(&str, usize)> = Vec::new();
    let mut places: HashMap<&str, usize> = HashMap::new();
    for unit in recognised(&semantics.units, &page.inputs.headings) {
        let anchor = unit.anchor.iter().filter(|anchor| !anchor.is_empty());
        let names: BTreeSet<&str> = unit.block_names.iter().chain(anchor).map(String::as_str).collect();
        for name in names {
            let place = *places.entry(name).or_insert(named.len());
            match named.get_mut(place) {
                Some((_, units)) => *units += 1,
                None => named.push((name, 1)),
            }
            rows.push(Row::new(
                "store_unit_block_names",
                [
                    ("path", page.path.into()),
                    ("name", name.into()),
                    ("occurrence_key", unit.key.as_str().into()),
                    ("form", unit.form.name().into()),
                ],
            ));
        }
    }
    rows.extend(named.into_iter().filter(|&(_, units)| units > 1).map(|(name, units)| {
        Row::new(
            "store_unit_block_conflicts",
            [("path", page.path.into()), ("name", name.into()), ("units", units.into())],
        )
    }));
}

/// `membership.MarkdownSubject`: the facts of a page that a scope selects it by.
pub struct Subject {
    pub refs: Vec<String>,
    pub projects: Vec<String>,
    pub tags: Vec<String>,
    pub types: Vec<String>,
    pub classes: Vec<String>,
    pub is_identity_valid: bool,
}

impl Subject {
    fn new(page: &Page) -> Derived<Subject> {
        let mut projects = page.projects()?.iter().map(|name| lower(name)).collect::<Vec<_>>();
        projects.sort_unstable();
        Ok(Subject {
            refs: stored_ref(&page.identity).into_iter().collect(),
            projects,
            tags: lowered(page.field("tags"))?,
            types: page.text_field("type")?.map(|name| lower(&name)).into_iter().collect(),
            classes: lowered(page.field("classes"))?,
            is_identity_valid: !page.identity.present || page.identity.id.is_some(),
        })
    }

    fn json(&self, page: &Page) -> J {
        let texts = |values: &[String]| J::Arr(values.iter().map(J::str).collect());
        J::obj([
            ("path", J::str(page.path)),
            ("refs", texts(&self.refs)),
            ("projects", texts(&self.projects)),
            ("tags", texts(&self.tags)),
            ("types", texts(&self.types)),
            ("classes", texts(&self.classes)),
            ("frontmatter_valid", J::Bool(page.reading.is_valid)),
            ("identity_valid", J::Bool(self.is_identity_valid)),
        ])
    }
}

/// `page_admission.scope_parents`: what decides the scopes of a page.
enum Basis {
    /// Its own facts.
    Own,
    /// Its own facts and those of its video, whose page stands here.
    Video(String),
    /// More than the pages show, or a header that does not prove its claims.
    Unproven,
}

impl Basis {
    fn of(page: &Page) -> Derived<Basis> {
        let fields = &page.reading.fields;
        if !page.place.plain || claims_another_basis(fields) || !page.reading.reads_the_same() {
            return Ok(Basis::Unproven);
        }
        if !fields.has("parent_media") {
            return Ok(Basis::Own);
        }
        Ok(media::video_page(page.path, fields)?.map_or(Basis::Unproven, Basis::Video))
    }
}

/// The scopes of an owned page whose basis is known. The classes and the video that they rest on are the store's.
pub fn scopes(page: &Page, catalogue: &Catalogue) -> Derived<Vec<Row>> {
    if !page.place.owned {
        return Ok(Vec::new());
    }
    let video = match Basis::of(page)? {
        Basis::Own => None,
        Basis::Video(path) => match inherited(path, page.inputs, catalogue)? {
            Some(video) => Some(video),
            None => return Ok(Vec::new()),
        },
        Basis::Unproven => return Ok(Vec::new()),
    };
    scopes::rows(page, &Subject::new(page)?, video, catalogue)
}

/// `scope_sets._inheriting_row`'s reading of a frame's video: None when more than that page's own facts decide its scopes.
fn inherited(path: String, inputs: &inputs::Inputs, catalogue: &Catalogue) -> Derived<Option<Inherited>> {
    let Some(body) = catalogue.body(&path)? else {
        return Ok(Some(Inherited { path, source_hash: None, scopes: None }));
    };
    let Ok(text) = std::str::from_utf8(&body) else { return Ok(None) };
    let place = inputs.place(catalogue.store, &path)?;
    // Only the header says anything of a scope.
    let Split { header, body: below } = split(text);
    let read = if header.is_some() { &text[..text.len() - below.len()] } else { text };
    let reading = parse::read(read.to_owned(), inputs.grammar(place))?;
    let page = Page::new(&path, place, &reading, inputs)?;
    if !matches!(Basis::of(&page)?, Basis::Own) {
        return Ok(None);
    }
    let scopes = inputs.policy.without_classes(&path, &Subject::new(&page)?, &inputs.layout);
    Ok(Some(Inherited { source_hash: Some(hex_digest(&body)), scopes, path }))
}

fn admission_row(path: &str, source_hash: String, inputs: &inputs::Inputs, is_simple: bool, subject: &J) -> Row {
    Row::new(
        "page_admission",
        [
            ("path", path.into()),
            ("sha256", source_hash.into()),
            ("facts_version", inputs.versions.admission_facts.into()),
            ("simple", is_simple.into()),
            ("subject", dumps(subject, COMPACT_SORTED).into()),
        ],
    )
}

/// The members of a list as lower-case text; a value that is no list has none.
fn lowered(value: Option<&V>) -> Derived<Vec<String>> {
    match value {
        Some(V::Seq(items)) => items.iter().map(|item| Ok(lower(&item.text()?))).collect(),
        _ => Ok(Vec::new()),
    }
}

/// `scope_reading`'s tests of the fields: a claim that takes a page's scopes from more than a video.
fn claims_another_basis(fields: &V) -> bool {
    let V::Map(entries) = fields else { return false };
    let mut keys = entries.iter().filter_map(|(key, _)| key.as_str());
    keys.any(|key| matches!(key, "container_member" | "part_of") || key.starts_with("bridge_"))
}

/// `page_lineage._clean`.
fn clean(path: &str) -> Option<String> {
    let path = path.replace('\\', "/");
    Some(strip(&path).trim_start_matches('/').to_owned()).filter(|path| !path.is_empty())
}

fn clean_value(value: Option<&V>) -> Option<String> {
    value.and_then(V::as_str).and_then(clean)
}

/// `originals.note_original`, cleaned: the one original that the page's binding names.
fn bound_original(fields: &V) -> Option<String> {
    let protected = media::nested_path(fields, "raw_protection").and_then(V::as_str);
    match (media::bound_path(fields), protected) {
        (Some(a), Some(b)) if a != b => None,
        (a, b) => a.or(b).and_then(clean),
    }
}

/// `page_lineage.prior_paths`: the paths that the page's header names for it.
pub fn stated_priors(page: &Page) -> Vec<String> {
    let fields = &page.reading.fields;
    let mut claimed: Vec<String> = Vec::new();
    let mut known = HashSet::from([clean(page.path).unwrap_or_default()]);
    let mut claim = |path: Option<String>| claimed.extend(path.filter(|path| known.insert(path.clone())));
    let held = bound_original(fields);
    let mut entry = |entry: &V| {
        let is_map = matches!(entry, V::Map(_));
        claim(clean_value(if is_map { entry.get("path") } else { Some(entry) }));
        if is_map && held.is_some() {
            claim(clean_value(entry.get("original_path")).filter(|path| Some(path) != held.as_ref()));
        }
    };
    match fields.get("reclassified_from") {
        Some(V::Seq(entries)) => entries.iter().for_each(&mut entry),
        Some(path @ V::Str(_)) => entry(path),
        _ => {}
    }
    if let Some(V::Seq(entries)) = fields.get("moved_from") {
        entries.iter().for_each(&mut entry);
    }
    claimed
}

/// `page_lineage.iter_claims`: the paths that the page's lineage and the relayout record name for it.
fn prior_paths(page: &Page, rows: &mut Vec<Row>) {
    let relayouts = &page.inputs.relayouts;
    let current = clean(page.path).unwrap_or_default();
    let own = stated_priors(page);
    let mut claimed = own.clone();
    let mut known: HashSet<String> = own.iter().cloned().chain([current.clone()]).collect();
    let by_id = page.identity.id.iter().filter_map(|id| relayouts.by_id.get(id));
    let by_path = std::iter::once(&current).chain(&own).filter_map(|path| relayouts.by_new_path.get(path));
    for old in by_id.chain(by_path).flatten() {
        if known.insert(old.clone()) {
            claimed.push(old.clone());
        }
    }
    rows.extend(claimed.into_iter().map(|prior| {
        let name = prior.rsplit('/').next().unwrap_or(&prior);
        let stem = strip(name.strip_suffix(".md").unwrap_or(name)).trim_matches('/').to_owned();
        Row::new("prior_paths", [("path", page.path.into()), ("prior_stem", stem.into()), ("prior_path", prior.into())])
    }));
}

/// `vault.replace_inbound_rows`. Python keeps the name that a quoted value of the header reads as, and only a YAML
/// scanner says where such a value stands, so a header with an escape in a link gives the page to Python.
fn inbound(path: &str, reading: &Reading, rows: &mut Vec<Row>) -> Derived<()> {
    if reading.line_links.iter().any(|link| link.may_be_escaped) {
        return Err(super::Refusal("a link in the header with an escape"));
    }
    rows.push(Row::new("inbound_sources", [("path", path.into()), ("stem", stem(path).into())]));
    rows.extend(reading.line_links.iter().enumerate().map(|(seq, link)| {
        let page = link.target.split('#').next().unwrap_or_default();
        let page = page.trim_end_matches(super::unicode::is_space);
        Row::new(
            "inbound_links",
            [
                ("source_path", path.into()),
                ("seq", seq.into()),
                ("line", link.line.into()),
                ("context", link.context.as_str().into()),
                ("raw_target", link.target.as_str().into()),
                ("bucket_key", Cell::from(page.strip_suffix(".md").unwrap_or(page))),
            ],
        )
    }));
    Ok(())
}
