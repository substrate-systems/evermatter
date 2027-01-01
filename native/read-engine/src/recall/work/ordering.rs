//! A live note leads before the Source that it was compiled from (`working_set._compiled_first` over
//! `source_coverage.evaluate`): a short recap would else send the agent to an older account first.

use std::collections::{HashMap, HashSet};

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::merged;
use crate::protocol::Reason;
use crate::read::{self, Reader};
use crate::recall::state::States;
use crate::search::links::Links;
use crate::search::query::space;
use crate::search::rank::calendar_day;

/// `source_closure._eligible_path`: the folders, below the managed root, whose pages a note may be compiled from.
const CAPTURED: [&str; 2] = ["Sources/", "Evidence/"];
/// `memory_refs.REF_PREFIXES`.
const PAGES: [&str; 2] = ["exomem://memory/", "evermatter://memory/"];

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The keys of the note types that are compiled from Sources (`note_types.compiled`).
    pub compiled: HashSet<String>,
    /// How many corrections back a Source is followed (`source_corrections.MAX_HOPS`).
    most_corrections: usize,
}

impl Rules {
    /// `Basis.selects(value, compiled)`.
    pub fn compiled(&self, page_type: Option<&str>) -> Result<bool, Reason> {
        selects(&self.compiled, page_type)
    }
}

/// `Basis.selects` for the note types with these `keys`.
pub fn selects(keys: &HashSet<String>, page_type: Option<&str>) -> Result<bool, Reason> {
    let Some(page_type) = page_type else { return Ok(false) };
    // Only a type that is written in ASCII is folded alike for sure.
    let key = page_type.is_ascii().then(|| page_type.trim_matches(space).to_ascii_lowercase());
    Ok(keys.contains(&key.ok_or(Reason::PageUnported)?))
}

type Properties = Map<String, Value>;

/// The pages that may lead, best first, and what tells their order.
pub struct Ordering<'a> {
    pub reader: &'a Reader<'a>,
    pub states: States<'a>,
    pub rules: &'a Rules,
}

impl Ordering<'_> {
    pub fn compiled_first(&self, paths: Vec<String>) -> Result<Vec<String>, Reason> {
        if paths.len() < 2 {
            return Ok(paths);
        }
        let among: HashSet<&str> = paths.iter().map(String::as_str).collect();
        let links = Links::new(self.reader, self.states.pages.silence()?, self.states.pages.behind()?, self.states.pages.passages).with_files();
        let mut pages: HashMap<String, Option<Properties>> = HashMap::new();
        let mut ordered: Vec<String> = Vec::new();
        for path in &paths {
            for note in self.notes(path, &among, &links, &mut pages)? {
                if !ordered.contains(&note) {
                    ordered.push(note);
                }
            }
            if !ordered.contains(path) {
                ordered.push(path.clone());
            }
        }
        Ok(ordered)
    }

    /// The live pages `among` these that the Source at `path` names and that cite it back, in its order.
    fn notes(
        &self,
        path: &str,
        among: &HashSet<&str>,
        links: &Links,
        pages: &mut HashMap<String, Option<Properties>>,
    ) -> Result<Vec<String>, Reason> {
        let names: bool = self
            .reader
            .conn
            .prepare_cached(
                "SELECT EXISTS(SELECT 1 FROM store_pages WHERE path = ? AND instr(frontmatter_json, '\"ingested_into\"'))",
            )
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)))
            .map_err(self.reader.fail(Reason::StoreError))?;
        if !names {
            return Ok(Vec::new());
        }
        let mut named = Vec::new();
        entries(self.page(path, pages)?.and_then(|page| page.get("ingested_into")), &mut named)?;
        let mut found = Vec::new();
        let mut accepted: Option<Vec<String>> = None;
        for reference in named {
            let Some(note) = self.locate(&reference, links, |page| Ok(among.contains(page)))? else { continue };
            // A collection's manifest is no note: it is compiled from nothing.
            if !among.contains(note.as_str()) || self.states.pages.in_layer(&note)? {
                continue;
            }
            let Some(page) = self.page(&note, pages)?.cloned() else { continue };
            if !self.states.live(page.get("status"))? {
                continue;
            }
            if accepted.is_none() {
                accepted = Some(self.corrected(path, among, links, pages)?);
            }
            let accepted = accepted.as_deref().unwrap_or_default();
            if self.cites(&page, accepted, links)? {
                found.push(note);
            }
        }
        Ok(found)
    }

    /// The Source and the ones that it corrects (`_corrected_paths`), as far as a note may cite them.
    fn corrected(
        &self,
        path: &str,
        among: &HashSet<&str>,
        links: &Links,
        pages: &mut HashMap<String, Option<Properties>>,
    ) -> Result<Vec<String>, Reason> {
        let mut found = vec![path.to_owned()];
        let mut page = path.to_owned();
        while found.len() <= self.rules.most_corrections && among.contains(page.as_str()) {
            let before = match self.page(&page, pages)?.and_then(|page| page.get("supersedes")) {
                Some(Value::String(before)) => before.clone(),
                _ => break,
            };
            match self.locate(&before, links, |_| Ok(true))? {
                Some(before) if !found.contains(&before) => {
                    found.push(before.clone());
                    page = before;
                }
                _ => break,
            }
        }
        let managed = &self.reader.state.vault.managed_prefix;
        found.retain(|path| {
            let below = path.strip_prefix(managed.as_str()).unwrap_or(path);
            CAPTURED.iter().any(|folder| below.starts_with(folder))
        });
        Ok(found)
    }

    /// `source_coverage._claims`: whether a compiled page's `sources` name one of these.
    fn cites(&self, page: &Properties, accepted: &[String], links: &Links) -> Result<bool, Reason> {
        if !self.rules.compiled(page.get("type").and_then(Value::as_str))? {
            return Ok(false);
        }
        let claims = match page.get("sources") {
            None => &[],
            Some(Value::Array(claims)) => claims.as_slice(),
            Some(claim) => std::slice::from_ref(claim),
        };
        for claim in claims {
            let claim = match claim {
                Value::String(claim) => claim.clone(),
                Value::Number(claim) => claim.to_string(),
                // No other value is written like the name of a page.
                _ => continue,
            };
            let named = self.locate(&claim, links, |page| Ok(accepted.iter().any(|one| one == page)))?;
            if named.is_some_and(|named| accepted.contains(&named)) {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// `source_closure.locate`. `matters` says whether a page changes anything when a link names it.
    fn locate(
        &self,
        reference: &str,
        links: &Links,
        matters: impl Fn(&str) -> Result<bool, Reason>,
    ) -> Result<Option<String>, Reason> {
        let target = target(reference);
        let id = PAGES.iter().find_map(|head| {
            let (start, id) = target.split_at_checked(head.len())?;
            start.eq_ignore_ascii_case(head).then_some(id)
        });
        let Some(id) = id else {
            let named = !target.is_empty() && !elsewhere(target);
            return if named { links.target(target, matters) } else { Ok(None) };
        };
        let id = id.trim_matches(space).to_ascii_lowercase();
        if !read::canonical_uuid(&id) {
            return Err(Reason::PageUnported);
        }
        let mut statement = self
            .reader
            .conn
            .prepare_cached("SELECT path FROM identities WHERE status = 'valid' AND exomem_id = ? LIMIT 2")
            .map_err(self.reader.fail(Reason::StoreError))?;
        let mut owners: Vec<String> = statement
            .query_map([&id], |row| row.get(0))
            .and_then(Iterator::collect)
            .map_err(self.reader.fail(Reason::StoreError))?;
        Ok(match owners.len() {
            0 => merged::owner(self.reader.conn, &id).map_err(self.reader.fail(Reason::StoreError))?,
            1 => owners.pop(),
            _ => None,
        })
    }

    fn page<'p>(
        &self,
        path: &str,
        pages: &'p mut HashMap<String, Option<Properties>>,
    ) -> Result<Option<&'p Properties>, Reason> {
        if !pages.contains_key(path) {
            pages.insert(path.to_owned(), self.states.frontmatter(path)?);
        }
        Ok(pages[path].as_ref())
    }
}

/// `source_coverage._entries`: an unquoted `[[x]]` is written as a list in a list.
fn entries(value: Option<&Value>, found: &mut Vec<String>) -> Result<(), Reason> {
    match value {
        Some(Value::String(entry)) => {
            let entry = entry.trim_matches(space);
            // The store keeps an unquoted day as text, and Python reads it as no name.
            if calendar_day(entry).is_some() {
                return Err(Reason::PageUnported);
            }
            if !entry.is_empty() && found.iter().all(|known| known != entry) {
                found.push(entry.to_owned());
            }
        }
        Some(Value::Array(items)) => items.iter().try_for_each(|item| entries(Some(item), found))?,
        _ => {}
    }
    Ok(())
}

/// The page part of a link (`vault.split_wikilink_target`).
fn target(reference: &str) -> &str {
    let reference = reference.trim_matches(space);
    let bare = reference.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")).unwrap_or(reference);
    let named = bare.split('|').next().unwrap_or(bare).trim_matches(space);
    named.split('#').next().unwrap_or(named).trim_end_matches(space)
}

/// `source_closure._EXTERNAL_LOCATOR`: an address, not a page.
fn elsewhere(target: &str) -> bool {
    target.split_once(':').is_some_and(|(scheme, _)| {
        scheme.starts_with(|c: char| c.is_ascii_alphabetic())
            && scheme.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '.' | '-'))
    })
}
