//! `audit._check_uncompiled_episodes` with `episode_coverage.survey`: recaps with a Decided line that no revision holds
//! which a live page cites.

use std::collections::{HashMap, HashSet};
use std::path::Path;

use regex::Regex;
use serde::Deserialize;

use crate::calendar::Day;
use crate::fold;
use crate::json::J;
use crate::links::SCHEMES;
use crate::protocol::Reason;
use crate::read::{self, py_strip, Identity};
use crate::search::behind::Behind;
use crate::search::links::{Found, Links};
use crate::search::passage::Passages;
use crate::sha256;
use crate::units::{python_str, status_class};
use crate::yaml::Y;

use super::super::corpus::{Corpus, Page};
use super::super::dump;
use super::super::finding::Finding;
use super::{days, info, truthy, typed, State};

pub const CATEGORY: &str = "uncompiled_episode";

const FIX: &str = "Compile or explicitly dismiss every Decided item, then cite this recap from the compiled notes you \
                   updated; otherwise dismiss the item.";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The kind of Source that a recap is.
    source_type: String,
    /// Python's pattern of a recap's file name, with its groups `group` and `order`.
    file: String,
    /// The heading above the recorded text, and the headings in it: the one of what was said comes last.
    capture: String,
    sections: Vec<String>,
    /// The one of them whose lines count.
    decided: String,
    most_bytes: usize,
    /// The characters that no line of a recap holds, beside the control characters.
    barred: String,
    wording: String,
    /// The page types whose `sources:` cite.
    compiled: Vec<String>,
    most_hops: usize,
    /// The folders of what a page can cite.
    sources: Vec<String>,
    passages: Passages,
}

/// The revisions of one episode, each with its token of the recording time.
type Episode<'a> = Vec<(String, &'a Page)>;

pub fn check(corpus: &Corpus, state: &State, rules: &Rules) -> Result<Vec<Finding>, Reason> {
    let silence = &corpus.loader.silence;
    let episodes = rules.episodes(corpus)?;
    if episodes.is_empty() {
        return Ok(Vec::new());
    }
    let behind = Behind::read(corpus.reader)?;
    let survey = Survey {
        corpus,
        state,
        rules,
        pages: corpus.pages()?.iter().map(|page| (page.path.as_str(), page)).collect(),
        links: Links::new(corpus.reader, silence, &behind, &rules.passages),
    };
    let mut found = Vec::new();
    for revisions in episodes {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let mut live = None;
        for (_, page) in revisions.iter().rev() {
            if status_class(state.statuses.as_ref(), page.front.get("status"))? != Some("superseded") {
                live = Some(*page);
                break;
            }
        }
        let Some(live) = live else { continue };
        let decided = rules.decided(&live.body);
        // Nothing is open in a recap that decided nothing, and a replaced one owes nothing.
        if decided.is_empty() || silence.covers(&live.path) {
            continue;
        }
        let (mut held, mut citing, mut looked) = (HashSet::new(), Vec::new(), Vec::new());
        for (_, page) in &revisions {
            looked.push(page.path.clone());
            let cites = survey.citing(page, &mut looked)?;
            if !cites.is_empty() {
                held.extend(rules.decided(&page.body));
                citing.extend(cites);
            }
        }
        let open: Vec<&str> = decided.iter().copied().filter(|line| !held.contains(line)).collect();
        if open.is_empty() {
            continue;
        }
        citing.sort_unstable();
        citing.dedup();
        found.push(rules.finding(corpus, live, decided.len(), &open, &citing, looked)?);
    }
    // Stable: episodes of one day keep the order of the corpus.
    found.sort_by(|(left, _), (right, _)| left.cmp(right));
    Ok(found.into_iter().map(|(_, finding)| finding).collect())
}

impl Rules {
    /// `episode_coverage.episodes`: the recaps by episode, in the order of the corpus, each episode oldest first.
    fn episodes<'a>(&self, corpus: &'a Corpus) -> Result<Vec<Episode<'a>>, Reason> {
        let file = Regex::new(&self.file).map_err(|_| Reason::BadFrame)?;
        let mut places: HashMap<(&str, String), usize> = HashMap::new();
        let mut episodes: Vec<Episode> = Vec::new();
        for page in corpus.pages()? {
            if !matches!(page.front.get("source_type"), Some(Y::Str(kind)) if *kind == self.source_type) {
                continue;
            }
            let (Some(name), Some(Y::Str(key))) = (file.captures(&page.path), page.front.get("episode")) else { continue };
            // Where Python meets a page that only the disk has is not told here, and the order of a tie rests on it.
            if super::stored(corpus, &page.path)?.is_none() {
                return Err(Reason::PageUnported);
            }
            let place = *places.entry((key, name["group"].to_owned())).or_insert(episodes.len());
            if place == episodes.len() {
                episodes.push(Vec::new());
            }
            episodes[place].push((name["order"].to_owned(), page));
        }
        episodes.iter_mut().for_each(|revisions| revisions.sort_by(|(left, _), (right, _)| left.cmp(right)));
        Ok(episodes)
    }

    /// `episode_coverage.decided_lines`: none for a text that is not as the recorder writes it.
    fn decided<'a>(&self, body: &'a str) -> Vec<&'a str> {
        let heading = format!("{}\n\n", self.capture);
        let starts = |at: &usize| *at == 0 || body.as_bytes()[at - 1] == b'\n';
        let Some(at) = body.match_indices(&heading).map(|(at, _)| at).find(starts) else { return Vec::new() };
        let text = &body[at + heading.len()..];
        self.recorded(text.strip_suffix('\n').unwrap_or(text)).unwrap_or_default()
    }

    /// The Decided lines of `episode_capture.parse`.
    fn recorded<'a>(&self, text: &'a str) -> Option<Vec<&'a str>> {
        if text.len() > self.most_bytes {
            return None;
        }
        let mut items: Vec<Vec<&str>> = vec![Vec::new(); self.sections.len()];
        let mut current = None;
        for line in text.split('\n') {
            if let Some(heading) = line.strip_prefix("### ") {
                current = Some(self.sections.iter().position(|section| section == heading)?);
            } else if let (Some(at), Some(item)) = (current, line.strip_prefix("- ").or_else(|| line.strip_prefix("> "))) {
                items[at].push(item);
            } else if !line.is_empty() {
                return None;
            }
        }
        if items.iter().all(Vec::is_empty) || !items.iter().flatten().all(|item| self.plain(item)) {
            return None;
        }
        // Written again, the lines must give the same text. An earlier release quoted what was said.
        let written = |quoted: bool| {
            let blocks = self.sections.iter().zip(&items).enumerate().filter(|(_, (_, items))| !items.is_empty());
            let blocks = blocks.map(|(at, (heading, items))| {
                let (mark, between) = if quoted && at + 1 == self.sections.len() { ("> ", "\n\n") } else { ("- ", "\n") };
                let items: Vec<String> = items.iter().map(|item| format!("{mark}{item}")).collect();
                format!("### {heading}\n\n{}", items.join(between))
            });
            blocks.collect::<Vec<_>>().join("\n\n")
        };
        if text != written(false) && text != written(true) {
            return None;
        }
        let at = self.sections.iter().position(|section| *section == self.decided)?;
        Some(items.swap_remove(at))
    }

    /// Whether `episode_capture._line` takes the line and leaves it as it is.
    fn plain(&self, line: &str) -> bool {
        let words: Vec<&str> = line.split(fold::is_space).filter(|word| !word.is_empty()).collect();
        !line.is_empty() && words.join(" ") == line && !line.contains(|c: char| c.is_control() || self.barred.contains(c))
    }

    /// The finding with the day that it sorts by.
    fn finding(
        &self, corpus: &Corpus, live: &Page, decided: usize, open: &[&str], citing: &[String], looked: Vec<String>,
    ) -> Result<(String, Finding), Reason> {
        let names = &corpus.reader.state.names;
        let reference = match read::identity(&live.front, &names.identity_keys)? {
            Identity::Valid(id) => J::Str(format!("{}{id}", names.ref_prefix)),
            Identity::Missing => J::Null,
        };
        let captured = match live.front.get("captured").filter(|captured| truthy(captured)) {
            None => None,
            Some(Y::Time(at)) => Some(dump::time(at)),
            Some(other) => Some(python_str(other)?.ok_or(Reason::PageUnported)?),
        };
        let day = match &captured {
            Some(captured) => days::day_of(Some(&Y::Str(captured.clone())))?,
            None => None,
        };
        // An unknown day is the first day of all.
        let due = day.or_else(|| Day::from_ordinal(1)).ok_or(Reason::PageUnported)?.iso();
        let Some(Y::Str(episode)) = live.front.get("episode") else { return Err(Reason::PageUnported) };
        let signed: Vec<&str> = [live.path.as_str()]
            .into_iter()
            .chain(open.iter().copied())
            .chain([""])
            .chain(citing.iter().map(String::as_str))
            .collect();
        let count = |number: usize| J::Int(number as i64);
        let meta = J::obj([
            ("episode", J::str(episode)),
            ("live_ref", reference),
            ("captured", captured.map_or(J::Null, J::Str)),
            ("due_since", J::str(&due)),
            ("decided", count(decided)),
            ("open", count(open.len())),
            ("signal_version", J::str(&sha256::hex_digest(signed.join("\u{1f}").as_bytes())[..16])),
        ]);
        let detail = format!("Recap has {} of {decided} decided item(s) in no recap {}", open.len(), self.wording);
        let mut finding = info(CATEGORY, live, detail, FIX, meta);
        finding.decided_by = looked;
        Ok((due, finding))
    }
}

/// What a reference in a header names.
enum Named {
    Page(String),
    Nothing,
    /// A page that Python finds by a step that is not ported, or none.
    Unsure,
}

struct Survey<'a> {
    corpus: &'a Corpus<'a>,
    state: &'a State,
    rules: &'a Rules,
    pages: HashMap<&'a str, &'a Page>,
    links: Links<'a>,
}

impl Survey<'_> {
    /// `source_coverage.evaluate`: the live pages that the recap names in `ingested_into` and that cite it. `looked` takes
    /// each page that was asked.
    fn citing(&self, recap: &Page, looked: &mut Vec<String>) -> Result<Vec<String>, Reason> {
        let mut references = Vec::new();
        recap.front.get("ingested_into").map(|value| entries(value, &mut references));
        if references.is_empty() {
            return Ok(Vec::new());
        }
        let accepted = self.corrected(recap, looked)?;
        let mut citing = Vec::new();
        for reference in references {
            let path = match self.locate(reference)? {
                Named::Page(path) => path,
                Named::Nothing => continue,
                Named::Unsure => return Err(Reason::PageUnported),
            };
            let Some(page) = self.pages.get(path.as_str()) else { continue };
            looked.push(path.clone());
            // A status that no registry has leaves a page live, as none does.
            let class = status_class(self.state.statuses.as_ref(), page.front.get("status"))?;
            if class.is_none_or(|class| class == "live") && self.claims(page, &accepted)? {
                citing.push(path);
            }
        }
        Ok(citing)
    }

    /// The recap and the pages that it corrects (`source_coverage._corrected_paths`): a page that cites one of them cites it.
    fn corrected(&self, recap: &Page, looked: &mut Vec<String>) -> Result<Vec<String>, Reason> {
        let mut paths = vec![recap.path.clone()];
        let mut page = Some(recap);
        while let Some(Y::Str(reference)) = page.and_then(|page| page.front.get("supersedes")) {
            if paths.len() > self.rules.most_hops {
                break;
            }
            match self.locate(reference)? {
                Named::Page(path) if !paths.contains(&path) => {
                    page = self.pages.get(path.as_str()).copied();
                    looked.extend(page.map(|page| page.path.clone()));
                    paths.push(path);
                }
                Named::Unsure => return Err(Reason::PageUnported),
                _ => break,
            }
        }
        Ok(paths)
    }

    /// Whether a source that the page claims is one of these (`source_coverage._claims`).
    fn claims(&self, page: &Page, accepted: &[String]) -> Result<bool, Reason> {
        if !typed(page.front.get("type"), &self.rules.compiled)? {
            return Ok(false);
        }
        let one;
        let claims = match page.front.get("sources") {
            None | Some(Y::Null) => return Ok(false),
            Some(Y::Seq(claims)) => claims.as_slice(),
            Some(claim) => {
                one = [claim.clone()];
                &one
            }
        };
        let managed = &self.corpus.reader.state.vault.managed_prefix;
        let mut unsure = false;
        for claim in claims {
            let named = match claim {
                Y::Str(claim) => self.locate(claim)?,
                // The text that Python makes of a list, a number or nothing could still be a page's title.
                _ => Named::Unsure,
            };
            match named {
                Named::Page(path) => {
                    let below = path.strip_prefix(managed.as_str()).unwrap_or(&path);
                    if self.rules.sources.iter().any(|folder| below.starts_with(folder)) && accepted.contains(&path) {
                        return Ok(true);
                    }
                }
                Named::Nothing => {}
                Named::Unsure => unsure = true,
            }
        }
        if unsure { Err(Reason::PageUnported) } else { Ok(false) }
    }

    /// `memory_refs.has_ref_prefix`.
    fn memory(&self, target: &str) -> bool {
        let spaces = self.corpus.reader.state.names.ref_prefix.split_once("://").map_or("", |(_, space)| space);
        let heads = SCHEMES.iter().map(|scheme| format!("{scheme}{spaces}"));
        heads.into_iter().any(|head| target.get(..head.len()).is_some_and(|start| start.eq_ignore_ascii_case(&head)))
    }

    /// `source_closure.locate` for the owner.
    fn locate(&self, reference: &str) -> Result<Named, Reason> {
        // `vault.split_wikilink_target`.
        let mut target = py_strip(reference);
        if let Some(inner) = target.strip_prefix("[[").and_then(|inner| inner.strip_suffix("]]")) {
            target = py_strip(inner);
        }
        let target = py_strip(target.split('|').next().unwrap_or_default()).split('#').next().unwrap_or_default();
        let target = target.trim_end_matches(fold::is_space);
        if target.is_empty() {
            return Ok(Named::Nothing);
        }
        if let Some((scheme, _)) = target.split_once(':') {
            // A reference to a page by its id is not ported, and neither is a scheme in letters that only fold to ASCII.
            let external = scheme.starts_with(|c: char| c.is_ascii_alphabetic())
                && scheme.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '.' | '-'));
            return Ok(if external && !self.memory(target) { Named::Nothing } else { Named::Unsure });
        }
        if target.contains(['\\', '[', ']']) || target.split('/').any(|part| matches!(part, "" | "." | "..")) {
            return Ok(Named::Unsure);
        }
        let found = match self.links.resolve(target)? {
            Found::One(page) if page.path.ends_with(".md") && !page.path.contains('#') => Named::Page(page.path),
            Found::Nothing => Named::Nothing,
            // A row of a collection may have left this path. It is no file, which this reader asks for.
            Found::Unsure(pages) if pages.is_empty() => Named::Nothing,
            _ => Named::Unsure,
        };
        if target.contains('/') {
            // Python first asks for a file at the path itself, which the index of names may not have.
            let key = py_strip(target.strip_suffix(".md").unwrap_or(target));
            let state = self.corpus.reader.state;
            for path in [format!("{key}.md"), format!("{}{key}.md", state.vault.managed_prefix)] {
                if matches!(&found, Named::Page(found) if *found == path) {
                    break;
                }
                if read::present(&Path::new(&state.vault.root).join(&path))? || super::stored(self.corpus, &path)?.is_some() {
                    return Ok(Named::Unsure);
                }
            }
        }
        Ok(found)
    }
}

/// `source_coverage._entries`: each text once, also in a list inside the list, as `[[x]]` without quotes is.
fn entries<'a>(value: &'a Y, found: &mut Vec<&'a str>) {
    match value {
        Y::Str(text) => {
            let text = py_strip(text);
            if !text.is_empty() && !found.contains(&text) {
                found.push(text);
            }
        }
        Y::Seq(items) => items.iter().for_each(|item| entries(item, found)),
        _ => {}
    }
}
