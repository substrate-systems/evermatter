//! The lane that ranks pages by meaning (`find_candidates.collect_candidates`, the vector part), and what reads
//! it: the lexical votes that it withholds and the chunk that a hit shows.

use std::collections::HashSet;
use std::sync::LazyLock;

use regex::Regex;
use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::encoder::Settings;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::resident::proof::Sidecar;

use super::excerpt;
use super::pages::Pages;
use super::query::{space, Query};
use super::rank;
use super::ties::Lane;

/// `find_candidates`: rows read per page of the lane.
pub const ROWS_PER_PAGE: usize = 3;
/// `find_results.MIN_CHUNK_EXCERPT_CHARS`.
const PROSE: usize = 40;

/// The encoder and the sidecar that the worker ranks by (`read_engine_search_state._vectors`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Vectors {
    pub encoder: Settings,
    pub sidecar: Sidecar,
}

/// Pages whose recording Python scores again when a hit lists one (`find.py`, `prefer_source_passages`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Recordings {
    /// `epistemic_graph.source_fields`.
    fields: Vec<String>,
    /// `media_engines.SPEECH_KINDS`.
    pub kinds: HashSet<String>,
}

/// `find_policy.lexical_visibility`: the pages whose lexical votes fusion withholds. When the best page by meaning
/// holds no content word of the query, a page in another script than that one votes by words only if it holds all.
pub fn withheld(
    query: &Query,
    lane: &Lane,
    words: [&[String]; 2],
    weights: &[f64],
    config: &rank::Config,
    depth: usize,
    function: &HashSet<String>,
    pages: &Pages,
) -> Result<HashSet<String>, Reason> {
    let mut withheld = HashSet::new();
    let content = query.content_words(function);
    if content == 0 {
        return Ok(withheld);
    }
    let mut scripts = Vec::new();
    for lead in lane.leads() {
        if query.content_held(&pages.page(lead)?.stems, function) == 0 {
            scripts.push(pages.facts(lead)?.script.clone());
        }
    }
    let lexical: HashSet<&str> = words.iter().flat_map(|lane| lane.iter().map(String::as_str)).collect();
    let fused = rank::fuse(&[&lane.ranking, words[0], words[1]], weights, config);
    for script in scripts {
        let mut kept = 0;
        for (path, _) in &fused {
            if kept >= depth && !lane.open() {
                break;
            }
            if lexical.contains(path.as_str())
                && pages.facts(path)?.script != script
                && query.content_held(&pages.page(path)?.stems, function) < content
            {
                // Which pages lose their votes depends on the order, so an open lane can withhold none.
                if lane.open() {
                    return Err(Reason::VectorLane);
                }
                withheld.insert(path.clone());
            } else {
                kept += 1;
            }
        }
    }
    Ok(withheld)
}

/// `find_results.semantic_excerpt` of a page whose searched text is its body.
pub fn excerpt(chunk: &str, title: &str, keyword: Option<&str>) -> String {
    let title = title.trim_matches(space);
    let body = match chunk.strip_prefix(title).and_then(|rest| rest.strip_prefix("\n\n")) {
        Some(rest) if !title.is_empty() => rest,
        _ => chunk,
    };
    if let Some(keyword) = keyword.filter(|keyword| !keyword.is_empty() && !carries_prose(body)) {
        return keyword.to_owned();
    }
    let shown: Vec<char> = body.trim_matches(space).chars().take(excerpt::MAX).collect();
    let more = (body.chars().count() > excerpt::MAX).then_some('\u{2026}');
    // `collapse` drops the space at the end, but the mark must follow the last word without one.
    let end = shown.iter().rposition(|c| !space(*c)).map_or(0, |at| at + 1);
    excerpt::collapse(shown[..end].iter().copied().chain(more))
}

/// `_chunk_carries_prose`: enough text outside the heading lines.
fn carries_prose(chunk: &str) -> bool {
    let breaks = |c: char| matches!(c, '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}');
    let lines = chunk.split(breaks).filter(|line| !heading(line)).map(|line| line.trim_matches(space));
    let lengths: Vec<usize> = lines.filter(|line| !line.is_empty()).map(|line| line.chars().count()).collect();
    lengths.iter().sum::<usize>() + lengths.len().saturating_sub(1) >= PROSE
}

/// `semantic_blocks._HEADING_RE`.
fn heading(line: &str) -> bool {
    let rest = line.trim_start_matches('#');
    (1..=6).contains(&(line.len() - rest.len())) && rest.starts_with(space)
}

/// The text of one chunk.
pub fn chunk_text(reader: &Reader, sidecar: &rusqlite::Connection, path: &str, chunk: i64) -> Result<String, Reason> {
    sidecar
        .prepare_cached("SELECT chunk_text FROM chunks WHERE file_path = ? AND chunk_idx = ?")
        .and_then(|mut statement| statement.query_row(rusqlite::params![path, chunk], |row| row.get(0)))
        .map_err(reader.fail(Reason::StoreError))
}

/// Whether the page lists a recording among its sources (`find._speech_pages` over `_listed_sources`). Python then
/// scores that recording's lines and may show it after the page: not ported.
pub fn lists_recording(reader: &Reader, recordings: &Recordings, path: &str) -> Result<bool, Reason> {
    static LINK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\[\[([^\]|\n]+)(?:\|[^\]\n]+)?\]\]").expect("a constant pattern"));
    let mut links = HashSet::new();
    for field in &recordings.fields {
        let mut statement = reader
            .conn
            .prepare_cached(
                "SELECT t.value FROM store_pages p, json_tree(p.frontmatter_json, ?2) t \
                 WHERE p.path = ?1 AND p.frontmatter_json IS NOT NULL AND t.type = 'text'",
            )
            .map_err(reader.fail(Reason::StoreError))?;
        let texts: Vec<String> = statement
            .query_map([path, &format!("$.\"{field}\"")], |row| row.get(0))
            .and_then(|rows| rows.collect())
            .map_err(reader.fail(Reason::StoreError))?;
        for text in &texts {
            let named: Vec<&str> = LINK.captures_iter(text).map(|link| link.get(1).map_or("", |link| link.as_str())).collect();
            // A text without a link names one page itself.
            let whole = named.is_empty();
            for link in if whole { vec![text.as_str()] } else { named } {
                let link = if whole { link } else { link.split('#').next().unwrap_or(link) };
                let link = link.trim_matches(space);
                links.insert(link.strip_suffix(".md").unwrap_or(link).trim_matches(space).trim_matches('/').to_owned());
            }
        }
    }
    let mut kind = reader
        .conn
        .prepare_cached("SELECT json_extract(ranking_json, '$.media_type') FROM pages WHERE path = ?")
        .map_err(reader.fail(Reason::StoreError))?;
    for link in links.iter().filter(|link| !link.is_empty()) {
        for path in [format!("{link}.md"), format!("{}{link}.md", reader.state.vault.managed_prefix)] {
            let found: Option<Option<String>> =
                kind.query_row([path], |row| row.get(0)).optional().map_err(reader.fail(Reason::StoreError))?;
            if found.flatten().is_some_and(|kind| recordings.kinds.contains(&kind)) {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A chunk of headings alone says nothing, and a tag line is no heading.
    #[test]
    fn a_chunk_shows_its_text_unless_it_holds_only_headings() {
        let long = "harbor ".repeat(40);
        assert_eq!(excerpt("Tide\n\nThe  tide\nturns.", " Tide ", None), "The tide turns.");
        assert_eq!(excerpt("## Tide\n\nshort", "T", Some("around tide")), "around tide");
        assert_eq!(excerpt("## Tide\n\nshort", "T", None), "## Tide short");
        assert_eq!(excerpt(&format!("#tag {long}"), "", Some("k")), format!("#tag {}\u{2026}", ["harbor"; 31].join(" ").get(..215).unwrap().trim_end()));
        assert!(heading("###### x") && !heading("####### x") && !heading("#x") && !heading(" # x"));
    }
}
