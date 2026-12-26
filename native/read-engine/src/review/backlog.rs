//! The Sources that no live page compiles (`audit._check_unprocessed_sources` with `source_coverage.evaluate`), and the
//! pages that every check of the queue walks (`audit._parse_all`).

use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::Path;
use std::rc::Rc;

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::calendar::{self, Day, MICROSECONDS_PER_DAY};
use crate::fold;
use crate::held::Root;
use crate::json::J;
use crate::links as refs;
use crate::protocol::{Reason, Reply, Request};
use crate::read;
use crate::search::links::{Found, Links};
use crate::search::pages::Pages;
use crate::search::rank::registry_token;
use crate::sha256;
use crate::silence::Silence;
use crate::store::Window;
use crate::suggest::compilation;
use crate::suggest::coverage::{self, Source};
use crate::yaml::Y;

use super::decisions;
use super::page::{Loader, Text, Walk};
use super::queue::{self, Checked, Finding};
use super::request::Args;

/// How the worker reads the pages that a check walks.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PageRules {
    /// The key and the start of the name of a page that holds a part of a Source's text (`extraction_parts`).
    part_key: String,
    part_prefix: String,
    /// The lifecycle class of each spelling of a status, and that of a status that no registry has. None where the
    /// worker cannot tell.
    statuses: HashMap<String, String>,
    unregistered: Option<String>,
    /// The class of a page without a status.
    unstated: String,
}

impl PageRules {
    /// `lifecycle_statuses.Basis.classify`.
    pub fn class_of(&self, page: &Page) -> Result<&str, Reason> {
        let status = page.front.get("status").and_then(Value::as_str);
        let Some(status) = status.filter(|status| !status.trim_matches(fold::is_space).is_empty()) else {
            return Ok(&self.unstated);
        };
        // A page can select the registry that its status is read by.
        if page.front.contains_key("registry_scope") {
            return Err(Reason::PageUnported);
        }
        let known = self.statuses.get(&registry_token(status)?).or(self.unregistered.as_ref());
        known.map(String::as_str).ok_or(Reason::RegistrySkew)
    }
}

/// One page of the walk, with the front matter as the store or its file has it.
pub struct Page {
    pub path: String,
    pub front: Map<String, Value>,
    /// The text of a page that the store does not own.
    pub(crate) text: Option<Rc<Text>>,
}

impl Page {
    pub fn owned(&self) -> bool {
        self.text.is_none()
    }

    /// Whether the page's type is one of these (`note_types.Basis.selects`).
    pub fn typed(&self, types: &HashSet<String>) -> Result<bool, Reason> {
        let Some(written) = self.front.get("type").and_then(Value::as_str) else { return Ok(false) };
        Ok(types.contains(&fold::casefold(written.trim_matches(fold::is_space)).ok_or(Reason::PageUnported)?))
    }
}

pub struct Corpus {
    /// The stored pages by path, and then the files that the store does not own.
    pub pages: Vec<Page>,
    /// The pages that hold a part of the text of a Source, which most checks leave out.
    pub parts: Vec<Page>,
    pub(crate) at: HashMap<String, usize>,
}

impl Corpus {
    pub fn read(loader: &Loader, walk: &Walk, rules: &PageRules) -> Result<Corpus, Reason> {
        let mut pages = stored(loader, walk)?;
        pages.extend(unowned(loader, walk)?);
        let (mut kept, mut parts) = (Vec::with_capacity(pages.len()), Vec::new());
        for page in pages {
            if part(&page, loader, rules)? { &mut parts } else { &mut kept }.push(page);
        }
        let at = kept.iter().enumerate().map(|(at, page)| (page.path.clone(), at)).collect();
        Ok(Corpus { pages: kept, parts, at })
    }

    pub fn get(&self, path: &str) -> Option<&Page> {
        self.at.get(path).map(|at| &self.pages[*at])
    }
}

/// The text of a page of the walk.
pub fn text(loader: &Loader, page: &Page) -> Result<Rc<Text>, Reason> {
    match &page.text {
        Some(text) => Ok(text.clone()),
        None => loader.stored(&page.path)?.map(Rc::new).ok_or(Reason::PageUnported),
    }
}

/// `find_corpus.kb_walk_member`: whether a walk of the managed folder reaches this path below it, by its names alone.
fn reached(below: &str, loader: &Loader, walk: &Walk) -> Result<bool, Reason> {
    let mut parts: Vec<&str> = below.split('/').collect();
    let top = parts[0];
    let name = parts.pop().unwrap_or_default();
    let outside = loader.reader.state.vault.managed_prefix.is_empty() && (top.starts_with('.') || top == walk.staging);
    Ok(!outside && markdown(name) && parts.iter().all(|part| enters(walk, part)) && !walk.blocked(below, &walk.patterns()?)?)
}

/// Whether the walk goes into a folder of this name.
fn enters(walk: &Walk, name: &str) -> bool {
    !walk.skipped.iter().any(|skipped| skipped == name) && !walk.skipped_prefixes.iter().any(|prefix| name.starts_with(prefix))
}

fn markdown(name: &str) -> bool {
    name.len() > 3 && name.to_ascii_lowercase().ends_with(".md") && !name.contains(".sync-conflict-")
}

/// The pages of the store that the walk reaches, whether their files are there yet or not.
fn stored(loader: &Loader, walk: &Walk) -> Result<Vec<Page>, Reason> {
    let failed = loader.reader.fail(Reason::StoreError);
    let mut rows =
        loader.reader.conn.prepare("SELECT path, frontmatter_json FROM store_pages ORDER BY path").map_err(&failed)?;
    let mut rows = rows.query([]).map_err(&failed)?;
    let mut pages = Vec::new();
    while let Some(row) = rows.next().map_err(&failed)? {
        loader.control.stop_reason().map_or(Ok(()), Err)?;
        let (path, front): (String, Option<String>) = row.get(0).and_then(|path| Ok((path, row.get(1)?))).map_err(&failed)?;
        let Some(below) = path.strip_prefix(&loader.reader.state.vault.managed_prefix) else { continue };
        if !reached(below, loader, walk)? {
            continue;
        }
        if !path.ends_with(".md") {
            return Err(Reason::NameUnresolved);
        }
        let front = match front {
            Some(front) => serde_json::from_str(&front).map_err(|_| Reason::PageUnported)?,
            // The walk leaves out a page that is no text. Any other without this column has no front matter.
            None => match loader.stored(&path) {
                Err(Reason::PageUnported) => continue,
                read => read.map(|_| Map::new())?,
            },
        };
        pages.push(Page { path, front, text: None });
    }
    Ok(pages)
}

/// The pages of the walk that the store does not own. A link or a mount below the folder goes back.
fn unowned(loader: &Loader, walk: &Walk) -> Result<Vec<Page>, Reason> {
    let vault = &loader.reader.state.vault;
    let root = Root::open(Path::new(&vault.root)).map_err(|_| Reason::VaultLayout)?;
    let mut pages = Vec::new();
    let mut folders = vec![String::new()];
    while let Some(folder) = folders.pop() {
        loader.control.stop_reason().map_or(Ok(()), Err)?;
        let at = format!("{}{folder}", vault.managed_prefix);
        let at = if at.is_empty() { "." } else { at.trim_end_matches('/') };
        for entry in root.list(at).map_err(|_| Reason::VaultLayout)? {
            let entry = entry.map_err(|_| Reason::VaultLayout)?;
            let name = entry.file_name().into_string().map_err(|_| Reason::NameUnresolved)?;
            let below = format!("{folder}{name}");
            let kind = entry.file_type().map_err(|_| Reason::VaultLayout)?;
            let enters = enters(walk, &name) && !(folder.is_empty() && vault.managed_prefix.is_empty() && (name.starts_with('.') || name == walk.staging));
            if kind.is_symlink() && (enters || markdown(&name)) {
                return Err(Reason::VaultLayout);
            }
            if kind.is_dir() && enters && !walk.blocked(&below, &walk.patterns()?)? {
                folders.push(format!("{below}/"));
            }
            let path = format!("{}{below}", vault.managed_prefix);
            if !kind.is_file() || !markdown(&name) || !reached(&below, loader, walk)? || loader.owned(&below, &path)? {
                continue;
            }
            if !name.ends_with(".md") {
                return Err(Reason::NameUnresolved);
            }
            let Some(text) = loader.file(&path)? else { continue };
            let front = match serde_json::to_value(decisions::front_of(text.front.as_deref())?.to_json()) {
                Ok(Value::Object(front)) => front,
                _ => return Err(Reason::PageUnported),
            };
            pages.push(Page { path, front, text: Some(Rc::new(text)) });
        }
    }
    Ok(pages)
}

/// `ParsedPage.part_of`: whether the page holds a part of the text of its Source.
fn part(page: &Page, loader: &Loader, rules: &PageRules) -> Result<bool, Reason> {
    if !page.front.contains_key(&rules.part_key) {
        return Ok(false);
    }
    let Some((above, name)) = page.path.rsplit_once('/') else { return Ok(false) };
    let folder = above.rsplit('/').next().unwrap_or(above);
    match folder.strip_suffix(loader.reader.state.sources.parts.as_str()) {
        Some(stem) if name.starts_with(&rules.part_prefix) => {
            // A folder without the dot holds the parts of a protected original, whose rules are not ported.
            if stem.starts_with('.') { Ok(true) } else { Err(Reason::PageUnported) }
        }
        _ => Ok(false),
    }
}

/// `audit._parse_fm_date`: the day of a front matter value, in UTC. None where Python reads no day from it.
pub fn day_of(value: &Y) -> Result<Option<Day>, Reason> {
    let text = match value {
        Y::Time(text) => text.as_str(),
        Y::Str(text) => text.trim_matches(fold::is_space),
        _ => return Ok(None),
    };
    // Every spelling of a day starts with the digits of its year.
    if text.len() < 7 || !text.as_bytes()[..4].iter().all(u8::is_ascii_digit) {
        return Ok(None);
    }
    if !text.is_ascii() {
        return Err(Reason::PageUnported);
    }
    if let Some(day) = calendar::iso_date(text) {
        return Ok(Some(day));
    }
    // A moment without a zone is one in UTC.
    let moment = calendar::instant(text).or_else(|| calendar::instant(&format!("{text}Z")));
    // What this port reads as no moment can be one in a spelling that it does not know.
    let moment = moment.ok_or(Reason::PageUnported)?;
    Ok(Day::from_ordinal(moment / MICROSECONDS_PER_DAY + 1))
}

/// The first of these keys whose value Python counts as true.
pub fn first_set<'y>(front: &'y Y, keys: &[&str]) -> Option<&'y Y> {
    let set = |value: &&Y| match value {
        Y::Null | Y::Bool(false) | Y::Int(0) => false,
        Y::Float(value) => *value != 0.0,
        Y::Str(text) => !text.is_empty(),
        Y::Seq(items) => !items.is_empty(),
        Y::Map(entries) => !entries.is_empty(),
        _ => true,
    };
    keys.iter().filter_map(|key| front.get(key)).find(set)
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The categories of a Source that waits, and of one that is kept for custody alone.
    pub category: String,
    pub custody: String,
    /// The types of a captured Source and of a page that compiles some.
    captured: HashSet<String>,
    compiled: HashSet<String>,
    /// The kind of a recap, which never waits, and the class of a page that another one replaced.
    episode: String,
    superseded: String,
    live: String,
    /// Why a derivative of each class does not count, and why one without a page or without a claim does not.
    reasons: HashMap<String, String>,
    missing: String,
    unclaimed: String,
    /// The folders below the managed one that a claim can name.
    claimed: Vec<String>,
    hops: usize,
    excerpt_chars: usize,
    listed: usize,
    /// The ages from which a Source is aging and stale, with the three names.
    ages: [i64; 2],
    buckets: [String; 3],
    /// The severities of a Source that is not stale and of one that is.
    severities: [String; 2],
    coverage: coverage::Config,
}

pub type Admitted = queue::Admitted<Rules>;

pub fn admit(request: &Request, args: &Args) -> Result<Admitted, Reason> {
    queue::admit(request, args, "unprocessed")
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    queue::serve(request, admitted, window, |checked| {
        let Checked { loader, pages, corpus, page_rules, rules, today, asked, .. } = *checked;
        let (findings, beside) = Backlog { loader, pages, corpus, page_rules, rules, today }.findings(|category| asked.selects(category))?;
        Ok(queue::Found { findings, beside, ..queue::Found::default() })
    })
}

/// One `ingested_into` entry judged (`source_coverage.Derivative`).
struct Derivative {
    reference: String,
    path: Option<String>,
    class: Option<String>,
    claimed: bool,
    /// None for a live page that cites the Source.
    reason: Option<String>,
}

pub(crate) struct Backlog<'a> {
    pub(crate) loader: &'a Loader<'a>,
    pub(crate) pages: &'a Pages<'a>,
    pub(crate) corpus: &'a Corpus,
    pub(crate) page_rules: &'a PageRules,
    pub(crate) rules: &'a Rules,
    pub(crate) today: Day,
}

impl Backlog<'_> {
    /// The findings of these categories, oldest first, and the pages beside their own that decided them.
    pub(crate) fn findings(&self, wanted: impl Fn(&str) -> bool) -> Result<(Vec<Finding>, BTreeSet<String>), Reason> {
        let Self { loader, corpus, rules, .. } = self;
        let mut found: Vec<(i64, Finding)> = Vec::new();
        let mut beside = BTreeSet::new();
        for page in &corpus.pages {
            loader.control.stop_reason().map_or(Ok(()), Err)?;
            if !page.typed(&rules.captured)? {
                continue;
            }
            let text = text(loader, page)?;
            let front = decisions::front_of(text.front.as_deref())?;
            let same = matches!(front.get("source_type"), Some(Y::Str(kind)) if *kind == rules.episode);
            if same || self.page_rules.class_of(page)? == rules.superseded || loader.silent(&page.path, &text)? {
                continue;
            }
            let custody = matches!(front.get("custody_only"), Some(Y::Bool(true)));
            if !wanted(if custody { &rules.custody } else { &rules.category }) {
                continue;
            }
            if !page.owned() {
                // The title of such a page has no row.
                return Err(Reason::PageUnported);
            }
            let derivatives = self.derivatives(&page.path, &front)?;
            if derivatives.iter().any(|derivative| derivative.reason.is_none()) {
                continue;
            }
            beside.extend(derivatives.iter().filter_map(|derivative| derivative.path.clone()));
            found.push(self.finding(page, &text, &front, &derivatives, custody)?);
        }
        found.sort_by_key(|(age, _)| -age);
        Ok((found.into_iter().map(|(_, finding)| finding).collect(), beside))
    }

    fn finding(&self, page: &Page, text: &Text, front: &Y, derivatives: &[Derivative], custody: bool) -> Result<(i64, Finding), Reason> {
        let rules = self.rules;
        let captured = first_set(front, &["captured", "created"]).map(day_of).transpose()?.flatten();
        let version = decisions::version_with(&decisions::page_version(front, &text.body), &signal(derivatives));
        let due = captured.map_or_else(|| "0001-01-01".to_owned(), Day::iso);
        let mut meta = vec![("signal_version".to_owned(), J::Str(version)), ("due_since".to_owned(), J::Str(due))];
        meta.extend(self.context(page, text, front, derivatives)?);
        let mut severity = &rules.severities[0];
        let mut age = -1;
        let mut phrase = " (capture date unknown)".to_owned();
        if let Some(captured) = captured {
            age = (self.today.ordinal() - captured.ordinal()).max(0);
            let bucket = &rules.buckets[rules.ages.iter().filter(|from| age >= **from).count()];
            meta.extend([
                ("age_days".to_owned(), J::Int(age)),
                ("age_bucket".to_owned(), J::str(bucket)),
                ("captured".to_owned(), J::Str(captured.iso())),
            ]);
            if *bucket == rules.buckets[2] && !custody {
                severity = &rules.severities[1];
            }
            phrase = format!(" ({age}d old, {bucket})");
        }
        let detail = if custody {
            let old = if age < 0 { String::new() } else { format!(" ({age}d old)") };
            format!("Source kept for custody only \u{2014} no note compiles it{old}")
        } else if derivatives.is_empty() {
            format!("Source is not compiled \u{2014} nothing compiled from it yet{phrase}")
        } else {
            let reasons: BTreeSet<&str> = derivatives.iter().filter_map(|derivative| derivative.reason.as_deref()).collect();
            let reasons = reasons.into_iter().collect::<Vec<_>>().join(", ");
            let count = derivatives.len();
            format!("Source is not compiled \u{2014} no live note compiles it yet ({count} derivative(s): {reasons}){phrase}")
        };
        spoken(&meta, &detail, &self.loader.silence)?;
        let category = if custody { &rules.custody } else { &rules.category };
        let finding = Finding { category: category.clone(), severity: severity.clone(), path: page.path.clone(), paths: Vec::new(), detail, meta };
        Ok((age, finding))
    }

    /// `source_coverage.context`.
    fn context(&self, page: &Page, text: &Text, front: &Y, derivatives: &[Derivative]) -> Result<Vec<(String, J)>, Reason> {
        let row = self.pages.page(&page.path)?;
        if self.pages.stored(&page.path, &row)?.attributed {
            return Err(Reason::PageUnported);
        }
        let config = &self.rules.coverage;
        let source = Source { path: &page.path, title: &row.title, front, body: &text.body };
        let mut shown = config.describe(&source, Some(self.rules.excerpt_chars))?.shown;
        if !derivatives.is_empty() {
            let row = |derivative: &Derivative| {
                let mut row = vec![
                    ("reference", J::Str(coverage::clip(&derivative.reference, config.field_chars))),
                    ("reason", derivative.reason.as_ref().map_or(J::Null, J::str)),
                ];
                row.extend(derivative.path.as_ref().map(|path| ("path", J::str(path))));
                J::obj(row)
            };
            shown.push(("derivatives".to_owned(), J::Arr(derivatives.iter().take(self.rules.listed).map(row).collect())));
            shown.push(("derivative_count".to_owned(), J::Int(derivatives.len() as i64)));
        }
        Ok(shown)
    }

    /// `source_coverage.evaluate`.
    fn derivatives(&self, path: &str, front: &Y) -> Result<Vec<Derivative>, Reason> {
        let mut references = Vec::new();
        entries(front.get("ingested_into"), &mut references);
        if references.is_empty() {
            return Ok(Vec::new());
        }
        let links = Links::new(self.loader.reader, self.pages.silence()?, self.pages.behind()?, self.pages.passages);
        let accepted = self.corrected(&links, path, front)?;
        let judge = |reference: String| {
            let page = self.locate(&links, &reference)?.and_then(|path| self.corpus.get(&path));
            let Some(page) = page else {
                return Ok(Derivative { reference, path: None, class: None, claimed: false, reason: Some(self.rules.missing.clone()) });
            };
            let class = self.page_rules.class_of(page)?;
            let claimed = self.claims(&links, page, &accepted)?;
            let reason = match class == self.rules.live {
                true if claimed => None,
                true => Some(self.rules.unclaimed.clone()),
                false => Some(self.rules.reasons.get(class).ok_or(Reason::RegistrySkew)?.clone()),
            };
            Ok(Derivative { reference, path: Some(page.path.clone()), class: Some(class.to_owned()), claimed, reason })
        };
        references.into_iter().map(judge).collect()
    }

    /// `_corrected_paths`: the page itself and the ones that it corrects, nearest first.
    fn corrected(&self, links: &Links, own: &str, front: &Y) -> Result<Vec<String>, Reason> {
        let mut paths = vec![own.to_owned()];
        let mut reference = front.get("supersedes").cloned();
        while paths.len() <= self.rules.hops {
            let Some(Y::Str(named)) = &reference else { break };
            let Some(path) = self.locate(links, named)?.filter(|path| !paths.contains(path)) else { break };
            reference = match self.corpus.get(&path) {
                Some(page) => decisions::front_of(text(self.loader, page)?.front.as_deref())?.get("supersedes").cloned(),
                None => None,
            };
            paths.push(path);
        }
        Ok(paths)
    }

    /// `_claims`: whether the page is one that compiles Sources, and names one of `accepted` among them.
    fn claims(&self, links: &Links, page: &Page, accepted: &[String]) -> Result<bool, Reason> {
        if !page.typed(&self.rules.compiled)? {
            return Ok(false);
        }
        let values = match page.front.get("sources") {
            None | Some(Value::Null) => return Ok(false),
            Some(Value::Array(values)) => values.as_slice(),
            Some(value) => std::slice::from_ref(value),
        };
        for value in values {
            // Python takes the text of any other value too, in its own spelling.
            let value = value.as_str().ok_or(Reason::PageUnported)?;
            if let Some(path) = self.locate(links, target(value))? {
                let below = path.strip_prefix(&self.loader.reader.state.vault.managed_prefix).unwrap_or(&path);
                if self.rules.claimed.iter().any(|folder| below.starts_with(folder)) && accepted.contains(&path) {
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }

    /// `source_closure.locate`: the page that a reference names, or none.
    fn locate(&self, links: &Links, supplied: &str) -> Result<Option<String>, Reason> {
        let target = target(supplied);
        if target.is_empty() {
            return Ok(None);
        }
        if let Some(id) = self.identity(target)? {
            // A replaced Source hands its reference on.
            if self.loader.silence != Silence::default() {
                return Err(Reason::Replaced);
            }
            let (owners, _) = self.loader.reader.owners(id)?;
            return match owners.len() {
                0 => Ok(None),
                1 => Ok(owners.into_iter().next()),
                _ => Err(Reason::NameUnresolved),
            };
        }
        if external(target) {
            return Ok(None);
        }
        if target.contains(['\\', '[', ']']) {
            return Err(Reason::NameUnresolved);
        }
        let found = match links.resolve(target)? {
            Found::One(page) => Some(page.path),
            Found::Nothing => None,
            Found::Unsure(pages) if pages.is_empty() => None,
            Found::Unsure(_) => return Err(Reason::NameUnresolved),
        };
        if target.contains('/') {
            self.unfiled(target, found.as_deref())?;
        }
        Ok(found)
    }

    /// Python takes a file at the path that a link spells before it asks the index. Refuses when one is there and is not
    /// the page that the index names.
    fn unfiled(&self, target: &str, found: Option<&str>) -> Result<(), Reason> {
        let key = target.strip_suffix(".md").unwrap_or(target).trim_matches(fold::is_space).trim_matches('/');
        if key.ends_with(".md") || !key.split('/').all(|part| !part.is_empty() && read::plain_segment(part)) {
            return Err(Reason::NameUnresolved);
        }
        let vault = &self.loader.reader.state.vault;
        for path in [format!("{key}.md"), format!("{}{key}.md", vault.managed_prefix)] {
            if found == Some(path.as_str()) {
                return Ok(());
            }
            let at = Path::new(&vault.root).join(&path);
            if read::present(&at)? || compilation::spelled_otherwise(&at)? {
                return Err(Reason::NameUnresolved);
            }
        }
        Ok(())
    }

    /// The id of a memory reference in either scheme. One in another spelling goes back.
    fn identity<'t>(&self, target: &'t str) -> Result<Option<&'t str>, Reason> {
        let lower = target.to_ascii_lowercase();
        let named = refs::SCHEMES.iter().any(|scheme| lower.strip_prefix(scheme).is_some_and(|rest| rest.starts_with(refs::PAGE)));
        if !named {
            return Ok(None);
        }
        let id = refs::SCHEMES.iter().find_map(|scheme| target.strip_prefix(scheme)?.strip_prefix(refs::PAGE));
        id.filter(|id| read::canonical_uuid(id)).map(Some).ok_or(Reason::NameUnresolved)
    }
}

/// `_without_replaced_sources`: Python leaves out a finding that would still name a replaced page.
fn spoken(meta: &[(String, J)], detail: &str, silence: &Silence) -> Result<(), Reason> {
    fn silent(value: &J, silence: &Silence) -> bool {
        match value {
            J::Str(text) => text.ends_with(".md") && silence.covers(text),
            J::Arr(items) => items.iter().any(|item| silent(item, silence)),
            J::Obj(entries) => entries.iter().any(|(_, value)| silent(value, silence)),
            _ => false,
        }
    }
    let named = meta.iter().any(|(_, value)| silent(value, silence)) || (detail.ends_with(".md") && silence.covers(detail));
    if named { Err(Reason::Replaced) } else { Ok(()) }
}

/// `source_coverage._entries`: the entries of a value, flat, each once.
fn entries(value: Option<&Y>, found: &mut Vec<String>) {
    match value {
        Some(Y::Str(text)) => {
            let text = text.trim_matches(fold::is_space);
            if !text.is_empty() && !found.iter().any(|known| known == text) {
                found.push(text.to_owned());
            }
        }
        Some(Y::Seq(items)) => items.iter().for_each(|item| entries(Some(item), found)),
        _ => {}
    }
}

/// `Coverage.signal`.
fn signal(derivatives: &[Derivative]) -> String {
    let mut text = String::new();
    for Derivative { reference, class, claimed, reason, .. } in derivatives {
        let word = |value: &Option<String>| value.clone().unwrap_or_else(|| "None".to_owned());
        let claimed = if *claimed { "True" } else { "False" };
        text.push_str(&format!("{reference}\u{1f}{}\u{1f}{claimed}\u{1f}{}\u{1e}", word(class), word(reason)));
    }
    let mut hash = sha256::hex_digest(text.as_bytes());
    hash.truncate(16);
    hash
}

/// `vault.split_wikilink_target`: the page part of a reference.
fn target(value: &str) -> &str {
    let value = value.trim_matches(fold::is_space);
    let bare = value.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).unwrap_or(value);
    let page = bare.split('|').next().unwrap_or(bare).trim_matches(fold::is_space);
    page.split('#').next().unwrap_or(page).trim_end_matches(fold::is_space)
}

/// `_EXTERNAL_LOCATOR`: a scheme and its colon.
fn external(target: &str) -> bool {
    let Some((scheme, _)) = target.split_once(':') else { return false };
    // Python's pattern ignores case, by which two letters outside ASCII are letters of a scheme too.
    let letter = |c: char| c.is_ascii_alphabetic() || matches!(c, '\u{130}' | '\u{131}' | '\u{17f}' | '\u{212a}');
    scheme.starts_with(letter) && scheme.chars().all(|c| letter(c) || c.is_ascii_digit() || "+.-".contains(c))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_reference_is_cut_to_the_page_that_it_names() {
        for (value, page) in [("[[A b#c|d]]", "A b"), (" [[ A ]] ", "A"), ("A #x", "A"), ("[[]]", ""), ("[[A]] b", "[[A]] b"), ("#x", "")] {
            assert_eq!(target(value), page, "{value}");
        }
        assert!(external("https://x") && external("Note: x") && !external("a b: c") && !external("9:x"));
    }

    /// A day in the caller's zone can be another one in UTC, by which Python counts.
    #[test]
    fn a_day_is_read_as_python_reads_it() {
        let day = |value: Y| day_of(&value).map(|day| day.map(Day::iso));
        let text = |text: &str| day(Y::Str(text.to_owned()));
        assert_eq!(text(" 2026-03-04 "), Ok(Some("2026-03-04".to_owned())));
        assert_eq!(text("2026-03-04T23:30:00-02:00"), Ok(Some("2026-03-05".to_owned())));
        assert_eq!(text("2026-03-04 23:30:00"), Ok(Some("2026-03-04".to_owned())));
        assert_eq!((text("last spring"), text("2026"), day(Y::Int(20260304))), (Ok(None), Ok(None), Ok(None)));
        assert_eq!(text("2026-03-04T23"), Err(Reason::PageUnported));
        assert_eq!(day(Y::Time("2026-03-04T01:00:00+03:00".to_owned())), Ok(Some("2026-03-03".to_owned())));
    }
}
