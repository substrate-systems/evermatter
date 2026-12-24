//! The encoder's tokeniser: a Unigram model over `tokenizer.json`, with the token ids of the `tokenizers` crate
//! and of the worker's `compact_tokenizer`.
//!
//! That crate holds the vocabulary of the served model in several times the memory of its text. Here the pieces
//! are one string, sorted, and a word is matched by narrowing a range of them, so the vocabulary costs little more
//! than its bytes. Scores are read by `serde_json`, as the crate reads them: another parser rounds some of them one
//! step away, and an exact tie then breaks the other way.
//!
//! Only the shape the served model has is read. Any other `tokenizer.json` is `Unsupported`, and Python encodes.

use std::collections::HashMap;
use std::path::Path;

use serde::Deserialize;
use unicode_segmentation::UnicodeSegmentation;

/// This tokeniser's file holds something the port does not read.
#[derive(Debug, PartialEq)]
pub struct Unsupported;

/// `K_UNK_PENALTY`: a character that no piece covers scores this much below the vocabulary's lowest score.
const UNKNOWN_PENALTY: f64 = 10.0;
/// What stands for a space, and starts every word.
const SPACE: char = '\u{2581}';

#[derive(Deserialize)]
struct Spec {
    added_tokens: Vec<Added>,
    normalizer: Normalizer,
    pre_tokenizer: PreTokenizer,
    post_processor: PostProcessor,
    model: Model,
}

#[derive(Deserialize)]
pub(super) struct Added {
    id: i64,
    pub(super) content: String,
    single_word: bool,
    lstrip: bool,
    rstrip: bool,
    normalized: bool,
    special: bool,
}

#[derive(Deserialize)]
#[serde(tag = "type")]
enum Normalizer {
    Sequence { normalizers: Vec<Normalizer> },
    Precompiled { precompiled_charsmap: String },
    Replace { pattern: Pattern, content: String },
}

#[derive(Deserialize)]
enum Pattern {
    Regex(String),
}

#[derive(Deserialize)]
#[serde(tag = "type")]
enum PreTokenizer {
    Metaspace {
        replacement: char,
        add_prefix_space: Option<bool>,
        prepend_scheme: Option<String>,
        split: Option<bool>,
    },
}

#[derive(Deserialize)]
#[serde(tag = "type")]
pub(super) enum PostProcessor {
    TemplateProcessing { single: Vec<Part>, special_tokens: HashMap<String, SpecialToken> },
}

#[derive(Deserialize)]
pub(super) enum Part {
    SpecialToken { id: String, type_id: i64 },
    Sequence { id: String, type_id: i64 },
}

#[derive(Deserialize)]
pub(super) struct SpecialToken {
    ids: Vec<i64>,
}

#[derive(Deserialize)]
struct Model {
    #[serde(rename = "type")]
    kind: String,
    unk_id: Option<usize>,
    #[serde(default)]
    byte_fallback: bool,
    vocab: Vec<(String, f64)>,
}

/// An added token: the text that stands for it, and whether it takes the whitespace beside it.
struct Special {
    content: String,
    id: i64,
    left: bool,
    right: bool,
}

pub struct Tokenizer {
    pieces: Pieces,
    unknown: i64,
    unknown_score: f64,
    charsmap: Charsmap,
    /// Longest first.
    added: Vec<Special>,
    prefix: Vec<i64>,
    suffix: Vec<i64>,
    max_tokens: usize,
}

impl Tokenizer {
    /// Read `tokenizer.json`. A text gives at most `max_tokens` ids, its special tokens included.
    pub fn open(path: &Path, max_tokens: usize) -> Result<Tokenizer, Unsupported> {
        let text = std::fs::read(path).map_err(|_| Unsupported)?;
        Tokenizer::parse(&text, max_tokens)
    }

    fn parse(text: &[u8], max_tokens: usize) -> Result<Tokenizer, Unsupported> {
        let spec: Spec = serde_json::from_slice(text).map_err(|_| Unsupported)?;
        let PreTokenizer::Metaspace { replacement, add_prefix_space, prepend_scheme, split } = spec.pre_tokenizer;
        let always = match prepend_scheme.as_deref() {
            None => add_prefix_space == Some(true),
            Some(scheme) => scheme == "always",
        };
        let plain = spec.added_tokens.iter().all(|token| token.special && !token.normalized && !token.single_word);
        if replacement != SPACE || !always || split == Some(false) || !plain {
            return Err(Unsupported);
        }
        let (prefix, suffix) = template(spec.post_processor)?;
        if spec.model.kind != "Unigram" || spec.model.byte_fallback || prefix.len() + suffix.len() >= max_tokens {
            return Err(Unsupported);
        }
        let unknown = spec.model.unk_id.filter(|id| *id < spec.model.vocab.len()).ok_or(Unsupported)?;
        let lowest = spec.model.vocab.iter().map(|(_, score)| *score).fold(f64::INFINITY, f64::min);
        let mut added: Vec<Special> = spec
            .added_tokens
            .into_iter()
            .map(|token| Special { content: token.content, id: token.id, left: token.lstrip, right: token.rstrip })
            .collect();
        added.sort_by_key(|token| std::cmp::Reverse(token.content.len()));
        Ok(Tokenizer {
            pieces: Pieces::new(spec.model.vocab)?,
            unknown: unknown as i64,
            unknown_score: lowest - UNKNOWN_PENALTY,
            charsmap: Charsmap::read(spec.normalizer)?,
            added,
            prefix,
            suffix,
            max_tokens,
        })
    }

    /// The ids of one text, cut at the limit, between the template's own tokens.
    pub fn encode(&self, text: &str) -> Vec<i64> {
        self.encode_within(text, self.max_tokens)
    }

    /// The ids of a text of which at most `most` are read. The template's own tokens do not count
    /// (`_OnnxEncoder._capped_feed`).
    pub fn encode_within(&self, text: &str, most: usize) -> Vec<i64> {
        let room = most.min(self.max_tokens - self.prefix.len() - self.suffix.len());
        let mut ids = Vec::new();
        for (part, token) in self.parts(text) {
            if let Some(token) = token {
                ids.push(token);
            } else {
                self.words(part, room, &mut ids);
            }
            if ids.len() > room {
                break;
            }
        }
        ids.truncate(room);
        [&self.prefix[..], &ids, &self.suffix].concat()
    }

    /// The text cut around its added tokens (`AddedVocabulary::extract_and_normalize`).
    fn parts<'a>(&self, text: &'a str) -> Vec<(&'a str, Option<i64>)> {
        let mut parts = Vec::new();
        let (mut stop, mut at) = (0, 0);
        while at < text.len() {
            let Some(token) = self.added.iter().find(|token| text[at..].starts_with(&token.content)) else {
                at += text[at..].chars().next().map_or(1, char::len_utf8);
                continue;
            };
            let (mut start, mut end) = (at, at + token.content.len());
            at = end;
            if token.left {
                start = stop + text[stop..start].trim_end().len();
            }
            if token.right {
                end = text.len() - text[end..].trim_start().len();
            }
            if stop < start {
                parts.push((&text[stop..start], None));
            }
            parts.push(("", Some(token.id)));
            stop = end;
        }
        if stop < text.len() {
            parts.push((&text[stop..], None));
        }
        parts
    }

    /// Normalise, mark the spaces and tokenise word by word, until the row holds more than `room` ids.
    fn words(&self, text: &str, room: usize, ids: &mut Vec<i64>) {
        let normalized = self.charsmap.normalize(text);
        if normalized.is_empty() {
            return;
        }
        let mut marked = String::with_capacity(normalized.len() + 8);
        if !normalized.starts_with([' ', SPACE]) {
            marked.push(SPACE);
        }
        let mut spaced = false;
        for c in normalized.chars() {
            // ` {2,}` becomes one space, before a space becomes its mark.
            if c == ' ' && spaced {
                continue;
            }
            spaced = c == ' ';
            marked.push(if spaced { SPACE } else { c });
        }
        let mut start = 0;
        for (at, _) in marked.char_indices().filter(|(at, c)| *c == SPACE && *at > 0).chain([(marked.len(), SPACE)]) {
            self.word(&marked[start..at], ids);
            start = at;
            if ids.len() > room {
                return;
            }
        }
    }

    /// `Unigram::encode_optimized`: the best path over the pieces. A candidate replaces a node only when it is
    /// strictly better, and unknown characters side by side become one unknown piece.
    fn word(&self, word: &str, ids: &mut Vec<i64>) {
        #[derive(Clone, Copy)]
        struct Node {
            score: f64,
            start: usize,
            id: i64,
        }
        let mut nodes: Vec<Option<Node>> = vec![None; word.len() + 1];
        let mut offer = |end: usize, score: f64, start: usize, id: i64| {
            if nodes[end].is_none_or(|held| score > held.score) {
                nodes[end] = Some(Node { score, start, id });
            }
            nodes[end].map_or(score, |held| held.score)
        };
        let mut scores = vec![0.0; word.len() + 1];
        for (start, c) in word.char_indices() {
            let base = scores[start];
            let single = start + c.len_utf8();
            let mut covered = false;
            self.pieces.prefixes(&word[start..], |length, id| {
                let end = start + length;
                scores[end] = offer(end, base + self.pieces.scores[id], start, id as i64);
                covered |= end == single;
            });
            if !covered {
                scores[single] = offer(single, base + self.unknown_score, start, self.unknown);
            }
        }
        let first = ids.len();
        let mut end = word.len();
        while let Some(node) = nodes[end].filter(|_| end > 0) {
            if node.id != self.unknown || ids[first..].last() != Some(&self.unknown) {
                ids.push(node.id);
            }
            end = node.start;
        }
        ids[first..].reverse();
    }
}

/// The ids before and after the text in a single-sequence template.
pub(super) fn template(processor: PostProcessor) -> Result<(Vec<i64>, Vec<i64>), Unsupported> {
    let PostProcessor::TemplateProcessing { single, special_tokens } = processor;
    let (mut prefix, mut suffix, mut seen) = (Vec::new(), Vec::new(), false);
    for part in single {
        match part {
            Part::Sequence { id, type_id: 0 } if id == "A" && !seen => seen = true,
            Part::SpecialToken { id, type_id: 0 } => {
                let ids = &special_tokens.get(&id).ok_or(Unsupported)?.ids;
                if ids.len() != 1 {
                    return Err(Unsupported);
                }
                if seen { &mut suffix } else { &mut prefix }.push(ids[0]);
            }
            _ => return Err(Unsupported),
        }
    }
    if seen { Ok((prefix, suffix)) } else { Err(Unsupported) }
}

/// The vocabulary: every piece in one string, and the piece ids in the byte order of their text.
struct Pieces {
    text: String,
    /// Where each piece starts in `text`, and the end of the last.
    starts: Vec<u32>,
    sorted: Vec<u32>,
    scores: Vec<f64>,
}

impl Pieces {
    fn new(vocab: Vec<(String, f64)>) -> Result<Pieces, Unsupported> {
        let mut pieces = Pieces {
            text: String::with_capacity(vocab.iter().map(|(piece, _)| piece.len()).sum()),
            starts: vec![0],
            sorted: (0..vocab.len() as u32).collect(),
            scores: Vec::with_capacity(vocab.len()),
        };
        for (piece, score) in &vocab {
            pieces.text.push_str(piece);
            pieces.starts.push(pieces.text.len() as u32);
            pieces.scores.push(*score);
        }
        drop(vocab);
        let mut sorted = std::mem::take(&mut pieces.sorted);
        sorted.sort_unstable_by(|one, other| pieces.piece(*one).cmp(pieces.piece(*other)));
        // Which of two equal pieces wins is the crate's own rule and is not ported.
        if sorted.windows(2).any(|pair| pieces.piece(pair[0]) == pieces.piece(pair[1])) {
            return Err(Unsupported);
        }
        pieces.sorted = sorted;
        Ok(pieces)
    }

    fn piece(&self, id: u32) -> &[u8] {
        &self.text.as_bytes()[self.starts[id as usize] as usize..self.starts[id as usize + 1] as usize]
    }

    /// Each piece that `text` starts with, shortest first, by its length and id.
    fn prefixes(&self, text: &str, mut found: impl FnMut(usize, usize)) {
        let mut range = &self.sorted[..];
        for (at, byte) in text.bytes().enumerate() {
            // Every piece in the range starts with the first `at` bytes; one of just that length sorts first.
            let low = range.partition_point(|id| self.piece(*id).get(at).is_none_or(|held| *held < byte));
            let high = low + range[low..].partition_point(|id| self.piece(*id)[at] == byte);
            range = &range[low..high];
            let Some(first) = range.first() else {
                return;
            };
            if self.piece(*first).len() == at + 1 {
                found(at + 1, *first as usize);
            }
        }
    }
}

/// SentencePiece's precompiled character map: a double array over the characters it rewrites, and their new text.
struct Charsmap {
    units: Vec<u32>,
    text: String,
}

impl Charsmap {
    /// The map from the normaliser of the served model: the map, then ` {2,}` to one space.
    fn read(normalizer: Normalizer) -> Result<Charsmap, Unsupported> {
        let Normalizer::Sequence { normalizers } = normalizer else {
            return Err(Unsupported);
        };
        let [Normalizer::Precompiled { precompiled_charsmap }, Normalizer::Replace { pattern, content }] = &normalizers[..]
        else {
            return Err(Unsupported);
        };
        let Pattern::Regex(pattern) = pattern;
        if pattern != " {2,}" || content != " " {
            return Err(Unsupported);
        }
        let blob = base64(precompiled_charsmap).ok_or(Unsupported)?;
        let size = blob.first_chunk::<4>().map(|size| u32::from_le_bytes(*size) as usize).ok_or(Unsupported)?;
        let units = blob.get(4..4 + size).filter(|units| units.len() % 4 == 0).ok_or(Unsupported)?;
        Ok(Charsmap {
            units: units.chunks_exact(4).map(|unit| u32::from_le_bytes([unit[0], unit[1], unit[2], unit[3]])).collect(),
            text: String::from_utf8(blob[4 + size..].to_vec()).map_err(|_| Unsupported)?,
        })
    }

    /// `Precompiled::normalize`: a short grapheme by its whole text, else character by character.
    fn normalize(&self, text: &str) -> String {
        let mut normalized = String::with_capacity(text.len());
        for grapheme in text.graphemes(true) {
            if grapheme.len() < 6 {
                if let Some(new) = self.rewritten(grapheme) {
                    normalized.push_str(new);
                    continue;
                }
            }
            for (at, c) in grapheme.char_indices() {
                match self.rewritten(&grapheme[at..at + c.len_utf8()]) {
                    Some(new) => normalized.push_str(new),
                    None => normalized.push(c),
                }
            }
        }
        normalized
    }

    /// The new text of the shortest entry that starts `chunk`, as the crate reads it.
    fn rewritten(&self, chunk: &str) -> Option<&str> {
        let offset = |unit: u32| ((unit >> 10) << ((unit & (1 << 9)) >> 6)) as usize;
        let mut at = offset(*self.units.first()?);
        for byte in chunk.bytes().take_while(|byte| *byte != 0) {
            at ^= usize::from(byte);
            let unit = *self.units.get(at)?;
            if unit & ((1 << 31) | 0xFF) != u32::from(byte) {
                return None;
            }
            at ^= offset(unit);
            if (unit >> 8) & 1 == 1 {
                let start = (*self.units.get(at)? & ((1 << 31) - 1)) as usize;
                let new = self.text.get(start..)?;
                return Some(&new[..new.find('\0').unwrap_or(new.len())]);
            }
        }
        None
    }
}

/// Standard base64 with its padding.
fn base64(text: &str) -> Option<Vec<u8>> {
    let mut bytes = Vec::with_capacity(text.len() / 4 * 3);
    let (mut held, mut bits) = (0u32, 0);
    for c in text.trim_end_matches('=').bytes() {
        let value = match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            _ => return None,
        };
        held = (held << 6) | u32::from(value);
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            bytes.push((held >> bits) as u8);
        }
    }
    Some(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A turn that is read shorter than Python reads it has another vector, which leads to other pages.
    #[test]
    fn a_turn_is_read_to_its_limit_beside_the_template() {
        let special = |id: i64, content: &str| {
            serde_json::json!({"id": id, "content": content, "single_word": false, "lstrip": false, "rstrip": false,
                "normalized": false, "special": true})
        };
        let part = |name: &str| serde_json::json!({"SpecialToken": {"id": name, "type_id": 0}});
        // A character map without a rule: its 256 units let no byte begin one.
        let charsmap = format!("AAQA{}", "A".repeat(1367));
        let spec = serde_json::json!({
            "added_tokens": [special(0, "<s>"), special(1, "</s>"), special(2, "<unk>")],
            "normalizer": {"type": "Sequence", "normalizers": [
                {"type": "Precompiled", "precompiled_charsmap": charsmap},
                {"type": "Replace", "pattern": {"Regex": " {2,}"}, "content": " "},
            ]},
            "pre_tokenizer": {"type": "Metaspace", "replacement": SPACE, "prepend_scheme": "always", "split": true},
            "post_processor": {"type": "TemplateProcessing",
                "single": [part("<s>"), {"Sequence": {"id": "A", "type_id": 0}}, part("</s>")],
                "special_tokens": {"<s>": {"ids": [0]}, "</s>": {"ids": [1]}}},
            "model": {"type": "Unigram", "unk_id": 2,
                "vocab": [["<s>", 0.0], ["</s>", 0.0], ["<unk>", 0.0], [SPACE, -6.0], ["w", -6.0]]},
        });
        let tokenizer = Tokenizer::parse(spec.to_string().as_bytes(), 7).unwrap();
        assert_eq!(tokenizer.encode_within("wwwwwwww", 3), [0, 3, 4, 4, 1]);
        assert_eq!(tokenizer.encode_within("w", 3), [0, 3, 4, 1]);
        for text in [tokenizer.encode("wwwwwwww"), tokenizer.encode_within("wwwwwwww", 40)] {
            assert_eq!(text, [0, 3, 4, 4, 4, 4, 1]);
        }
    }
}
