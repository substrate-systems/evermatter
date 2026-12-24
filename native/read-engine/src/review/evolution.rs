//! How a conclusion changed (`evolution.py`): the chain that `superseded_by` and `supersedes` link, as a timeline.

use std::cell::{OnceCell, RefCell};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;
use std::rc::Rc;
use std::sync::{Arc, OnceLock};

use regex::Regex;
use serde::Deserialize;
use serde_json::{json, Value};

use crate::fold;
use crate::json::J;
use crate::protocol::{Ceiling, Digests, Op, Principal, Reason, Record, Reply, Request};
use crate::read::{self, Reader};
use crate::resident::Resident;
use crate::search::links::{Found, Links};
use crate::search::pages::Pages;
use crate::search::timed;
use crate::search;
use crate::store::{Control, Window, STORE_FILE};
use crate::yaml::{self, Y};

use super::copies;
use super::page::{self, Loader, Text};
use super::request::{served, Args, State, DOORS};

/// The bounds and the words that `evolution` reads a chain by.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// How many versions a timeline shows, as the worker's environment sets it. Zero or less shows all.
    pub max_versions: i64,
    /// How many chains and hits a review without a limit asks for, and how many hits it asks for per chain.
    default_chains: i64,
    per_chain: i64,
    least_hits: i64,
    most_hits: i64,
    /// The status of a page that states none.
    status: String,
    /// The activity log below the managed folder, the operation that records a change, and the word that tells of one.
    log: String,
    operation: String,
    mention: String,
}

pub struct Admitted {
    read: read::State,
    search: search::State,
    review: State,
    asked: Asked,
}

enum Asked {
    Page(String),
    Topic { query: String, chains: i64, request: Box<Request>, admitted: Box<search::Admitted> },
}

pub fn admit(request: &Request, args: &Args, resident: &Arc<Resident>) -> Result<Admitted, Reason> {
    let (read, search) = search::open(request, &DOORS)?;
    let review = State::of(request)?;
    let asked = match args.text("path")? {
        Some("") => return Err(Reason::ArgsUnported),
        Some(path) => {
            args.only(&["path"])?;
            Asked::Page(path.to_owned())
        }
        None => {
            args.only(&["query", "limit"])?;
            let query = args.text("query")?.ok_or(Reason::ArgsUnported)?.to_owned();
            topic(request, &review.evolution, query, args.number("limit")?, resident)?
        }
    };
    Ok(Admitted { read, search, review, asked })
}

/// The search of `evolution.evolution`. It never reranks, and it asks for more hits than chains, because several hits
/// can lie on one chain.
fn topic(request: &Request, rules: &Rules, query: String, limit: Option<i64>, resident: &Arc<Resident>) -> Result<Asked, Reason> {
    let chains = limit.unwrap_or(rules.default_chains);
    let hits = if chains <= 0 {
        rules.most_hits
    } else {
        chains.saturating_mul(rules.per_chain).max(rules.least_hits).min(rules.most_hits)
    };
    // While the release gate acts, `search_memory` ranks a larger pool than a review does.
    if request.state.get("search").and_then(|search| search.get("release_gate")).is_none_or(|gate| !gate.is_null()) {
        return Err(Reason::Governance);
    }
    let args = json!({"query": query, "limit": hits, "options": {"rerank": false}});
    let request = asking(request, args);
    let admitted = Box::new(search::admit(&request, resident)?);
    Ok(Asked::Topic { query, chains, request: Box::new(request), admitted })
}

/// The request of the same caller for a search with these arguments.
fn asking(request: &Request, args: Value) -> Request {
    let Principal { kind, is_owner, hash, unrestricted, ceiling } = &request.principal;
    let ceiling = ceiling.as_ref().map(|ceiling| Ceiling {
        denied_scope_ids: ceiling.denied_scope_ids.clone(),
        read_view_scope: ceiling.read_view_scope.clone(),
        restricts: ceiling.restricts,
    });
    let Digests { due_state, governance, access, registry, connector_boundary } = &request.digests;
    Request {
        id: request.id.clone(),
        op: Op::Search,
        args,
        principal: Principal { kind: kind.clone(), is_owner: *is_owner, hash: hash.clone(), unrestricted: *unrestricted, ceiling },
        budget_ms: request.budget_ms,
        guard_reserve_ms: request.guard_reserve_ms,
        store: request.store.clone(),
        digests: Digests {
            due_state: due_state.clone(),
            governance: governance.clone(),
            access: access.clone(),
            registry: registry.clone(),
            connector_boundary: connector_boundary.clone(),
        },
        state: request.state.clone(),
        answers: request.answers,
        rehearsal: request.rehearsal,
    }
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window, resident: &Arc<Resident>) -> Result<Reply, Reason> {
    let Admitted { read: state, search, review, asked } = admitted;
    let control = window.control();
    read::custody_known(window, state, &control)?;
    let mut pictures = None;
    let hits = match asked {
        Asked::Topic { request, admitted, .. } => {
            let hits = found(&search::serve(request, admitted, window, resident)?)?;
            pictures = copies::pictures(window, request, admitted, resident)?;
            hits
        }
        Asked::Page(_) => Vec::new(),
    };
    let revision = window.commit_seq;
    window.read(Path::new(STORE_FILE))?;
    let window = &*window;
    let conn = window.opened(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state };
    // A review has no notice for a page whose rows are behind its bytes, as a search has.
    search::whole(&reader, search)?;
    let pages = search.pages(&reader);
    if let Asked::Topic { request, admitted, .. } = asked {
        copies::apart(window, &reader, &pages, request, admitted, pictures, resident)?;
    }
    let chains = Chains {
        loader: Loader::new(&reader, &control)?,
        links: Links::new(&reader, pages.silence()?, pages.behind()?, pages.passages),
        control: &control,
        pages: &pages,
        review,
        known: RefCell::default(),
        named: RefCell::default(),
        log: OnceCell::new(),
        records: RefCell::default(),
    };
    let reply = match asked {
        Asked::Page(path) => chains.of_page(path)?,
        Asked::Topic { query, chains: most, .. } => chains.of_topic(query, &hits, *most)?,
    };
    control.stop_reason().map_or(Ok(()), Err)?;
    // A rule that came while the chains were read can hide a page of the reply.
    read::governance_inert(&state.vault)?;
    let records = chains.records.into_inner().into_iter().map(|(path, revision)| page::record(&path, revision));
    Ok(served(request, reply, records.collect::<Vec<Record>>(), revision))
}

/// A hit of a search, and whether it shows a passage of its text.
struct Hit {
    path: String,
    quotes: bool,
}

/// The hits of a search. `search_memory` joins datasets to them and moves a recording whose timed words it quotes, and
/// the search of a review does neither. A dataset has a passage of no numbered part, and a recording that a note lists
/// shows the time of its words. The log row names the path of each hit: a detailed hit does too, but it also states its
/// place among the vectors, for which the search refuses where only that place is open.
fn found(reply: &Reply) -> Result<Vec<Hit>, Reason> {
    let logged = reply.intents.first().and_then(|row| row.get("top_k"));
    let (Some(J::Arr(hits)), Some(J::Arr(rows))) = (reply.reply.get("hits"), logged) else {
        return Err(Reason::StoreError);
    };
    if hits.len() != rows.len() {
        return Err(Reason::StoreError);
    }
    let hit = |(hit, row): (&J, &J)| {
        let quotes = hit.get("passage").is_some();
        match row.get("path") {
            Some(J::Str(path)) if hit.get("transcript_match_at").is_none() && quotes == hit.get("matched_part").is_some() => {
                Ok(Hit { path: path.clone(), quotes })
            }
            _ => Err(Reason::PageUnported),
        }
    };
    hits.iter().zip(rows).map(hit).collect()
}

/// What a timeline reads of a page.
pub struct Version {
    path: String,
    title: String,
    page_type: Option<String>,
    status: Option<String>,
    updated: String,
    body: String,
    revision: i64,
    superseded_by: Vec<String>,
    supersedes: Vec<String>,
}

pub struct Entry {
    pub title: String,
    pub date: String,
    pub operation: String,
    pub summary: String,
}

pub struct Chains<'a> {
    pub loader: Loader<'a>,
    pub links: Links<'a>,
    pub pages: &'a Pages<'a>,
    pub control: &'a Control,
    pub review: &'a State,
    pub known: RefCell<HashMap<String, Rc<Version>>>,
    /// The page that each link names, as it is written.
    pub named: RefCell<HashMap<String, Option<Rc<Version>>>>,
    pub log: OnceCell<Vec<Entry>>,
    /// The pages that the reply shows something of, or counts.
    pub records: RefCell<BTreeMap<String, i64>>,
}

impl Chains<'_> {
    /// `evolution_for_path`.
    pub fn of_page(&self, path: &str) -> Result<J, Reason> {
        let text = self.loader.named(path)?;
        self.shows(path, text.revision);
        let start = self.version(path, text)?;
        let (timelines, cut) = match self.chain(start)? {
            None => (Vec::new(), None),
            Some(chain) => {
                let (timeline, cut) = self.timeline(&chain, path, "max_versions")?;
                (vec![timeline], cut)
            }
        };
        let cut = cut.into_iter().map(J::Str).collect();
        Ok(J::obj([("target_path", J::str(path)), ("timelines", J::Arr(timelines)), ("truncation", J::Arr(cut))]))
    }

    /// `evolution`: a timeline for each chain that a hit lies on.
    fn of_topic(&self, query: &str, hits: &[Hit], most: i64) -> Result<J, Reason> {
        let mut heads = HashSet::new();
        let mut chains = Vec::new();
        for hit in hits {
            let path = &hit.path;
            let Some(start) = self.hit(hit)? else { continue };
            let Some(chain) = self.chain(start)? else { continue };
            if heads.insert(chain[chain.len() - 1].path.clone()) {
                chains.push((path, chain));
            }
        }
        let mut cuts = Vec::new();
        let total = chains.len();
        if let Some(most) = usize::try_from(most).ok().filter(|most| (1..total).contains(most)) {
            chains.truncate(most);
            cuts.push(format!("showing {most} of {total} chains ({} more not shown; raise `limit`)", total - most));
        }
        let mut timelines = Vec::new();
        for (path, chain) in &chains {
            let (timeline, cut) = self.timeline(chain, path, "EVERMATTER_EVOLUTION_MAX_VERSIONS")?;
            timelines.push(timeline);
            cuts.extend(cut);
        }
        let cuts = cuts.into_iter().map(J::Str).collect();
        Ok(J::obj([("query", J::str(query)), ("timelines", J::Arr(timelines)), ("truncation", J::Arr(cuts))]))
    }

    /// The page of a hit, or None for one whose front matter names no other version.
    fn hit(&self, hit: &Hit) -> Result<Option<Rc<Version>>, Reason> {
        let (state, path) = (self.loader.reader.state, hit.path.as_str());
        let owned = read::served_path(path, state);
        let text = if owned { self.loader.stored(path)? } else { self.loader.file(path)? };
        let text = text.ok_or(Reason::PageUnported)?;
        // A quoted transcript, which `search_memory` can lift, has two timed lines or more.
        if hit.quotes && timed::lines(&text.body.chars().collect::<Vec<char>>())?.len() > 1 {
            return Err(Reason::PageUnported);
        }
        if !text.front.as_deref().is_some_and(may_link) {
            return Ok(None);
        }
        if !owned {
            return Err(Reason::PageUnported);
        }
        self.version(path, text).map(Some)
    }

    pub fn shows(&self, path: &str, revision: i64) {
        self.records.borrow_mut().insert(path.to_owned(), revision);
    }

    /// The page as the store's derived row and its own bytes give it.
    fn version(&self, path: &str, text: Text) -> Result<Rc<Version>, Reason> {
        if let Some(known) = self.known.borrow().get(path) {
            return Ok(known.clone());
        }
        let row = self.pages.page(path)?;
        let version = Rc::new(Version {
            path: path.to_owned(),
            title: row.title.clone(),
            page_type: row.page_type.clone(),
            status: self.pages.facts(path)?.status.clone(),
            updated: row.updated.clone(),
            superseded_by: row.superseded_by.clone(),
            supersedes: supersedes(text.front.as_deref().unwrap_or_default())?,
            body: text.body,
            revision: text.revision,
        });
        self.known.borrow_mut().insert(path.to_owned(), version.clone());
        Ok(version)
    }

    /// `_load_link`: the page at the path that the link writes, else the one that it names. None for a link to nothing
    /// and to a replaced Source.
    /// Python also asks the access rules for each page. Here no page can be excluded: `read::governance_inert` refuses a
    /// request before the first page and before the reply, unless the worker vouches that its rules exclude nothing.
    fn linked(&self, links: &[String]) -> Result<Option<Rc<Version>>, Reason> {
        let Some(link) = links.first() else { return Ok(None) };
        if let Some(known) = self.named.borrow().get(link) {
            return Ok(known.clone());
        }
        self.control.stop_reason().map_or(Ok(()), Err)?;
        let target = target(link);
        let mut found = None;
        for path in self.written(target) {
            found = self.at(&path)?;
            if found.is_some() {
                break;
            }
        }
        if found.is_none() && !target.is_empty() {
            found = match self.links.resolve(target)? {
                Found::One(page) => self.at(&page.path)?,
                Found::Nothing => None,
                // The path of a row that a collection left names no page here, and nothing else is left to name.
                Found::Unsure(pages) if pages.is_empty() => None,
                Found::Unsure(_) => return Err(Reason::NameUnresolved),
            };
        }
        self.named.borrow_mut().insert(link.clone(), found.clone());
        Ok(found)
    }

    /// `successor_link_paths` without a resolver.
    fn written(&self, target: &str) -> Vec<String> {
        let slashed = target.replace('\\', "/");
        let mut parts = slashed.split('/');
        let leaves = slashed.starts_with('/') || slashed.split('/').next().is_some_and(|first| first.contains(':'));
        if target.is_empty() || leaves || parts.any(|part| part == "..") {
            return Vec::new();
        }
        let path = if target.ends_with(".md") { target.to_owned() } else { format!("{target}.md") };
        let prefix = &self.loader.reader.state.vault.managed_prefix;
        let managed = if path.starts_with(prefix.as_str()) { None } else { Some(format!("{prefix}{path}")) };
        std::iter::once(path).chain(managed).collect()
    }

    /// The page at a path that a link writes. One that the store does not own refuses when a file is there.
    fn at(&self, path: &str) -> Result<Option<Rc<Version>>, Reason> {
        let reader = self.loader.reader;
        if !read::served_path(path, reader.state) {
            // Python's paths lose an empty part and a dot, and a file's name holds no zero.
            let odd = path.contains(char::is_control) || path.split('/').any(|part| matches!(part, "" | "."));
            if odd || reader.stored(path)? || read::present(&Path::new(&reader.state.vault.root).join(path))? {
                return Err(Reason::NameUnresolved);
            }
            return Ok(None);
        }
        let Some(text) = self.loader.stored(path)? else { return Ok(None) };
        if self.loader.silent(path, &text)? {
            return Ok(None);
        }
        self.version(path, text).map(Some)
    }

    /// `_resolve_chain` and `_order_chain`: the versions from the oldest to the newest. None for a page alone.
    /// A page that leads to the chain has a record too, whether it is one of the versions or not: a topic names the page
    /// that it was found by, and counts the chains that it leaves out.
    fn chain(&self, start: Rc<Version>) -> Result<Option<Vec<Rc<Version>>>, Reason> {
        let mut members = vec![start.clone()];
        let mut paths = HashSet::from([start.path.clone()]);
        for forward in [true, false] {
            let mut current = start.clone();
            while let Some(next) = self.linked(if forward { &current.superseded_by } else { &current.supersedes })? {
                if !paths.insert(next.path.clone()) {
                    break;
                }
                members.push(next.clone());
                current = next;
            }
        }
        if members.len() < 2 {
            return Ok(None);
        }
        for member in &members {
            self.shows(&member.path, member.revision);
        }
        let mut current = members[0].clone();
        for member in &members {
            if self.linked(&member.supersedes)?.is_none_or(|before| !paths.contains(&before.path)) {
                current = member.clone();
                break;
            }
        }
        let mut seen = HashSet::from([current.path.clone()]);
        let mut ordered = vec![current.clone()];
        while let Some(next) = self.linked(&current.superseded_by)?.filter(|next| paths.contains(&next.path)) {
            if !seen.insert(next.path.clone()) {
                break;
            }
            ordered.push(next.clone());
            current = next;
        }
        Ok(Some(ordered))
    }

    /// `_build_timeline`, and what `truncation` says of the versions that it leaves out. `raise` names the bound.
    fn timeline(&self, chain: &[Rc<Version>], anchor: &str, raise: &str) -> Result<(J, Option<String>), Reason> {
        let rules = &self.review.evolution;
        let most = usize::try_from(rules.max_versions).ok().filter(|most| *most > 0).unwrap_or(chain.len());
        let dropped = chain.len().saturating_sub(most);
        let mut versions = Vec::new();
        for version in &chain[dropped..] {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            let transition = match self.linked(&version.superseded_by)? {
                None => J::Null,
                Some(next) => {
                    // The last version can be replaced by a page that the chain does not reach.
                    self.shows(&next.path, next.revision);
                    self.reason(&next)?
                }
            };
            let below = self.below(&version.path);
            let claims = self.review.claims.claims(below, &version.title, version.page_type.as_deref(), &version.body)?;
            versions.push(J::obj([
                ("path", J::str(&version.path)),
                ("title", J::str(&version.title)),
                ("status", J::str(version.status.as_deref().unwrap_or(&rules.status))),
                ("date", J::str(&version.updated)),
                ("claims", claims),
                ("transition", transition),
            ]));
        }
        let head = &chain[chain.len() - 1];
        let dates = || chain.iter().map(|version| version.updated.as_str()).filter(|date| !date.is_empty());
        let timeline = J::obj([
            ("chain_id", J::str(&head.path)),
            ("topic_anchor", J::str(anchor)),
            ("span", J::obj([
                ("from", J::str(dates().min().unwrap_or_default())),
                ("to", J::str(dates().max().unwrap_or_default())),
                ("n_versions", J::Int(chain.len() as i64)),
            ])),
            ("versions", J::Arr(versions)),
        ]);
        let cut = (dropped > 0).then(|| {
            format!("timeline {} capped at {most} versions ({dropped} older not shown; raise {raise})", head.path)
        });
        Ok((timeline, cut))
    }

    pub fn below<'p>(&self, path: &'p str) -> &'p str {
        path.strip_prefix(self.loader.reader.state.vault.managed_prefix.as_str()).unwrap_or(path)
    }

    /// `_transition_reason`: why `next` replaced the page before it, as the log records it under the name of `next`.
    fn reason(&self, next: &Version) -> Result<J, Reason> {
        let rules = &self.review.evolution;
        let title = self.below(&next.path).strip_suffix(".md").unwrap_or(&next.path);
        let entries: Vec<&Entry> = self.log()?.iter().filter(|entry| entry.title == title).collect();
        let replaced = entries.iter().find(|entry| entry.operation == rules.operation);
        // The word has no letter that another one folds to.
        let told = || entries.iter().find(|entry| entry.summary.to_ascii_lowercase().contains(&rules.mention));
        let (reason, date) = match replaced.or_else(told) {
            Some(entry) => (J::str(&entry.summary), J::str(&entry.date)),
            None => (J::Null, J::Null),
        };
        Ok(J::obj([("reason", reason), ("date", date)]))
    }

    /// `vault.read_log_entries` for every page, in the order of the log.
    pub fn log(&self) -> Result<&[Entry], Reason> {
        if self.log.get().is_none() {
            let path = format!("{}{}", self.loader.reader.state.vault.managed_prefix, self.review.evolution.log);
            let entries = match self.loader.whole(&path)? {
                None => Vec::new(),
                Some((text, revision)) => {
                    self.shows(&path, revision);
                    entries(&text)
                }
            };
            return Ok(self.log.get_or_init(|| entries));
        }
        Ok(self.log.get().map_or(&[], Vec::as_slice))
    }
}

/// Whether front matter may name another version of its page. A quoted key can spell a letter by its number.
fn may_link(front: &str) -> bool {
    front.contains("supersede") || front.contains('\\')
}

/// `ParsedPage.supersedes`.
fn supersedes(front: &str) -> Result<Vec<String>, Reason> {
    if !may_link(front) {
        return Ok(Vec::new());
    }
    let front = yaml::parse(front).map_err(|_| Reason::PageUnported)?;
    let text = |value: &Y| match value {
        Y::Str(text) => Ok(text.clone()),
        // `str()` of another value is not text that this port renders.
        _ => Err(Reason::PageUnported),
    };
    match front.get("supersedes") {
        None | Some(Y::Null | Y::Bool(false) | Y::Int(0)) => Ok(Vec::new()),
        Some(Y::Str(text)) if text.is_empty() => Ok(Vec::new()),
        Some(Y::Map(entries)) if entries.is_empty() => Ok(Vec::new()),
        // Only the first link is read.
        Some(Y::Seq(values)) => values.iter().take(1).map(text).collect(),
        Some(value) => Ok(vec![text(value)?]),
    }
}

/// `context_pack._wikilink_target`: the page part of a link.
fn target(link: &str) -> &str {
    let link = link.trim_matches(fold::is_space);
    let inner = link.strip_prefix("[[").and_then(|inner| inner.strip_suffix("]]")).unwrap_or(link);
    inner.split(['|', '#']).next().unwrap_or_default().trim_matches(fold::is_space)
}

/// `_LOG_ENTRY_HEADER_RE`, and the text to the next header.
fn entries(text: &str) -> Vec<Entry> {
    static HEADER: OnceLock<Regex> = OnceLock::new();
    let header = HEADER.get_or_init(|| {
        Regex::new(r"(?m)^## \[(\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}Z)?)\] ([^\s\x1c-\x1f]+) \| (.+)$").expect("a fixed pattern compiles")
    });
    let strip = |text: &str| text.trim_matches(fold::is_space).to_owned();
    let found: Vec<_> = header.captures_iter(text).collect();
    let starts = found.iter().skip(1).map(|next| next.get(0).map_or(text.len(), |all| all.start())).chain([text.len()]);
    found
        .iter()
        .zip(starts)
        .map(|(entry, end)| Entry {
            title: strip(&entry[3]),
            date: entry[1].to_owned(),
            operation: entry[2].to_owned(),
            summary: strip(&text[entry.get(0).map_or(end, |all| all.end())..end]),
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_link_gives_its_page_part() {
        for (link, wanted) in [("[[A/b|c]]", "A/b"), (" [[ A #part|x]] ", "A"), ("A/b.md", "A/b.md"), ("[[A]", "[[A]"), ("[[#x]]", ""), ("[[a#b|c]]", "a")] {
            assert_eq!(target(link), wanted, "{link}");
        }
    }

    #[test]
    fn only_the_first_link_of_a_page_is_read() {
        let first = |front: &str| supersedes(front);
        assert_eq!(first("supersedes: '[[A]]'"), Ok(vec!["[[A]]".to_owned()]));
        assert_eq!(first("supersedes: ['[[B]]', 7]"), Ok(vec!["[[B]]".to_owned()]));
        assert_eq!(first("supersedes: []\nsuperseded_by: x"), Ok(Vec::new()));
        assert_eq!(first("supersedes: 7"), Err(Reason::PageUnported));
        assert_eq!(first("title: a"), Ok(Vec::new()));
    }

    #[test]
    fn an_entry_of_the_log_ends_at_the_next_header() {
        let log = "# Log\n\n## [2026-02-03] replace | Shelf/New \n\nwhy: oak\n## not a header\n\n## [2026-02-01T10:00:00Z] edit | Shelf/Old\nx";
        let told: Vec<_> = entries(log).into_iter().map(|entry| (entry.title, entry.date, entry.operation, entry.summary)).collect();
        let row = |title: &str, date: &str, operation: &str, summary: &str| (title.into(), date.into(), operation.into(), summary.into());
        assert_eq!(told, [row("Shelf/New", "2026-02-03", "replace", "why: oak\n## not a header"), row("Shelf/Old", "2026-02-01T10:00:00Z", "edit", "x")]);
    }
}
