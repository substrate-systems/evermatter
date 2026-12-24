//! One tag in several spellings (`audit._check_tag_inconsistency`).

use std::collections::HashMap;

use crate::fold;
use crate::protocol::Reason;
use crate::read::{self, Identity};
use crate::yaml::Y;

use super::super::corpus::{Corpus, Page};
use super::super::finding::{Finding, Outcome};
use super::{quoted, quoted_all};

pub const CATEGORY: &str = "tag_inconsistency";

/// Values by their key, in the order in which each key came first.
type Grouped<V> = (HashMap<String, usize>, Vec<(String, Vec<V>)>);

fn group<V>((places, groups): &mut Grouped<V>, key: String, value: V) {
    let at = *places.entry(key.clone()).or_insert(groups.len());
    if at == groups.len() {
        groups.push((key, Vec::new()));
    }
    groups[at].1.push(value);
}

pub fn check(corpus: &Corpus) -> Result<Outcome, Reason> {
    let keys = &corpus.reader.state.names.identity_keys;
    let mut used: Grouped<String> = Grouped::default();
    for page in corpus.pages()? {
        corpus.live()?;
        let tags = tags(page);
        // This check alone leaves a replaced Source out before it counts.
        if tags.is_empty() || replaced(corpus, page, keys)? {
            continue;
        }
        for tag in tags {
            group(&mut used, tag.to_owned(), page.path.clone());
        }
    }
    let used = used.1;
    let mut spellings: Grouped<usize> = Grouped::default();
    for (at, (tag, _)) in used.iter().enumerate() {
        group(&mut spellings, normal(tag)?, at);
    }
    let mut findings = Vec::new();
    for (_, same) in spellings.1.iter().filter(|(_, same)| same.len() > 1) {
        corpus.live()?;
        let most = |left: &&usize, right: &&usize| {
            let rank = |at: usize| (used[at].1.len(), used[at].0.as_str());
            rank(**left).cmp(&rank(**right))
        };
        let canonical = *same.iter().max_by(most).expect("two spellings");
        let (kept, keeping) = &used[canonical];
        let kept = quoted(kept)?;
        for (tag, using) in same.iter().filter(|at| **at != canonical).map(|at| &used[*at]) {
            let tag = quoted(tag)?;
            findings.push(Finding {
                category: CATEGORY,
                severity: "info",
                path: using[0].clone(),
                detail: format!(
                    "Tag {tag} (used in {} page(s)) is a variant of {kept} (used in {} page(s)). Using pages: {}",
                    using.len(),
                    keeping.len(),
                    quoted_all(using)?
                ),
                proposed_fix: Some(format!(
                    "Normalize {tag} → {kept}. For compiled material, rewrite the tag via `replace`. Source pages are \
                     immutable per SKILL.md rule 2; normalize forward via downstream compiled pages that cite them."
                )),
                paths: Vec::new(),
                meta: None,
                // The words name the pages of this spelling, and count those of the other.
                decided_by: using.iter().chain(keeping).cloned().collect(),
            });
        }
    }
    Ok(Outcome::from(findings))
}

/// `Silence.covers_page`.
fn replaced(corpus: &Corpus, page: &Page, keys: &[String]) -> Result<bool, Reason> {
    let silence = &corpus.loader.silence;
    if silence.identities.is_empty() || silence.covers(&page.path) {
        return Ok(!silence.identities.is_empty());
    }
    Ok(match read::identity(&page.front, keys)? {
        Identity::Valid(id) => silence.identities.contains(&id),
        Identity::Missing => false,
    })
}

/// `audit._extract_tags`: a text is one tag, whatever it holds, and an item that is no text is none.
fn tags(page: &Page) -> Vec<&str> {
    match page.front.get("tags") {
        Some(Y::Str(tag)) => vec![tag],
        Some(Y::Seq(items)) => items.iter().filter_map(|item| if let Y::Str(tag) = item { Some(tag.as_str()) } else { None }).collect(),
        _ => Vec::new(),
    }
}

/// `audit._normalize_tag`.
fn normal(tag: &str) -> Result<String, Reason> {
    let tag = fold::lower(read::py_strip(tag)).ok_or(Reason::PageUnported)?;
    let mut out = String::with_capacity(tag.len());
    let mut parted = false;
    for character in tag.chars() {
        if character == '_' || fold::is_space(character) {
            parted = true;
            continue;
        }
        if std::mem::take(&mut parted) {
            out.push('-');
        }
        out.push(character);
    }
    if parted {
        out.push('-');
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_tag_is_keyed_as_python_keys_it() {
        for (tag, key) in [("Move In__List", "move-in-list"), ("_a_", "-a-"), (" a\u{a0}b ", "a-b"), ("ÕUN", "õun"), ("a--b", "a--b")] {
            assert_eq!(normal(tag).as_deref(), Ok(key), "{tag}");
        }
        assert_eq!(normal("\u{1c89}"), Err(Reason::PageUnported));
    }
}
