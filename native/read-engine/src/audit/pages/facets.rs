//! `audit._check_entity_facets`: a claim that stands as a plain list item in a facet of an entity page, where nothing
//! can address it.

use serde::Deserialize;

use crate::derive::markdown::{self, Kind};
use crate::derive::text::{is_line_end, lines, masked_links};
use crate::derive::unicode::{is_alnum, is_space, require_assigned, strip, Version};
use crate::derive::units::{category_key, compact_line, is_task_mark, registry_label, scan};
use crate::protocol::Reason;

use super::super::corpus::{Corpus, Page};
use super::super::dates::typed;
use super::super::fields::{self, quoted};
use super::super::finding::Finding;

pub const CATEGORY: &str = "entity_facet_unaddressed";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The file of the registry that names the types.
    sources: Vec<fields::Source>,
    /// The page types that are entities.
    entities: Vec<String>,
    /// The folded heading whose items the check leaves alone.
    apart: String,
    unicode: Version,
    /// What a compact unit is called, and how many categories a unit may have.
    compact_kind: String,
    max_categories: usize,
}

/// `semantic_units.ClaimItem`: a top-level bullet item by its first line. Places are in characters.
#[derive(Debug, PartialEq)]
struct Item {
    start: usize,
    end: usize,
    line: usize,
    text: String,
    heading: Option<String>,
    wraps: bool,
}

pub fn check(corpus: &Corpus, rules: &super::Rules, own: &Rules) -> Result<Vec<Finding>, Reason> {
    fields::held(&own.sources, corpus)?;
    let mut found = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        if !typed(page.front.get("type"), &own.entities)? {
            continue;
        }
        if !corpus.single_ends(&page.path)? || page.body.contains('\r') {
            return Err(Reason::PageUnported);
        }
        let units = rules.units(corpus, page)?;
        own.claims(page, &units, &mut found)?;
    }
    Ok(found)
}

impl Rules {
    /// `audit.entity_facet_claims`, with `semantic_units.claim_targets` for the items that convert in place.
    fn claims(&self, page: &Page, units: &[(usize, usize)], found: &mut Vec<Finding>) -> Result<(), Reason> {
        let body = &page.body;
        require_assigned(self.unicode, body).map_err(|_| Reason::PageUnported)?;
        let items = items(body);
        if items.is_empty() {
            return Ok(());
        }
        // The lines that hold a relation, or stand where one should.
        let starts: Vec<usize> = lines(body).iter().map(|line| line.start).collect();
        let relations = scan(body, &self.compact_kind, self.max_categories).map_err(|_| Reason::PageUnported)?.notes;
        let relations: Vec<usize> = relations.iter().filter_map(|note| starts.get(note.line - 1).copied()).collect();
        for item in items {
            let heading = item.heading.as_deref().unwrap_or_default();
            let Some(category) = heading_category(heading) else { continue };
            if units.iter().any(|&(start, end)| start <= item.start && item.start < end) {
                continue;
            }
            let at = relations.partition_point(|&start| start < item.start);
            let relation = relations.get(at).is_some_and(|&start| start <= item.end);
            if relation || !item.converts() || registry_label(heading) == self.apart {
                continue;
            }
            found.push(Finding {
                category: CATEGORY,
                severity: "warn",
                path: page.path.clone(),
                detail: format!(
                    "facet {} holds an unaddressed claim at line {}: {}",
                    quoted(heading)?,
                    item.line,
                    quoted(&item.text)?
                ),
                proposed_fix: Some(format!(
                    "convert the item in place to a compact unit - [{category}] ... ^<anchor>; \
                     a reviewed maintenance plan applies it"
                )),
                ..Finding::default()
            });
        }
        Ok(())
    }
}

impl Item {
    /// Whether the item says something in one line that is no task and no field of another tool.
    fn converts(&self) -> bool {
        let mut rest: Vec<char> = self.text.chars().collect();
        for link in masked_links(&rest) {
            rest[link.span.0..link.span.1].fill(' ');
        }
        let task = || compact_line(&format!("- {}", self.text)).is_some_and(|(label, _)| is_task_mark(strip(label)));
        !self.wraps && rest.into_iter().any(is_alnum) && !self.text.contains("::") && !task()
    }
}

/// `semantic_units.heading_category`; None where Python raises.
fn heading_category(title: &str) -> Option<String> {
    let mut plain = String::with_capacity(title.len());
    let mut cut = false;
    for c in title.chars() {
        let kept = is_alnum(c) || c == '_' || c == '-' || is_space(c);
        match (kept, cut) {
            (true, _) => plain.push(c),
            (false, false) => plain.push(' '),
            (false, true) => {}
        }
        cut = !kept;
    }
    category_key(&plain)
}

/// `semantic_units.claim_items` of a text whose lines end at a line feed alone.
fn items(text: &str) -> Vec<Item> {
    let letters: Vec<char> = text.chars().collect();
    let mut bounds = Vec::new();
    let mut start = 0;
    for line in letters.split(|&c| c == '\n') {
        bounds.push((start, start + line.len()));
        start += line.len() + 1;
    }
    let tokens = markdown::blocks(&letters, false).tokens;
    let mut items = Vec::new();
    let mut heading = None;
    for (at, token) in tokens.iter().enumerate() {
        let Some((first, last)) = token.map else { continue };
        // A heading that is underlined takes two lines, and opens no section.
        if token.kind == Kind::HeadingOpen && token.level == 0 && last - first == 1 {
            match token.depth {
                1 => heading = None,
                2 => heading = tokens.get(at + 1).map(|inline| inline.content.iter().collect()),
                _ => {}
            }
        }
        if token.kind != Kind::ItemOpen || token.level != 1 {
            continue;
        }
        let Some(&(start, end)) = bounds.get(first) else { continue };
        let line = &letters[start..end];
        let marked = &line[line.iter().take_while(|&&c| c == ' ').count()..];
        // The items of a numbered list start with a digit.
        if !matches!(marked.first(), Some('-' | '*' | '+')) {
            continue;
        }
        let lead = tokens.get(at + 1);
        let one_line = lead.is_some_and(|lead| lead.kind == Kind::ParagraphOpen && lead.map == Some((first, first + 1)));
        let text: String = marked[1..].iter().collect();
        items.push(Item {
            start,
            end,
            line: first + 1,
            text: strip(&text).to_owned(),
            heading: heading.clone(),
            wraps: !one_line || line.iter().any(|&c| is_line_end(c)),
        });
    }
    items
}

#[cfg(test)]
mod tests {
    use super::*;

    fn told(text: &str) -> Vec<(usize, String, Option<String>, bool)> {
        items(text).into_iter().map(|item| (item.line, item.text, item.heading, item.wraps)).collect()
    }

    /// Catches an item below another one, in a quote or in a fence, one of a numbered list, and a section that a heading
    /// with a line below it opens.
    #[test]
    fn an_item_is_a_bullet_of_its_own_below_the_last_heading() {
        let text = "- a\n\n## Tools\n\n- b\n  - c\n1. d\n\n> - e\n\n```\n- f\n```\n\nWoods\n---\n\n* g\n  h\n\n# Top\n\n+ i\n\n##\n\n- j\u{2028}k\n-\n";
        let line = |line: usize, text: &str, heading: Option<&str>, wraps| (line, text.to_owned(), heading.map(str::to_owned), wraps);
        assert_eq!(told(text), [
            line(1, "a", None, false), line(5, "b", Some("Tools"), false), line(18, "g", Some("Tools"), true),
            line(23, "i", None, false), line(27, "j\u{2028}k", Some(""), true), line(28, "", Some(""), true),
        ]);
    }

    /// Catches a sign that the category keeps, and a heading without a letter that gives one.
    #[test]
    fn a_heading_gives_the_category_that_python_reads() {
        for (title, category) in [
            ("Open questions", Some("open_questions")), ("Tools & *woods*", Some("tools_woods")), ("Caf\u{e9} (old)", Some("caf\u{e9}_old")),
            ("Two--words", Some("two_words")), ("2026", None), ("", None), ("\u{1fab5}", None), ("\u{1fab5} Bench", Some("bench")),
        ] {
            assert_eq!(heading_category(title).as_deref(), category, "{title}");
        }
    }
}
