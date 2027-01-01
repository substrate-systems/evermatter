//! The page of a conversation's recap: the new one, and the one that a later recap of the conversation rewrites.
//!
//! Python's writer gives the same bytes (`add._render_source`, `episode_memory._revised_text`).

use super::sensitivity::Classes;
use super::Body;
use crate::derive::unicode::strip;
use crate::derive::value::{load, Loaded, V};
use crate::derive::{parse, pyjson, work};
use crate::json::J;

/// The heading over the captured text (`source_coverage.CAPTURE_HEADING`).
const CAPTURE: &str = "## Capture";
/// The field that new fields follow.
const DIGEST: &str = "episode_digest";
/// The pages that were written from the source.
const INGESTED: &str = "ingested_into";

/// The words of one recap as its page holds them.
pub struct Shown<'a> {
    pub title: &'a str,
    pub summary: &'a str,
    pub digest: &'a str,
    pub client: Option<&'a str>,
    pub body: &'a str,
}

/// What only a new page says of itself.
pub struct Filed<'a> {
    /// The header field that holds the page's id, and the id.
    pub id: (&'a str, &'a str),
    /// The kind of source (`source_taxonomy.EPISODE_KIND`).
    pub kind: &'a str,
    pub key: &'a str,
    /// The time to the second, such as `2026-03-10T09:00:21Z`.
    pub captured: &'a str,
    pub classes: Classes<'a>,
}

impl Shown<'_> {
    pub fn filed(&self, page: &Filed) -> Option<Body> {
        let field = |name: &str, text: &str| Some(format!("{name}: {}", scalar(text)?));
        let mut lines = vec![
            "type: source".to_owned(),
            format!("{}: {}", page.id.0, page.id.1),
            field("title", self.title)?,
            format!("source_type: {}", page.kind),
            format!("captured: {}", page.captured),
            field("summary", self.summary)?,
            field("episode", page.key)?,
            field(DIGEST, self.digest)?,
        ];
        if let Some(client) = self.client {
            lines.push(field("client", client)?);
        }
        lines.extend(page.classes.line()?);
        lines.extend(["tags: []".to_owned(), format!("{INGESTED}: []")]);
        Some(self.document(&lines.join("\n")))
    }

    /// The page `stored` with this recap, stamped `updated`, and every other field as it stands. `forgets` empties the
    /// list of the pages that were written from the earlier recap. None for a page in another form than the writer's.
    pub fn revised(&self, stored: &str, updated: &str, forgets: bool) -> Option<Body> {
        let (before, _) = parse::strict_fields(stored).ok()??;
        let header = parse::split(stored).header?;
        if stored.contains('\r') || !stored.starts_with(&format!("---\n{header}\n---\n")) {
            return None;
        }
        let forgets = forgets && before.get(INGESTED).is_some_and(V::truthy);
        let text = |text| Some(V::str(text));
        let changes = [
            ("title", text(self.title)),
            ("updated", text(updated)),
            ("summary", text(self.summary)),
            (DIGEST, text(self.digest)),
            ("client", self.client.map(V::str)),
        ];
        let mut changes = Vec::from(changes);
        if forgets {
            changes.push((INGESTED, Some(V::Seq(Vec::new()))));
        }
        let mut fields = fields(header)?;
        let mut added = Vec::new();
        for (name, value) in &changes {
            let line = match value {
                Some(V::Str(text)) => Some(format!("{name}: {}", scalar(text)?)),
                Some(_) => Some(format!("{name}: []")),
                None => None,
            };
            match (fields.iter().position(|(held, _)| held == name), line) {
                (Some(at), Some(line)) => fields[at].1 = line,
                (Some(at), None) => drop(fields.remove(at)),
                (None, Some(line)) => added.push((*name, line)),
                (None, None) => {}
            }
        }
        // Python adds them from the last one to the first, each right below the digest.
        added.sort_by(|(_, one), (_, two)| one.cmp(two));
        let below = fields.iter().position(|(name, _)| *name == DIGEST)? + 1;
        fields.splice(below..below, added);
        let lines: Vec<String> = fields.into_iter().map(|(_, line)| line).collect();
        let made = self.document(&lines.join("\n"));

        // The new header has to say the changes and nothing else.
        let (after, _) = parse::strict_fields(std::str::from_utf8(made.bytes()).ok()?).ok()??;
        let others = |fields: &V| match fields {
            V::Map(fields) => fields
                .iter()
                .filter(|(name, _)| !changes.iter().any(|(changed, _)| name.as_str() == Some(changed)))
                .cloned()
                .collect::<Vec<_>>(),
            _ => Vec::new(),
        };
        let is_exact = others(&before) == others(&after)
            && changes.iter().all(|(name, value)| after.get(name) == value.as_ref());
        is_exact.then_some(made)
    }

    fn document(&self, header: &str) -> Body {
        let Shown { title, body, .. } = self;
        Body(format!("---\n{header}\n---\n\n# {title}\n\n{CAPTURE}\n\n{body}\n").into_bytes())
    }
}

/// The fields of a header, each with its lines. None for a line that belongs to no field.
fn fields(header: &str) -> Option<Vec<(&str, String)>> {
    let mut fields: Vec<(&str, String)> = Vec::new();
    for line in header.split('\n') {
        if line.starts_with([' ', '-']) {
            let (_, lines) = fields.last_mut()?;
            work::add(line.len());
            lines.push('\n');
            lines.push_str(line);
        } else {
            let (name, _) = line.split_once(':').filter(|(name, _)| !name.starts_with('#'))?;
            fields.push((name, line.to_owned()));
        }
    }
    Some(fields)
}

/// The recap's own text in a page: what stands below its heading, without the last line feed.
pub fn captured(body: &str) -> Option<&str> {
    let (_, text) = body.split_once(&format!("\n{CAPTURE}\n\n"))?;
    Some(text.strip_suffix('\n').unwrap_or(text))
}

/// Whether no writer here puts the character into a header, not in quotes either. YAML refuses some of them as they
/// stand, and Python answers for a text with any.
pub fn is_unwritable(c: char) -> bool {
    matches!(c, '\u{7f}'..='\u{9f}' | '\u{2028}' | '\u{2029}' | '\u{feff}' | '\u{fffe}' | '\u{ffff}')
}

/// Whether YAML reads the text back as itself. None for one that this engine's reader does not settle.
///
/// Python reads a text with a tab by a parser of its own, for which no plain text goes on behind one. A text that starts
/// with the mark of a tag, an anchor or an alias never reads back whole.
fn reads_back(text: &str) -> Option<bool> {
    Some(
        !text.starts_with(['!', '&', '*'])
            && !text.contains('\t')
            && matches!(load(text).ok()?, Loaded::Value { value: V::Str(read), .. } if read == text),
    )
}

/// `vault.yaml_text`: a value of a line of its own, such as a path. Quotes stand only where YAML needs them there, so a comma
/// or a bracket in it asks for none.
pub fn block(text: &str) -> Option<String> {
    if !text.contains(is_unwritable) && reads_back(text)? { Some(text.to_owned()) } else { scalar(text) }
}

/// `vault.yaml_scalar`: the text as it stands where YAML reads it back as itself, and in quotes otherwise.
///
/// None for a text with a character that no header holds: `dumps` would write it as it is.
pub fn scalar(text: &str) -> Option<String> {
    if text.contains(is_unwritable) {
        return None;
    }
    let is_plain = strip(text) == text
        && !text.contains([':', '#', '[', ']', '{', '}', ',', '\n', '\r'])
        && reads_back(text)?;
    Some(if is_plain { text.to_owned() } else { pyjson::dumps(&J::str(text), pyjson::UNICODE) })
}

#[cfg(test)]
mod tests {
    use super::*;

    const SHOWN: Shown = Shown {
        title: "Rope: store",
        summary: "true",
        digest: "00ff",
        client: Some("web"),
        body: "### Open\n\n- a",
    };

    fn page(fields: &str) -> String {
        let header = format!("---\ntype: source\ntitle: Old rope log\nepisode_digest: 11\n{fields}\n---\n\n");
        format!("{header}# Old rope log\n\n{CAPTURE}\n\n### Open\n\n- b\n")
    }

    fn revised(shown: &Shown, old: &str, forgets: bool) -> Option<String> {
        let made = shown.revised(old, "2026-03-10T09:00:17Z", forgets)?;
        Some(String::from_utf8(made.bytes().to_vec()).unwrap())
    }

    /// A field of the owner that a revision lost would be gone from the page, and only its history would still have it.
    #[test]
    fn a_revision_changes_the_recaps_own_fields_and_keeps_the_others() {
        let new = "title: \"Rope: store\"\nepisode_digest: 00ff\nclient: web\nsummary: \"true\"\n\
                   updated: \"2026-03-10T09:00:17Z\"\n";
        let body = "---\n\n# Rope: store\n\n## Capture\n\n### Open\n\n- a\n";
        let old = page("ingested_into:\n- '[[A]]'\nmine:\n  kept: 1  # so");
        let kept = "ingested_into:\n- '[[A]]'\nmine:\n  kept: 1  # so\n";
        assert_eq!(revised(&SHOWN, &old, false).unwrap(), format!("---\ntype: source\n{new}{kept}{body}"));
        let emptied = "ingested_into: []\nmine:\n  kept: 1  # so\n";
        assert_eq!(revised(&SHOWN, &old, true).unwrap(), format!("---\ntype: source\n{new}{emptied}{body}"));
        let silent = Shown { client: None, ..SHOWN };
        let made = revised(&silent, &page("client: web"), false).unwrap();
        assert!(!made.contains("client"), "{made}");
    }

    /// Catches a text that Python writes in quotes and this engine without them, and the reverse.
    #[test]
    fn a_text_stands_without_quotes_only_where_python_leaves_them_out() {
        for plain in ["Rope store", "a-b", "a & b!", "2026-10-24 so", "?a", "1.2.3", "Hafen – Süd"] {
            assert_eq!(scalar(plain).as_deref(), Some(plain));
        }
        for quoted in [
            "Rope\tstore", "\tRope", "true", "7", "2026-10-24", "2026-02-30", "0b_", "!", "!!int ", "!!int x", "!local x", "&a b", "*a",
            " a", "a: b", "- a", "",
        ] {
            let written = pyjson::dumps(&J::str(quoted), pyjson::UNICODE);
            assert_eq!(scalar(quoted), Some(written), "{quoted:?}");
        }
    }

    /// The path of a file stands in the header of its page. Without quotes YAML reads ` #` as a comment and `: ` as a mapping.
    #[test]
    fn a_path_stands_in_quotes_only_where_yaml_reads_another_one() {
        for plain in ["Kept/buoys.csv", "Kept/a, b [1].csv", "Kept/a#1.csv", "Kept/10:30.csv"] {
            assert_eq!(block(plain).as_deref(), Some(plain));
        }
        for quoted in ["Kept/a #1.csv", "Kept/a: b.csv", "[Kept]/a.csv", "*/a.csv", "7", ""] {
            assert_eq!(block(quoted), Some(format!("\"{quoted}\"")));
        }
        assert_eq!(block("Kept/a\u{85}b.csv"), None);
    }

    #[test]
    fn a_page_in_another_form_is_not_revised() {
        for other in ["# a comment", "title: Said twice", "", "client: >\n\n  web"] {
            assert_eq!(revised(&SHOWN, &page(other), false), None, "{other}");
        }
        assert_eq!(revised(&SHOWN, &page("mine: 1").replace('\n', "\r\n"), false), None);
        assert_eq!(revised(&SHOWN, &page("mine: 1").replace(DIGEST, "digest"), false), None);
    }

    /// A colon puts a text in quotes before YAML reads it, so such a character went into the header as it was.
    #[test]
    fn a_text_with_a_character_that_no_header_holds_is_not_written() {
        for odd in ['\u{7f}', '\u{80}', '\u{85}', '\u{9f}', '\u{2028}', '\u{2029}', '\u{feff}', '\u{fffe}', '\u{ffff}'] {
            for text in [format!("rope{odd}store"), format!("rope:{odd}store"), format!("{odd}rope"), format!("rope{odd}")] {
                assert_eq!(scalar(&text), None, "{text:?}");
            }
        }
        for (kept, written) in [("rope\u{a0}store", "rope\u{a0}store"), ("rope:\u{a0}store", "\"rope:\u{a0}store\"")] {
            assert_eq!(scalar(kept).as_deref(), Some(written));
        }
    }
}
