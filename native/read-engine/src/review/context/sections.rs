//! The context of a finding on a page (`review_context.assemble`), section by section.

use std::cell::{OnceCell, RefCell};
use std::path::Path;

use crate::fold;
use crate::held::Root;
use crate::json::J;
use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::review::evolution::Chains;
use crate::review::item::{signal, stored};
use crate::review::page::{self, Loader};
use crate::review::request::{self, served};
use crate::search::links::{Found, Links};
use crate::search;
use crate::store::{Window, STORE_FILE};
use crate::yaml::Y;

use super::{bounded, clean, graph, opened, reference, revision, Admitted, Finding, Limits, References, Rules};

/// How much of a page beside the item's own the reply shows (`review_context._related_section`).
const EXCERPT: usize = 320;
/// The field of a header that names the Sources of its page.
const SOURCES: &str = "sources";

pub fn serve(request: &Request, admitted: &Admitted, finding: &Finding, window: &mut Window) -> Result<Reply, Reason> {
    let Admitted { read, rules, expected, id, .. } = admitted;
    let Finding { signals, search } = finding;
    let limits = rules.limits.bounded(&admitted.limits);
    let control = window.control();
    read::custody_known(window, read, &control)?;
    window.read(Path::new(STORE_FILE))?;
    let window: &Window = window;
    let reader = Reader { conn: window.opened(Path::new(STORE_FILE))?, control: &control, state: read };
    // A page whose rows are behind its bytes can change each section, and Python shows no word of it here.
    search::whole(&reader, search)?;
    let loader = Loader::new(&reader, &control)?;
    let (ledger, mark) = stored::ledger(&signals.decisions)?;
    let expected = expected.as_deref().filter(|expected| !expected.is_empty());
    let item = signals.item(id, expected, &reader, &loader, window, &ledger)?;

    // The caller's limit takes the place of the worker's own.
    let mut review = request::State::of(request)?;
    review.evolution.max_versions = limits.max_evolution_versions as i64;
    let pages = search.pages(&reader);
    let chains = Chains {
        loader,
        links: Links::new(&reader, pages.silence()?, pages.behind()?, pages.passages),
        control: &control,
        pages: &pages,
        review: &review,
        known: RefCell::default(),
        named: RefCell::default(),
        log: OnceCell::new(),
        records: RefCell::default(),
    };
    for path in &item.pages {
        chains.shows(path, revision(&reader, path)?);
    }
    let sections = Sections { chains: &chains, rules, search, finding, limits, references: References::default() };
    let reply = sections.assemble(item)?;
    control.stop_reason().map_or(Ok(()), Err)?;
    stored::unchanged(&signals.decisions, mark)?;
    // A rule that came while the pages were read can hide one of them.
    signals.inert()?;
    read::governance_inert(&read.vault)?;
    let records = chains.records.into_inner().into_iter().map(|(path, revision)| page::record(&path, revision)).collect();
    Ok(served(request, reply, records, window.commit_seq))
}

struct Sections<'a> {
    chains: &'a Chains<'a>,
    rules: &'a Rules,
    search: &'a search::State,
    finding: &'a Finding,
    limits: Limits<usize>,
    references: References,
}

/// A page as the reply shows it: without the block of a picture's readings, and then with the note that says so.
struct Prose {
    page: read::Page,
    note: Option<J>,
}

impl Sections<'_> {
    fn assemble(&self, mut item: signal::Item) -> Result<J, Reason> {
        // Only the reply of the review itself marks its items with a short name (`review_ids.marks_items`).
        if let J::Obj(fields) = &mut item.shown {
            fields.retain(|(key, _)| key != "id");
        }
        let limits = &self.limits;
        let mut cuts: Vec<String> = Vec::new();
        let path = item.path.as_str();
        let Prose { page, note } = self.prose(path)?;
        let (body, cut) = bounded(&page.body, limits.max_body_chars);
        if cut {
            cuts.push(format!("target body capped at {} characters", limits.max_body_chars));
        }
        let mut target = vec![
            ("path", J::str(path)),
            ("ref", J::str(&item.target)),
            ("title", J::Str(self.title(path)?)),
            ("type", kind(&page.frontmatter)?),
            ("status", status(&page.frontmatter)),
            ("frontmatter", self.header(&page.frontmatter)),
            ("body", J::Str(body)),
            ("body_truncated", J::Bool(cut)),
            ("body_chars", J::Int(page.body.chars().count() as i64)),
        ];
        if note.is_none() {
            target.push(("content_hash", J::str(&page.sha256)));
        }
        target.push(("mtime", J::Float(page.mtime)));
        let plain = note.is_none();
        target.extend(note.map(|note| ("readings_note", note)));

        let bounds = (limits.max_graph_nodes, limits.max_graph_edges);
        let refer = |path: &str| self.refer(path);
        let graph = graph::section(self.chains, &self.rules.graph, self.search, path, bounds, &refer)?;
        cuts.extend(graph.cuts);
        let related = self.related(path, item.related.into_iter().chain(graph.pages), &mut cuts)?;
        let provenance = self.provenance(&page.frontmatter)?;
        let history = self.history(path, &mut cuts)?;
        let evolution = self.evolution(path, plain, &mut cuts)?;

        let some = |section: &J, key: &str| J::Bool(matches!(section.get(key), Some(J::Arr(items)) if !items.is_empty()));
        let availability = J::obj([
            ("target", J::Bool(true)),
            ("related", some(&related, "items")),
            ("provenance", provenance.get("available").cloned().unwrap_or(J::Null)),
            ("graph", J::Bool(true)),
            ("history", some(&history, "items")),
            ("evolution", J::Bool(true)),
        ]);
        Ok(J::obj([
            ("item", item.shown),
            ("target", J::obj(target)),
            ("related", related),
            ("provenance", provenance),
            ("graph", graph.shown),
            ("history", history),
            ("evolution", evolution),
            ("availability", availability),
            ("truncation", J::Arr(once(cuts).into_iter().map(J::Str).collect())),
        ]))
    }

    fn reader(&self) -> &Reader<'_> {
        self.chains.loader.reader
    }

    fn refer(&self, path: &str) -> Result<String, Reason> {
        if let Some(known) = self.references.borrow().get(path) {
            return Ok(known.clone());
        }
        let decisions = &self.finding.signals.decisions;
        let page = clean(path)?;
        // Python asks for the folder of the Sources before it cleans the path.
        if page.starts_with(&decisions.sources) != path.starts_with(&decisions.sources) {
            return Err(Reason::NameUnresolved);
        }
        self.chains.shows(&page, revision(self.reader(), &page)?);
        let named = reference(decisions, self.reader(), &page)?;
        self.references.borrow_mut().insert(path.to_owned(), named.clone());
        Ok(named)
    }

    /// `_prose_page`.
    fn prose(&self, path: &str) -> Result<Prose, Reason> {
        let mut page = opened(&self.chains.loader, path)?;
        self.chains.shows(path, page.revision);
        let mut note = None;
        if let Some(cut) = self.reader().state.sources.without_readings(&page)? {
            page.body = cut.body;
            note = cut.fields.into_iter().next().map(|(_, note)| note);
        }
        Ok(Prose { page, note })
    }

    fn title(&self, path: &str) -> Result<String, Reason> {
        Ok(self.chains.pages.page(path)?.title.clone())
    }

    /// The fields of the header that anyone who sees the page may see, in the page's order.
    fn header(&self, front: &Y) -> J {
        let Y::Map(entries) = front else { return J::Obj(Vec::new()) };
        J::Obj(entries.iter().filter(|(key, _)| self.rules.safe.contains(key)).map(|(key, value)| (key.clone(), plain(value))).collect())
    }

    /// `_related_section`.
    fn related(&self, own: &str, found: impl Iterator<Item = String>, cuts: &mut Vec<String>) -> Result<J, Reason> {
        let limit = self.limits.max_related_pages;
        let mut readable = Vec::new();
        for path in once(found.collect()) {
            if path != own && self.readable(&path)? {
                readable.push(path);
            }
        }
        let mut items = Vec::new();
        for path in readable.iter().take(limit) {
            self.chains.control.stop_reason().map_or(Ok(()), Err)?;
            let page = self.prose(path)?.page;
            let words: Vec<&str> = page.body.split(fold::is_space).filter(|word| !word.is_empty()).collect();
            items.push(J::obj([
                ("path", J::str(path)),
                ("ref", J::Str(self.refer(path)?)),
                ("title", J::Str(self.title(path)?)),
                ("type", kind(&page.frontmatter)?),
                ("status", status(&page.frontmatter)),
                ("excerpt", J::Str(words.join(" ").chars().take(EXCERPT).collect())),
            ]));
        }
        let more = readable.len() - items.len();
        if more > 0 {
            cuts.push(format!("related pages capped at {limit} ({more} more not shown)"));
        }
        let count = J::Int(items.len() as i64);
        Ok(J::obj([
            ("available", J::Bool(!readable.is_empty())),
            ("items", J::Arr(items)),
            ("shown", count),
            ("total", J::Int(readable.len() as i64)),
            ("truncated", J::Int(more as i64)),
        ]))
    }

    /// Whether the file of a page is there, which Python asks of the disk and not of the store.
    fn readable(&self, path: &str) -> Result<bool, Reason> {
        if !read::served_path(path, self.reader().state) {
            return Err(Reason::NameUnresolved);
        }
        self.chains.shows(path, revision(self.reader(), path)?);
        match (self.reader().stored(path)?, self.file(path)?) {
            (true, true) => Ok(true),
            (false, false) => Ok(false),
            // The store writes the file soon, or takes the page in soon.
            _ => Err(Reason::ProjectionBehind),
        }
    }

    /// Whether a file is at a path below the vault's root. A folder, a link, a mount or a second name of the file on the
    /// way hands the call back.
    fn file(&self, path: &str) -> Result<bool, Reason> {
        use std::os::unix::fs::MetadataExt;

        let root = Root::open(Path::new(&self.reader().state.vault.root)).map_err(|_| Reason::VaultLayout)?;
        match root.look(path) {
            Ok(found) if found.is_file() && found.nlink() == 1 => Ok(true),
            Ok(_) => Err(Reason::VaultLayout),
            Err(error) => match error.raw_os_error() {
                Some(libc::ENOENT | libc::ENOTDIR | libc::ENAMETOOLONG) => Ok(false),
                _ => Err(Reason::VaultLayout),
            },
        }
    }

    /// `_provenance_section`.
    fn provenance(&self, front: &Y) -> Result<J, Reason> {
        let mut sources = Vec::new();
        values(front.get(SOURCES), &mut sources)?;
        let mut evidence = Vec::new();
        for field in &self.rules.evidence_fields {
            let mut found = Vec::new();
            values(front.get(field), &mut found)?;
            for value in once(found) {
                // An original is evidence only where it does not lie among the Sources.
                let source = *field == self.rules.pointer_field && self.chains.pages.is_source(&value.replace('\\', "/"));
                if source { sources.push(value) } else { evidence.push(value) }
            }
        }
        let [sources, evidence] = [sources, evidence].map(|values| self.origins(once(values)));
        let (sources, evidence) = (sources?, evidence?);
        Ok(J::obj([
            ("available", J::Bool(!(sources.is_empty() && evidence.is_empty()))),
            ("sources", J::Arr(sources)),
            ("evidence", J::Arr(evidence)),
        ]))
    }

    /// `_provenance_rows`.
    fn origins(&self, values: Vec<String>) -> Result<Vec<J>, Reason> {
        let mut rows = Vec::new();
        for value in values {
            let path = self.named(&value)?;
            if path.is_empty() {
                continue;
            }
            self.chains.shows(&path, revision(self.reader(), &path)?);
            rows.push(J::obj([
                ("path", J::str(&path)),
                ("ref", J::Str(self.refer(&path)?)),
                ("exists", J::Bool(self.kept(&path)?)),
            ]));
        }
        Ok(rows)
    }

    /// `_named_path`: the path that a value writes, or else the page that its link names. A replaced Source keeps the name
    /// that the page writes.
    fn named(&self, value: &str) -> Result<String, Reason> {
        let path = written(value);
        if !value.starts_with("[[") || (!path.is_empty() && self.kept(&path)?) {
            return Ok(path);
        }
        let Some(target) = target(value)? else { return Ok(path) };
        let links = &self.chains.links;
        let prefix = &self.reader().state.vault.managed_prefix;
        let named = match links.resolve(target)? {
            Found::One(page) if page.path.starts_with(prefix.as_str()) => page.path,
            Found::One(_) | Found::Nothing => return Ok(path),
            Found::Unsure(near) => {
                // Only a row that left its collection can still have this path.
                let key = target.strip_suffix(".md").unwrap_or(target).trim_matches(fold::is_space).trim_matches('/');
                return if near.is_empty() && !links.retired(key)? { Ok(path) } else { Err(Reason::NameUnresolved) };
            }
        };
        Ok(if self.chains.loader.silence.covers(&named) { path } else { named })
    }

    /// `_held`: whether the vault has the page or the original at this path. One that has only a page beside it can lie in
    /// the pool, which Python asks.
    fn kept(&self, path: &str) -> Result<bool, Reason> {
        let odd = |part: &str| matches!(part, "." | "..");
        if path.contains(|sign: char| sign.is_control()) || path.split('/').any(odd) || path.ends_with('/') {
            return Err(Reason::NameUnresolved);
        }
        // Python opens a file by the composed form of its name too.
        if fold::nfkc(path).as_deref() != Some(path) {
            return Err(Reason::NameUnresolved);
        }
        let external = path.contains("://");
        if !external && read::layered(path, self.reader().state) != Some(false) {
            return Err(Reason::NameUnresolved);
        }
        let there = |path: &str| -> Result<bool, Reason> { Ok(self.reader().stored(path)? || self.file(path)?) };
        if there(path)? {
            return Ok(true);
        }
        let mut beside = vec![format!("{path}.md")];
        if path.len() > 3 && path.is_char_boundary(path.len() - 3) && path[path.len() - 3..].eq_ignore_ascii_case(".md") {
            beside.push(format!("{}{}", &path[..path.len() - 3], self.rules.notes_suffix));
        }
        for path in beside {
            if there(&path)? {
                return Err(Reason::PageUnported);
            }
        }
        Ok(false)
    }

    /// `_history_section`: what the activity log says of the page, by the page's present name.
    fn history(&self, path: &str, cuts: &mut Vec<String>) -> Result<J, Reason> {
        let limit = self.limits.max_history;
        let below = self.chains.below(path);
        let title = below.strip_suffix(".md").unwrap_or(below);
        let entries: Vec<_> = self.chains.log()?.iter().filter(|entry| entry.title == title).collect();
        let shown: Vec<J> = entries
            .iter()
            .take(limit)
            .map(|entry| J::obj([("date", J::str(&entry.date)), ("op", J::str(&entry.operation)), ("summary", J::str(&entry.summary))]))
            .collect();
        let more = entries.len() - shown.len();
        if more > 0 {
            cuts.push(format!("history capped at {limit} ({more} more not shown)"));
        }
        let count = J::Int(shown.len() as i64);
        Ok(J::obj([
            ("available", J::Bool(true)),
            ("items", J::Arr(shown)),
            ("shown", count),
            ("total", J::Int(entries.len() as i64)),
            ("truncated", J::Int(more as i64)),
        ]))
    }

    /// `_evolution_section`. `plain` says that the reply shows the page whole.
    fn evolution(&self, path: &str, plain: bool, cuts: &mut Vec<String>) -> Result<J, Reason> {
        let J::Obj(told) = self.chains.of_page(path)? else { return Err(Reason::PageUnported) };
        let mut section = vec![("available".to_owned(), J::Bool(true)), ("reason".to_owned(), J::Null)];
        for (key, mut value) in told {
            match (key.as_str(), &mut value) {
                ("timelines", J::Arr(timelines)) => {
                    // Python takes the claims of this version from the text without the readings.
                    if !plain && !timelines.is_empty() {
                        return Err(Reason::PageUnported);
                    }
                    for timeline in timelines {
                        self.name_versions(timeline)?;
                    }
                }
                ("truncation", J::Arr(told)) => {
                    cuts.extend(told.iter().filter_map(|cut| if let J::Str(cut) = cut { Some(cut.clone()) } else { None }));
                }
                _ => {}
            }
            section.push((key, value));
        }
        Ok(J::Obj(section))
    }

    fn name_versions(&self, timeline: &mut J) -> Result<(), Reason> {
        let J::Obj(entries) = timeline else { return Err(Reason::PageUnported) };
        for (key, value) in entries {
            let ("versions", J::Arr(versions)) = (key.as_str(), value) else { continue };
            for version in versions {
                let Some(J::Str(path)) = version.get("path") else { return Err(Reason::PageUnported) };
                let named = self.refer(path)?;
                if let J::Obj(fields) = version {
                    fields.push(("ref".to_owned(), J::Str(named)));
                }
            }
        }
        Ok(())
    }
}

/// The first of each value, in their order.
fn once(values: Vec<String>) -> Vec<String> {
    let mut seen = std::collections::HashSet::new();
    values.into_iter().filter(|value| seen.insert(value.clone())).collect()
}

/// `ParsedPage.page_type`.
fn kind(front: &Y) -> Result<J, Reason> {
    match front.get("type") {
        None | Some(Y::Null | Y::Bool(false) | Y::Int(0)) => Ok(J::Null),
        Some(Y::Str(written)) => Ok(if written.is_empty() { J::Null } else { J::str(written) }),
        // `str()` of another value is not text that this port renders.
        Some(_) => Err(Reason::PageUnported),
    }
}

/// `ParsedPage.status`: a status that is no text counts as none.
fn status(front: &Y) -> J {
    match front.get("status") {
        Some(Y::Str(written)) if !written.is_empty() => J::str(written),
        _ => J::Null,
    }
}

/// `_json_value`: a time as `isoformat` writes it, which has no letter for UTC.
fn plain(value: &Y) -> J {
    match value {
        Y::Time(time) => J::Str(time.strip_suffix('Z').map_or_else(|| time.clone(), |time| format!("{time}+00:00"))),
        Y::Seq(items) => J::Arr(items.iter().map(plain).collect()),
        Y::Map(entries) => J::Obj(entries.iter().map(|(key, value)| (key.clone(), plain(value))).collect()),
        other => other.to_json(),
    }
}

/// `_link_values`: each text in a field, at any depth.
fn values(value: Option<&Y>, found: &mut Vec<String>) -> Result<(), Reason> {
    let text = match value {
        None | Some(Y::Null) => return Ok(()),
        Some(Y::Seq(items)) => return items.iter().try_for_each(|item| values(Some(item), found)),
        Some(Y::Map(entries)) => return entries.iter().try_for_each(|(_, item)| values(Some(item), found)),
        Some(Y::Str(text)) => text.trim_matches(fold::is_space).to_owned(),
        Some(Y::Int(number)) => number.to_string(),
        Some(Y::Bool(value)) => if *value { "True" } else { "False" }.to_owned(),
        Some(Y::Float(_) | Y::Time(_)) => return Err(Reason::PageUnported),
    };
    if !text.is_empty() {
        found.push(text);
    }
    Ok(())
}

/// `_normalize_link`: the path that a value writes.
fn written(value: &str) -> String {
    let linked = value.strip_prefix("[[").and_then(|inner| inner.strip_suffix("]]"));
    let raw = linked.map_or(value, |inner| inner.split('|').next().unwrap_or_default().trim_matches(fold::is_space));
    if raw.is_empty() || raw.contains("://") {
        return raw.to_owned();
    }
    let path = raw.replace('\\', "/");
    let path = path.trim_start_matches('/');
    let named = path.rsplit('/').next().is_some_and(|name| name.contains('.'));
    if named { path.to_owned() } else { format!("{path}.md") }
}

/// The page part of the one link that a value is (`epistemic_graph.frontmatter_links`, `_page_target`), or None where it
/// names no page. A value that is more than its link goes back.
fn target(value: &str) -> Result<Option<&str>, Reason> {
    let inner = value.strip_prefix("[[").and_then(|inner| inner.strip_suffix("]]")).ok_or(Reason::PageUnported)?;
    let mut parts = inner.split('|');
    let (page, label, more) = (parts.next().unwrap_or_default(), parts.next(), parts.next());
    if inner.contains(['[', ']', '\n']) || label == Some("") || more.is_some() || page.trim_matches(fold::is_space).is_empty() {
        return Err(Reason::PageUnported);
    }
    let page = page.split('#').next().unwrap_or_default().trim_matches(fold::is_space);
    Ok(Some(page).filter(|page| !page.is_empty() && !page.ends_with('/')))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_value_writes_a_path() {
        let cases = [
            ("[[Shelf/Oak|the oak]]", "Shelf/Oak.md"), ("Shelf\\oak.pdf", "Shelf/oak.pdf"), ("/Oak", "Oak.md"),
            ("[[ Oak v1.2 ]]", "Oak v1.2"), ("https://example.org/oak", "https://example.org/oak"), ("[[]]", ""),
            ("[[Shelf.old/Oak#Grain]]", "Shelf.old/Oak#Grain.md"),
        ];
        for (value, path) in cases {
            assert_eq!(written(value), path, "{value}");
        }
        assert_eq!(target("[[Oak#Grain|x]]"), Ok(Some("Oak")));
        assert_eq!(target("[[#Grain]]"), Ok(None));
        for odd in ["[[Oak]] and [[Elm]]", "[[Oak", "[[Oak|]]", "[[Oak|a|b]]", "[[ ]]"] {
            assert_eq!(target(odd), Err(Reason::PageUnported), "{odd}");
        }
    }

    /// Python writes a stamp in UTC in one way in a read of the page and in another in the context of its item.
    #[test]
    fn a_time_of_the_header_keeps_its_zone_in_figures() {
        let time = |text: &str| plain(&Y::Seq(vec![Y::Time(text.to_owned())]));
        assert_eq!(time("2026-01-02T03:04:05Z"), J::Arr(vec![J::str("2026-01-02T03:04:05+00:00")]));
        assert_eq!(time("2026-01-02"), J::Arr(vec![J::str("2026-01-02")]));
        assert_eq!(plain(&Y::Str("2026-01-02T03:04:05Z".to_owned())), J::str("2026-01-02T03:04:05Z"));
    }
}
