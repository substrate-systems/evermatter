//! The fields of a plan item that point outside its plan or mark it: what Planning lets each of them hold
//! (`planning._validate_optional`, `_validate_evidence`, `_validate_execution`, `_validate_motivation`, `_validate_declared_text`).
//!
//! Python checks what an item keeps as well as what a call changes, so an older value can refuse an edit of another field.

use std::collections::HashSet;

use super::links::{page, stored_values};
use crate::json::J;
use crate::note::require;
use crate::protocol::Reason::ArgsUnported;
use crate::records::{Kind, Spec};
use crate::save::Refusal;

const TAGS: &str = "tags";
const EVIDENCE: &str = "progress_evidence";
const EXECUTION: &str = "execution";
const MOTIVATION: &str = "motivation";
const RESULTS: &str = "results";

const MAX_TAGS: usize = 32;
const MAX_TAG_BYTES: usize = 128;
/// The most entries of each other list (`planning._MAX_RESULTS` for the results).
const MAX_ENTRIES: usize = 16;
const MAX_KIND_BYTES: usize = 64;
const MAX_REF_BYTES: usize = 2048;
const MAX_VIEW_BYTES: usize = 128;
const MAX_LABEL_BYTES: usize = 256;

/// Check the fields of an item as it will be stored. `before` is what an edit found.
pub fn check(
    fields: &[(String, Spec)], roles: &[String], before: Option<&[(String, J)]>, values: &[(String, J)],
) -> Result<(), Refusal> {
    let held = |name: &str| before.and_then(|before| value(before, name));
    for (name, value) in values {
        // To Python, another scheme in a reference is no change, and it refuses a write that changes nothing.
        let is_respelled = held(name).is_some_and(|held| held != value && stored_values(held) == stored_values(value));
        let is_valid = match (name.as_str(), value) {
            (TAGS, J::Arr(tags)) => are_tags(tags),
            (TAGS, _) => false,
            (EVIDENCE, J::Arr(entries)) => entries.len() <= MAX_ENTRIES && entries.iter().all(|entry| is_evidence(entry, roles)),
            (EVIDENCE, value) => *value == J::Null && held(name) == Some(value),
            (EXECUTION, J::Arr(entries)) => entries.len() <= MAX_ENTRIES && entries.iter().all(is_execution),
            (EXECUTION, value) => *value == J::Null && held(name) == Some(value),
            // A list is declared for pages. Any other form is a field of the vault's own (`motivation_is_governed`).
            (MOTIVATION, value) if is_list(fields, name) => match value {
                J::Arr(pages) => pages.len() <= MAX_ENTRIES && pages.iter().all(is_page),
                value => *value == J::Null && held(name) == Some(value),
            },
            (RESULTS, J::Arr(results)) => !is_list(fields, name) || results.len() <= MAX_ENTRIES,
            _ => true,
        };
        require(is_valid && !is_respelled, ArgsUnported)?;
    }
    Ok(())
}

fn value<'a>(values: &'a [(String, J)], name: &str) -> Option<&'a J> {
    values.iter().find(|(field, _)| field == name).map(|(_, value)| value)
}

fn is_list(fields: &[(String, Spec)], name: &str) -> bool {
    fields.iter().any(|(field, spec)| field == name && spec.kind == Kind::Array)
}

/// `planning._bounded_string`.
fn is_bounded(value: Option<&J>, most: usize) -> bool {
    matches!(value, Some(J::Str(text)) if (1..=most).contains(&text.len()))
}

fn are_tags(tags: &[J]) -> bool {
    let mut seen = HashSet::new();
    tags.len() <= MAX_TAGS
        && tags.iter().all(|tag| {
            is_bounded(Some(tag), MAX_TAG_BYTES) && matches!(tag, J::Str(text) if seen.insert(text.as_str()))
        })
}

fn is_page(value: &J) -> bool {
    matches!(value, J::Str(text) if page(text).is_some())
}

/// The entry of `planning._validate_evidence`: a collection by its reference, one of the `roles`, and a view.
fn is_evidence(entry: &J, roles: &[String]) -> bool {
    matches!(entry, J::Obj(parts) if parts.len() == 3)
        && entry.get("collection").is_some_and(is_page)
        && matches!(entry.get("role"), Some(J::Str(role)) if roles.contains(role))
        && is_bounded(entry.get("view"), MAX_VIEW_BYTES)
}

fn is_execution(entry: &J) -> bool {
    let J::Obj(parts) = entry else { return false };
    let label = entry.get("label");
    parts.len() == if label.is_some() { 3 } else { 2 }
        && matches!(entry.get("kind"), Some(J::Str(kind)) if is_kind(kind))
        && is_bounded(entry.get("ref"), MAX_REF_BYTES)
        && (label.is_none() || is_bounded(label, MAX_LABEL_BYTES))
}

/// `planning._EXECUTION_KIND`: words of small letters and digits with one mark between two, the first led by a letter.
fn is_kind(kind: &str) -> bool {
    let is_word = |word: &str| {
        !word.is_empty() && word.bytes().all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit())
    };
    kind.len() <= MAX_KIND_BYTES
        && kind.starts_with(|first: char| first.is_ascii_lowercase())
        && kind.split(['.', '_', '-']).all(is_word)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_kind_of_work_is_what_the_pattern_of_python_takes() {
        for kind in ["a", "git-hub.pull_request2", &"k".repeat(64)] {
            assert!(is_kind(kind), "{kind}");
        }
        for kind in ["", "2a", "A", "a--b", "-a", "a.", "a b", "\u{e9}", "a\n", &"k".repeat(65)] {
            assert!(!is_kind(kind), "{kind}");
        }
    }
}
