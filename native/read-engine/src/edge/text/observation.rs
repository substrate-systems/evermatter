//! The text of a page that gains or changes one observation, and the file of the decision that its note needs no
//! relation.
//!
//! Python's editor writes the same bytes (`observe_memory._add_compact`, `_append_rich`, `_place_dated_block`,
//! `_rebuild_source`).

use serde_json::{json, Value};

use super::Body;
use crate::derive::text::{lines, Fence};
use crate::derive::unicode::is_space;
use crate::derive::{parse, units};
use crate::note::args::Observation;
use crate::note::edited::outline;

/// The section that holds the observations of one line, and the level of its heading.
const SECTION: &str = "Observations";
pub const LEVEL: usize = 2;

/// The rows of a unit under a heading, in their order.
pub const ROWS: [&str; 8] = ["category", "id", "tags", "context", "verdict", "check_by", "as_of", "until"];

/// The page `stored` with `observation` at the end of its section, or at the end of the page under a heading of its
/// own; `is_nested` puts the heading into the section. None for a page whose text Python would write in another way or
/// not at all.
pub fn added(stored: &str, observation: &Observation, is_nested: bool, anchor: &str, day: &str) -> Option<Body> {
    rebuilt(stored, &placed(parse::split(stored).body, observation, is_nested, anchor)?, day)
}

/// The body of a page with a new observation, as `added` has it.
pub fn placed(body: &str, observation: &Observation, is_nested: bool, anchor: &str) -> Option<String> {
    Some(match &observation.kind {
        None => with_line(body, &line(observation, anchor))?,
        Some(kind) if is_nested => in_section(body, &block(observation, kind, anchor, LEVEL + 1)?)?,
        Some(kind) => appended(body, &block(observation, kind, anchor, LEVEL)?),
    })
}

/// The page `stored` with another body and the day of the change (`_rebuild_source`). None as for `added`.
pub fn rebuilt(stored: &str, body: &str, day: &str) -> Option<Body> {
    if stored.contains('\r') || !stored.starts_with("---\n") {
        return None; // Python edits with line feeds and puts the page's own endings back
    }
    let header = parse::split(stored).header;
    // Also a rule further down the page makes this true: it looks for the first closing line before an empty one.
    let blank = if stored[4..].contains("\n---\n\n") { "\n" } else { "" };
    let end = if body.ends_with('\n') { "" } else { "\n" };
    Some(Body(format!("---\n{}\n---\n{blank}{body}{end}", updated(header?, day)).into_bytes()))
}

/// `_render_unit` of one line.
pub fn line(observation: &Observation, anchor: &str) -> String {
    let tags: String = observation.tags.iter().map(|tag| format!(" #{tag}")).collect();
    let context = observation.context.as_ref().map(|context| format!(" ({context})")).unwrap_or_default();
    format!("- [{}] {}{tags}{context} ^{anchor}", observation.categories.join(", "), observation.content)
}

/// `_render_unit` of a unit under a heading that names its kind, `level` deep. None for a kind that Python's `title`
/// capitalizes by more than ASCII letters.
pub fn block(observation: &Observation, kind: &str, anchor: &str, level: usize) -> Option<String> {
    if !kind.bytes().all(|b| b.is_ascii_lowercase() || b == b'_') {
        return None;
    }
    let words = kind.split('_').map(|word| word.get(..1).unwrap_or("").to_uppercase() + word.get(1..).unwrap_or(""));
    let heading = words.collect::<Vec<_>>().join(" ");
    let tags = observation.tags.join(", ");
    let values = [
        Some(observation.categories.join(", ")),
        Some(anchor.to_owned()),
        Some(tags).filter(|tags| !tags.is_empty()),
        observation.context.clone(),
        observation.verdict.clone(),
        observation.check_by.clone(),
        observation.as_of.clone(),
        observation.until.clone(),
    ];
    let rows = ROWS.iter().zip(values).filter_map(|(key, value)| Some(format!("- {key}: {}\n", value?)));
    let rows: String = rows.collect();
    Some(format!("{} {heading}\n{rows}\n{}", "#".repeat(level), observation.content))
}

/// `_add_compact`: the line below the last one of its section, before the first heading inside it.
fn with_line(body: &str, line: &str) -> Option<String> {
    let headings = headings(body);
    let mut sections = headings.iter().enumerate().filter(|(_, heading)| is_section(heading.1, heading.2));
    let Some((index, _)) = sections.next() else {
        return Some(appended(body, &format!("## {SECTION}\n\n{line}")));
    };
    if sections.next().is_some() {
        return None;
    }
    // The next heading of any level: a deeper one opens a part of the section, another one ends it.
    Some(inserted(body, headings.get(index + 1).map_or(body.len(), |&(start, ..)| start), line))
}

/// Whether no line of the unit below its heading can be a heading or open another block (`_fits_nested_block`).
pub fn is_closed(block: &str) -> bool {
    let opens = |text: &str| {
        let text = text.trim_start();
        let is_underline = |mark: char| !text.is_empty() && text.trim_end().chars().all(|c| c == mark);
        text.starts_with(['#', '`', '~', '<']) || is_underline('=') || is_underline('-')
    };
    !lines(block).iter().skip(1).any(|line| opens(line.text()))
}

/// Whether the section of the observations holds what stands at `at` (`_observation_section_containing`).
pub fn is_held(body: &str, at: usize) -> bool {
    read(body).iter().any(|(start, end)| (start + 1..*end).contains(&at))
}

/// Whether a reader of the page sees the heading of the unit in `place`, and no other one there that is not deeper
/// (`_guard_nested_observation_span`).
pub fn is_whole(body: &str, [start, end]: [usize; 2], depth: usize) -> bool {
    let seen = seen(body);
    let is_other = |(at, level, _): &(usize, usize, String)| (start + 1..end).contains(at) && *level <= depth;
    seen.iter().any(|(at, level, _)| (*at, *level) == (start, depth)) && !seen.iter().any(is_other)
}

/// The sections of the observations as the lines of the page show them (`_observation_sections`).
fn read(body: &str) -> Vec<(usize, usize)> {
    let headings = headings(body).into_iter().map(|(start, level, title)| (start, level, title.to_owned()));
    sections(&headings.collect::<Vec<_>>(), body.len())
}

/// `_place_dated_block`: the unit at the end of the section. None where Python's two readers of headings do not agree
/// on the section or could take a line of the unit for a heading, and for a page whose Markdown hides the unit.
fn in_section(body: &str, block: &str) -> Option<String> {
    if !is_closed(block) {
        return None;
    }
    let (read, shown) = (read(body), sections(&seen(body), body.len()));
    let (from, placed) = match (read.as_slice(), shown.as_slice()) {
        ([], []) => (body.len(), appended(body, &format!("## {SECTION}\n\n{block}"))),
        ([read], [shown]) if read == shown => (read.1, inserted(body, read.1, block)),
        _ => return None,
    };
    let is_shown = seen(&placed).iter().any(|(start, ..)| *start >= from && placed[*start..].starts_with(block));
    is_shown.then_some(placed)
}

/// Where each section of the observations starts and ends.
fn sections(headings: &[(usize, usize, String)], end: usize) -> Vec<(usize, usize)> {
    let own = headings.iter().enumerate().filter(|(_, (_, level, title))| is_section(*level, title));
    let next = |index: usize| headings[index + 1..].iter().find(|(_, level, _)| *level <= LEVEL);
    own.map(|(index, (start, ..))| (*start, next(index).map_or(end, |(start, ..)| *start))).collect()
}

fn is_section(level: usize, title: &str) -> bool {
    level == LEVEL && units::registry_label(title) == units::registry_label(SECTION)
}

/// The byte, the level and the title of each heading that a reader of the page sees.
fn seen(body: &str) -> Vec<(usize, usize, String)> {
    // The reader of the headings also counts a carriage return without a line feed as the end of a line.
    let ends = body.match_indices(['\r', '\n']).filter(|(at, _)| !body[*at..].starts_with("\r\n"));
    let starts: Vec<usize> = std::iter::once(0).chain(ends.map(|(at, _)| at + 1)).collect();
    outline(body, false).into_iter().map(|heading| (starts[heading.line], heading.level, heading.title)).collect()
}

/// `_insert_observation`.
fn inserted(body: &str, at: usize, text: &str) -> String {
    let (before, after) = body.split_at(at);
    let end = if after.is_empty() { "\n" } else { "\n\n" };
    format!("{before}{}{text}{end}{after}", gap(before))
}

/// `_append_rich`.
fn appended(body: &str, text: &str) -> String {
    let gap = if body.is_empty() { "" } else { gap(body) };
    format!("{body}{gap}{text}\n")
}

/// What makes an empty line after `text`.
fn gap(text: &str) -> &'static str {
    match text {
        text if text.ends_with("\n\n") => "",
        text if text.ends_with('\n') => "\n",
        _ => "\n\n",
    }
}

/// The byte, the level and the title of each heading outside fences (`_observation_sections`).
fn headings(body: &str) -> Vec<(usize, usize, &str)> {
    let mut fence = Fence::default();
    let mut found = Vec::new();
    for line in lines(body) {
        let text = line.text();
        if fence.covers(text) {
            continue;
        }
        let level = text.bytes().take_while(|&b| b == b'#').count();
        let is_blank = |c: char| matches!(c, ' ' | '\t');
        if (1..=6).contains(&level) && text[level..].starts_with(is_blank) {
            let title = text[level..].trim_matches(is_blank).trim_end_matches('#').trim_end_matches(is_blank);
            found.push((line.byte, level, title));
        }
    }
    found
}

/// The header with `day` in its first `updated` line, or in a new last one.
pub(super) fn updated(header: &str, day: &str) -> String {
    let mut start = 0;
    for line in header.split('\n') {
        if line.starts_with("updated:") {
            return format!("{}updated: {day}{}", &header[..start], &header[start + line.len()..]);
        }
        start += line.len() + 1;
    }
    format!("{}\nupdated: {day}", header.trim_end_matches(is_space))
}

/// The file that keeps why the note with the id `memory` needs no relation, for its text with the digest `fingerprint`
/// (`relation_review.build_lifecycle_decision`).
pub fn reviewed_none(memory: &str, fingerprint: &str, reason: &str) -> Body {
    let mut record = json!({
        "schema_version": 1, "contract_version": 1, "kind": "reviewed_none",
        "page_identity": memory, "after_fingerprint": fingerprint, "reason": reason,
    });
    // serde_json sorts an object's keys, as Python's `sort_keys` does.
    let digest = crate::sha256::hex_digest(record.to_string().as_bytes());
    record["decision_hash"] = Value::String(digest);
    Body(format!("{record:#}\n").into_bytes())
}
