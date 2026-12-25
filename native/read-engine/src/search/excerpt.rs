//! The text of a hit: the part of a page's body that a query matches (`find_results.py`), cut for a reply.
//!
//! Positions and lengths count characters, as Python counts them.

use std::collections::HashSet;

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
    collapse(body[..body.len().min(MAX)].iter().copied())
}

fn around(body: &[char], at: usize, length: usize) -> String {
    let start = at.saturating_sub(RADIUS);
    let end = body.len().min(at + length + RADIUS);
    let mut part = &body[start.min(end)..end];
    if start > 0 {
        while part.first().is_some_and(|c| space(*c)) {
            part = &part[1..];
        }
    }
    if end < body.len() {
        while part.last().is_some_and(|c| space(*c)) {
            part = &part[..part.len() - 1];
        }
    }
    let marks = |shown: bool| shown.then_some('\u{2026}');
    collapse(marks(start > 0).into_iter().chain(part.iter().copied()).chain(marks(end < body.len())))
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
    let span = if ascii { ascii_span(body, &stems) } else { words::first_span(body, &stems)? };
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
            stems.extend(words::units(word, true)?.into_iter().flat_map(|unit| unit.stems));
        }
    }
    Ok(stems)
}

/// `anchor_in`: where the query first matches the text, by a needle or else by a stem.
pub fn anchor(text: &[char], query: &Query) -> Result<Option<usize>, Unported> {
    let lowered = text.iter().collect::<String>().to_lowercase();
    if let Some(at) = query.needles.iter().find_map(|needle| lowered.find(needle.as_str())) {
        return Ok(Some(lowered[..at].chars().count()));
    }
    Ok(words::first_span(text, &stems(query)?)?.map(|(at, _)| at))
}

fn ascii_span(body: &[char], stems: &HashSet<String>) -> Option<(usize, usize)> {
    let mut at = 0;
    while at < body.len() {
        let length = body[at..].iter().take_while(|c| c.is_ascii_alphanumeric()).count();
        if length > 0 {
            let word: String = body[at..at + length].iter().map(char::to_ascii_lowercase).collect();
            if stems.contains(&words::stem_word(&word)) {
                return Some((at, length));
            }
        }
        at += length + 1;
    }
    None
}

/// The excerpt a reply carries: at most 240 characters, cut after a whole word (`egress.project`).
pub fn compact(excerpt: &str) -> String {
    let text = collapse(excerpt.chars());
    if text.chars().count() <= COMPACT_MAX {
        return text;
    }
    let cut: String = text.chars().take(COMPACT_MAX).collect();
    let whole = cut.rsplit_once(' ').map_or(cut.as_str(), |(before, _)| before);
    format!("{whole} \u{2026}")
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
        assert_eq!(found, format!("\u{2026}{} Harbor {}\u{2026}", "\u{e9}".repeat(99), "x".repeat(99)));
        assert_eq!(literal(&text("T", "no such word"), &query), None);
        assert_eq!(literal(&text("Harbor", " a\n\nb"), &query).as_deref(), Some("a b"));
    }

    #[test]
    fn a_long_excerpt_ends_at_a_whole_word() {
        let cut = compact(&"harbor ".repeat(60));
        assert_eq!(cut, format!("{} \u{2026}", ["harbor"; 34].join(" ")));
        assert_eq!(compact(" a \n b "), "a b");
    }
}
