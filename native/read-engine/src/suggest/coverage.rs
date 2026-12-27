//! What an agent needs to know of a captured Source before it compiles it (`source_coverage.py`).

use std::collections::HashSet;

use serde::Deserialize;

use crate::json::J;
use crate::protocol::Reason;
use crate::search::query::space;
use crate::yaml::Y;

/// The marks that open and close the fence around an imported text (`source_coverage._FENCES`).
const FENCES: [&str; 2] = ["```", "~~~"];
/// The line ends of Python's `str.splitlines`.
const LINE_ENDS: [char; 10] =
    ['\n', '\r', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}', '\u{2029}'];

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    title_chars: usize,
    pub(crate) field_chars: usize,
    /// How much of a Source is read for its excerpt.
    scan_chars: usize,
    /// The heading above the captured text.
    capture: String,
    sources_listed: usize,
    path_chars: usize,
}

/// One Source page, as `describe` reads it.
pub struct Source<'a> {
    pub path: &'a str,
    pub title: &'a str,
    pub front: &'a Y,
    pub body: &'a str,
}

impl Config {
    /// `describe`: the title, the way to the whole Source, its opening within `most` characters and its recorded facts.
    pub fn describe(&self, source: &Source, most: Option<usize>) -> Result<Described, Reason> {
        let mut shown = vec![
            ("title".to_owned(), J::Str(clip(source.title, self.title_chars))),
            ("semantic_compilation".to_owned(), self.guidance(&[source.path])),
        ];
        let opening = most.filter(|most| *most > 0).map_or_else(String::new, |most| self.excerpt(source.body, most));
        let taken = opening.chars().count();
        if taken > 0 {
            shown.push(("excerpt".to_owned(), J::Str(opening)));
            shown.push(("excerpt_scope".to_owned(), J::str("opening_only")));
        }
        let text = |key: &str| match source.front.get(key) {
            Some(Y::Str(text)) => Some(clip(text.trim_matches(space), self.field_chars)).filter(|text| !text.is_empty()),
            _ => None,
        };
        let folder = text("collection_path").map(|path| parent(&path)).transpose()?.flatten();
        for (key, value) in [
            ("import_collection", text("import_collection")),
            ("collection_folder", folder),
            ("source_kind", text("source_type")),
            ("domain", text("domain")),
        ] {
            shown.extend(value.map(|value| (key.to_owned(), J::Str(value))));
        }
        Ok(Described { shown, taken })
    }

    /// `excerpt`: the opening of the captured text on one line.
    fn excerpt(&self, body: &str, most: usize) -> String {
        let text = self.captured(body);
        let words: Vec<&str> = text.split(space).filter(|word| !word.is_empty()).collect();
        clip(&words.join(" "), most)
    }

    /// `_captured_text`: the first characters after the capture's heading, or else of the page below its title, without
    /// the lines that open or close a fence.
    fn captured(&self, body: &str) -> String {
        let heading = format!("\n{}", self.capture);
        let ends = |at: &usize| body[*at..].chars().next().is_none_or(|c| matches!(c, '\n' | '\r' | ' ' | '\t'));
        let after = body.match_indices(&heading).map(|(at, _)| at + heading.len()).find(ends);
        let window: String = body[after.unwrap_or(0)..].chars().take(self.scan_chars).collect();
        let mut text = window.as_str();
        if after.is_none() && text.starts_with("# ") {
            text = text.split_once('\n').map_or("", |(_, below)| below);
        }
        let fenced = |line: &&str| FENCES.iter().any(|mark| line.trim_start_matches(space).starts_with(mark));
        text.split(LINE_ENDS).filter(|line| !fenced(line)).collect::<Vec<_>>().join("\n")
    }

    /// `compilation_guidance`: how to read these Sources whole and how to go on. `paths` are paths of pages, with their
    /// extension or without it.
    pub fn guidance(&self, paths: &[&str]) -> J {
        let mut seen = HashSet::new();
        let pages: Vec<String> = paths
            .iter()
            .map(|path| format!("{}.md", path.strip_suffix(".md").unwrap_or(path)))
            .filter(|path| seen.insert(path.clone()))
            .collect();
        let listed: Vec<&String> =
            pages.iter().filter(|path| path.chars().count() <= self.path_chars).take(self.sources_listed).collect();
        let mut shown = routes(&listed);
        if listed.len() < pages.len() {
            shown.push(("truncated".to_owned(), J::Bool(true)));
        }
        J::Obj(shown)
    }
}

pub struct Described {
    pub shown: Vec<(String, J)>,
    /// How many characters the excerpt takes of the bound that all excerpts share.
    pub taken: usize,
}

/// `compilation_routes`.
fn routes(paths: &[&String]) -> Vec<(String, J)> {
    let mut shown = vec![("state".to_owned(), J::str("unassessed"))];
    if !paths.is_empty() {
        let read = |path: &&String| {
            let args = J::obj([("path", J::str(path.as_str())), ("include_raw", J::Bool(true))]);
            J::obj([("tool", J::str("read_memory")), ("args", args)])
        };
        let sources = J::Arr(paths.iter().map(|path| J::str(path.as_str())).collect());
        shown.push(("full_source_reads".to_owned(), J::Arr(paths.iter().map(read).collect())));
        let route = J::obj([("tool", J::str("compile_source")), ("args", J::obj([("sources", sources)]))]);
        shown.push(("preparation_route".to_owned(), route));
    }
    shown
}

/// `_clip`, in characters.
pub(crate) fn clip(text: &str, most: usize) -> String {
    if text.chars().count() <= most {
        return text.to_owned();
    }
    let cut: String = text.chars().take(most.saturating_sub(1)).collect();
    format!("{}\u{2026}", cut.trim_end_matches(space))
}

/// The folder of a path as `PurePosixPath.parent` writes it; none for a path without one.
fn parent(path: &str) -> Result<Option<String>, Reason> {
    // Python keeps one or two slashes at the start of a path from the root.
    if path.starts_with('/') {
        return Err(Reason::PageUnported);
    }
    let mut parts: Vec<&str> = path.split('/').filter(|part| !part.is_empty() && *part != ".").collect();
    parts.pop();
    Ok(Some(parts.join("/")).filter(|folder| !folder.is_empty()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config() -> Config {
        let (title_chars, field_chars, scan_chars) = (10, 10, 40);
        Config { title_chars, field_chars, scan_chars, capture: "## Capture".into(), sources_listed: 2, path_chars: 9 }
    }

    #[test]
    fn a_cut_counts_characters_and_leaves_no_space_before_its_mark() {
        assert_eq!(clip("\u{e9}\u{e9}\u{e9}", 3), "\u{e9}\u{e9}\u{e9}");
        assert_eq!(clip("\u{e9}\u{1f41a} \u{e9}\u{e9}", 4), "\u{e9}\u{1f41a}\u{2026}");
    }

    /// The lines above the capture say where the page came from, and a fence is no word of the Source.
    #[test]
    fn the_excerpt_opens_with_the_captured_text() {
        let excerpt = |body: &str| config().excerpt(body, 400);
        assert_eq!(excerpt("# T\n\ncopied\n\n## Capture\n\n```\none\u{a0}two\n  ~~~\nthree"), "one two three");
        assert_eq!(excerpt("# T\n\nx\n## Captured\n\ny"), "x ## Captured y");
        assert_eq!(excerpt("# T\n\nx\n## Captured\n## Capture"), "");
        assert_eq!(excerpt("## Capture\n\nfirst"), "## Capture first", "no line end before the heading");
        assert_eq!(excerpt("# only a title"), "");
        assert_eq!(excerpt("a\u{2028}``` b\u{85}c"), "a c");
        assert_eq!(excerpt(&"\u{e9}".repeat(50)).chars().count(), 40);
    }

    #[test]
    fn a_folder_is_written_as_python_writes_it() {
        for (path, folder) in [("a/b.txt", Some("a")), ("./a//b/./c", Some("a/b")), ("b.txt", None), (".", None), ("a/..", Some("a"))] {
            assert_eq!(parent(path), Ok(folder.map(str::to_owned)), "{path}");
        }
        assert_eq!(parent("/a/b"), Err(Reason::PageUnported));
    }

    #[test]
    fn the_guidance_names_a_few_sources_and_says_when_it_leaves_some_out() {
        let shown = |paths: &[&str]| serde_json::to_string(&config().guidance(paths)).unwrap();
        assert!(!shown(&["a", "a.md", "b"]).contains("truncated"));
        assert!(shown(&["a", "b", "c"]).ends_with(r#"{"sources":["a.md","b.md"]}},"truncated":true}"#));
        assert_eq!(shown(&["a long name"]), r#"{"state":"unassessed","truncated":true}"#);
    }
}
