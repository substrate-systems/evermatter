//! Captured Sources whose DOI names another work, and corrections that lead to no page
//! (`audit._check_source_identity_conflicts`, `audit._check_unanswered_corrections`).

use std::collections::{BTreeSet, HashMap};

use crate::audit::corpus::{Corpus, Entry};
use crate::audit::finding::{Finding, Outcome};
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::silence;
use crate::yaml::Y;

use super::citations::{text_of, truthy};
use super::receipts::{self, Receipt};
use super::{fill, selects, Rules};

/// How many DOIs of a kind a sentence names (`document_identity.finding`).
const NAMED: usize = 3;

pub fn conflicts(corpus: &Corpus, rules: &Rules) -> Result<Outcome, Reason> {
    let mut findings = Vec::new();
    for page in corpus.pages()? {
        let Some(check @ Y::Map(_)) = page.front.get("identity_check") else { continue };
        let conflict = matches!(check.get("state"), Some(Y::Str(state)) if *state == rules.conflict);
        if !conflict || !selects(&rules.types.captured, &page.front)? {
            continue;
        }
        corpus.live()?;
        if !corpus.single_ends(&page.path)? {
            return Err(Reason::PageUnported);
        }
        let id = receipts::page_id(&page.front, &corpus.reader.state.names.identity_keys)?;
        if let Some(id) = &id {
            // A receipt that cannot be read is no fault of this Source either.
            if corpus.entry(&receipts::path_of(corpus, id)?)? != Entry::Nothing {
                continue;
            }
        }
        let dois = |key: &str| -> Result<Vec<String>, Reason> {
            match check.get(key) {
                Some(Y::Seq(items)) => items.iter().map(text_of).collect(),
                _ => Ok(Vec::new()),
            }
        };
        let (claimed, declared, printed) = (dois("claimed_dois")?, dois("declared_dois")?, dois("printed_dois")?);
        let first = |dois: &[String]| dois[..dois.len().min(NAMED)].join(", ");
        let (says, named) = match declared.is_empty() {
            true => ("prints", first(&printed)),
            false => ("declares", first(&declared)),
        };
        let mut shown = BTreeSet::new();
        for doi in declared.iter().chain(&printed) {
            shown.insert(fold::lower(doi).ok_or(Reason::PageUnported)?);
        }
        let reference = id.map_or_else(|| page.path.clone(), |id| format!("{}{id}", rules.ref_written));
        let mut values = HashMap::from([("ref", reference)]);
        let template = match shown.pop_first().filter(|_| shown.is_empty()) {
            Some(doi) => {
                values.insert("doi", doi);
                &rules.one_doi
            }
            None => &rules.other_dois,
        };
        let listed = |key: &str| match check.get(key) {
            Some(Y::Seq(items)) if !items.iter().any(timed) => Ok(J::Arr(items.iter().map(Y::to_json).collect())),
            None => Ok(J::Arr(Vec::new())),
            Some(value) if !truthy(value) => Ok(J::Arr(Vec::new())),
            // Python makes a list of the letters of a text, and an error of a number.
            Some(_) => Err(Reason::PageUnported),
        };
        findings.push(Finding {
            category: "source_identity_conflict",
            severity: "warn",
            path: page.path.clone(),
            detail: format!("The PDF {says} {named}, but the url names {}", first(&claimed)),
            proposed_fix: Some(fill(template, &values)?),
            paths: Vec::new(),
            meta: Some(J::obj([
                ("state", J::str(&rules.conflict)),
                ("claimed_dois", listed("claimed_dois")?),
                ("declared_dois", listed("declared_dois")?),
                ("printed_dois", listed("printed_dois")?),
            ])),
            decided_by: Vec::new(),
        });
    }
    Ok(Outcome { findings, ..Outcome::default() })
}

/// Whether a value holds a time, which JSON has no form for.
fn timed(value: &Y) -> bool {
    match value {
        Y::Time(_) => true,
        Y::Seq(items) => items.iter().any(timed),
        Y::Map(entries) => entries.iter().any(|(_, value)| timed(value)),
        _ => false,
    }
}

/// `source_corrections.unanswered_receipts`.
pub fn unanswered(corpus: &Corpus, rules: &Rules) -> Result<Outcome, Reason> {
    let any = receipts::path_of(corpus, "none")?;
    let folder = any.rsplit_once('/').ok_or(Reason::VaultLayout)?.0;
    let mut replaced = BTreeSet::new();
    for name in corpus.names_in(folder)? {
        if let Some(name) = name.strip_suffix(".json") {
            replaced.extend(silence::identity(name).map_err(|_| Reason::Replaced)?);
        }
    }
    let gone = |id: &str| Ok(corpus.reader.owners(id)?.0.is_empty());
    let mut findings = Vec::new();
    for id in replaced {
        corpus.live()?;
        let successor = match receipts::read(corpus, rules, &id)? {
            Receipt::Absent => continue,
            Receipt::Unreadable => None,
            Receipt::Read { id: new, path } => {
                if at(corpus, &path)? == Some(new.clone()) {
                    continue;
                }
                Some(new)
            }
        };
        corpus.derived()?;
        if gone(&id)? || !successor.as_deref().map_or(Ok(true), gone)? {
            continue;
        }
        let (detail, fix) = match successor {
            Some(_) => (
                "the replacement is gone, so neither the corrected Source nor its replacement answers",
                "Restore the replacement page from the trash or a backup.",
            ),
            None => (
                "the receipt cannot be read, so nothing leads from the corrected Source to its replacement, which still \
                 answers by itself",
                "Restore the named file from a backup.",
            ),
        };
        findings.push(Finding {
            category: "source_correction_unanswered",
            severity: "warn",
            path: receipts::path_of(corpus, &id)?,
            detail: detail.to_owned(),
            proposed_fix: Some(fix.to_owned()),
            paths: Vec::new(),
            meta: Some(J::obj([("source_ref", J::Str(format!("{}{id}", rules.ref_written)))])),
            decided_by: corpus.reader.owners(&id)?.0.into_iter().collect(),
        });
    }
    Ok(Outcome { findings, ..Outcome::default() })
}

/// `source_corrections._identity_at`: the id of the page at the path that a receipt names.
fn at(corpus: &Corpus, path: &str) -> Result<Option<String>, Reason> {
    if let Some(page) = corpus.page(path)? {
        return receipts::page_id(&page.front, &corpus.reader.state.names.identity_keys);
    }
    let plain = !path.is_empty() && path.split('/').all(|part| !matches!(part, "" | "." | "..")) && !path.contains('\0');
    if !plain || corpus.reader.stored(path)? || corpus.entry(path)? != Entry::Nothing {
        return Err(Reason::Replaced);
    }
    Ok(None)
}
