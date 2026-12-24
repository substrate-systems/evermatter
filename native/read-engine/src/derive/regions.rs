//! Regions of a Markdown body: code, links, headings, comments, tables and block names (`markdown_regions`).

use std::collections::HashMap;

use super::markdown::{blocks, inline, Kind, Span, Target, Token};
use super::unicode::{self, is_space};
use super::{work, Derived, Refusal};

/// An inline region whose characters stand at no single place of the source: Python's `MarkdownPositionError`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Unplaced;

struct Lines<'a> {
    text: &'a [char],
    starts: Vec<usize>,
    ends: Vec<usize>,
}

impl<'a> Lines<'a> {
    fn new(text: &'a [char]) -> Self {
        let (mut starts, mut ends, mut at) = (vec![0], Vec::new(), 0);
        while at < text.len() {
            let next = match text[at] {
                '\r' if text.get(at + 1) == Some(&'\n') => at + 2,
                '\r' | '\n' => at + 1,
                _ => {
                    at += 1;
                    continue;
                }
            };
            ends.push(at);
            starts.push(next);
            at = next;
        }
        ends.push(text.len());
        Lines { text, starts, ends }
    }

    fn start(&self, line: usize) -> usize {
        self.starts.get(line).copied().unwrap_or(self.text.len())
    }

    fn block(&self, (first, end): (usize, usize)) -> Span {
        (self.starts[first], self.start(end))
    }

    /// `content_offsets`: where each character of an inline token stands, or None where its place is not unique.
    fn offsets(&self, content: &[char], map: (usize, usize)) -> Result<Vec<Option<Span>>, Unplaced> {
        let mut out = Vec::with_capacity(content.len());
        let pieces: Vec<&[char]> = content.split(|&c| c == '\n').collect();
        for (index, piece) in pieces.iter().enumerate() {
            if piece.is_empty() && index + 1 == pieces.len() {
                break;
            }
            let line = map.0 + index;
            if line >= map.1 || line >= self.starts.len() {
                return Err(Unplaced);
            }
            let (begin, end) = (self.starts[line], self.ends[line]);
            let physical: Vec<char> =
                self.text[begin..end].iter().map(|&c| if c == '\0' { '\u{fffd}' } else { c }).collect();
            let mut padding = 0;
            let mut places = places(&physical, piece);
            let mut selected = *piece;
            if places.0.is_none() {
                padding = piece.iter().take_while(|&&c| matches!(c, ' ' | '\t')).count();
                selected = &piece[padding..];
                places = if selected.is_empty() { (Some(physical.len()), None) } else { self::places(&physical, selected) };
            }
            match places {
                (Some(at), None) => {
                    out.extend((0..padding).map(|_| Some((begin + at, begin + at))));
                    out.extend((0..selected.len()).map(|c| Some((begin + at + c, begin + at + c + 1))));
                }
                _ => out.extend(piece.iter().map(|_| None)),
            }
            if index + 1 < pieces.len() {
                if line + 1 >= self.starts.len() {
                    return Err(Unplaced);
                }
                out.push(Some((end, self.starts[line + 1])));
            }
        }
        if out.len() == content.len() {
            Ok(out)
        } else {
            Err(Unplaced)
        }
    }
}

/// The first two places of `part` in a line. Its own borders carry the search on, so that a long run of one
/// character is read once and not once per start.
fn places(line: &[char], part: &[char]) -> (Option<usize>, Option<usize>) {
    if part.is_empty() {
        return (Some(0), None);
    }
    work::add(line.len() + part.len());
    let mut borders = vec![0; part.len()];
    let next = |borders: &[usize], mut length: usize, c: char| {
        while length > 0 && (length == part.len() || part[length] != c) {
            length = borders[length - 1];
        }
        length + usize::from(part[length] == c)
    };
    for at in 1..part.len() {
        borders[at] = next(&borders, borders[at - 1], part[at]);
    }
    let (mut length, mut first) = (0, None);
    for (at, &c) in line.iter().enumerate() {
        length = next(&borders, length, c);
        if length == part.len() {
            let start = at + 1 - length;
            if first.is_some() {
                return (first, Some(start));
            }
            first = Some(start);
        }
    }
    (first, None)
}

pub fn merged(mut spans: Vec<Span>) -> Vec<Span> {
    spans.sort_unstable();
    let mut out: Vec<Span> = Vec::with_capacity(spans.len());
    for (start, end) in spans {
        match out.last_mut() {
            Some(last) if start < last.1 => last.1 = last.1.max(end),
            _ => out.push((start, end)),
        }
    }
    out
}

fn is_escaped(text: &[char], at: usize) -> bool {
    work::over(text[..at].iter().rev().take_while(|&&c| c == '\\').count()) % 2 == 1
}

/// Whether `at` stands outside the sorted `code` and is no escaped character.
pub fn is_outside(text: &[char], at: usize, code: &[Span]) -> bool {
    let owner = code.partition_point(|&(start, _)| start <= at);
    !(owner > 0 && at < code[owner - 1].1) && !is_escaped(text, at)
}

fn comments(text: &[char], code: &[Span], opener: &str, closer: &str) -> Vec<Span> {
    let opener: Vec<char> = opener.chars().collect();
    let closer: Vec<char> = closer.chars().collect();
    let find = |from: usize, mark: &[char]| {
        let found = (from..text.len()).find(|&at| text[at..].starts_with(mark));
        work::add(found.unwrap_or(text.len()).saturating_sub(from));
        found
    };
    let (mut out, mut cursor, mut from) = (Vec::new(), 0, 0);
    // `re.finditer` steps over each opening mark, also one inside a comment.
    while let Some(start) = find(from, &opener) {
        from = start + opener.len();
        if start < cursor || !is_outside(text, start, code) {
            continue;
        }
        cursor = find(from, &closer).map_or(text.len(), |end| end + closer.len());
        out.push((start, cursor));
    }
    out
}

/// The spans that inline HTML elements cover: from each opening tag to the tag that closes it.
#[derive(Default)]
struct Elements {
    /// Where the tags stand that no tag has closed yet, by their name.
    open: HashMap<String, Vec<usize>>,
    spans: Vec<Span>,
}

impl Elements {
    /// Read one tag as `html.parser` does.
    fn record(&mut self, text: &[char], span: Span) -> Derived<()> {
        let tag = &text[span.0..span.1];
        work::add(tag.len());
        let blank = |c: char| matches!(c, '\t' | '\n' | '\r' | '\x0c' | ' ');
        let closing = tag.get(1) == Some(&'/');
        let name = 1 + usize::from(closing);
        if !tag.get(name).is_some_and(char::is_ascii_alphabetic) {
            // A comment, a declaration or an instruction holds no element, unless the parser ends it sooner than
            // the pattern that found it.
            let inside = &tag[2.min(tag.len())..tag.len() - 1];
            let comment = tag.starts_with(&['<', '!', '-', '-']);
            let early = |at: usize| if comment { inside[at..].starts_with(&['-', '-', '!', '>']) } else { inside[at] == '>' };
            return match (0..inside.len()).find(|&at| early(at)) {
                Some(at) if inside[at..].contains(&'<') => Err(Refusal("a tag inside an HTML comment or instruction")),
                _ => Ok(()),
            };
        }
        if tag.iter().any(|&c| is_space(c) && !blank(c)) {
            return Err(Refusal("an unusual space in an HTML tag"));
        }
        // A tag that runs over a line of a quote holds the quote's own mark, which ends the tag for the parser.
        let mut quote = None;
        // The first line end of the blanks that stand before the character.
        let mut line_end = None;
        for (at, &c) in tag.iter().enumerate() {
            if c == '>' && line_end.is_some_and(|end| end + 2 < tag.len()) {
                return Err(Refusal("an HTML tag across the lines of a quote"));
            }
            line_end = if blank(c) { line_end.or((c == '\n').then_some(at)) } else { None };
            if at + 1 == tag.len() {
                break;
            }
            match (quote, c) {
                (Some(open), c) if c == open => quote = None,
                (None, '"' | '\'') => quote = Some(c),
                (None, '>') => return Err(Refusal("an HTML tag across the lines of a quote")),
                _ => {}
            }
        }
        let end = tag[name..].iter().position(|&c| blank(c) || matches!(c, '/' | '>')).map_or(tag.len(), |at| name + at);
        let element: String = tag[name..end].iter().collect::<String>().to_ascii_lowercase();
        if !closing {
            self.open.entry(element.clone()).or_default().push(span.0);
        }
        if closing || (tag[tag.len() - 2] == '/' && !ends_in_value(&tag[end..])) {
            if let Some(start) = self.open.get_mut(&element).and_then(Vec::pop) {
                self.spans.push((start, span.1));
            }
        }
        Ok(())
    }
}

/// Whether the slash before the tag's end belongs to an unquoted attribute value.
fn ends_in_value(rest: &[char]) -> bool {
    let body = &rest[..rest.len() - 1];
    let start = body.iter().rposition(|&c| is_space(c)).map_or(0, |at| at + 1);
    let last = &body[start..];
    match last.iter().position(|&c| c == '=') {
        Some(at) => !matches!(last.get(at + 1), Some('"' | '\'')) || at + 1 == last.len(),
        // `a= b/`: the equals sign stands before the space.
        None => body[..start].iter().rfind(|&&c| !is_space(c)) == Some(&'='),
    }
}

pub struct Regions {
    /// What prose leaves out: the exclusions of links, headings, hidden comments and table heads.
    pub prose: Vec<Span>,
    /// Where a wikilink is not a link: code, links, HTML and comments.
    pub links: Vec<Span>,
    /// The code spans, empty for a text with no mark that could open one.
    pub code: Vec<Span>,
    /// Where the Markdown links lead.
    pub targets: Vec<Target>,
}

#[derive(Default)]
struct Found {
    code: Vec<Span>,
    inert: Vec<Span>,
    headings: Vec<Span>,
    tags: Vec<Span>,
    targets: Vec<Target>,
}

fn found(text: &[char], all: bool) -> Result<Found, Unplaced> {
    let lines = Lines::new(text);
    let parsed = blocks(text, false);
    let mut out = Found::default();
    let map = |token: &Token| token.map.ok_or(Unplaced);
    for token in &parsed.tokens {
        match token.kind {
            Kind::CodeBlock | Kind::Fence => out.code.push(lines.block(map(token)?)),
            Kind::Html | Kind::Definition if all => out.inert.push(lines.block(map(token)?)),
            Kind::HeadingOpen if all => out.headings.push(lines.block(map(token)?)),
            Kind::Inline => {
                let spans = inline(&token.content, &parsed.references, all);
                if spans.code.is_empty() && spans.links.is_empty() && spans.tags.is_empty() {
                    continue;
                }
                let offsets = lines.offsets(&token.content, map(token)?)?;
                let place = |(start, end): Span| match (offsets[start], offsets[end - 1]) {
                    (Some(first), Some(last)) => Ok((first.0, last.1)),
                    _ => Err(Unplaced),
                };
                for span in spans.code {
                    out.code.push(place(span)?);
                }
                for span in spans.links {
                    out.inert.push(place(span)?);
                }
                for span in spans.tags {
                    out.tags.push(place(span)?);
                }
                out.targets.extend(spans.targets);
            }
            _ => {}
        }
    }
    Ok(out)
}

fn may_have_code(text: &[char]) -> bool {
    text.iter().any(|c| matches!(c, '`' | '~' | '\t')) || text.windows(4).any(|part| part == [' '; 4])
}

pub fn code_spans(text: &[char]) -> Result<Vec<Span>, Unplaced> {
    if !may_have_code(text) {
        return Ok(Vec::new());
    }
    Ok(merged(found(text, false)?.code))
}

/// `markup_regions`. The outer result refuses the text; the inner one says that a region has no place.
pub fn markup(text: &[char], structure: &[Token]) -> Derived<Result<Regions, Unplaced>> {
    if text.iter().all(|&c| is_space(c)) {
        return Ok(Ok(Regions { prose: Vec::new(), links: Vec::new(), code: Vec::new(), targets: Vec::new() }));
    }
    let Ok(found) = found(text, true) else { return Ok(Err(Unplaced)) };
    let code = merged(found.code);
    let mut elements = Elements::default();
    for &span in &found.tags {
        elements.record(text, span)?;
    }
    let mut links = code.clone();
    links.extend(found.inert);
    links.extend(found.tags);
    links.extend(elements.spans);
    links.extend(comments(text, &code, "<!--", "-->"));
    let links = merged(links);
    let lines = Lines::new(text);
    let mut prose = links.clone();
    prose.extend(found.headings);
    prose.extend(comments(text, &code, "%%", "%%"));
    prose.extend(structure.iter().filter(|token| token.kind == Kind::HeadOpen).filter_map(|token| {
        token.map.map(|(start, end)| (lines.starts[start], lines.ends[end - 1]))
    }));
    let code = if may_have_code(text) { code } else { Vec::new() };
    Ok(Ok(Regions { prose: merged(prose), links, code, targets: found.targets }))
}

/// One `^name` marker with the span it takes.
#[derive(Clone, Debug, PartialEq)]
pub struct BlockName {
    pub name: String,
    pub start: usize,
    pub end: usize,
}

fn is_block_name(name: &[char]) -> bool {
    !name.is_empty() && name.iter().all(|&c| c.is_ascii_alphanumeric() || c == '-')
}

fn strip(text: &[char]) -> &[char] {
    let start = text.iter().position(|&c| !is_space(c)).unwrap_or(text.len());
    let end = text.iter().rposition(|&c| !is_space(c)).map_or(start, |at| at + 1);
    &text[start..end]
}

/// One block that can have a name, from its first line to where its text ends, before the mark on its last line.
struct Placement {
    kind: (Kind, usize),
    start: usize,
    end: usize,
    name: Option<String>,
}

/// `obsidian_blocks(...).names`, with the block structure and code spans already known.
pub fn block_names(text: &[char], structure: &[Token], code: &[Span]) -> Vec<BlockName> {
    placements(text, structure, code).0
}

/// `obsidian_blocks`: the names, and the blocks that have one or can have one.
fn placements(text: &[char], structure: &[Token], code: &[Span]) -> (Vec<BlockName>, Vec<Placement>) {
    let lines = Lines::new(text);
    let (mut names, mut places) = (Vec::new(), Vec::<Placement>::new());
    let mut preceding: Vec<Option<(Kind, usize)>> = Vec::new();
    for token in structure {
        let Some((begin, stop)) = token.map.filter(|_| token.kind != Kind::Inline) else { continue };
        if preceding.len() <= token.level {
            preceding.resize(token.level + 1, None);
        }
        let prior = preceding[token.level].replace((token.kind, stop));
        if token.kind == Kind::ParagraphOpen && stop == begin + 1 {
            if let Some((Kind::TableOpen | Kind::Fence | Kind::CodeBlock, end)) = prior {
                let line = strip(&text[lines.starts[begin]..lines.ends[begin]]);
                let named = line.strip_prefix(&['^']).filter(|name| is_block_name(name));
                if let Some(name) = named.filter(|_| begin > end) {
                    if strip(&text[lines.starts[end]..lines.starts[begin]]).is_empty() {
                        names.push(BlockName {
                            name: name.iter().collect(),
                            start: lines.starts[begin - 1],
                            end: lines.start(stop),
                        });
                        // The table or the code above it is the last block that has its kind of place.
                        if let Some(place) = places.last_mut() {
                            place.name = Some(name.iter().collect());
                        }
                        continue;
                    }
                }
            }
        }
        let (kind, start) = ((token.kind, token.level), lines.starts[begin]);
        if matches!(token.kind, Kind::TableOpen | Kind::Fence | Kind::CodeBlock) {
            places.push(Placement { kind, start, end: lines.ends[stop - 1], name: None });
        }
        if !matches!(token.kind, Kind::ParagraphOpen | Kind::HeadingOpen) {
            continue;
        }
        let first = lines.starts[stop - 1];
        let line = &text[first..lines.ends[stop - 1]];
        let line = &line[..line.iter().rposition(|&c| !is_space(c)).map_or(0, |at| at + 1)];
        let mark = (1..line.len()).rev().find(|&at| line[at] == '^' && line[at - 1] == ' ');
        let mark = mark.filter(|mark| is_block_name(&line[mark + 1..]) && is_outside(text, first + mark, code));
        let name: Option<String> = mark.map(|mark| line[mark + 1..].iter().collect());
        let end = first + mark.map_or(line.len(), |mark| mark - 1);
        if let Some(name) = name.clone() {
            names.push(BlockName { name, start: end, end: first + line.len() });
        }
        places.push(Placement { kind, start, end, name });
    }
    (names, places)
}

fn placed(text: &str) -> Result<(Vec<char>, Vec<Placement>), Unplaced> {
    let text: Vec<char> = text.chars().collect();
    let code = code_spans(&text)?;
    let places = placements(&text, &blocks(&text, true).tokens, &code).1;
    Ok((text, places))
}

/// `text` with `name` on its first paragraph, where no block of it has that name. None for one without a paragraph.
pub fn with_block_name(text: &str, name: &str) -> Result<Option<String>, Unplaced> {
    let (chars, places) = placed(text)?;
    if places.iter().any(|place| place.name.as_deref() == Some(name)) {
        return Ok(Some(text.to_owned()));
    }
    let first = places.iter().find(|place| place.kind.0 == Kind::ParagraphOpen);
    Ok(first.map(|first| inserted(&chars, &[(first.end, format!(" ^{name}"))])))
}

/// `retain_block_names`: `after` with the names of the blocks of `before` that it still has, or whose place it has.
pub fn retain_block_names(before: &str, after: &str) -> Result<String, Unplaced> {
    let ((was, old), (text, new)) = (placed(before)?, placed(after)?);
    let same_layout = old.iter().map(|place| place.kind).eq(new.iter().map(|place| place.kind));
    let is_equal = |a: &Placement, b: &Placement| a.kind.0 == b.kind.0 && was[a.start..a.end] == text[b.start..b.end];
    let is_same = |a: &Placement, b: &Placement| a.kind.0 == b.kind.0 && was[a.start..a.end] == was[b.start..b.end];
    let only = |a: &Placement| {
        let mut found = new.iter().enumerate().filter(|(_, b)| is_equal(a, b)).map(|(at, _)| at);
        let at = found.next().filter(|_| found.next().is_none());
        at.filter(|_| old.iter().filter(|b| is_same(a, b)).count() == 1)
    };
    let matches: Vec<Option<usize>> = old.iter().map(only).collect();
    let mut kept: Vec<(&str, usize)> = Vec::new();
    let named = old.iter().zip(&matches).filter_map(|(place, at)| Some((place.name.as_deref()?, (*at)?)));
    // An unchanged block can move into the changed block's old place.
    let mut changed = matches.iter().enumerate().filter(|(_, at)| at.is_none()).map(|(at, _)| at);
    let changed = changed.next().filter(|at| same_layout && changed.next().is_none() && !matches.contains(&Some(*at)));
    let changed = changed.and_then(|at| Some((old[at].name.as_deref()?, at)));
    for (name, at) in named.chain(changed) {
        let is_used = new[at].name.is_some() || new.iter().any(|place| place.name.as_deref() == Some(name));
        if !is_used && !kept.iter().any(|(other, place)| *other == name || *place == at) {
            kept.push((name, at));
        }
    }
    kept.sort_by_key(|(_, at)| new[*at].end);
    let marks = kept.into_iter().map(|(name, at)| match new[at].kind.0 {
        Kind::ParagraphOpen | Kind::HeadingOpen => (new[at].end, format!(" ^{name}")),
        _ => (new[at].end, format!("\n\n^{name}\n")), // it had its name in a line of its own
    });
    Ok(inserted(&text, &marks.collect::<Vec<_>>()))
}

/// The text with each piece at its place, in their order.
fn inserted(text: &[char], pieces: &[(usize, String)]) -> String {
    let (mut out, mut from) = (String::new(), 0);
    for (at, piece) in pieces {
        out.extend(&text[from..*at]);
        out.push_str(piece);
        from = *at;
    }
    out.extend(&text[from..]);
    out
}

/// The block names in a unit's body, and the body without them.
pub fn obsidian_block_names(body: &str) -> Result<(Vec<String>, String), Unplaced> {
    let text: Vec<char> = body.chars().collect();
    let code = code_spans(&text)?;
    let names = block_names(&text, &blocks(&text, true).tokens, &code);
    if names.is_empty() {
        return Ok((Vec::new(), body.to_owned()));
    }
    let (mut out, mut from) = (String::new(), 0);
    for name in &names {
        out.extend(&text[from..name.start.max(from)]);
        from = name.end;
    }
    out.extend(&text[from..]);
    Ok((names.into_iter().map(|name| name.name).collect(), unicode::strip(&out).to_owned()))
}
