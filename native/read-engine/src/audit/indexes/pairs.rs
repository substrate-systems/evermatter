//! The questions whose answers were cited soon after, and which the golden set does not have
//! (`audit._check_relevance_pairs_pending`): a join of two logs that stand outside the vault.
//!
//! Python passes by a line that is no JSON and a time that is none. The engine passes by no line that it cannot read
//! as Python does: it hands the call back.

use std::collections::{BTreeSet, HashSet};
use std::fs;
use std::io;
use std::path::Path;

use serde::Deserialize;

use super::Frame;
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::calendar::instant;
use crate::dataset::rows::parse;
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::py_strip;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The switch that turns the check off.
    disabled: bool,
    /// The folder of the logs, which is not in the vault.
    logs: String,
    /// The questions of the golden set, or null where Python cannot read it.
    golden: Option<HashSet<String>>,
    window_seconds: f64,
    /// The writes that cite.
    tools: Vec<String>,
}

/// One time of a log, in microseconds, and whether it names its zone.
type Time = Option<(i64, bool)>;

struct Question {
    at: Result<Time, Reason>,
    /// The pages that it showed.
    shown: Result<HashSet<String>, Reason>,
    text: Result<String, Reason>,
}

pub fn check(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.pairs;
    if rules.disabled {
        return Ok(Outcome::default());
    }
    let prefix = &corpus.reader.state.vault.managed_prefix;
    let folder = Path::new(&rules.logs);
    let (questions, writes) = (log(folder, "queries.jsonl")?, log(folder, "writes.jsonl")?);
    if questions.is_empty() || writes.is_empty() {
        return Ok(Outcome::default());
    }
    let golden = rules.golden.as_ref().ok_or(Reason::PageUnported)?;
    let questions: Vec<Question> = questions
        .iter()
        .map(|line| Question {
            at: time(line),
            shown: named(line, "top_k", prefix, |item| match item {
                J::Obj(_) => Ok(item.get("path")),
                _ => Err(Reason::PageUnported),
            }),
            text: match line.get("query") {
                None | Some(J::Null) => Ok(String::new()),
                Some(J::Str(text)) => Ok(py_strip(text).to_owned()),
                Some(_) => Err(Reason::PageUnported),
            },
        })
        .collect();
    let (mut pending, mut pairs) = (HashSet::new(), 0);
    for write in &writes {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let cites = matches!(write.get("tool"), Some(J::Str(tool)) if rules.tools.contains(tool));
        if !cites {
            continue;
        }
        let Some((written, zoned)) = time(write)? else { continue };
        let cited = named(write, "cited_sources", prefix, |item| Ok(Some(item)))?;
        if cited.is_empty() {
            continue;
        }
        for question in &questions {
            let Some((asked, also_zoned)) = question.at? else { continue };
            // Python subtracts no time with a zone from one without.
            if zoned != also_zoned {
                return Err(Reason::PageUnported);
            }
            let seconds = (written - asked) as f64 / 1e6;
            if !(0.0..=rules.window_seconds).contains(&seconds) {
                continue;
            }
            if question.shown.as_ref().map_err(|reason| *reason)?.is_disjoint(&cited) {
                continue;
            }
            pairs += 1;
            let text = question.text.as_ref().map_err(|reason| *reason)?;
            if !text.is_empty() && !golden.contains(&fold::lower(text).ok_or(Reason::PageUnported)?) {
                pending.insert(text);
            }
        }
    }
    if pending.is_empty() {
        return Ok(Outcome::default());
    }
    Ok(vec![Finding {
        category: "relevance_pairs_pending",
        severity: "info",
        path: "logs/queries.jsonl".to_owned(),
        detail: format!(
            "{} query/result pair(s) from real usage are not in the golden set yet — unconfirmed retrieval feedback signal.",
            pending.len()
        ),
        proposed_fix: Some(
            "Run `python scripts/derive_relevance_pairs.py` to review the proposed (query -> cited_path) labels, paste \
             confirmed ones into tests/golden/queries.yaml, then re-run `scripts/eval_retrieval.py`."
                .to_owned(),
        ),
        meta: Some(J::obj([("new_queries", J::Int(pending.len() as i64)), ("pairs_in_window", J::Int(pairs))])),
        ..Finding::default()
    }]
    .into())
}

/// `usage.read_jsonl`: the lines of a log, those of its older file first.
fn log(folder: &Path, name: &str) -> Result<Vec<J>, Reason> {
    let mut lines = Vec::new();
    for name in [format!("{name}.1"), name.to_owned()] {
        let text = match fs::read(folder.join(name)) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
            read => String::from_utf8(read.map_err(|_| Reason::PageUnported)?).map_err(|_| Reason::PageUnported)?,
        };
        // Each of these ends a line for Python too.
        if text.contains(['\r', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}', '\u{2029}']) {
            return Err(Reason::PageUnported);
        }
        for line in text.split('\n').map(py_strip).filter(|line| !line.is_empty()) {
            let line = parse(line).filter(|line| matches!(line, J::Obj(_)));
            lines.push(line.ok_or(Reason::PageUnported)?);
        }
    }
    Ok(lines)
}

/// The time of a line (`datetime.fromisoformat`). None where Python passes by the line.
fn time(line: &J) -> Result<Time, Reason> {
    let Some(J::Str(text)) = line.get("ts") else { return Ok(None) };
    if text.is_empty() {
        return Ok(None);
    }
    if let Some(at) = instant(text) {
        return Ok(Some((at, true)));
    }
    instant(&format!("{text}Z")).map(|at| Some((at, false))).ok_or(Reason::PageUnported)
}

/// The pages of a list, as `usage.canon` writes them.
fn named<'a>(
    line: &'a J, name: &str, prefix: &str, path: impl Fn(&'a J) -> Result<Option<&'a J>, Reason>,
) -> Result<HashSet<String>, Reason> {
    let items = match line.get(name) {
        None | Some(J::Null) => return Ok(HashSet::new()),
        Some(J::Arr(items)) => items,
        Some(_) => return Err(Reason::PageUnported),
    };
    let mut pages = HashSet::new();
    for item in items {
        match path(item)? {
            None | Some(J::Null) => {}
            Some(J::Str(text)) if text.is_empty() => {}
            Some(J::Str(text)) => {
                let text = py_strip(text).replace('\\', "/");
                let end = text.len().saturating_sub(3);
                let marked = text.is_char_boundary(end) && text[end..].eq_ignore_ascii_case(".md");
                let text = if marked { &text[..end] } else { &text };
                let below = text.strip_prefix(prefix).unwrap_or(text);
                pages.insert(fold::lower(below).ok_or(Reason::PageUnported)?);
            }
            Some(_) => return Err(Reason::PageUnported),
        }
    }
    Ok(pages)
}
