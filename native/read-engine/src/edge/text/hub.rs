//! The page of a new Entity.
//!
//! Python's writer gives the same bytes (`link._render_entity`).

use super::note::list;
use super::recap::scalar;
use super::Body;
use crate::derive::unicode::strip;

/// One field of the header that the type allows.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Value {
    /// Python writes such a value without quotes, whatever is in it.
    Text(String),
    List(Vec<String>),
}

/// The words of a new Entity as its page holds them.
pub struct Hub<'a> {
    /// The header field that holds the page's id, and the id.
    pub id: (&'a str, &'a str),
    pub kind: &'a str,
    pub name: &'a str,
    /// The time to the second, such as `2026-03-10T09:00:21Z`.
    pub made: &'a str,
    pub aliases: &'a [String],
    /// The fields of the type, in its own order, and then its facets.
    pub fields: &'a [(String, Value)],
    pub tags: &'a [String],
    /// With line feeds only.
    pub summary: &'a str,
    pub why: Option<&'a str>,
    /// The text of a link to each page that the Entity only mentions.
    pub mentions: &'a [String],
    /// The key of each relation, with the text of the link to its page.
    pub relations: &'a [(String, String)],
}

impl Hub<'_> {
    /// None for a value of which nobody can say how a header spells it.
    pub fn page(&self) -> Option<Body> {
        let mut lines = vec![
            "---".to_owned(),
            "type: entity".to_owned(),
            format!("{}: {}", self.id.0, self.id.1),
            format!("title: {}", scalar(self.name)?),
            format!("entity_type: {}", self.kind),
            "status: active".to_owned(),
            format!("created: {}", self.made),
            format!("updated: {}", self.made),
        ];
        if !self.aliases.is_empty() {
            lines.push(list("aliases", self.aliases)?);
        }
        for (field, value) in self.fields {
            lines.push(match value {
                Value::Text(text) => format!("{field}: {text}"),
                Value::List(items) => list(field, items)?,
            });
        }
        lines.push(list("tags", self.tags)?);
        lines.extend(["---".to_owned(), String::new(), format!("# {}", self.name)]);
        let mut section = |heading: &str, text: String| {
            lines.extend([String::new(), format!("## {heading}"), String::new(), text]);
        };
        section("Summary", strip(self.summary).to_owned());
        if let Some(why) = self.why.map(strip).filter(|why| !why.is_empty()) {
            section("Why in the KB", why.to_owned());
        }
        if !self.mentions.is_empty() {
            section("See also", self.mentions.iter().map(|page| format!("- [[{page}]]")).collect::<Vec<_>>().join("\n"));
        }
        if !self.relations.is_empty() {
            let rows = self.relations.iter().map(|(relation, page)| format!("- {relation} [[{page}]]"));
            section("Relations", rows.collect::<Vec<_>>().join("\n"));
        }
        lines.push(String::new());
        Some(Body(lines.join("\n").into_bytes()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hub<'a>() -> Hub<'a> {
        Hub {
            id: ("evermatter_id", "0a"),
            kind: "library",
            name: "Tide: table",
            made: "2026-03-10T09:00:21Z",
            aliases: &[],
            fields: &[],
            tags: &[],
            summary: "\nCounts tides.\n",
            why: None,
            mentions: &[],
            relations: &[],
        }
    }

    fn text(hub: &Hub) -> String {
        String::from_utf8(hub.page().unwrap().bytes().to_vec()).unwrap()
    }

    #[test]
    fn a_page_without_more_has_its_summary_alone() {
        let shown = "---\ntype: entity\nevermatter_id: 0a\ntitle: 'Tide: table'\nentity_type: library\nstatus: active\n\
                     created: 2026-03-10T09:00:21Z\nupdated: 2026-03-10T09:00:21Z\ntags: []\n---\n\n# Tide: table\n\n\
                     ## Summary\n\nCounts tides.\n";
        assert_eq!(text(&hub()).replace("\"Tide: table\"", "'Tide: table'"), shown);
        assert_eq!(text(&Hub { why: Some(" \n"), ..hub() }), text(&hub()), "blank words make no section");
    }

    #[test]
    fn each_part_has_its_place() {
        let text = text(&Hub {
            aliases: &["Ebb list".to_owned()],
            fields: &[
                ("language".to_owned(), Value::Text("Rust".to_owned())),
                ("used_in".to_owned(), Value::List(vec!["harbor".to_owned(), "2026-03-10".to_owned()])),
            ],
            tags: &["tide".to_owned()],
            why: Some("It is asked for."),
            mentions: &["Pier".to_owned()],
            relations: &[("part_of".to_owned(), "Quay".to_owned())],
            ..hub()
        });
        let order = ["\naliases: [Ebb list]\nlanguage: Rust\nused_in: [harbor, ", "2026-03-10", "]\ntags: [tide]\n---\n",
                     "\n\n## Why in the KB\n\nIt is asked for.\n\n## See also\n\n- [[Pier]]\n\n## Relations\n\n- part_of [[Quay]]\n"];
        let mut from = 0;
        for part in order {
            from += text[from..].find(part).unwrap_or_else(|| panic!("{part} is not in\n{text}")) + part.len();
        }
        assert_eq!(from, text.len());
    }
}
