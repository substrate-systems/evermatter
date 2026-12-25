//! The lane that ranks pages by meaning (`find_candidates.collect_candidates`, the vector part), and what reads
//! it: the lexical votes that it withholds and the chunk that a hit shows.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, LazyLock};

use regex::Regex;
use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::encoder::Settings;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::recall::band::Chance;
use crate::resident::matrix::{self, Matrix, Row, ROUNDING};
use crate::resident::proof::Sidecar;
use crate::store::Control;

use super::excerpt;
use super::filters::Eligible;
use super::links::Links;
use super::pages::{dated, Pages};
use super::query::{space, Query};
use super::rank;
use super::ties::{Lane, NEAR};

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
    /// Nothing says yet that the sidecar covers the vault (`recall_migration.coverage_unchecked`).
    pub unchecked: bool,
    /// How many rows a filtered search reads before it reads the rest.
    pub first_rows: usize,
}

/// Pages whose recording Python scores again when a hit lists one (`find.py`, `prefer_source_passages`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Recordings {
    /// `epistemic_graph.source_fields`.
    fields: Vec<String>,
    /// `media_engines.SPEECH_KINDS`.
    pub kinds: HashSet<String>,
    /// The page types whose sources Python reads (`note_types.ranks_as_compiled`).
    notes: HashSet<String>,
    alpha: f64,
    least_rows: usize,
}

/// `find._CITED_RECORDING_NOTES`: a recording follows one of the first notes before the last hit.
pub const NOTES: usize = 3;

impl Recordings {
    /// Whether Python looks for a recording among the sources of a page of this type.
    pub fn note(&self, page_type: Option<&str>) -> Result<bool, Reason> {
        match page_type.map(|key| key.trim_matches(space)) {
            // A type in another script may fold as Python folds it and not here.
            Some(key) if !key.is_ascii() => Err(Reason::PageUnported),
            Some(key) => Ok(self.notes.contains(&key.to_ascii_lowercase())),
            None => Ok(false),
        }
    }
}

/// The vectors that one search ranks pages by, and the words' own.
pub struct Meaning<'a> {
    pub sidecar: &'a rusqlite::Connection,
    pub matrix: Arc<Matrix>,
    pub query: &'a [f32],
    /// The pages whose rows the store does not vouch for.
    pub withheld: HashSet<String>,
}

/// The recording that Python scores for a note, with the rows that can be its best one.
pub struct Pick {
    pub path: String,
    pub chunks: Vec<i64>,
    best: Row,
}

impl Meaning<'_> {
    /// The lane over `near`, the rows that can be among the best `most`, of which the best `read` give their stored
    /// scores.
    pub fn lane(&self, near: &[Row], most: usize, read: usize, depth: usize, control: &Control) -> Result<Lane, Reason> {
        let (front, back) = near.split_at(read);
        let front = matrix::exact(self.sidecar, self.query, front.to_vec(), control)?;
        let copies = matrix::copies(self.sidecar, &front, control)?;
        let copied = |at| copies.contains(&at);
        Ok(match back {
            [] => Lane::new(&front, copied, most, depth),
            _ => Lane::rough(&front, back, copied, most),
        })
    }

    /// For each of `notes` that lists a page in `shown`, its recording nearest to the query, when that is nearer than
    /// chance brings the best row of all the note's recordings (`chance_band.best_above_chance`). Best first.
    pub fn picks(
        &self,
        reader: &Reader,
        config: &Recordings,
        notes: &[HashSet<String>],
        shown: &HashSet<&String>,
        mut admitted: impl FnMut(&str) -> Result<bool, Reason>,
    ) -> Result<Vec<Pick>, Reason> {
        let scores = self.matrix.scores(self.query);
        let mut population = Vec::with_capacity(scores.len());
        let mut listed = HashMap::new();
        for (path, rows) in self.matrix.spans() {
            if self.withheld.contains(path) || !admitted(path)? {
                continue;
            }
            population.extend_from_slice(&scores[rows.clone()]);
            if notes.iter().any(|note| note.contains(path)) {
                listed.insert(path, rows);
            }
        }
        // Without a level Python goes by the order of the lane, which is not ported.
        let chance = Chance::of(&population, config.alpha, config.least_rows).ok_or(Reason::PageUnported)?;
        let mut picks: Vec<Pick> = Vec::new();
        for note in notes.iter().filter(|note| note.iter().any(|path| shown.contains(path))) {
            let held: Vec<usize> =
                note.iter().filter_map(|path| listed.get(path.as_str())).cloned().flatten().collect();
            let (level, slope) = chance.floor(held.len());
            let (rounding, near) = (f64::from(ROUNDING), f64::from(NEAR));
            let least = level - (slope + 1.0) * (rounding + near);
            let near_rows = held.into_iter().filter(|at| f64::from(scores[*at]) >= least);
            let rows = near_rows.map(|at| self.matrix.row(at, scores[at])).collect();
            let rows = matrix::exact(self.sidecar, self.query, rows, reader.control)?;
            let Some(best) = rows.first() else { continue };
            // The scores of the note's rows are exact here, but the level still comes from rounded ones.
            let blur = slope * rounding + (slope + 1.0) * near;
            let above = f64::from(best.score) - level;
            if above < -blur {
                continue;
            }
            let alike = &rows[..rows.partition_point(|row| best.score - row.score <= NEAR)];
            // Copies of one recording stand by path, as in `ties`.
            if above <= blur || (alike.iter().any(|row| row.path != best.path) && !self.copies(alike, reader)?) {
                return Err(Reason::VectorLane);
            }
            if picks.iter().all(|pick| *pick.path != *best.path) {
                let chunks = alike.iter().filter(|row| row.path == best.path).map(|row| row.chunk).collect();
                picks.push(Pick { path: best.path.to_string(), chunks, best: best.clone() });
            }
        }
        picks.sort_by(|one, other| other.best.score.total_cmp(&one.best.score).then_with(|| one.path.cmp(&other.path)));
        // Which of two alike comes first is not known.
        for pair in picks.windows(2) {
            if pair[0].best.score - pair[1].best.score <= NEAR
                && !self.copies(&[pair[0].best.clone(), pair[1].best.clone()], reader)?
            {
                return Err(Reason::VectorLane);
            }
        }
        Ok(picks)
    }

    fn copies(&self, rows: &[Row], reader: &Reader) -> Result<bool, Reason> {
        Ok(matrix::copies(self.sidecar, rows, reader.control)?.len() + 1 == rows.len())
    }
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

/// The page part of a link, as Python compares it (`vault.wikilink_page_key`).
fn key(link: &str) -> &str {
    let link = link.strip_suffix(".md").unwrap_or(link);
    link.trim_matches(space).trim_matches('/')
}

/// Whether the page at `path`, whose text links `texts`, names `source` there or in its source fields
/// (`find._cites_source`). A link can be relative to the vault or to the managed root.
pub fn cites(
    links: &Links,
    recordings: &Recordings,
    path: &str,
    texts: &[String],
    source: &str,
) -> Result<bool, Reason> {
    let name = key(source);
    let below = name.strip_prefix(&links.reader.state.vault.managed_prefix).unwrap_or(name);
    let names = |link: &str| link == name || link == below;
    Ok(texts.iter().any(|link| names(key(link)))
        || listed(links, &recordings.fields, path, |page| Ok(page == source))?.contains(source))
}

/// The paths that the page at `path` lists in these source fields (`transcript_passages.cited_paths` of
/// `epistemic_graph.source_link_paths`). A link names the page that the same link in a text names. One that names no
/// page, and a text without a link, stand for the path that they write, which can be relative to the managed root. A
/// link that Python may read in another way refuses only when a page that it may name `matters`.
pub fn listed(
    links: &Links,
    fields: &[String],
    path: &str,
    matters: impl Fn(&str) -> Result<bool, Reason>,
) -> Result<HashSet<String>, Reason> {
    static LINK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\[\[([^\]|\n]+)(?:\|[^\]\n]+)?\]\]").expect("a constant pattern"));
    let reader = links.reader;
    let prefix = &reader.state.vault.managed_prefix;
    // `epistemic_graph._with_md`
    let written = |text: &str| {
        let text = text.split(['#', '|']).next().unwrap_or(text).trim_matches(space).trim_matches('/');
        let below = !text.contains('/') || text.starts_with(prefix.as_str());
        if below { text.to_owned() } else { format!("{prefix}{text}") }
    };
    let mut paths = HashSet::new();
    let mut list = |link: &str| {
        let name = key(link);
        if !name.is_empty() {
            paths.insert(format!("{name}.md"));
            if !name.starts_with(prefix.as_str()) {
                paths.insert(format!("{prefix}{name}.md"));
            }
        }
    };
    for field in fields {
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
            let mut linked = LINK.captures_iter(text).filter_map(|link| link.get(1)).peekable();
            if linked.peek().is_none() {
                let name = written(text);
                // The store keeps an unquoted day as text, and Python lists no page for it.
                if dated(text) && (matters(&format!("{name}.md"))? || matters(&format!("{prefix}{name}.md"))?) {
                    return Err(Reason::PageUnported);
                }
                list(&name);
            }
            for link in linked {
                let link = link.as_str().split('#').next().unwrap_or_default().trim_matches(space);
                let named = if link.is_empty() || link.ends_with('/') { None } else { links.target(link, &matters)? };
                // `epistemic_graph.linked_page`: only a page of the managed folder counts as named.
                let named = named.filter(|page| page.starts_with(prefix.as_str()));
                list(&named.unwrap_or_else(|| written(link)));
            }
        }
    }
    Ok(paths)
}

/// The recordings among the sources that the page lists (`find._speech_pages` over `_listed_sources`), without those
/// that the caller's filters leave out.
pub fn listed_recordings(
    links: &Links,
    pages: &Pages,
    recordings: &Recordings,
    path: &str,
    eligible: Option<&Eligible>,
) -> Result<HashSet<String>, Reason> {
    let reader = links.reader;
    let recording = |path: &str| -> Result<bool, Reason> {
        let kind: Option<Option<String>> = reader
            .conn
            .prepare_cached("SELECT json_extract(ranking_json, '$.media_type') FROM pages WHERE path = ?")
            .and_then(|mut kind| kind.query_row([path], |row| row.get(0)).optional())
            .map_err(reader.fail(Reason::StoreError))?;
        Ok(eligible.is_none_or(|eligible| eligible.holds(path))
            && kind.flatten().is_some_and(|kind| recordings.kinds.contains(&kind))
            && pages.admissible(path)?)
    };
    let mut found = HashSet::new();
    for path in listed(links, &recordings.fields, path, recording)? {
        if recording(&path)? {
            found.insert(path);
        }
    }
    Ok(found)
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
