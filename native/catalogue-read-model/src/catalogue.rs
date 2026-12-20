use std::collections::{BTreeMap, HashMap, HashSet};
use std::mem::{size_of, size_of_val};
use std::sync::Arc;

use roaring::RoaringBitmap;
use rpds::HashTrieMapSync;

use crate::bitmap::Bitmap;
use crate::statistics::{Counts, Delta};
use crate::{Error, TermId};

pub(crate) type Row = (
    u32,
    String,
    i64,
    Vec<String>,
    Vec<String>,
    bool,
    bool,
    bool,
    bool,
);

pub(crate) struct Page {
    pub(crate) path: Arc<str>,
    pub(crate) rowid: i64,
    pub(crate) length: u64,
    pub(crate) body: Box<[(TermId, u32)]>,
    pub(crate) title: Box<[TermId]>,
    pub(crate) scopes: [bool; 2],
    pub(crate) navigation: bool,
    pub(crate) raw: bool,
}

impl Page {
    fn bytes(&self) -> usize {
        size_of::<(u32, Self)>()
            + self.path.len()
            + size_of_val(self.body.as_ref())
            + size_of_val(self.title.as_ref())
    }

    pub(crate) fn frequency(&self, term: TermId) -> u32 {
        self.body
            .binary_search_by_key(&term, |&(id, _)| id)
            .map_or(0, |index| self.body[index].1)
    }
}

#[derive(Clone)]
pub(crate) struct Term {
    pub(crate) id: TermId,
    pub(crate) body: Bitmap,
    pub(crate) title: Bitmap,
}

#[derive(Clone, Default)]
pub(crate) struct Snapshot {
    pub(crate) pages: HashTrieMapSync<u32, Arc<Page>>,
    paths: HashTrieMapSync<Arc<str>, u32>,
    pub(crate) terms: HashTrieMapSync<Arc<str>, Term>,
    words: HashTrieMapSync<TermId, Arc<str>>,
    pub(crate) scopes: [Bitmap; 2],
    pub(crate) whole: [Counts; 2],
    pub(crate) token: Arc<()>,
    pub(crate) previous: Option<Arc<()>>,
    pub(crate) changed: Arc<RoaringBitmap>,
    next_term: TermId,
    page_bytes: usize,
    word_bytes: usize,
    posting_bytes: usize,
}

impl Snapshot {
    pub(crate) fn patch(&self, removed: Vec<u32>, rows: Vec<Row>) -> Result<Self, Error> {
        let mut inserted = HashSet::new();
        if rows.iter().any(|row| !inserted.insert(row.0)) {
            return Err(Error::DuplicateId);
        }
        let mut changed: RoaringBitmap = removed.into_iter().collect();
        changed.extend(inserted);

        let mut next = self.clone();
        next.previous = Some(self.token.clone());
        next.token = Arc::new(());
        let mut deltas = [Delta::default(), Delta::default()];
        // Clear all replaced paths first, so a single patch can swap two paths.
        for id in changed.iter() {
            if let Some(page) = next.pages.get(&id).cloned() {
                next.update_page(id, &page, false, &mut deltas)?;
                next.pages.remove_mut(&id);
                next.paths.remove_mut(page.path.as_ref());
            }
        }
        for (id, path, rowid, stems, title_stems, in_kb, in_vault, navigation, raw) in rows {
            if next.paths.get(path.as_str()).is_some() {
                return Err(Error::DuplicatePath);
            }
            let length = stems.len() as u64;
            let mut body = HashMap::<TermId, u32>::new();
            for stem in stems {
                let term = next.intern(stem)?;
                let count = body.entry(term).or_default();
                *count = count.checked_add(1).ok_or(Error::Counts)?;
            }
            let mut body: Vec<_> = body.into_iter().collect();
            body.sort_unstable_by_key(|&(term, _)| term);
            let mut title = Vec::with_capacity(title_stems.len());
            for stem in title_stems {
                title.push(next.intern(stem)?);
            }
            title.sort_unstable();
            title.dedup();
            let page = Arc::new(Page {
                path: Arc::from(path),
                rowid,
                length,
                body: body.into_boxed_slice(),
                title: title.into_boxed_slice(),
                scopes: [in_kb, in_vault],
                navigation,
                raw,
            });
            next.update_page(id, &page, true, &mut deltas)?;
            next.paths.insert_mut(page.path.clone(), id);
            next.pages.insert_mut(id, page);
        }
        for (whole, delta) in next.whole.iter_mut().zip(deltas) {
            whole.apply(delta)?;
        }
        next.changed = Arc::new(changed);
        Ok(next)
    }

    pub(crate) fn term_id(&self, word: &str) -> Option<TermId> {
        self.terms.get(word).map(|term| term.id)
    }

    fn intern(&mut self, word: String) -> Result<TermId, Error> {
        if let Some(term) = self.terms.get(word.as_str()) {
            return Ok(term.id);
        }
        let id = self.next_term;
        self.next_term = id.checked_add(1).ok_or(Error::TermIds)?;
        let word: Arc<str> = Arc::from(word);
        self.word_bytes +=
            word.len() + size_of::<(Arc<str>, Term)>() + size_of::<(TermId, Arc<str>)>();
        self.words.insert_mut(id, word.clone());
        self.terms.insert_mut(
            word,
            Term {
                id,
                body: Bitmap::default(),
                title: Bitmap::default(),
            },
        );
        Ok(id)
    }

    fn update_page(
        &mut self,
        id: u32,
        page: &Page,
        add: bool,
        deltas: &mut [Delta; 2],
    ) -> Result<(), Error> {
        for (index, &included) in page.scopes.iter().enumerate() {
            if included {
                self.scopes[index].set(id, add);
                deltas[index].document(page.length, &page.body, add);
            }
        }
        for &(term, _) in page.body.iter() {
            self.update_posting(term, id, false, add)?;
        }
        for &term in page.title.iter() {
            self.update_posting(term, id, true, add)?;
        }
        if add {
            self.page_bytes += page.bytes();
        } else {
            self.page_bytes -= page.bytes();
        }
        Ok(())
    }

    fn update_posting(
        &mut self,
        term: TermId,
        id: u32,
        title: bool,
        add: bool,
    ) -> Result<(), Error> {
        let word = self.words.get(&term).cloned().ok_or(Error::Counts)?;
        let posting = self.terms.get_mut(word.as_ref()).ok_or(Error::Counts)?;
        let mask = if title {
            &mut posting.title
        } else {
            &mut posting.body
        };
        self.posting_bytes -= mask.bytes();
        mask.set(id, add);
        self.posting_bytes += mask.bytes();
        if posting.body.is_empty() && posting.title.is_empty() {
            self.word_bytes -=
                word.len() + size_of::<(Arc<str>, Term)>() + size_of::<(TermId, Arc<str>)>();
            self.terms.remove_mut(word.as_ref());
            self.words.remove_mut(&term);
        }
        Ok(())
    }

    pub(crate) fn bytes_by_structure(&self) -> BTreeMap<&'static str, usize> {
        BTreeMap::from([
            ("pages", self.page_bytes),
            (
                "path_index",
                self.paths.size() * size_of::<(Arc<str>, u32)>(),
            ),
            ("terms", self.word_bytes),
            ("postings", self.posting_bytes),
            ("scopes", self.scopes.iter().map(Bitmap::bytes).sum()),
            (
                "frequencies",
                self.whole.iter().map(Counts::frequency_bytes).sum(),
            ),
            (
                "histogram",
                self.whole.iter().map(Counts::histogram_bytes).sum(),
            ),
            ("changed", self.changed.serialized_size()),
        ])
    }
}
