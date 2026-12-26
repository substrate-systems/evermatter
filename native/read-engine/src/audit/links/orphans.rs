//! Entities that no page links to (`audit._check_orphan_entities`).

use std::borrow::Cow;
use std::collections::HashSet;

use crate::audit::corpus::{self, Corpus};
use crate::audit::finding::{Finding, Outcome};
use crate::json::J;
use crate::protocol::Reason;
use crate::recall;
use crate::search::links::link;
use crate::shown;
use crate::yaml::Y;

use super::resolver::{spelled, Named, Resolver};
use super::Rules;

pub fn check(corpus: &Corpus, rules: &Rules) -> Result<Outcome, Reason> {
    let resolver = Resolver::of_pages(corpus)?;
    let hub = format!("{}index.md", rules.entities);
    let mut referenced: HashSet<String> = HashSet::new();
    for page in corpus.pages()? {
        corpus.live()?;
        // A listing of the entities is no use of them.
        if page.path == format!("{}{hub}", corpus.prefix()) || page.path.ends_with(&format!("/{hub}")) {
            continue;
        }
        let mut targets = body_targets(&page.body)?;
        if let Y::Map(entries) = &page.front {
            entries.iter().for_each(|(_, value)| front_targets(value, &mut targets));
        }
        for target in targets {
            if let Named::One(path) = resolver.target(&target)? {
                let path = spelled(&path);
                if path != page.path {
                    referenced.insert(path);
                }
            }
        }
    }
    let mut findings = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        let below = match page.path.strip_prefix(corpus.prefix()) {
            Some(below) if below.starts_with(&rules.entities) => below,
            _ => continue,
        };
        if corpus::leaf(&page.path) == "index.md" || referenced.contains(&page.path) {
            continue;
        }
        let name = corpus::leaf(below);
        let mut key = String::new();
        let bare = &below[..below.len() - name.len() + corpus::split_suffix(name).0.len()];
        recall::spell(&J::str(bare), &mut key).map_err(|_| Reason::PageUnported)?;
        findings.push(Finding {
            category: "orphan_entity",
            severity: "info",
            path: page.path.clone(),
            detail: format!("Entity {key} has no inbound wikilinks in the KB"),
            proposed_fix: Some(
                "Either link to it from a relevant page (research-note, insight, etc.) or archive it if no longer relevant."
                    .to_owned(),
            ),
            paths: Vec::new(),
            meta: None,
            decided_by: Vec::new(),
        });
    }
    let count = mentioned(corpus, rules, &mut findings)?;
    let said = J::obj([("status", J::str("available")), ("count", J::Int(count))]);
    Ok(Outcome { findings, metadata: vec![("entities_with_only_name_mentions", said)], ..Outcome::default() })
}

/// `EpistemicGraphIndex.count_name_mentioned_entities`: how many of the entities a page of the notes names in its prose.
fn mentioned(corpus: &Corpus, rules: &Rules, findings: &mut [Finding]) -> Result<i64, Reason> {
    if findings.is_empty() {
        return Ok(0);
    }
    if !rules.graph {
        return Err(Reason::GraphBehind);
    }
    corpus.derived()?;
    let lost = || corpus.reader.fail(Reason::GraphBehind);
    let mut edges = corpus
        .reader
        .conn
        .prepare("SELECT DISTINCT source_path FROM graph_edges WHERE dst_page_key = ? AND origin = ? ORDER BY source_path")
        .map_err(lost())?;
    let mut count = 0;
    for finding in findings {
        corpus.live()?;
        let node = format!("file:{}", finding.path);
        let pages: Vec<String> =
            edges.query_map([&node, &rules.mention], |row| row.get(0)).and_then(Iterator::collect).map_err(lost())?;
        count += i64::from(!pages.is_empty());
        finding.decided_by = pages;
    }
    Ok(count)
}

/// The targets of the links of a body outside code, without the comments that say where a text came from.
fn body_targets(body: &str) -> Result<Vec<String>, Reason> {
    if !body.contains("[[") {
        return Ok(Vec::new());
    }
    let body = &*without_carriers(body)?;
    let masked = shown::without_code(body);
    let mut targets = Vec::new();
    for (start, end) in shown::links_outside_code(body) {
        let inner = &masked[start + 2..end - 2];
        let end = start + 2 + inner.iter().position(|byte| *byte == b'|').unwrap_or(inner.len());
        // Python reads code in a target as blanks.
        if masked[start + 2..end] != body.as_bytes()[start + 2..end] {
            return Err(Reason::PageUnported);
        }
        targets.push(body[start + 2..end].to_owned());
    }
    Ok(targets)
}

/// `provenance.without_carriers`: the body less the comments that say where a text came from, with their line ends.
fn without_carriers(body: &str) -> Result<Cow<'_, str>, Reason> {
    let carriers = shown::origins(body);
    if carriers.is_empty() {
        return Ok(Cow::Borrowed(body));
    }
    let (mut kept, mut cursor) = (String::new(), 0);
    for (start, end) in carriers {
        let before = &body[..start];
        // Python lets a comment in code end with that code, by the rules of Markdown. This one stands in none.
        if before.contains('`') || before.contains("~~~") || !(before.is_empty() || before.ends_with('\n')) {
            return Err(Reason::PageUnported);
        }
        kept.push_str(&body[cursor..start]);
        kept.extend(body[start..end].matches('\n'));
        cursor = end;
    }
    kept.push_str(&body[cursor..]);
    Ok(Cow::Owned(kept))
}

/// `audit._extract_wikilinks_from_value`.
pub fn front_targets(value: &Y, targets: &mut Vec<String>) {
    match value {
        Y::Str(text) => {
            let mut rest = text.as_str();
            while let Some(open) = rest.find("[[") {
                rest = &rest[open..];
                match link(rest) {
                    Some((target, _, length)) => {
                        targets.push(crate::read::py_strip(target).to_owned());
                        rest = &rest[length..];
                    }
                    None => rest = &rest[1..],
                }
            }
        }
        Y::Seq(items) => items.iter().for_each(|item| front_targets(item, targets)),
        Y::Map(entries) => entries.iter().for_each(|(_, item)| front_targets(item, targets)),
        _ => {}
    }
}
