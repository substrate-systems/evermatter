//! The body of a page after an edit. A caller reads each link by its page's title, and the stored link stays.

use std::collections::HashMap;
use std::ops::Range;

use serde::Deserialize;

use super::{back, require};
use crate::derive::markdown::{blocks, Kind};
use crate::derive::text::masked_links;
use crate::derive::unicode::{is_space, lower, strip};
use crate::derive::work;
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::Refusal;

type Place = Range<usize>;

/// The places of the links that a save reads as links.
pub fn live(text: &str) -> Vec<Place> {
    if !text.contains("[[") {
        return Vec::new();
    }
    let (mut at, chars): (Vec<usize>, Vec<char>) = text.char_indices().unzip();
    at.push(text.len());
    masked_links(&chars).into_iter().map(|link| at[link.span.0]..at[link.span.1]).collect()
}

/// Where a link stands in a text, and where its other form stands in the text made from it.
type Moved = (Place, Place);

/// The text with another form for each link that `form` gives one, and the links that have one.
pub fn relinked(
    text: &str,
    mut form: impl FnMut(&str) -> Result<Option<String>, Refusal>,
) -> Result<(String, Vec<Moved>), Refusal> {
    let (mut out, mut links, mut cursor) = (String::with_capacity(text.len()), Vec::new(), 0);
    for link in live(text) {
        let Some(other) = form(&text[link.start + 2..link.end - 2])?.filter(|other| *other != text[link.clone()]) else {
            continue;
        };
        work::add(link.end - cursor);
        out.push_str(&text[cursor..link.start]);
        cursor = link.end;
        let from = out.len();
        out.push_str(&other);
        links.push((link, from..out.len()));
    }
    out.push_str(&text[cursor..]);
    Ok((out, links))
}

/// `vault.TitleLinkView`: a body as its caller reads it.
pub struct View {
    text: String,
    /// The links that read differently from their stored bytes, in the body and in the view.
    links: Vec<Moved>,
}

impl View {
    /// `vault.render_title_links`. `title` gives what a link's target reads as, if not itself.
    pub fn of(body: &str, title: impl Fn(&str) -> Result<Option<String>, Refusal>) -> Result<View, Refusal> {
        let (text, links) = relinked(body, |inner| {
            let (target, alias) = inner.split_at(inner.find('|').unwrap_or(inner.len()));
            Ok(title(strip(target))?.map(|title| format!("[[{title}{alias}]]")))
        })?;
        Ok(View { text, links })
    }

    /// The offset in the body of an offset in the view. None inside a link: no stored bytes stand for half of one.
    fn stored(&self, at: usize) -> Option<usize> {
        let before = self.links.partition_point(|(_, shown)| shown.end <= at);
        if self.links.get(before).is_some_and(|(_, shown)| shown.start < at) {
            return None;
        }
        Some(self.links[..before].last().map_or(at, |(stored, shown)| stored.end + at - shown.end))
    }
}

/// One place of the old text in the body.
struct Match<'a> {
    place: Place,
    /// Each link in it: how the caller reads it, and its stored bytes.
    links: Vec<(&'a str, &'a str)>,
}

/// The links that the place touches, of links in the order of the text.
fn touched<'l>(links: &'l [Moved], side: fn(&Moved) -> &Place, place: &Place) -> &'l [Moved] {
    let from = links.partition_point(|link| side(link).end <= place.start);
    let to = links.partition_point(|link| side(link).start < place.end);
    work::add(to - from);
    &links[from..to]
}

/// `edit.match_old_string`. Text that starts or ends inside a link that the caller reads by title gives the call back.
fn matches<'a>(body: &'a str, view: &'a View, old: &str) -> Result<Vec<Match<'a>>, Refusal> {
    require(!old.is_empty(), ArgsUnported)?;
    let shown = view.text.match_indices(old).map(|(at, _)| {
        let shown = at..at + old.len();
        let place = view.stored(shown.start)?..view.stored(shown.end)?;
        let links = touched(&view.links, |(_, shown)| shown, &shown).iter();
        Some(Match { place, links: links.map(|(at, link)| (&view.text[link.clone()], &body[at.clone()])).collect() })
    });
    let shown = shown.collect::<Option<Vec<_>>>().ok_or_else(|| back(ArgsUnported))?;
    if !shown.is_empty() {
        return Ok(shown);
    }
    // The caller may know the stored form. What cuts a link there is text that it never saw.
    let stored = body.match_indices(old).filter_map(|(at, _)| {
        let place = at..at + old.len();
        let touched = touched(&view.links, |(stored, _)| stored, &place);
        let is_whole = touched.iter().all(|(link, _)| place.start <= link.start && link.end <= place.end);
        let links = touched.iter().map(|(link, _)| (&body[link.clone()], &body[link.clone()])).collect();
        is_whole.then_some(Match { place, links })
    });
    Ok(stored.collect())
}

/// `edit.apply_surgical_replace`: the body with `new` for `old`. `written` gives a text with its links as they are
/// stored. A link that the new text repeats keeps its stored bytes.
pub fn replaced(
    body: &str,
    view: &View,
    (old, new, all): (&str, &str, bool),
    mut written: impl FnMut(&str) -> Result<String, Refusal>,
) -> Result<String, Refusal> {
    let found = matches(body, view, old)?;
    require(found.len() == 1 || all && !found.is_empty(), ArgsUnported)?;
    let repeats = if new.contains("[[") && found.iter().any(|found| !found.links.is_empty()) {
        repeated(body, &found, new)
    } else {
        vec![Vec::new(); found.len()]
    };
    let (mut out, mut cursor) = (String::with_capacity(body.len() + new.len()), 0);
    for (Match { place, links }, places) in found.iter().zip(repeats) {
        out.push_str(&body[cursor..place.start]);
        cursor = place.end;
        let mut known: HashMap<&str, Vec<usize>> = HashMap::new();
        for (at, place) in places.iter().enumerate() {
            known.entry(&new[place.clone()]).or_default().push(work::one(at));
        }
        let (mut from, mut next) = (0, 0);
        for (shown, stored) in links {
            // A link that the new text leaves out uses up no place.
            let same = known.get(shown).map_or(&[][..], Vec::as_slice);
            let Some(&at) = same.get(same.partition_point(|&at| at < next)) else { continue };
            out.push_str(&written(&new[from..places[at].start])?);
            out.push_str(stored);
            (from, next) = (places[at].end, at + 1);
        }
        out.push_str(&written(&new[from..])?);
    }
    out.push_str(&body[cursor..]);
    Ok(out)
}

/// `edit._live_links_after`: for each match, the links of the new text that the edited page reads as links.
fn repeated(body: &str, found: &[Match], new: &str) -> Vec<Vec<Place>> {
    let (mut page, mut cursor, mut starts) = (String::new(), 0, Vec::new());
    for Match { place, .. } in found {
        page.push_str(&body[cursor..place.start]);
        starts.push(page.len());
        page.push_str(new);
        cursor = place.end;
    }
    page.push_str(&body[cursor..]);
    let links = live(&page);
    let inside = |start: usize| {
        let from = links.partition_point(|link| link.start < start);
        let to = links.partition_point(|link| link.end <= start + new.len());
        // A link around the whole new text ends the range before it starts.
        let inside = links.get(from..to).unwrap_or_default();
        work::add(inside.len());
        inside.iter().map(|link| link.start - start..link.end - start).collect()
    };
    starts.into_iter().map(inside).collect()
}

/// Where a section takes its new text.
#[derive(Clone, Copy, Debug, Default, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Position {
    #[default]
    Append,
    Prepend,
    Replace,
}

pub struct Heading {
    pub line: usize,
    /// The line after its last one.
    end: usize,
    pub level: usize,
    pub title: String,
}

/// `markdown_regions.block_headings`: the headings outside code, quotes and lists.
pub fn outline(text: &str) -> Vec<Heading> {
    let tokens = blocks(&text.chars().collect::<Vec<_>>(), false).tokens;
    let heading = |pair: &[crate::derive::markdown::Token]| {
        let (line, end) = pair[0].map.filter(|_| pair[0].kind == Kind::HeadingOpen && pair[0].level == 0)?;
        Some(Heading { line, end, level: pair[0].depth, title: pair[1].content.iter().collect() })
    };
    tokens.windows(2).filter_map(heading).collect()
}

/// `markdown_relations.iter_headings`: only the headings with `#` marks.
fn headings(text: &str) -> Vec<Heading> {
    let mut found = outline(text);
    // A heading that a line below it marks takes at least two lines.
    found.retain(|heading| heading.end == heading.line + 1);
    found
}

/// `markdown_relations.heading_key`.
fn key(title: &str) -> String {
    let title = lower(strip(title));
    let words = title.split(|c| is_space(c) || matches!(c, '_' | '-')).filter(|word| !word.is_empty());
    words.collect::<Vec<_>>().join("_")
}

/// `edit.apply_section_edit`: the body with `content` in the section below `heading`. A page without the section gets
/// one when `is_made` holds.
pub fn sectioned(
    body: &str,
    heading: &str,
    position: Position,
    is_made: bool,
    content: &str,
) -> Result<String, Refusal> {
    require(!heading.contains(['\n', '\r']), ArgsUnported)?;
    // Such a page goes back in any case, and the reader of the headings counts more lines in it than stand below.
    require(!body.contains('\r'), PageUnported)?;
    let title = headings(heading).into_iter().next().map_or_else(|| strip(heading).to_owned(), |found| found.title);
    let found = headings(body);
    let Some(at) = found.iter().position(|found| key(&found.title) == key(&title)) else {
        require(is_made && !title.is_empty(), ArgsUnported)?;
        let above = body.trim_end_matches('\n');
        let gap = if above.is_empty() { "" } else { "\n\n" };
        return Ok(format!("{above}{gap}## {title}\n\n{content}\n"));
    };
    let lines: Vec<&str> = body.split('\n').collect();
    let from = found[at].line + 1;
    let to = found[at + 1..].iter().find(|next| next.level <= found[at].level).map_or(lines.len(), |next| next.line);
    let (above, section, below) = (&lines[..from], &lines[from..to], &lines[to..]);
    let filled = section.iter().rposition(|line| !strip(line).is_empty()).map_or(0, |last| last + 1);
    let content = [content];
    let parts: [&[&str]; 4] = match position {
        Position::Append => [above, &section[..filled], &content, below],
        Position::Prepend => [above, &content, section, below],
        Position::Replace => [above, &content, &[], below],
    };
    Ok(parts.concat().join("\n"))
}
