//! The candidates of `epistemic_graph.suggest_relations` that a text and a header give. Python's makers swallow their
//! own errors and give no candidate then. Here each such error refuses, so that no list is shorter than Python's.

use std::collections::HashSet;

use serde_json::{Map, Value};

use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::search::links::{Found, Links};
use crate::search::pages::dated;
use crate::search::query::space;
use crate::search::words;
use crate::shown;

/// One proposed relation. `relation` is None for the plain link, whose key no reply of this operation shows.
#[derive(Clone, Debug, PartialEq)]
pub struct Candidate {
    pub from: String,
    pub to: String,
    pub relation: Option<String>,
    pub method: &'static str,
    pub evidence: J,
    /// Every other page that the evidence names.
    pub named: Vec<String>,
}

pub const WIKILINK: &str = "wikilink";
pub const FRONTMATTER_SOURCES: &str = "frontmatter_sources";

/// `_dedupe_candidates`, and the cut to `limit`: the first of the candidates that agree in from, to, relation and method.
pub fn first_of_each(candidates: Vec<Candidate>, limit: i64) -> Vec<Candidate> {
    let mut seen = HashSet::new();
    let fresh = |held: &Candidate| seen.insert((held.from.clone(), held.to.clone(), held.relation.clone(), held.method));
    candidates.into_iter().filter(fresh).take(usize::try_from(limit).unwrap_or(0)).collect()
}

/// A link of a body, as written and with the page that it names.
struct Linked {
    target: String,
    to: String,
}

/// The links of `body` outside code that name one page, in their order (`vault.find_body_wikilinks`, `normalize_wikilink`).
fn linked(links: &Links, body: &str) -> Result<Vec<Linked>, Reason> {
    let mut found = Vec::new();
    for (start, end) in shown::links_outside_code(body) {
        if links.reader.control.late() {
            return Err(links.reader.control.refusal(Reason::Deadline));
        }
        let link = &body[start + 2..end - 2];
        // Python blanks the code inside a link before it reads the target.
        if link.contains('`') || !words::portable(link) {
            return Err(Reason::PageUnported);
        }
        let target = link.split('|').next().unwrap_or_default().trim_matches(space);
        if let Some(to) = named(links, target.split('#').next().unwrap_or_default())? {
            found.push(Linked { target: target.to_owned(), to });
        }
    }
    Ok(found)
}

/// The path of the one page that the page part of a link names, as `_page_rel` writes it.
pub fn named(links: &Links, page: &str) -> Result<Option<String>, Reason> {
    let page = page.trim_matches(space);
    let path = match links.resolve(page)? {
        Found::One(page) => page.path,
        Found::Nothing => return Ok(None),
        // A name with a slash that no page has: a row of a collection may have left it.
        Found::Unsure(pages) => {
            let key = page.strip_suffix(".md").unwrap_or(page).trim_matches(space).trim_matches('/');
            return if pages.is_empty() && !links.retired(key)? { Ok(None) } else { Err(Reason::PageUnported) };
        }
    };
    // Python writes the path again from the name without its ending. A page of another folder, and one whose name holds
    // the ending twice, it writes as another page.
    let state = links.reader.state;
    let stem = path.strip_suffix(".md").ok_or(Reason::PageUnported)?;
    let kept = path.starts_with(&state.vault.managed_prefix) && !stem.to_ascii_lowercase().ends_with(".md");
    if kept && read::served_path(&path, state) { Ok(Some(path)) } else { Err(Reason::PageUnported) }
}

/// `_draft_wikilink_candidates`, and `_wikilink_candidates` of a page, whose evidence names the page too.
pub fn of_links(links: &Links, from: &str, stored: bool, body: &str) -> Result<Vec<Candidate>, Reason> {
    let candidate = |Linked { target, to }| {
        let page = stored.then(|| ("source_path", J::str(from)));
        let evidence = J::obj(page.into_iter().chain([("target", J::Str(target))]));
        Candidate { from: from.to_owned(), to, relation: None, method: WIKILINK, evidence, named: Vec::new() }
    };
    Ok(linked(links, body)?.into_iter().map(candidate).collect())
}

/// `_frontmatter_source_candidates`: the pages that `field` of the header names, which state `relation`.
pub fn of_header(links: &Links, from: &str, header: &Map<String, Value>, field: &str, relation: &str) -> Result<Vec<Candidate>, Reason> {
    let mut entries = Vec::new();
    if let Some(value) = header.get(field) {
        entries_of(value, &mut entries)?;
    }
    let candidate = |to| Candidate {
        from: from.to_owned(),
        to,
        relation: Some(relation.to_owned()),
        method: FRONTMATTER_SOURCES,
        evidence: J::obj([("source_path", J::str(from)), ("field", J::str(field))]),
        named: Vec::new(),
    };
    entries.iter().map(|entry| header_path(links, entry).map(candidate)).collect()
}

/// An entry of a header's field.
#[derive(Debug, PartialEq)]
enum Entry {
    /// The page part of a link.
    Link(String),
    /// A text without a link.
    Plain(String),
}

/// `_frontmatter_field_links`.
fn entries_of(value: &Value, found: &mut Vec<Entry>) -> Result<(), Reason> {
    match value {
        // The store keeps an unquoted day as text, which names no page in Python.
        Value::String(text) if dated(text) => Err(Reason::PageUnported),
        Value::String(text) => {
            let before = found.len();
            let mut any = false;
            for target in header_links(text) {
                any = true;
                if !target.trim_matches(space).is_empty() {
                    found.push(Entry::Link(target.split('#').next().unwrap_or_default().trim_matches(space).to_owned()));
                }
            }
            let plain = text.trim_matches(space);
            if !any && before == found.len() && !plain.is_empty() {
                found.push(Entry::Plain(plain.to_owned()));
            }
            Ok(())
        }
        Value::Array(items) => items.iter().try_for_each(|item| entries_of(item, found)),
        // The store sorts the keys of a mapping, and Python reads its values as the page writes them.
        Value::Object(entries) if entries.len() > 1 => Err(Reason::PageUnported),
        Value::Object(entries) => entries.values().try_for_each(|item| entries_of(item, found)),
        Value::Null | Value::Bool(_) | Value::Number(_) => Ok(()),
    }
}

/// The targets of the links in a header's text (`vault.iter_wikilinks` with `_FRONTMATTER_WIKILINK`).
fn header_links(text: &str) -> Vec<&str> {
    let mut found = Vec::new();
    let mut rest = text;
    while let Some(open) = rest.find("[[") {
        let inner = &rest[open + 2..];
        let end = inner.find(['|', ']', '\n']).unwrap_or(inner.len());
        let closed = match inner[end..].strip_prefix('|') {
            // An alias is one letter at least.
            Some(alias) => alias.find([']', '\n']).filter(|at| *at > 0).map(|at| end + 1 + at),
            None => Some(end),
        };
        match closed.filter(|at| end > 0 && inner[*at..].starts_with("]]")) {
            Some(at) => {
                found.push(&inner[..end]);
                rest = &inner[at + 2..];
            }
            None => rest = &rest[open + 1..],
        }
    }
    found
}

/// `frontmatter_link_path`: the page that a link reaches, or the path that the entry writes.
fn header_path(links: &Links, entry: &Entry) -> Result<String, Reason> {
    let (Entry::Link(written) | Entry::Plain(written)) = entry;
    if let Entry::Link(target) = entry {
        if !target.is_empty() && !target.ends_with('/') {
            if let Some(path) = named(links, target)? {
                return Ok(path);
            }
        }
    }
    let state = links.reader.state;
    // `_with_md` drops the marks of a link from a path too.
    let marked = written.starts_with("[[") && written.ends_with("]]");
    let page = written.split(['|', '#']).next().unwrap_or_default().trim_matches(space).trim_matches('/');
    if marked || page.is_empty() {
        return Err(Reason::PageUnported);
    }
    let prefix = state.vault.managed_prefix.as_str();
    let placed = if page.contains('/') && !page.starts_with(prefix) { format!("{prefix}{page}") } else { page.to_owned() };
    let ending = placed.get(placed.len().saturating_sub(3)..).is_some_and(|ending| ending.eq_ignore_ascii_case(".md"));
    let path = if ending { placed } else { placed + ".md" };
    // The reply names the page, and a page that the store does not hold has no release that the door could decide.
    if links.reader.stored(&path)? && read::served_path(&path, state) { Ok(path) } else { Err(Reason::PageUnported) }
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn candidate(to: &str, relation: Option<&str>, method: &'static str, at: i64) -> Candidate {
        let relation = relation.map(str::to_owned);
        Candidate { from: "a.md".into(), to: to.into(), relation, method, evidence: J::Int(at), named: Vec::new() }
    }

    #[test]
    fn an_entry_of_a_header_is_a_link_or_a_path() {
        let read = |value: Value| {
            let mut found = Vec::new();
            entries_of(&value, &mut found).map(|()| found)
        };
        let link = |text: &str| Entry::Link(text.to_owned());
        let cases = [
            (json!("[[Rope walk#Hemp|the walk]] and [[Awl]]"), vec![link("Rope walk"), link("Awl")]),
            (json!([" Rope walk ", ["Awl"], null, 3, {"a": "[[Tar]]"}]), vec![
                Entry::Plain("Rope walk".into()), Entry::Plain("Awl".into()), link("Tar"),
            ]),
            (json!("[[]] [[|x]]"), vec![Entry::Plain("[[]] [[|x]]".into())]),
            (json!("[[a|]] [[b]"), vec![Entry::Plain("[[a|]] [[b]".into())]),
            (json!("[[ ]]"), vec![]), (json!(""), vec![]), (json!({}), vec![]),
        ];
        for (value, entries) in cases {
            assert_eq!(read(value.clone()), Ok(entries), "{value}");
        }
        for value in [json!("2026-01-02"), json!({"a": "x", "b": "y"})] {
            assert_eq!(read(value), Err(Reason::PageUnported));
        }
    }

    /// The same pair stays with two methods and with two relations. The limit counts what is left.
    #[test]
    fn a_candidate_counts_once_for_its_pages_relation_and_method() {
        let all = [
            candidate("b.md", None, "one", 0), candidate("b.md", None, "one", 1), candidate("b.md", None, "two", 2),
            candidate("b.md", Some("r"), "one", 3), candidate("c.md", None, "one", 4),
        ];
        let kept = |limit| first_of_each(all.to_vec(), limit).into_iter().map(|held| held.evidence).collect::<Vec<_>>();
        assert_eq!(kept(50), [0, 2, 3, 4].map(J::Int));
        assert_eq!(kept(2), [0, 2].map(J::Int));
        assert_eq!((kept(0), kept(-1)), (vec![], vec![]));
    }
}
