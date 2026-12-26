//! The text of a hit: the part of a page's body that a query matches (`find_results.py`), cut for a reply.
//!
//! Positions and lengths count characters, as Python counts them.

use std::collections::HashSet;

use super::preview_links::{self, LOOKAROUND};
use super::query::{space, Query};
use super::words::{self, Unported};

const RADIUS: usize = 100;
pub const MAX: usize = 220;
/// `egress.COMPACT_HIT_EXCERPT_MAX`.
const COMPACT_MAX: usize = 240;

/// A page's text as the excerpt and the literal match read it.
pub struct Text {
    pub title_norm: String,
    pub body_norm: String,
    /// `body_stripped`, by character.
    pub body: Vec<char>,
}

/// Each run of white space as one space, and none at the ends.
pub fn collapse(text: impl IntoIterator<Item = char>) -> String {
    let mut out = String::new();
    let mut gap = false;
    for c in text {
        if space(c) {
            gap = true;
        } else {
            if gap && !out.is_empty() {
                out.push(' ');
            }
            gap = false;
            out.push(c);
        }
    }
    out
}

pub fn leading(body: &[char]) -> String {
    preview(body, 0, body.len().min(MAX), None, false, false)
}

fn around(body: &[char], at: usize, length: usize) -> String {
    let start = at.saturating_sub(RADIUS);
    let end = body.len().min(at + length + RADIUS);
    preview(
        body,
        start.min(end),
        end,
        Some((at, at + length)),
        start > 0,
        end < body.len(),
    )
}

fn preview(
    body: &[char],
    start: usize,
    end: usize,
    focus: Option<(usize, usize)>,
    left_mark: bool,
    right_mark: bool,
) -> String {
    let (shown, left, right) = preview_links::trim_edges(body, start, end, focus);
    let leading = (left || left_mark).then_some('…');
    let trailing = (right || right_mark).then_some('…');
    collapse(
        leading
            .into_iter()
            .chain(shown.trim_matches(space).chars())
            .chain(trailing),
    )
}

/// Datasets and transcripts choose their cut after collapsing whitespace.
pub fn collapsed(text: &str, query: &Query) -> String {
    let body: Vec<char> = collapse(text.chars())
        .chars()
        .take(MAX + LOOKAROUND + 1)
        .collect();
    let end = body.len().min(MAX);
    let (shown, _, right) =
        preview_links::trim_edges(&body, 0, end, visible_match(&body[..end], query));
    if right {
        format!("{}…", shown.trim_end_matches(space))
    } else {
        shown
    }
}

pub fn chunk(body: &str, source: &str, source_title: &str, query: &Query) -> String {
    let more = body.chars().count() > MAX;
    let body = body.trim_matches(space);
    let preview_text: Vec<_> = body.chars().take(MAX).collect();
    let prefix = format!("{source_title}\n\n");
    let offset = if !source_title.is_empty() && body.starts_with(&prefix) {
        prefix.chars().count()
    } else {
        0
    };
    if offset < preview_text.len() {
        let piece = if offset == 0 {
            body
        } else {
            &body[prefix.len()..]
        };
        if let Some(at) = source.find(piece) {
            let since = source[..at]
                .char_indices()
                .rev()
                .nth(LOOKAROUND - 1)
                .map_or(0, |(at, _)| at);
            let before = source[since..at].chars().count();
            let len = preview_text.len() - offset;
            let window: Vec<_> = source[since..]
                .chars()
                .take(before + len + LOOKAROUND + 1)
                .collect();
            let focus = visible_match(&preview_text[offset..], query)
                .map(|(from, to)| (from + before, to + before));
            let shown = preview(&window, before, before + len, focus, false, more);
            return collapse(preview_text[..offset].iter().copied().chain(shown.chars()));
        }
        if let Some((window, at)) = folded_chunk_window(source, piece) {
            let visible: Vec<_> = collapse(preview_text[offset..].iter().copied())
                .chars()
                .collect();
            let focus = visible_match(&visible, query).map(|(from, to)| (from + at, to + at));
            let shown = preview(&window, at, at + visible.len(), focus, false, more);
            return collapse(preview_text[..offset].iter().copied().chain(shown.chars()));
        }
    }
    let context: Vec<_> = body.chars().take(MAX + LOOKAROUND + 1).collect();
    preview(
        &context,
        0,
        preview_text.len(),
        visible_match(&preview_text, query),
        false,
        more,
    )
}

/// Locate a word-packed chunk without making a whitespace-folded copy of the page.
fn folded_chunk_window(source: &str, piece: &str) -> Option<(Vec<char>, usize)> {
    if piece.chars().count() > LOOKAROUND {
        return None;
    }
    let (head, _) = piece.split_once(' ')?;
    if head.is_empty() {
        return None;
    }
    for (at, _) in source.match_indices(head).take(8) {
        let after = collapse(
            source[at..]
                .chars()
                .take(piece.chars().count() + LOOKAROUND + 1),
        );
        if after.starts_with(piece) {
            let before = source[..at]
                .char_indices()
                .rev()
                .nth(LOOKAROUND - 1)
                .map_or(0, |(at, _)| at);
            let mut prefix = collapse(source[before..at].chars());
            if !prefix.is_empty() && source[..at].ends_with(space) {
                prefix.push(' ');
            }
            let start = prefix.chars().count();
            return Some((prefix.chars().chain(after.chars()).collect(), start));
        }
    }
    None
}

fn visible_match(text: &[char], query: &Query) -> Option<(usize, usize)> {
    let (start, length) = anchor_span(text, query).ok()??;
    Some((start, start + length))
}

/// `make_excerpt`: around the first needle that the body holds; None when the page lacks one.
pub fn literal(text: &Text, query: &Query) -> Option<String> {
    if !query.literal_in(&text.title_norm, &text.body_norm) {
        return None;
    }
    let anchor = query.needles.iter().find_map(|needle| {
        let at = text.body_norm.find(needle.as_str())?;
        Some((text.body_norm[..at].chars().count(), needle.chars().count()))
    });
    Some(match anchor {
        Some((at, length)) => around(&text.body, at, length),
        None => leading(&text.body),
    })
}

/// `stem_anchored_excerpt`: around the first word of the body that carries a stem of the query.
pub fn by_stem(text: &Text, query: &Query) -> Result<String, Unported> {
    let body = &text.body;
    if body.is_empty() {
        return Ok(String::new());
    }
    let ascii = query.norm.is_ascii() && body.iter().all(char::is_ascii);
    let stems = stems(query)?;
    let span = if ascii {
        ascii_span(body, &stems)
    } else {
        words::first_span(body, &stems)?
    };
    Ok(match span {
        Some((at, length)) => around(body, at, length),
        None => leading(body),
    })
}

/// `_query_stems_for_anchor`.
fn stems(query: &Query) -> Result<HashSet<String>, Unported> {
    let mut stems = HashSet::new();
    for word in query.words() {
        if word.is_ascii() {
            stems.insert(words::stem_word(word));
        } else {
            stems.extend(
                words::units(word, true)?
                    .into_iter()
                    .flat_map(|unit| unit.stems),
            );
        }
    }
    Ok(stems)
}

/// `anchor_in`: where the query first matches the text, by a needle or else by a stem.
pub fn anchor(text: &[char], query: &Query) -> Result<Option<usize>, Unported> {
    Ok(anchor_span(text, query)?.map(|(at, _)| at))
}

fn anchor_span(text: &[char], query: &Query) -> Result<Option<(usize, usize)>, Unported> {
    let lowered = text.iter().collect::<String>().to_lowercase();
    for needle in &query.needles {
        if let Some(at) = lowered.find(needle.as_str()) {
            return Ok(Some((
                lowered[..at].chars().count(),
                needle.chars().count(),
            )));
        }
    }
    words::first_span(text, &stems(query)?)
}

fn ascii_span(body: &[char], stems: &HashSet<String>) -> Option<(usize, usize)> {
    let mut at = 0;
    while at < body.len() {
        let length = body[at..]
            .iter()
            .take_while(|c| c.is_ascii_alphanumeric())
            .count();
        if length > 0 {
            let word: String = body[at..at + length]
                .iter()
                .map(char::to_ascii_lowercase)
                .collect();
            if stems.contains(&words::stem_word(&word)) {
                return Some((at, length));
            }
        }
        at += length + 1;
    }
    None
}

/// The excerpt a reply carries: at most 240 characters, cut after a whole word (`egress.project`).
pub fn compact(excerpt: &str, query: &Query) -> String {
    let text = collapse(excerpt.chars());
    let body: Vec<_> = text.chars().collect();
    if body.len() <= COMPACT_MAX {
        return text;
    }
    let cut = &body[..COMPACT_MAX];
    let end = cut
        .iter()
        .rposition(|&char| char == ' ')
        .unwrap_or(cut.len());
    let (shown, _, _) =
        preview_links::trim_edges(&body, 0, end, visible_match(&body[..end], query));
    format!("{} …", shown.trim_end_matches(space))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(title: &str, body: &str) -> Text {
        Text {
            title_norm: title.to_lowercase(),
            body_norm: body.to_lowercase(),
            body: body.chars().collect(),
        }
    }

    /// A position counted in bytes cuts the excerpt of an accented body in the wrong place.
    #[test]
    fn an_excerpt_is_cut_by_characters_around_the_first_needle() {
        let query = Query::parse("harbor", 15, 0).unwrap();
        let body = format!("{} Harbor {}", "\u{e9}".repeat(150), "x".repeat(150));
        let found = literal(&text("T", &body), &query).unwrap();
        assert_eq!(
            found,
            format!(
                "\u{2026}{} Harbor {}\u{2026}",
                "\u{e9}".repeat(99),
                "x".repeat(99)
            )
        );
        assert_eq!(literal(&text("T", "no such word"), &query), None);
        assert_eq!(
            literal(&text("Harbor", " a\n\nb"), &query).as_deref(),
            Some("a b")
        );
    }

    #[test]
    fn a_long_excerpt_ends_at_a_whole_word() {
        let query = Query::parse("harbor", 15, 0).unwrap();
        let cut = compact(&"harbor ".repeat(60), &query);
        assert_eq!(cut, format!("{} \u{2026}", ["harbor"; 34].join(" ")));
        assert_eq!(compact(" a \n b ", &query), "a b");
    }

    #[test]
    fn both_cuts_omit_every_partial_link_in_the_shared_cases() {
        let cases: Vec<String> = serde_json::from_str(include_str!(
            "../../../../tests/fixtures/preview_links.json"
        ))
        .unwrap();
        let query = Query::parse("stoneware", 15, 0).unwrap();
        let stem_query = Query::parse("stonewares", 15, 0).unwrap();
        for link in cases {
            for at in 1..link.len() {
                let left = format!(
                    "{} stoneware after",
                    "y".repeat(RADIUS - (link.len() - at) - 2)
                );
                let source = format!("opening {link} {left}");
                let shown = format!("…{left}");
                let page = text("Workshop", &source);
                assert_eq!(
                    literal(&page, &query).as_deref(),
                    Some(shown.as_str()),
                    "{link}, cut {at}"
                );
                assert_eq!(
                    by_stem(&page, &stem_query).unwrap(),
                    shown,
                    "{link}, cut {at}"
                );
                let part = format!("{} {left}", &link[at..]);
                assert_eq!(chunk(&part, &source, "", &query), shown, "{link}, cut {at}");

                let right = format!("stoneware {}", "x".repeat(RADIUS - at - 2));
                let source = format!("{right} {link} after");
                let shown = format!("{right}…");
                let page = text("Workshop", &source);
                assert_eq!(
                    literal(&page, &query).as_deref(),
                    Some(shown.as_str()),
                    "{link}, cut {at}"
                );
                assert_eq!(
                    by_stem(&page, &stem_query).unwrap(),
                    shown,
                    "{link}, cut {at}"
                );

                let right = format!(
                    "stoneware {}",
                    "x".repeat(MAX - "stoneware ".len() - at - 1)
                );
                let source = format!("{right} {link} after");
                assert_eq!(
                    chunk(&source, &source, "", &query),
                    format!("{right}…"),
                    "{link}, cut {at}"
                );
            }
        }
    }

    #[test]
    fn a_part_chunk_can_fold_whitespace_after_starting_inside_a_link() {
        let query = Query::parse("stoneware", 15, 0).unwrap();
        let title = "Part 2 of 3: Workshop handbook";
        let source = "opening [[Reference page|working   notes]] Stoneware is fired in the workshop after drying.";
        let copied =
            format!("{title}\n\nworking notes]] Stoneware is fired in the workshop after drying.");
        assert_eq!(
            chunk(&copied, source, title, &query),
            format!("{title} …Stoneware is fired in the workshop after drying.")
        );
    }

    #[test]
    fn the_cut_link_keeps_its_label_and_the_match() {
        let query = Query::parse("stoneware", 15, 0).unwrap();
        let text = format!(
            "{} [![stoneware bowl](Images/Bowl.png)](Notes/Gallery.md)",
            "x".repeat(MAX - 45)
        );
        let shown = chunk(&text, &text, "", &query);
        assert!(shown.ends_with(" stoneware bowl…"), "{shown}");
    }
}
