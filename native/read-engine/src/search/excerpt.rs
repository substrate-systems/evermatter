//! The text of a hit: the part of a page's body that a query matches (`find_results.py`), cut for a reply.
//!
//! Positions and lengths count characters, as Python counts them.

use std::collections::HashSet;

use super::preview_links::{self, REACH};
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

/// How many places in a page are tried for a chunk whose white space the index changed.
const PLACES: usize = 16;

/// The page that holds a chunk: its title and its `body_stripped`.
pub struct Holder<'p> {
    pub title: &'p str,
    pub body: &'p [char],
}

/// `_preview`: the plain cut or a safer proposal, with ellipses at the omitted ends.
fn preview(
    body: &[char],
    (start, end): (usize, usize),
    (left, right): (bool, bool),
    proposed: Option<(String, bool, bool)>,
) -> String {
    let (left, right, text) = match proposed {
        None => (left, right, body[start..end].to_vec()),
        Some((text, cut_left, cut_right)) => (left || cut_left, right || cut_right, text.chars().collect()),
    };
    let first = text.iter().position(|c| !space(*c)).unwrap_or(text.len());
    let last = text.iter().rposition(|c| !space(*c)).map_or(first, |at| at + 1);
    let mark = |shown: bool| shown.then_some('\u{2026}');
    collapse(mark(left).into_iter().chain(text[first..last].iter().copied()).chain(mark(right)))
}

type Proposal = (String, bool, bool);

/// `_offer_trim`: a readable proposal in which each matched word and quoted phrase of the plain window still stands
/// somewhere, however often the cut link repeats it.
/// `query`: None for a preview that no words were asked for, whose proposal is not weighed.
fn offer_trim(
    body: &[char],
    span: (usize, usize),
    whole_links: bool,
    query: Option<&Query>,
    focus: impl FnOnce() -> Result<Option<(usize, usize)>, Unported>,
) -> Result<Option<Proposal>, Unported> {
    // `_preview`: the trim is the admitted owner's alone. Any other caller keeps the cut that the release gate reads.
    if !whole_links {
        return Ok(None);
    }
    let Some(trim) = preview_links::trim(body, span.0, span.1) else { return Ok(None) };
    let (left, right) = (trim.left, trim.right);
    let Some(shown) = trim.text(focus()?) else { return Ok(None) };
    if let Some(query) = query {
        let plain = collapse(body[span.0..span.1].iter().copied());
        let kept = collapse(shown.chars());
        let (before, after) = (plain.to_lowercase(), kept.to_lowercase());
        if query.needles.iter().any(|needle| !after.contains(needle.as_str()) && asked_for_in(&before, needle)) {
            return Ok(None);
        }
        let mut wanted = stems(query)?;
        wanted.extend(query.stems.iter().cloned());
        let held = |text: &str| -> Result<HashSet<String>, Unported> {
            let stems = words::units(text, false)?.into_iter().flat_map(|unit| unit.stems);
            Ok(stems.filter(|stem| wanted.contains(stem)).collect())
        };
        if !wanted.is_empty() {
            let after = held(&kept)?;
            if held(&plain)?.iter().any(|stem| !after.contains(stem)) {
                return Ok(None);
            }
        }
    }
    Ok(Some((shown, left, right)))
}

/// `_ANYWHERE`: a shorter needle counts only at the start of a word.
const ANYWHERE: usize = 4;

/// `_asked_for_in`: whether `needle` stands in `text` as more than the letters of another word.
fn asked_for_in(text: &str, needle: &str) -> bool {
    let anywhere = needle.chars().count() >= ANYWHERE || needle.chars().next().is_some_and(words::unspaced);
    text.match_indices(needle)
        .any(|(at, _)| anywhere || !text[..at].chars().next_back().is_some_and(words::letter_or_number))
}

fn searched(body: &[char], span: (usize, usize), query: &Query, right: bool) -> Result<String, Unported> {
    let proposed = offer_trim(body, span, query.whole_links, Some(query), || match_in(body, span, query))?;
    Ok(preview(body, span, (false, right), proposed))
}

/// `_match_in`: where the query first matches the cut, as a start and an end in `body`.
fn match_in(
    body: &[char],
    (start, end): (usize, usize),
    query: &Query,
) -> Result<Option<(usize, usize)>, Unported> {
    Ok(anchor(&body[start..end], query)?.map(|(at, length)| (start + at, start + at + length)))
}

/// `leading_excerpt`. Like every lane, it hands the page over when a trim holds words that this build cannot read.
/// `whole_links` is the query's own (`Query::whole_links`); a preview without a query names it alone.
pub fn leading(body: &[char], query: Option<&Query>, whole_links: bool) -> Result<String, Unported> {
    let span = (0, body.len().min(MAX));
    let proposed = offer_trim(body, span, whole_links, query, || Ok(None))?;
    Ok(preview(body, span, (false, false), proposed))
}

fn around(body: &[char], at: usize, length: usize, query: &Query) -> Result<String, Unported> {
    let end = body.len().min(at + length + RADIUS);
    let start = at.saturating_sub(RADIUS).min(end);
    let span = (start, end);
    let proposed = offer_trim(body, span, query.whole_links, Some(query), || Ok(Some((at, at + length))))?;
    Ok(preview(body, span, (start > 0, end < body.len()), proposed))
}

/// `collapsed_excerpt`: the start of a dataset's rows or of a transcript passage, without extra white space.
pub fn collapsed(text: &str, query: &Query) -> Result<String, Unported> {
    let body: Vec<char> = collapse(text.chars()).chars().take(MAX + REACH).collect();
    let shown = &body[..body.len().min(MAX)];
    if preview_links::near(&body, shown.len()) {
        // The links are read in the text itself, which still has its lines.
        let text: Vec<char> = text.chars().collect();
        if let Some(span) = collapsed_span(&text, shown) {
            let found = || match_in(&text, span, query);
            if let Some((trimmed, _, _)) = offer_trim(&text, span, query.whole_links, Some(query), found)? {
                return Ok(collapse(trimmed.trim_end_matches(space).chars().chain(['\u{2026}'])));
            }
        }
    }
    Ok(shown.iter().collect())
}

/// `_chunk_preview`: the start of a stored chunk. The index can cut a long paragraph inside a link and collapses its
/// white space, so the links are read in the page, where the chunk stands.
pub fn chunk(body: &str, holder: &Holder, query: &Query) -> Result<String, Unported> {
    let more = body.chars().count() > MAX;
    let body: Vec<char> = body.trim_matches(space).chars().take(MAX + REACH).collect();
    let end = body.len().min(MAX);
    if body.iter().take(REACH).any(|c| matches!(c, '[' | ']' | ')')) {
        // The preview of a parent can start with the title that the index gave the part.
        let title = holder.title.trim_matches(space);
        let prefix: Vec<char> = title.chars().chain("\n\n".chars()).collect();
        let titled = if !title.is_empty() && body.starts_with(&prefix) { prefix.len() } else { 0 };
        if let Some(span) = body.get(titled..end).and_then(|shown| place(holder.body, shown)) {
            let shown = searched(holder.body, span, query, more)?;
            return Ok(collapse(body[..titled].iter().copied().chain(shown.chars())));
        }
    }
    searched(&body, (0, end), query, more)
}

fn words_of(text: &[char]) -> Vec<&[char]> {
    text.split(|c| space(*c)).filter(|word| !word.is_empty()).collect()
}

/// `_place`: where `source` holds `shown`, with any white space between its words.
fn place(source: &[char], shown: &[char]) -> Option<(usize, usize)> {
    let words = words_of(shown);
    let first = *words.first()?.first()?;
    // Each place where `text` stands, from left to right.
    let places = |text: Vec<char>, first: char| {
        let starts = source.iter().enumerate().filter(move |(_, c)| **c == first);
        starts.map(|(at, _)| at).filter(move |at| source[*at..].starts_with(&text))
    };
    if let Some(at) = shown.first().and_then(|first| places(shown.to_vec(), *first).next()) {
        return Some((at, at + shown.len()));
    }
    let heads = [words[..words.len().min(2)].join(&' '), words[..words.len().min(2)].join(&'\n'), words[0].to_vec()];
    heads.into_iter().find_map(|head| {
        places(head, first).take(PLACES).find_map(|at| spread(source, at, &words).map(|end| (at, end)))
    })
}

/// Map the bounds of a whitespace-collapsed prefix back into its source.
fn collapsed_span(source: &[char], shown: &[char]) -> Option<(usize, usize)> {
    let start = source.iter().take_while(|c| space(**c)).count();
    let end = spread(source, start, &words_of(shown))?;
    Some((start, end + usize::from(shown.last() == Some(&' '))))
}

/// `_spread`: where `words` end when they stand in `source` at `at`.
fn spread(source: &[char], mut at: usize, words: &[&[char]]) -> Option<usize> {
    let mut end = at;
    for word in words {
        if !source[at..].starts_with(word) {
            return None;
        }
        end = at + word.len();
        let gap = source[end..].iter().take_while(|c| space(**c)).count();
        at = if gap > 0 { end + gap } else { source.len() };
    }
    Some(end)
}

/// `make_excerpt`: around the first needle that the body holds; None when the page lacks one.
pub fn literal(text: &Text, query: &Query) -> Result<Option<String>, Unported> {
    if !query.literal_in(&text.title_norm, &text.body_norm) {
        return Ok(None);
    }
    let anchor = query.needles.iter().find_map(|needle| {
        let at = text.body_norm.find(needle.as_str())?;
        Some((text.body_norm[..at].chars().count(), needle.chars().count()))
    });
    Ok(Some(match anchor {
        Some((at, length)) => around(&text.body, at, length, query)?,
        None => leading(&text.body, Some(query), query.whole_links)?,
    }))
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
    match span {
        Some((at, length)) => around(body, at, length, query),
        None => leading(body, Some(query), query.whole_links),
    }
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

/// `anchor_in`: where the query first matches the text and how long, by a needle or else by a stem.
pub fn anchor(text: &[char], query: &Query) -> Result<Option<(usize, usize)>, Unported> {
    let lowered = text.iter().collect::<String>().to_lowercase();
    let held = |needle: &String| Some((lowered.find(needle.as_str())?, needle.chars().count()));
    if let Some((at, length)) = query.needles.iter().find_map(held) {
        return Ok(Some((lowered[..at].chars().count(), length)));
    }
    words::first_span(text, &stems(query)?)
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

/// `compact_excerpt`: the excerpt a reply carries, at most 240 characters and cut after a whole word.
pub fn compact(excerpt: &str, query: &Query) -> Result<String, Unported> {
    let text = collapse(excerpt.chars());
    let body: Vec<char> = text.chars().collect();
    if body.len() <= COMPACT_MAX {
        return Ok(text);
    }
    let end = body[..COMPACT_MAX].iter().rposition(|c| *c == ' ').unwrap_or(COMPACT_MAX);
    if preview_links::near(&body, end) {
        let original: Vec<char> = excerpt.chars().collect();
        if let Some(span) = collapsed_span(&original, &body[..end]) {
            let found = || match_in(&original, span, query);
            if let Some((trimmed, _, _)) = offer_trim(&original, span, query.whole_links, Some(query), found)? {
                return Ok(format!("{} \u{2026}", collapse(trimmed.chars())));
            }
        }
    }
    Ok(format!("{} \u{2026}", body[..end].iter().collect::<String>()))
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

    /// The query of the owner that a search admitted.
    fn query(text: &str) -> Query {
        let mut query = restricted(text);
        query.whole_links = true;
        query
    }

    /// The query as it is parsed, before a search admits its caller.
    fn restricted(text: &str) -> Query {
        Query::parse(text, 15, 0).unwrap()
    }

    /// The preview of a chunk of a page that `source` is the whole text of.
    fn of_chunk(chunk: &str, title: &str, source: &str) -> String {
        let body: Vec<char> = source.chars().collect();
        super::chunk(chunk, &Holder { title, body: &body }, &query("stoneware")).unwrap()
    }

    /// A position counted in bytes cuts the excerpt of an accented body in the wrong place.
    #[test]
    fn an_excerpt_is_cut_by_characters_around_the_first_needle() {
        let query = query("harbor");
        let body = format!("{} Harbor {}", "\u{e9}".repeat(150), "x".repeat(150));
        let found = literal(&text("T", &body), &query).unwrap().unwrap();
        assert_eq!(found, format!("\u{2026}{} Harbor {}\u{2026}", "\u{e9}".repeat(99), "x".repeat(99)));
        assert_eq!(literal(&text("T", "no such word"), &query), Ok(None));
        assert_eq!(literal(&text("Harbor", " a\n\nb"), &query).unwrap().as_deref(), Some("a b"));
    }

    #[test]
    fn a_long_excerpt_ends_at_a_whole_word() {
        let query = query("harbor");
        let cut = compact(&"harbor ".repeat(60), &query).unwrap();
        assert_eq!(cut, format!("{} \u{2026}", ["harbor"; 34].join(" ")));
        assert_eq!(compact(" a \n b ", &query).unwrap(), "a b");
    }

    /// One page and one cut for each lane: the label stays, and only the address goes.
    #[test]
    fn a_cut_link_keeps_its_label_in_every_lane() {
        let page = format!("stoneware {} [glaze notes](Notes/{}.md) after", "x".repeat(80), "Workshop".repeat(40));
        let kept = format!("stoneware {} \u{2026}glaze notes\u{2026}", "x".repeat(80));
        assert_eq!(literal(&text("Workshop", &page), &query("stoneware")).unwrap().unwrap(), kept);
        assert_eq!(by_stem(&text("Workshop", &page), &query("stonewares")).unwrap(), kept);
        assert_eq!(of_chunk(&page, "Workshop", &page), kept);
        assert_eq!(collapsed(&page, &query("stoneware")).unwrap(), kept);
        assert_eq!(leading(&page.chars().collect::<Vec<_>>(), None, true).unwrap(), kept);
        // This lane ends at a space, here the one in the label.
        assert_eq!(compact(&page, &query("stoneware")).unwrap(), kept.replace("notes\u{2026}", "\u{2026}"));
    }

    /// Catches a lane that trims for a caller whom no search admitted as the owner: the release gate reads the plain cut.
    #[test]
    fn a_caller_that_no_search_admitted_keeps_the_plain_cut_in_every_lane() {
        let page = format!("stoneware {} [glaze notes](Notes/{}.md) after", "x".repeat(80), "Workshop".repeat(40));
        let body: Vec<char> = page.chars().collect();
        let cut = |end: usize| body[..end].iter().collect::<String>();
        let asked = restricted("stoneware");
        let at = "stoneware".len() + RADIUS;
        assert_eq!(literal(&text("Workshop", &page), &asked).unwrap().unwrap(), cut(at) + "\u{2026}");
        assert_eq!(by_stem(&text("Workshop", &page), &restricted("stonewares")).unwrap(), cut(at) + "\u{2026}");
        let holder = Holder { title: "Workshop", body: &body };
        assert_eq!(chunk(&page, &holder, &asked).unwrap(), cut(MAX) + "\u{2026}");
        assert_eq!(collapsed(&page, &asked).unwrap(), cut(MAX));
        assert_eq!(leading(&body, Some(&asked), asked.whole_links).unwrap(), cut(MAX));
        assert_eq!(leading(&body, None, false).unwrap(), cut(MAX));
        let end = body[..COMPACT_MAX].iter().rposition(|c| *c == ' ').unwrap();
        assert_eq!(compact(&page, &asked).unwrap(), cut(end) + " \u{2026}");
    }

    #[test]
    fn the_match_in_a_cut_address_stays() {
        let page = format!("{} [glaze notes](Notes/stoneware/{}.md)", "x".repeat(120), "Workshop".repeat(40));
        let kept = format!("{} \u{2026}glaze notes\u{2026}stoneware\u{2026}", "x".repeat(120));
        assert_eq!(of_chunk(&page, "Workshop", &page), kept);
    }

    /// The index packs the words of a long paragraph, so a chunk can start in a link and have other white space.
    #[test]
    fn a_chunk_that_starts_inside_a_link_is_read_in_its_page() {
        let title = "Part 2 of 3: Workshop handbook";
        let source = "opening [[Reference page|working\u{a0}  notes]]\nStoneware is fired after drying.";
        let chunk = format!("{title}\n\nnotes]] Stoneware is fired after drying.");
        let kept = format!("{title} \u{2026}notes\u{2026} Stoneware is fired after drying.");
        assert_eq!(of_chunk(&chunk, title, source), kept);
    }


    /// Counts of letters refused the trim: the "i" of a question stands in nearly any path.
    #[test]
    fn a_letter_or_a_repeated_word_in_a_cut_path_does_not_keep_it() {
        let body = format!("bicycle racks by the write {} [[Notes/History/bicycle-racks-{}]]", "x".repeat(50), "q".repeat(90));
        for asked in ["what did i decide about the bicycle", "bicycle", "why is a bicycle slow"] {
            let shown = by_stem(&text("", &body), &query(asked)).unwrap();
            assert_eq!(shown, format!("bicycle racks by the write {}…", "x".repeat(50)), "{asked}");
        }
        let phrase = format!("racks by a bicycle {} [[Notes/bicycle racks {}]]", "x".repeat(60), "q".repeat(90));
        assert!(literal(&text("", &phrase), &query("\"bicycle racks\" by")).unwrap().unwrap().contains("[[Notes/bicycle racks"));
    }

    /// A short word counts from the start of a word; a longer one inside a compound, and any one where no space is written.
    #[test]
    fn a_needle_counts_as_more_than_letters_of_another_word() {
        assert!(!asked_for_in("history", "is") && asked_for_in("it is", "is") && asked_for_in("notes/is", "is"));
        assert!(asked_for_in("fahrradständer", "ständer") && !asked_for_in("late", "ate"));
        assert!(asked_for_in("喝茶记录", "茶") && !asked_for_in("喝水", "茶"));
    }

    #[test]
    fn a_trim_keeps_secondary_matches() {
        let body = format!("zovrel {} [label](https://a.example/pevran/{})", "x".repeat(60), "q".repeat(80));
        let shown = literal(&text("", &body), &query("zovrel pevran")).unwrap().unwrap();
        assert_eq!(shown, format!("{}…", &body[..106]));
    }

    /// An address runs to the next white space. In text without spaces the words after it would go with it.
    #[test]
    fn a_cut_in_a_bare_address_is_the_plain_cut() {
        let chinese = format!(
            "\u{70bb}\u{5668}\u{7684}\u{8bb0}\u{5f55}\u{3002}https://example.com/kiln{}",
            "\u{91c9}\u{6599}\u{70e7}\u{5236}\u{ff0c}".repeat(60)
        );
        let row = format!("2026-01-01,GET,https://a.example/api/orders,200,stoneware-order,{}done", "kiln-shelf-4,".repeat(20));
        for (body, asked) in [(chinese, "\u{70bb}\u{5668}"), (row, "stoneware")] {
            let at = body.find(asked).map_or(0, |at| body[..at].chars().count());
            let end = at + asked.chars().count() + RADIUS;
            let start = at.saturating_sub(RADIUS);
            let cut: String = body.chars().skip(start).take(end - start).collect();
            let plain = format!("{}{cut}\u{2026}", if start > 0 { "\u{2026}" } else { "" });
            assert_eq!(literal(&text("Workshop", &body), &query(asked)).unwrap().unwrap(), plain);
            assert_eq!(collapsed(&body, &query(asked)).unwrap(), body.chars().take(MAX).collect::<String>());
            assert_eq!(leading(&body.chars().collect::<Vec<_>>(), None, true).unwrap(), body.chars().take(MAX).collect::<String>());
        }
    }

    #[test]
    fn a_combining_mark_alone_is_unreadable() {
        let body = format!("\u{0345} [](https://a.example/{})", "q".repeat(300));
        let shown = literal(&text("Zovrel", &body), &query("zovrel")).unwrap().unwrap();
        assert_eq!(shown, body.chars().take(MAX).collect::<String>());
    }

    #[test]
    fn rows_keep_a_space_at_the_plain_boundary() {
        let body = format!("{} [a](b)", "x".repeat(MAX - 1));
        assert_eq!(collapsed(&body, &query("zovrel")).unwrap(), "x".repeat(MAX - 1) + " ");
    }

    #[test]
    fn a_chunk_can_start_inside_a_link_before_a_space_run() {
        let shown = of_chunk("end]] zovrel near the quay", "", "opening [[pevran|working end]]   zovrel near the quay");
        assert_eq!(shown, "…end… zovrel near the quay");
    }

    #[test]
    fn compact_reads_links_before_folding_lines() {
        let body = format!("zovrel {} [alven orvaz\n\n pevran]({})", "x".repeat(COMPACT_MAX - 24), "q".repeat(300));
        assert_eq!(compact(&body, &query("zovrel")).unwrap(), format!("zovrel {} [alven orvaz …", "x".repeat(COMPACT_MAX - 24)));
    }


    /// The generator supplies the same input to the real Python and Rust lane functions.
    #[test]
    fn write_generated_preview_lanes() {
        use std::fs::File;
        use std::io::{BufRead, BufReader, BufWriter, Write};

        let Ok(input) = std::env::var("EVERMATTER_PREVIEW_INPUT") else { return };
        let output = std::env::var("EVERMATTER_PREVIEW_OUTPUT").unwrap();
        let mut output = BufWriter::new(File::create(output).unwrap());
        for line in BufReader::new(File::open(input).unwrap()).lines() {
            let line = line.unwrap();
            let [body, norm, title, stored]: [String; 4] = serde_json::from_str(&line).unwrap();
            let query = query(&norm);
            let page = text(&title, &body);
            let holder = Holder { title: &title, body: &page.body };
            let served = [
                literal(&page, &query).unwrap_or_else(|_| panic!("literal: {line}")),
                Some(by_stem(&page, &query).unwrap_or_else(|_| panic!("stem: {line}"))),
                Some(leading(&page.body, None, true).unwrap_or_else(|_| panic!("start: {line}"))),
                Some(chunk(&stored, &holder, &query).unwrap_or_else(|_| panic!("chunk: {line}"))),
                Some(collapsed(&body, &query).unwrap_or_else(|_| panic!("rows: {line}"))),
                Some(compact(&body, &query).unwrap_or_else(|_| panic!("compact: {line}"))),
            ];
            writeln!(output, "{}", serde_json::to_string(&served).unwrap()).unwrap();
        }
        output.flush().unwrap();
    }

    /// The worker reads words that this build cannot, so it must not be answered without them.
    #[test]
    fn a_match_that_this_build_cannot_seek_hands_the_page_over() {
        let page = format!("{} gla\u{437}e [glaze notes](Notes/{}.md)", "x".repeat(120), "Workshop".repeat(40));
        assert!(compact(&page, &query("stoneware")).is_err());
    }

    /// The page lanes hand such a page over too, as the chunk, the rows and the compact cut do: served here, its
    /// preview would be the plain cut while the worker serves the trim.
    #[test]
    fn a_page_whose_trim_this_build_cannot_weigh_is_handed_over() {
        let words = "\u{441}\u{43c}\u{43e}\u{442}\u{440}\u{438}";
        let page = format!("stoneware {} {words} [glaze notes](Notes/{}.md) after", "x".repeat(70), "Workshop".repeat(40));
        assert_eq!(literal(&text("Workshop", &page), &query("stoneware")), Err(Unported));
        assert_eq!(by_stem(&text("Workshop", &page), &query("stonewares")), Err(Unported));
        let page = format!("{words} {} [glaze notes](Notes/{}.md) after", "x".repeat(190), "Workshop".repeat(40));
        assert_eq!(leading(&page.chars().collect::<Vec<_>>(), Some(&query("stoneware")), true), Err(Unported));
        // Without a query nothing is weighed, and without a cut link nothing is trimmed.
        assert!(leading(&page.chars().collect::<Vec<_>>(), None, true).is_ok());
        let whole = format!("stoneware {words} [glaze notes](Notes/Workshop.md) after");
        assert!(literal(&text("Workshop", &whole), &query("stoneware")).is_ok());
    }
}
