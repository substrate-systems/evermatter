use std::cmp::{Ordering, Reverse};
use std::collections::{BTreeMap, BinaryHeap, HashMap, HashSet};
use std::sync::Arc;

use roaring::RoaringBitmap;

use crate::bitmap::Bitmap;
use crate::catalogue::{Page, Snapshot};
use crate::statistics::{Counts, Delta};
use crate::{Error, TermId};

// The Okapi parameters of the admitted Python scorer.
const K1: f64 = 1.5;
const B: f64 = 0.75;

pub(crate) type UnitRow = (String, i64, i64);

pub(crate) struct RankQuery {
    pub(crate) tokens: Vec<String>,
    pub(crate) k: isize,
    pub(crate) idf_floor: f64,
    pub(crate) min_matched_terms: i64,
    pub(crate) term_units: Option<Vec<UnitRow>>,
    pub(crate) corroboration_tokens: Option<Vec<String>>,
    pub(crate) corroboration_groups: Option<Vec<Vec<String>>>,
    pub(crate) exclude_navigation: bool,
    pub(crate) exclude_raw: bool,
    pub(crate) allowed_ids: Option<Vec<u32>>,
}

pub(crate) struct Selected {
    snapshot: Arc<Snapshot>,
    scope: usize,
    ids: Bitmap,
    pub(crate) counts: Counts,
}

impl Selected {
    pub(crate) fn admit(
        snapshot: Arc<Snapshot>,
        ids: Vec<u32>,
        vault_scope: bool,
    ) -> Result<Self, Error> {
        let scope = vault_scope as usize;
        let scoped = &snapshot.scopes[scope];
        let mut admitted = Bitmap::default();
        for id in ids {
            if scoped.contains(id) {
                admitted.set(id, true);
            }
        }
        let mut delta = Delta::default();
        let mut counts = if admitted.len() <= scoped.len() / 2 {
            for id in admitted.iter() {
                Self::count(&snapshot, id, true, &mut delta)?;
            }
            Counts::default()
        } else {
            for id in scoped.without(&admitted) {
                Self::count(&snapshot, id, false, &mut delta)?;
            }
            snapshot.whole[scope].clone()
        };
        counts.apply(delta)?;
        Ok(Self {
            snapshot,
            scope,
            ids: admitted,
            counts,
        })
    }

    pub(crate) fn advance(
        snapshot: Arc<Snapshot>,
        previous: &Self,
        removed: Vec<u32>,
        added: Vec<u32>,
    ) -> Result<Self, Error> {
        let same = Arc::ptr_eq(&snapshot.token, &previous.snapshot.token);
        if !same {
            if !snapshot
                .previous
                .as_ref()
                .is_some_and(|parent| Arc::ptr_eq(parent, &previous.snapshot.token))
            {
                return Err(Error::Snapshot);
            }
            let removed: HashSet<_> = removed.iter().copied().collect();
            // Reusing a prior bit for a replaced ID would let the new row inherit the old page's admission.
            if snapshot
                .changed
                .iter()
                .any(|id| previous.ids.contains(id) && !removed.contains(&id))
            {
                return Err(Error::RemovedIds);
            }
        }
        let mut ids = previous.ids.clone();
        let mut counts = previous.counts.clone();
        let mut delta = Delta::default();
        for id in removed {
            if ids.set(id, false) {
                Self::count(&previous.snapshot, id, false, &mut delta)?;
            }
        }
        let scope = previous.scope;
        for id in added {
            if snapshot.scopes[scope].contains(id) && ids.set(id, true) {
                Self::count(&snapshot, id, true, &mut delta)?;
            }
        }
        counts.apply(delta)?;
        Ok(Self {
            snapshot,
            scope,
            ids,
            counts,
        })
    }

    fn count(snapshot: &Snapshot, id: u32, add: bool, delta: &mut Delta) -> Result<(), Error> {
        let page = snapshot.pages.get(&id).ok_or(Error::Counts)?;
        delta.document(page.length, &page.body, add);
        Ok(())
    }

    pub(crate) fn document_frequencies(&self, terms: Vec<String>) -> BTreeMap<String, u64> {
        terms
            .into_iter()
            .map(|word| {
                let frequency = self
                    .snapshot
                    .term_id(&word)
                    .map_or(0, |id| self.counts.frequency(id));
                (word, frequency)
            })
            .collect()
    }

    pub(crate) fn bytes_by_structure(&self) -> BTreeMap<&'static str, usize> {
        // The catalogue is owned by reference and accounted for by Catalogue.
        BTreeMap::from([
            ("admitted", self.ids.bytes()),
            ("frequencies", self.counts.frequency_bytes()),
            ("histogram", self.counts.histogram_bytes()),
        ])
    }

    pub(crate) fn rank(&self, query: RankQuery) -> Result<Vec<(String, f64)>, Error> {
        if !query.idf_floor.is_finite() {
            return Err(Error::Score);
        }
        let avg = self.counts.average_length();
        if query.k <= 0 || query.tokens.is_empty() || avg == 0.0 {
            return Ok(Vec::new());
        }
        let k = query.k as usize;
        let query_terms: Vec<_> = query
            .tokens
            .iter()
            .filter_map(|word| self.snapshot.terms.get(word.as_str()))
            .collect();
        let scored_terms: Vec<_> = query_terms
            .iter()
            .map(|term| (term.id, self.idf(term.id, query.idf_floor)))
            .collect();
        let mut seen = HashSet::new();
        let candidates = self.ids.match_any(
            query_terms
                .iter()
                .filter_map(|term| seen.insert(term.id).then_some(&term.body)),
        );
        let filter = Corroboration::compile(
            &self.snapshot,
            &query,
            query_terms.iter().map(|term| term.id),
        );
        let allowed: Option<RoaringBitmap> = query.allowed_ids.map(|ids| ids.into_iter().collect());
        let mut best = BinaryHeap::new();
        for id in candidates {
            if allowed.as_ref().is_some_and(|ids| !ids.contains(id)) {
                continue;
            }
            let page = self.snapshot.pages.get(&id).ok_or(Error::Counts)?;
            if !eligible(page, query.exclude_navigation, query.exclude_raw) || !filter.admits(page)
            {
                continue;
            }
            let norm = K1 * (1.0 - B + B * page.length as f64 / avg);
            let mut score = 0.0;
            for &(term, idf) in &scored_terms {
                let freq = f64::from(page.frequency(term));
                score += idf * (freq * (K1 + 1.0) / (freq + norm));
            }
            if !score.is_finite() {
                return Err(Error::Score);
            }
            let row = Ranked { page, score };
            if best.len() < k {
                best.push(row);
            } else if let Some(mut worst) = best.peek_mut() {
                if row < *worst {
                    *worst = row;
                }
            }
        }
        Ok(best
            .into_sorted_vec()
            .into_iter()
            .map(|row| (row.page.path.to_string(), row.score))
            .collect())
    }

    fn idf(&self, term: TermId, floor: f64) -> f64 {
        let frequency = self.counts.frequency(term);
        if frequency == 0 {
            return 0.0;
        }
        let raw =
            ((self.counts.pages - frequency) as f64 + 0.5).ln() - (frequency as f64 + 0.5).ln();
        if raw < 0.0 {
            floor
        } else {
            raw
        }
    }

    /// Order only the prefix the lifecycle reader needs. Lexical row IDs are unique in a snapshot.
    pub(crate) fn carry(&self, token: &str) -> BinaryHeap<Reverse<(i64, u32)>> {
        let Some(term) = self.snapshot.terms.get(token) else {
            return BinaryHeap::new();
        };
        self.ids
            .matches(&term.body)
            .filter_map(|id| {
                let page = self.snapshot.pages.get(&id)?;
                eligible(page, true, true).then_some(Reverse((page.rowid, id)))
            })
            .collect()
    }

    pub(crate) fn term_paths(
        &self,
        tokens: Vec<String>,
        navigation: bool,
        raw: bool,
    ) -> Vec<Vec<String>> {
        tokens
            .into_iter()
            .map(|token| {
                let Some(term) = self.snapshot.terms.get(token.as_str()) else {
                    return Vec::new();
                };
                Self::paths_in_rowid_order(&self.snapshot, self.ids.matches(&term.body), |page| {
                    eligible(page, navigation, raw)
                })
            })
            .collect()
    }

    pub(crate) fn title_paths(
        snapshot: &Snapshot,
        ids: Vec<u32>,
        vault_scope: bool,
        term_units: Vec<UnitRow>,
    ) -> Vec<String> {
        let rows: Vec<_> = term_units
            .iter()
            .filter_map(|(stem, unit, needed)| {
                snapshot
                    .terms
                    .get(stem.as_str())
                    .map(|term| (term, *unit, *needed))
            })
            .collect();
        // A title neighbourhood already names the candidates. It needs no body counts or statistics.
        let candidates = ids
            .into_iter()
            .filter(|id| snapshot.scopes[vault_scope as usize].contains(*id));
        Self::paths_in_rowid_order(snapshot, candidates, |page| {
            if !eligible(page, true, true) {
                return false;
            }
            // Title SQL groups the matched input rows. Duplicate stems count in this rung.
            let mut matched = HashMap::<i64, (i64, i64)>::new();
            for (term, unit, needed) in &rows {
                if page.title.binary_search(&term.id).is_ok() {
                    let (count, maximum) = matched.entry(*unit).or_insert((0, *needed));
                    *count += 1;
                    *maximum = (*maximum).max(*needed);
                }
            }
            matched.values().any(|(count, needed)| count >= needed)
        })
    }

    fn paths_in_rowid_order(
        snapshot: &Snapshot,
        ids: impl Iterator<Item = u32>,
        keeps: impl Fn(&Page) -> bool,
    ) -> Vec<String> {
        let mut pages: Vec<_> = ids
            .filter_map(|id| snapshot.pages.get(&id))
            .filter(|page| keeps(page))
            .collect();
        pages.sort_unstable_by(|a, b| a.rowid.cmp(&b.rowid).then_with(|| a.path.cmp(&b.path)));
        pages
            .into_iter()
            .map(|page| page.path.to_string())
            .collect()
    }
}

fn eligible(page: &Page, exclude_navigation: bool, exclude_raw: bool) -> bool {
    !(exclude_navigation && page.navigation || exclude_raw && page.raw)
}

struct Corroboration {
    minimum: i64,
    counted: HashSet<TermId>,
    units: Option<HashMap<i64, (HashSet<TermId>, i64)>>,
    have_groups: bool,
    groups: Vec<Vec<TermId>>,
}

impl Corroboration {
    fn compile(
        snapshot: &Snapshot,
        query: &RankQuery,
        wanted: impl Iterator<Item = TermId>,
    ) -> Self {
        let (counted, units) = if let Some(tokens) = &query.corroboration_tokens {
            (
                tokens
                    .iter()
                    .filter_map(|word| snapshot.term_id(word))
                    .collect(),
                None,
            )
        } else if let Some(rows) = &query.term_units {
            let mut units = HashMap::<_, (HashSet<_>, _)>::new();
            for (stem, unit, needed) in rows {
                let (stems, _) = units
                    .entry(*unit)
                    .or_insert_with(|| (HashSet::new(), *needed));
                if let Some(term) = snapshot.term_id(stem) {
                    stems.insert(term);
                }
            }
            (HashSet::new(), Some(units))
        } else {
            (wanted.collect(), None)
        };
        let groups = query.corroboration_groups.as_deref().unwrap_or(&[]);
        let have_groups = groups.iter().any(|group| !group.is_empty());
        let groups = groups
            .iter()
            .filter(|group| !group.is_empty())
            .filter_map(|group| {
                group
                    .iter()
                    .map(|word| snapshot.term_id(word))
                    .collect::<Option<Vec<_>>>()
            })
            .collect();
        Self {
            minimum: query.min_matched_terms,
            counted,
            units,
            have_groups,
            groups,
        }
    }

    fn admits(&self, page: &Page) -> bool {
        if self.minimum <= 1 && !self.have_groups {
            return true;
        }
        let found = |term: &TermId| page.frequency(*term) > 0;
        if self.minimum > 1 {
            let matched = match &self.units {
                Some(units) => units
                    .values()
                    .filter(|(stems, needed)| {
                        (stems.iter().filter(|term| found(term)).count() as i64) >= *needed
                    })
                    .count(),
                None => self.counted.iter().filter(|term| found(term)).count(),
            };
            if matched as i64 >= self.minimum {
                return true;
            }
        }
        self.groups.iter().any(|group| group.iter().all(found))
    }
}

struct Ranked<'a> {
    page: &'a Page,
    score: f64,
}

impl PartialEq for Ranked<'_> {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}

impl Eq for Ranked<'_> {}

impl PartialOrd for Ranked<'_> {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Ranked<'_> {
    fn cmp(&self, other: &Self) -> Ordering {
        if self.score == other.score {
            self.page.path.cmp(&other.page.path)
        } else {
            other.score.total_cmp(&self.score)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn replacement_cannot_inherit_the_previous_pages_admission() {
        let row = |path: &str| {
            (
                7,
                path.to_owned(),
                1,
                vec![],
                vec![],
                true,
                true,
                false,
                false,
            )
        };
        let first = Arc::new(
            Snapshot::default()
                .patch(vec![], vec![row("visible")])
                .unwrap(),
        );
        let reader = Selected::admit(first.clone(), vec![7], false).unwrap();
        let second = Arc::new(first.patch(vec![7], vec![row("withheld")]).unwrap());
        assert!(matches!(
            Selected::advance(second.clone(), &reader, vec![], vec![]),
            Err(Error::RemovedIds)
        ));
        let updated = Selected::advance(second.clone(), &reader, vec![7], vec![]).unwrap();
        assert_eq!(updated.counts.pages, 0);
        assert_eq!(reader.counts.pages, 1);

        // A later patch no longer names that replacement. Skipping its parent would silently reuse the bit.
        let third = Arc::new(second.patch(vec![], vec![]).unwrap());
        assert!(matches!(
            Selected::advance(third, &reader, vec![], vec![]),
            Err(Error::Snapshot)
        ));
    }
}
