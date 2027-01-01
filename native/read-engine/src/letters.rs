//! Texts with a character of several bytes at every mark, for the tests of each reader of pages and calls.
//!
//! A reader that cuts a text by a number of bytes panics where that number falls inside such a character, and a panic
//! ends the engine with every request that it holds.

use std::panic::{catch_unwind, AssertUnwindSafe};

use crate::search::query::Query;
use crate::search::{links, rank, words};
use crate::yaml::{self, Mode};
use crate::{calendar, loose, shown};

/// Characters of two, three and four bytes, one that joins the character before it, a digit and a minus sign outside
/// ASCII, and spaces and ends of lines that only some readers count.
const LETTERS: [&str; 9] = ["é", "–", "🛶", "\u{301}", "２", "−", "\u{a0}", "\u{2028}", "\r"];

/// The forms that a reader takes apart: times, names, links, headings, units, headers, tables and plain words.
const WRITTEN: [&str; 14] = [
    "2026-10-24 09:30:05.1234567+02:00",
    "2026-10-24 09:30:05, approx - later",
    "20261024T093005Z",
    "2026-W43-6",
    "Walk/Log 2026-10-24.md",
    "[[Walk/Pier.md#North|the pier]] ![[tide.png|300]] [a](b.md \"c\") <https://a.example/b?c=d#e>",
    "https://a.example:80/b/../c?d=%20&e#f",
    "evermatter://memory/00000000-0000-4000-8000-000000000001#unit-a",
    "- [fact] Dry, \"low\" (1.5) #tide/low ^f-1",
    "# Quay log\n\n## Observations\n\n- [fact] Dry ^f-2\n\n## After",
    "## A\n\n- id: a-1\n- tags: b, c\n- relations: supports: [[B]]\n\nText ^c",
    "---\ntitle: \"A: b\"\nupdated: 2026-10-24\nlist: [a, 'b', {c: 1}]\ntext: |\n  d\n---\n\n# A\n",
    "| a | b |\n|---|:-:|\n| `c` | \\| |\n\n> - d\n\n```x\ne\n```\n<!-- f --> <b g=\"h\">%%i%% &amp;",
    "it's the crew's U.S. 1,000.50 kg; who/what? yes... \"no\"!",
];

/// Each text with a letter before each of its characters, in place of each mark, and as the end of each beginning.
fn texts() -> Vec<String> {
    let mut texts = Vec::new();
    for written in WRITTEN {
        for (at, c) in written.char_indices() {
            let (before, after) = written.split_at(at);
            for letter in LETTERS {
                texts.push([before, letter, after].concat());
                texts.push([before, letter].concat());
                if !c.is_alphanumeric() {
                    texts.push([before, letter, &after[c.len_utf8()..]].concat());
                }
            }
        }
    }
    texts
}

/// The readers that every part shares.
#[test]
fn a_letter_of_several_bytes_ends_no_shared_reader() {
    end_no_reader(&[
        ("link", &|text| answered(links::link(text))),
        ("page_part", &|text| answered(links::page_part(text))),
        ("name_of", &|text| answered(links::name_of(text))),
        ("calendar_day", &|text| answered(rank::calendar_day(text))),
        ("Query", &|text| answered(Query::parse(text, 5, 5))),
        ("units", &|text| answered(words::units(text, false))),
        ("forms", &|text| answered(words::forms(text))),
        ("folded", &|text| answered(words::folded(text))),
        ("separated", &|text| answered(words::separated(text))),
        ("stem_word", &|text| answered(words::stem_word(text))),
        ("yaml", &|text| answered(yaml::parse(text, Mode::Frontmatter))),
        ("yaml of a value", &|text| answered(yaml::parse(&format!("a: {text}"), Mode::Frontmatter))),
        ("split_key", &|text| answered(yaml::split_key(text))),
        ("resolve", &|text| answered(yaml::resolve(text))),
        ("iso_date", &|text| answered(calendar::iso_date(text))),
        ("instant", &|text| answered(calendar::instant(text))),
        ("is_iso_datetime", &|text| answered(calendar::is_iso_datetime(text))),
        ("offset_minutes", &|text| answered(calendar::offset_minutes(text))),
        ("targets", &|text| answered(shown::targets(text))),
        ("origins", &|text| answered(shown::origins(text))),
        ("without_suffix", &|text| answered(shown::without_suffix(text))),
        ("emitted", &|text| answered(crate::links::emitted(text))),
        ("stored", &|text| answered(crate::links::stored(text))),
        ("unschemed", &|text| answered(crate::links::unschemed(text))),
        ("key_of", &|text| answered(loose::key_of(text))),
        ("stem_of", &|text| answered(loose::stem_of(text))),
        ("title_of_bytes", &|text| answered(loose::title_of_bytes("a.md", text.as_bytes(), &|| true))),
    ]);
}

/// What a reader answers does not count here, only that it answers.
pub fn answered<T>(_: T) {}

/// Fails with each reader and text that would end the engine.
pub fn end_no_reader(readers: &[(&str, &dyn Fn(&str))]) {
    let mut ended = Vec::new();
    for text in texts() {
        for (reader, read) in readers {
            if catch_unwind(AssertUnwindSafe(|| read(&text))).is_err() {
                ended.push(format!("{reader} on {text:?}"));
            }
        }
    }
    assert!(ended.is_empty(), "{} times, first {}", ended.len(), ended[..ended.len().min(20)].join("\n"));
}
