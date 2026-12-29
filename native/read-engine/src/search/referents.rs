//! The people and things that a query asks for by a noun (`referent_resolution.py`, `referent_runtime.py`). The block
//! composes over the released hits and changes none of them.
//!
//! The worker resolves by page: an entity is its hub page, and a hit supports it by the page's place.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::read::{self, Reader};

use super::graph::Tie;
use super::pages::{dated, Pages};
use super::query::space;
use super::question_text;
use super::rank::{registry_token, Facts};
use super::words;

/// The registries that decide a cue and an entity, computed by the worker.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    enabled: bool,
    /// The type that each noun asks for (`cue_nouns_for`).
    nouns: HashMap<String, String>,
    interrogative: HashSet<String>,
    counts: HashMap<String, i64>,
    stops: HashSet<String>,
    /// The folder of the hub pages below the managed root, and the page types of a hub.
    folder: String,
    hubs: HashSet<String>,
    types: BTreeMap<String, Type>,
    /// The type that each spelling of `entity_type` names.
    aliases: HashMap<String, String>,
    /// Whether a page with this status may still support an entity (`Classification.carryable`).
    statuses: HashMap<String, bool>,
    /// The same for a status that no registry names, or None where Python refuses one.
    unregistered: Option<bool>,
    anchors: usize,
    most: usize,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Type {
    folder: String,
    family: String,
    /// The front matter that describes an entity of this type, but for its relationship and affiliation.
    fields: Vec<String>,
}

impl Config {
    /// Whether a page with this status may still support what is current (`Classification.carryable`).
    pub fn carryable(&self, status: Option<&str>) -> Result<bool, Reason> {
        let status = registry_token(status.unwrap_or("active"))?;
        self.statuses.get(&status).copied().or(self.unregistered).ok_or(Reason::PageUnported)
    }

    /// `EntityTypeRegistry.resolve(value).id`.
    fn resolve(&self, value: &str) -> Result<Option<&String>, Reason> {
        let known = |token: &str| self.types.get_key_value(token).map(|(id, _)| id).or_else(|| self.aliases.get(token));
        let folder = fold::casefold(value.trim_matches(space)).ok_or(Reason::PageUnported)?;
        let same = |held: &Type| fold::casefold(&held.folder).as_ref() == Some(&folder);
        Ok(known(&token(value))
            .or_else(|| self.types.iter().find(|(_, held)| same(held)).map(|(id, _)| id))
            .or_else(|| self.types.iter().find(|(_, held)| token(&held.folder) == token(value)).map(|(id, _)| id)))
    }

    /// The hits whose edges support an entity.
    pub fn anchors<'a>(&self, hits: &'a [Hit]) -> impl Iterator<Item = &'a str> {
        hits.iter().take(self.anchors).map(|hit| hit.path)
    }

    /// The folder of every hub page, with its last slash.
    pub fn root(&self, reader: &Reader) -> String {
        format!("{}{}/", reader.state.vault.managed_prefix, self.folder)
    }

    fn family<'a>(&'a self, id: &'a str) -> &'a str {
        self.types.get(id).map_or(id, |held| &held.family)
    }
}

/// `entity_types.normalize_entity_token`.
fn token(value: &str) -> String {
    let lower = value.trim_matches(space).to_lowercase();
    let parts: Vec<&str> =
        lower.split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit())).filter(|part| !part.is_empty()).collect();
    parts.join("-")
}

/// `referent_resolution._tokens`: words that single hyphens and apostrophes join. None of a word that the worker may
/// fold in another way.
fn tokens(text: &str) -> Result<Vec<String>, Reason> {
    tokens_with(text, caseless)
}

fn tokens_with(text: &str, fold: impl Fn(&str) -> Result<String, Reason>) -> Result<Vec<String>, Reason> {
    let mut found: Vec<String> = Vec::new();
    let (mut word, mut joint) = (String::new(), None);
    for c in text.chars().chain([' ']) {
        if words::letter_or_number(c) {
            word.extend(joint.take());
            word.push(c);
        } else if matches!(c, '-' | '\'') && joint.is_none() && !word.is_empty() {
            joint = Some(c);
        } else if !word.is_empty() {
            joint = None;
            found.push(fold(&std::mem::take(&mut word))?);
        }
    }
    Ok(found)
}

/// `str.casefold` of a word. A word in a script whose words are not ported meets no word of a query, which is always
/// ported, so only its difference matters.
fn caseless(word: &str) -> Result<String, Reason> {
    if word.is_ascii() {
        return Ok(word.to_ascii_lowercase());
    }
    let whole = words::folded(word);
    let lower = word.to_lowercase().replace('\u{df}', "ss");
    let same = whole == lower || !word.chars().any(|c| c.is_alphabetic() && !c.is_ascii() && words::compatible(c));
    if same && (words::portable(word) || words::foreign(word)) { Ok(lower) } else { Err(Reason::PageUnported) }
}

/// `entity_candidates.identity_key`.
fn identity_key(value: &str) -> Result<String, Reason> {
    if !words::portable(value) && !words::foreign(value) {
        return Err(Reason::PageUnported);
    }
    Ok(words::folded(value).split(space).filter(|word| !word.is_empty()).collect::<Vec<&str>>().join(" "))
}

/// What the query asks for (`ReferentCue`).
#[derive(Debug, PartialEq)]
pub struct Cue {
    kind: String,
    noun: String,
    expected: Option<i64>,
    descriptors: Vec<String>,
    qualifiers: Vec<String>,
    /// The query's words that can spell a name, and the query as a name is looked for in it.
    naming: Vec<String>,
    key: String,
}

fn unique(items: impl Iterator<Item = String>) -> Vec<String> {
    let mut seen = HashSet::new();
    items.filter(|item| seen.insert(item.clone())).collect()
}

impl Cue {
    /// `detect_cue`.
    pub fn of(query: &str, config: &Config) -> Result<Option<Cue>, Reason> {
        if !config.enabled {
            return Ok(None);
        }
        let tokens = tokens_with(query, |word| Ok(question_text::casefold(word)))?;
        let nouns: Vec<usize> = (0..tokens.len()).filter(|at| config.nouns.contains_key(&tokens[*at])).collect();
        let asks = |at: &&usize| !config.interrogative.contains(&tokens[**at]);
        let Some(at) = nouns.iter().find(asks).or(nouns.first()).copied() else { return Ok(None) };
        let counts = |token: &String| {
            config.counts.contains_key(token) || (1..=10).any(|number: i64| number.to_string() == *token)
        };
        let near = tokens[at.saturating_sub(3)..at].iter().rev();
        // Python reads the digits of every script as numbers.
        if near.clone().any(|token| !token.is_ascii() && token.chars().all(char::is_numeric)) {
            return Err(Reason::QuestionNumericCue);
        }
        let expected = near.clone().find_map(|token| {
            let digits = || token.parse().ok().filter(|number| (1..=10).contains(number));
            config.counts.get(token).copied().or_else(digits)
        });
        let mut qualifiers: Vec<String> =
            near.take_while(|token| !config.stops.contains(*token) && !counts(token)).cloned().collect();
        qualifiers.reverse();
        let naming: Vec<String> = tokens
            .iter()
            .filter(|token| !config.stops.contains(*token) && !counts(token) && !config.nouns.contains_key(*token))
            .cloned()
            .collect();
        Ok(Some(Cue {
            kind: config.nouns[&tokens[at]].clone(),
            noun: tokens[at].clone(),
            expected,
            descriptors: unique(naming.iter().filter(|token| token.chars().count() >= 3).cloned()),
            qualifiers: unique(qualifiers.into_iter()),
            naming,
            key: format!(" {} ", question_text::nfkc_fold(query).split(space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")),
        }))
    }

    /// `_tokens_match_qualifiers` over the text of a hit's page.
    fn qualifies(&self, title: &str, body: &str) -> Result<bool, Reason> {
        let stems: HashSet<String> = self.qualifiers.iter().map(|word| words::stem_word(word)).collect();
        for token in tokens(title)?.into_iter().chain(tokens(body)?).collect::<BTreeSet<String>>() {
            let begins = |word: &String| begins(word, &token);
            if words::forms(&token).iter().any(|form| stems.contains(form)) || self.qualifiers.iter().any(begins) {
                return Ok(true);
            }
        }
        Ok(false)
    }
}

/// One of the two words starts with the other, which has at least four characters.
fn begins(one: &str, next: &str) -> bool {
    let (shorter, longer) = if next.chars().count() < one.chars().count() { (next, one) } else { (one, next) };
    shorter.chars().count() >= 4 && longer.starts_with(shorter)
}

/// `project_keys._levenshtein` and `category_counts.edit_distance`, within `most`.
pub(super) fn distance(one: &str, next: &str, most: usize) -> Option<usize> {
    let (one, next): (Vec<char>, Vec<char>) = (one.chars().collect(), next.chars().collect());
    let mut row: Vec<usize> = (0..=next.len()).collect();
    for (at, c) in one.iter().enumerate() {
        let mut diagonal = std::mem::replace(&mut row[0], at + 1);
        for (to, d) in next.iter().enumerate() {
            let cost = diagonal + usize::from(c != d);
            diagonal = row[to + 1];
            row[to + 1] = cost.min(row[to] + 1).min(diagonal + 1);
        }
    }
    Some(row[next.len()]).filter(|found| *found <= most)
}

/// An entity's hub page (`EntityRecord`).
struct Entity {
    path: String,
    title: String,
    kind: String,
    active: bool,
    aliases: Vec<String>,
    attributes: Vec<String>,
    reference: Option<String>,
}

/// `str(value)` of a stored front-matter value, or none when it is no plain scalar.
fn text(value: &Value) -> Option<String> {
    match value {
        Value::String(text) => Some(text.clone()),
        Value::Bool(truth) => Some(if *truth { "True" } else { "False" }.to_owned()),
        Value::Number(number) if number.is_i64() => Some(number.to_string()),
        _ => None,
    }
}

/// `str(value or "").strip()`.
fn phrase(front: &Map<String, Value>, key: &str) -> Result<String, Reason> {
    match front.get(key) {
        None | Some(Value::Null | Value::Bool(false)) => Ok(String::new()),
        Some(Value::Number(number)) if number.as_i64() == Some(0) => Ok(String::new()),
        Some(value) => {
            let whole = text(value).ok_or(Reason::PageUnported)?;
            let shown = whole.trim_matches(space);
            // A text of space alone is a value to Python.
            if shown.is_empty() && !whole.is_empty() { Err(Reason::PageUnported) } else { Ok(shown.to_owned()) }
        }
    }
}

/// The texts of a list, or the one text (`entity_registry._strings`, and with `any` its `_attribute_strings`).
fn phrases(front: &Map<String, Value>, key: &str, any: bool) -> Result<Vec<String>, Reason> {
    let one = |value: &Value| match value {
        Value::Null => Ok("None".to_owned()),
        value => text(value).ok_or(Reason::PageUnported),
    };
    let held = match front.get(key) {
        Some(Value::Array(items)) => items.iter().map(one).collect::<Result<Vec<String>, Reason>>()?,
        None | Some(Value::Null | Value::Object(_)) => Vec::new(),
        // A single name keeps the space around it in Python. The store keeps an unquoted day as text, which is no name.
        Some(Value::String(text)) if text.trim_matches(space) != text || (!any && dated(text)) => {
            return Err(Reason::PageUnported)
        }
        Some(Value::String(text)) => vec![text.clone()],
        Some(value) if any => vec![one(value)?],
        Some(_) => Vec::new(),
    };
    Ok(held.into_iter().map(|text| text.trim_matches(space).to_owned()).filter(|text| !text.is_empty()).collect())
}

impl Entity {
    fn read(reader: &Reader, config: &Config, path: String, title: &str, front: &str) -> Result<Option<Entity>, Reason> {
        let front: Map<String, Value> = serde_json::from_str(front).map_err(|_| Reason::PageUnported)?;
        let kind = front.get("type").and_then(Value::as_str).unwrap_or_default();
        if !fold::casefold(kind.trim_matches(space)).is_some_and(|kind| config.hubs.contains(&kind)) {
            return Ok(None);
        }
        let Some(kind) = config.resolve(&phrase(&front, "entity_type")?)?.cloned() else { return Ok(None) };
        let status = phrase(&front, "status")?.to_lowercase();
        let mut attributes = phrases(&front, "tags", false)?;
        attributes.extend([phrase(&front, "relationship")?, phrase(&front, "affiliation")?]);
        for field in &config.types.get(&kind).ok_or(Reason::PageUnported)?.fields {
            attributes.extend(phrases(&front, field, true)?.into_iter().filter(|text| {
                let lower = text.to_lowercase();
                !lower.contains("://") && !lower.starts_with("www.")
            }));
        }
        let named = phrase(&front, "title")?;
        let mut held: Vec<&Value> =
            reader.state.names.identity_keys.iter().filter_map(|key| front.get(key)).filter(|id| !id.is_null()).collect();
        held.dedup();
        let reference = match held.as_slice() {
            [] => None,
            // Another spelling of an id is read by rules that are not ported.
            [Value::String(id)] if read::canonical_uuid(id.as_str()) => {
                Some(format!("{}{id}", reader.state.names.ref_prefix))
            }
            _ => return Err(Reason::PageUnported),
        };
        Ok(Some(Entity {
            title: if named.is_empty() { title.trim_matches(space).to_owned() } else { named },
            active: status.is_empty() || status == "active",
            aliases: phrases(&front, "aliases", false)?,
            attributes,
            reference,
            path,
            kind,
        }))
    }

    fn names(&self) -> impl Iterator<Item = &String> {
        std::iter::once(&self.title).chain(&self.aliases)
    }

    /// The name that the query spells whole (`_exact_name`).
    fn exact(&self, cue: &Cue) -> Result<Option<&String>, Reason> {
        for name in self.names() {
            let key = identity_key(name)?;
            if !key.is_empty() && cue.key.contains(&format!(" {key} ")) {
                return Ok(Some(name));
            }
        }
        Ok(None)
    }

    /// The nearest misspelling of a name's word (`_fuzzy_name`).
    fn fuzzy(&self, cue: &Cue) -> Result<Option<(usize, String, String)>, Reason> {
        let mut best: Option<(usize, String, String)> = None;
        for name in self.names() {
            for word in tokens(name)? {
                let length = word.chars().count();
                if length < 5 {
                    continue;
                }
                let most = if length <= 7 { 1 } else { 2 };
                for asked in &cue.naming {
                    if asked.chars().next() != word.chars().next() || asked.chars().count().abs_diff(length) > 2 {
                        continue;
                    }
                    let found = distance(asked, &word, most).map(|apart| (apart, asked.clone(), word.clone()));
                    if found.is_some() && (best.is_none() || found < best) {
                        best = found;
                    }
                }
            }
        }
        Ok(best)
    }

    /// The query's words that describe the entity (`_attribute_matches`).
    fn described(&self, cue: &Cue) -> Result<BTreeSet<String>, Reason> {
        let mut held: Vec<(String, Vec<String>)> = Vec::new();
        for attribute in &self.attributes {
            held.extend(tokens(attribute)?.into_iter().map(|word| (word.clone(), words::forms(&word))));
        }
        let matches = |asked: &&String| {
            let stem = words::stem_word(asked);
            held.iter().any(|(word, forms)| *asked == word || forms.contains(&stem) || begins(asked, word))
        };
        Ok(cue.descriptors.iter().chain([&cue.noun]).filter(matches).cloned().collect())
    }
}

/// The hub pages by path (`entity_registry._build_registry`).
fn entities(reader: &Reader, pages: &Pages, config: &Config) -> Result<Vec<Entity>, Reason> {
    let root = config.root(reader);
    let mut found = Vec::new();
    for held in config.types.values() {
        let folder = format!("{root}{}/", held.folder);
        if pages.in_layer(&folder)? {
            return Err(Reason::PageUnported);
        }
        if pages.behind()?.below(&folder) {
            return Err(Reason::DerivationBehind);
        }
        let rows: Vec<(String, String, Option<String>, bool, bool)> = reader
            .conn
            .prepare_cached(
                "SELECT s.path, p.title, s.frontmatter_json, p.in_kb, \
                 EXISTS(SELECT 1 FROM store_projection_queue q WHERE q.path = s.path) \
                 OR EXISTS(SELECT 1 FROM store_held h WHERE h.path = s.path) \
                 FROM store_pages s JOIN pages p ON p.path = s.path \
                 WHERE s.path >= ?1 AND s.path < ?2 AND instr(substr(s.path, length(?1) + 1), '/') = 0",
            )
            .and_then(|mut statement| {
                // The character after the slash ends the range of the paths below the folder.
                let end = format!("{}0", folder.trim_end_matches('/'));
                let rows = statement
                    .query_map([&folder, &end], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?)))?;
                rows.collect()
            })
            .map_err(reader.fail(Reason::PageUnported))?;
        for (path, title, front, recalled, behind) in rows {
            let name = path[folder.len()..].to_lowercase();
            if !path.ends_with(".md") || name == "index.md" || !recalled {
                continue;
            }
            if behind {
                return Err(Reason::ProjectionBehind);
            }
            if let Some(front) = front {
                found.extend(Entity::read(reader, config, path, &title, &front)?);
            }
        }
    }
    found.sort_by(|one, next| one.path.cmp(&next.path));
    found.dedup_by(|one, next| one.path == next.path);
    Ok(found)
}

/// A hit as evidence (`HitFact`).
pub struct Hit<'a> {
    pub path: &'a str,
    pub facts: std::rc::Rc<Facts>,
    pub title: &'a str,
    /// The page's whole body, also where the search reads less of it. A dataset has none: without edges, its words
    /// support no entity.
    pub body: Option<&'a str>,
    /// The lanes that ranked the page, in the order of their names.
    pub lanes: Vec<&'static str>,
}

/// An entity that the evidence names, and the page's own reference.
pub struct Match {
    pub path: String,
    pub reference: Option<String>,
    pub shown: J,
}

impl Match {
    /// What the door checks before it shows the entity.
    pub fn record(self, pages: &Pages) -> Result<Record, Reason> {
        Ok(Record {
            revision: pages.revision(&self.path)?,
            fragment: serde_json::to_string(&self.shown).map_err(|_| Reason::StoreError)?,
            unit: self.reference.unwrap_or_else(|| self.path.clone()),
            path: self.path,
            whole: false,
        })
    }
}

/// `resolve_referents` and what `resolve_for_find` keeps of it: the block and the entities that it names.
pub fn resolve(
    reader: &Reader,
    pages: &Pages,
    config: &Config,
    cue: &Cue,
    hits: &[Hit],
    ties: &[Tie],
    gated: bool,
) -> Result<Option<(J, Vec<Match>)>, Reason> {
    let mut anchors: HashSet<&str> = HashSet::new();
    let mut qualified: HashSet<&str> = HashSet::new();
    for hit in hits.iter().take(config.anchors) {
        if config.carryable(hit.facts.status.as_deref())? {
            anchors.insert(hit.path);
            if let Some(body) = hit.body.filter(|_| !cue.qualifiers.is_empty()) {
                if cue.qualifies(hit.title, body)? {
                    qualified.insert(hit.path);
                }
            }
        }
    }
    let held = entities(reader, pages, config)?;
    let known: HashSet<&str> = held.iter().map(|entity| entity.path.as_str()).collect();
    let (mut resolved, mut candidates): (Vec<Match>, Vec<Match>) = (Vec::new(), Vec::new());
    let (mut inactive, mut mismatched) = (0, 0);
    for entity in &held {
        if !entity.active {
            inactive += 1;
            continue;
        }
        let exact = entity.exact(cue)?;
        if entity.kind != cue.kind && config.family(&entity.kind) != config.family(&cue.kind) && exact.is_none() {
            mismatched += 1;
            continue;
        }
        let described = entity.described(cue)?;
        let mut evidence: Vec<J> = Vec::new();
        if !described.is_empty() {
            evidence.push(proof("attribute", [("matched", J::Arr(described.iter().map(J::str).collect()))]));
        }
        let by_name = match exact {
            Some(name) => Some(proof("exact_name", [("matched", J::str(name))])),
            None => entity.fuzzy(cue)?.map(|(apart, asked, name)| {
                let name = [("query_token", J::Str(asked)), ("name_token", J::Str(name)), ("distance", J::Int(apart as i64))];
                proof("fuzzy_name", name)
            }),
        };
        evidence.extend(by_name);
        let mut linked: Vec<(bool, &str, &str, &str)> = ties
            .iter()
            .filter_map(|tie| {
                let (seed, direction) = if tie.other == entity.path {
                    (tie.seed, tie.direction)
                } else if tie.seed == entity.path && !known.contains(tie.other) {
                    (tie.other, if tie.direction == "outbound" { "inbound" } else { "outbound" })
                } else {
                    return None;
                };
                anchors.contains(seed).then_some((!tie.typed, seed, tie.relation, direction))
            })
            .collect();
        linked.sort_unstable();
        let qualifying = linked.iter().find(|(_, seed, ..)| qualified.contains(seed));
        let borne = qualifying.is_some();
        if let Some((plain, seed, relation, direction)) = qualifying.filter(|_| exact.is_none()).or(linked.first()) {
            let relation = if relation.is_empty() { "links_to" } else { relation };
            let link = [
                ("seed", J::str(*seed)),
                ("relation_type", J::str(relation)),
                ("direction", J::str(*direction)),
                ("tier", J::Int(i64::from(*plain))),
            ];
            evidence.push(proof("graph", link));
        }
        if let Some(at) = hits.iter().position(|hit| hit.path == entity.path) {
            let lanes = hits[at].lanes.iter().map(|lane| J::str(*lane)).collect();
            evidence.push(proof("retrieval", [("rank", J::Int(at as i64 + 1)), ("lanes", J::Arr(lanes))]));
        }
        if evidence.is_empty() {
            continue;
        }
        let kinds = evidence.len() - usize::from(exact.is_some());
        let borne = borne || cue.qualifiers.is_empty() || cue.qualifiers.iter().any(|word| described.contains(word));
        let mut shown = vec![
            ("path".to_owned(), J::str(&entity.path)),
            ("title".to_owned(), J::str(&entity.title)),
            ("entity_type".to_owned(), J::str(&entity.kind)),
            ("evidence".to_owned(), J::Arr(evidence)),
            ("entity_family".to_owned(), J::str(config.family(&entity.kind))),
        ];
        if let Some(reference) = &entity.reference {
            shown.push(("ref".to_owned(), J::str(reference)));
        }
        let found = Match { path: entity.path.clone(), reference: entity.reference.clone(), shown: J::Obj(shown) };
        if exact.is_some() || (kinds >= 2 && borne) {
            resolved.push(found);
        } else {
            candidates.push(found);
        }
    }
    if resolved.is_empty() && candidates.is_empty() && cue.expected.is_none() {
        return Ok(None);
    }
    let found = resolved.len() as i64;
    let omitted = resolved.len().saturating_sub(config.most) + candidates.len().saturating_sub(config.most);
    resolved.truncate(config.most);
    candidates.truncate(config.most);
    let (status, missing) = standing(resolved.len() as i64, cue.expected);
    let list = |found: &[Match]| J::Arr(found.iter().map(|found| found.shown.clone()).collect());
    let mut block = vec![
        ("status".to_owned(), J::str(status)),
        ("entity_type".to_owned(), J::str(&cue.kind)),
        ("resolved".to_owned(), list(&resolved)),
        ("candidates".to_owned(), list(&candidates)),
    ];
    // What was counted over every entity, an active release gate keeps back (`egress.guard_referents`).
    if !gated {
        let reasons = J::obj([("inactive", J::Int(inactive)), ("type_mismatch", J::Int(mismatched))]);
        block.push(("reasons".to_owned(), reasons));
    }
    if let Some(expected) = cue.expected {
        block.push(("expected_count".to_owned(), J::Int(expected)));
    }
    // The release check writes the number again, so it keeps the place that the resolution gave it, if it had one.
    let counted = cue.expected.is_some_and(|expected| found < expected);
    let missing = missing.map(|missing| ("unresolved_count".to_owned(), J::Int(missing)));
    let left_out = (!gated && omitted > 0).then(|| ("omitted_candidate_count".to_owned(), J::Int(omitted as i64)));
    block.extend(if counted { [missing, left_out] } else { [left_out, missing] }.into_iter().flatten());
    resolved.extend(candidates);
    Ok(Some((J::Obj(block), resolved)))
}

/// The block's status, and how many of those asked for are missing. The release check decides both from the entities
/// that the block shows (`egress.guard_referents`), so several exact names are `resolved` when no number was asked for.
fn standing(shown: i64, expected: Option<i64>) -> (&'static str, Option<i64>) {
    match expected {
        Some(expected) if shown > expected => ("ambiguous", None),
        Some(expected) if shown < expected => (if shown > 0 { "partial" } else { "unresolved" }, Some(expected - shown)),
        None if shown == 0 => ("unresolved", None),
        _ => ("resolved", None),
    }
}

fn proof<const N: usize>(kind: &str, detail: [(&str, J); N]) -> J {
    let detail = detail.into_iter().map(|(key, value)| (key.to_owned(), value));
    J::Obj(std::iter::once(("kind".to_owned(), J::str(kind))).chain(detail).collect())
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn config() -> Config {
        serde_json::from_value(json!({
            "enabled": true, "nouns": {"pilot": "person", "who": "person", "harbor": "place"}, "interrogative": ["who"],
            "counts": {"two": 2}, "stops": ["the", "with", "is", "was"], "folder": "Entities", "hubs": ["entity"],
            "types": {}, "aliases": {}, "statuses": {}, "unregistered": true, "anchors": 10, "most": 25,
        }))
        .unwrap()
    }

    /// A cue read in another way resolves other people: the noun, how many it asks for and the words beside it.
    #[test]
    fn a_cue_is_the_first_noun_that_is_no_question_word() {
        let cue = |text| Cue::of(text, &config()).unwrap();
        let asked = cue("who was the Two grey-haired Pilot's? or the two old pilot with Mare").unwrap();
        assert_eq!((asked.noun.as_str(), asked.expected), ("pilot", Some(2)));
        assert_eq!(asked.qualifiers, ["old"]);
        assert_eq!(asked.descriptors, ["grey-haired", "pilot's", "old", "mare"]);
        assert_eq!(cue("who is old").unwrap().noun, "who");
        assert_eq!(cue("the harbor-pilots log"), None);
    }

    /// Two people named in full are both the answer. Called ambiguous, they would make a caller ask which one is meant.
    #[test]
    fn the_shown_entities_decide_the_status() {
        assert_eq!(standing(2, None), ("resolved", None));
        assert_eq!(standing(0, None), ("unresolved", None));
        assert_eq!(standing(3, Some(2)), ("ambiguous", None));
        assert_eq!(standing(2, Some(2)), ("resolved", None));
        assert_eq!(standing(1, Some(2)), ("partial", Some(1)));
        assert_eq!(standing(0, Some(2)), ("unresolved", Some(2)));
    }

    /// A misspelt name within its bound names the person, and one letter further it does not.
    #[test]
    fn a_name_is_near_within_its_bound() {
        assert_eq!(distance("marta", "marte", 1), Some(1));
        assert_eq!(distance("marta", "merte", 1), None);
        assert_eq!(distance("annabelle", "anabele", 2), Some(2));
        assert_eq!(distance("tide", "tides", 1), Some(1));
    }
}
