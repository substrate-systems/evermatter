use std::collections::{BTreeMap, HashMap};
use std::mem::size_of;

use rpds::HashTrieMapSync;

use crate::{Error, TermId};

#[derive(Clone, Default)]
pub(crate) struct Counts {
    pub(crate) pages: u64,
    length: u64,
    frequency: HashTrieMapSync<TermId, u64>,
    histogram: HashTrieMapSync<u64, u64>,
}

#[derive(Default)]
pub(crate) struct Delta {
    pages: i128,
    length: i128,
    frequency: HashMap<TermId, i64>,
}

impl Delta {
    pub(crate) fn document(&mut self, length: u64, terms: &[(TermId, u32)], add: bool) {
        let step = if add { 1 } else { -1 };
        self.pages += i128::from(step);
        self.length += i128::from(step) * i128::from(length);
        for &(term, _) in terms {
            *self.frequency.entry(term).or_default() += step;
        }
    }
}

impl Counts {
    pub(crate) fn average_length(&self) -> f64 {
        if self.pages == 0 {
            return 0.0;
        }
        self.length as f64 / self.pages as f64
    }

    pub(crate) fn frequency(&self, term: TermId) -> u64 {
        self.frequency.get(&term).copied().unwrap_or_default()
    }

    pub(crate) fn histogram(&self) -> BTreeMap<u64, u64> {
        self.histogram
            .iter()
            .map(|(&count, &terms)| (count, terms))
            .collect()
    }

    pub(crate) fn frequency_bytes(&self) -> usize {
        self.frequency.size() * size_of::<(TermId, u64)>()
    }

    pub(crate) fn histogram_bytes(&self) -> usize {
        self.histogram.size() * size_of::<(u64, u64)>()
    }

    pub(crate) fn apply(&mut self, delta: Delta) -> Result<(), Error> {
        self.pages = (i128::from(self.pages) + delta.pages)
            .try_into()
            .map_err(|_| Error::Counts)?;
        self.length = (i128::from(self.length) + delta.length)
            .try_into()
            .map_err(|_| Error::Counts)?;
        for (term, change) in delta.frequency {
            if change == 0 {
                continue;
            }
            let old = self.frequency(term);
            let new = old.checked_add_signed(change).ok_or(Error::Counts)?;
            if new > self.pages {
                return Err(Error::Counts);
            }
            if old != 0 {
                match self.histogram.get(&old).copied() {
                    Some(1) => {
                        self.histogram.remove_mut(&old);
                    }
                    Some(terms) if terms > 1 => self.histogram.insert_mut(old, terms - 1),
                    _ => return Err(Error::Counts),
                }
            }
            if new == 0 {
                self.frequency.remove_mut(&term);
            } else {
                self.frequency.insert_mut(term, new);
                let terms = self.histogram.get(&new).copied().unwrap_or_default();
                self.histogram.insert_mut(new, terms + 1);
            }
        }
        Ok(())
    }
}
