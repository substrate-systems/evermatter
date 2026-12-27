//! What a context quotes of the page (`context_pack.assemble_pack` for one page): its claims, its units within a budget
//! of characters, and the pages one link away.

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::path::Path;

use serde::Deserialize;

use crate::connect::graph::View;
use crate::connect::{inbound, Noting};
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{self, py_strip};
use crate::search::links::{rewritten, Found, Links};
use crate::units::python_str;
use crate::yaml::Y;

use super::documents::Document;

/// The bounds of a pack (`read_engine_graph_context_state._pack`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Bounds {
    /// The headings whose first lines a pack quotes.
    sections: HashSet<String>,
    /// The rows of a unit that a pack shows beside its text.
    rows: Vec<String>,
    claim_chars: usize,
    units_per_page: usize,
    units: usize,
    unit_chars: usize,
    /// The most characters of the packed units and blocks together.
    total_chars: usize,
    tags: usize,
    tag_chars: usize,
    context_chars: usize,
    row_chars: usize,
    relations: usize,
    target_chars: usize,
    raw_chars: usize,
    provenance: usize,
    provenance_chars: usize,
    metadata: usize,
    metadata_key_chars: usize,
    metadata_value_chars: usize,
    section_lines: usize,
    section_chars: usize,
    max_sections: usize,
    outline: usize,
    lede_chars: usize,
}

/// The characters of a page's type, status and day in what a pack says of the page.
const PARENT_CHARS: usize = 64;
/// The characters of a block's title.
const TITLE_CHARS: usize = 160;

#[derive(Default)]
pub struct Pack {
    pub claims: Option<J>,
    pub blocks: Vec<J>,
    pub neighbourhood: Vec<J>,
    /// Each neighbour, with what the reply shows of it, if anything.
    pub neighbours: BTreeMap<String, Option<J>>,
    pub truncation: Vec<String>,
}

/// Without a page the pack is empty.
pub fn assemble(
    reader: &Noting, view: &View, links: &inbound::Config, document: Option<&Document>, most: usize,
) -> Result<Pack, Reason> {
    // Only the worker knows its matrix, and its reply says when that still loads.
    if view.state.matrix_waits {
        return Err(Reason::VectorsBehind);
    }
    let Some(document) = document else { return Ok(Pack::default()) };
    let bounds = &view.state.pack;
    let lines = outside_fences(&document.body);
    let texts = |of: Vec<String>| J::Arr(of.into_iter().map(J::Str).collect());
    let claims = J::obj([
        ("title", J::str(&document.page.title)),
        ("type", document.page.page_type.as_ref().map_or(J::Null, J::str)),
        ("lede", J::Str(cap(&lede(&lines), bounds.claim_chars))),
        ("sections", texts(sections(&lines, bounds))),
        ("outline", texts(outline(&lines, bounds.outline))),
    ]);
    let mut truncation = Vec::new();
    let blocks = units(view, document, &mut truncation)?;
    let (neighbourhood, neighbours) = neighbourhood(reader, view, links, document, most)?;
    if neighbours.len() > neighbourhood.len() {
        let more = neighbours.len() - neighbourhood.len();
        truncation.push(format!(
            "neighborhood capped at {most} ({more} more not shown; raise EVERMATTER_PACK_MAX_NEIGHBORS)"
        ));
    }
    Ok(Pack { claims: Some(claims), blocks, neighbourhood, neighbours, truncation })
}

/// `context_pack._cap`.
fn cap(text: &str, most: usize) -> String {
    let text = py_strip(text);
    match text.char_indices().nth(most) {
        _ if most == 0 => String::new(),
        None => text.to_owned(),
        Some((at, _)) => format!("{}…", text[..at].trim_end_matches(fold::is_space)),
    }
}

/// Whether `_cap` would cut the text.
fn long(text: &str, most: usize) -> bool {
    py_strip(text).chars().nth(most).is_some()
}

/// `str.splitlines` without the lines of a fenced block (`_strip_fences`).
fn outside_fences(body: &str) -> Vec<&str> {
    let ends = |c: char| {
        matches!(c, '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}')
    };
    let mut lines: Vec<&str> = body.split(ends).collect();
    if lines.last() == Some(&"") {
        lines.pop();
    }
    let mut fenced = false;
    lines.retain(|line| {
        let start = line.trim_start_matches(fold::is_space);
        let fence = start.starts_with("```") || start.starts_with("~~~");
        fenced ^= fence;
        !fence && !fenced
    });
    lines
}

/// The level of a heading and its text. `line` has no space at its start.
fn heading(line: &str) -> Option<(usize, &str)> {
    let text = line.trim_start_matches('#');
    let level = line.len() - text.len();
    (level > 0 && text.starts_with(fold::is_space)).then(|| (level, text.trim_start_matches(fold::is_space)))
}

fn collapsed(text: &str) -> String {
    text.split(fold::is_space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")
}

/// The first lines from `at` that `ends` does not end, without the marks of a list.
fn paragraph(lines: &[&str], most: usize, ends: impl Fn(usize) -> bool) -> (String, usize) {
    let mut taken = Vec::new();
    for line in lines.iter().take(most) {
        let line = line.trim_start_matches(fold::is_space);
        if line.is_empty() || heading(line).is_some_and(|(level, _)| ends(level)) {
            break;
        }
        taken.push(py_strip(line.trim_start_matches(['-', '*', '+', ' '])));
    }
    (collapsed(&taken.join(" ")), taken.len())
}

fn blank(line: &&&str) -> bool {
    line.chars().all(fold::is_space)
}

/// The first paragraph below the title.
fn lede(lines: &[&str]) -> String {
    let mut at = lines.iter().take_while(blank).count();
    let start = lines.get(at).and_then(|line| heading(line.trim_start_matches(fold::is_space)));
    if start.is_some_and(|(level, _)| level == 1) {
        at += 1;
        at += lines[at..].iter().take_while(blank).count();
    }
    paragraph(&lines[at..], usize::MAX, |level| level <= 6).0
}

fn sections(lines: &[&str], bounds: &Bounds) -> Vec<String> {
    let mut found = Vec::new();
    let mut at = 0;
    while at < lines.len() {
        let named = heading(lines[at].trim_start_matches(fold::is_space)).filter(|(level, _)| (2..=6).contains(level));
        at += 1;
        let Some((_, name)) = named else { continue };
        let name = py_strip(name);
        let key = name.to_lowercase();
        if !bounds.sections.contains(py_strip(py_strip(&key).trim_end_matches(':'))) {
            continue;
        }
        at += lines[at..].iter().take_while(blank).count();
        let (text, taken) = paragraph(&lines[at..], bounds.section_lines, |level| (2..=6).contains(&level));
        at += taken;
        let text = cap(&text, bounds.section_chars);
        if !text.is_empty() {
            found.push(format!("{name}: {text}"));
        }
        if found.len() >= bounds.max_sections {
            break;
        }
    }
    found
}

fn outline(lines: &[&str], most: usize) -> Vec<String> {
    let titles = lines.iter().filter_map(|line| heading(line.trim_start_matches(fold::is_space)));
    titles.filter(|(level, _)| *level == 2).map(|(_, title)| py_strip(title).to_owned()).take(most).collect()
}

fn text<'j>(unit: &'j J, name: &str) -> Option<&'j str> {
    match unit.get(name) {
        Some(J::Str(text)) => Some(text),
        _ => None,
    }
}

fn items<'j>(unit: &'j J, name: &str) -> &'j [J] {
    match unit.get(name) {
        Some(J::Arr(items)) => items,
        _ => &[],
    }
}

fn copied(unit: &J, name: &str) -> J {
    unit.get(name).cloned().unwrap_or(J::Null)
}

fn capped(value: Option<&str>, most: usize) -> J {
    value.map(|text| cap(text, most)).filter(|text| !text.is_empty()).map_or(J::Null, J::Str)
}

fn written(value: &J) -> usize {
    let mut out = String::new();
    value.write_compact(&mut out, false);
    out.chars().count()
}

/// The units in the order in which they fill the page's share (`_in_fill_order`): those without a day first, then the
/// newest day first.
fn fill_order(units: &[J]) -> Vec<&J> {
    let day = |unit: &J| {
        ["occurred_at", "as_of"].into_iter().find_map(|row| text(unit, row).filter(|day| !day.is_empty())).map(str::to_owned)
    };
    let (mut dated, mut order): (Vec<(String, usize)>, Vec<&J>) = Default::default();
    for (at, unit) in units.iter().enumerate() {
        match day(unit) {
            Some(day) => dated.push((day, at)),
            None => order.push(unit),
        }
    }
    dated.sort_by(|one, other| other.cmp(one));
    order.extend(dated.iter().map(|(_, at)| &units[*at]));
    order
}

/// The page's blocks that a pack holds. The bounds count the packed units, which a context does not show.
fn units(view: &View, document: &Document, truncation: &mut Vec<String>) -> Result<Vec<J>, Reason> {
    let bounds = &view.state.pack;
    let path = document.path.as_str();
    let held = view.parent(path)?.ok_or(Reason::PageUnported)?;
    let (parent, dropped) = parent(document, bounds)?;
    // `{"semantic_units":{<path>:{"parent":<parent>,"units":[...]}},"semantic_blocks":{<path>:[...]}}`
    let name = written(&J::str(path));
    let frame = r#"{"semantic_units":{:{"parent":,"units":[]}},"semantic_blocks":{}}"#.len() + name + written(&parent);
    let (mut packed, mut size, mut blocks, mut blocked) = (0_usize, frame, Vec::new(), 0);
    let mut reasons = BTreeSet::new();
    let mut fields = 0;
    for unit in fill_order(&held.shown) {
        if packed >= bounds.units_per_page {
            reasons.insert("per-page cap");
            continue;
        }
        if packed >= bounds.units {
            reasons.insert("pack-wide cap");
            continue;
        }
        let (shown, mut cut) = pack_unit(unit, bounds);
        let block = (text(unit, "form") == Some("rich")).then(|| block(unit, &shown, bounds, &mut cut));
        let more = written(&shown) + usize::from(packed > 0);
        // The first block brings the name of its page, a colon and the brackets of the list.
        let more_blocked = block.as_ref().map_or(0, |block| written(block) + if blocks.is_empty() { name + 3 } else { 1 });
        if size + blocked + more + more_blocked > bounds.total_chars {
            reasons.insert("character cap");
            continue;
        }
        size += more;
        blocked += more_blocked;
        packed += 1;
        blocks.extend(block);
        fields += cut;
    }
    let omitted = held.shown.len() - packed;
    if omitted > 0 {
        let reasons = reasons.into_iter().collect::<Vec<_>>().join(", ");
        truncation.push(format!("{path}: {omitted} semantic units omitted by {reasons}"));
    }
    if dropped > 0 {
        truncation.push(format!("{path}: {dropped} provenance/lifecycle value(s) omitted"));
    }
    if fields > 0 {
        truncation.push(format!("{path}: {fields} semantic-unit field value(s) omitted by bounds"));
    }
    Ok(blocks)
}

/// A packed unit, and how many of its values the bounds cut or left out (`_pack_unit`).
fn pack_unit(unit: &J, bounds: &Bounds) -> (J, usize) {
    let content = text(unit, "content").unwrap_or_default();
    let context = text(unit, "context").filter(|context| !context.is_empty());
    let tags = items(unit, "tags");
    let tag = |tag: &J| if let J::Str(tag) = tag { tag.clone() } else { String::new() };
    let kept: Vec<String> = tags.iter().take(bounds.tags).map(tag).collect();
    let relations = items(unit, "relations");
    let related = &relations[..relations.len().min(bounds.relations)];
    let target = |relation: &J| text(relation, "target").unwrap_or_default().to_owned();
    let rows: Vec<(&String, &str)> = bounds.rows.iter().filter_map(|row| Some((row, text(unit, row)?))).collect();

    let cut = tags.len() - kept.len() + relations.len() - related.len()
        + usize::from(long(content, bounds.unit_chars))
        + usize::from(context.is_some_and(|context| long(context, bounds.context_chars)))
        + kept.iter().filter(|tag| long(tag, bounds.tag_chars)).count()
        + related.iter().filter(|relation| long(&target(relation), bounds.target_chars)).count()
        + rows.iter().filter(|(_, value)| long(value, bounds.row_chars)).count();

    let mut fields: Vec<(String, J)> = Vec::new();
    let mut set = |name: &str, value: J| match fields.iter_mut().find(|(known, _)| known == name) {
        Some(known) => known.1 = value,
        None => fields.push((name.to_owned(), value)),
    };
    for name in ["unit_ref", "fingerprint", "verdict", "check_by"] {
        set(name, copied(unit, name));
    }
    for (row, value) in rows {
        let value = cap(value, bounds.row_chars);
        if !value.is_empty() {
            set(row, J::Str(value));
        }
    }
    for name in ["form", "category_raw", "category_key", "category"] {
        set(name, copied(unit, name));
    }
    if let Some(categories) = unit.get("categories") {
        set("categories", categories.clone());
    }
    set("kind", copied(unit, "kind"));
    set("excerpt", J::Str(cap(content, bounds.unit_chars)));
    set("tags", J::Arr(kept.iter().map(|tag| J::Str(cap(tag, bounds.tag_chars))).collect()));
    set("context", capped(context, bounds.context_chars));
    set("source_anchor", copied(unit, "anchor"));
    let span = unit.get("span").cloned().unwrap_or(J::Null);
    let places = ["start_line", "start_column", "end_line", "end_column", "start_offset", "end_offset"];
    set("source_span", J::obj(places.map(|place| (place, copied(&span, place)))));
    set("source_hash", copied(unit, "source_hash"));
    let related = related.iter().map(|relation| {
        J::obj([
            ("kind", copied(relation, "kind")),
            ("target", J::Str(cap(&target(relation), bounds.target_chars))),
            ("line", copied(relation, "line")),
            ("origin", J::str("authored_rich_unit")),
            ("direction", J::str("outbound")),
            ("source_anchor", copied(unit, "anchor")),
        ])
    });
    set("relations", J::Arr(related.collect()));
    (J::Obj(fields), cut)
}

/// A packed unit in the shape of a block (`_legacy_block_from_packed_unit`).
fn block(unit: &J, packed: &J, bounds: &Bounds, cut: &mut usize) -> J {
    let rows = match unit.get("metadata") {
        Some(J::Obj(rows)) => rows.as_slice(),
        _ => &[],
    };
    let mut metadata: Vec<(String, J)> = Vec::new();
    for (key, value) in rows.iter().take(bounds.metadata) {
        let J::Str(value) = value else { continue };
        *cut += usize::from(long(key, bounds.metadata_key_chars) || long(value, bounds.metadata_value_chars));
        let (key, value) = (cap(key, bounds.metadata_key_chars), J::Str(cap(value, bounds.metadata_value_chars)));
        match metadata.iter_mut().find(|(known, _)| *known == key) {
            Some(known) => known.1 = value,
            None => metadata.push((key, value)),
        }
    }
    *cut += rows.len() - metadata.len();
    let relations = items(unit, "relations").iter().zip(items(packed, "relations")).map(|(written, relation)| {
        let raw = text(written, "raw").unwrap_or_default();
        *cut += usize::from(long(raw, bounds.raw_chars));
        J::obj([
            ("kind", copied(relation, "kind")),
            ("target", copied(relation, "target")),
            ("raw", J::Str(cap(raw, bounds.raw_chars))),
            ("line", copied(relation, "line")),
        ])
    });
    let relations = J::Arr(relations.collect());
    let span = unit.get("span").cloned().unwrap_or(J::Null);
    let mut fields = vec![
        ("type", copied(unit, "kind")),
        ("title", capped(text(unit, "title"), TITLE_CHARS)),
        ("level", copied(unit, "level")),
        ("line", copied(&span, "start_line")),
        ("end_line", copied(&span, "end_line")),
        ("body", copied(packed, "excerpt")),
        ("metadata", J::Obj(metadata)),
        ("relations", relations),
    ];
    fields.extend(text(unit, "anchor").filter(|anchor| !anchor.is_empty()).map(|anchor| ("id", J::str(anchor))));
    J::obj(fields)
}

/// What a pack says of the page above its units, and how many values it cuts or leaves out (`_parent_context`).
fn parent(document: &Document, bounds: &Bounds) -> Result<(J, usize), Reason> {
    let list = |fields: &[&str], lone: bool| -> Result<Vec<String>, Reason> {
        let mut found = Vec::new();
        for field in fields {
            match document.header.get(field) {
                None | Some(Y::Null) => {}
                Some(Y::Seq(items)) => {
                    for item in items {
                        found.push(printed(item)?);
                    }
                }
                Some(value) if lone && empty(value) => {}
                Some(value) => found.push(printed(value)?),
            }
        }
        Ok(found)
    };
    let shown = |of: &[String]| {
        let shown = of.iter().take(bounds.provenance).map(|text| J::Str(cap(text, bounds.provenance_chars)));
        J::Arr(shown.collect())
    };
    let over = |of: &[String]| of.len().saturating_sub(bounds.provenance);
    let cut = |of: &[String]| {
        over(of) + of.iter().take(bounds.provenance).filter(|text| long(text, bounds.provenance_chars)).count()
    };
    let sources = list(&["sources"], false)?;
    let evidence = list(&["evidence", "evidence_file"], false)?;
    let supersedes = list(&["supersedes"], true)?;
    let superseded_by = list(&["superseded_by"], true)?;
    let context = J::obj([
        ("path", J::str(&document.path)),
        // Python gives none for a page without an id, not the reference of its path.
        ("ref", document.reference.as_ref().map_or(J::Null, J::str)),
        ("title", J::Str(cap(&document.page.title, bounds.provenance_chars))),
        ("type", document.page.page_type.as_ref().map_or(J::Null, |kind| J::Str(cap(kind, PARENT_CHARS)))),
        ("status", J::Str(cap(document.status().unwrap_or("active"), PARENT_CHARS))),
        ("updated", J::Str(cap(&document.page.updated, PARENT_CHARS))),
        ("supersedes", shown(&supersedes)),
        ("superseded_by", shown(&superseded_by)),
        ("sources", shown(&sources)),
        ("evidence", shown(&evidence)),
    ]);
    Ok((context, cut(&sources) + cut(&evidence) + over(&supersedes) + over(&superseded_by)))
}

/// Whether Python takes the value for false.
fn empty(value: &Y) -> bool {
    match value {
        Y::Null | Y::Bool(false) | Y::Int(0) => true,
        Y::Float(number) => *number == 0.0,
        Y::Str(text) => text.is_empty(),
        Y::Seq(items) => items.is_empty(),
        Y::Map(entries) => entries.is_empty(),
        _ => false,
    }
}

/// `str` of a value of a header, or none that this port writes. `- [[Page]]` without quotes is a list in a list.
fn printed(value: &Y) -> Result<String, Reason> {
    fn quoted(value: &Y) -> Result<String, Reason> {
        match value {
            Y::Seq(items) => Ok(format!("[{}]", items.iter().map(quoted).collect::<Result<Vec<_>, _>>()?.join(", "))),
            Y::Str(text) => {
                let plain = |c: char| (c == ' ' || c.is_ascii_graphic() || c.is_alphanumeric()) && c != '\\';
                match (text.chars().all(plain), text.contains('\''), text.contains('"')) {
                    (true, false, _) => Ok(format!("'{text}'")),
                    (true, true, false) => Ok(format!("\"{text}\"")),
                    _ => Err(Reason::PageUnported),
                }
            }
            Y::Null | Y::Bool(_) | Y::Int(_) => printed(value),
            _ => Err(Reason::PageUnported),
        }
    }
    match value {
        Y::Seq(_) => quoted(value),
        Y::Null => Ok("None".to_owned()),
        value => python_str(value)?.ok_or(Reason::PageUnported),
    }
}

/// A page one link away.
#[derive(Default)]
struct Neighbour {
    /// The path by which the page came first.
    path: String,
    out: bool,
    back: bool,
}

/// The pages that the page links and those that link it (`_neighborhood`), up to `most`, and all of their paths.
fn neighbourhood(
    reader: &Noting, view: &View, links: &inbound::Config, document: &Document, most: usize,
) -> Result<(Vec<J>, BTreeMap<String, Option<J>>), Reason> {
    let pages = view.pages;
    let prefix = &reader.state.vault.managed_prefix;
    let own = canon(&document.path, prefix);
    let mut found: BTreeMap<String, Neighbour> = BTreeMap::new();
    let mut touch = |path: String, out: bool| -> Result<(), Reason> {
        if !pages.speaks(&path)? || !pages.recalled(&path)? {
            return Ok(());
        }
        let key = canon(&path, prefix);
        if key != own {
            let held = found.entry(key).or_insert_with(|| Neighbour { path, ..Neighbour::default() });
            held.out |= out;
            held.back |= !out;
        }
        Ok(())
    };
    let resolver = Links::new(reader, pages.silence()?, pages.behind()?, pages.passages).with_files();
    for target in &document.page.links {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        let target = target.split('#').next().unwrap_or(target);
        if py_strip(target).is_empty() || target.ends_with('/') {
            continue;
        }
        if target.contains(['\\', '|']) || target.contains("://") {
            return Err(Reason::PageUnported);
        }
        match resolver.resolve(target)? {
            Found::Nothing => {}
            // No page has this path. A row of a collection that once had it still answers to it.
            Found::Unsure(near) if near.is_empty() && !resolver.retired(place(target))? => {}
            Found::Unsure(_) => return Err(Reason::NameUnresolved),
            // A page outside of the managed root is no page of the graph.
            Found::One(page) if page.path.starts_with(prefix) => {
                let path = rewritten(&page.path);
                if path == page.path || reader.stored(&path)? {
                    touch(path, true)?;
                } else if read::present(&Path::new(&reader.state.vault.root).join(&path))? {
                    // Python asks its recall rules about a file that the store does not have.
                    return Err(Reason::NameUnresolved);
                }
            }
            Found::One(_) => {}
        }
    }
    for link in inbound::inbound_links(reader, links, &document.path)? {
        touch(link.path, false)?;
    }
    let mut order: Vec<Neighbour> = found.into_values().collect();
    order.sort_by(|one, other| {
        let both = |of: &Neighbour| of.out && of.back;
        both(other).cmp(&both(one)).then_with(|| one.path.cmp(&other.path))
    });
    let (mut shown, mut all) = (Vec::new(), BTreeMap::new());
    for neighbour in order {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        let mut told = None;
        if shown.len() < most {
            let page = pages.page(&neighbour.path)?;
            let (body, _) = pages.body(&neighbour.path)?;
            let first = lede(&outside_fences(&body));
            let direction = if neighbour.out && neighbour.back { "both" } else if neighbour.out { "out" } else { "in" };
            let entry = J::obj([
                ("path", J::str(&neighbour.path)),
                ("title", J::str(&page.title)),
                ("type", page.page_type.as_ref().map_or(J::Null, J::str)),
                ("direction", J::str(direction)),
                ("referenced_by", J::Arr(vec![J::str(&document.path)])),
                ("lede", J::Str(cap(first_sentence(&first), view.state.pack.lede_chars))),
            ]);
            shown.push(entry.clone());
            told = Some(entry);
        }
        all.insert(neighbour.path, told);
    }
    Ok((shown, all))
}

/// The path that a link writes, without its ending.
fn place(target: &str) -> &str {
    let target = py_strip(target);
    py_strip(target.strip_suffix(".md").unwrap_or(target)).trim_matches('/')
}

/// `corpus_aware._canon`.
fn canon(path: &str, prefix: &str) -> String {
    let path = path.replace('\\', "/");
    let path = py_strip(py_strip(&path).split('#').next().unwrap_or_default());
    let ending = path.len().checked_sub(3).and_then(|at| path.get(at..));
    let path = if ending.is_some_and(|ending| ending.eq_ignore_ascii_case(".md")) { &path[..path.len() - 3] } else { path };
    path.strip_prefix(prefix).unwrap_or(path).to_lowercase()
}

/// The text up to the first space behind a full stop, an exclamation mark or a question mark.
fn first_sentence(text: &str) -> &str {
    let ends = |at: &(usize, &str)| text[..at.0].ends_with(['.', '!', '?']);
    text.match_indices(' ').find(ends).map_or(text, |(at, _)| &text[..at])
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a lede that takes the title or a heading, a fence whose lines count, and a list mark that stays.
    #[test]
    fn the_first_paragraph_is_below_the_title() {
        let of = |text: &str| lede(&outside_fences(text));
        assert_eq!(of("\n# Oak\n\n```\ncode\n```\n- Cuts   *well*\n  * and long\n\nMore"), "Cuts *well* and long");
        assert_eq!(of("## Tools\nPlane"), "");
        assert_eq!(of("#Oak\n####### Deep\n"), "#Oak ####### Deep");
        assert_eq!(of("# Oak"), "");
        assert_eq!(first_sentence("It is 1.5 long. It cuts! So"), "It is 1.5 long.");
    }

    /// Catches a cut at the bound itself and one that keeps the space before the mark.
    #[test]
    fn a_text_is_cut_only_past_its_bound() {
        assert_eq!((cap(" oak ", 3), long(" oak ", 3)), ("oak".to_owned(), false));
        assert_eq!((cap("oak tree", 4), long("oak tree", 4)), ("oak…".to_owned(), true));
        assert_eq!((cap("oak", 0), long("oak", 0)), (String::new(), true));
    }

    /// Catches a list in a list that prints as its text.
    #[test]
    fn a_link_without_quotes_prints_as_python_prints_it() {
        let text = |text: &str| Y::Str(text.to_owned());
        assert_eq!(printed(&Y::Seq(vec![Y::Seq(vec![text("Oak's"), text("Elm")])])), Ok("[[\"Oak's\", 'Elm']]".to_owned()));
        assert_eq!(printed(&text("Oak's")), Ok("Oak's".to_owned()));
        assert_eq!(printed(&Y::Seq(vec![text("a\\b")])), Err(Reason::PageUnported));
    }
}
