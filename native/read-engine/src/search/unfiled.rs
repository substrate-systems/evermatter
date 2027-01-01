//! The matches that a project filter left out only because they belong to no project
//! (`commands._unfiled_matches_notice`): the same search over the pages without one, by the keyword reading alone
//! (`find._find_managed_keyword`).

use std::collections::HashSet;
use std::slice::from_ref;

use crate::protocol::Reason;
use crate::read::Reader;
use crate::recall::tokens;

use super::filters::Eligible;
use super::links::{self, Links};
use super::pages::Pages;
use super::parents::Parents;
use super::query::Query;
use super::{lexical, pagination, words, State};

/// What a reply says of them. The count is a floor, for the search itself reads more than the words.
pub fn notice(count: usize) -> String {
    format!("At least {}", counted(count))
}

/// What a list of the units that hold the words says of `found` ones, of which it counts at most `limit`.
pub fn listed(found: usize, limit: usize) -> String {
    if found < limit { counted(found) } else { notice(limit) }
}

fn counted(count: usize) -> String {
    let matches = if count == 1 { "match belongs" } else { "matches belong" };
    format!("{count} more {matches} to no project; search without the project filter to see them.")
}

/// The pages that the reply counts, at most as many as the search itself shows.
pub fn matches(
    reader: &Reader,
    search: &State,
    query: &Query,
    pages: &Pages,
    links: &Links,
) -> Result<Vec<String>, Reason> {
    let shown = pagination::release_limit(query.asked).min(query.pool);
    if shown == 0 {
        return Ok(Vec::new());
    }
    // Python reads a page whose rows are behind from its bytes, and counts by them.
    if !pages.behind()?.is_empty() {
        return Err(Reason::DerivationBehind);
    }
    let eligible = query.filters.unfiled_pages(reader, pages, query.scope())?;
    let mut parents = Parents::new(reader, pages, &search.parts);
    let mut found = literal(reader, query, &eligible, &mut parents)?;
    if !exact(query)? {
        if found.is_empty() {
            found = ranked(reader, search, query, &eligible, &mut parents)?;
        }
        if found.len() < query.pool {
            replacing(search, pages, links, &eligible, &mut parents, &mut found)?;
        }
    }
    found.truncate(shown);
    Ok(found)
}

/// `find_policy.exact_lookup`: only a page that holds the query itself answers one.
fn exact(query: &Query) -> Result<bool, Reason> {
    let words: Vec<&str> = query.words().collect();
    if query.norm.contains("[[") || !query.needles.iter().map(String::as_str).eq(words.iter().copied()) {
        return Ok(true);
    }
    Ok(words.len() < 2 && !words::question_units(&query.norm, true)?.iter().any(|unit| unit.run))
}

/// The pages that hold the query, or for which a page of theirs holds it.
fn literal(
    reader: &Reader,
    query: &Query,
    eligible: &Eligible,
    parents: &mut Parents,
) -> Result<Vec<String>, Reason> {
    let mut rows = query.pool * lexical::ROWS_PER_PAGE;
    loop {
        let matched = lexical::keyword(reader, query, rows, Some(eligible))?;
        let (mut seen, mut found) = (HashSet::new(), Vec::new());
        for path in &matched {
            // A part that its Source no longer lists takes a place in Python's list and then drops out of it.
            let page = parents.collapse(from_ref(path))?.pop().ok_or(Reason::PageUnported)?;
            if seen.insert(page.clone()) {
                found.push(page);
            }
        }
        if matched.len() < rows || found.len() >= query.pool {
            found.truncate(query.pool);
            return Ok(found);
        }
        rows *= 2;
    }
}

/// `find._bm25_groups`: the best pages for the words that carry the question.
fn ranked(
    reader: &Reader,
    search: &State,
    query: &Query,
    eligible: &Eligible,
    parents: &mut Parents,
) -> Result<Vec<String>, Reason> {
    // `working_set_runtime.content_words`.
    let mut words = tokens::tokens(&tokens::normalize(&query.norm)?);
    words.retain(|word| !search.question_stops.contains(word));
    if words.is_empty() {
        return Ok(Vec::new());
    }
    let mut asked = Query::parse(&words.join(" "), query.asked, 0)?;
    asked.vault = query.vault;
    let ranking = lexical::bm25(reader, &asked, search.ranking.depth(query.pool), Some(eligible))?;
    let mut found = parents.collapse(&ranking)?;
    found.truncate(query.pool);
    Ok(found)
}

/// `find._beyond_literal`: a page that was replaced also brings the current page at the end of its links.
fn replacing(
    search: &State,
    pages: &Pages,
    links: &Links,
    eligible: &Eligible,
    parents: &mut Parents,
    found: &mut Vec<String>,
) -> Result<(), Reason> {
    let mut seen: HashSet<String> = found.iter().cloned().collect();
    for at in 0..found.len() {
        let replaced = pages.page(&found[at])?;
        let Some(current) = current(search, pages, links, &replaced.superseded_by)? else { continue };
        if !eligible.holds(&current) || seen.contains(&current) {
            continue;
        }
        // Python counts a page of another Source by itself here.
        if parents.collapse(from_ref(&current))? != from_ref(&current) {
            return Err(Reason::PageUnported);
        }
        seen.insert(current.clone());
        found.push(current);
    }
    Ok(())
}

/// `find._current_successor`: the first link of each page, to the end.
fn current(search: &State, pages: &Pages, links: &Links, first: &[String]) -> Result<Option<String>, Reason> {
    let mut link = first.first().cloned();
    let (mut seen, mut last) = (HashSet::new(), None);
    while let Some(written) = link {
        let Some(path) = named(pages, links, &written)?.filter(|path| seen.insert(path.clone())) else {
            return Ok(None);
        };
        link = pages.page(&path)?.superseded_by.first().cloned();
        last = Some(path);
    }
    let Some(path) = last else { return Ok(None) };
    let carried = search.referents.carryable(pages.facts(&path)?.status.as_deref())?;
    Ok(Some(path).filter(|_| carried))
}

/// `find.successor_link_paths`, by the vault's names, which the worker keeps at hand. A page that recall may not return
/// reads there as none, and another one may then have the name.
fn named(pages: &Pages, links: &Links, link: &str) -> Result<Option<String>, Reason> {
    let target = links::page_part(link);
    let path = links.target(target, |_| Ok(true))?;
    let hidden = path.as_deref().map_or(Ok(false), |path| pages.recalled(path).map(|recalled| !recalled))?;
    if hidden || target.contains('|') { Err(Reason::PageUnported) } else { Ok(path) }
}
