//! The graph rows of a page (`epistemic_graph.page_graph_rows`): its node, a node for each unit it holds, its edges,
//! the names it depends on and its links to units.

use std::cmp::Reverse;
use std::collections::{BTreeSet, BinaryHeap, HashMap, HashSet};

use super::carriers::{may_carry, removed, reserved};
use super::edges::{self, normalized, Edge, Standing};
use super::inputs::{Direction, Inputs};
use super::land::{is_anchor_shaped, split_fragment, unit_key, Catalogue, Links};
use super::mentions;
use super::page::Page;
use super::parse::Semantics;
use super::pyjson::{dumps, SORTED, UNICODE_SORTED};
use super::resolve::{name_key, title_key};
use super::rows::{Cell, Row};
use super::rows_lexical::{optional, structure};
use super::text::{wikilinks, Link};
use super::unicode::{casefold, lower, strip};
use super::units::{block_label, registry_label, Form, NoteRelation, RelationEntry, Unit};
use super::value::V;
use super::yaml_dump::safe_dump_unicode;
use super::Derived;
use crate::json::J;
use crate::sha256::hex_digest;

/// The format of the rows in `graph_dependencies`.
const DEPENDENCY_FORMAT: i64 = 2;

/// A name that a page's rows depend on: a lookup key, the target as written and whether the body links to it.
pub type Dependencies = Vec<((String, String), bool)>;

pub fn rows(page: &Page, catalogue: &Catalogue) -> Derived<Vec<Row>> {
    let Some(found) = page.reading.semantics.as_ref().filter(|_| page.place.graphed && page.place.admitted) else {
        return Ok(Vec::new());
    };
    let mut rows = vec![file_node(page, found)?];
    for unit in &found.units.units {
        rows.push(unit_node(page, unit));
    }
    if let Some(stored) = page.stored_parent_ref() {
        rows.push(Row::new("graph_parent_refs", [("path", page.path.into()), ("parent_ref", stored.into())]));
    }
    let links = Links::new(page, catalogue);
    let mut edges = unit_edges(&links, found)?;
    let mut related = HashSet::new();
    note_edges(&links, found, &mut related, &mut edges)?;
    field_edges(&links, &mut edges)?;
    link_edges(&links, &related, &mut edges)?;
    edges::keep_first(&mut edges, page.path);
    let mut dependencies = dependencies(page, found);
    mentions::add(&links, found, &mut edges, &mut dependencies)?;
    rows.extend(edges::rows(edges, page)?);
    rows.push(Row::new(
        "graph_dependency_coverage",
        [
            ("source_path", page.path.into()),
            ("source_hash", page.source_hash.as_str().into()),
            ("dependency_format", DEPENDENCY_FORMAT.into()),
            ("expected_count", dependencies.len().into()),
        ],
    ));
    rows.extend(dependencies.into_iter().map(|((key, target), is_body_link)| {
        Row::new(
            "graph_dependencies",
            [
                ("source_path", page.path.into()),
                ("lookup_key", key.into()),
                ("raw_target", target.into()),
                ("body_link", is_body_link.into()),
            ],
        )
    }));
    unit_links(&links, found, &mut rows)?;
    for unit in &found.units.units {
        for (position, (raw, _)) in unit.categories.iter().enumerate().skip(1) {
            rows.push(Row::new(
                "graph_unit_categories",
                [
                    ("path", page.path.into()),
                    ("node_key", unit_key(page.path, unit).into()),
                    ("position", position.into()),
                    ("category_key", registry_label(raw).into()),
                ],
            ));
        }
    }
    Ok(rows)
}

/// The columns that a pass over the whole graph fills later.
fn unmeasured() -> [(&'static str, Cell); 6] {
    [
        ("activation_priority", 4i64.into()),
        ("activation_connected", 0i64.into()),
        ("activation_typed_relations", 0i64.into()),
        ("activation_assertion_blocks", 0i64.into()),
        ("activation_provenance_relations", 0i64.into()),
        ("activation_unregistered", 0i64.into()),
    ]
}

/// `_file_node`.
fn file_node(page: &Page, found: &Semantics) -> Derived<Row> {
    let page_type = page.text_field("type")?;
    let mut structural = structure(page, found)?;
    let counts = page.inputs.relations.fields.iter().map(|(field, ..)| {
        (field.clone(), J::Int(page.field(field).map_or(0, |value| entries(value).len()) as i64))
    });
    structural.push(("frontmatter_link_counts".to_owned(), J::Obj(counts.collect())));
    structural.push(("body_wikilinks".to_owned(), J::Int(found.links.len() as i64)));
    if let Some(names) = page.inputs.entity_names.get(page.path).filter(|names| !names.is_empty()) {
        structural.push(("entity_mention_names".to_owned(), J::Arr(names.iter().map(J::str).collect())));
    }
    let status = page.field("status").and_then(V::as_str);
    let mut metadata = vec![
        ("page_type".to_owned(), optional(page_type.clone())),
        ("status".to_owned(), status.map_or(J::Null, J::str)),
        ("scope".to_owned(), optional(scope(page, page_type.as_deref())?)),
        ("origin".to_owned(), J::str("file")),
        ("structural".to_owned(), J::Obj(structural)),
    ];
    if page_type.as_deref().is_some_and(|page_type| page.inputs.note_types.is_entity(page_type)) {
        if let Some(entity_type) = page.text_field("entity_type")? {
            metadata.push(("entity_type_raw".to_owned(), J::Str(entity_type)));
        }
    }
    let is_eligible = page.place.placed
        && !is_broad(page)?
        && page_type.as_deref().is_some_and(|page_type| page.inputs.note_types.is_governed_endpoint(page_type));
    let day = |value: Option<&V>| -> Derived<Option<String>> {
        Ok(match value {
            None | Some(V::Null) => None,
            Some(value) => Some(value.text()?).filter(|text| !text.is_empty()),
        })
    };
    let created = page.field("created").filter(|value| value.truthy()).or(page.field("captured"));
    let signal = format!("{}\n{}", safe_dump_unicode(&page.reading.fields)?, page.reading.body);
    let mut cells = vec![
        ("node_key", page.inputs.layout.file_key(page.path).into()),
        ("kind", "file".into()),
        ("path", page.path.into()),
        ("anchor", "page".into()),
        ("title", page.title.as_str().into()),
        ("text", if page.title.is_empty() { page.path } else { &page.title }.into()),
        ("source_hash", page.source_hash.as_str().into()),
        ("metadata", dumps(&J::Obj(metadata), SORTED).into()),
        ("page_type", page_type.into()),
        ("lifecycle_status", status.filter(|status| !status.is_empty()).into()),
        ("tags_json", dumps(&J::Arr(tags(page)?.into_iter().map(J::Str).collect()), UNICODE_SORTED).into()),
        ("project", page.single_project()?.into()),
        ("origin_date", day(created)?.into()),
        ("updated_date", day(page.field("updated"))?.into()),
        ("access_tier", page.place.tier.as_str().into()),
        ("review_eligible", is_eligible.into()),
        ("activation_signal_version", hex_digest(signal.as_bytes())[..16].into()),
        ("exomem_id", page.identity.id.clone().into()),
    ];
    cells.extend(unmeasured());
    Ok(Row { table: "graph_nodes", cells })
}

/// `ParsedPage.scope_under`.
fn scope(page: &Page, page_type: Option<&str>) -> Derived<Option<String>> {
    for field in page.inputs.note_types.scope_fields(page_type) {
        let value = if field == "projects" {
            Some(page.projects()?.into_iter().collect::<Vec<_>>().join(",")).filter(|names| !names.is_empty())
        } else {
            page.text_field(field)?
        };
        if value.is_some() {
            return Ok(value);
        }
    }
    Ok(None)
}

fn tags(page: &Page) -> Derived<Vec<String>> {
    match page.field("tags") {
        Some(V::Seq(items)) => items.iter().map(|item| Ok(lower(&item.text()?))).collect(),
        _ => Ok(Vec::new()),
    }
}

/// Whether a tag keeps the page out of the review of its connections.
pub fn is_broad(page: &Page) -> Derived<bool> {
    let is_breadth = |tag: &String| page.inputs.breadth_tags.contains(casefold(strip(tag)).trim_start_matches('#'));
    Ok(tags(page)?.iter().any(is_breadth))
}

/// `_unit_anchor`: how an edge names the unit on its page.
pub fn unit_anchor(unit: &Unit) -> Option<String> {
    if unit.form == Form::Compact {
        return unit.anchor.clone();
    }
    let label = || unit.title.as_deref().map(block_label);
    let named = unit.anchor.clone().filter(|anchor| !anchor.is_empty()).or_else(label);
    named.filter(|name| !name.is_empty()).or_else(|| Some(format!("line-{}", unit.span.line)))
}

/// The unit's words without the notes that a page keeps for tools.
fn unit_text(page: &Page, unit: &Unit) -> String {
    let title = unit.title.as_ref().filter(|_| unit.form == Form::Rich && unit.content.is_empty());
    let text = title.unwrap_or(&unit.content);
    if !page.inputs.grammar(page.place).attributes || !may_carry(text) {
        return text.clone();
    }
    let letters: Vec<char> = text.chars().collect();
    removed(&letters, &reserved(&letters)).into_iter().collect()
}

/// `_candidate_node`.
fn unit_node(page: &Page, unit: &Unit) -> Row {
    let (raw, key) = &unit.categories[0];
    let mut metadata = vec![
        ("origin".to_owned(), J::str("structural_occurrence")),
        ("occurrence_key".to_owned(), J::str(&unit.key)),
        ("form".to_owned(), J::str(unit.form.name())),
        ("category_raw".to_owned(), J::str(raw)),
        ("category_key".to_owned(), J::str(key)),
        ("tags".to_owned(), J::Arr(unit.tags.iter().map(J::str).collect())),
        ("context".to_owned(), optional(unit.context.clone())),
    ];
    metadata.extend(stamps(page));
    if unit.categories.len() > 1 {
        let pairs = unit.categories.iter().map(|(raw, key)| J::Arr(vec![J::str(raw), J::str(key)]));
        metadata.push(("categories".to_owned(), J::Arr(pairs.collect())));
    }
    if unit.form == Form::Rich {
        metadata.push(("level".to_owned(), unit.level.map_or(J::Null, |level| J::Int(level as i64))));
        let authored = unit.metadata.0.iter().map(|(name, value)| (name.clone(), J::str(value)));
        metadata.push(("authored".to_owned(), J::Obj(authored.collect())));
    }
    let mut cells = vec![
        ("node_key", unit_key(page.path, unit).into()),
        ("kind", "candidate".into()),
        ("path", page.path.into()),
        ("anchor", unit_anchor(unit).into()),
        ("title", unit.title.clone().into()),
        ("text", unit_text(page, unit).into()),
        ("source_hash", page.source_hash.as_str().into()),
        ("line_start", unit.span.line.into()),
        ("line_end", unit.span.end_line.into()),
        ("metadata", dumps(&J::Obj(metadata), SORTED).into()),
        ("unit_category", registry_label(raw).into()),
        ("unit_kind", unit.kind.as_str().into()),
        ("tags_json", "[]".into()),
        ("review_eligible", 0i64.into()),
    ];
    cells.extend(unmeasured());
    Row { table: "graph_nodes", cells }
}

/// `_parent_stamps`: which reading of the page a row was made from.
fn stamps(page: &Page) -> [(String, J); 3] {
    [
        ("parent_generation".to_owned(), J::Str(page.generation())),
        ("parent_source_hash".to_owned(), J::str(&page.source_hash)),
        ("parser_version".to_owned(), J::Int(page.inputs.versions.parser)),
    ]
}

/// The edges from each unit to its page and to what it relates to.
fn unit_edges(links: &Links, found: &Semantics) -> Derived<Vec<Edge>> {
    let page = links.page;
    let project = page.single_project()?;
    let file = page.inputs.layout.file_key(page.path);
    let stamps = stamps(page);
    let mut edges = Vec::new();
    for unit in &found.units.units {
        let node = unit_key(page.path, unit);
        let anchor =
            unit_anchor(unit).filter(|anchor| !anchor.is_empty()).unwrap_or_else(|| format!("line-{}", unit.span.line));
        let mut base = vec![("occurrence_key".to_owned(), J::str(&unit.key))];
        base.extend(stamps.iter().cloned());
        let origin = match unit.form {
            Form::Rich => edges::SEMANTIC_BLOCK,
            Form::Compact => edges::SEMANTIC_UNIT,
        };
        edges.push(Edge {
            anchor: Some(anchor.clone()),
            metadata: base.clone(),
            standing: Standing::Candidate,
            project: project.clone(),
            ..Edge::new(&node, &file, edges::OF_PAGE, origin)
        });
        for relation in &unit.relations {
            let Some(landed) = links.land(&relation.target)? else { continue };
            let written = written_label(relation);
            let label = if written.is_empty() { &relation.kind } else { &written };
            let mut metadata = base.clone();
            metadata.push(("line".to_owned(), J::Int(relation.line as i64)));
            metadata.push(("raw".to_owned(), J::str(&relation.raw)));
            metadata.push(("raw_target".to_owned(), J::str(&relation.target)));
            metadata.push(("target_kind".to_owned(), J::str(landed.kind())));
            metadata.extend(landed.details());
            edges.push(Edge {
                anchor: Some(anchor.clone()),
                target_page: landed.page.clone(),
                target_kind: Some(landed.kind()),
                metadata,
                standing: Standing::Candidate,
                project: project.clone(),
                ..Edge::new(&node, landed.node(), label, edges::SEMANTIC_RELATION)
            });
        }
    }
    Ok(edges)
}

/// `_unit_relation_label`: the label of a unit's relation as its author wrote it.
fn written_label(relation: &RelationEntry) -> String {
    normalized(relation.raw.split(':').next().unwrap_or_default())
}

/// Whether the line of a relation outside the units states one (`_note_relations`).
fn states_relation(note: &NoteRelation) -> bool {
    note.raw_kind.as_ref().is_some_and(|raw| !note.canonical || *raw == note.kind) && !note.target.is_empty()
}

/// `authored_references`: each relation that the text states, as its label and its target.
pub fn authored_relations(found: &Semantics) -> Vec<(String, &str)> {
    let units = found.units.units.iter().flat_map(|unit| &unit.relations);
    let notes = found.units.notes.iter().filter(|note| states_relation(note));
    units
        .map(|relation| (written_label(relation), relation.target.as_str()))
        .chain(notes.map(|note| (note.kind.clone(), note.target.as_str())))
        .collect()
}

/// The edges of relation lines outside the units. `related` takes the lines whose links these edges already state.
fn note_edges(
    links: &Links,
    found: &Semantics,
    related: &mut HashSet<usize>,
    edges: &mut Vec<Edge>,
) -> Derived<()> {
    let page = links.page;
    let project = page.single_project()?;
    let file = page.inputs.layout.file_key(page.path);
    let notes = &found.units.notes;
    let colons: HashMap<usize, bool> = notes.iter().map(|note| (note.line, note.has_colon)).collect();
    for note in notes {
        if !states_relation(note) {
            continue;
        }
        let Some(landed) = links.land(&note.target)? else { continue };
        if note.canonical {
            related.insert(note.line);
        }
        let is_settled = page.inputs.relations.labels.contains(&note.kind);
        let mut metadata = vec![
            ("line".to_owned(), J::str(&note.raw)),
            ("canonical".to_owned(), J::Bool(note.canonical)),
            ("raw_target".to_owned(), J::str(&note.target)),
        ];
        if !is_settled {
            metadata.push(("has_colon".to_owned(), J::Bool(colons[&note.line])));
            metadata.push(("target_kind".to_owned(), J::str(landed.kind())));
        }
        metadata.extend(landed.details());
        let origin = if note.canonical { edges::MARKDOWN_RELATION } else { edges::SEMANTIC_RELATION };
        edges.push(Edge {
            anchor: Some(format!("line-{}", note.line)),
            target_page: landed.page.clone(),
            source_kind: Some("file"),
            target_kind: Some(landed.kind()),
            metadata,
            standing: if is_settled { Standing::Settled } else { Standing::Candidate },
            project: project.clone(),
            ..Edge::new(&file, landed.node(), &note.kind, origin)
        });
    }
    Ok(())
}

/// An entry of a header field that relates a page: the page part of a wikilink, or a plain value. The page part is
/// empty for a link to a line of the page itself, which Python stores too.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FieldLink {
    pub target: String,
    pub is_wikilink: bool,
}

/// `_frontmatter_field_links`: the entries that name something.
pub fn field_links(value: &V) -> Vec<FieldLink> {
    entries(value).into_iter().flatten().collect()
}

/// `activation._frontmatter_links`: every entry, and None for a wikilink with nothing written in it.
fn entries(value: &V) -> Vec<Option<FieldLink>> {
    match value {
        V::Str(text) => {
            let letters: Vec<char> = text.chars().collect();
            // The header's rule wants something after the first bar, and a second bar is enough.
            let is_link = |link: &Link| {
                let inner = &letters[link.span.0 + 2..link.span.1 - 2];
                inner.iter().position(|&c| c == '|') != Some(inner.len() - 1)
            };
            let links: Vec<Link> = wikilinks(&letters).into_iter().filter(is_link).collect();
            if links.is_empty() {
                let plain = Some(strip(text)).filter(|text| !text.is_empty());
                let entry = plain.map(|text| FieldLink { target: text.to_owned(), is_wikilink: false });
                return entry.map(Some).into_iter().collect();
            }
            let page = |link: Link| {
                let target = strip(link.target.split('#').next().unwrap_or_default()).to_owned();
                (!link.target.is_empty()).then_some(FieldLink { target, is_wikilink: true })
            };
            links.into_iter().map(page).collect()
        }
        V::Seq(items) => items.iter().flat_map(entries).collect(),
        V::Map(fields) => fields.iter().flat_map(|(_, value)| entries(value)).collect(),
        _ => Vec::new(),
    }
}

/// The edges of the header fields that relate a page. A wikilink ends at the page that the same link in the body
/// reaches. A plain value, and a wikilink that reaches no single page, name the path that they write.
fn field_edges(links: &Links, edges: &mut Vec<Edge>) -> Derived<()> {
    let page = links.page;
    let project = page.single_project()?;
    let layout = &page.inputs.layout;
    let file = layout.file_key(page.path);
    for (field, relation, direction) in &page.inputs.relations.fields {
        let Some(value) = page.field(field) else { continue };
        for (occurrence, FieldLink { target, is_wikilink }) in field_links(value).into_iter().enumerate() {
            let reached = if is_wikilink { linked_page(links, &target)? } else { None };
            let other = layout.file_key(&reached.unwrap_or_else(|| layout.page_path(split_fragment(&target).0)));
            let (from, to) = match direction {
                Direction::Forward => (&file, &other),
                Direction::Reverse => (&other, &file),
            };
            edges.push(Edge {
                anchor: Some(field.clone()),
                metadata: is_wikilink.then(|| ("raw_target".to_owned(), J::str(&target))).into_iter().collect(),
                evidence: J::obj([("internal", J::obj([("occurrence", J::Int(occurrence as i64))]))]),
                project: project.clone(),
                ..Edge::new(from, to, relation, edges::FRONTMATTER)
            });
        }
    }
    Ok(())
}

/// `linked_page`: the page that a wikilink reaches, in the body or in the header. None for no page, several or a
/// folder.
fn linked_page(links: &Links, target: &str) -> Derived<Option<String>> {
    let layout = &links.page.inputs.layout;
    if target.is_empty() || target.ends_with('/') {
        return Ok(None);
    }
    let destination = links.catalogue.names.resolve(split_fragment(target).0, layout)?;
    let path = layout.page_path(&destination.key);
    Ok(Some(path).filter(|path| destination.is_page && layout.split(path).is_some()))
}

/// The first link of the body to each page.
fn link_edges(links: &Links, related: &HashSet<usize>, edges: &mut Vec<Edge>) -> Derived<()> {
    let page = links.page;
    if page.reading.links.is_empty() {
        return Ok(());
    }
    let project = page.single_project()?;
    let layout = &page.inputs.layout;
    let file = layout.file_key(page.path);
    let letters: Vec<char> = page.reading.body.chars().collect();
    let mut seen = HashSet::new();
    for (occurrence, (line, link)) in on_lines(&letters, &page.reading.links).enumerate() {
        let target = &link.target;
        if related.contains(&line) {
            continue;
        }
        let Some(path) = linked_page(links, target)?.filter(|path| seen.insert(path.clone())) else { continue };
        let number = |value: usize| J::Int(value as i64);
        edges.push(Edge {
            metadata: vec![("raw_target".to_owned(), J::str(target))],
            evidence: J::obj([
                ("evidence", J::obj([("source_path", J::str(page.path)), ("target", J::str(target))])),
                (
                    "internal",
                    J::obj([
                        ("target_path", J::str(&path)),
                        ("target", J::str(target)),
                        ("occurrence", number(occurrence)),
                        ("start", number(link.span.0)),
                        ("end", number(link.span.1)),
                        ("line", number(line)),
                    ]),
                ),
            ]),
            project: project.clone(),
            ..Edge::new(&file, &layout.file_key(&path), "links_to", edges::WIKILINK)
        });
    }
    Ok(())
}

/// Each link with its line, counted from 1.
pub fn on_lines<'t>(letters: &'t [char], links: &'t [Link]) -> impl Iterator<Item = (usize, &'t Link)> {
    let (mut line, mut previous) = (1, 0);
    links.iter().map(move |link| {
        line += letters[previous..link.span.0].iter().filter(|&&c| c == '\n').count();
        previous = link.span.0;
        (line, link)
    })
}

/// The targets that a text names, in order, each once, and whether a link of the body names it.
#[derive(Default)]
struct Targets {
    all: Vec<(String, bool)>,
    places: HashMap<String, usize>,
}

impl Targets {
    /// `_authored_targets`, without those of the header.
    fn of_body(found: &Semantics) -> Targets {
        let notes = &found.units.notes;
        let related: HashSet<usize> =
            notes.iter().filter(|note| note.canonical && states_relation(note)).map(|note| note.line).collect();
        let mut targets = Targets::default();
        for (line, link) in on_lines(&found.letters, &found.links) {
            targets.add(link.written.clone(), !related.contains(&line));
        }
        for relation in found.units.headings.iter().flat_map(|heading| &heading.relations) {
            targets.add(relation.target.clone(), false);
        }
        for note in notes {
            targets.add(note.target.clone(), false);
        }
        targets
    }

    fn add(&mut self, raw: String, is_body_link: bool) {
        if raw.is_empty() || raw.ends_with('/') {
            return;
        }
        match self.places.get(&raw) {
            Some(&at) => self.all[at].1 |= is_body_link,
            None => {
                self.places.insert(raw.clone(), self.all.len());
                self.all.push((raw, is_body_link));
            }
        }
    }
}

/// The lookup keys of everything that the body names.
pub fn authored_names(found: &Semantics, inputs: &Inputs) -> BTreeSet<String> {
    Targets::of_body(found).all.iter().flat_map(|(target, _)| lookup_keys(target, inputs)).collect()
}

/// `_dependency_records`: every name that the body, its relations and the header's wikilinks look up.
fn dependencies(page: &Page, found: &Semantics) -> Dependencies {
    let mut targets = Targets::of_body(found);
    for value in page.inputs.relations.fields.iter().filter_map(|(field, ..)| page.field(field)) {
        for link in field_links(value).into_iter().filter(|link| link.is_wikilink) {
            targets.add(link.target, false);
        }
    }
    let mut out = Vec::new();
    for (target, is_body_link) in targets.all {
        let mut keys = lookup_keys(&target, page.inputs);
        let (name, fragment) = split_fragment(&target);
        if keys.is_empty() && name.is_empty() && !fragment.is_empty() {
            keys.insert(String::new());
        }
        out.extend(keys.into_iter().map(|key| ((key, target.clone()), is_body_link)));
    }
    out
}

/// `_dependency_lookup_keys`.
pub fn lookup_keys(raw: &str, inputs: &Inputs) -> BTreeSet<String> {
    let layout = &inputs.layout;
    let target = strip(raw);
    let target = target.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).map_or(target, strip);
    let target = strip(target.split(['|', '#']).next().unwrap_or(target));
    let target = strip(target.strip_suffix(".md").unwrap_or(target)).trim_matches('/');
    if target.is_empty() {
        return BTreeSet::new();
    }
    let managed = match layout.split(target) {
        Some(_) => casefold(layout.relative(target)),
        None => casefold(&layout.join(target)),
    };
    BTreeSet::from([casefold(target), title_key(target), managed])
}

/// The lookup keys of every link that can lead to the page at `path`, but for those that name its title. A save that
/// adds, moves or drops the page derives the pages with one of these keys again (`_dependency_changed_keys`).
///
/// A short link names the end of a path, so each end of the path is a key, in each spelling that finds it.
pub fn path_keys(path: &str, inputs: &Inputs) -> BTreeSet<String> {
    let bare = path.strip_suffix(".md").unwrap_or(path).trim_matches('/');
    if bare.is_empty() {
        return BTreeSet::new();
    }
    let mut keys = lookup_keys(bare, inputs);
    let ends = std::iter::once(bare).chain(bare.match_indices('/').map(|(at, _)| &bare[at + 1..]));
    for end in ends {
        keys.extend([casefold(end), name_key(end), title_key(end)]);
    }
    keys
}

/// `_unit_link_rows`: the body's links whose fragment has the shape of a unit's name.
fn unit_links(links: &Links, found: &Semantics, rows: &mut Vec<Row>) -> Derived<()> {
    let page = links.page;
    let mut units = found.units.units.iter().peekable();
    // The units that start before the link: first the last to start, then the first to end.
    let mut open = BinaryHeap::new();
    for (occurrence, (line, link)) in on_lines(&found.letters, &found.links).enumerate() {
        let raw = link.written.as_str();
        let fragment = split_fragment(raw).1;
        if !is_anchor_shaped(fragment) {
            continue;
        }
        let Some(landed) = links.land(raw)? else { continue };
        let start = link.span.0;
        let is_embed = start > 0 && found.letters[start - 1] == '!';
        let position = start - usize::from(is_embed);
        while let Some(unit) = units.next_if(|unit| unit.span.start <= position) {
            open.push((unit.span.start, Reverse(unit.span.end), Reverse(unit_key(page.path, unit))));
        }
        while open.peek().is_some_and(|(_, Reverse(end), _)| *end <= position) {
            open.pop();
        }
        let holder = open.peek().map(|(_, _, Reverse(key))| key.clone());
        let outcome = landed.fragment.as_ref().map(|(_, outcome)| *outcome);
        let target = landed.is_resolved.then(|| landed.page.strip_prefix("file:").unwrap_or(&landed.page).to_owned());
        rows.push(Row::new(
            "graph_unit_links",
            [
                ("source_path", page.path.into()),
                ("occurrence", occurrence.into()),
                ("line", line.into()),
                ("embed", is_embed.into()),
                ("raw_target", raw.into()),
                ("src_key", holder.unwrap_or_else(|| page.inputs.layout.file_key(page.path)).into()),
                ("target_path", target.into()),
                ("fragment", fragment.into()),
                ("dst_key", landed.unit.into()),
                ("resolution", outcome.into()),
            ],
        ));
    }
    Ok(())
}
