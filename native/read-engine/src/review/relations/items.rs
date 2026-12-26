//! The items of the queue: which candidates of a page are open, and how the reply shows them.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::Path;

use crate::calendar::{self, Day};
use crate::connect::{plain, Menus, View};
use crate::held::Root;
use crate::json::J;
use crate::links;
use crate::protocol::Reason;
use crate::read;
use crate::review::decisions::{self, Ledger, Signal};

use super::makers::{Batch, Proposal};
use super::sources::Source;
use super::{Filtered, Part};

/// The groups of the reply, and what the queue says of them.
#[derive(Default)]
pub struct Groups {
    pub shown: Vec<J>,
    pub items: i64,
    pub scanned: i64,
    pub filtered: Filtered,
    /// A page has more items than it shows.
    pub cut: bool,
}

/// The makers whose candidates name one page by one relation once.
const ONCE: usize = 3;

pub struct Items<'v, 'a> {
    view: &'v mut View<'a>,
    part: &'a Part,
    menus: Menus<'a>,
    ledger: Ledger<'a>,
    today: Day,
    root: Root,
}

impl<'v, 'a> Items<'v, 'a> {
    pub fn new(view: &'v mut View<'a>, part: &'a Part) -> Result<Items<'v, 'a>, Reason> {
        let (reader, pages) = (view.reader, view.pages);
        Ok(Items {
            menus: Menus { reader, pages, menu: &part.menu, kinds: HashMap::new(), held: HashMap::new() },
            ledger: Ledger::read(&part.decisions)?,
            today: calendar::iso_date(&part.today).ok_or(Reason::BadFrame)?,
            root: Root::open(Path::new(&reader.state.vault.root)).map_err(|_| Reason::VaultLayout)?,
            view,
            part,
        })
    }

    /// The first `most` pages that have an open candidate. `named` gets each page that a group shows or counts.
    pub fn groups(&mut self, sources: &[Source], batch: &mut Batch, most: usize, named: &mut BTreeSet<String>) -> Result<Groups, Reason> {
        let mut groups = Groups::default();
        for source in sources {
            if groups.shown.len() >= most {
                break;
            }
            groups.scanned += 1;
            let proposals = distinct(batch.of.remove(&source.path).unwrap_or_default(), &self.part.makers[..ONCE]);
            let items = self.items(source, proposals, &batch.placeholders, &mut groups)?;
            if items.is_empty() {
                continue;
            }
            plain(&self.root, &source.path)?;
            named.insert(source.path.clone());
            groups.items += items.len() as i64;
            groups.shown.push(J::obj([
                ("path", J::str(&source.path)),
                ("title", J::str(&source.title)),
                ("content_hash", J::str(&source.sha256)),
                ("items", J::Arr(items)),
                ("source_path", J::str(&source.path)),
                ("source_content_hash", J::str(&source.sha256)),
            ]));
        }
        Ok(groups)
    }

    fn items(&mut self, source: &Source, proposals: Vec<Proposal>, placeholders: &HashSet<String>, groups: &mut Groups) -> Result<Vec<J>, Reason> {
        let mut shown = Vec::new();
        let mut joined: Option<HashSet<String>> = None;
        for proposal in proposals {
            self.view.reader.control.stop_reason().map_or(Ok(()), Err)?;
            let bare = self.view.config.spelling(&proposal.relation)?.bare;
            if bare && joined.is_none() && !proposal.authored {
                joined = Some(self.view.joined(&source.path)?);
            }
            // A relation with a meaning of its own, in either direction, leaves nothing to say for a plain one.
            if proposal.authored || (bare && joined.as_ref().is_some_and(|joined| joined.contains(&proposal.to))) {
                groups.filtered.authored += 1;
                continue;
            }
            if placeholders.contains(&proposal.to) {
                groups.filtered.placeholder += 1;
                continue;
            }
            let named = self.named(source, &proposal)?;
            if self.ledger.state(&named.id, &named.fingerprint, self.today)?.0 != decisions::STATES[0] {
                groups.filtered.decided += 1;
                continue;
            }
            if shown.len() >= self.part.caps.items {
                // It tells that there is more, and takes no menu, which could send the call back.
                groups.cut = true;
                continue;
            }
            shown.push(self.item(source, proposal, named, bare)?);
        }
        Ok(shown)
    }

    /// The names of a candidate, by which a decision finds it.
    fn named(&self, source: &Source, proposal: &Proposal) -> Result<Named, Reason> {
        let Proposal { to, relation, method, evidence, .. } = proposal;
        let id = decisions::item_id(&format!("relation:{}|{to}|{relation}|{method}", source.path), None, None);
        let signal = J::obj([
            ("page_signal_version", J::str(&source.version)),
            ("method", J::str(*method)),
            ("relation_type", J::str(relation)),
            ("to", J::str(to)),
            ("evidence", evidence.clone()),
        ]);
        let version = decisions::short(&signal.canonical(), 16);
        let reader = self.view.reader;
        let (from, other) = (self.part.decisions.target(reader, &source.path)?, self.part.decisions.target(reader, to)?);
        let signals = vec![Signal { category: (*method).to_owned(), version: version.clone(), related: vec![to.clone()] }];
        // The version of the signal stands for its text (`_candidate_fingerprint` passes both).
        let fingerprint = decisions::fingerprint(&from, &[relation.clone()], signals, &[other]);
        Ok(Named { id, fingerprint, version, target: from })
    }

    fn item(&mut self, source: &Source, proposal: Proposal, named: Named, bare: bool) -> Result<J, Reason> {
        let Proposal { to, relation, method, evidence, internal, .. } = proposal;
        plain(&self.root, &to)?;
        let label = &self.view.config.spelling(&relation)?.label;
        let reference = format!("{}{}", self.part.review, named.id);
        let short = read::part_id(&links::stored(&reference), &named.fingerprint);
        // A candidate that says only that two pages are connected names no relation, and shows the ones that fit.
        let told = |text: &str| if bare { J::Null } else { J::str(text) };
        let mut item = vec![
            ("review_id", J::Str(named.id)),
            ("ref", J::Str(reference)),
            ("fingerprint", J::Str(named.fingerprint)),
            ("from", J::str(&source.path)),
            ("to", J::str(&to)),
            ("relation_type", told(&relation)),
            ("relation_label", told(label)),
            ("method", J::str(method)),
            ("evidence", evidence),
            ("target_ref", J::Str(named.target)),
            ("state", J::str(decisions::STATES[0])),
            ("signal_version", J::Str(named.version)),
            ("source_path", J::str(&source.path)),
            ("bullet", told(&format!("- {relation} [[{}]]", to.strip_suffix(".md").unwrap_or(&to)))),
        ];
        if bare {
            item.push(("options", J::Arr(self.menus.between(&source.path, &to)?)));
            item.push(("when_none_is_stated", J::str(&self.part.unstated)));
        }
        item.extend(internal.map(|internal| ("internal_evidence", internal)));
        item.push(("source_content_hash", J::str(&source.sha256)));
        // `review_ids.mark_items` adds it to each item last.
        item.push(("id", J::Str(short)));
        Ok(J::obj(item))
    }
}

struct Named {
    id: String,
    fingerprint: String,
    version: String,
    /// The reference of the page that would write the relation.
    target: String,
}

/// The candidates of one page without those that say the same again: among the makers `once` by page and relation, and
/// then among all by the maker too (`_dedupe_candidates`).
fn distinct(proposals: Vec<Proposal>, once: &[String]) -> Vec<Proposal> {
    let (mut pairs, mut all) = (HashSet::new(), HashSet::new());
    let fresh = |held: &Proposal| {
        let pair = (held.to.clone(), held.relation.clone());
        let first = !once.iter().any(|maker| maker == held.method) || pairs.insert(pair.clone());
        first && all.insert((pair, held.method))
    };
    proposals.into_iter().filter(fresh).collect()
}
