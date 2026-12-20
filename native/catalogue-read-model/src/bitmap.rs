use std::collections::HashMap;
use std::mem::size_of;

use roaring::RoaringBitmap;
use rpds::HashTrieMapSync;

// A patch clones only the Roaring container that holds a changed page ID.
const OFFSET_BITS: u32 = u16::BITS;

type Chunk = u16;

#[derive(Clone, Default)]
pub(crate) struct Bitmap {
    chunks: HashTrieMapSync<Chunk, RoaringBitmap>,
    len: u64,
    bytes: usize,
}

fn split(id: u32) -> (Chunk, u32) {
    ((id >> OFFSET_BITS) as Chunk, id & u32::from(u16::MAX))
}

fn join(chunk: Chunk, offset: u32) -> u32 {
    (u32::from(chunk) << OFFSET_BITS) | offset
}

impl Bitmap {
    pub(crate) fn len(&self) -> u64 {
        self.len
    }

    pub(crate) fn is_empty(&self) -> bool {
        self.len == 0
    }

    // Count the key and Roaring's encoded container bytes. Allocator overhead is external.
    pub(crate) fn bytes(&self) -> usize {
        self.bytes
    }

    pub(crate) fn contains(&self, id: u32) -> bool {
        let (chunk, offset) = split(id);
        self.chunks
            .get(&chunk)
            .is_some_and(|set| set.contains(offset))
    }

    pub(crate) fn set(&mut self, id: u32, included: bool) -> bool {
        let (chunk, offset) = split(id);
        let old = self.chunks.get(&chunk);
        if old.is_some_and(|set| set.contains(offset)) == included {
            return false;
        }
        let old_bytes = old.map_or(0, |set| size_of::<Chunk>() + set.serialized_size());
        if old.is_none() {
            self.chunks.insert_mut(chunk, RoaringBitmap::new());
        }
        if let Some(set) = self.chunks.get_mut(&chunk) {
            if included {
                set.insert(offset);
                self.len += 1;
            } else {
                set.remove(offset);
                self.len -= 1;
            }
            self.bytes -= old_bytes;
            if set.is_empty() {
                self.chunks.remove_mut(&chunk);
            } else {
                self.bytes += size_of::<Chunk>() + set.serialized_size();
            }
        }
        true
    }

    pub(crate) fn iter(&self) -> impl Iterator<Item = u32> + '_ {
        self.chunks
            .iter()
            .flat_map(|(&chunk, set)| set.iter().map(move |offset| join(chunk, offset)))
    }

    pub(crate) fn without<'a>(&'a self, other: &'a Self) -> impl Iterator<Item = u32> + 'a {
        self.chunks.iter().flat_map(move |(&chunk, set)| {
            let missing = match other.chunks.get(&chunk) {
                Some(removed) => set - removed,
                None => set.clone(),
            };
            missing.into_iter().map(move |offset| join(chunk, offset))
        })
    }

    pub(crate) fn matches<'a>(&'a self, posting: &'a Self) -> impl Iterator<Item = u32> + 'a {
        posting
            .chunks
            .iter()
            .filter_map(move |(&chunk, hits)| {
                self.chunks
                    .get(&chunk)
                    .map(|allowed| (chunk, hits & allowed))
            })
            .flat_map(|(chunk, hits)| hits.into_iter().map(move |offset| join(chunk, offset)))
    }

    pub(crate) fn match_any<'a>(
        &'a self,
        postings: impl Iterator<Item = &'a Self>,
    ) -> impl Iterator<Item = u32> {
        let mut matches: HashMap<Chunk, RoaringBitmap> = HashMap::new();
        for posting in postings {
            for (&chunk, hits) in posting.chunks.iter() {
                if let Some(allowed) = self.chunks.get(&chunk) {
                    *matches.entry(chunk).or_default() |= hits & allowed;
                }
            }
        }
        matches
            .into_iter()
            .flat_map(|(chunk, hits)| hits.into_iter().map(move |offset| join(chunk, offset)))
    }
}
