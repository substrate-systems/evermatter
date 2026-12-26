//! `audit._check_name_drift`: one finding for the vault while a page has a file name that no longer follows its title.
//! The scan and the planning of the names are those of `inspect_name_drift`.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::Deserialize;

use crate::drift::listing::summary;
use crate::drift::scan::{Page, Scan, State as Verdict};
use crate::drift::State as Drift;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{self, Vault};
use crate::search;
use crate::sha256;
use crate::store::{Control, Window};

use super::super::corpus::Corpus;
use super::super::finding::Finding;
use super::{now, Stamp};

pub const CATEGORY: &str = "name_drift";

/// The day of a finding that no date makes due (`datetime.date.min`).
const FIRST_DAY: &str = "0001-01-01";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// What `inspect_name_drift` takes for the same scan.
    drift: Drift,
    /// The minute in which the worker looked at its clock, as the finding writes it.
    scanned_at: String,
    /// How many pages one call renames.
    batch: usize,
    /// The file of the remembered refusals, as it was before the worker read it.
    refusals: String,
    was: Option<Stamp>,
}

impl std::fmt::Debug for Rules {
    fn fmt(&self, out: &mut std::fmt::Formatter) -> std::fmt::Result {
        out.debug_struct("Rules").field("scanned_at", &self.scanned_at).finish_non_exhaustive()
    }
}

impl Rules {
    /// The frame states the vault's folders once, for its read.
    pub fn place(&mut self, vault: &Vault) {
        self.drift.corpus.managed.clone_from(&vault.managed_prefix);
        self.drift.corpus.layers.clone_from(&vault.layer_roots);
    }

    /// The refusals are still those that the worker read.
    pub fn inert(&self) -> Result<(), Reason> {
        if now(&self.refusals)? == self.was { Ok(()) } else { Err(Reason::PageUnported) }
    }
}

/// A write that waits may give a page another name than its row has. Before the store opens, as `drift::serve` asks it.
pub fn settled(window: &mut Window, state: &read::State, control: &Control) -> Result<(), Reason> {
    match window.granted(Path::new(&state.store.deferred_index)) {
        true => read::recall_settled(window, state, control),
        // Nothing has waited yet, and the call has asked for the worker's own mark.
        false => Ok(()),
    }
}

pub fn check(corpus: &Corpus, own: &Rules, search: &search::State) -> Result<Vec<Finding>, Reason> {
    let (reader, item) = (corpus.reader, &own.drift.item);
    if reader.stored(&item.anchor)? != item.reference.is_some() {
        return Err(Reason::VaultLayout);
    }
    let (Some(reference), Some(call)) = (&item.reference, &item.call) else {
        // Without the page that holds the item there is no finding, whatever the names are.
        return Ok(Vec::new());
    };
    search::current(reader, search)?;
    reader.titles_whole()?;
    // A page whose rows failed has old ones, which a count may not take.
    corpus.derived()?;
    let scan = Scan {
        root: PathBuf::from(&reader.state.vault.root),
        corpus: &own.drift.corpus,
        rules: own.drift.rules.as_ref().ok_or(Reason::PageUnported)?,
        remembered: &own.drift.remembered,
        control: corpus.control,
    };
    let pages = scan.pages(reader.conn).map_err(|reason| match reason {
        Reason::StoreError => corpus.control.refusal(reason),
        _ => reason,
    })?;
    counted(corpus, own, &pages)?;
    Ok(finding(own, &pages, reference, call).into_iter().collect())
}

/// Each page that the counts hold decides the reply, and so does each page by which a refusal holds.
fn counted(corpus: &Corpus, own: &Rules, pages: &[Page]) -> Result<(), Reason> {
    let mut counted = corpus.counted.borrow_mut();
    for page in pages {
        counted.push(page.path.clone());
        let referrers = own.drift.remembered.get(&page.path).and_then(|refused| refused.referrers());
        for path in referrers.into_iter().flat_map(|referrers| referrers.keys()) {
            // One that is gone lifts the refusal, and has nothing to withhold.
            if corpus.reader.stored(path)? {
                counted.push(path.clone());
            }
        }
    }
    Ok(())
}

/// `name_drift.finding`.
fn finding(own: &Rules, pages: &[Page], reference: &str, call: &str) -> Option<Finding> {
    let count = |verdict: Verdict| pages.iter().filter(|page| page.state == verdict).count();
    let [drifted, untitled, refused] = [Verdict::Drifted, Verdict::Untitled, Verdict::Refused].map(count);
    if drifted == 0 {
        return None;
    }
    let mut codes: BTreeMap<&str, i64> = BTreeMap::new();
    for page in pages.iter().filter(|page| page.state == Verdict::Refused) {
        *codes.entry(&page.code).or_default() += 1;
    }
    let named = pages.iter().filter(|page| page.state == Verdict::Drifted);
    let named: String = named.map(|page| format!("{}\0{}\n", page.path, page.planned)).collect();
    let mut signal = sha256::hex_digest(named.as_bytes());
    signal.truncate(16);
    let number = |count: usize| J::Int(count as i64);
    Some(Finding {
        category: CATEGORY,
        severity: "info",
        path: own.drift.item.anchor.clone(),
        detail: format!(
            "As of {}, {} Propose the next batch of up to {} to the user as one preview, then apply it on their yes: {call}",
            own.scanned_at,
            summary(drifted, untitled, refused, &codes),
            own.batch.min(drifted)
        ),
        meta: Some(J::obj([
            ("review_partition", J::str(CATEGORY)),
            ("due_since", J::str(FIRST_DAY)),
            ("signal_version", J::Str(signal)),
            ("drifted", number(drifted)),
            ("untitled", number(untitled)),
            ("refused", number(refused)),
            ("refused_codes", J::obj(codes.iter().map(|(code, count)| (*code, J::Int(*count))))),
            ("scanned_at", J::str(own.scanned_at.as_str())),
            ("batch_pages", number(own.batch)),
            ("review_ref", J::str(reference)),
            ("call", J::str(call)),
        ])),
        ..Finding::default()
    })
}
