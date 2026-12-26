//! The governed pointer write (`evermatter.pointer_write`): the only way in which a page of an append-only tree changes
//! after its capture.
//!
//! A caller declares what it changes. `prove` compares the page before and after, and takes a difference only inside a
//! declared span; every other byte must be the same. This engine proves a declared field. A change of links that follow
//! a move, and one of the page's lineage, are Python's.

mod header;
#[cfg(test)]
mod proof;
mod record;

use std::collections::BTreeSet;
use std::ops::Range;

pub use self::header::spliced;
pub use self::record::{Folder, Pending, Record};
use self::header::{entry, Header};
use crate::derive::value::V;
use crate::edge::text::Body;
use crate::note::require;
use crate::protocol::Reason::{NotPorted, PageUnported};
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// The kind of a span that holds a field of the header (`FIELD_SPAN`).
const FIELD: &str = "field";

/// What a call says it changes on one page.
#[derive(Clone, Copy, Debug, Default)]
pub struct Declared<'a> {
    /// Fields of the header. Only a pointer field of the registry is taken.
    pub fields: &'a [&'a str],
    /// The old and the new path of each page that moves.
    pub moves: &'a [(String, String)],
    /// Whether one entry comes to the list of the paths that the page has left.
    pub lineage: bool,
}

/// One place where the page changes: where it stands before and after, in characters, and its text there. A field that
/// is not there has the place -1 and no text.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Span {
    pub kind: &'static str,
    pub key: String,
    pub before_at: i64,
    pub after_at: i64,
    pub before: String,
    pub after: String,
}

/// A proven change to one page.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PointerWrite {
    pub path: String,
    pub reason: String,
    pub before: String,
    pub after: String,
    pub spans: Vec<Span>,
}

impl PointerWrite {
    /// Proves `after` against `before` (`pointer_write.plan`). `pointers` are the fields that the registry lets such a
    /// write change.
    pub fn plan(
        path: &str,
        [before, after]: [&str; 2],
        declared: Declared,
        pointers: &BTreeSet<String>,
        reason: &str,
    ) -> Result<PointerWrite, Refusal> {
        let spans = prove(before, after, declared, pointers)?;
        let [path, reason, before, after] = [path, reason, before, after].map(str::to_owned);
        Ok(PointerWrite { path, reason, before, after, spans })
    }

    /// The page as the write leaves it.
    pub fn body(&self) -> Body {
        Body(self.after.clone().into_bytes())
    }

    /// What takes the write back, under the name `id`.
    pub fn record(&self, id: &str) -> Record {
        Record {
            id: id.to_owned(),
            page: self.path.clone(),
            reason: self.reason.clone(),
            before_sha256: hex_digest(self.before.as_bytes()),
            after_sha256: hex_digest(self.after.as_bytes()),
            spans: self.spans.clone(),
        }
    }
}

/// The declared spans by which `after` differs from `before`, in the order in which the header holds them.
pub fn prove(
    before: &str,
    after: &str,
    declared: Declared,
    pointers: &BTreeSet<String>,
) -> Result<Vec<Span>, Refusal> {
    require(declared.moves.is_empty() && !declared.lineage, NotPorted)?;
    let (old, new) = (Header::of(before)?, Header::of(after)?);
    let (mut spans, mut cuts, mut handled) = (Vec::new(), [Vec::new(), Vec::new()], BTreeSet::new());
    for field in declared.fields.iter().filter(|field| pointers.contains(**field)) {
        let places = [entry(before, &old, field)?, entry(after, &new, field)?];
        let own = |text: &str, place: &Option<Range<usize>>| place.clone().map(|place| text[place].to_owned());
        if own(before, &places[0]) == own(after, &places[1]) || !handled.insert(*field) {
            continue;
        }
        let [old_place, new_place] = places;
        let [(before_at, was), (after_at, is)] =
            [(before, old_place, 0), (after, new_place, 1)].map(|(text, place, side)| match place {
                None => (-1, String::new()),
                Some(place) => {
                    let place = place.start..with_break(text, place.end);
                    cuts[side].push(place.clone());
                    (text[..place.start].chars().count() as i64, text[place].to_owned())
                }
            });
        spans.push(Span { kind: FIELD, key: (*field).to_owned(), before_at, after_at, before: was, after: is });
    }
    // Every byte of the page outside these spans, with its fences and its body.
    let [old_cuts, new_cuts] = cuts;
    require(without(before, old_cuts) == without(after, new_cuts), PageUnported)?;
    // The bytes could be the same and read as something else beside the new value.
    let others = |header: &Header| -> Vec<(V, V)> {
        let is_other = |(name, _): &&(V, V)| name.as_str().is_none_or(|name| !handled.contains(name));
        header.fields.iter().filter(is_other).cloned().collect()
    };
    require(others(&old) == others(&new), PageUnported)?;
    let order = |span: &Span| (span.before_at < 0, span.before_at.max(span.after_at));
    spans.sort_by_key(order);
    Ok(spans)
}

/// `end`, or the end of the line break that follows it at once (`_cut_end`).
fn with_break(text: &str, end: usize) -> usize {
    if text[..end].ends_with('\n') {
        return end;
    }
    end + ["\r\n", "\n"].iter().find(|own| text[end..].starts_with(**own)).map_or(0, |own| own.len())
}

/// `text` without these ranges.
fn without(text: &str, mut cuts: Vec<Range<usize>>) -> String {
    cuts.sort_by_key(|cut| std::cmp::Reverse(cut.start));
    let mut kept = text.to_owned();
    cuts.into_iter().for_each(|cut| kept.replace_range(cut, ""));
    kept
}

#[cfg(test)]
mod tests {
    use super::*;

    const FIELDS: &[&str] = &["berth"];

    fn page(header: &str) -> String {
        format!("---\ntype: source\n{header}---\n\n# Kai — 港口\n\nWords.  \n")
    }

    fn proven(before: &str, after: &str) -> Option<Vec<Span>> {
        let pointers = BTreeSet::from(["berth".to_owned()]);
        prove(before, after, Declared { fields: FIELDS, ..Declared::default() }, &pointers).ok()
    }

    #[test]
    fn a_declared_field_changes_and_its_span_holds_both_texts() {
        let (before, after) = (page("berth: [a]\nlast: ü\n"), page("berth: [b]\nlast: ü\n"));
        let spans = proven(&before, &after).unwrap();
        let [span] = spans.as_slice() else { panic!("{spans:?}") };
        assert_eq!((span.before_at, span.after_at), (17, 17));
        assert_eq!((span.before.as_str(), span.after.as_str()), ("berth: [a]\n", "berth: [b]\n"));
        let spans = proven(&page("last: ü\n"), &page("last: ü\nberth: [b]\n")).unwrap();
        assert_eq!((spans[0].before_at, spans[0].after_at, spans[0].before.as_str()), (-1, 25, ""));
        assert_eq!(proven(&before, &before), Some(Vec::new()));
    }

    /// Catches the way around the rule that a captured page stays as it was.
    #[test]
    fn any_other_difference_is_refused() {
        let before = page("berth: [a]\nlast: 1 # so\n");
        for (after, what) in [
            (page("berth: [b]\nlast: 2 # so\n"), "another field"),
            (page("berth: [b]\nlast: 1 # no\n"), "a comment"),
            (page("berth: [b]\nlast: 1 # so\nmore: 1\n"), "a new field"),
            (page("berth: [b]\n"), "a field that goes"),
            (page("berth: [b]\nlast: 1 # so\n").replace("Words.  ", "Words."), "the body"),
            (page("berth: [b]\nlast: 1 # so\n").replace("---\n\n#", "---\n#"), "the line below the header"),
            (page("berth: [b]\nlast: 1 # so\n").replace('\n', "\r\n"), "the line ends"),
            (page("last: 1 # so\nberth: [b]\n").replace("last", "Last"), "a name"),
            ("# Kai\n".to_owned(), "the header"),
        ] {
            assert_eq!(proven(&before, &after), None, "{what}");
        }
    }

    #[test]
    fn a_field_is_taken_only_where_the_call_and_the_registry_name_it() {
        let pages = [page("berth: [a]\n"), page("berth: [b]\n")];
        let pointers = BTreeSet::from(["berth".to_owned()]);
        let of = |declared: Declared, pointers: &BTreeSet<String>| prove(&pages[0], &pages[1], declared, pointers).is_ok();
        assert!(of(Declared { fields: FIELDS, ..Declared::default() }, &pointers));
        assert!(!of(Declared::default(), &pointers));
        assert!(!of(Declared { fields: FIELDS, ..Declared::default() }, &BTreeSet::new()));
        assert!(!of(Declared { fields: FIELDS, lineage: true, ..Declared::default() }, &pointers));
        let moves = [("a.md".to_owned(), "b.md".to_owned())];
        assert!(!of(Declared { fields: FIELDS, moves: &moves, ..Declared::default() }, &pointers));
    }
}
