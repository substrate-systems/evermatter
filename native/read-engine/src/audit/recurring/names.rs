//! `audit._check_entity_recurrence`: a name that several pages link or tell of and that no page has yet, or whose one
//! entity stands apart from what they tell (`entity_recurrence.collect_pages`).
//!
//! Python answers this category alone from a store that keeps what it read of each page (`entity_evidence.sweep`). That
//! store changes what an answer costs, never what it says, so this reads the pages themselves and writes nothing.

mod entities;
mod frames;
mod told;

use std::cell::OnceCell;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::sync::LazyLock;

use regex::Regex;
use serde::Deserialize;

use crate::derive::carriers;
use crate::derive::text::lines;
use crate::derive::unicode::{nfkc, require_assigned, strip, Version};
use crate::derive::units::{note_relations, Units};
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::Access;
use crate::units::status_class;
use crate::yaml::Y;

use super::super::corpus::{leaf, split_suffix, written, Corpus, Entry, Page};
use super::super::dates::truthy;
use super::super::finding::Outcome;
use super::super::links::resolver::{Named, Resolver};
use entities::{Entity, Index};
use frames::{digest, key, linked, targets, Frame, Reader};

pub const CATEGORY: &str = "entity_recurrence";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    unicode: Version,
    /// The access file, by a frame that refuses when it makes any page read-only.
    access: Access,
    /// The folders beside the managed one whose links are paths.
    curated: Vec<String>,
    statuses: Option<HashMap<String, String>>,
    /// The classes of a status whose pages count.
    counted: HashSet<String>,
    /// The names of the pages that only lead to others.
    navigation: HashSet<String>,
    /// None while the registry has a fault, or when a page can select its own.
    registry: Option<entities::Registry>,
    /// The types of a page that is an entity.
    hubs: Vec<String>,
    active: String,
    /// The relations that a section of a page can state.
    relations: HashSet<String>,
    /// The pages that must link a name, and the pages, origins and facets that must tell of one.
    fewest_linking: usize,
    fewest_pages: usize,
    fewest_origins: usize,
    fewest_facets: usize,
    most_near: usize,
    most_contexts: usize,
    most_facets: usize,
    most_origins: usize,
    batch: usize,
    most_components: usize,
    most_values: usize,
    most_taxonomy: usize,
    most_resolutions: usize,
    /// Why a name is a candidate: links to no page, or frames of plain text.
    unresolved: String,
    ordinary: String,
    /// The frames that say what a name is.
    witnesses: HashSet<String>,
    grammar: frames::Grammar,
    articles: Vec<String>,
    speakers: Vec<String>,
    /// The keys of a header that name the session of a page.
    sessions: Vec<String>,
    /// The starts of the predicates of a role or a membership.
    memberships: Vec<String>,
    /// The folders whose pages keep the comments that say where they come from.
    captures: Vec<String>,
}

/// The access file still bars no write.
pub fn inert(rules: &Rules) -> Result<(), Reason> {
    rules.access.inert()
}

/// One frame of one page, with the origin of the page.
#[derive(Clone)]
struct Row<'f> {
    page: &'f str,
    origin: String,
    frame: &'f Frame,
}

/// A page that tells of something.
struct Teller<'a> {
    page: &'a Page,
    /// The text that a reader may see, for a page that holds other text too.
    prose: Option<String>,
    sources: BTreeSet<String>,
    origin: String,
    frames: Vec<Frame>,
    links: OnceCell<Links>,
}

/// What the links of a page say beside its frames (`entity_recurrence.connection_keys`).
struct Links {
    relations: HashSet<String>,
    /// The text of each line and clause with a link, and the targets there.
    shown: Vec<(String, Vec<String>)>,
}

/// What the pages say of one name.
#[derive(Default)]
struct Subject<'a> {
    /// The name as each page that links it writes it.
    linked: BTreeMap<&'a str, String>,
    /// The targets that can be a file.
    files: BTreeSet<String>,
    /// The pages with a frame of it, by path, and the places of the frames there.
    told: Vec<(usize, usize)>,
}

/// Whether a target with a `/` is a path (`vault.slashed_path_check`).
struct Paths<'c> {
    corpus: &'c Corpus<'c>,
    folders: HashSet<String>,
    linked: &'c HashSet<String>,
}

impl Paths<'_> {
    fn is_path(&self, target: &str) -> Result<bool, Reason> {
        let prefix = self.corpus.prefix();
        if !prefix.is_empty() && target.starts_with(prefix) {
            return Ok(true);
        }
        let Some((head, rest)) = target.split_once('/').filter(|(head, _)| !head.is_empty()) else { return Ok(false) };
        let head = fold::label_key(head).ok_or(Reason::NameUnresolved)?;
        Ok((!rest.contains('/') && self.linked.contains(&head)) || self.folders.contains(&head))
    }

    /// `entity_recurrence.link_name`.
    fn name<'t>(&self, target: &'t str) -> Result<&'t str, Reason> {
        Ok(match target.rsplit_once('/') {
            Some((_, name)) if self.is_path(target)? => name,
            _ => target,
        })
    }
}

/// Refuses a text with a letter that the worker's Unicode knows otherwise, also in the form that Python compares.
fn known(rules: &Rules, text: &str) -> Result<(), Reason> {
    let assigned = |text: &str| require_assigned(rules.unicode, text).map_err(|_| Reason::NameUnresolved);
    if text.is_ascii() {
        return Ok(());
    }
    assigned(text)?;
    assigned(&nfkc(text))
}

/// The names that are the page's own (`entity_recurrence._self_identities`).
fn own(page: &Page) -> BTreeSet<String> {
    BTreeSet::from([key(&page.title), key(split_suffix(leaf(&page.path)).0)])
}

/// `entity_recurrence._source_refs`.
fn sources(rules: &Rules, page: &Page) -> Result<BTreeSet<String>, Reason> {
    static LINK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]").expect("the pattern of a link"));
    fn texts<'v>(value: &'v Y, found: &mut Vec<&'v str>) {
        match value {
            Y::Str(text) => found.push(text),
            Y::Seq(items) => items.iter().for_each(|item| texts(item, found)),
            _ => {}
        }
    }
    let mut written = Vec::new();
    if let Some(value) = page.front.get("sources") {
        texts(value, &mut written);
    }
    let mut keys = BTreeSet::new();
    let mut add = |text: &str| keys.insert(key(strip(text).strip_suffix(".md").unwrap_or(strip(text))));
    for text in written {
        known(rules, text)?;
        let mut named = LINK.captures_iter(text).peekable();
        if named.peek().is_none() {
            add(text);
        }
        named.for_each(|link| {
            add(&link[1]);
        });
    }
    keys.remove("");
    Ok(keys)
}

/// The key of a set of Sources.
fn source_key<'k>(sources: impl IntoIterator<Item = &'k String>) -> String {
    format!("source:{}", digest(&J::Arr(sources.into_iter().map(J::str).collect())))
}

/// `entity_recurrence._origin_ref` of a page without a Source.
fn session(rules: &Rules, page: &Page) -> Result<String, Reason> {
    for name in &rules.sessions {
        let Some(value) = page.front.get(name).filter(|value| truthy(value)) else { continue };
        let value = written(value).ok_or(Reason::PageUnported)?;
        known(rules, &value)?;
        let value = key(&value);
        if !value.is_empty() {
            return Ok(format!("session:{value}"));
        }
    }
    Ok(format!("page:{}", key(&page.path)))
}

/// The root of a place in a forest of places, each of which leads to a lower one or to itself.
fn root(parents: &mut [usize], mut at: usize) -> usize {
    while parents[at] != at {
        parents[at] = parents[parents[at]];
        at = parents[at];
    }
    at
}

fn join(parents: &mut [usize], left: usize, right: usize) {
    let (left, right) = (root(parents, left), root(parents, right));
    parents[left.max(right)] = left.min(right);
}

/// `provenance.origin_keys`: pages that share a Source have one origin.
fn origins(pages: &[&Teller]) -> Vec<String> {
    let mut parents: Vec<usize> = (0..pages.len()).collect();
    let mut first: HashMap<&String, usize> = HashMap::new();
    for (at, page) in pages.iter().enumerate() {
        for source in &page.sources {
            let other = *first.entry(source).or_insert(at);
            join(&mut parents, at, other);
        }
    }
    let mut together: HashMap<usize, BTreeSet<&String>> = HashMap::new();
    for (at, page) in pages.iter().enumerate() {
        together.entry(root(&mut parents, at)).or_default().extend(&page.sources);
    }
    let origin = |(at, page): (usize, &&Teller)| match page.sources.is_empty() {
        true => page.origin.clone(),
        false => source_key(together[&root(&mut parents, at)].iter().copied()),
    };
    pages.iter().enumerate().map(origin).collect()
}

impl Rules {
    /// `entity_recurrence.counts_as_evidence`, less the access file, which excludes no page here.
    fn counts(&self, corpus: &Corpus, page: &Page) -> Result<bool, Reason> {
        if corpus.loader.silence.covers(&page.path) {
            return Ok(false);
        }
        Ok(status_class(self.statuses.as_ref(), page.front.get("status"))?.is_none_or(|class| self.counted.contains(class)))
    }

    /// `provenance.withheld_prose`.
    fn prose(&self, corpus: &Corpus, page: &Page) -> Option<String> {
        let below = corpus.below(&page.path);
        if !carriers::may_carry(&page.body) || self.captures.iter().any(|folder| below.starts_with(folder)) {
            return None;
        }
        let letters: Vec<char> = page.body.chars().collect();
        Some(carriers::removed(&letters, &carriers::reserved(&letters)).into_iter().collect())
    }

    fn recurs(&self, rows: &[Row]) -> bool {
        let count = |of: fn(&Row<'_>) -> String| rows.iter().map(of).collect::<HashSet<_>>().len();
        count(|row| row.page.to_owned()) >= self.fewest_pages
            && count(|row| row.origin.clone()) >= self.fewest_origins
            && count(|row| row.frame.facet.clone()) >= self.fewest_facets
    }

    /// `entity_recurrence._qualifies`.
    fn qualifies(&self, rows: &[Row], is_known: bool) -> bool {
        self.recurs(rows) && (is_known || rows.iter().any(|row| self.witnesses.contains(row.frame.kind)))
    }

    /// `entity_recurrence._incompatible_components`: the groups of rows that tell of different things by one name.
    fn apart<'f>(&self, rows: &[Row<'f>], is_known: bool) -> Vec<Vec<Row<'f>>> {
        let mut parents: Vec<usize> = (0..rows.len()).collect();
        let mut first: HashMap<(u8, &str), usize> = HashMap::new();
        for (at, row) in rows.iter().enumerate() {
            let families = row.frame.families.iter().map(|family| (2, family.as_str()));
            let anchor = row.frame.anchor.as_deref().map(|anchor| (1, anchor));
            for known in [(0, row.frame.facet.as_str())].into_iter().chain(anchor).chain(families) {
                let other = *first.entry(known).or_insert(at);
                join(&mut parents, at, other);
            }
        }
        let mut groups: BTreeMap<usize, Vec<Row>> = BTreeMap::new();
        for (at, row) in rows.iter().enumerate() {
            groups.entry(root(&mut parents, at)).or_default().push(row.clone());
        }
        // The rows stand by page and context, so the groups stand in the order of their first ones.
        let groups: Vec<Vec<Row>> = groups.into_values().filter(|group| self.qualifies(group, is_known)).collect();
        let families = |group: &[Row<'f>]| -> HashSet<&'f str> {
            group.iter().flat_map(|row| &row.frame.families).map(String::as_str).collect()
        };
        let anchors = |group: &[Row<'f>]| -> HashSet<&'f str> { group.iter().filter_map(|row| row.frame.anchor.as_deref()).collect() };
        let parted = |left: &HashSet<&str>, right: &HashSet<&str>| {
            !left.is_empty() && !right.is_empty() && left.is_disjoint(right)
        };
        let told: Vec<_> = groups.iter().map(|group| (families(group), anchors(group))).collect();
        let is_apart = told.iter().enumerate().any(|(at, left)| {
            told[at + 1..].iter().any(|right| parted(&left.0, &right.0) || parted(&left.1, &right.1))
        });
        if is_apart { groups } else { Vec::new() }
    }
}

impl Teller<'_> {
    fn links(&self, rules: &Rules) -> &Links {
        self.links.get_or_init(|| {
            let body = self.prose.as_deref().unwrap_or(&self.page.body);
            let mut read = Units::default();
            note_relations(&lines(body), &mut read);
            let mut relations = HashSet::new();
            for note in read.notes {
                let is_formed = note.canonical && note.raw_kind.as_ref() == Some(&note.kind);
                if is_formed && rules.relations.contains(&note.kind) && !note.target.is_empty() {
                    relations.insert(key(&note.target));
                    relations.insert(key(note.target.rsplit('/').next().unwrap_or_default()));
                }
            }
            let shown = linked(body).into_iter();
            Links {
                relations,
                shown: shown.map(|(text, part)| (text, targets(part).into_iter().map(|(target, _)| target).collect())).collect(),
            }
        })
    }

    /// `entity_recurrence._connected`: whether the page links what this frame tells to the entity.
    fn connects(&self, rules: &Rules, paths: &Paths, frame: &Frame, entity: &Entity) -> Result<bool, Reason> {
        let mut names = entity.identities.clone();
        names.insert(key(entity.path.strip_suffix(".md").unwrap_or(&entity.path)));
        names.insert(key(split_suffix(leaf(&entity.path)).0));
        let links = self.links(rules);
        if names.iter().any(|name| links.relations.contains(name)) {
            return Ok(true);
        }
        // The cut of a long text can end at a space.
        for target in links.shown.iter().filter(|(text, _)| text == strip(&frame.excerpt)).flat_map(|(_, targets)| targets) {
            if names.contains(&key(paths.name(target)?)) || names.contains(&key(target)) {
                return Ok(true);
            }
        }
        Ok(false)
    }
}

/// The files that have a name. Python takes a name that several have for one that is written down (`page_exists`).
fn holders(resolver: &Resolver, name: &str) -> Result<Vec<String>, Reason> {
    Ok(match resolver.target(name)? {
        Named::Nothing => Vec::new(),
        Named::One(path) => vec![path],
        Named::Several(paths) => paths,
    })
}

pub fn check(corpus: &Corpus, rules: &Rules, is_alone: bool) -> Result<Outcome, Reason> {
    inert(rules)?;
    if !rules.curated.is_empty() {
        return Err(Reason::VaultLayout);
    }
    // Alone, Python takes the pages from the files of the vault, and also those that hold a part of a Source's text.
    if is_alone && corpus.parted()? {
        return Err(Reason::PageUnported);
    }
    let registry = rules.registry.as_ref().ok_or(Reason::RegistrySkew)?;
    let mut counted = registry.held(corpus)?;
    let folder = format!("{}{}/", corpus.prefix(), registry.root);
    let mut index = Index::default();
    let mut resolver = Resolver::new(corpus);
    let mut paths = Paths { corpus, folders: HashSet::new(), linked: &registry.linked };
    for page in corpus.pages()? {
        corpus.live()?;
        if is_alone && corpus.entry(&page.path)? != Entry::File {
            return Err(Reason::VaultLayout);
        }
        known(rules, &page.title)?;
        known(rules, &page.path)?;
        resolver.enter(&page.path, &page.title);
        // Each page counts: what it tells, or that it has a name already.
        counted.push(page.path.clone());
        if let Some((top, _)) = corpus.managed(&page.path).and_then(|below| below.split_once('/')) {
            paths.folders.insert(fold::label_key(top).ok_or(Reason::NameUnresolved)?);
        }
        if let Some(below) = page.path.strip_prefix(&folder) {
            index.entities.extend(registry.entity(rules, page, below)?);
        }
    }
    for name in corpus.names()? {
        corpus.live()?;
        if corpus.page(&name.path)?.is_none() {
            resolver.file(&name.path);
        }
    }
    index.sort();
    // Python has no frame at all without a noun and without an entity.
    let has_frames = !registry.cues.is_empty() || !index.entities.is_empty();
    let reader = Reader::new(&rules.grammar, &registry.cues, &rules.articles, &rules.speakers, index.anchors())?;

    let mut tellers: Vec<Teller> = Vec::new();
    let mut subjects: BTreeMap<String, Subject> = BTreeMap::new();
    let mut met: HashMap<String, bool> = HashMap::new();
    // A file that settles a name need not be a page of the store.
    let mut settling: Vec<String> = Vec::new();
    let mut is_known = |name: &str| -> Result<bool, Reason> {
        if let Some(known) = met.get(name) {
            return Ok(*known);
        }
        let holders = holders(&resolver, name)?;
        let known = !holders.is_empty();
        settling.extend(holders);
        met.insert(name.to_owned(), known);
        Ok(known)
    };
    let mut pages: Vec<&Page> = corpus.pages()?.iter().filter(|page| !page.path.starts_with(&folder)).collect();
    pages.sort_by(|left, right| left.path.cmp(&right.path));
    for page in pages {
        corpus.live()?;
        if !rules.counts(corpus, page)? {
            continue;
        }
        if !corpus.single_ends(&page.path)? {
            return Err(Reason::PageUnported);
        }
        known(rules, &page.body)?;
        let prose = rules.prose(corpus, page);
        let body = prose.as_deref().unwrap_or(&page.body);
        let own = own(page);
        if !rules.navigation.contains(leaf(&page.path)) {
            for (target, is_file) in targets(body).into_iter().collect::<BTreeSet<_>>() {
                let name = paths.name(&target)?;
                let identity = key(name);
                if identity.is_empty() || own.contains(&identity) || is_known(&target)? || (name != target && is_known(name)?) {
                    continue;
                }
                let subject = subjects.entry(identity).or_default();
                let written = subject.linked.entry(&page.path).or_insert_with(|| name.to_owned());
                if name < written.as_str() {
                    *written = name.to_owned();
                }
                if is_file {
                    subject.files.insert(target);
                }
            }
        }
        let frames = if has_frames { reader.read(body, &own) } else { Vec::new() };
        if !frames.is_empty() {
            for (at, frame) in frames.iter().enumerate() {
                subjects.entry(frame.identity.clone()).or_default().told.push((tellers.len(), at));
            }
            let sources = sources(rules, page)?;
            let origin = if sources.is_empty() { session(rules, page)? } else { String::new() };
            tellers.push(Teller { page, prose, sources, origin, frames, links: OnceCell::new() });
        }
    }

    let mut findings = Vec::new();
    for (identity, subject) in &subjects {
        corpus.live()?;
        let mut is_linked = subject.linked.len() >= rules.fewest_linking;
        for target in subject.files.iter().filter(|_| is_linked) {
            let below = corpus.below(target).trim_start_matches('/');
            if corpus.attached(target.trim_start_matches('/'))? || corpus.attached(&format!("{}{below}", corpus.prefix()))? {
                is_linked = false;
                break;
            }
        }
        let matches = index.matches(identity);
        is_linked &= matches.is_empty();

        let mut places: Vec<usize> = subject.told.iter().map(|(teller, _)| *teller).collect();
        places.dedup();
        let origins = origins(&places.iter().map(|at| &tellers[*at]).collect::<Vec<_>>());
        let origins: HashMap<usize, String> = places.into_iter().zip(origins).collect();
        let mut rows: Vec<(usize, Row)> = subject
            .told
            .iter()
            .map(|(teller, at)| {
                let told = &tellers[*teller];
                (*teller, Row { page: &told.page.path, origin: origins[teller].clone(), frame: &told.frames[*at] })
            })
            .collect();
        rows.sort_by(|(_, left), (_, right)| (left.page, &left.frame.context).cmp(&(right.page, &right.frame.context)));
        let (tellers_of, rows): (Vec<usize>, Vec<Row>) = rows.into_iter().unzip();
        let is_told = rules.qualifies(&rows, !matches.is_empty());
        let near = index.near(identity);
        if !is_told {
            if is_linked {
                findings.push(told::linked(rules, identity, &subject.linked, &near));
            }
            continue;
        }
        let apart = rules.apart(&rows, !matches.is_empty());
        let (state, loose) = match matches[..] {
            [_, _, ..] => (told::State::Ambiguous, rows.clone()),
            _ if !apart.is_empty() => (told::State::Ambiguous, rows.clone()),
            [entity] => {
                let mut loose = Vec::new();
                for (teller, row) in tellers_of.iter().zip(&rows) {
                    if !tellers[*teller].connects(rules, &paths, row.frame, entity)? {
                        loose.push(row.clone());
                    }
                }
                if loose.is_empty() {
                    continue;
                }
                (told::State::Hydration, loose)
            }
            [] => (told::State::Promotion, rows.clone()),
        };
        let linked = is_linked.then_some(());
        let found = told::Found { identity, state, rows, loose, apart, matches, near, linked: &subject.linked };
        findings.push(found.finding(rules, &registry.fingerprint, linked.is_some()));
    }
    corpus.counted.borrow_mut().extend(counted.into_iter().chain(settling));
    Ok(Outcome::from(findings))
}
