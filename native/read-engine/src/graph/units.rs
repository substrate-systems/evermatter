//! The units of the pages that a walk meets, each proved against its page's text, and the unit that a link's fragment
//! names (`GraphView.parent`, `GraphView._land`).

use std::cell::OnceCell;
use std::collections::HashMap;
use std::rc::Rc;

use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::json::J;
use crate::links::{emitted, quoted, stored};
use crate::protocol::Reason;
use crate::read::Reader;
use crate::search::pages::Pages;
use crate::sha256;
use crate::units::{self, Found, Source, Units};

use super::plan::Wanted;
use super::view::{Node, View};

/// What makes the generation of a page's units, beside the page itself (`semantic_index.parent_generation`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Generation {
    schema: String,
    language_registry_hash: String,
    relation_registry_hash: String,
}

/// Holds the text of each page for as long as its units are in use, at a place that never moves.
#[derive(Default)]
pub struct Texts(OnceCell<Box<(Text, Texts)>>);

pub struct Text {
    path: String,
    sha256: String,
    body: String,
}

impl Texts {
    fn keep(&self, text: Text) -> &Text {
        let mut at = self;
        while let Some(held) = at.0.get() {
            at = &held.1;
        }
        &at.0.get_or_init(|| Box::new((text, Texts::default()))).0
    }
}

/// Drops the chain one by one: a long one would else use one frame of the stack for each text.
impl Drop for Texts {
    fn drop(&mut self) {
        let mut next = self.0.take();
        while let Some(mut held) = next {
            next = held.1 .0.take();
        }
    }
}

/// A page with its units.
pub struct Parent<'a> {
    pub units: Units<'a>,
    /// Each unit as `SemanticUnit.to_dict` writes it.
    pub shown: Vec<J>,
    pub sha256: String,
    /// The page's reference in the spelling that a reply shows, or that of its path when it has none.
    pub reference: String,
    /// The generation that each stored row of its units must have.
    pub generation: String,
    by_key: HashMap<String, usize>,
}

impl<'a> Parent<'a> {
    pub fn read(
        reader: &Reader, pages: &Pages, texts: &'a Texts, vocabulary: &'a units::Vocabulary, generation: &Generation,
        path: &str,
    ) -> Result<Parent<'a>, Reason> {
        // The manifest of a collection is a file with rules of its own.
        if pages.in_layer(path)? {
            return Err(Reason::PageUnported);
        }
        let (body, revision) = pages.body(path)?;
        let text = texts.keep(Text { path: path.to_owned(), sha256: pages.version(path)?, body });
        let known = graphed(reader, path, &text.sha256)?;
        let reference = known.as_deref().map_or_else(|| units::vault_ref(path), emitted);
        let source =
            Source { path: &text.path, sha256: &text.sha256, revision, body: &text.body, parent: reference.clone() };
        let units = Units::read(reader, vocabulary, source)?;
        let shown = units.units.iter().map(|unit| unit.whole(&units)).collect::<Result<Vec<_>, _>>()?;
        let by_key = units.units.iter().enumerate().map(|(at, unit)| (unit.unit.key.clone(), at)).collect();
        let image = J::obj([
            ("identity", known.map_or_else(|| J::Str(format!("path:{path}")), J::Str)),
            ("language_registry_hash", J::str(&generation.language_registry_hash)),
            ("parent_source_hash", J::str(&text.sha256)),
            ("parser_version", J::Int(reader.state.parser_version())),
            ("relation_registry_hash", J::str(&generation.relation_registry_hash)),
            ("schema", J::str(&generation.schema)),
        ]);
        Ok(Parent {
            units,
            shown,
            sha256: text.sha256.clone(),
            reference,
            generation: sha256::hex_digest(image.canonical().as_bytes()),
            by_key,
        })
    }

    /// The unit at this occurrence, unless the vocabulary makes none of it.
    pub fn unit(&self, occurrence: &str) -> Option<&J> {
        self.by_key.get(occurrence).map(|at| &self.shown[*at])
    }

    /// The node of the unit that a fragment names, or why it names none (`SelectedStructure.resolve_fragment`).
    pub fn fragment(&self, path: &str, fragment: &str) -> Result<String, &'static str> {
        let bare = fragment.strip_prefix('#').unwrap_or(fragment);
        let block = bare.strip_prefix('^');
        let found = match block.and_then(|name| self.units.addresses.blocks.get(name)).map(Vec::as_slice) {
            Some([at]) => Found::Unit(*at),
            Some(_) => Found::Several,
            None => self.units.found(&format!("{}#{}", self.reference, quoted(block.unwrap_or(bare)))),
        };
        match found {
            Found::Unit(at) => Ok(node_key(path, &self.units.units[at].unit.key, text(&self.shown[at], "form"))),
            Found::Several => Err("ambiguous"),
            Found::Gone(_) => Err("stale"),
            Found::Nothing => Err("missing"),
        }
    }

    /// Whether a stored row has the page, the parser and the generation of the units (`validate_parent_snapshot`).
    pub fn stamped(&self, reader: &Reader, metadata: &[(String, J)]) -> bool {
        let of = |name: &str| metadata.iter().find(|(key, _)| key == name).map(|(_, value)| value);
        of("parent_generation") == Some(&J::str(&self.generation))
            && of("parent_source_hash") == Some(&J::str(&self.sha256))
            && of("parser_version") == Some(&J::Int(reader.state.parser_version()))
    }
}

/// The reference of a page in the graph, as the store spells it, or none where the page has none. A page of which the
/// graph holds another version refuses.
fn graphed(reader: &Reader, path: &str, sha256: &str) -> Result<Option<String>, Reason> {
    let known: Option<Option<String>> = reader
        .conn
        .prepare_cached(
            "SELECT json_extract(metadata, '$.structural.parent_ref') FROM graph_nodes WHERE node_key = 'file:' || ?1 \
             AND json_extract(metadata, '$.structural.structural_complete') = 1 \
             AND json_extract(metadata, '$.structural.parser_version') = ?2 \
             AND json_extract(metadata, '$.structural.parent_source_hash') = ?3",
        )
        .and_then(|mut rows| {
            rows.query_row(rusqlite::params![path, reader.state.parser_version(), sha256], |row| row.get(0)).optional()
        })
        .map_err(reader.fail(Reason::GraphBehind))?;
    Ok(known.ok_or(Reason::GraphBehind)?.as_deref().map(stored))
}

/// Where a walk starts.
pub enum From<'f> {
    /// The nodes of a page.
    Page(&'f str),
    /// The unit at an address, if it is one of those that the call asks for. A call that names a page too means that page.
    Unit { address: &'f str, page: Option<&'f str>, wanted: Option<&'f Wanted> },
    /// The units that the call asks for: of a page or of all, and those with a text in them.
    Units { page: Option<&'f str>, text: Option<&'f str>, wanted: &'f Wanted },
}

/// The nodes from which a walk starts, and what a reply says of them.
#[derive(Default)]
pub struct Start {
    pub seeds: Vec<(String, Rc<Node>)>,
    /// More units match than the reply may show.
    pub full: bool,
    /// Whether the address names a unit, and whether that is one that the call asks for.
    pub status: Option<&'static str>,
    pub filter: Option<&'static str>,
    /// Why the address names none on the page that it leads to.
    pub drift: Option<&'static str>,
    /// The pages that the reply tells of beside those of the seeds.
    pub pages: Vec<String>,
}

impl Start {
    /// `most` is how many units a reply may show.
    pub fn read(view: &View, from: &From, most: usize) -> Result<Start, Reason> {
        match from {
            From::Page(path) => Ok(Start { seeds: view.seeds(path)?, ..Start::default() }),
            From::Unit { address, page, wanted } => Start::unit(view, address, *page, *wanted),
            From::Units { page, text, wanted } => {
                let mut start = Start::default();
                view.units(*page, *text, &mut |key, node| {
                    if !takes(wanted, &node) {
                        return true;
                    }
                    if start.seeds.len() == most {
                        start.full = true;
                        start.pages.push(node.path.clone());
                        return false;
                    }
                    start.seeds.push((key, node));
                    true
                })?;
                Ok(start)
            }
        }
    }

    /// `_current_unit_status`, and what `graph_context` makes of it.
    fn unit(view: &View, address: &str, page: Option<&str>, wanted: Option<&Wanted>) -> Result<Start, Reason> {
        let asked = stored(address);
        let mut start = Start { status: Some("missing"), ..Start::default() };
        let Some((parent, _)) = asked.rsplit_once('#').filter(|(parent, _)| !parent.is_empty()) else { return Ok(start) };
        // An address that a unit had before leads on by bindings that the port does not read.
        if view.has("store_unit_aliases")? && view.any("SELECT 1 FROM store_unit_aliases WHERE old_ref = ?", &asked)? {
            return Err(Reason::NameUnresolved);
        }
        let path = match view.paths("SELECT path FROM graph_parent_refs WHERE parent_ref = ? ORDER BY path", parent)?.as_slice() {
            [] => return Ok(start),
            [path] => path.clone(),
            // Python proves which of the pages has the reference in truth.
            _ => return Err(Reason::NameUnresolved),
        };
        if !view.pages.speaks(&path)? {
            return Err(Reason::Replaced);
        }
        let held = view.parent(&path)?.ok_or(Reason::PageUnported)?;
        if stored(&held.reference) != parent {
            return Err(Reason::GraphBehind);
        }
        let mut indexed = Vec::new();
        for (at, unit) in held.shown.iter().enumerate() {
            if matches!(unit.get("unit_ref"), Some(J::Str(reference)) if stored(reference) == asked) {
                let key = node_key(&path, &held.units.units[at].unit.key, text(unit, "form"));
                indexed.extend(view.node(&key)?.map(|node| (key, node)));
            }
        }
        start.pages.push(path.clone());
        if !matches!(held.units.found(&asked), Found::Unit(_)) {
            start.drift = Some("missing_current_unit");
            if !indexed.is_empty() {
                start.status = Some("stale");
            }
            return Ok(start);
        }
        if page.is_some_and(|page| page != path) {
            // Python fails the call.
            return Err(Reason::NameUnresolved);
        }
        if indexed.is_empty() {
            (start.status, start.drift) = (Some("stale"), Some("missing_graph_row"));
            return Ok(start);
        }
        start.status = Some("found");
        if let Some(wanted) = wanted {
            indexed.retain(|(_, node)| takes(wanted, node));
            start.filter = Some(if indexed.is_empty() { "excluded" } else { "matched" });
        }
        start.seeds = indexed;
        Ok(start)
    }
}

/// `epistemic_graph._plan_matches`.
fn takes(wanted: &Wanted, node: &Node) -> bool {
    let of = |name: &str| node.metadata.iter().find(|(key, _)| key == name).map(|(_, value)| value);
    let categories = match (of("categories"), of("category")) {
        (Some(J::Arr(categories)), _) => categories.as_slice(),
        (_, Some(category)) => std::slice::from_ref(category),
        _ => &[],
    };
    let categories = categories.iter().map(|category| if let J::Str(category) = category { category.as_str() } else { "" });
    wanted.takes(categories, &node.kind)
}

/// A text of a unit's fields.
pub fn text<'j>(unit: &'j J, name: &str) -> &'j str {
    match unit.get(name) {
        Some(J::Str(text)) => text,
        _ => "",
    }
}

/// `epistemic_graph._candidate_key`.
fn node_key(path: &str, occurrence: &str, form: &str) -> String {
    let hash = sha256::hex_digest(format!("{path}\n{occurrence}").as_bytes());
    format!("{}:{}", if form == "rich" { "block" } else { "unit" }, &hash[..16])
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a text that moves when another one comes, and a chain whose end uses up the stack.
    #[test]
    fn a_text_stays_while_others_come() {
        let texts = Texts::default();
        let text = |at: usize| Text { path: at.to_string(), sha256: String::new(), body: at.to_string() };
        let first = texts.keep(text(0));
        let place = first.body.as_ptr();
        for at in 1..3000 {
            assert_eq!(texts.keep(text(at)).path, at.to_string());
        }
        assert_eq!((first.body.as_str(), first.body.as_ptr()), ("0", place));
        drop(texts);
    }
}
