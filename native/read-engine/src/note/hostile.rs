//! Notes and edits that make a save slow: a long list that is looked through again for each of its entries. And ones
//! that would end the engine.
//!
//! The commit step waits for the plan under the vault's one writer, so such an edit would hold every other save.

use std::collections::{BTreeSet, HashSet};

use super::args::Observation;
use super::edited::{outline, relinked, replaced, sectioned, Position, View};
use super::existing::dropped;
use super::page::links_in;
use super::words::matched;
use crate::derive::units::{self, Unit};
use crate::derive::work;
use crate::edge::text::recap::{captured, scalar, Shown};
use crate::edge::text::{append, edited, note, observation, patched, shared, superseded, take};
use crate::letters::{answered, end_no_reader};

/// How often each shape repeats its part.
const FEW: usize = 200;
const MANY: usize = 4 * FEW;

fn lines(count: usize, line: impl Fn(usize) -> String) -> String {
    (0..count).map(line).collect()
}

/// The view of a body in which each link `[[a…]]` reads as `[[B…]]`.
fn view(body: &str) -> View {
    View::of(body, |target| Ok(target.strip_prefix('a').map(|rest| format!("B{rest}")))).expect("a view")
}

fn edit(body: &str, old: &str, new: &str) -> String {
    replaced(body, &view(body), (old, new, true), |text| Ok(text.to_owned())).expect("an edit")
}

fn keeps(before: &str, after: &str, related: usize) {
    let names: Vec<String> = (0..related).map(|at| format!("other{at}")).collect();
    let read = |text: &str| units::scan(text, "fact", 8).expect("units").units;
    let (before, after) = (read(before), read(after));
    let [before, after]: [Vec<&Unit>; 2] = [&before, &after].map(|units| units.iter().collect());
    assert!(!before.is_empty() && before.iter().all(|unit| unit.anchor.is_some()));
    let related = names.iter().map(String::as_str).collect::<HashSet<_>>();
    assert!(dropped(&before, &after, &related).expect("an answer").is_empty());
}

/// A word of a script without spaces, a different one for each number.
fn unspaced(number: usize) -> String {
    let letter = |at: usize| char::from_u32(0x4e00 + at as u32).expect("a letter");
    [letter(number / 64), letter(64 + number % 64), letter(200)].iter().collect()
}

/// An edit that holds the vault's writer for seconds, because one list is read from its start for each of its entries.
#[test]
fn work_grows_with_the_edit_and_not_with_its_square() {
    let units = |count: usize, words: &str| lines(count, |at| format!("- [fact] {words} {at} ^b{at}\n"));
    let blocks = |count: usize| "## Decision\n\n- id: d\n\n".to_owned() + &lines(count, |at| format!("b ^c{at}\n\n"));
    let shapes: [(&str, &dyn Fn(usize)); 10] = [
        ("each link of a new text", &|count| {
            let body = lines(count, |at| format!("[[a{at}]] and "));
            let (text, links) = relinked(&body, |inner| Ok(Some(format!("[[Longer {inner}]]")))).expect("a text");
            assert_eq!((links.len(), text.len()), (count, body.len() + 7 * count));
        }),
        ("a text between links, at many places", &|count| {
            let body = lines(count, |at| format!("x [[a{at}]] y\n"));
            assert_eq!(edit(&body, "x ", "z "), body.replace('x', "z"));
        }),
        ("a link as it is read, at many places", &|count| {
            let body = "x [[a]] y\n".repeat(count);
            assert_eq!(edit(&body, "x [[B]]", "z [[B]]"), body.replace('x', "z"));
        }),
        ("a link as it is stored, at many places", &|count| {
            let body = "x [[a]] y\n".repeat(count);
            assert_eq!(edit(&body, "x [[a]]", "z [[a]]"), body.replace('x', "z"));
        }),
        ("many links for as many others", &|count| {
            let [old, read, new] = ["a", "B", "C"].map(|name| lines(count, |at| format!("[[{name}{at}]] ")));
            assert_eq!(edit(&old, &read, &new), new);
        }),
        ("many equal links that stay", &|count| {
            let body = "[[a]] ".repeat(count);
            let made = edit(&body, &"[[B]] ".repeat(count), &"[[B]] and ".repeat(count));
            assert_eq!(made, "[[a]] and ".repeat(count));
        }),
        ("the names of many units", &|count| keeps(&units(count, "a"), &units(count, "b"), count)),
        ("the names of many blocks in one unit", &|count| keeps(&blocks(count), &blocks(count), 0)),
        ("many words and as many claims", &|count| {
            let words: BTreeSet<String> = (0..count).map(unspaced).collect();
            let claims: BTreeSet<String> = words.iter().map(|word| word.chars().take(2).collect()).collect();
            assert_eq!((words.len(), claims.len(), matched(&words, &claims).len()), (count, count, count));
        }),
        ("a field with many lines", &|count| {
            let shown = Shown { title: "A", summary: "b", digest: "00", client: None, body: "c" };
            let header = lines(count, |at| format!("- a{at}\n"));
            let known = "type: source\ntitle: A\nepisode_digest: 11\nmine:";
            let page = format!("---\n{known}\n{header}---\n\n# A\n\n## Capture\n\nb\n");
            assert!(shown.revised(&page, "2026-03-10T09:00:17Z", false).expect("a page").bytes().len() > header.len());
        }),
    ];
    let mut slow = Vec::new();
    for (shape, run) in shapes {
        let (few, many) = (work::count(|| run(FEW)), work::count(|| run(MANY)));
        assert!(few >= FEW, "{shape}: nothing counted, only {few}");
        // Four times the edit costs four times the work, and its numbers have one more digit; a square costs sixteen.
        if many > 5 * few {
            slow.push(format!("{shape}: {few} then {many}"));
        }
    }
    assert!(slow.is_empty(), "{}", slow.join("\n"));
}

/// A page or a new text with a letter of several bytes, or with another end of a line, at the wrong place ends the engine
/// while it plans the edit.
#[test]
fn a_letter_of_several_bytes_ends_no_edit() {
    const PAGE: &str = "---\nupdated: 2026-10-24\n---\n\n# A\n\n- [fact] b ^c\n\n## Observations\n\n### Claim\n\n- id: d\n\ne\n\n## After";
    let observation = |kind: Option<&str>, content: &str| Observation {
        kind: kind.map(str::to_owned),
        categories: vec!["fact".to_owned()],
        content: content.to_owned(),
        tags: vec!["tide".to_owned()],
        context: None,
        verdict: None,
        check_by: None,
        as_of: Some("2026-10-24".to_owned()),
        until: None,
    };
    let placed = |page: &str, content: &str| {
        for (kind, is_nested) in [(None, false), (Some("claim"), false), (Some("claim"), true)] {
            answered(observation::added(page, &observation(kind, content), is_nested, "a-1", "2026-10-24"));
        }
    };
    let sections = |body: &str, content: &str| {
        for heading in ["After", "Observations", "Another"] {
            for position in [Position::Append, Position::Prepend, Position::Replace] {
                answered(sectioned(body, heading, position, true, content));
            }
        }
    };
    end_no_reader(&[
        ("a new unit on the page", &|text| placed(text, "f")),
        ("the text of a new unit", &|text| placed(PAGE, text)),
        ("a section of the page", &|text| sections(edited::body(text), "f")),
        ("the text of a section", &|text| sections(edited::body(PAGE), text)),
        ("the name of a section", &|text| answered(sectioned(edited::body(PAGE), text, Position::Append, true, "f"))),
        ("the headings", &|text| answered(outline(text, true))),
        ("the links", &|text| answered(links_in(text))),
        ("the view", &|text| {
            let view = View::of(text, |target| Ok(Some(format!("{target} –")))).ok();
            for old in ["the pier", " ", "[["] {
                answered(view.as_ref().map(|view| replaced(text, view, (old, "é", true), |new| Ok(new.to_owned()))));
            }
        }),
        ("the old text of an edit", &|text| {
            let view = View::of(PAGE, |_| Ok(None)).ok();
            answered(view.map(|view| replaced(PAGE, &view, (text, "é", true), |new| Ok(new.to_owned()))));
        }),
        ("another body", &|text| answered(edited::edited(text, "f", "2026-10-25", Some(&["tide".to_owned()])))),
        ("a citation", &|text| answered(note::cited(text, "Pier"))),
        ("a patch", &|text| answered(patched::reads_alike(text))),
        ("the words of a recap", &|text| answered(captured(text))),
        ("a value of a header", &|text| answered(scalar(text))),
        ("a value of a list", &|text| answered(shared::value_of(text, "id"))),
        ("a page that another one replaces", &|text| answered(superseded::marked(text, "Pier", "2026-10-25"))),
        ("a field of a list", &|text| answered(take::filled(text, "id", "é", true))),
        ("the name of a field", &|text| answered(take::filled(PAGE, text, "é", true))),
        ("an addition", &|text| answered(append::appended(text, text))),
    ]);
}
