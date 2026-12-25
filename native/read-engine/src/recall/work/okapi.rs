//! Okapi BM25 over the documents that a recall may lead with (`bm25.CorpusStatistics`, `lexstore._admitted_corpus`).
//!
//! The worker counts words over the admitted pages alone, so the text index's own `bm25()`, which counts every page,
//! would rank them otherwise. The figures stay in memory between recalls, and a commit replaces only the words of the
//! documents that it changed. They grow with the distinct words of each document.

use std::borrow::Borrow;
use std::cmp::Ordering;
use std::collections::{BTreeMap, HashMap};
use std::sync::Arc;

use crate::search::query::space;

// The defaults of `rank_bm25.BM25Okapi`, which the worker ranks with.
const K1: f64 = 1.5;
const B: f64 = 0.75;
const FLOOR: f64 = 0.25;

/// A count that a posting cannot hold; `Corpus::often` has it.
const OFTEN: u32 = u8::MAX as u32;
/// How many documents a posting can tell apart.
const MOST_DOCUMENTS: usize = 1 << 24;

/// What a document goes by. The documents stand in the order of their keys.
pub trait Key: Ord + Clone {
    /// About how many bytes it takes beyond itself.
    fn size(&self) -> usize;
}

impl Key for Arc<str> {
    fn size(&self) -> usize {
        self.len()
    }
}

struct Document<K> {
    key: K,
    length: u32,
    /// Its distinct words in the order that it says them, as variable-length numbers.
    words: Box<[u8]>,
}

/// The documents, by key, and the words that they hold.
pub struct Corpus<K = Arc<str>> {
    words: HashMap<Box<str>, u32>,
    /// For each word, the documents that hold it (24 bits) and how often (8 bits), in no order.
    postings: Vec<Vec<u32>>,
    /// The counts that do not fit in a posting, by word and document.
    often: HashMap<(u32, u32), u32>,
    /// How many words exactly so many documents hold.
    tally: Vec<u32>,
    documents: Vec<Option<Document<K>>>,
    free: Vec<u32>,
    order: BTreeMap<K, u32>,
    length: u64,
}

impl<K: Ord> Default for Corpus<K> {
    fn default() -> Corpus<K> {
        Corpus {
            words: HashMap::new(),
            postings: Vec::new(),
            often: HashMap::new(),
            tally: Vec::new(),
            documents: Vec::new(),
            free: Vec::new(),
            order: BTreeMap::new(),
            length: 0,
        }
    }
}

/// A document of a ranking. `made` tells what its score was summed from: two documents with one `made` score alike
/// whatever the floor is.
struct Scored {
    score: f64,
    document: u32,
    made: (u32, u64),
}

impl<K: Key> Corpus<K> {
    /// How many documents there are.
    pub fn len(&self) -> usize {
        self.order.len()
    }

    pub fn holds<Q: Ord + ?Sized>(&self, key: &Q) -> bool
    where
        K: Borrow<Q>,
    {
        self.order.contains_key(key)
    }

    /// The keys of the documents, in order.
    pub fn keys(&self) -> impl Iterator<Item = &K> {
        self.order.keys()
    }

    /// About how many bytes the figures take. It reads them all, so it is for a load.
    pub fn bytes(&self) -> u64 {
        // A `Box`, an `Arc` or an entry of a table takes about three words more than its text.
        const ENTRY: usize = 24;
        let words: usize = self.words.keys().map(|word| word.len() + 2 * ENTRY).sum();
        let postings: usize = self.postings.iter().map(|held| 4 * held.capacity() + ENTRY).sum();
        let documents: usize =
            self.documents.iter().flatten().map(|held| size_of::<K>() + held.key.size() + held.words.len() + 4 * ENTRY).sum();
        (words + postings + documents + ENTRY * self.often.len()) as u64
    }

    /// How many documents hold this word.
    pub fn frequency(&self, word: &str) -> usize {
        self.words.get(word).map_or(0, |word| self.postings[*word as usize].len())
    }

    /// The documents that hold this word, in no order.
    pub fn holders(&self, word: &str) -> impl Iterator<Item = &K> {
        let postings = self.words.get(word).map(|word| self.postings[*word as usize].as_slice()).unwrap_or_default();
        postings.iter().map(|posting| self.key(posting >> 8))
    }

    /// Hold `text`, the stems of a document, in the place of what this key held. False when there is no room.
    #[must_use]
    pub fn hold(&mut self, key: K, text: &str) -> bool {
        self.drop(&key);
        let place = match self.free.pop() {
            Some(place) => place,
            None if self.documents.len() == MOST_DOCUMENTS => return false,
            None => {
                self.documents.push(None);
                self.documents.len() as u32 - 1
            }
        };
        let mut counts: HashMap<u32, u32> = HashMap::new();
        let mut said = Vec::new();
        let mut length = 0;
        for word in text.split(space).filter(|word| !word.is_empty()) {
            let word = self.word(word);
            length += 1;
            *counts.entry(word).or_insert_with(|| {
                said.push(word);
                0
            }) += 1;
        }
        let mut words = Vec::new();
        for word in said {
            write(&mut words, word);
            let count = counts[&word];
            if count >= OFTEN {
                self.often.insert((word, place), count);
            }
            self.postings[word as usize].push(place << 8 | count.min(OFTEN));
            self.count(word, true);
        }
        self.order.insert(key.clone(), place);
        self.length += u64::from(length);
        self.documents[place as usize] = Some(Document { key, length, words: words.into() });
        true
    }

    pub fn drop<Q: Ord + ?Sized>(&mut self, key: &Q)
    where
        K: Borrow<Q>,
    {
        let Some(place) = self.order.remove(key) else { return };
        let Some(document) = self.documents[place as usize].take() else { return };
        for word in read(&document.words) {
            let postings = &mut self.postings[word as usize];
            if let Some(at) = postings.iter().position(|posting| posting >> 8 == place) {
                if postings.swap_remove(at) & OFTEN == OFTEN {
                    self.often.remove(&(word, place));
                }
                self.count(word, false);
            }
        }
        self.length -= u64::from(document.length);
        self.free.push(place);
    }

    fn word(&mut self, word: &str) -> u32 {
        if let Some(known) = self.words.get(word) {
            return *known;
        }
        let number = self.postings.len() as u32;
        self.words.insert(word.into(), number);
        self.postings.push(Vec::new());
        number
    }

    /// Move the word in the tally after a document took it up or dropped it.
    fn count(&mut self, word: u32, more: bool) {
        let now = self.postings[word as usize].len();
        let before = if more { now - 1 } else { now + 1 };
        if self.tally.len() <= now {
            self.tally.resize(now + 1, 0);
        }
        self.tally[now] += 1;
        if before > 0 {
            self.tally[before] -= 1;
        }
    }

    /// `idf_term`: below zero for a word in more than half of the documents.
    fn term(&self, count: usize) -> f64 {
        (self.len() as f64 - count as f64 + 0.5).ln() - (count as f64 + 0.5).ln()
    }

    /// `CorpusStatistics.idf_floor` but for its rounding, and how far two scores of `asked` words can move with that.
    /// The worker sums the terms word by word; here the words of one count are one product.
    fn floor(&self, asked: usize) -> (f64, f64) {
        let (mut sum, mut size, mut words) = (0.0, 0.0, 0.0);
        for (count, held) in self.tally.iter().enumerate().skip(1).filter(|(_, held)| **held > 0) {
            let part = f64::from(*held) * self.term(count);
            sum += part;
            size += part.abs();
            words += f64::from(*held);
        }
        (FLOOR * (sum / words), asked as f64 * (K1 + 1.0) * f64::EPSILON * size)
    }

    /// The floor to its last bit: summed in the order in which the documents, by key, first say each word.
    fn exact_floor(&self) -> f64 {
        let mut terms = vec![None; self.tally.len()];
        let mut met = vec![false; self.postings.len()];
        let (mut sum, mut words) = (0.0, 0u32);
        for document in self.order.values().filter_map(|place| self.documents[*place as usize].as_ref()) {
            for word in read(&document.words) {
                if !std::mem::replace(&mut met[word as usize], true) {
                    let count = self.postings[word as usize].len();
                    sum += *terms[count].get_or_insert_with(|| self.term(count));
                    words += 1;
                }
            }
        }
        FLOOR * (sum / f64::from(words))
    }

    /// `CorpusStatistics.score`: the `most` best documents that hold a word of `asked` and that `admitted` lets
    /// through, equal ones in the order of `alike`.
    pub fn best(
        &self,
        asked: &[String],
        most: usize,
        admitted: impl Fn(&K) -> bool,
        alike: impl Fn(&K, &K) -> Ordering,
    ) -> Vec<(K, f64)> {
        let words: Vec<u32> = asked.iter().filter_map(|word| self.words.get(word.as_str()).copied()).collect();
        let common = |word: &u32| self.term(self.postings[*word as usize].len()) < 0.0;
        let (floor, loose) = if words.iter().any(common) { self.floor(words.len()) } else { (0.0, 0.0) };
        let mut ranked = self.ranked(&words, floor, most, &admitted, &alike);
        // The rounding of the floor can turn two documents only when they score almost alike from different words.
        if loose > 0.0 && ranked.windows(2).any(|pair| pair[0].score - pair[1].score <= loose && pair[0].made != pair[1].made) {
            ranked = self.ranked(&words, self.exact_floor(), most, &admitted, &alike);
        }
        ranked.truncate(most);
        ranked.into_iter().map(|found| (self.key(found.document).clone(), found.score)).collect()
    }

    fn key(&self, place: u32) -> &K {
        &self.documents[place as usize].as_ref().expect("a posting names a document that is held").key
    }

    /// The best documents and the one after them, by this floor.
    fn ranked(
        &self,
        words: &[u32],
        floor: f64,
        most: usize,
        admitted: &impl Fn(&K) -> bool,
        alike: &impl Fn(&K, &K) -> Ordering,
    ) -> Vec<Scored> {
        let average = self.length as f64 / self.len() as f64;
        let mut places = vec![usize::MAX; self.documents.len()];
        let mut found: Vec<Scored> = Vec::new();
        for word in words {
            let term = self.term(self.postings[*word as usize].len());
            let idf = if term < 0.0 { floor } else { term };
            for posting in &self.postings[*word as usize] {
                let document = posting >> 8;
                let count = match posting & OFTEN {
                    OFTEN => self.often[&(*word, document)],
                    count => count,
                };
                let place = &mut places[document as usize];
                if *place == usize::MAX {
                    *place = found.len();
                    let length = self.documents[document as usize].as_ref().map_or(0, |held| held.length);
                    found.push(Scored { score: 0.0, document, made: (length, 0) });
                }
                let scored = &mut found[*place];
                let norm = K1 * (1.0 - B + B * f64::from(scored.made.0) / average);
                scored.score += idf * (f64::from(count) * (K1 + 1.0) / (f64::from(count) + norm));
                scored.made.1 = mix(mix(scored.made.1, idf.to_bits()), u64::from(count));
            }
        }
        found.retain(|found| admitted(self.key(found.document)));
        let best = |one: &Scored, other: &Scored| {
            let scores = other.score.partial_cmp(&one.score).unwrap_or(Ordering::Equal);
            scores.then_with(|| alike(self.key(one.document), self.key(other.document)))
        };
        if most < found.len() {
            found.select_nth_unstable_by(most, best);
            found.truncate(most + 1);
        }
        found.sort_unstable_by(best);
        found
    }
}

/// A step of a 64-bit mixing function: two different sequences give one value about once in 2^64.
fn mix(state: u64, value: u64) -> u64 {
    let mixed = (state ^ value).wrapping_add(0x9E37_79B9_7F4A_7C15).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    (mixed ^ (mixed >> 29)).wrapping_mul(0x94D0_49BB_1331_11EB).rotate_left(31)
}

fn write(bytes: &mut Vec<u8>, mut number: u32) {
    while number >= 0x80 {
        bytes.push(number as u8 | 0x80);
        number >>= 7;
    }
    bytes.push(number as u8);
}

fn read(bytes: &[u8]) -> impl Iterator<Item = u32> + '_ {
    let mut bytes = bytes.iter();
    std::iter::from_fn(move || {
        let (mut number, mut shift) = (0, 0);
        loop {
            let byte = *bytes.next()?;
            number |= u32::from(byte & 0x7F) << shift;
            if byte < 0x80 {
                return Some(number);
            }
            shift += 7;
        }
    })
}

#[cfg(test)]
mod tests {
    use serde::Deserialize;

    use super::*;

    /// A corpus, a query and the ranking that the worker gives (`native/test_recall_work_parity.py` keeps the file
    /// current). `before` is what the documents held before a commit changed them.
    #[derive(Deserialize)]
    struct Case {
        name: String,
        before: BTreeMap<String, String>,
        documents: BTreeMap<String, String>,
        asked: Vec<String>,
        floor: f64,
        ranked: Vec<(String, f64)>,
    }

    fn cases() -> Vec<Case> {
        include_str!("okapi_vectors.txt").lines().map(|line| serde_json::from_str(line).expect("a case")).collect()
    }

    fn corpus(documents: &BTreeMap<String, String>) -> Corpus {
        let mut corpus = Corpus::default();
        for (key, text) in documents {
            assert!(corpus.hold(Arc::from(key.as_str()), text));
        }
        corpus
    }

    /// A lead would stand in another place, or fall behind the cut, when a score, the floor or an equal score's order
    /// differed from the worker's.
    #[test]
    fn documents_rank_as_the_worker_ranks_them() {
        for case in cases() {
            let mut followed = corpus(&case.before);
            for (key, text) in &case.documents {
                if case.before.get(key) != Some(text) {
                    assert!(followed.hold(Arc::from(key.as_str()), text));
                }
            }
            for key in case.before.keys().filter(|key| !case.documents.contains_key(*key)) {
                followed.drop(key.as_str());
            }
            for corpus in [corpus(&case.documents), followed] {
                assert_eq!(corpus.len(), case.documents.len(), "{}", case.name);
                assert_eq!(corpus.exact_floor().to_bits(), case.floor.to_bits(), "{}: the floor", case.name);
                for most in [1, 3, case.documents.len()] {
                    let found = corpus.best(&case.asked, most, |_| true, Ord::cmp);
                    let keys: Vec<&str> = found.iter().map(|(key, _)| &**key).collect();
                    let theirs: Vec<&str> = case.ranked.iter().take(most).map(|(key, _)| key.as_str()).collect();
                    assert_eq!(keys, theirs, "{}: the best {most}", case.name);
                    for ((key, ours), (_, theirs)) in found.iter().zip(&case.ranked) {
                        assert!((ours - theirs).abs() < 1e-11, "{}: {key} scores {ours}, not {theirs}", case.name);
                    }
                }
            }
        }
    }

    /// The exact floor is summed only when a rounding error could decide an order. Some case must need it, or the
    /// test above says nothing about that step.
    #[test]
    fn a_rounding_error_alone_would_turn_two_documents() {
        let turned = cases().iter().any(|case| {
            let corpus = corpus(&case.documents);
            let words: Vec<u32> = case.asked.iter().filter_map(|word| corpus.words.get(word.as_str()).copied()).collect();
            let keys = |floor| -> Vec<u32> {
                corpus.ranked(&words, floor, corpus.len(), &|_| true, &Ord::cmp).iter().map(|found| found.document).collect()
            };
            keys(corpus.floor(words.len()).0) != keys(corpus.exact_floor())
        });
        assert!(turned);
    }

    /// A page outside the admitted set takes no place of a page inside it.
    #[test]
    fn a_page_that_is_not_admitted_takes_no_place() {
        let mut corpus = Corpus::default();
        for (key, text) in [("a", "tide tide"), ("b", "tide log"), ("c", "log"), ("d", "rope"), ("e", "sail")] {
            assert!(corpus.hold(Arc::from(key), text));
        }
        let keys = |found: Vec<(Arc<str>, f64)>| found.into_iter().map(|(key, _)| key.to_string()).collect::<Vec<_>>();
        assert_eq!(keys(corpus.best(&["tide".to_owned()], 1, |_| true, Ord::cmp)), ["a"]);
        assert_eq!(keys(corpus.best(&["tide".to_owned()], 1, |key| &**key != "a", Ord::cmp)), ["b"]);
        assert_eq!((corpus.frequency("tide"), corpus.frequency("anchor")), (2, 0));
        corpus.drop("a");
        assert_eq!(corpus.holders("tide").map(|key| &**key).collect::<Vec<_>>(), ["b"]);
        assert_eq!(corpus.holders("anchor").count(), 0);
    }
}
