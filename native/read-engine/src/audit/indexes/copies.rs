//! The media sidecars that hold nested copies of themselves (`sidecar_repair.analyze`).

use std::collections::{BTreeSet, HashSet};

use regex::Regex;
use serde::Deserialize;

use super::counts::loose;
use super::Frame;
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::fold;
use crate::held::Root;
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::review::page::Text;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The folder of the kept files, with a slash at its end.
    folder: String,
    /// `PRESERVED_HEADING`, `EXTRACTED_HEADING` and `PRESERVED_NOTES_SENTINEL`.
    preserved: String,
    extracted: String,
    sentinel: String,
    /// `_BOILERPLATE_RE`: the lines that each render writes again.
    rendered: String,
}

/// What one sidecar holds (`SidecarDamage`), counted in characters.
#[derive(Debug, PartialEq)]
struct Damage {
    depth: usize,
    extractions: usize,
    top: usize,
    recovered: usize,
    duplicate: usize,
}

fn length(text: &str) -> usize {
    text.chars().count()
}

/// A path that `iter_media_sidecars` takes: a Markdown file whose own name has another suffix. None where the supported
/// Pythons do not agree on the suffix.
fn is_sidecar(path: &str) -> Option<bool> {
    let leaf = path.rsplit('/').next().unwrap_or(path);
    let Some(stem) = leaf.len().checked_sub(3).filter(|at| leaf.is_char_boundary(*at) && leaf[*at..].eq_ignore_ascii_case(".md"))
    else {
        return Some(false);
    };
    let stem = leaf[..stem].trim_start_matches('.');
    if stem.ends_with('.') {
        return None;
    }
    Some(stem.contains('.'))
}

pub fn check(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.copies;
    let read = corpus.reader.state;
    let vault = &read.vault;
    let shape = Shape { rules, rendered: Regex::new(&rules.rendered).map_err(|_| Reason::BadFrame)? };
    let probe = state.indexes.counts.probe()?;
    let walk = &state.common.walk;
    let patterns = walk.patterns()?;
    // `vault.in_excluded_scan_dir`.
    let skipped = |name: &str| {
        read.scan_skip.names.iter().any(|known| known == name)
            || read.scan_skip.prefixes.iter().any(|prefix| name.starts_with(prefix.as_str()))
            || probe.is_match(name)
    };
    let failed = corpus.reader.fail(Reason::StoreError);
    let mut findings = Vec::new();
    let mut pages = corpus
        .reader
        .conn
        .prepare("SELECT path, body, revision FROM store_pages WHERE path >= ?1 AND substr(path, 1, length(?1)) = ?1 ORDER BY path")
        .map_err(&failed)?;
    let mut rows = pages.query([&rules.folder]).map_err(&failed)?;
    while let Some(row) = rows.next().map_err(&failed)? {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let path: String = row.get(0).map_err(&failed)?;
        if is_sidecar(&path) == Some(false) || path.contains(".sync-conflict-") || path.split('/').any(skipped) {
            continue;
        }
        is_sidecar(&path).ok_or(Reason::NameUnresolved)?;
        let below = path.strip_prefix(&vault.managed_prefix).ok_or(Reason::StoreError)?;
        if walk.blocked(below, &patterns)? {
            continue;
        }
        let body: Vec<u8> = row.get(1).map_err(&failed)?;
        let Ok(content) = String::from_utf8(body) else { continue };
        if let Some(damage) = shape.damage(content, row.get(2).map_err(&failed)?)? {
            findings.push(damage.finding(path));
        }
    }
    // Python reads a sidecar beside the store too, such as one below a folder whose name starts with a dot.
    let root = Root::open(std::path::Path::new(&vault.root)).map_err(|_| Reason::VaultLayout)?;
    let (_, beside) = loose(corpus, state, &root, rules.folder.trim_end_matches('/'))?;
    if beside.iter().any(|path| is_sidecar(path) != Some(false) && !path.contains(".sync-conflict-")) {
        return Err(Reason::PageUnported);
    }
    Ok(findings.into())
}

struct Shape<'a> {
    rules: &'a Rules,
    rendered: Regex,
}

impl Shape<'_> {
    /// `analyze`.
    fn damage(&self, content: String, revision: i64) -> Result<Option<Damage>, Reason> {
        let returns = content.contains('\r');
        let whole = content.replace("\r\n", "\n").replace('\r', "\n");
        let Some(text) = Text::of(whole.clone().into_bytes(), revision) else { return Ok(None) };
        if !text.body.contains(&self.rules.preserved) {
            return Ok(None);
        }
        if returns {
            // The repair keeps such a header as it is, which changes what it counts.
            return Err(Reason::PageUnported);
        }
        let segments = self.segments(&text.body);
        let blocks: Vec<&str> = segments.iter().map(|(_, block)| py_strip(block)).filter(|block| !block.is_empty()).collect();
        let top = py_strip(segments[0].1);
        // The first of the longest.
        let best = blocks.iter().rev().max_by_key(|block| length(block)).copied().unwrap_or_default();
        let repaired = self.repaired(&whole, &text)?;
        if repaired == whole && !(top.is_empty() && best.is_empty()) {
            return Ok(None);
        }
        Ok(Some(Damage {
            depth: text.body.matches(&self.rules.preserved).count(),
            extractions: blocks.iter().collect::<HashSet<_>>().len(),
            top: length(top),
            recovered: length(best),
            duplicate: length(&whole).saturating_sub(length(&repaired)),
        }))
    }

    /// `_segments`: the prose and the extraction of each level.
    fn segments<'t>(&self, body: &'t str) -> Vec<(&'t str, &'t str)> {
        let boundary = format!("{}\n{}", self.rules.sentinel, self.rules.preserved);
        let parts: Vec<&str> = match body.rsplit_once(&boundary) {
            Some((before, after)) => vec![before, after],
            None => body.split(&self.rules.preserved).collect(),
        };
        parts.into_iter().map(|part| part.split_once(&self.rules.extracted).unwrap_or((part, ""))).collect()
    }

    /// `repair`, for a text with one kind of line end.
    fn repaired(&self, content: &str, text: &Text) -> Result<String, Reason> {
        let mut start = content.len() - text.body.len();
        // The page reader drops one empty line after the header, which the repair does not.
        if text.front.is_some() && content[..start].ends_with("---\n\n") {
            start -= 1;
        }
        let (header, body) = content.split_at(if text.front.is_some() { start } else { 0 });
        let segments = self.segments(body);
        let blocks: Vec<&str> = segments.iter().map(|(_, block)| py_strip(block)).collect();
        let best = blocks.iter().rev().max_by_key(|block| length(block)).copied().unwrap_or_default();
        if best.is_empty() {
            return Ok(content.to_owned());
        }
        let head = self.rendered.find_iter(segments[0].0).map(|line| py_strip(line.as_str())).filter(|line| !line.is_empty());
        let head: Vec<&str> = head.collect();
        let mut notes: Vec<String> = Vec::new();
        for (level, (prose, _)) in segments.iter().enumerate() {
            let residual = self.rendered.replace_all(prose, "");
            let residual = py_strip(&residual);
            if residual.is_empty() || (level > 0 && copies(residual, best)) || notes.iter().any(|note| note == residual) {
                continue;
            }
            notes.push(residual.to_owned());
        }
        let mut parts = Vec::new();
        if !head.is_empty() {
            parts.push(head.join("\n\n"));
        }
        parts.push(format!("{}\n\n{best}", self.rules.extracted));
        if !notes.is_empty() {
            let boundary = format!("{}\n{}", self.rules.sentinel, self.rules.preserved);
            let heading = if body.contains(&boundary) { &boundary } else { &self.rules.preserved };
            parts.push(format!("{heading}\n\n{}", notes.join("\n\n")));
        }
        let gap = if header.is_empty() || header.ends_with('\n') { "" } else { "\n" };
        Ok(format!("{header}{gap}{}\n", parts.join("\n\n")))
    }
}

/// `_is_repeated_extraction_residual`: the text is only whole copies of `copy`, with space between them.
fn copies(mut text: &str, copy: &str) -> bool {
    loop {
        let Some(rest) = text.strip_prefix(copy) else { return false };
        if rest.is_empty() {
            return true;
        }
        text = rest.trim_start_matches(fold::is_space);
        if text.len() == rest.len() {
            return false;
        }
    }
}

/// `format(count, ",")`.
pub(super) fn grouped(count: usize) -> String {
    let digits = count.to_string();
    let mut text = String::new();
    for (at, digit) in digits.chars().enumerate() {
        if at > 0 && (digits.len() - at) % 3 == 0 {
            text.push(',');
        }
        text.push(digit);
    }
    text
}

impl Damage {
    fn finding(&self, path: String) -> Finding {
        let lost = self.top == 0 && self.recovered == 0;
        let nested_only = self.top == 0 && self.recovered > 0;
        let mut detail = if lost {
            format!("{} nested copies; source re-extraction required (no surviving extracted text)", self.depth)
        } else {
            format!("{} nested copies; {} duplicate chars", self.depth, grouped(self.duplicate))
        };
        if nested_only {
            detail.push_str("; extraction survives ONLY in a nested copy");
        } else if self.extractions > 1 {
            detail.push_str(&format!("; {} differing extractions", self.extractions));
        }
        let fix = if lost {
            "retry media processing to produce a source-derived extraction; automatic sidecar repair cannot determine a \
             safe unit"
        } else {
            "maintain_memory(mode='fix') keeps the longest extraction and drops the nesting"
        };
        Finding {
            category: "duplicated_sidecar",
            severity: if lost || nested_only { "error" } else { "warn" },
            path,
            detail,
            proposed_fix: Some(fix.to_owned()),
            ..Finding::default()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_number_has_a_separator_for_each_thousand() {
        let told = [0, 999, 1000, 12_345, 123_456, 1_234_567].map(grouped);
        assert_eq!(told, ["0", "999", "1,000", "12,345", "123,456", "1,234,567"]);
    }

    #[test]
    fn copies_have_space_between_them() {
        assert!(copies("a b", "a b"));
        assert!(copies("a b \n\u{a0}a b", "a b"));
        assert!(!copies("a ba b", "a b"));
        assert!(!copies("a b a", "a b"));
        assert!(!copies("", "a b"));
    }

    #[test]
    fn a_sidecar_is_named_after_a_file() {
        let told = ["x/a.pdf.md", "a.md", ".pdf.md", "a.PDF.MD", "a..md", "a.md.md", ".md", "..a.b.md"].map(is_sidecar);
        assert_eq!(told, [Some(true), Some(false), Some(false), Some(true), None, Some(true), Some(false), Some(true)]);
    }
}
