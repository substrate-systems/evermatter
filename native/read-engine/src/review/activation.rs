//! How far the pages of the vault are connected (`activation.scan`): what each page links and relates, the pages that
//! lack it, and nine counters over them all.

use std::collections::{BTreeSet, HashMap, HashSet};

use regex::Regex;
use serde::Deserialize;
use serde_json::Value;

use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Reply, Request};
use crate::recall::{body_links, without_code};
use crate::search::units::{self, Form, Unit};
use crate::store::Window;
use crate::yaml::Y;

use super::backlog::{text, Page};
use super::decisions;
use super::queue::{self, Checked, Finding, Found};
use super::request::Args;

/// `activation._WIKILINK_RE`.
const LINK: &str = r"\[\[([^\]|\n]+)(?:\|[^\]\n]+)?\]\]";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The types of the pages that the scan measures, and the lifecycle class of one that counts.
    types: HashSet<String>,
    pub(super) live: String,
    listings: HashSet<String>,
    suffixes: Vec<String>,
    tags: Vec<String>,
    append_only: HashSet<String>,
    /// Each field of the front matter that states a relation, the relation, and whether it is no more than a link.
    fields: Vec<(String, String, bool)>,
    /// The relations that name what a page rests on.
    sources: HashSet<String>,
    /// The kinds of unit that assert something, and the spellings of the categories that make any unit do so.
    asserting: HashSet<String>,
    asserting_labels: Vec<String>,
}

pub type Admitted = queue::Admitted<Rules>;

pub fn admit(request: &Request, args: &Args) -> Result<Admitted, Reason> {
    queue::admit(request, args, "activation")
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    queue::serve(request, admitted, window, scan)
}

/// The nine counters, in the order of the reply.
#[derive(Default)]
pub(super) struct Coverage {
    pub(super) eligible: i64,
    pub(super) connected: i64,
    pub(super) typed: i64,
    pub(super) generic: i64,
    pub(super) disconnected: i64,
    pub(super) candidates: i64,
    pub(super) provenance: i64,
    pub(super) unregistered: i64,
}

impl Coverage {
    pub(super) fn shown(&self) -> J {
        J::obj([
            ("eligible_pages", J::Int(self.eligible)),
            ("connected_pages", J::Int(self.connected)),
            ("typed_relation_pages", J::Int(self.typed)),
            ("generic_only_pages", J::Int(self.generic)),
            ("disconnected_pages", J::Int(self.disconnected)),
            ("provenance_candidate_pages", J::Int(self.candidates)),
            ("provenance_linked_pages", J::Int(self.provenance)),
            ("unregistered_relation_observations", J::Int(self.unregistered)),
            // Only a vault whose pages select their own definitions has such pages, and it goes back.
            ("definitions_unavailable_pages", J::Int(0)),
        ])
    }
}

/// The four findings of a page (`ACTIVATION_CATEGORIES`), in their order of preference.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
enum Debt {
    Unregistered,
    Provenance,
    Typed,
    Relation,
}

/// `activation.measure_document`.
pub(super) struct Measure {
    pub(super) typed: i64,
    pub(super) body: i64,
    pub(super) front: i64,
    pub(super) assertions: i64,
    pub(super) provenance: i64,
    pub(super) connected: bool,
    /// Each label that no registry has, with where it stands.
    pub(super) unregistered: Vec<(String, String)>,
}

fn scan(checked: &Checked<Rules>) -> Result<Found, Reason> {
    let mut coverage = Coverage::default();
    let mut found: Vec<(Debt, Finding)> = Vec::new();
    let mut beside = BTreeSet::new();
    // A page that holds a part of a Source is no page of the measured types. One that says it is goes back.
    for part in &checked.corpus.parts {
        if eligible(checked, part)? {
            return Err(Reason::PageUnported);
        }
    }
    for page in &checked.corpus.pages {
        checked.loader.control.stop_reason().map_or(Ok(()), Err)?;
        if !eligible(checked, page)? {
            continue;
        }
        // Such a page selects the registries that its relations are read by, and Python measures none where it has none.
        if page.front.contains_key("registry_scope") {
            return Err(Reason::PageUnported);
        }
        let text = text(checked.loader, page)?;
        if checked.loader.silent(&page.path, &text)? {
            continue;
        }
        let front = decisions::front_of(text.front.as_deref())?;
        let measure = measure(checked, page, &front, &text.body)?;
        coverage.eligible += 1;
        beside.insert(page.path.clone());
        let meta = [
            ("signal_version", J::Str(decisions::page_version(&front, &text.body))),
            ("typed_relations", J::Int(measure.typed)),
            ("body_wikilinks", J::Int(measure.body)),
            ("frontmatter_links", J::Int(measure.front)),
            ("assertion_blocks", J::Int(measure.assertions)),
            ("provenance_relations", J::Int(measure.provenance)),
        ];
        let mut owes = |debt: Debt| found.push((debt, finding(debt, &page.path, &meta, &measure.unregistered)));
        if measure.connected {
            coverage.connected += 1;
        } else {
            coverage.disconnected += 1;
            owes(Debt::Relation);
        }
        if measure.typed > 0 {
            coverage.typed += 1;
        } else if measure.connected {
            coverage.generic += 1;
            owes(Debt::Typed);
        }
        if measure.assertions > 0 {
            coverage.candidates += 1;
            if measure.provenance > 0 {
                coverage.provenance += 1;
            } else {
                owes(Debt::Provenance);
            }
        }
        if !measure.unregistered.is_empty() {
            coverage.unregistered += measure.unregistered.len() as i64;
            owes(Debt::Unregistered);
        }
    }
    found.sort_by(|a, b| (a.0, &a.1.path).cmp(&(b.0, &b.1.path)));
    Ok(Found { findings: found.into_iter().map(|(_, finding)| finding).collect(), beside, coverage: Some(coverage.shown()), ..Found::default() })
}

/// `is_eligible_governed_page`.
pub(super) fn eligible(checked: &Checked<Rules>, page: &Page) -> Result<bool, Reason> {
    let rules = checked.rules;
    if !page.typed(&rules.types)? || checked.page_rules.class_of(page)? != rules.live {
        return Ok(false);
    }
    let below = page.path.strip_prefix(&checked.loader.reader.state.vault.managed_prefix).unwrap_or(&page.path);
    let folded = |text: &str| fold::casefold(text).ok_or(Reason::NameUnresolved);
    let name = below.rsplit('/').next().unwrap_or(below);
    if rules.listings.contains(&folded(name)?) || rules.append_only.contains(&folded(below.split('/').next().unwrap_or_default())?) {
        return Ok(false);
    }
    let stem = name.strip_suffix(".md").unwrap_or(name).to_lowercase();
    let broad = |tag: &Value| {
        let Some(tag) = tag.as_str() else { return false };
        rules.tags.iter().any(|known| tag.to_lowercase().trim_matches(fold::is_space).trim_start_matches('#') == known)
    };
    let tagged = page.front.get("tags").and_then(Value::as_array).is_some_and(|tags| tags.iter().any(broad));
    Ok(!tagged && !rules.suffixes.iter().any(|suffix| stem.ends_with(suffix.as_str())))
}

/// The parts of a page's stored reading that a unit does not carry.
#[derive(Deserialize)]
struct Stored {
    structure: Structure,
}

#[derive(Deserialize)]
pub(super) struct Structure {
    rich: Vec<Section>,
    notes: Vec<Relation>,
}

#[derive(Deserialize)]
struct Section {
    key: String,
    relations: Vec<Relation>,
}

/// A relation as the page writes it: of the page itself, or in the rows of a unit.
#[derive(Deserialize)]
struct Relation {
    raw_kind: Option<String>,
    kind: String,
    target: String,
    raw: String,
    line: i64,
    has_colon: bool,
    #[serde(default)]
    canonical: bool,
}

pub(super) fn measure(checked: &Checked<Rules>, page: &Page, front: &Y, body: &str) -> Result<Measure, Reason> {
    let (rules, relations) = (checked.rules, &checked.search.graph);
    let (units, stored) = structure(checked, page)?;
    let mut registered: Vec<String> = Vec::new();
    let mut unregistered: Vec<(String, String)> = Vec::new();
    let mut authored = 0;
    for note in stored.notes {
        // `interpret_markdown_relations`: a relation of an old spelling counts when it is registered or has its colon.
        let known = relations.relations.contains_key(&note.kind) || relations.aliases.contains_key(&note.kind);
        let written = note.raw_kind.as_ref().is_some_and(|raw| !note.canonical || *raw == note.kind);
        if !written || note.target.is_empty() || !(known || note.canonical || note.has_colon) {
            continue;
        }
        authored += 1;
        match relations.meaning(&note.kind)? {
            Some(relation) => registered.push(relation),
            None => unregistered.push((note.kind, format!("line-{}", note.line))),
        }
    }
    let mut rows: HashMap<String, Vec<Relation>> =
        stored.rich.into_iter().map(|section| (section.key, section.relations)).collect();
    let mut assertions = 0;
    for unit in units.iter().filter(|unit| unit.form == Form::Rich) {
        assertions += i64::from(asserts(rules, unit)?);
        for relation in rows.remove(&unit.key).ok_or(Reason::PageUnported)? {
            if !relation.has_colon || relation.target.is_empty() {
                continue;
            }
            authored += 1;
            let raw = relation.raw.split(':').next().unwrap_or_default().trim_matches(fold::is_space);
            match relations.meaning(raw)? {
                Some(relation) => registered.push(relation),
                None => {
                    let anchor = unit.anchor.clone().unwrap_or_else(|| format!("line-{}", relation.line));
                    unregistered.push((label(raw)?, anchor));
                }
            }
        }
    }
    let mut linked = 0;
    for (field, relation, plain) in &rules.fields {
        let count = links(front.get(field))?;
        linked += count;
        if !plain {
            registered.extend((0..count).map(|_| relation.clone()));
        }
    }
    let mut seen = HashSet::new();
    unregistered.retain(|observed| seen.insert(observed.clone()));
    let body = body_links(&without_code(body)).count() as i64;
    Ok(Measure {
        typed: registered.len() as i64,
        body,
        front: linked,
        assertions,
        provenance: registered.iter().filter(|relation| rules.sources.contains(*relation)).count() as i64,
        connected: body > 0 || linked > 0 || authored > 0,
        unregistered,
    })
}

/// The units of a page and its stored relations, from a reading of the text that the store holds now.
pub(super) fn structure(checked: &Checked<Rules>, page: &Page) -> Result<(Vec<Unit>, Structure), Reason> {
    let reader = checked.loader.reader;
    let (text, sha256): (Option<String>, String) = reader
        .conn
        .prepare_cached("SELECT p.structure_json, s.sha256 FROM pages p JOIN store_pages s ON s.path = p.path WHERE p.path = ?")
        .and_then(|mut found| rusqlite::OptionalExtension::optional(found.query_row([&page.path], |row| Ok((row.get(0)?, row.get(1)?)))))
        .map_err(reader.fail(Reason::StoreError))?
        // Python reads the body of a page that the store does not own.
        .ok_or(Reason::PageUnported)?;
    let text = text.ok_or(Reason::UnitsBehind)?;
    let read = units::of_text(&text, checked.search.units(), reader.parser_version())?.ok_or(Reason::UnitsBehind)?;
    if read.source.as_ref() != Some(&sha256) {
        return Err(Reason::UnitsBehind);
    }
    let stored: Stored = serde_json::from_str(&text).map_err(|_| Reason::PageUnported)?;
    Ok((read.units, stored.structure))
}

/// `SemanticLanguageRegistry.unit_has(unit, "assertion")`. A unit whose category could decide it goes back.
fn asserts(rules: &Rules, unit: &Unit) -> Result<bool, Reason> {
    if unit.kind.as_ref().is_some_and(|kind| rules.asserting.contains(kind)) {
        return Ok(true);
    }
    if rules.asserting_labels.is_empty() {
        return Ok(false);
    }
    let named = match unit.rows.get("category") {
        None | Some(Value::Null) => units::label(&unit.title)?,
        Some(Value::String(category)) => units::label(category)?,
        Some(_) => return Err(Reason::PageUnported),
    };
    if rules.asserting_labels.iter().any(|label| named.contains(label.as_str())) { Err(Reason::PageUnported) } else { Ok(false) }
}

/// `normalize_relation`, for a label of ASCII words. One in another shape goes back.
fn label(raw: &str) -> Result<String, Reason> {
    let raw = raw.to_ascii_lowercase();
    let words: Vec<&str> = raw.split([' ', '-']).collect();
    let plain = |word: &&str| !word.is_empty() && word.bytes().all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'.'));
    if words.iter().all(plain) { Ok(words.join("_")) } else { Err(Reason::PageUnported) }
}

/// `_frontmatter_links`: how many links a value has. A text without one counts as a link itself.
fn links(value: Option<&Y>) -> Result<i64, Reason> {
    match value {
        Some(Y::Str(text)) => {
            static LINKS: std::sync::OnceLock<Option<Regex>> = std::sync::OnceLock::new();
            let link = LINKS.get_or_init(|| Regex::new(LINK).ok()).as_ref().ok_or(Reason::BadFrame)?;
            let count = link.find_iter(text).count() as i64;
            Ok(if count == 0 { i64::from(!text.trim_matches(fold::is_space).is_empty()) } else { count })
        }
        Some(Y::Seq(items)) => items.iter().map(|item| links(Some(item))).sum(),
        Some(Y::Map(entries)) => entries.iter().map(|(_, value)| links(Some(value))).sum(),
        _ => Ok(0),
    }
}

/// The finding of one debt, in Python's words.
fn finding(debt: Debt, path: &str, meta: &[(&str, J)], unregistered: &[(String, String)]) -> Finding {
    let action = |tool: &str, args: &[(&'static str, &str)]| {
        J::obj([("tool", J::str(tool)), ("args", J::obj(args.iter().map(|(key, value)| (*key, J::str(*value)))))])
    };
    let connect = |operation: &str| action("connect_memory", &[("operation", operation), ("path", path)]);
    let read = || action("read_memory", &[("identifier", path)]);
    let mut severity = "info";
    let mut meta: Vec<(String, J)> = meta.iter().map(|(key, value)| ((*key).to_owned(), value.clone())).collect();
    let (category, detail, next) = match debt {
        Debt::Relation => (
            "relation_debt",
            "Active compiled page has no explicit outbound graph connection.".to_owned(),
            vec![connect("suggest-links"), connect("suggest-relations")],
        ),
        Debt::Typed => (
            "typed_relation_debt",
            "Page has generic connections but no registered typed semantic relation.".to_owned(),
            vec![connect("suggest-relations"), read()],
        ),
        Debt::Provenance => (
            "provenance_debt",
            "Page has assertion-bearing semantic blocks but no explicit page-level provenance; page-level provenance would \
             not by itself establish support for every block."
                .to_owned(),
            vec![read(), connect("suggest-relations")],
        ),
        Debt::Unregistered => {
            severity = "warn";
            let row = |(label, anchor): &(String, String)| J::obj([("label", J::str(label)), ("anchor", J::str(anchor))]);
            meta.push(("unregistered".to_owned(), J::Arr(unregistered.iter().map(row).collect())));
            let labels: BTreeSet<&String> = unregistered.iter().map(|(label, _)| label).collect();
            // A label is made of letters, digits and marks that `repr` writes as they are.
            let labels = labels.into_iter().map(|label| format!("'{label}'")).collect::<Vec<_>>().join(", ");
            (
                "unregistered_relation",
                format!("Page uses relation vocabulary not governed by the loaded registry: [{labels}]."),
                vec![action("schema_memory", &[("operation", "infer"), ("subject", "relations")]), read()],
            )
        }
    };
    meta.push(("next_actions".to_owned(), J::Arr(next)));
    let [category, severity, path] = [category, severity, path].map(str::to_owned);
    Finding { category, severity, path, paths: Vec::new(), detail, meta }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_label_is_normalised_or_goes_back() {
        assert_eq!(label("Moors-to the").as_deref(), Ok("moors_to_the"));
        for odd in ["a  b", "-a", "caf\u{e9}", "it's", ""] {
            assert_eq!(label(odd), Err(Reason::PageUnported), "{odd}");
        }
    }

    #[test]
    fn a_text_without_a_link_counts_as_one() {
        let count = |text: &str| links(Some(&crate::yaml::parse(&format!("a: {text}")).unwrap().get("a").cloned().unwrap()));
        for (text, links) in [("'[[a]] [[b|c]]'", 2), ("plain", 1), ("' '", 0), ("[x, ['[[y]]', 3], {z: w}]", 3), ("'[[a|]]'", 1), ("2026-01-01", 0)] {
            assert_eq!(count(text), Ok(links), "{text}");
        }
    }
}
