//! What a page claims, read from its structure (`context_pack._extract_claims`).

use std::collections::HashSet;

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;

use super::markdown::Span;
use super::provenance;

/// `context_pack`'s own bounds, and the headings that it takes for a claim.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    chars: usize,
    section_lines: usize,
    section_chars: usize,
    most_sections: usize,
    most_outline: usize,
    sections: HashSet<String>,
    /// The folders of the raw captures, whose text keeps the marks of its origin (`source_closure._eligible_path`).
    raw: Vec<String>,
}

impl Rules {
    /// The claims of a page. `below` is its path below the managed folder.
    pub fn claims(&self, below: &str, title: &str, page_type: Option<&str>, body: &str) -> Result<J, Reason> {
        let raw = self.raw.iter().any(|folder| below.starts_with(folder.as_str()));
        let prose = if raw { body.to_owned() } else { withheld(body, provenance::origins(body)?) };
        let lines = outside_fences(&prose);
        Ok(J::obj([
            ("title", J::str(title)),
            ("type", page_type.map_or(J::Null, J::str)),
            ("lede", J::Str(cap(&lede(&lines), self.chars))),
            ("sections", J::Arr(self.sections(&lines)?)),
            ("outline", J::Arr(self.outline(&lines))),
        ]))
    }

    /// `_sections`: the first lines below each heading that names a claim.
    fn sections(&self, lines: &[&str]) -> Result<Vec<J>, Reason> {
        let mut found = Vec::new();
        let mut at = 0;
        while at < lines.len() {
            let heading = heading(start(lines[at]), 2, 6).map(strip);
            at += 1;
            let Some(heading) = heading else { continue };
            let key = fold::lower(heading).ok_or(Reason::PageUnported)?;
            if !self.sections.contains(strip(strip(&key).trim_end_matches(':'))) {
                continue;
            }
            at += blank(&lines[at..]);
            let mut text = Vec::new();
            while at < lines.len() && text.len() < self.section_lines {
                let line = start(lines[at]);
                if line.is_empty() || heading_line(line) {
                    break;
                }
                text.push(item(line));
                at += 1;
            }
            let text = cap(&collapse(&text.join(" ")), self.section_chars);
            if !text.is_empty() {
                found.push(J::Str(format!("{heading}: {text}")));
            }
            if found.len() >= self.most_sections {
                break;
            }
        }
        Ok(found)
    }

    fn outline(&self, lines: &[&str]) -> Vec<J> {
        lines.iter().filter_map(|line| heading(start(line), 2, 2)).take(self.most_outline).map(|text| J::str(strip(text))).collect()
    }
}

/// `_lede`: the first paragraph, below the heading of the page.
fn lede(lines: &[&str]) -> String {
    let mut at = blank(lines);
    if lines.get(at).is_some_and(|line| heading(start(line), 1, 1).is_some()) {
        at += 1;
        at += blank(&lines[at..]);
    }
    let text: Vec<_> = lines[at..]
        .iter()
        .map(|line| start(line))
        .take_while(|line| !line.is_empty() && !heading_line(line) && heading(line, 1, 1).is_none())
        .map(item)
        .collect();
    collapse(&text.join(" "))
}

/// How many lines at the start have no text.
fn blank(lines: &[&str]) -> usize {
    lines.iter().take_while(|line| start(line).is_empty()).count()
}

fn start(line: &str) -> &str {
    line.trim_start_matches(fold::is_space)
}

fn strip(text: &str) -> &str {
    text.trim_matches(fold::is_space)
}

/// The text of a list item or of a quote, without its mark.
fn item(line: &str) -> &str {
    strip(line.trim_start_matches(['-', '*', '+', ' ']))
}

fn heading_line(line: &str) -> bool {
    heading(line, 2, 6).is_some()
}

/// The text of a heading of one of these levels: number signs, and white space after them.
fn heading(line: &str, least: usize, most: usize) -> Option<&str> {
    let text = line.trim_start_matches('#');
    let level = line.len() - text.len();
    ((least..=most).contains(&level) && text.starts_with(fold::is_space)).then(|| start(text))
}

fn collapse(text: &str) -> String {
    text.split(fold::is_space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")
}

/// `_cap`.
fn cap(text: &str, most: usize) -> String {
    let text = strip(text);
    if most == 0 {
        return String::new();
    }
    match text.char_indices().nth(most) {
        None => text.to_owned(),
        Some((end, _)) => format!("{}\u{2026}", text[..end].trim_end_matches(fold::is_space)),
    }
}

/// `_strip_fences`: the lines as `str.splitlines` cuts them, less each fence and what stands in it.
fn outside_fences(text: &str) -> Vec<&str> {
    let ends = |c: char| matches!(c, '\n' | '\u{b}' | '\u{c}' | '\r' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}');
    let mut fenced = false;
    let mut lines: Vec<&str> = text.split(ends).collect();
    if lines.last() == Some(&"") {
        lines.pop();
    }
    lines.retain(|line| {
        let fence = start(line).starts_with("```") || start(line).starts_with("~~~");
        fenced ^= fence;
        !fence && !fenced
    });
    lines
}

/// `provenance.remove_carriers`: the text without these marks. One alone on its line takes the line with it, and one
/// that stands between two empty lines takes one of them.
fn withheld(content: &str, spans: Vec<Span>) -> String {
    let mut text = content.to_owned();
    let blank = |text: &str| text.trim_matches([' ', '\t']).is_empty();
    // The place after this line's end, when nothing else stands on it.
    let rest = |text: &str, at: usize| {
        let after = at + (text[at..].len() - text[at..].trim_start_matches([' ', '\t']).len());
        match text[after..].chars().next() {
            None => Some(after),
            Some('\n') => Some(after + 1),
            Some(_) => None,
        }
    };
    for (mut start, mut end) in spans.into_iter().rev() {
        let line = text[..start].rfind('\n').map_or(0, |at| at + 1);
        if let Some(after) = rest(&text, end).filter(|_| blank(&text[line..start])) {
            (start, end) = (line, after);
            let following = if end < text.len() { rest(&text, end) } else { None };
            let above = start.checked_sub(1).map(|end| &text[text[..end].rfind('\n').map_or(0, |at| at + 1)..end]);
            if let Some(following) = following.filter(|_| above.is_some_and(blank)) {
                end = following;
            }
        }
        text.replace_range(start..end, "");
    }
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rules() -> Rules {
        Rules {
            chars: 12,
            section_lines: 2,
            section_chars: 20,
            most_sections: 2,
            most_outline: 2,
            sections: ["decision", "why"].map(str::to_owned).into(),
            raw: vec!["Sources/".to_owned()],
        }
    }

    fn told(body: &str) -> String {
        serde_json::to_string(&rules().claims("Shelf/a.md", "T", None, body).unwrap()).unwrap()
    }

    #[test]
    fn a_page_claims_its_first_paragraph_and_its_headline_sections() {
        let body = "\n# Rack\n\n- Oak  holds\n* the load well\n\n## Decision:\n\nUse oak\n+ and ash\nnot pine\n```\n## Why\n```\n### WHY\n\n## Last\nx\n## Third\n";
        let wanted = r###"{"title":"T","type":null,"lede":"Oak holds th…","sections":["Decision:: Use oak and ash"],"outline":["Decision:","Last"]}"###;
        assert_eq!(told(body), wanted);
        let wanted = "{\"title\":\"T\",\"type\":null,\"lede\":\"####### a #b\",\"sections\":[],\"outline\":[\"\"]}";
        assert_eq!(told("####### a\n#b\n## \n"), wanted);
    }

    /// The marks of an origin are no words of the page, and they leave no line behind.
    #[test]
    fn a_mark_of_an_origin_leaves_the_text_as_its_author_wrote_it() {
        let cut = |text: &str| withheld(text, provenance::origins(text).unwrap());
        assert_eq!(cut("a\n\n<!-- exomem-origin x -->\n\nb"), "a\n\nb");
        assert_eq!(cut("a\n  <!-- exomem-origin x -->  \nb"), "a\nb");
        assert_eq!(cut("a <!-- exomem-origin x --> b\n<!-- exomem-origin y\nz -->"), "a  b\n");
    }
}
