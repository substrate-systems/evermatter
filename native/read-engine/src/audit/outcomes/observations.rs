//! `audit._check_unreflected_observations`: pages that a collection declares as its own and that none of its records
//! reflects. A page of the last days gives a finding; the older ones of a collection give one together.

use std::collections::hash_map::Entry;
use std::collections::{BTreeSet, HashMap, HashSet};

use regex::Regex;
use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::calendar::{self, Day, MICROSECONDS_PER_DAY};
use crate::derive::unicode::{casefold, nfkc, require_assigned, strip};
use crate::fold;
use crate::json::J;
use crate::links::{self, SCHEMES};
use crate::note::routing::Routing;
use crate::protocol::Reason;
use crate::read::{self, py_strip, Identity};
use crate::records::{Collection, Kind, Spec};
use crate::review::stale::LINK;
use crate::save::Refusal;
use crate::units::{self, status_class, Units, Vocabulary};
use crate::yaml::Y;

use super::super::corpus::{written, Page};
use super::super::dates::days::seconds;
use super::super::finding::{Finding, Outcome};
use super::super::header;
use super::super::holds as truthy;
use super::super::links::lineage::canon;
use super::claims::{self, Target, TAGS};
use super::recurring::{folded, Sets};
use super::tracked::{self, Tracked};
use super::{digest, quoted, signal, text, Shelf, State, RECORDS};

pub const CATEGORY: &str = "unreflected_observations";

/// The facet that the units of a page add to.
const CATEGORIES: &str = "category";
const MICROSECONDS: i64 = 1_000_000;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The worker's clock, with its fraction of a second.
    now: String,
    lookback_days: i64,
    grace_hours: i64,
    /// The most older pages of one collection that one pass reads, and how many of them a finding names.
    most_read: usize,
    named: usize,
    /// The folders of the pages that count, and the one of evidence, whose pages say in one section what they show.
    pub areas: Vec<String>,
    evidence: String,
    section: String,
    /// The fields that date a page, and those that name the file beside it.
    dates: Vec<String>,
    companion: String,
    artifact: String,
    /// The lifecycle class of each spelling of a page's status. None while the vault's own have a fault.
    pub statuses: Option<HashMap<String, String>>,
    /// None while a registry of the vault has a fault.
    pub units: Option<Vocabulary>,
    pub claims: claims::Rules,
    pub tracked: tracked::Rules,
}

/// One page that may belong to a collection.
struct Seen<'a> {
    page: &'a Page,
    reference: String,
    /// Microseconds since the first day of the calendar.
    at: i64,
    artifact: Option<String>,
    /// Whether it is older than the look back and has no entry of its own.
    is_older: bool,
}

/// The look back of one collection.
struct Scan<'a> {
    start: &'a str,
    budget: usize,
    last: &'a str,
    exhausted: bool,
    found: BTreeSet<usize>,
}

/// What the records of one collection name.
struct Reflected {
    /// Each text of a link as stored, and the key of each page that one means.
    texts: HashSet<String>,
    pages: HashSet<String>,
    /// Each value of the natural key.
    keys: HashSet<String>,
}

/// `audit._observation_moment`: the latest date that the header states.
fn moment(page: &Page, dates: &[String]) -> Result<Option<i64>, Reason> {
    let mut latest = None;
    for name in dates {
        latest = latest.max(match page.front.get(name) {
            Some(Y::Time(text)) if text.contains('T') => {
                // Python takes a time without a zone for one in UTC.
                let zoned = text.split_once('T').is_some_and(|(_, time)| time.contains(['Z', '+', '-']));
                let at = calendar::instant(&if zoned { text.clone() } else { format!("{text}Z") });
                Some(at.ok_or(Reason::PageUnported)?)
            }
            Some(Y::Time(text)) => Some(midnight(calendar::iso_date(text).ok_or(Reason::PageUnported)?)),
            Some(Y::Str(text)) => stated(py_strip(text))?,
            _ => None,
        });
    }
    // Python drops the fraction of a second.
    Ok(latest.map(|at| at - at % MICROSECONDS))
}

fn midnight(day: Day) -> i64 {
    (day.ordinal() - 1) * MICROSECONDS_PER_DAY
}

/// `temporal.parse` of a text. Refuses a time that not every supported Python reads alike.
fn stated(text: &str) -> Result<Option<i64>, Reason> {
    if let Some(day) = calendar::iso_date(text) {
        return Ok(Some(midnight(day)));
    }
    let starts = |length| text.get(..length).and_then(calendar::iso_date).is_some();
    if ![7, 8, 10].into_iter().any(starts) {
        return Ok(None);
    }
    if calendar::is_iso_datetime(text) != Some(true) {
        return Err(Reason::PageUnported);
    }
    let (day, time) = text.split_once(['T', ' ']).ok_or(Reason::PageUnported)?;
    let day = calendar::iso_date(day).ok_or(Reason::PageUnported)?;
    let (clock, zone) = time.split_at(time.find(['Z', '+', '-']).unwrap_or(time.len()));
    let offset = match zone {
        "" | "Z" => 0,
        _ => seconds(&zone[1..]) * if zone.starts_with('-') { -1 } else { 1 },
    };
    let clock = seconds(clock.split(['.', ',']).next().unwrap_or_default());
    let at = midnight(day) + (clock - offset) * MICROSECONDS;
    if (0..calendar::COORDINATE_LIMIT).contains(&at) { Ok(Some(at)) } else { Err(Reason::PageUnported) }
}

/// `datetime.isoformat()` of a whole second in UTC.
fn iso(at: i64) -> Result<String, Reason> {
    let day = Day::from_ordinal(at / MICROSECONDS_PER_DAY + 1).ok_or(Reason::PageUnported)?;
    let clock = at % MICROSECONDS_PER_DAY / MICROSECONDS;
    Ok(format!("{}T{:02}:{:02}:{:02}+00:00", day.iso(), clock / 3600, clock / 60 % 60, clock % 60))
}

/// `ParsedPage.tags`.
pub fn tags(page: &Page) -> Result<Vec<String>, Reason> {
    let Some(Y::Seq(items)) = page.front.get(TAGS) else { return Ok(Vec::new()) };
    let tag = |item| written(item).and_then(|tag| fold::lower(&tag)).ok_or(Reason::PageUnported);
    items.iter().map(tag).collect()
}

/// The plain values of some fields that say anything (`audit._observation_page_signal`).
fn strings(page: &Page, names: &[String]) -> Result<Vec<String>, Reason> {
    let mut found = Vec::new();
    for value in names.iter().filter_map(|name| page.front.get(name)) {
        let items = match value {
            Y::Str(_) => std::slice::from_ref(value),
            Y::Seq(items) => items,
            _ => continue,
        };
        for item in items.iter().filter(|item| matches!(item, Y::Str(_) | Y::Int(_) | Y::Float(_) | Y::Bool(_))) {
            let item = header::text_of(item)?;
            if !py_strip(&item).is_empty() {
                found.push(item);
            }
        }
    }
    Ok(found)
}

fn texts(items: &[String]) -> Y {
    Y::Seq(items.iter().cloned().map(Y::Str).collect())
}

/// The text below the first heading `section`, up to the next one of its level.
fn described<'t>(body: &'t str, section: &str) -> Option<&'t str> {
    let starts = |at: usize| at == 0 || body.as_bytes()[at - 1] == b'\n';
    for (at, _) in body.match_indices(section).filter(|(at, _)| starts(*at)) {
        let rest = &body[at + section.len()..];
        let blank = &rest[..rest.len() - rest.trim_start_matches(fold::is_space).len()];
        // The pattern takes every blank line before the text.
        let Some(end) = blank.rfind('\n') else { continue };
        let text = &rest[end + 1..];
        let opens = |at: &usize| *at == 0 || text.as_bytes()[at - 1] == b'\n';
        let next = text.match_indices("## ").map(|(at, _)| at).find(opens);
        return Some(&text[..next.unwrap_or(text.len())]);
    }
    None
}

/// The facets of a page that its header alone gives (`audit._backfill_prefilter`).
fn prefiltered(state: &State, page: &Page, tags: &[String]) -> Result<Sets, Reason> {
    let mut found = Sets::new();
    let mut add = |key: &str, values: BTreeSet<String>| {
        if !values.is_empty() {
            found.insert(key.to_owned(), values);
        }
    };
    let headed = state.facets.iter().filter(|facet| facet.key != TAGS);
    for facet in headed {
        for (key, values) in super::recurring::facets(&state.words, std::slice::from_ref(facet), &page.front)? {
            add(&key, values);
        }
    }
    add(TAGS, folded(&state.words, &texts(tags))?);
    Ok(found)
}

fn meets(facets: &Sets, key: &str, allowed: &BTreeSet<String>) -> bool {
    facets.get(key).is_some_and(|held| !held.is_disjoint(allowed))
}

struct Check<'s, 'a> {
    shelf: &'s Shelf<'a>,
    state: &'s State,
    rules: &'s Rules,
    link: Regex,
}

impl<'a> Check<'_, 'a> {
    /// Whether the page counts at all, and what tells it from the others.
    fn seen(&self, page: &'a Page) -> Result<Option<Seen<'a>>, Reason> {
        let (rules, corpus) = (self.rules, self.shelf.corpus);
        let evidence = page.path.starts_with(&rules.evidence);
        if !evidence && !rules.areas.iter().any(|area| page.path.starts_with(area)) {
            return Ok(None);
        }
        if status_class(rules.statuses.as_ref(), page.front.get("status"))?.is_some_and(|class| class != "live") {
            return Ok(None);
        }
        let Identity::Valid(id) = read::identity(&page.front, &corpus.reader.state.names.identity_keys)? else {
            return Ok(None);
        };
        let artifact = match page.front.get(&rules.companion).and_then(|companion| companion.get(&rules.artifact)) {
            value if !header::holds(value) => None,
            Some(Y::Str(path)) if links::unschemed(py_strip(path)).is_none() => Some(path.clone()),
            _ => return Err(Reason::PageUnported),
        };
        let reference = links::emitted(&format!("{}{}{id}", SCHEMES[0], links::PAGE));
        Ok(moment(page, &rules.dates)?.map(|at| Seen { page, reference, at, artifact, is_older: false }))
    }

    /// `audit._observation_page_signal` and the route that it gives. None where no collection takes the page.
    fn routed(&self, routing: &Routing, targets: &[Target], page: &Page, tags: Vec<String>) -> Result<Option<J>, Reason> {
        let (state, corpus) = (self.state, self.shelf.corpus);
        let mut facets = Vec::new();
        for facet in &state.facets {
            let values = if facet.key == TAGS { tags.clone() } else { strings(page, &facet.fields)? };
            facets.push((facet.key.as_str(), values));
        }
        let mut header = Sets::new();
        for (key, values) in &facets {
            header.insert((*key).to_owned(), folded(&state.words, &texts(values))?);
        }
        // The units give words and categories alone. Without a facet that a collection declares, no words lead to it.
        let can_hold = |target: &Target| {
            target.declares.iter().any(|(key, allowed)| key == CATEGORIES || meets(&header, key, allowed))
        };
        if !targets.iter().any(can_hold) {
            return Ok(None);
        }
        if !corpus.single_ends(&page.path)? {
            return Err(Reason::PageUnported);
        }
        let mut words = vec![page.title.clone()];
        words.extend(tags);
        if page.path.starts_with(&self.rules.evidence) {
            words.extend(described(&page.body, &self.rules.section).map(str::to_owned));
        } else {
            let vocabulary = self.rules.units.as_ref().ok_or(Reason::RegistrySkew)?;
            // The units of a page that only the disk has are in its text alone.
            let sha256 = self.stored(&page.path)?.ok_or(Reason::DerivationBehind)?;
            let parent = units::vault_ref(&page.path);
            let source =
                units::Source { path: &page.path, sha256: &sha256, revision: page.revision, body: &page.body, parent };
            let read = Units::read(corpus.reader, vocabulary, source)?;
            words.extend(read.units.iter().flat_map(|unit| unit.tags.iter().cloned()));
            for (_, values) in facets.iter_mut().filter(|(key, _)| *key == CATEGORIES) {
                values.extend(read.units.iter().flat_map(|unit| unit.categories.iter().cloned()));
            }
        }
        let found = routing.find(corpus.reader.conn, words.iter().map(String::as_str), facets);
        let (found, _) = found.map_err(|refusal| match refusal {
            Refusal::Engine(reason) => reason,
            _ => corpus.control.refusal(Reason::StoreError),
        })?;
        Ok(found.map(|found| routing.answer(&found)))
    }

    fn stored(&self, path: &str) -> Result<Option<String>, Reason> {
        let reader = self.shelf.corpus.reader;
        reader
            .conn
            .prepare_cached("SELECT sha256 FROM store_pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
            .map_err(reader.fail(Reason::StoreError))
    }

    /// `audit._record_observation_support` of each record, turned round: what a page must have to be reflected.
    fn reflected(&self, collection: &Collection) -> Result<Reflected, Reason> {
        let corpus = self.shelf.corpus;
        let mut found = Reflected { texts: HashSet::new(), pages: HashSet::new(), keys: HashSet::new() };
        let link = |spec: &Spec| {
            spec.kind == Kind::Link
                || (spec.kind == Kind::Array && spec.items.as_ref().is_some_and(|items| items.kind == Kind::Link))
        };
        let linking: Vec<&String> =
            collection.fields.iter().filter(|(name, spec)| link(spec) || name == "sources").map(|(name, _)| name).collect();
        self.shelf.rows(collection, RECORDS, |row| {
            self.shelf.rests_on(&row.path);
            for value in linking.iter().filter_map(|name| row.values.get(name)) {
                let items = match value {
                    J::Arr(items) => items,
                    value => std::slice::from_ref(value),
                };
                for item in items.iter().filter(|item| truthy(item)) {
                    let item = text(item)?;
                    let item = py_strip(&item);
                    found.texts.insert(links::stored(item));
                    found.pages.insert(canon(corpus, item)?);
                    for link in self.link.captures_iter(item) {
                        found.pages.insert(canon(corpus, &link[1])?);
                    }
                }
            }
            for value in collection.natural_key.iter().filter_map(|name| row.values.get(name)).filter(|value| truthy(value)) {
                found.keys.insert(self.plain(&text(value)?)?);
            }
            Ok(())
        })?;
        Ok(found)
    }

    /// NFKC, less the space around it, and casefold.
    fn plain(&self, text: &str) -> Result<String, Reason> {
        let version = self.state.words.unicode.ok_or(Reason::BadFrame)?;
        require_assigned(version, text).map_err(|_| Reason::NameUnresolved)?;
        Ok(casefold(strip(&nfkc(text))))
    }

    /// Whether a record of the collection links the page, or has one of the words as its key.
    fn reflects(&self, reflected: &Reflected, seen: &Seen, words: &[String]) -> Result<bool, Reason> {
        let mut names = vec![seen.page.path.as_str()];
        names.extend(seen.artifact.as_deref().map(py_strip).filter(|path| !path.is_empty()));
        if reflected.texts.contains(&links::stored(&seen.reference)) {
            return Ok(true);
        }
        for name in names {
            if reflected.texts.contains(name) || reflected.pages.contains(&canon(self.shelf.corpus, name)?) {
                return Ok(true);
            }
        }
        for word in words {
            if reflected.keys.contains(&self.plain(word)?) {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// `audit.unreflected_observation_component`.
    fn finding(&self, target: &Target, seen: &Seen, words: &[String], held: &[String]) -> Result<Option<Finding>, Reason> {
        if words.len() < 2 && held.is_empty() {
            return Ok(None);
        }
        let list = |items: &[String]| J::Arr(items.iter().map(J::str).collect());
        let mut signed =
            vec![J::str(target.listed.id.as_str()), J::Str(links::stored(&seen.reference)), list(words)];
        if !held.is_empty() {
            signed.push(list(held));
        }
        let mut signed_text = String::new();
        J::Arr(signed).write_compact(&mut signed_text, false);
        let (reference, title) = (quoted(&seen.reference)?, quoted(&target.title)?);
        let detail = match held.is_empty() {
            false => format!(
                "Observation {reference} satisfies the declared membership of {title} and has no reflecting record."
            ),
            true => format!(
                "Observation {reference} matches {} claimed term(s) in {title} and has no reflecting record.",
                words.len(),
            ),
        };
        let due = iso(seen.at + self.rules.grace_hours * 3600 * MICROSECONDS)?;
        let mut meta = vec![
            ("signal_version", J::Str(digest(&signed_text))),
            ("review_partition", J::str(target.listed.id.as_str())),
            ("due_since", J::Str(due)),
            ("collection", J::str(target.listed.path.as_str())),
            ("collection_id", J::str(target.listed.id.as_str())),
            ("observation_ref", J::str(seen.reference.as_str())),
            ("matched_terms", list(words)),
        ];
        if !held.is_empty() {
            meta.push(("matched_predicates", list(held)));
        }
        Ok(Some(Finding {
            category: CATEGORY,
            severity: "info",
            path: seen.page.path.clone(),
            detail,
            proposed_fix: Some(
                "Review the observation and, if it records durable state, append or update the matching collection \
                 record with a source link. Nothing is auto-written."
                    .to_owned(),
            ),
            paths: vec![target.listed.path.clone()],
            meta: Some(J::obj(meta)),
            decided_by: Vec::new(),
        }))
    }

    /// `audit.backfill_component` of pages that come by their moment and path.
    fn grouped(&self, target: &Target, pages: &[&Seen], truncated: bool) -> Result<Finding, Reason> {
        let signed = ["backfill", target.listed.id.as_str(), target.signal.as_str()].map(J::str);
        let refs = pages.iter().take(self.rules.named).map(|seen| J::str(seen.reference.as_str())).collect();
        let count = pages.len();
        let meta = J::obj([
            ("signal_version", J::Str(signal(&J::Arr(signed.to_vec())))),
            ("review_partition", J::str("backfill")),
            ("due_since", J::str(self.state.undated.as_str())),
            ("collection", J::str(target.listed.path.as_str())),
            ("collection_id", J::str(target.listed.id.as_str())),
            ("count", J::Int(count as i64)),
            ("truncated", J::Bool(truncated)),
            ("refs", J::Arr(refs)),
        ]);
        Ok(Finding {
            category: CATEGORY,
            severity: "info",
            path: target.listed.path.clone(),
            detail: format!(
                "{}{count} existing observation(s) match the claims of {} and no record reflects them.",
                if truncated { "At least " } else { "" }, quoted(&target.title)?,
            ),
            proposed_fix: Some(
                "Ask the user once, in their own terms, whether to file the named observations in this collection, at \
                 every prominence; file each one, citing it in sources, only on a yes. Nothing is auto-written."
                    .to_owned(),
            ),
            paths: Vec::new(),
            meta: Some(meta),
            decided_by: pages.iter().map(|seen| seen.page.path.clone()).collect(),
        })
    }
}

/// The texts of one list of a route.
fn listed(route: &J, name: &str) -> Result<Vec<String>, Reason> {
    let Some(J::Arr(items)) = route.get(name) else { return Ok(Vec::new()) };
    items.iter().map(text).collect()
}

pub fn check(shelf: &Shelf, state: &State, rules: &Rules, tracked: &Tracked) -> Result<Outcome, Reason> {
    let corpus = shelf.corpus;
    let targets = claims::targets(shelf, state, &rules.claims)?;
    if targets.is_empty() {
        return Ok(Outcome::default());
    }
    let routing = claims::routing(&rules.claims, &targets, state.words.unicode.ok_or(Reason::BadFrame)?)?;
    let now = calendar::instant(&rules.now).ok_or(Reason::BadFrame)?;
    let check = Check { shelf, state, rules, link: Regex::new(LINK).map_err(|_| Reason::BadFrame)? };
    // Each collection goes on where its last look back stopped, unless another rule found what it carries.
    let scan = |target: &Target| {
        let outdated = tracked.groups.get(&target.listed.path).is_some_and(|group| group.signal.is_none());
        let start = tracked.cursors.get(&format!("{}:{}", target.listed.id, target.signal)).filter(|_| !outdated);
        let start = start.map(String::as_str).unwrap_or_default();
        Scan { start, budget: rules.most_read, last: "", exhausted: false, found: BTreeSet::new() }
    };
    let mut scans: Vec<Scan> = targets.iter().map(scan).collect();
    let mut reflected: HashMap<usize, Reflected> = HashMap::new();
    // By path, as the pages come.
    let mut pages_seen: Vec<Seen> = Vec::new();
    let mut findings = Vec::new();
    let mut pages: Vec<&Page> = corpus.pages()?.iter().collect();
    pages.sort_unstable_by(|left, right| left.path.cmp(&right.path));
    for page in pages {
        corpus.live()?;
        let Some(mut seen) = check.seen(page)? else { continue };
        let age = now - seen.at;
        if age < 0 {
            continue;
        }
        seen.is_older =
            age > rules.lookback_days * MICROSECONDS_PER_DAY && !tracked.pages.contains(&links::stored(&seen.reference));
        let historical = seen.is_older;
        pages_seen.push(seen);
        let place = pages_seen.len() - 1;
        let tags = tags(page)?;
        let mut charged = Vec::new();
        if historical {
            let facets = prefiltered(state, page, &tags)?;
            for (at, (target, scan)) in targets.iter().zip(&mut scans).enumerate() {
                // Only the units tell every category.
                let mut knowable = target.declares.iter().filter(|(key, _)| *key != CATEGORIES);
                if !knowable.all(|(key, allowed)| meets(&facets, key, allowed)) || page.path.as_str() <= scan.start {
                    continue;
                }
                if scan.budget == 0 {
                    scan.exhausted = true;
                    continue;
                }
                scan.budget -= 1;
                scan.last = &page.path;
                charged.push(at);
            }
        }
        let route = match historical && charged.is_empty() {
            true => None,
            false => check.routed(&routing, &targets, page, tags)?,
        };
        let Some(route) = route else { continue };
        let at = targets.iter().position(|target| route.get("collection") == Some(&J::str(target.listed.path.as_str())));
        let at = at.ok_or(Reason::StoreError)?;
        let (words, held) = (listed(&route, "matched_terms")?, listed(&route, "matched_predicates")?);
        // Only a whole declaration joins the group.
        if historical && (!charged.contains(&at) || held.is_empty()) {
            continue;
        }
        if let Entry::Vacant(place) = reflected.entry(at) {
            place.insert(check.reflected(&targets[at].collection)?);
        }
        let seen = &pages_seen[place];
        if check.reflects(&reflected[&at], seen, &words)? {
            continue;
        }
        if historical {
            scans[at].found.insert(place);
        } else {
            findings.extend(check.finding(&targets[at], seen, &words, &held)?);
        }
    }
    for (at, (target, scan)) in targets.iter().zip(&scans).enumerate() {
        corpus.live()?;
        let end = scan.exhausted.then_some(scan.last).filter(|end| !end.is_empty());
        let mut rows = scan.found.clone();
        let prior = tracked.groups.get(&target.listed.path).filter(|group| group.signal.as_ref() == Some(&target.signal));
        for (path, reference) in prior.iter().flat_map(|group| &group.pages) {
            // One that this pass read again has its new answer, and one that changed since has none.
            if scan.start < path.as_str() && end.is_none_or(|end| path.as_str() <= end) {
                continue;
            }
            let Ok(place) = pages_seen.binary_search_by(|seen| seen.page.path.as_str().cmp(path)) else { continue };
            let known = &pages_seen[place];
            if rows.contains(&place) || !known.is_older || links::stored(&known.reference) != links::stored(reference) {
                continue;
            }
            if let Entry::Vacant(place) = reflected.entry(at) {
                place.insert(check.reflected(&target.collection)?);
            }
            if !check.reflects(&reflected[&at], known, &[])? {
                rows.insert(place);
            }
        }
        if rows.is_empty() {
            continue;
        }
        let mut rows: Vec<&Seen> = rows.into_iter().map(|place| &pages_seen[place]).collect();
        rows.sort_by(|left, right| (left.at, &left.page.path).cmp(&(right.at, &right.page.path)));
        findings.push(check.grouped(target, &rows, end.is_some())?);
    }
    // Two findings of one path are of two collections, and Python tells them by their ids.
    let id = |finding: &Finding| match finding.told("collection_id") {
        Some(J::Str(id)) => id.clone(),
        _ => String::new(),
    };
    findings.sort_by(|left, right| (&left.path, id(left)).cmp(&(&right.path, id(right))));
    Ok(Outcome::from(findings))
}
