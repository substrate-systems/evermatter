//! One finding on a page by its reference, for a finding whose stored entry one page settles
//! (`attention._item_from_projection`).
//!
//! The entry only says where to look. The page is checked again, and the item is the one that it gives now. Where the
//! page gives another one or none, Python looks through the whole vault, and so the call goes back.

use std::collections::{BTreeSet, HashMap};

use serde::Deserialize;

use crate::audit::corpus::{Asks, Corpus, Held, Taken};
use crate::audit::{self, dates, links};
use crate::calendar;
use crate::json::J;
use crate::links as references;
use crate::protocol::Reason;
use crate::read::{self, Reader};
use crate::review::decisions::{self, Ledger};
use crate::review::page::Loader;
use crate::review::queue::{ranked, Config, Finding, Named, Queue};
use crate::store::Window;

use super::stored::{Entries, Rules as Stored};

/// The category that only the links of the whole vault settle.
const LINEAGE: &str = "supersession_integrity";

/// The `signals` part of `state.review_item`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct State {
    /// False where a page can stand under two paths, because the vault moved away from a folder.
    served: bool,
    /// The access file, by a frame that refuses when it makes a page read-only or hides one.
    access: read::Access,
    /// The checks' own state, with the day in UTC.
    audit: audit::State,
    queue: Config,
    pub decisions: decisions::Config,
    pub stored: Stored,
    /// The defects of a chain that its page alone shows (`due_state.DELTA_DEFECTS`).
    defects: Vec<String>,
}

/// The item, and each page that it rests on.
pub struct Item {
    /// The keys of `AttentionItem.as_dict`.
    pub shown: J,
    pub path: String,
    pub target: String,
    /// The pages that its reasons relate, in their order.
    pub related: Vec<String>,
    pub pages: BTreeSet<String>,
}

impl State {
    pub fn inert(&self) -> Result<(), Reason> {
        if self.served { self.access.inert() } else { Err(Reason::UpkeepDue) }
    }

    /// The item with this id, whose fingerprint is `expected` when the caller names one.
    pub fn item(
        &self, id: &str, expected: Option<&str>, reader: &Reader, loader: &Loader, window: &Window, ledger: &Ledger,
    ) -> Result<Item, Reason> {
        let (category, path) = named(&self.stored.read(reader)?, &self.decisions.review_ref(id), expected)?;
        let findings = self.findings(&category, &path, loader, window)?;
        let kept: Vec<&Finding> = findings.iter().map(|(finding, _)| finding).collect();
        let today = calendar::iso_date(&self.audit.common.today).ok_or(Reason::BadFrame)?;
        let queue = Queue { reader, control: reader.control, config: &self.queue, decisions: &self.decisions, today };
        let mut targets = HashMap::new();
        for path in kept.iter().flat_map(|finding| std::iter::once(&finding.path).chain(&finding.paths)) {
            targets.insert(path.as_str(), self.decisions.target(reader, path)?);
        }
        for item in &ranked(&self.queue, &kept)?.0 {
            let name = Named::of(&queue, item, &targets)?;
            if name.id != id || name.categories != [category.as_str()] {
                continue;
            }
            if expected.is_some_and(|expected| expected != name.fingerprint) {
                break;
            }
            let standing = ledger.state(&name.id, &name.fingerprint, today)?;
            // Who names an item still sees one of a family that is quiet or off, and is told so.
            let dispositions = ledger.dispositions()?;
            let mut shown = queue.shown(item, &name, standing, dispositions.get(&category), "")?;
            if let J::Obj(entries) = &mut shown {
                // Only a list tells when it first showed an item.
                entries.retain(|(key, _)| key != "first_surfaced_at");
            }
            let reasons = || item.reasons.iter().map(|(_, _, finding)| *finding);
            // A reason can name further pages that are no part of what identifies the item.
            let more = |finding: &Finding| match finding.meta.iter().find(|(key, _)| key == "pages") {
                None | Some((_, J::Null)) => Ok(Vec::new()),
                Some((_, J::Arr(pages))) => pages.iter().map(|page| if let J::Str(page) = page { Ok(page.clone()) } else { Err(Reason::PageUnported) }).collect(),
                Some(_) => Err(Reason::PageUnported),
            };
            let mut related: Vec<String> = Vec::new();
            for finding in reasons() {
                related.extend(finding.paths.iter().cloned());
                related.extend(more(finding)?);
            }
            let beside = findings.iter().flat_map(|(_, beside)| beside.iter().cloned());
            let pages = beside.chain(related.iter().cloned()).chain([path.clone()]).collect();
            return Ok(Item { shown, target: name.target, path, related, pages });
        }
        Err(Reason::DueStateBehind)
    }

    /// `due_state.recheck_page`: what the category's check finds on this page, each with further pages that decided it.
    fn findings(&self, category: &str, path: &str, loader: &Loader, window: &Window) -> Result<Vec<(Finding, Vec<String>)>, Reason> {
        let lineage = category == LINEAGE;
        let asks = Asks { names: lineage, faults: false };
        let mut corpus = Corpus::new(loader, &self.audit.common, window, None, asks)?;
        // The store has the page, and no successor speaks for it.
        let known = read::served_path(path, loader.reader.state) && corpus.managed(path).is_some() && !corpus.reserved(path)?;
        if !known || !corpus.owned(path)? || loader.silence.covers(path) {
            return Err(Reason::NameUnresolved);
        }
        let (bytes, revision) = loader.row(path)?.ok_or(Reason::NameUnresolved)?;
        let mut held = Held::default();
        if lineage {
            // Python's check of one page still finds the page that a link names in the whole vault.
            corpus.names()?;
            held.names = corpus.held.take().ok_or(Reason::BadFrame)?.names;
        }
        corpus.add(&mut held, path.to_owned(), revision, Some(bytes), Taken { page: true, name: false })?;
        corpus.held.set(held).map_err(|_| Reason::BadFrame)?;
        let today = calendar::iso_date(&self.audit.common.today).ok_or(Reason::BadFrame)?;
        let found = if lineage {
            let rules = self.audit.links.as_ref().ok_or(Reason::BadFrame)?;
            let mut found = links::lineage::supersession(&corpus, rules)?.findings;
            let told = |finding: &audit::finding::Finding| match finding.told("defect") {
                Some(J::Str(defect)) => self.defects.contains(defect),
                _ => false,
            };
            found.retain(told);
            found
        } else {
            let statements = [dates::statements::PREDICTIONS, dates::statements::QUESTIONS];
            let category = statements.into_iter().find(|name| *name == category).ok_or(Reason::NotPorted)?;
            let state = self.audit.dates.as_ref().ok_or(Reason::BadFrame)?;
            dates::inert(state)?;
            let rules = state.statements.as_ref().ok_or(Reason::RegistrySkew)?;
            dates::statements::check(&corpus, state, rules, today, category)?
        };
        Ok(found.into_iter().map(ranking).collect())
    }
}

/// The finding as the queue takes it.
fn ranking(found: audit::finding::Finding) -> (Finding, Vec<String>) {
    let meta = match found.meta {
        Some(J::Obj(meta)) => meta,
        _ => Vec::new(),
    };
    let (category, severity) = (found.category.to_owned(), found.severity.to_owned());
    (Finding { category, severity, path: found.path, paths: found.paths, detail: found.detail, meta }, found.decided_by)
}

/// `due_state.stored_identity`: the category and the page of the one stored entry with this reference.
fn named(entries: &Entries, reference: &str, expected: Option<&str>) -> Result<(String, String), Reason> {
    let wanted = references::stored(reference);
    let mut found: Option<(&str, &str, &str)> = None;
    for (category, entries) in &entries.0 {
        for entry in entries.iter().filter(|entry| !entry.fingerprint.is_empty() && references::stored(&entry.reference) == wanted) {
            let entry = (category.as_str(), entry.fingerprint.as_str(), entry.path.as_str());
            // Python drops a reference that two entries share, and of two alike it takes the first in its own order.
            if found.is_some_and(|found| found != entry) {
                return Err(Reason::DueStateBehind);
            }
            found = Some(entry);
        }
    }
    let (category, fingerprint, path) = found.ok_or(Reason::DueStateBehind)?;
    if expected.is_some_and(|expected| expected != fingerprint) {
        return Err(Reason::DueStateBehind);
    }
    Ok((category.to_owned(), path.to_owned()))
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use super::super::stored::Entry;
    use super::*;

    fn entries(rows: &[(&str, &str, &str, &str)]) -> Entries {
        let mut held: BTreeMap<String, Vec<Entry>> = BTreeMap::new();
        for (category, reference, fingerprint, path) in rows {
            let [reference, fingerprint, path] = [reference, fingerprint, path].map(|text| (*text).to_owned());
            held.entry((*category).to_owned()).or_default().push(Entry { reference, fingerprint, path, component: false });
        }
        Entries(held)
    }

    /// An entry that another shares its reference with is none: which of them Python would take, no entry says.
    #[test]
    fn one_stored_entry_names_the_page() {
        let one = ("dated", "exomem://review/a", "f", "Shelf/a.md");
        let reference = "evermatter://review/a";
        let found = Ok(("dated".to_owned(), "Shelf/a.md".to_owned()));
        assert_eq!(named(&entries(&[one, ("dated", "exomem://review/b", "g", "Shelf/b.md")]), reference, None), found);
        assert_eq!(named(&entries(&[one, one]), reference, Some("f")), found);
        assert_eq!(named(&entries(&[one, ("dated", "exomem://review/a", "", "Shelf/b.md")]), reference, None), found);
        for other in [("aged", one.1, "f", one.3), ("dated", one.1, "g", one.3), ("dated", one.1, "f", "Shelf/b.md")] {
            assert_eq!(named(&entries(&[one, other]), reference, None), Err(Reason::DueStateBehind));
        }
        assert_eq!(named(&entries(&[one]), reference, Some("g")), Err(Reason::DueStateBehind));
        assert_eq!(named(&entries(&[one]), "evermatter://review/c", None), Err(Reason::DueStateBehind));
    }
}
