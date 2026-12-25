//! Sources that a compiled page cites and that name no captured material (`audit._check_unresolved_source_citations`,
//! `source_closure.inspect_source_closure`).

use std::collections::{BTreeSet, HashSet};

use crate::audit::corpus::{self, Corpus, Entry, Page};
use crate::audit::finding::{Finding, Outcome};
use crate::fold;
use crate::json::J;
use crate::loose::key_of;
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::recall;
use crate::sha256;
use crate::shown;
use crate::silence;
use crate::yaml::Y;

use super::receipts::{self, Receipt};
use super::resolver::{spelled, Named, Resolver};
use super::{selects, Rules};

pub fn check(corpus: &Corpus, rules: &Rules) -> Result<Outcome, Reason> {
    let mut citing = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        if selects(&rules.types.compiled, &page.front)? && page.front.get("sources").is_some_and(truthy) {
            citing.push(page);
        }
    }
    citing.sort_by(|left, right| left.path.as_bytes().cmp(right.path.as_bytes()));
    if citing.is_empty() {
        return Ok(Outcome::default());
    }
    let closure = Closure { corpus, rules, resolver: Resolver::of_vault(corpus)? };
    let mut findings = Vec::new();
    for page in citing {
        corpus.live()?;
        if !corpus.single_ends(&page.path)? {
            return Err(Reason::PageUnported);
        }
        let (mut unresolved, mut decided) = (Vec::new(), BTreeSet::new());
        for claim in claims(&page.front)? {
            if !closure.captured(&claim, &mut decided)? {
                unresolved.push(claim);
            }
        }
        if !unresolved.is_empty() {
            findings.push(closure.finding(page, &unresolved, decided)?);
        }
    }
    Ok(Outcome { findings, ..Outcome::default() })
}

/// `source_closure.claims_in` for a page whose type is one that is compiled.
fn claims(front: &Y) -> Result<Vec<String>, Reason> {
    let values = match front.get("sources") {
        None | Some(Y::Null) => return Ok(Vec::new()),
        Some(Y::Seq(values)) => values.as_slice(),
        Some(value) => std::slice::from_ref(value),
    };
    let mut claims = Vec::new();
    for value in values {
        let text = text_of(value)?;
        let claim = page_part(&text);
        if !claim.is_empty() {
            claims.push(claim.to_owned());
        }
    }
    Ok(claims)
}

/// `str(value)`.
pub fn text_of(value: &Y) -> Result<String, Reason> {
    fn timed(value: &Y) -> bool {
        match value {
            Y::Time(_) => true,
            Y::Seq(items) => items.iter().any(timed),
            Y::Map(entries) => entries.iter().any(|(_, value)| timed(value)),
            _ => false,
        }
    }
    if let Some(text) = corpus::written(value) {
        return Ok(text);
    }
    // Python writes the constructor of a time in a list.
    if timed(value) {
        return Err(Reason::PageUnported);
    }
    let mut text = String::new();
    recall::spell(&value.to_json(), &mut text).map_err(|_| Reason::PageUnported)?;
    Ok(text)
}

/// The page part of a link, as written (`vault.split_wikilink_target`).
fn page_part(value: &str) -> &str {
    let value = py_strip(value);
    // One bracket pair can be both ends of a short text.
    let value = match value.len() >= 4 && value.starts_with("[[") && value.ends_with("]]") {
        true => py_strip(&value[2..value.len() - 2]),
        false => value,
    };
    let page = py_strip(value.split('|').next().unwrap_or_default());
    page.split('#').next().unwrap_or_default().trim_end_matches(fold::is_space)
}

pub fn truthy(value: &Y) -> bool {
    match value {
        Y::Null | Y::Bool(false) | Y::Int(0) => false,
        Y::Float(value) => *value != 0.0,
        Y::Str(text) => !text.is_empty(),
        Y::Seq(items) => !items.is_empty(),
        Y::Map(entries) => !entries.is_empty(),
        _ => true,
    }
}

struct Closure<'a> {
    corpus: &'a Corpus<'a>,
    rules: &'a Rules,
    resolver: Resolver<'a>,
}

impl Closure<'_> {
    /// `source_closure._resolve_one`: whether a claim names captured material. `decided` gets each page on the way.
    fn captured(&self, claim: &str, decided: &mut BTreeSet<String>) -> Result<bool, Reason> {
        let Some(path) = self.locate(claim, decided)? else { return Ok(false) };
        let below = self.corpus.below(&path);
        if !self.rules.captured.iter().any(|folder| below.starts_with(folder.as_str())) {
            return Ok(false);
        }
        let Some(page) = self.current(path, decided)? else { return Ok(false) };
        if !selects(&self.rules.types.raw, &page.front)? {
            return Ok(false);
        }
        if let Some(id) = receipts::page_id(&page.front, &self.corpus.reader.state.names.identity_keys)? {
            // Python reads the custody of a Source that was taken out of the vault.
            let receipt = receipts::path_of(self.corpus, &id)?;
            let (folder, name) = receipt.rsplit_once('/').ok_or(Reason::VaultLayout)?;
            let above = folder.rsplit_once('/').ok_or(Reason::VaultLayout)?.0;
            if self.corpus.entry(&format!("{above}/{}/{name}", self.rules.custody))? != Entry::Nothing {
                return Err(Reason::VaultLayout);
            }
        }
        Ok(true)
    }

    /// `source_closure.locate`: the path that a claim names.
    fn locate(&self, claim: &str, decided: &mut BTreeSet<String>) -> Result<Option<String>, Reason> {
        let id = self.rules.ref_prefixes.iter().find_map(|head| {
            let (start, id) = claim.split_at_checked(head.len())?;
            start.eq_ignore_ascii_case(head).then_some(id)
        });
        if let Some(id) = id {
            let Some(id) = silence::identity(id).map_err(|_| Reason::PageUnported)? else { return Ok(None) };
            self.corpus.derived()?;
            let (mut owners, _) = self.corpus.reader.owners(&id)?;
            decided.extend(owners.iter().cloned());
            return Ok(if owners.len() == 1 { owners.pop_first() } else { None });
        }
        if external(claim) {
            return Ok(None);
        }
        let key = shown::page_key(claim).0;
        // Python looks a path up on the disk before it asks the index, there also by the other forms of its letters.
        if key.contains('/') {
            let managed = format!("{}{key}.md", self.corpus.prefix());
            for path in [format!("{key}.md"), managed] {
                if path.split('/').any(|part| part.is_empty() || part == "." || part == "..") || path.contains(['\\', '\0', ':']) {
                    return Err(Reason::NameUnresolved);
                }
                let names = self.corpus.names()?;
                if names.iter().any(|name| name.path == path) {
                    break;
                }
                let plain = fold::nfkc(&path).ok_or(Reason::NameUnresolved)?;
                let other = |name: &&corpus::Name| !name.path.is_ascii() && fold::nfkc(&name.path).as_deref() == Some(plain.as_str());
                if plain != path || names.iter().any(|name| other(&name)) || self.corpus.entry(&path)? != Entry::Nothing {
                    return Err(Reason::NameUnresolved);
                }
            }
        }
        match self.resolver.key(&key)? {
            Named::Nothing => Ok(None),
            Named::Several(pages) => {
                decided.extend(pages);
                Ok(None)
            }
            Named::One(path) => {
                // Python looks for a file that ends in `.md`, and lets a `#` end the name.
                if spelled(&path) != path {
                    return Err(Reason::NameUnresolved);
                }
                decided.insert(path.clone());
                Ok(Some(path))
            }
        }
    }

    /// `source_corrections.resolve_current`: the page itself, or the last one of the pages that replaced it. None where
    /// Python says that the Source is unavailable.
    fn current(&self, path: String, decided: &mut BTreeSet<String>) -> Result<Option<&Page>, Reason> {
        let keys = &self.corpus.reader.state.names.identity_keys;
        let mut path = path;
        // The id that the next page must hold, and the one that it must say it replaces.
        let mut expected: Option<(String, String)> = None;
        let mut seen = HashSet::new();
        for _ in 0..=self.rules.hops {
            let page = self.corpus.page(&path)?;
            let id = page.map(|page| receipts::page_id(&page.front, keys)).transpose()?.flatten();
            if let Some((own, replaced)) = &expected {
                if id.as_ref() != Some(own) {
                    // Python looks for the page that has the id now among all that the vault captured.
                    return if self.corpus.reader.owners(own)?.0.is_empty() { Ok(None) } else { Err(Reason::Replaced) };
                }
                let names = page.and_then(|page| match page.front.get("supersedes") {
                    Some(Y::Str(reference)) => receipts::named_id(self.rules, reference),
                    _ => None,
                });
                if names != Some(replaced.as_str()) {
                    return Ok(None);
                }
            }
            let page = page.ok_or(Reason::PageUnported)?;
            if !self.corpus.single_ends(&path)? {
                return Err(Reason::PageUnported);
            }
            decided.insert(path.clone());
            let captured = selects(&self.rules.types.captured, &page.front)?;
            let Some(id) = id.filter(|_| captured) else {
                return Ok(if expected.is_none() { Some(page) } else { None });
            };
            // The rules of a protected original are not ported.
            if path.contains('%') || path.to_lowercase().contains(&self.rules.protected) {
                return Err(Reason::PageUnported);
            }
            // Python compares the page with one beside it that could describe the same original.
            let bare = key_of(&path);
            for beside in [format!("{bare}{}", self.rules.notes_suffix), format!("{path}.md")] {
                if self.corpus.entry(&beside)? != Entry::Nothing {
                    return Err(Reason::PageUnported);
                }
            }
            if !seen.insert(id.clone()) {
                return Ok(None);
            }
            match receipts::read(self.corpus, self.rules, &id)? {
                Receipt::Absent => return Ok(Some(page)),
                Receipt::Unreadable => return Ok(None),
                Receipt::Read { id: new, path: at } => {
                    if at.contains("://") || at.is_empty() {
                        return Err(Reason::Replaced);
                    }
                    path = if at.ends_with(".md") { at } else { format!("{at}.md") };
                    expected = Some((new, id));
                }
            }
        }
        Ok(None)
    }

    fn finding(&self, page: &Page, unresolved: &[String], decided: BTreeSet<String>) -> Result<Finding, Reason> {
        let listed = &unresolved[..unresolved.len().min(self.rules.listed_claims)];
        let id = receipts::page_id(&page.front, &self.corpus.reader.state.names.identity_keys)?;
        let material = std::iter::once(id.as_deref().unwrap_or(&page.path)).chain(unresolved.iter().map(String::as_str));
        let mut text = String::new();
        J::Arr(material.map(J::str).collect()).write_compact(&mut text, false);
        let count = unresolved.len();
        Ok(Finding {
            category: "unresolved_source_citation",
            severity: "warn",
            path: page.path.clone(),
            detail: format!(
                "{count} explicit source citation{} not resolve to captured material.",
                if count == 1 { " does" } else { "s do" }
            ),
            proposed_fix: Some(
                "Capture the original material as governed Source or Evidence and update the citation, or explicitly remove \
                 the unsupported citation. Do not reconstruct an original from this derivative."
                    .to_owned(),
            ),
            paths: Vec::new(),
            meta: Some(J::obj([
                ("unresolved_sources", J::Arr(listed.iter().map(|claim| J::Str(self.bounded(claim))).collect())),
                ("unresolved_source_count", J::Int(count as i64)),
                ("unresolved_sources_truncated", J::Bool(listed.len() < count)),
                ("finding_id", J::Str(sha256::hex_digest(text.as_bytes()))),
            ])),
            decided_by: decided.into_iter().collect(),
        })
    }

    /// `source_closure._bounded_value`.
    fn bounded(&self, value: &str) -> String {
        if value.len() <= self.rules.claim_bytes {
            return value.to_owned();
        }
        let mut end = self.rules.claim_bytes - "…".len();
        while !value.is_char_boundary(end) {
            end -= 1;
        }
        format!("{}…", &value[..end])
    }
}

/// `source_closure._EXTERNAL_LOCATOR`: an address, not a page. Python's `re.IGNORECASE` takes four letters more.
fn external(target: &str) -> bool {
    let letter = |c: char| c.is_ascii_alphabetic() || matches!(c, 'ı' | 'İ' | 'ſ' | '\u{212a}');
    target.split_once(':').is_some_and(|(scheme, _)| {
        scheme.starts_with(letter) && scheme.chars().all(|c| letter(c) || c.is_ascii_digit() || matches!(c, '+' | '.' | '-'))
    })
}
