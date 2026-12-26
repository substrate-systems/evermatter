//! The image query encoder's tokeniser: a WordPiece model over `tokenizer.json`, with the token ids of the
//! `tokenizers` crate.
//!
//! That crate decides what a control character or a punctuation mark is by tables of its own Unicode version. A
//! text with a character those tables can disagree on has no ids here, and Python encodes it.

use std::collections::HashMap;
use std::path::Path;

use serde::Deserialize;
use unicode_properties::{GeneralCategoryGroup, UnicodeGeneralCategory};

use super::tokenizer::{template, Added, PostProcessor, Unsupported};

/// Characters whose class has been the same since long before those tables were cut.
fn known(c: char) -> bool {
    matches!(c, '\0'..='\u{24f}' | '\u{2010}'..='\u{2027}' | '\u{2030}'..='\u{203a}' | '\u{20ac}')
        && (matches!(c, '\t' | '\n' | '\r')
            || !matches!(c.general_category_group(), GeneralCategoryGroup::Other | GeneralCategoryGroup::Mark))
}

fn mark(c: char) -> bool {
    c.is_ascii_punctuation() || c.general_category_group() == GeneralCategoryGroup::Punctuation
}

#[derive(Deserialize)]
struct Spec {
    added_tokens: Vec<Added>,
    normalizer: Normalizer,
    pre_tokenizer: PreTokenizer,
    post_processor: PostProcessor,
    model: Model,
}

#[derive(Deserialize)]
#[serde(tag = "type")]
enum Normalizer {
    BertNormalizer { clean_text: bool, handle_chinese_chars: bool, strip_accents: Option<bool>, lowercase: bool },
}

#[derive(Deserialize)]
#[serde(tag = "type")]
enum PreTokenizer {
    BertPreTokenizer,
}

#[derive(Deserialize)]
#[serde(tag = "type")]
enum Model {
    WordPiece {
        vocab: HashMap<String, i64>,
        unk_token: String,
        continuing_subword_prefix: String,
        max_input_chars_per_word: usize,
    },
}

pub struct WordPiece {
    vocab: HashMap<Box<str>, i64>,
    unknown: i64,
    inside: String,
    longest: usize,
    added: Vec<String>,
    prefix: Vec<i64>,
    suffix: Vec<i64>,
    max_tokens: usize,
}

impl WordPiece {
    pub fn open(path: &Path, max_tokens: usize) -> Result<WordPiece, Unsupported> {
        let spec: Spec = serde_json::from_slice(&std::fs::read(path).map_err(|_| Unsupported)?).map_err(|_| Unsupported)?;
        let Normalizer::BertNormalizer { clean_text, handle_chinese_chars, strip_accents, lowercase } = spec.normalizer;
        let PreTokenizer::BertPreTokenizer = spec.pre_tokenizer;
        let Model::WordPiece { vocab, unk_token, continuing_subword_prefix, max_input_chars_per_word } = spec.model;
        let (prefix, suffix) = template(spec.post_processor)?;
        // Without a lower-casing, no stated accent rule means that the accents stay.
        if !clean_text || !handle_chinese_chars || strip_accents == Some(true) || lowercase
            || prefix.len() + suffix.len() >= max_tokens
        {
            return Err(Unsupported);
        }
        Ok(WordPiece {
            unknown: *vocab.get(&unk_token).ok_or(Unsupported)?,
            vocab: vocab.into_iter().map(|(piece, id)| (piece.into_boxed_str(), id)).collect(),
            inside: continuing_subword_prefix,
            longest: max_input_chars_per_word,
            added: spec.added_tokens.into_iter().map(|token| token.content).collect(),
            prefix,
            suffix,
            max_tokens,
        })
    }

    /// The ids of one text, or none when it holds something that only the crate's own tables decide.
    pub fn encode(&self, text: &str) -> Option<Vec<i64>> {
        // A token of the vocabulary's own, written out in a text, stands for itself: too rare to port.
        if !text.chars().all(known) || self.added.iter().any(|token| text.contains(token.as_str())) {
            return None;
        }
        let room = self.max_tokens - self.prefix.len() - self.suffix.len();
        let mut ids = Vec::new();
        for part in text.split(char::is_whitespace) {
            let mut start = 0;
            for (at, c) in part.char_indices() {
                if mark(c) {
                    self.word(&part[start..at], &mut ids);
                    start = at + c.len_utf8();
                    self.word(&part[at..start], &mut ids);
                }
            }
            self.word(&part[start..], &mut ids);
            if ids.len() >= room {
                break;
            }
        }
        ids.truncate(room);
        Some([&self.prefix[..], &ids, &self.suffix].concat())
    }

    /// The longest pieces of a word from its start on, or the unknown token when they do not cover it.
    fn word(&self, word: &str, ids: &mut Vec<i64>) {
        if word.is_empty() {
            return;
        }
        let from = ids.len();
        let (mut start, mut held) = (0, String::new());
        while start < word.len() && word.chars().count() <= self.longest {
            let mut end = word.len();
            let found = loop {
                held.clear();
                if start > 0 {
                    held.push_str(&self.inside);
                }
                held.push_str(&word[start..end]);
                if let Some(id) = self.vocab.get(held.as_str()) {
                    break Some(*id);
                }
                end = word[..end].char_indices().next_back().map_or(0, |(at, _)| at);
                if end <= start {
                    break None;
                }
            };
            let Some(id) = found else { break };
            ids.push(id);
            start = end;
        }
        if start < word.len() {
            ids.truncate(from);
            ids.push(self.unknown);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tokenizer() -> WordPiece {
        let vocab = ["[UNK]", "[CLS]", "[SEP]", "red", "dress", "##es", "D", "##ress", "'", "-", "Tür"];
        WordPiece {
            vocab: vocab.iter().zip(0..).map(|(piece, id)| ((*piece).into(), id)).collect(),
            unknown: 0,
            inside: "##".to_owned(),
            longest: 8,
            added: vec!["[UNK]".to_owned()],
            prefix: vec![1],
            suffix: vec![2],
            max_tokens: 8,
        }
    }

    /// Another cut of the words gives another vector, and then other pictures.
    #[test]
    fn a_text_is_cut_into_the_longest_pieces_of_its_words() {
        let ids = |text: &str| tokenizer().encode(text);
        assert_eq!(ids("red dresses"), Some(vec![1, 3, 4, 5, 2]));
        assert_eq!(ids(" red-Dress\t'Tür\u{a0}reds"), Some(vec![1, 3, 9, 6, 7, 8, 10, 2]));
        // A word that no pieces cover, and one longer than the model reads, are unknown as a whole.
        assert_eq!(ids("redx dressdress"), Some(vec![1, 0, 0, 2]));
        assert_eq!(ids(""), Some(vec![1, 2]));
        assert_eq!(ids("red \u{200b} dress"), None);
        assert_eq!(ids("a [UNK] dress"), None);
    }
}
