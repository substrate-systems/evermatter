//! Pages that make a reader slow: marks that nothing closes, long lists, one line without a break. And pages that would
//! end it.
//!
//! A reader that goes on from each mark to the end of the text costs the square of the page. Such a page of a quarter
//! of a megabyte would hold the engine for minutes, and every other request with it.

use std::collections::BTreeSet;

use super::markdown::{blocks, inline, References};
use super::parse::{self, Grammar};
use super::unicode::Version;
use super::{carriers, edges, land, linkify, media, names, regions, resolve, rows_lexical, temporal, text, tokens};
use super::{units, value, work};
use crate::letters::{answered, end_no_reader};

/// A head, a part that is repeated with its number at each `%`, and a tail.
type Shape = (&'static str, &'static str, &'static str);

const SHAPES: [Shape; 99] = [
    // The forms on which Python's scanners were slow.
    ("", "[x](http://e.example/%)\n", ""),
    ("", "see http://e.example/% now\n", ""),
    ("", "http://e.example/% ", ""),
    ("", "a%.example.com ", ""),
    ("", "[a%]: http://e.example/%\n", ""),
    ("", "[", ""),
    ("", "[[a ", ""),
    ("", "[a](", ""),
    // Links.
    ("", "[[a\n", ""),
    ("", "[[a|b ", ""),
    ("", "[[|", ""),
    ("", "- [[Page %|name %]]\n", ""),
    ("", "[[Page %]] ", ""),
    ("", "[a ", ""),
    ("", "[a] ", ""),
    ("", "]", ""),
    ("", "[a](b \"", ""),
    ("", "[a](b '", ""),
    ("", "[a](b (", ""),
    ("", "[a](<", ""),
    ("", "[a](b(((", ""),
    ("", "[a][", ""),
    ("[a]: b\n\n", "[a][", ""),
    ("[a]: b\n\n", "[a", ""),
    ("[a]: b\n\n", "[a%] ", ""),
    ("", "![", ""),
    ("", "![[", ""),
    ("", "[a%]: b\n", ""),
    ("", "[a]: b \"c\n", ""),
    ("", "[a]: b (c\n", ""),
    ("", "[a\n", ""),
    // Code, HTML and comments.
    ("", "` ", ""),
    ("", "`` ` ", ""),
    ("", "`", ""),
    ("", "```\n", ""),
    ("```\n", "``` x\n", ""),
    ("```\n", " \n", ""),
    ("", "<!--", ""),
    ("", "a <!-- b\n", ""),
    ("", "a <!-- - ", ""),
    ("", "a <!-- exomem-origin: ", ""),
    ("", "a <!-- exomem-origin: x -->\n\n", ""),
    ("`", "<!-- exomem-origin: ", "` a -->"),
    ("", "a <? ", ""),
    ("", "a <!A ", ""),
    ("", "a <![CDATA[ ", ""),
    ("", "x <a ", ""),
    ("", "x <a b=\"", ""),
    ("", "x <a b='c' d=\"", ""),
    ("x <a ", "b ", ""),
    ("x <a", "\n", ">"),
    ("", "x <b%>", ""),
    ("", "x <b%></c%>", ""),
    ("", "%% ", ""),
    // Marks that mean nothing here, and lines.
    ("", "*", ""),
    ("", "*a ", ""),
    ("", "\\", ""),
    ("", "\\[", ""),
    ("", "&#1", ""),
    ("", "a", ""),
    ("", "word% ", ""),
    ("", "It is %. ", ""),
    ("", "\n", ""),
    ("a", " ", "b"),
    ("", "\t", ""),
    // Blocks.
    ("", "- ", "a"),
    ("", "> ", "a"),
    ("", "> - a\n", ""),
    ("- ", "[[", ""),
    ("> ", "[[", ""),
    ("", "- a%\n", ""),
    ("- a\n", "\n  b\n", ""),
    ("", "    a\n\n", ""),
    ("|a|b|\n|-|-|\n", "|x|y|\n", ""),
    ("", "|", ""),
    ("", "a\n=\n", ""),
    ("", "a ^b%\n\n", ""),
    // Units.
    ("", "# a\n", ""),
    ("", "## A%\n\n- id: a%\n\nb ^c%\n\n", ""),
    ("", "- [fact] a% #t% (c%) ^b%\n", ""),
    ("- [fact] a ", "#t% ", ""),
    ("- [fact] a ", "(", ")"),
    ("## A\n\n", "- k%: v\n", "\nb\n"),
    ("## A\n\n- tags: ", "t%,", "z\n\nb\n"),
    ("## A\n\n- relations: ", "supports: [[P%]],", "\n\nb\n"),
    ("## Relations\n\n", "- supports [[\n", ""),
    ("---\n", "k%: v\n", "---\n\na\n"),
    ("---\nk: ", "[", "\n---\n\na\n"),
    ("---\nk: *a\nl: ", "{a: ", "\n---\n\na\n"),
    // Addresses.
    ("", "a.", ""),
    ("", "a.com.", ""),
    ("", "a@", ""),
    ("", "a@b.com ", ""),
    ("", "\"a", "@b.com"),
    ("", "http://", ""),
    ("", "://a.com/", ""),
    ("http://a.com/", "(", ""),
    ("http://a.com/", "\"a", ""),
    ("http://", "a:", ""),
];

fn page((head, part, tail): Shape, length: usize) -> String {
    let mut out = head.to_owned();
    for number in 0.. {
        if out.len() >= length {
            break;
        }
        out.push_str(&part.replace('%', &number.to_string()));
    }
    out + tail
}

/// A page that holds the engine for minutes, because one mark in it sends a reader to the end of the text each time.
#[test]
fn work_grows_with_the_page_and_not_with_its_square() {
    let read_by_model = BTreeSet::new();
    let unicode = Version::newest();
    let grammar = Grammar { attributes: true, compact_kind: "fact", max_categories: 8, read_by_model: &read_by_model, unicode };
    let whole = |page: &str| drop(parse::read(page.to_owned(), grammar));
    let letters = |page: &str| page.chars().collect::<Vec<_>>();
    // `read` stops early on some shapes, so each reader also sees every page alone.
    let readers: [(&str, &dyn Fn(&str)); 8] = [
        ("read", &whole),
        ("wikilinks", &|page| drop(text::wikilinks(&letters(page)))),
        ("inline", &|page| drop(inline(&letters(page), &References::new(), true))),
        ("inline with a definition", &|page| {
            drop(inline(&letters(page), &blocks(&['[', 'a', ']', ':', 'b'], false).references, true))
        }),
        ("markup", &|page| drop(regions::markup(&letters(page), &[]))),
        ("comments", &|page| drop(carriers::removed(&letters(page), &carriers::reserved(&letters(page))))),
        ("addresses", &|page| drop(linkify::links(&letters(page)))),
        ("units", &|page| drop(units::scan(page, "fact", 8))),
    ];
    let mut slow = Vec::new();
    for shape in SHAPES {
        let (short, long) = (page(shape, 4_096), page(shape, 16_384));
        for (reader, read) in &readers {
            let (short, long) = (work::count(|| read(&short)), work::count(|| read(&long)));
            // Four times the page costs four times the work; a square would cost sixteen times.
            if long > 5 * short + 4_096 {
                slow.push(format!("{reader} on {shape:?}: {short} then {long}"));
            }
        }
    }
    assert!(slow.is_empty(), "{}", slow.join("\n"));
}

/// One page with a letter of several bytes at the wrong place ends the engine, and again at each later save of it.
#[test]
fn a_letter_of_several_bytes_ends_no_reader_of_a_page() {
    let read_by_model = BTreeSet::new();
    let unicode = Version::newest();
    let grammar = Grammar { attributes: true, compact_kind: "fact", max_categories: 8, read_by_model: &read_by_model, unicode };
    let letters = |text: &str| text.chars().collect::<Vec<_>>();
    end_no_reader(&[
        ("read", &|text| answered(parse::read(text.to_owned(), grammar))),
        ("split", &|text| answered(parse::split(text))),
        ("first_heading", &|text| answered(parse::first_heading(text))),
        ("lenient_fields", &|text| answered(parse::lenient_fields(text))),
        ("strict_fields", &|text| answered(parse::strict_fields(text))),
        ("load", &|text| answered(value::load(text))),
        ("read_iso", &|text| answered(temporal::read_iso(text))),
        ("Date", &|text| answered(temporal::Date::parse(text))),
        ("DateTime", &|text| answered(temporal::DateTime::parse(text))),
        ("calendar_date", &|text| answered(units::calendar_date(Some(text)))),
        ("lines", &|text| answered(text::lines(text))),
        ("wikilinks", &|text| answered(text::wikilinks(&letters(text)))),
        ("mask_code", &|text| answered(text::mask_code(&letters(text)))),
        ("masked_links", &|text| answered(text::masked_links(&letters(text)))),
        ("blocks", &|text| answered(blocks(&letters(text), true))),
        ("inline", &|text| answered(inline(&letters(text), &References::new(), true))),
        ("markup", &|text| answered(regions::markup(&letters(text), &blocks(&letters(text), true).tokens))),
        ("with_block_name", &|text| answered(regions::with_block_name(text, "a"))),
        ("retain_block_names", &|text| answered(regions::retain_block_names(text, "a ^b\n\nc ^f-2\n"))),
        ("obsidian_block_names", &|text| answered(regions::obsidian_block_names(text))),
        ("removed", &|text| answered(carriers::removed(&letters(text), &carriers::reserved(&letters(text))))),
        ("blanked", &|text| answered(carriers::blanked(&letters(text), &carriers::reserved(&letters(text))))),
        ("addresses", &|text| answered(linkify::links(&letters(text)))),
        ("scan", &|text| answered(units::scan(text, "fact", 8))),
        ("body_of", &|text| answered(units::body_of(text))),
        ("heading_line", &|text| answered(units::heading_line(text))),
        ("compact_line", &|text| answered(units::compact_line(text))),
        ("categories", &|text| answered(units::categories(text, 8))),
        ("suffixes", &|text| answered(units::suffixes(text))),
        ("identity_key", &|text| answered(names::identity_key(text))),
        ("unquoted", &|text| answered(names::unquoted(text))),
        ("quoted", &|text| answered(crate::links::quoted(text))),
        ("normalized", &|text| answered(tokens::normalized(text))),
        ("dominant_script", &|text| answered(tokens::dominant_script(text))),
        ("stemmed", &|text| answered(tokens::Tokenizer::default().stemmed(text))),
        ("relation", &|text| answered(edges::normalized(text))),
        ("without_suffix", &|text| answered(resolve::without_suffix(text))),
        ("split_fragment", &|text| answered(land::split_fragment(text))),
        ("extracted_bounds", &|text| answered(media::extracted_bounds(text))),
        ("canonical_url", &|text| answered(rows_lexical::canonical_url(text))),
        ("stem", &|text| answered(super::page::stem(text))),
        ("memory_id", &|text| answered(super::page::memory_id(text))),
    ]);
}
