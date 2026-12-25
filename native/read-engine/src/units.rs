//! The units of a page (`read_page` with `part: units`, `observe_memory.page_units`) and one unit of it
//! (`options.unit_ref`, `semantic_unit_read.read_semantic_unit`).
//!
//! The parser stored where each unit could be and what its author wrote there. The vault's vocabulary says which of
//! those places are units, and of what kind (`semantic_units.interpret_structural_summary`). Each unit is then proved
//! against the page's own text, as `semantic_units.materialize_structural_unit` proves it: the hash of its lines, and
//! the signature of everything that its author wrote. A unit that fails the proof refuses the read.

use std::collections::{BTreeMap, HashMap, HashSet};

use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::calendar;
use crate::fold::{self, is_space};
use crate::json::J;
use crate::links::{quoted, stored, SCHEMES};
use crate::protocol::{Reason, Record};
use crate::read::{self, Reader};
use crate::sha256;
use crate::silence::Silence;
use crate::yaml::Y;

/// What the worker's registries say about units (`read_engine_unit_state.state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Vocabulary {
    /// The form of the stored occurrences (`semantic_units.STRUCTURAL_FORMAT`).
    format: i64,
    /// The kind of unit that each heading opens, by the heading's folded text.
    headings: HashMap<String, String>,
    /// Headings that open one only on pages of some projects or types.
    scoped: HashSet<String>,
    /// Headings up to this level never open a unit.
    pub(crate) title_level: i64,
    /// The kind of an observation in one line.
    pub(crate) compact_kind: String,
    /// The category that each label of one names.
    categories: HashMap<String, String>,
    /// Labels that name one only on pages of some projects or types.
    scoped_categories: HashSet<String>,
    pub(crate) max_categories: usize,
    pub(crate) replaces: Replaces,
    /// The relations that the vault knows, as the store keeps them.
    relations: HashSet<String>,
    precisions: HashMap<String, Precision>,
    /// The precision of a date that states none.
    pub(crate) precision: String,
    /// The governed rows, in the order in which a unit shows them.
    rows: Vec<String>,
    belief_rows: Vec<String>,
    /// The key that each folded spelling names, for the rows that hold a label.
    labels: HashMap<String, HashMap<String, String>>,
    /// The kinds of unit that have each trait.
    kinds: HashMap<String, HashSet<String>>,
    /// The characters of the page that go with one unit (`semantic_unit_read.PARENT_CONTEXT_MAX_CHARS`).
    context: usize,
    /// The lifecycle class of each spelling of a page's status. None while the vault's own have a fault.
    statuses: Option<HashMap<String, String>>,
}

/// The relations by which a unit replaces another.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Replaces {
    /// As an author spells one.
    pub(crate) labels: HashSet<String>,
    /// As the store keeps one.
    keys: Vec<String>,
}

/// How much of a date is known (`date_precision.Precision`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Precision {
    #[serde(rename = "grain")]
    _grain: String,
    #[serde(rename = "bound")]
    _bound: String,
    /// The date rows that accept it.
    applies_to: HashSet<String>,
}

impl Vocabulary {
    /// The kind of the unit that a heading opens, if it opens one.
    pub(crate) fn kind(&self, title: &str) -> Result<Option<&String>, Reason> {
        let key = label(title)?;
        if self.scoped.contains(&key) {
            return Err(Reason::PageUnported);
        }
        Ok(self.headings.get(&key))
    }

    /// The category that a label names, or none for a label that the vault does not know.
    fn category(&self, key: &str) -> Result<Option<&String>, Reason> {
        if self.scoped_categories.contains(key) {
            return Err(Reason::PageUnported);
        }
        Ok(self.categories.get(key))
    }

    pub(crate) fn has(&self, kind: &str, wanted: &str) -> bool {
        self.kinds.get(wanted).is_some_and(|kinds| kinds.contains(kind))
    }

    /// `SemanticLanguageRegistry.resolve_label`.
    fn key_of(&self, row: &str, written: &str) -> Result<Option<String>, Reason> {
        let known = self.labels.get(row).ok_or(Reason::RegistrySkew)?;
        let folded = fold::label_key(written.trim_matches(is_space)).ok_or(Reason::PageUnported)?;
        Ok(known.get(&folded).cloned())
    }

    /// Whether a page with this status is a superseded one (`lifecycle_statuses.Basis.classify`).
    fn superseded(&self, status: Option<&Y>) -> Result<bool, Reason> {
        Ok(status_class(self.statuses.as_ref(), status)? == Some("superseded"))
    }
}

/// The lifecycle class that a registry gives a status. None for a page without one and for a status that no registry has.
pub(crate) fn status_class<'a>(
    known: Option<&'a HashMap<String, String>>, status: Option<&Y>,
) -> Result<Option<&'a str>, Reason> {
    let Some(Y::Str(status)) = status else { return Ok(None) };
    let folded = fold::casefold(status.trim_matches(is_space)).ok_or(Reason::PageUnported)?;
    // `registry.token`.
    let parts: Vec<&str> =
        folded.split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit())).filter(|part| !part.is_empty()).collect();
    Ok(known.ok_or(Reason::RegistrySkew)?.get(&parts.join("-")).map(String::as_str))
}

/// `semantic_language_registry.normalize_label`. A label that folds here otherwise than in the worker refuses.
pub(crate) fn label(written: &str) -> Result<String, Reason> {
    let label = written.trim_matches(is_space).trim_end_matches(':').trim_matches(is_space);
    let folded = fold::label_key(label).ok_or(Reason::PageUnported)?;
    let parts: Vec<&str> =
        folded.split(|c: char| is_space(c) || c == '_' || c == '-').filter(|part| !part.is_empty()).collect();
    Ok(parts.join("_"))
}

/// The occurrences that a page's parser stored.
#[derive(Deserialize)]
struct Stored {
    structure: Structure,
    parent_source_hash: Option<String>,
    parser_version: Option<i64>,
    structural_complete: Option<bool>,
}

#[derive(Deserialize)]
struct Structure {
    format: i64,
    rich: Vec<Section>,
    compact: Vec<Line>,
}

/// A heading and its text.
#[derive(Deserialize)]
struct Section {
    key: String,
    title: String,
    level: i64,
    line: usize,
    end_line: usize,
    start_offset: usize,
    end_offset: usize,
    source_hash: String,
    metadata: BTreeMap<String, String>,
    #[serde(default)]
    relations: Vec<Relation>,
    #[serde(default)]
    block_names: Vec<String>,
    substantive_body: bool,
    identity: Option<Identity>,
}

/// An observation in one line.
#[derive(Deserialize)]
struct Line {
    key: String,
    category_raw: String,
    category_key: String,
    /// Set when it has more than one: each as written, with its key.
    categories: Option<Vec<(String, String)>>,
    anchor: Option<String>,
    line: usize,
    end_line: usize,
    start_offset: usize,
    end_offset: usize,
    source_hash: String,
    identity: Option<Identity>,
}

/// A relation that a unit names in its own rows.
#[derive(Debug, Deserialize)]
pub(crate) struct Relation {
    pub(crate) kind: String,
    pub(crate) target: String,
    raw: String,
    line: i64,
    has_colon: bool,
}

#[derive(Deserialize)]
struct Identity {
    signature: String,
    /// The unit's fingerprint as the first, the second, ... of the page's units that say the same.
    fingerprints: Vec<String>,
}

/// How a unit is written: `compact` sorts first, as its name does in Python.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) enum Form {
    Compact,
    Rich,
}

/// One unit, as the parser's rows and the vocabulary make it.
pub(crate) struct Unit {
    /// The key of its occurrence on the page.
    pub(crate) key: String,
    pub(crate) form: Form,
    pub(crate) kind: String,
    /// Its heading as written, with the heading's level. None for an observation in one line.
    pub(crate) heading: Option<(String, i64)>,
    /// The name that its author gave it.
    pub(crate) anchor: Option<String>,
    /// The names of blocks inside it.
    names: Vec<String>,
    first: usize,
    last: usize,
    rows: BTreeMap<String, String>,
    pub(crate) relations: Vec<Relation>,
    /// The categories of an observation in one line, each as written and with its key.
    categories: Vec<(String, String)>,
    /// What makes its address on the page (`semantic_units._bind_identities`): its fingerprint among the units that
    /// say the same.
    pub(crate) fingerprint: String,
    /// Which one of those it is. None for a unit with a name.
    occurrence: Option<usize>,
    /// Its first and last character in the page's text.
    pub(crate) span: (usize, usize),
    source_hash: String,
    signature: String,
}

/// A page's units in the order in which it writes them. Refuses when the store holds no whole reading of these bytes by
/// this parser.
fn of_page(reader: &Reader, vocabulary: &Vocabulary, path: &str, sha256: &str) -> Result<Vec<Unit>, Reason> {
    let text: Option<Option<String>> = reader
        .conn
        .prepare("SELECT structure_json FROM pages WHERE path = ?")
        .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
        .map_err(reader.fail(Reason::PageUnported))?;
    let text = text.flatten().ok_or(Reason::DerivationBehind)?;
    let stored: Stored = serde_json::from_str(&text).map_err(|_| Reason::PageUnported)?;
    if stored.structural_complete != Some(true)
        || stored.parser_version != Some(reader.state.parser_version())
        || stored.structure.format != vocabulary.format
        || stored.parent_source_hash.as_deref() != Some(sha256)
    {
        return Err(Reason::DerivationBehind);
    }
    emitted(stored.structure, vocabulary)
}

fn emitted(structure: Structure, vocabulary: &Vocabulary) -> Result<Vec<Unit>, Reason> {
    let mut units: Vec<(Unit, Vec<String>)> = Vec::new();
    let mut ranges = Vec::new();
    let mut within = 0;
    for section in structure.rich {
        // A section inside a unit is part of it, whatever its own heading says.
        if section.line <= within || section.level <= vocabulary.title_level {
            continue;
        }
        let Some(kind) = vocabulary.kind(&section.title)? else { continue };
        within = section.end_line;
        if !section.substantive_body {
            continue;
        }
        ranges.push((section.line, section.end_line));
        let identity = section.identity.ok_or(Reason::PageUnported)?;
        let unit = Unit {
            key: section.key,
            form: Form::Rich,
            kind: kind.clone(),
            heading: Some((section.title, section.level)),
            anchor: section.metadata.get("id").cloned(),
            names: section.block_names,
            first: section.line,
            last: section.end_line,
            rows: section.metadata,
            relations: section.relations,
            categories: Vec::new(),
            fingerprint: String::new(),
            occurrence: None,
            span: (section.start_offset, section.end_offset),
            source_hash: section.source_hash,
            signature: identity.signature,
        };
        units.push((unit, identity.fingerprints));
    }
    for line in structure.compact {
        // The ranges are in the page's order and none overlaps another.
        let before = ranges.partition_point(|(first, _)| *first <= line.line);
        if before > 0 && line.line <= ranges[before - 1].1 {
            continue;
        }
        let identity = line.identity.ok_or(Reason::PageUnported)?;
        let unit = Unit {
            key: line.key,
            form: Form::Compact,
            kind: vocabulary.compact_kind.clone(),
            heading: None,
            anchor: line.anchor,
            names: Vec::new(),
            first: line.line,
            last: line.end_line,
            rows: BTreeMap::new(),
            relations: Vec::new(),
            categories: line.categories.unwrap_or_else(|| vec![(line.category_raw, line.category_key)]),
            fingerprint: String::new(),
            occurrence: None,
            span: (line.start_offset, line.end_offset),
            source_hash: line.source_hash,
            signature: identity.signature,
        };
        units.push((unit, identity.fingerprints));
    }
    units.sort_by_key(|(unit, _)| (unit.span.0, unit.form));
    let mut same: HashMap<String, usize> = HashMap::new();
    let mut bound = Vec::with_capacity(units.len());
    for (mut unit, fingerprints) in units {
        // Python tells a unit without a name from one with an empty name in some readers and not in others.
        if unit.anchor.as_ref().is_some_and(String::is_empty) {
            return Err(Reason::PageUnported);
        }
        if unit.anchor.is_none() {
            let count = same.entry(unit.signature.clone()).or_default();
            *count += 1;
            unit.occurrence = Some(*count);
        }
        let place = unit.occurrence.unwrap_or(1) - 1;
        unit.fingerprint = fingerprints.into_iter().nth(place).ok_or(Reason::PageUnported)?;
        unit.relations.retain(|relation| relation.has_colon && !relation.target.is_empty());
        bound.push(unit);
    }
    Ok(bound)
}

/// The page whose units a read shows.
pub struct Source<'a> {
    pub path: &'a str,
    pub sha256: &'a str,
    pub revision: i64,
    pub body: &'a str,
    /// The page's reference, or that of its path when it has none.
    pub parent: String,
}

/// `context_refs.vault_ref` of a path in the characters that this port serves.
pub fn vault_ref(path: &str) -> String {
    format!("{}vault/{}", SCHEMES[1], path.split('/').map(quoted).collect::<Vec<_>>().join("/"))
}

/// A unit with its author's words.
pub(crate) struct Shown<'a> {
    pub(crate) unit: Unit,
    /// Its lines, as the page has them.
    text: &'a str,
    /// Where they start and end in the page's text, in bytes.
    bytes: (usize, usize),
    pub(crate) content: String,
    pub(crate) tags: Vec<String>,
    pub(crate) context: Option<String>,
    /// The key of its heading or of its kind, which its signature binds.
    kind_key: String,
    /// Each category as written and with its key.
    written: Vec<(String, String)>,
    /// What the vault makes of each category.
    pub(crate) categories: Vec<String>,
    /// Its address. None when another unit of the page has its name, or a unit of an earlier page had it.
    pub(crate) reference: Option<String>,
}

/// What the derivation stored of a unit's words (`semantic_units`).
struct Words {
    content: String,
    tags: Vec<String>,
    context: Option<String>,
    category: (String, String),
}

/// What a read shows of one unit: its fields, whether the unit was found and its page is current, and the pages that its
/// links lead to.
pub type One = (Vec<(String, J)>, bool, Vec<Record>);

/// A page's units, each proved against the page's text.
pub struct Units<'a> {
    source: Source<'a>,
    vocabulary: &'a Vocabulary,
    /// Where each line of the page's text ends, in bytes.
    breaks: Vec<usize>,
    pub(crate) units: Vec<Shown<'a>>,
    pub(crate) addresses: Addresses,
}

/// The units that each address and each name of a page gives. A page can hold thousands of units that name each other.
#[derive(Default)]
pub(crate) struct Addresses {
    /// By the address that a read shows, as stored.
    current: HashMap<String, Vec<usize>>,
    /// Those without a name by the address that an earlier release gave them: the fingerprint itself.
    earlier: HashMap<String, Vec<usize>>,
    /// By the address that the name makes, also when it is not the unit's own.
    named: HashMap<String, Vec<usize>>,
    /// By name and by the name of each block inside.
    pub(crate) blocks: HashMap<String, Vec<usize>>,
}

impl Addresses {
    fn of(units: &[Shown], parent: &str) -> Addresses {
        let parent = stored(parent);
        let mut all = Addresses::default();
        for (at, unit) in units.iter().enumerate() {
            let add = |of: &mut HashMap<String, Vec<usize>>, key: String| of.entry(key).or_default().push(at);
            if let Some(reference) = &unit.reference {
                add(&mut all.current, stored(reference));
            }
            let unit = &unit.unit;
            match &unit.anchor {
                Some(name) => add(&mut all.named, format!("{parent}#{}", quoted(name))),
                None => add(&mut all.earlier, format!("{parent}#unit-{}", unit.fingerprint)),
            }
            for name in unit.anchor.iter().chain(&unit.names).collect::<HashSet<_>>() {
                add(&mut all.blocks, name.clone());
            }
        }
        all
    }
}

impl<'a> Units<'a> {
    pub fn read(reader: &Reader, vocabulary: &'a Vocabulary, source: Source<'a>) -> Result<Units<'a>, Reason> {
        let units = of_page(reader, vocabulary, source.path, source.sha256)?;
        let mut words = words(reader, source.path)?;
        let breaks: Vec<usize> = source.body.match_indices('\n').map(|(at, _)| at).collect();
        let mut place = Place { body: source.body, chars: 0, byte: 0 };
        let addresses: Vec<String> = units
            .iter()
            .filter_map(|unit| Some(format!("{}#{}", source.parent, quoted(unit.anchor.as_ref()?))))
            .collect();
        let mut sharing: HashMap<&String, usize> = HashMap::new();
        addresses.iter().for_each(|address| *sharing.entry(address).or_default() += 1);
        let shadowed = shadowed(reader, source.path, &addresses)?;
        let mut shown: Vec<Shown> = Vec::with_capacity(units.len());
        for unit in units {
            reader.control.stop_reason().map_or(Ok(()), Err)?;
            let words = words.remove(&unit.key).ok_or(Reason::PageUnported)?;
            let start = place.byte_of(unit.span.0).ok_or(Reason::PageUnported)?;
            let end = Place { ..place }.byte_of(unit.span.1).filter(|end| *end > start).ok_or(Reason::PageUnported)?;
            let text = &source.body[start..end];
            let line = |byte: usize| breaks.partition_point(|at| *at < byte) + 1;
            if sha256::hex_digest(text.as_bytes()) != unit.source_hash || (line(start), line(end)) != (unit.first, unit.last) {
                return Err(Reason::PageUnported);
            }
            let kind_key = match &unit.heading {
                Some((title, _)) => label(title)?,
                None => unit.kind.clone(),
            };
            let written = written(&unit, &kind_key, words.category, vocabulary)?;
            let categories = resolved(&unit, &written, vocabulary)?;
            let reference = match &unit.anchor {
                Some(name) => {
                    let address = format!("{}#{}", source.parent, quoted(name));
                    (sharing[&address] == 1 && !shadowed.contains(&stored(&address))).then_some(address)
                }
                None => {
                    let image = format!("{}\0{}\0{}", unit.fingerprint, source.sha256, source.revision);
                    Some(format!("{}#unit-{}", source.parent, sha256::hex_digest(image.as_bytes())))
                }
            };
            let unit = Shown {
                unit, text, bytes: (start, end), content: words.content, tags: words.tags, context: words.context,
                kind_key, written, categories, reference,
            };
            if unit.signature()? != unit.unit.signature {
                return Err(Reason::PageUnported);
            }
            shown.push(unit);
        }
        let addresses = Addresses::of(&shown, &source.parent);
        if addresses.current.values().any(|sharing| sharing.len() > 1) {
            return Err(Reason::PageUnported);
        }
        Ok(Units { source, vocabulary, breaks, units: shown, addresses })
    }

    /// `observe_memory.page_units`. `show` makes the text that an agent reads of a unit's content.
    pub fn list(&self, reader: &Reader, mut show: impl FnMut(&str) -> Result<String, Reason>) -> Result<J, Reason> {
        let mut later: Vec<Vec<usize>> = vec![Vec::new(); self.units.len()];
        let mut earlier = later.clone();
        for (successor, target) in self.supersessions(reader)? {
            earlier[successor].push(target);
            later[target].push(successor);
        }
        let ids = |of: &[usize]| J::Arr(of.iter().filter_map(|at| self.units[*at].id()).map(J::Str).collect());
        let mut listed = Vec::new();
        for (at, unit) in self.units.iter().enumerate() {
            let (Some(id), Some(reference)) = (unit.id(), &unit.reference) else { continue };
            let mut fields = vec![
                ("id".to_owned(), J::Str(id)),
                ("unit_ref".to_owned(), J::str(reference)),
                ("category".to_owned(), J::str(&unit.categories[0])),
            ];
            fields.extend(unit.several_categories());
            fields.extend([
                ("text".to_owned(), J::Str(show(&unit.content)?)),
                ("as_of".to_owned(), optional(unit.date("as_of"))),
                ("supersedes".to_owned(), ids(&earlier[at])),
                ("superseded_by".to_owned(), ids(&later[at])),
            ]);
            listed.push(J::Obj(fields));
        }
        Ok(J::Arr(listed))
    }

    /// Each unit that replaces another one of the page, with that one: first those that a unit's own rows name, then
    /// those that the store holds (`working_set_currency.same_page_supersessions`). Only units with an address count.
    fn supersessions(&self, reader: &Reader) -> Result<Vec<(usize, usize)>, Reason> {
        let mut pairs = Vec::new();
        let mut known = HashSet::new();
        let mut add = |source: usize, target: usize| {
            let addressed = [source, target].iter().all(|at| self.units[*at].reference.is_some());
            if source != target && addressed && known.insert((source, target)) {
                pairs.push((source, target));
            }
        };
        for (at, unit) in self.units.iter().enumerate() {
            let replaced = unit.unit.relations.iter().filter(|relation| self.vocabulary.replaces.labels.contains(&relation.kind));
            for relation in replaced {
                if let Some(target) = self.target(relation.target.trim_matches(is_space))? {
                    add(at, target);
                }
            }
        }
        for (source, target) in stored_pairs(reader, self.source.path, &self.vocabulary.replaces.keys)? {
            if let (Found::Unit(source), Found::Unit(target)) = (self.found(&source), self.found(&target)) {
                add(source, target);
            }
        }
        Ok(pairs)
    }

    /// The unit of this page that an authored target names (`_target_fragment`, then `resolve_fragment`).
    fn target(&self, target: &str) -> Result<Option<usize>, Reason> {
        let inner = target.strip_prefix("[[").and_then(|inner| inner.strip_suffix("]]")).unwrap_or(target);
        let inner = inner.split('|').next().unwrap_or_default().trim_matches(is_space);
        let Some((page, fragment)) = inner.rsplit_once('#') else { return Ok(None) };
        let (page, fragment) = (page.trim_matches(is_space), fragment.trim_matches(is_space));
        if fragment.is_empty() || !self.names_page(page)? {
            return Ok(None);
        }
        let name = fragment.strip_prefix('^');
        if let Some(name) = name {
            if let Some(named) = self.addresses.blocks.get(name) {
                return Ok((named.len() == 1).then(|| named[0]));
            }
        }
        Ok(match self.found(&format!("{}#{}", self.source.parent, quoted(name.unwrap_or(fragment)))) {
            Found::Unit(at) => Some(at),
            _ => None,
        })
    }

    /// Whether the page part of a target is empty or names this page (`working_set_currency._page_names`).
    fn names_page(&self, page: &str) -> Result<bool, Reason> {
        const PATHS: &str = "vault/";
        let named = SCHEMES.iter().find_map(|scheme| {
            let (head, rest) = page.split_at_checked(scheme.len() + PATHS.len())?;
            head.eq_ignore_ascii_case(&format!("{scheme}{PATHS}")).then_some(rest)
        });
        let page = unquoted(named.unwrap_or(page)).ok_or(Reason::PageUnported)?;
        if page.is_empty() {
            return Ok(true);
        }
        let page = fold::casefold(&page).ok_or(Reason::PageUnported)?;
        let path = fold::casefold(self.source.path).ok_or(Reason::PageUnported)?;
        let stem = path.strip_suffix(".md").unwrap_or(&path);
        let leaf = stem.rsplit('/').next().unwrap_or(stem);
        let below = stem.split_once('/').map_or(stem, |(_, below)| below);
        Ok([path.as_str(), stem, leaf, below].contains(&page.as_str()))
    }

    /// `semantic_units._resolve_exact_unit`.
    pub(crate) fn found(&self, asked: &str) -> Found {
        let asked = stored(asked);
        let parent = stored(&self.source.parent);
        let one = |found: Option<&Vec<usize>>| match found?.as_slice() {
            [at] => Some(Found::Unit(*at)),
            _ => Some(Found::Several),
        };
        let all = &self.addresses;
        if let Some(found) = one(all.current.get(&asked)).or_else(|| one(all.earlier.get(&asked))) {
            return found;
        }
        if all.named.get(&asked).is_some_and(|sharing| sharing.len() > 1) {
            return Found::Several;
        }
        let hex = |text: &&str| text.len() == 64 && text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'));
        let gone = asked.rsplit_once('#').filter(|(of, _)| *of == parent).and_then(|(_, fragment)| fragment.strip_prefix("unit-"));
        gone.filter(hex).map_or(Found::Nothing, |fingerprint| Found::Gone(fingerprint.to_owned()))
    }

    /// `SemanticUnitReadResponse.as_dict`: the unit at an address, its page and the text around it.
    pub fn one(&self, reader: &Reader, asked: &str, frontmatter: &Y) -> Result<One, Reason> {
        let mut fields = vec![("unit_ref", J::str(asked)), ("parent", self.parent(frontmatter)?)];
        let mut records = Vec::new();
        let status = match self.found(asked) {
            Found::Unit(at) => {
                let unit = &self.units[at];
                fields.push(("unit", unit.whole(self)?));
                fields.push(("parent_context", self.around(unit)));
                fields.push(("actual_fingerprint", J::str(&unit.unit.fingerprint)));
                if self.vocabulary.superseded(frontmatter.get("status"))? {
                    "superseded"
                } else {
                    if let Some((links, pages)) = self.linked(reader, unit)? {
                        fields.push(("stored_relationships", links));
                        records = pages;
                    }
                    "found"
                }
            }
            Found::Several => "ambiguous",
            Found::Gone(fingerprint) => {
                fields.push(("expected_fingerprint", J::Str(fingerprint)));
                "stale"
            }
            Found::Nothing => "missing",
        };
        fields.insert(0, ("status", J::str(status)));
        Ok((fields.into_iter().map(|(name, value)| (name.to_owned(), value)).collect(), status == "found", records))
    }

    /// The first links that the store holds of a unit, as each read of that unit shows them
    /// (`commands._unasked_stored_relationships`), with the pages that all its links name, because the reply counts them.
    /// None for a unit that has no link to show. Where Python says that it could not check them, this refuses.
    fn linked(&self, reader: &Reader, unit: &Shown) -> Result<Option<(J, Vec<Record>)>, Reason> {
        if !reader.has_table("store_relationships")? {
            return Err(Reason::UnitLinks);
        }
        // A link hangs on the name of its unit, and on the reference of a page that has one.
        let Some(name) = &unit.unit.anchor else { return Ok(None) };
        let id: Option<String> = reader
            .conn
            .prepare("SELECT id FROM store_unit_ids WHERE parent_path = ? AND anchor = ? AND parent_ref = ?")
            .and_then(|mut rows| {
                rows.query_row([self.source.path, name.as_str(), stored(&self.source.parent).as_str()], |row| row.get(0))
                    .optional()
            })
            .map_err(reader.fail(Reason::StoreError))?;
        let Some(id) = id else { return Ok(None) };
        graphed(reader, self.source.path, self.source.sha256)?;
        let mut links = links_from(reader, &id)?;
        links.retain(|link| self.vocabulary.relations.contains(&link.kind));
        if links.is_empty() {
            return Ok(None);
        }
        let silence = Silence::read(reader)?;
        // Whether a unit that states its end is history yet depends on the worker's day.
        if unit.reference.is_none() || silence.covers(self.source.path) || unit.date("until").is_some() {
            return Err(Reason::UnitLinks);
        }
        let mut dates = Vec::new();
        if let Some(from) = unit.date("as_of") {
            let precision = unit.governed("as_of_precision", self.vocabulary)?;
            let precision = precision.unwrap_or_else(|| self.vocabulary.precision.clone());
            dates.extend([("as_of".to_owned(), J::Str(from)), ("as_of_precision".to_owned(), J::Str(precision))]);
        }
        let mut ends: HashMap<&str, Option<End>> = HashMap::new();
        let mut items = Vec::new();
        let mut records: Vec<Record> = Vec::new();
        let mut counted = HashSet::new();
        let (mut total, mut last) = (0, J::Null);
        for link in &links {
            reader.control.stop_reason().map_or(Ok(()), Err)?;
            let path = link.path.as_str();
            if !ends.contains_key(path) {
                ends.insert(path, end(reader, self.vocabulary, &silence, path)?);
            }
            let Some(end) = &ends[path] else { continue };
            // Another page stands at the path now, or no single unit has the name.
            if (link.parent.is_some() && link.parent != end.parent)
                || link.anchor.as_ref().is_some_and(|name| end.names.get(name) != Some(&1))
            {
                continue;
            }
            total += 1;
            if counted.insert(path) {
                let (unit, path) = (path.to_owned(), path.to_owned());
                records.push(Record { path, unit, revision: end.revision, fragment: String::new(), whole: false });
            }
            if total > SHOWN_LINKS {
                continue;
            }
            last = J::Arr(vec![J::str(&link.kind), J::str(&link.id)]);
            let mut item = vec![
                ("id".to_owned(), J::str(&link.id)),
                ("kind".to_owned(), J::str(&link.kind)),
                ("target_path".to_owned(), J::str(path)),
                ("target_anchor".to_owned(), optional(link.anchor.clone())),
            ];
            item.extend(dates.iter().cloned());
            items.push(J::Obj(item));
        }
        if total == 0 {
            return Ok(None);
        }
        let links = J::obj([
            ("status", J::str("available")),
            ("total", count(total)),
            ("next_after", if total > SHOWN_LINKS { last } else { J::Null }),
            ("items", J::Arr(items)),
        ]);
        Ok(Some((links, records)))
    }

    /// `semantic_unit_read._parent_citation`.
    fn parent(&self, frontmatter: &Y) -> Result<J, Reason> {
        let title = match frontmatter.get("title") {
            Some(Y::Str(title)) if !title.is_empty() => title,
            None | Some(Y::Null | Y::Str(_)) => self.source.path,
            Some(_) => return Err(Reason::PageUnported),
        };
        let updated = match frontmatter.get("updated") {
            // `datetime.isoformat` writes UTC as an offset.
            Some(Y::Time(at)) => at.strip_suffix('Z').map_or_else(|| at.clone(), |at| format!("{at}+00:00")),
            Some(updated) => python_str(updated)?.unwrap_or_default(),
            None => String::new(),
        };
        let superseded_by = match frontmatter.get("superseded_by") {
            None => Vec::new(),
            Some(Y::Seq(items)) => items.iter().map(python_str).collect::<Result<Vec<_>, _>>()?,
            Some(one) => vec![python_str(one)?],
        };
        let text = |name: &str| frontmatter.get(name).map_or(Ok(None), python_str).map(optional);
        Ok(J::obj([
            ("path", J::str(self.source.path)),
            ("ref", J::str(&self.source.parent)),
            ("title", J::str(title)),
            ("type", text("type")?),
            ("status", text("status")?),
            ("updated", J::Str(updated)),
            ("superseded_by", J::Arr(superseded_by.into_iter().flatten().map(J::Str).collect())),
            ("content_hash", J::str(self.source.sha256)),
            ("revision", J::Int(self.source.revision)),
        ]))
    }

    /// `semantic_unit_read._bounded_parent_context`.
    fn around(&self, unit: &Shown) -> J {
        let body = self.source.body;
        let (first, last) = unit.unit.span;
        let length = last + body[unit.bytes.1..].chars().count();
        let most = self.vocabulary.context;
        let (start, end) = if length <= most {
            (0, length)
        } else if last - first >= most {
            (first, length.min(first + most))
        } else {
            let rest = most - (last - first);
            let start = first.saturating_sub(rest / 2);
            let end = length.min(last + (rest - (first - start)));
            (if end - start < most { end.saturating_sub(most) } else { start }, end)
        };
        let markdown: String = body.chars().skip(start).take(end - start).collect();
        let before = body.chars().take(start).filter(|c| *c == '\n').count() + 1;
        let lines = markdown.matches('\n').count();
        J::obj([
            ("markdown", J::Str(markdown)),
            ("start_offset", count(start)),
            ("end_offset", count(end)),
            ("start_line", count(before)),
            ("end_line", count(before + lines)),
            ("truncated_before", J::Bool(start > 0)),
            ("truncated_after", J::Bool(end < length)),
        ])
    }
}

/// What an address names on the page.
pub(crate) enum Found {
    Unit(usize),
    /// Two units that share it.
    Several,
    /// A unit without a name that the page held once, by the fingerprint in the address.
    Gone(String),
    Nothing,
}

impl Shown<'_> {
    fn id(&self) -> Option<String> {
        self.reference.as_ref().map(|reference| crate::read::part_id(&stored(reference), &self.unit.fingerprint))
    }

    /// `semantic_units._semantic_unit_signature`: everything that the author wrote.
    fn signature(&self) -> Result<String, Reason> {
        let bare = |text: &str| J::str(text.trim_matches(is_space));
        let (raw, key) = &self.written[0];
        let raw = match self.unit.form {
            Form::Rich if !self.unit.rows.contains_key("category") => key.clone(),
            _ => fold::nfkc(raw.trim_matches(is_space)).ok_or(Reason::PageUnported)?,
        };
        let rows = self.unit.rows.iter().filter(|(name, _)| *name != "id");
        let relations = self.unit.relations.iter().map(|relation| {
            J::obj([("kind", J::str(&relation.kind)), ("target", bare(&relation.target)), ("raw", bare(&relation.raw))])
        });
        let mut signed = vec![
            ("form", J::str(self.form())),
            ("kind", J::str(&self.kind_key)),
            ("category_raw_nfkc", J::Str(raw)),
            ("category_key", J::str(key)),
            ("content", bare(&self.content)),
            ("tags", J::Arr(self.tags.iter().map(J::str).collect())),
            ("context", self.context.as_deref().map_or(J::Null, bare)),
            ("metadata", J::Obj(rows.map(|(name, value)| (name.clone(), bare(value))).collect())),
            ("relations", J::Arr(relations.collect())),
        ];
        if self.written.len() > 1 {
            signed.push(("categories", J::Arr(self.written.iter().map(|(_, key)| J::str(key)).collect())));
        }
        Ok(sha256::hex_digest(J::obj(signed).canonical().as_bytes()))
    }

    fn form(&self) -> &'static str {
        match self.unit.form {
            Form::Compact => "compact",
            Form::Rich => "rich",
        }
    }

    fn several_categories(&self) -> Option<(String, J)> {
        (self.categories.len() > 1)
            .then(|| ("categories".to_owned(), J::Arr(self.categories.iter().map(J::str).collect())))
    }

    /// A calendar date of the unit's own rows (`semantic_units.calendar_date`).
    fn date(&self, row: &str) -> Option<String> {
        self.unit.rows.get(row).and_then(|written| day(written.trim_matches(is_space))).map(str::to_owned)
    }

    /// `SemanticUnit.to_dict`.
    pub(crate) fn whole(&self, page: &Units) -> Result<J, Reason> {
        let unit = &self.unit;
        let (title, level, text) = match &unit.heading {
            Some((title, level)) => (J::str(title), J::Int(*level), J::str(&self.content)),
            None => (J::Null, J::Null, J::Null),
        };
        let column = |byte: usize| {
            let at = page.breaks.partition_point(|at| *at < byte);
            let line = if at == 0 { 0 } else { page.breaks[at - 1] + 1 };
            count(page.source.body[line..byte].chars().count() + 1)
        };
        let raw_kind = unit.heading.as_ref().map_or(&unit.kind, |(title, _)| title);
        let mut fields = vec![
            ("form".to_owned(), J::str(self.form())),
            ("kind".to_owned(), J::str(&unit.kind)),
            ("kind_raw".to_owned(), J::str(raw_kind)),
            ("kind_key".to_owned(), J::str(&self.kind_key)),
            ("category_raw".to_owned(), J::str(&self.written[0].0)),
            ("category_key".to_owned(), J::str(&self.written[0].1)),
            ("category".to_owned(), J::str(&self.categories[0])),
        ];
        fields.extend(self.several_categories());
        let relations = unit.relations.iter().map(|relation| {
            J::obj([
                ("kind", J::str(&relation.kind)),
                ("target", J::str(&relation.target)),
                ("raw", J::str(&relation.raw)),
                ("line", J::Int(relation.line)),
            ])
        });
        let span = J::obj([
            ("start_line", count(unit.first)),
            ("start_column", column(self.bytes.0)),
            ("end_line", count(unit.last)),
            ("end_column", column(self.bytes.1)),
            ("start_offset", count(unit.span.0)),
            ("end_offset", count(unit.span.1)),
            ("text", J::str(self.text)),
        ]);
        fields.extend([
            ("content".to_owned(), J::str(&self.content)),
            ("tags".to_owned(), J::Arr(self.tags.iter().map(J::str).collect())),
            ("context".to_owned(), optional(self.context.clone())),
            ("relations".to_owned(), J::Arr(relations.collect())),
            ("metadata".to_owned(), self.authored_rows()?),
            ("anchor".to_owned(), optional(unit.anchor.clone())),
            ("span".to_owned(), span),
            ("source_hash".to_owned(), J::str(&unit.source_hash)),
            ("title".to_owned(), title),
            ("level".to_owned(), level),
            ("line".to_owned(), count(unit.first)),
            ("end_line".to_owned(), count(unit.last)),
            ("body".to_owned(), text),
            ("parent_ref".to_owned(), J::str(&page.source.parent)),
            ("unit_ref".to_owned(), optional(self.reference.clone())),
            ("fingerprint".to_owned(), J::str(&unit.fingerprint)),
            ("occurrence".to_owned(), unit.occurrence.map_or(J::Null, count)),
        ]);
        if !unit.names.is_empty() {
            fields.push(("block_names".to_owned(), J::Arr(unit.names.iter().map(J::str).collect())));
        }
        for row in &page.vocabulary.rows {
            fields.push((row.clone(), optional(self.governed(row, page.vocabulary)?)));
        }
        Ok(J::Obj(fields))
    }

    /// The rows under the heading, in the author's order (`semantic_blocks._split_metadata`). The store keeps them sorted.
    fn authored_rows(&self) -> Result<J, Reason> {
        let mut rows: Vec<(String, String)> = Vec::new();
        let mut places = HashMap::new();
        for line in self.text.split('\n').skip(1).filter(|_| self.unit.heading.is_some()) {
            let line = line.trim_matches(is_space);
            if line.is_empty() {
                continue;
            }
            let Some(row) = line.strip_prefix(['-', '*', '+']).and_then(|rest| rest.split_once(':')) else { break };
            let name = row.0.trim_start_matches(is_space);
            let plain = |c: char| c.is_ascii_alphanumeric() || matches!(c, ' ' | '_' | '-');
            if name.is_empty() || name.len() == row.0.len() || !name.chars().all(plain) {
                break;
            }
            let parts: Vec<&str> = name.split([' ', '_', '-']).filter(|part| !part.is_empty()).collect();
            let (key, value) = (parts.join("_").to_ascii_lowercase(), row.1.trim_matches(is_space).to_owned());
            let place = *places.entry(key.clone()).or_insert(rows.len());
            match rows.get_mut(place) {
                Some(earlier) => earlier.1 = value,
                None => rows.push((key, value)),
            }
        }
        let same = rows.len() == self.unit.rows.len()
            && rows.iter().all(|(name, value)| self.unit.rows.get(name) == Some(value));
        if !same {
            return Err(Reason::PageUnported);
        }
        Ok(J::Obj(rows.into_iter().map(|(name, value)| (name, J::Str(value))).collect()))
    }

    /// The value that a governed row gives the unit, or none where the row is absent or does not hold
    /// (`semantic_units._rich_unit` and `_governed_rows`).
    pub(crate) fn governed(&self, row: &str, vocabulary: &Vocabulary) -> Result<Option<String>, Reason> {
        let rows = &self.unit.rows;
        let text = |name: &str| {
            rows.get(name).map(|written| written.trim_matches(is_space)).filter(|text| !text.is_empty()).map(str::to_owned)
        };
        let kind = self.unit.kind.as_str();
        if self.unit.form == Form::Compact || !(rows.contains_key(row) || row == "credence") {
            return Ok(None);
        }
        if vocabulary.belief_rows.iter().any(|belief| belief == row) && !vocabulary.has(kind, "credence") {
            return Ok(None);
        }
        Ok(match row {
            "check_by" | "as_of" | "until" => self.date(row),
            "as_of_precision" | "until_precision" => {
                let of = row.trim_end_matches("_precision");
                let written = rows[row].trim_matches(is_space);
                let accepted = vocabulary.precisions.get(written).is_some_and(|precision| precision.applies_to.contains(of));
                (accepted && self.date(of).is_some()).then(|| written.to_owned())
            }
            "credence" => match text("credence") {
                None => None,
                Some(stated) => match vocabulary.key_of("credence", &stated)? {
                    Some(level) => Some(level),
                    None if number(&stated)? && (0.0..=1.0).contains(&stated.parse::<f64>().unwrap_or(-1.0)) => {
                        text("credence_basis").map(|_| stated)
                    }
                    None => None,
                },
            },
            "credence_holder" | "credence_basis" | "asserted_by" | "quantity_unit" => text(row),
            "verdict" | "modality" => vocabulary.key_of(row, &rows[row])?,
            "inference_mode" if vocabulary.has(kind, "assertion") => vocabulary.key_of(row, &rows[row])?,
            "occurred_at" if vocabulary.has(kind, "dated_event") => match text(row) {
                Some(stated) if moment(&stated)? => Some(stated),
                _ => None,
            },
            "quantity_value" | "quantity_error" => match text(row) {
                Some(stated) if number(&stated)? => {
                    (row == "quantity_error" || text("quantity_unit").is_some()).then_some(stated)
                }
                _ => None,
            },
            "inference_mode" | "occurred_at" => None,
            // A row that a later release adds.
            _ => return Err(Reason::RegistrySkew),
        })
    }
}

/// Walks the text once, because the units come in its order.
struct Place<'a> {
    body: &'a str,
    chars: usize,
    byte: usize,
}

impl Place<'_> {
    /// The byte at which the character `wanted` starts, or none past the end of the text.
    fn byte_of(&mut self, wanted: usize) -> Option<usize> {
        let ahead = wanted.checked_sub(self.chars)?;
        let rest = &self.body[self.byte..];
        let mut starts = rest.char_indices().map(|(at, _)| at).chain([rest.len()]);
        self.byte += starts.nth(ahead)?;
        self.chars = wanted;
        Some(self.byte)
    }
}

fn count(number: usize) -> J {
    J::Int(number as i64)
}

fn optional(text: Option<String>) -> J {
    text.map_or(J::Null, J::Str)
}

/// `str()` of a frontmatter value, or none for null. A number with a point, a timestamp or a collection refuses.
pub(crate) fn python_str(value: &Y) -> Result<Option<String>, Reason> {
    match value {
        Y::Null => Ok(None),
        Y::Str(text) => Ok(Some(text.clone())),
        Y::Int(number) => Ok(Some(number.to_string())),
        Y::Bool(value) => Ok(Some(if *value { "True" } else { "False" }.to_owned())),
        Y::Time(day) if !day.contains('T') => Ok(Some(day.clone())),
        _ => Err(Reason::PageUnported),
    }
}

/// The text when it is a day written `YYYY-MM-DD`.
fn day(text: &str) -> Option<&str> {
    calendar::iso_date(text).filter(|day| day.iso() == text).map(|_| text)
}

/// `semantic_units._event_time`: a day, or a day and a time as `_ISO_DATETIME_RE` spells it.
fn moment(text: &str) -> Result<bool, Reason> {
    if day(text).is_some() {
        return Ok(true);
    }
    let spelled = |text: &str| -> Option<bool> {
        let (day, time) = text.split_once('T')?;
        let zone = time.find(['Z', '+', '-']).unwrap_or(time.len());
        let (time, zone) = time.split_at(zone);
        let (clock, fraction) = time.split_once('.').unwrap_or((time, ""));
        let shape = |text: &str| text.chars().map(|c| if c.is_ascii_digit() { '0' } else { c }).collect::<String>();
        Some(shape(day) == "0000-00-00"
            && matches!(shape(clock).as_str(), "00:00" | "00:00:00")
            && (!time.contains('.') || (clock.len() == 8 && matches!(fraction.len(), 1..=6) && !shape(fraction).contains(|c| c != '0')))
            && (zone.is_empty() || zone == "Z" || matches!(shape(zone).as_str(), "+00:00" | "-00:00")))
    };
    if !spelled(text).unwrap_or(false) {
        return Ok(false);
    }
    let above = |at: usize, limit: &str| text.get(at..at + 2).is_some_and(|part| part > limit);
    let has_seconds = text[16..].starts_with(':');
    if day(&text[..10]).is_none() || above(11, "24") || above(14, "59") || (has_seconds && above(17, "59")) {
        return Ok(false);
    }
    // Hour 24, which only newer Pythons take, and an offset beyond a day.
    calendar::is_iso_datetime(&text.replace('Z', "+00:00")).ok_or(Reason::PageUnported)
}

/// `semantic_labels.NUMBER_RE`.
fn number(text: &str) -> Result<bool, Reason> {
    if text.chars().any(|c| !c.is_ascii() && c.is_numeric()) {
        return Err(Reason::PageUnported);
    }
    let digits = |text: &str| text.bytes().all(|byte| byte.is_ascii_digit());
    let unsigned = |text: &'_ str| text.strip_prefix(['+', '-']).unwrap_or(text).to_owned();
    let (mantissa, exponent) = match text.split_once(['e', 'E']) {
        Some((mantissa, exponent)) => (mantissa, Some(unsigned(exponent))),
        None => (text, None),
    };
    let mantissa = unsigned(mantissa);
    let (whole, part) = mantissa.split_once('.').unwrap_or((&mantissa, ""));
    Ok(digits(whole) && digits(part) && !(whole.is_empty() && part.is_empty())
        && exponent.is_none_or(|exponent| !exponent.is_empty() && digits(&exponent)))
}

/// `urllib.parse.unquote`, or none for escapes that spell no text.
fn unquoted(text: &str) -> Option<String> {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        let escaped = text.get(at + 1..at + 3).filter(|hex| bytes[at] == b'%' && hex.bytes().all(|byte| byte.is_ascii_hexdigit()));
        match escaped.and_then(|hex| u8::from_str_radix(hex, 16).ok()) {
            Some(byte) => {
                out.push(byte);
                at += 3;
            }
            None => {
                out.push(bytes[at]);
                at += 1;
            }
        }
    }
    String::from_utf8(out).ok()
}

/// Each category of a unit as written and with its key, the first one leading (`semantic_units._rich_category`).
fn written(
    unit: &Unit, kind_key: &str, stored: (String, String), vocabulary: &Vocabulary,
) -> Result<Vec<(String, String)>, Reason> {
    let Some((title, _)) = &unit.heading else {
        return if unit.categories[0] == stored { Ok(unit.categories.clone()) } else { Err(Reason::PageUnported) };
    };
    if let Some(row) = unit.rows.get("category") {
        let mut listed: Vec<(String, String)> = Vec::new();
        for part in row.split(',').map(|part| part.trim_matches(is_space)) {
            listed.push((part.to_owned(), label(part)?));
        }
        let keys: HashSet<&String> = listed.iter().map(|(_, key)| key).collect();
        let whole = keys.len() == listed.len() && listed.len() <= vocabulary.max_categories && !keys.contains(&String::new());
        if whole && listed[0] == stored {
            return Ok(listed);
        }
    }
    // A row that the parser could not read leaves the heading, as no row does.
    let heading = (title.clone(), kind_key.to_owned());
    if heading == stored { Ok(vec![heading]) } else { Err(Reason::PageUnported) }
}

/// What the vault makes of a unit's categories (`semantic_units._selected_category`).
fn resolved(unit: &Unit, written: &[(String, String)], vocabulary: &Vocabulary) -> Result<Vec<String>, Reason> {
    let mut found = Vec::with_capacity(written.len());
    for (at, (_, key)) in written.iter().enumerate() {
        let of_heading = at == 0 && unit.form == Form::Rich && !unit.rows.contains_key("category");
        let unknown = if of_heading { &unit.kind } else { key };
        found.push(vocabulary.category(key)?.unwrap_or(unknown).clone());
    }
    Ok(found)
}

fn words(reader: &Reader, path: &str) -> Result<HashMap<String, Words>, Reason> {
    let failed = || reader.fail(Reason::PageUnported);
    let mut rows = reader
        .conn
        .prepare(
            "SELECT unit_ref, content, tags_json, context, category_raw, category_key FROM semantic_units WHERE parent_path = ?",
        )
        .map_err(failed())?;
    let mut read = rows.query([path]).map_err(failed())?;
    let mut words = HashMap::new();
    while let Some(row) = read.next().map_err(failed())? {
        let tags: String = row.get(2).map_err(failed())?;
        let of = Words {
            content: row.get(1).map_err(failed())?,
            tags: serde_json::from_str(&tags).map_err(|_| Reason::PageUnported)?,
            context: row.get(3).map_err(failed())?,
            category: (row.get(4).map_err(failed())?, row.get(5).map_err(failed())?),
        };
        words.insert(row.get(0).map_err(failed())?, of);
    }
    Ok(words)
}

/// The page, the name and that page's reference of a unit, by an address that once named it.
type Moved = HashMap<String, (String, String, Option<String>)>;

/// The units that these addresses once named (`unit_anchors.lookup`), by the address as stored. An address that never
/// moved is absent.
fn moved(reader: &Reader, addresses: &[String]) -> Result<Moved, Reason> {
    if addresses.is_empty() || !reader.has_table("store_unit_aliases")? {
        return Ok(HashMap::new());
    }
    let asked = J::Arr(addresses.iter().map(|address| J::Str(stored(address))).collect()).canonical();
    reader
        .conn
        .prepare(
            "SELECT alias.old_ref, unit.parent_path, unit.anchor, unit.parent_ref FROM json_each(?) AS asked \
             CROSS JOIN store_unit_aliases AS alias ON alias.old_ref = asked.value \
             CROSS JOIN store_unit_ids AS unit ON unit.id = alias.unit_id",
        )
        .and_then(|mut rows| {
            rows.query_map([asked], |row| Ok((row.get(0)?, (row.get(1)?, row.get(2)?, row.get(3)?))))?.collect()
        })
        .map_err(reader.fail(Reason::StoreError))
}

/// The addresses of this page that belong to a unit which left it, as stored (`unit_anchors.shadowed_refs`).
pub fn shadowed(reader: &Reader, path: &str, addresses: &[String]) -> Result<HashSet<String>, Reason> {
    let moved = moved(reader, addresses)?.into_iter().filter(|(address, (page, name, parent))| {
        let parent = parent.clone().unwrap_or_else(|| vault_ref(page));
        page != path || *address != stored(&format!("{parent}#{}", quoted(name)))
    });
    Ok(moved.map(|(address, _)| address).collect())
}

/// Refuses an address whose unit has moved away from it.
pub fn direct(reader: &Reader, address: &str) -> Result<(), Reason> {
    if moved(reader, &[address.to_owned()])?.is_empty() { Ok(()) } else { Err(Reason::NameUnresolved) }
}

/// How many links a read of one unit shows (`commands._UNASKED_RELATIONSHIPS`).
const SHOWN_LINKS: usize = 10;
/// How many it follows here. Python follows each one, because the reply says how many there are.
const MOST_LINKS: usize = 500;

/// A link that the store holds of a unit (`relationships.BoundRelationship`).
struct Link {
    id: String,
    kind: String,
    /// The page that it leads to, and the reference that this page had.
    path: String,
    parent: Option<String>,
    /// The name of the unit there, for a link to a unit.
    anchor: Option<String>,
}

/// The page that a link leads to, as it is now (`unit_edges._RelationshipEndpoint`).
struct End {
    parent: Option<String>,
    revision: i64,
    /// How many of its units have each name.
    names: HashMap<String, usize>,
}

/// The links of the unit with this id in Python's order (`relationships.outgoing_unit`).
fn links_from(reader: &Reader, id: &str) -> Result<Vec<Link>, Reason> {
    let links: Vec<Link> = reader
        .conn
        .prepare(
            "SELECT r.id, r.relation_type, COALESCE(t.parent_path, r.target_page_path), \
             CASE WHEN t.id IS NULL THEN r.target_page_ref ELSE t.parent_ref END, t.anchor \
             FROM store_relationships AS r LEFT JOIN store_unit_ids AS t ON t.id = r.target_unit_id \
             WHERE r.source_unit_id = ?1 AND r.retired_revision IS NULL ORDER BY r.relation_type, r.id LIMIT ?2",
        )
        .and_then(|mut rows| {
            rows.query_map(rusqlite::params![id, MOST_LINKS as i64 + 1], |row| {
                Ok(Link {
                    id: row.get(0)?,
                    kind: row.get(1)?,
                    path: row.get(2)?,
                    parent: row.get::<_, Option<String>>(3)?.as_deref().map(stored),
                    anchor: row.get(4)?,
                })
            })?
            .collect()
        })
        .map_err(reader.fail(Reason::StoreError))?;
    if links.len() > MOST_LINKS { Err(Reason::UnitLinks) } else { Ok(links) }
}

/// The reference that the graph has of a page. Refuses where the graph does not have the page as it is now: Python then
/// says that it could not check the links (`unit_edges._current_parent`).
pub(crate) fn graphed(reader: &Reader, path: &str, sha256: &str) -> Result<Option<String>, Reason> {
    let parent: Option<Option<String>> = reader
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
        .map_err(reader.fail(Reason::StoreError))?;
    Ok(parent.ok_or(Reason::UnitLinks)?.as_deref().map(stored))
}

/// The page at the end of a link, or none where Python shows no link to it: the page is gone, or a successor speaks for it.
fn end(reader: &Reader, vocabulary: &Vocabulary, silence: &Silence, path: &str) -> Result<Option<End>, Reason> {
    if !read::served_path(path, reader.state) {
        return Err(Reason::UnitLinks);
    }
    let page: Option<(String, i64)> = reader
        .conn
        .prepare_cached("SELECT sha256, revision FROM store_pages WHERE path = ?")
        .and_then(|mut rows| rows.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))).optional())
        .map_err(reader.fail(Reason::StoreError))?;
    let Some((sha256, revision)) = page.filter(|_| !silence.covers(path)) else { return Ok(None) };
    let parent = graphed(reader, path, &sha256)?;
    let mut names = HashMap::new();
    for name in of_page(reader, vocabulary, path, &sha256)?.into_iter().filter_map(|unit| unit.anchor) {
        *names.entry(name).or_default() += 1;
    }
    Ok(Some(End { parent, revision, names }))
}

/// The addresses of each unit that the store says replaces another one of the page (`relationships.same_page_pairs`).
fn stored_pairs(reader: &Reader, path: &str, keys: &[String]) -> Result<Vec<(String, String)>, Reason> {
    if !reader.has_table("store_relationships")? {
        return Ok(Vec::new());
    }
    let keys = J::Arr(keys.iter().map(J::str).collect()).canonical();
    let address = |row: &rusqlite::Row, at: usize| -> rusqlite::Result<String> {
        Ok(format!("{}#{}", row.get::<_, String>(at)?, quoted(&row.get::<_, String>(at + 1)?)))
    };
    reader
        .conn
        .prepare(
            "SELECT src.parent_ref, src.anchor, dst.parent_ref, dst.anchor FROM store_unit_ids AS src \
             CROSS JOIN store_relationships AS r ON r.source_unit_id = src.id \
             JOIN store_unit_ids AS dst ON dst.id = r.target_unit_id AND dst.parent_path = src.parent_path \
             WHERE src.parent_path = ?1 AND r.retired_revision IS NULL AND r.relation_type IN (SELECT value FROM json_each(?2)) \
             AND src.parent_ref IS NOT NULL AND dst.parent_ref IS NOT NULL AND src.id != dst.id",
        )
        .and_then(|mut rows| rows.query_map([path, &keys], |row| Ok((address(row, 0)?, address(row, 2)?)))?.collect())
        .map_err(reader.fail(Reason::StoreError))
}
